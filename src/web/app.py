"""Local web dashboard for browsing and reviewing job postings.

The dashboard is deliberately a presentation layer: storage remains behind the
repository factory and matching remains in its existing domain service.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing, nullcontext
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import sqlite3
import threading
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware
from src.web.security import LocalSecurityMiddleware
from src.web.source_health import load_source_health
from src.storage.postgres_source_coverage import POSTGRES_OPT_IN, postgres_reader
from src.web.posting_preview import summarize_mobile_job as summarize_posting

from src.applications.service import (
    ApplicationPackagePreview,
    CandidateApplicationProfile,
    build_package_preview,
    discover_resume_pairs,
    verify_package_preview,
)
from src.config_loader import load_companies
from src.matching.resume_matcher import match_resume_to_job
from src.matching.stage_a_decisions import enabled as stage_a_enabled, reason as stage_a_reason, stored as stage_a_stored
from src.matching.eligibility import (
    reviewable_student_feed_candidate,
    requires_prior_work_experience,
)
from src.location.commute import classify_job_location, resolve_job_destination
from src.models import JOB_STATUSES, JobPosting
from src.web.local_job_import import LocalJobs, SOURCE as MANUAL_JOB_SOURCE
from src.web.local_job_import_routes import import_job
from src.models import OutreachContact
from src.notifications.recipient_settings import (
    update_cloud_email_recipient,
    validate_notification_email,
)
from src.outreach.contact_cards import ReviewedContactEvidence, contact_cards
from src.outreach.discovery import ContactResults, ReviewedFileSource
from src.outreach.personalized_drafts import personalized_draft
from src.outreach.service import (
    draft_outreach_message,
    validate_approved_body,
)
from src.resume.resume_parser import parse_resume
from src.resume.safe_profile import load_safe_profile_json
from src.resume.resume_manager import MAX_RESUME_BYTES, get_active_resume, save_active_resume
from src.resume.tailored_resume import (
    build_tailoring_proposal,
    create_resume_artifacts,
)
from src.storage.repository_factory import create_job_repository
from src.storage.application_repository import ApplicationRepository
from src.storage.outreach_repository import OutreachRepository
from src.storage.postgres_job_repository import PostgresJobRepository
from src.storage.personal_notes_repository import PersonalNotesRepository
from src.storage.dismissal_repository import DismissalRepository
from src.storage.dismissal_reasons import REASONS, record_reason


WEB_ROOT = Path(__file__).parent
templates = Jinja2Templates(directory=str(WEB_ROOT / "templates"))
templates.env.filters["status_label"] = lambda value: "Dismissed" if value == "ignored" else value.capitalize()
COMPANY_LOGOS = {
    "amazon": "amazon.svg",
    "apple": "apple.svg",
    "google": "google.svg",
    "microsoft": "microsoft.svg",
}


def create_app(
    database_path: str | Path = Path("data/jobs.db"),
    resume_directory: str | Path | None = None,
    outreach_database_path: str | Path | None = None,
    application_database_path: str | Path | None = None,
    notification_recipient_updater: Callable[[str], None] | None = update_cloud_email_recipient,
    company_config_path: str | Path | None = None,
    personal_notes_database_path: str | Path | None = None,
    *,
    cloud_services=None,
    strict_student_default: bool = False,
    reviewed_contact_evidence: Callable[[JobPosting], tuple[ReviewedContactEvidence, ...]] | None = None,
    contact_people_path: str | Path | None = None,
    source_health_path: str | Path | None = None,
    source_health_postgres=None,
    desktop_apply_preview=None,
    real_apply=None,
    enable_configured_apply: bool = False,
    enable_manual_apply: bool = False,
) -> FastAPI:
    """Create a local dashboard backed by the configured job repository."""
    if source_health_path is None and cloud_services is None:
        source_health_path = os.environ.get("AJOB_SOURCE_HEALTH_PATH")
    from src.web.local_https_jobs import LocalHttpsJobRepository
    from src.web.real_apply import RealApplyAdapter
    if enable_manual_apply and enable_configured_apply:
        raise ValueError("Choose one Apply mode")
    if (enable_manual_apply or enable_configured_apply) and (real_apply is not None or cloud_services is not None or desktop_apply_preview is not None):
        raise ValueError('Configured Apply is local-only and mutually exclusive with explicit preview/injection')
    if real_apply is not None and (not isinstance(real_apply, RealApplyAdapter) or cloud_services is not None or desktop_apply_preview is not None):
        raise ValueError("Real Apply is local-only and mutually exclusive with preview")
    if desktop_apply_preview is not None:
        # Only the explicit prototype factory can supply a brand-new demo DB.
        # Do not read credentials, profile or real storage when in preview.
        from src.web.desktop_apply_preview import DesktopApplyPreview
        if (not isinstance(desktop_apply_preview, DesktopApplyPreview) or cloud_services is not None
                or resume_directory is not None or notification_recipient_updater is not None
                or source_health_postgres is not None
                or Path(database_path).resolve() != desktop_apply_preview.database_path
                or any(path is None or Path(path).resolve().parent != desktop_apply_preview.root
                       for path in (outreach_database_path, application_database_path,
                                    personal_notes_database_path, contact_people_path, source_health_path))):
            raise ValueError("Apply preview requires isolated synthetic storage")
        repository = desktop_apply_preview.repository
    elif not cloud_services and os.getenv("AJOB_LOCAL_JOB_HTTPS") == "1":
        repository = LocalHttpsJobRepository.from_env()
    else:
        repository = cloud_services.jobs if cloud_services else create_job_repository(database_path)
    if enable_configured_apply or enable_manual_apply:
        # Keep a canonical reference before installing the manual-import overlay.
        if isinstance(repository, (LocalHttpsJobRepository, PostgresJobRepository)):
            from src.applications.configured_apply import compose_real_apply
            canonical = repository

            def configured_cas(job_id, target, expected):
                return canonical.update_status(job_id, target, expected_status=expected) is not None

            if enable_manual_apply:
                from src.web.manual_apply import compose_manual_apply
                real_apply = compose_manual_apply(read_canonical_job=canonical.get_by_id, compare_and_set=configured_cas)
            else:
                real_apply = compose_real_apply(enabled=True, resume_directory=resume_directory,
                    read_canonical_job=canonical.get_by_id, compare_and_set=configured_cas)
        else:
            # No unsupported fallback or production SQLite Apply writer.
            def unavailable(_):
                raise ValueError("Real Apply requires the authoritative job repository")
            if enable_manual_apply:
                from src.web.manual_apply import ManualApplyAdapter
                real_apply = ManualApplyAdapter(None, read_job=lambda _: None, compare_and_set=lambda *_: False, available=False)
            else:
                real_apply = RealApplyAdapter(None, read_job=lambda _: None,
                    compare_and_set=lambda *_: False, render=unavailable, enabled=True, available=False)
    if isinstance(repository, PostgresJobRepository):
        repository.verify_schema()
        if cloud_services is None and source_health_postgres is None and os.environ.get(POSTGRES_OPT_IN) == "1":
            source_health_postgres = postgres_reader(repository.database_url)
    else:
        repository.initialize()
    outreach_path = Path(outreach_database_path) if outreach_database_path else Path("data/outreach.db")
    outreach_repository = None if cloud_services else OutreachRepository(outreach_path)
    if outreach_repository is not None:
        outreach_repository.initialize()
    application_path = (
        Path(application_database_path)
        if application_database_path
        else Path("data/applications.db")
    )
    application_repository = None if cloud_services else ApplicationRepository(application_path)
    if application_repository is not None:
        application_repository.initialize()
    notes_path = (Path(personal_notes_database_path) if personal_notes_database_path
                  else Path(database_path).parent / 'personal_notes.db')
    notes_repository = cloud_services.notes if cloud_services else PersonalNotesRepository(notes_path)
    notes_repository.initialize()
    dismissals = cloud_services.dismissals if cloud_services else DismissalRepository(notes_path)
    dismissals.initialize()
    reason_log = notes_path.with_name("dismissal_reasons.db")
    dismissal_lock = threading.Lock()
    csrf_token = secrets.token_urlsafe(32)
    def request_csrf(request):
        return request.state.csrf_token if cloud_services else csrf_token
    # Presentation cache only: no scores or candidate data are persisted.
    # Both screens use the same resume revision and job evidence as the key.
    match_cache = {}
    match_cache_lock = threading.Lock()
    https_desktop = isinstance(repository, LocalHttpsJobRepository)
    profile_cache = {}
    profile_cache_lock = threading.Lock()
    evidence_cache = {}
    evidence_cache_lock = threading.Lock()

    def resume_revision(resume):
        revision = resume.stat()
        return (str(resume), revision.st_dev, revision.st_ino, revision.st_mtime_ns,
                revision.st_ctime_ns, revision.st_size)

    def current_profile(resume):
        if not https_desktop:
            return parse_resume(resume)
        # Cache only the current local profile in memory. Never reuse after
        # the document switches, changes, disappears, or fails to parse.
        with profile_cache_lock:
            key = resume_revision(resume)
            if key in profile_cache:
                return profile_cache[key]
            profile_cache.clear()
            profile = parse_resume(resume)
            if resume_revision(resume) != key:
                raise ValueError("The active resume changed while being read.")
            profile_cache[key] = profile
            return profile

    def current_evidence(job):
        # Only deterministic posting-text facts are cached. Each render reads
        # fresh jobs, status, decisions and notes from their authoritative stores.
        if not https_desktop:
            destination = resolve_job_destination(job.location, job.description)
            return classify_job_location(destination), requires_prior_work_experience(job)
        key = (job.location, job.description, job.requirements)
        with evidence_cache_lock:
            cached = evidence_cache.get(key)
        if cached is not None:
            return cached
        destination = resolve_job_destination(job.location, job.description)
        result = classify_job_location(destination), requires_prior_work_experience(job)
        with evidence_cache_lock:
            if len(evidence_cache) >= 1024:
                evidence_cache.pop(next(iter(evidence_cache)))
            evidence_cache[key] = result
        return result

    def current_match(profile, resume, job):
        key = (*resume_revision(resume), datetime.now(ZoneInfo("Asia/Jerusalem")).date(), profile, job.title,
               job.company, job.location, job.job_url, job.description, job.requirements)
        with match_cache_lock:
            cached = match_cache.get(key)
        if cached is not None:
            return cached
        result = match_resume_to_job(profile, job)
        with match_cache_lock:
            if len(match_cache) >= 256:
                match_cache.pop(next(iter(match_cache)))
            match_cache[key] = result
        return result

    app_started_at = datetime.now(timezone.utc)
    configured_strict_feed = os.getenv("AJOB_STRICT_STUDENT_FEED")
    strict_student = desktop_apply_preview is not None or (
        configured_strict_feed != "0" if strict_student_default
        else configured_strict_feed == "1"
    )
    allowed_resume_root = Path(resume_directory).resolve() if resume_directory else None
    tailored_resume_root = allowed_resume_root / "tailored" if allowed_resume_root else None
    project_root = Path(__file__).resolve().parents[2]
    company_config = (
        Path(company_config_path)
        if company_config_path
        else project_root / "config" / "companies.yaml"
    )
    proposal_sessions: dict[str, tuple[float, int, Path, str]] = {}
    outreach_sessions: dict[str, tuple[float, int, int, str]] = {}
    outreach_approval_sessions: dict[str, tuple[float, int, int, str, str, str]] = {}
    application_sessions: dict[
        str, tuple[float, int, ApplicationPackagePreview]
    ] = {}

    app = FastAPI(title="AJob", docs_url=None, redoc_url=None)
    app.state.reviewed_contact_evidence = reviewed_contact_evidence
    app.state.contact_source = None if cloud_services else ReviewedFileSource(
        Path(contact_people_path) if contact_people_path else outreach_path.parent / "contact_people.json"
    )
    if not cloud_services:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])
        app.add_middleware(LocalSecurityMiddleware)
    app.mount("/static", StaticFiles(directory=str(WEB_ROOT / "static")), name="static")

    @app.get("/health", include_in_schema=False)
    def health():
        upstream = getattr(repository, "upstream", repository)
        if isinstance(upstream, LocalHttpsJobRepository):
            job_id = upstream.representative_job_id()
            if job_id is None and manual_jobs:
                job_id = next((job.id for job in manual_jobs._all() if job.id is not None), None)
        else:
            jobs = repository.list_all()
            job_id = next((job.id for job in jobs if job.id is not None), None)
        storage = ("https" if isinstance(upstream, LocalHttpsJobRepository) else
                   "postgres" if isinstance(upstream, PostgresJobRepository) else "sqlite")
        return {
            "name": "AJob",
            "status": "ok",
            "job_id": job_id,
            "storage": storage,
            "started_at": app_started_at.isoformat(),
            "strict_student_feed": strict_student,
            "stage_a_decisions": stage_a_enabled(),
            **({"real_apply_ready": real_apply.available} if real_apply is not None else {}),
        }

    def private_dashboard_views():
        if desktop_apply_preview is not None:
            return {}
        # The iPhone dashboard is the only writer. Its replace is atomic.
        # Read each request so manual moves appear on desktop without a restart.
        sidecar = project_root.parent.parent / "private-mobile-stage-v1" / "manual-job-views.json"
        try:
            with sidecar.open("rb") as source:
                raw = source.read(200_001)
            if len(raw) > 200_000:
                return {}
            values = json.loads(raw)
            if not isinstance(values, dict) or len(values) > 5_000:
                return {}
            if any(not re.fullmatch(r"[1-9][0-9]{0,17}", k, re.ASCII)
                   or not isinstance(v, str) or v not in ("matches", "possible", "all")
                   for k, v in values.items()):
                return {}
            return {int(k): v for k, v in values.items()}
        except (OSError, ValueError, RecursionError):
            return {}

    triage_enabled = not cloud_services and (strict_student or stage_a_enabled())
    triage_labels = {"relevant": "Relevant roles", "possible": "Needs review",
                     "reviewed": "Reviewed", "applied": "Applied"}
    triage_db = notes_path.parent / "desktop_job_triage.db" if triage_enabled else None
    manual_jobs = (LocalJobs(repository, notes_path.with_name("manual_jobs.db"))
                   if triage_enabled and desktop_apply_preview is None else None)
    if manual_jobs:
        repository = manual_jobs
        if getattr(real_apply, "manual_only", False):
            from src.applications.manual_apply import ManualSnapshot
            canonical_read = real_apply.read_job
            canonical_cas = real_apply.compare_and_set
            def read_overlay(job_id):
                if job_id <= 4_000_000_000_000:
                    return canonical_read(job_id)
                job = manual_jobs.get_by_id(job_id)
                return ManualSnapshot.from_job(job) if job is not None else None
            real_apply.read_job = read_overlay
            real_apply.compare_and_set = manual_jobs.status_writer(canonical_cas)

        @app.post("/jobs/import", include_in_schema=False)
        async def add_job_post(request: Request):
            origin = f"{request.url.scheme}://{request.url.netloc}"
            return await import_job(request, manual_jobs, request_csrf(request), origin)


    def triage_connect():
        connection = sqlite3.connect(triage_db, timeout=5)
        try:
            connection.execute("""CREATE TABLE IF NOT EXISTS desktop_triage (
                job_id INTEGER PRIMARY KEY, stage TEXT NOT NULL CHECK(stage IN ('relevant','possible')),
                phone_stage TEXT)""")
        except BaseException:
            connection.close()
            raise
        return connection

    def triage_choices(phone):
        if not triage_db.is_file():
            return {}
        with closing(triage_connect()) as connection:
            return {job_id: stage for job_id, stage, phone_stage in
                    connection.execute("SELECT job_id, stage, phone_stage FROM desktop_triage")
                    if phone.get(job_id) == phone_stage}

    def triage_stage(job, manual, choice, result, candidate):
        if job.status in ("reviewed", "applied"):
            return job.status
        if job.status != "new":
            return None
        if choice:
            return choice
        if manual is not None:
            return {"matches": "relevant", "possible": "possible"}.get(manual)
        if manual_jobs and job.source == MANUAL_JOB_SOURCE:
            return "possible"
        if stage_a_enabled():
            classification, _ = stage_a_stored(job)
            return classification if classification in ("relevant", "possible") else None
        if candidate and result is not None and result.eligible:
            return {"student_eligible": "relevant", "potentially_eligible": "possible"}.get(result.eligibility_status)
        return None

    def detail_stage(job):
        phone = private_dashboard_views()
        choice = triage_choices(phone).get(job.id)
        manual = phone.get(job.id)
        if job.status != "new" or choice or manual is not None or (manual_jobs and job.source == MANUAL_JOB_SOURCE):
            return triage_stage(job, manual, choice, None, False)
        if stage_a_enabled():
            return triage_stage(job, None, None, None, False)
        destination = resolve_job_destination(job.location, job.description)
        if not (job.is_relevant and classify_job_location(destination).eligible
                and reviewable_student_feed_candidate(job)):
            return None
        resume = get_active_resume(allowed_resume_root)
        if resume is None:
            return None
        try:
            return triage_stage(job, None, None, current_match(current_profile(resume), resume, job), True)
        except (ValueError, OSError):
            return None

    app.state.desktop_apply_preview = desktop_apply_preview
    def check_cached_view(job, expected_view):
        if expected_view not in {"", "relevant", "possible", "reviewed", "applied"}:
            raise HTTPException(status_code=400, detail="Invalid expected dashboard view")
        if (detail_stage(job) or "") != expected_view:
            raise HTTPException(status_code=409, detail="This job changed views. Refresh and try again.")

    def perform_cached_apply(job_id, action, fields):
        # Both desktop and shared mobile triage writes acquire this SQLite
        # reservation before changing the manual bucket/canonical status.
        from src.applications.shared_apply import Conflict
        with dismissal_lock, closing(triage_connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            job = _get_job_or_404(repository, job_id)
            try:
                check_cached_view(job, fields.pop("expected_view"))
            except HTTPException as error:
                raise Conflict("This job changed views. Refresh and try again.") from error
            return real_apply.perform(job_id, action, fields)

    app.state.real_apply = real_apply
    app.state.desktop_apply_workflow = real_apply or desktop_apply_preview
    if real_apply is not None:
        from src.web.real_apply import routes as real_routes
        app.router.routes.extend(real_routes(
            real_apply, origin="http://127.0.0.1:8001", token=lambda job_id, expected: csrf_token,
            desktop_guard=perform_cached_apply if triage_enabled and getattr(real_apply, "manual_only", False) else None,
        ))

    def legacy_write(job_id, target, expected_status=None):
        if real_apply is None:
            return repository.update_status(job_id, target, expected_status=expected_status)
        job = _get_job_or_404(repository, job_id)
        if expected_status is None or job.status != expected_status:
            return None
        if not real_apply.supports(job):
            # Manual mode owns canonical and local-overlay tracking identities;
            # never bypass its reservation if identity verification fails.
            if getattr(real_apply, "manual_only", False) or target == "applied" or job.source != MANUAL_JOB_SOURCE:
                return None
            return repository.update_status(job_id, target, expected_status=expected_status)
        return repository.get_by_id(job_id) if real_apply.transition(job, target) else None
    if desktop_apply_preview is not None:
        desktop_apply_preview.mount(app, csrf_token)
    app.state.desktop_triage = triage_enabled
    app.state.desktop_triage_labels = triage_labels
    app.state.desktop_triage_stage = detail_stage if triage_enabled else None

    @app.get("/", response_class=HTMLResponse)
    def dashboard(
        request: Request,
        status_filter: str = Query("all", alias="status"),
        company: str = "",
        query: str = "",
        relevance: str = "relevant",
        location_scope: str = Query("israel", alias="location"),
        updated: int | None = None,
        resume_updated: int | None = None,
        resume_error: str = "",
        email_updated: int | None = None,
        email_error: str = "",
        desktop_batch: bool = False,
    ):
        selected_statuses = tuple(dict.fromkeys(
            "ignored" if value == "dismissed" else value
            for value in request.query_params.getlist("status") if value and value != "all"))
        if any(value not in JOB_STATUSES for value in selected_statuses):
            raise HTTPException(status_code=400, detail="Unknown job status")
        allowed_views = {"all", "relevant", "possible"}
        if triage_enabled:
            allowed_views.update(("reviewed", "applied"))
        if relevance not in allowed_views:
            raise HTTPException(status_code=400, detail="Unknown relevance filter")
        if location_scope not in {"all", "israel", "review"}:
            raise HTTPException(status_code=400, detail="Unknown location filter")

        desktop_cache = (
            triage_enabled and not cloud_services and not desktop_apply_preview
            and (strict_student or stage_a_enabled())
            and (real_apply is None or getattr(real_apply, "manual_only", False))
            and location_scope == "israel" and not selected_statuses and not company and not query
        )
        if desktop_batch and not desktop_cache:
            raise HTTPException(status_code=400, detail="Batch unavailable for this view")

        all_jobs = repository.list_all()
        configured_companies = load_companies(company_config)
        scanned_companies = [
            configured.name for configured in configured_companies if configured.enabled
        ]
        paused_companies = [
            configured.name for configured in configured_companies if not configured.enabled
        ]
        active_resume = None if cloud_services else get_active_resume(allowed_resume_root)
        active_profile = None
        job_matches = {}
        resume_match_failed_ids = set()
        resume_match_error = False
        if active_resume is not None:
            try:
                active_profile = current_profile(active_resume)
            except Exception:
                resume_match_error = True
        elif cloud_services and strict_student:
            try:
                active_profile = load_safe_profile_json(os.getenv("CANDIDATE_PROFILE_JSON", "")).to_resume_profile()
            except ValueError:
                pass

        domestic_jobs = []
        location_review_jobs = []
        experience_blocked = set()
        for job in all_jobs:
            location, prior_experience = current_evidence(job)
            if prior_experience:
                experience_blocked.add(job.id)
            if location.eligible or (manual_jobs and job.source == MANUAL_JOB_SOURCE):
                domestic_jobs.append(job)
            elif location.status == "unknown":
                location_review_jobs.append(job)
        location_pools = {
            "all": all_jobs,
            "israel": domestic_jobs,
            "review": location_review_jobs,
        }
        visible_pool = location_pools[location_scope]
        domestic_ids = {job.id for job in domestic_jobs}
        candidate_pool = (visible_pool if relevance == "all" else
                          [job for job in visible_pool if job.id not in experience_blocked])
        visible_candidates = _filter_jobs(
            candidate_pool,
            status_filter=selected_statuses,
            company=company,
            query=query,
            relevance=relevance,
        )
        counter_candidates = [
            job for job in domestic_jobs
            if job.id not in experience_blocked and job.status != "ignored" and job.is_relevant
        ]
        strict_checks = {}

        def can_pass_strict_feed(job):
            if not strict_student:
                return True
            if job.id not in strict_checks:
                strict_checks[job.id] = (
                    job.id in domestic_ids and reviewable_student_feed_candidate(job)
                )
            return strict_checks[job.id]

        def calculate_match(job_id, job):
            if job_id in job_matches or job_id in resume_match_failed_ids:
                return
            try:
                job_matches[job_id] = (
                    current_match(active_profile, active_resume, job) if active_resume is not None
                    else match_resume_to_job(active_profile, job)
                )
            except Exception:
                # A malformed posting cannot disable matching for every job.
                resume_match_failed_ids.add(job_id)

        # The local workspace's authoritative buckets do not depend on fit
        # scores when Stage A, a manual view, or a committed status determines
        # membership. Only legacy automatic candidates need an upfront match.
        # Score every actual visible card below, including manual imports.
        local_parity = not cloud_services and (strict_student or stage_a_enabled())
        overrides = private_dashboard_views() if local_parity else {}
        choices = triage_choices(overrides) if local_parity else {}
        needed = {}
        if active_profile is not None:
            if local_parity:
                if not stage_a_enabled():
                    needed = {
                        job.id: job for job in counter_candidates
                        if job.id is not None and job.status == "new"
                        and job.id not in overrides and not choices.get(job.id)
                        and not (manual_jobs and job.source == MANUAL_JOB_SOURCE)
                        and can_pass_strict_feed(job)
                    }
            else:
                # Legacy/cloud filtering still relies on precomputed scores.
                needed = {
                    job.id: job for job in counter_candidates
                    if job.id is not None and can_pass_strict_feed(job)
                }
                if strict_student and not cloud_services:
                    needed.update(
                        (job.id, job) for job in domestic_jobs
                        if job.id is not None and job.is_relevant and job.status != "ignored"
                        and can_pass_strict_feed(job)
                    )
                needed.update(
                    (job.id, job) for job in visible_candidates
                    if job.id is not None and (relevance != "relevant" or can_pass_strict_feed(job))
                )
            for job_id, job in needed.items():
                calculate_match(job_id, job)

        eligible_ids = None
        if active_profile is not None or strict_student:
            eligible_ids = {
                job_id for job_id, match in job_matches.items()
                if job_id in domestic_ids and match.eligible and match.eligibility_status != 'ineligible'
                and (not strict_student or (
                    match.eligibility_status == 'student_eligible'
                    and can_pass_strict_feed(needed[job_id])
                ))
            }
        buckets = {}
        if local_parity:
            buckets = {
                job.id: triage_stage(
                    job, overrides.get(job.id), choices.get(job.id), job_matches.get(job.id),
                    job.id in needed,
                )
                for job in visible_pool
            }
            active = [job for job in visible_pool if job.status not in {"ignored", "rejected"}]
            filtered = _filter_jobs(
                active, status_filter=selected_statuses, company=company, query=query, relevance="all",
            )
            jobs = [job for job in filtered
                    if buckets[job.id] == (None if relevance == "all" else relevance)]
            if desktop_batch:
                jobs_by_view = {
                    view: [job for job in filtered if buckets[job.id] == (None if view == "all" else view)]
                    for view in ("relevant", "possible", "reviewed", "applied", "all")
                }
                # The five views are disjoint. Score each visible job at most once.
                jobs = [job for group in jobs_by_view.values() for job in group]
        elif relevance == 'possible':
            jobs = [job for job in visible_candidates if job.id in job_matches
                    and job_matches[job.id].eligibility_status == 'potentially_eligible'
                    and (not strict_student or can_pass_strict_feed(job))]
        elif relevance == "relevant" and eligible_ids is not None:
            jobs = [job for job in visible_candidates if job.id in eligible_ids]
        else:
            jobs = visible_candidates
        # The local buckets are authoritative; a stored Stage A decision or
        # manual status can surface a card that the legacy relevance gate did
        # not include among the score candidates. Finish scores for actual
        # visible cards without changing membership or scoring hidden jobs.
        if local_parity and active_profile is not None:
            for job in jobs:
                if job.id is not None:
                    calculate_match(job.id, job)
        # IDs are allocated on insertion; discovered_at is refreshed by scans.
        status_priority = {"applied": 0, "new": 1, "reviewed": 2}
        if local_parity and relevance == "all":
            jobs.sort(key=lambda job: job.id or 0, reverse=True)
        else:
            jobs.sort(key=lambda job: (status_priority.get(job.status, 3), -(job.id or 0)))
        companies = sorted({job.company for job in visible_pool}, key=str.casefold)

        def is_candidate_relevant(job: JobPosting) -> bool:
            if local_parity:
                return buckets.get(job.id) == "relevant"
            return job.id not in experience_blocked and job.status != "ignored" and job.is_relevant and (
                eligible_ids is None
                or job.id in eligible_ids
            )

        dashboard_stats = {
            "relevant": sum(is_candidate_relevant(job) for job in domestic_jobs),
            "new": sum(
                is_candidate_relevant(job) and job.status == "new"
                for job in domestic_jobs
            ),
            "reviewed": sum(job.status == "reviewed" for job in domestic_jobs),
            "applied": sum(job.status == "applied" for job in domestic_jobs),
        }
        if triage_enabled:
            dashboard_stats = {
                stage: sum(bucket == stage for bucket in buckets.values())
                for stage in triage_labels
            }
            dashboard_stats["new"] = dashboard_stats["possible"]
        resume_errors = {
            "disabled": "Resume updates require RESUME_DIRECTORY.",
            "invalid": "The resume could not be saved. Choose a valid PDF or DOCX up to 10 MB.",
        }
        context = {
                "request": request,
                "desktop_cache": desktop_cache,
                "jobs": jobs,
                "personal_notes": notes_repository.for_jobs(job.id for job in jobs),
                "companies": companies,
                "scanned_companies": scanned_companies,
                "paused_companies": paused_companies,
                "source_health": load_source_health(source_health_path, enabled_sources=scanned_companies,
                                                   postgres=source_health_postgres)
                if not cloud_services and not desktop_batch else None,
                "statuses": JOB_STATUSES,
                "selected_status": "all" if not selected_statuses else selected_statuses[0],
                "selected_statuses": selected_statuses,
                "selected_company": company,
                "query": query,
                "relevance": relevance,
                "location_scope": location_scope,
                "updated": updated,
                "dashboard_stats": dashboard_stats,
                "desktop_triage": triage_enabled,
                "desktop_apply_preview": desktop_apply_preview,
                "desktop_apply_workflow": real_apply or desktop_apply_preview,
                "real_apply": real_apply is not None,
                "dismissal_reasons": REASONS if triage_enabled and not cloud_services else {},
                "add_job_token": request_csrf(request) if manual_jobs else None,
                "add_job_destination": "/?relevance=possible#opportunities",
                "triage_labels": triage_labels,
                "triage_buckets": buckets,
                "desktop_card_links": {
                    job.id: (_external_job_link(job.job_url), _linkedin_people_url(job))
                    for job in jobs
                } if triage_enabled else {},
                "csrf_token": request_csrf(request),
                "cloud_mode": cloud_services is not None,
                "resume_upload_enabled": allowed_resume_root is not None,
                "active_resume_name": active_resume.name if active_resume else None,
                "resume_updated": resume_updated,
                "resume_error": resume_errors.get(resume_error, ""),
                "job_matches": job_matches,
                "stage_a_reason": stage_a_reason if stage_a_enabled() else None,
                "strict_student_feed": strict_student,
                "candidate_profile_available": active_profile is not None,
                "resume_match_failed_ids": resume_match_failed_ids,
                "resume_match_error": resume_match_error,
                "company_logos": COMPANY_LOGOS,
                "email_update_enabled": notification_recipient_updater is not None,
                "email_updated": email_updated,
                "email_error": email_error,
        }
        if desktop_batch:
            fragment = templates.env.get_template("_desktop_tab_results.html")
            views = {}
            total_bytes = 0
            for view, group in jobs_by_view.items():
                if view == "all":
                    group.sort(key=lambda job: job.id or 0, reverse=True)
                else:
                    group.sort(key=lambda job: (status_priority.get(job.status, 3), -(job.id or 0)))
                html = fragment.render(context | {"jobs": group, "relevance": view,
                                                  "focused_desktop": True})
                total_bytes += len(html.encode("utf-8"))
                # Bound memory/transfer; ordinary per-tab links remain usable.
                if total_bytes > 4 * 1024 * 1024:
                    raise HTTPException(status_code=413, detail="Batch exceeds safe size")
                views[view] = {"html": html, "count": len(group)}
            response = JSONResponse({"views": views, "stats": dashboard_stats},
                                    headers={"Cache-Control": "private, no-store"})
            # Conditional refreshes do not transfer unchanged private markup.
            revision = '"' + hashlib.sha256(response.body).hexdigest() + '"'
            response.headers["ETag"] = revision
            if request.headers.get("if-none-match") == revision:
                return Response(status_code=304, headers={"Cache-Control": "private, no-store", "ETag": revision})
            return response
        return templates.TemplateResponse(request, "dashboard.html", context)

    @app.post('/jobs/{job_id}/dismissal')
    async def change_dismissal(request: Request, job_id: int):
        form = await request.form()
        if not secrets.compare_digest(str(form.get('csrf_token', '')), request_csrf(request)):
            raise HTTPException(status_code=403, detail='Invalid form token')
        action = form.get('action')
        reason = form.get('reason')
        if form.getlist('reason') and (len(form.getlist('reason')) != 1 or cloud_services
                                      or action != 'dismiss' or not isinstance(reason, str)
                                      or reason not in REASONS):
            raise HTTPException(status_code=400, detail='Invalid dismissal reason')
        if action not in {'dismiss', 'restore'}:
            raise HTTPException(status_code=400, detail='Unknown dismissal action')
        if cloud_services:
            result = dismissals.change_status(job_id, action)
            if result is None:
                raise HTTPException(status_code=404, detail='Job not found')
            return result
        # Serialize local history + cloud status changes; conditional updates also
        # protect against status edits by another dashboard process.
        expected_values = form.getlist("expected_status")
        expected_views = form.getlist("expected_view")
        if expected_values and (len(expected_values) != 1 or expected_values[0] not in JOB_STATUSES):
            raise HTTPException(status_code=400, detail="Invalid expected status")
        if expected_views and (len(expected_views) != 1 or not expected_values or action != "dismiss" or not triage_enabled):
            raise HTTPException(status_code=400, detail="Invalid expected view")
        # Cache-aware dismissals reserve the same shared SQLite triage store as
        # mobile view changes; legacy callers preserve their existing contract.
        with dismissal_lock, closing(triage_connect()) if expected_views else nullcontext() as connection:
            if expected_views:
                connection.execute("BEGIN IMMEDIATE")
            job = _get_job_or_404(repository, job_id)
            if expected_values and job.status != expected_values[0]:
                raise HTTPException(status_code=409, detail="This job changed. Refresh and try again.")
            if expected_views:
                check_cached_view(job, expected_views[0])
            target = 'ignored'
            try:
                if action == 'dismiss' and job.status != 'ignored':
                    dismissals.remember(job_id, job.status)
                elif action == 'restore' and job.status == 'ignored':
                    target = dismissals.previous(job_id) or 'reviewed'
                else:
                    return {'status': job.status, 'changed': False}
                changed = legacy_write(job_id, target, expected_status=job.status)
                if changed is None:
                    raise HTTPException(status_code=409, detail='The job changed. Refresh and try again.')
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=503, detail='Could not save this change. Please try again.') from None
        response = {'status': target, 'changed': True}
        if reason is not None:
            response['reason_saved'] = record_reason(reason_log, job_id, 'desktop', reason)
        return response

    @app.post('/jobs/{job_id}/personal-note')
    async def save_personal_note(request: Request, job_id: int):
        form = await request.form()
        if not secrets.compare_digest(str(form.get('csrf_token', '')), request_csrf(request)):
            raise HTTPException(status_code=403, detail='Invalid form token')
        _get_job_or_404(repository, job_id)
        try:
            if "expected_note" in form and not cloud_services:
                note = notes_repository.save_if_current(job_id, form.get("note", ""), form.get("expected_note"))
                if note is None:
                    raise HTTPException(status_code=409, detail="This note changed on another device. Keep your draft and refresh.")
            else:
                note = notes_repository.save(job_id, form.get('note', ''))
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        except Exception:
            raise HTTPException(status_code=503, detail='Could not save your note. Keep your text and try again.') from None
        return {'note': note}

    @app.post("/settings/notification-email")
    async def update_notification_email(request: Request):
        form = await request.form()
        submitted_token = str(form.get("csrf_token", ""))
        if not secrets.compare_digest(submitted_token, csrf_token):
            raise HTTPException(status_code=403, detail="Invalid form token")
        if notification_recipient_updater is None:
            return RedirectResponse(url="/?email_error=unavailable", status_code=status.HTTP_303_SEE_OTHER)
        try:
            recipient = validate_notification_email(str(form.get("notification_email", "")))
            notification_recipient_updater(recipient)
        except ValueError:
            return RedirectResponse(url="/?email_error=invalid", status_code=status.HTTP_303_SEE_OTHER)
        except (OSError, RuntimeError):
            return RedirectResponse(url="/?email_error=failed", status_code=status.HTTP_303_SEE_OTHER)
        return RedirectResponse(url="/?email_updated=1", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/resume")
    async def upload_resume(request: Request):
        if allowed_resume_root is None:
            return RedirectResponse(url="/?resume_error=disabled", status_code=status.HTTP_303_SEE_OTHER)
        try:
            content_length = request.headers.get("content-length", "")
            if not content_length.isdigit() or int(content_length) > MAX_RESUME_BYTES + 1_000_000:
                raise ValueError("The upload is too large.")
            form = await request.form()
            submitted_token = str(form.get("csrf_token", ""))
            if not secrets.compare_digest(submitted_token, csrf_token):
                raise HTTPException(status_code=403, detail="Invalid form token")
            upload = form.get("resume_file")
            if upload is None or not getattr(upload, "filename", ""):
                raise ValueError("Choose a resume file.")
            content = await upload.read(MAX_RESUME_BYTES + 1)
            await upload.close()
            save_active_resume(allowed_resume_root, upload.filename, content)
        except HTTPException:
            raise
        except (OSError, ValueError, RuntimeError):
            return RedirectResponse(url="/?resume_error=invalid", status_code=status.HTTP_303_SEE_OTHER)
        return RedirectResponse(url="/?resume_updated=1", status_code=status.HTTP_303_SEE_OTHER)

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_detail(request: Request, job_id: int, updated: int | None = None):
        job = _get_job_or_404(repository, job_id)
        match_context = {}
        resume = None if cloud_services else get_active_resume(allowed_resume_root)
        if resume is not None:
            try:
                match_context['match_result'] = current_match(current_profile(resume), resume, job)
            except Exception:
                match_context['match_error'] = 'The active resume could not be analyzed. Refresh or choose a valid resume.'
        return _detail_response(request, job, updated=updated, csrf_token=request_csrf(request),
                                cloud_mode=cloud_services is not None,
                                resume_matching_enabled=allowed_resume_root is not None,
                                **match_context,
                                **(_outreach_context(outreach_repository, job) if not cloud_services else {}))

    @app.post("/jobs/{job_id}/contacts/draft")
    async def contact_draft(request: Request, job_id: int):
        if outreach_repository is None:
            raise HTTPException(status_code=404)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(status_code=413)
            body.extend(chunk)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            raise HTTPException(status_code=400, detail="Invalid draft request") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("csrf_token"), str):
            raise HTTPException(status_code=400, detail="Invalid draft request")
        if not payload["csrf_token"].isascii():
            raise HTTPException(status_code=403, detail="Invalid form token")
        _validate_csrf({"csrf_token": [payload["csrf_token"]]}, request_csrf(request))
        job = _get_job_or_404(repository, job_id)
        results = _contact_results(request, job, outreach_repository.list_contacts_for_job(job_id))
        contact = next((card for card in results.cards
                        if card.identity == payload.get("profile_url")), None)
        if contact is None:
            raise HTTPException(status_code=404, detail="Verified contact is not available")
        try:
            return personalized_draft(job, contact, payload.get("style"), payload.get("revision", 0))
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid draft options") from None

    @app.get("/jobs/{job_id}/application", response_class=HTMLResponse)
    def application_packages(request: Request, job_id: int):
        if application_repository is None:
            raise HTTPException(status_code=404)
        return _application_response(
            request, _get_job_or_404(repository, job_id), application_repository,
            csrf_token, tailored_resume_root,
        )

    @app.post("/jobs/{job_id}/application/preview", response_class=HTMLResponse)
    async def preview_application(request: Request, job_id: int):
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        if tailored_resume_root is None:
            return _application_response(
                request, job, application_repository, csrf_token,
                None, "Set RESUME_DIRECTORY to prepare an application package."
            )
        profile = CandidateApplicationProfile(
            full_name=form.get("full_name", [""])[0].strip(),
            email=form.get("email", [""])[0].strip(),
            phone=form.get("phone", [""])[0].strip(),
            location=form.get("location", [""])[0].strip(),
            work_authorization=form.get("work_authorization", ["unanswered"])[0],
            availability=form.get("availability", [""])[0].strip(),
            salary_expectation=form.get("salary_expectation", [""])[0].strip(),
            linkedin_url=form.get("linkedin_url", [""])[0].strip(),
            github_url=form.get("github_url", [""])[0].strip(),
        )
        try:
            pair_id = form.get("resume_pair", [""])[0].strip()
            pair = next(
                (item for item in discover_resume_pairs(tailored_resume_root)
                 if hmac.compare_digest(item.id, pair_id)),
                None,
            )
            if pair is None:
                raise ValueError("Choose an available tailored resume pair.")
            preview = build_package_preview(
                job, profile, pair.pdf_path, pair.docx_path,
                form.get("cover_note", [""])[0],
            )
        except (OSError, ValueError) as error:
            return _application_response(
                request, job, application_repository, csrf_token,
                tailored_resume_root, str(error), application_profile=profile,
            )
        token = secrets.token_urlsafe(32)
        application_sessions[token] = (time.monotonic(), job_id, preview)
        _expire_application_sessions(application_sessions)
        return _application_response(
            request, job, application_repository, csrf_token,
            tailored_resume_root, application_preview=preview, application_token=token,
            application_profile=profile,
        )

    @app.post("/jobs/{job_id}/application/approve")
    async def approve_application(request: Request, job_id: int):
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        _expire_application_sessions(application_sessions)
        token = form.get("application_token", [""])[0]
        session = application_sessions.get(token)
        if session is None or session[1] != job_id:
            return _application_response(
                request, job, application_repository, csrf_token,
                tailored_resume_root,
                "The application preview expired. Create a new preview.",
            )
        try:
            verified = verify_package_preview(session[2], job)
        except (OSError, ValueError) as error:
            application_sessions.pop(token, None)
            return _application_response(
                request, job, application_repository, csrf_token,
                tailored_resume_root, str(error),
            )
        application_repository.save_profile(verified.profile)
        application_repository.save_approved_package(verified)
        application_sessions.pop(token, None)
        return RedirectResponse(
            url=f"/jobs/{job_id}/application", status_code=status.HTTP_303_SEE_OTHER
        )

    @app.post("/jobs/{job_id}/application/packages/{package_id}/submitted")
    async def record_manual_submission(request: Request, job_id: int, package_id: int):
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        if real_apply is not None:
            raise HTTPException(status_code=403, detail="Use Apply to record this application.")
        if form.get("confirm_submission", [""])[0] != "yes":
            return _application_response(
                request, job, application_repository, csrf_token,
                tailored_resume_root,
                "Confirm that you submitted this application manually.",
            )
        try:
            marked = application_repository.mark_submitted_manually(
                package_id, job_id, job.job_url
            )
        except ValueError as error:
            return _application_response(
                request, job, application_repository, csrf_token,
                tailored_resume_root, str(error),
            )
        if not marked:
            raise HTTPException(status_code=404, detail="Prepared application not found")
        repository.update_status(job_id, "applied")
        return RedirectResponse(
            url=f"/jobs/{job_id}/application", status_code=status.HTTP_303_SEE_OTHER
        )

    @app.post("/jobs/{job_id}/outreach/contacts", response_class=HTMLResponse)
    async def add_outreach_contact(request: Request, job_id: int):
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        try:
            outreach_repository.save_contact(OutreachContact(
                job_id=job_id,
                display_name=form.get("display_name", [""])[0],
                role_title=form.get("role_title", [""])[0],
                company=form.get("company", [""])[0],
                profile_url=form.get("profile_url", [""])[0],
                relationship=form.get("relationship", ["employee"])[0],
                location=form.get("location", [""])[0],
                notes=form.get("notes", [""])[0],
            ))
        except ValueError as error:
            return _detail_response(request, job, outreach_error=str(error), csrf_token=csrf_token,
                                    resume_matching_enabled=allowed_resume_root is not None,
                                    **_application_context(application_repository, job, tailored_resume_root),
                                    **_outreach_context(outreach_repository, job))
        return RedirectResponse(url=f"/jobs/{job_id}#outreach", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/jobs/{job_id}/outreach/preview", response_class=HTMLResponse)
    async def preview_outreach(request: Request, job_id: int):
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        try:
            contact_id = int(form.get("contact_id", [""])[0])
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid contact")
        contact = outreach_repository.get_contact(contact_id, job_id)
        if contact is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        kind = form.get("kind", ["full_message"])[0]
        try:
            body = draft_outreach_message(job, contact, kind)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        fingerprint = _outreach_fingerprint(job, contact, body)
        token = secrets.token_urlsafe(32)
        outreach_sessions[token] = (time.monotonic(), job_id, contact_id, fingerprint)
        _expire_outreach_sessions(outreach_sessions)
        return _detail_response(
            request, job, csrf_token=csrf_token,
            resume_matching_enabled=allowed_resume_root is not None,
            outreach_preview={"contact": contact, "body": body, "kind": kind, "token": token},
            **_application_context(application_repository, job, tailored_resume_root),
            **_outreach_context(outreach_repository, job),
        )

    @app.post("/jobs/{job_id}/outreach/approve", response_class=HTMLResponse)
    async def approve_outreach(request: Request, job_id: int):
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        token = form.get("outreach_token", [""])[0]
        session = outreach_sessions.get(token)
        if session is None or session[1] != job_id or time.monotonic() - session[0] > 1800:
            return _detail_response(request, job, outreach_error="The outreach preview expired.",
                                    csrf_token=csrf_token,
                                    resume_matching_enabled=allowed_resume_root is not None,
                                    **_application_context(application_repository, job, tailored_resume_root),
                                    **_outreach_context(outreach_repository, job))
        contact = outreach_repository.get_contact(session[2], job_id)
        if contact is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        kind = form.get("kind", [""])[0]
        try:
            generated_body = draft_outreach_message(job, contact, kind)
            body = validate_approved_body(form.get("body", [""])[0], kind)
        except ValueError as error:
            return _detail_response(request, job, outreach_error=str(error), csrf_token=csrf_token,
                                    resume_matching_enabled=allowed_resume_root is not None,
                                    **_application_context(application_repository, job, tailored_resume_root),
                                    **_outreach_context(outreach_repository, job))
        fingerprint = _outreach_fingerprint(job, contact, generated_body)
        if not secrets.compare_digest(fingerprint, session[3]):
            return _detail_response(request, job, outreach_error="Job or contact changed after preview.",
                                    csrf_token=csrf_token,
                                    resume_matching_enabled=allowed_resume_root is not None,
                                    **_application_context(application_repository, job, tailored_resume_root),
                                    **_outreach_context(outreach_repository, job))
        confirmation_token = secrets.token_urlsafe(32)
        exact_fingerprint = _outreach_fingerprint(job, contact, f"{kind}\n{body}")
        outreach_approval_sessions[confirmation_token] = (
            time.monotonic(), job_id, contact.id, kind, body, exact_fingerprint
        )
        outreach_sessions.pop(token, None)
        _expire_outreach_approval_sessions(outreach_approval_sessions)
        return _detail_response(
            request, job, csrf_token=csrf_token,
            resume_matching_enabled=allowed_resume_root is not None,
            outreach_confirmation={"body": body, "kind": kind, "token": confirmation_token},
            **_application_context(application_repository, job, tailored_resume_root),
            **_outreach_context(outreach_repository, job),
        )

    @app.post("/jobs/{job_id}/outreach/confirm")
    async def confirm_outreach(request: Request, job_id: int):
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        _expire_outreach_approval_sessions(outreach_approval_sessions)
        token = form.get("confirmation_token", [""])[0]
        session = outreach_approval_sessions.get(token)
        if session is None or session[1] != job_id:
            return _detail_response(request, job, outreach_error="The exact-message approval expired.",
                                    csrf_token=csrf_token,
                                    resume_matching_enabled=allowed_resume_root is not None,
                                    **_application_context(application_repository, job, tailored_resume_root),
                                    **_outreach_context(outreach_repository, job))
        contact = outreach_repository.get_contact(session[2], job_id)
        if contact is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        exact_fingerprint = _outreach_fingerprint(job, contact, f"{session[3]}\n{session[4]}")
        if not secrets.compare_digest(exact_fingerprint, session[5]):
            raise HTTPException(status_code=409, detail="Job or contact changed after review")
        outreach_repository.save_approved_draft(
            job_id, contact.id, session[4], exact_fingerprint, session[3]
        )
        outreach_approval_sessions.pop(token, None)
        return RedirectResponse(url=f"/jobs/{job_id}#outreach", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/jobs/{job_id}/outreach/drafts/{draft_id}/activity")
    async def update_outreach_activity(request: Request, job_id: int, draft_id: int):
        _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        action = form.get("action", [""])[0]
        follow_up_at = form.get("follow_up_at", [""])[0]
        if follow_up_at:
            try:
                date.fromisoformat(follow_up_at)
            except ValueError as error:
                raise HTTPException(status_code=400, detail="Invalid follow-up date") from error
        try:
            updated = outreach_repository.update_draft_activity(
                draft_id, job_id, action, follow_up_at,
                form.get("response_note", [""])[0],
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if not updated:
            raise HTTPException(status_code=404, detail="Approved draft not found")
        return RedirectResponse(url=f"/jobs/{job_id}#outreach", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/jobs/{job_id}/status")
    async def update_job_status(request: Request, job_id: int):
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, request_csrf(request))
        requested_status = form.get("status", [""])[0]
        if (desktop_apply_preview is not None or real_apply is not None) and requested_status == "applied":
            raise HTTPException(status_code=403, detail="Use Apply to confirm this application.")
        if triage_enabled:
            if requested_status not in triage_labels:
                raise HTTPException(status_code=400, detail="Unknown dashboard status")
            expected = form.get("expected_status", [""])[0]
            if expected not in JOB_STATUSES:
                raise HTTPException(status_code=400, detail="Missing current status")
            target = requested_status if requested_status in ("reviewed", "applied") else "new"
            with dismissal_lock, closing(triage_connect()) as connection, connection:
                if "expected_view" in form:
                    if len(form["expected_view"]) != 1:
                        raise HTTPException(status_code=400, detail="Invalid expected view")
                    connection.execute("BEGIN IMMEDIATE")
                job = _get_job_or_404(repository, job_id)
                if "expected_view" in form:
                    check_cached_view(job, form["expected_view"][0])
                if job.status != expected:
                    raise HTTPException(status_code=409, detail="This job changed. Refresh and try again.")
                if target == "new":
                    phone_stage = private_dashboard_views().get(job_id)
                    connection.execute(
                        "INSERT INTO desktop_triage (job_id,stage,phone_stage) VALUES (?,?,?) "
                        "ON CONFLICT(job_id) DO UPDATE SET stage=excluded.stage, phone_stage=excluded.phone_stage",
                        (job_id, requested_status, phone_stage),
                    )
                else:
                    connection.execute("DELETE FROM desktop_triage WHERE job_id=?", (job_id,))
                if legacy_write(job_id, target, expected_status=expected) is None:
                    raise HTTPException(status_code=409, detail="This job changed. Refresh and try again.")
            if request.headers.get("accept") == "application/json":
                return JSONResponse({"stage": requested_status, "status": target})
            if form.get("return_to", [""])[0] == "detail":
                return RedirectResponse(url=f"/jobs/{job_id}?updated=1",
                                        status_code=status.HTTP_303_SEE_OTHER)
            destination = resolve_job_destination(job.location, job.description)
            scope = "" if classify_job_location(destination).eligible else "&location=all"
            return RedirectResponse(url=f"/?relevance={requested_status}{scope}&updated=1#opportunities",
                                    status_code=status.HTTP_303_SEE_OTHER)
        if requested_status not in JOB_STATUSES:
            raise HTTPException(status_code=400, detail="Unknown job status")
        if (legacy_write(job_id, requested_status, expected_status=form.get("expected_status", [""])[0]) if real_apply is not None else repository.update_status(job_id, requested_status)) is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return RedirectResponse(url=f"/jobs/{job_id}?updated=1", status_code=status.HTTP_303_SEE_OTHER)

    @app.post("/jobs/{job_id}/match", response_class=HTMLResponse)
    async def match_job(request: Request, job_id: int):
        """Show a non-persistent, local deterministic match for one job."""
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        resume_path = form.get("resume_path", [""])[0]
        if allowed_resume_root is None:
            return _detail_response(
                request, job,
                match_error="Set RESUME_DIRECTORY to enable dashboard matching.",
                csrf_token=csrf_token, resume_matching_enabled=False,
                **_application_context(application_repository, job, tailored_resume_root),
                **_outreach_context(outreach_repository, job),
            )
        try:
            if resume_path.strip():
                resolved_resume = _resolve_resume_path(resume_path, allowed_resume_root)
            else:
                resolved_resume = get_active_resume(allowed_resume_root)
                if resolved_resume is None:
                    raise ValueError("Upload or choose a resume before calculating a match.")
            profile = parse_resume(resolved_resume)
            result = match_resume_to_job(profile, job)
        except (OSError, ValueError) as error:
            return _detail_response(
                request, job, match_error=f"Match unavailable: {error}",
                csrf_token=csrf_token, resume_matching_enabled=True,
                **_application_context(application_repository, job, tailored_resume_root),
                **_outreach_context(outreach_repository, job),
            )
        proposal_token = secrets.token_urlsafe(32)
        proposal_sessions[proposal_token] = (
            time.monotonic(), job_id, resolved_resume,
            _proposal_fingerprint(
                resolved_resume, job, build_tailoring_proposal(profile, job, result)
            ),
        )
        _expire_proposal_sessions(proposal_sessions)
        return _detail_response(
            request,
            job,
            match_result=result,
            tailoring_proposal=build_tailoring_proposal(profile, job, result),
            proposal_token=proposal_token,
            csrf_token=csrf_token,
            resume_matching_enabled=True,
            **_application_context(application_repository, job, tailored_resume_root),
            **_outreach_context(outreach_repository, job),
        )

    @app.post("/jobs/{job_id}/tailor", response_class=HTMLResponse)
    async def tailor_job_resume(request: Request, job_id: int):
        """Create a separate tailored DOCX only after an explicit local approval."""
        job = _get_job_or_404(repository, job_id)
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        _validate_csrf(form, csrf_token)
        if allowed_resume_root is None or tailored_resume_root is None:
            return _detail_response(
                request,
                job,
                tailoring_error="Set RESUME_DIRECTORY to enable tailored resume generation.",
                csrf_token=csrf_token,
                resume_matching_enabled=False,
                **_application_context(application_repository, job, tailored_resume_root),
                **_outreach_context(outreach_repository, job),
            )
        _expire_proposal_sessions(proposal_sessions)
        proposal_token = form.get("proposal_token", [""])[0]
        session = proposal_sessions.get(proposal_token)
        if session is None or session[1] != job_id or time.monotonic() - session[0] > 1800:
            return _detail_response(
                request, job,
                tailoring_error="The tailoring preview expired. Calculate the match again.",
                csrf_token=csrf_token,
                resume_matching_enabled=True,
                **_application_context(application_repository, job, tailored_resume_root),
                **_outreach_context(outreach_repository, job),
            )
        approved_change_ids = tuple(dict.fromkeys(form.get("approved_change_id", [])))
        try:
            resolved_resume = _resolve_resume_path(str(session[2]), allowed_resume_root)
            profile = parse_resume(resolved_resume)
            match = match_resume_to_job(profile, job)
            proposal = build_tailoring_proposal(profile, job, match)
            if _proposal_fingerprint(resolved_resume, job, proposal) != session[3]:
                raise PermissionError(
                    "The resume or job changed after preview. Calculate the match again."
                )
            allowed_ids = {change.id for change in proposal.changes}
            if not approved_change_ids or not set(approved_change_ids) <= allowed_ids:
                raise PermissionError("Select only changes shown in the current preview.")
            artifacts = create_resume_artifacts(
                profile, job, match, tailored_resume_root,
                approved=True,
                approved_change_ids=approved_change_ids,
            )
            proposal_sessions.pop(proposal_token, None)
        except (OSError, ValueError, PermissionError) as error:
            return _detail_response(
                request,
                job,
                tailoring_error=f"Tailored resume unavailable: {error}",
                csrf_token=csrf_token,
                resume_matching_enabled=True,
                **_application_context(application_repository, job, tailored_resume_root),
                **_outreach_context(outreach_repository, job),
            )
        return _detail_response(
            request,
            job,
            tailored_resume_names=(artifacts.docx_path.name, artifacts.pdf_path.name),
            csrf_token=csrf_token,
            resume_matching_enabled=True,
            **_application_context(application_repository, job, tailored_resume_root),
            **_outreach_context(outreach_repository, job),
        )

    return app


def _application_response(
    request: Request,
    job: JobPosting,
    application_repository: ApplicationRepository,
    csrf_token: str,
    tailored_resume_root: Path | None,
    application_error: str | None = None,
    **context: object,
):
    return templates.TemplateResponse(
        request,
        "application_packages.html",
        {
            "job": job,
            "csrf_token": csrf_token,
            "application_error": application_error,
            **_application_context(application_repository, job, tailored_resume_root),
            **context,
        },
    )


def _linkedin_people_url(job: JobPosting) -> str:
    from src.web.linkedin_people import linkedin_people_url
    return linkedin_people_url(job)


def _external_job_link(value: str) -> str | None:
    try:
        parts = urlsplit(value)
        if parts.scheme in ("https", "http") and parts.hostname and parts.username is None:
            return value
    except ValueError:
        pass
    return None


def _detail_response(request: Request, job: JobPosting, **context: object):
    saved_contacts = context.pop("saved_outreach_contacts", ())
    people = _contact_results(request, job, saved_contacts)
    extracted_requirements = _description_requirements(job.description) if not job.requirements.strip() else {}
    if not job.requirements.strip() and not extracted_requirements:
        extracted_requirements = _prose_requirements(job.description)
    contact_search_url = _linkedin_people_url(job)
    match = context.get('match_result')
    match_supported = bool(match and match.job_skills and len(job.description.strip()) >= 150
                           and (job.requirements.strip() or extracted_requirements))
    role_summary = _summarize_role(job) or _source_role_preview(job)
    role_duties = _role_list_items(job.description)
    # Ignore punctuation and whitespace, but retain any additional source words.
    normalize = lambda text: re.sub(r'[^\w+#]+', ' ', text.casefold()).strip()
    if role_duties and normalize(role_summary) == normalize(' '.join(role_duties)):
        role_summary = ''
    requirement_highlights = []
    remaining = 560 - len(role_summary)
    seen = set()
    for line in extracted_requirements.get("required", ()) or _clean_captured_lines(job.requirements, job):
        line = " ".join(line.split())
        key = line.casefold().rstrip(".")
        if not key or len(line) > min(remaining, 160) or key in role_summary.casefold() or key in seen:
            continue
        requirement_highlights.append(line)
        seen.add(key)
        remaining -= len(line) + 3
        if len(requirement_highlights) == 2:
            break
    return templates.TemplateResponse(
        request,
        "job_detail.html",
        {
            "job": job,
            "contact_cards": people.cards,
            "contact_state": people.state,
            "contact_search_url": contact_search_url,
            "match_supported": match_supported,
            "statuses": JOB_STATUSES,
            "desktop_triage": request.app.state.desktop_triage,
            "desktop_apply_preview": request.app.state.desktop_apply_preview,
            "desktop_apply_workflow": request.app.state.desktop_apply_workflow,
            "real_apply": request.app.state.real_apply is not None,
            "desktop_apply_record": (request.app.state.desktop_apply_workflow.latest(job)
                                     if request.app.state.desktop_apply_workflow is not None else None),
            "posting_preview": (summarize_posting(job.description, job.requirements)
                                if request.app.state.desktop_triage else None),
            "triage_labels": request.app.state.desktop_triage_labels,
            "triage_stage": (request.app.state.desktop_triage_stage(job)
                             if request.app.state.desktop_triage else None),
            "company_logos": COMPANY_LOGOS,
            "role_summary": role_summary,
            "role_duties": role_duties,
            "requirement_highlights": requirement_highlights,
            **context,
        },
    )


def _contact_results(request: Request, job: JobPosting, saved_contacts=()) -> ContactResults:
    # Legacy trusted evidence hook is retained; it is not an automatic discoverer.
    evidence = request.app.state.reviewed_contact_evidence
    try:
        if evidence is not None:
            cards = contact_cards(job, saved_contacts, evidence(job))
            return ContactResults(cards, "ready" if cards else "empty")
        source = request.app.state.contact_source
        return source.for_job(job) if source is not None else ContactResults()
    except Exception:
        # Never leak provider exceptions, profile data or local paths into HTML.
        return ContactResults(state="unavailable")


def _clean_captured_lines(text: str, job: JobPosting) -> list[str]:
    """Remove obvious career-site chrome while preserving captured job facts."""
    ignored = {
        "skip to main content",
        "amazon jobs home page",
        "my career",
        "apply now",
        "description",
        "requirements",
        "basic qualifications",
        "preferred qualifications",
        job.title.casefold().strip(),
    }
    cleaned: list[str] = []
    for raw_line in text.splitlines():
        line = re.sub(r"^(?:[•*-]\s+)", "", raw_line.strip()).strip()
        key = line.casefold()
        if not line or key in ignored or re.fullmatch(r"job id:\s*[\w-]+", key):
            continue
        if cleaned and cleaned[-1].casefold() == key:
            continue
        cleaned.append(line)
    return cleaned


# Extract duties verbatim; qualifiers remain attached to the original sentence.
_ROLE_DUTY = re.compile(
    r"^(?:(?:in this (?:role|position)|as (?:an?|our) [^,.:;]{1,80}),\s*)?"
    r"(?:(?:you(?:'ll|’ll| will| are)?|the (?:intern|student|engineer) will|"
    r"the (?:role|position) is)\s+)?"
    r"(?:(?:be )?responsible for\s+)?"
    r"(?:build(?:ing)?|design(?:ing)?|develop(?:ing)?|implement(?:ing)?|"
    r"maintain(?:ing)?|writ(?:e|ing)|test(?:ing)?|debug(?:ging)?|automat(?:e|ing)|"
    r"integrat(?:e|ing)|deploy(?:ing)?|operat(?:e|ing)|monitor(?:ing)?|support(?:ing)?|"
    r"analyz(?:e|ing)|collaborat(?:e|ing)|investigat(?:e|ing)|improv(?:e|ing)|"
    r"work(?:ing)? (?:on|with))\b",
    re.IGNORECASE,
)
_ROLE_ABBREVIATION = re.compile(
    r"(?:\b(?:e\.g|i\.e|B\.Sc|M\.Sc|Ph\.D|Dr|Mr|Ms)|\b[A-Z])\.$",
    re.IGNORECASE,
)
_ROLE_DANGLING = re.compile(
    r"\b(?:with|for|and|or|to|of|using|by|that|when|if|unless|except|because|"
    r"provided|as|until|during|in|from|after|before|while|the|a|an|"
    r"will|would|can|could|may|might|must|should|shall)[.!?]?$", re.I,
)
_ROLE_MARKETING_OBJECT = re.compile(
    r"(?:(?:your|our|their|own)\s+(?:career|future|skills?|experience|knowledge)\b|"
    r"(?:(?:a|the)\s+)?(?:career|future|skills?|experience|knowledge)"
    r"(?=\s+(?:with|at|in|through|by)\b|[.!?]?$))", re.I,
)
_ROLE_LIST_HEADING = re.compile(
    r"^(?:what you(?:'|’)ll be doing|what you will be doing|what you(?:'|’)ll do|"
    r"what you will do|responsibilities|your responsibilities|your impact|day.to.day)\s*:?$",
    re.I,
)
_ROLE_LIST_SCOPE = re.compile(
    r"\b(?:only|never|unless|except|provided that|as long as|subject to|"
    r"exclusively|solely|without|prohibited|(?:limited|restricted) to|"
    r"requires? (?:a |prior |separate )?approval|(?:do|must|may|can|should) not)\b", re.I,
)


def _role_sentences(line: str) -> list[str]:
    """Split plain prose regardless of case, retaining common abbreviations."""
    sentences: list[str] = []
    start = 0
    for boundary in re.finditer(r"(?<=[.!?])\s+(?=\S)", line):
        if _ROLE_ABBREVIATION.search(line[start:boundary.start()]):
            continue
        sentences.append(line[start:boundary.start()])
        start = boundary.end()
    sentences.append(line[start:])
    return sentences


# Only explicit headings delimit sections; unknown headings terminate extraction.
_SECTION_HEADINGS = {
    "role": r"(?:about the role|role overview|the role|job overview)",
    "duties": r"(?:responsibilities|what you(?:'|’)ll do|what you will do|how you(?:'|’)ll make an impact)",
    "required": r"(?:(?:minimum|basic|required)\s+)?(?:requirements|qualifications)|what you(?:'|’)ll need|what you will need|what we(?:'|’)re looking for|what we are looking for|what we need to see|to thrive in this role,? you(?:'|’)ll need",
    "preferred": r"(?:preferred qualifications|preferred requirements|nice to have|bonus points if you have)",
    "other": r"(?:why .+|about (?!the role).+|equal opportunity|benefits|who we are)",
}

def _description_sections(description: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    intro: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current = intro
    for raw in description.splitlines():
        line = raw.strip()
        if not line:
            continue
        heading = line.rstrip(":?").strip()
        kind = next((name for name, pattern in _SECTION_HEADINGS.items()
                     if re.fullmatch(pattern, heading, re.I)), None)
        # Unknown standalone headings end, rather than leak into, a section.
        if kind is None and (line.endswith(":") or line.endswith("?")) and len(line) < 100:
            kind = "other"
        if kind:
            current = []
            sections.append((kind, current))
        else:
            current.append(line)
    return intro, sections


def _description_requirements(description: str) -> dict[str, list[str]]:
    _, sections = _description_sections(description)
    result: dict[str, list[str]] = {}
    for kind, lines in sections:
        if kind in {"required", "preferred"} and lines:
            result.setdefault(kind, []).extend(re.sub(r"^[•*-]\s+", "", line) for line in lines)
    return result


def _prose_requirements(description: str) -> dict[str, list[str]]:
    """Use only explicit candidate requirements, without rewriting the source."""
    found = []
    for line in description.splitlines():
        for sentence in _role_sentences(line.strip()):
            sentence = sentence.strip()
            if (len(sentence) <= 320 and re.search(r'\b(?:you must|must have|we require)\b', sentence, re.I)
                    and not re.search(r'\b(?:preferred|nice to have|not required)\b', sentence, re.I)
                    and sentence not in found):
                found.append(sentence)
    return {'required': found[:7]} if found else {}


def _source_role_preview(job: JobPosting) -> str:
    """Show a whole source paragraph, preserving adjacent qualifications."""
    # A blank-separated paragraph inside an explicit list is not independent
    # of the rest of the list. Leave the entire block to the list validator.
    lines = job.description.splitlines()
    end = next((i for i, line in enumerate(lines) if _ROLE_LIST_HEADING.fullmatch(line.strip())), len(lines))
    for paragraph in re.split(r'\n\s*\n', '\n'.join(lines[:end])):
        paragraph = ' '.join(line.strip() for line in paragraph.splitlines()).strip()
        sentences = _role_sentences(paragraph)
        if (len(paragraph) <= 850 and 1 <= len(sentences) <= 3
                and all(s.endswith(('.', '!', '?')) for s in sentences)
                and any(_ROLE_DUTY.match(s) for s in sentences)
                and not re.search(r'\b(?:requirements|qualifications|must have|you must|experience preferred)\b', paragraph, re.I)):
            return paragraph
    return ''


def _role_list_duty(line: str) -> bool:
    action = (_ROLE_DUTY.match(line)
              or re.match(r'^review\b', line, re.I)
              or re.match(r'^report\s+(?=(?:bugs?|defects?|issues?|errors?|findings?)\b)', line, re.I)
              or re.match(r'^perform\s+(?=(?:[\w-]+\s+){0,3}test(?:s|ing)\b)', line, re.I))
    return bool(18 <= len(line) <= 200 and action
        and not _ROLE_MARKETING_OBJECT.match(line[action.end():].strip())
        and not _ROLE_DANGLING.search(line)
        and not re.search(r'(?:\.\.\.|…|[,;:])$', line)
        and not re.search(r'\b(?:equal opportunity|benefits|qualifications)\b', line, re.I))


def _role_list_items(description: str) -> list[str]:
    """Return the complete validated source list, never a selected subset."""
    lines = [line.strip() for line in description.splitlines() if line.strip()]

    for index, line in enumerate(lines):
        if not _ROLE_LIST_HEADING.fullmatch(line):
            continue
        start = index + 1
        group = []
        end = start
        while end < len(lines):
            duty = re.sub(r'^[•*\-]\s+', '', lines[end])
            qualifier = (group and _ROLE_LIST_SCOPE.search(duty)
                         and re.match(r'^(?:(?:these|those|this|that|they|it)\b|'
                                      r'(?:only|never)\s+(?:use|access|operate|deploy|test|run|work)\b)', duty, re.I)
                         and not re.search(r'\b(?:candidates?|applicants?|students?|degrees?|b\.?sc|m\.?sc)\b', duty, re.I)
                         and not _ROLE_MARKETING_OBJECT.search(duty)
                         and duty.endswith(('.', '!', '?'))
                         and not _ROLE_DANGLING.search(duty)
                         and not duty.endswith(('...', '…'))
                         and not re.search(r'\b(?:equal opportunity|benefits|qualifications)\b', duty, re.I)
                         and len(duty) <= 200)
            if not _role_list_duty(duty) and not qualifier:
                break
            group.append(duty)
            end += 1
        # Do not detach a continuation or restrictive sentence from the list.
        next_line = lines[end].strip().rstrip(':?') if end < len(lines) else ''
        if next_line and not any(re.fullmatch(pattern, next_line, re.I) for pattern in _SECTION_HEADINGS.values()):
            continue
        if len(group) < 2:
            continue
        return group
    return []


def _role_list_preview(description: str) -> str:
    """Compatibility helper; presentation alone controls the compact view."""
    return ' · '.join(_role_list_items(description))


def _section_role_preview(job: JobPosting) -> str:
    intro, sections = _description_sections(job.description)
    # A known heading provides a reliable boundary for an opening paragraph.
    if not sections:
        return ""
    candidates = [intro[-1]] if intro and len(_role_sentences(intro[-1])) in (2, 3) else []
    candidates += [" ".join(lines) for kind, lines in sections
                   if kind in {"role", "duties"} and len(lines) in (1, 2, 3)]
    for candidate in candidates:
        result = _summarize_role(job, _text=candidate)
        if result:
            return result
    return ""


def _summarize_role(job: JobPosting, *, _text: str | None = None) -> str:
    """Return a source passage when its local context fits; otherwise fail closed."""
    if _text is None:
        preview = _section_role_preview(job)
        if preview:
            return preview
    filler = {"the", "a", "an", "and", "or", "with", "for", "to", "on", "of",
              "our", "your", "their", "work"}
    lines: list[str] = []
    for line in _clean_captured_lines(job.description if _text is None else _text, job):
        line = re.sub(r"^\d+[.)]\s+", "", " ".join(line.split()))
        if line.casefold().rstrip(":") in {"responsibilities", "about the role", "what you'll do"}:
            continue
        if (
            lines and _ROLE_DUTY.match(lines[-1])
            and not re.search(r"[.!?:]$", lines[-1])
            and not _ROLE_DUTY.match(line)
            and (line[0].islower() or re.search(r"\b(?:with|using|for|and|to)$", lines[-1]))
        ):
            lines[-1] += " " + line
        else:
            lines.append(line)

    sentences = [sentence for line in lines for sentence in _role_sentences(line)]
    if not 2 <= len(sentences) <= 3:
        return ""
    if any(len(sentence) > 420 for sentence in sentences):
        return ""

    duty_count = 0
    for sentence in sentences:
        # Terminal connectors and modals leave an open grammatical dependency,
        # even if the captured source already includes punctuation.
        if _ROLE_DANGLING.search(sentence):
            return ""
        duty = _ROLE_DUTY.match(sentence)
        if not duty:
            # Unknown unterminated prose may be a truncated restriction.
            if sentence[-1] not in ".!?":
                return ""
            continue
        responsibility = sentence[duty.end():].strip()
        if _ROLE_MARKETING_OBJECT.match(responsibility):
            return ""
        objects = re.findall(r"[\w+#]+", responsibility)
        if not any(
            len(word) >= 2 and word.casefold() not in filler
            and not _ROLE_DUTY.fullmatch(word) for word in objects
        ):
            return ""
        duty_count += 1

    # Keep unsupported fragments out too; do not turn a heading into a sentence.
    if duty_count < 2 or any(
        len(re.findall(r"[\w+#]+", sentence)) < 2 for sentence in sentences
    ):
        return ""
    summary = " ".join(text if text[-1] in ".!?" else text + "." for text in sentences)
    return summary if len(summary) <= 850 else ""


def _summarize_captured_lines(
    text: str,
    job: JobPosting,
    *,
    keywords: tuple[str, ...],
    limit: int,
) -> list[str]:
    """Select a short, source-faithful set of high-signal display sentences."""
    candidates: list[str] = []
    for line in _clean_captured_lines(text, job):
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])|\s*[•;]\s*", line)
        for part in parts:
            sentence = re.sub(r"\s+", " ", part).strip()
            if len(sentence) < 3 or not re.search(r"[A-Za-z0-9]", sentence):
                continue
            if len(sentence) > 320:
                continue
            if sentence.casefold() not in {item.casefold() for item in candidates}:
                candidates.append(sentence)

    scored = sorted(
        enumerate(candidates),
        key=lambda item: (
            -sum(keyword in item[1].casefold() for keyword in keywords),
            item[0],
        ),
    )[:limit]
    return [candidates[index] for index, _ in sorted(scored)]


def _validate_csrf(form: dict[str, list[str]], expected: str) -> None:
    if not secrets.compare_digest(form.get("csrf_token", [""])[0], expected):
        raise HTTPException(status_code=403, detail="Invalid form token")


def _resolve_resume_path(resume_path: str, allowed_resume_root: Path) -> Path:
    if not resume_path.strip():
        raise ValueError("Enter a local resume path.")
    resolved_resume = Path(resume_path).resolve()
    if resolved_resume != allowed_resume_root and allowed_resume_root not in resolved_resume.parents:
        raise ValueError("Resume path must be inside RESUME_DIRECTORY.")
    return resolved_resume


def _expire_proposal_sessions(
    sessions: dict[str, tuple[float, int, Path, str]], max_age_seconds: int = 1800
) -> None:
    cutoff = time.monotonic() - max_age_seconds
    for token in [token for token, value in sessions.items() if value[0] < cutoff]:
        sessions.pop(token, None)


def _expire_application_sessions(
    sessions: dict[str, tuple[float, int, ApplicationPackagePreview]],
    max_age_seconds: int = 1800,
) -> None:
    cutoff = time.monotonic() - max_age_seconds
    for token in [token for token, value in sessions.items() if value[0] < cutoff]:
        sessions.pop(token, None)


def _proposal_fingerprint(resume_path: Path, job: JobPosting, proposal) -> str:
    payload = {
        "resume_sha256": hashlib.sha256(resume_path.read_bytes()).hexdigest(),
        "job": [
            job.title, job.company, job.location, job.description,
            job.requirements, job.job_url,
        ],
        "scores": [proposal.before_score, proposal.after_score],
        "changes": [
            [change.id, change.original, change.proposed, change.evidence, change.score_delta]
            for change in proposal.changes
        ],
    }
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _outreach_fingerprint(job: JobPosting, contact: OutreachContact, body: str) -> str:
    payload = [job.id, job.title, job.company, job.job_url, contact.id,
               contact.display_name, contact.role_title, contact.company,
               contact.profile_url, body]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def _expire_outreach_sessions(sessions: dict[str, tuple[float, int, int, str]]) -> None:
    cutoff = time.monotonic() - 1800
    for token in [key for key, value in sessions.items() if value[0] < cutoff]:
        sessions.pop(token, None)


def _expire_outreach_approval_sessions(
    sessions: dict[str, tuple[float, int, int, str, str, str]]
) -> None:
    cutoff = time.monotonic() - 1800
    for token in [key for key, value in sessions.items() if value[0] < cutoff]:
        sessions.pop(token, None)


def _outreach_context(repository: OutreachRepository, job: JobPosting) -> dict[str, object]:
    return {"saved_outreach_contacts": repository.list_contacts_for_job(job.id)}


def _application_context(
    repository: ApplicationRepository,
    job: JobPosting,
    tailored_resume_root: Path | None,
) -> dict[str, object]:
    return {
        "application_enabled": tailored_resume_root is not None,
        "application_profile": repository.get_profile(),
        "application_packages": repository.list_packages_for_job(job.id, job.job_url),
        "application_resume_pairs": discover_resume_pairs(tailored_resume_root),
    }


def _get_job_or_404(repository, job_id: int) -> JobPosting:
    job = repository.get_by_id(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _filter_jobs(
    jobs: list[JobPosting], *, status_filter: str | tuple[str, ...], company: str, query: str,
    relevance: str,
    candidate_eligible_ids: set[int] | None = None,
) -> list[JobPosting]:
    selected = {status_filter} if isinstance(status_filter, str) else set(status_filter)
    selected.discard("all")
    company_key = company.casefold().strip()
    query_key = query.casefold().strip()
    return [
        job
        for job in jobs
        if (
            relevance == "all"
            or (
                job.is_relevant
                and (
                    relevance == 'possible'
                    or candidate_eligible_ids is None
                    or job.id in candidate_eligible_ids
                )
            )
        )
        and (job.status in selected if selected else job.status != "ignored")
        and (not company_key or job.company.casefold() == company_key)
        and (
            not query_key
            or query_key in " ".join((job.title, job.company, job.location)).casefold()
        )
    ]


def __getattr__(name):
    # Importing the factory from the cloud entry point must not create local
    # databases or inspect resumes. Preserve the desktop Uvicorn app target.
    if name == "app":
        instance = create_app(
            resume_directory=os.getenv("RESUME_DIRECTORY"), strict_student_default=True,
            enable_configured_apply=os.getenv("AJOB_REAL_APPLY") == "1",
            enable_manual_apply=os.getenv("AJOB_MANUAL_APPLY") == "1"
        )
        globals()[name] = instance
        return instance
    raise AttributeError(name)
