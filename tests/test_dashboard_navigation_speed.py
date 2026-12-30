"""Fresh dashboard data and narrow render work; fake transports only."""
from hashlib import sha256
from contextlib import contextmanager

import pytest
import psycopg

from src.web import app as dashboard
from src.web.mobile_repository import MobileJobs
from test_data_api_repository import row
from test_desktop_https_performance import setup_dashboard


def test_stage_a_desktop_matches_only_rendered_cards_and_keeps_fresh_buckets(tmp_path, monkeypatch):
    client, calls, rows, _resume, _parses = setup_dashboard(tmp_path, monkeypatch, count=10)
    for i, item in enumerate(rows):
        item.update(title=f"Software Student {i}", is_relevant=False,
                    stage_a_classification=None, stage_a_reason=None)
    rows[0].update(stage_a_classification="relevant", stage_a_reason="verified_student")
    rows[1].update(stage_a_classification="possible", stage_a_reason="confirm_hours")
    rows[2].update(status="reviewed")
    rows[3].update(status="applied")
    rows[4].update(status="ignored")
    rows[5].update(location="Warsaw, Poland")
    actual = dashboard.match_resume_to_job
    seen = []

    def counted(profile, job):
        seen.append(job.id)
        return actual(profile, job)

    monkeypatch.setattr(dashboard, "match_resume_to_job", counted)
    expected_stats = {"relevant": 1, "possible": 1, "reviewed": 1, "applied": 1, "new": 1}
    for view, expected in (("relevant", [1]), ("possible", [2]), ("reviewed", [3]),
                           ("applied", [4]), ("all", [10, 9, 8, 7])):
        seen.clear()
        calls.clear()
        response = client.get("/", params={"relevance": view})
        assert response.status_code == 200
        assert [job.id for job in response.context["jobs"]] == expected
        assert response.context["dashboard_stats"] == expected_stats
        assert set(response.context["job_matches"]) == set(expected)
        assert set(seen) == set(expected)
        assert len([name for name, _ in calls if name == "ajob_jobs"]) == 1
        for job_id in expected:
            detail = client.get(f"/jobs/{job_id}")
            assert detail.status_code == 200
            assert detail.context["match_result"] == response.context["job_matches"][job_id]
    # External state change visible on the very next request, not a cache TTL.
    rows[1]["status"] = "applied"
    rows[1]["requirements"] = "Changed current qualifications"
    page = client.get("/?relevance=applied")
    assert {j.id for j in page.context["jobs"]} == {2, 4}
    assert page.context["dashboard_stats"]["possible"] == 0
    assert page.context["dashboard_stats"]["applied"] == 2
    assert client.get("/?relevance=possible").context["jobs"] == []


class FakeReadConnection:
    def __init__(self, data, events, failure):
        self.closed = False
        self.read_only = False
        self.in_tx = False
        self.data, self.events, self.failure = data, events, failure

    @contextmanager
    def transaction(self):
        assert not self.in_tx and self.read_only and not self.closed
        self.in_tx = True
        self.events.append("begin")
        try:
            yield
        finally:
            self.in_tx = False
            self.events.append("end")

    @contextmanager
    def cursor(self, **_):
        yield self

    def execute(self, sql, params=()):
        assert self.in_tx and self.read_only
        if sql.startswith("SET LOCAL"):
            self.events.append("timeout")
            return self
        if self.failure[0]:
            self.failure[0] = False
            raise RuntimeError("synthetic read failure")
        def revision(job):
            # Fake only the driver response shape, not a substitute for the
            # real PostgreSQL hash used in the read-only integration probe.
            fields = tuple((k, v) for k, v in sorted(job.items()) if k not in ("id", "status"))
            return sha256(repr(fields).encode()).digest()
        if sql.startswith("SELECT id, status, "):
            self.events.append("statuses")
            self.result = [(j["id"], j["status"], revision(j)) for j in self.data]
        else:
            assert sql.startswith("SELECT ")
            self.events.append("jobs")
            self.result = [dict(j, job_revision=revision(j)) for j in self.data
                           if not params or j["id"] == params[0]]
        return self

    def fetchall(self):
        return self.result

    def close(self):
        assert not self.in_tx
        self.closed = True
        self.events.append("close")


def test_mobile_reuses_read_only_connection_but_not_transactions_or_status(monkeypatch):
    data = [row(1), row(2)]
    events, connections, failure = [], [], [False]
    clock = [10.]

    def connect(_dsn, *, connect_timeout):
        assert connect_timeout == 5
        connection = FakeReadConnection(data, events, failure)
        connections.append(connection)
        return connection

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr("src.web.mobile_repository.monotonic", lambda: clock[0])
    jobs = MobileJobs(database_url="postgresql://synthetic@localhost/db?sslmode=verify-full")
    try:
        first = jobs.list_current()
        assert len(first) == 2
        assert events == ["begin", "timeout", "jobs", "end"]
        assert len(connections) == 1 and not connections[0].in_tx
        first[0].status = "ignored"  # mutable caller cannot corrupt the cached snapshot
        data[0]["status"] = "reviewed"  # another dashboard on the server
        warm = jobs.list_current()
        assert {job.id: job.status for job in warm} == {1: "reviewed", 2: "new"}
        assert events[-4:] == ["begin", "timeout", "statuses", "end"]
        assert len(connections) == 1
        data.pop()
        assert [j.id for j in jobs.list_current()] == [1]
        assert events[-8:] == ["begin", "timeout", "statuses", "end", "begin", "timeout", "jobs", "end"]
        data.append(row(3))
        assert {j.id for j in jobs.list_current()} == {1, 3}
        data[0]["description"] = "Changed posting before TTL"
        assert next(j for j in jobs.list_current() if j.id == 1).description == "Changed posting before TTL"
        data.pop()
        assert [j.id for j in jobs.list_current()] == [1]
        failure[0] = True
        with pytest.raises(RuntimeError, match="synthetic read failure"):
            jobs.list_current()
        assert connections[0].closed and len(connections) == 1  # no retry
        assert [j.id for j in jobs.list_current()] == [1]
        assert len(connections) == 2
        clock[0] += 31
        data[0]["description"] = "Changed posting"
        assert jobs.list_current()[0].description == "Changed posting"
        assert connections[1].closed and len(connections) == 3
        assert not connections[2].in_tx
    finally:
        jobs.close()
    assert all(c.closed for c in connections)
