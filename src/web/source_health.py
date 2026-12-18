"""Read-only presentation of optional, aggregate scan health snapshots."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path


MAX_SNAPSHOT_BYTES = 256 * 1024
STATES = {"full": "Completed", "partial": "Incomplete", "failed": "Failed", "deferred": "Deferred"}


def count(value):
    return value if type(value) is int and 0 <= value <= 10_000_000 else None


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def coverage_counts(value):
    if not isinstance(value, dict):
        return None
    completed, expected, deferred = (count(value.get(k)) for k in ("completed", "expected", "deferred"))
    if completed is None or not expected or completed > expected:
        return None
    if deferred is not None and deferred > expected - completed:
        return None
    return {"completed": completed, "expected": expected, "deferred": deferred}


def load_source_health(path, *, enabled_sources=None):
    """Only read an explicitly configured report, never inspect the job store."""
    if not path:
        return None
    try:
        with Path(path).open("rb") as handle:
            data = handle.read(MAX_SNAPSHOT_BYTES + 1)
        if len(data) > MAX_SNAPSHOT_BYTES:
            return None
        payload = json.loads(data)
        if not isinstance(payload, dict) or payload.get("version") != 1:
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
