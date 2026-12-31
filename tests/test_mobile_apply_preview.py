"""Hermetic real mobile template tests: no real CV, account, phone or network."""
from io import BytesIO
import json
import os
from pathlib import Path
import re
import socket
import threading
import time

from pypdf import PdfReader
from playwright.sync_api import expect, sync_playwright
import pytest
from starlette.testclient import TestClient
import uvicorn

from src.web.desktop_apply_preview import DesktopApplyPreview
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_apply_preview import PREVIEW_HOST, PREVIEW_OWNER, create_mobile_preview, preview_loopback

HEADERS = {"tailscale-user-login": PREVIEW_OWNER, "x-forwarded-proto": "https"}
ORIGIN = f"https://{PREVIEW_HOST}"
POST = {"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"}


@pytest.fixture
def demo(tmp_path):
    store = DesktopApplyPreview(tmp_path / "preview")
    app = create_mobile_preview(store)
    client = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 51800), headers=HEADERS)
    return store, app, client


def fields(client, job_id):
    page = client.get(f"/jobs/{job_id}")
    assert page.status_code == 200
    csrf = re.search(r'data-csrf="([^"]+)"', page.text).group(1)
    expected = re.search(r'data-expected-status="([^"]+)"', page.text).group(1)
    return {"csrf_token": csrf, "expected_status": expected, "contact": "Demo Contact"}


def test_mobile_apply_stage_and_independent_referral(demo):
    store, _, client = demo
    job_id, other_id, _ = store.job_ids
    page = client.get("/?view=matches")
    assert "data-mobile-apply-open" in page.text
    assert "mobile-apply-preview.css" in page.text
    assert 'data-drop-view="applied"' not in page.text
    assert 'data-drop-view="reviewed"' in page.text
    data = fields(client, job_id)
    generic = client.post(f"/jobs/{job_id}/status", data={"status":"applied", "expected":"new",
                          "csrf_token":data["csrf_token"]}, headers=POST)
    assert generic.status_code == 403
    move_token = re.search(r'data-move-token="([^"]+)"', page.text).group(1)
    move = client.post(f"/jobs/{job_id}/view", data={"view":"applied", "expected":"new",
                       "csrf_token":move_token}, headers=POST)
    assert move.status_code == 403
    url = f"/jobs/{job_id}/apply-preview"
    generated = client.post(url+"/generate", data=data, headers=POST)
    assert generated.status_code == 200
    artifact = generated.json()["artifact_id"]
    assert client.get(url+"/pdf/"+artifact).status_code == 200
    pdf = client.get(url+"/pdf/"+artifact)
    assert "SYNTHETIC DEMO CV" in PdfReader(BytesIO(pdf.content)).pages[0].extract_text()
    assert client.get(f"/jobs/{other_id}/apply-preview/pdf/{artifact}").status_code == 404
    assert client.post(url+"/confirm", data={**data,"artifact_id":artifact,"message_sent":"no"}, headers=POST).status_code == 400
    assert store.repository.get_by_id(job_id).status == "new"
    assert client.post(url+"/confirm", data={**data,"artifact_id":artifact,"message_sent":"yes"}, headers=POST).status_code == 200
    assert store.repository.get_by_id(job_id).status == "applied"
    detail = client.get(f"/jobs/{job_id}").text
    assert "Demo Contact" in detail and "Download PDF" in detail
    assert "Reply received" in detail and "Official referral email" in detail
    token = re.search(r'data-csrf="([^"]+)"', detail).group(1)
    milestone = {"artifact_id":artifact,"expected_status":"applied","csrf_token":token,"recorded":"yes"}
    assert client.post(url+"/milestone", data={**milestone,"milestone":"referral_email_received"},headers=POST).status_code == 200
    result = store.latest(store.repository.get_by_id(job_id))
    assert result["stage"] == 3 and result["contact_replied_at"] is None and result["referral_email_received_at"]
    listing = client.get("/?view=applied").text
    assert "Stage 3" in listing
    assert client.post(url+"/milestone", data={**milestone,"milestone":"contact_replied"},headers=POST).status_code == 200
    assert store.latest(store.repository.get_by_id(job_id))["stage"] == 3
    assert client.post(url+"/milestone", data={**milestone,"milestone":"contact_replied"},headers=POST).status_code == 409


