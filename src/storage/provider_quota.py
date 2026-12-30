"""Account-wide quota/cooldown checkpoints in existing scan metric JSON.

No new tables, permissions, or pseudo direct sources. A provider pass claims
one real metric of its owned scheduled run and is never restarted in a slot.
Counters are durable reservations (crash before response still consumes one).
"""
from copy import deepcopy
from datetime import timedelta, timezone
import json

METRIC_KEY = "goozali_provider"
PER_PASS_CALLS = 130
PER_DAY_CALLS = 450
SERVER_CEILING = 480
MIN_INTERVAL = 1.1


class ProviderStop(RuntimeError):
    pass


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


def _date(clock):
    return clock().astimezone(timezone.utc).date().isoformat()


def _time(value):
    from datetime import datetime
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Invalid provider checkpoint time")
    return parsed


def _report(row):
    if row is None:
        return None
    report = json.loads(row["metrics"]).get(METRIC_KEY)
    if not isinstance(report, dict) or report.get("version") != 1:
        raise ValueError("Invalid provider checkpoint")
    return report


def provider_report_for_slot(store, slot):
    """Separate provider report, never a direct coverage classification."""
    row = store.execute(
        "SELECT m.metrics,r.status AS run_status FROM scan_source_metrics m JOIN scan_runs r ON r.run_id=m.run_id "
        "WHERE r.slot_key=? AND m.metrics LIKE ? ORDER BY r.started_at DESC LIMIT 1",
        (slot, '%"goozali_provider"%'),
    ).fetchone()
    return _public_report(row)


def provider_reports(store):
    """Compute provider metadata once for a multi-window report."""
    rows = store.execute(
        "SELECT r.slot_key,m.metrics,r.status AS run_status FROM scan_source_metrics m JOIN scan_runs r ON r.run_id=m.run_id "
        "WHERE m.metrics LIKE ? ORDER BY r.started_at DESC",
        ('%"goozali_provider"%',),
    ).fetchall()
    reports = {}
    for row in rows:
        if row["slot_key"] not in reports:
            reports[row["slot_key"]] = _public_report(row)
    return reports


def _public_report(row):
    report = _report(row)
    if report is None:
        return None
    if report["state"] == "running" and row["run_status"] != "running":
        report["state"] = "interrupted"
    return {key: report[key] for key in (
        "state", "expected", "attempted", "completed", "partial", "provider_candidates",
        "counts", "companies", "pass_calls", "day_reserved", "server_calls_floor",
        "retry_not_before",
    )}


