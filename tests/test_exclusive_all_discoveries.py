import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_shared_triage import SharedTriage


@pytest.mark.parametrize("flag", ["0", "1"])
def test_all_discoveries_is_exclusive_and_orders_ids_before_mobile_pagination(tmp_path, monkeypatch, flag):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", flag)
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    monkeypatch.setattr("src.web.mobile._PAGE_SIZE", 2)
    path = tmp_path / "jobs.db"
    jobs = JobRepository(path)
    jobs.initialize()
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification text")
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason text")
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    def add(name, status="new", offset=0):
        number = len(jobs.list_all()) + 1
        return jobs.save(JobPosting(name, "Synthetic", "Haifa, Israel", f"https://example.test/{number}",
                                    status=status, discovered_at=now + timedelta(days=offset)))
    old_id = add("Old ID, recent timestamp", offset=5)
    relevant = add("Relevant fixture")
    mid_id = add("Middle ID, latest timestamp", offset=10)
    review = add("Needs Review fixture")
    reviewed = add("Reviewed fixture", "reviewed")
    last_id = add("High ID, earliest timestamp", offset=-10)
    applied = add("Applied fixture", "applied")
    triage = tmp_path / "desktop_job_triage.db"
    if flag == "0":
        for job_id, stage in ((relevant, "matches"), (review, "possible")):
            assert SharedTriage(triage).move(job_id, stage, "new", {}, lambda *_: True)
    else:
        with sqlite3.connect(path) as conn:
            conn.executemany("UPDATE job_postings SET stage_a_classification=?,stage_a_reason=? WHERE id=?",
                             [("relevant", "verified_student", relevant),
                              ("possible", "confirm_study_evidence", review)])
    desktop_app = create_app(
        path, resume_directory=tmp_path / "empty", notification_recipient_updater=None,
        outreach_database_path=tmp_path / "outreach.db",
        application_database_path=tmp_path / "apps.db",
        personal_notes_database_path=tmp_path / "notes.db",
    )
    host, owner = "demo.example.ts.net", "owner@example.test"
    mobile_app = create_mobile_app(jobs, MobileAccess(host, owner),
                                   status_writer=lambda *_: True, shared_triage_path=triage)
    def mobile_ids(response):
        assert response.status_code == 200
        return [int(x) for x in re.findall(r'class="job-detail-trigger" href="/jobs/(\d+)"', response.text)]
    with TestClient(desktop_app, base_url="http://127.0.0.1") as desktop, \
         TestClient(mobile_app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as phone:
        all_jobs = desktop.get("/?relevance=all")
        assert all_jobs.status_code == 200
        assert [job.id for job in all_jobs.context["jobs"]] == [last_id, mid_id, old_id]
        assert mobile_ids(phone.get("/?view=all")) == [last_id, mid_id]
        assert mobile_ids(phone.get("/?view=all&page=2")) == [old_id]
        for desktop_view, mobile_view, job_id in (
            ("relevant", "matches", relevant), ("possible", "possible", review),
            ("reviewed", "reviewed", reviewed), ("applied", "applied", applied),
        ):
            response = desktop.get("/", params={"relevance": desktop_view})
            assert response.status_code == 200
            assert [job.id for job in response.context["jobs"]] == [job_id]
            assert mobile_ids(phone.get("/", params={"view": mobile_view})) == [job_id]
