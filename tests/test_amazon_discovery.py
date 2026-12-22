from http.client import IncompleteRead
from urllib.parse import parse_qs, urlsplit
import time
import pytest

from src.config_loader import load_companies
from src.models import JobPosting
from src.scrapers import amazon
from src.scrapers import budgeted_scan
from src.scrapers.budgeted_scan import scan_with_budgets
from src.scrapers.careers_scraper import CareersScraper
from test_scan_reliability import store


def company():
    return next(c for c in load_companies("config/companies.yaml") if c.name == "Amazon")


def row(identity, title="Software Development Student", city="Haifa", slug="software-development-student"):
    return dict(id_icims=str(identity), job_path=f"/en/jobs/{identity}/{slug}", title=title,
                city=city, country_code="ISR")


def test_amazon_queries_union_and_paginate_with_delayed_response(monkeypatch):
    calls = []

    def fetch(url, timeout):
        query = parse_qs(urlsplit(url).query)
        assert query["country"] == ["ISR"] and 0 < timeout <= 1
        term, offset = query["base_query"][0], int(query["offset"][0])
        calls.append((term, offset))
        if term == "software student":
            return dict(hits=11, jobs=[row(i) for i in range(1, 11)] if offset == 0 else [row(10558894)])
        if term == "data engineer intern":
            return dict(hits=2, jobs=[
                row(10619929, "Data Engineer Intern", "Tel Aviv", "data-engineer-intern"),
                row(10592104, "2027 Software Dev Engineer Intern", "Tel Aviv"),
            ])
        time.sleep(.02)
        return dict(hits=3, jobs=[
            row(10558894, slug="renamed?ref=example"),
            row(10592104, "2027 Software Dev Engineer Intern", "Tel Aviv"),
            row(10592105, "2027 Software Dev Engineer Intern"),
        ])

    monkeypatch.setattr(amazon, "_fetch", fetch)
    result = CareersScraper(None, timeout_ms=2000).scan_company(company())
    assert not result.error
    assert calls == [("software student", 0), ("software student", 10),
                     ("software intern", 0), ("data engineer intern", 0)]
    assert len(result.jobs) == 14
    by_id = {amazon.amazon_job_id(j.job_url): j for j in result.jobs}
    assert by_id["10619929"].title == "Data Engineer Intern"
    assert by_id["10619929"].location == "Tel Aviv, ISR"
    assert by_id["10592104"].location == "Tel Aviv, ISR"
    assert by_id["10592105"].location == "Haifa, ISR"
    assert by_id["10558894"].job_url.endswith("/software-development-student")


@pytest.mark.parametrize("failure", [TimeoutError(), IncompleteRead(b"")])
def test_partial_query_retains_previous_page_and_other_query(monkeypatch, failure):
    def fetch(url, _timeout):
        query = parse_qs(urlsplit(url).query)
        if query["base_query"] == ["data engineer intern"]:
            return dict(hits=0, jobs=[])
        if query["base_query"] == ["software intern"]:
            return dict(hits=2, jobs=[row(10592104), {**row(10592105), "id_icims": "999"}])
        if query["offset"] == ["10"]:
            raise failure
        return dict(hits=11, jobs=[row(i) for i in range(1, 11)])

    monkeypatch.setattr(amazon, "_fetch", fetch)
    result = CareersScraper(None).scan_company(company())
    assert result.error == "AmazonDiscoveryIncomplete"
    assert len(result.jobs) == 11 and not result.closure_snapshot
    assert amazon.amazon_job_id(result.jobs[-1].job_url) == "10592104"


def test_data_query_failure_keeps_software_results_and_marks_scan_partial(monkeypatch):
    def fetch(url, _timeout):
        term = parse_qs(urlsplit(url).query)["base_query"][0]
        if term == "data engineer intern":
            raise TimeoutError
        identity = 10582178 if term == "software student" else 10592104
        return dict(hits=1, jobs=[row(identity)])

    monkeypatch.setattr(amazon, "_fetch", fetch)
    result = CareersScraper(None).scan_company(company())
    assert result.error == "AmazonDiscoveryIncomplete"
    assert {amazon.amazon_job_id(job.job_url) for job in result.jobs} == {"10582178", "10592104"}


def test_data_intern_reaches_verified_worker_output(monkeypatch):
    posting = row(10619929, "Data Engineer Intern", "Tel Aviv", "data-engineer-intern")

    def fetch(url, _timeout):
        term = parse_qs(urlsplit(url).query)["base_query"][0]
        return dict(hits=1, jobs=[posting]) if term == "data engineer intern" else dict(hits=0, jobs=[])

    def enrich(_browser, job, _timeout):
        job.description = ("Design and deploy systems that process events. Build AI tooling to "
                           "automate data pipelines and maintain data quality.")
        job.requirements = "Currently enrolled in a relevant degree. Experience with Python and SQL."

    class Pipe:
        def __init__(self):
            self.events = []

        def send(self, event):
            self.events.append(event)

        def close(self):
            pass

    pipe = Pipe()
    monkeypatch.setattr(amazon, "_fetch", fetch)
    monkeypatch.setattr(budgeted_scan, "_enrich_job", enrich)
    monkeypatch.setattr(budgeted_scan.os, "setsid", lambda: None, raising=False)
    budgeted_scan.source_worker(company(), 2000, 2, True, pipe)

    [(kind, accepted, job, verified)] = [event for event in pipe.events if event[0] == "job"]
    assert accepted and verified and amazon.amazon_job_id(job.job_url) == "10619929"
    assert ("done",) in pipe.events


