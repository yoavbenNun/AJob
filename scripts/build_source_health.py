"""Build a sanitized dashboard snapshot from supplied AJob Actions scanner logs.

Provide up to 30 scan-attempt log files oldest first. No network, DB, or user
profile access. Only operational counts and allowlisted company names survive.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path

from src.config_loader import load_companies
from src.scheduling.source_health_snapshot import (
    coverage_counts, merge_attempt, sample_metrics, save_snapshot, summarize_windows, timestamp,
)


MAX_LOG_BYTES = 10 * 1024 * 1024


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
        lost_slot = None
        for event in events(lines):
            kind = event.get("event")
            company = event.get("company")
            slot = timestamp(event.get("slot"))
            if kind in ("source_metrics", "source_deferred") and isinstance(company, str) and company in enabled_sources:
                sample = sample_metrics({"status": "deferred"} if kind == "source_deferred" else event)
                if sample:
                    pending[company] = sample
            elif kind == "scan_ownership_lost":
                lost_slot = slot
                pending = {}
            elif kind == "scan_result":
                if slot and slot != lost_slot:
                    # Window retry skips sources that had already completed.
                    merge_attempt(window_rows[slot], pending)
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
    return summarize_windows(window_rows, coverage, enabled_sources)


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
        save_snapshot(args.output, snapshot)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
