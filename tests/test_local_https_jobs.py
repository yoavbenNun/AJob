"""No network, real account, SQL connection, or installed runtime in these tests."""
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from src.web.app import create_app
from src.web.local_https_jobs import LocalHttpsJobRepository, LocalJobApiClient
from src.web.data_api_transport import DataApiError
from src.storage.personal_notes_repository import PersonalNotesRepository
from test_data_api_repository import row
from test_data_api_transport import NOW, ORIGIN, SUBJECT, jwt


def make_repository(*, role="ajob_local_api", version=2):
    requests = []
    job = row()
    job.update(stage_a_classification="possible", stage_a_reason="confirm_study_evidence")
    def route(request):
        requests.append(request)
        if request.url.path == "/auth/v1/token":
            return httpx.Response(200, json={"access_token": jwt(role=role)})
        if request.url.path == "/auth/v1/user":
            return httpx.Response(200, json={"id": SUBJECT})
        assert request.headers["Accept-Profile"] == "ajob_local_api"
        assert request.headers["Authorization"] == "Bearer " + jwt(role=role)
        name = request.url.path.rsplit("/", 1)[-1]
        args = json.loads(request.content)
        if name == "ajob_preflight":
            return httpx.Response(200, json={"ready": True, "version": version})
        if name == "ajob_jobs":
            return httpx.Response(200, json=[job])
        if name == "ajob_job":
            return httpx.Response(200, json=job)
        if name == "ajob_status":
            if args["p_expected_status"] not in (None, job["status"]):
                return httpx.Response(200, json=None)
            job["status"] = args["p_status"]
            return httpx.Response(200, json=job)
        pytest.fail("Unexpected operation")
    api = LocalJobApiClient(ORIGIN, "sb_publishable_synthetic", "machine@example.test",
                            "synthetic-password", SUBJECT,
                            client=httpx.Client(transport=httpx.MockTransport(route)),
                            clock=lambda: NOW)
    return LocalHttpsJobRepository(api), requests, job


@pytest.mark.parametrize("role,version", [("ajob_cloud_api", 2), ("service_role", 2), ("anon", 2), ("authenticated", 2), ("ajob_local_api", 1)])
def test_wrong_scope_or_legacy_preflight_denied(role, version):
    repo, requests, _ = make_repository(role=role, version=version)
    with pytest.raises(DataApiError):
        repo.initialize()
    assert all(not r.url.path.endswith("/ajob_jobs") for r in requests)


def test_local_adapter_rejects_notes_rpc_and_missing_decisions():
    repo, requests, job = make_repository()
    repo.initialize()
    before = len(requests)
    with pytest.raises(DataApiError):
        repo.client.rpc("ajob_notes")
    assert len(requests) == before
    del job["stage_a_reason"]
    with pytest.raises(RuntimeError, match="decision"):
        repo.list_all()


def test_local_desktop_entrypoint_uses_https_and_preserves_local_notes(tmp_path, monkeypatch):
    repo, requests, job = make_repository()
    monkeypatch.setenv("AJOB_LOCAL_JOB_HTTPS", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setattr(LocalHttpsJobRepository, "from_env", lambda: repo)
    monkeypatch.setattr("src.web.app.create_job_repository",
                        lambda *_: pytest.fail("Unexpected direct SQL or SQLite fallback"))
    path = tmp_path / "personal_notes.db"
    notes = PersonalNotesRepository(path)
    notes.initialize()
    notes.save(1, "Local note retained")
    app = create_app(tmp_path / "unused.db", outreach_database_path=tmp_path / "outreach.db",
                     application_database_path=tmp_path / "applications.db",
                     personal_notes_database_path=path)
    client = TestClient(app, base_url="http://127.0.0.1")
    assert client.get("/health").json()["storage"] == "https"
    page = client.get("/?relevance=possible")
    assert page.status_code == 200
    assert "Software Student" in page.text
    assert "Local note retained" in page.text
    assert "confirm" in page.text.lower()
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/jobs/1").text).group(1)
    assert client.post("/jobs/1/status", data={"status": "reviewed", "expected_status": "new"},
                       follow_redirects=False).status_code == 403
    changed = client.post("/jobs/1/status", data={"status": "reviewed", "expected_status": "new",
                           "csrf_token": csrf}, follow_redirects=False)
    assert changed.status_code == 303
    assert repo.update_status(1, "applied", expected_status="new") is None
    assert job["status"] == "reviewed"
    assert notes.for_jobs([1]) == {1: "Local note retained"}
    assert not (tmp_path / "unused.db").exists()


def test_explicit_mode_rejects_sql_credentials(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://dashboard@synthetic/jobs")
    with pytest.raises(ValueError, match="job-only"):
        LocalHttpsJobRepository.from_env()

@pytest.mark.parametrize("flag", ["0", "1"])
def test_provider_possible_route_requires_explicit_stage_a_in_both_local_dashboards(tmp_path, monkeypatch, flag):
    import sqlite3
    from src.matching.stage_a_decisions import PROVIDER_ONLY_SOURCE
    from src.web.mobile import MobileAccess, create_mobile_app
    from src.web.mobile_repository import MobileJobs
    from src.storage.job_repository import JobRepository
    from src.models import JobPosting

    repo, _, row_data = make_repository()
    title = "Synthetic Backend Intern"
    row_data.update(title=title, company="Synthetic", location="Haifa, Israel",
                    is_relevant=False, source=PROVIDER_ONLY_SOURCE)
    monkeypatch.setenv("AJOB_LOCAL_JOB_HTTPS", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", flag)
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    monkeypatch.setattr(LocalHttpsJobRepository, "from_env", lambda: repo)
    monkeypatch.setattr("src.web.app.create_job_repository",
                        lambda *_: pytest.fail("Unexpected direct SQL or SQLite fallback"))
    desktop = TestClient(create_app(tmp_path / "unused.db",
                                   personal_notes_database_path=tmp_path / "notes.db"),
                         base_url="http://127.0.0.1")
    assert desktop.get("/health").json()["stage_a_decisions"] == (flag == "1")
    possible = desktop.get("/?relevance=possible")
    all_jobs = desktop.get("/?relevance=all")
    assert (title in possible.text) == (flag == "1")
    assert (title in all_jobs.text) == (flag == "0")
    warning = "Goozali listing; confirm employer details, work hours and student eligibility."
    assert (warning in possible.text) == (flag == "1")
    assert "Jobs data: Goozali" in (possible.text if flag == "1" else all_jobs.text)

    db = tmp_path / "phone.db"
    storage = JobRepository(db)
    storage.initialize()
    job_id = storage.save(JobPosting(title, "Synthetic", "Haifa, Israel",
                                    "https://example.test/jobs/1", source=PROVIDER_ONLY_SOURCE))
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification text")
        conn.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason text")
        conn.execute("UPDATE job_postings SET stage_a_classification=?, stage_a_reason=? WHERE id=?",
                     ("possible", "confirm_study_evidence", job_id))
    host, owner = "demo.example.ts.net", "owner@example.test"
    phone_app = create_mobile_app(MobileJobs(sqlite_path=str(db)), MobileAccess(host, owner),
                                  shared_triage_path=tmp_path / "desktop_job_triage.db")
    with TestClient(phone_app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as phone:
        possible = phone.get("/?view=possible")
        all_jobs = phone.get("/?view=all")
        assert (title in possible.text) == (flag == "1")
        assert (title in all_jobs.text) == (flag == "0")
        assert (warning in possible.text) == (flag == "1")
        assert "Jobs data: Goozali" in (possible.text if flag == "1" else all_jobs.text)
