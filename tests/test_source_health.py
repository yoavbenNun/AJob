from datetime import datetime, timedelta, timezone
import json

from fastapi.testclient import TestClient

from scripts.build_source_health import build_snapshot, main
from src.notifications.email_notifier import compose_scan_summary, SmtpSettings
from src.scrapers.budgeted_scan import DurableSummary
from src.scheduling.source_health_snapshot import publish_window_snapshot
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.source_health import load_source_health


START = datetime(2026, 1, 1, 6, 17, tzinfo=timezone.utc)


def entry(company, status, **more):
    return {"event": "source_metrics", "company": company, "status": status, **more}


def logs(start, *data, completed=1, expected=3, deferred=0):
    slot = start.isoformat()
    data = (*data, {"event": "scan_result", "slot": slot},
            {"event": "window_report", "windows": [{
                "slot": slot, "source_coverage": {"completed": completed, "expected": expected, "deferred": deferred}
            }]})
    return [f"2026-01-01T06:18:00Z {json.dumps(event)}" for event in data]


def example_snapshot():
    return build_snapshot(
        [
            logs(START, entry("Earnix", "full", discovered_unique=11, filtering={"detail_passed": 4}, new_jobs_saved=2)),
            logs(START + timedelta(hours=3), entry("Earnix", "partial", discovered_unique=17,
                                                  filtering={"detail_passed": 0}, new_jobs_saved=0),
                 entry("Stratasys", "full", discovered_unique=0),
                 {"event": "source_deferred", "company": "PausedExample"}, completed=1, expected=3, deferred=1),
        ],
        ["Earnix", "Stratasys", "PausedExample"],
    )


def test_coalesces_retries_preserves_completed_and_never_guesses_missing_counts():
    report = build_snapshot([
        logs(START, entry("Acme", "full", discovered_unique=5, filtering={"detail_passed": 2},
                          new_jobs_saved=1, job_title="do not copy this field"),
             entry("Beta", "failed")),
        logs(START, entry("Beta", "full", discovered_unique=0, filtering={"detail_passed": 0},
                          new_jobs_saved=0),
             {"event": "source_deferred", "company": "Delta"}, completed=2, deferred=1),
    ], ["Acme", "Beta", "Delta", "Unobserved"])
    assert report["coverage"] == {"completed": 2, "expected": 3, "deferred": 1}
    assert report["sources"]["Acme"]["passed"] == 2
    assert report["sources"]["Acme"]["last_success"] == START.isoformat()
    assert report["sources"]["Beta"]["raw"] == 0
    assert report["sources"]["Delta"]["status"] == "deferred"
    assert report["sources"]["Delta"]["raw"] is None
    assert report["sources"]["Unobserved"].get("raw") is None
    assert "do not copy" not in json.dumps(report)


def test_warns_after_three_observed_windows_and_deferrals_break_failure_streak(caplog):
    history = [
        logs(START + timedelta(hours=i), entry("Acme", "failed"),
             entry("Beta", "full", discovered_unique=0))
        for i in range(3)
    ]
    report = build_snapshot(history, ["Acme", "Beta"])
    assert report["sources"]["Acme"]["failure_streak"] == 3
    assert report["sources"]["Beta"]["zero_streak"] == 3
    assert "Acme incomplete in 3" in caplog.text
    assert "Beta returned zero in 3" in caplog.text
    report = build_snapshot([*history, logs(START + timedelta(hours=3),
                             {"event": "source_deferred", "company": "Acme"})], ["Acme", "Beta"])
    assert report["sources"]["Acme"]["failure_streak"] == 0
    assert report["sources"]["Beta"]["zero_streak"] == 0


