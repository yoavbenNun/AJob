"""Public identity routes with fictional candidate, details and lifecycle data."""
from dataclasses import replace
from datetime import date, datetime, time
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from src.main import _cloud_recommendations
from src.models import JobPosting
from src.requisition_identity import earnix_comeet_position
from src.storage.job_repository import JobRepository
from src.storage.scan_store import ScanStore
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_repository import MobileJobs


TITLE = "Automation Engineer - Student Position"
COMPANY = "https://earnix.com/career/{}/automation-engineer-student-position"
ATS = "https://www.comeet.com/jobs/earnix/93.00B/automation-engineer---student-position/{}"
# The first-party HTML binds these independent apply-form UIDs to tenant 93.00B.
ALPHA = "36.57c"  # Public ATS display ID S0005; not used for matching.
BETA = "fd.573"   # The separate S0002 requisition; equality uses the ATS UID.
SLOT = "2026-12-18T11:17:00+02:00"


def posting(url, company="Earnix", **overrides):
    job = JobPosting(TITLE, company, "Ramat Gan, Israel", url,
                     "Develop and maintain software automation in Python.",
                     "Currently enrolled in a Software Engineering degree.")
    return replace(job, **overrides)


@pytest.fixture
def discovery(tmp_path, monkeypatch):
    class FrozenDate(date):
        @classmethod
        def today(cls):
            return date(2026, 12, 18)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.combine(date(2026, 12, 18), time(12), tzinfo=tz)

    monkeypatch.setattr("src.matching.eligibility.date", FrozenDate)
    monkeypatch.setattr("src.matching.eligibility.datetime", FrozenDatetime)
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
    store = ScanStore(repo)
    store.migrate()
    try:
        yield repo, store
    finally:
        store.close()


@pytest.mark.parametrize("first_route,alias_route", [(COMPANY, ATS), (ATS, COMPANY)])
def test_cross_host_aliases_collapse_but_distinct_same_titles_do_not(
    discovery, first_route, alias_route
):
    repo, store = discovery
    primary = [posting(first_route.format(uid)) for uid in (ALPHA, BETA)]
    aliases = [posting(alias_route.format(uid.upper())) for uid in (ALPHA, BETA)]
    assert [store.save_discovery(job, SLOT) for job in primary + aliases] == [True, True, False, False]
    assert [job.id for job in aliases] == [job.id for job in primary]
    assert primary[0].id != primary[1].id
    assert len(repo.list_all()) == 2
    assert len(store.prepare_batch(SLOT)) == 2
    assert store.requisition_aliases_avoided == 2
    # Re-running the same cross-host batch neither creates a job nor appends an alert.
    assert not any(store.save_discovery(posting(url.format(uid)), "later") for url in (ATS, COMPANY)
                   for uid in (ALPHA, BETA))
    assert len(store.execute("SELECT job_id FROM notification_outbox").fetchall()) == 2
    assert store.requisition_aliases_avoided == 4


def test_known_alias_never_changes_original_evidence_status_decision_or_outbox(discovery):
    repo, store = discovery
    first = posting(COMPANY.format(ALPHA))
    assert store.save_discovery(first, SLOT)
    repo.update_status(first.id, "applied")
    original = repo.get_by_id(first.id)
    assert original.stage_a_classification == "relevant" and original.stage_a_reason == "verified_student"
    frozen = store.execute("SELECT snapshot FROM notification_outbox WHERE job_id=?", (first.id,)).fetchone()[0]
    alias_url = ATS.format(ALPHA.upper())
    newer = posting(alias_url, title="Different title", location="London, UK",
                    requirements="Mandatory two years of experience.")
    assert not store.save_discovery(newer, "later")
    assert not store.save_discovery(posting(alias_url), "later", detail_verified=False)
    assert newer.id == first.id and newer.job_url == alias_url
    assert not store.save_discovery(newer, "later-again")
    assert repo.get_by_id(first.id) == original
    assert store.execute("SELECT snapshot FROM notification_outbox WHERE job_id=?", (first.id,)).fetchone()[0] == frozen
    assert not _cloud_recommendations(SimpleNamespace(new_jobs=store.prepare_batch(SLOT)))


