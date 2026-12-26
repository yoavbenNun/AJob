"""A stage-A review reason belongs inside its own desktop card."""
import os
import socket
import sqlite3
import threading
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright
from starlette.testclient import TestClient

from src.matching.stage_a_decisions import reason
from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app


@pytest.fixture
def possible_cards(tmp_path, monkeypatch):
    for key in ("DATABASE_URL", "AJOB_LOCAL_JOB_HTTPS", "AJOB_SOURCE_HEALTH_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    path = tmp_path / "jobs.db"
    repo = JobRepository(path)
    repo.initialize()
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification text")
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason text")
    ids = [
        repo.save(JobPosting("Computing Student", "Synthetic A", "Israel",
                             "https://example.test/student-a")),
        repo.save(JobPosting("Software Student", "Synthetic B", "Israel",
                             "https://example.test/student-b")),
    ]
    with sqlite3.connect(path) as conn:
        conn.executemany("UPDATE job_postings SET stage_a_classification='possible',stage_a_reason=? WHERE id=?",
                         [("confirm_hours", ids[0]), ("confirm_study_evidence", ids[1])])
    app = create_app(path, resume_directory=tmp_path / "resume",
                     outreach_database_path=tmp_path / "outreach.db",
                     application_database_path=tmp_path / "applications.db",
                     personal_notes_database_path=tmp_path / "notes.db",
                     notification_recipient_updater=None)
    return app, {job_id: reason(repo.get_by_id(job_id)) for job_id in ids}


class ReviewReasonOwners(HTMLParser):
    """Track review paragraphs and the job-card article that owns each."""
    def __init__(self):
        super().__init__()
        self.card = None
        self.paragraph = None
        self.reasons = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article" and "job-card" in attrs.get("class", "").split():
            self.card = int(attrs["data-job-id"])
        elif tag == "p" and "match-prompt" in attrs.get("class", "").split():
            self.paragraph = []

    def handle_data(self, data):
        if self.paragraph is not None:
            self.paragraph.append(data)

    def handle_endtag(self, tag):
        if tag == "p" and self.paragraph is not None:
            self.reasons.append((self.card, "".join(self.paragraph).strip()))
            self.paragraph = None
        if tag == "article":
            self.card = None


def test_review_reason_inside_matching_card(possible_cards):
    app, expected = possible_cards
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/?relevance=possible")
    assert response.status_code == 200
    parser = ReviewReasonOwners()
    parser.feed(response.text)
    for job_id, review_reason in expected.items():
        assert [(owner, text) for owner, text in parser.reasons if text == review_reason] == [
            (job_id, review_reason)
        ]


def test_review_reason_grid_has_only_job_cards(possible_cards):
    app, expected = possible_cards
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
        with sync_playwright() as playwright:
            channel = os.environ.get("AJOB_TEST_BROWSER_CHANNEL")
            if not channel and not Path(playwright.chromium.executable_path).is_file():
                pytest.skip("Chromium is not installed")
            browser = playwright.chromium.launch(headless=True, channel=channel)
            try:
                page = browser.new_page(viewport={"width": 1920, "height": 1032})
                page.route("**/*", lambda route: route.continue_()
                           if route.request.url.startswith(origin + "/") else route.abort())
                page.goto(origin + "/?relevance=possible")
                expect(page.locator(".job-grid > *")).to_have_count(2)
                expect(page.locator(".job-grid > .job-card")).to_have_count(2)
                for width in (1920, 1280, 768):
                    page.set_viewport_size({"width": width, "height": 1032})
                    for job_id, review_reason in expected.items():
                        card = page.locator(f'.job-card[data-job-id="{job_id}"]')
                        page.locator(f'[data-focused-id="{job_id}"]').click()
                        expect(card).to_have_attribute("data-focused-active", "")
                        expect(page.locator(".job-card:visible")).to_have_count(1)
                        panel = card.get_by_text(review_reason, exact=True)
                        expect(panel).to_be_visible()
                        bounds, reason_bounds = card.bounding_box(), panel.bounding_box()
                        assert bounds["x"] <= reason_bounds["x"]
                        assert bounds["y"] <= reason_bounds["y"]
                        assert reason_bounds["x"] + reason_bounds["width"] <= bounds["x"] + bounds["width"]
                        assert reason_bounds["y"] + reason_bounds["height"] <= bounds["y"] + bounds["height"]
                    assert page.evaluate("document.documentElement.scrollWidth") <= width
                page.set_viewport_size({"width": 1280, "height": 900})
                first, second = expected
                page.evaluate("window.focusedMarker = 42")
                page.locator(f'[data-focused-id="{first}"]').click()
                page.locator(f'[data-focused-id="{second}"]').click()
                page.go_back()
                expect(page.locator(f'[data-focused-id="{first}"]')).to_have_attribute("aria-current", "true")
                assert page.evaluate("window.focusedMarker") == 42
                card = page.locator(f'.job-card[data-job-id="{first}"]')
                expect(card.locator(".desktop-card-original")).to_be_visible()
                expect(page.get_by_role("button", name="Add Job")).to_be_visible()
                card.locator(".note-trigger").click()
                card.locator("textarea").fill("Synthetic note")
                card.locator('.note-form button[type=submit]').click()
                expect(card.locator(".note-preview")).to_have_text("Synthetic note")
                card.locator(".triage-dismiss").click()
                expect(page.locator(f'[data-focused-id="{first}"]')).to_be_hidden()
                page.locator(".triage-undo").click()
                expect(page.locator(f'[data-focused-id="{first}"]')).to_have_attribute("aria-current", "true")
                card.locator('[data-focused-move="reviewed"]').click()
                expect(page.locator('[data-triage-target="reviewed"] strong')).to_have_text("1")
                expect(page.locator(f'[data-focused-id="{first}"]')).to_be_hidden()
                expect(page.locator(f'[data-focused-id="{second}"]')).to_have_attribute("aria-current", "true")
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
