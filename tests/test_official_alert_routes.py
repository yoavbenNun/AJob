"""Synthetic held-route tests: no employer requests, no production database."""
from datetime import datetime, timezone
import json
from urllib.parse import urlsplit

import pytest

from src.models import Company, ResumeProfile
from src.notifications.official_alert_dispatch import run
from src.notifications.official_alert_routes import resolve_held_target, verify_held_detail
from src.notifications.verified_alert_promotion import promote_verified_alert
from test_verified_alert_promotion import storage  # noqa: F401

NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)
ALTERA = "https://altera.wd1.myworkdayjobs.com/en-US/altera/job/Haifa/Student_R1234"
GE_WD = "https://gehc.wd5.myworkdayjobs.com/en-US/GEHC_ExternalSite/job/Haifa/Student_R1234"
GE = "https://careers.gehealthcare.com/global/en/job/R1234567/Student"
KALTURA = "https://jobs.smartrecruiters.com/KalturaInc/123456789012345-student"
SERVICENOW = "https://jobs.smartrecruiters.com/ServiceNow/123456789012345-student"
PROFILE = ResumeProfile("<memory>", "Example Student", "Israel", "", "", ("Python",),
                        "Currently studying for a B.Sc. in Software Engineering.", "", "", "", "")
DESC = ("Develop and maintain synthetic software applications, document engineering work, "
        "assist the team with testing and code review, and build and improve reliable Python services. "
        "Collaborate on technical experiments and software engineering tasks.")
REQ = "Currently enrolled in a Software Engineering degree. Available 20 hours per week."


@pytest.mark.parametrize("url,company", [(ALTERA, "Altera"), (GE_WD, "GE HealthCare"),
    (GE, "GE HealthCare"), (KALTURA, "Kaltura"), (SERVICENOW, "ServiceNow")])
def test_exact_held_routes_never_open_network_or_repository(monkeypatch, url, company):
    target = resolve_held_target(url)
    assert target.company == company
    monkeypatch.setenv("AJOB_VERIFIED_ALERT_PROMOTION", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    def unexpected(*args, **kwargs):
        pytest.fail("Permission held must prevent all external effects")
    configured = [Company(company, url.split("/job/")[0])]
    for write in (False, True):
        assert run(url, write=write, companies=configured, fetch=unexpected,
                   repository_factory=unexpected) == {"result": "permission_held"}


@pytest.mark.parametrize("url", [
    ALTERA.replace("/altera/", "/other/"),
    GE_WD.replace("GEHC_ExternalSite", "Other"),
    GE.replace("/global/en/", "/other/en/"),
    KALTURA.replace("KalturaInc", "OtherCompany"),
    SERVICENOW + "?tracking=synthetic",
    ALTERA.replace("/Haifa/", "/../"),
    GE.replace("https://", "https://x@"),
    KALTURA.replace("jobs.smartrecruiters.com", "jobs.smartrecruiters.com:443"),
])
def test_reject_wrong_tenant_and_malformed_routes(url):
    with pytest.raises(ValueError):
        resolve_held_target(url)


def payload(target, **changes):
    return {"jobPostingInfo": {"canApply": True, "title": "Software Engineering Student",
        "jobReqId": "R1234", "externalUrl": target.public, "location": "Haifa, Israel",
        "jobDescription": DESC + "\nQualifications: " + REQ, **changes}}


@pytest.mark.parametrize("url", [ALTERA, GE_WD])
def test_exact_active_workday_verified_synthetic(url):
    target = resolve_held_target(url)
    assert "/wday/cxs/" in target.detail
    result = verify_held_detail(target, target.detail, payload(target), now=NOW)
    assert result.company == target.company and result.requisition_id == "R1234"
    assert REQ in result.requirements


@pytest.mark.parametrize("changes", [{"canApply": False}, {"canApply": None},
    {"jobReqId": "R9999"}, {"externalUrl": GE_WD}, {"location": "Munich, Germany"},
    {"jobDescription": DESC}, {"jobDescription": "Access denied"},
    {"endDate": "2020-01-01"}, {"additionalLocations": ["3 Locations"]}])
def test_workday_invalid_closed_or_foreign_detail(changes):
    target = resolve_held_target(ALTERA)
    with pytest.raises(ValueError):
        verify_held_detail(target, target.detail, payload(target, **changes), now=NOW)


def jsonld(target, **changes):
    return {"@type": "JobPosting", "identifier": {"value": target.requisition},
            "url": target.public, "hiringOrganization": {"name": target.company},
            "title": "Software Engineering Student", "description": DESC,
            "qualifications": REQ, "validThrough": "2027-01-01",
            "employmentType": "PART_TIME",
            "jobLocation": {"address": {"addressCountry": "IL", "addressLocality": "Haifa"}},
            **changes}


def html(data):
    return '<script type="application/ld+json">' + json.dumps(data) + "</script>"


@pytest.mark.parametrize("url", [GE, KALTURA, SERVICENOW])
def test_unique_active_structured_detail(url):
    target = resolve_held_target(url)
    result = verify_held_detail(target, target.detail, html(jsonld(target)), now=NOW)
    assert result.company == target.company and result.canonical_job_url == url
    assert REQ in result.requirements


@pytest.mark.parametrize("changes", [
    {"identifier": {"value": "999999999999999"}}, {"url": GE},
    {"hiringOrganization": {"name": "Other employer"}}, {"validThrough": "2020-01-01"},
    {"validThrough": None}, {"jobStatus": "closed"}, {"qualifications": None},
    {"jobLocation": {"address": {"addressCountry": "US", "addressLocality": "Haifa"}}},
    {"jobLocation": {"address": {"addressLocality": "Haifa"}}},
])
def test_structured_detail_fails_closed(changes):
    target = resolve_held_target(KALTURA)
    with pytest.raises(ValueError):
        verify_held_detail(target, target.detail, html(jsonld(target, **changes)), now=NOW)


def test_multiple_postings_redirect_and_page_bound():
    target = resolve_held_target(KALTURA)
    for body, final in [(html([jsonld(target), jsonld(target)]), target.detail),
                        (html(jsonld(target)).replace('{"@type":', '{"url":"duplicate","@type":'), target.detail),
                        (html(jsonld(target)), GE), ("a" * 1_500_001, target.detail)]:
        with pytest.raises(ValueError):
            verify_held_detail(target, final, body, now=NOW)


@pytest.mark.parametrize("changes,expected", [
    ({}, "inserted"), ({"title": "Senior Software Engineer"}, "excluded"),
    ({"employmentType": "FULL_TIME"}, "excluded"),
])
def test_synthetic_held_verified_output_uses_shared_scanner_gate(storage, changes, expected):
    store, repo = storage
    target = resolve_held_target(KALTURA)
    posting = verify_held_detail(target, target.detail, html(jsonld(target, **changes)), now=NOW)
    result = promote_verified_alert(store, posting, PROFILE,
        employer_hosts={target.company: frozenset({urlsplit(target.public).hostname})})
    assert result == expected
    if expected == "inserted":
        job, = repo.list_all()
        assert job.stage_a_classification == "relevant"
        assert promote_verified_alert(store, posting, PROFILE,
            employer_hosts={target.company: frozenset({urlsplit(target.public).hostname})}) == "duplicate"
    else:
        assert not repo.list_all()
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()
