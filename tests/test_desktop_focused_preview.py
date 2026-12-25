"""Synthetic focused workspace only; never reads a real profile or provider."""
import os
from pathlib import Path
import re
import socket
import threading
import time

import pytest
from playwright.sync_api import expect, sync_playwright
from starlette.testclient import TestClient
import uvicorn

from src.web.desktop_apply_preview import create_preview_app


@pytest.fixture
def focused(tmp_path, monkeypatch):
    monkeypatch.setenv("AJOB_LOCAL_JOB_HTTPS", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://private.invalid/forbidden")
    monkeypatch.setenv("RESUME_DIRECTORY", str(tmp_path / "never-read"))
    monkeypatch.setattr("src.web.local_https_jobs.LocalHttpsJobRepository.from_env",
                        lambda: pytest.fail("Unexpected actual HTTPS"))
    monkeypatch.setattr("src.web.app.create_job_repository",
                        lambda *_: pytest.fail("Unexpected actual database"))
    monkeypatch.setattr("src.web.app.parse_resume", lambda *_: pytest.fail("Unexpected actual CV"))
    app = create_preview_app(tmp_path / "preview", focused_workspace=True)
    return app, app.state.desktop_apply_preview, TestClient(app, base_url="http://127.0.0.1")


def test_focused_route_is_private_opt_in_and_uses_same_list_and_score(focused, tmp_path):
    app, store, client = focused
    first = store.job_ids[-1]
    second = store.job_ids[-2]
    assert client.get("/focused?relevance=possible").status_code == 200
    page = client.get(f"/focused?relevance=possible&selected={second}")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "CONCEPT B" in page.text and "No actual CV is accessed" in page.text
    assert f'data-job-id="{second}"' in page.text
    assert f'data-focused-url="/focused?relevance=possible&amp;selected={second}"' in page.text
    assert re.search(r"data-focused-score>(\d+)<", page.text).group(1) == str(store.focused_match(store.repository.get_by_id(second)).score)
    assert client.get("/focused?relevance=possible&selected=-1").status_code == 200
    fragment = client.get(f"/focused?relevance=possible&selected={first}&fragment=1")
    assert "data-focused-workspace" in fragment.text and "<html" not in fragment.text
    assert "desktop-apply-dialog" not in fragment.text
    assert client.get("/focused?relevance=applied&selected=999").status_code == 200
    normal_preview = create_preview_app(tmp_path / "not-focused")
    assert TestClient(normal_preview, base_url="http://127.0.0.1").get("/focused").status_code == 404


def test_focused_browser_selection_layout_and_milestones(focused):
    app, store, _client = focused
    first, second, third = reversed(store.job_ids[-3:])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(.02)
        assert server.started
        with sync_playwright() as pw:
            channel = os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
            if not channel and not Path(pw.chromium.executable_path).is_file():
                pytest.skip("Chromium unavailable")
            browser = pw.chromium.launch(headless=True, channel=channel)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900}, accept_downloads=True)
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(origin + "/focused?relevance=possible")
                detail = page.locator("#focused-detail")
                expect(detail.get_by_role("heading",name=store.repository.get_by_id(first).title,exact=True)).to_be_visible()
                expect(page.locator("[data-focused-select]")).to_have_count(3)
                original = detail.locator("a.desktop-card-original")
                expect(original).to_have_text("Open original posting")
                assert original.evaluate("(a) => getComputedStyle(a).textDecorationLine") == "underline"
                assert original.evaluate("(a) => getComputedStyle(a).color") == "rgb(39, 98, 115)"
                active_tab=page.locator(".stat-card--accent")
                expect(active_tab).to_have_attribute("aria-current", "page")
                assert active_tab.evaluate("(a) => getComputedStyle(a).backgroundColor") == "rgb(255, 255, 255)"
                assert active_tab.locator("span").evaluate("(s) => getComputedStyle(s).color") == "rgb(23, 61, 86)"
                expect(detail.locator("a.desktop-card-linkedin svg")).to_have_count(1)
                screenshot_dir = os.environ.get("AJOB_FOCUSED_TEST_SCREENSHOTS")
                if screenshot_dir:
                    target=Path(screenshot_dir)
                    target.mkdir(parents=True,exist_ok=True)
                for width in (1440, 1280, 1024, 600):
                    page.set_viewport_size({"width":width,"height":800 if width == 1280 else 900})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    left = page.locator(".focused-inbox").bounding_box()
                    right = detail.bounding_box()
                    assert left and right
                    if width >= 1024:
                        assert left["x"]+left["width"] <= right["x"]+1
                        assert original.bounding_box()["y"] < (800 if width == 1280 else 900)
                    else:
                        assert left["y"]+left["height"] <= right["y"]+1
                    if screenshot_dir and width in (1024,600):
                        page.screenshot(path=str(target/f"focused-desktop-{width}.png"),full_page=True)
                page.set_viewport_size({"width":1440,"height":900})
                screenshot_dir = os.environ.get("AJOB_FOCUSED_TEST_SCREENSHOTS")
                if screenshot_dir:
                    target=Path(screenshot_dir)
                    target.mkdir(parents=True,exist_ok=True)
                    page.screenshot(path=str(target/"focused-desktop.png"),full_page=True)
                    page.set_viewport_size({"width":1280,"height":800})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    page.screenshot(path=str(target/"focused-desktop-1280.png"),full_page=True)
                    page.set_viewport_size({"width":1440,"height":900})
                page.evaluate("window.demoMarker = 42")
                row = page.locator(f'[data-focused-row][data-job-id="{second}"] [data-focused-select]')
                row.click()
                expect(detail.get_by_role("heading",name=store.repository.get_by_id(second).title,exact=True)).to_be_visible()
                assert page.evaluate("window.demoMarker") == 42
                expect(row).to_have_attribute("aria-current","true")
                if screenshot_dir:
                    page.screenshot(path=str(target/"focused-details.png"),full_page=True)
                row.press("ArrowDown")
                expect(detail.get_by_role("heading",name=store.repository.get_by_id(third).title,exact=True)).to_be_visible()
                page.go_back()
                expect(detail.get_by_role("heading",name=store.repository.get_by_id(second).title,exact=True)).to_be_visible()
                assert page.evaluate("window.demoMarker") == 42
                # In-place notes retain saved data; the direct selected URL works.
                detail.get_by_role("button",name=re.compile("Personal notes")).click()
                detail.locator("textarea").fill("Synthetic note")
                detail.get_by_role("button",name="Save",exact=True).click()
                expect(page.locator("#focused-feedback")).to_have_text("Note saved.")
                detail.get_by_role("button",name=re.compile("Personal notes")).click()
                expect(detail.locator("textarea")).to_have_value("Synthetic note")
                detail.get_by_role("button",name="Cancel",exact=True).click()
                # Dismiss/undo updates counts and restores this row.
                detail.get_by_role("button",name="Dismiss",exact=True).click()
                expect(page.locator("#focused-feedback")).to_have_text("Job dismissed.")
                expect(page.locator("[data-focused-select]")).to_have_count(2)
                page.locator("#focused-undo").click()
                expect(page.locator("#focused-feedback")).to_have_text("Job restored.")
                expect(page.locator("[data-focused-select]")).to_have_count(3)
                # Normal state move then real isolated Apply workflow, all in place.
                detail.get_by_role("button",name="Reviewed",exact=True).click()
                expect(page.locator('[data-focused-stage="reviewed"]')).to_have_attribute("aria-current","page")
                expect(detail.get_by_role("heading",name=store.repository.get_by_id(second).title,exact=True)).to_be_visible()
                detail.locator("[data-desktop-apply-open]").click()
                dialog=page.locator(".desktop-apply-dialog")
                expect(dialog).to_be_visible()
                dialog.get_by_role("textbox",name="LinkedIn contact").fill("Demo Contact")
                dialog.get_by_role("button",name="Generate Tailored CV").click()
                expect(dialog.get_by_role("link",name="Download PDF")).to_be_visible()
                with page.expect_download() as download:
                    dialog.get_by_role("link",name="Download PDF").click()
                assert download.value.suggested_filename.endswith(".pdf")
                expect(dialog.locator("[data-apply-confirm]")).to_be_disabled()
                dialog.get_by_role("checkbox").check()
                dialog.locator("[data-apply-confirm]").click()
                expect(dialog).not_to_be_visible()
                expect(page.locator('[data-focused-stage="applied"]')).to_have_attribute("aria-current","page")
                progress=detail.locator("[data-apply-progress]")
                expect(progress.locator("[data-apply-stage]")).to_have_text("Stage 1")
                expect(progress.get_by_role("checkbox",name="1. LinkedIn message sent")).to_be_checked()
                progress.get_by_role("checkbox",name="3. Official referral email received").check()
                expect(progress.locator("[data-apply-stage]")).to_have_text("Stage 3")
                expect(progress.get_by_role("checkbox",name="2. Contact replied")).not_to_be_checked()
                progress.get_by_role("checkbox",name="2. Contact replied").check()
                expect(progress.get_by_role("checkbox",name="2. Contact replied")).to_be_checked()
                expect(progress.get_by_role("checkbox",name="2. Contact replied")).to_be_disabled()
                # A disabled checkbox alone is optimistic while the POST is pending.
                # The timestamp is rendered only by the authoritative fragment.
                expect(progress.locator("label:has([data-milestone='contact_replied']) time")).to_have_count(1)
                expect(progress.locator("label:has([data-milestone='referral_email_received']) time")).to_have_count(1)
                expect(progress.locator(".desktop-apply-progress-message")).to_have_text("")
                record = store.latest(store.repository.get_by_id(second))
                assert record["confirmed_at"] and record["contact_replied_at"] and record["referral_email_received_at"]
                expect(progress.locator("label:has([data-milestone='contact_replied']) time")).to_have_attribute("datetime", record["contact_replied_at"])
                expect(progress.locator("[data-apply-stage]")).to_have_text("Stage 3")
                assert page.evaluate("window.demoMarker")==42
                assert not errors
                if screenshot_dir:
                    page.screenshot(path=str(target/"focused-applied.png"),full_page=True)
                # An intentional reload proves both independent milestones survive.
                page.reload()
                expect(progress.locator("[data-apply-stage]")).to_have_text("Stage 3")
                expect(progress.locator("label:has([data-milestone='contact_replied']) time")).to_have_attribute("datetime", record["contact_replied_at"])
                expect(progress.locator("label:has([data-milestone='referral_email_received']) time")).to_have_attribute("datetime", record["referral_email_received_at"])
            finally:
                browser.close()
    finally:
        server.should_exit=True
        thread.join(timeout=10)
        listener.close()
