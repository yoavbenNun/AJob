"""Explicit CLI ingestion tests, synthetic envelope and isolated temporary files."""
import io
import json
import sqlite3
from datetime import datetime, timezone
from contextlib import closing

from src.notifications.alert_import_cli import main

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)


def envelope(**changes):
    body = ("Hi Example,\nExample Lab is hiring for a Student engineer role. "
            'This is based on your alert for "Synthetic search".\n'
            "Student engineer\nExample Lab\nHaifa, Israel\nView job: "
            + "https://www.linkedin.com/" + "comm/jobs/view/" + "1234567890"
            + "/?example=test\n" + "-" * 30 + "\nSee all jobs on LinkedIn: ignored")
    data = {"version": 1, "provider": "linkedin.com", "format": "daily_text",
            "received_at": NOW.isoformat(), "authentication": {
                "dkim_domain": "linkedin.com", "dkim": "pass", "spf": "pass", "dmarc": "pass"},
            "text": body}
    data.update(changes)
    return data


def invoke(args=(), data=None, *, payload=None):
    out = io.StringIO()
    source = io.BytesIO(payload if payload is not None else json.dumps(
        envelope() if data is None else data).encode("utf-8"))
    result = main(list(args), stdin=source, stdout=out, now=NOW)
    return result, json.loads(out.getvalue())


def test_default_dry_run_does_not_touch_store(tmp_path):
    path = tmp_path / "inbox.alerts.sqlite3"
    result, summary = invoke(["--store", str(path)])
    assert result == 0 and summary == {"status": "ok", "accepted": 1,
                                        "blocked": 0, "store_touched": False}
    assert not path.exists()


def test_explicit_write_replay_and_file_input(tmp_path):
    path = tmp_path / "inbox.alerts.sqlite3"
    file = tmp_path / "synthetic.json"
    file.write_text(json.dumps(envelope()), encoding="utf-8")
    for args in (["--write", "--store", str(path)],
                 ["--write", "--store", str(path), "--input", str(file)]):
        result, summary = invoke(args)
        assert result == 0 and summary["store_touched"]
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT count(*) FROM alert_leads").fetchone()[0] == 1
        url, = connection.execute("SELECT url FROM alert_leads").fetchone()
        assert "?" not in url
        assert b"Synthetic search" not in path.read_bytes()


def test_aborts_unknown_field_wrong_auth_and_duplicate_fields(tmp_path):
    path = tmp_path / "inbox.alerts.sqlite3"
    args = ["--write", "--store", str(path)]
    for data in (envelope(extra="synthetic"), envelope(authentication={}),
                 envelope(format="unknown"), envelope(received_at="2026-12-22"),
                 envelope(version=True)):
        result, summary = invoke(args, data)
        assert result == 1 and summary["store_touched"] is False
    result, _ = invoke(args, payload=b'{"version":1,"version":1}')
    assert result == 1
    assert not path.exists()


def test_explicit_write_rejects_other_database_without_changes(tmp_path):
    path = tmp_path / "other.alerts.sqlite3"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE job_postings (id INTEGER)")
        connection.commit()
    prior = path.read_bytes()
    result, summary = invoke(["--write", "--store", str(path)])
    assert result == 1 and summary["store_touched"] is None
    assert path.read_bytes() == prior


def test_no_write_without_explicit_optin_path_or_supported_card(tmp_path):
    assert invoke(["--write"])[0] == 1
    path = tmp_path / "inbox.alerts.sqlite3"
    result, summary = invoke(["--write", "--store", str(path)], envelope(text="Unknown template"))
    assert result == 0 and summary["store_touched"] is False
    assert not path.exists()
