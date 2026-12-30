"""Synthetic scheduled provider composition; no network, credentials or live DB."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.stage0_benchmark import PROFILE
from src.main import _cloud_recommendations
from src.matching.stage_a_decisions import MISSING_DETAIL, PROVIDER_ONLY_SOURCE, reason
from src.models import Company, JobPosting
from src.notifications.email_notifier import SmtpSettings, compose_scan_summary
from src.notifications.goozali import FLAG, GoozaliBatch, GoozaliHint
from src.notifications.provider_job_identity import trusted_provider_job_identity
from src.scrapers.budgeted_scan import DurableSummary
from src.scheduling.goozali_window import run_provider_window
from src.scheduling.window_runner import scheduled_tick, _summary
from src.storage.job_repository import JobRepository
from src.storage.provider_discovery import ingest_provider_company
from src.storage.provider_quota import ProviderLedger, provider_report_for_slot
from src.storage.window_store import WindowStore, LeaseLost
from src.web.local_job_import import LocalJobs, LOCAL_ID_BASE


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 30, 6, 17, tzinfo=timezone.utc)
    def __call__(self):
        return self.value
    def monotonic(self):
        return self.value.timestamp()
    def sleep(self, seconds):
        self.value += timedelta(seconds=seconds)


BASE = "https://marvell.wd1.myworkdayjobs.com"
URL = BASE + "/en-GB/marvellcareers/job/Petah-Tikva/Software-Intern_9990001/apply?Country=synthetic"
DIRECT_URL = f"{BASE}/en-US/MarvellCareers/job/Petah-Tikva/Intern_9990001"
HINT = GoozaliHint(
    "00000000-0000-4000-8000-000000000001", "Marvell", "Software Engineer Intern",
    "Petah Tikva, Israel", URL, "Develop Python software and test algorithms for an internal engineering project.",
    "Currently pursuing a B.Sc. in Computer Science or Software Engineering. Python and Git. 20 hours per week.",
    "Part time", 0, detail_confirmed=True,
)
SETTINGS = SmtpSettings("localhost", 25, "", "", "from@example.test", "to@example.test", False)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("GOOZALI_API_KEY", "gzj_synthetic_fixture")
    for key in ("DATABASE_URL", "AJOB_LOCAL_JOB_HTTPS", "RESUME_DIRECTORY"):
        monkeypatch.delenv(key, raising=False)
    repository = JobRepository(tmp_path / "jobs.db")
    repository.initialize()
    with sqlite3.connect(tmp_path / "jobs.db") as con:
        con.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification TEXT")
        con.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason TEXT")
    clock = Clock()
    store = WindowStore(repository, clock)
    store.migrate()
    store.seed_windows()
    try:
        yield store, repository, clock
    finally:
        store.close()


def claim(store, metric="Direct"):
    slot, run, _ = store.claim_window()
    store.record_metrics(run, metric, {"status": "full", "discovered_unique": 17})
    return slot, run


def finish(store, run):
    return store.finish_window(run, DurableSummary(status="full"), ["Direct"])


def fetch_row(hint):
    return {"id": hint.provider_id, "company": {"name": hint.company}, "title": hint.title,
            "city": hint.city, "applyUrl": hint.apply_url, "open": True,
            "postedOnGoozali": hint.posted_on_goozali, "aboutRole": hint.about_role,
            "requirements": hint.requirements, "employmentType": hint.employment_type,
            "experienceYears": {"min": hint.experience_min}}


def packet(rows, page=1, *, more=False, size=25, total=None, calls=1, **extra):
    return ({"jobs": rows, "page": page, "pageSize": size, "total": len(rows) if total is None else total,
             "hasMore": more, "asOf": None, "degraded": False, "capped": False} | extra,
            {"X-Goozali-Plan": "plus", "X-Goozali-Calls-Today": str(calls), "X-Goozali-Daily-Limit": "500"})


def detail_packet(hint=HINT, calls=2, **changes):
    row = fetch_row(hint)
    row["description"] = hint.about_role
    return {"job": row | changes, "degraded": False}, {
        "X-Goozali-Plan": "plus", "X-Goozali-Calls-Today": str(calls),
        "X-Goozali-Daily-Limit": "500"}


def run(store, run_id, slot, clock, transport, **kwargs):
    return run_provider_window(store, run_id, slot, seconds=300, cancelled=lambda: False,
                               profile=PROFILE, transport=transport, monotonic=clock.monotonic,
                               sleep=clock.sleep, **kwargs)


def ingest(store, slot, hints=(HINT,), state="complete", write=True):
    return ingest_provider_company(store, slot, GoozaliBatch(state, "company", hints), PROFILE,
                                    store.clock(), write=write)


def test_transactional_possible_and_normal_mail(environment):
    store, repo, clock = environment
    slot, run_id = claim(store)
    assert ingest(store, slot) == {"inserted": 1}
    assert ingest(store, slot) == {"duplicate": 1}
    job, = repo.list_all()
    assert job.source == PROVIDER_ONLY_SOURCE and not job.is_relevant
    assert (job.stage_a_classification, job.stage_a_reason) == MISSING_DETAIL
    assert job.status == "new"
    outbox = store.execute("SELECT origin_slot,snapshot FROM notification_outbox").fetchall()
    assert len(outbox) == 1 and outbox[0]["origin_slot"] == slot
    assert json.loads(outbox[0]["snapshot"])["source"] == PROVIDER_ONLY_SOURCE
    assert finish(store, run_id) == {"completed": 1, "expected": 1, "deferred": 0}
    summary = _summary(store, slot)
    summary.new_jobs = store.prepare_batch(slot)
    rec, = _cloud_recommendations(summary)
    assert rec.eligibility_status == "potentially_eligible" and rec.source_credit == "Jobs data: Goozali"
    content = compose_scan_summary(SETTINGS, summary, (rec,)).get_content()
    assert "Goozali listing; confirm employer details, work hours and student eligibility." in content
    assert content.count("Jobs data: Goozali") == 1


def test_existing_direct_workday_variant_never_updated(environment):
    store, repo, _ = environment
    old_id = repo.save(JobPosting("Already applied", "Marvell", HINT.city, DIRECT_URL,
                                    "Old direct evidence", status="applied", source="direct"))
    original = repo.get_by_id(old_id)
    slot, _ = claim(store)
    assert ingest(store, slot) == {"duplicate": 1}
    assert repo.list_all() == [original] and not store.execute("SELECT 1 FROM notification_outbox").fetchone()


def test_later_direct_rediscovery_does_not_duplicate_or_rewrite_provider(environment):
    store, repo, _ = environment
    slot, _ = claim(store)
    assert ingest(store, slot) == {"inserted": 1}
    original, = repo.list_all()
    repo.update_status(original.id, "reviewed")
    original = repo.get_by_id(original.id)
    direct = JobPosting("Official renamed role", "Marvell", HINT.city, DIRECT_URL,
                        "New verified description.", "B.Sc. Software Engineering", "direct")
    assert not store.save_discovery(direct, slot)
    store.reject_known(original.job_url)
    assert direct.id == original.id and repo.list_all() == [original]
    assert store.execute("SELECT COUNT(*) AS n FROM notification_outbox").fetchone()["n"] == 1


@pytest.mark.parametrize("company,url,canonical", [
    ("Texas Instruments", "https://edbz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/98765432?source=synthetic", "Texas Instruments"),
    ("CEVA", "https://www.ceva-ip.com/career/position/AA.AAA/", "CEVA"),
    ("HPE", "https://hpe.wd5.myworkdayjobs.com/en-GB/Jobsathpe/job/Haifa/Software-Intern_9998765", "HPE"),
])
def test_exact_provider_labels_to_registry_canonical_company(environment, company, url, canonical):
    store, repo, _ = environment
    slot, _ = claim(store)
    assert ingest(store, slot, (replace(HINT, company=company, apply_url=url),)) == {"inserted": 1}
    assert repo.list_all()[0].company == canonical


@pytest.mark.parametrize("changes,expected", [
    ({"city": "London, UK"}, "excluded"),
    ({"city": "Jerusalem, Israel"}, "excluded"),
    ({"employment_type": "Full Time", "detail_confirmed": False}, "excluded"),
    ({"requirements": "Full-time work only."}, "excluded"),
    ({"experience_min": 2}, "excluded"),
    ({"apply_url": "https://example.test/attacker"}, "unverified_identity"),
    ({"company": "Outside Scope"}, "outside_scope"),
])
def test_negative_evidence_cannot_insert_or_queue(environment, changes, expected):
    store, repo, _ = environment
    slot, _ = claim(store)
    assert ingest(store, slot, (replace(HINT, **changes),)) == {expected: 1}
    assert not repo.list_all() and not store.execute("SELECT 1 FROM notification_outbox").fetchone()


def test_incomplete_and_preview_do_not_write(environment):
    store, repo, _ = environment
    slot, _ = claim(store)
    assert ingest(store, slot, state="degraded") == {"incomplete": 1}
    assert ingest(store, slot, write=False) == {"possible_preview": 1}
    assert not repo.list_all()


def test_unverified_legacy_duplicate_risk_is_not_title_merge(environment):
    store, repo, _ = environment
    old_id = repo.save(JobPosting(HINT.title, "Marvell", HINT.city,
                                   BASE + "/unknown-route/123", status="applied"))
    original = repo.get_by_id(old_id)
    slot, _ = claim(store)
    assert ingest(store, slot) == {"unverified_duplicate_risk": 1}
    assert repo.list_all() == [original]


def test_conflicting_claims_same_requisition_not_inserted(environment):
    store, repo, _ = environment
    slot, _ = claim(store)
    variant = replace(HINT, provider_id="00000000-0000-4000-8000-000000000002",
                      apply_url=DIRECT_URL, city="London, UK")
    assert ingest(store, slot, (HINT, variant)) == {"conflicting_claims": 1}
    assert not repo.list_all()


def test_existing_manual_marvell_alias_wins_display_without_data_updates(environment, tmp_path):
    store, repo, _ = environment
    local = LocalJobs(repo, tmp_path / "manual.db")
    assert local.add({"url": DIRECT_URL, "company": "Marvell Technology", "title": HINT.title,
                      "location": HINT.city, "description": HINT.about_role, "requirements": HINT.requirements})
    manual, = local.list_all()
    assert manual.id > LOCAL_ID_BASE
    local.update_status(manual.id, "applied")
    before = local.get_by_id(manual.id)
    slot, _ = claim(store)
    assert ingest(store, slot) == {"inserted": 1}
    assert len(repo.list_all()) == 1 and repo.list_all()[0].source == PROVIDER_ONLY_SOURCE
    assert local.list_all() == [before] and local.list_current() == [before]
    # The cloud cannot see manual-only data, but local identity/status stays owned.
    assert local.get_by_id(manual.id) == before and before.status == "applied"


def test_52_exact_company_lookups_separate_from_direct_coverage(environment):
    store, repo, clock = environment
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        query = parse_qs(urlsplit(url).query)
        if urlsplit(url).path != "/api/v1/jobs":
            assert urlsplit(url).path == "/api/v1/jobs/" + HINT.provider_id
            calls.append("detail")
            return detail_packet(calls=len(calls))
        name, = query["company"]
        calls.append(name)
        rows = [fetch_row(HINT)] if name == "Marvell" else []
        return packet(rows, calls=len(calls))
    report = run(store, run_id, slot, clock, transport)
    assert report["state"] == "complete" and report["expected"] == report["completed"] == 52
    assert len(calls) == len(set(calls)) == 53 and report["counts"]["inserted"] == 1
    assert report["counts"]["detail_complete"] == 1
    assert report["pass_calls"] == report["day_reserved"] == 53
    direct = store.execute("SELECT company,metrics FROM scan_source_metrics WHERE run_id=?", (run_id,)).fetchall()
    assert len(direct) == 1 and direct[0]["company"] == "Direct"
    assert json.loads(direct[0]["metrics"])["discovered_unique"] == 17
    assert finish(store, run_id)["expected"] == 1
    assert store.report(1)[0]["provider_discovery"]["completed"] == 52
    summary = _summary(store, slot)
    summary.new_jobs = store.prepare_batch(slot)
    body = compose_scan_summary(SETTINGS, summary, _cloud_recommendations(summary)).get_content()
    assert "1/1 sources completed" in body and "52/52 company lookups complete" in body
    assert "Jobs data: Goozali" in body


def test_company_page_reservation_and_partial_no_false_completeness(environment, monkeypatch):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE",
                        {"NVIDIA": "NVIDIA", "Marvell": "Marvell", "Cisco": "Cisco"})
    monkeypatch.setattr("src.storage.provider_quota.PER_PASS_CALLS", 4)
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        query = parse_qs(urlsplit(url).query)
        name, = query["company"]
        page = int(query["page"][0])
        calls.append((name, page))
        if name == "NVIDIA":
            item = replace(HINT, company=name, provider_id=f"00000000-0000-4000-8000-{page:012d}")
            return packet([fetch_row(item)], page, more=True, size=1, total=5, calls=len(calls))
        return packet([], page, calls=len(calls))
    report = run(store, run_id, slot, clock, transport)
    assert report["state"] == "partial" and report["completed"] == 2
    assert calls == [("NVIDIA", 1), ("NVIDIA", 2), ("Marvell", 1), ("Cisco", 1)]
    assert report["companies"]["NVIDIA"]["state"] == "page_limit"
    assert not repo.list_all()


@pytest.mark.parametrize(("status", "expected_state"), [(429, "rate_limited"), (503, "unavailable"), (500, "unavailable")])
def test_rate_limit_persisted_across_retry_and_later_window(environment, monkeypatch, status, expected_state):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell"})
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        raise HTTPError(url, HTTPErrorStatus, "synthetic", {"Retry-After": "14400"}, None)
    HTTPErrorStatus = status
    report = run(store, run_id, slot, clock, transport)
    assert report["state"] == "partial_" + expected_state and len(calls) == 1
    # Direct partial recovery still does not restart the provider pass.
    store.record_metrics(run_id, "Direct", {"status": "partial", "goozali_provider": report})
    store.finish_window(run_id, DurableSummary(status="partial"), ["Direct"])
    clock.sleep(360)
    same, retry = claim(store)
    assert same == slot
    assert run(store, retry, same, clock, transport) is None
    finish(store, retry)
    clock.value = datetime(2026, 12, 30, 9, 17, tzinfo=timezone.utc)
    later, new_run = claim(store)
    new_report = run(store, new_run, later, clock, transport)
    assert new_report["state"] == "partial_cooldown" and len(calls) == 1
    assert not repo.list_all()


def test_daily_quota_survives_separate_regular_windows(environment, monkeypatch):
    store, _, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell"})
    monkeypatch.setattr("src.storage.provider_quota.PER_DAY_CALLS", 2)
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        return packet([], calls=len(calls))
    for hour in (6, 9, 14):
        clock.value = datetime(2026, 12, 30, hour, 17, tzinfo=timezone.utc)
        slot, run_id = claim(store)
        report = run(store, run_id, slot, clock, transport)
        finish(store, run_id)
    assert len(calls) == 2 and report["state"] == "partial_quota"
    assert report["day_reserved"] == 2 and report["pass_calls"] == 0


def test_expired_owner_cannot_reserve_network_budget(environment):
    store, _, clock = environment
    slot, run_id = claim(store)
    ledger = ProviderLedger.claim(store, run_id, slot, 52)
    clock.sleep(180)
    with pytest.raises(LeaseLost):
        ledger.reserve()
    persisted = provider_report_for_slot(store, slot)
    assert persisted["pass_calls"] == 0


def test_feature_off_does_not_touch_provider_or_change_direct_tick(environment, monkeypatch):
    store, repo, clock = environment
    monkeypatch.delenv(FLAG)
    slot, run_id = claim(store)
    assert run(store, run_id, slot, clock, lambda *args: pytest.fail("network")) is None
    assert provider_report_for_slot(store, slot) is None
    assert ingest(store, slot) == {"disabled": 1}
    assert not repo.list_all()

def test_actual_scheduled_tick_email_and_both_dashboard_routes(environment, monkeypatch, tmp_path):
    from starlette.testclient import TestClient
    from src.web.app import create_app
    from src.web.mobile import MobileAccess, create_mobile_app
    from src.web.mobile_repository import MobileJobs

    store, repo, clock = environment
    calls, sent = [], []
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell"})

    def transport(url, key, timeout):
        calls.append(url)
        return (detail_packet(calls=len(calls)) if urlsplit(url).path != "/api/v1/jobs"
                else packet([fetch_row(HINT)], calls=len(calls)))

    def provider_runner(owned_store, run_id, slot, **options):
        return run_provider_window(owned_store, run_id, slot, profile=PROFILE, transport=transport,
                                   monotonic=clock.monotonic, sleep=clock.sleep, **options)

    def scanner(companies, owned_store, run_id, slot, **options):
        assert not options["cancelled"]()
        for company in companies:
            owned_store.record_metrics(run_id, company.name, {"status": "full"})
        return DurableSummary(status="full")

    monkeypatch.setattr("src.scheduling.goozali_window.run_provider_window", provider_runner)
    companies = [Company("Direct", "https://example.test")]
    tick = lambda: scheduled_tick(companies, repo, SETTINGS, recommendations=_cloud_recommendations,
                                 clock=clock, scanner=scanner, sender=lambda _, message: sent.append(message))
    assert tick() == 0
    assert len(calls) == 2 and len(sent) == 1
    assert "Jobs data: Goozali" in sent[0].get_content()
    assert "Goozali listing; confirm employer details, work hours and student eligibility." in sent[0].get_content()
    assert tick() == 0 and len(calls) == 2 and len(sent) == 1
    saved, = repo.list_all()
    assert ingest(store, None, write=False) == {"duplicate": 1}
    db = tmp_path / "jobs.db"
    desktop = TestClient(create_app(db, notification_recipient_updater=None,
                                   personal_notes_database_path=tmp_path / "notes.db"),
                         base_url="http://127.0.0.1")
    home = desktop.get("/?relevance=possible")
    assert home.status_code == 200 and saved.title in home.text
    assert "Jobs data: Goozali" in home.text and reason(saved) in home.text
    host, owner = "demo.example.ts.net", "owner@example.test"
    app = create_mobile_app(MobileJobs(sqlite_path=str(db)), MobileAccess(host, owner),
                            shared_triage_path=tmp_path / "desktop_job_triage.db")
    with TestClient(app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as phone:
        listing = phone.get("/?view=possible")
        assert listing.status_code == 200 and saved.title in listing.text
        assert "Jobs data: Goozali" in listing.text and reason(saved) in listing.text


@pytest.mark.parametrize("limit,stop", [
    ({"X-RateLimit-Remaining": "0", "Retry-After": "14400"}, "minute_budget_exhausted"),
    ({"X-Goozali-Calls-Today": "3", "X-Goozali-Daily-Limit": "3"}, "quota_exhausted"),
])
def test_complete_final_page_exhaustion_stops_next_company_and_future_slot(environment, monkeypatch, limit, stop):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell", "Cisco": "Cisco"})
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        data, headers = packet([fetch_row(HINT)])
        return data, headers | limit
    report = run(store, run_id, slot, clock, transport)
    assert report["state"] == "partial_" + stop and report["completed"] == 1
    assert len(calls) == 1 and not repo.list_all() and report["counts"]["detail_deferred"] == 1
    finish(store, run_id)
    clock.value = datetime(2026, 12, 30, 9, 17, tzinfo=timezone.utc)
    slot, run_id = claim(store)
    report = run(store, run_id, slot, clock, transport)
    assert report["state"] == "partial_cooldown" and len(calls) == 1


def test_structured_seniority_conflict_held_even_with_intern_title(environment):
    store, repo, clock = environment
    slot, _ = claim(store)
    assert ingest(store, slot, (replace(HINT, seniority_conflict=True),)) == {"excluded": 1}
    assert not repo.list_all()


@pytest.mark.parametrize("changes", [
    {"description": None}, {"description": "Full-time job. Develop Python software."},
    {"description": ""},
    {"id": "00000000-0000-4000-8000-000000000009"},
    {"company": {"name": "Cisco"}},
    {"title": "Different student vacancy"}, {"city": "London, UK"},
    {"open": False}, {"isManagerial": True}, {"experienceYears": {"min": 3}},
    {"applyUrl": BASE + "/en-US/MarvellCareers/job/Petah-Tikva/Intern_9998877"},
])
def test_paid_detail_fail_closed_and_no_list_only_insert(environment, monkeypatch, changes):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell"})
    slot, run_id = claim(store)
    listed = replace(HINT, employment_type="Full Time")
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        if urlsplit(url).path == "/api/v1/jobs":
            return packet([fetch_row(listed)], calls=len(calls))
        return detail_packet(listed, len(calls), **changes)
    report = run(store, run_id, slot, clock, transport)
    assert len(calls) == 2 and not repo.list_all()
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()
    assert report["counts"]["detail_requests"] == 1


def test_full_detail_provider_label_uncertainty_still_only_possible(environment, monkeypatch):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell"})
    slot, run_id = claim(store)
    listed = replace(HINT, title="AI Engineer Intern", employment_type="Full Time")
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        if urlsplit(url).path == "/api/v1/jobs":
            return packet([fetch_row(listed)], calls=len(calls))
        return detail_packet(listed, len(calls))
    report = run(store, run_id, slot, clock, transport)
    assert report["counts"]["inserted"] == 1 and report["counts"]["detail_complete"] == 1
    saved, = repo.list_all()
    assert (saved.stage_a_classification, saved.stage_a_reason) == MISSING_DETAIL
    assert not saved.is_relevant and "work hours" in reason(saved)


def test_detail_budget_preserves_future_company_first_page(environment, monkeypatch):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell", "Cisco": "Cisco"})
    monkeypatch.setattr("src.storage.provider_quota.PER_PASS_CALLS", 2)
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        assert urlsplit(url).path == "/api/v1/jobs"
        name, = parse_qs(urlsplit(url).query)["company"]
        return packet([fetch_row(HINT)] if name == "Marvell" else [], calls=len(calls))
    report = run(store, run_id, slot, clock, transport)
    assert len(calls) == 2 and report["completed"] == 2 and report["state"] == "partial_enrichment"
    assert report["counts"]["detail_deferred"] == 1 and not repo.list_all()


def test_detail_rate_limit_stops_other_company_until_cooldown(environment, monkeypatch):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell", "Cisco": "Cisco"})
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        if urlsplit(url).path == "/api/v1/jobs":
            return packet([fetch_row(HINT)], calls=len(calls))
        raise HTTPError(url, 429, "synthetic", {"Retry-After": "14400"}, None)
    report = run(store, run_id, slot, clock, transport)
    assert len(calls) == 2 and report["state"] == "partial_rate_limited"
    assert report["counts"]["detail_rate_limited"] == 1 and not repo.list_all()


@pytest.mark.parametrize("response_state", ["degraded", "not_found"])
def test_detail_degraded_or_missing_never_promotes_list(environment, monkeypatch, response_state):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell"})
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        if urlsplit(url).path == "/api/v1/jobs":
            return packet([fetch_row(HINT)], calls=len(calls))
        if response_state == "not_found":
            raise HTTPError(url, 404, "synthetic", None, None)
        payload, headers = detail_packet(calls=len(calls))
        return payload | {"degraded": True}, headers
    report = run(store, run_id, slot, clock, transport)
    assert report["counts"]["detail_" + response_state] == 1 and len(calls) == 2
    assert not repo.list_all()


def test_exhausted_after_valid_detail_preserves_possible_and_stops_next_company(environment, monkeypatch):
    store, repo, clock = environment
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell", "Cisco": "Cisco"})
    slot, run_id = claim(store)
    calls = []
    def transport(url, key, timeout):
        calls.append(url)
        if urlsplit(url).path == "/api/v1/jobs":
            return packet([fetch_row(HINT)], calls=len(calls))
        payload, headers = detail_packet(calls=len(calls))
        return payload, headers | {"X-RateLimit-Remaining": "0", "Retry-After": "120"}
    report = run(store, run_id, slot, clock, transport)
    assert report["state"] == "partial_minute_budget_exhausted" and len(calls) == 2
    assert report["counts"]["inserted"] == 1 and report["completed"] == 1
    assert len(repo.list_all()) == 1


def test_detail_fetch_refuses_untrusted_or_malformed_identity_before_transport(environment):
    from src.notifications.goozali import fetch_goozali_detail
    for hint in (replace(HINT, provider_id="invalid-id"),
                 replace(HINT, apply_url="https://example.test/unknown"),
                 replace(HINT, company="Outside Scope")):
        detail = fetch_goozali_detail(hint, transport=lambda *args: pytest.fail("network"))
        assert detail.state in {"outside_scope", "unverified_identity"}
