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
    claimed_location: str = ""



@dataclass(frozen=True, slots=True)
class AlertBatch:
    """Normalized trusted intake result, including IDs that must stay blocked."""

    hints: tuple[AlertHint, ...]
    blocked_keys: tuple[tuple[str, ...], ...] = ()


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


def intake_alert_batch(
    items: Iterable[AlertItem],
    companies: Iterable[Company],
    *,
    now: datetime,
    max_age: timedelta = timedelta(days=3),
) -> AlertBatch:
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
        identity = _identity(item, config[item.company])
        if identity is None:
            continue
        requisition, url = identity
        key = (item.company, requisition)
        if not title or location is None:
            conflicts.add(key)
            continue
        evidence = _location_evidence(location)
        if evidence == "foreign":
            # Record the identity before dropping foreign evidence. Otherwise
            # an Israeli alias could survive depending on input order.
            conflicts.add(key)
            continue
        hint = AlertHint(item.company, requisition, title, url, evidence, item.received_at,
                         claimed_location=location)
        previous = accepted.get(key)
        if previous and (previous.title, previous.claimed_location.casefold()) != (title, location.casefold()):
            conflicts.add(key)
        elif previous is None or previous.received_at < hint.received_at:
            accepted[key] = hint
    return AlertBatch(
        tuple(hint for key, hint in accepted.items() if key not in conflicts),
        tuple(sorted(("workday", company, requisition) for company, requisition in conflicts)),
    )


def intake_alerts(items, companies, *, now, max_age=timedelta(days=3)):
    """Compatibility view for callers that do not persist rejection evidence."""
    return intake_alert_batch(items, companies, now=now, max_age=max_age).hints


_LINKEDIN_PATH = re.compile(r"/(?:comm/)?jobs/view/([0-9]{10})/?")
_LINKEDIN_LINK = "View job:"
_LINKEDIN_SEPARATOR = re.compile(r"(?m)^-{10,}[ \t]*$")


def _linkedin_identity(url: str) -> tuple[str, str] | None:
    if len(url) > 2048 or any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc.casefold() != "www.linkedin.com":
            return None
        match = _LINKEDIN_PATH.fullmatch(parts.path)
        if match is None:
            return None
        job_id = match.group(1)
        return "linkedin:" + job_id, "https://www.linkedin.com/jobs/view/" + job_id
    except ValueError:
        return None


def intake_linkedin_creation_batch(
    body: str,
    *,
    authenticated_provider: str | None,
    received_at: datetime,
    now: datetime,
    max_age: timedelta = timedelta(days=3),
) -> AlertBatch:
    """Parse only observed creation-alert plain-text cards, not raw mail/HTML.

    Authentication must be established independently by a future trusted
    adapter; a claim in the body or an arbitrary email header is not proof.
    This parser is distinct from the observed daily format below; mailbox integration remains unverified.
    """
    if now.utcoffset() is None or max_age <= timedelta(0):
        raise ValueError("A timezone-aware reference and positive age are required")
    if (authenticated_provider != "linkedin.com" or not isinstance(body, str)
            or len(body) > 100_000 or not isinstance(received_at, datetime)
            or received_at.utcoffset() is None
            or not now - max_age <= received_at <= now):
        return AlertBatch(())
    normalized = body.replace("\r\n", "\n")
    if "\r" in normalized:
        return AlertBatch(())
    if not normalized.startswith("Your job alert has been created:"):
        return AlertBatch(())
    accepted: dict[str, tuple[AlertHint, str]] = {}
    conflicts: set[str] = set()
    for block in _LINKEDIN_SEPARATOR.split(normalized):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        links = [index for index, line in enumerate(lines) if line.startswith(_LINKEDIN_LINK)]
        if not links:
            continue
        identities = [_linkedin_identity(lines[index][len(_LINKEDIN_LINK):].strip())
                      for index in links]
        valid_ids = {identity[0] for identity in identities if identity is not None}
        if len(valid_ids) != 1 or any(identity is None for identity in identities):
            conflicts.update(valid_ids)
            continue
        # Repeated link-only lines may correspond to the same card; no HTML
        # parsing, URL following or arbitrary extraction from other links.
        if links != list(range(links[0], links[-1] + 1)):
            conflicts.update(valid_ids)
            continue
        start = links[0]
        if start and lines[start - 1] == "This company is actively hiring":
            start -= 1
        # The first card follows the creation heading and notification
        # sentence; the other cards have exactly the three preceding fields.
        prefix = lines[:start]
        if prefix and prefix[0].startswith("Your job alert has been created:"):
            prefix = prefix[2:] if len(prefix) >= 2 and prefix[1].startswith(
                "You") and "notifications" in prefix[1] else []
        if len(prefix) != 3:
            conflicts.update(valid_ids)
            continue
        title, company, location = (_clean_text(value, 300) for value in prefix)
        if not title or not company or not location:
            conflicts.update(valid_ids)
            continue
        requisition, url = identities[0]
        evidence = _location_evidence(location)
        if evidence == "foreign":
            conflicts.add(requisition)
            continue
        hint = AlertHint(company, requisition, title, url, evidence, received_at,
                         claimed_location=location)
        candidate = hint, location.casefold()
        if requisition in accepted and accepted[requisition] != candidate:
            conflicts.add(requisition)
        else:
            accepted[requisition] = candidate
    return AlertBatch(
        tuple(hint for key, (hint, _) in accepted.items() if key not in conflicts),
        tuple(sorted(("linkedin", key) for key in conflicts)),
    )


