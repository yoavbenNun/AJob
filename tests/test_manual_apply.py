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
        status_writer=cas, real_apply=mobile_adapter, shared_triage_path=shared, notes_path=tmp_path/"notes.db",
        manual_import_path=tmp_path/"manual_jobs.db")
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
    old=stores[0].latest(read(jid))
    old_body={**body,"expected_revision":str(old.revision)}
    assert d.post(f"/jobs/{jid}/status",data={"status":"reviewed","expected_status":"applied","csrf_token":_token(d,jid)},headers={"origin":D}).status_code==200
    assert read(jid).status=="reviewed" and stores[1].latest(read(jid)) is None
    assert m.post(path+"/milestone",data={**old_body,"csrf_token":_token(m,jid)},headers={"origin":M}).status_code==403
    assert m.post(path+"/confirm",data={"operation_id":"a"*32,"message_sent":"no","expected_status":"reviewed","csrf_token":_token(m,jid)},headers={"origin":M}).json()=={"status":"applied"}
    assert stores[0].latest(read(jid)).stage==0
    with closing(sqlite3.connect(root/MANUAL_DB)) as db:
        assert db.execute("SELECT state,message_sent_at,contact_replied_at,referral_email_received_at FROM manual_applications WHERE operation_id=?",("1"*32,)).fetchone()==("rejected",None,None,None)
    assert d.post(path+"/milestone",data={**old_body,"csrf_token":_token(d,jid)},headers={"origin":D}).status_code==409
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
            one=page.locator('[data-manual-toggle="message_sent"]')
            two=page.locator('[data-manual-toggle="contact_replied"]')
            three=page.locator('[data-manual-toggle="referral_email_received"]')
            expect(two).to_be_disabled()
            expect(three).to_be_disabled()
            one.click()
            expect(two).to_be_enabled()
            expect(three).to_be_disabled()
            two.click()
            expect(one).to_be_disabled()
            expect(three).to_be_enabled()
            three.click()
            expect(page.locator('[data-manual-toggle][aria-checked="true"]')).to_have_count(3)
            expect(page.locator("[data-manual-progress-notice]")).to_have_text("Saved")
            expect(one).to_be_disabled()
            expect(two).to_be_disabled()
            three.click()
            expect(two).to_be_enabled()
            expect(page.locator("[data-manual-progress]")).to_have_attribute("data-revision","4")
            page.reload()
            expect(page.locator('[data-manual-toggle][aria-checked="true"]')).to_have_count(2)
            expect(one).to_be_disabled()
            expect(two).to_be_enabled()
            two.click()
            one.click()
            expect(page.locator("[data-manual-progress]")).to_have_attribute("data-revision","6")
            expect(two).to_be_disabled()
            expect(three).to_be_disabled()
            one.click()
            two.click()
            three.click()
            expect(page.locator("[data-manual-progress]")).to_have_attribute("data-revision","9")
            # Use precisely the existing detail status controls, then re-Apply.
            form=".detail-status" if mobile else ".detail-stage-form"
            page.locator(form+' button[value="possible"]').click()
            expect(page.locator("[data-manual-start]")).to_be_visible()
            expect(page.locator("[data-manual-progress]")).to_have_count(0)
            assert read(first).status=="new"
            page.locator("[data-manual-start]").click()
            expect(page.locator("[data-manual-progress]")).to_be_visible()
            expect(page.locator('[data-manual-toggle][aria-checked="true"]')).to_have_count(0)
            expect(two).to_be_disabled()
            expect(three).to_be_disabled()
            assert "Download PDF" not in page.content()
            assert calls==[(first,"applied","new"),(first,"new","applied"),(first,"applied","new")]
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
            for key in ("message_sent","contact_replied","referral_email_received"):
                card.locator(f'[data-manual-toggle="{key}"]').click()
            expect(card.locator("[data-manual-progress-notice]")).to_have_text("Saved")
            phone.goto(mobile_origin+f"/jobs/{first}")
            phone.locator("[data-manual-start]").click()
            expect(phone.locator("[data-manual-progress]")).to_be_visible()
            phone.goto(mobile_origin+"/?view=applied")
            card2=phone.locator(".job-list-item").filter(has=phone.locator(f'a.job-detail-trigger[href="/jobs/{second}"]'))
            expect(card2.locator('[data-manual-toggle="referral_email_received"]')).to_have_attribute("aria-checked","true")
        finally:
            browser.close()

