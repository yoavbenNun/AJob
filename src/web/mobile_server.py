"""Run the dedicated local receiver for the private Tailscale Serve view."""

import os
import re
import sys
from dataclasses import replace
from pathlib import Path

import uvicorn

from src.resume.resume_manager import MAX_RESUME_BYTES, get_active_resume
from src.resume.resume_parser import parse_resume
from src.resume.safe_profile import load_safe_profile_json
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_repository import MobileJobs
from src.storage.postgres_source_coverage import POSTGRES_OPT_IN
from src.matching.stage_a_decisions import enabled as stage_a_enabled


def configured_profile():
    """Load the desktop-selected resume locally, or the explicitly reduced profile."""
    if os.environ.get("AJOB_MOBILE_USE_DESKTOP_RESUME") == "1":
        try:
            value = os.environ.get("AJOB_MOBILE_DESKTOP_RESUME_DIRECTORY", "")
            if not value:
                return None
            directory = Path(value)
            if not directory.is_absolute() or not directory.is_dir():
                return None
            active_resume = get_active_resume(directory)
            if active_resume is None or active_resume.stat().st_size > MAX_RESUME_BYTES:
                return None
            profile = parse_resume(active_resume)
            return replace(profile, source_path="", name="", email="", phone="", raw_text="", links=())
        except Exception:
            # Parse errors may contain a path. No output and no different profile fallback.
            return None
    value = os.environ.get("AJOB_MOBILE_PROFILE_JSON", "").strip()
    return load_safe_profile_json(value).to_resume_profile() if value else None


def _legacy_views_path(module_file, desktop, *, shared_postgres=False):
    """Resolve only the existing private sidecar belonging to this installed runtime.

    The old mobile staging layout embeds code one level below the stage. The
    current launcher instead uses a versioned release and its desktop root.
    Never infer a sidecar from an arbitrary checkout or another desktop root.
    """
    try:
        module = Path(module_file).resolve()
        stage = module.parents[3]
        runtime = stage.parent
        if runtime.name != ".local-runtime" or module.parts[-3:] != ("src", "web", "mobile_server.py"):
            return None
        if stage.name == "private-mobile-stage-v1":
            # Preserve standalone legacy-stage behavior.
            views = stage / "manual-job-views.json"
        elif (stage.name == "releases" and re.fullmatch(r"[0-9a-f]{40}", module.parents[2].name)
              and shared_postgres and desktop is not None and desktop.is_absolute()
              and desktop.resolve(strict=True) == runtime.parent):
            views = runtime / "private-mobile-stage-v1" / "manual-job-views.json"
        else:
            return None
        # A missing file or a link redirecting outside its expected location
        # must not be used. ManualViews still validates the bounded JSON payload.
        return views if views.resolve(strict=True) == views and views.is_file() else None
    except (OSError, RuntimeError, IndexError, ValueError):
        return None


def main() -> int:
    try:
        access = MobileAccess(os.environ.get("AJOB_MOBILE_HOST", ""), os.environ.get("AJOB_MOBILE_USER", ""))
        jobs = MobileJobs(sqlite_path=os.environ.get("AJOB_MOBILE_SQLITE_PATH", ""),
                          database_url=os.environ.get("AJOB_MOBILE_DATABASE_URL", ""))
        jobs.verify()
        profile = configured_profile()
        print(f"Stage A decisions enabled: {stage_a_enabled()}", flush=True)
    except Exception:
        # Neither DSNs nor profile/configuration values belong in startup logs.
        print("Mobile AJob configuration or read-only job-store verification failed.", file=sys.stderr)
        return 1
    stage = Path(__file__).resolve().parents[3]
    runtime = stage.parent
    installed = runtime.name == ".local-runtime" and stage.name == "private-mobile-stage-v1"
    value = os.environ.get("AJOB_MOBILE_DESKTOP_ROOT", "")
    desktop = Path(value) if value else runtime.parent if installed else None
    # Sharing numeric job IDs is valid only with the same PostgreSQL job store.
    shared = (desktop / "data" / "desktop_job_triage.db"
              if desktop and desktop.is_absolute() and (desktop / "data").is_dir()
              and os.environ.get("AJOB_MOBILE_DATABASE_URL") else None)
    views = _legacy_views_path(__file__, desktop, shared_postgres=shared is not None)
    notes = shared.with_name("personal_notes.db") if shared else None
    status_writer = jobs.postgres_status_writer()
    real_apply = None
    manual_enabled = os.environ.get("AJOB_MANUAL_APPLY") == "1"
    paid_enabled = os.environ.get("AJOB_REAL_APPLY") == "1"
    if manual_enabled and paid_enabled:
        print("Choose one Apply mode.", file=sys.stderr)
        return 1
    if manual_enabled and status_writer is None:
        print("Manual Apply requires the canonical mobile status writer.", file=sys.stderr)
        return 1
    if manual_enabled:
        from src.web.manual_apply import compose_manual_apply
        real_apply = compose_manual_apply(read_canonical_job=jobs.get_current, compare_and_set=status_writer)
    elif paid_enabled and status_writer is not None:
        from src.applications.configured_apply import compose_real_apply
        real_apply = compose_real_apply(enabled=True,
            resume_directory=os.environ.get("AJOB_MOBILE_DESKTOP_RESUME_DIRECTORY"),
            read_canonical_job=jobs.get_current, compare_and_set=status_writer)
    try:
        uvicorn.run(create_mobile_app(jobs, access, profile=profile, status_writer=status_writer,
                                     real_apply=real_apply,
                                     manual_views_path=views if views and views.is_file() else None,
                                     shared_triage_path=shared,
                                     notes_path=notes if notes and notes.is_file() else None,
                                     manual_import_path=shared.with_name("manual_jobs.db") if shared else None,

                                     source_health_path=os.environ.get("AJOB_SOURCE_HEALTH_PATH"),
                                     source_health_postgres=(jobs.postgres_coverage_reader()
                                                             if os.environ.get(POSTGRES_OPT_IN) == "1" else None)),
                    host="127.0.0.1", port=8002, proxy_headers=False, access_log=False,
                    ws="none", server_header=False, date_header=False)
    finally:
        jobs.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
