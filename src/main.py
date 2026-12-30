"""Command-line entry point for AJob."""

import argparse
import hmac
import json
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl
from collections.abc import Sequence
from dataclasses import asdict

from src.config_loader import load_companies
from src.filtering.job_filter import classify_job
from src.location.commute import (
    OpenStreetMapDrivingProvider,
    classify_job_location,
    evaluate_commute,
    resolve_job_destination,
)
from src.matching.resume_matcher import match_resume_to_job
from src.matching.eligibility import reviewable_student_feed_candidate, requires_prior_work_experience
from src.matching.stage_a_decisions import enabled as stage_a_enabled, stored as stage_a_stored, reason as stage_a_reason
from src.notifications.email_notifier import (
    EmailJobRecommendation,
    RecommendationUnavailable,
    load_smtp_settings,
)
from src.models import JOB_STATUSES
from src.scrapers.careers_scraper import preview_companies, scan_companies
from src.resume.resume_parser import parse_resume
from src.resume.safe_profile import build_safe_profile, load_safe_profile_json
from src.resume.tailored_resume import build_tailoring_proposal, create_resume_artifacts
from src.storage.repository_factory import create_job_repository
from src.storage.relevance_recovery import preview as preview_recovery, apply as apply_recovery
from src.storage.relevance_recovery import RecoveryApplyError

try:
    from psycopg import Error as PostgresError
