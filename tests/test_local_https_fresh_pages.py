"""Fresh desktop HTTPS page scheduling; synthetic only, never a real API."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

import httpx
import pytest

from src.web.data_api_transport import DataApiError
from src.web.local_https_jobs import LocalHttpsJobRepository, LocalJobApiClient
from test_data_api_repository import row
from test_data_api_transport import NOW, ORIGIN, SUBJECT, jwt


def posting(identifier, status="new"):
    value = row(identifier=identifier, status=status)
    value.update(job_url=f"https://example.test/synthetic/{identifier}",
                 stage_a_classification=None, stage_a_reason=None)
    return value


class FreshClient:
    def __init__(self, count=10):
        self.rows = [posting(i * 10) for i in range(1, count + 1)]
        self.calls = []
        self.active = self.max_active = 0
        self.lock = threading.Lock()
        self.barrier = None
        self.barrier_cursors = set()
        self.bad = {}
        self.blocked = None
        self.started = threading.Event()
        self.release = threading.Event()

    def preflight(self):
        return {"ready": True, "version": 2}

    def reset(self):
        assert self.active == 0
        self.calls.clear()
        self.max_active = 0

    def rpc(self, name, params):
        assert name == "ajob_jobs"
        after, limit = params["p_after_id"], params["p_limit"]
        with self.lock:
            self.calls.append(after)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.barrier is not None and after in self.barrier_cursors:
                self.barrier.wait(timeout=5)
            if after == self.blocked:
                self.started.set()
                assert self.release.wait(timeout=5), "test failed to release synthetic read"
            bad = self.bad.get(after)
            if isinstance(bad, Exception):
                raise bad
            with self.lock:
                page = [dict(r) for r in self.rows if r["id"] > after][:limit]
            return list(reversed(page)) if bad == "reverse" else page
        finally:
            with self.lock:
                self.active -= 1


def repository(client, enabled=True):
    repo = LocalHttpsJobRepository(client, prefetch_pages=enabled)
    # Small pages exercise the same production algorithm (default 200).
    repo._page_size = 3
    return repo


def identity(jobs):
    return [(j.id, j.status, j.stage_a_classification, j.stage_a_reason, j.title)
            for j in jobs]


def serial(client):
    baseline = repository(client, enabled=False)
    return baseline.list_all()


def test_warm_pages_are_fresh_authenticated_reads_not_stale_records():
    client = FreshClient()
    repo = repository(client)
    first = repo.list_all()
    assert client.calls == [0, 30, 60, 90]
    assert repo._page_hints == (0, 30, 60, 90)
    client.reset()
    client.rows[0]["status"] = "applied"
    client.rows[6].update(status="reviewed", stage_a_classification="possible",
                          stage_a_reason="confirm_hours", title="Changed synthetic title")
    # Prove three concurrent reads with a barrier instead of timing-sensitive
    # assumptions. Each still reads the latest synthetic row values.
    client.barrier = threading.Barrier(3)
    client.barrier_cursors = {0, 30, 60}
    actual = repo.list_all()
    assert Counter(client.calls) == Counter([0, 30, 60, 90])
    assert client.max_active == 3
    assert client.active == 0 and not repo._prefetch_gate.locked()
    client.barrier = None
    assert identity(actual) == identity(serial(client))
    assert identity(actual) != identity(first)
    assert repo._page_hints == (0, 30, 60, 90)


@pytest.mark.parametrize("change", ["delete_first", "delete_middle", "insert_low", "append", "shorter"])
def test_changed_cursor_chain_discards_unused_predictions(change):
    client = FreshClient()
    repo = repository(client)
    repo.list_all()
    if change == "delete_first":
        client.rows.pop(0)
    elif change == "delete_middle":
        client.rows.pop(4)
    elif change == "insert_low":
        client.rows.insert(0, posting(5))
    elif change == "append":
        client.rows.append(posting(110))
        client.rows.append(posting(120))
    else:
        client.rows[:] = client.rows[:2]
    client.reset()
    actual = repo.list_all()
    calls = list(client.calls)
    assert client.active == 0
    assert not repo._prefetch_gate.locked()
    client.reset()
    expected = serial(client)
    assert identity(actual) == identity(expected)
    assert len({job.id for job in actual}) == len(actual)
    assert len(calls) <= len(client.calls) + 2
    assert all(cursor in calls for cursor in client.calls)
    assert repo._page_hints == tuple(client.calls)


def test_ambiguous_hint_or_small_result_stays_serial():
    for hints in (
        (), (0,), (0, 30), (0, 30, 30), (0, True, 60), (0, -1, 60),
        (1, 30, 60), (0, "30", 60), (0, 30, 2**63),
    ):
        client = FreshClient()
        repo = repository(client)
        repo._page_hints = hints
        assert len(repo.list_all()) == 10
        assert client.calls == [0, 30, 60, 90]
    client = FreshClient(2)
    repo = repository(client)
    assert len(repo.list_all()) == 2
    client.reset()
    assert len(repo.list_all()) == 2 and client.calls == [0]
    # Feature-off uses serial even if old in-memory hints happen to exist.
    client = FreshClient()
    repo = repository(client, enabled=False)
    repo._page_hints = (0, 30, 60, 90)
    repo.list_all()
    assert client.calls == [0, 30, 60, 90]


@pytest.mark.parametrize("cursor,bad", [(0, DataApiError("denied")),
                                       (30, DataApiError("unavailable")),
                                       (30, "reverse")])
def test_authoritative_page_failure_is_never_retried_or_hidden(cursor, bad):
    client = FreshClient()
    repo = repository(client)
    repo.list_all()
    client.reset()
    client.bad[cursor] = bad
    with pytest.raises(RuntimeError):
        repo.list_all()
    assert client.calls.count(cursor) == 1
    assert client.active == 0 and not repo._prefetch_gate.locked()
    assert repo._page_hints == ()
    assert len(client.calls) <= 3


def test_discarded_read_failures_cannot_supply_rows_and_no_pending_after_response():
    client = FreshClient()
    repo = repository(client)
    repo.list_all()
    # First boundary changes from 30 to 40. The unused old cursor 30
    # simulates a slow network request; it must be joined before response.
    client.rows.pop(0)
    client.bad[30] = DataApiError("unneeded speculative read failed")
    client.blocked = 30
    client.reset()
    with ThreadPoolExecutor(max_workers=1) as runner:
        future = runner.submit(repo.list_all)
        try:
            assert client.started.wait(timeout=5)
            # Wait for the authoritative chain to finish its final request.
            deadline = time.monotonic() + 5
            while 100 not in client.calls and time.monotonic() < deadline:
                time.sleep(.005)
            assert 100 in client.calls
            assert not future.done(), "response may not leave pending network reads"
        finally:
            client.release.set()
        actual = future.result(timeout=5)
    assert client.active == 0 and not repo._prefetch_gate.locked()
    assert [job.id for job in actual] == list(range(100, 10, -10))
    assert len(client.calls) <= 6
    assert 30 in client.calls and 40 in client.calls


def test_validated_page_bound_is_never_softened_by_prefetch():
    client = FreshClient()
    repo = repository(client)
    repo._page_limit = 3
    repo._page_hints = (0, 30, 60)
    with pytest.raises(RuntimeError, match="read limit exceeded"):
        repo.list_all()
    assert Counter(client.calls) == Counter([0, 30, 60])
    assert client.active == 0 and repo._page_hints == ()


def test_only_one_concurrent_request_can_speculate():
    client = FreshClient()
    repo = repository(client)
    repo.list_all()
    client.reset()
    client.blocked = 30
    with ThreadPoolExecutor(max_workers=2) as runner:
        one = runner.submit(repo.list_all)
        try:
            assert client.started.wait(timeout=5)
            assert repo._prefetch_gate.locked()
            two = runner.submit(repo.list_all)
            deadline = time.monotonic() + 5
            while client.calls.count(30) < 2 and time.monotonic() < deadline:
                time.sleep(.005)
            assert client.calls.count(30) == 2
        finally:
            client.release.set()
        assert identity(one.result(timeout=5)) == identity(two.result(timeout=5))
    # Other request can do its normal serial read, but creates no extra
    # speculative workers: at most 3 from the one request plus 1 serial.
    assert client.max_active <= 4
    assert Counter(client.calls) == Counter({0: 2, 30: 2, 60: 2, 90: 2})
    assert client.active == 0 and not repo._prefetch_gate.locked()


def test_real_transport_refreshes_one_verified_token_before_concurrent_reads():
    clock = [NOW]
    seen = Counter()
    issued = {}
    verified = set()
    lock = threading.Lock()
    rows = [posting(i * 10) for i in range(1, 11)]

    def route(request):
        with lock:
            path = request.url.path
            seen[path] += 1
            if path == "/auth/v1/token":
                token = jwt(role="ajob_local_api", iat=clock[0], exp=clock[0] + 3600)
                issued[token] = clock[0]
                return httpx.Response(200, json={"access_token": token})
            token = request.headers["Authorization"].removeprefix("Bearer ")
            assert token in issued
            if path == "/auth/v1/user":
                verified.add(token)
                return httpx.Response(200, json={"id": SUBJECT})
            assert token in verified and issued[token] == clock[0]
            assert request.headers["Accept-Profile"] == "ajob_local_api"
            assert request.headers["Content-Profile"] == "ajob_local_api"
            if path.endswith("/ajob_preflight"):
                return httpx.Response(200, json={"ready": True, "version": 2})
            assert path.endswith("/ajob_jobs")
            args = json.loads(request.content)
            return httpx.Response(200, json=[r for r in rows if r["id"] > args["p_after_id"]][:args["p_limit"]])

    api = LocalJobApiClient(ORIGIN, "sb_publishable_synthetic", "machine@example.test",
                            "synthetic-password", SUBJECT,
                            client=httpx.Client(transport=httpx.MockTransport(route)),
                            clock=lambda: clock[0])
    repo = repository(api)
    repo.initialize()
    assert len(repo.list_all()) == 10
    clock[0] += 3590  # force expiry-margin refresh by the real token lock
    assert len(repo.list_all()) == 10
    assert seen["/auth/v1/token"] == 2 and seen["/auth/v1/user"] == 2
    assert seen["/rest/v1/rpc/ajob_jobs"] == 8
    assert len(verified) == 2


def test_real_desktop_dashboard_navigation_keeps_fresh_status_and_notes(tmp_path, monkeypatch):
    from pathlib import Path
    from starlette.testclient import TestClient
    from src.web import app as web_app_module
    from src.storage.personal_notes_repository import PersonalNotesRepository

    # The committed config file is public fixture data; the fake app path
    # ensures private mobile view sidecars cannot be discovered by this test.
    company_config = Path(web_app_module.__file__).resolve().parents[2] / "config" / "companies.yaml"
    monkeypatch.setattr(web_app_module, "__file__", str(tmp_path / "synthetic" / "src" / "web" / "app.py"))
    client = FreshClient()
    repo = repository(client)
    client.rows[6].update(title="Synthetic Missing Evidence", stage_a_classification="possible",
                          stage_a_reason="confirm_hours")
    monkeypatch.setenv("AJOB_LOCAL_JOB_HTTPS", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    monkeypatch.setattr(LocalHttpsJobRepository, "from_env", lambda: repo)
    monkeypatch.setattr(web_app_module, "create_job_repository",
                        lambda *_: pytest.fail("Unexpected real job DB"))
    notes_path = tmp_path / "notes.db"
    notes = PersonalNotesRepository(notes_path)
    notes.initialize()
    notes.save(70, "Synthetic saved note")
    app = web_app_module.create_app(
        tmp_path / "unused.db", outreach_database_path=tmp_path / "outreach.db",
        application_database_path=tmp_path / "applications.db",
        personal_notes_database_path=notes_path,
        company_config_path=company_config, source_health_path=tmp_path / "no-health.json",
        notification_recipient_updater=None, strict_student_default=True)
    with TestClient(app, base_url="http://127.0.0.1") as browser:
        page = browser.get("/?relevance=possible")
        assert page.status_code == 200
        assert "Synthetic Missing Evidence" in page.text and "Synthetic saved note" in page.text
        assert "Confirm part-time hours" in page.text
        client.reset()
        client.rows[6]["status"] = "reviewed"
        client.rows[7].update(title="Synthetic New Borderline", stage_a_classification="possible",
                              stage_a_reason="confirm_study_evidence")
        possible = browser.get("/?relevance=possible")
        assert possible.status_code == 200
        assert "Synthetic New Borderline" in possible.text
        assert "Synthetic Missing Evidence" not in possible.text
        assert Counter(client.calls) == Counter([0, 30, 60, 90])
        reviewed = browser.get("/?relevance=reviewed")
        assert reviewed.status_code == 200
        assert "Synthetic Missing Evidence" in reviewed.text and "Synthetic saved note" in reviewed.text
        assert "Synthetic New Borderline" not in reviewed.text
    assert client.active == 0
    assert notes.for_jobs([70]) == {70: "Synthetic saved note"}
