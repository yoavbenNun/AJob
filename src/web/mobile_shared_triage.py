"""Use the installed desktop triage store without opening any ancillary stores."""
from contextlib import closing
from pathlib import Path
import sqlite3

STAGES = {
    "matches": "Relevant Roles", "possible": "Needs Review",
    "reviewed": "Reviewed", "applied": "Applied",
}
_TO_MOBILE = {"relevant": "matches", "possible": "possible"}
_TO_DESKTOP = {name: stage for stage, name in _TO_MOBILE.items()}


class SharedTriage:
    def __init__(self, path):
        self.path = Path(path)

    def choices(self, legacy):
        if not self.path.is_file():
            return {}
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            return {job_id: _TO_MOBILE[stage]
                    for job_id, stage, baseline in conn.execute(
                        "SELECT job_id, stage, phone_stage FROM desktop_triage")
                    if stage in _TO_MOBILE and legacy.get(job_id) == baseline}

    def move(self, job_id, stage, expected, legacy, writer):
        target = stage if stage in ("reviewed", "applied") else "new"
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE IF NOT EXISTS desktop_triage (
                job_id INTEGER PRIMARY KEY, stage TEXT NOT NULL CHECK(stage IN ('relevant','possible')),
                phone_stage TEXT)""")
            if target == "new":
                conn.execute(
                    "INSERT INTO desktop_triage (job_id,stage,phone_stage) VALUES (?,?,?) "
                    "ON CONFLICT(job_id) DO UPDATE SET stage=excluded.stage, phone_stage=excluded.phone_stage",
                    (job_id, _TO_DESKTOP[stage], legacy.get(job_id)),
                )
            else:
                conn.execute("DELETE FROM desktop_triage WHERE job_id=?", (job_id,))
            if not writer(job_id, target, expected):
                conn.rollback()
                return False
        return True
