"""Real Apply modal recovery in an isolated mobile browser, no actual model or CV."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import socket
import threading
import time

import pytest
from playwright.sync_api import sync_playwright, expect
from pypdf import PdfWriter
import uvicorn
from src.applications.shared_apply import ApplyStore, JobSnapshot, PreparedPDF, Pending
from src.web.desktop_apply_preview import DesktopApplyPreview
from src.web.app import create_app
from starlette.responses import PlainTextResponse
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_apply_preview import PREVIEW_HOST, PREVIEW_OWNER, preview_loopback
from src.web.real_apply import RealApplyAdapter


class DemoProtector:
    def seal(self, data):
        return data
    def open(self, data):
        return data


@pytest.mark.parametrize('mode',['mobile','desktop'])
def test_reopens_ready_and_pending_without_second_paid_call(tmp_path, monkeypatch, mode):
    monkeypatch.delenv('DATABASE_URL',raising=False)
    monkeypatch.delenv('AJOB_LOCAL_JOB_HTTPS',raising=False)
    fixture = DesktopApplyPreview(tmp_path/"fixture")
    root=tmp_path/"shared";root.mkdir()
    store=ApplyStore(root,DemoProtector(),lambda _:None)
    repo=fixture.repository
    first,second,_=fixture.job_ids
    def read(jid):
        job=repo.get_by_id(jid)
        return JobSnapshot.from_canonical_job(job) if job else None
    def cas(jid,target,expected):
        return repo.update_status(jid,target,expected_status=expected) is not None
    writer=PdfWriter();writer.add_blank_page(width=612,height=792);buffer=BytesIO();writer.write(buffer)
    renders=[]
    digest=sha256(b"fictional original").hexdigest()
    def render(job):
        renders.append(job.job_id)
        if job.job_id==second:
            raise TimeoutError("synthetic ambiguous generation")
        return PreparedPDF(buffer.getvalue(),digest)
    assert store.generate(read(first),"Saved Contact","1"*32,read_job=read,render=render)== "1"*32
    with pytest.raises(Pending):
        store.generate(read(second),"Pending Contact","2"*32,read_job=read,render=render)
    adapter=RealApplyAdapter(store,read_job=read,compare_and_set=cas,render=render,enabled=True,
        snapshot_from_job=JobSnapshot.from_canonical_job,verify_original=lambda value:value==digest)
    if mode=="mobile":
        app=create_mobile_app(repo,MobileAccess(PREVIEW_HOST,PREVIEW_OWNER),status_writer=cas,real_apply=adapter)
    else:
        app=create_app(database_path=fixture.database_path,outreach_database_path=tmp_path/"outreach.db",
            application_database_path=tmp_path/"applications.db",personal_notes_database_path=tmp_path/"notes.db",
            notification_recipient_updater=None,contact_people_path=tmp_path/"contacts.json",
            source_health_path=tmp_path/"health.json",strict_student_default=True,real_apply=adapter)
    listener=socket.socket();listener.bind(("127.0.0.1",0));port=listener.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    async def desktop_test_loopback(scope,receive,send):
        # Test-only rewrite from an isolated ephemeral listener, never reach
        # the installed service listening on the canonical desktop port.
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
            if k==b"host":
                v=b"127.0.0.1:8001"
            elif k==b"origin" and v==local_origin:
                v=b"http://127.0.0.1:8001"
            elif k==b"referer" and v.startswith(local_origin+b"/"):
                v=b"http://127.0.0.1:8001"+v[len(local_origin):]
            rewritten.append((k,v))
        await app({**scope,"headers":rewritten},receive,send)
    interface=preview_loopback(app,port) if mode=="mobile" else desktop_test_loopback
    server=uvicorn.Server(uvicorn.Config(interface,log_level="error",lifespan="off",proxy_headers=False))
    thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True);thread.start()
    try:
        deadline=time.monotonic()+10
        while not server.started and time.monotonic()<deadline:
            time.sleep(.02)
        assert server.started
        with sync_playwright() as pw:
            channel=os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
            if not channel and not Path(pw.chromium.executable_path).is_file():
                pytest.skip("Chromium not installed")
            browser=pw.chromium.launch(headless=True,channel=channel)
            try:
                page=browser.new_page(viewport={"width":390,"height":844} if mode=="mobile" else {"width":1440,"height":900},
                    is_mobile=mode=="mobile",has_touch=mode=="mobile",accept_downloads=True)
                button="[data-mobile-apply-open]" if mode=="mobile" else "[data-desktop-apply-open]"
                dialog=".mobile-apply-sheet" if mode=="mobile" else ".desktop-apply-dialog"
                generate="[data-mobile-apply-generate]" if mode=="mobile" else "[data-apply-generate]"
                confirm="[data-mobile-apply-confirm]" if mode=="mobile" else "[data-apply-confirm]"
                page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                page.goto(f"{origin}/jobs/{first}")
                page.locator(button).click()
                sheet=page.locator(dialog)
                expect(sheet.get_by_role("textbox",name="LinkedIn contact")).to_have_value("Saved Contact")
                expect(sheet.get_by_role("textbox",name="LinkedIn contact")).not_to_be_editable()
                expect(sheet.get_by_role("link",name="Download PDF")).to_be_visible()
                expect(sheet.locator(generate)).to_be_disabled()
                expect(sheet.get_by_role("checkbox")).to_be_disabled()
                # Reload/another entry point preserves the same owner-local artifact.
                page.reload()
                page.locator(button).click()
                expect(sheet.get_by_role("textbox",name="LinkedIn contact")).to_have_value("Saved Contact")
                with page.expect_download() as saved:
                    sheet.get_by_role("link",name="Download PDF").click()
                assert saved.value.suggested_filename=="tailored-"+"1"*32+".pdf"
                sheet.get_by_role("checkbox").check()
                sheet.locator(confirm).click()
                expect(page.get_by_text("Saved Contact",exact=True)).to_be_visible()
                assert repo.get_by_id(first).status=="applied"
                if mode == "desktop":
                    page.goto(f"{origin}/?relevance=applied")
                    row = page.locator(f'[data-focused-id="{first}"]')
                    expect(row.locator("[data-focused-row-stage]")).to_have_text("Stage 1")
                    expect(row).to_have_attribute("aria-current", "true")
                    expect(page.locator(f'.job-card[data-job-id="{first}"] [data-apply-stage]')).to_have_text("Stage 1")
                page.goto(f"{origin}/jobs/{second}")
                page.locator(button).click()
                expect(sheet.get_by_role("status")).to_contain_text("PDF generation is pending")
                expect(sheet.locator(generate)).to_be_disabled()
                expect(sheet.locator(confirm)).to_be_disabled()
                assert repo.get_by_id(second).status=="new"
                assert renders==[first,second]
            finally:
                browser.close()
    finally:
        server.should_exit=True
        thread.join(timeout=10)
        listener.close()
