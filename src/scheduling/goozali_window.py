"""Bounded, feature-off scheduled provider pass, after the ordinary scanner."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import multiprocessing
import os
import time
from urllib.error import HTTPError

from src.matching.stage_a_decisions import enabled as stage_a_enabled
from src.notifications.goozali import FLAG, _read, fetch_goozali
from src.notifications.goozali_scope import PROVIDER_SCOPE
from src.notifications.provider_job_identity import PRIORITY_WORKDAY_COMPANIES, canonical_provider_company
from src.resume.safe_profile import load_safe_profile_json
from src.scrapers.budgeted_scan import stop_worker
from src.storage.provider_discovery import ingest_provider_company
from src.storage.provider_quota import ProviderLedger, ProviderStop

MAX_PASS_SECONDS = 300
_HEADERS = ("X-Goozali-Plan", "X-Goozali-Calls-Today", "X-Goozali-Daily-Limit",
            "X-RateLimit-Remaining", "Retry-After")


def provider_enabled():
    return os.getenv(FLAG) == "1" and stage_a_enabled()


def _http_worker(url, timeout, pipe):
    # Per-request subprocess supplies a hard wall-clock bound for hostile or
    # slow responses (socket timeout alone is not a total response deadline).
    if os.name != "nt":
        os.setsid()
    try:
        key = os.getenv("GOOZALI_API_KEY", "")
        payload, headers = _read(url, key, timeout)
        pipe.send(("ok", payload, {name: headers.get(name) for name in _HEADERS}))
    except HTTPError as exc:
        pipe.send(("http", exc.code, {"Retry-After": exc.headers.get("Retry-After") if exc.headers else None}))
        exc.close()
    except Exception:
        pipe.send(("error",))
    finally:
        pipe.close()


def _bounded_http(url, key, timeout, *, cancelled, deadline, monotonic=time.monotonic):
    # Never serialize the key into a child argv or result. Only the configured
    # API origin/paths from fetch_goozali reach this private worker.
    del key
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_http_worker, args=(url, timeout, child))
    try:
        process.start()
        child.close()
        until = min(deadline, monotonic() + timeout + 1)
        while monotonic() < until and not cancelled():
            if parent.poll(min(0.1, max(0, until - monotonic()))):
                try:
                    result = parent.recv()
                except EOFError:
                    break
                if result[0] == "ok":
                    return result[1], result[2]
                if result[0] == "http":
                    raise HTTPError(url, result[1], "provider error", result[2], None)
                raise OSError("Provider request failed")
            if not process.is_alive():
                break
        raise TimeoutError("Provider request timed out")
    finally:
        if process.pid is not None:
            stop_worker(process)
            process.join(timeout=2)
        parent.close()
        child.close()


def _ordered_scope():
    names = tuple(PROVIDER_SCOPE)
    canonicals = tuple(canonical_provider_company(label) for label in names)
    if len(set(canonicals)) != len(names) or None in canonicals:
        raise ValueError("Provider scope has conflicting canonical employer identities")
    return tuple(sorted(names, key=lambda label: canonical_provider_company(label) not in PRIORITY_WORKDAY_COMPANIES))


def run_provider_window(store, run_id, slot, *, seconds, cancelled,
                        profile=None, transport=None, monotonic=time.monotonic, sleep=time.sleep):
    """One regular-window pass; no additional window, standalone mail or closure.

    The owner/metric quota ledger claims before calls. Exact company queries
    avoid the observed broad pagination drift. Only complete company snapshots
    enter the existing transactional outbox. All failures are separately
    recorded, never included as a direct company success.
    """
    if not provider_enabled():
        return None
    scope = _ordered_scope()
    ledger = ProviderLedger.claim(store, run_id, slot, len(scope))
    if ledger is None:
        return None
    if seconds < 15:
        return ledger.finish("deferred_budget")
    if profile is None:
        encoded = os.getenv("CANDIDATE_PROFILE_JSON", "").strip()
        if not encoded:
            return ledger.finish("profile_unavailable")
        try:
            profile = load_safe_profile_json(encoded).to_resume_profile()
        except (ValueError, TypeError):
            return ledger.finish("profile_unavailable")
    until = monotonic() + min(MAX_PASS_SECONDS, seconds)

    def stopping():
        return cancelled() or monotonic() >= until

    def bounded(url, key, timeout):
        if stopping():
            raise ProviderStop("window_budget")
        delay = ledger.next_delay()
        if delay:
            if monotonic() + delay >= until:
                raise ProviderStop("window_budget")
            sleep(delay)
        if stopping():
            raise ProviderStop("window_budget")
        ledger.reserve()
        remaining = min(timeout, max(0.1, until - monotonic()))
        if transport is None:
            payload, headers = _bounded_http(url, key, remaining, cancelled=stopping,
                                             deadline=until, monotonic=monotonic)
        else:
            payload, headers = transport(url, key, remaining)
        raw = headers.get("X-Goozali-Calls-Today")
        if isinstance(raw, str) and raw.isdecimal():
            ledger.observe_calls(int(raw))
        return payload, headers

    for index, company in enumerate(scope):
        if stopping():
            return ledger.finish("partial_budget")
        available = ledger.remaining_calls()
        if available <= 0:
            return ledger.finish("partial_quota")
        # Reserve at least a first page for each company not yet tried,
        # avoiding one large employer starving the remainder. If external
        # quota is already depleted, honest partial results are inevitable.
        max_pages = min(40, max(1, available - (len(scope) - index - 1)))
        try:
            batch = fetch_goozali(company=company, max_pages=max_pages,
                                  transport=bounded, sleep=sleep)
        except ProviderStop as error:
            ledger.company_result(company, str(error), 0, {})
            return ledger.finish("partial_" + str(error))
        stop_reason = batch.stop_after_snapshot or batch.state
        if stop_reason == "quota_exhausted":
            # Advertised daily cap can be below the subscribed limit. Hold
            # until the UTC reset even if the local 450-call budget remains.
            now = store.clock().astimezone(timezone.utc)
            reset = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            ledger.cooldown(int((reset - now).total_seconds()) + 1)
        if stop_reason in {"rate_limited", "minute_budget_exhausted", "unavailable"}:
            # The API's documented Retry-After is seconds. Persist across
            # subsequent windows; never retry in this pass.
            ledger.cooldown(batch.retry_after_seconds)
        if batch.state == "complete":
            counts = ingest_provider_company(store, slot, batch, profile, store.clock(), cancelled=stopping)
            state = "incomplete_ingestion" if counts.get("deferred") else "complete"
            ledger.company_result(company, state, len(batch.hints), counts)
        else:
            ledger.company_result(company, batch.state, 0, {})
        if batch.stop_after_snapshot:
            return ledger.finish("complete" if ledger.state["completed"] == len(scope)
                                 else "partial_" + batch.stop_after_snapshot)
        if batch.state in {"missing_or_invalid_key", "invalid_key", "plus_required", "disabled",
                           "rate_limited", "minute_budget_exhausted", "quota_exhausted", "unavailable",
                           "invalid_or_unavailable", "missing_scope", "outside_scope"}:
            return ledger.finish("partial_" + batch.state)
    return ledger.finish("complete" if ledger.state["completed"] == len(scope) else "partial")