except ImportError:
    class PostgresError(Exception):
        """Fallback type when optional PostgreSQL support is not installed."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local AI job search assistant")
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan_parser = subparsers.add_parser("scan", help="Scan enabled career pages")
    scan_parser.add_argument("--config", type=Path, default=Path("config/companies.yaml"))
    scan_parser.add_argument("--database", type=Path, default=Path("data/jobs.db"))
    scan_parser.add_argument("--dry-run", action="store_true", help="Print targets only")
    scan_parser.add_argument(
        "--company", action="append",
        help="Scan only this configured company (repeat for multiple companies)",
    )
    scan_parser.add_argument("--headed", action="store_true", help="Show the browser window")
    scan_parser.add_argument(
        "--timeout-ms", type=int, default=30_000, help="Per-page navigation timeout"
    )
    scan_parser.add_argument(
        "--max-pages", type=int, default=2, help="Maximum listing pages per company"
    )
    scan_parser.add_argument(
        "--email-summary",
        action="store_true",
        help="Send a scan summary using SMTP_* environment variables",
    )
    scan_parser.add_argument(
        "--delivery-slot",
        help="Stable scheduled-delivery key used to prevent duplicate cloud emails",
    )
    scan_parser.add_argument('--source-budget-seconds', type=float, default=300)
    scan_parser.add_argument('--scan-budget-seconds', type=float, default=3600)
    migration_parser = subparsers.add_parser('prepare-scan-storage', help='Explicitly apply reliability schema; requires deployment approval for cloud')
    migration_parser.add_argument('--database', type=Path, default=Path('data/jobs.db'))
    alert_migration = subparsers.add_parser('prepare-scan-alert-storage', help='Manual optional alert schema; requires separate production approval')
    alert_migration.add_argument('--database', type=Path, default=Path('data/jobs.db'))
    for command in ('scheduled-tick', 'scan-report'):
        command_parser = subparsers.add_parser(command)
        command_parser.add_argument('--database', type=Path, default=Path('data/jobs.db'))
        command_parser.add_argument('--config', type=Path, default=Path('config/companies.yaml'))
        if command == 'scan-report':
            command_parser.add_argument('--check', action='store_true', help='Read-only health check; nonzero for unresolved or final failures')
            command_parser.add_argument('--alert-check', action='store_true', help='With --check: opt-in incident reporting; may write alert receipts when activated')
    resume_parser = subparsers.add_parser(
        "parse-resume", help="Parse a local resume without sending it anywhere"
    )
    resume_parser.add_argument("resume", type=Path, help="TXT, Markdown, PDF, or DOCX file")
    resume_parser.add_argument(
        "--json", action="store_true", help="Print the complete parsed profile as JSON"
    )
    profile_parser = subparsers.add_parser(
        "export-safe-profile",
        help="Export privacy-reduced JSON for cloud matching (no contact details or prose)",
    )
    profile_parser.add_argument("resume", type=Path)
    match_parser = subparsers.add_parser(
        "match", help="Rank stored jobs against a local resume"
    )
    match_parser.add_argument("resume", type=Path, help="TXT, Markdown, PDF, or DOCX file")
    match_parser.add_argument("--database", type=Path, default=Path("data/jobs.db"))
    match_parser.add_argument("--job-id", type=int, help="Match only one stored job")
    match_parser.add_argument(
        "--origin",
        help="Override the city/country extracted from the resume header",
    )
    match_parser.add_argument(
        "--skip-commute-check",
        action="store_true",
        help="Skip optional driving estimates",
    )
    match_parser.add_argument(
        "--limit", type=int, default=10, help="Maximum matches shown in all-job mode"
    )
    match_parser.add_argument("--json", action="store_true", help="Print stable JSON output")
    list_parser = subparsers.add_parser("list", help="List stored jobs and their lifecycle status")
    list_parser.add_argument("--database", type=Path, default=Path("data/jobs.db"))
    list_parser.add_argument(
        "--status", choices=JOB_STATUSES, default="new",
        help="Lifecycle status to show (default: new)",
    )
    list_parser.add_argument("--json", action="store_true", help="Print stable JSON output")
    reclassify_parser = subparsers.add_parser(
        "reclassify", help="Preview current relevance rules against all stored jobs"
    )
    reclassify_parser.add_argument("--database", type=Path, default=Path("data/jobs.db"))
    reclassify_parser.add_argument(
        "--apply", action="store_true", help="Save relevance changes; preserve details and lifecycle statuses"
    )
    recovery_parser = subparsers.add_parser(
        "recover-relevance", help="Review selected historical jobs without creating notifications")
    recovery_parser.add_argument("--database", type=Path, default=Path("data/jobs.db"))
    recovery_parser.add_argument("--target", choices=("sqlite", "postgres"), required=True,
                                 help="Explicitly select which database backend to use")
    recovery_parser.add_argument("--job-id", type=int, action="append", required=True,
                                 help="Explicit stored job ID; repeat up to 100 times")
    recovery_parser.add_argument("--resume", type=Path, help="Optional resume for eligibility assessment")
    recovery_parser.add_argument("--apply", action="store_true", help="Apply the previously reviewed plan")
    recovery_parser.add_argument("--approve", help="Exact approval digest produced by the dry run")
    status_parser = subparsers.add_parser("status", help="Set a stored job's lifecycle status")
    status_parser.add_argument("job_id", type=int, help="Stored job ID")
    status_parser.add_argument("status", choices=JOB_STATUSES, help="New lifecycle status")
    status_parser.add_argument("--database", type=Path, default=Path("data/jobs.db"))
    tailor_parser = subparsers.add_parser(
        "tailor-resume", help="Create approved factual DOCX and PDF files for one job"
    )
    tailor_parser.add_argument("resume", type=Path)
    tailor_parser.add_argument("job_id", type=int)
    tailor_parser.add_argument("output", type=Path, help="Output directory")
    tailor_parser.add_argument("--database", type=Path, default=Path("data/jobs.db"))
    tailor_parser.add_argument(
        "--approve",
        action="store_true",
        help="Confirm that you reviewed the target and approve file generation",
    )
    tailor_parser.add_argument(
        "--change",
        action="append",
        default=[],
        choices=("professional_format", "prioritize_matched_skills", "targeted_summary"),
        help="Approved proposal change ID; repeat for multiple changes",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in {'scheduled-tick', 'scan-report'}:
        from src.scheduling.window_runner import scheduled_tick
        from src.storage.window_store import WindowStore
        try:
            repository = create_job_repository(args.database)
            if args.command == 'scheduled-tick':
                if not os.environ.get('DATABASE_URL'):
                    raise ValueError('scheduled-tick requires persistent PostgreSQL')
                return scheduled_tick(load_companies(args.config), repository, load_smtp_settings,
                                      recommendations=_cloud_recommendations)
            store = WindowStore(repository)
            try:
                if args.alert_check and not args.check:
                    raise ValueError('--alert-check requires --check')
                store.verify_schema()
                rows = store.report(days=7, include_unresolved=True)
                print(json.dumps(rows))
                if args.check:
                    if args.alert_check:
                        from src.scheduling.alert_reporting import alert_exit_code
                        return alert_exit_code(store, rows)
                    from src.scheduling.outcomes import report_exit_code
                    unresolved_mail = store.execute("SELECT slot_key FROM notification_batches WHERE state IN ('failed','uncertain') LIMIT 1").fetchone()
                    return 1 if unresolved_mail else report_exit_code(rows)
            finally:
                store.close()
            return 0
        except (PostgresError, RuntimeError, sqlite3.Error, ValueError) as error:
            print(f'Scheduled operation failed ({type(error).__name__}).', file=sys.stderr)
            return 1
    if args.command in {'prepare-scan-storage', 'prepare-scan-alert-storage'}:
        from src.storage.scan_store import ScanStore
        repository = create_job_repository(args.database)
        store = ScanStore(repository)
        try:
            store.execute('SELECT id FROM job_postings LIMIT 0')
            if args.command == 'prepare-scan-alert-storage':
                from src.scheduling.alert_reporting import prepare_alert_schema
                store.verify_schema()
                prepare_alert_schema(store)
            else:
                store.migrate()
        finally:
            store.close()
        return 0
    if args.command == "scan":
        companies = load_companies(args.config)
        if args.company:
            requested = {name.casefold() for name in args.company}
            companies = [company for company in companies if company.name.casefold() in requested]
            found = {company.name.casefold() for company in companies}
            missing = requested - found
            if missing:
                print(
                    "Scan failed: unknown configured company: " + ", ".join(sorted(missing)),
                    file=sys.stderr,
                )
                return 1
        if args.dry_run:
            preview_companies(companies)
            return 0

        try:
            repository = create_job_repository(args.database)
            if args.email_summary:
                from src.notifications.durable_scan import run_durable_scan
                return run_durable_scan(
                    companies, repository, load_smtp_settings, args.delivery_slot,
                    recommendations=_cloud_recommendations,
                    source_seconds=args.source_budget_seconds,
                    scan_seconds=args.scan_budget_seconds,
                    headless=not args.headed, timeout_ms=args.timeout_ms,
                    max_pages=max(1, args.max_pages),
                )
            if args.delivery_slot:
                raise ValueError('--delivery-slot requires --email-summary')
            repository.initialize()
            summary = scan_companies(companies, repository, headless=not args.headed,
                                     timeout_ms=args.timeout_ms, max_pages=max(1, args.max_pages))
        except (PostgresError, RuntimeError, sqlite3.Error, ValueError) as error:
            print(f'Scan failed ({type(error).__name__}); verify storage migration and configuration.', file=sys.stderr)
            return 1
        print(f'Scan complete: {summary.companies_scanned} companies, '
              f'{summary.jobs_found} candidates, {summary.jobs_relevant} relevant, '
              f'{summary.failures} failures.')
        return 1 if summary.failures else 0

    if args.command == "parse-resume":
        profile = parse_resume(args.resume)
        if args.json:
            print(json.dumps(asdict(profile), indent=2, ensure_ascii=False))
        else:
            print(f"Name: {profile.name or 'Not found'}")
            print(f"Email: {profile.email or 'Not found'}")
            print(f"Phone: {profile.phone or 'Not found'}")
            print(f"Skills ({len(profile.skills)}): {', '.join(profile.skills) or 'None found'}")
            print(f"Education section: {'yes' if profile.education else 'no'}")
            print(f"Experience section: {'yes' if profile.experience else 'no'}")
            print(f"Projects section: {'yes' if profile.projects else 'no'}")
        return 0
    if args.command == "export-safe-profile":
        try:
            print(build_safe_profile(parse_resume(args.resume)).to_json())
            return 0
        except (FileNotFoundError, OSError, ValueError) as error:
            print(f"Safe profile export failed: {error}", file=sys.stderr)
            return 1
    if args.command == "match":
        return _run_match(args)
    if args.command == "list":
        return _run_list(args)
    if args.command == "status":
        return _run_status(args)
    if args.command == "reclassify":
        return _run_reclassify(args)
    if args.command == "recover-relevance":
        return _run_recover_relevance(args)
    if args.command == "tailor-resume":
        return _run_tailor_resume(args)
    return 1


def _run_match(args: argparse.Namespace) -> int:
    try:
        if args.limit < 1:
            raise ValueError("--limit must be at least 1")
        if not os.getenv("DATABASE_URL") and not args.database.is_file():
            raise FileNotFoundError(f"Job database not found: {args.database}")

        profile = parse_resume(args.resume)
        origin = args.origin or profile.location
        repository = create_job_repository(args.database)
        repository.initialize()
        if args.job_id is not None:
            job = repository.get_by_id(args.job_id)
            if job is None:
                raise ValueError(f"Job ID {args.job_id} was not found")
            if not job.is_relevant:
                raise ValueError(
                    f"Job ID {args.job_id} has not passed the current relevance filter"
                )
            jobs = [job]
        else:
            jobs = repository.list_relevant_by_status("new")

        provider = None if args.skip_commute_check else OpenStreetMapDrivingProvider()
        assessed = []
        for job in jobs:
            destination = resolve_job_destination(job.location, job.description)
            job.location = destination
            commute = evaluate_commute(origin, destination, provider)
            match = match_resume_to_job(profile, job)
            assessed.append((job, match, commute, match.eligible and commute.eligible))
        ranked = sorted(
            assessed,
            key=lambda item: (
                not item[3],
                item[2].status == "unknown",
                -item[1].score,
                -(item[0].id or 0),
            ),
        )
        manual_review = []
        if args.job_id is None:
            manual_review = [
                item for item in ranked
                if item[1].eligible and item[2].status == "unknown"
            ][: args.limit]
            ranked = [item for item in ranked if item[3]][: args.limit]

        if args.json:
            payload = {
                "schema_version": 2,
                "matches": [
                    _match_payload(job, result, commute, overall_eligible)
                    for job, result, commute, overall_eligible in ranked
                ],
                "manual_review": [
                    _match_payload(job, result, commute, overall_eligible)
                    for job, result, commute, overall_eligible in manual_review
                ],
            }
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            _print_matches(ranked)
            if manual_review:
                print("\nManual location review:")
                _print_matches(manual_review, empty_message="")
        return 0
    except (FileNotFoundError, OSError, ValueError, RuntimeError, sqlite3.Error, PostgresError) as error:
        print(f"Match failed: {error}", file=sys.stderr)
        return 1


def _run_list(args: argparse.Namespace) -> int:
    try:
        if not os.getenv("DATABASE_URL") and not args.database.is_file():
            raise FileNotFoundError(f"Job database not found: {args.database}")
        repository = create_job_repository(args.database)
        repository.initialize()
        jobs = repository.list_relevant_by_status(args.status)
        if args.json:
            print(
                json.dumps(
                    {
                        "jobs": [
                            {
                                "id": job.id,
                                "title": job.title,
                                "company": job.company,
                                "location": job.location,
                                "job_url": job.job_url,
                                "status": job.status,
                            }
                            for job in jobs
                        ]
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        elif not jobs:
            print("No stored jobs found.")
        else:
            for job in jobs:
                print(f"{job.id}. [{job.status}] {job.title} at {job.company}")
                print(f"   {job.location} | {job.job_url}")
        return 0
    except (FileNotFoundError, OSError, ValueError, RuntimeError, sqlite3.Error, PostgresError) as error:
        print(f"List failed: {error}", file=sys.stderr)
        return 1


def _run_reclassify(args: argparse.Namespace) -> int:
    try:
        if not os.getenv("DATABASE_URL") and not args.database.is_file():
            raise FileNotFoundError(f"Job database not found: {args.database}")
        repository = create_job_repository(args.database)
        jobs = repository.list_all()
        changed = 0
        relevant = 0
        for job in jobs:
            decision = classify_job(job)
            relevant += int(decision.relevant)
            if decision.relevant == job.is_relevant:
                continue
            changed += 1
            print(f"{job.id}. {job.title}: {job.is_relevant} -> {decision.relevant} ({decision.reason})")
            if args.apply:
                repository.update_relevance(job.id, decision.relevant)
        mode = "Applied" if args.apply else "Dry run"
        print(f"{mode}: {len(jobs)} jobs checked, {relevant} relevant, {changed} relevance changes.")
        if not args.apply:
            print("Use --apply to save relevance changes. Job details and lifecycle statuses are preserved.")
        return 0
    except (FileNotFoundError, OSError, ValueError, RuntimeError, sqlite3.Error, PostgresError) as error:
        print(f"Reclassification failed: {error}", file=sys.stderr)
        return 1


def _run_recover_relevance(args: argparse.Namespace) -> int:
    try:
        database_url = os.getenv("DATABASE_URL", "").strip()
        if args.target == "sqlite" and database_url:
            raise ValueError("DATABASE_URL is set; refusing to select PostgreSQL for a SQLite target.")
        if args.target == "postgres" and not database_url:
            raise ValueError("PostgreSQL target requires DATABASE_URL.")
        if args.target == "sqlite" and not args.database.is_file():
            raise FileNotFoundError(f"Job database not found: {args.database}")
        if bool(args.apply) != bool(args.approve):
            raise ValueError("Use --apply and the reviewed --approve digest together.")
        repository = create_job_repository(args.database)
        resume = parse_resume(args.resume) if args.resume else None
        target = _recovery_target(database_url, args.database)
        entries, digest, snapshots = preview_recovery(repository, args.job_id, resume, target=target)
        print(json.dumps({'jobs': entries, 'approval_digest': digest}, ensure_ascii=False, indent=2))
        if args.apply:
            if not args.approve.isascii() or not hmac.compare_digest(args.approve, digest):
                raise ValueError("The approved plan changed; review a new dry run.")
            results = apply_recovery(repository, entries, snapshots)
            print(json.dumps({'updated_ids': [i for i, changed in results if changed],
                              'changed_since_preview': [i for i, changed in results if not changed]}))
        else:
            print("Dry run only. Notifications were not changed; pending notifications may still send.")
        return 0
    except RecoveryApplyError as error:
        print(json.dumps({'updated_ids': [i for i, changed in error.results if changed],
                          'changed_since_preview': [i for i, changed in error.results if not changed]}))
        print(str(error), file=sys.stderr)
        return 1
    except (FileNotFoundError, OSError, ValueError, RuntimeError, sqlite3.Error, PostgresError) as error:
        print(f"Recovery failed: {error}", file=sys.stderr)
        return 1


def _recovery_target(database_url: str, database_path: Path) -> str:
    if not database_url:
        return f"sqlite:{database_path.resolve()}"
    parsed = urlsplit(database_url)
    # A libpq URI's query parameters can override its authority and database.
    # Reject all options except transport and connection settings that cannot
    # redirect the connection to a different database, user, host or schema.
    allowed = {'sslmode', 'sslrootcert', 'sslcert', 'sslkey', 'connect_timeout',
               'application_name', 'channel_binding', 'gssencmode'}
    if any(key not in allowed for key, _ in parse_qsl(parsed.query, keep_blank_values=True)):
        raise ValueError('PostgreSQL URL contains unsupported connection options.')
    if (parsed.scheme not in {'postgres', 'postgresql'} or not parsed.username
            or not parsed.hostname or not parsed.path.strip('/')
            or ',' in parsed.hostname or any(os.getenv(key) for key in
                ('PGSERVICE', 'PGSERVICEFILE', 'PGHOSTADDR', 'PGOPTIONS'))
            or (parsed.port is None and os.getenv('PGPORT'))):
        raise ValueError('PostgreSQL connection target is ambiguous.')
    return f"postgres:{parsed.username}@{parsed.hostname}:{parsed.port or 5432}{parsed.path}"


def _run_status(args: argparse.Namespace) -> int:
    try:
        if not os.getenv("DATABASE_URL") and not args.database.is_file():
            raise FileNotFoundError(f"Job database not found: {args.database}")
        repository = create_job_repository(args.database)
        repository.initialize()
        job = repository.update_status(args.job_id, args.status)
        if job is None:
            raise ValueError(f"Job ID {args.job_id} was not found")
        print(f"Job {job.id} status updated to {job.status}.")
        return 0
    except (FileNotFoundError, OSError, ValueError, RuntimeError, sqlite3.Error, PostgresError) as error:
        print(f"Status update failed: {error}", file=sys.stderr)
        return 1


def _run_tailor_resume(args: argparse.Namespace) -> int:
    try:
        if not args.approve:
            raise PermissionError(
                "Tailored resume generation is blocked until --approve is provided."
            )
        if not args.change:
            raise PermissionError("Select at least one reviewed proposal with --change.")
        if not os.getenv("DATABASE_URL") and not args.database.is_file():
            raise FileNotFoundError(f"Job database not found: {args.database}")
        repository = create_job_repository(args.database)
        repository.initialize()
        job = repository.get_by_id(args.job_id)
        if job is None:
            raise ValueError(f"Job ID {args.job_id} was not found")
        if not job.is_relevant:
            raise ValueError(f"Job ID {args.job_id} is not currently relevant")
        profile = parse_resume(args.resume)
        match = match_resume_to_job(profile, job)
        proposal = build_tailoring_proposal(profile, job, match)
        allowed_ids = {change.id for change in proposal.changes}
        if not set(args.change) <= allowed_ids:
            raise ValueError("A selected change is not available for this resume and job.")
        artifacts = create_resume_artifacts(
            profile,
            job,
            match,
            args.output,
            approved=True,
            approved_change_ids=tuple(dict.fromkeys(args.change)),
        )
        print(
            "Approved tailored resumes created: "
            f"{artifacts.docx_path} and {artifacts.pdf_path}"
        )
        return 0
    except (
        FileExistsError,
        FileNotFoundError,
        OSError,
        PermissionError,
        RuntimeError,
        ValueError,
        sqlite3.Error,
        PostgresError,
    ) as error:
        print(f"Tailored resume failed: {error}", file=sys.stderr)
        return 1


def _match_payload(job, result, commute, overall_eligible) -> dict:
    return {
        "job": {
            "id": job.id,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "job_url": job.job_url,
        },
        "match": asdict(result),
        "location_check": asdict(commute),
        "overall_eligible": overall_eligible,
    }


def _cloud_recommendations(
    summary,
) -> tuple[EmailJobRecommendation, ...] | RecommendationUnavailable | None:
    from src.matching.stage_a_decisions import PROVIDER_ONLY_SOURCE
    from src.notifications.goozali import CREDIT
    if stage_a_enabled():
        items = []
        for job in summary.new_jobs:
            classification, _ = stage_a_stored(job)
            if job.status != "new" or classification not in ("relevant", "possible"):
                continue
            items.append(EmailJobRecommendation(
                title=job.title, company=job.company,
                location=resolve_job_destination(job.location, job.description),
                job_url=job.job_url, score=None, eligible=True, reason="",
                eligibility_status=("student_eligible" if classification == "relevant"
                                    else "potentially_eligible"),
                eligibility_reason=stage_a_reason(job),
                source_credit=CREDIT if job.source in (PROVIDER_ONLY_SOURCE, CREDIT) else "",
            ))
        return tuple(items)
    encoded = os.getenv("CANDIDATE_PROFILE_JSON", "").strip()
    strict_student = os.getenv("AJOB_STRICT_STUDENT_FEED") == "1"
    if not encoded:
        print(json.dumps(dict(event="recommendation_metrics", status="profile_unavailable",
                              strict_student_feed=strict_student)), flush=True)
        return RecommendationUnavailable.PROFILE if strict_student else None
    profile = load_safe_profile_json(encoded).to_resume_profile()
    recommendations = []
    metrics = dict(event="recommendation_metrics", status="complete", considered=0,
                   strict_student_feed=strict_student,
                   candidate_ineligible=0, prior_work_required=0, location_blocked=0, location_unknown=0,
                   recommended=0, exclusion_counts_overlap=True,
                   eligibility_by_status=dict(student_eligible=0, potentially_eligible=0, ineligible=0))
    for job in summary.new_jobs:
        if job.source == PROVIDER_ONLY_SOURCE:
            continue
        result = match_resume_to_job(profile, job)
        destination = resolve_job_destination(job.location, job.description)
        location = classify_job_location(destination)
        reasons = list(result.strengths[:1])
        if location.reason:
            reasons.append(location.reason)
        prior_work_required = requires_prior_work_experience(job)
        overall_eligible = result.eligible and location.eligible and not prior_work_required
        metrics["prior_work_required"] += int(prior_work_required)
        metrics["considered"] += 1
        states = metrics["eligibility_by_status"]
        states[result.eligibility_status] = states.get(result.eligibility_status, 0) + 1
        metrics["candidate_ineligible"] += int(not result.eligible)
        metrics["location_blocked"] += int(not location.eligible)
        metrics["location_unknown"] += int(not location.eligible and location.status == "unknown")
        if not overall_eligible or (strict_student and not reviewable_student_feed_candidate(job)):
            continue
        recommendations.append(
            EmailJobRecommendation(
                title=job.title,
                company=job.company,
                location=destination,
                job_url=job.job_url,
                score=result.score,
                eligible=True,
                reason=" ".join(reasons),
                eligibility_status=result.eligibility_status,
                eligibility_reason=' '.join(result.eligibility_reasons),
            )
        )
    metrics["recommended"] = len(recommendations)
    print(json.dumps(metrics), flush=True)
    return tuple(recommendations)


def _print_matches(ranked, empty_message: str = "No stored jobs are currently eligible to recommend.") -> None:
    if not ranked:
        if empty_message:
            print(empty_message)
        return
    for index, (job, result, commute, overall_eligible) in enumerate(ranked, start=1):
        print(f"{index}. {job.title} at {job.company} - {result.score}/100")
        print(f"   {job.location} | {job.job_url}")
        print(f"   Overall eligibility: {'eligible' if overall_eligible else 'not recommended'}")
        duration = f" ({commute.minutes} minutes by car)" if commute.minutes is not None else ""
        print(f"   Location: {commute.status}{duration} - {commute.reason}")
        for disqualifier in result.disqualifiers:
            print(f"   Disqualifier: {disqualifier}")
        print(f"   Matched skills: {', '.join(result.matched_skills) or 'None'}")
        print(f"   Missing skills: {', '.join(result.missing_skills) or 'None identified'}")
        for strength in result.strengths:
            print(f"   Strength: {strength}")
        for gap in result.gaps:
            print(f"   Gap: {gap}")
        print("   Tailoring suggestions:")
        for suggestion in result.tailoring_suggestions:
            print(f"   - {suggestion}")


if __name__ == "__main__":
    raise SystemExit(main())
