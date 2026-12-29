"""One bounded promotion pass; no scheduler or live verifier is configured."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
from typing import Callable, Mapping

from src.matching.stage_a_decisions import enabled as stage_a_enabled
from src.models import ResumeProfile
from src.notifications.alert_import_cli import _APP_ID
from src.notifications.alert_inbox import AlertInbox, _time
from src.notifications.alert_intake import AlertHint
from src.notifications.verified_alert_promotion import VerifiedEmployerPosting, promote_verified_alert
from src.storage.scan_store import ScanStore


def run_verified_alert_worker(
    path: Path, store: ScanStore, profile: ResumeProfile, *,
    verifier: Callable[[AlertHint], VerifiedEmployerPosting | None],
    employer_hosts: Mapping[str, frozenset[str]],
    now: datetime,
    limit: int = 100,
    employer_aliases: Mapping[str, str] | None = None,
) -> dict[str, int]:
    """An approved service supplies its trusted official verifier and scanner writer.

    The verifier independently maps the particular alert to a unique open
    official requisition and validates tenant, title and destination; returning
    None leaves the alert staged. Never build it from the email payload.
    An approved caller may explicitly map an exact provider company label
    to a canonical employer in employer_hosts. This only establishes a
    potential company match; official requisition identity must still be
    independently verified. The verifier receives the original alert.
    """
    if os.getenv("AJOB_VERIFIED_ALERT_PROMOTION") != "1" or not stage_a_enabled():
        return {"disabled": 1}
    if not 1 <= limit <= 1000:
        raise ValueError("Alert worker limit must be 1–1000")
    if employer_aliases is not None and not isinstance(employer_aliases, Mapping):
        raise ValueError("Explicit employer alias map required")
    aliases = dict(employer_aliases or {})
    for alias, employer in aliases.items():
        if (not isinstance(alias, str) or not alias.strip() or alias != alias.strip()
                or len(alias) > 300 or not isinstance(employer, str)
                or alias in employer_hosts or employer not in employer_hosts):
            raise ValueError("Aliases must identify a distinct configured employer")
    if (not path.is_absolute() or not path.name.endswith(".alerts.sqlite3")
            or path.resolve() != path or not path.is_file()):
        raise ValueError("Dedicated alert store required")
    counts: Counter[str] = Counter()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        if connection.execute("PRAGMA application_id").fetchone()[0] != _APP_ID:
            raise ValueError("Unrecognized alert store")
        rows = connection.execute("""
            SELECT company,requisition,title,url,location,location_evidence,received_at
            FROM alert_leads AS l WHERE received_at BETWEEN ? AND ?
            AND NOT EXISTS (SELECT 1 FROM alert_blocks AS b WHERE b.identity=l.identity)
            ORDER BY received_at DESC, identity LIMIT ?
        """, (_time(now - timedelta(days=3)), _time(now), limit)).fetchall()
    for row in rows:
        hint = AlertInbox._hint(row)
        employer = aliases.get(hint.company, hint.company)
        if employer not in employer_hosts:
            counts["unverified"] += 1
            continue
        posting = verifier(hint)
        if (posting is None or posting.company != employer
                or " ".join(posting.title.casefold().split()) != " ".join(hint.title.casefold().split())):
            counts["unverified"] += 1
            continue
        counts[promote_verified_alert(store, posting, profile, employer_hosts=employer_hosts)] += 1
    return dict(counts)