def test_cli_projects_trace_to_atomic_report(tmp_path):
    scan_log = tmp_path / "scanner.log"
    snapshot = tmp_path / "new-report.json"
    scan_log.write_text("\n".join(logs(START, entry("Earnix", "full", discovered_unique=2,
                                                  filtering={"detail_passed": 1}, new_jobs_saved=0),
                                     entry("Unlisted", "full", discovered_unique=999))), encoding="utf-8")
    assert main([str(scan_log), "--output", str(snapshot)]) == 0
    report = json.loads(snapshot.read_text(encoding="utf-8"))
    assert report["sources"]["Earnix"]["new"] == 0
    assert "Unlisted" not in report["sources"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["new-report.json", "scanner.log"]


def test_load_rejects_bad_snapshot_and_drops_non_aggregates(tmp_path):
    snapshot = tmp_path / "source-health.json"
    assert load_source_health(snapshot) is None
    snapshot.write_text("{" * 2000, encoding="utf-8")
    assert load_source_health(snapshot) is None
    aggregate = example_snapshot()
    assert aggregate["sources"]["Earnix"]["raw"] == 17
    assert aggregate["sources"]["Earnix"]["passed"] is None
    assert aggregate["sources"]["Earnix"]["new"] is None
    aggregate["coverage"]["completed"] = 4  # invalid numerator
    aggregate["sources"]["Earnix"]["raw"] = "not a count"
    aggregate["sources"]["Earnix"]["extra"] = "must not be retained"
    snapshot.write_text(json.dumps(aggregate), encoding="utf-8")
    result = load_source_health(snapshot, enabled_sources=["Earnix", "New Company"])
    assert result["coverage"] is None
    assert result["sources"][0]["raw"] is None
    assert result["sources"][0]["last_success"] == "2026-01-01 06:17 UTC"
    assert result["sources"][1]["status"] == "Not observed"
    assert "must not be retained" not in repr(result)


def test_desktop_renders_operational_table_with_disposable_store(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    snapshot = tmp_path / "source-health.json"
    snapshot.write_text(json.dumps(example_snapshot()), encoding="utf-8")
    app = create_app(
        tmp_path / "jobs-fixture.db", resume_directory=tmp_path,
        outreach_database_path=tmp_path / "outreach-fixture.db",
        application_database_path=tmp_path / "apps-fixture.db",
        personal_notes_database_path=tmp_path / "notes-fixture.db",
        notification_recipient_updater=None, source_health_path=snapshot,
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/")
    assert page.status_code == 200
    assert "Source health table" in page.text and "Passed detail filter" in page.text
    assert "1/3 sources complete" in page.text
    assert "2026-01-01 06:17 UTC" in page.text
    assert "An incomplete scan may miss jobs" in page.text


def test_mobile_renders_only_coverage_line_and_preserves_private_boundary(tmp_path):
    class EmptyJobs:
        @staticmethod
        def list_all():
            return []

    snapshot = tmp_path / "source-health.json"
    snapshot.write_text(json.dumps(example_snapshot()), encoding="utf-8")
    host, owner = "demo.example.ts.net", "owner@example.test"
    app = create_mobile_app(EmptyJobs(), MobileAccess(host, owner), source_health_path=snapshot)
    with TestClient(app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Last reported scan: 1/3 sources complete (partial)" in page.text
        assert "<strong>52</strong> Companies scanned" in page.text
        assert "Configured company list: 52. Not a completed-scan total." in page.text
        assert '<details class="intro-monitor-disclosure">' in page.text
        assert '<summary class="intro-monitor-count" title="Configured company count, not a completed-scan total">' in page.text
        assert "8 AM · 11 AM · 4 PM" in page.text
        assert "2026-01-01 09:17 UTC" in page.text

        assert "Source health table" not in page.text and "Earnix" not in page.text
        assert "Last reported scan" not in client.get("/", headers={"tailscale-user-login": "other@example.test"}).text


def test_email_formats_coverage_and_separate_counts_without_sending():
    settings = SmtpSettings("localhost", 25, "user", "fixture", "sender@example.test", "reader@example.test")
    result = compose_scan_summary(settings, DurableSummary(
        status="partial", source_coverage={"completed": 41, "expected": 52, "deferred": 9}
    ), ())
    body = result.get_content()
    assert "41/52 sources completed" in body
    assert "Sources not completed at report time: 11" in body
    assert "Verified student matches: 0" in body
    assert "Possible matches requiring review: 0" in body
    assert "does not promise a retry" in body.replace("\n", " ")


def test_publisher_retains_retry_history_and_does_not_read_unrelated_store(tmp_path):
    path = tmp_path / "safe-source-report.json"
    slot = START.isoformat()
    base_counts = {"completed": 1, "expected": 2, "deferred": 1}
    publish_window_snapshot(path, slot, [entry("Acme", "full", discovered_unique=8,
                                              filtering={"detail_passed": 2}, new_jobs_saved=1)],
                            ["Beta"], base_counts, ["Acme", "Beta"])
    publish_window_snapshot(path, slot, [entry("Beta", "full", discovered_unique=0,
                                              filtering={"detail_passed": 0}, new_jobs_saved=0)],
                            [], {"completed": 2, "expected": 2, "deferred": 0}, ["Acme", "Beta"])
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["coverage"]["completed"] == 2
    assert data["sources"]["Acme"]["raw"] == 8
    assert data["sources"]["Beta"]["raw"] == 0
    assert len(data["windows"]) == 1


def test_postgres_view_uses_only_aggregate_reader_and_never_falls_back_to_file(tmp_path, monkeypatch):
    class Reader:
        available = True
        requests = []
        def read(self, sources):
            self.requests.append(tuple(sources))
            return example_snapshot() if self.available else None

    monkeypatch.delenv("DATABASE_URL", raising=False)
    reader = Reader()
    snapshot = tmp_path / "old-file.json"
    snapshot.write_text(json.dumps(example_snapshot()), encoding="utf-8")
    app = create_app(tmp_path / "jobs-fixture.db", resume_directory=tmp_path,
                     outreach_database_path=tmp_path / "contacts-fixture.db",
                     application_database_path=tmp_path / "apps-fixture.db",
                     personal_notes_database_path=tmp_path / "notes-fixture.db",
                     notification_recipient_updater=None, source_health_path=snapshot,
                     source_health_postgres=reader)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert "1/3 sources complete" in client.get("/").text
        assert "Earnix" in reader.requests[0]
        reader.available = False
        assert "Latest scan coverage unavailable" in client.get("/").text
    reader.available = True
    host, owner = "demo.example.ts.net", "owner@example.test"
    jobs = type("Jobs", (), {"list_all": lambda self: []})()
    app = create_mobile_app(jobs, MobileAccess(host, owner), source_health_postgres=reader)
    with TestClient(app, base_url="https://" + host, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as client:
        assert "1/3 sources complete" in client.get("/").text
        assert reader.requests[-1] == ()
