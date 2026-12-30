from dataclasses import replace
import sqlite3

import pytest

from scripts.stage0_benchmark import PROFILE
from src.models import JobPosting
from src.notifications.goozali import CREDIT, FLAG, GoozaliBatch, GoozaliHint
from src.notifications.goozali_promotion import EmployerRoute, run_goozali_promotion
from src.notifications.verified_alert_promotion import VerifiedEmployerPosting
from src.storage.job_repository import JobRepository
from src.storage.scan_store import ScanStore

HINT = GoozaliHint("00000000-0000-4000-8000-000000000001", "Example", "Software Engineering Student",
                   "Tel Aviv, Israel", "https://jobs.example.test/example/jobs/1",
                   "Provider text unverified", "Provider claims no experience needed")
POSTING = VerifiedEmployerPosting("Example", "1", HINT.apply_url, HINT.title, "Tel Aviv, Israel",
                                   "Build and maintain software applications in Python.",
                                   "Currently studying for a B.Sc. in Software Engineering. Available 20 hours per week.")
ROUTES = {"Example": EmployerRoute("jobs.example.test", "/example/jobs/")}


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setattr("src.notifications.goozali_scope.PROVIDER_SCOPE", {"Example": "Example", "Example Ltd": "Example"})
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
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


def promote(store, hints=(HINT,), verifier=lambda identity: POSTING, profile=PROFILE,
            routes=ROUTES, aliases=None, state="complete"):
    return run_goozali_promotion(GoozaliBatch(state, "today", hints), store, profile,
                                 verifier=verifier, employer_routes=routes,
                                 employer_aliases=aliases)


def test_provider_never_promoted_without_independent_verification(storage):
    store, repo = storage
    assert promote(store, verifier=lambda identity: None) == {"unverified": 1}
    assert not repo.list_all()


@pytest.mark.parametrize("flag", [FLAG, "AJOB_STAGE_A_DECISIONS"])
def test_flags_disabled_prevent_verification_and_writes(storage, monkeypatch, flag):
    store, repo = storage
    monkeypatch.delenv(flag)
    assert promote(store, verifier=lambda identity: pytest.fail("verifier called")) == {"disabled": 1}
    assert not repo.list_all()


def test_incomplete_provider_snapshot_never_promoted(storage):
    store, repo = storage
    assert promote(store, state="degraded", verifier=lambda identity: pytest.fail("verifier called")) == {
        "incomplete_provider_snapshot": 1}
    assert not repo.list_all()


@pytest.mark.parametrize("url", [
    "https://jobs.example.test/another-tenant/jobs/1",
    "https://jobs.example.test@example.net/example/jobs/1",
    "https://127.0.0.1/example/jobs/1",
    "http://jobs.example.test/example/jobs/1",
    "https://jobs.example.test/example/jobs/1?next=https://other.test/",
    "https://jobs.example.test/example/jobs/%31",
    "https://jobs.example.test:443/example/jobs/1",
    "https://jobs.example.test/example/jobs/abc",
    "https://jobs.example.test/example/jobs/1#fragment",
])
def test_ambiguous_or_untrusted_url_never_reaches_verifier(storage, url):
    store, repo = storage
    counts = promote(store, (replace(HINT, apply_url=url),),
                     verifier=lambda identity: pytest.fail("unsafe URL"))
    assert counts == {"unverified": 1} and not repo.list_all()


def test_unknown_company_and_exact_alias(storage):
    store, repo = storage
    renamed = replace(HINT, company="Example Ltd")
    assert promote(store, (replace(HINT, company="Outside Phase"),), verifier=lambda identity: pytest.fail("unverified employer")) == {
        "outside_scope": 1}
    assert promote(store, (renamed,), aliases={"Example Ltd": "Example"}) == {"inserted": 1}
    assert repo.list_all()[0].company == "Example"


@pytest.mark.parametrize(("changed", "outcome"), [
    ({"company": "Another"}, "unverified"),
    ({"requisition_id": "2"}, "unverified"),
    ({"canonical_job_url": "https://jobs.example.test/example/jobs/2"}, "unverified"),
    ({"title": "Different Student"}, "unverified"),
    ({"location": "Berlin, Germany"}, "excluded"),
    ({"requirements": "A minimum of 5 years professional software engineering experience."}, "excluded"),
    ({"requirements": "Full-time position."}, "excluded"),
    ({"requirements": "Full-time work only."}, "unverified"),
])
def test_verifier_must_bind_exact_identity_and_independent_eligibility(storage, changed, outcome):
    store, repo = storage
    assert promote(store, verifier=lambda identity: replace(POSTING, **changed)) == {outcome: 1}
    assert not repo.list_all()