@pytest.mark.parametrize("width,height,scheme", [(320,640,"dark"), (390,844,"light")])
def test_mobile_card_controls_and_bottom_actions(setup,tmp_path,width,height,scheme):
    fixture,root,stores,calls,read,cas,desktop,mobile=setup
    first=fixture.job_ids[0]
    title="Software Verification Intern"
    with closing(sqlite3.connect(fixture.database_path)) as db, db:
        db.execute("UPDATE job_postings SET title=?,company=? WHERE id=?", (title,"Example Robotics Systems",first))
    with served(mobile,True) as origin, sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True,channel=channel)
        try:
            phone=browser.new_page(viewport={"width":width,"height":height},
                                   is_mobile=True,has_touch=True,color_scheme=scheme)
            phone.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            phone.goto(origin+"/?view=matches")
            card=phone.locator(".job-list-item").filter(has=phone.locator(f'a.job-detail-trigger[href="/jobs/{first}"]'))
            card.scroll_into_view_if_needed()
            button=card.locator("[data-manual-start]")
            expect(button).to_be_enabled()
            for selector in (".job-quick-official",".job-move-grip",".card-note"):
                control=card.locator(selector)
                expect(control).to_be_visible()
                assert control.evaluate("el => !!(el.compareDocumentPosition(el.closest('.job-list-item').querySelector('[data-manual-start]')) & Node.DOCUMENT_POSITION_FOLLOWING)")
                assert control.evaluate("el => el.getBoundingClientRect().bottom <= el.closest('.job-list-item').querySelector('[data-manual-start]').getBoundingClientRect().top")
            grip=card.locator(".card-top-grip")
            assert grip.evaluate("el => {const g=el.getBoundingClientRect(),c=el.closest('.job').getBoundingClientRect(),r=el.parentElement.getBoundingClientRect(),n=el.parentElement.querySelector('.job-company').getBoundingClientRect(),p=el.parentElement.querySelector('.card-company-people').getBoundingClientRect(),t=el.closest('.job-copy').querySelector('strong').getBoundingClientRect(); return el.parentElement.matches('.card-company-row') && Math.abs(g.left+g.width/2-c.left-c.width/2)<2 && g.top>=c.top && n.right<=g.left && g.right<=p.left && r.bottom<=t.top && r.height<=48 && g.width>=44 && g.height>=44 && el.contains(document.elementFromPoint(g.x+g.width/2,g.y+g.height/2));}")
            assert grip.evaluate("el => {const g=el.getBoundingClientRect(),b=el.closest('.job').querySelector('.stage-chip').getBoundingClientRect(); return g.right<=b.left || g.bottom<=b.top || b.bottom<=g.top;}")
            people=card.get_by_role("link",name="Find People on LinkedIn")
            expect(people).to_have_count(1)
            assert people.get_attribute("href").startswith("https://www.linkedin.com/search/results/people/")
            assert people.evaluate("el=>{const p=el.getBoundingClientRect(),c=el.closest('.job').getBoundingClientRect(),r=el.closest('.card-company-row').getBoundingClientRect(),n=el.parentElement.querySelector('.job-company').getBoundingClientRect(),t=el.closest('.job-copy').querySelector('strong').getBoundingClientRect();return p.width>=44 && p.height>=44 && c.right-p.right<30 && Math.abs(p.right-r.right)<1 && n.right<=p.left && r.bottom<=t.top && el.contains(document.elementFromPoint(p.x+p.width/2,p.y+p.height/2));}")
            assert card.locator(".job-badges .stage-chip").evaluate("el=>{const r=el.getBoundingClientRect(),t=el.closest('.job-copy').querySelector('strong').getBoundingClientRect();return r.top>=t.bottom;}")
            assert card.locator(".card-footer-actions .job-quick-official").evaluate("el=>{const r=el.getBoundingClientRect();return r.width>=44 && r.height>=44 && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));}")
            note_control=card.locator(".card-note")
            assert note_control.evaluate("el => {const n=el.getBoundingClientRect(),c=el.closest('.job').getBoundingClientRect();return c.right-n.right<30 && n.width>=44 && n.height>=44;}")
            dismiss=card.locator(".card-dismiss")
            assert dismiss.evaluate("el=>{const d=el.getBoundingClientRect(),a=el.parentElement.querySelector('[data-manual-start]').getBoundingClientRect(); return a.right<=d.left && Math.abs(d.top-a.top)<1 && Math.abs(d.width*2-a.width)<1 && d.height>=44 && a.height>=44;}")
            # Native-style tinted capsules, distinct accessible colors, no
            # gradient or heavy visible border in either theme.
            for control in (button,dismiss):
                assert control.evaluate("el=>{const c=getComputedStyle(el);return c.backgroundColor!=='rgba(0, 0, 0, 0)' && c.backgroundImage==='none' && c.borderTopWidth==='0px' && parseFloat(c.borderTopLeftRadius)>=20;}")
                expect(control.locator("svg")).to_have_count(0)
            expect(button).to_have_accessible_name("Apply")
            expect(dismiss).to_have_accessible_name(f"Dismiss {title}")
            title_link=card.locator(".job-detail-trigger")
            expect(title_link).to_have_text(title)
            assert title_link.evaluate("el=>{const t=el.parentElement.getBoundingClientRect(), c=el.closest('.job-copy').getBoundingClientRect(), r=document.createRange();r.selectNodeContents(el);return Math.abs(t.width-c.width)<1 && r.getClientRects().length===1;}")
            # If a failed Apply needs an inline status message, both buttons
            # stay on the same row and the notice spans the full row beneath.
            notice=card.locator("[data-manual-start-notice]")
            notice.evaluate("el=>el.textContent='Synthetic status message'")
            assert notice.evaluate("el=>{const n=el.getBoundingClientRect(),a=el.parentElement.querySelector('[data-manual-start]').getBoundingClientRect(),d=el.parentElement.querySelector('.card-dismiss').getBoundingClientRect();return n.top>=Math.max(a.bottom,d.bottom) && Math.abs(a.top-d.top)<1;}")
            notice.evaluate("el=>el.textContent=''")
            assert button.evaluate("el=>getComputedStyle(el).color")==("rgb(179, 223, 193)" if scheme=="dark" else "rgb(36, 102, 76)")
            assert dismiss.evaluate("el=>getComputedStyle(el).color")==("rgb(240, 167, 167)" if scheme=="dark" else "rgb(154, 76, 77)")
            expect(card.locator(".card-bottom-actions")).to_have_count(1)
            assert card.locator(".card-bottom-actions").evaluate("el=>!el.nextElementSibling")
            assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
            card.screenshot(path=str(tmp_path/f"card-layout-{width}-{scheme}.png"), animations="disabled")
            note_control.tap()
            note=card.locator(".card-note-preview")
            expect(note).to_be_visible()
            note_input=note.locator(".card-note-input")
            expect(note_input).to_be_enabled()
            assert note.evaluate("el => el.getBoundingClientRect().bottom <= el.closest('.job-list-item').querySelector('.card-bottom-actions').getBoundingClientRect().top")
            note_input.fill("Synthetic note saved")
            note.get_by_role("button",name="Save").tap()
            expect(note_control).to_have_class(re.compile(r"has-note"))
            expect(note_input).to_have_value("Synthetic note saved")
            note_control.tap()
            expect(note).to_be_hidden()
            dismiss.tap()
            expect(card).to_be_hidden()
            phone.get_by_role("button",name="Undo",exact=True).tap()
            expect(card).to_be_visible()
            expect(note_control).to_have_class(re.compile(r"has-note"))
            assert read(first).status=="new"
            button.tap()
            applied=phone.locator(".job-list-item").filter(has=phone.locator(f'a.job-detail-trigger[href="/jobs/{first}"]'))
            expect(applied.locator("[data-manual-progress]")).to_be_visible()
            expect(applied.locator("[data-manual-start]")).to_have_count(0)
            expect(applied.locator("[data-manual-toggle]")).to_have_count(3)
            expect(applied.locator('[data-manual-toggle="contact_replied"]')).to_be_disabled()
            expect(applied.locator('[data-manual-toggle="referral_email_received"]')).to_be_disabled()
            assert applied.locator("[data-manual-progress]").bounding_box()["y"] < applied.locator(".card-footer-actions").bounding_box()["y"]
            assert calls[-1]==(first,"applied","new")
        finally:
            browser.close()


