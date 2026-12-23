"""Synthetic status and reason flows through each private dashboard."""
from contextlib import closing
import re
import sqlite3

from starlette.testclient import TestClient

from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app


def test_private_dashboards_hide_reason_chooser_but_preserve_storage(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AJOB_STRICT_STUDENT_FEED", raising=False)
    database = tmp_path / "jobs.db"
    reasons = tmp_path / "dismissal_reasons.db"
    repo = JobRepository(database)
    repo.initialize()

    def add_job(i):
        return repo.save(JobPosting("Software Student", "Fixture", "Tel Aviv, Israel",
                                    f"https://example.test/{i}", status="reviewed"))

    desktop_job, mobile_job, default_job = [add_job(i) for i in range(3)]
    app = create_app(database, notification_recipient_updater=None,
                     outreach_database_path=tmp_path / "outreach.db",
                     application_database_path=tmp_path / "applications.db",
                     strict_student_default=True)
    with TestClient(app, base_url="http://127.0.0.1") as desktop:
        page = desktop.get("/?relevance=reviewed")
        assert 'class="desktop-reason-menu"' not in page.text
        assert 'class="triage-dismiss"' in page.text
        assert 'Dismiss with reason' not in page.text
        assert 'class="mobile-reason-menu"' not in page.text
        assert not reasons.exists()
        csrf = page.context["csrf_token"]
        path = f"/jobs/{desktop_job}/dismissal"
        data = {"csrf_token": csrf, "action": "dismiss", "reason": "hours"}
        assert desktop.post(path, data={**data, "reason": "free text"}).status_code == 400
        assert not reasons.exists()
        assert repo.get_by_id(desktop_job).status == "reviewed"
        assert desktop.post(path, data=data).json() == {
            "status": "ignored", "changed": True, "reason_saved": True,
        }
        assert desktop.post(path, data=data).json() == {"status": "ignored", "changed": False}
        assert desktop.post(path, data={**data, "action": "restore"}).status_code == 400
        assert desktop.post(f"/jobs/{default_job}/dismissal",
                            data={"csrf_token": csrf, "action": "dismiss"}).json() == {
                                "status": "ignored", "changed": True,
                            }

    class Jobs:
        def list_current(self):
            return [repo.get_by_id(mobile_job)]

        def get_by_id(self, job_id):
            return repo.get_by_id(job_id)

    host = "demo.example.ts.net"
    owner = "owner@example.test"
    origin = f"https://{host}"
    mobile = create_mobile_app(Jobs(), MobileAccess(host, owner), status_writer=lambda job_id, status, expected: repo.update_status(job_id, status, expected_status=expected),
                               shared_triage_path=tmp_path / "desktop_job_triage.db")
    headers = {"tailscale-user-login": owner, "x-forwarded-proto": "https", "Origin": origin}
    with TestClient(mobile, base_url=origin, headers=headers, client=("127.0.0.1", 51800)) as phone:
        listing = phone.get("/?view=reviewed")
        assert 'class="mobile-reason-menu"' not in listing.text
        assert 'class="job-quick card-dismiss"' in listing.text
        assert 'No reason' not in listing.text
        assert 'class="desktop-reason-menu"' not in listing.text
        token = re.search(r'data-move-token="([0-9a-f]+)"', listing.text)[1]
        view = f"/jobs/{mobile_job}/view"
        data = {"view": "dismiss", "csrf_token": token, "expected": "reviewed",
                "reason": "missing_information"}
        assert phone.post(view, data={**data, "reason": "user text"}).status_code == 400
        assert phone.post(view, data=data, headers={"Origin": "https://other.test"}).status_code == 403
        assert repo.get_by_id(mobile_job).status == "reviewed"
        reply = phone.post(view, data=data)
        assert reply.status_code == 200
        assert reply.json()["reason_saved"] is True
        assert repo.get_by_id(mobile_job).status == "ignored"
        assert phone.post(view, data=data).status_code == 409
        undo = {"view": "undo-dismiss", "expected": "reviewed", "csrf_token": reply.json()["undo"]}
        assert phone.post(view, data=undo).status_code == 200
        assert repo.get_by_id(mobile_job).status == "reviewed"

    with closing(sqlite3.connect(reasons)) as connection:
        rows = connection.execute(
            "SELECT job_id, surface, reason FROM dismissal_reason_events ORDER BY rowid"
        ).fetchall()
    assert rows == [(desktop_job, "desktop", "hours"), (mobile_job, "iphone", "missing_information")]


def test_storage_failure_is_reported_without_changing_status_contract(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db = tmp_path / "jobs.db"
    repo = JobRepository(db)
    repo.initialize()
    job = repo.save(JobPosting("Software Student", "Fixture", "Israel", "https://example.test/job"))
    (tmp_path / "dismissal_reasons.db").mkdir()
    app = create_app(db, notification_recipient_updater=None,
                     outreach_database_path=tmp_path / "outreach.db",
                     application_database_path=tmp_path / "applications.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        csrf = client.get("/").context["csrf_token"]
        reply = client.post(f"/jobs/{job}/dismissal", data={
            "action": "dismiss", "reason": "field", "csrf_token": csrf,
        })
        assert reply.json() == {"status": "ignored", "changed": True, "reason_saved": False}
        assert repo.get_by_id(job).status == "ignored"



def test_mobile_plain_dismiss_in_chromium(tmp_path, monkeypatch):
    """Render the actual iPhone template/JS with an offline synthetic transport."""
    from pathlib import Path
    from urllib.parse import urlsplit

    import pytest
    from playwright.sync_api import expect, sync_playwright

    monkeypatch.delenv("DATABASE_URL", raising=False)
    repo = JobRepository(tmp_path / "jobs.db")
    repo.initialize()
    job_id = repo.save(JobPosting("Software Student", "Fixture", "Tel Aviv, Israel",
                                 "https://example.test/browser", status="reviewed"))

    class Jobs:
        def list_current(self):
            return [] if repo.get_by_id(job_id).status == "ignored" else [repo.get_by_id(job_id)]

        def get_by_id(self, requested):
            return repo.get_by_id(requested)

    def write_status(job_id, status, expected):
        return repo.update_status(job_id, status, expected_status=expected)

    host = "demo.example.ts.net"
    owner = "owner@example.test"
    base = f"https://{host}"
    mobile = create_mobile_app(Jobs(), MobileAccess(host, owner), status_writer=write_status,
                               shared_triage_path=tmp_path / "desktop_job_triage.db")
    with sync_playwright() as p, TestClient(
        mobile, base_url=base, client=("127.0.0.1", 51800),
        headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}
    ) as api:
        if not Path(p.chromium.executable_path).is_file():
            pytest.skip("Chromium is not installed")
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 320, "height": 700},
                                    has_touch=True, is_mobile=True)

            def serve(route):
                url = urlsplit(route.request.url)
                if url.netloc != host:
                    return route.abort()
                path = url.path + ("?" + url.query if url.query else "")
                headers = {key: value for key, value in route.request.headers.items()
                           if key in {"origin", "sec-fetch-site", "content-type"}}
                response = api.request(route.request.method, path,
                                       headers=headers, content=route.request.post_data_buffer)
                return route.fulfill(status=response.status_code, body=response.content,
                                     headers=dict(response.headers))

            page.route("**/*", serve)
            page.goto(base + "/?view=reviewed")
            expect(page.locator(".mobile-reason-menu")).to_have_count(0)
            option = page.get_by_role("button", name="Dismiss Software Student", exact=True)
            expect(option).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth") <= 320
            option.tap()
            expect(page.locator(".job-move-note")).to_contain_text("Job dismissed.")
            assert repo.get_by_id(job_id).status == "ignored"
            page.get_by_role("button", name="Undo").tap()
            expect(page.locator(".job-move-note")).to_contain_text("Job restored.")
            assert repo.get_by_id(job_id).status == "reviewed"
        finally:
            browser.close()
