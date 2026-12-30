"""Desktop menu cache uses a single authoritative private snapshot."""
from pathlib import Path
from time import perf_counter
import os
import re
import statistics
import sqlite3

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
import pytest

from src.models import JobPosting
from src.storage.job_repository import JobRepository
from test_manual_apply import setup, served, M, OWNER
from test_balanced_workspace import workspace
from src.web.app import create_app

VIEWS = ("relevant", "possible", "reviewed", "applied", "all")


def seed_decisions(path, decisions):
    # SQLite fixture intentionally predates live Stage A schema; mirror only
    # its two persisted columns in this disposable database.
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification TEXT")
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason TEXT")
        conn.executemany("UPDATE job_postings SET stage_a_classification=?,stage_a_reason=? WHERE id=?", decisions)



def ids(html):
    return re.findall(r'<article class="job-card" data-job-id="(\d+)"', html)


def test_batch_same_exclusive_membership_and_private_revision(setup, monkeypatch):
    fixture, _, _, _, _, _, desktop, _ = setup
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    # Preserve exact provider-only attribution and reason after #142.
    provider = fixture.repository.save(JobPosting(
        "Synthetic Software Student", "Example", "Tel Aviv, Israel",
        "https://example.test/roles/goozali", source="goozali-provider-unverified",
        description="Software student position", requirements="Current software student",
        stage_a_classification="possible", stage_a_reason="confirm_study_evidence"))
    seed_decisions(fixture.database_path,[("possible","confirm_study_evidence",provider)])
    with TestClient(desktop, base_url="http://127.0.0.1:8001") as client:
        baseline = {view: client.get("/", params={"relevance": view}) for view in VIEWS}
        existing = JobRepository.list_all
        calls = []
        def count(repo, *args, **kwargs):
            calls.append(1)
            return existing(repo, *args, **kwargs)
        monkeypatch.setattr(JobRepository, "list_all", count)
        batch = client.get("/?desktop_batch=true")
        assert batch.status_code == 200, batch.text[:1000]
        assert len(calls) == 1
        assert "no-store" in batch.headers["cache-control"]
        body = batch.json()
        seen = []
        for view in VIEWS:
            frag = body["views"][view]["html"]
            assert ids(frag) == ids(baseline[view].text)
            assert len(ids(frag)) == body["views"][view]["count"]
            seen += ids(frag)
            if str(provider) in ids(frag):
                assert "Jobs data: Goozali" in frag
        assert len(seen) == len(set(seen))
        assert str(provider) in ids(body["views"]["possible"]["html"])
        assert "Goozali listing; confirm employer details" in body["views"]["possible"]["html"]
        etag = batch.headers["etag"]
        unchanged = client.get("/?desktop_batch=true", headers={"If-None-Match": etag})
        assert unchanged.status_code == 304 and not unchanged.content
        job = fixture.repository.get_by_id(fixture.job_ids[0])
        job.description += " A new synthetic revision."
        fixture.repository.save(job)
        updated = client.get("/?desktop_batch=true", headers={"If-None-Match": etag})
        assert updated.status_code == 200 and updated.headers["etag"] != etag
        assert client.get("/?desktop_batch=true&location=all").status_code == 400
        assert client.get("/?desktop_batch=true&query=Python").status_code == 400