def _alias_worker(source, timeout, pages, headless, pipe):
    for identity in (10558894, 10592104):
        pipe.send(("job", True, JobPosting("Software Development Student", source.name, "Haifa, ISR",
                  f"https://www.amazon.jobs/en/jobs/{identity}/new-slug?ref=example", source=source.careers_url)))
    pipe.send(("error", "AmazonDiscoveryIncomplete"))
    pipe.close()


def test_partial_scan_preserves_ignored_alias_and_notification_history(store):
    source = company()
    original = JobPosting("Software Development Student", source.name, "Haifa, ISR",
                          "https://www.amazon.jobs/en/jobs/10558894/old-slug", status="ignored")
    assert store.save_discovery(original, "old")
    history = tuple(store.execute("SELECT * FROM notification_outbox WHERE job_id=?", (original.id,)).fetchone())
    for slot in ("first", "second"):
        result = scan_with_budgets([source], store, store.start_run(slot), slot, worker=_alias_worker)
        assert result.failures == 1 and result.jobs_saved == 2
        assert len(result.new_jobs) == (1 if slot == "first" else 0)
    assert len(store.known_urls()) == 2
    assert store.repository.get_by_id(original.id).status == "ignored"
    assert tuple(store.execute("SELECT * FROM notification_outbox WHERE job_id=?", (original.id,)).fetchone()) == history
    assert len(store.execute("SELECT * FROM notification_outbox").fetchall()) == 2


def _complete_row(identity=900001):
    return dict(row(identity),
                description="<p>Develop and test software in Python.</p><p>Build data services.</p>",
                basic_qualifications="Currently enrolled in a software engineering degree.<br/>"
                                     "At least two semesters remaining.",
                preferred_qualifications="Familiarity with cloud tools. R&amp;D experience.",
                description_short="Build software...")


def test_complete_amazon_detail_is_bound_to_validated_listing(monkeypatch):
    posting = _complete_row()
    monkeypatch.setattr(amazon, "_fetch", lambda _u, _t: dict(hits=1, jobs=[posting]))
    result = CareersScraper(None, timeout_ms=2000).scan_company(company())
    assert not result.error and len(result.jobs) == 1
    job = result.jobs[0]
    assert job.location == "Haifa, ISR" and amazon.amazon_job_id(job.job_url) == "900001"
    assert "Develop and test software" in job.description
    assert "Basic qualifications\nCurrently enrolled" in job.requirements
    assert "Preferred qualifications\nFamiliarity" in job.requirements
    assert "R&D experience." in job.requirements
    assert "At least two semesters remaining." in job.requirements
    assert "Build software..." not in job.description
    from src.scrapers.careers_scraper import _enrich_job
    assert _enrich_job(None, job, 1000) is None  # No browser/redirect read.


@pytest.mark.parametrize("changed", [
    {"description": None},
    {"description": "Access denied"},
    {"description": "A truncated introduction..."},
    {"basic_qualifications": None},
    {"basic_qualifications": "Page not found"},
    {"preferred_qualifications": ["invalid type"]},
    {"basic_qualifications": "x" * 6001},
])
def test_incomplete_amazon_fields_never_become_verified_detail(monkeypatch, changed):
    posting = {**_complete_row(), **changed}
    monkeypatch.setattr(amazon, "_fetch", lambda _u, _t: dict(hits=1, jobs=[posting]))
    result = CareersScraper(None, timeout_ms=2000).scan_company(company())
    assert len(result.jobs) == 1
    job = result.jobs[0]
    assert not job.description and not job.requirements
    from src.scrapers.careers_scraper import _enrich_job
    assert _enrich_job(None, job, 1000) == "JobDetailUnavailable"


def test_amazon_later_valid_duplicate_upgrades_incomplete_detail(monkeypatch):
    def fetch(url, _timeout):
        term = parse_qs(urlsplit(url).query)["base_query"][0]
        posting = _complete_row() if term == "software intern" else row(900001)
        return dict(hits=1, jobs=[posting])
    monkeypatch.setattr(amazon, "_fetch", fetch)
    result = CareersScraper(None, timeout_ms=2000).scan_company(company())
    assert not result.error and len(result.jobs) == 1
    assert "Basic qualifications" in result.jobs[0].requirements


@pytest.mark.parametrize("complete", [True, False])
def test_amazon_worker_reports_full_only_for_verified_detail(monkeypatch, complete):
    posting = _complete_row() if complete else row(900001)
    monkeypatch.setattr(amazon, "_fetch", lambda _u, _t: dict(hits=1, jobs=[posting]))
    class NoBrowser:
        def __init__(self, _headless):
            pass
        def new_page(self):
            pytest.fail("Amazon listing detail must not use generic browser navigation")
        def close(self):
            pass
    class Pipe:
        def __init__(self):
            self.events = []
        def send(self, event):
            self.events.append(event)
        def close(self):
            pass
    pipe = Pipe()
    monkeypatch.setattr(budgeted_scan, "LazyBrowser", NoBrowser)
    monkeypatch.setattr(budgeted_scan.os, "setsid", lambda: None, raising=False)
    budgeted_scan.source_worker(company(), 2000, 2, True, pipe)
    [(kind, accepted, job, verified)] = [event for event in pipe.events if event[0] == "job"]
    assert accepted and verified == complete
    if complete:
        assert ("done",) in pipe.events and "Basic qualifications" in job.requirements
    else:
        assert ("error", "JobDetailUnavailable") in pipe.events
        assert ("invalid_description",) in pipe.events
