"""The installed iPhone receiver must honor the same legacy view choices as desktop."""
import importlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.models import JobPosting
from src.resume.resume_parser import parse_resume_text
from src.storage.job_repository import JobRepository
from src.web import mobile_server
from src.web.mobile_manual_views import ManualViews

HOST = "synthetic.example.ts.net"
OWNER = "owner@example.test"
JOB_ID = 22483
TITLE = "Synthetic Data Engineer Intern"
ROOT = Path(__file__).resolve().parents[1]


def layouts(tmp_path):
    desktop = tmp_path / "desktop"
    runtime = desktop / ".local-runtime"
    sidecar = runtime / "private-mobile-stage-v1" / "manual-job-views.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text('{"22483":"all"}', encoding="ascii")
    legacy = sidecar.parent / "code" / "src" / "web" / "mobile_server.py"
    release = runtime / "releases" / ("a" * 40) / "src" / "web" / "mobile_server.py"
    for path in (legacy, release):
        path.parent.mkdir(parents=True)
        path.touch()
    return desktop, sidecar, legacy, release


def test_paths_only_resolve_existing_legacy_or_matching_versioned_release(tmp_path):
    desktop, sidecar, legacy, release = layouts(tmp_path)
    find = mobile_server._legacy_views_path
    assert find(legacy, None) == sidecar
    assert find(release, desktop, shared_postgres=True) == sidecar
    assert find(release, desktop) is None
    assert find(release, None, shared_postgres=True) is None
    assert find(release, Path("."), shared_postgres=True) is None
    different = tmp_path / "different-desktop"
    different.mkdir()
    assert find(release, different, shared_postgres=True) is None
    arbitrary = release.parents[3] / "unversioned" / "src" / "web" / "mobile_server.py"
    arbitrary.parent.mkdir(parents=True)
    arbitrary.touch()
    assert find(arbitrary, desktop, shared_postgres=True) is None
    sidecar.unlink()
    assert find(legacy, None) is None
    assert find(release, desktop, shared_postgres=True) is None


def test_sidecar_symlink_to_other_file_is_rejected(tmp_path):
    desktop, sidecar, legacy, release = layouts(tmp_path)
    outside = tmp_path / "other.json"
    outside.write_text('{"22483":"matches"}', encoding="ascii")
    sidecar.unlink()
    try:
        sidecar.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("File symlinks unavailable on this runner")
    find = mobile_server._legacy_views_path
    assert find(legacy, None) is None
    assert find(release, desktop, shared_postgres=True) is None


def test_invalid_sidecar_not_available_and_never_replaced(tmp_path):
    desktop, sidecar, _, release = layouts(tmp_path)
    payload = b'{"22483":"all","22483":"matches"}'
    sidecar.write_bytes(payload)
    views = ManualViews(mobile_server._legacy_views_path(release, desktop, shared_postgres=True))
    assert not views.available
    assert views.snapshot() == {}
    with pytest.raises(OSError):
        views.set(JOB_ID, "possible")
    assert sidecar.read_bytes() == payload


@pytest.mark.parametrize("installed_layout", ["legacy", "release"])
def test_legacy_choice_keeps_same_job_in_all_discoveries_on_both_dashboards(
        tmp_path, monkeypatch, installed_layout):
    desktop, sidecar, legacy, release = layouts(tmp_path)
    for name in ("DATABASE_URL", "AJOB_LOCAL_JOB_HTTPS", "AJOB_STAGE_A_DECISIONS",
                 "AJOB_REAL_APPLY", "AJOB_MANUAL_APPLY", "AJOB_SOURCE_HEALTH_PATH",
                 mobile_server.POSTGRES_OPT_IN):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "AJOB_MOBILE_HOST": HOST,
        "AJOB_MOBILE_USER": OWNER,
        "AJOB_MOBILE_DESKTOP_ROOT": str(desktop),
        "AJOB_MOBILE_DATABASE_URL": "synthetic-no-network",
    }.items():
        monkeypatch.setenv(name, value)
    data = desktop / "data"
    data.mkdir()
    db = data / "jobs.db"
    repo = JobRepository(db)
    repo.initialize()
    posting = JobPosting(TITLE, "Example", "Tel Aviv, Israel", "https://example.test/job/22483",
                         description="Part time. Build data pipelines.",
                         requirements="Currently pursuing a bachelor degree in software engineering.",
                         is_relevant=True)
    original_id = repo.save(posting)
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute("UPDATE job_postings SET id=? WHERE id=?", (JOB_ID, original_id))
    shared = data / "desktop_job_triage.db"
    with closing(sqlite3.connect(shared)) as connection, connection:
        connection.execute("CREATE TABLE desktop_triage(job_id INTEGER PRIMARY KEY, stage TEXT, phone_stage TEXT)")
        # A desktop choice whose baseline predates the legacy 'all' decision
        # must not become active by dropping that legacy decision on mobile.
        connection.execute("INSERT INTO desktop_triage VALUES(?, 'relevant', NULL)", (JOB_ID,))

    desktop_module = importlib.import_module("src.web.app")
    monkeypatch.setattr(desktop_module, "__file__", str(release.with_name("app.py")))
    resume = tmp_path / "profile.txt"
    raw_profile = "Candidate\nEDUCATION\nB.Sc. Software Engineering (in progress)\n"
    resume.write_text(raw_profile, encoding="utf-8")
    monkeypatch.setattr(desktop_module, "get_active_resume", lambda _: resume)
    desktop_app = desktop_module.create_app(
        db, resume_directory=tmp_path, outreach_database_path=data / "outreach.db",
        application_database_path=data / "applications.db",
        personal_notes_database_path=data / "personal_notes.db",
        strict_student_default=True, company_config_path=ROOT / "config" / "companies.yaml",
        notification_recipient_updater=None,
    )

    class FakeJobs:
        def __init__(self, **kwargs):
            pass

        def verify(self):
            pass

        def close(self):
            captured["closed"] = True

        def list_all(self):
            return repo.list_all()

        def get_by_id(self, job_id):
            return repo.get_by_id(job_id)

        def postgres_status_writer(self):
            return lambda *_: pytest.fail("A read must not write status")

    captured = {}
    monkeypatch.setattr(mobile_server, "__file__", str(legacy if installed_layout == "legacy" else release))
    monkeypatch.setattr(mobile_server, "MobileJobs", FakeJobs)
    monkeypatch.setattr(mobile_server, "configured_profile", lambda: parse_resume_text(raw_profile))
    monkeypatch.setattr(mobile_server.uvicorn, "run", lambda app, **_: captured.update(app=app))
    assert mobile_server.main() == 0
    assert captured["closed"] is True

    with TestClient(desktop_app, base_url="http://127.0.0.1") as computer, TestClient(
            captured["app"], base_url="https://" + HOST, client=("127.0.0.1", 53000),
            headers={"tailscale-user-login": OWNER, "x-forwarded-proto": "https"}) as phone:
        for client, route, should_show in [
                (computer, "/?relevance=relevant", False), (computer, "/?relevance=all", True),
                (phone, "/?view=matches", False), (phone, "/?view=all", True)]:
            result = client.get(route)
            assert result.status_code == 200
            assert (TITLE in result.text) == should_show

    assert repo.get_by_id(JOB_ID).status == "new"
    assert sidecar.read_text(encoding="ascii") == '{"22483":"all"}'
    with closing(sqlite3.connect(shared)) as connection:
        assert connection.execute("SELECT * FROM desktop_triage").fetchall() == [(JOB_ID, "relevant", None)]
