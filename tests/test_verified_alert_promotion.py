from dataclasses import replace
import sqlite3

import pytest

from scripts.stage0_benchmark import PROFILE
from src.models import JobPosting
from src.notifications.verified_alert_promotion import (
    VerifiedEmployerPosting, promote_verified_alert,
)
from src.storage.job_repository import JobRepository
from src.storage.scan_store import ScanStore


POSTING = VerifiedEmployerPosting(
    "Example", "REQ-1", "https://jobs.example.test/jobs/1", "Software Engineering Student",
    "Tel Aviv, Israel", "Build and maintain software applications in Python.",
    "Currently studying for a B.Sc. in Software Engineering. Available 20 hours per week.",
)
HOSTS = {"Example": frozenset({"jobs.example.test"})}


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("AJOB_VERIFIED_ALERT_PROMOTION", "1")
    db = tmp_path / "jobs.db"
    repo = JobRepository(db)
    repo.initialize()
    with sqlite3.connect(db) as connection:
        connection.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification TEXT")
        connection.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason TEXT")
    store = ScanStore(repo)
    store.migrate()
    try:
        yield store, repo
    finally:
        store.close()


def promote(store, posting=POSTING):
    return promote_verified_alert(store, posting, PROFILE, employer_hosts=HOSTS)


@pytest.mark.parametrize("flag", ["AJOB_STAGE_A_DECISIONS", "AJOB_VERIFIED_ALERT_PROMOTION"])
def test_unset_is_disabled(storage, monkeypatch, flag):
    store, repo = storage
    monkeypatch.delenv(flag)
    assert promote(store) == "disabled"
    assert not repo.list_all()


@pytest.mark.parametrize(("requirements", "classification"), [
    (POSTING.requirements, "relevant"),
    ("Currently studying Computer Science or Software Engineering. At least two years remaining until graduation.", "possible"),
])
def test_verified_card_persists_with_shared_decision_without_email(storage, requirements, classification):
    store, repo = storage
    profile = PROFILE if classification == "relevant" else replace(PROFILE, education="Currently studying for a B.Sc. in Software Engineering.")
    assert promote_verified_alert(store, replace(POSTING, requirements=requirements), profile, employer_hosts=HOSTS) == "inserted"
    job, = repo.list_all()
    assert job.status == "new"
    assert job.stage_a_classification == classification
    assert job.stage_a_reason
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()


@pytest.mark.parametrize(("changes", "outcome"), [
    ({"location": "Berlin, Germany"}, "excluded"),
    ({"title": "Senior Software Engineer"}, "excluded"),
    ({"canonical_job_url": "https://www.linkedin.com/jobs/view/1"}, "invalid"),
    ({"canonical_job_url": "https://a@jobs.example.test/jobs/1"}, "invalid"),
    ({"description": "Access denied"}, "invalid"),
    ({"requirements": ""}, "invalid"),
])
def test_rejected_evidence_has_no_side_effect(storage, changes, outcome):
    store, repo = storage
    assert promote(store, replace(POSTING, **changes)) == outcome
    assert not repo.list_all()
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()


def test_duplicate_does_not_change_existing_record(storage):
    store, repo = storage
    old = repo.save(JobPosting("Previously seen", POSTING.company, POSTING.location,
                               POSTING.canonical_job_url, "Original evidence", source="scanner"))
    repo.update_status(old, "applied")
    original = repo.get_by_id(old)
    other = replace(POSTING, canonical_job_url=POSTING.canonical_job_url + "/#tracking")
    assert promote(store, other) == "duplicate"
    assert repo.list_all() == [original]
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()
