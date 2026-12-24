"""Hermetic desktop HTTPS performance and freshness regressions."""
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.resume.resume_parser import parse_resume_text
from src.web.app import create_app
from src.web.local_https_jobs import LocalHttpsJobRepository
from test_data_api_repository import row
from test_local_https_jobs import make_repository


def setup_dashboard(tmp_path, monkeypatch, *, count=401):
    repo, _, job = make_repository()
    rows = [dict(job, id=i, job_url=f"https://example.test/jobs/{i}")
            for i in range(1, count + 1)]
    calls = []

    def rpc(name, args=None):
        args = args or {}
        calls.append((name, dict(args)))
        if name == "ajob_preflight":
            return {"ready": True, "version": 2}
        if name == "ajob_jobs":
            return [dict(j) for j in rows if j["id"] > args["p_after_id"]][:args["p_limit"]]
        if name == "ajob_job":
            return next((dict(j) for j in rows if j["id"] == args["p_job_id"]), None)
        pytest.fail(f"Unexpected synthetic RPC {name}")

    monkeypatch.setattr(repo.client, "rpc", rpc)
    monkeypatch.setattr(LocalHttpsJobRepository, "from_env", lambda: repo)
    monkeypatch.setenv("AJOB_LOCAL_JOB_HTTPS", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    monkeypatch.setattr("src.web.app.create_job_repository",
                        lambda *_: pytest.fail("Unexpected SQL or SQLite fallback"))
    resume = tmp_path / "active.pdf"
    resume.write_text("synthetic version one", encoding="utf-8")
    parses = []

    def parse(path):
        parses.append(Path(path).read_text(encoding="utf-8"))
        return parse_resume_text("Synthetic Student\nEducation\nBachelor of Software Engineering\nSkills\nPython C")

    monkeypatch.setattr("src.web.app.get_active_resume", lambda _root: resume if resume.exists() else None)
    monkeypatch.setattr("src.web.app.parse_resume", parse)
    app = create_app(tmp_path / "unused.db", resume_directory=tmp_path,
                     outreach_database_path=tmp_path / "outreach.db",
                     application_database_path=tmp_path / "applications.db",
                     personal_notes_database_path=tmp_path / "notes.db")
    return TestClient(app, base_url="http://127.0.0.1"), calls, rows, resume, parses


def test_health_probes_one_job_without_full_pagination(tmp_path, monkeypatch):
    client, calls, _rows, _resume, parses = setup_dashboard(tmp_path, monkeypatch)
    calls.clear()
    result = client.get("/health")
    assert result.status_code == 200
    assert result.json()["storage"] == "https"
    assert result.json()["job_id"] == 1
    assert calls == [("ajob_jobs", {"p_after_id": 0, "p_limit": 1})]
    assert parses == []
    assert client.get("/jobs/1").status_code == 200


def test_repeated_views_reuse_only_pure_evidence_and_current_resume(tmp_path, monkeypatch):
    client, calls, rows, resume, parses = setup_dashboard(tmp_path, monkeypatch, count=2)
    import src.web.app as dashboard
    prior = dashboard.requires_prior_work_experience
    count = []

    def counted(job):
        count.append(job.id)
        return prior(job)

    monkeypatch.setattr(dashboard, "requires_prior_work_experience", counted)
    calls.clear()
    assert client.get("/?relevance=possible").status_code == 200
    assert client.get("/?relevance=possible").status_code == 200
    assert len(parses) == 1
    assert len(count) == 1  # identical immutable job evidence
    assert [body for name, body in calls if name == "ajob_jobs"] == [
        {"p_after_id": 0, "p_limit": 200}, {"p_after_id": 0, "p_limit": 200}]
    # External dashboard status changes must appear on the very next read.
    rows[0]["status"] = "applied"
    rows[0]["description"] += "\nDifferent current posting evidence."
    current = client.get("/?relevance=applied")
    assert current.status_code == 200 and "Software Student" in current.text
    assert len(count) == 2
    assert len(parses) == 1
    # Changing active resume revision must force reparse on the next request.
    resume.write_text("synthetic version two has changed", encoding="utf-8")
    assert client.get("/?relevance=possible").status_code == 200
    assert len(parses) == 2
    assert client.get("/jobs/1").status_code == 200
    assert len(parses) == 2
    resume.unlink()
    assert client.get("/?relevance=possible").status_code == 200
    assert len(parses) == 2


def test_health_rejects_invalid_and_unavailable_remote_probe(tmp_path, monkeypatch):
    repo, _requests, job = make_repository()
    monkeypatch.setattr(repo.client, "rpc", lambda *_: [job, job])
    with pytest.raises(RuntimeError, match="probe"):
        repo.representative_job_id()
    monkeypatch.setattr(repo.client, "rpc", lambda *_: [None])
    with pytest.raises(RuntimeError, match="probe"):
        repo.representative_job_id()
    monkeypatch.setattr(repo.client, "rpc", lambda *_: [])
    assert repo.representative_job_id() is None
