"""Read-only projection of the existing job table for the private mobile view."""
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
import sqlite3
from threading import Lock
from time import monotonic

from src.matching.stage_a_decisions import enabled
from src.models import JOB_STATUSES
from src.storage.job_repository import _job_from_row as _sqlite_job
from src.storage.postgres_job_repository import _job_from_row as _postgres_job

_CONTENT_COLUMNS = "title, company, location, job_url, description, requirements, source, discovered_at, is_relevant"
_DECISION_COLUMNS = ", stage_a_classification, stage_a_reason"
_COLUMNS = f"id, {_CONTENT_COLUMNS}, status"


def _revision_sql(stage):
    # Same SELECT fields already authorized for the full job read; built-in
    # PostgreSQL functions only. ROW's text representation distinguishes null,
    # empty, quoting and separators. No candidate data enters this digest.
    content = _CONTENT_COLUMNS + (_DECISION_COLUMNS if stage else "")
    return f"pg_catalog.sha256(pg_catalog.convert_to(ROW({content})::text, 'UTF8')) AS job_revision"


def _revision(value):
    if not isinstance(value, bytes) or len(value) != 32:
        raise RuntimeError("Invalid job revision response")
    return value
_LIST_TTL_SECONDS = 30
_READ_IDLE_SECONDS = 30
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
        self._read_lock = Lock()
        self._read_connection = None
        self._read_last_used = 0.0
        self._list_lock = Lock()
        self._list_snapshot = None
        self._list_revisions = {}
        self._list_stage = None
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

    def _close_read_connection(self):
        connection, self._read_connection = self._read_connection, None
        self._read_last_used = 0.0
        if connection is not None:
            connection.close()

    def close(self):
        with self._read_lock:
            self._close_read_connection()

    @contextmanager
    def _read_postgres(self):
        """Reuse one bounded connection, never a database transaction or result."""
        import psycopg

        with self._read_lock:
            connection = self._read_connection
            if (connection is None or connection.closed
                    or monotonic() - self._read_last_used >= _READ_IDLE_SECONDS):
                self._close_read_connection()
                connection = psycopg.connect(self._dsn, connect_timeout=5)
                try:
                    connection.read_only = True
                except Exception:
                    connection.close()
                    raise
                self._read_connection = connection
            try:
                with connection.transaction():
                    connection.execute("SET LOCAL statement_timeout = '5s'")
                    yield connection
            except Exception:
                # No transparent retry or old status on an uncertain response.
                # The next request establishes a new authorized connection.
                self._close_read_connection()
                raise
            else:
                self._read_last_used = monotonic()

    def _select(self, suffix: str, params=(), *, stage=None, revisions=False):
        stage = enabled() if stage is None else stage
        columns = _COLUMNS + (_DECISION_COLUMNS if stage else "")
        if revisions and self._dsn is not None:
            columns += ", " + _revision_sql(stage)
        select = f"SELECT {columns} FROM job_postings"
        if self._path is not None:
            with closing(self._connect_sqlite()) as connection:
                connection.row_factory = sqlite3.Row
                mapper = _sqlite_job
                rows = connection.execute(select + suffix.replace("%s", "?"), params).fetchall()
        else:
            from psycopg.rows import dict_row

            with self._read_postgres() as connection, connection.cursor(row_factory=dict_row) as cursor:
                rows = cursor.execute(select + suffix, params).fetchall()
                mapper = _postgres_job
        mapped = [mapper(row) for row in rows]
        if revisions:
            return mapped, ({row["id"]: _revision(row["job_revision"]) for row in rows}
                            if self._dsn is not None else {})
        return mapped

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
            self._invalidate_locked()
        return row is not None

    def _invalidate_locked(self):
        self._list_snapshot = None
        self._list_revisions = {}
        self._list_stage = None
        self._list_expires_at = 0.0

    def _refresh_locked(self, stage):
        # Never serve an expired or disproved snapshot on a failed refresh.
        self._invalidate_locked()
        rows, revisions = self._select(" ORDER BY id DESC", stage=stage, revisions=True)
        rows = tuple(rows)
        if _cacheable(rows):
            self._list_snapshot = rows
            self._list_revisions = revisions
            self._list_stage = stage
            self._list_expires_at = monotonic() + _LIST_TTL_SECONDS
        return rows, revisions

    def _rows_locked(self, stage):
        if (self._list_snapshot is None or self._list_stage != stage
                or monotonic() >= self._list_expires_at):
            rows, revisions = self._refresh_locked(stage)
            return rows, revisions, True
        return self._list_snapshot, self._list_revisions, False

    def list_all(self):
        # The legacy read-only view retains its existing bounded snapshot.
        with self._list_lock:
            rows, _, _ = self._rows_locked(enabled())
        return [replace(row) for row in rows]

    def list_current(self):
        stage = enabled()
        if self._path is not None:
            # A local SQLite full read is cheap and already current.
            return self._select(" ORDER BY id DESC", stage=stage)
        with self._list_lock:
            rows, revisions, fresh = self._rows_locked(stage)
            if fresh:
                return [replace(row) for row in rows]
            # One light, current query per navigation validates all job content
            # and returns current status. If a scan inserts/changes/deletes a
            # record, refresh all rows before exposing any stale score or stage.
            sql = f"SELECT id, status, {_revision_sql(stage)} FROM job_postings"
            with self._read_postgres() as connection:
                states = {}
                observed = {}
                for job_id, status, revision in connection.execute(sql).fetchall():
                    if job_id in states or status not in JOB_STATUSES:
                        raise RuntimeError("Invalid job status response")
                    states[job_id] = status
                    observed[job_id] = _revision(revision)
            if observed != revisions:
                rows, _ = self._refresh_locked(stage)
                return [replace(row) for row in rows]
            return [replace(row, status=states[row.id]) for row in rows]

    def get_current(self, job_id: int):
        jobs = self._select(" WHERE id = %s LIMIT 1", (job_id,))
        return jobs[0] if jobs else None

    def get_by_id(self, job_id: int):
        # Reuse the same short-lived, unfiltered snapshot as the list. A miss
        # is never authoritative, and status writes already invalidate it.
        with self._list_lock:
            rows = self._list_snapshot
            if rows is not None and self._list_stage == enabled() and monotonic() < self._list_expires_at:
                for row in rows:
                    if row.id == job_id:
                        return replace(row)
        jobs = self._select(" WHERE id = %s LIMIT 1", (job_id,))
        return jobs[0] if jobs else None
