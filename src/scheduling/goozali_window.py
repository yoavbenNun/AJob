"""Bounded, feature-off scheduled provider pass, after the ordinary scanner."""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import multiprocessing
import os
import time
from urllib.error import HTTPError

from src.matching.stage_a_decisions import enabled as stage_a_enabled
from src.matching.goozali_provider_review import provider_detail_worthy
from src.notifications.goozali import FLAG, _read, fetch_goozali, fetch_goozali_detail
from src.notifications.goozali_scope import PROVIDER_SCOPE
from src.notifications.provider_job_identity import PRIORITY_WORKDAY_COMPANIES, canonical_provider_company, trusted_provider_job_identity
from src.resume.safe_profile import load_safe_profile_json
from src.scrapers.budgeted_scan import stop_worker
from src.storage.provider_discovery import ingest_provider_company, _claim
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


_STOP_STATES = {"missing_or_invalid_key", "invalid_key", "plus_required", "disabled",
                "rate_limited", "minute_budget_exhausted", "quota_exhausted", "unavailable",
                "invalid_or_unavailable", "missing_scope", "outside_scope"}


def _apply_cooldown(ledger, stop, retry):
    if stop == "quota_exhausted":
        now = ledger.store.clock().astimezone(timezone.utc)
        reset = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        ledger.cooldown(int((reset - now).total_seconds()) + 1)
    elif stop in {"rate_limited", "minute_budget_exhausted", "unavailable"}:
        ledger.cooldown(retry)


def enrich_company_snapshot(batch, *, transport, can_call, stopping, stop=None):
    """Never persist list snippets; enrich only stable in-scope student identities.

    Return validated full detail hints, counts and optional account-wide stop.
    If a listing carries conflicting versions of the same official identity,
    do not choose one claim just because it qualifies.
    """
    counts = Counter()
    chosen = {}
    conflicts = set()
    for hint in batch.hints:
        identity = trusted_provider_job_identity(hint.company, hint.apply_url)
        if identity is None:
            counts["unverified_identity"] += 1
            continue
        existing = chosen.get(identity.key)
        if existing is not None and _claim(existing) != _claim(hint):
            conflicts.add(identity.key)
        elif existing is not None:
            counts["duplicate_provider_claim"] += 1
        else:
            chosen[identity.key] = hint
    counts["conflicting_claims"] += len(conflicts)
    eligible = [hint for key, hint in chosen.items() if key not in conflicts
                and provider_detail_worthy(hint, resolve_identity=trusted_provider_job_identity)]
    counts["detail_candidates"] += len(eligible)
    counts["prefilter_excluded"] += len(chosen) - len(conflicts) - len(eligible)
    enriched = []
    for index, hint in enumerate(eligible):
        if stop or stopping() or not can_call():
            counts["detail_deferred"] += len(eligible) - index
            break
        try:
            result = fetch_goozali_detail(hint, transport=transport)
        except ProviderStop as error:
            stop = str(error)
            counts["detail_deferred"] += len(eligible) - index
            break
        counts["detail_requests"] += 1
        if result.state == "complete":
            enriched.append(result.hint)
            counts["detail_complete"] += 1
        else:
            counts["detail_" + result.state] += 1
        reason = result.stop_after_snapshot or result.state
        if reason in _STOP_STATES:
            stop = reason
            counts["detail_deferred"] += len(eligible) - index - 1
            return replace(batch, hints=tuple(enriched)), {k: v for k, v in counts.items() if v}, stop, result.retry_after_seconds
    return replace(batch, hints=tuple(enriched)), {k: v for k, v in counts.items() if v}, stop, None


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
        _apply_cooldown(ledger, stop_reason, batch.retry_after_seconds)
        if batch.state == "complete":
            # Reserve at least one listing call per unvisited employer. Every
            # detail request reuses the same durable lease/quota transport.
            remaining_companies = len(scope) - index - 1
            detailed, detail_counts, detail_stop, detail_retry = enrich_company_snapshot(
                batch, transport=bounded, stopping=stopping,
                can_call=lambda: ledger.remaining_calls() > remaining_companies,
                stop=batch.stop_after_snapshot)
            counts = Counter(detail_counts)
            counts.update(ingest_provider_company(store, slot, detailed, profile, store.clock(), cancelled=stopping))
            state = "incomplete_ingestion" if counts.get("deferred") else "complete"
            ledger.company_result(company, state, len(batch.hints), dict(counts))
            if detail_stop:
                _apply_cooldown(ledger, detail_stop, detail_retry)
                # Even a complete listing snapshot is not a completed
                # enrichment pass when eligible details were deferred.
                return ledger.finish("partial_" + detail_stop)
        else:
            ledger.company_result(company, batch.state, 0, {})
        if batch.state in _STOP_STATES:
            return ledger.finish("partial_" + batch.state)
    counts = ledger.state["counts"]
    incomplete_details = any(name.startswith("detail_") and name not in {
        "detail_candidates", "detail_requests", "detail_complete", "detail_closed", "detail_not_found",
        "detail_identity_or_claim_changed"} and amount for name, amount in counts.items())
    if ledger.state["completed"] == len(scope) and incomplete_details:
        return ledger.finish("partial_enrichment")
    return ledger.finish("complete" if ledger.state["completed"] == len(scope) else "partial")
