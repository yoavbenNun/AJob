from urllib.error import HTTPError

import pytest

from src.notifications.goozali import FLAG, fetch_goozali, _NoRedirect


def row(index=1, company="Example", **changes):
    result = {
        "id": f"00000000-0000-4000-8000-{index:012d}", "company": {"name": company},
        "title": "Software Engineering Intern", "city": "Tel Aviv, Israel",
        "open": True, "postedOnGoozali": False,
        "applyUrl": f"https://jobs.example.test/example/jobs/{index}",
        "aboutRole": "Build Python services.", "requirements": "Studying software engineering.",
        "score": 100, "seniority": "Student",
    }
    return result | changes


def payload(rows, page=1, *, size=25, total=None, more=False, as_of=None, **changes):
    return {"jobs": rows, "page": page, "pageSize": size, "total": total,
            "hasMore": more, "asOf": as_of, "capped": False, "degraded": False} | changes


def headers(calls=1, limit=500, plan="plus"):
    return {"X-Goozali-Plan": plan, "X-Goozali-Calls-Today": str(calls),
            "X-Goozali-Daily-Limit": str(limit)}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setattr("src.notifications.goozali_scope.PROVIDER_SCOPE", {"Example": "Example", "Example Labs": "Example Labs"})
    monkeypatch.setenv("GOOZALI_API_KEY", "gzj_synthetic_test_only")


def fetch(responses, **kwargs):
    urls, pauses = [], []
    remaining = iter(responses)

    def transport(url, key, timeout):
        assert key == "gzj_synthetic_test_only"
        assert timeout > 0
        urls.append(url)
        response = next(remaining)
        if isinstance(response, Exception):
            raise response
        return response

    result = fetch_goozali(transport=transport, sleep=pauses.append, **kwargs)
    return result, urls, pauses