def test_stage_a_possible_uses_verified_not_provider_evidence(storage):
    store, repo = storage
    possible = replace(POSTING, requirements="Currently studying Computer Science or Software Engineering. At least two years remaining until graduation.")
    profile = replace(PROFILE, education="Currently studying for a B.Sc. in Software Engineering.")
    assert promote(store, verifier=lambda identity: possible, profile=profile) == {"inserted": 1}
    job, = repo.list_all()
    assert job.stage_a_classification == "possible" and job.stage_a_reason
    assert job.source == CREDIT and job.requirements == possible.requirements
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()


def test_direct_duplicate_preserves_existing_status_and_source(storage):
    store, repo = storage
    old = repo.save(JobPosting("Already discovered", "Example", "Tel Aviv, Israel",
                               HINT.apply_url, "Existing content", source="direct source"))
    repo.update_status(old, "applied")
    prior = repo.get_by_id(old)
    assert promote(store) == {"duplicate": 1}
    assert repo.list_all() == [prior]


def test_exact_duplicate_provider_hints_and_conflicts(storage):
    store, repo = storage
    same = replace(HINT, provider_id="00000000-0000-4000-8000-000000000002")
    bad = replace(same, city="Berlin, Germany")
    assert promote(store, (HINT, bad), verifier=lambda identity: pytest.fail("conflict")) == {
        "conflicting_claims": 1}
    assert not repo.list_all()
    assert promote(store, (HINT, same)) == {"duplicate_provider_claim": 1, "inserted": 1}
    job, = repo.list_all()
    assert job.stage_a_classification == "relevant" and job.source == CREDIT
    assert job.description == POSTING.description
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()


@pytest.mark.parametrize("route", [
    EmployerRoute("127.0.0.1", "/jobs/"),
    EmployerRoute("goozali.com", "/jobs/"),
    EmployerRoute("jobs.example.test", "/../jobs/"),
])
def test_invalid_route_configuration_fails_before_any_fetch(storage, route):
    store, repo = storage
    with pytest.raises(ValueError):
        promote(store, routes={"Example": route}, verifier=lambda identity: pytest.fail("unsafe route"))
    assert not repo.list_all()


@pytest.mark.parametrize("changed", [
    {"employment_type": "Full Time"},
    {"requirements": "At least 3 years of professional software engineering experience required."},
    {"requirements": "Full-time work only."},
])
def test_provider_negative_claims_cannot_be_promoted_by_title(storage, changed):
    store, repo = storage
    assert promote(store, (replace(HINT, **changed),), verifier=lambda identity: pytest.fail("conflicting evidence")) == {
        "provider_claim_requires_review": 1}
    assert not repo.list_all()


def test_provider_credit_and_possible_role_visible_on_both_dashboards(storage, tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from src.web.app import create_app
    from src.web.mobile import MobileAccess, create_mobile_app
    from src.web.mobile_repository import MobileJobs
    for key in ("DATABASE_URL", "AJOB_LOCAL_JOB_HTTPS", "RESUME_DIRECTORY"):
        monkeypatch.delenv(key, raising=False)
    store, repo = storage
    possible = replace(POSTING, requirements="Currently studying Computer Science or Software Engineering. At least two years remaining until graduation.")
    profile = replace(PROFILE, education="Currently studying for a B.Sc. in Software Engineering.")
    assert promote(store, verifier=lambda identity: possible, profile=profile) == {"inserted": 1}
    job, = repo.list_all()
    original_id = repo.save(JobPosting("Original existing role", "Example", "Tel Aviv, Israel",
                                       "https://jobs.example.test/example/jobs/2", source="direct"))
    desktop = TestClient(create_app(tmp_path / "jobs.db", resume_directory=tmp_path / "resumes",
                                    outreach_database_path=tmp_path / "outreach.db",
                                    application_database_path=tmp_path / "apps.db",
                                    personal_notes_database_path=tmp_path / "notes.db",
                                    notification_recipient_updater=None),
                         base_url="http://127.0.0.1")
    host, owner = "demo.example.ts.net", "owner@example.test"
    mobile_app = create_mobile_app(MobileJobs(sqlite_path=str(tmp_path / "jobs.db")), MobileAccess(host, owner),
                                  shared_triage_path=tmp_path / "triage.db")
    with TestClient(mobile_app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as phone:
        for response in (desktop.get("/?relevance=possible"), phone.get("/?view=possible"),
                         desktop.get(f"/jobs/{job.id}"), phone.get(f"/jobs/{job.id}")):
            assert response.status_code == 200 and HINT.title in response.text and CREDIT in response.text
        for response in (desktop.get(f"/jobs/{original_id}"), phone.get(f"/jobs/{original_id}")):
            assert response.status_code == 200 and CREDIT not in response.text


def test_member_posted_job_stays_unverified(storage):
    store, repo = storage
    assert promote(store, (replace(HINT, posted_on_goozali=True),), verifier=lambda identity: pytest.fail("member post")) == {
        "unverified": 1}
    assert not repo.list_all()
