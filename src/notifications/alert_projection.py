"""Pure alert lead projection proof, intentionally separate from posting storage.

Future integrations must establish provenance independently of mail. This module
does not fetch details, connect to mailboxes, create postings or add dashboard tabs.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from src.job_content import description_problem
from src.matching.stage_a_decisions import LABELS, decide
from src.models import Company, JobPosting, ResumeProfile
from src.notifications.alert_intake import AlertHint, AlertItem, _BOARDS, _identity, intake_alerts


@dataclass(frozen=True, slots=True)
class VerifiedEmployerDetail:
    """Trusted synthetic adapter contract, never inferred from an alert body."""

    job: JobPosting
    authenticated_company: str


@dataclass(frozen=True, slots=True)
class AlertLead:
    """Read-only projection suitable for a distinct future alerts view."""

    hint: AlertHint
    preview_classification: str = "unclassified"
    preview_reason: str = "needs_verified_employer_detail"
    reason_label: str = "Employer posting and eligibility still need independent verification."


def _key(hint: AlertHint) -> tuple[str, ...]:
    if hint.requisition.startswith("linkedin:"):
        return ("linkedin", hint.requisition)
    return ("workday", hint.company, hint.requisition)


def _claim(hint: AlertHint) -> tuple[str, str, str, str]:
    return (hint.company, hint.title, hint.claimed_location.casefold(), hint.location_evidence)


def project_alert_leads(
    hints: Iterable[AlertHint],
    verified_details: Iterable[VerifiedEmployerDetail],
    companies: Iterable[Company],
    *,
    profile: ResumeProfile | None,
    now: datetime,
) -> tuple[AlertLead, ...]:
    """Deduplicate cross-message hints and compute optional preview decisions.

    This demonstration accepts only the normalized outputs of the existing
    intake boundary. LinkedIn IDs cannot be equated to employer requisitions:
    until an independent mapping exists, these stay unclassified. Even an
    employer preview is not a stored job status, an inbox addition or a digest.
    """
    config = tuple(companies)
    by_company = {c.name: c for c in config if c.enabled and c.name in _BOARDS}
    leads: dict[tuple[str, ...], AlertHint] = {}
    conflicts: set[tuple[str, ...]] = set()
    for hint in hints:
        key = _key(hint)
        previous = leads.get(key)
        if previous is not None and _claim(previous) != _claim(hint):
            conflicts.add(key)
        elif previous is None or previous.received_at < hint.received_at:
            leads[key] = hint

    # Require evidence independently grounded to the configured official
    # requisition and the same claimed title/location. Never manufacture a
    # JobPosting from the partial alert text.
    details: dict[tuple[str, ...], tuple[AlertHint, JobPosting]] = {}
    detail_conflicts: set[tuple[str, ...]] = set()
    for evidence in verified_details:
        job = evidence.job
        company = by_company.get(job.company)
        if company is None or evidence.authenticated_company != job.company:
            continue
        item = AlertItem(job.company, evidence.authenticated_company, now,
                         job.title, job.job_url, job.location)
        identity = _identity(item, company)
        if identity is None:
            continue
        key = ("workday", job.company, identity[0])
        normalized = intake_alerts([item], config, now=now)
        if (len(normalized) != 1 or not job.description.strip() or not job.requirements.strip()
                or description_problem(job.description) or description_problem(job.requirements)):
            # Record a credible ID even when the claimed detail is foreign or
            # incomplete. A conflicting verified copy must not win by order.
            detail_conflicts.add(key)
            continue
        detail = normalized[0]
        prior = details.get(key)
        if prior and (_claim(prior[0]), prior[1].description, prior[1].requirements) != (
            _claim(detail), job.description, job.requirements
        ):
            detail_conflicts.add(key)
        else:
            details[key] = (detail, job)

    output: list[AlertLead] = []
    for key, hint in leads.items():
        if key in conflicts:
            continue
        candidate = details.get(key)
        if (profile is None or key in detail_conflicts or candidate is None
                or hint.location_evidence != "israel_claimed"
                or _claim(hint) != _claim(candidate[0])):
            output.append(AlertLead(hint))
            continue
        decision = decide(candidate[1], profile)
        if decision in LABELS:
            output.append(AlertLead(hint, decision[0], decision[1], LABELS[decision]))
        else:
            output.append(AlertLead(hint))
    return tuple(output)