def intake_linkedin_creation_text(body, *, authenticated_provider, received_at, now,
                                  max_age=timedelta(days=3)):
    """Compatibility view for callers that do not persist rejection evidence."""
    return intake_linkedin_creation_batch(
        body, authenticated_provider=authenticated_provider, received_at=received_at,
        now=now, max_age=max_age,
    ).hints


_DAILY_TAG = re.compile(r"(?:This company is actively hiring|[0-9]{1,6} company alumni)")
_DAILY_INTRO = re.compile(
    r'(.{1,300}) is hiring for a (.{1,300}) role\. This is based on your alert for '
    r'(?:\u201c[^\u201d]{1,300}\u201d|"[^"]{1,300}")\.'
)


def intake_linkedin_daily_batch(
    body: str, *, authenticated_provider: str | None, received_at: datetime,
    now: datetime, max_age: timedelta = timedelta(days=3),
) -> AlertBatch:
    """Parse the observed one-card daily alert text; never retain greeting/search.

    Unsupported templates remain unprocessed. Only the future trusted adapter
    can establish provider authentication, as with creation alerts.
    """
    if now.utcoffset() is None or max_age <= timedelta(0):
        raise ValueError("A timezone-aware reference and positive age are required")
    if (authenticated_provider != "linkedin.com" or not isinstance(body, str)
            or len(body) > 100_000 or not isinstance(received_at, datetime)
            or received_at.utcoffset() is None
            or not now - max_age <= received_at <= now):
        return AlertBatch(())
    normalized = body.replace("\r\n", "\n")
    if "\r" in normalized:
        return AlertBatch(())
    blocks = _LINKEDIN_SEPARATOR.split(normalized, maxsplit=1)
    if len(blocks) != 2:
        return AlertBatch(())
    lines = [line.strip() for line in blocks[0].splitlines() if line.strip()]
    if (len(lines) < 6 or not re.fullmatch(r"Hi .{1,300},", lines[0])
            or (intro := _DAILY_INTRO.fullmatch(lines[1])) is None):
        return AlertBatch(())
    # Only parse the observed daily card; footer links never enter intake.
    links = [index for index, line in enumerate(lines) if line.startswith(_LINKEDIN_LINK)]
    if not links:
        return AlertBatch(())
    identities = [_linkedin_identity(lines[i][len(_LINKEDIN_LINK):].strip()) for i in links]
    keys = {identity[0] for identity in identities if identity is not None}

    def blocked() -> AlertBatch:
        return AlertBatch((), tuple(sorted(("linkedin", key) for key in keys)))

    if (len(keys) != 1 or any(identity is None for identity in identities)
            or links != list(range(links[0], len(lines)))):
        return blocked()
    fields = lines[2:links[0]]
    if len(fields) < 3 or len(fields) > 5:
        return blocked()
    title, company, location = (_clean_text(value, 300) for value in fields[:3])
    intro_company, intro_title = (_clean_text(value, 300) for value in intro.groups())
    if (not title or not company or not location or company != intro_company or title != intro_title
            or any(_DAILY_TAG.fullmatch(tag) is None for tag in fields[3:])):
        return blocked()
    evidence = _location_evidence(location)
    if evidence == "foreign":
        return blocked()
    requisition, url = identities[0]
    return AlertBatch((AlertHint(company, requisition, title, url, evidence, received_at,
                                 claimed_location=location),))
