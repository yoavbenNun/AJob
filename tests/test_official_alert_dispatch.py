from dataclasses import replace
import io
import json
from urllib.error import HTTPError

import pytest

from src.models import Company, JobPosting
from src.notifications.official_alert_dispatch import NoRedirect, fetch_official, resolve_target, run
from test_verified_alert_promotion import storage  # noqa: F401

COMPANY = Company("Sample", "https://sample.wd1.myworkdayjobs.com/en-US/Official")
PUBLIC = COMPANY.careers_url + "/job/Haifa/Software-Student_R1234"
DESC = (
    "Develop and maintain backend applications and automated tests in Python. "
    "Work with a small engineering team to improve code quality and document technical work. "
    "Participate in testing and software delivery.\n"
    "Qualifications: Currently enrolled in a Software Engineering degree. Available 20 hours per week."
)


class Response(io.BytesIO):
    status = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, api, changes):
        self.api = api
        super().__init__(json.dumps({"jobPostingInfo": {
            "jobReqId": "R1234", "title": "Software Engineering Student",
            "externalUrl": PUBLIC, "location": "Haifa, Israel", "jobDescription": DESC, **changes,
        }}).encode())

    def geturl(self):
        return self.api


def actual_fetch(company, public, api, **changes):
    def open_fixture(request, timeout):
        assert request.full_url == api
        assert timeout == 15
        return Response(api, changes)
    return fetch_official(company, public, api, opener=open_fixture)


@pytest.mark.parametrize("url", [
    "http://sample.wd1.myworkdayjobs.com/en-US/Official/job/X/R_R1234",
    "https://127.0.0.1/en-US/Official/job/X/R_R1234",
    "https://sample.wd1.myworkdayjobs.com.evil.test/en-US/Official/job/X/R_R1234",
    "https://evil.test@sample.wd1.myworkdayjobs.com/en-US/Official/job/X/R_R1234",
    "https://sample.wd1.myworkdayjobs.com/en-US/Other/job/X/R_R1234",
    PUBLIC + "?token=synthetic",
    PUBLIC.replace("Haifa", "%2e%2e"),
    PUBLIC.replace("Haifa", ".."),
])
def test_reject_invalid_or_unapproved_target(url):
    with pytest.raises(ValueError):
        resolve_target(url, [COMPANY])


def test_exact_casefold_tenant_from_official_config_no_redirect():
    _, public, api = resolve_target(PUBLIC.replace("Official", "official"), [COMPANY])
    assert public == PUBLIC
    assert api == "https://sample.wd1.myworkdayjobs.com/wday/cxs/sample/Official/job/Haifa/Software-Student_R1234"
    assert NoRedirect().redirect_request(None, None, 302, None, {}, "https://example.test") is None
    with pytest.raises(ValueError):
        resolve_target(PUBLIC, [replace(COMPANY, enabled=False)])


@pytest.mark.parametrize("changes", [
    {"externalUrl": "https://example.test/job/X_R1234"}, {"jobReqId": "R2468"},
    {"jobDescription": "access denied"}, {"jobDescription": "A" * 160}, {"canApply": False},
])
def test_reject_ambiguous_unavailable_closed_or_insufficient_official_detail(changes):
    with pytest.raises(ValueError):
        actual_fetch(*resolve_target(PUBLIC, [COMPANY]), **changes)


def test_default_and_flags_hold_network_and_db_closed(monkeypatch):
    def should_not_run(*args):
        raise AssertionError("Unexpected effect")
    monkeypatch.delenv("AJOB_VERIFIED_ALERT_PROMOTION", raising=False)
    assert run(PUBLIC, companies=[COMPANY], repository_factory=should_not_run, fetch=should_not_run) == {"result": "valid_url_only"}
    assert run(PUBLIC, write=True, companies=[COMPANY], repository_factory=should_not_run, fetch=should_not_run) == {"result": "disabled"}


@pytest.fixture
def pilot(storage, monkeypatch):
    store, repo = storage
    monkeypatch.setenv("DATABASE_URL", "not-used-by-sqlite-test")
    monkeypatch.setenv("CANDIDATE_PROFILE_JSON", json.dumps({
        "location": "Israel", "skills": ["Python"], "experience_skills": [], "project_skills": [],
        "education_level": "B.Sc. Software Engineering (in progress)",
    }))
    return store, repo, lambda **kw: run(PUBLIC, write=True, companies=[COMPANY], repository_factory=lambda _: repo, **kw)


@pytest.mark.parametrize(("detail", "stage"), [
    ({}, "relevant"),
    ({"jobDescription": DESC.replace("Available 20 hours per week.", "Minimum weekly availability is required.")}, "possible"),
    ({"location": "Berlin, Germany"}, None),
    ({"title": "Senior Software Engineer"}, None),
])
def test_official_result_integrates_stage_a_without_outbox(pilot, detail, stage):
    store, repo, dispatch = pilot
    assert dispatch(fetch=lambda *args: actual_fetch(*args, **detail)) == {"result": "inserted" if stage else "excluded"}
    if stage:
        job, = repo.list_all()
        assert job.stage_a_classification == stage
    else:
        assert not repo.list_all()
    assert store.execute("SELECT count(*) AS n FROM notification_outbox").fetchone()["n"] == 0


def test_prior_alias_and_status_untouched(pilot):
    store, repo, dispatch = pilot
    prior_id = repo.save(JobPosting("Previously seen", "Sample", "Haifa", "https://sample.wd1.myworkdayjobs.com/job/Haifa/Software-Student_R1234", status="applied"))
    before = repo.get_by_id(prior_id)
    def no_fetch(*args):
        raise AssertionError("Alias must skip network")
    assert dispatch(fetch=no_fetch) == {"result": "duplicate"}
    assert repo.list_all() == [before]
    assert store.execute("SELECT count(*) AS n FROM notification_outbox").fetchone()["n"] == 0


def test_rate_limit_one_request_without_writes(pilot):
    store, repo, dispatch = pilot
    hits = []
    def forbidden(*args):
        hits.append(1)
        raise HTTPError(args[2], 429, "synthetic", {"Retry-After": "120"}, None)
    assert dispatch(fetch=forbidden) == {"result": "deferred_rate_limit", "retry_after_seconds": 120}
    assert hits == [1] and not repo.list_all()


def test_respects_existing_scheduled_source_cooldown(pilot, monkeypatch):
    _, repo, dispatch = pilot
    monkeypatch.setattr("src.notifications.official_alert_dispatch.WindowStore.workday_cooldowns", lambda _: {"Sample": True})
    def no_fetch(*args):
        raise AssertionError("Known cooldown must avoid network")
    assert dispatch(fetch=no_fetch) == {"result": "deferred_source_cooldown"}
    assert not repo.list_all()