def test_disabled_does_not_access_transport(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.setattr("src.notifications.goozali.os.getenv", lambda name, *args:
                        None if name == FLAG else pytest.fail("key inspected when disabled"))
    result = fetch_goozali(transport=lambda *a: pytest.fail("network"))
    assert result.state == "disabled"


def test_missing_key_no_transport(enabled, monkeypatch):
    monkeypatch.delenv("GOOZALI_API_KEY")
    result = fetch_goozali(transport=lambda *a: pytest.fail("network"))
    assert result.state == "missing_or_invalid_key"


def test_today_does_not_expose_provider_scores_or_untrusted_links(enabled):
    records = [row(), row(2, company="Example Labs", applyUrl="http://unsafe.test/jobs/2"),
               row(3, open=False), row(4, postedOnGoozali=True), row(5, company="Beyond Existing List")]
    result, urls, pauses = fetch([(payload(records, total=5), headers())])
    assert result.state == "complete" and result.scope == "today"
    assert urls == ["https://goozali.com/api/v1/jobs/today?page=1"] and not pauses
    assert result.discovered_companies == ("Example", "Example Labs")
    assert result.outside_scope_count == 1
    assert result.hints[1].apply_url == ""
    assert result.hints[2].posted_on_goozali is True
    assert len(result.hints) == 3
    assert not hasattr(result.hints[0], "score") and not hasattr(result.hints[0], "seniority")


def test_company_two_pages_and_quota_headers(enabled):
    result, urls, pauses = fetch([
        (payload([row(1, company="Example Labs")], size=1, total=2, more=True), headers(12)),
        (payload([row(2, company="Example Labs")], page=2, size=1, total=2), headers(13)),
    ], company="Example Labs")
    assert urls == [
        "https://goozali.com/api/v1/jobs?page=1&company=Example+Labs",
        "https://goozali.com/api/v1/jobs?page=2&company=Example+Labs",
    ]
    assert result.state == "complete" and result.scope == "company"
    assert result.calls_today == 13 and result.pages == 2
    assert pauses == [1.1] and len(result.hints) == 2


@pytest.mark.parametrize(("changes", "expected"), [
    ({"degraded": True}, "degraded"),
    ({"capped": True}, "capped"),
    ({"degraded": None}, "invalid_or_unavailable"),
    ({"page": 2}, "invalid_or_unavailable"),
    ({"total": 2}, "count_mismatch"),
    ({"jobs": {"wrong": "shape"}}, "invalid_or_unavailable"),
    ({"asOf": "not-a-timestamp"}, "invalid_or_unavailable"),
])
def test_protocol_errors_discard_batch(enabled, changes, expected):
    result, _, _ = fetch([(payload([row()]) | changes, headers())])
    assert result.state == expected and not result.hints


def test_exact_company_mismatch_is_invalid(enabled):
    result, _, _ = fetch([(payload([row(company="Another Employer")]), headers())],
                         company="Example")
    assert result.state == "invalid_or_unavailable" and not result.hints


def test_count_drift_and_duplicate_are_not_complete(enabled):
    pages = [(payload([row()], size=1, total=2, more=True), headers(1)),
             (payload([row(2)], page=2, size=1, total=3), headers(2))]
    assert fetch(pages)[0].state == "snapshot_changed"
    pages[1] = (payload([row()], page=2, size=1, total=2), headers(2))
    assert fetch(pages)[0].state == "duplicate_provider_id"


def test_bounded_and_quota_stop_without_retry(enabled):
    response = payload([row()], size=1, total=2, more=True)
    result, urls, pauses = fetch([(response, headers(500))])
    assert result.state == "quota_exhausted" and len(urls) == 1 and not pauses
    result, urls, pauses = fetch([(response, headers())], max_pages=1)
    assert result.state == "page_limit" and len(urls) == 1 and not pauses


@pytest.mark.parametrize(("status", "expected"), [
    (401, "invalid_key"), (402, "plus_required"), (429, "rate_limited"),
    (503, "unavailable"), (500, "unavailable"), (502, "unavailable"), (302, "http_error"),
])
def test_http_errors_no_retry_and_no_partial(enabled, status, expected):
    error = HTTPError("https://goozali.com/api/v1/jobs/today", status, "synthetic",
                      {"Retry-After": "60"}, None)
    result, urls, pauses = fetch([error])
    assert result.state == expected and result.retry_after_seconds == 60
    assert not result.hints and len(urls) == 1 and not pauses


def test_plan_and_missing_headers_fail_closed(enabled):
    result, _, _ = fetch([(payload([]), headers(plan="basic", limit=15))])
    assert result.state == "plus_required"
    result, _, _ = fetch([(payload([]), {})])
    assert result.state == "invalid_or_unavailable"


def test_redirect_handler_refuses_to_forward_the_auth_header():
    assert _NoRedirect().redirect_request(None, None, 302, "", {}, "https://another.test/") is None


def test_outside_scope_company_query_no_network(enabled):
    result = fetch_goozali(company="Beyond Existing List", transport=lambda *a: pytest.fail("network"))
    assert result.state == "outside_scope"


def test_default_scope_is_exactly_the_approved_provider_phase():
    from src.notifications.goozali_scope import PROVIDER_SCOPE
    assert len(PROVIDER_SCOPE) == 52
    assert PROVIDER_SCOPE["Texas Instruments"] == "Texas Instruments Europe"
    assert PROVIDER_SCOPE["Nova"] == "Nova Ltd"
    assert "Example" not in PROVIDER_SCOPE and "F5" not in PROVIDER_SCOPE

def test_structured_metadata_remains_unverified_hint(enabled):
    result, _, _ = fetch([(payload([row(employmentType="Full Time", experienceYears={"min": 3})]), headers())])
    assert result.state == "complete"
    assert result.hints[0].employment_type == "Full Time" and result.hints[0].experience_min == 3


def test_remaining_minute_limit_is_respected(enabled):
    record = payload([row()], size=1, total=2, more=True)
    result, urls, pauses = fetch([(record, headers() | {"X-RateLimit-Remaining": "0"})])
    assert result.state == "minute_budget_exhausted" and len(urls) == 1 and not pauses

@pytest.mark.parametrize("field", [
    {"experienceYears": {"min": "5"}}, {"experienceYears": {"min": -1}},
    {"experienceYears": 5}, {"experienceYears": {"min": True}},
    {"isManagerial": "true"}, {"seniority": ["Senior"]},
])
def test_present_malformed_structured_fields_held(enabled, field):
    batch, _, _ = fetch([(payload([row(**field)], total=1), headers())])
    assert batch.state == "invalid_or_unavailable" and not batch.hints


@pytest.mark.parametrize("field", [{"seniority": "Senior"}, {"isManagerial": True}])
def test_structured_seniority_negative_only(enabled, field):
    batch, _, _ = fetch([(payload([row(**field)], total=1), headers())])
    assert batch.state == "complete"
    assert batch.hints[0].seniority_conflict is True


@pytest.mark.parametrize("budget,stop", [
    ({"X-RateLimit-Remaining": "0", "Retry-After": "123"}, "minute_budget_exhausted"),
    ({"X-Goozali-Calls-Today": "3", "X-Goozali-Daily-Limit": "3"}, "quota_exhausted"),
])
def test_complete_final_page_retains_snapshot_and_stops_next_company(enabled, budget, stop):
    batch, calls, pauses = fetch([(payload([row()], total=1), headers() | budget)])
    assert batch.state == "complete" and len(batch.hints) == 1
    assert batch.stop_after_snapshot == stop and len(calls) == 1 and not pauses