def test_preview_boundary_and_default_off(demo):
    store, app, client = demo
    job_id = store.job_ids[0]
    data = fields(client, job_id)
    url = f"/jobs/{job_id}/apply-preview/generate"
    assert client.post(url,data=data,headers={**POST,"origin":"https://attacker.example"}).status_code == 403
    assert client.post(url,data={**data,"csrf_token":"bad"},headers=POST).status_code == 403
    assert client.post(url,data={**data,"resume_path":"private.pdf"},headers=POST).status_code == 400
    unauth = TestClient(app,base_url=ORIGIN,client=("127.0.0.1",51800))
    assert unauth.get("/mobile-apply-preview.js").status_code == 403
    with pytest.raises(ValueError):
        create_mobile_app(store.repository, MobileAccess("other.example.ts.net", PREVIEW_OWNER), apply_preview=store)
    normal = create_mobile_app(store.repository, MobileAccess(PREVIEW_HOST,PREVIEW_OWNER),
                               status_writer=lambda *_: True, shared_triage_path=store.root/"desktop_job_triage.db")
    normal_client = TestClient(normal,base_url=ORIGIN,client=("127.0.0.1",51800),headers=HEADERS)
    assert normal_client.get("/mobile-apply-preview.js").status_code == 404
    assert normal_client.post(url,data=data,headers=POST).status_code == 404
    assert "data-mobile-apply-open" not in normal_client.get(f"/jobs/{job_id}").text
    assert 'name="status" value="applied"' in normal_client.get(f"/jobs/{job_id}").text


@pytest.mark.parametrize("width,height", [(390,844),(430,932)])
@pytest.mark.parametrize("theme", ["light","dark"])
def test_real_headless_mobile_sheet_and_keyboard_resize(demo,width,height,theme):
    store, app, _ = demo
    listener=socket.socket(); listener.bind(("127.0.0.1",0)); port=listener.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    server=uvicorn.Server(uvicorn.Config(preview_loopback(app,port),log_level="error",lifespan="off",proxy_headers=False))
    thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True); thread.start()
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
                page=browser.new_page(viewport={"width":width,"height":height},is_mobile=True,has_touch=True,accept_downloads=True,color_scheme=theme)
                page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                page.goto(origin+"/?view=matches")
                # Current real mobile CSS and original active tab retained.
                expect(page.locator(".views [aria-current=page]")).to_have_text("Relevant Roles")
                assert page.locator(".intro").bounding_box()["height"] < 150
                assert page.locator(".intro").evaluate("(e) => getComputedStyle(e, '::after').pointerEvents") == "none"
                assert page.locator(".job-detail-trigger").first.bounding_box()["y"] < height - 48
                assert page.evaluate("document.documentElement.scrollWidth") <= width
                # Validate legibility against actual existing theme surfaces.
                ratio=page.evaluate("""() => { const css=getComputedStyle(document.documentElement); const l=h=>{let c=h.trim().slice(1).match(/../g).map(x=>parseInt(x,16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);return .2126*c[0]+.7152*c[1]+.0722*c[2]}; const r=(a,b)=>(Math.max(a,b)+.05)/(Math.min(a,b)+.05);return {body:r(l(css.getPropertyValue(\"--ink\")),l(css.getPropertyValue(\"--surface\"))),muted:r(l(css.getPropertyValue(\"--muted\")),l(css.getPropertyValue(\"--surface\"))),checked:r(l(css.getPropertyValue(\"--on\")),l(css.getPropertyValue(\"--accent\")))} }""")
                assert min(ratio.values())>=4.5, ratio
                page.locator("[data-mobile-apply-open]").click()
                sheet=page.locator(".mobile-apply-sheet")
                expect(sheet).to_be_visible()
                expect(sheet.locator("[data-mobile-apply-confirm]")).to_be_disabled()
                contact=sheet.get_by_role("textbox",name="LinkedIn contact")
                expect(contact).to_be_focused()
                # Simulate the reduced visual viewport while keyboard would be open.
                page.set_viewport_size({"width":width,"height":420})
                assert sheet.bounding_box()["y"]>=0
                assert page.evaluate("document.documentElement.scrollWidth")<=width
                contact.fill("Demo Contact")
                page.set_viewport_size({"width":width,"height":height})
                sheet.get_by_role("button",name="Generate Tailored CV").click()
                expect(sheet.get_by_role("link",name="Download PDF")).to_be_visible()
                expect(sheet.locator("[data-mobile-apply-confirm]")).to_be_disabled()
                bounds=sheet.bounding_box()
                assert bounds["y"]>=0 and bounds["y"]+bounds["height"]<=height+1
                for control in sheet.locator("button:visible,a:visible,input[name=contact]:visible,label.mobile-apply-check").all():
                    size=control.bounding_box(); assert size["width"]>=44 and size["height"]>=44
                page.evaluate("document.documentElement.style.fontSize='150%'")
                assert sheet.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                sheet.locator("[data-mobile-apply-confirm]").scroll_into_view_if_needed()
                assert sheet.locator("[data-mobile-apply-confirm]").bounding_box()["height"]>=43.99
                page.evaluate("document.documentElement.style.fontSize=''")
                with page.expect_download() as saved:
                    sheet.get_by_role("link",name="Download PDF").click()
                assert saved.value.suggested_filename.endswith(".pdf")
                sheet.get_by_role("checkbox").check()
                expect(sheet.locator("[data-mobile-apply-confirm]")).to_be_enabled()
                sheet.locator("[data-mobile-apply-confirm]").click()
                expect(page.get_by_text("Demo Contact",exact=True)).to_be_visible()
                expect(page.get_by_role("link",name="Download PDF")).to_be_visible()
                reply=page.get_by_role("checkbox",name="Reply received")
                referral=page.get_by_role("checkbox",name="Official referral email")
                expect(reply).to_have_attribute("aria-checked","false")
                expect(referral).to_have_attribute("aria-checked","false")
                expect(page.locator(".mobile-apply-count")).to_have_text("1 of 3 confirmed")
                for control in (reply,referral):
                    box=control.bounding_box(); assert box["width"]>=43.99 and box["height"]>=43.99  # Browser subpixel rounding
                # A server error never marks the circle or starts the success effect.
                failure_route="**/apply-preview/milestone"
                page.route(failure_route,lambda route:route.fulfill(status=500,body="error"))
                referral.focus(); referral.press("Space")
                expect(page.get_by_role("alert").filter(has_text="Could not complete")).to_be_visible()
                expect(referral).to_have_attribute("aria-checked","false")
                expect(page.locator(".just-recorded")).to_have_count(0)
                page.unroute(failure_route)
                # Receiving referral directly leaves reply unrecorded.
                page.emulate_media(reduced_motion="reduce" if width==430 else "no-preference")
                referral.focus(); referral.press("Space")
                expect(referral).to_have_attribute("aria-checked","true")
                expect(reply).to_have_attribute("aria-checked","false")
                expect(reply).to_be_enabled()
                expect(page.locator(".mobile-apply-count")).to_have_text("2 of 3 confirmed")
                expect(page.locator(".just-recorded")).to_have_count(1)
                animation=page.locator(".just-recorded .mobile-apply-milestone-mark").evaluate("e=>getComputedStyle(e).animationName")
                assert animation == ("none" if width == 430 else "mobile-apply-confirmed")
                # Simulate increased text sizing / zoom without real Safari.
                page.evaluate("document.documentElement.style.fontSize='150%'")
                assert page.evaluate("document.documentElement.scrollWidth")<=width
                page.evaluate("document.documentElement.style.fontSize=''")
                page.goto(origin+"/?view=applied")
                expect(page.get_by_text("Stage 3",exact=True)).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth")<=width
            finally:
                browser.close()
    finally:
        server.should_exit=True;thread.join(timeout=10);listener.close()

