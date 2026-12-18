"""Local append-only reasons for confirmed user-initiated dismissals."""
from __future__ import annotations

from contextlib import closing
import logging
from pathlib import Path
import sqlite3

REASONS = {
    "field": "Field",
    "location": "Location",
    "hours": "Hours",
    "company": "Company",
    "not_interested": "Not interested",
    "missing_information": "Missing information",
}
_LOG = logging.getLogger(__name__)


def record_reason(path: Path, job_id: int, surface: str, reason: str) -> bool:
    """Create the dedicated local sidecar only on the first successful write."""
    if (type(job_id) is not int or not 0 < job_id < 10**18
            or reason not in REASONS or surface not in {"desktop", "iphone"}):
        raise ValueError("Invalid dismissal reason event")
    try:
        if path.is_symlink():
            raise OSError("Unexpected dismissal database path")
        with closing(sqlite3.connect(path, timeout=2)) as connection, connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS dismissal_reason_events (
                job_id INTEGER NOT NULL, surface TEXT NOT NULL,
                reason TEXT NOT NULL, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            connection.execute(
                "INSERT INTO dismissal_reason_events (job_id, surface, reason) VALUES (?, ?, ?)",
                (job_id, surface, reason),
            )
        return True
    except (OSError, sqlite3.Error):
        _LOG.warning("Could not record a dismissal reason.")
        return False