@pytest.mark.parametrize("company,url", [
    ("Other Employer", ATS.format(ALPHA)),
    ("Earnix", ATS.format(ALPHA).replace("/earnix/", "/other/")),
    ("Earnix", ATS.format(ALPHA).replace("93.00B", "93.00C")),
    ("Earnix", ATS.format(ALPHA).replace("www.comeet.com", "comeet.example")),
    ("Earnix", COMPANY.format(ALPHA).replace("earnix.com", "earnix.com.example")),
    ("Earnix", ATS.format("S0005")),
    ("Earnix", COMPANY.format("unknown")),
    ("Earnix", COMPANY.format(ALPHA) + "?jobid=FD.573"),
    ("Earnix", COMPANY.format(ALPHA) + "?jobid=36.57C&JOBID=36.57C"),
    ("Earnix", COMPANY.format(ALPHA) + "?requisition_id=FD.573"),
    ("Earnix", COMPANY.format(ALPHA) + "?slug=another-job"),
    ("Earnix", ATS.format(ALPHA) + "?jobid=FD.573"),
    ("Earnix", COMPANY.format(ALPHA).replace("https://", "http://")),
    ("Earnix", COMPANY.format(ALPHA).replace("earnix.com", "someone@earnix.com")),
])
def test_unproven_or_conflicting_inputs_stay_separate(discovery, company, url):
    repo, store = discovery
    first = posting(COMPANY.format(ALPHA))
    other = posting(url, company=company)
    assert earnix_comeet_position(company, url) is None
    assert store.save_discovery(first, SLOT)
    assert store.save_discovery(other, SLOT)
    assert first.id != other.id and len(repo.list_all()) == 2


def test_known_tracking_and_confirming_query_do_not_change_identity():
    repeated = COMPANY.format(ALPHA) + "/?utm_source=search&employee=&jobid=36.57C&slug=automation-engineer-student-position"
    assert earnix_comeet_position(" Earnix ", repeated) == ALPHA
    assert earnix_comeet_position("Earnix", ATS.format(ALPHA.upper()) + "?utm_medium=search") == ALPHA


def test_existing_duplicate_rows_are_not_rewritten_or_selected_at_random(discovery):
    repo, store = discovery
    first = posting(COMPANY.format(ALPHA), status="ignored")
    second = posting(ATS.format(ALPHA.upper()), status="applied")
    # Model legacy rows inserted through exact URL storage before A4.
    repo.save(first)
    repo.save(second)
    originals = [repo.get_by_id(first.id), repo.get_by_id(second.id)]
    alias = posting(ATS.format(ALPHA.upper()).replace("engineer---student", "engineer-student"))
    assert not store.save_discovery(alias, SLOT)
    assert alias.id is None
    assert store.requisition_aliases_avoided == 1
    assert len(repo.list_all()) == 2
    assert store.prepare_batch(SLOT) == []
    assert [repo.get_by_id(first.id), repo.get_by_id(second.id)] == originals


def test_scheduled_digest_and_independent_dashboards_show_distinct_ids_once(
    discovery, tmp_path
):
    repo, store = discovery
    primary = [posting(COMPANY.format(uid)) for uid in (ALPHA, BETA)]
    aliases = [posting(ATS.format(uid.upper())) for uid in (ALPHA, BETA)]
    for job in primary:
        assert store.save_discovery(job, SLOT)
    for job in aliases:
        assert not store.save_discovery(job, SLOT)
    result = _cloud_recommendations(SimpleNamespace(new_jobs=store.prepare_batch(SLOT)))
    assert len(result) == 2

    desktop = TestClient(create_app(repo.database_path, notification_recipient_updater=None,
                                    personal_notes_database_path=tmp_path / "notes.db"),
                         base_url="http://127.0.0.1")
    home = desktop.get("/")
    assert home.status_code == 200
    for job in primary:
        assert job.job_url in home.text
    for uid in (ALPHA, BETA):
        assert ATS.format(uid.upper()) not in home.text

    host, owner = "demo.example.ts.net", "owner@example.test"
    app = create_mobile_app(MobileJobs(sqlite_path=str(repo.database_path)), MobileAccess(host, owner),
                            shared_triage_path=tmp_path / "triage.db")
    with TestClient(app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as mobile:
        response = mobile.get("/")
        assert response.status_code == 200
        for job in primary:
            assert job.job_url in response.text
        assert "comeet.com/jobs/earnix" not in response.text


def test_exact_url_remains_the_first_identity_even_if_other_employer_has_same_path(discovery):
    repo, store = discovery
    company_url = posting(COMPANY.format(ALPHA))
    occupied_ats_url = posting(ATS.format(ALPHA.upper()), company="Synthetic")
    assert store.save_discovery(company_url, SLOT)
    assert store.save_discovery(occupied_ats_url, SLOT)
    existing = posting(occupied_ats_url.job_url)
    assert not store.save_discovery(existing, SLOT)
    assert existing.id == occupied_ats_url.id != company_url.id
    assert len(repo.list_all()) == 2