@pytest.mark.parametrize("width,height,scheme", [(320,640,"dark"),(390,844,"light")])
def test_mobile_touch_drag_uses_nearby_status_rail(setup,tmp_path,width,height,scheme):
    fixture,root,stores,calls,read,cas,desktop,mobile=setup
    first=fixture.job_ids[0]
    with served(mobile,True) as origin, sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True,channel=channel)
        try:
            phone=browser.new_page(viewport={"width":width,"height":height},is_mobile=True,
                                   has_touch=True,color_scheme=scheme, reduced_motion="reduce" if scheme=="dark" else "no-preference")
            phone.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            phone.goto(origin+"/?view=matches")
            card=phone.locator(".job-list-item").filter(has=phone.locator(f'a.job-detail-trigger[href="/jobs/{first}"]'))
            grip=card.locator(".card-top-grip")
            floating=phone.locator(".job-drag-rail")
            cdp=phone.context.new_cdp_session(phone)
            def point(locator):
                box=locator.bounding_box()
                return {"x":box["x"]+box["width"]/2,"y":box["y"]+box["height"]/2}
            def touch(kind, p=None):
                cdp.send("Input.dispatchTouchEvent",{"type":kind,"touchPoints":[p] if p else []})
            def center_card():
                # Wait for scrolling to settle before starting a new touch:
                # on a fast Chromium runner the queued scroll event can
                # otherwise correctly cancel the drag immediately.
                card.evaluate("""el=>new Promise(resolve=>{
                    el.scrollIntoView({block:'center',behavior:'instant'});
                    let last, stable=0;
                    function check(){
                        const v=window.visualViewport;
                        const p=[scrollY,el.getBoundingClientRect().top,v?.offsetTop,v?.height].join(':');
                        stable=p===last ? stable+1 : 0;
                        last=p;
                        if(stable>=6) resolve();
                        else requestAnimationFrame(check);
                    }
                    requestAnimationFrame(check);
                })""")
            def begin_drag():
                center_card()
                assert grip.evaluate("el=>{const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));}")
                start=point(grip)
                touch("touchStart",start)
                touch("touchMove", {**start,"y":start["y"]-18})
                expect(floating).to_be_visible()
                assert floating.evaluate("el=>{const r=el.getBoundingClientRect();return r.top>=0 && r.left>=0 && r.right<=innerWidth+1 && r.bottom<=innerHeight;}")
                assert floating.evaluate("el=>{const c=document.querySelector('[data-being-moved]').getBoundingClientRect(),r=el.getBoundingClientRect();return r.bottom<=c.top+1 && c.top-r.bottom<35;}")
                expect(floating.locator("[data-drop-view]")).to_have_count(3)
                assert floating.evaluate("el=>el.getBoundingClientRect().right-el.querySelector('[data-drop-view=reviewed]').getBoundingClientRect().right<10")
                expect(floating.locator('[data-drop-view="applied"]')).to_have_count(0)
                assert floating.locator("[data-drop-view]").evaluate_all("els=>els.map(el=>el.dataset.dropView)")==["matches","possible","reviewed"]
                expect(phone.locator("#main [data-job-views]")).not_to_have_attribute("data-move-mode","drag")
            expect(floating).to_have_count(0)
            center_card()
            # Keyboard and ordinary tap selection still use the real, sticky
            # status tabs, and Escape returns focus without changing status.
            grip.focus()
            phone.keyboard.press("Enter")
            expect(phone.locator("#main [data-job-views]")).to_have_attribute("data-move-mode","pick")
            expect(floating).to_have_count(0)
            phone.keyboard.press("Escape")
            expect(grip).to_be_focused()
            expect(phone.locator("#main [data-job-views]")).not_to_have_attribute("data-move-mode","pick")
            center_card()
            body=point(card.locator(".job-detail-trigger"))
            initial_scroll=phone.evaluate("scrollY")
            touch("touchStart",body)
            touch("touchMove",{**body,"y":body["y"]+50})
            touch("touchEnd")
            phone.wait_for_function("(previous)=>scrollY<previous",arg=initial_scroll)
            expect(floating).to_have_count(0)
            assert calls==[]
            # The ordinary scroll check intentionally generates momentum.
            # Start the independent drag check from a fresh list instead of
            # letting residual scroll cancellation race the next gesture.
            phone.goto(origin+"/?view=matches")
            expect(card).to_be_visible()
            begin_drag()
            phone.screenshot(path=str(tmp_path/f"drag-rail-{width}-{scheme}.png"), animations="disabled")
            touch("touchCancel")
            expect(floating).to_have_count(0)
            assert calls==[]
            # Repeating a gesture and actually releasing over a permitted tab
            # uses the same server validation, not a DOM-only visual simulation.
            begin_drag()
            target=floating.locator('[data-drop-view="possible"]')
            touch("touchMove",point(target))
            expect(target).to_have_attribute("data-over","")
            touch("touchEnd")
            expect(phone).to_have_url(re.compile(r"[?&]view=possible(?:&|$)"))
            expect(card).to_be_visible()
            expect(floating).to_have_count(0)
            assert calls==[(first,"new","new")]
            assert read(first).status=="new"
        finally:
            browser.close()


