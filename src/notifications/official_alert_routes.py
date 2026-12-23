"""Permission-held official routes: pure bounded identity/detail verification.

Public route authority is not permission to automate access. No network calls
or activation switches exist here. Verified output is usable by the existing
Stage A promotion bridge only after a separate provider approval.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlsplit

from src.job_content import clean_job_text, description_problem
from src.location.commute import classify_job_location
from src.notifications.verified_alert_promotion import VerifiedEmployerPosting
from src.scrapers.careers_scraper import extract_requirements
from src.scrapers.workday_details import requisition_id, workday_location, workday_urls
from src.web.local_job_import import MAX_PAGE, _StructuredData, parse_posting


@dataclass(frozen=True, slots=True)
class HeldOfficialTarget:
    company: str
    public: str
    detail: str
    requisition: str
    provider: str


_WORKDAY = {
    "altera.wd1.myworkdayjobs.com": ("Altera", "altera"),
    "gehc.wd5.myworkdayjobs.com": ("GE HealthCare", "GEHC_ExternalSite"),
}
_SMARTRECRUITERS = {"KalturaInc": "Kaltura", "ServiceNow": "ServiceNow"}
_ORGANIZATIONS = {
    "GE HealthCare": {"ge healthcare"},
    "Kaltura": {"kaltura", "kaltura, inc."},
    "ServiceNow": {"servicenow"},
}
_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9_.~-]{0,239}"


def resolve_held_target(url: str) -> HeldOfficialTarget | None:
    if not isinstance(url, str) or not 1 <= len(url) <= 1800 or any(
        ord(c) < 33 or ord(c) > 126 or c in "%\\?#" for c in url
    ):
        raise ValueError("Invalid official URL")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != parts.netloc.lower():
        raise ValueError("Exact HTTPS host required")
    host = parts.hostname
    path = parts.path.rstrip("/")
    if host in _WORKDAY:
        company, site = _WORKDAY[host]
        prefix = "/en-US/" + site + "/job/"
        if not path.startswith(prefix):
            raise ValueError("Incorrect held Workday site")
        tail = path[len(prefix):]
        segments = tail.split("/")
        if not 1 <= len(segments) <= 8 or any(not re.fullmatch(_SEGMENT, v) for v in segments):
            raise ValueError("Invalid held Workday job path")
        if not re.search(r"_[A-Za-z0-9][A-Za-z0-9-]{1,62}$", tail):
            raise ValueError("Missing Workday requisition")
        public, api = workday_urls("https://" + host + "/en-US/" + site, path)
        return HeldOfficialTarget(company, public, api, requisition_id(public), "workday")
    if host == "careers.gehealthcare.com":
        match = re.fullmatch(r"/global/en/job/(R[0-9]{6,12})/(" + _SEGMENT + ")", path)
        if not match:
            raise ValueError("Invalid GE HealthCare requisition path")
        public = "https://" + host + path
        return HeldOfficialTarget("GE HealthCare", public, public, match[1], "jsonld")
    if host == "jobs.smartrecruiters.com":
        match = re.fullmatch(r"/(KalturaInc|ServiceNow)/([0-9]{13,16})(?:-(" + _SEGMENT + "))?", path)
        if not match:
            raise ValueError("Unknown SmartRecruiters employer or requisition")
        public = "https://" + host + path
        return HeldOfficialTarget(_SMARTRECRUITERS[match[1]], public, public, match[2], "jsonld")
    return None


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Missing or oversized official detail")
    result = clean_job_text(value)
    if not result or description_problem(result):
        raise ValueError("Invalid official detail")
    return result


def _israel(location):
    # Held routes require explicit Israeli country evidence for each alternative.
    return bool(location) and all(
        re.search(r"\b(?:Israel|ISR|IL)\b", part, re.I)
        and classify_job_location(part).status == "israel"
        for part in location.split(";")
    )


def _expiration(value, now):
    if not isinstance(value, str):
        raise ValueError("Explicit expiry required")
    expiration = datetime.fromisoformat(value)
    if expiration.utcoffset() is None:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("Ambiguous expiration")
        expiration = expiration.replace(tzinfo=timezone.utc)
    return expiration > now


def _workday(target, payload, now):
    if not isinstance(payload, dict) or not isinstance(payload.get("jobPostingInfo"), dict):
        raise ValueError("Missing Workday detail")
    info = payload["jobPostingInfo"]
    req = info.get("jobReqId")
    if (info.get("canApply") is not True or not isinstance(req, str)
            or not re.fullmatch(re.escape(req.casefold()) + r"(?:-\d+)?", target.requisition)):
        raise ValueError("Active exact requisition required")
    if "endDate" in info and not _expiration(info["endDate"], now):
        raise ValueError("Expired Workday posting")
    external = info.get("externalUrl")
    if not isinstance(external, str) or resolve_held_target(external) != target:
        raise ValueError("Canonical Workday identity mismatch")
    title = _text(info.get("title"), 180)
    description = _text(info.get("jobDescription"), 18000)
    requirements = extract_requirements(description)
    if not requirements or len(requirements) >= 6000 or description_problem(requirements) or len(description) < 150:
        raise ValueError("Incomplete Workday detail")
    time_type = info.get("timeType")
    if isinstance(time_type, str) and time_type.casefold() in {"full time", "part time"}:
        description = "Time type: " + time_type + "\n" + description
    additional = info.get("additionalLocations", [])
    if not isinstance(additional, list) or any(not isinstance(value, str) or not _israel(value)
                                               for value in additional):
        raise ValueError("Unverified additional Workday location")
    location = workday_location(info.get("location"), additional)
    if not _israel(location):
        raise ValueError("Location not established")
    return VerifiedEmployerPosting(target.company, req, target.public, title, location,
                                   description, requirements)


def _unique_jsonld(html):
    if not isinstance(html, str) or len(html.encode("utf-8")) > MAX_PAGE:
        raise ValueError("Official page exceeds bound")
    parser = _StructuredData()
    parser.feed(html)
    if len(parser.blocks) > 100:
        raise ValueError("Too many structured blocks")
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Ambiguous structured field")
            result[key] = value
        return result

    queue = [json.loads(block, object_pairs_hook=unique_object) for block in parser.blocks]
    matches = []
    count = 0
    while queue:
        count += 1
        if count > 1000:
            raise ValueError("Too many structured nodes")
        node = queue.pop()
        if isinstance(node, list):
            if len(node) > 1000:
                raise ValueError("Oversized structured list")
            queue.extend(node)
        elif isinstance(node, dict):
            kinds = node.get("@type", [])
            if kinds == "JobPosting" or isinstance(kinds, list) and "JobPosting" in kinds:
                matches.append(node)
            queue.extend(node[k] for k in ("@graph", "mainEntity", "itemListElement", "item") if k in node)
    if len(matches) != 1:
        raise ValueError("A unique JobPosting is required")
    return matches[0]


def _jsonld(target, html, now):
    data = _unique_jsonld(html)
    identifier = data.get("identifier")
    if isinstance(identifier, dict):
        identifier = identifier.get("value")
    if (identifier != target.requisition or data.get("url") != target.public
            or not isinstance(data.get("hiringOrganization"), dict)):
        raise ValueError("Explicit official identity required")
    name = data["hiringOrganization"].get("name")
    if not isinstance(name, str) or name.casefold() not in _ORGANIZATIONS[target.company]:
        raise ValueError("Hiring organization mismatch")
    if (not _expiration(data.get("validThrough"), now)
            or data.get("jobLocationType") or data.get("directApply") is False):
        raise ValueError("Active local posting not established")
    if str(data.get("jobStatus", "")).casefold() in {"closed", "expired", "inactive", "filled"}:
        raise ValueError("Closed posting")
    locations = data.get("jobLocation")
    if not isinstance(locations, list):
        locations = [locations]
    if not 1 <= len(locations) <= 12:
        raise ValueError("Unknown structured location")
    for loc in locations:
        address = loc.get("address") if isinstance(loc, dict) else None
        if (not isinstance(address, dict) or address.get("addressCountry") not in ("IL", "ISR", "Israel")
                or not isinstance(address.get("addressLocality"), str)
                or not address["addressLocality"].strip()):
            raise ValueError("Explicit Israeli job address required")
    # Reuse Add Job's existing structured text extraction only after the
    # unique identity, employer, location and expiry gates above.
    _text(data.get("description"), 18000)
    _text(data.get("title"), 180)
    # The manual parser truncates fields; do not silently discard requirements.
    for key in ("qualifications", "skills", "experienceRequirements", "educationRequirements"):
        if key in data:
            _text(data[key], 3499)
    posting = parse_posting(target.public, html)
    requirements = posting.requirements or extract_requirements(posting.description)
    if (not requirements or len(requirements) >= 6000 or description_problem(requirements)
            or len(posting.description) < 150 or not _israel(posting.location)):
        raise ValueError("Incomplete or unverified official posting")
    description = posting.description
    employment = data.get("employmentType")
    employment = employment if isinstance(employment, list) else [employment]
    if any(str(kind).upper() == "FULL_TIME" for kind in employment):
        description = "Full-time position.\n" + description
    return VerifiedEmployerPosting(target.company, target.requisition, target.public,
                                   posting.title, posting.location, description, requirements)


def verify_held_detail(target, final_url, payload, *, now):
    """Verify a bounded fixture or later permission-approved response, never fetch."""
    if now.utcoffset() is None or resolve_held_target(target.public) != target:
        raise ValueError("Unknown held route")
    if final_url != target.detail:
        raise ValueError("Unexpected detail redirect")
    if target.provider == "workday":
        return _workday(target, payload, now)
    return _jsonld(target, payload, now)
