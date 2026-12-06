"""Check the separate entry points used for mail and the installed dashboard."""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from uvicorn.importer import import_from_string

from src.main import _cloud_recommendations
from src.models import JobPosting
from src.notifications.durable_scan import deliver_batch
from src.notifications.email_notifier import RecommendationUnavailable, SmtpSettings
from src.scrapers.budgeted_scan import DurableSummary
from src.storage.job_repository import JobRepository
from src.storage.scan_store import ScanStore


@pytest.mark.parametrize(("setting", "expected"), [(None, True), ("1", True), ("0", False)])
def test_published_uvicorn_dashboard_defaults_to_strict(tmp_path, monkeypatch, setting, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("RESUME_DIRECTORY", raising=False)
    monkeypatch.delenv("AJOB_STRICT_STUDENT_FEED", raising=False)
    if setting is not None:
        monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", setting)
    module = importlib.import_module("src.web.app")
    # Use Uvicorn's actual import path, while restoring any previously cached app.
    if "app" in vars(module):
        monkeypatch.delitem(vars(module), "app")
    app = import_from_string("src.web.app:app")
    try:
        repo = JobRepository(Path("data/jobs.db"))
        repo.save(JobPosting("Saved Student Role", "Example", "Haifa, Israel",
                             "https://example.test/job/1", "Develop software."))
        client = TestClient(app, base_url="http://127.0.0.1")
        assert client.get("/health").json()["strict_student_feed"] is expected
        body = client.get("/").text
        assert ("Verified part-time student matches" in body) is expected
        if expected:
            assert "No candidate profile is available to verify matches" in body
            assert "Student + possible · 30%+" not in body
            assert "Saved Student Role" not in body
        else:
            assert "Saved Student Role" in body
        assert "Saved Student Role" in client.get("/?relevance=all").text
    finally:
        vars(module).pop("app", None)


def test_scheduled_workflow_defaults_strict_with_explicit_rollback():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/scheduled-scan.yml"
    scan = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["scan"]
    assert scan["env"]["AJOB_STRICT_STUDENT_FEED"] == "${{ vars.AJOB_STRICT_STUDENT_FEED == '0' && '0' || '1' }}"
    tick = next(step["run"] for step in scan["steps"] if "src.main scheduled-tick" in step.get("run", ""))
    assert "-e AJOB_STRICT_STUDENT_FEED" in tick
    assert "-e CANDIDATE_PROFILE_JSON" in tick


def test_strict_mail_missing_profile_reports_mode_without_unranked_fallback(monkeypatch, capsys):
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    monkeypatch.delenv("CANDIDATE_PROFILE_JSON", raising=False)
    assert _cloud_recommendations(SimpleNamespace(new_jobs=[])) is RecommendationUnavailable.PROFILE
    assert json.loads(capsys.readouterr().out) == {
        "event": "recommendation_metrics", "status": "profile_unavailable", "strict_student_feed": True
    }


def test_strict_mail_unavailable_profile_reaches_one_durable_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    monkeypatch.delenv("CANDIDATE_PROFILE_JSON", raising=False)
    repository = JobRepository(tmp_path / "jobs.db")
    repository.initialize()
    store = ScanStore(repository)
    store.migrate()
    settings = SmtpSettings('localhost', 25, '', '', 'sender@example.test', 'receiver@example.test', False)
    summary = DurableSummary(status='partial', source_coverage={'completed': 43, 'expected': 52, 'deferred': 8})
    messages = []
    sender = lambda _, message: messages.append(message)
    try:
        store.save_discovery(JobPosting("Student Role", "Example", "Haifa, Israel",
                                        "https://example.test/job/1", "Develop software."), "slot")
        assert deliver_batch(store, "slot", summary, settings, _cloud_recommendations, sender) == "sent"
        assert deliver_batch(store, "slot", summary, settings, _cloud_recommendations, sender) == "sent"
        assert len(messages) == 1
        (message,) = messages
        assert str(message["Subject"]) == "AJob: student matching unavailable | 43/52 sources completed"
        body = message.get_content()
        assert "no candidate profile is configured" in body.replace("\n", " ")
        assert "No personal recommendations were sent" in body
        assert "Student Role" not in body and "0 new matching" not in body
        assert repository.list_all()[0].title == "Student Role"
    finally:
        store.close()
