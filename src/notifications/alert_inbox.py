"""Explicitly opened, separate durable alert inbox; no production wiring.

Only trusted normalized batches may enter this boundary. No raw message, profile,
credentials, employer descriptions, posting statuses or email payloads are stored.
"""
from datetime import datetime, timezone, timedelta
import json
import sqlite3
from typing import Iterable

from src.models import Company, ResumeProfile
from src.notifications.alert_intake import AlertBatch, AlertHint
from src.notifications.alert_projection import VerifiedEmployerDetail, _claim, _key, project_alert_leads


def _encoded(key: tuple[str, ...]) -> str:
    return json.dumps(key, ensure_ascii=False, separators=(",", ":"))


def _time(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Alert timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


class AlertInbox:
    """Caller owns an isolated SQLite connection; neither live DB nor defaults."""

    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def initialize(self) -> None:
        # Explicit caller operation, deliberately never invoked by a dashboard.
        with self._connection:
            self._connection.execute("""
                CREATE TABLE IF NOT EXISTS alert_leads (
                    identity TEXT PRIMARY KEY, company TEXT NOT NULL,
                    requisition TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
                    location TEXT NOT NULL, location_evidence TEXT NOT NULL,
                    received_at TEXT NOT NULL
                )
            """)
            self._connection.execute("""
                CREATE TABLE IF NOT EXISTS alert_blocks (
                    identity TEXT PRIMARY KEY
                )
            """)

    def _block(self, identity: str) -> None:
        self._connection.execute("INSERT OR IGNORE INTO alert_blocks VALUES (?)", (identity,))
        self._connection.execute("DELETE FROM alert_leads WHERE identity=?", (identity,))

    @staticmethod
    def _hint(row) -> AlertHint:
        company, requisition, title, url, location, evidence, received = row
        return AlertHint(company, requisition, title, url, evidence,
                         datetime.fromisoformat(received), claimed_location=location)

    def ingest(self, batch: AlertBatch) -> None:
        """Atomically deduplicate and retain fail-closed identity tombstones.

        Replays do not create records; an authenticated conflicting or foreign
        claim blocks the identity irrespective of arrival order. Unauthenticated
        or stale messages never produce a block through the parser.
        """
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            for key in batch.blocked_keys:
                self._block(_encoded(key))
            for hint in batch.hints:
                identity = _encoded(_key(hint))
                if self._connection.execute(
                    "SELECT 1 FROM alert_blocks WHERE identity=?", (identity,)
                ).fetchone():
                    continue
                row = self._connection.execute("""
                    SELECT company,requisition,title,url,location,location_evidence,received_at
                    FROM alert_leads WHERE identity=?
                """, (identity,)).fetchone()
                prior = self._hint(row) if row else None
                if prior is not None and _claim(prior) != _claim(hint):
                    self._block(identity)
                    continue
                if prior is not None and prior.received_at >= hint.received_at:
                    continue
                self._connection.execute("""
                    INSERT INTO alert_leads VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(identity) DO UPDATE SET received_at=excluded.received_at
                """, (identity, hint.company, hint.requisition, hint.title, hint.url,
                      hint.claimed_location, hint.location_evidence, _time(hint.received_at)))

    def dashboard_rows(
        self, verified_details: Iterable[VerifiedEmployerDetail], companies: Iterable[Company],
        *, profile: ResumeProfile | None, now: datetime,
        max_age: timedelta = timedelta(days=3),
    ) -> tuple[dict[str, str], ...]:
        """Shared read contract for distinct future desktop/mobile alerts views.

        Only recent nonblocked hints are returned. Preview decisions are
        recomputed from separately supplied evidence, never stored or promoted
        to the existing job inbox or digest. No raw profile/evidence is returned.
        """
        if max_age <= timedelta(0):
            raise ValueError("Positive alert age required")
        rows = self._connection.execute("""
            SELECT company,requisition,title,url,location,location_evidence,received_at
            FROM alert_leads WHERE received_at BETWEEN ? AND ?
            ORDER BY received_at DESC, identity
        """, (_time(now - max_age), _time(now))).fetchall()
        leads = project_alert_leads(
            (self._hint(row) for row in rows), verified_details, companies,
            profile=profile, now=now,
        )
        return tuple({
            "identity": _encoded(_key(lead.hint)),
            "company": lead.hint.company,
            "title": lead.hint.title,
            "url": lead.hint.url,
            "location_claim": lead.hint.claimed_location,
            "location_evidence": lead.hint.location_evidence,
            "coverage": "partial",
            "kind": "verified_relevant_preview" if lead.preview_classification == "relevant"
                    else "excluded_preview" if lead.preview_classification == "excluded"
                    else "needs_evidence",
            "preview_classification": lead.preview_classification,
            "preview_reason": lead.preview_reason,
            "reason_label": lead.reason_label,
        } for lead in leads)
