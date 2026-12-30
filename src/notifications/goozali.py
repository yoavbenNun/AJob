"""Feature-off Goozali Jobs API discovery. No employer network or database calls.

Only the documented public, authenticated JSON endpoints are used; neither the
provider site nor an arbitrary apply URL is fetched. A result is a dated
provider discovery snapshot, never a completed direct employer scan.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import os
import re
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from src.notifications import goozali_scope

ENDPOINT = "https://goozali.com/api/v1/jobs"
FLAG = "AJOB_GOOZALI_INGESTION"
CREDIT = "Jobs data: Goozali"
_MAX_BYTES = 8 * 1024 * 1024
_MAX_PAGE_SIZE = 500


@dataclass(frozen=True, slots=True)
class GoozaliHint:
    provider_id: str
    company: str
    title: str
    city: str
    apply_url: str
    about_role: str
    requirements: str
    employment_type: str = ""
    experience_min: int | None = None
    posted_on_goozali: bool = False
    seniority_conflict: bool = False
    detail_confirmed: bool = False


@dataclass(frozen=True, slots=True)
class GoozaliBatch:
    state: str
    scope: str
    hints: tuple[GoozaliHint, ...] = ()
    pages: int = 0
    calls_today: int | None = None
    retry_after_seconds: int | None = None
    as_of: str | None = None
    outside_scope_count: int = 0
    stop_after_snapshot: str | None = None

    @property
    def discovered_companies(self) -> tuple[str, ...]:
        return tuple(sorted({hint.company for hint in self.hints}))


@dataclass(frozen=True, slots=True)
class GoozaliDetail:
    state: str
    hint: GoozaliHint | None = None
    calls_today: int | None = None
    retry_after_seconds: int | None = None
    stop_after_snapshot: str | None = None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ProtocolError(ValueError):
    """Do not propagate provider body, URLs or credentials in exceptions."""


class _SnapshotError(_ProtocolError):
    def __init__(self, state):
        self.state = state


def _read(url: str, key: str, timeout: float):
    request = Request(url, headers={
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
        "User-Agent": "AJob-Goozali-personal-discovery/1",
    }, method="GET")
    with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
        if response.status != 200 or response.geturl() != url:
            raise _ProtocolError()
        body = response.read(_MAX_BYTES + 1)
        if len(body) > _MAX_BYTES:
            raise _ProtocolError()
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            raise _ProtocolError() from None
        return payload, response.headers


def _text(value, limit, *, optional=False):
    if value is None and optional:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise _ProtocolError()
    if any(ord(ch) < 32 and ch not in "\r\n\t" or ord(ch) == 127 for ch in value):
        raise _ProtocolError()
    normalized = " ".join(value.split())
    if not normalized and not optional:
        raise _ProtocolError()
    return normalized


def _safe_hint_url(url):
    """A syntactic hint only; host/tenant identity is validated separately."""
    if url is None:
        return ""
    if not isinstance(url, str) or len(url) > 2048:
        return ""
    if any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in url):
        return ""
    try:
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.port is not None
                or parts.username is not None or parts.password is not None
                or not parts.path or parts.fragment):
            return ""
    except ValueError:
        return ""
    return url


def _company_name(record, company):
    if not isinstance(record, dict):
        raise _ProtocolError()
    employer = record.get("company")
    if not isinstance(employer, dict):
        raise _ProtocolError()
    name = _text(employer.get("name"), 300)
    if company is not None and name != company:
        raise _ProtocolError()
    return name


def _hint(record, name):
    # Closed listings are never promoted from this provider. They are not
    # closure evidence for existing rows. Personal/member postings remain
    # transient hints; the promotion boundary keeps them unverified.
    if type(record.get("open")) is not bool or type(record.get("postedOnGoozali")) is not bool:
        raise _ProtocolError()
    if not record["open"]:
        return None
    raw_id = record.get("id")
    try:
        provider_id = str(UUID(raw_id))
    except (ValueError, TypeError, AttributeError):
        raise _ProtocolError() from None
    if raw_id != provider_id:
        raise _ProtocolError()
    years = record.get("experienceYears")
    if years is not None and not isinstance(years, dict):
        raise _ProtocolError()
    minimum = years.get("min") if years is not None else None
    if minimum is not None and (type(minimum) is not int or minimum < 0):
        raise _ProtocolError()
    managerial = record.get("isManagerial")
    if managerial is not None and type(managerial) is not bool:
        raise _ProtocolError()
    seniority = _text(record.get("seniority"), 300, optional=True)
    conflict = managerial is True or bool(re.search(
        r"\b(?:senior|sr\.?|staff|principal|lead(?:er)?|manager|director|architect|head|chief|vp|executive)\b",
        seniority, re.I))
    return GoozaliHint(provider_id, name, _text(record.get("title"), 300),
                       _text(record.get("city"), 300, optional=True),
                       _safe_hint_url(record.get("applyUrl")),
                       _text(record.get("aboutRole"), 12000, optional=True),
                       _text(record.get("requirements"), 12000, optional=True),
                       _text(record.get("employmentType"), 300, optional=True), minimum,
                       record["postedOnGoozali"], conflict)


def _header_number(headers, name):
    value = headers.get(name)
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}", value):
        raise _ProtocolError()
    return int(value)


def _budget(headers):
    plan = headers.get("X-Goozali-Plan")
    if plan == "basic":
        raise _SnapshotError("plus_required")
    if plan not in ("plus", "admin"):
        raise _ProtocolError()
    calls = _header_number(headers, "X-Goozali-Calls-Today")
    limit = _header_number(headers, "X-Goozali-Daily-Limit")
    # Do not expand the owner's 500-call budget even if the plan changes.
    if not 1 <= limit <= 500 or not 0 <= calls <= limit:
        raise _ProtocolError()
    return calls, limit


def _retry_after(headers):
    value = headers.get("Retry-After") if headers is not None else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    return None


def _page(payload, page, previous):
    if not isinstance(payload, dict):
        raise _ProtocolError()
    if payload.get("degraded") is True:
        raise _SnapshotError("degraded")
    if payload.get("capped") is True:
        raise _SnapshotError("capped")
    if payload.get("degraded") is not False or payload.get("capped") is not False:
        raise _ProtocolError()
    if type(payload.get("page")) is not int or payload["page"] != page:
        raise _ProtocolError()
    jobs = payload.get("jobs")
    size, total, more, as_of = (payload.get(name) for name in
                               ("pageSize", "total", "hasMore", "asOf"))
    if (not isinstance(jobs, list) or type(size) is not int
            or not 1 <= size <= _MAX_PAGE_SIZE or len(jobs) > size
            or (total is not None and (type(total) is not int or total < 0))
            or type(more) is not bool or (more and len(jobs) != size)
            or (as_of is not None and not isinstance(as_of, str))):
        raise _ProtocolError()
    stamp = None
    if as_of is not None:
        try:
            parsed = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
            if parsed.utcoffset() is None:
                raise _ProtocolError()
            stamp = parsed.astimezone(timezone.utc)
        except ValueError:
            raise _ProtocolError() from None
    # Changing totals, page sizes or snapshot timestamps can hide a posting.
    # Fail closed instead of calling a drifting sequence a complete snapshot.
    signature = (size, total, stamp)
    if previous is not None and signature != previous:
        raise _SnapshotError("snapshot_changed")
    return jobs, more, signature, as_of


def fetch_goozali(
    *, company: str | None = None, max_pages: int = 40,
    timeout: float = 20, transport: Callable = _read, sleep: Callable = time.sleep,
) -> GoozaliBatch:
    """Read today's new jobs, or the paid exact-company open listing.

    No API key is even read when the flag is off. The response is deliberately
    in-memory only. A future caller must arrange account-wide UTC quota and
    cooldown coordination before scheduling more than one worker.
    """
    scope = "today" if company is None else "company"
    if os.getenv(FLAG) != "1":
        return GoozaliBatch("disabled", scope)
    if company is not None:
        try:
            if company != _text(company, 300):
                raise _ProtocolError()
        except _ProtocolError:
            raise ValueError("Exact company label required") from None
    # Full /jobs supports 400 provider pages; we deliberately keep our pass
    # at <=40 pages to protect the shared quota and scanner runtime.
    if type(max_pages) is not int or not 1 <= max_pages <= 40 or not 0 < timeout <= 60:
        raise ValueError("Invalid bounded Goozali request policy")
    if company is not None and company not in goozali_scope.PROVIDER_SCOPE:
        return GoozaliBatch("outside_scope", scope)
    if not goozali_scope.PROVIDER_SCOPE:
        return GoozaliBatch("missing_scope", scope)
    key = os.getenv("GOOZALI_API_KEY", "")
    if (not key.startswith("gzj_") or not 5 <= len(key) <= 512
            or any(ch.isspace() or not 33 <= ord(ch) <= 126 for ch in key)):
        return GoozaliBatch("missing_or_invalid_key", scope)
    hints = {}
    previous = None
    observed = 0
    outside_scope_count = 0
    calls_today = None
    as_of = None
    pages = 0
    for page in range(1, max_pages + 1):
        query = {"page": page}
        if company is not None:
            query["company"] = company
        url = ENDPOINT + ("/today" if company is None else "") + "?" + urlencode(query)
        try:
            payload, headers = transport(url, key, timeout)
            calls, daily = _budget(headers)
            if calls_today is not None and calls <= calls_today:
                raise _ProtocolError()
            calls_today = calls
            rows, more, previous, as_of = _page(payload, page, previous)
            pages += 1
            observed += len(rows)
            for row in rows:
                name = _company_name(row, company)
                if name not in goozali_scope.PROVIDER_SCOPE:
                    outside_scope_count += 1
                    continue
                hint = _hint(row, name)
                if hint is not None:
                    if hint.provider_id in hints:
                        raise _SnapshotError("duplicate_provider_id")
                    hints[hint.provider_id] = hint
            remaining = (_header_number(headers, "X-RateLimit-Remaining")
                         if headers.get("X-RateLimit-Remaining") is not None else None)
            stop = ("quota_exhausted" if calls_today >= daily else
                    "minute_budget_exhausted" if remaining == 0 else None)
            if not more:
                total = previous[1]
                if total is not None and total != observed:
                    raise _SnapshotError("count_mismatch")
                # A valid last page remains complete, but quota must stop the
                # next company even if no further pages are needed here.
                return GoozaliBatch("complete", scope, tuple(hints.values()), pages,
                                    calls_today, retry_after_seconds=_retry_after(headers),
                                    as_of=as_of, outside_scope_count=outside_scope_count,
                                    stop_after_snapshot=stop)
            if stop:
                return GoozaliBatch(stop, scope, pages=pages, calls_today=calls_today,
                                    retry_after_seconds=_retry_after(headers))
            if page < max_pages:
                sleep(1.1)  # <60/min per key in one bounded worker.
        except HTTPError as exc:
            state = {401: "invalid_key", 402: "plus_required", 429: "rate_limited",
                     }.get(exc.code, "unavailable" if 500 <= exc.code < 600 else "http_error")
            retry_after = _retry_after(exc.headers)
            exc.close()
            return GoozaliBatch(state, scope, pages=pages, calls_today=calls_today,
                                retry_after_seconds=retry_after)
        except _SnapshotError as exc:
            return GoozaliBatch(exc.state, scope, pages=pages, calls_today=calls_today)
        except (URLError, TimeoutError, OSError, _ProtocolError, ValueError):
            return GoozaliBatch("invalid_or_unavailable", scope, pages=pages,
                                calls_today=calls_today)
    return GoozaliBatch("page_limit", scope, pages=pages, calls_today=calls_today)

def fetch_goozali_detail(hint: GoozaliHint, *, timeout: float = 20,
                         transport: Callable = _read) -> GoozaliDetail:
    """One bounded Plus detail call on the fixed API origin, not an apply URL."""
    if os.getenv(FLAG) != "1":
        return GoozaliDetail("disabled")
    if hint.company not in goozali_scope.PROVIDER_SCOPE or hint.posted_on_goozali:
        return GoozaliDetail("outside_scope")
    from src.notifications.provider_job_identity import trusted_provider_job_identity
    identity = trusted_provider_job_identity(hint.company, hint.apply_url)
    try:
        if identity is None or str(UUID(hint.provider_id)) != hint.provider_id:
            return GoozaliDetail("unverified_identity")
    except (ValueError, TypeError, AttributeError):
        return GoozaliDetail("unverified_identity")
    if not 0 < timeout <= 60:
        raise ValueError("Invalid bounded Goozali detail request")
    key = os.getenv("GOOZALI_API_KEY", "")
    if (not key.startswith("gzj_") or not 5 <= len(key) <= 512
            or any(ch.isspace() or not 33 <= ord(ch) <= 126 for ch in key)):
        return GoozaliDetail("missing_or_invalid_key")
    calls = None
    stop = None
    retry = None
    url = ENDPOINT + "/" + hint.provider_id
    try:
        payload, headers = transport(url, key, timeout)
        calls, daily = _budget(headers)
        remaining = (_header_number(headers, "X-RateLimit-Remaining")
                     if headers.get("X-RateLimit-Remaining") is not None else None)
        stop = ("quota_exhausted" if calls >= daily else
                "minute_budget_exhausted" if remaining == 0 else None)
        retry = _retry_after(headers)
        if not isinstance(payload, dict) or type(payload.get("degraded")) is not bool:
            raise _ProtocolError()
        if payload["degraded"]:
            return GoozaliDetail("degraded", calls_today=calls, retry_after_seconds=retry,
                                 stop_after_snapshot=stop)
        row = payload.get("job")
        name = _company_name(row, hint.company)
        full = _hint(row, name)
        if full is None:
            return GoozaliDetail("closed", calls_today=calls, stop_after_snapshot=stop,
                                 retry_after_seconds=retry)
        new_identity = trusted_provider_job_identity(full.company, full.apply_url)
        if (full.provider_id != hint.provider_id or full.title != hint.title or full.city != hint.city
                or new_identity is None or new_identity.key != identity.key
                or full.posted_on_goozali or full.seniority_conflict):
            return GoozaliDetail("identity_or_claim_changed", calls_today=calls,
                                 stop_after_snapshot=stop, retry_after_seconds=retry)
        if (hint.experience_min is not None and full.experience_min != hint.experience_min
                or hint.employment_type and full.employment_type != hint.employment_type):
            # A detail response's structured metadata may not silently erase
            # contradictory list evidence. Hold and retry on a later snapshot.
            return GoozaliDetail("identity_or_claim_changed", calls_today=calls,
                                 stop_after_snapshot=stop, retry_after_seconds=retry)
        # The list fields are opening words only. Require the documented
        # original full description and retain its complete text for the gate.
        _text(row.get("description"), 60000)
        # Preserve original paragraph boundaries for explicit hours headers.
        full = replace(full, about_role=row["description"].strip(),
                       requirements=(row.get("requirements") or "").strip(), detail_confirmed=True)
        return GoozaliDetail("complete", full, calls, retry, stop)
    except HTTPError as error:
        state = {401: "invalid_key", 402: "plus_required", 404: "not_found",
                 429: "rate_limited"}.get(error.code,
                                         "unavailable" if 500 <= error.code < 600 else "http_error")
        retry = _retry_after(error.headers)
        error.close()
        return GoozaliDetail(state, calls_today=calls, retry_after_seconds=retry)
    except _SnapshotError as error:
        return GoozaliDetail(error.state, calls_today=calls, retry_after_seconds=retry,
                             stop_after_snapshot=stop)
    except (URLError, TimeoutError, OSError, _ProtocolError, ValueError):
        return GoozaliDetail("invalid_or_unavailable", calls_today=calls,
                             retry_after_seconds=retry, stop_after_snapshot=stop)
