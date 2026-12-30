"""Private AJob job browser. Optional writes are status and manual view preferences."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import hmac
import json
import secrets
from time import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from src.location.commute import classify_job_location, resolve_job_destination
from src.web.mobile_match_policy import MobileMatchPolicy
from src.matching.stage_a_decisions import enabled as stage_a_enabled, reason as stage_a_reason
from src.web.mobile_job_summary import summarize_mobile_job
from src.web.mobile_manual_views import MANUAL_VIEWS, ManualViews
from src.models import JOB_STATUSES
from src.web.mobile_shared_triage import STAGES, SharedTriage
from src.web.mobile_notes import MobileNotes
from src.storage.dismissal_reasons import REASONS, record_reason
from src.web.source_health import load_source_health
from src.web.local_job_import import LocalJobs, SOURCE as MANUAL_JOB_SOURCE
from src.web.local_job_import_routes import import_job
from src.web.linkedin_people import linkedin_people_url

_WEB = Path(__file__).resolve().parent
_TEMPLATES = Environment(
    loader=FileSystemLoader(_WEB / "templates"), autoescape=select_autoescape(["html"])
)
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"{_DNS_LABEL}\.{_DNS_LABEL}\.ts\.net", re.ASCII)
_LOGIN = re.compile(r"[^\s,;@\x00-\x20\x7f]{1,128}@[^\s,;@\x00-\x20\x7f]{1,128}", re.ASCII)
_JOB_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}", re.ASCII)
_STATUS_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}/status", re.ASCII)
_VIEW_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}/view", re.ASCII)
_NOTE_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}/personal-note", re.ASCII)
_STATUS_FORM_BYTES = 512
_PREVIEW_APPLY_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}/apply-preview/(generate|confirm|milestone)", re.ASCII)
_REAL_APPLY_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}/apply/(resume|generate|confirm|milestone)", re.ASCII)
_REAL_PDF_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}/apply/pdf/[0-9a-f]{32}", re.ASCII)
_PREVIEW_PDF_PATH = re.compile(r"/jobs/[1-9][0-9]{0,17}/apply-preview/pdf/[0-9a-f]{32}", re.ASCII)
_PREVIEW_ASSETS = {"/mobile-apply-preview.css": ("mobile-apply-preview.css", "text/css"),
                   "/mobile-apply-preview.js": ("mobile-apply-preview.js", "application/javascript"),
                   "/manual-apply.js": ("manual-apply.js", "application/javascript"), "/manual-apply.css": ("manual-apply.css", "text/css")}
_ASSETS = {
    "/manifest.webmanifest": ("mobile-manifest.webmanifest", "application/manifest+json"),
    "/app.css": ("mobile.css", "text/css"),
    "/add-job.css": ("add_job.css", "text/css"),
    "/add-job.js": ("add_job.js", "application/javascript"),
    "/app-theme.js": ("mobile_theme.js", "application/javascript"),
    "/icon-180.png": ("icons/ajob-180.png", "image/png"),
    "/icon-192.png": ("icons/ajob-192.png", "image/png"),
    "/icon-512.png": ("icons/ajob-512.png", "image/png"),
}
_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; manifest-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
}
_PAGE_SIZE = 25
_STATUS_ORDER = {"applied": 0, "new": 1, "reviewed": 2}


@dataclass(frozen=True, slots=True)
class MobileAccess:
    host: str
    owner_login: str

    def __post_init__(self):
        if not _HOST.fullmatch(self.host) or not _LOGIN.fullmatch(self.owner_login):
            raise ValueError("Configure one exact Tailscale DNS name and one authorized login.")
        if not self.owner_login.isascii():
            raise ValueError("The authorized login must use its ASCII account identifier.")


class _Boundary:
    """Trust only the direct loopback peer and Tailscale Serve's sanitized identity."""

    def __init__(self, app, access, *, status_enabled=False, manual_views_enabled=False, notes_enabled=False,
                 add_job_enabled=False, apply_preview_enabled=False, real_apply_enabled=False):
        self.app = app
        self.host = access.host.encode("ascii")
        self.login = access.owner_login.encode("ascii")
        self.status_enabled = status_enabled
        self.manual_views_enabled = manual_views_enabled
        self.notes_enabled = notes_enabled
        self.add_job_enabled = add_job_enabled
        self.apply_preview_enabled = apply_preview_enabled
        self.real_apply_enabled = real_apply_enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})

        async def secure_send(event):
            if event["type"] == "http.response.start":
                event["headers"] = [*event.get("headers", []), *(
                    (name.lower().encode("ascii"), value.encode("ascii"))
                    for name, value in _SECURITY_HEADERS.items()
                    if not (name == "Referrer-Policy" and (self.status_enabled or self.manual_views_enabled)
                            and any(k.lower() == b"referrer-policy" for k, _ in event.get("headers", [])))
                )]
            await send(event)

        client = scope.get("client")
        headers = scope.get("headers", [])
        hosts = [value.lower() for name, value in headers if name.lower() == b"host"]
        identities = [value for name, value in headers if name.lower() == b"tailscale-user-login"]
        # Serve overwrites this one transport marker from the incoming TLS state;
        # it cannot supply host or identity. Never trust a generic proxy chain.
        protocols = [value for name, value in headers if name.lower() == b"x-forwarded-proto"]
        funneled = any(name.lower() == b"tailscale-funnel-request" for name, _ in headers)
        if (not client or client[0] != "127.0.0.1" or hosts != [self.host]
                or identities != [self.login] or protocols != [b"https"] or funneled):
            return await PlainTextResponse("Forbidden", status_code=403)(scope, receive, secure_send)
        path = scope["path"]
        status_path = self.status_enabled and _STATUS_PATH.fullmatch(path)
        manual_view_path = self.manual_views_enabled and _VIEW_PATH.fullmatch(path)
        note_path = self.notes_enabled and _NOTE_PATH.fullmatch(path)
        add_job_path = self.add_job_enabled and path == "/jobs/import"
        preview_post = self.apply_preview_enabled and _PREVIEW_APPLY_PATH.fullmatch(path)
        preview_read = self.apply_preview_enabled and (_PREVIEW_PDF_PATH.fullmatch(path) or path in _PREVIEW_ASSETS)
        real_post = self.real_apply_enabled and _REAL_APPLY_PATH.fullmatch(path)
        real_read = self.real_apply_enabled and (_REAL_PDF_PATH.fullmatch(path) or path in _PREVIEW_ASSETS)
        if (path != "/" and path not in _ASSETS and not _JOB_PATH.fullmatch(path) and not status_path
                and not manual_view_path and not note_path and not add_job_path and not preview_post and not preview_read and not real_post and not real_read):
            return await PlainTextResponse("Not found", status_code=404)(scope, receive, secure_send)
        # Reject alternate URL encodings rather than accidentally routing a broader path.
        canonical_path = path.encode("ascii")
        if scope.get("raw_path", canonical_path) != canonical_path:
            return await PlainTextResponse("Not found", status_code=404)(scope, receive, secure_send)
        allowed = {"GET", "POST"} if note_path else {"POST"} if status_path or manual_view_path or add_job_path or preview_post or real_post else {"GET", "HEAD"}
        if scope["method"] not in allowed:
            return await PlainTextResponse("Method not allowed", status_code=405,
                                           headers={"Allow": ", ".join(sorted(allowed))})(scope, receive, secure_send)
        return await self.app(scope, receive, secure_send)