def test_browser_warm_switch_no_document_requests_and_refresh_after_write(setup):
    fixture, _, _, _, _, _, desktop, mobile = setup
    with served(desktop, False) as origin, sync_playwright() as pw:
        channel = os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser = pw.chromium.launch(headless=True, channel=channel)
        try:
            page = browser.new_page(viewport={"width":1440,"height":900})
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            errors, navigation, batches = [], [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda r: navigation.append(r.url) if r.is_navigation_request() else None)
            page.on("request", lambda r: batches.append(r.url) if "desktop_batch=true" in r.url else None)
            page.goto(origin)
            expect(page.locator("#desktop-tab-results")).to_have_attribute("data-batch-ready","true")
            initial = len(navigation)
            batch_count = len(batches)
            for view in ("possible","reviewed","applied","relevant"):
                page.locator(f'[data-triage-target="{view}"]').click()
                expect(page.locator(f'[data-triage-target="{view}"]')).to_have_attribute("aria-current","page")
            assert len(navigation) == initial
            page.go_back()
            expect(page.locator('[data-triage-target="applied"]')).to_have_attribute("aria-current","page")
            assert len(navigation) == initial and len(batches) == batch_count
            page.locator('[data-triage-target="relevant"]').click()
            # Mutate from the same genuine desktop card handler, then reopen
            # from the fresh batch; old cached membership must not resurrect it.
            card = page.locator(".job-card[data-focused-active]")
            job_id = card.get_attribute("data-job-id")
            card.locator('[data-focused-move="possible"]').click()
            expect(page.locator("#desktop-tab-results")).to_have_attribute("data-batch-ready","true")
            page.locator('[data-triage-target="possible"]').click()
            expect(page.locator(f'.job-card[data-job-id="{job_id}"]')).to_have_count(1)
            page.locator('[data-triage-target="relevant"]').click()
            expect(page.locator(f'.job-card[data-job-id="{job_id}"]')).to_have_count(0)
            page.locator('[data-triage-target="possible"]').click()
            card = page.locator(f'.job-card[data-job-id="{job_id}"]')
            page.locator(f'[data-focused-id="{job_id}"]').click()
            card.locator(".note-trigger").click()
            card.locator("textarea").fill("Unsaved private synthetic draft")
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.locator("#desktop-tab-results")).to_have_attribute("data-batch-ready","true")
            expect(card.locator("textarea")).to_have_value("Unsaved private synthetic draft")
            card.locator(".note-form button[type=submit]").click()
            expect(page.locator("#desktop-tab-results")).to_have_attribute("data-batch-ready","true")
            expect(card.locator(".note-preview")).to_have_text("Unsaved private synthetic draft")
            page.locator('[data-triage-target="reviewed"]').click()
            page.locator('[data-triage-target="possible"]').click()
            expect(page.locator(f'.job-card[data-job-id="{job_id}"] .note-preview')).to_have_text("Unsaved private synthetic draft")
            # A real second-device mutation invalidates the cached view on focus.
            with TestClient(mobile,base_url=M,headers=OWNER,client=("127.0.0.1",52000)) as phone:
                detail=phone.get(f"/jobs/{job_id}").text
                token=re.search(r'<form class="detail-status[^>]+>\s*<input type="hidden" name="csrf_token" value="([^"]+)"', detail).group(1)
                changed=phone.post(f"/jobs/{job_id}/status", data={
                    "status":"reviewed", "expected":"new", "csrf_token":token,
                },headers={"origin":M,"Accept":"application/json"})
                assert changed.status_code == 200
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.locator("#desktop-tab-results")).to_have_attribute("data-batch-ready","true")
            expect(page.locator(f'.job-card[data-job-id="{job_id}"]')).to_have_count(0)
            page.locator('[data-triage-target="reviewed"]').click()
            expect(page.locator(f'.job-card[data-job-id="{job_id}"]')).to_have_count(1)
            assert not errors
        finally:
            browser.close()




@pytest.mark.skipif(os.environ.get("AJOB_RUN_DESKTOP_CACHE_BENCHMARK") != "1", reason="Opt-in timing benchmark")
def test_desktop_cache_synthetic_benchmark(setup, monkeypatch):
    """Report real loopback Edge/Chromium click times, not a simulated network."""
    fixture, _, _, _, _, _, desktop, _ = setup
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    decisions = []
    for i in range(60):
        status = ("new", "new", "reviewed", "applied", "new")[i % 5]
        classification = ("relevant", "possible", None, None, None)[i % 5]
        reason = ("verified_student", "confirm_study_evidence", None, None, None)[i % 5]
        # No score model or private CV is supplied in this synthetic fixture.
        jid = fixture.repository.save(JobPosting(
            f"Synthetic Software Student {i}", "Example", "Tel Aviv, Israel",
            f"https://example.test/bench/{i}", status=status,
            description="Build software services and test systems. "*6,
            requirements="Currently pursuing a BSc in Software Engineering.",
            stage_a_classification=classification, stage_a_reason=reason,
        ))
        decisions.append((classification,reason,jid))
    seed_decisions(fixture.database_path,decisions)
    def metrics(times):
        ordered = sorted(times)
        return {"median_ms": round(statistics.median(ordered),1),
                "p95_ms": round(ordered[max(0, int(len(times)*.95+.999)-1)],1)}
    with served(desktop, False) as origin, sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True, channel=channel)
        try:
            values = {}
            for cached in (False, True):
                page=browser.new_page(viewport={"width":1440,"height":900})
                def route(r):
                    url=r.request.url
                    if not url.startswith(origin+"/") or (not cached and "/static/desktop-tabs.js" in url):
                        r.abort()
                    else: r.continue_()
                page.route("**/*", route)
                batch=[]
                page.on("response", lambda r: batch.append(r) if "desktop_batch=true" in r.url else None)
                # Repeat startup for timing on warm browser/context; first meaningful
                # shell is the same SSR response, cache loads only after paint.
                initial=[]
                for _ in range(3):
                    begin=perf_counter()
                    page.goto(origin,wait_until="domcontentloaded")
                    expect(page.locator(".results-panel")).to_be_visible()
                    initial.append((perf_counter()-begin)*1000)
                    if cached:
                        expect(page.locator("#desktop-tab-results")).to_have_attribute("data-batch-ready","true")
                elapsed=[]
                for _ in range(4):
                    for view in ("possible","reviewed","applied","relevant","all","relevant"):
                        selector = ".desktop-all-discoveries" if view=="all" else f'[data-triage-target="{view}"]'
                        begin=perf_counter()
                        page.locator(selector).click()
                        if view=="all":
                            expect(page.locator(".desktop-all-discoveries")).to_be_hidden()
                        else:
                            expect(page.locator(selector)).to_have_attribute("aria-current","page")
                        expect(page.locator(".results-meta .count")).to_be_visible()
                        elapsed.append((perf_counter()-begin)*1000)
                values[str(cached)]={"first":metrics(initial),"switch":metrics(elapsed)}
                if cached and batch:
                    # Transfer size only, no job content printed.
                    response=batch[-1]
                    values[str(cached)]["batch_bytes"]=len(response.body())
                    values[str(cached)]["batch_ms"]=round(response.request.timing["responseEnd"],1)
                page.close()
            print("DESKTOP SYNTHETIC BENCHMARK", values)
            assert values["True"]["switch"]["median_ms"] < values["False"]["switch"]["median_ms"]
        finally:
            browser.close()




