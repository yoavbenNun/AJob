"""Build a sanitized dashboard snapshot from supplied AJob Actions scanner logs.

Provide up to 30 scan-attempt log files oldest first. No network, DB, or user
profile access. Only operational counts and allowlisted company names survive.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

from src.config_loader import load_companies
from src.web.source_health import count, coverage_counts, timestamp


LOGGER = logging.getLogger(__name__)
MAX_LOG_BYTES = 10 * 1024 * 1024
STREAK_THRESHOLD = 3


def events(lines):
    for line in lines:
        if len(line) > 256 * 1024:
            continue
        start = line.find("{")
        if start < 0:
            continue
        try:
            event = json.loads(line[start:])
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            yield event


def build_snapshot(logs, enabled_sources):
    """Coalesce retry attempts for each scheduled slot; only report observed counts."""
    enabled_sources = set(enabled_sources)
    window_rows = defaultdict(dict)
    coverage = {}
    for lines in logs:
        pending = {}
        for event in events(lines):
            kind = event.get("event")
            company = event.get("company")
            slot = timestamp(event.get("slot"))
            if kind in ("source_metrics", "source_deferred") and isinstance(company, str) and company in enabled_sources:
                if kind == "source_deferred":
                    pending[company] = {"status": "deferred", "raw": None, "passed": None, "new": None}
                elif event.get("status") in ("full", "failed", "partial"):
                    filtering = event.get("filtering")
                    raw = count(event.get("discovered_unique"))
                    passed = count(filtering.get("detail_passed")) if isinstance(filtering, dict) else None
                    inserted = count(event.get("new_jobs_saved"))
                    completed = event["status"] == "full"
                    pending[company] = {
                        "status": event["status"],
                        "raw": raw,
                        # The worker initializes these counters before collecting.
                        # A zero in an incomplete attempt does not establish coverage.
                        "passed": passed if raw is not None and (completed or passed) else None,
                        "new": inserted if raw is not None and (completed or inserted) else None,
                    }
            elif kind == "scan_result":
                if slot:
                    # Window retry skips sources that had already completed.
                    rows = window_rows[slot]
                    for name, row in pending.items():
                        if rows.get(name, {}).get("status") != "full":
                            rows[name] = row
                    coverage.pop(slot, None)  # don't retain a pre-retry numerator
                pending = {}
            elif kind == "window_report":
                summaries = event.get("windows")
                if not isinstance(summaries, list):
                    continue
                for item in summaries:
                    if not isinstance(item, dict):
                        continue
                    key = timestamp(item.get("slot"))
                    counts = coverage_counts(item.get("source_coverage"))
                    if key in window_rows and counts:
                        coverage[key] = counts
    if not window_rows:
        raise ValueError("No recognized scan results in the supplied logs.")
    slots = sorted(window_rows)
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
        if failures >= STREAK_THRESHOLD:
            LOGGER.warning("Source %s incomplete in %d consecutive observed scan windows", name, failures)
        if zeros >= STREAK_THRESHOLD:
            LOGGER.warning("Source %s returned zero in %d consecutive observed complete windows", name, zeros)
    return {"version": 1, "slot": latest.isoformat(), "coverage": coverage.get(latest), "sources": rows}


def read_log(path):
    with path.open("rb") as handle:
        data = handle.read(MAX_LOG_BYTES + 1)
    if len(data) > MAX_LOG_BYTES:
        raise ValueError("A scan log exceeds the 10 MiB input limit.")
    return data.decode("utf-8-sig").splitlines()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path, help="Scan-attempt logs in oldest-first order")
    parser.add_argument("--companies", type=Path, default=Path("config/companies.yaml"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if len(args.logs) > 30:
        parser.error("Provide at most 30 attempt logs.")
    if args.output.suffix.lower() != ".json" or args.output.resolve() in {p.resolve() for p in args.logs}:
        parser.error("Output must be a separate JSON path.")
    try:
        companies = [company.name for company in load_companies(args.companies) if company.enabled]
        snapshot = build_snapshot((read_log(path) for path in args.logs), companies)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as handle:
        temp_path = Path(handle.name)
        json.dump(snapshot, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    try:
        temp_path.replace(args.output)
    finally:
        temp_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
