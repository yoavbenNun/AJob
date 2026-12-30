"""Opt-in, isolated Goozali-to-canonical-promotion boundary.

A provider claim is not a verified employer posting. Runtime wiring is
intentionally absent; an approved caller supplies an independently trusted
verifier and exact employer/tenant route mapping. No arbitrary URL fetches.
"""
from collections import Counter
from dataclasses import dataclass
import ipaddress
import os
import re
from typing import Callable, Mapping
from urllib.parse import urlsplit

from src.location.commute import classify_job_location
from src.matching.stage_a_decisions import enabled as stage_a_enabled
from src.matching.eligibility import _FULL_TIME_OR_NO_PART_TIME, requires_prior_work_experience
from src.models import JobPosting, ResumeProfile
from src.notifications import goozali_scope
from src.notifications.goozali import CREDIT, FLAG, GoozaliBatch
from src.notifications.verified_alert_promotion import (
    VerifiedEmployerPosting, promote_verified_alert,
)
from src.storage.scan_store import ScanStore


@dataclass(frozen=True, slots=True)
class EmployerRoute:
    """An approved tenant-specific URL prefix, with one stable requisition tail.

    E.g. an employer-specific board prefix /tenant/jobs/. It must identify
    one employer; do not configure a shared host root or generic /jobs/ path
    for a shared ATS. Validate the namespace independently before approval.
    """
    host: str
    path_prefix: str


@dataclass(frozen=True, slots=True)
class OfficialIdentity:
    company: str
    requisition_id: str
    url: str


def _validate_route(route):
    if not isinstance(route, EmployerRoute):
        raise ValueError("Explicit employer route required")
    try:
        ipaddress.ip_address(route.host)
    except ValueError:
        pass
    else:
        raise ValueError("Employer IP literal forbidden")
    if (not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", route.host)
            or route.host.endswith((".local", ".internal", ".localhost", ".onion"))
            or not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)+", route.path_prefix)):
        raise ValueError("Invalid explicit employer route")
    if route.host in {"goozali.com", "www.goozali.com", "linkedin.com", "www.linkedin.com"}:
        raise ValueError("Aggregator is not an official employer route")


def _identity(company, url, route):
    if not isinstance(url, str) or len(url) > 2048:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ch in "%\\?#" for ch in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != route.host:
            return None
        if not parts.path.startswith(route.path_prefix):
            return None
        req = parts.path[len(route.path_prefix):].rstrip("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", req) or not any(ch.isdigit() for ch in req):
            return None
        canonical = f"https://{route.host}{route.path_prefix}{req}"
        if url not in {canonical, canonical + "/"}:
            return None
        return OfficialIdentity(company, req, canonical)
    except ValueError:
        return None


def _foreign(hint):
    # An explicit contradiction from the provider is not evidence of an
    # Israeli vacancy. Unknown claims still require independent geography.
    return bool(hint.city and classify_job_location(hint.city).status == "outside_israel")


def _full_time_work_only(text):
    # The existing matcher recognizes "Full-time position" and similar
    # cases, but not this explicit wording. Leave its global policy intact;
    # this isolated bridge fails closed until the canonical guard is repaired.
    return bool(re.search(r"\bfull[-\s]+time\s+work\s+only\b", text, re.I))


def _negative_provider_evidence(hint, company):
    text = "\n".join((hint.title, hint.about_role, hint.requirements, hint.employment_type)).casefold()
    structured = " ".join(hint.employment_type.casefold().replace("-", " ").split())
    # These claims can block automatic promotion but never establish a
    # positive classification. experience_min is not proof of mandatory work.
    return (hint.seniority_conflict is not False or structured == "full time" or bool(_FULL_TIME_OR_NO_PART_TIME.search(text))
            or _full_time_work_only(text)
            or requires_prior_work_experience(JobPosting(hint.title, company, hint.city,
                                                          hint.apply_url, hint.about_role, hint.requirements)))


