"""Bounded scheduled windows and fenced notification leases on the existing DB."""
from datetime import datetime, timedelta, timezone
import json
import uuid

from src.scrapers.workday_http import WORKDAY_RATE_LIMIT_MAX_SECONDS
from src.scheduling.israel_schedule import ISRAEL_TIMEZONE
from src.storage.scan_store import ScanStore


_WORKDAY_FALLBACK_SECONDS = (30 * 60, 2 * 3600, 6 * 3600)


def utcnow():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.astimezone(timezone.utc).isoformat()


def expected_windows(reference, days=1):
    if reference.tzinfo is None:
        raise ValueError('A timezone-aware clock is required')
    today = reference.astimezone(ISRAEL_TIMEZONE).date()
    for offset in reversed(range(days)):
        day = today - timedelta(days=offset)
        for hour in (8, 11, 16):
            local = datetime(day.year, day.month, day.day, hour, 17, tzinfo=ISRAEL_TIMEZONE)
            yield local.isoformat(), stamp(local), stamp(local + timedelta(hours=2))


class LeaseLost(RuntimeError):
    pass


class WindowStore(ScanStore):
    def __init__(self, repository, clock=utcnow):
        super().__init__(repository)
        self.clock = clock
        self.scan_owner = None
        self.delivery_owners = {}
        if self.postgres:
            self.execute("SELECT set_config('idle_in_transaction_session_timeout','15000',false)")

    def verify_schema(self):
        super().verify_schema()
        for table in ('scan_windows', 'delivery_leases', 'dispatcher_state'):
            self.execute(f'SELECT * FROM {table} LIMIT 0')

    def seed_windows(self):
        for slot, scheduled, deadline in expected_windows(self.clock()):
            self.execute("INSERT INTO scan_windows(slot_key,scheduled_at,deadline_at) VALUES (?,?,?) ON CONFLICT(slot_key) DO NOTHING", (slot, scheduled, deadline))
            # Preserve a round-1 completed scan during rollout. SMTP failures
            # must not turn an existing full scan back into scheduled work.
            full = self.execute("SELECT run_id,started_at,finished_at FROM scan_runs WHERE slot_key=? AND status='full' ORDER BY started_at DESC LIMIT 1", (slot,)).fetchone()
            if full:
                self.execute("UPDATE scan_windows SET status='full',run_id=?,started_at=?,finished_at=? WHERE slot_key=? AND status='scheduled' AND attempts=0", (full['run_id'],full['started_at'],full['finished_at'],slot))

    def _interrupt(self, row, reason):
        now = stamp(self.clock())
        jobs = self.execute('SELECT count(*) AS n FROM notification_outbox WHERE origin_slot=?', (row['slot_key'],)).fetchone()['n']
        state = 'partial' if jobs or row['status'] == 'partial' else 'failed'
        self.execute('UPDATE scan_windows SET status=?,finished_at=?,lease_until=NULL,retry_at=?,error_type=? WHERE slot_key=?',
                     (state, now, stamp(self.clock() + timedelta(minutes=5)), reason, row['slot_key']))
        if row['run_id']:
            self.execute("UPDATE scan_runs SET status=?,finished_at=? WHERE run_id=? AND status='running'", (state, now, row['run_id']))
        self.execute("INSERT INTO notification_batches(slot_key,state,updated_at) VALUES (?,'pending',?) ON CONFLICT(slot_key) DO NOTHING", (row['slot_key'], now))

    def recover(self):
        now = stamp(self.clock())
        with self.transaction():
            rows = self.execute("SELECT * FROM scan_windows WHERE status!='full'" + (' FOR UPDATE SKIP LOCKED' if self.postgres else '')).fetchall()
            for row in rows:
                if row['deadline_at'] <= now:
                    if row['error_type'] not in {'WindowExpired', 'MissedWindow'}:
                        self._interrupt(row, 'WindowExpired' if row['started_at'] else 'MissedWindow')
                elif row['status'] == 'running' and row['lease_until'] <= now:
                    self._interrupt(row, 'ScanLeaseExpired')
            rows = self.execute("SELECT * FROM delivery_leases WHERE state='processing' AND lease_until<=?", (now,)).fetchall()
            for candidate in rows:
                # Every sender/recovery path locks batch then lease, in that
                # order. Recheck after locking: the sender may just have finished.
                self.execute('SELECT slot_key FROM notification_batches WHERE slot_key=?' + (' FOR UPDATE' if self.postgres else ''), (candidate['slot_key'],)).fetchone()
                row = self.execute('SELECT * FROM delivery_leases WHERE slot_key=?' + (' FOR UPDATE' if self.postgres else ''), (candidate['slot_key'],)).fetchone()
                if row['state'] != 'processing' or row['lease_until'] > now:
                    continue
                state = 'uncertain' if row['smtp_started_at'] else 'failed'
                retry = stamp(self.clock() + timedelta(minutes=5)) if state == 'failed' else None
                self.execute('UPDATE delivery_leases SET state=?,retry_at=?,error_type=? WHERE slot_key=?', (state, retry, 'DeliveryLeaseExpired', row['slot_key']))
                self.execute("UPDATE notification_batches SET state=?,updated_at=?,error_type=? WHERE slot_key=? AND state!='sent'", (state, now, 'DeliveryLeaseExpired', row['slot_key']))
            # Old round-1 sending has no trustworthy lease; never auto-replay it.
            self.execute("UPDATE notification_batches SET state='uncertain',error_type='UnownedLegacySend' WHERE state='sending' AND slot_key NOT IN (SELECT slot_key FROM delivery_leases)")

    def claim_window(self):
        now = stamp(self.clock())
        row = self.execute('SELECT * FROM scan_windows WHERE scheduled_at<=? ORDER BY scheduled_at DESC LIMIT 1', (now,)).fetchone()
        if (not row or row['status'] in {'full', 'running'} or row['deadline_at'] <= now
                or row['attempts'] >= 2 or (row['retry_at'] and row['retry_at'] > now)):
            return None
        run_id = str(uuid.uuid4())
        with self.transaction():
            # The lock protects CLAIMING only, never an entire scan. A stale
            # connected session cannot block later windows after its lease ends.
            if self.postgres and not self.execute('SELECT pg_try_advisory_xact_lock(714021887) AS acquired').fetchone()['acquired']:
                return None
            active = self.execute("SELECT slot_key FROM scan_windows WHERE status='running' AND lease_until>? AND deadline_at>? LIMIT 1", (now,now)).fetchone()
            if active:
                return None
            changed = self.execute("UPDATE scan_windows SET status='running',run_id=?,started_at=COALESCE(started_at,?),heartbeat_at=?,lease_until=?,attempts=attempts+1,error_type='' WHERE slot_key=? AND status IN ('scheduled','partial','failed') AND attempts<2 AND deadline_at>? AND (retry_at IS NULL OR retry_at<=?) RETURNING slot_key",
                (run_id, now, now, stamp(self.clock() + timedelta(minutes=2)), row['slot_key'], now, now)).fetchone()
            if not changed:
                return None
            self.execute("INSERT INTO scan_runs(run_id,slot_key,status,started_at) VALUES (?,?,'running',?)", (run_id, row['slot_key'], now))
        self.scan_owner = (row['slot_key'], run_id)
        return row['slot_key'], run_id, datetime.fromisoformat(row['deadline_at'])

    def heartbeat(self):
        if not self.scan_owner:
            return False
        slot, owner = self.scan_owner
        now = stamp(self.clock())
        row = self.execute("UPDATE scan_windows SET heartbeat_at=?,lease_until=? WHERE slot_key=? AND run_id=? AND status='running' AND lease_until>? AND deadline_at>? RETURNING slot_key",
            (now, stamp(self.clock() + timedelta(minutes=2)), slot, owner, now, now)).fetchone()
        return bool(row)

    def validate_write(self):
        if self.scan_owner:
            slot, owner = self.scan_owner
            row = self.execute('SELECT status,run_id,lease_until,deadline_at FROM scan_windows WHERE slot_key=?' + (' FOR UPDATE' if self.postgres else ''), (slot,)).fetchone()
            now = stamp(self.clock())
            if not row or row['status'] != 'running' or row['run_id'] != owner or min(row['lease_until'], row['deadline_at']) <= now:
                raise LeaseLost('Scan ownership expired')

    def record_metrics(self, run_id, company, metrics):
        details = metrics.get('failure_details', {})
        delay = details.get('workday_retry_seconds')
        if details.get('http_status') == 429 and type(delay) is int and 0 < delay <= WORKDAY_RATE_LIMIT_MAX_SECONDS:
            now = self.clock()
            if details.get('workday_retry_hint') is False:
                # Ignore deferred wakes: only a real success or a real response
                # can change the outcome from the last probe of this company.
                rows = self.execute(
                    'SELECT m.metrics FROM scan_source_metrics m JOIN scan_runs r ON r.run_id=m.run_id '
                    'WHERE m.company=? AND m.run_id<>? AND r.started_at>=? ORDER BY r.started_at DESC',
                    (company, run_id, stamp(now - timedelta(hours=24))),
                )
                step = 0
                for row in rows:
                    prior = json.loads(row['metrics'])
                    if prior.get('error_type') == 'WorkdayRateLimitCooldown':
                        continue
                    prev = prior.get('workday_fallback_step')
                    if type(prev) is int and 0 <= prev < len(_WORKDAY_FALLBACK_SECONDS):
                        step = min(prev + 1, len(_WORKDAY_FALLBACK_SECONDS) - 1)
                    break
                delay = max(delay, _WORKDAY_FALLBACK_SECONDS[step])
                metrics = dict(metrics, workday_fallback_step=step)
            metrics = dict(metrics, workday_retry_not_before=stamp(now + timedelta(seconds=delay)))
        delay = details.get('qualcomm_retry_seconds')
        if company == 'Qualcomm' and details.get('http_status') == 429 and type(delay) is int and delay >= 0:
            # Honor all valid server hints without shortening long delays.
            try:
                until = self.clock() + timedelta(seconds=delay)
            except OverflowError:
                until = datetime.max.replace(tzinfo=timezone.utc)
            metrics = dict(metrics, qualcomm_retry_not_before=stamp(until))
        super().record_metrics(run_id, company, metrics)

    def qualcomm_cooldowns(self):
        now = self.clock()
        until = now
        for row in self.execute("SELECT metrics FROM scan_source_metrics WHERE company=? AND metrics LIKE ?",
                                ('Qualcomm', '%"qualcomm_retry_not_before"%')):
            raw = json.loads(row['metrics']).get('qualcomm_retry_not_before')
            try:
                candidate = datetime.fromisoformat(raw)
            except (TypeError, ValueError):
                continue
            if candidate.tzinfo is not None:
                until = max(until, candidate)
        return {'Qualcomm': until} if until > now else {}

    def workday_cooldowns(self):
        now = self.clock()
        lower = stamp(now - timedelta(seconds=WORKDAY_RATE_LIMIT_MAX_SECONDS, hours=2))
        sql = ("SELECT m.company,m.metrics FROM scan_source_metrics m JOIN scan_runs r ON r.run_id=m.run_id "
               "WHERE r.started_at>=? AND m.metrics LIKE ?")
        cooldowns = {}
        for row in self.execute(sql, (lower, '%"workday_retry_not_before"%')):
            raw = json.loads(row['metrics']).get('workday_retry_not_before')
            try:
                until = datetime.fromisoformat(raw)
            except (TypeError, ValueError):
                continue
            if until.tzinfo is not None and until > now:
                company = row['company']
                cooldowns[company] = max(until, cooldowns.get(company, now))
        return cooldowns

    def completed_sources(self, slot):
        # Metrics are JSON text on both supported adapters.
        full = set()
        for row in self.execute('SELECT m.company,m.metrics FROM scan_source_metrics m JOIN scan_runs r ON r.run_id=m.run_id WHERE r.slot_key=?', (slot,)):
            if json.loads(row['metrics']).get('status') == 'full':
                full.add(row['company'])
        return full

    def finish_window(self, run_id, summary, enabled_names):
        slot, owner = self.scan_owner
        if owner != run_id:
            raise LeaseLost('Wrong scan owner')
        expected = set(enabled_names)
        completed = self.completed_sources(slot) & expected
        current_metrics = [
            (row['company'], json.loads(row['metrics']))
            for row in self.execute(
                'SELECT company,metrics FROM scan_source_metrics WHERE run_id=? ORDER BY company',
                (run_id,),
            )
        ]
        deferred = {name for name, metric in current_metrics
                    if metric.get('error_type') in {'WorkdayRateLimitCooldown', 'QualcommRateLimitCooldown'}}
        deferred &= expected - completed
        # Older senders deserialize persisted run summaries into a strict
        # dataclass. Keep its JSON unchanged for safe rollback, and put the
        # optional snapshot on one real metric (never create a faux source).
        coverage = {'completed': len(completed), 'expected': len(expected), 'deferred': len(deferred)}
        if expected <= completed:
            summary.status = 'full'
        elif completed and summary.status == 'failed':
            summary.status = 'partial'
        now = self.clock()
        retry_at = now + timedelta(minutes=5)
        if summary.status != 'full':
            window = self.execute('SELECT deadline_at FROM scan_windows WHERE slot_key=?', (slot,)).fetchone()
            latest_start = datetime.fromisoformat(window['deadline_at']) - timedelta(minutes=11)
            eligible = expected - completed
            waits = [until for name, until in self.workday_cooldowns().items()
                     if name in eligible and until <= latest_start]
            retry_at = max([retry_at, *waits])
            # Do not delay other incomplete sources. Only postpone this window's
            # retry when Qualcomm is its sole unfinished source and can resume
            # within the existing retry deadline.
            if eligible == {'Qualcomm'}:
                until = self.qualcomm_cooldowns().get('Qualcomm')
                if until is not None and until <= latest_start:
                    retry_at = max(retry_at, until)
        with self.transaction():
            self.validate_write()
            if current_metrics:
                name, metric = current_metrics[0]
                metric['window_source_coverage'] = coverage
                self.execute('UPDATE scan_source_metrics SET metrics=? WHERE run_id=? AND company=?',
                             (json.dumps(metric), run_id, name))
            self.execute('UPDATE scan_runs SET status=?,finished_at=?,summary=? WHERE run_id=?', (summary.status, stamp(now), json.dumps(summary.counters()), run_id))
            self.execute("UPDATE scan_windows SET status=?,finished_at=?,lease_until=NULL,retry_at=?,error_type=? WHERE slot_key=? AND run_id=?", (summary.status, stamp(now), stamp(retry_at), '' if summary.status == 'full' else 'SourceFailureOrBudget', slot, run_id))
        self.scan_owner = None
        return coverage

    def prepare_batch(self, slot):
        # An old failure summary must not consume discoveries from a later slot.
        return super().prepare_batch(slot, origin_before=slot)

    def claim_delivery(self, slot):
        now = stamp(self.clock())
        with self.transaction():
            self.execute("INSERT INTO notification_batches(slot_key,state,updated_at) VALUES (?,'pending',?) ON CONFLICT(slot_key) DO NOTHING", (slot, now))
            batch = self.execute('SELECT state FROM notification_batches WHERE slot_key=?' + (' FOR UPDATE' if self.postgres else ''), (slot,)).fetchone()
            if batch['state'] in {'sent', 'sending', 'uncertain'}:
                return False
            row = self.execute('SELECT * FROM delivery_leases WHERE slot_key=?', (slot,)).fetchone()
            if row and (row['state'] in {'processing','sent','uncertain'} or row['attempts'] >= 3 or (row['retry_at'] and row['retry_at'] > now)):
                return False
            owner = str(uuid.uuid4())
            self.execute("INSERT INTO delivery_leases(slot_key,state,owner,lease_until,attempts) VALUES (?,'processing',?,?,1) ON CONFLICT(slot_key) DO UPDATE SET state='processing',owner=excluded.owner,lease_until=excluded.lease_until,smtp_started_at=NULL,attempts=delivery_leases.attempts+1,error_type=''", (slot, owner, stamp(self.clock() + timedelta(minutes=10))))
        self.delivery_owners[slot] = owner
        return True

    def begin_send(self, slot):
        with self.transaction():
            self.execute('SELECT slot_key FROM notification_batches WHERE slot_key=?' + (' FOR UPDATE' if self.postgres else ''), (slot,)).fetchone()
            owner = self.delivery_owners.get(slot)
            row = self.execute("UPDATE delivery_leases SET smtp_started_at=? WHERE slot_key=? AND owner=? AND state='processing' AND lease_until>? RETURNING slot_key", (stamp(self.clock()), slot, owner, stamp(self.clock()))).fetchone()
            if not row:
                return False
            return bool(self.execute("UPDATE notification_batches SET state='sending',updated_at=? WHERE slot_key=? AND state IN ('pending','failed') AND message IS NOT NULL RETURNING slot_key", (stamp(self.clock()), slot)).fetchone())

    def finish_send(self, slot, state, error_type=''):
        if state not in {'sent','failed','uncertain'}:
            raise ValueError('Invalid notification result')
        with self.transaction():
            self.execute('SELECT slot_key FROM notification_batches WHERE slot_key=?' + (' FOR UPDATE' if self.postgres else ''), (slot,)).fetchone()
            owner = self.delivery_owners.get(slot)
            row = self.execute("SELECT attempts FROM delivery_leases WHERE slot_key=? AND owner=? AND state='processing'" + (' FOR UPDATE' if self.postgres else ''), (slot, owner)).fetchone()
            if not row:
                return
            retry = stamp(self.clock() + timedelta(minutes=5 * 2 ** (row['attempts'] - 1))) if state == 'failed' else None
            self.execute('UPDATE delivery_leases SET state=?,retry_at=?,error_type=? WHERE slot_key=? AND owner=?', (state, retry, error_type[:80], slot, owner))
            self.execute('UPDATE notification_batches SET state=?,updated_at=?,error_type=? WHERE slot_key=?', (state, stamp(self.clock()), error_type[:80], slot))

    def source_recovery_planned(self):
        if not self.scan_owner:
            return False
        slot, owner = self.scan_owner
        row = self.execute('SELECT attempts,deadline_at FROM scan_windows WHERE slot_key=? AND run_id=?',
                           (slot, owner)).fetchone()
        return bool(row and row['attempts'] < 2 and
                    datetime.fromisoformat(row['deadline_at']) > self.clock() + timedelta(minutes=16))

    @staticmethod
    def _coverage_from_metric_json(metrics):
        return json.loads(metrics).get('window_source_coverage') if metrics else None

    def coverage_for_run(self, run_id):
        row = self.execute(
            'SELECT metrics FROM scan_source_metrics WHERE run_id=? ORDER BY company LIMIT 1',
            (run_id,),
        ).fetchone()
        return self._coverage_from_metric_json(row['metrics']) if row else None

    def report(self, days=7, *, include_unresolved=False):
        from src.scheduling.outcomes import window_outcome, window_alert_scope
        rows = []
        windows = list(expected_windows(self.clock(), days))
        if include_unresolved:
            known = {slot for slot, _, _ in windows}
            # Persisted failures must not disappear at midnight or after seven
            # days. SELECT only; does not seed work or replay historical mail.
            for old in self.execute("SELECT w.slot_key,w.scheduled_at,w.deadline_at FROM scan_windows w "
                                    "LEFT JOIN notification_batches b USING(slot_key) "
                                    "WHERE w.scheduled_at<=? AND (w.status!='full' OR b.state IS NULL OR b.state!='sent') "
                                    "ORDER BY w.scheduled_at", (stamp(self.clock()),)).fetchall():
                if old['slot_key'] not in known:
                    windows.append((old['slot_key'], old['scheduled_at'], old['deadline_at']))
        for slot, scheduled, deadline in windows:
            row = self.execute(
                'SELECT w.*, (SELECT m.metrics FROM scan_source_metrics m '
                'WHERE m.run_id=w.run_id ORDER BY m.company LIMIT 1) AS first_source_metrics '
                'FROM scan_windows w WHERE w.slot_key=?', (slot,),
            ).fetchone()
            source_coverage = self._coverage_from_metric_json(row['first_source_metrics']) if row else None
            batch = self.execute('SELECT state,error_type FROM notification_batches WHERE slot_key=?', (slot,)).fetchone()
            lease = self.execute('SELECT * FROM delivery_leases WHERE slot_key=?', (slot,)).fetchone()
            jobs = self.execute('SELECT count(*) AS n FROM notification_outbox WHERE origin_slot=?', (slot,)).fetchone()['n']
            state = row['status'] if row else ('failed' if deadline <= stamp(self.clock()) else 'scheduled')
            expired_scan = bool(row and row['status'] == 'running' and row['lease_until'] <= stamp(self.clock()))
            if expired_scan:
                state = 'partial' if jobs else 'failed'
            mail = lease['state'] if lease else (batch['state'] if batch else 'pending')
            expired_delivery = bool(lease and mail == 'processing' and lease['lease_until'] <= stamp(self.clock()))
            if expired_delivery:
                mail = 'uncertain' if lease['smtp_started_at'] else 'failed'
            if mail == 'sending':
                mail = 'uncertain'
            duration = None
            if row and row['started_at']:
                end = datetime.fromisoformat(row['finished_at']) if row['finished_at'] else self.clock()
                duration = max(0, (end - datetime.fromisoformat(row['started_at'])).total_seconds())
            rows.append(dict(slot=slot, scheduled=scheduled, deadline=deadline,
                retry_at=row['retry_at'] if row else None, lease_expired=expired_scan or expired_delivery, started=row['started_at'] if row else None,
                scan=state, jobs_discovered=jobs, notification=mail, duration_seconds=duration,
                source_coverage=source_coverage,
                run_id=row['run_id'] if row else None,
                scan_attempts=row['attempts'] if row else 0,
                notification_attempts=lease['attempts'] if lease else 0,
                retry_exhausted=bool((lease and lease['attempts'] >= 3 and lease['state'] == 'failed') or (row and row['attempts'] >= 2 and state in {'failed','partial'})),
                failure_reason=('DeliveryLeaseExpired' if expired_delivery else 'ScanLeaseExpired' if expired_scan else row['error_type'] if row else 'NotObserved' if state == 'failed' else '') or (batch['error_type'] if batch else '')))
        from src.storage.provider_quota import provider_reports
        providers = provider_reports(self)
        for row in rows:
            provider = providers.get(row['slot'])
            if provider is not None:
                row['provider_discovery'] = provider
            row['outcome'] = window_outcome(row, self.clock())
            row['alert_scope'] = window_alert_scope(row, self.clock())
            row['recovery_planned'] = row['outcome'] == 'PARTIAL_RECOVERABLE'
            row['recovery_monitor_verified'] = False
        return rows
