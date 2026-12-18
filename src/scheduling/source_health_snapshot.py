"""Build bounded, allowlisted operational aggregates without a database read."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile


MAX_SNAPSHOT_BYTES = 256 * 1024
MAX_WINDOWS = 12
STREAK_THRESHOLD = 3
KIND = "ajob-source-health"
STATES = frozenset({"full", "partial", "failed", "deferred"})
LOGGER = logging.getLogger(__name__)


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


def _status(value):
    return value if isinstance(value, str) and value in STATES else None


def sample_metrics(event):
    """Extract only reported numeric fields from a scanner's in-memory record."""
    status = _status(event.get("status"))
    if status is None:
        return None
    if status == "deferred":
        return {"status": status, "raw": None, "passed": None, "new": None}
    raw = count(event.get("discovered_unique"))
    filtering = event.get("filtering")
    passed = count(filtering.get("detail_passed")) if isinstance(filtering, dict) else None
    inserted = count(event.get("new_jobs_saved"))
    return {
        "status": status,
        "raw": raw,
        # The worker initializes these counters before collection begins.
        "passed": passed if raw is not None and (status == "full" or passed) else None,
        "new": inserted if raw is not None and (status == "full" or inserted) else None,
    }


def merge_attempt(rows, samples):
    """A retry does not erase a source that completed in this window."""
    for name, row in samples.items():
        if rows.get(name, {}).get("status") != "full":
            rows[name] = row


def summarize_windows(window_rows, coverage, enabled_sources, *, emit_warnings=True):
    if not window_rows:
        raise ValueError("No recognized scan results in the supplied history.")
    slots = sorted(window_rows)[-MAX_WINDOWS:]
    latest = slots[-1]
    rows = {}
    for name in sorted(enabled_sources):
        current = dict(window_rows[latest].get(name, {}))
        last_success = next((slot for slot in reversed(slots)
                             if window_rows[slot].get(name, {}).get("status") == "full"), None)
        failures = zeros = 0
        mode = None
        for slot in reversed(slots):
            row = window_rows[slot].get(name, {})
            status = row.get("status")
            observed = ("failure" if status in ("partial", "failed")
                        else "zero" if status == "full" and row.get("raw") == 0 else None)
            if observed is None or mode is not None and mode != observed:
                break
            mode = observed
            failures += observed == "failure"
            zeros += observed == "zero"
        current.update(last_success=last_success.isoformat() if last_success else None,
                       failure_streak=failures, zero_streak=zeros)
        rows[name] = current
        if emit_warnings and failures >= STREAK_THRESHOLD:
            LOGGER.warning("Source %s incomplete in %d consecutive observed scan windows", name, failures)
        if emit_warnings and zeros >= STREAK_THRESHOLD:
            LOGGER.warning("Source %s returned zero in %d consecutive observed complete windows", name, zeros)
    return {
        "kind": KIND, "version": 1, "slot": latest.isoformat(),
        "coverage": coverage.get(latest), "sources": rows,
        "windows": [{"slot": slot.isoformat(), "coverage": coverage.get(slot), "sources": window_rows[slot]}
                    for slot in slots],
    }


def read_snapshot(path):
    with Path(path).open("rb") as handle:
        data = handle.read(MAX_SNAPSHOT_BYTES + 1)
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Source health snapshot is oversized.")
    record = json.loads(data)
    if (not isinstance(record, dict) or record.get("kind") != KIND
            or type(record.get("version")) is not int or record["version"] != 1):
        raise ValueError("File is not an AJob source health snapshot.")
    return record


def save_snapshot(path, snapshot):
    """An explicitly selected JSON can only be replaced if it is this report."""
    path = Path(path)
    if path.suffix.lower() != ".json" or path.is_symlink():
        raise ValueError("Source health output must be a regular JSON path.")
    if path.exists():
        read_snapshot(path)
    data = json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n"
    if len(data.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Source health snapshot is oversized.")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp_path = Path(handle.name)
        try:
            handle.write(data)
        except OSError:
            handle.close()
            temp_path.unlink(missing_ok=True)
            raise
    try:
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def publish_window_snapshot(path, slot, metrics, deferred, reported_coverage, enabled_sources):
    """Finalize aggregate output from this successful lease, not a private DB."""
    path = Path(path)
    if not path.is_absolute() or path.suffix.lower() != ".json" or path.is_symlink():
        raise ValueError("Automatic source health output requires an absolute regular JSON path.")
    latest = timestamp(slot)
    if not latest:
        raise ValueError("Invalid scan window timestamp.")
    enabled_sources = set(enabled_sources)
    rows, coverage = {}, {}
    if path.exists():
        history = read_snapshot(path).get("windows")
        if not isinstance(history, list):
            raise ValueError("Source health snapshot history is missing.")
        for item in history[-MAX_WINDOWS:]:
            if not isinstance(item, dict):
                continue
            key = timestamp(item.get("slot"))
            sources = item.get("sources")
            if not key or not isinstance(sources, dict):
                continue
            rows[key] = {}
            for name in enabled_sources:
                row = sources.get(name)
                status = _status(row.get("status")) if isinstance(row, dict) else None
                if status:
                    rows[key][name] = {"status": status, **{k: count(row.get(k)) for k in ("raw", "passed", "new")}}
            coverage[key] = coverage_counts(item.get("coverage"))
    observed = {name: sample_metrics({"status": "deferred"}) for name in deferred if name in enabled_sources}
    for event in metrics:
        name = event.get("company")
        if isinstance(name, str) and name in enabled_sources:
            sample = sample_metrics(event)
            if sample:
                observed[name] = sample
    merge_attempt(rows.setdefault(latest, {}), observed)
    coverage[latest] = coverage_counts(reported_coverage)
    save_snapshot(path, summarize_windows(rows, coverage, enabled_sources))
