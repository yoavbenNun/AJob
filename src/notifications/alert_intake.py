"""Isolated intake boundary for future employer job-alert integrations.

No mailbox, sender verification, network, database, classification or scheduler
integration. A future approved adapter must authenticate the sender and bind it
to an employer before constructing AlertItem. Alert text alone cannot do that.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Iterable
from urllib.parse import urlsplit

from src.location.commute import classify_job_location
from src.models import Company
from src.scrapers.workday_details import workday_parts, workday_urls

# Exact configured tenants/sites only. Other public portals and redirect links
# require grounded identity evidence before they may enter this allowlist.
_BOARDS = {
    "NVIDIA": "nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite",
    "Intel": "intel.wd1.myworkdayjobs.com/en-US/External",
    "Marvell": "marvell.wd1.myworkdayjobs.com/en-US/MarvellCareers",
    "KLA": "kla.wd1.myworkdayjobs.com/en-US/Israel",
    "F5": "ffive.wd5.myworkdayjobs.com/en-US/f5jobs",
    "Motorola Solutions": "motorolasolutions.wd5.myworkdayjobs.com/en-US/Careers",
    "Red Hat": "redhat.wd5.myworkdayjobs.com/en-US/Jobs",
    "Clarivate": "clarivate.wd3.myworkdayjobs.com/en-US/Clarivate_Careers",
    "Cisco": "cisco.wd5.myworkdayjobs.com/en-US/Cisco_Careers",
}
_JOB_TAIL = re.compile(r"[A-Za-z0-9_./~-]+_([A-Za-z0-9-]*[0-9][A-Za-z0-9-]*)")


@dataclass(frozen=True, slots=True)
class AlertItem:
    """Synthetic normalized item, not a raw provider email format."""

    company: str
    authenticated_company: str | None
    received_at: datetime
    title: str
    url: str
    location: str = ""


@dataclass(frozen=True, slots=True)
class AlertHint:
    """Unclassified lead only; no dashboard status or proof of full coverage."""

    company: str
    requisition: str
    title: str
    url: str
    location_evidence: str
    received_at: datetime
    coverage: str = "partial"
    classification: str = "unclassified"


def _clean_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str) or len(value) > limit:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None
    return " ".join(value.split())


def _identity(item: AlertItem, company: Company) -> tuple[str, str] | None:
    if not isinstance(item.url, str) or len(item.url) > 2048:
        return None
    # No redirects, wrapped links, encoded paths, credentials, unknown query
    # semantics or fragments: no inference until real samples establish them.
    if any(ch.isspace() or ord(ch) < 32 or ch in "%\\?#" for ch in item.url):
        return None
    if company.careers_url != "https://" + _BOARDS[item.company]:
        return None
    try:
        origin, _ = workday_parts(company.careers_url)
        parts = urlsplit(item.url)
        if parts.scheme != "https" or parts.netloc.casefold() != origin.netloc.casefold():
            return None
        if parts.hostname.casefold() not in company.allowed_job_hosts:
            return None
        public, _ = workday_urls(company.careers_url, item.url)
        tail = urlsplit(public).path.split("/job/", 1)[1].rstrip("/")
        match = _JOB_TAIL.fullmatch(tail)
        if not match:
            return None
        return match.group(1).casefold(), public
    except (ValueError, AttributeError, IndexError):
        return None


def _location_evidence(location: str) -> str:
    # A raw alert location is not verified geography. Split alternatives and
    # comma-separated labels so a known foreign option cannot be masked by an
    # Israeli option. Require explicit country evidence and no unknown labels
    # even to retain an Israeli claim.
    labels = [part.strip() for part in re.split(r"[;,/]", location) if part.strip()]
    statuses = [classify_job_location(label).status for label in labels]
    if "outside_israel" in statuses:
        return "foreign"
    if (statuses and all(status == "israel" for status in statuses)
            and any(label.casefold() in {"israel", "\u05d9\u05e9\u05e8\u05d0\u05dc"} for label in labels)):
        return "israel_claimed"
    return "unknown"


def intake_alerts(
    items: Iterable[AlertItem],
    companies: Iterable[Company],
    *,
    now: datetime,
    max_age: timedelta = timedelta(days=3),
) -> tuple[AlertHint, ...]:
    """Return only recent authenticated, grounded and deduplicated hints.

    A missing or ambiguous location is unknown; even explicit Israel is a
    claim, not independently verified geography. Hints remain unclassified
    regardless of title, and cannot enter Needs Review or Relevant. Conflicting
    aliases, including known-foreign evidence, are discarded regardless of order.
    """
    if now.utcoffset() is None or max_age <= timedelta(0):
        raise ValueError("A timezone-aware reference and positive age are required")
    config = {c.name: c for c in companies
              if isinstance(c, Company) and c.enabled
              and isinstance(c.name, str) and c.name in _BOARDS}
    accepted: dict[tuple[str, str], AlertHint] = {}
    conflicts: set[tuple[str, str]] = set()
    for item in items:
        if (not isinstance(item, AlertItem) or not isinstance(item.company, str)
                or not isinstance(item.authenticated_company, str)
                or item.company not in config or item.authenticated_company != item.company):
            continue
        if not isinstance(item.received_at, datetime) or item.received_at.utcoffset() is None:
            continue
        if not now - max_age <= item.received_at <= now:
            continue
        title = _clean_text(item.title, 300)
        location = _clean_text(item.location, 300)
        if not title or location is None:
            continue
        identity = _identity(item, config[item.company])
        if identity is None:
            continue
        requisition, url = identity
        evidence = _location_evidence(location)
        key = (item.company, requisition)
        if evidence == "foreign":
            # Record the identity before dropping foreign evidence. Otherwise
            # an Israeli alias could survive depending on input order.
            conflicts.add(key)
            continue
        hint = AlertHint(item.company, requisition, title, url, evidence, item.received_at)
        previous = accepted.get(key)
        if previous and (previous.title, previous.location_evidence) != (title, evidence):
            conflicts.add(key)
        elif previous is None or previous.received_at < hint.received_at:
            accepted[key] = hint
    return tuple(hint for key, hint in accepted.items() if key not in conflicts)
