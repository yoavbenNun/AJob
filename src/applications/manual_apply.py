"""Manual-only application tracking; no contact, PDF, model or budget access."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from hashlib import sha256
import json
from urllib.parse import urlsplit
import sqlite3

from src.applications.shared_apply import (
    Conflict, Pending, Unavailable, OPEN, LEGACY_TARGETS, _op, JobSnapshot, LOCAL_OVERLAY_ID_BASE, DIGEST_RE, canonical_url,
)

class ManualSnapshot(JobSnapshot):
    @classmethod
    def from_job(cls, job):
        if job.source != "manual-url":
            return JobSnapshot.from_canonical_job(job)
        if type(job.id) is not int or not LOCAL_OVERLAY_ID_BASE < job.id < 10**18:
            raise Conflict("Unsupported local job identity.")
        return cls._from_job(job)

    def identity(self):
        if type(self.job_id) is not int or not LOCAL_OVERLAY_ID_BASE < self.job_id < 10**18 or self.source != "manual-url":
            raise Conflict("Unsupported local job identity.")
        if not isinstance(self.url, str) or len(self.url) > 4096 or not DIGEST_RE.fullmatch(self.content_sha256):
            raise Conflict("Unsupported local job content.")
        parts = urlsplit(self.url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or any(ord(c)<32 for c in self.url):
            raise Conflict("Unsupported local job URL.")
        return sha256(json.dumps([self.job_id, self.source, canonical_url(self.url)],separators=(",",":"),ensure_ascii=False).encode()).hexdigest()


MILESTONE_ORDER = ("message_sent", "contact_replied", "referral_email_received")
MANUAL_MILESTONES = frozenset(MILESTONE_ORDER)
MANUAL_DB = "manual-applications-v1.sqlite3"
APP_ID = 0x414A4D31

def _now():
    return datetime.now(timezone.utc).isoformat()

@dataclass(frozen=True, slots=True)
class ManualRecord:
    artifact_id: str  # existing UI record identifier, not a PDF artifact
    confirmed_at: str
    message_sent_at: str | None
    contact_replied_at: str | None
    referral_email_received_at: str | None
    revision: int
    return_pending: bool

    @property
    def stage(self):
        return sum(bool(v) for v in (self.message_sent_at, self.contact_replied_at, self.referral_email_received_at))

def _record(row):
    return ManualRecord(row["operation_id"], row["confirmed_at"], row["message_sent_at"],
                        row["contact_replied_at"], row["referral_email_received_at"], row["revision"],
                        row["return_target"] is not None)

def _sidecars(path):
    return [path, *(path.with_name(path.name + suffix) for suffix in ("-journal", "-wal", "-shm"))]

def reject_other_records(root, guard, *, paid):
    """Never overwrite application history belonging to the other mode.

    Do not decrypt or read content of prior records. A mode switch with history
    needs separate explicit migration/reconciliation; never infer it.
    """
    path = root / ("applications-v1.sqlite3" if paid else MANUAL_DB)
    for item in _sidecars(path):
        guard(item)
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        expected = {"artifacts", "confirmations"} if paid else {"manual_applications"}
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        appid = 0x414A4F42 if paid else APP_ID
        if tables != expected or db.execute("PRAGMA application_id").fetchone()[0] != appid or db.execute("PRAGMA user_version").fetchone()[0] not in ({1} if paid else {1, 2, 3}):
            raise Unavailable("Other Apply storage format is unavailable.")
        # Fixed table names from the program, not user input.
        if any(db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone() for table in expected):
            raise Unavailable("Existing application history requires owner review before switching modes.")

class ManualApplyStore:
    def __init__(self, root, guard):
        self.root, self.guard = Path(root), guard
        if not self.root.is_absolute():
            raise Unavailable("Private storage root must be absolute.")
        self.path = self.root / MANUAL_DB
        with self._transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if version == 0 and app_id == 0 and not tables:
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=3")
                db.execute("""CREATE TABLE manual_applications (
                    operation_id TEXT PRIMARY KEY, job_key TEXT NOT NULL,
                    content_digest TEXT NOT NULL, expected_status TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','confirmed','rejected')),
                    confirmed_at TEXT, message_sent_at TEXT, contact_replied_at TEXT,
                    referral_email_received_at TEXT,
                    revision INTEGER NOT NULL DEFAULT 0,
                    return_target TEXT CHECK(return_target IN ('new','reviewed')),
                    CHECK((state='confirmed')=(confirmed_at IS NOT NULL)),
                    CHECK(state='confirmed' OR (contact_replied_at IS NULL AND referral_email_received_at IS NULL)))""")
                db.execute("""CREATE UNIQUE INDEX manual_active ON manual_applications(job_key)
                    WHERE state IN ('pending','confirmed')""")
            elif version == 1 and app_id == APP_ID and tables == {"manual_applications"}:
                db.execute("ALTER TABLE manual_applications ADD COLUMN message_sent_at TEXT")
                db.execute("UPDATE manual_applications SET message_sent_at=confirmed_at WHERE state='confirmed'")
                db.execute("ALTER TABLE manual_applications ADD COLUMN return_target TEXT CHECK(return_target IN ('new','reviewed'))")
                db.execute("PRAGMA user_version=3")
            elif version == 2 and app_id == APP_ID and tables == {"manual_applications"}:
                db.execute("ALTER TABLE manual_applications ADD COLUMN return_target TEXT CHECK(return_target IN ('new','reviewed'))")
                db.execute("PRAGMA user_version=3")
            elif version != 3 or app_id != APP_ID or tables != {"manual_applications"}:
                raise Unavailable("Unexpected manual Apply storage format.")

    @contextmanager
    def _transaction(self):
        self.guard(self.root)
        for path in _sidecars(self.path):
            self.guard(path)
        reject_other_records(self.root, self.guard, paid=True)
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            self.guard(self.path)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        finally:
            db.close()

    def _same_job(self, job, read_job):
        current = read_job(job.job_id)
        if (current is None or current.identity() != job.identity()
                or current.content_sha256 != job.content_sha256 or current.status != job.status):
            raise Conflict("Job changed. Refresh before applying.")

    def _active(self, db, key):
        return db.execute("SELECT * FROM manual_applications WHERE job_key=? AND state IN ('pending','confirmed')", (key,)).fetchone()

    def workflow_visible(self, job):
        with self._transaction() as db:
            row = self._active(db, job.identity())
            return not row and job.status in OPEN | {"applied"}

    def resume(self, job, *, read_job):
        with self._transaction() as db:
            self._same_job(job, read_job)
            row = self._active(db, job.identity())
            if row:
                return {"state": "pending_confirmation" if row["state"] == "pending" or row["return_target"] else "confirmed"}
            if job.status not in OPEN | {"applied"}:
                raise Conflict("Job cannot be applied to.")
            return {"state": "empty"}

    def confirm(self, job, operation_id, *, message_sent, read_job, compare_and_set):
        if type(message_sent) is not bool:
            raise Conflict("Confirm that you sent the LinkedIn message manually.")
        key, operation_id = job.identity(), _op(operation_id)
        with self._transaction() as db:
            prior = db.execute("SELECT * FROM manual_applications WHERE operation_id=?", (operation_id,)).fetchone()
            if prior:
                if prior["job_key"] != key:
                    raise Conflict("Operation belongs to different input.")
                if prior["state"] == "confirmed" and job.status == "applied" and not prior["return_target"]:
                    return _record(prior)
                if prior["state"] == "pending" or prior["return_target"]:
                    raise Pending("Confirmation outcome uncertain; owner review required.")
                raise Conflict("Refresh before applying.")
            self._same_job(job, read_job)
            if job.status not in OPEN | {"applied"} or self._active(db, key):
                raise Conflict("Job changed or already recorded.")
            # Historical Applied rows can be tracked only by explicit manual
            # attestation. They do not require repeating an already-done CAS.
            already_applied = job.status == "applied"
            db.execute("""INSERT INTO manual_applications
              (operation_id,job_key,content_digest,expected_status,state,confirmed_at)
              VALUES(?,?,?,?,?,?)""", (operation_id,key,job.content_sha256,job.status,
                "confirmed" if already_applied else "pending", _now() if already_applied else None))
            if message_sent:
                db.execute("UPDATE manual_applications SET message_sent_at=? WHERE operation_id=?", (_now(), operation_id))
            if already_applied:
                return _record(self._active(db, key))
        try:
            self._same_job(job, read_job)
        except Exception:
            # This read failed before the CAS callback was invoked, so a
            # durable rejection is safe. If rejection cannot be committed,
            # preserve the pending intent rather than invite another attempt.
            try:
                self._reject(operation_id)
            except Exception:
                raise Pending("Confirmation outcome uncertain; owner review required.") from None
            raise Conflict("Job could not be verified. Refresh before applying.") from None
        try:
            changed = compare_and_set(job.job_id, "applied", job.status)
        except Exception:
            raise Pending("Confirmation outcome uncertain; owner review required.") from None
        if changed is False:
            self._reject(operation_id)
            raise Conflict("Job changed. Refresh before applying.")
        if changed is not True:
            raise Pending("Confirmation outcome uncertain; owner review required.")
        try:
            observed = read_job(job.job_id)
            if (observed is None or observed.identity() != key or
                    observed.content_sha256 != job.content_sha256 or observed.status != "applied"):
                raise Pending("Confirmation outcome uncertain; owner review required.")
            with self._transaction() as db:
                if db.execute("UPDATE manual_applications SET state='confirmed',confirmed_at=? WHERE operation_id=? AND state='pending'",
                              (_now(), operation_id)).rowcount != 1:
                    raise Pending("Confirmation outcome uncertain; owner review required.")
                return _record(self._active(db, key))
        except Exception:
            raise Pending("Confirmation outcome uncertain; owner review required.") from None

    def _reject(self, operation_id):
        with self._transaction() as db:
            db.execute("UPDATE manual_applications SET state='rejected' WHERE operation_id=? AND state='pending'", (operation_id,))

    def latest(self, job):
        if job.status != "applied":
            return None
        with self._transaction() as db:
            row = self._active(db, job.identity())
            return _record(row) if row and row["state"] == "confirmed" else None

    def record_milestone(self, job, operation_id, milestone, *, recorded, expected_revision, read_job):
        if (milestone not in MANUAL_MILESTONES or type(recorded) is not bool or
                type(expected_revision) is not int or expected_revision < 0 or job.status != "applied"):
            raise Conflict("Invalid manual milestone.")
        column = milestone + "_at"
        with self._transaction() as db:
            self._same_job(job, read_job)
            row = self._active(db, job.identity())
            if (not row or row["state"] != "confirmed" or row["operation_id"] != _op(operation_id)
                    or row["revision"] != expected_revision or row["return_target"]):
                raise Conflict("Progress changed. Refresh before editing.")
            if bool(row[column]) != recorded:
                index = MILESTONE_ORDER.index(milestone)
                if (recorded and not all(row[step + "_at"] for step in MILESTONE_ORDER[:index])
                        or not recorded and any(row[step + "_at"] for step in MILESTONE_ORDER[index+1:])):
                    raise Conflict("Complete milestones in order; undo in reverse.")
                db.execute(f"UPDATE manual_applications SET {column}=?,revision=revision+1 WHERE operation_id=?",
                           (_now() if recorded else None, operation_id))
            return _record(self._active(db, job.identity()))

    def legacy_transition(self, job, target, *, read_job, compare_and_set):
        if target not in LEGACY_TARGETS:
            raise Conflict("Use Apply to confirm the manual message.")
        with self._transaction() as db:
            self._same_job(job, read_job)
            row = self._active(db, job.identity())
            if not row:
                return compare_and_set(job.job_id, target, job.status)
            if (row["state"] != "confirmed" or row["return_target"] or
                    job.status != "applied" or target not in {"new", "reviewed"}):
                raise Conflict("Application exists or is pending; do not overwrite.")
            operation_id = row["operation_id"]
            # Commit a durable reservation before calling external status CAS.
            # Block concurrent returns/re-Apply/milestone edits without erasing
            # attestations until the canonical status change is verified.
            db.execute("UPDATE manual_applications SET return_target=? WHERE operation_id=?",
                       (target, operation_id))
        try:
            self._same_job(job, read_job)
        except Exception:
            self._cancel_return(operation_id, target)
            raise Conflict("Job could not be verified. Refresh before moving.") from None
        try:
            changed = compare_and_set(job.job_id, target, job.status)
        except Exception:
            raise Pending("Return outcome uncertain; owner review required.") from None
        if changed is False:
            self._cancel_return(operation_id, target)
            return False
        if changed is not True:
            raise Pending("Return outcome uncertain; owner review required.")
        try:
            observed = read_job(job.job_id)
            if (observed is None or observed.identity() != job.identity()
                    or observed.content_sha256 != job.content_sha256 or observed.status != target):
                raise Pending("Return outcome uncertain; owner review required.")
            with self._transaction() as db:
                # Keep the retired operation ID so stale Apply cannot replay.
                if db.execute("""UPDATE manual_applications
                    SET state='rejected',confirmed_at=NULL,message_sent_at=NULL,
                        contact_replied_at=NULL,referral_email_received_at=NULL,
                        return_target=NULL,revision=revision+1
                    WHERE operation_id=? AND state='confirmed' AND return_target=?""",
                    (operation_id, target)).rowcount != 1:
                    raise Pending("Return outcome uncertain; owner review required.")
            return True
        except Exception:
            raise Pending("Return outcome uncertain; owner review required.") from None

    def _cancel_return(self, operation_id, target):
        try:
            with self._transaction() as db:
                if db.execute("""UPDATE manual_applications SET return_target=NULL,revision=revision+1
                    WHERE operation_id=? AND state='confirmed' AND return_target=?""",
                    (operation_id,target)).rowcount != 1:
                    raise Pending("Return outcome uncertain; owner review required.")
        except Exception:
            raise Pending("Return outcome uncertain; owner review required.") from None
