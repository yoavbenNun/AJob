"""Wall-clock bounded source workers; only the parent writes to the database."""

from dataclasses import dataclass, field
from src.matching.stage_a_decisions import apple_formal_student_listing, enabled as stage_a_enabled

import json
import multiprocessing
import math
import os
import signal
import subprocess
import time
from urllib.parse import urlsplit

from src.filtering.job_filter import classify_job, prefilter_job, needs_google_early_evidence
from src.scrapers.amazon import amazon_job_id, amazon_url_index, supported as supports_amazon
from src.scrapers import apple, google
from src.scrapers.careers_scraper import CareersScraper, _enrich_job, workday_listing_denied
from src.scrapers.greenhouse import is_greenhouse_board
from src.scrapers.failure_diagnostics import source_failure
from src.scrapers.paused_sources import supported
from src.scrapers.official_sources import supported as supports_official_feed
from src.job_content import description_problem
from src.scrapers.workday_details import legacy_workday_url


@dataclass
class DurableSummary:
    status: str = "failed"
    companies_scanned: int = 0
    jobs_found: int = 0
    jobs_relevant: int = 0
    jobs_saved: int = 0
    failures: int = 0
    new_jobs: list = field(default_factory=list)
    metrics: list = field(default_factory=list)
    closure_snapshots: dict = field(default_factory=dict)
    source_coverage: dict | None = None

    def counters(self):
        return {key: getattr(self, key) for key in (
            "status", "companies_scanned", "jobs_found", "jobs_relevant", "jobs_saved", "failures"
        )}


class LazyBrowser:
    def __init__(self, headless):
        self.headless = headless
        self.playwright = self.browser = None

    def new_page(self):
        if self.browser is None:
            from playwright.sync_api import sync_playwright
            self.playwright = sync_playwright().start()
            self.browser = self.playwright.chromium.launch(headless=self.headless)
        return self.browser.new_page()

    def close(self):
        if self.browser:
            self.browser.close()
        if self.playwright:
            self.playwright.stop()


def rejection_category(reason):
    """Map only decisions actually made by the existing role classifier."""
    if reason in {"title describes a non-engineering role", "title describes a hardware or electrical role",
                  "title is not software-oriented", "no software-development responsibilities were found"}:
        return "role_type"
    if reason == "title contains a senior-level marker":
        return "seniority_marker"
    if reason == "no early-career evidence was found":
        return "missing_early_career_evidence"
    return "other_unknown"


def source_worker(company, timeout_ms, max_pages, headless, pipe):
    # Linux workers and Chromium descendants get a separate process group so a
    # source timeout cannot leave an orphan browser consuming the next budget.
    if os.name != "nt":
        os.setsid()
    browser = LazyBrowser(headless)
    try:
        pipe.send(("phase", "http"))
        started = time.monotonic()
        result = CareersScraper(browser, timeout_ms, max_pages).scan_company(company)
        pipe.send(("timing", "http_seconds", time.monotonic() - started))
        if getattr(result, 'collection_metrics', None):
            pipe.send(('collection', result.collection_metrics))
        # Fetch time includes HTTP, browser rendering and feed decoding. CPU
        # filtering is measured separately; no claim of pure wire-level timing.
        if result.error and not ((supports_amazon(company) or apple.supported(company)
                                  or google.supported(company) or workday_listing_denied(result)) and result.jobs):
            pipe.send(("error", "SourceFetchError", getattr(result, 'failure_details', {})))
            return
        if not result.error and getattr(result, 'closure_snapshot', None):
            pipe.send(('closure_snapshot', result.closure_snapshot))
        pipe.send(("found", len(result.jobs)))
        detail_failures = 0
        detail_blocked = workday_listing_denied(result)
        for job in result.jobs:
            invalid_detail = None
            pipe.send(("phase", "processing"))
            started = time.monotonic()
            preliminary = prefilter_job(job)
            pipe.send(("filter_decision", "preliminary", preliminary.relevant,
                       None if preliminary.relevant else rejection_category(preliminary.reason)))
            pipe.send(("timing", "processing_seconds", time.monotonic() - started))
            if preliminary.relevant:
                detail_error = None
                if not ((is_greenhouse_board(job.source) or supported(company)
                         or supports_official_feed(company)) and job.description):
                    pipe.send(("phase", "http"))
                    started = time.monotonic()
                    detail_error = 'WorkdayAccessDenied' if detail_blocked else _enrich_job(browser, job, timeout_ms)
                    detail_blocked = detail_error == 'WorkdayAccessDenied'
                    pipe.send(("timing", "http_seconds", time.monotonic() - started))
                pipe.send(("phase", "processing"))
                started = time.monotonic()
                invalid_detail = detail_error or description_problem(job.description, job.requirements)
                if invalid_detail:
                    detail_failures += 1
                    if needs_google_early_evidence(job):
                        # Do not persist or reclassify a role whose level depends
                        # on details that could not be verified.
                        continue
                    # This is a retained discovery, not a rejected job.
                    pipe.send(("invalid_description",))
                if invalid_detail:
                    accepted = True
                else:
                    decision = classify_job(job)
                    accepted = decision.relevant
                    pipe.send(("filter_decision", "detail", accepted,
                               None if accepted else rejection_category(decision.reason)))
                pipe.send(("timing", "processing_seconds", time.monotonic() - started))
            else:
                accepted = False
            pipe.send(("job", accepted, job, not invalid_detail))
        # A partially invalid Melio feed can still contain usable discoveries.
        # Deliver those events first, but leave this source retryable instead of
        # marking incomplete coverage as a successful scan.
        melio_incomplete = (
            urlsplit(company.careers_url).hostname == 'careers.meliopayments.com'
            and getattr(result, 'collection_metrics', {}).get('invalid_listing', 0) > 0
        )
        if result.error:
            pipe.send(("error", result.error, result.failure_details))
        elif melio_incomplete:
            pipe.send(('error', 'MelioIncompleteFeed'))
        else:
            pipe.send(("error", "JobDetailUnavailable") if detail_failures else ("done",))
    except Exception as error:
        pipe.send(("error", type(error).__name__, source_failure(error, 'source_worker')))
    finally:
        browser.close()
        pipe.close()


