"""Opt-in local desktop HTTPS client; no private notes or generic SQL API.

The separate job-only identity and RPC schema must be provisioned and reviewed
before this client can operate. It intentionally cannot use the older cloud
dashboard identity, which has session and note permissions.
"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from src.matching.stage_a_decisions import LABELS
from src.storage.data_api_repository import DataApiJobRepository, _job
from src.web.data_api_transport import DataApiClient


class LocalJobApiClient(DataApiClient):
    _api_schema = "ajob_local_api"
    _api_role = "ajob_local_api"
    _rpc_names = frozenset({"ajob_jobs", "ajob_job", "ajob_status", "ajob_preflight"})
    _preflight_version = 2


def _job_with_decision(row):
    job = _job(row)
    if job is None:
        return None
    try:
        pair = row["stage_a_classification"], row["stage_a_reason"]
        if pair != (None, None) and pair not in LABELS:
            raise ValueError
        job.stage_a_classification, job.stage_a_reason = pair
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("Invalid local job API decision response") from None
    return job


class LocalHttpsJobRepository(DataApiJobRepository):
    _map_job = staticmethod(_job_with_decision)
    _prefetch_ahead = 2

    def __init__(self, client, *, prefetch_pages=False):
        super().__init__(client)
        # An opt-in, desktop-only experiment. The only data kept between
        # requests are previously validated integer cursor scheduling hints.
        self._prefetch_pages = prefetch_pages
        self._page_hints = ()
        self._hint_lock = threading.Lock()
        self._prefetch_gate = threading.Lock()

    @staticmethod
    def _valid_hints(hints):
        return (isinstance(hints, tuple) and 3 <= len(hints) <= 100
                and all(type(value) is int and 0 <= value < 2**63 for value in hints)
                and hints[0] == 0 and all(a < b for a, b in zip(hints, hints[1:])))

    def _list_prefetched_pages(self, hints):
        """Fresh bounded reads, validated from the authoritative cursor zero.

        Prior cursors are only speculative scheduling hints: each used page
        must match the exact previous fresh page's last ID. On any mismatch
        stop speculation and finish serially. At most two unused speculative
        reads can exist; cancel queued work, join any running reads before
        returning, and never reuse their content across dashboard requests.
        """
        jobs, after, cursors = [], 0, []
        speculative = True
        next_hint = 1
        pending = {}
        with ThreadPoolExecutor(max_workers=self._prefetch_ahead) as workers:
            def schedule():
                nonlocal next_hint
                while len(pending) < self._prefetch_ahead and next_hint < len(hints):
                    cursor = hints[next_hint]
                    pending[cursor] = workers.submit(self._read_page, cursor)
                    next_hint += 1

            def discard():
                for future in pending.values():
                    future.cancel()
                pending.clear()

            try:
                schedule()
                for index in range(self._page_limit):
                    if speculative and index:
                        # Each preceding page approved exactly this cursor;
                        # use no predicted rows without this explicit proof.
                        if index >= len(hints) or hints[index] != after or after not in pending:
                            raise RuntimeError("Invalid desktop prefetch cursor chain")
                        page = pending.pop(after).result()
                    else:
                        # The first page, and every page after a mismatch,
                        # follows the ordinary authenticated read path.
                        page = self._read_page(after)
                    cursors.append(after)
                    jobs.extend(page)
                    if len(page) < self._page_size:
                        return jobs, tuple(cursors)
                    after = page[-1].id
                    if speculative:
                        if index + 1 < len(hints) and hints[index + 1] == after:
                            schedule()
                        else:
                            speculative = False
                            discard()
                raise RuntimeError('Dashboard API read limit exceeded')
            finally:
                discard()

    @classmethod
    def from_env(cls):
        # Fail closed rather than silently falling back to another database.
        if any(os.getenv(key) for key in (
            "DATABASE_URL", "AJOB_DASHBOARD_DATABASE_URL", "PGPASSWORD",
            "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SECRET_KEY", "SUPABASE_JWT_SECRET",
        )):
            raise ValueError("Local HTTPS mode requires a job-only credential configuration")
        return cls(LocalJobApiClient.from_env(),
                   prefetch_pages=os.getenv("AJOB_LOCAL_HTTPS_PREFETCH") == "1")

    def representative_job_id(self):
        """Probe the authenticated job API without downloading the entire inbox."""
        rows = self.client.rpc("ajob_jobs", {"p_after_id": 0, "p_limit": 1})
        if not isinstance(rows, list) or len(rows) > 1:
            raise RuntimeError("Invalid dashboard API probe")
        if not rows:
            return None
        job = self._map_job(rows[0])
        if job is None:
            raise RuntimeError("Invalid dashboard API probe")
        return job.id

    def list_all(self):
        if not self._prefetch_pages:
            return sorted(super().list_all(), key=lambda j: (j.discovered_at, j.id), reverse=True)
        with self._hint_lock:
            hints = self._page_hints
        # Bound speculative traffic globally per desktop repository. Concurrent
        # requests use normal fresh serial reads rather than queueing more
        # speculative workers or waiting for another request's cached data.
        prefetched = self._valid_hints(hints) and self._prefetch_gate.acquire(blocking=False)
        try:
            if prefetched:
                jobs, current = self._list_prefetched_pages(hints)
            else:
                jobs, current = self._list_all_pages()
        except Exception:
            with self._hint_lock:
                self._page_hints = ()
            raise
        finally:
            if prefetched:
                self._prefetch_gate.release()
        with self._hint_lock:
            self._page_hints = current
        return sorted(jobs, key=lambda j: (j.discovered_at, j.id), reverse=True)
