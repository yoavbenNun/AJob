"""Opt-in SQL transport for counts/status only, never a client-side API."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic

from psycopg import Error as PostgresError
from psycopg.rows import dict_row

from src.scheduling.israel_schedule import ISRAEL_TIMEZONE
from src.scheduling.source_health_snapshot import (
    count, coverage_counts, merge_attempt, sample_metrics, summarize_windows, timestamp,
)


POSTGRES_OPT_IN = "AJOB_SOURCE_HEALTH_POSTGRES"
TABLE = "ajob_scan_coverage.scan_window"
_FIELDS = ("ring_slot", "window_slot", "completed", "expected", "deferred",
           "source_ids", "source_states", "raw_counts", "passed_counts", "new_counts")
STATE_CODES = {"full": 1, "partial": 2, "failed": 3, "deferred": 4}
_STATE_LABELS = {value: key for key, value in STATE_CODES.items()}
_CACHE_SECONDS = 30
MAX_AGE = timedelta(hours=30)


# Assigned independently; never regenerate from names or current catalog order.
_SOURCE_IDS = {
    'Earnix': 'source-01',
    'Stratasys': 'source-02',
    'FIL Robotics / Fives': 'source-03',
    'Microsoft': 'source-04',
    'Google': 'source-05',
    'Amazon': 'source-06',
    'Apple': 'source-07',
    'NVIDIA': 'source-08',
    'Intel': 'source-09',
    'KLA': 'source-10',
    'F5': 'source-11',
    'Motorola Solutions': 'source-12',
    'Red Hat': 'source-13',
    'Clarivate': 'source-14',
    'Qualcomm': 'source-15',
    'Marvell': 'source-16',
    'monday.com': 'source-17',
    'Mobileye': 'source-18',
    'Check Point': 'source-19',
    'SAP': 'source-20',
    'AppsFlyer': 'source-21',
    'Similarweb': 'source-22',
    'Wix': 'source-23',
    'Cisco': 'source-24',
    'Palo Alto Networks / CyberArk (Idira)': 'source-25',
    'Taboola': 'source-26',
    'Fiverr': 'source-27',
    'Rapyd': 'source-28',
    'Pagaya': 'source-29',
    'Gong': 'source-30',
    'Applied Materials': 'source-31',
    'Wiz': 'source-32',
    'SentinelOne': 'source-33',
    'Datadog': 'source-34',
    'Elastic': 'source-35',
    'MongoDB': 'source-36',
    'Riskified': 'source-37',
    'Forter': 'source-38',
    'Melio': 'source-39',
    'Lightricks': 'source-40',
    'Rubrik': 'source-41',
    'Cato Networks': 'source-42',
    'Orca Security': 'source-43',
    'JFrog': 'source-44',
    'Datarails': 'source-45',
    'Torq': 'source-46',
    'Island': 'source-47',
    'Via': 'source-48',
    'Transmit Security': 'source-49',
    'Salt Security': 'source-50',
    'Yotpo': 'source-51',
    'Elbit Systems': 'source-52',
    'Optimove': 'source-53',
}


def source_id(name):
    return _SOURCE_IDS.get(name)


def _ring_slot(slot):
    local = slot.astimezone(ISRAEL_TIMEZONE)
    if (local.hour not in (8, 11, 16) or local.minute != 17
            or local.second != 0 or local.microsecond != 0):
        raise ValueError("Only standard scheduled coverage windows may be published.")
    return (local.date().toordinal() * 3 + (8, 11, 16).index(local.hour)) % 12


def _names(enabled_sources):
    return {identifier: name for name in enabled_sources if (identifier := source_id(name)) is not None}


def _samples(record, names):
    result = {}
    for key, state, raw, passed, new in zip(
        record["source_ids"], record["source_states"], record["raw_counts"],
        record["passed_counts"], record["new_counts"], strict=True,
    ):
        name, label = names.get(key), _STATE_LABELS.get(state)
        if name and label and name not in result:
            result[name] = {"status": label, "raw": count(raw), "passed": count(passed), "new": count(new)}
    return result


def publish_scan_coverage(connection, slot_key, metrics, deferred, coverage, enabled_sources):
    """Project existing in-memory observations; write only a bounded aggregate table."""
    slot = timestamp(slot_key)
    if slot is None:
        raise ValueError("Invalid scan coverage window.")
    ring = _ring_slot(slot)
    names = _names(enabled_sources)
    enabled = set(names.values())
    counts = coverage_counts(coverage) or {"completed": None, "expected": None, "deferred": None}
    observed = {name: sample_metrics({"status": "deferred"}) for name in deferred if name in enabled}
    for event in metrics:
        name = event.get("company")
        if isinstance(name, str) and name in enabled:
            sample = sample_metrics(event)
            if sample is not None:
                observed[name] = sample

    # Reuse the scanner's existing connection after scan finalization. A failure
    # rolls back only this side transaction and restores the effective role.
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("SET LOCAL statement_timeout = '1500ms'")
        cursor.execute("SET LOCAL lock_timeout = '500ms'")
        cursor.execute("SET LOCAL ROLE ajob_coverage_writer")
        cursor.execute(f"SELECT {', '.join(_FIELDS)} FROM {TABLE} WHERE ring_slot = %s FOR UPDATE", (ring,))
        existing = cursor.fetchone()
        if existing and existing["window_slot"] > slot:
            return
        merged = _samples(existing, names) if existing and existing["window_slot"] == slot else {}
        merge_attempt(merged, observed)
        ordered = sorted(merged)
        params = (
            ring, slot, counts["completed"], counts["expected"], counts["deferred"],
            [source_id(name) for name in ordered],
            [STATE_CODES[merged[name]["status"]] for name in ordered],
            *([merged[name].get(key) for name in ordered] for key in ("raw", "passed", "new")),
        )
        # No dynamic identifiers: both table and field list are constants.
        cursor.execute(
            f"INSERT INTO {TABLE} ({', '.join(_FIELDS)}) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (ring_slot) DO UPDATE SET "
            + ", ".join(f"{field} = excluded.{field}" for field in _FIELDS[1:])
            + " WHERE scan_window.window_slot <= excluded.window_slot",
            params,
        )


class PostgresCoverageReader:
    """Thirty-second process-local cache of at most twelve operational rows."""

    def __init__(self, connect, *, clock=lambda: datetime.now(timezone.utc)):
        self._connect = connect
        self._clock = clock
        self._lock = Lock()
        self._records = ()
        self._expires_at = 0.0

    def _get_rows(self):
        with self._lock:
            now = monotonic()
            if now < self._expires_at:
                return self._records
            self._expires_at = now + _CACHE_SECONDS
            try:
                with self._connect() as connection:
                    connection.read_only = True
                    with connection.cursor(row_factory=dict_row) as cursor:
                        cursor.execute("SET LOCAL statement_timeout = '1500ms'")
                        cursor.execute("SET LOCAL ROLE ajob_coverage_reader")
                        cursor.execute(f"SELECT {', '.join(_FIELDS)} FROM {TABLE} ORDER BY window_slot DESC LIMIT 12")
                        self._records = tuple(cursor.fetchall())
            except (PostgresError, OSError, ValueError):
                # Missing role/table, failed authentication, or connection loss
                # must not make the job dashboard unavailable or leak a DSN.
                self._records = ()
            return self._records

    def read(self, enabled_sources=()):
        now = self._clock()
        names = _names(enabled_sources)
        window_rows, coverage = {}, {}
        for record in self._get_rows():
            slot = record["window_slot"]
            if slot > now:
                continue
            window_rows[slot] = _samples(record, names)
            coverage[slot] = coverage_counts(record)
        if not window_rows or now - max(window_rows) > MAX_AGE:
            return None
        return summarize_windows(window_rows, coverage, names.values(), emit_warnings=False)


def postgres_reader(database_url):
    """Use only the existing server-side SQL DSN, no API key or client settings."""
    import psycopg

    return PostgresCoverageReader(lambda: psycopg.connect(database_url, connect_timeout=2))
