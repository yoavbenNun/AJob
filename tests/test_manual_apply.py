"""Isolated manual-only Apply routes and actual desktop/mobile browser workflow."""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import socket
import sqlite3
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import sync_playwright, expect
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

from src.applications.manual_apply import ManualApplyStore, MANUAL_DB, reject_other_records
from src.applications.shared_apply import ApplyStore, PreparedPDF, JobSnapshot, Conflict, Pending, Unavailable
from src.web.app import create_app
from src.web.desktop_apply_preview import DesktopApplyPreview
from src.web.manual_apply import ManualApplyAdapter
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_apply_preview import PREVIEW_HOST, PREVIEW_OWNER, preview_loopback

D = "http://127.0.0.1:8001"
M = "https://" + PREVIEW_HOST
OWNER = {"tailscale-user-login": PREVIEW_OWNER, "x-forwarded-proto": "https"}

@pytest.fixture
def setup(tmp_path, monkeypatch):
    for name in ("DATABASE_URL", "AJOB_LOCAL_JOB_HTTPS", "AJOB_SOURCE_HEALTH_PATH",
                 "AJOB_CANDIDATE_PROFILE_JSON", "AJOB_REAL_APPLY", "AJOB_MANUAL_APPLY"):
        monkeypatch.delenv(name, raising=False)
    fixture = DesktopApplyPreview(tmp_path/"fixture")
    repo = fixture.repository
    root = tmp_path/"manual-shared"
    root.mkdir()
    stores = [ManualApplyStore(root, lambda _: None) for _ in range(2)]
    calls = []
    def read(job_id):
        job = repo.get_by_id(job_id)
        return JobSnapshot.from_canonical_job(job) if job else None
    def cas(job_id, target, expected):
        calls.append((job_id,target,expected))
        return repo.update_status(job_id,target,expected_status=expected) is not None
    desktop_adapter, mobile_adapter = [ManualApplyAdapter(store, read_job=read, compare_and_set=cas) for store in stores]
    desktop = create_app(database_path=fixture.database_path,
        outreach_database_path=tmp_path/"outreach.db", application_database_path=tmp_path/"applications.db",
        personal_notes_database_path=tmp_path/"notes.db", notification_recipient_updater=None,
        contact_people_path=tmp_path/"contacts.json", source_health_path=tmp_path/"health.json",
        strict_student_default=True, real_apply=desktop_adapter)
    shared = tmp_path/"desktop_job_triage.db"
    with closing(sqlite3.connect(shared)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS desktop_triage(job_id INTEGER PRIMARY KEY, stage TEXT, phone_stage TEXT)")
        db.executemany("INSERT OR REPLACE INTO desktop_triage VALUES(?, 'relevant', NULL)",
                       [(jid,) for jid in fixture.job_ids[:2]])
    mobile = create_mobile_app(repo, MobileAccess(PREVIEW_HOST, PREVIEW_OWNER),
        status_writer=cas, real_apply=mobile_adapter, shared_triage_path=shared, manual_import_path=tmp_path/"manual_jobs.db")
    return fixture, root, stores, calls, read, cas, desktop, mobile

def _token(client, jid):
    return re.search(r'data-csrf="([^"]+)"',client.get(f"/jobs/{jid}").text).group(1)

def test_manual_routes_cross_device_no_paid_or_contact(setup):
    fixture,root,stores,calls,read,cas,desktop,mobile = setup
    d=TestClient(desktop,base_url=D)
    m=TestClient(mobile,base_url=M,headers=OWNER,client=("127.0.0.1",52000))
    jid, second, third = fixture.job_ids
    for client in (d,m):
        detail=client.get(f"/jobs/{jid}")
        assert detail.status_code==200
        html=detail.text
        assert "data-manual-start" in html and "Track progress" not in html
        assert 'name="contact"' not in html and "Generate Tailored CV" not in html and "Download PDF" not in html
        assert "data-manual-toggle" not in html
    path=f"/jobs/{jid}/apply"
    fields={"operation_id":"1"*32,"message_sent":"yes","expected_status":"new","csrf_token":_token(d,jid)}
    assert d.post(path+"/generate",data=fields,headers={"origin":D}).status_code==404
    assert d.get(path+"/pdf/"+"1"*32).status_code==404
    assert m.post(path+"/generate",data=fields,headers={"origin":M}).status_code in (403,404)
    assert m.get(path+"/pdf/"+"1"*32).status_code in (403,404)
    assert d.post(path+"/confirm",data={**fields,"contact":"Not allowed"},headers={"origin":D}).status_code==400
    assert d.post(path+"/confirm",data={**fields,"message_sent":"invalid"},headers={"origin":D}).status_code==400
    assert d.post(path+"/confirm",data=fields,headers={"origin":"https://evil.test"}).status_code==403
    assert d.post(path+"/confirm",data={**fields,"csrf_token":"bad"},headers={"origin":D}).status_code==403
    assert d.post(f"/jobs/{jid}/status",data={"status":"applied","expected_status":"new","csrf_token":fields["csrf_token"]},headers={"origin":D}).status_code==403
    assert d.post(path+"/confirm",data=fields,headers={"origin":D}).json()=={"status":"applied"}
    assert d.post(path+"/confirm",data=fields,headers={"origin":D}).json()=={"status":"applied"}
    assert calls==[(jid,"applied","new")]
    assert m.get(f"/jobs/{jid}").text.count('role="checkbox" aria-checked="true"') == 1
    for name in ("contact_replied","referral_email_received"):
        revision=stores[0].latest(read(jid)).revision
        body={"artifact_id":"1"*32,"expected_status":"applied","csrf_token":_token(m,jid),
              "milestone":name,"recorded":"yes","expected_revision":str(revision)}
        assert m.post(path+"/milestone",data=body,headers={"origin":M}).status_code==200
        assert m.post(path+"/milestone",data=body,headers={"origin":M}).status_code==409
    assert stores[0].latest(read(jid)).stage==3
    assert d.get(f"/jobs/{jid}").text.count('role="checkbox" aria-checked="true"') == 3
    record=stores[0].latest(read(jid))
    body={"artifact_id":record.artifact_id,"expected_status":"applied","csrf_token":_token(d,jid),
          "milestone":"referral_email_received","recorded":"no","expected_revision":str(record.revision)}
    assert d.post(path+"/milestone",data=body,headers={"origin":D}).json()["stage"]==2
    assert m.get(f"/jobs/{jid}").text.count('role="checkbox" aria-checked="true"') == 2
    assert d.post(f"/jobs/{jid}/status",data={"status":"reviewed","expected_status":"applied","csrf_token":_token(d,jid)},headers={"origin":D}).status_code==409
    assert not (root/"applications-v1.sqlite3").exists()
    assert not (root/"openai-budget.sqlite3").exists()
    assert not (root/"approved-pdf-mapping.dpapi").exists()
    with closing(sqlite3.connect(root/MANUAL_DB)) as db:
        columns={row[1] for row in db.execute("PRAGMA table_info(manual_applications)")}
        assert not columns & {"contact","pdf","original_digest","api_key"}

def test_pending_cas_never_repeats_and_historical_explicit(setup):
    fixture,root,stores,calls,read,cas,*_ = setup
    first,second,_=fixture.job_ids
    attempts=[]
    def uncertain(*args):
        attempts.append(args)
        raise TimeoutError
    with pytest.raises(Pending):
        stores[0].confirm(read(first),"2"*32,message_sent=True,read_job=read,compare_and_set=uncertain)
    assert stores[1].resume(read(first),read_job=read)=={"state":"pending_confirmation"}
    with pytest.raises(Conflict):
        stores[1].confirm(read(first),"3"*32,message_sent=True,read_job=read,compare_and_set=uncertain)
    assert len(attempts)==1
    assert fixture.repository.update_status(second,"applied",expected_status="new")
    assert stores[1].latest(read(second)) is None
    record=stores[1].confirm(read(second),"4"*32,message_sent=True,read_job=read,compare_and_set=cas)
    assert record.stage==1 and calls==[]

def test_preserve_paid_history_and_prevent_mode_switch(setup):
    fixture,root,stores,calls,read,cas,*_ = setup
    class Protector:
        seal=open=lambda self,value:value
    paid=ApplyStore(root,Protector(),lambda _:None)
    first=fixture.job_ids[0]
    paid.generate(read(first),"Synthetic contact","5"*32,read_job=read,
        render=lambda _:PreparedPDF(b"%PDF-1.0\n%%EOF",sha256(b"synthetic").hexdigest()))
    before=(root/"applications-v1.sqlite3").read_bytes()
    with pytest.raises(Unavailable):
        ManualApplyStore(root,lambda _: None)
    assert (root/"applications-v1.sqlite3").read_bytes()==before
    # No automatic creation of manual or paid records over old mode history.

@contextmanager
def served(app, mobile):
    listener=socket.socket(); listener.bind(("127.0.0.1",0)); port=listener.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    async def desktop_loopback(scope,receive,send):
        if scope["type"]!="http":
            return
        host=f"127.0.0.1:{port}".encode()
        local_origin=origin.encode()
        headers=scope.get("headers",[])
        if [v for k,v in headers if k==b"host"]!=[host] or scope.get("client",("",))[0]!="127.0.0.1":
            return await PlainTextResponse("Forbidden",status_code=403)(scope,receive,send)
        if scope["method"]!="POST":
            return await app(scope,receive,send)
        rewritten=[]
        for k,v in headers:
            if k==b"host": v=b"127.0.0.1:8001"
            elif k==b"origin" and v==local_origin: v=b"http://127.0.0.1:8001"
            elif k==b"referer" and v.startswith(local_origin+b"/"): v=b"http://127.0.0.1:8001"+v[len(local_origin):]
            rewritten.append((k,v))
        await app({**scope,"headers":rewritten},receive,send)
    interface=preview_loopback(app,port) if mobile else desktop_loopback
    server=uvicorn.Server(uvicorn.Config(interface,log_level="error",lifespan="off",proxy_headers=False))
    thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True); thread.start()
    try:
        deadline=time.monotonic()+10
        while not server.started and time.monotonic()<deadline: time.sleep(.02)
        assert server.started
        yield origin
    finally:
        server.should_exit=True; thread.join(timeout=10); listener.close()

