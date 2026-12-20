from dataclasses import replace
from datetime import date, datetime, time
from unittest.mock import patch

import pytest

from scripts.stage0_benchmark import POSTING_FIELDS, PROFILE, load_snapshot
from src.matching.eligibility import _remaining_studies
from src.matching.stage_a_decisions import decide
from src.models import JobPosting


@pytest.fixture
def frozen_snapshot():
    day, rows = load_snapshot()

    class D(date):
        @classmethod
        def today(cls):
            return day

    class DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.combine(day, time(12), tzinfo=tz)

    with patch("src.matching.eligibility.date", D), patch("src.matching.eligibility.datetime", DT):
        yield {row["title"]: JobPosting(**{k: row[k] for k in POSTING_FIELDS}) for row in rows}


@pytest.mark.parametrize("prefix,bucket,reason", [
    ("Junior Data Scientist", "excluded", "not_reviewable_student"),
    ("Software Engineering Student", "possible", "confirm_study_evidence"),
    ("DirectX Intern Developer", "possible", "confirm_degree_experience"),
    ("2027 Software Dev Engineer Intern", "relevant", "verified_student"),
    ("Software Development Student, Machine Learning", "possible", "confirm_study_evidence"),
    ("R&D Intern (Alero", "possible", "confirm_student_requirement"),
    ("Software Embedded Student", "relevant", "verified_student"),
])
def test_frozen_public_misses(frozen_snapshot, prefix, bucket, reason):
    rows = [job for title, job in frozen_snapshot.items() if title.startswith(prefix)]
    assert len(rows) == 1
    assert decide(rows[0], PROFILE) == (bucket, reason)


@pytest.mark.parametrize("location", ["London, United Kingdom", "Remote (US only)", "Not specified"])
def test_no_foreign_or_unverified_geography(frozen_snapshot, location):
    job = next(job for title, job in frozen_snapshot.items()
               if title.startswith("2027 Software Dev Engineer Intern"))
    assert decide(replace(job, location=location), PROFILE) == ("excluded", "location_not_eligible")


def test_study_duration_is_decimal_and_boundary_safe():
    day = date(2026, 12, 18)
    clause = "1.5 years remaining before graduation"
    good = replace(PROFILE, education="Student in Software Engineering; graduation 2028-06-18")
    early = replace(PROFILE, education="Student in Software Engineering; graduation 2028-06-17")
    assert _remaining_studies(clause, good, day) is None
    assert _remaining_studies(clause, early, day)[0] is True
    assert _remaining_studies("1,5 years remaining before graduation", good, day) is None


def test_riskified_current_public_requirements_separate_from_frozen_row():
    job = JobPosting("Junior Data Scientist", "Riskified", "Tel Aviv, Israel",
                     "https://www.riskified.com/job-description/?gh_jid=8653104002",
                     "Build and deploy production machine-learning models.",
                     "Master's degree in a relevant field; 2+ years of industry experience deploying models.")
    assert decide(job, PROFILE)[0] == "excluded"


def test_student_hours_omission_vs_condition_vs_conflict():
    job = JobPosting("Software Engineering Student", "Example", "Haifa, Israel",
                     "https://example.test/role", "Develop and test software applications.",
                     "Currently enrolled in a Software Engineering degree.")
    assert decide(job, PROFILE) == ("relevant", "verified_student")
    unknown = replace(job, requirements=job.requirements + " Minimum weekly availability is required.")
    assert decide(unknown, PROFILE) == ("possible", "confirm_hours")
    verified = replace(unknown, requirements=unknown.requirements + "\nPart-time, 20 hours per week.")
    assert decide(verified, PROFILE) == ("relevant", "verified_student")
    conflict = replace(job, requirements=job.requirements + "\nFull-time position.")
    assert decide(conflict, PROFILE) == ("excluded", "not_reviewable_student")