def stop_worker(process):
    if process.is_alive():
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                # Still reap the owned Python worker if tree cleanup failed.
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.join(timeout=2)
        if process.is_alive():
            process.kill()
            process.join(timeout=2)


def scan_with_budgets(companies, store, run_id, slot, *, source_seconds=300,
                      scan_seconds=3600, timeout_ms=30000, max_pages=2,
                      headless=True, worker=source_worker, cancelled=lambda: False):
    if (not math.isfinite(source_seconds) or source_seconds <= 0
            or not math.isfinite(scan_seconds) or not 0 < scan_seconds <= 3600):
        raise ValueError("Positive budgets required; total scan budget cannot exceed 60 minutes")
    enabled = [company for company in companies if company.enabled]
    summary = DurableSummary()
    started = time.monotonic()
    deadline = started + scan_seconds
    known = store.known_urls()  # one snapshot avoids thousands of no-op DB updates
    amazon_urls = amazon_url_index(known) if any(supports_amazon(company) for company in enabled) else {}
    apple_urls = apple.url_index(known) if any(apple.supported(company) for company in enabled) else {}
    google_urls = google.url_index(known) if any(google.supported(company) for company in enabled) else {}
    ctx = multiprocessing.get_context("spawn")
    completed = 0
    try:
        for company in enabled:
            if time.monotonic() >= deadline or cancelled():
                break
            summary.companies_scanned += 1
            source_started = time.monotonic()
            source_deadline = min(deadline, source_started + source_seconds)
            metrics = dict(company=company.name, http_seconds=0.0, processing_seconds=0.0,
                           db_seconds=0.0, db_calls=0, no_op_updates_avoided=0, status="failed",
                           new_jobs_saved=0, existing_jobs_seen=0, requisition_aliases_avoided=0,
                           filtering=dict(preliminary_passed=0, preliminary_rejected=0,
                                          detail_passed=0, detail_rejected=0, invalid_description_retained=0,
                                          rejected_by_reason=dict(role_type=0, seniority_marker=0,
                                              missing_early_career_evidence=0, other_unknown=0),
                                          location_rejected=None, experience_education_rejected=None,
                                          not_evaluated=["location", "candidate_experience_education"]))
            parent, child = ctx.Pipe(duplex=False)
            process = ctx.Process(target=worker, args=(company, timeout_ms, max_pages, headless, child))
            closure_snapshot = None
            phase = None
            phase_started = time.monotonic()
            try:
                process.start()
                child.close()
                while time.monotonic() < source_deadline and not cancelled():
                    if not parent.poll(min(0.1, max(0, source_deadline - time.monotonic()))):
                        if not process.is_alive():
                            break
                        continue
                    try:
                        event = parent.recv()
                    except EOFError:
                        break
                    if event[0] == "phase":
                        phase, phase_started = event[1], time.monotonic()
                    elif event[0] == "timing":
                        metrics[event[1]] += event[2]
                        phase = None
                    elif event[0] == "found":
                        summary.jobs_found += event[1]
                        metrics['discovered_unique'] = event[1]
                        metrics['empty_listing'] = event[1] == 0
                    elif event[0] == 'closure_snapshot':
                        closure_snapshot = event[1]
                    elif event[0] == 'collection':
                        metrics['collection'] = event[1]
                    elif event[0] == 'filter_decision':
                        _, stage, accepted, category = event
                        filtering = metrics['filtering']
                        filtering[stage + ('_passed' if accepted else '_rejected')] += 1
                        if not accepted:
                            filtering['rejected_by_reason'][category] += 1
                    elif event[0] == 'invalid_description':
                        metrics['filtering']['invalid_description_retained'] += 1
                    elif event[0] == "job":
                        _, accepted, job, *detail_state = event
                        detail_verified = not detail_state or detail_state[0]
                        identity = amazon_job_id(job.job_url) if supports_amazon(company) else None
                        if identity and job.job_url not in known:
                            job.job_url = amazon_urls.get(identity, job.job_url)
                        apple_identity = apple.job_id(job.job_url) if apple.supported(company) else None
                        if apple_identity and job.job_url not in known:
                            job.job_url = apple_urls.get(apple_identity, job.job_url)
                        google_identity = google.job_id(job.job_url) if google.supported(company) else None
                        if google_identity and job.job_url not in known:
                            job.job_url = google_urls.get(google_identity, job.job_url)
                        alias = legacy_workday_url(job.source, job.job_url)
                        if job.job_url not in known and alias in known:
                            job.job_url = alias
                        db_started = time.monotonic()
                        before = store.statements
                        if accepted:
                            job.is_relevant = True
                            summary.jobs_relevant += int(detail_verified)
                            before_aliases = store.requisition_aliases_avoided
                            inserted = (store.save_discovery(job, slot) if detail_verified
                                        else store.save_discovery(job, slot, detail_verified=False))
                            if inserted:
                                summary.new_jobs.append(job)
                                metrics['new_jobs_saved'] += 1
                            elif store.requisition_aliases_avoided != before_aliases:
                                metrics['requisition_aliases_avoided'] += 1
                            else:
                                metrics['existing_jobs_seen'] += 1
                            if store.requisition_aliases_avoided == before_aliases:
                                known.add(job.job_url)
                            if identity:
                                amazon_urls.setdefault(identity, job.job_url)
                            if apple_identity:
                                apple_urls.setdefault(apple_identity, job.job_url)
                            summary.jobs_saved += 1
                        elif job.job_url in known:
                            # Legacy strict rejection must not hide an official Apple
                            # student row whose details were previously unavailable.
                            if stage_a_enabled() and detail_verified and apple_formal_student_listing(job) and not description_problem(job.description, job.requirements):
                                job.is_relevant = False
                                store.save_discovery(job, slot)
                            else:
                                store.reject_known(job.job_url)
                        else:
                            metrics["no_op_updates_avoided"] += 1
                        metrics["db_seconds"] += time.monotonic() - db_started
                        metrics["db_calls"] += store.statements - before
                    elif event[0] == "done":
                        metrics["status"] = "full"
                        completed += 1
                        if closure_snapshot:
                            summary.closure_snapshots[company.name] = closure_snapshot
                        break
                    elif event[0] == "error":
                        metrics["error_type"] = event[1]
                        if len(event) > 2:
                            metrics['failure_details'] = event[2]
                        break
                else:
                    metrics["status"] = "partial"
                    metrics["error_type"] = "Cancelled" if cancelled() else "BudgetExceeded"
            finally:
                if phase:
                    metrics[phase + "_seconds"] += time.monotonic() - phase_started
                if process.pid is not None:
                    stop_worker(process)
                    process.join(timeout=2)
                child.close()
                parent.close()
                metrics["elapsed_seconds"] = time.monotonic() - source_started
                if metrics["status"] != "full":
                    summary.failures += 1
                    details = metrics.setdefault('failure_details', {})
                    details.setdefault('stage', 'source_budget' if metrics.get('error_type') == 'BudgetExceeded' else 'detail_or_worker')
                    details.setdefault('exception_type', metrics.get('error_type', 'WorkerInterrupted'))
                    details.setdefault('http_status', None)
                    details.setdefault('timeout', metrics.get('error_type') == 'BudgetExceeded')
                    details.setdefault('transient', metrics.get('error_type') in {'BudgetExceeded', 'Cancelled'})
                    details['recovery_planned'] = (store.source_recovery_planned()
                                                  if hasattr(store, 'source_recovery_planned') else False)
                    details['recovery_monitor_verified'] = False
                summary.metrics.append(metrics)
                store.record_metrics(run_id, company.name, metrics)
                print(json.dumps({"event": "source_metrics", **metrics}), flush=True)
    except KeyboardInterrupt:
        summary.failures += 1
    summary.status = ("full" if completed == len(enabled) else
                      "partial" if completed or summary.jobs_saved else "failed")
    # Reuse only successful unfiltered snapshots. The maintenance budget is
    # inside the existing scan deadline; no network and no additional workers.
    from src.storage.closure_review import report_after_scan
    report_after_scan(store, summary, seconds=max(0, deadline - time.monotonic()), cancelled=cancelled)
    return summary
