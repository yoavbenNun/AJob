"""Bounded one-off verification of an approved official Workday URL."""
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from src.config_loader import load_companies
from src.job_content import clean_job_text, description_problem
from src.matching.stage_a_decisions import enabled as stage_a_enabled
from src.notifications.official_alert_routes import resolve_held_target
from src.notifications.verified_alert_promotion import VerifiedEmployerPosting, promote_verified_alert
from src.resume.safe_profile import load_safe_profile_json
from src.scrapers.careers_scraper import extract_requirements
from src.scrapers.workday_details import legacy_workday_url, requisition_id, workday_location, workday_parts, workday_urls
from src.scrapers.workday_http import read_json_response, workday_retry_seconds
from src.storage.postgres_job_repository import PostgresJobRepository
from src.storage.scan_store import ScanStore
from src.storage.window_store import WindowStore


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def resolve_target(url, companies):
    if not 1 <= len(url) <= 2048 or any(ord(c) < 33 or ord(c) > 126 or c in "%\\?#" for c in url):
        raise ValueError("Invalid official URL")
    supplied = urlsplit(url)
    if supplied.scheme != "https" or not supplied.netloc:
        raise ValueError("HTTPS required")
    matches = []
    for company in companies:
        if not company.enabled:
            continue
        try:
            official, _ = workday_parts(company.careers_url)
        except ValueError:
            continue
        if supplied.netloc.casefold() != official.netloc.casefold():
            continue
        prefix = official.path.rstrip("/") + "/job/"
        if supplied.path[:len(prefix)].casefold() != prefix.casefold():
            continue
        tail = supplied.path[len(prefix):].rstrip("/")
        segments = tail.split("/")
        if not 1 <= len(segments) <= 8 or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.~-]{0,239}", part) for part in segments
        ) or not re.search(r"_[A-Za-z0-9][A-Za-z0-9-]{1,62}$", tail):
            continue
        public, api = workday_urls(company.careers_url, prefix + tail)
        matches.append((company, public, api))
    if len(matches) != 1:
        raise ValueError("No unique enabled official tenant")
    return matches[0]


def fetch_official(company, public, api, *, opener=None):
    if opener is None:
        opener = build_opener(ProxyHandler({}), NoRedirect()).open
    request = Request(api, headers={"Accept": "application/json", "User-Agent": "AJob"})
    with opener(request, timeout=15) as response:
        payload = read_json_response(response, api)
    info = payload.get("jobPostingInfo")
    if not isinstance(info, dict) or info.get("canApply") is False:
        raise ValueError("Not a verified active posting")
    title, req = info.get("title"), info.get("jobReqId")
    if (not isinstance(title, str) or not title.strip() or not isinstance(req, str)
            or not re.fullmatch(re.escape(req.casefold()) + r"(?:-\d+)?", requisition_id(public))):
        raise ValueError("Official requisition mismatch")
    external = info.get("externalUrl")
    if not isinstance(external, str) or resolve_target(external, (company,))[1] != public:
        raise ValueError("Missing or mismatched official canonical URL")
    description = clean_job_text(info.get("jobDescription") or "")
    requirements = extract_requirements(description)
    if len(description) < 150 or description_problem(description) or not requirements:
        raise ValueError("Official detail incomplete")
    hours = info.get("timeType")
    if isinstance(hours, str) and hours.casefold() in {"full time", "part time"}:
        description = f"Time type: {hours}\n" + description
    location = workday_location(info.get("location"), info.get("additionalLocations"))
    return VerifiedEmployerPosting(company.name, req, public, title, location, description, requirements)


def run(url, *, write=False, companies=None, repository_factory=PostgresJobRepository, fetch=fetch_official):
    # Permission-held providers are rejected before flags, profile, DB or network.
    if resolve_held_target(url) is not None:
        return {"result": "permission_held"}
    company, public, api = resolve_target(url, companies if companies is not None else load_companies("config/companies.yaml"))
    if not write:
        return {"result": "valid_url_only"}
    if os.getenv("AJOB_VERIFIED_ALERT_PROMOTION") != "1" or not stage_a_enabled():
        return {"result": "disabled"}
    profile = load_safe_profile_json(os.environ["CANDIDATE_PROFILE_JSON"]).to_resume_profile()
    repo = repository_factory(os.environ["DATABASE_URL"])
    cooldown = WindowStore(repo)
    try:
        if company.name in cooldown.workday_cooldowns():
            return {"result": "deferred_source_cooldown"}
    finally:
        cooldown.close()
    alias = legacy_workday_url(company.careers_url, public)
    if (alias and repo.get_by_url(alias)) or repo.get_by_url(public):
        return {"result": "duplicate"}
    try:
        posting = fetch(company, public, api)
    except HTTPError as error:
        if error.code == 429:
            return {"result": "deferred_rate_limit", "retry_after_seconds": workday_retry_seconds(error)}
        return {"result": "official_detail_unavailable"}
    store = ScanStore(repo)
    try:
        result = promote_verified_alert(store, posting, profile,
            employer_hosts={company.name: frozenset({urlsplit(public).hostname})})
        return {"result": result}
    finally:
        store.close()


def main():
    try:
        result = run(os.getenv("AJOB_OFFICIAL_PUBLIC_URL", ""),
                     write=os.getenv("AJOB_OFFICIAL_ALERT_WRITE") == "true")
    except Exception:
        # Do not log the URL, posting, profile, credentials, or raw errors.
        print(json.dumps({"result": "rejected_or_unavailable"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