def test_mobile_detail_back_uses_current_status_tab(setup):
    from src.models import JobPosting
    fixture,root,stores,calls,read,cas,desktop,mobile=setup
    first=fixture.job_ids[0]
    unassigned=fixture.repository.save(JobPosting(
        "Operations Coordinator", "Example Robotics", "Tel Aviv, Israel",
        "https://example.test/independent-role", description="Synthetic listing.",
        source="synthetic", status="new", is_relevant=False))
    with served(mobile,True) as origin, sync_playwright() as pw:
        channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
        if not channel and not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium not installed")
        browser=pw.chromium.launch(headless=True,channel=channel)
        try:
            phone=browser.new_page(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
            phone.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
            back=phone.locator(".back-link")
            job_link=phone.locator(f'a.job-detail-trigger[href="/jobs/{first}"]')
            def check_back(view,label,link):
                expect(back).to_have_attribute("href",f"/?view={view}")
                expect(back).to_contain_text(label)
                back.tap()
                expect(phone).to_have_url(f"{origin}/?view={view}")
                expect(link).to_be_visible()
                expect(phone.locator(f'.view-tab[aria-current="page"]') if view!="all" else phone.locator("[data-all-discoveries]")).to_have_attribute("aria-current","page")
            response=phone.goto(f"{origin}/jobs/{first}?return_to=https://evil.test")
            assert response.headers["cache-control"]=="no-store"
            check_back("matches","Relevant Roles",job_link)
            job_link.tap()
            phone.locator('.detail-status button[value="possible"]').tap()
            check_back("possible","Needs Review",job_link)
            job_link.tap()
            phone.locator('.detail-status button[value="reviewed"]').tap()
            check_back("reviewed","Reviewed",job_link)
            job_link.tap()
            phone.locator("[data-manual-start]").tap()
            expect(phone.locator("[data-manual-progress]")).to_be_visible()
            check_back("applied","Applied",job_link)
            phone.goto(f"{origin}/jobs/{unassigned}")
            check_back("all","All Discoveries",phone.locator(f'a.job-detail-trigger[href="/jobs/{unassigned}"]'))
            assert calls==[(first,"new","new"),(first,"reviewed","new"),(first,"applied","reviewed")]
        finally:
            browser.close()


def test_manual_overlay_apply_and_sync(setup,monkeypatch):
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
    assert m.post(path+"/milestone",data=body,headers={"origin":M}).status_code==409
    for revision,key in enumerate(("message_sent","contact_replied","referral_email_received")):
        assert m.post(path+"/milestone",data={**body,"milestone":key,"expected_revision":str(revision)},headers={"origin":M}).json()["revision"]==revision+1
    html=d.get(f"/jobs/{jid}").text
    assert 'data-manual-toggle="message_sent" role="checkbox" aria-checked="true"' in html
    assert 'data-manual-toggle="referral_email_received" role="checkbox" aria-checked="true"' in html
    # An unavailable identity check must not use a legacy overlay writer to
    # bypass the manual store's return reservation on either dashboard.
    from src.applications.manual_apply import ManualSnapshot
    old_record=stores[0].latest(ManualSnapshot.from_job(local.get_by_id(jid)))
    with monkeypatch.context() as blocked:
        blocked.setattr(ManualApplyAdapter,"supports",lambda self,job:False)
        assert d.post(f"/jobs/{jid}/status",data={"status":"possible","expected_status":"applied","csrf_token":_token(d,jid)},headers={"origin":D}).status_code==409
        mobile_html=m.get(f"/jobs/{jid}").text
        mobile_token=re.search(r'<input type="hidden" name="csrf_token" value="([^"]+)">',mobile_html).group(1)
        assert m.post(f"/jobs/{jid}/status",data={"status":"reviewed","expected":"applied","csrf_token":mobile_token},headers={"origin":M}).status_code==409
        assert local.get_by_id(jid).status=="applied"
        assert stores[1].latest(ManualSnapshot.from_job(local.get_by_id(jid)))==old_record
    assert d.post(f"/jobs/{jid}/status",data={"status":"possible","expected_status":"applied","csrf_token":_token(d,jid)},headers={"origin":D}).status_code==200
    assert local.get_by_id(jid).status=="new"
    assert "data-manual-start" in m.get(f"/jobs/{jid}").text
    assert m.post(path+"/confirm",data={**fields,"operation_id":"9"*32,"csrf_token":_token(m,jid)},headers={"origin":M}).json()=={"status":"applied"}
    assert m.get(f"/jobs/{jid}").text.count('role="checkbox" aria-checked="false"')==3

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
        assert db.execute("PRAGMA user_version").fetchone()==(3,)
        assert db.execute("SELECT message_sent_at,revision FROM manual_applications").fetchone()==("2026-01-01T00:00:00+00:00",7)

@pytest.mark.parametrize("target", ["new","reviewed"])
def test_return_preserves_on_failed_cas_blocks_concurrent_edits_then_resets(setup,target):
    fixture,root,stores,calls,read,cas,*_=setup
    jid=fixture.job_ids[0]
    record=stores[0].confirm(read(jid),"c"*32,message_sent=True,read_job=read,compare_and_set=cas)
    with pytest.raises(Conflict):
        stores[1].record_milestone(read(jid),record.artifact_id,"referral_email_received",recorded=True,
            expected_revision=0,read_job=read)
    record=stores[1].record_milestone(read(jid),record.artifact_id,"contact_replied",recorded=True,
        expected_revision=0,read_job=read)
    with pytest.raises(Conflict):
        stores[0].record_milestone(read(jid),record.artifact_id,"message_sent",recorded=False,
            expected_revision=1,read_job=read)
    record=stores[0].record_milestone(read(jid),record.artifact_id,"referral_email_received",recorded=True,
        expected_revision=1,read_job=read)
    before=(record.message_sent_at,record.contact_replied_at,record.referral_email_received_at)
    def refused(*args):
        current=stores[1].latest(read(jid))
        assert current.return_pending and current.stage==3
        with pytest.raises(Conflict):
            stores[1].record_milestone(read(jid),current.artifact_id,"referral_email_received",
                recorded=False,expected_revision=current.revision,read_job=read)
        with pytest.raises(Conflict):
            stores[1].legacy_transition(read(jid),target,read_job=read,compare_and_set=cas)
        return False
    assert not stores[0].legacy_transition(read(jid),target,read_job=read,compare_and_set=refused)
    current=stores[1].latest(read(jid))
    assert not current.return_pending
    assert (current.message_sent_at,current.contact_replied_at,current.referral_email_received_at)==before
    assert stores[0].legacy_transition(read(jid),target,read_job=read,compare_and_set=cas)
    assert read(jid).status==target
    new=stores[1].confirm(read(jid),"d"*32,message_sent=False,read_job=read,compare_and_set=cas)
    assert new.stage==0
    with pytest.raises(Conflict):
        stores[0].record_milestone(read(jid),record.artifact_id,"message_sent",recorded=True,
            expected_revision=0,read_job=read)


def test_uncertain_return_is_durable_and_never_clears_attestations(setup):
    fixture,root,stores,calls,read,cas,*_=setup
    jid=fixture.job_ids[0]
    record=stores[0].confirm(read(jid),"e"*32,message_sent=True,read_job=read,compare_and_set=cas)
    def uncertain(*args):
        raise TimeoutError
    with pytest.raises(Pending):
        stores[0].legacy_transition(read(jid),"reviewed",read_job=read,compare_and_set=uncertain)
    restarted=ManualApplyStore(root,lambda _:None)
    latest=restarted.latest(read(jid))
    assert latest.return_pending and latest.message_sent_at==record.message_sent_at
    with pytest.raises(Conflict):
        restarted.legacy_transition(read(jid),"reviewed",read_job=read,compare_and_set=cas)
    with pytest.raises(Conflict):
        restarted.record_milestone(read(jid),record.artifact_id,"contact_replied",recorded=True,
                                    expected_revision=0,read_job=read)


def test_v2_out_of_order_history_retained_and_repairable(setup):
    fixture,root,stores,calls,read,cas,*_=setup
    jid=fixture.job_ids[0]
    record=stores[0].confirm(read(jid),"f"*32,message_sent=False,read_job=read,compare_and_set=cas)
    # Simulate a v2 database created by the previous independent-checkbox mode.
    with closing(sqlite3.connect(root/MANUAL_DB)) as db,db:
        db.execute("UPDATE manual_applications SET referral_email_received_at='2026-01-01T00:00:00+00:00',revision=7")
        db.execute("ALTER TABLE manual_applications DROP COLUMN return_target")
        db.execute("PRAGMA user_version=2")
    restarted=ManualApplyStore(root,lambda _:None)
    observed=restarted.latest(read(jid))
    assert observed.revision==7 and observed.message_sent_at is None and observed.contact_replied_at is None
    assert observed.referral_email_received_at=="2026-01-01T00:00:00+00:00"
    with pytest.raises(Conflict):
        restarted.record_milestone(read(jid),record.artifact_id,"contact_replied",recorded=True,expected_revision=7,read_job=read)
    first=restarted.record_milestone(read(jid),record.artifact_id,"message_sent",recorded=True,expected_revision=7,read_job=read)
    repaired=restarted.record_milestone(read(jid),record.artifact_id,"contact_replied",recorded=True,
        expected_revision=first.revision,read_job=read)
    assert repaired.stage==3 and repaired.referral_email_received_at==observed.referral_email_received_at

def test_v2_pending_confirmation_preserved_on_upgrade(setup):
    fixture,root,stores,calls,read,cas,*_=setup
    jid=fixture.job_ids[0]
    def uncertain(*args):
        raise TimeoutError
    with pytest.raises(Pending):
        stores[0].confirm(read(jid),"7"*32,message_sent=False,read_job=read,compare_and_set=uncertain)
    with closing(sqlite3.connect(root/MANUAL_DB)) as db,db:
        db.execute("ALTER TABLE manual_applications DROP COLUMN return_target")
        db.execute("PRAGMA user_version=2")
        before=db.execute("SELECT * FROM manual_applications").fetchall()
    upgraded=ManualApplyStore(root,lambda _:None)
    with closing(sqlite3.connect(root/MANUAL_DB)) as db:
        after=db.execute("SELECT * FROM manual_applications").fetchall()
        assert after==[row+(None,) for row in before]
        assert db.execute("PRAGMA user_version").fetchone()==(3,)
    assert upgraded.resume(read(jid),read_job=read)=={"state":"pending_confirmation"}
    with pytest.raises(Conflict):
        upgraded.confirm(read(jid),"8"*32,message_sent=False,read_job=read,compare_and_set=cas)
