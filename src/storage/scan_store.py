"""Transactional discovery/outbox storage; PostgreSQL in cloud, SQLite in tests.

One reusable connection, short transactions, no schema changes on scanner startup.
No notification is marked sent until SMTP has returned successfully. Interrupted
sending is held as uncertain, never automatically made pending again.
"""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from src.matching.stage_a_decisions import MISSING_DETAIL, apple_formal_student_listing, decide, decide_unverified_listing, enabled
from src.resume.safe_profile import load_safe_profile_json
from pathlib import Path
import uuid

from src.models import JobPosting
from src.job_content import description_problem
from src.urls import canonical_url
from src.requisition_identity import earnix_comeet_position, earnix_url_candidates


_EARNIX_LOCK_NAMESPACE = 0x9300B  # Earnix public Comeet tenant; not a credential.


def now():
    return datetime.now(timezone.utc).isoformat()


class SlotBusy(RuntimeError):
    pass


class ScanStore:
    def __init__(self, repository):
        self.repository = repository
        self.postgres = hasattr(repository, "database_url")
        self.connection = repository._connect()
        self.lock_key = None
        self.transactions = 0
        self.statements = 0
        self.requisition_aliases_avoided = 0
        if self.postgres:
            self.connection.autocommit = True
            self.connection.execute("SELECT set_config('statement_timeout','5000',false)")
            self.connection.execute("SELECT set_config('lock_timeout','2000',false)")
        else:
            self.connection.isolation_level = None
            self.connection.execute("PRAGMA foreign_keys=ON")
            self.connection.execute("PRAGMA busy_timeout=2000")

    def close(self):
        self.connection.close()  # also releases PostgreSQL's session advisory lock

    def execute(self, sql, values=()):
        self.statements += 1
        query = sql.replace("?", "%s") if self.postgres and isinstance(sql, str) else sql
        return self.connection.execute(query, values)

    @contextmanager
    def transaction(self):
        self.transactions += 1
        if self.postgres:
            with self.connection.transaction():
                yield
        else:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.connection.rollback()
                raise
            else:
                self.connection.commit()

    def migrate(self):
        for path in sorted((Path(__file__).parent / 'migrations').glob('*.sql')):
            self._apply_migration(path)

    def _apply_migration(self, path):
        sql = path.read_text()
        sql = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
        with self.transaction():
            for statement in sql.split(";"):
                if statement.strip() and (self.postgres or not statement.strip().startswith("ALTER TABLE")):
                    if not self.postgres and "UPDATE notification_batches SET prepared_at" in statement:
                        columns = {row['name'] for row in self.execute('PRAGMA table_info(notification_batches)')}
                        if 'prepared_at' not in columns:
                            self.execute('ALTER TABLE notification_batches ADD COLUMN prepared_at TEXT')
                    self.execute(statement)

    def verify_schema(self):
        for table in ("scan_runs", "scan_source_metrics", "notification_batches", "notification_outbox"):
            self.execute(f"SELECT * FROM {table} LIMIT 0")
        self.execute("SELECT prepared_at FROM notification_batches LIMIT 0")

    def managed_windows_exist(self):
        """Detect activation without requiring round-2 tables on old schemas."""
        if self.postgres:
            exists = self.execute("SELECT to_regclass('scan_windows') AS name").fetchone()['name']
        else:
            exists = self.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scan_windows'").fetchone()
        return bool(exists and self.execute('SELECT slot_key FROM scan_windows LIMIT 1').fetchone())

    def acquire_slot(self, slot):
        if self.postgres and self.lock_key is None:
            key = int.from_bytes(hashlib.sha256(slot.encode()).digest()[:8], "big", signed=True)
            row = self.execute("SELECT pg_try_advisory_lock(?) AS acquired", (key,)).fetchone()
            if not row["acquired"]:
                raise SlotBusy("Delivery slot has an active scanner")
            self.lock_key = key

    def start_run(self, slot):
        self.acquire_slot(slot)
        run_id = str(uuid.uuid4())
        with self.transaction():
            # Only the lock owner can recover a previous run. Sending is not a
            # retryable state: SMTP acceptance may have preceded the interruption.
            self.execute("UPDATE scan_runs SET status='partial',finished_at=? WHERE slot_key=? AND status='running'", (now(), slot))
            self.execute("UPDATE notification_batches SET state='uncertain',updated_at=? WHERE slot_key=? AND state='sending'", (now(), slot))
            self.execute("INSERT INTO scan_runs(run_id,slot_key,status,started_at) VALUES (?,?,'running',?)", (run_id, slot, now()))
        return run_id

    def finish_run(self, run_id, summary):
        with self.transaction():
            self.execute("UPDATE scan_runs SET status=?,finished_at=?,summary=? WHERE run_id=?", (summary.status, now(), json.dumps(summary.counters()), run_id))

    def record_metrics(self, run_id, company, metrics):
        with self.transaction():
            self.execute("INSERT INTO scan_source_metrics VALUES (?,?,?) ON CONFLICT(run_id,company) DO UPDATE SET metrics=excluded.metrics", (run_id, company, json.dumps(metrics)))

    def known_urls(self):
        return {row["job_url"] for row in self.execute("SELECT job_url FROM job_postings").fetchall()}

    def validate_write(self):
        """Overridden by the scheduled scanner to fence an expired owner."""

    def _earnix_alias_ids(self, job):
        position = earnix_comeet_position(job.company, job.job_url)
        if position is None:
            return ()
        if self.postgres:
            # Serialize first inserts across alias URLs; the exact URL UNIQUE
            # constraint alone cannot protect two different aliases. The
            # two-int advisory namespace is separate from delivery-slot locks.
            self.execute("SELECT pg_advisory_xact_lock(?,?)",
                         (_EARNIX_LOCK_NAMESPACE, int(position.replace(".", ""), 16)))
        candidates = self.execute(
            "SELECT id,company,job_url FROM job_postings WHERE job_url=? OR "
            "(LOWER(TRIM(company))=? AND (LOWER(job_url) LIKE ? OR LOWER(job_url) LIKE ?))",
            (job.job_url, "earnix", *earnix_url_candidates(position)),
        ).fetchall()
        # An exact URL keeps its normal behavior, even with conflicting
        # stored employer metadata. This resolver only handles alternate URLs.
        if any(row["job_url"] == job.job_url for row in candidates):
            return ()
        return tuple(int(row["id"]) for row in candidates
                     if earnix_comeet_position(row["company"], row["job_url"]) == position)

    @staticmethod
    def _initial_decision(job, detail_verified):
        if not enabled():
            return (None, None)
        encoded = os.getenv("CANDIDATE_PROFILE_JSON", "").strip()
        if not encoded:
            return (None, None)
        if not detail_verified:
            return decide_unverified_listing(job)
        if description_problem(job.description, job.requirements):
            return (None, None)
        return decide(job, load_safe_profile_json(encoded).to_resume_profile())

    @staticmethod
    def _snapshot(job):
        payload = asdict(job)
        if not enabled():
            payload.pop("stage_a_classification")
            payload.pop("stage_a_reason")
        payload["discovered_at"] = job.discovered_at.isoformat()
        return json.dumps(payload)

    def save_discovery(self, job, slot, *, detail_verified=True):
        job.job_url = canonical_url(job.job_url)
        if not job.job_url or job.discovered_at is None:
            raise ValueError("Discovery requires canonical URL and timestamp")
        if not detail_verified:
            job.description = job.requirements = ""
        values = (job.title, job.company, job.location, job.job_url, job.description,
                  job.requirements, job.source, job.discovered_at.isoformat(),
                  job.is_relevant if self.postgres else int(job.is_relevant), job.status)
        with self.transaction():
            self.validate_write()
            from src.storage.provider_discovery import existing_provider_alias
            provider_ids = existing_provider_alias(self, job)
            if provider_ids:
                job.id = provider_ids[0] if len(provider_ids) == 1 else None
                self.requisition_aliases_avoided += 1
                return False
            alias_ids = self._earnix_alias_ids(job)
            if alias_ids:
                # A grounded duplicate is not a new discovery or an evidence
                # refresh. Do not pick a survivor if history already has two.
                job.id = alias_ids[0] if len(alias_ids) == 1 else None
                self.requisition_aliases_avoided += 1
                return False
            inserted = self.execute("""INSERT INTO job_postings
                (title,company,location,job_url,description,requirements,source,discovered_at,is_relevant,status)
                VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(job_url) DO NOTHING RETURNING id""", values).fetchone()
            if inserted:
                job.id = int(inserted["id"])
                if enabled():
                    job.stage_a_classification, job.stage_a_reason = self._initial_decision(job, detail_verified)
                    if job.stage_a_classification is not None:
                        self.execute(
                            "UPDATE job_postings SET stage_a_classification=?,stage_a_reason=? WHERE id=?",
                            (job.stage_a_classification, job.stage_a_reason, job.id),
                        )
                self.execute("INSERT INTO notification_outbox(job_id,origin_slot,snapshot) VALUES (?,?,?)",
                             (job.id, slot, self._snapshot(job)))
            else:
                prior = None
                if enabled():
                    prior = self.execute(
                        "SELECT id,status,description,requirements,stage_a_classification,stage_a_reason "
                        "FROM job_postings WHERE job_url=?" + (" FOR UPDATE" if self.postgres else ""),
                        (job.job_url,),
                    ).fetchone()
                valid = detail_verified and description_problem(job.description, job.requirements) is None
                self.execute("""UPDATE job_postings SET title=?,company=?,location=CASE WHEN ? THEN ? ELSE location END,
                    description=CASE WHEN ? THEN ? ELSE description END,
                    requirements=CASE WHEN ? THEN ? ELSE requirements END,
                    source=?,discovered_at=?,is_relevant=CASE WHEN ? THEN ? ELSE is_relevant END WHERE job_url=?""",
                    values[:2] + (detail_verified, job.location,
                                  detail_verified and description_problem(job.description) is None, job.description,
                                  valid, job.requirements) + values[6:8] + (detail_verified, values[8], job.job_url))
                job.id = int(self.execute("SELECT id FROM job_postings WHERE job_url=?", (job.job_url,)).fetchone()["id"])
                if prior is not None:
                    pair = (prior["stage_a_classification"], prior["stage_a_reason"])
                    placeholder = pair == (None, None) and not prior["description"] and not prior["requirements"]
                    provisional = (pair == MISSING_DETAIL and not prior["description"]
                                   and not prior["requirements"] and apple_formal_student_listing(job))
                    if (placeholder or (provisional and valid)) and (valid or not detail_verified):
                        decision = self._initial_decision(job, detail_verified)
                        if decision != (None, None) and (decision != pair or (provisional and valid)):
                            job.stage_a_classification, job.stage_a_reason = decision
                            self.execute(
                                "UPDATE job_postings SET stage_a_classification=?,stage_a_reason=? WHERE id=?",
                                (*decision, job.id),
                            )
                            # Never rewrite claimed or frozen batches or enqueue duplicates.
                            job.status = prior["status"]
                            self.execute(
                                "UPDATE notification_outbox SET snapshot=? WHERE job_id=? AND batch_slot IS NULL",
                                (self._snapshot(job), job.id),
                            )
                    else:
                        job.stage_a_classification, job.stage_a_reason = pair
        return bool(inserted)

    def reject_known(self, url):
        with self.transaction():
            self.validate_write()
            from src.matching.stage_a_decisions import PROVIDER_ONLY_SOURCE
            self.execute("UPDATE job_postings SET is_relevant=? WHERE job_url=? AND source<>?",
                         (False if self.postgres else 0, canonical_url(url), PROVIDER_ONLY_SOURCE))

    def batch_state(self, slot):
        row = self.execute("SELECT state FROM notification_batches WHERE slot_key=?", (slot,)).fetchone()
        return row["state"] if row else None

    def scan_was_full(self, slot):
        return self.execute("SELECT run_id FROM scan_runs WHERE slot_key=? AND status='full' LIMIT 1", (slot,)).fetchone() is not None

    def prepare_batch(self, slot, *, origin_before=None):
        with self.transaction():
            self.execute("INSERT INTO notification_batches(slot_key,state,updated_at) VALUES (?,'pending',?) ON CONFLICT(slot_key) DO NOTHING", (slot, now()))
            row = self.execute("SELECT state,message,prepared_at FROM notification_batches WHERE slot_key=?" +
                               (" FOR UPDATE" if self.postgres else ""), (slot,)).fetchone()
            if row["state"] not in {"pending", "failed"}:
                return []
            if row["prepared_at"] is None:
                # Claim pending discoveries across failed/partial earlier scans;
                # origin_slot remains unchanged for auditability. Frozen batches
                # never acquire new jobs after a send attempt.
                rows = self.execute("SELECT job_id FROM notification_outbox WHERE batch_slot IS NULL" +
                    (" AND origin_slot<=?" if origin_before else "") +
                    (" FOR UPDATE SKIP LOCKED" if self.postgres else ""),
                    (origin_before,) if origin_before else ()).fetchall()
                for item in rows:
                    self.execute("UPDATE notification_outbox SET batch_slot=? WHERE job_id=? AND batch_slot IS NULL", (slot, item["job_id"]))
                self.execute("UPDATE notification_batches SET prepared_at=? WHERE slot_key=?", (now(), slot))
            rows = self.execute("SELECT o.snapshot,j.status AS current_status FROM notification_outbox o JOIN job_postings j ON j.id=o.job_id "
                                "WHERE o.batch_slot=? AND j.status<>'ignored' ORDER BY o.job_id", (slot,)).fetchall()
        jobs = []
        for row in rows:
            payload = json.loads(row["snapshot"])
            payload['status'] = row['current_status']
            payload["discovered_at"] = datetime.fromisoformat(payload["discovered_at"])
            jobs.append(JobPosting(**payload))
        return jobs

    def pending_batches(self):
        return [row["slot_key"] for row in self.execute("SELECT slot_key FROM notification_batches WHERE state IN ('pending','failed') ORDER BY updated_at").fetchall()]

    def dismissed_batch_urls(self, slot):
        return [row['job_url'] for row in self.execute(
            "SELECT j.job_url FROM notification_outbox o JOIN job_postings j ON j.id=o.job_id "
            "WHERE o.batch_slot=? AND j.status='ignored'", (slot,)).fetchall()]

    def freeze_message(self, slot, message, *, previous_message=None):
        with self.transaction():
            # Only definitely unsent batches may be recomposed after a dismissal.
            # Membership, delivery state and sent/uncertain messages stay intact.
            self.execute("UPDATE notification_batches SET message=? WHERE slot_key=? "
                         + ("AND message=? " if previous_message is not None else "AND message IS NULL ")
                         + "AND state IN ('pending','failed')",
                         (message, slot, previous_message) if previous_message is not None else (message, slot))
        return self.execute("SELECT message FROM notification_batches WHERE slot_key=?", (slot,)).fetchone()["message"]

    def begin_send(self, slot):
        with self.transaction():
            row = self.execute("UPDATE notification_batches SET state='sending',updated_at=? WHERE slot_key=? AND state IN ('pending','failed') AND message IS NOT NULL RETURNING slot_key", (now(), slot)).fetchone()
        return bool(row)

    def finish_send(self, slot, state, error_type=""):
        if state not in {"sent", "failed", "uncertain"}:
            raise ValueError("Invalid delivery result")
        with self.transaction():
            self.execute("UPDATE notification_batches SET state=?,updated_at=?,error_type=? WHERE slot_key=? AND state='sending'", (state, now(), error_type[:80], slot))
