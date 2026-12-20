"""Read-only projection of the existing job table for the private mobile view."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
from threading import Lock
from time import monotonic

from src.matching.stage_a_decisions import enabled
from src.models import JOB_STATUSES
from src.storage.job_repository import _job_from_row as _sqlite_job
from src.storage.postgres_job_repository import _job_from_row as _postgres_job

_COLUMNS = "id, title, company, location, job_url, description, requirements, source, discovered_at, is_relevant, status"
_SELECT = f"SELECT {_COLUMNS} FROM job_postings"
_LIST_TTL_SECONDS = 30
# Bound process-local retention; fall back to an uncached complete list when
# the snapshot is too large. Never silently truncate discoveries.
_LIST_MAX_ROWS = 10_000
_LIST_MAX_TEXT_CHARS = 16_000_000


def _cacheable(rows):
    if len(rows) > _LIST_MAX_ROWS:
        return False
    text_chars = 0
    for row in rows:
        text_chars += sum(map(len, (row.title, row.company, row.location,
                                   row.job_url, row.description, row.requirements, row.source)))
        if text_chars > _LIST_MAX_TEXT_CHARS:
            return False
    return True


class MobileJobs:
    """No initializer or accidental fallback to a different store."""

    def __init__(self, *, sqlite_path: str = "", database_url: str = ""):
        if bool(sqlite_path) == bool(database_url):
            raise ValueError("Configure exactly one mobile job-store source.")
        self._path = None
        self._dsn = None
        self._list_lock = Lock()
        self._list_snapshot = None
        self._list_expires_at = 0.0
        if sqlite_path:
            path = Path(sqlite_path)
            if not path.is_absolute() or not path.is_file():
                raise ValueError("The mobile SQLite job store must be an existing absolute file.")
            self._path = path.resolve()
        else:
            from psycopg.conninfo import conninfo_to_dict
            from psycopg import ProgrammingError

            try:
                info = conninfo_to_dict(database_url)
            except ProgrammingError:
                raise ValueError("The mobile PostgreSQL connection configuration is invalid.") from None
            if not info.get("host") or not info.get("dbname") or info.get("sslmode") != "verify-full":
                raise ValueError("The mobile PostgreSQL connection requires a database, host and sslmode=verify-full.")
            self._dsn = database_url

    def _connect_sqlite(self):
        return sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True, timeout=5)

    def _select(self, suffix: str, params=()):
        select = _SELECT if not enabled() else f"SELECT {_COLUMNS}, stage_a_classification, stage_a_reason FROM job_postings"
        if self._path is not None:
            with closing(self._connect_sqlite()) as connection:
                connection.row_factory = sqlite3.Row
                mapper = _sqlite_job
                rows = connection.execute(select + suffix.replace("%s", "?"), params).fetchall()
        else:
            import psycopg
            from psycopg.rows import dict_row

            with psycopg.connect(self._dsn, row_factory=dict_row, connect_timeout=5) as connection:
                connection.read_only = True
                # Limit DB stalls; settings are transaction-local and do not write data.
                connection.execute("SET LOCAL statement_timeout = '5s'")
                rows = connection.execute(select + suffix, params).fetchall()
                mapper = _postgres_job
        return [mapper(row) for row in rows]

    def verify(self):
        self._select(" LIMIT 0")

    def postgres_coverage_reader(self):
        """Use only the existing verified private SQL connection configuration."""
        from src.storage.postgres_source_coverage import postgres_reader

        return postgres_reader(self._dsn) if self._dsn else None

    def postgres_status_writer(self):
        """Narrow optional writer using the same status-only PostgreSQL role."""
        return self._update_status if self._dsn is not None else None

    def _update_status(self, job_id, status, expected):
        if self._dsn is None or status not in JOB_STATUSES or expected not in JOB_STATUSES:
            raise ValueError("Invalid status change")
        import psycopg

        with psycopg.connect(self._dsn, connect_timeout=5) as connection:
            connection.read_only = False
            connection.execute("SET LOCAL statement_timeout = '5s'")
            row = connection.execute(
                "UPDATE public.job_postings SET status = %s WHERE id = %s AND status = %s RETURNING id",
                (status, job_id, expected),
            ).fetchone()
        # Invalidate only after successful commit; never return a saved response on DB error.
        with self._list_lock:
            self._list_snapshot = None
            self._list_expires_at = 0.0
        return row is not None

    def list_all(self):
        # Each process/repository has one unfiltered snapshot, never keyed on
        # request data. Concurrent cold requests share a successful refresh.
        with self._list_lock:
            rows = self._list_snapshot
            if rows is None or monotonic() >= self._list_expires_at:
                self._list_snapshot = None  # Never serve an expired snapshot on error.
                self._list_expires_at = 0.0
                rows = tuple(self._select(" ORDER BY id DESC"))
                if _cacheable(rows):
                    self._list_snapshot = rows
                    self._list_expires_at = monotonic() + _LIST_TTL_SECONDS
        # JobPosting is mutable; callers own their returned records.
        return [replace(row) for row in rows]

    def list_current(self):
        # Refresh only the lightweight status projection while preserving cached job descriptions.
        rows = self.list_all()
        sql = "SELECT id, status FROM job_postings"
        if self._path is not None:
            with closing(self._connect_sqlite()) as connection:
                states = dict(connection.execute(sql).fetchall())
        else:
            import psycopg
            with psycopg.connect(self._dsn, connect_timeout=5) as connection:
                connection.read_only = True
                connection.execute("SET LOCAL statement_timeout = '5s'")
                states = dict(connection.execute(sql).fetchall())
        for job in rows:
            if job.id in states:
                job.status = states[job.id]
        return [job for job in rows if job.id in states]

    def get_current(self, job_id: int):
        jobs = self._select(" WHERE id = %s LIMIT 1", (job_id,))
        return jobs[0] if jobs else None

    def get_by_id(self, job_id: int):
        # Reuse the same short-lived, unfiltered snapshot as the list. A miss
        # is never authoritative, and status writes already invalidate it.
        with self._list_lock:
            rows = self._list_snapshot
            if rows is not None and monotonic() < self._list_expires_at:
                for row in rows:
                    if row.id == job_id:
                        return replace(row)
        jobs = self._select(" WHERE id = %s LIMIT 1", (job_id,))
        return jobs[0] if jobs else None
