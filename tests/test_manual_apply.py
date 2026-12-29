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
    mobile = create_mobile_app(repo, MobileAccess(PREVIEW_HOST, PREVIEW_OWNER),
        status_writer=cas, real_apply=mobile_adapter)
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
        assert 'data-apply-mode="manual"' in html
        assert 'name="contact"' not in html and "Generate Tailored CV" not in html and "Download PDF" not in html
        assert "I sent the LinkedIn message manually" in html
    path=f"/jobs/{jid}/apply"
    fields={"operation_id":"1"*32,"message_sent":"yes","expected_status":"new","csrf_token":_token(d,jid)}
    assert d.post(path+"/generate",data=fields,headers={"origin":D}).status_code==404
    assert d.get(path+"/pdf/"+"1"*32).status_code==404
    assert m.post(path+"/generate",data=fields,headers={"origin":M}).status_code in (403,404)
    assert m.get(path+"/pdf/"+"1"*32).status_code in (403,404)
    assert d.post(path+"/confirm",data={**fields,"contact":"Not allowed"},headers={"origin":D}).status_code==400
    assert d.post(path+"/confirm",data={**fields,"message_sent":"no"},headers={"origin":D}).status_code==400
    assert d.post(path+"/confirm",data=fields,headers={"origin":"https://evil.test"}).status_code==403
    assert d.post(path+"/confirm",data={**fields,"csrf_token":"bad"},headers={"origin":D}).status_code==403
    assert d.post(f"/jobs/{jid}/status",data={"status":"applied","expected_status":"new","csrf_token":fields["csrf_token"]},headers={"origin":D}).status_code==403
    assert d.post(path+"/confirm",data=fields,headers={"origin":D}).json()=={"status":"applied"}
    assert d.post(path+"/confirm",data=fields,headers={"origin":D}).json()=={"status":"applied"}
    assert calls==[(jid,"applied","new")]
    assert "Stage 1" in m.get(f"/jobs/{jid}").text
    for name in ("contact_replied","referral_email_received"):
        revision=stores[0].latest(read(jid)).revision
        body={"artifact_id":"1"*32,"expected_status":"applied","csrf_token":_token(m,jid),
              "milestone":name,"recorded":"yes","expected_revision":str(revision)}
        assert m.post(path+"/milestone",data=body,headers={"origin":M}).status_code==200
        assert m.post(path+"/milestone",data=body,headers={"origin":M}).status_code==409
    assert stores[0].latest(read(jid)).stage==3
    assert "Stage 3" in d.get(f"/jobs/{jid}").text
    record=stores[0].latest(read(jid))
    body={"artifact_id":record.artifact_id,"expected_status":"applied","csrf_token":_token(d,jid),
          "milestone":"referral_email_received","recorded":"no","expected_revision":str(record.revision)}
    assert d.post(path+"/milestone",data=body,headers={"origin":D}).json()["stage"]==2
    assert "Stage 2" in m.get(f"/jobs/{jid}").text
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
            page=browser.new_page(viewport={"width":390,"height":844} if mobile else {"width":1440,"height":900},
                is_mobile=mobile,has_touch=mobile)
            page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            page.goto(f"{origin}/jobs/{first}")
            page.locator("[data-mobile-apply-open]" if mobile else "[data-desktop-apply-open]").click()
            dialog=page.locator('[data-apply-mode="manual"]')
            expect(dialog).to_be_visible()
            expect(dialog.locator("[data-manual-confirm]")).to_be_disabled()
            expect(dialog.locator('input[name="message_sent"]')).to_be_enabled()
            expect(dialog.get_by_role("textbox")).to_have_count(0)
            expect(dialog.get_by_text("Generate Tailored CV")).to_have_count(0)
            dialog.locator('input[name="message_sent"]').check()
            dialog.locator("[data-manual-confirm]").click()
            expect(page.locator("[data-manual-progress]")).to_be_visible()
            expect(page.locator("[data-manual-progress]")).to_contain_text("Stage 1")
            page.locator('[data-manual-toggle="contact_replied"]').click()
            expect(page.locator("[data-manual-progress]")).to_contain_text("Stage 2")
            page.locator('[data-manual-toggle="referral_email_received"]').click()
            expect(page.locator("[data-manual-progress]")).to_contain_text("Stage 3")
            page.locator('[data-manual-toggle="referral_email_received"]').click()
            expect(page.locator("[data-manual-progress]")).to_contain_text("Stage 2")
            page.reload()
            expect(page.locator("[data-manual-progress]")).to_contain_text("Stage 2")
            assert "Download PDF" not in page.content()
            assert calls==[(first,"applied","new")]
        finally: browser.close()