def _title(title):
    return " ".join(title.casefold().split())


def run_goozali_promotion(
    batch: GoozaliBatch, store: ScanStore, profile: ResumeProfile, *,
    verifier: Callable[[OfficialIdentity], VerifiedEmployerPosting | None],
    employer_routes: Mapping[str, EmployerRoute],
    employer_aliases: Mapping[str, str] | None = None,
    limit: int = 100,
) -> dict[str, int]:
    """Count only; unresolved hints remain unclassified for a future review UI.

    A verified posting must be independently resolved, open, same canonical
    scanner URL, identical requisition ID and same company/title. The scanner's
    Stage A classifier uses the independent posting, never provider summaries,
    seniority or inferred match scores. No email/outbox or closure evidence.
    """
    if os.getenv(FLAG) != "1" or not stage_a_enabled():
        return {"disabled": 1}
    if batch.state != "complete":
        return {"incomplete_provider_snapshot": 1}
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Invalid bounded promotion limit")
    routes = dict(employer_routes)
    for name, route in routes.items():
        if not isinstance(name, str) or not name or name != name.strip():
            raise ValueError("Invalid canonical employer label")
        _validate_route(route)
    if len(set(routes.values())) != len(routes):
        raise ValueError("One exact official route may not identify multiple employers")
    aliases = {label: canonical for label, canonical in goozali_scope.PROVIDER_SCOPE.items()
               if label != canonical and canonical in routes}
    aliases.update(employer_aliases or {})
    for alias, company in aliases.items():
        if not isinstance(alias, str) or not alias or alias != alias.strip() or alias in routes or company not in routes or goozali_scope.PROVIDER_SCOPE.get(alias) != company:
            raise ValueError("Explicit employer aliases may only map into approved routes")
    counts = Counter()
    candidates = {}
    conflicts = set()
    provider_blocks = set()
    for hint in batch.hints:
        if hint.company not in goozali_scope.PROVIDER_SCOPE:
            counts["outside_scope"] += 1
            continue
        if hint.posted_on_goozali:
            counts["unverified"] += 1
            continue
        company = aliases.get(hint.company, hint.company)
        if goozali_scope.PROVIDER_SCOPE[hint.company] != company:
            counts["unverified"] += 1
            continue
        route = routes.get(company)
        identity = _identity(company, hint.apply_url, route) if route is not None else None
        if identity is None:
            counts["unverified"] += 1
            continue
        if _negative_provider_evidence(hint, company):
            provider_blocks.add(identity)
        previous = candidates.get(identity)
        if _foreign(hint) or (previous is not None and
                             (_title(hint.title) != _title(previous.title) or hint.city != previous.city)):
            conflicts.add(identity)
        elif previous is None:
            candidates[identity] = hint
        else:
            counts["duplicate_provider_claim"] += 1
    counts["conflicting_claims"] += len(conflicts)
    counts["provider_claim_requires_review"] += len(provider_blocks - conflicts)
    selected = [(identity, hint) for identity, hint in candidates.items()
                if identity not in conflicts and identity not in provider_blocks]
    counts["deferred"] += max(0, len(selected) - limit)
    hosts = {company: frozenset({route.host}) for company, route in routes.items()}
    for identity, hint in selected[:limit]:
        posting = verifier(identity)
        if (not isinstance(posting, VerifiedEmployerPosting) or posting.company != identity.company
                or posting.requisition_id != identity.requisition_id
                or posting.canonical_job_url != identity.url
                or _title(posting.title) != _title(hint.title)):
            counts["unverified"] += 1
            continue
        if _full_time_work_only(posting.description + "\n" + posting.requirements):
            counts["unverified"] += 1
            continue
        counts[promote_verified_alert(store, posting, profile, employer_hosts=hosts,
                                      source=CREDIT)] += 1
    return {name: count for name, count in counts.items() if count}