@pytest.mark.parametrize("mobile",[False,True])
def test_manual_apply_browser_both_layouts(setup,mobile):
    fixture,root,stores,calls,read,cas,desktop,mobile_app=setup
    first=fixture.job_ids[0]
    with served(mobile_app if mobile else desktop,mobile) as origin, sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True,channel=channel)
        try:
            page=browser.new_page(viewport={"width":320,"height":640} if mobile else {"width":1440,"height":900},
                is_mobile=mobile,has_touch=mobile,color_scheme="dark" if mobile else "light")
            page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            page.goto(f"{origin}/jobs/{first}")
            page.locator("[data-manual-start]").click()
            expect(page.locator("[data-manual-progress]")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(page.locator('[data-manual-toggle][aria-checked="true"]')).to_have_count(0)
            for key in ("referral_email_received", "message_sent", "contact_replied"):
                page.locator(f'[data-manual-toggle="{key}"]').click()
            expect(page.locator('[data-manual-toggle][aria-checked="true"]')).to_have_count(3)
            expect(page.locator("[data-manual-progress-notice]")).to_have_text("Saved")
            page.locator('[data-manual-toggle="message_sent"]').click()
            expect(page.locator("[data-manual-progress]")).to_have_attribute("data-revision","4")
            page.reload()
            expect(page.locator('[data-manual-toggle][aria-checked="true"]')).to_have_count(2)
            assert "Download PDF" not in page.content()
            assert calls==[(first,"applied","new")]
        finally: browser.close()


def test_pre_cas_read_timeout_rejects_known_unattempted_op(setup):
    fixture,root,stores,calls,read,cas,*_=setup
    jid=fixture.job_ids[0]
    snapshot=read(jid)
    read_calls=[]
    def intermittent(job_id):
        read_calls.append(job_id)
        if len(read_calls)==2:
            raise TimeoutError("Synthetic pre-CAS failure")
        return read(job_id)
    with pytest.raises(Conflict):
        stores[0].confirm(snapshot,"6"*32,message_sent=True,read_job=intermittent,compare_and_set=cas)
    assert calls==[] and read(jid).status=="new"
    assert stores[1].resume(read(jid),read_job=read)=={"state":"empty"}
    record=stores[1].confirm(read(jid),"7"*32,message_sent=True,read_job=read,compare_and_set=cas)
    assert record.stage==1 and calls==[(jid,"applied","new")]


def test_requested_manual_mobile_without_canonical_writer_refuses_start(monkeypatch,capsys):
    from src.web import mobile_server
    class FakeJobs:
        def __init__(self, **kwargs): pass
        def verify(self): pass
        def postgres_status_writer(self): return None
    monkeypatch.setenv("AJOB_MOBILE_HOST", PREVIEW_HOST)
    monkeypatch.setenv("AJOB_MOBILE_USER", PREVIEW_OWNER)
    monkeypatch.setenv("AJOB_MANUAL_APPLY","1")
    monkeypatch.delenv("AJOB_REAL_APPLY",raising=False)
    monkeypatch.setattr(mobile_server,"MobileJobs",FakeJobs)
    monkeypatch.setattr(mobile_server,"configured_profile",lambda:None)
    monkeypatch.setattr(mobile_server.uvicorn,"run",lambda *a,**kw:pytest.fail("Should not start"))
    assert mobile_server.main()==1
    assert "Manual Apply requires the canonical mobile status writer." in capsys.readouterr().err


def test_homepage_select_second_row_and_applied_badges_both_layouts(setup):
    fixture,root,stores,calls,read,cas,desktop,mobile=setup
    with served(desktop,False) as origin, served(mobile,True) as mobile_origin, sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True,channel=channel)
        try:
            page=browser.new_page(viewport={"width":1440,"height":900})
            phone=browser.new_page(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
            page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            phone.route("**/*",lambda route:route.continue_() if route.request.url.startswith(mobile_origin+"/") else route.abort())
            page.goto(origin+"/?relevance=relevant")
            rows=page.locator(".focused-row")
            expect(rows).to_have_count(2)
            second=int(rows.nth(1).get_attribute("data-focused-id"))
            first=int(rows.nth(0).get_attribute("data-focused-id"))
            assert {first,second}==set(fixture.job_ids[:2])
            rows.nth(1).click()
            expect(rows.nth(1)).to_have_attribute("aria-current","true")
            card=page.locator(f'.job-card[data-job-id="{second}"]')
            expect(card).to_have_attribute("data-focused-active","")
            card.locator("[data-manual-start]").click()
            expect(page.locator(f'.job-card[data-job-id="{second}"] [data-manual-progress]')).to_be_visible()
            assert read(second).status=="applied" and read(first).status=="new"
            assert calls==[(second,"applied","new")]
            page.wait_for_load_state("domcontentloaded")
            page.locator('[data-manual-toggle="referral_email_received"]').click()
            expect(page.locator("[data-manual-progress-notice]")).to_have_text("Saved")
            phone.goto(mobile_origin+f"/jobs/{first}")
            phone.locator("[data-manual-start]").click()
            expect(phone.locator("[data-manual-progress]")).to_be_visible()
            phone.goto(mobile_origin+"/?view=applied")
            card2=phone.locator(".job-list-item").filter(has=phone.locator(f'a.job-detail-trigger[href="/jobs/{second}"]'))
            expect(card2.locator('[data-manual-toggle="referral_email_received"]')).to_have_attribute("aria-checked","true")
        finally:
            browser.close()

def test_manual_overlay_apply_and_sync(setup):
    fixture,root,stores,calls,read,cas,desktop,mobile=setup
    from src.web.local_job_import import LocalJobs
    local = LocalJobs(fixture.repository, root.parent/"manual_jobs.db")
    with closing(local._db()) as db, db:
        db.execute("INSERT INTO local_jobs VALUES(1,?,?,?,?,?,?,?,?)", ("https://example.test/jobs/123","Local test role","TEST","Tel Aviv","Synthetic details","Python","2026-12-01T00:00:00+00:00","new"))
    jid=4_000_000_000_001
    d=TestClient(desktop,base_url=D)
    m=TestClient(mobile,base_url=M,headers=OWNER,client=("127.0.0.1",52000))
    assert "data-manual-start" in d.get(f"/jobs/{jid}").text
    assert "data-manual-start" in m.get(f"/jobs/{jid}").text
    path=f"/jobs/{jid}/apply"
    fields={"operation_id":"8"*32,"message_sent":"no","expected_status":"new","csrf_token":_token(d,jid)}
    assert d.post(path+"/confirm",data=fields,headers={"origin":D}).json()=={"status":"applied"}
    assert local.get_by_id(jid).status=="applied" and calls==[]
    body={"artifact_id":"8"*32,"expected_status":"applied","csrf_token":_token(m,jid),"milestone":"referral_email_received","recorded":"yes","expected_revision":"0"}
    assert m.post(path+"/milestone",data=body,headers={"origin":M}).json()["revision"]==1
    html=d.get(f"/jobs/{jid}").text
    assert 'data-manual-toggle="message_sent" role="checkbox" aria-checked="false"' in html
    assert 'data-manual-toggle="referral_email_received" role="checkbox" aria-checked="true"' in html

def test_legacy_v1_migration_preserves_sent_attestation(tmp_path):
    root=tmp_path/"legacy"; root.mkdir()
    from src.applications.manual_apply import APP_ID
    with closing(sqlite3.connect(root/MANUAL_DB)) as db, db:
        db.execute(f"PRAGMA application_id={APP_ID}")
        db.execute("PRAGMA user_version=1")
        db.execute("""CREATE TABLE manual_applications(operation_id TEXT PRIMARY KEY,job_key TEXT,content_digest TEXT,
            expected_status TEXT,state TEXT,confirmed_at TEXT,contact_replied_at TEXT,referral_email_received_at TEXT,revision INTEGER)""")
        db.execute("INSERT INTO manual_applications VALUES(?,?,?,?,?,?,?,?,?)",("a"*32,"key","digest","new","confirmed","2026-01-01T00:00:00+00:00",None,None,7))
    ManualApplyStore(root,lambda _:None)
    with closing(sqlite3.connect(root/MANUAL_DB)) as db:
        assert db.execute("PRAGMA user_version").fetchone()==(2,)
        assert db.execute("SELECT message_sent_at,revision FROM manual_applications").fetchone()==("2026-01-01T00:00:00+00:00",7)
