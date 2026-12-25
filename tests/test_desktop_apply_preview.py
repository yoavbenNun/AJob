"""Prototype only; all jobs, contacts and generated documents are synthetic."""
from io import BytesIO
import os
from pathlib import Path
import re
import socket
import sqlite3
import threading
import time

import pytest
from pypdf import PdfReader
from playwright.sync_api import expect, sync_playwright
from starlette.testclient import TestClient
import uvicorn

from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.desktop_apply_preview import create_preview_app


@pytest.fixture
def preview(tmp_path, monkeypatch):
    # Explicit preview injection must not touch live configuration even if
    # the machine normally uses a real HTTPS or PostgreSQL dashboard.
    monkeypatch.setenv("AJOB_LOCAL_JOB_HTTPS", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://private.invalid/forbidden")
    monkeypatch.setenv("RESUME_DIRECTORY", str(tmp_path / "never-read"))
    monkeypatch.setattr("src.web.local_https_jobs.LocalHttpsJobRepository.from_env",
                        lambda: pytest.fail("Unexpected real HTTPS connection"))
    monkeypatch.setattr("src.web.app.create_job_repository",
                        lambda *_: pytest.fail("Unexpected real DB factory"))
    monkeypatch.setattr("src.web.app.parse_resume", lambda *_: pytest.fail("Unexpected actual resume read"))
    app = create_preview_app(tmp_path / "preview")
    store = app.state.desktop_apply_preview
    client = TestClient(app, base_url="http://127.0.0.1")
    return app, store, client


def _fields(client, job_id, *, contact="Demo Contact", expected_status="new"):
    page = client.get(f"/jobs/{job_id}")
    assert page.status_code == 200
    token = re.search(r'data-csrf="([^"]+)"', page.text).group(1)
    return {"csrf_token": token, "contact": contact, "expected_status": expected_status}


def _generate(client, job_id, fields):
    return client.post(f"/jobs/{job_id}/apply-preview/generate", data=fields)


def _confirm(client, job_id, fields, artifact, manual="yes"):
    return client.post(f"/jobs/{job_id}/apply-preview/confirm", data={**fields,
                        "artifact_id": artifact, "message_sent": manual})


def test_preview_workflow_preserves_each_artifact_and_records_application(preview):
    _, store, client = preview
    job_id, other_id, _ = store.job_ids
    page = client.get("/?relevance=relevant")
    assert "data-desktop-apply-open" in page.text
    assert 'data-triage-target="applied" data-triage-drop-disabled' in page.text
    assert "Synthetic prototype" in page.text
    details = client.get(f"/jobs/{job_id}")
    assert "data-desktop-apply-open" in details.text
    assert 'name="status" value="applied"' not in details.text
    fields = _fields(client, job_id)
    assert client.post(f"/jobs/{job_id}/status", data={"csrf_token": fields["csrf_token"],
                      "expected_status": "new", "status": "applied"}).status_code == 403
    first = _generate(client, job_id, fields)
    assert first.status_code == 200
    a = first.json()
    original_pdf = client.get(a["download_url"])
    assert original_pdf.status_code == 200 and original_pdf.headers["content-type"] == "application/pdf"
    assert "attachment" in original_pdf.headers["content-disposition"]
    assert original_pdf.headers["cache-control"] == "no-store"
    assert "SYNTHETIC DEMO CV" in PdfReader(BytesIO(original_pdf.content)).pages[0].extract_text()
    second = _generate(client, job_id, fields).json()
    assert a["artifact_id"] != second["artifact_id"]
    assert client.get(a["download_url"]).content == original_pdf.content
    assert store.repository.get_by_id(job_id).status == "new"
    assert _confirm(client, job_id, fields, a["artifact_id"], manual="no").status_code == 400
    assert _confirm(client, job_id, {**fields, "contact": "Another Person"}, a["artifact_id"]).status_code == 409
    assert _confirm(client, other_id, fields, a["artifact_id"]).status_code == 404
    assert client.get(f"/jobs/{other_id}/apply-preview/pdf/{a['artifact_id']}").status_code == 404
    assert _confirm(client, job_id, fields, "unknown").status_code == 404
    assert store.repository.get_by_id(job_id).status == "new"
    success = _confirm(client, job_id, fields, a["artifact_id"])
    assert success.status_code == 200 and success.json()["status"] == "applied"
    assert store.repository.get_by_id(job_id).status == "applied"
    assert _confirm(client, job_id, fields, second["artifact_id"]).status_code == 409
    assert _confirm(client, job_id, fields, a["artifact_id"]).status_code == 409
    detail = client.get(success.json()["redirect"])
    assert "Demo Contact" in detail.text and "Download PDF" in detail.text
    assert a["download_url"] in detail.text and "data-desktop-apply-open" not in detail.text
    assert "Verification Student" in client.get("/?relevance=applied").text
    with sqlite3.connect(store.database_path) as db:
        assert db.execute("SELECT COUNT(*) FROM preview_application_artifacts").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM preview_application_artifacts WHERE confirmed_at IS NOT NULL").fetchone()[0] == 1


def _milestone(client, job_id, fields, artifact, milestone, **extra):
    return client.post(f"/jobs/{job_id}/apply-preview/milestone", data={
        "artifact_id": artifact, "expected_status": "applied", "csrf_token": fields["csrf_token"],
        "milestone": milestone, "recorded": "yes", **extra,
    })


def test_manual_milestones_are_independent_and_immutable(preview):
    _, store, client = preview
    job_id, other_id, _ = store.job_ids
    fields = _fields(client, job_id)
    other_fields = _fields(client, other_id)
    artifact = _generate(client, job_id, fields).json()["artifact_id"]
    unrelated = _generate(client, other_id, other_fields).json()["artifact_id"]
    assert _milestone(client, job_id, fields, artifact, "contact_replied").status_code == 409
    assert _confirm(client, job_id, fields, artifact).status_code == 200
    assert _confirm(client, other_id, other_fields, unrelated).status_code == 200
    before = store.latest(store.repository.get_by_id(job_id))
    assert before["stage"] == 1 and before["confirmed_at"]
    assert before["contact_replied_at"] is None and before["referral_email_received_at"] is None
    cards = client.get("/?relevance=applied")
    assert cards.status_code == 200 and cards.text.count('data-apply-stage="1"') == 2
    assert "Demo Contact" not in cards.text and artifact not in cards.text
    for invalid in ("message_sent", "confirmed_at", "stage1", "unknown", "contact_replied_at"):
        assert _milestone(client, job_id, fields, artifact, invalid).status_code == 400
    assert _milestone(client, job_id, fields, artifact, "contact_replied", recorded="no").status_code == 400
    assert _milestone(client, job_id, fields, artifact, "contact_replied", csrf_token="bad").status_code == 403
    assert _milestone(client, job_id, fields, artifact, "contact_replied", expected_status="reviewed").status_code == 409
    assert _milestone(client, other_id, other_fields, artifact, "contact_replied").status_code == 404
    assert _milestone(client, job_id, fields, unrelated, "contact_replied").status_code == 404
    assert client.post(f"/jobs/{job_id}/apply-preview/milestone", data={
        "artifact_id": artifact, "expected_status": "applied", "csrf_token": fields["csrf_token"],
        "milestone": "contact_replied", "recorded": "yes", "timestamp": "2000-01-01",
    }).status_code == 400
    assert client.post(f"/jobs/{job_id}/apply-preview/milestone", data={
        "artifact_id": artifact, "expected_status": "applied", "csrf_token": fields["csrf_token"],
        "milestone": "contact_replied", "recorded": "yes",
    }, headers={"Origin": "https://foreign.test"}).status_code == 403
    assert store.latest(store.repository.get_by_id(job_id)) == before

    # Referral can arrive without a reply: stage 3 must not silently check stage 2.
    assert _milestone(client, job_id, fields, artifact, "referral_email_received").status_code == 200
    referral = store.latest(store.repository.get_by_id(job_id))
    assert referral["stage"] == 3 and referral["contact_replied_at"] is None
    assert referral["referral_email_received_at"] and referral["confirmed_at"] == before["confirmed_at"]
    assert _milestone(client, job_id, fields, artifact, "referral_email_received").status_code == 409
    assert store.latest(store.repository.get_by_id(job_id)) == referral
    assert _milestone(client, job_id, fields, artifact, "contact_replied").status_code == 200
    final = store.latest(store.repository.get_by_id(job_id))
    assert final["stage"] == 3 and final["contact_replied_at"]
    assert final["confirmed_at"] == before["confirmed_at"]
    assert final["referral_email_received_at"] == referral["referral_email_received_at"]
    assert _milestone(client, job_id, fields, artifact, "contact_replied").status_code == 409
    # The independent second application reaches stage 2 normally.
    assert _milestone(client, other_id, other_fields, unrelated, "contact_replied").status_code == 200
    result = store.latest(store.repository.get_by_id(other_id))
    assert result["stage"] == 2 and result["referral_email_received_at"] is None
    assert 'data-apply-stage="3"' in client.get("/?relevance=applied").text
    assert 'data-apply-stage="2"' in client.get("/?relevance=applied").text
    assert store.repository.get_by_id(job_id).status == "applied"
    assert store.repository.get_by_id(other_id).status == "applied"


def test_milestone_races_and_status_changes_do_not_rewrite_history(preview):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi import HTTPException

    _, store, client = preview
    job_id, other_id, _ = store.job_ids
    fields = _fields(client, job_id)
    artifact = _generate(client, job_id, fields).json()["artifact_id"]
    other_fields = _fields(client, other_id)
    other_artifact = _generate(client, other_id, other_fields).json()["artifact_id"]
    assert _confirm(client, job_id, fields, artifact).status_code == 200
    assert _confirm(client, other_id, other_fields, other_artifact).status_code == 200

    def record(job_id, artifact_id, milestone):
        try:
            store.record_milestone(job_id, artifact_id, "applied", milestone, "yes")
            return 200
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        both = [pool.submit(record, job_id, artifact, "contact_replied") for _ in range(2)]
        assert sorted(task.result() for task in both) == [200, 409]
        independent = [pool.submit(record, other_id, other_artifact, milestone)
                       for milestone in ("contact_replied", "referral_email_received")]
        assert [task.result() for task in independent] == [200, 200]
    both = store.latest(store.repository.get_by_id(other_id))
    assert both["contact_replied_at"] and both["referral_email_received_at"]
    assert both["stage"] == 3
    snapshot = store.latest(store.repository.get_by_id(job_id))
    # Moving out of Applied hides progress but never resets the immutable record;
    # a later Apply requires an explicit correction policy, not another confirmation.
    move = client.post(f"/jobs/{job_id}/status", data={
        "csrf_token": fields["csrf_token"], "expected_status": "applied", "status": "reviewed"},
        headers={"Accept": "application/json"})
    assert move.status_code == 200
    assert _milestone(client, job_id, fields, artifact, "referral_email_received").status_code == 409
    assert _generate(client, job_id, {**fields, "expected_status": "reviewed"}).status_code == 409
    assert "data-desktop-apply-open" not in client.get(f"/jobs/{job_id}").text
    with sqlite3.connect(store.database_path) as db:
        assert db.execute("SELECT confirmed_at, contact_replied_at, referral_email_received_at "
                          "FROM preview_application_artifacts WHERE artifact_id=?", (artifact,)).fetchone() == (
                              snapshot["confirmed_at"], snapshot["contact_replied_at"], None)
        assert db.execute("SELECT COUNT(*) FROM preview_application_artifacts "
                          "WHERE job_id=? AND confirmed_at IS NOT NULL", (job_id,)).fetchone() == (1,)

def test_invalid_requests_do_not_generate_send_or_apply(preview):
    _, store, client = preview
    first = store.job_ids[0]
    fields = _fields(client, first)
    for contact in ("", "   ", "x" * 121, "bad\nname"):
        assert _generate(client, first, {**fields, "contact": contact}).status_code == 400
    assert _generate(client, first, {**fields, "csrf_token": "bad"}).status_code == 403
    assert _generate(client, first, {**fields, "expected_status": "applied"}).status_code == 409
    assert _generate(client, 900, fields).status_code == 404
    assert _generate(client, first, {**fields, "resume_path": "C:/never-read.pdf"}).status_code == 400
    assert client.post(f"/jobs/{first}/apply-preview/generate", data=fields,
                       headers={"Origin": "https://example.test"}).status_code == 403
    assert client.get(f"/jobs/{first}/apply-preview/pdf/unknown").status_code == 404
    assert client.post("/jobs/import", data={"url": "https://example.test/real"}).status_code in (404, 405)
    with sqlite3.connect(store.database_path) as db:
        assert db.execute("SELECT COUNT(*) FROM preview_application_artifacts").fetchone()[0] == 0
        assert store.repository.get_by_id(first).status == "new"


def test_atomic_confirmation_rejects_changed_status_and_corrupted_pdf(preview):
    _, store, client = preview
    job_id = store.job_ids[0]
    fields = _fields(client, job_id)
    a = _generate(client, job_id, fields).json()
    status_move = client.post(f"/jobs/{job_id}/status", data={"csrf_token": fields["csrf_token"],
                              "expected_status": "new", "status": "reviewed"},
                              headers={"Accept": "application/json"})
    assert status_move.status_code == 200
    assert _confirm(client, job_id, fields, a["artifact_id"]).status_code == 409
    new_fields = _fields(client, job_id, expected_status="reviewed")
    b = _generate(client, job_id, new_fields).json()
    with sqlite3.connect(store.database_path) as db:
        db.execute("UPDATE preview_application_artifacts SET pdf=? WHERE artifact_id=?", (b"changed", b["artifact_id"]))
    assert client.get(b["download_url"]).status_code == 409
    assert _confirm(client, job_id, new_fields, b["artifact_id"]).status_code == 409
    assert store.repository.get_by_id(job_id).status == "reviewed"


def test_default_off_and_fresh_directory_requirement(tmp_path, monkeypatch):
    for key in ("AJOB_LOCAL_JOB_HTTPS", "DATABASE_URL", "AJOB_SOURCE_HEALTH_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    staging = tmp_path / "existing"
    staging.mkdir()
    marker = staging / "existing.txt"
    marker.write_text("unchanged", encoding="utf-8")
    with pytest.raises(FileExistsError):
        create_preview_app(staging)
    assert marker.read_text(encoding="utf-8") == "unchanged"
    repo = JobRepository(tmp_path / "normal.db")
    repo.initialize()
    job_id = repo.save(JobPosting("Sample Intern", "Demo", "Israel", "https://example.test/normal", status="reviewed"))
    app = create_app(repo.database_path, outreach_database_path=tmp_path / "outreach.db",
                     application_database_path=tmp_path / "applications.db",
                     personal_notes_database_path=tmp_path / "notes.db", notification_recipient_updater=None)
    client = TestClient(app, base_url="http://127.0.0.1")
    page = client.get(f"/jobs/{job_id}")
    assert "data-desktop-apply-open" not in page.text
    assert 'name="status" value="applied"' in page.text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    legacy = client.post(f"/jobs/{job_id}/status", data={"csrf_token": csrf,
                         "expected_status": "reviewed", "status": "applied"},
                         headers={"Accept": "application/json"})
    assert legacy.status_code == 200 and repo.get_by_id(job_id).status == "applied"
    assert client.post(f"/jobs/{job_id}/apply-preview/generate").status_code == 404
    assert client.get(f"/jobs/{job_id}/apply-preview/pdf/unknown").status_code == 404
    assert client.post(f"/jobs/{job_id}/apply-preview/milestone").status_code == 404


def test_browser_modal_from_dashboard_and_detail(preview):
    app, store, _ = preview
    job_id, second_id, _ = store.job_ids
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
                pytest.skip("Chromium is not installed")
            browser = pw.chromium.launch(headless=True, channel=channel)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 850}, accept_downloads=True)
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                page.goto(origin + "/?relevance=relevant")
                page.locator(f'.job-card[data-job-id="{job_id}"] [data-desktop-apply-open]').click()
                dialog = page.locator(".desktop-apply-dialog")
                expect(dialog).to_be_visible()
                expect(dialog.locator("[data-apply-confirm]")).to_be_disabled()
                dialog.get_by_role("textbox", name="LinkedIn contact").fill("Mock Contact")
                dialog.get_by_role("button", name="Generate Tailored CV").click()
                expect(dialog.get_by_role("link", name="Download PDF")).to_be_visible()
                expect(dialog.locator("[data-apply-confirm]")).to_be_disabled()
                with page.expect_download() as info:
                    dialog.get_by_role("link", name="Download PDF").click()
                assert info.value.suggested_filename.endswith(".pdf")
                dialog.get_by_role("checkbox").check()
                expect(dialog.locator("[data-apply-confirm]")).to_be_enabled()
                dialog.locator("[data-apply-confirm]").click()
                expect(page.get_by_text("Mock Contact", exact=True)).to_be_visible()
                assert page.url == f"{origin}/jobs/{job_id}"
                expect(page.get_by_role("link", name="Download PDF")).to_be_visible()
                progress = page.locator("[data-apply-progress]")
                expect(progress.locator("[data-apply-stage]")).to_have_text("Stage 1")
                sent = progress.get_by_role("checkbox", name="1. LinkedIn message sent")
                reply = progress.get_by_role("checkbox", name="2. Contact replied")
                referral = progress.get_by_role("checkbox", name="3. Official referral email received")
                expect(sent).to_be_checked()
                expect(sent).to_be_disabled()
                expect(reply).not_to_be_checked()
                expect(referral).not_to_be_checked()
                detail_url = f"{origin}/jobs/{job_id}"
                milestone_url = detail_url + "/apply-preview/milestone"

                def confirm_milestone(checkbox, milestone, timestamp_key):
                    # The checkbox is optimistically checked and all pending controls
                    # are disabled before the POST. Those properties alone do not
                    # prove the save or the subsequent same-URL reload completed.
                    with page.expect_response(lambda response: response.url == milestone_url
                                              and response.request.method == "POST") as pending_response:
                        checkbox.check()
                    response = pending_response.value
                    # Chromium may discard the response body once the app reloads.
                    # The rendered and persisted timestamp below proves completion.
                    assert response.status == 200
                    timestamp = progress.locator(f'input[data-milestone="{milestone}"] + span time')
                    expect(timestamp).to_be_visible()
                    page.wait_for_load_state("load")
                    expect(page).to_have_url(detail_url)
                    record = store.latest(store.repository.get_by_id(job_id))
                    assert record[timestamp_key]
                    expect(timestamp).to_have_attribute("datetime", record[timestamp_key])
                    expect(checkbox).to_be_checked()
                    expect(checkbox).to_be_disabled()
                    return record

                record = confirm_milestone(referral, "referral_email_received", "referral_email_received_at")
                assert record["contact_replied_at"] is None
                expect(progress.locator("[data-apply-stage]")).to_have_text("Stage 3")
                expect(reply).not_to_be_checked()
                page.goto(origin + "/?relevance=applied")
                expect(page.locator(f'.job-card[data-job-id="{job_id}"] [data-apply-stage]')).to_have_text("Stage 3")
                page.goto(detail_url)
                record = confirm_milestone(reply, "contact_replied", "contact_replied_at")
                assert record["referral_email_received_at"]
                expect(progress.locator("[data-apply-stage]")).to_have_text("Stage 3")
                page.goto(f"{origin}/jobs/{second_id}")
                expect(page).to_have_url(f"{origin}/jobs/{second_id}")
                page.locator("[data-desktop-apply-open]").click()
                expect(dialog).to_be_visible()
                dialog.get_by_role("button", name="Cancel").click()
                expect(dialog).not_to_be_visible()
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