def test_batch_preserves_actual_visible_resume_score_markup(workspace, tmp_path, monkeypatch):
    _, repo, job_ids = workspace
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    from dataclasses import replace
    original = replace(repo.get_by_id(job_ids[0]), id=None,
        job_url="https://example.test/roles/new-score",
        location="Tel Aviv, Israel", stage_a_classification="relevant",
        stage_a_reason="verified_student",
        description="Develop Python services, design software and implement automated tests. " * 4)
    job_id = repo.save(original)
    seed_decisions(tmp_path/"jobs.db",[("relevant","verified_student",job_id)])
    app = create_app(tmp_path/"jobs.db",
        resume_directory=tmp_path, outreach_database_path=tmp_path/"desktop-cache-outreach.db",
        application_database_path=tmp_path/"desktop-cache-application.db",
        personal_notes_database_path=tmp_path/"desktop-cache-notes.db",
        strict_student_default=True)
    with TestClient(app, base_url="http://127.0.0.1:8001") as client:
        ordinary=client.get("/?relevance=relevant")
        batch=client.get("/?desktop_batch=true").json()["views"]["relevant"]["html"]
        assert str(job_id) in ids(batch)
        scores = re.findall(r'<span class="focused-row-score"><strong>(\d+)</strong>', ordinary.text)
        assert scores and scores == re.findall(r'<span class="focused-row-score"><strong>(\d+)</strong>', batch)
        assert ordinary.context["job_matches"][job_id].score == int(scores[0])



def test_cached_note_cas_preserves_newer_cross_device_note(setup):
    fixture, _, _, _, _, _, desktop, mobile = setup
    job_id=fixture.job_ids[0]
    with TestClient(desktop,base_url="http://127.0.0.1:8001") as d:
        d.get("/")
        token=d.get(f"/jobs/{job_id}").context["csrf_token"]
        # Another device saved after the original batch was rendered.
        # Legacy/mobile save keeps its existing behavior; cached desktop save
        # compares the prior note atomically rather than overwriting it.
        assert d.post(f"/jobs/{job_id}/personal-note",data={
            "note":"newer note","csrf_token":token}).status_code==200
        stale=d.post(f"/jobs/{job_id}/personal-note",data={
            "note":"stale draft","expected_note":"","csrf_token":token})
        assert stale.status_code == 409
        batch=d.get("/?desktop_batch=true").json()
        card=next(v["html"] for v in batch["views"].values() if str(job_id) in ids(v["html"]))
        assert "newer note" in card and "stale draft" not in card
        confirmed=d.post(f"/jobs/{job_id}/personal-note",data={
            "note":"fresh edit","expected_note":"newer note","csrf_token":token})
        assert confirmed.json()=={"note":"fresh edit"}


def test_desktop_batch_error_falls_back_to_existing_links(setup):
    _,_,_,_,_,_,desktop,_=setup
    with served(desktop,False) as origin,sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True,channel=channel)
        try:
            page=browser.new_page(viewport={"width":1440,"height":900})
            page.route("**/*",lambda route: route.abort() if "desktop_batch=true" in route.request.url
                      or not route.request.url.startswith(origin+"/") else route.continue_())
            page.goto(origin)
            page.locator('[data-triage-target="reviewed"]').click()
            expect(page.locator('[data-triage-target="reviewed"]')).to_have_attribute("aria-current","page")
            expect(page.locator("#desktop-tab-results")).not_to_have_attribute("data-batch-ready","true")
        finally:
            browser.close()