class ProviderLedger:
    def __init__(self, store, slot, run_id, company, record):
        self.store, self.slot, self.run_id, self.carrier = store, slot, run_id, company
        self.state = record

    @classmethod
    def claim(cls, store, run_id, slot, expected):
        if store.scan_owner != (slot, run_id):
            raise ProviderStop("ownership")
        with store.transaction():
            store.validate_write()
            # Claim once per scheduled slot, not again on direct retry or when
            # a previously prepared/attempted notification exists.
            if provider_report_for_slot(store, slot) is not None:
                return None
            batch = store.execute(
                "SELECT state,prepared_at FROM notification_batches WHERE slot_key=?",
                (slot,),
            ).fetchone()
            if batch is not None and (batch["state"] != "pending" or batch["prepared_at"] is not None):
                return None
            carrier = store.execute(
                "SELECT company,metrics FROM scan_source_metrics WHERE run_id=? ORDER BY company LIMIT 1",
                (run_id,),
            ).fetchone()
            if not carrier:
                # Do not create a synthetic company solely to host this JSON.
                return None
            latest = store.execute(
                "SELECT m.metrics FROM scan_source_metrics m JOIN scan_runs r ON r.run_id=m.run_id "
                "WHERE m.metrics LIKE ? ORDER BY r.started_at DESC LIMIT 1",
                ('%"goozali_provider"%',),
            ).fetchone()
            prior = _report(latest) or {}
            today = _date(store.clock)
            same_day = prior.get("utc_day") == today
            state = dict(version=1, state="running", utc_day=today, expected=expected,
                         attempted=0, completed=0, partial=0, provider_candidates=0,
                         counts={}, companies={}, pass_calls=0, day_reserved=prior.get("day_reserved", 0) if same_day else 0,
                         server_calls_floor=prior.get("server_calls_floor", 0) if same_day else 0,
                         last_request_at=prior.get("last_request_at"), retry_not_before=prior.get("retry_not_before"))
            if not all(type(state[key]) is int and 0 <= state[key] <= 500 for key in ("day_reserved", "server_calls_floor")):
                raise ValueError("Invalid provider account reservation")
            obj = cls(store, slot, run_id, carrier["company"], state)
            obj._write_metric()
        return obj

    def _write_metric(self):
        row = self.store.execute("SELECT metrics FROM scan_source_metrics WHERE run_id=? AND company=?",
                                 (self.run_id, self.carrier)).fetchone()
        if row is None:
            raise ProviderStop("metric_missing")
        data = json.loads(row["metrics"])
        data[METRIC_KEY] = self.state
        result = self.store.execute("UPDATE scan_source_metrics SET metrics=? WHERE run_id=? AND company=?",
                                    (json.dumps(data), self.run_id, self.carrier))
        if result.rowcount != 1:
            raise ProviderStop("metric_missing")

    def _save(self):
        with self.store.transaction():
            self.store.validate_write()
            if self.store.scan_owner != (self.slot, self.run_id):
                raise ProviderStop("ownership")
            self._write_metric()

    def next_delay(self):
        now = self.store.clock()
        retry = _time(self.state["retry_not_before"])
        if retry is not None and retry > now:
            raise ProviderStop("cooldown")
        last = _time(self.state["last_request_at"])
        return max(0.0, (last + timedelta(seconds=MIN_INTERVAL) - now).total_seconds()) if last else 0.0

    def remaining_calls(self):
        if self.state["utc_day"] != _date(self.store.clock):
            return 0
        return max(0, min(PER_PASS_CALLS - self.state["pass_calls"],
                          PER_DAY_CALLS - self.state["day_reserved"],
                          SERVER_CEILING - self.state["server_calls_floor"]))

    def reserve(self):
        if self.remaining_calls() <= 0:
            raise ProviderStop("quota")
        if self.next_delay() > 0.05:
            raise ProviderStop("minute_spacing")
        # Reserving before the network call means crash/timeout cannot reclaim
        # a consumed account call. A successful response reconciles a floor.
        self.state["pass_calls"] += 1
        self.state["day_reserved"] += 1
        self.state["server_calls_floor"] += 1
        self.state["last_request_at"] = _stamp(self.store.clock())
        self._save()

    def observe_calls(self, value):
        if type(value) is int and 0 <= value <= 500:
            self.state["server_calls_floor"] = max(self.state["server_calls_floor"], value)
            self._save()

    def cooldown(self, seconds):
        if type(seconds) is not int or seconds < 0:
            seconds = 60
        prior = _time(self.state["retry_not_before"])
        candidate = self.store.clock() + timedelta(seconds=max(60, seconds))
        self.state["retry_not_before"] = _stamp(max(prior, candidate) if prior else candidate)
        self._save()

    def company_result(self, company, state, candidates, counts):
        if company in self.state["companies"]:
            raise ProviderStop("replayed_company")
        self.state["attempted"] += 1
        self.state["completed"] += int(state == "complete")
        self.state["partial"] += int(state != "complete")
        self.state["provider_candidates"] += candidates
        self.state["companies"][company] = dict(state=state, candidates=candidates, counts=counts)
        for name, value in counts.items():
            self.state["counts"][name] = self.state["counts"].get(name, 0) + value
        self._save()

    def finish(self, state):
        self.state["state"] = state
        self._save()
        return deepcopy(self.state)
