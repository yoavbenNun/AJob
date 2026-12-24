import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from scripts.stage0_benchmark import PROFILE
from src.main import _cloud_recommendations
from src.matching.stage_a_decisions import decide, reason
from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.storage.scan_store import ScanStore
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_repository import MobileJobs


@pytest.mark.parametrize("slug,title,requirements", [
    ("f5.57b", "Backend Team Leader", "6+ years of professional software engineering experience; 2+ years leading a team."),
    ("d7.375", "DevOps Team Leader", "7+ years of DevOps experience, including at least two years managing engineers."),
    ("5c.471", "Software Development Team Leader", "3–5 years of proven team lead experience."),
    ("e5.470", "Full-Stack Developer Maternity Leave Replacement 8 months", "1–2 years of hands-on software development experience. A degree in Computer Science or a related field."),
])
def test_earnix_not_possible(slug, title, requirements):
    job = JobPosting(title, "Earnix", "Ramat Gan, Israel", f"https://earnix.com/career/{slug}/",
                     "Build and maintain software products.", requirements)
    assert decide(job, PROFILE) == ("excluded", "not_reviewable_student")


@pytest.mark.parametrize("title,requirements", [
    ("Algorithm Developer Student",
     "Currently studying Computer Science or Software Engineering. At least two years remaining until graduation."),
    ("מפתח/ת תוכנה – משרת סטודנט/ית (מ/נ)", "Programming in Python and C++."),
])
def test_authoritative_record_shared_and_lifecycle_preserved(tmp_path, monkeypatch, title, requirements):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("CANDIDATE_PROFILE_JSON", json.dumps(dict(
        location="Israel", skills=[], experience_skills=[], project_skills=[],
        education_level="B.Sc. in Software Engineering (in progress)",
    )))
    db = tmp_path / "jobs.db"
    repo = JobRepository(db)
    repo.initialize()
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification text")
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason text")
    scan = ScanStore(repo)
    scan.migrate()
    job = JobPosting(title, "Example", "Jerusalem, Israel",
                     "https://example.test/algorithm-student",
                     "Develop automotive algorithms in C++ and Python.",
                     requirements)
    assert scan.save_discovery(job, "2026-12-18T11:17:00+02:00")
    assert repo.get_by_id(job.id).stage_a_classification == "possible"
    assert MobileJobs(sqlite_path=str(db)).get_by_id(job.id).stage_a_classification == "possible"
    batch = scan.prepare_batch("2026-12-18T11:17:00+02:00")
    result = _cloud_recommendations(SimpleNamespace(new_jobs=batch))
    assert len(result) == 1 and result[0].eligibility_status == "potentially_eligible"
    assert result[0].eligibility_reason == reason(job)
    other = JobPosting(job.title + " unclassified", "Example", "Jerusalem", "https://example.test/unclassified",
                       job.description, job.requirements)
    repo.save(other)
    assert len(_cloud_recommendations(SimpleNamespace(new_jobs=[other]))) == 0
    desktop = TestClient(create_app(db, notification_recipient_updater=None,
                                    personal_notes_database_path=tmp_path / "notes.db"),
                         base_url="http://127.0.0.1")
    home = desktop.get("/?relevance=possible")
    assert home.status_code == 200 and job.title in home.text and reason(job) in home.text
    assert other.title not in home.text
    host, owner = "demo.example.ts.net", "owner@example.test"
    mobile_app = create_mobile_app(MobileJobs(sqlite_path=str(db)), MobileAccess(host, owner),
                                   shared_triage_path=tmp_path / "desktop_job_triage.db")
    with TestClient(mobile_app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as phone:
        listing = phone.get("/?view=possible")
        assert listing.status_code == 200 and job.title in listing.text and reason(job) in listing.text
        assert other.title not in listing.text
    repo.update_status(job.id, "applied")
    assert not scan.save_discovery(job, "2026-12-18T11:17:00+02:00")
    assert repo.get_by_id(job.id).status == "applied"
    assert not _cloud_recommendations(SimpleNamespace(new_jobs=scan.prepare_batch("2026-12-18T11:17:00+02:00")))
    scan.close()


@pytest.fixture
def placeholder_store(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("CANDIDATE_PROFILE_JSON", json.dumps(dict(
        location="Israel", skills=[], experience_skills=[], project_skills=[],
        education_level="B.Sc. in Software Engineering (in progress)",
    )))
    db = tmp_path / "jobs.db"
    repo = JobRepository(db)
    repo.initialize()
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification text")
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason text")
    scan = ScanStore(repo)
    scan.migrate()
    yield repo, scan, db
    scan.close()


def apple_listing(**overrides):
    data = dict(title="Formal Verification student", company="Apple", location="Herzliya",
                source="https://jobs.apple.com/en-il/search?location=israel-ISR",
                job_url="https://jobs.apple.com/en-il/details/123456789-9999/formal-verification-student")
    data.update(overrides)
    return JobPosting(**data)


def test_missing_apple_detail_shared_review_and_first_verified(placeholder_store):
    repo, scan, db = placeholder_store
    from src.matching.stage_a_decisions import MISSING_DETAIL, stored
    slot = "2026-12-24T11:17:00+02:00"
    job = apple_listing(description="Access denied")
    assert scan.save_discovery(job, slot, detail_verified=False)
    row = repo.get_by_id(job.id)
    assert stored(row) == MISSING_DETAIL
    assert "full details could not be verified" in reason(row)
    assert not row.description and not row.requirements
    assert stored(MobileJobs(sqlite_path=str(db)).get_by_id(job.id)) == MISSING_DETAIL
    desktop = TestClient(create_app(db, notification_recipient_updater=None,
                                    personal_notes_database_path=db.parent / "notes.db"),
                         base_url="http://127.0.0.1")
    home = desktop.get("/?relevance=possible")
    assert home.status_code == 200 and job.title in home.text and reason(job) in home.text
    host, owner = "demo.example.ts.net", "owner@example.test"
    mobile_app = create_mobile_app(MobileJobs(sqlite_path=str(db)), MobileAccess(host, owner),
                                   shared_triage_path=db.parent / "desktop_job_triage.db")
    with TestClient(mobile_app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as phone:
        listing = phone.get("/?view=possible")
        assert listing.status_code == 200 and job.title in listing.text and reason(job) in listing.text
    batch = scan.prepare_batch(slot)
    assert _cloud_recommendations(SimpleNamespace(new_jobs=batch))[0].eligibility_reason == reason(job)
    repo.update_status(job.id, "applied")
    verified = apple_listing(description="Develop mathematical proofs using model checking to find RTL bugs.",
                             requirements="Excellent graduates from leading universities. Strong analytical thinking.")
    assert not scan.save_discovery(verified, slot)
    saved = repo.get_by_id(job.id)
    assert stored(saved) == ("possible", "confirm_study_evidence")
    assert "full details could not be verified" not in reason(saved)
    assert saved.status == "applied"
    assert scan.execute("SELECT COUNT(*) AS n FROM notification_outbox").fetchone()["n"] == 1
    assert json.loads(scan.execute("SELECT snapshot FROM notification_outbox").fetchone()["snapshot"])["stage_a_reason"] == MISSING_DETAIL[1]


@pytest.mark.parametrize("changes", [
    {"title": "Senior Formal Verification Student"},
    {"title": "Student"},
    {"location": "Galway, Ireland"},
    {"location": "Unknown"},
    {"job_url": "https://example.test/en-il/details/123456789-9999"},
    {"source": "https://example.test/"},
])
def test_unverified_listing_guard(placeholder_store, changes):
    repo, scan, _ = placeholder_store
    job = apple_listing(**changes)
    assert scan.save_discovery(job, "slot", detail_verified=False)
    assert repo.get_by_id(job.id).stage_a_classification is None


def test_undecided_existing_placeholder_only(placeholder_store, monkeypatch):
    repo, scan, _ = placeholder_store
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "0")
    job = apple_listing()
    assert scan.save_discovery(job, "old", detail_verified=False)
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    assert not scan.save_discovery(apple_listing(), "new", detail_verified=False)
    assert repo.get_by_id(job.id).stage_a_reason == "confirm_study_evidence"
    assert scan.execute("SELECT COUNT(*) AS n FROM notification_outbox").fetchone()["n"] == 1
    assert json.loads(scan.execute("SELECT snapshot FROM notification_outbox").fetchone()["snapshot"])["stage_a_reason"] == "confirm_study_evidence"
    verified = apple_listing(description="Develop RTL proofs using model checking.", requirements="Must have 5 years of professional work experience.")
    assert not scan.save_discovery(verified, "new")
    assert repo.get_by_id(job.id).stage_a_classification == "excluded"
    assert not scan.save_discovery(apple_listing(), "new", detail_verified=False)
    assert repo.get_by_id(job.id).stage_a_classification == "excluded"


def apple_missing_worker(company, timeout, pages, headless, pipe):
    pipe.send(("job", True, apple_listing(), False))
    pipe.send(("error", "JobDetailUnavailable"))
    pipe.close()


def apple_verified_legacy_rejected_worker(company, timeout, pages, headless, pipe):
    pipe.send(("job", False, apple_listing(
        description="Develop mathematical proofs using model checking to find RTL bugs.",
        requirements="Excellent graduates from leading universities. Strong analytical thinking.",
    ), True))
    pipe.send(("done",))
    pipe.close()


def test_budgeted_apple_placeholder_recovery(placeholder_store, monkeypatch):
    from src.models import Company
    from src.scrapers.budgeted_scan import scan_with_budgets
    repo, scan, db = placeholder_store
    company = Company("Apple", "https://jobs.apple.com/en-il/search?location=israel-ISR")
    slot = "2026-12-24T11:17:00+02:00"
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "0")
    initial = scan_with_budgets([company], scan, scan.start_run(slot), slot, worker=apple_missing_worker)
    assert initial.failures == 1 and len(initial.new_jobs) == 1
    item = initial.new_jobs[0]
    assert repo.get_by_id(item.id).stage_a_reason is None
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    later = scan_with_budgets([company], scan, scan.start_run(slot), slot,
                              worker=apple_verified_legacy_rejected_worker)
    assert later.failures == 0 and not later.new_jobs
    saved = repo.get_by_id(item.id)
    assert not saved.is_relevant
    assert saved.stage_a_classification == "possible" and saved.stage_a_reason == "confirm_study_evidence"
    desktop = TestClient(create_app(db, notification_recipient_updater=None,
                                    personal_notes_database_path=db.parent / "notes.db"),
                         base_url="http://127.0.0.1")
    assert saved.title in desktop.get("/?relevance=possible").text
    assert scan.execute("SELECT COUNT(*) AS n FROM notification_outbox").fetchone()["n"] == 1