def _safe_employer_link(value: str) -> str:
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if (url.scheme in {"http", "https"} and url.hostname and not url.username
            and not url.password and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            and "\\" not in value):
        return value
    return ""


def create_mobile_app(jobs, access: MobileAccess, *, profile=None, status_writer=None, manual_views_path=None,
                      shared_triage_path=None, notes_path=None, source_health_path=None, source_health_postgres=None,
                      manual_import_path=None, apply_preview=None, real_apply=None):
    """Private receiver; notes are opt-in for the installed owner workspace."""
    from src.web.real_apply import RealApplyAdapter
    if real_apply is not None and (not isinstance(real_apply, RealApplyAdapter) or apply_preview is not None or status_writer is None):
        raise ValueError("Real Apply requires owner status writer and cannot use preview")
    workflow = real_apply or apply_preview
    if apply_preview is not None:
        # Only an explicit synthetic fixture and fixed dummy identity can use
        # this feature. No runtime environment switch or real repository path.
        from src.web.desktop_apply_preview import DesktopApplyPreview
        from src.web.mobile_apply_preview import PREVIEW_HOST, PREVIEW_OWNER
        from src.resume.resume_parser import parse_resume_text
        if (not isinstance(apply_preview, DesktopApplyPreview) or jobs is not apply_preview.repository
                or access != MobileAccess(PREVIEW_HOST, PREVIEW_OWNER)
                or any(arg is not None for arg in (profile, status_writer, manual_views_path, shared_triage_path,
                                                   notes_path, source_health_path, source_health_postgres,
                                                   manual_import_path))):
            raise ValueError("Apply preview requires isolated synthetic storage")
        profile = parse_resume_text("Synthetic Student\nSKILLS\nPython, C, SystemVerilog\nEDUCATION\nB.Sc. Software Engineering (in progress)")
        shared_triage_path = apply_preview.root / "desktop_job_triage.db"
        notes_path = apply_preview.root / "notes.db"
        from src.storage.personal_notes_repository import PersonalNotesRepository
        PersonalNotesRepository(notes_path).initialize()
        source_health_path = apply_preview.root / "no-source-health.json"

        def status_writer(job_id, target, expected):
            job = jobs.get_by_id(job_id)
            return bool(job is not None and apply_preview.supports(job)
                        and jobs.update_status(job_id, target, expected_status=expected))
    manual_jobs = LocalJobs(jobs, manual_import_path) if manual_import_path is not None and status_writer and shared_triage_path else None
    add_job_token = secrets.token_urlsafe(32) if manual_jobs else None
    if manual_jobs:
        jobs = manual_jobs
        status_writer = manual_jobs.status_writer(status_writer)
        if getattr(real_apply, "manual_only", False):
            from src.applications.manual_apply import ManualSnapshot
            canonical_read = real_apply.read_job
            canonical_cas = real_apply.compare_and_set
            def read_overlay(job_id):
                if job_id <= 4_000_000_000_000:
                    return canonical_read(job_id)
                job = manual_jobs.get_current(job_id)
                return ManualSnapshot.from_job(job) if job is not None else None
            real_apply.read_job = read_overlay
            real_apply.compare_and_set = manual_jobs.status_writer(canonical_cas)

    if real_apply is not None:
        legacy_writer = status_writer

        def status_writer(job_id, target, expected):
            # Mutation gates must not inspect an earlier read-only snapshot.
            job = getattr(jobs, "get_current", jobs.get_by_id)(job_id)
            if job is None or job.status != expected or target == "applied":
                return False
            if not real_apply.supports(job):
                if getattr(real_apply, "manual_only", False):
                    return False
                return bool(job.source == MANUAL_JOB_SOURCE and legacy_writer(job_id, target, expected))
            return real_apply.transition(job, target)

    async def add_job_post(request):
        return await import_job(request, manual_jobs, add_job_token, f"https://{access.host}")

    notes = MobileNotes(notes_path) if notes_path is not None else None
    notes_key = secrets.token_bytes(32) if notes else None
    policy = MobileMatchPolicy(profile)
    # Immutable location-label classification alone; no job, status, score,
    # notes or personal data cached. Unknown/changed labels use current text.
    classify_destination = lru_cache(maxsize=512)(classify_job_location)
    status_enabled = status_writer is not None
    status_key = secrets.token_bytes(32) if status_enabled else None

    manual_views = ManualViews(manual_views_path) if manual_views_path is not None else None
    shared = SharedTriage(shared_triage_path) if shared_triage_path is not None else None
    reason_log = shared.path.with_name('dismissal_reasons.db') if shared else None
    manual_views_enabled = status_enabled if shared else (manual_views is not None and manual_views.available)

    def legacy_snapshot():
        return manual_views.snapshot() if manual_views is not None and manual_views.available else {}

    def rows_and_choices():
        legacy = legacy_snapshot()
        return legacy, shared.choices(legacy) if shared else {}

    def pick_stage(job, place, legacy, choices):
        if job.status in ("reviewed", "applied"):
            return job.status, None
        if job.status != "new":
            return None, None
        if job.id in choices:
            if apply_preview is not None:
                from src.matching.resume_matcher import match_resume_to_job
                return choices[job.id], match_resume_to_job(profile, job).score
            return choices[job.id], None
        old = legacy.get(job.id)
        if old:
            return old if old in ("matches", "possible") else None, None
        if manual_jobs and job.source == MANUAL_JOB_SOURCE:
            return "possible", None
        if not place.eligible and not stage_a_enabled():
            return None, None
        verdict = policy.verdict(job)
        return ("matches" if verdict.strict else "possible" if verdict.possible else None), verdict.score
    manual_key = secrets.token_bytes(32) if manual_views_enabled else None

    def manual_view_token(job_id, expected=""):
        payload = f"view:{job_id}:{expected}" if shared else f"view:{job_id}"
        return hmac.digest(manual_key, payload.encode("ascii"), "sha256").hex()

    def undo_digest(job_id, previous, expires):
        data = f"undo-dismiss:{job_id}:{previous}:{expires}".encode("ascii")
        return hmac.digest(manual_key, data, "sha256").hex()

    def status_token(job_id, expected):
        message = f"{job_id}:{expected}".encode("ascii")
        return hmac.digest(status_key, message, "sha256").hex()
    def page(template, **values):
        return Response(_TEMPLATES.get_template(template).render(mobile_apply_preview=apply_preview, mobile_apply_workflow=workflow,
                                                                  real_apply=real_apply is not None,
                                                                 linkedin_people_url=linkedin_people_url,
                                                                 **values), media_type="text/html")

    def home(request):
        if len(request.scope.get("query_string", b"")) > 1500:
            return PlainTextResponse("Invalid filters", status_code=400)
        args = request.query_params
        view = args.get("view", "matches")
        scope = args.get("location", "israel")
        status = args.get("status", "")
        company = args.get("company", "").strip()
        query = args.get("q", "").strip()
        page_number = args.get("page", "1")
        if (any(len(args.getlist(key)) != 1 or key not in {"view", "location", "status", "company", "q", "page"}
                for key in args)
                or view not in ({"all", *STAGES} if shared else {"matches", "possible", "all"}) or scope not in {"israel", "all", "review"}
                or status not in ("", *JOB_STATUSES) or not re.fullmatch(r"[1-9][0-9]{0,4}", page_number)
                or len(query) > 100 or len(company) > 100):
            return PlainTextResponse("Invalid filters", status_code=400)

        try:
            records = jobs.list_current() if shared and hasattr(jobs, "list_current") else jobs.list_all()
            overrides, choices = rows_and_choices()
        except Exception:
            return PlainTextResponse("Job store unavailable", status_code=503)
        job_stages = {}
        matching = []
        company_options = set()
        for job in records:
            destination = resolve_job_destination(job.location, job.description)
            place = classify_destination(destination)
            manual_job = manual_jobs and job.source == MANUAL_JOB_SOURCE
            if (scope == "israel" and not place.eligible and not manual_job
                    or scope == "review" and place.status != "unknown"):
                continue
            company_options.add(job.company)
            if ((status and job.status != status) or (not status and job.status == "ignored")
                    or (company and job.company.casefold() != company.casefold())
                    or (query and query.casefold() not in f"{job.title} {job.company} {destination}".casefold())):
                continue
            if shared:
                if job.status in ("ignored", "rejected"):
                    continue
                try:
                    stage, score = pick_stage(job, place, overrides, choices)
                except Exception:
                    stage, score = None, None
                if stage != (None if view == "all" else view):
                    continue
                job_stages[job.id] = stage
                matching.append((job, destination, score))
                continue
            score = None
            manual_view = overrides.get(job.id)
            if view != "all" and not place.eligible and manual_view != view:
                continue
            if view != "all" and manual_view:
                if view != manual_view:
                    continue
            elif view != "all":
                try:
                    verdict = policy.verdict(job)
                    if not (verdict.strict if view == "matches" else verdict.possible):
                        continue
                    score = verdict.score
                except Exception:
                    continue  # A malformed job cannot become a verified match.
            matching.append((job, destination, score))
        if shared and view == "all":
            matching.sort(key=lambda r: r[0].id or 0, reverse=True)
        else:
            matching.sort(key=lambda r: (_STATUS_ORDER.get(r[0].status, 3), -(r[0].id or 0)))

        selected_page = int(page_number)
        start = (selected_page - 1) * _PAGE_SIZE
        def link(target):
            return '/?' + urlencode(dict(view=view, location=scope, status=status, company=company, q=query, page=target))
        visible = matching[start:start + _PAGE_SIZE]
        visible_ids = [job.id for job, _, _ in visible if isinstance(job.id, int) and 0 < job.id < 10**18]
        try:
            marked_notes = notes.marked(visible_ids) if notes else set()
        except Exception:
            marked_notes = set()
        response = page("mobile.html", results=visible, notes_enabled=notes is not None, marked_notes=marked_notes,
                    add_job_token=add_job_token, add_job_destination="/?view=possible",
                    manual_views_enabled=manual_views_enabled,
                    employer_links={job.id: _safe_employer_link(job.job_url) for job, _, _ in visible},
                    shared_triage=bool(shared), stage_labels=STAGES, job_stages=job_stages,
                    dismissal_reasons=REASONS if reason_log else {},
                    manual_job_views={job_id: choices.get(job_id) or overrides.get(job_id)
                                      for job_id in visible_ids},
                    manual_view_tokens={job.id: manual_view_token(job.id, job.status)
                                        for job, _, _ in visible if job.id in visible_ids}
                    if manual_views_enabled else {},
                    total=len(matching), profile_available=profile is not None or stage_a_enabled(),
                    mobile_apply_tokens={job.id: status_token(job.id, job.status) for job, _, _ in visible}
                    if workflow is not None else {},
                    mobile_apply_records={job.id: workflow.latest(job) for job, _, _ in visible}
                    if workflow is not None else {},
                    stage_a_reason=stage_a_reason if stage_a_enabled() or apply_preview is not None else None,
                    source_health=load_source_health(source_health_path, postgres=source_health_postgres),
                    view=view, location=scope, status=status, company=company, q=query,
                    companies=sorted(company_options, key=str.casefold), statuses=JOB_STATUSES,
                    previous=link(selected_page - 1) if selected_page > 1 else "",
                    following=link(selected_page + 1) if start + _PAGE_SIZE < len(matching) else "")

        if (manual_views_enabled and visible_ids) or add_job_token:
            response.headers["Referrer-Policy"] = "same-origin"
        return response

    def detail(request):
        try:
            job_id = request.path_params["job_id"]
            job = jobs.get_current(job_id) if shared and hasattr(jobs, "get_current") else jobs.get_by_id(job_id)
            legacy, choices = rows_and_choices()
        except Exception:
            return PlainTextResponse("Job store unavailable", status_code=503)
        if not job:
            return PlainTextResponse("Not found", status_code=404)
        stage = None
        if shared:
            try:
                place = classify_destination(resolve_job_destination(job.location, job.description))
                stage, _ = pick_stage(job, place, legacy, choices)
            except Exception:
                pass
        response = page("mobile_detail.html", job=job, employer_link=_safe_employer_link(job.job_url),
                        shared_triage=bool(shared), stage_labels=STAGES, stage=stage,
                        summary=summarize_mobile_job(job.description, job.requirements),
                        manual_views_enabled=manual_views_enabled,
                        manual_view=legacy.get(job.id, "auto"),
                        manual_view_token=manual_view_token(job.id, job.status) if manual_views_enabled else None,
                        mobile_apply_tokens={job.id: status_token(job.id, job.status)}
                        if workflow is not None else {},
                        mobile_apply_record=workflow.latest(job) if workflow is not None else None,
                        status_enabled=status_enabled, statuses=JOB_STATUSES,
                        status_token=status_token(job.id, job.status) if status_enabled else None,
                        status_saved=status_enabled and request.url.query == "status=saved")
        if status_enabled or manual_views_enabled:
            # Native POSTs use the same-origin referrer policy to preserve a real Origin.
            # External detail links have rel=noreferrer and cross-origin loads get no referrer.
            response.headers["Referrer-Policy"] = "same-origin"
        return response

    async def update_status(request):
        job_id = request.path_params["job_id"]
        if request.headers.getlist("origin") != [f"https://{access.host}"]:
            return PlainTextResponse("Forbidden", status_code=403)
        if request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"]):
            return PlainTextResponse("Forbidden", status_code=403)
        if (request.scope["query_string"] or request.headers.getlist("content-type")
                != ["application/x-www-form-urlencoded"]):
            return PlainTextResponse("Invalid status request", status_code=400)
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > _STATUS_FORM_BYTES:
                    return PlainTextResponse("Request too large", status_code=413)
                body.extend(chunk)
            fields = parse_qsl(body.decode("ascii"), strict_parsing=True,
                                keep_blank_values=True, errors="strict", max_num_fields=3)
        except (ValueError, UnicodeError):
            return PlainTextResponse("Invalid status request", status_code=400)
        data = dict(fields)
        if len(fields) != 3 or set(data) != {"status", "expected", "csrf_token"}:
            return PlainTextResponse("Invalid status request", status_code=400)
        if data["status"] not in (STAGES if shared else JOB_STATUSES) or data["expected"] not in JOB_STATUSES:
            return PlainTextResponse("Invalid status request", status_code=400)
        token = data["csrf_token"]
        if (not re.fullmatch(r"[0-9a-f]{64}", token)
                or not hmac.compare_digest(token, status_token(job_id, data["expected"]))):
            return PlainTextResponse("Forbidden", status_code=403)
        if workflow is not None and data["status"] == "applied":
            return PlainTextResponse("Use the Apply preview confirmation.", status_code=403)
        try:
            if shared:
                changed = await run_in_threadpool(shared.move, job_id, data["status"], data["expected"],
                                                  legacy_snapshot(), status_writer)
            else:
                changed = await run_in_threadpool(status_writer, job_id, data["status"], data["expected"])
        except Exception:
            return PlainTextResponse("Status could not be saved. Try again.", status_code=503)
        if not changed:
            return PlainTextResponse("Job unavailable or status changed elsewhere. Reopen the job and try again.",
                                     status_code=409)
        return RedirectResponse(f"/jobs/{job_id}?status=saved", status_code=303)

    async def update_manual_view(request):
        job_id = request.path_params["job_id"]
        if request.headers.getlist("origin") != [f"https://{access.host}"]:
            return PlainTextResponse("Forbidden", status_code=403)
        if request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"]):
            return PlainTextResponse("Forbidden", status_code=403)
        if (request.scope["query_string"] or request.headers.getlist("content-type")
                != ["application/x-www-form-urlencoded"]):
            return PlainTextResponse("Invalid view request", status_code=400)
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > _STATUS_FORM_BYTES:
                    return PlainTextResponse("Request too large", status_code=413)
                body.extend(chunk)
            fields = parse_qsl(body.decode("ascii"), strict_parsing=True,
                                keep_blank_values=True, errors="strict", max_num_fields=4 if shared else 2)
        except (ValueError, UnicodeError):
            return PlainTextResponse("Invalid view request", status_code=400)
        data = dict(fields)
        required = {"view", "csrf_token", "expected"} if shared else {"view", "csrf_token"}
        reason = data.get("reason")
        if reason is not None:
            if not shared or data.get("view") != "dismiss" or reason not in REASONS:
                return PlainTextResponse("Invalid dismissal reason", status_code=400)
            required.add("reason")
        if (len(fields) != len(required) or set(data) != required
                or data["view"] not in ((*STAGES, "dismiss", "undo-dismiss") if shared else (*MANUAL_VIEWS, "auto"))
                or (shared and data["expected"] not in JOB_STATUSES)):
            return PlainTextResponse("Invalid view request", status_code=400)
        token = data["csrf_token"]
        action = data["view"]
        if workflow is not None and action == "applied":
            return PlainTextResponse("Use the Apply preview confirmation.", status_code=403)
        if shared and action == "undo-dismiss":
            if not re.fullmatch(r"[0-9]{10}:[0-9a-f]{64}", token):
                return PlainTextResponse("Forbidden", status_code=403)
            expires, signature = token.split(":")
            expected = data["expected"]
            if (expected not in ("new", "reviewed", "applied") or int(expires) < time()
                    or not hmac.compare_digest(signature, undo_digest(job_id, expected, expires))):
                return PlainTextResponse("Undo expired. Reopen the dashboard.", status_code=403)
            try:
                changed = await run_in_threadpool(status_writer, job_id, expected, "ignored")
            except Exception:
                return PlainTextResponse("Could not restore the job.", status_code=503)
            if not changed:
                return PlainTextResponse("Status changed elsewhere.", status_code=409)
            return JSONResponse({"view": action, "job_id": job_id})
        if (not re.fullmatch(r"[0-9a-f]{64}", token)
                or not hmac.compare_digest(token, manual_view_token(job_id, data.get("expected", "")))):
            return PlainTextResponse("Forbidden", status_code=403)
        try:
            if shared and action == "dismiss":
                previous = data["expected"]
                if previous not in ("new", "reviewed", "applied"):
                    return PlainTextResponse("Invalid dismissal", status_code=400)
                if not await run_in_threadpool(status_writer, job_id, "ignored", previous):
                    return PlainTextResponse("Status changed elsewhere. Reopen the job.", status_code=409)
                expires = str(int(time()) + 45)
                response = {"view": action, "job_id": job_id,
                            "undo": f"{expires}:{undo_digest(job_id, previous, expires)}"}
                if reason is not None:
                    response["reason_saved"] = await run_in_threadpool(record_reason, reason_log, job_id, "iphone", reason)
                return JSONResponse(response)
            if shared:
                if not await run_in_threadpool(shared.move, job_id, data["view"], data["expected"],
                                               legacy_snapshot(), status_writer):
                    return PlainTextResponse("Status changed elsewhere. Reopen the job.", status_code=409)
            else:
                if not await run_in_threadpool(jobs.get_by_id, job_id):
                    return PlainTextResponse("Not found", status_code=404)
                await run_in_threadpool(manual_views.set, job_id, data["view"])
        except OverflowError:
            return PlainTextResponse("Manual view storage is full. Clear a preference and try again.", status_code=409)
        except Exception:
            return PlainTextResponse("View could not be saved. Try again.", status_code=503)
        return JSONResponse({"view": data["view"], "job_id": job_id})

    def note_token(job_id, note):
        return hmac.digest(notes_key, str(job_id).encode("ascii") + b":" + note.encode("utf-8"), "sha256").hex()

    async def personal_note(request):
        if (request.scope["query_string"] or request.headers.getlist("x-ajob-notes") != ["1"]
                or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"])):
            return PlainTextResponse("Forbidden", status_code=403)
        if request.method == "POST" and request.headers.getlist("origin") != [f"https://{access.host}"]:
            return PlainTextResponse("Forbidden", status_code=403)
        job_id = request.path_params["job_id"]
        try:
            get_job = jobs.get_current if hasattr(jobs, "get_current") else jobs.get_by_id
            if not await run_in_threadpool(get_job, job_id):
                return PlainTextResponse("Not found", status_code=404)
            if request.method == "GET":
                note = await run_in_threadpool(notes.get, job_id)
            else:
                if request.headers.getlist("content-type") != ["application/json"]:
                    return PlainTextResponse("Invalid note", status_code=400)
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 24576:
                        return PlainTextResponse("Request too large", status_code=413)
                    body.extend(chunk)
                data = json.loads(body.decode("utf-8"))
                if not isinstance(data, dict) or set(data) != {"note", "token"} or not isinstance(data["token"], str) or not re.fullmatch(r"[0-9a-f]{64}", data["token"]):
                    return PlainTextResponse("Invalid note", status_code=400)
                note = await run_in_threadpool(
                    notes.save, job_id, data["note"],
                    lambda current: hmac.compare_digest(data["token"], note_token(job_id, current)))
                if note is None:
                    return PlainTextResponse("The note changed on another device. Copy your text, then reopen the note.", status_code=409)
        except ValueError:
            return PlainTextResponse("Use a note of up to 2,000 characters.", status_code=400)
        except Exception:
            return PlainTextResponse("Could not load or save the note. Please try again.", status_code=503)
        return JSONResponse({"note": note, "token": note_token(job_id, note)})

    assets = {**_ASSETS, **_PREVIEW_ASSETS} if workflow is not None else _ASSETS

    def asset(request):
        path, media = assets[request.url.path]
        return Response((_WEB / "static" / path).read_bytes(), media_type=media)

    routes = [Route("/", home), Route("/jobs/{job_id:int}", detail)]
    if status_enabled:
        routes.append(Route("/jobs/{job_id:int}/status", update_status, methods=["POST"]))
    if manual_views_enabled:
        routes.append(Route("/jobs/{job_id:int}/view", update_manual_view, methods=["POST"]))
    if notes:
        routes.append(Route("/jobs/{job_id:int}/personal-note", personal_note, methods=["GET", "POST"]))
    if manual_jobs:
        routes.append(Route("/jobs/import", add_job_post, methods=["POST"]))
    if apply_preview is not None:
        from src.web.mobile_apply_preview import routes as preview_routes
        routes.extend(preview_routes(apply_preview, access, status_token))
    if real_apply is not None:
        from src.web.real_apply import routes as real_routes
        routes.extend(real_routes(real_apply, origin=f"https://{access.host}", token=status_token))
    routes.extend(Route(path, asset) for path in assets)
    return _Boundary(Starlette(debug=False, routes=routes), access, status_enabled=status_enabled,
                     manual_views_enabled=manual_views_enabled, notes_enabled=notes is not None,
                     add_job_enabled=bool(manual_jobs), apply_preview_enabled=apply_preview is not None,
                     real_apply_enabled=real_apply is not None)