def test_cache_aware_actions_fail_closed_on_same_scalar_or_changed_status(setup):
    fixture, _, stores, calls, read, _, desktop, mobile = setup
    job_id = fixture.job_ids[0]
    with TestClient(desktop,base_url="http://127.0.0.1:8001") as d, TestClient(
            mobile,base_url=M,headers=OWNER,client=("127.0.0.1",52000)) as phone:
        token = d.get(f"/jobs/{job_id}").context["csrf_token"]
        batch = d.get("/?desktop_batch=true").json()
        assert str(job_id) in ids(batch["views"]["relevant"]["html"])
        def move_phone(stage, expected):
            detail = phone.get(f"/jobs/{job_id}").text
            csrf = re.search(r'<form class="detail-status[^>]+>\s*<input type="hidden" name="csrf_token" value="([^"]+)"',detail).group(1)
            result = phone.post(f"/jobs/{job_id}/status", data={"status":stage,"expected":expected,"csrf_token":csrf},
                headers={"origin":M},follow_redirects=False)
            assert result.status_code == 303
        move_phone("possible","new")
        assert read(job_id).status=="new"
        stale={"expected_status":"new","expected_view":"relevant","csrf_token":token}
        assert d.post(f"/jobs/{job_id}/dismissal",data={**stale,"action":"dismiss"}).status_code==409
        assert d.post(f"/jobs/{job_id}/status",data={**stale,"status":"reviewed"}).status_code==409
        assert d.post(f"/jobs/{job_id}/apply/confirm",
            data={**stale,"operation_id":"8"*32,"message_sent":"no"},
            headers={"origin":"http://127.0.0.1:8001"}).status_code==409
        assert read(job_id).status=="new" and stores[0].latest(read(job_id)) is None
        move_phone("reviewed","new")
        assert d.post(f"/jobs/{job_id}/dismissal",data={**stale,"action":"dismiss"}).status_code==409
        assert read(job_id).status=="reviewed"
        # Fresh cached dismissal and undo remain usable.
        fresh={"expected_status":"reviewed","expected_view":"reviewed","csrf_token":token}
        assert d.post(f"/jobs/{job_id}/dismissal",data={**fresh,"action":"dismiss"}).json()["status"]=="ignored"
        assert d.post(f"/jobs/{job_id}/dismissal",data={"expected_status":"ignored","csrf_token":token,"action":"restore"}).json()["status"]=="reviewed"
        assert read(job_id).status=="reviewed"
        # Legacy callers still use their original request fields.
        assert d.post(f"/jobs/{job_id}/dismissal",data={"csrf_token":token,"action":"dismiss"}).status_code==200
        assert d.post(f"/jobs/{job_id}/dismissal",data={"csrf_token":token,"action":"restore"}).status_code==200
        confirmed=d.post(f"/jobs/{job_id}/apply/confirm",data={**fresh,"operation_id":"9"*32,"message_sent":"no"},
                        headers={"origin":"http://127.0.0.1:8001"})
        assert confirmed.json()=={"status":"applied"}
        assert read(job_id).status=="applied" and stores[0].latest(read(job_id)).stage==0


def test_browser_stale_cached_dismiss_cannot_overwrite_phone_move(setup):
    fixture,_,_,_,read,_,desktop,mobile=setup
    job_id=fixture.job_ids[0]
    with served(desktop,False) as origin,sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True,channel=channel)
        try:
            page=browser.new_page(viewport={"width":1440,"height":900})
            page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            page.goto(origin)
            expect(page.locator("#desktop-tab-results")).to_have_attribute("data-batch-ready","true")
            page.locator(f'[data-focused-id="{job_id}"]').click()
            with TestClient(mobile,base_url=M,headers=OWNER,client=("127.0.0.1",52000)) as phone:
                detail=phone.get(f"/jobs/{job_id}").text
                token=re.search(r'<form class="detail-status[^>]+>\s*<input type="hidden" name="csrf_token" value="([^"]+)"',detail).group(1)
                assert phone.post(f"/jobs/{job_id}/status",data={"status":"reviewed","expected":"new","csrf_token":token},
                    headers={"origin":M},follow_redirects=False).status_code==303
            with page.expect_response(lambda r:"/dismissal" in r.url) as response:
                page.locator(f'.job-card[data-job-id="{job_id}"] .triage-dismiss').click()
            assert response.value.status==409
            expect(page.locator(".triage-feedback")).to_contain_text("This job changed.")
            assert read(job_id).status=="reviewed"
        finally:
            browser.close()
