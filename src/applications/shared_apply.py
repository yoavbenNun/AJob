"""Provider-neutral shared owner-local Apply workflow.

No database, HTTP route, provider or real renderer is activated by importing this
module. Production must explicitly construct the Windows store and wrap *every*
desktop and private-mobile mutation with the same local guard.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Callable, Protocol
from urllib.parse import urlsplit

from src.urls import canonical_url

OPEN = frozenset(("new", "reviewed"))
# Match the reserved positive-ID range of src.web.local_job_import, while
# avoiding a dependency from storage onto web code.
LOCAL_OVERLAY_ID_BASE = 4_000_000_000_000
LEGACY_TARGETS = frozenset(("new", "reviewed", "ignored", "rejected"))
OP_RE = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)
DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
MAX_PDF = 12 * 1024 * 1024
MILESTONES = frozenset(("contact_replied", "referral_email_received"))
APP_ID = 0x414A4F42


class ApplyError(Exception):
    """Safe, fixed error messages: no private data or provider body."""
class Conflict(ApplyError):
    pass
class Pending(Conflict):
    pass
class Unavailable(ApplyError):
    pass
class RenderNotStarted(Unavailable):
    """Renderer proves no provider request or spend was attempted."""
    pass


class Protector(Protocol):
    def seal(self, value: bytes) -> bytes: ...
    def open(self, value: bytes) -> bytes: ...


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    """Construct only from authoritative canonical repository, not browser or overlay."""
    job_id: int
    source: str
    url: str
    status: str
    content_sha256: str

    @classmethod
    def from_canonical_job(cls, job):
        # A manual overlay adapter is NOT a canonical repository. Caller must
        # resolve through its authoritative repository, never the merged list.
        if type(job.id) is not int or not 0 < job.id < LOCAL_OVERLAY_ID_BASE or job.source == "manual-url":
            raise Conflict("Unsupported job identity.")
        return cls._from_job(job)

    @classmethod
    def _from_job(cls, job):
        fields = [job.title, job.company, job.location, job.description, job.requirements]
        if any(not isinstance(field, str) for field in fields):
            raise Conflict("Unsupported job content.")
        snapshot = cls(job.id, job.source, job.job_url, job.status,
                       sha256(json.dumps(fields, ensure_ascii=False,
                                         separators=(",", ":")).encode("utf-8")).hexdigest())
        snapshot.identity()
        return snapshot

    def identity(self):
        if (type(self.job_id) is not int or not 0 < self.job_id < LOCAL_OVERLAY_ID_BASE
                or not isinstance(self.source, str) or not self.source.strip() or self.source == "manual-url"
                or len(self.source) > 2048 or not isinstance(self.url, str)
                or len(self.url) > 4096 or not DIGEST_RE.fullmatch(self.content_sha256)):
            raise Conflict("Unsupported job identity.")
        try:
            parts = urlsplit(self.url)
            url = canonical_url(self.url)
        except ValueError:
            raise Conflict("Unsupported job identity.") from None
        if (not url or parts.scheme.lower() not in ("http", "https")
                or not parts.hostname or parts.username is not None
                or parts.password is not None or any(ord(c) < 32 for c in self.url)):
            raise Conflict("Unsupported job identity.")
        # Include exact source identity as well as canonical URL and remote ID.
        return sha256(json.dumps([self.job_id, self.source, url],
                                 separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PreparedPDF:
    """Renderer result. original_sha256 binds it to the approved source revision."""
    pdf: bytes
    original_sha256: str


@dataclass(frozen=True, slots=True)
class ApplicationRecord:
    artifact_id: str
    contact: str
    confirmed_at: str | None
    contact_replied_at: str | None
    referral_email_received_at: str | None
    confirmation_method: str | None = None

    @property
    def stage(self):
        return (3 if self.referral_email_received_at else
                2 if self.contact_replied_at else 1 if self.confirmed_at else 0)

    @property
    def confirmed_count(self):
        return sum(value is not None for value in
                   (self.confirmed_at, self.contact_replied_at, self.referral_email_received_at))


def _now():
    return datetime.now(timezone.utc).isoformat()


def _op(value):
    if not isinstance(value, str) or not OP_RE.fullmatch(value):
        raise Conflict("Invalid operation identifier.")
    return value


def _contact(value):
    if not isinstance(value, str):
        raise Conflict("Enter a valid contact name.")
    value = value.strip()
    if not value or len(value) > 120 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Conflict("Enter a valid contact name.")
    return value


def _checked_pdf(result):
    if (not isinstance(result, PreparedPDF) or not isinstance(result.pdf, bytes)
            or not 8 <= len(result.pdf) <= MAX_PDF or not result.pdf.startswith(b"%PDF-")
            or not result.pdf.rstrip().endswith(b"%%EOF")
            or not DIGEST_RE.fullmatch(result.original_sha256)):
        raise Unavailable("Renderer did not return an approved PDF.")
    # Renderer owns full layout/security validation. This interface adds bounded
    # structural framing; do not serve untrusted uploads through this store.
    return result


class ApplyStore:
    """Single owner-local SQLite store with all private payloads encrypted.

    A real job's status lives in another system. The durable pending intent is
    separate from the CAS; no retry on an ambiguous outcome. The caller must
    explicitly reconcile incomplete operations, never infer that a later
    'applied' status proves our CAS succeeded.
    """
    def __init__(self, root: Path, protector: Protector, guard: Callable[[Path], None]):
        self.root = Path(root)
        if not self.root.is_absolute():
            raise Unavailable("Private storage root must be absolute.")
        self.path = self.root / "applications-v1.sqlite3"
        self.protector, self.guard = protector, guard
        with self._transaction() as db:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if app_id == 0 and version == 0 and not tables:
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=1")
                db.execute("""CREATE TABLE artifacts (
                    artifact_id TEXT PRIMARY KEY, job_key TEXT NOT NULL, content_digest TEXT NOT NULL,
                    expected_status TEXT NOT NULL, contact BLOB NOT NULL,
                    generation_state TEXT NOT NULL CHECK(generation_state IN ('generating','ready','failed')),
                    pdf BLOB, pdf_digest TEXT, original_digest TEXT,
                    created_at TEXT NOT NULL,
                    CHECK((generation_state='ready') =
                          (pdf IS NOT NULL AND pdf_digest IS NOT NULL AND original_digest IS NOT NULL)))""")
                db.execute("""CREATE UNIQUE INDEX single_render ON artifacts(job_key)
                              WHERE generation_state='generating'""")
                db.execute("""CREATE TABLE confirmations (
                    operation_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
                    job_key TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('pending','confirmed','rejected')),
                    message_sent_at TEXT NOT NULL, confirmed_at TEXT,
                    confirmation_method TEXT CHECK(confirmation_method IN ('cas_verified','manual_reconciliation')),
                    contact_replied_at TEXT, referral_email_received_at TEXT,
                    CHECK((state='confirmed')=(confirmed_at IS NOT NULL AND confirmation_method IS NOT NULL)),
                    CHECK(state='confirmed' OR
                           (contact_replied_at IS NULL AND referral_email_received_at IS NULL)))""")
                db.execute("""CREATE UNIQUE INDEX one_application ON confirmations(job_key)
                              WHERE state IN ('pending','confirmed')""")
            elif app_id != APP_ID or version != 1 or tables != {"artifacts", "confirmations"}:
                raise Unavailable("Unexpected private storage format.")

    @contextmanager
    def _transaction(self):
        for path in (self.root, self.path, self.path.with_name(self.path.name + "-journal"),
                     self.path.with_name(self.path.name + "-wal"), self.path.with_name(self.path.name + "-shm")):
            self.guard(path)
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            self.guard(self.path)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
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

    def _same_job(self, expected, read_job):
        current = read_job(expected.job_id)
        if current is None or current.identity() != expected.identity() or (
                current.content_sha256 != expected.content_sha256 or current.status != expected.status):
            raise Conflict("Job changed. Refresh before applying.")
        return current

    def _active(self, db, key):
        return db.execute("SELECT * FROM confirmations WHERE job_key=? AND state IN ('pending','confirmed')",
                          (key,)).fetchone()

    def _artifact(self, db, job, artifact_id):
        row = db.execute("SELECT * FROM artifacts WHERE artifact_id=? AND job_key=?",
                         (_op(artifact_id), job.identity())).fetchone()
        if row is None or row["generation_state"] != "ready":
            raise Conflict("Artifact unavailable for this job.")
        return row

    def _decode_pdf(self, row):
        pdf = self.protector.open(row["pdf"])
        if not hmac.compare_digest(sha256(pdf).hexdigest(), row["pdf_digest"]):
            raise Unavailable("Stored PDF failed integrity verification.")
        return _checked_pdf(PreparedPDF(pdf, row["original_digest"])).pdf

    def _decode_contact(self, row):
        return _contact(self.protector.open(row["contact"]).decode("utf-8"))

    def _resumable_rows(self, db, key):
        rows = db.execute("""SELECT * FROM artifacts WHERE job_key=?
                          AND generation_state IN ('ready','generating') LIMIT 2""", (key,)).fetchall()
        if len(rows) > 1:
            # Older or inconsistent stores may contain multiple completed
            # artifacts. Never choose silently or reserve another paid call.
            raise Conflict("Multiple artifacts require explicit owner recovery.")
        return rows[0] if rows else None

    @staticmethod
    def _verify_original(digest, verify_original):
        if verify_original is not None and verify_original(digest) is not True:
            raise Conflict("Original resume changed. Owner review required.")

    def _ready_for_job(self, row, job, verify_original=None):
        if row["content_digest"] != job.content_sha256 or row["expected_status"] != job.status or job.status not in OPEN:
            raise Conflict("Job changed. Owner review required before generating again.")
        self._verify_original(row["original_digest"], verify_original)
        self._decode_pdf(row)

    def resume(self, job: JobSnapshot, *, read_job, verify_original=None):
        """Read-only owner route: discover existing ready/pending work without spending."""
        with self._transaction() as db:
            self._same_job(job, read_job)
            key = job.identity()
            active = self._active(db, key)
            if active:
                if active["state"] == "pending":
                    return {"state": "pending_confirmation"}
                return {"state": "confirmed"}
            row = self._resumable_rows(db, key)
            if row:
                if row["generation_state"] == "generating":
                    return {"state": "pending_generation"}
                self._ready_for_job(row, job, verify_original)
                return {"state": "ready", "artifact_id": row["artifact_id"],
                        "contact": self._decode_contact(row)}
            if job.status not in OPEN:
                raise Conflict("Job cannot be applied to.")
            return {"state": "empty"}

    def workflow_visible(self, job: JobSnapshot):
        # Keep modal entry available for open jobs and an unresolved Applied
        # confirmation. This is not authority to render or mutate status.
        with self._transaction() as db:
            active = self._active(db, job.identity())
            if active:
                return active["state"] == "pending"
            return job.status in OPEN

    def generate(self, job: JobSnapshot, contact, operation_id, *, read_job, render, verify_original=None):
        """Generate once; render(snapshot)->PreparedPDF. No contact passed to renderer."""
        key, contact, operation_id = job.identity(), _contact(contact), _op(operation_id)
        if job.status not in OPEN:
            raise Conflict("Job cannot be applied to.")
        with self._transaction() as db:
            self._same_job(job, read_job)
            if self._active(db, key):
                raise Conflict("Application already exists or is pending.")
            existing = self._resumable_rows(db, key)
            row = db.execute("SELECT * FROM artifacts WHERE artifact_id=?", (operation_id,)).fetchone()
            if row:
                if (row["job_key"] != key or row["content_digest"] != job.content_sha256
                        or row["expected_status"] != job.status or self._decode_contact(row) != contact):
                    raise Conflict("Operation belongs to different input.")
                if row["generation_state"] == "ready":
                    if existing is None or existing["artifact_id"] != operation_id:
                        raise Conflict("Artifact requires owner recovery.")
                    self._ready_for_job(row, job, verify_original)
                    return operation_id
                raise Pending("Generation already started or failed. Do not retry this operation.")
            # A new nonce is not permission to pay again. Reuse a verified
            # ready artifact for this exact job/contact/current source, including
            # a response lost after the first request was durably committed.
            row = existing
            if row:
                if row["generation_state"] == "generating":
                    raise Pending("Generation in progress or uncertain; do not retry.")
                self._ready_for_job(row, job, verify_original)
                if self._decode_contact(row) != contact:
                    raise Conflict("Existing contact differs. Resume or request owner recovery.")
                return row["artifact_id"]
            db.execute("""INSERT INTO artifacts
                       (artifact_id,job_key,content_digest,expected_status,contact,generation_state,created_at)
                       VALUES(?,?,?,?,?,'generating',?)""",
                       (operation_id, key, job.content_sha256, job.status,
                        self.protector.seal(contact.encode("utf-8")), _now()))
        # Durable reservation precedes any paid work. Avoid holding SQLite lock
        # over the renderer. Process crash means generation remains uncertain.
        try:
            raw_result = render(job)
        except RenderNotStarted:
            with self._transaction() as db:
                db.execute("""UPDATE artifacts SET generation_state='failed'
                              WHERE artifact_id=? AND generation_state='generating'""", (operation_id,))
            raise RenderNotStarted("PDF generation did not start. Review before retrying.") from None
        except Exception:
            # A network timeout may conceal an already billed request. Keep
            # the durable generating reservation so a reload/new operation
            # cannot trigger a second request without explicit recovery.
            raise Pending("Generation outcome uncertain; do not retry.") from None
        try:
            result = _checked_pdf(raw_result)
            self._verify_original(result.original_sha256, verify_original)
            with self._transaction() as db:
                self._same_job(job, read_job)
                if self._active(db, key):
                    raise Conflict("Application changed during generation.")
                changed = db.execute("""UPDATE artifacts SET pdf=?,pdf_digest=?,original_digest=?,
                                     generation_state='ready'
                                     WHERE artifact_id=? AND generation_state='generating'""",
                                     (self.protector.seal(result.pdf), sha256(result.pdf).hexdigest(),
                                      result.original_sha256, operation_id)).rowcount
                if changed != 1:
                    raise Conflict("Generation state changed.")
        except Exception:
            # The renderer has returned; a paid request may already have succeeded.
            # Never release the durable reservation on validation, sealing, storage,
            # stale-input or ambiguous commit failures. An actually committed ready
            # artifact can be resumed; otherwise it remains pending for recovery.
            raise Pending("Generation outcome uncertain; do not retry.") from None
        return operation_id

    def download(self, job: JobSnapshot, artifact_id, *, verify_original=None):
        with self._transaction() as db:
            row = self._artifact(db, job, artifact_id)
            active = self._active(db, job.identity())
            if active and active["state"] == "confirmed" and active["artifact_id"] == artifact_id:
                return self._decode_pdf(row)
            self._ready_for_job(row, job, verify_original)
            return self._decode_pdf(row)

    def confirm(self, job: JobSnapshot, contact, artifact_id, operation_id, *,
                message_sent: bool, read_job, compare_and_set, verify_original=None):
        """Durable intent -> exactly one CAS attempt -> confirmed only on explicit success.

        Callback must perform the canonical status CAS, return True on definite
        success, False only when definitely not committed, or raise for ambiguity.
        """
        key, contact, operation_id = job.identity(), _contact(contact), _op(operation_id)
        if message_sent is not True:
            raise Conflict("Confirm manual LinkedIn message first.")
        with self._transaction() as db:
            artifact = self._artifact(db, job, artifact_id)
            if self._decode_contact(artifact) != contact or artifact["content_digest"] != job.content_sha256:
                raise Conflict("Job, contact or artifact changed.")
            self._decode_pdf(artifact)
            prior = db.execute("SELECT * FROM confirmations WHERE operation_id=?", (operation_id,)).fetchone()
            if prior:
                if prior["artifact_id"] != artifact_id or prior["job_key"] != key:
                    raise Conflict("Operation belongs to different input.")
                if prior["state"] == "confirmed":
                    return self._record(prior, artifact)
                if prior["state"] == "pending":
                    raise Pending("Confirmation outcome uncertain; refresh and reconcile.")
                raise Conflict("Confirmation failed. Refresh before creating a new operation.")
            if job.status not in OPEN or artifact["expected_status"] != job.status:
                raise Conflict("Job changed. Refresh before applying.")
            self._verify_original(artifact["original_digest"], verify_original)
            self._same_job(job, read_job)
            if self._active(db, key):
                raise Conflict("Application already exists or is pending.")
            db.execute("""INSERT INTO confirmations(operation_id,artifact_id,job_key,state,message_sent_at)
                          VALUES(?,?,?,'pending',?)""", (operation_id, artifact_id, key, _now()))
        # Other workflow or guarded ordinary transitions now see pending and
        # cannot race this callback. Remote DB and local file are not atomic.
        try:
            self._same_job(job, read_job)
            self._verify_original(artifact['original_digest'], verify_original)
        except Conflict:
            # No CAS attempted; known safe to mark rejected.
            with self._transaction() as db:
                db.execute("UPDATE confirmations SET state='rejected' WHERE operation_id=? AND state='pending'",
                           (operation_id,))
            raise
        try:
            changed = compare_and_set(job.job_id, "applied", job.status)
        except Exception:
            raise Pending("Confirmation outcome uncertain; refresh and reconcile.") from None
        if changed is False:
            with self._transaction() as db:
                db.execute("UPDATE confirmations SET state='rejected' WHERE operation_id=? AND state='pending'",
                           (operation_id,))
            raise Conflict("Job changed. Refresh before applying.")
        if changed is not True:
            raise Pending("Confirmation outcome uncertain; refresh and reconcile.")
        try:
            observed = read_job(job.job_id)
            if (observed is None or observed.identity() != key
                    or observed.content_sha256 != job.content_sha256 or observed.status != "applied"):
                raise Pending("Confirmation outcome uncertain; refresh and reconcile.")
            with self._transaction() as db:
                n = db.execute("""UPDATE confirmations SET state='confirmed',confirmed_at=?,confirmation_method='cas_verified'
                                  WHERE operation_id=? AND state='pending'""", (_now(), operation_id)).rowcount
                if n != 1:
                    raise Pending("Confirmation outcome uncertain; refresh and reconcile.")
                row = db.execute("SELECT * FROM confirmations WHERE operation_id=?", (operation_id,)).fetchone()
                return self._record(row, artifact)
        except Exception:
            raise Pending("Confirmation outcome uncertain; refresh and reconcile.") from None

    def pending_observation(self, job: JobSnapshot, *, read_job):
        """Read-only evidence; no automatic inference from status or another writer."""
        with self._transaction() as db:
            row = self._active(db, job.identity())
            if not row or row["state"] != "pending":
                return None
            current = read_job(job.job_id)
            return {"operation_id": row["operation_id"], "artifact_id": row["artifact_id"],
                    "observed_status": current.status if current and current.identity() == job.identity() else None,
                    "outcome": "unknown"}

    def can_apply(self, job: JobSnapshot):
        if job.status not in OPEN:
            return False
        with self._transaction() as db:
            key = job.identity()
            return self._active(db, key) is None and db.execute(
                "SELECT 1 FROM artifacts WHERE job_key=? AND generation_state='generating'",
                (key,)).fetchone() is None

    def reconcile_applied(self, job: JobSnapshot, operation_id, artifact_id, *,
                          owner_attests_same_application: bool, read_job):
        """Explicit owner reconciliation only, never an automatic CAS retry.

        The owner must affirm that this exact artifact and contact were the
        application they manually sent. An observed Applied status alone is
        insufficient. This writes only local metadata, never status remotely.
        """
        if owner_attests_same_application is not True or job.status != "applied":
            raise Pending("Confirmation outcome uncertain; owner reconciliation required.")
        with self._transaction() as db:
            self._same_job(job, read_job)
            artifact = self._artifact(db, job, artifact_id)
            self._decode_pdf(artifact)
            if artifact["content_digest"] != job.content_sha256:
                raise Conflict("Job or artifact changed.")
            row = db.execute("SELECT * FROM confirmations WHERE operation_id=? AND job_key=? AND artifact_id=?",
                             (_op(operation_id), job.identity(), artifact_id)).fetchone()
            if not row or row["state"] not in ("pending", "confirmed"):
                raise Conflict("No pending application for this artifact.")
            if row["state"] == "pending":
                db.execute("""UPDATE confirmations SET state='confirmed',confirmed_at=?,
                              confirmation_method='manual_reconciliation' WHERE operation_id=? AND state='pending'""",
                           (_now(), operation_id))
                row = db.execute("SELECT * FROM confirmations WHERE operation_id=?", (operation_id,)).fetchone()
            return self._record(row, artifact)

    def latest(self, job: JobSnapshot):
        if job.status != "applied":
            return None
        with self._transaction() as db:
            row = self._active(db, job.identity())
            if not row or row["state"] != "confirmed":
                return None
            artifact = self._artifact(db, job, row["artifact_id"])
            return self._record(row, artifact)

    def record_milestone(self, job: JobSnapshot, artifact_id, milestone, *, recorded: bool, read_job):
        if milestone not in MILESTONES or recorded is not True or job.status != "applied":
            raise Conflict("Confirm exactly one supported manual milestone.")
        column = milestone + "_at"
        with self._transaction() as db:
            self._same_job(job, read_job)
            row = self._active(db, job.identity())
            artifact = self._artifact(db, job, artifact_id)
            if not row or row["state"] != "confirmed" or row["artifact_id"] != artifact_id:
                raise Conflict("No confirmed application for this artifact.")
            # Idempotent duplicate attestation; never overwrite timestamps.
            db.execute(f"""UPDATE confirmations SET {column}=?
                            WHERE operation_id=? AND {column} IS NULL AND state='confirmed'""",
                       (_now(), row["operation_id"]))
            return self._record(db.execute("SELECT * FROM confirmations WHERE operation_id=?",
                                           (row["operation_id"],)).fetchone(), artifact)

    def legacy_transition(self, job: JobSnapshot, target, *, read_job, compare_and_set):
        """All existing status-writing routes must use this guard when feature enabled.

        Blocking Apply and locking across the existing CAS eliminate races with
        this local workflow. Do not activate alongside old unguarded services.
        """
        if target == "applied":
            raise Conflict("Use Apply to confirm a manual LinkedIn message.")
        if target not in LEGACY_TARGETS:
            raise Conflict("Unsupported status.")
        with self._transaction() as db:
            self._same_job(job, read_job)
            if self._active(db, job.identity()):
                raise Conflict("Application exists or is pending; do not overwrite.")
            return compare_and_set(job.job_id, target, job.status)

    def _record(self, row, artifact):
        return ApplicationRecord(row["artifact_id"], self._decode_contact(artifact),
                                 row["confirmed_at"], row["contact_replied_at"],
                                 row["referral_email_received_at"], row["confirmation_method"])
