"""Offline snapshot of current AJob filter and strict-student scoring."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, time
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from src.filtering.job_filter import classify_job
from src.location.commute import is_israel_or_remote_location
from src.matching.eligibility import reviewable_student_feed_candidate
from src.matching.resume_matcher import match_resume_to_job
from src.matching.stage_a_decisions import decide
from src.models import JobPosting, ResumeProfile

DEFAULT = Path(__file__).resolve().parents[1] / "benchmarks" / "stage0_jobs.json"
POSTING_FIELDS = ("title", "company", "location", "job_url", "description", "requirements")
LABELS = {"suitable", "borderline", "unsuitable"}
CERTAINTY = {"certain", "possible", "no"}
REASONS = {"field", "hardware", "seniority", "hours", "location", "degree", "experience", "missing_information"}
PROFILE = ResumeProfile(
    source_path="", name="", location="Israel", email="", phone="",
    skills=("C", "C++", "Python", "Git", "SQL"),
    education="Currently studying for a B.Sc. in Software Engineering. Expected graduation 2029-06-30.",
    experience="", projects="University software coursework in C++, Python and SQL.",
    summary="", raw_text="",
)


def load_snapshot(path: Path = DEFAULT):
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    day = date.fromisoformat(snapshot["captured_on"])
    rows = snapshot["postings"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("Require a non-empty list of postings")
    seen = set()
    for row in rows:
        url = urlsplit(row["job_url"])
        if url.scheme != "https" or not url.hostname or url.username or row["job_url"] in seen:
            raise ValueError("Require unique HTTPS posting URLs")
        if row["label"] not in LABELS or row["student_certainty"] not in CERTAINTY:
            raise ValueError("Unrecognized benchmark label")
        if (row["label"] == "suitable" and row["reason"] is not None
                or row["label"] != "suitable" and row["reason"] not in REASONS):
            raise ValueError("Invalid benchmark reason")
        if any(not isinstance(row[field], str) for field in POSTING_FIELDS):
            raise ValueError("Posting fields must be strings")
        seen.add(row["job_url"])
    return day, rows


def rate(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else None}


def evaluate(day, rows, *, stage_a=False):
    class SnapshotDate(date):
        @classmethod
        def today(cls):
            return day

    class SnapshotDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.combine(day, time(12), tzinfo=tz)

    outcomes = []
    # The production eligibility rule uses date.today(). Freeze it in the
    # standalone evaluator, not in the live scanner or web app.
    with patch("src.matching.eligibility.date", SnapshotDate), patch("src.matching.eligibility.datetime", SnapshotDateTime):
        for row in rows:
            job = JobPosting(**{key: row[key] for key in POSTING_FIELDS})
            decision = classify_job(job)
            bucket, score = "excluded", None
            if stage_a:
                classification, _ = decide(job, PROFILE)
                bucket = {"relevant": "relevant", "possible": "needs_review"}.get(classification, "excluded")
                if bucket == "relevant":
                    score = match_resume_to_job(PROFILE, job).score
            elif is_israel_or_remote_location(job.location) and decision.relevant and reviewable_student_feed_candidate(job):
                result = match_resume_to_job(PROFILE, job)
                if result.eligible:
                    bucket = {"student_eligible": "relevant", "potentially_eligible": "needs_review"}.get(
                        result.eligibility_status, "excluded")
                    score = result.score
            outcomes.append((row, decision.relevant, bucket, score))

    selected = sorted((x for x in outcomes if x[2] == "relevant"),
                      key=lambda x: (-x[3], x[0]["job_url"]))
    counts = Counter(x[0]["label"] for x in outcomes)
    pred = Counter(x[2] for x in outcomes)
    return {
        "captured_on": day.isoformat(),
        "jobs": len(outcomes),
        "labels": dict(sorted(counts.items())),
        "predicted": dict(sorted(pred.items())),
        "precision_at_10": rate(sum(x[0]["label"] == "suitable" for x in selected[:10]), 10),
        "returned_in_top_10": len(selected[:10]),
        "recall": rate(sum(x[0]["label"] == "suitable" for x in selected), counts["suitable"]),
        "filter_recall": rate(sum(x[0]["label"] == "suitable" and x[1] for x in outcomes), counts["suitable"]),
        "borderline_to_needs_review": rate(sum(x[0]["label"] == "borderline" and x[2] == "needs_review"
                                               for x in outcomes), counts["borderline"]),
        **({
            "needs_review_noise": rate(sum(x[0]["label"] == "unsuitable" and x[2] == "needs_review"
                                          for x in outcomes), pred["needs_review"]),
            "needs_review_foreign": rate(sum(
                x[0]["reason"] == "location" and x[2] == "needs_review"
                for x in outcomes), pred["needs_review"]),
        } if stage_a else {}),
        "manual_rejection_from_relevant": None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=DEFAULT)
    parser.add_argument("--stage-a", action="store_true")
    args = parser.parse_args()
    print(json.dumps(evaluate(*load_snapshot(args.snapshot), stage_a=args.stage_a), indent=2))


if __name__ == "__main__":
    main()