@pytest.mark.parametrize("width,height", [(320,640),(390,844),(430,932)])
@pytest.mark.parametrize("theme", ["light","dark"])
def test_compact_production_list_without_apply(demo,width,height,theme):
    from src.resume.resume_parser import parse_resume_text

    store, _, _ = demo
    profile = parse_resume_text("Synthetic Student\nSKILLS\nPython, C, SystemVerilog\nEDUCATION\nB.Sc. Software Engineering (in progress)")
    app = create_mobile_app(store.repository, MobileAccess(PREVIEW_HOST,PREVIEW_OWNER),
        profile=profile, status_writer=lambda *_: True,
        shared_triage_path=store.root/"desktop_job_triage.db",
        source_health_path=store.root/"no-source-health.json")
    listener=socket.socket()
    listener.bind(("127.0.0.1",0))
    port=listener.getsockname()[1]
    origin=f"http://127.0.0.1:{port}"
    server=uvicorn.Server(uvicorn.Config(preview_loopback(app,port),log_level="error",lifespan="off",proxy_headers=False))
    thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
    thread.start()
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
                page=browser.new_page(viewport={"width":width,"height":height},is_mobile=True,has_touch=True,color_scheme=theme)
                page.route("**/*",lambda route:route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
                page.goto(origin+"/?view=matches")
                expect(page.locator(".views [aria-current=page]")).to_have_text("Relevant Roles")
                expect(page.locator("link[href='/app.css?v=20261231-header-polish']")).to_have_count(1)
                expect(page.get_by_role("heading",name="AJob")).to_have_count(1)
                expect(page.locator(".intro-wordmark")).to_have_text("AJob")
                expect(page.locator(".site-header .brand")).to_have_text("AJob")
                expect(page.locator(".site-header .brand-mark svg")).to_have_count(1)
                expect(page.locator(".intro-scan-schedule")).to_have_text("Schedule 8 AM · 11 AM · 4 PM")
                expect(page.locator(".intro-monitor-count")).to_have_text("52 Companies scanned")
                expect(page.locator(".intro-scan-report")).to_be_hidden()
                expect(page.locator(".intro-scan-report")).to_contain_text("Scan coverage unavailable.")
                # A real synthetic aggregate is exposed on touch or keyboard without
                # showing a misleading completed fraction in the closed card.
                from src.scheduling.source_health_snapshot import KIND
                (store.root/"no-source-health.json").write_text(json.dumps({
                    "kind":KIND,"version":1,"slot":"2026-01-01T09:17:00+00:00",
                    "coverage":{"completed":43,"expected":52,"deferred":9}
                }),encoding="utf-8")
                page.reload()
                disclosure=page.locator(".intro-monitor-disclosure")
                summary=disclosure.locator("summary")
                report=disclosure.locator(".intro-scan-report")
                expect(summary).to_have_text("52 Companies scanned")
                expect(report).to_be_hidden()
                # Native details is accessible and usable without relying on hover.
                summary.tap()
                expect(report).to_contain_text("Configured company list: 52. Not a completed-scan total.")
                expect(report).to_contain_text("Last reported scan: 43/52 sources complete (partial) · 2026-01-01 09:17 UTC")
                expect(report).to_be_visible()
                summary.focus()
                summary.press("Enter")
                expect(report).to_be_hidden()
                summary.press("Space")
                expect(report).to_be_visible()
                summary.tap()
                expect(report).to_be_hidden()
                summary.blur()
                colors=page.locator(".intro").evaluate(r"""el=>{
                  const rgb=x=>getComputedStyle(x).color.match(/\d+/g).map(Number);
                  const l=c=>c.map(x=>x/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4).reduce((s,x,i)=>s+x*[.2126,.7152,.0722][i],0);
                  // The left count and right schedule sit over different points
                  // in the gradient. Bounds are conservative vs sampled
                  // synthetic renders, including the diagonal highlight.
                  const r=(c,bg)=>(l(c)+.05)/(l(bg)+.05);
                  const count=rgb(el.querySelector('.intro-monitor-count')),schedule=rgb(el.querySelector('.intro-scan-schedule'));
                  return {count,schedule,contrast:Math.min(r(count,[62,100,98]),r(schedule,[78,120,117]))};
                }""")
                assert colors["count"]==[231,240,248] and colors["schedule"]==[242,251,248],colors
                assert colors["contrast"]>=4.5,colors

                # All spin frames fit the card and keep its dimensions unchanged.
                frames=page.locator(".intro").evaluate("""el=>{
                  const r=el.getBoundingClientRect(),j=el.querySelector('.intro-wordmark-j');
                  const animations=el.getAnimations({subtree:true}).filter(a=>a.animationName?.startsWith('wordmark-'));
                  if(animations.length!==2)return false;
                  animations.forEach(a=>a.pause());
                  const gloss=animations.find(a=>a.animationName==='wordmark-gloss-sweep');
                  gloss.currentTime=2580;
                  const from=getComputedStyle(el,'::after').backgroundPosition.split(' ').map(parseFloat);
                  gloss.currentTime=2994;
                  const to=getComputedStyle(el,'::after').backgroundPosition.split(' ').map(parseFloat);
                  if(!(from[0]>to[0] && from[1]>to[1]))return false;
                  for(let n=0;n<3000;n+=60){
                    animations.forEach(a=>a.currentTime=n);
                    const x=j.getBoundingClientRect(),c=el.getBoundingClientRect();
                    if(x.left<c.left || x.right>c.right || x.top<c.top || x.bottom>c.bottom || c.height!==r.height || c.width!==r.width)return false;
                  }
                  return true;
                }""")
                assert frames
                page.emulate_media(reduced_motion="reduce")
                assert page.locator(".intro-wordmark-j").evaluate("el=>getComputedStyle(el).animationName")=="none"
                assert page.locator(".intro").evaluate("el=>getComputedStyle(el,'::after').display")=="none"
                page.emulate_media(reduced_motion="no-preference")

                assert page.locator(".intro").bounding_box()["height"] < 150
                assert page.locator(".intro").evaluate("(e) => getComputedStyle(e, '::after').pointerEvents") == "none"
                assert page.locator(".job-detail-trigger").first.bounding_box()["y"] < height - 48
                assert page.evaluate("document.documentElement.scrollWidth") <= width
                expect(page.locator("[data-mobile-apply-open]")).to_have_count(0)
                expect(page.locator("[data-drop-view=applied]")).to_have_count(1)
            finally:
                browser.close()
    finally:
        server.should_exit=True
        thread.join(timeout=10)
        listener.close()
