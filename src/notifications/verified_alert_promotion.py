"""Opt-in bridge for independently verified employer detail, not alert hints."""
from dataclasses import dataclass
import os
from typing import Literal, Mapping
from urllib.parse import urlsplit

from src.job_content import clean_job_text, description_problem
from src.matching.stage_a_decisions import decide, enabled as stage_a_enabled
from src.models import JobPosting, ResumeProfile
from src.storage.scan_store import ScanStore
from src.urls import canonical_url


@dataclass(frozen=True, slots=True)
class VerifiedEmployerPosting:
    """Emitted only by a trusted verifier after resolving a unique open requisition.

    The resolver must verify the employer/ATS tenant and requisition, then use
    the same identity URL as the scanner, without alert tracking parameters.
    Never instantiate directly from raw mail or the alert preview read contract.
    """
    company: str
    requisition_id: str
    canonical_job_url: str
    title: str
    location: str
    description: str
    requirements: str


PromotionStatus = Literal["disabled", "invalid", "excluded", "duplicate", "inserted"]


def promote_verified_alert(
    store: ScanStore,
    posting: VerifiedEmployerPosting,
    profile: ResumeProfile,
    *,
    employer_hosts: Mapping[str, frozenset[str]],
    source: Literal["verified-employer-alert", "Jobs data: Goozali"] = "verified-employer-alert",
) -> PromotionStatus:
    """Insert a normal card, without an email or any touch to an existing job.

    No production caller is wired. Both this feature and the shared Stage A
    reader must be enabled before a deployment can use it.
    """
    if source not in {"verified-employer-alert", "Jobs data: Goozali"}:
        return "invalid"
    flag = ("AJOB_GOOZALI_INGESTION" if source == "Jobs data: Goozali"
            else "AJOB_VERIFIED_ALERT_PROMOTION")
    if os.getenv(flag) != "1" or not stage_a_enabled():
        return "disabled"
    if not all(field.strip() for field in (posting.company, posting.requisition_id,
                                           posting.title, posting.location)):
        return "invalid"
    try:
        url = canonical_url(posting.canonical_job_url)
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.port not in (None, 443) or parts.username is not None
                or parts.password is not None or parts.hostname not in employer_hosts.get(posting.company, ())
                or not parts.path or any(c.isspace() or c == "\\" for c in posting.canonical_job_url)):
            return "invalid"
    except ValueError:
        return "invalid"
    description = clean_job_text(posting.description)
    requirements = clean_job_text(posting.requirements)
    if not requirements or description_problem(description, requirements):
        return "invalid"
    job = JobPosting(posting.title.strip(), posting.company, posting.location.strip(),
                     url, description, requirements, source=source)
    classification, reason = decide(job, profile)
    if classification not in {"relevant", "possible"}:
        return "excluded"

    # Existing schema/role; neither UPDATE nor notification_outbox is used.
    with store.transaction():
        store.validate_write()
        if store._earnix_alias_ids(job):
            return "duplicate"
        inserted = store.execute("""INSERT INTO job_postings
                (title,company,location,job_url,description,requirements,source,discovered_at,
                 is_relevant,status,stage_a_classification,stage_a_reason)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_url) DO NOTHING RETURNING id""",
            (job.title, job.company, job.location, job.job_url, job.description, job.requirements,
             job.source, job.discovered_at.isoformat(), True if store.postgres else 1,
             job.status, classification, reason),
        ).fetchone()
        return "inserted" if inserted else "duplicate"
