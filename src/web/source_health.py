"""Read-only presentation of optional, aggregate scan health snapshots."""
from __future__ import annotations

from src.scheduling.source_health_snapshot import count, coverage_counts, read_snapshot, timestamp


STATES = {"full": "Completed", "partial": "Incomplete", "failed": "Failed", "deferred": "Deferred"}


def load_source_health(path, *, enabled_sources=None, postgres=None):
    """Project only operational reporting; default to the opt-in same-host file."""
    if not path and postgres is None:
        return None
    try:
        payload = postgres.read(enabled_sources or ()) if postgres else read_snapshot(path)
        if payload is None:
            return None
        as_of = timestamp(payload.get("slot"))
        if not as_of:
            return None
        coverage = coverage_counts(payload.get("coverage"))
        raw_rows = payload.get("sources")
        if enabled_sources is None:  # The mobile view intentionally gets no source details.
            rows = ()
        else:
            raw_rows = raw_rows if isinstance(raw_rows, dict) else {}
            rows = tuple(_row(name, raw_rows.get(name), as_of) for name in enabled_sources)
        return {"slot": as_of.strftime("%Y-%m-%d %H:%M UTC"), "coverage": coverage, "sources": rows}
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None


def _row(name, value, latest_slot):
    value = value if isinstance(value, dict) else {}
    status = value.get("status")
    status = status if isinstance(status, str) else None
    last_success = timestamp(value.get("last_success"))
    return {
        "name": name,
        "status": STATES.get(status, "Not observed"),
        "last_success": (last_success.strftime("%Y-%m-%d %H:%M UTC")
                         if last_success and last_success <= latest_slot else None),
        "raw": count(value.get("raw")),
        "passed": count(value.get("passed")),
        "new": count(value.get("new")),
        "failure_streak": count(value.get("failure_streak")) or 0,
        "zero_streak": count(value.get("zero_streak")) or 0,
    }
