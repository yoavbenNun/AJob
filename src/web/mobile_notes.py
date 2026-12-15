"""Owner-only adapter for the same SQLite notes used by the Windows dashboard."""
import sqlite3
from pathlib import Path
from contextlib import closing
from src.storage.personal_notes_repository import MAX_NOTE_LENGTH


class MobileNotes:
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True).as_uri() + "?mode=rw"

    def _connection(self):
        return sqlite3.connect(self.path, uri=True, timeout=3)

    def marked(self, ids):
        if not ids:
            return set()
        with closing(self._connection()) as db:
            slots = ",".join("?" for _ in ids)
            return {row[0] for row in db.execute(
                f"SELECT job_id FROM personal_notes WHERE job_id IN ({slots})", ids)}

    def get(self, job_id):
        with closing(self._connection()) as db:
            row = db.execute("SELECT note FROM personal_notes WHERE job_id=?", (job_id,)).fetchone()
        return row[0] if row else ""

    def save(self, job_id, note, is_current):
        if not isinstance(note, str) or len(note) > MAX_NOTE_LENGTH or "\x00" in note:
            raise ValueError("Notes must be text of at most 2,000 characters.")
        note.encode("utf-8")
        note = note.strip()
        with closing(self._connection()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT note FROM personal_notes WHERE job_id=?", (job_id,)).fetchone()
            if not is_current(row[0] if row else ""):
                return None
            if note:
                db.execute("INSERT INTO personal_notes(job_id,note) VALUES (?,?) "
                           "ON CONFLICT(job_id) DO UPDATE SET note=excluded.note", (job_id,note))
            else:
                db.execute("DELETE FROM personal_notes WHERE job_id=?", (job_id,))
        return note
