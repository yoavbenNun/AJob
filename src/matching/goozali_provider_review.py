"""Conservative, pure gate for employer-unverified Goozali listings.

The trusted integration composes this gate with its curated provider identity
resolver. Provider IDs, title, content and URL claims alone are not assurance.
This module does not fetch listings, persist data, mutate a job, or send mail.
"""
from dataclasses import replace
import re
import unicodedata
from typing import Callable, Protocol
from urllib.parse import urlsplit

from src.job_content import clean_job_text, description_problem
from src.location.commute import _ISRAEL_LOCATION_LABELS, classify_job_location
from src.matching.eligibility import (
    STUDENT_EXCLUSION,
    _FULL_TIME_OR_NO_PART_TIME,
    candidate_is_studying,
    requires_prior_work_experience,
)
from src.matching.hebrew_student_title import (
    hebrew_senior_title,
    hebrew_student_title_conflict,
    is_hebrew_computing_student_title,
)
from src.matching.stage_a_decisions import MISSING_DETAIL, PROVIDER_ONLY_SOURCE, decide
from src.models import JobPosting, ResumeProfile


class ProviderListingEvidence(Protocol):
    """Structural shape of the normalized Goozali adapter hint, not authority."""

    provider_id: str
    company: str
    title: str
    city: str
    apply_url: str
    about_role: str
    requirements: str
    employment_type: str
    experience_min: int | None
    posted_on_goozali: bool
    seniority_conflict: bool
    detail_confirmed: bool


class ProviderIdentity(Protocol):
    company: str
    namespace: str
    requisition_id: str
    canonical_url: str


IdentityResolver = Callable[[str, str], ProviderIdentity | None]

_EXCLUDED = ("excluded", "not_reviewable_student")
_LOCATION_EXCLUDED = ("excluded", "location_not_eligible")
_INELIGIBLE = ("excluded", "candidate_ineligible")

# Require both an explicit student/intern title and a concrete computing role.
# "Student", "Intern", "Engineer" and similarly generic titles never suffice.
_STUDENT_TITLE = re.compile(r"\b(?:students?|intern(?:ship)?s?)\b", re.I)
_COMPUTING_TITLE = re.compile(
    r"\b(?:software|sw|computer science|backend|back[ -]end|frontend|"
    r"front[ -]end|full[ -]stack|developer|programming|algorithms?|embedded|"
    r"firmware|devops|site reliability|qa automation|data engineer|"
    r"data science|machine learning|ai engineer|security research|"
    r"formal verification)\b", re.I
)
_SENIOR_TITLE = re.compile(
    r"\b(?:senior|sr\.?|staff|principal|lead(?:er)?|manager|director|architect|"
    r"head of|chief|vp|vice president)\b", re.I
)
_STUDENT_CONTRADICTION = re.compile(
    STUDENT_EXCLUSION
    + r"|\b(?:no students?|graduates only|graduated applicants only|"
    r"not (?:a )?student (?:role|position|job)|"
    r"not (?:open|available|eligible|suitable|offered|permitted) (?:to|for) (?:current )?students?|"
    r"must not be (?:a student|currently enrolled)|students? (?:are )?not accepted)\b",
    re.I
)
_JERUSALEM = re.compile(r"\b(?:jerusalem|yerushalayim|\u05d9\u05e8\u05d5\u05e9\u05dc\u05d9\u05dd)\b", re.I)
_FULL_TIME_METADATA = re.compile(
    r"\bfull[\s_-]*time\b|\b\u05de\u05e9\u05e8\u05d4\s+\u05de\u05dc\u05d0\u05d4\b",
    re.I
)


# Additional *current-role obligations* for provider-only full details. Do
# not treat an isolated mention of full-time employment after graduation
# or an optional future conversion as a present schedule requirement.
_PROVIDER_FULL_TIME_OBLIGATION = re.compile(
    r"\b(?:time type|employment type|job type|(?:work(?:ing)? )?schedule)\s*:\s*full[-\s]+time\b"
    r"|\bfull[-\s]+time\s+work\s+only\b"
    r"|\b(?:this|the|our)\s+(?:internship|role|position|job|student position)"
    r"\s+(?:requires?|follows?|demands?|is|will be)\s+(?:(?:on|under)\s+)?(?:an?\s+)?"
    r"full[-\s]+time\s+(?:employment|schedule|basis|commitment)\b"
    r"|\b(?:interns?|students?|applicants?|candidates?|you)\s+must\s+be\s+full[-\s]+time\b"
    r"|\bfull[-\s]+time\s+(?:employment|schedule|basis|commitment)\s+(?:is\s+)?required\b"
    r"|\b(?:work(?:ing)? )?schedule\s+is\s+full[-\s]+time\b",
    re.I,
)


def _explicit_provider_full_time(body: str) -> bool:
    return bool(_FULL_TIME_OR_NO_PART_TIME.search(body.casefold())
                or _PROVIDER_FULL_TIME_OBLIGATION.search(body))


def _normalized_text(value: str) -> str:
    return " ".join(value.split())


def _bound_content(job: JobPosting, evidence: ProviderListingEvidence) -> bool:
    # The adapter folds whitespace. Permit only that and the canonical
    # cleaner's removal of page chrome; no extra facts can be injected.
    return (
        _normalized_text(job.title) == _normalized_text(evidence.title)
        and _normalized_text(job.location) == _normalized_text(evidence.city)
        and _normalized_text(clean_job_text(job.description))
        == _normalized_text(clean_job_text(evidence.about_role))
        and _normalized_text(clean_job_text(job.requirements))
        == _normalized_text(clean_job_text(evidence.requirements))
    )


def _location_label(value: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", value).casefold()).split())


_COUNTRY_LABELS = {"israel", "isr", "\u05d9\u05e9\u05e8\u05d0\u05dc"}
_CITY_LABELS = {_location_label(label) for label in _ISRAEL_LOCATION_LABELS} - _COUNTRY_LABELS
_CITY_LABELS |= {"tel aviv yafo", "tel aviv jaffa", "petach tikva", "petah tiqwa", "yokneam illit"}


def _eligible_location(city: str) -> bool:
    # Unlike a verified employer record, a provider-only listing cannot
    # establish unrestricted remote policy or resolve mixed-country/location
    # alternatives. Require explicit known non-Jerusalem Israeli city labels.
    # A country label alone leaves the excluded-city question unresolved.
    if _JERUSALEM.search(unicodedata.normalize("NFKC", city)):
        return False
    options = [value.strip() for value in re.split(r";|\s+/\s+", city)]
    for value in options:
        if classify_job_location(value).status != "israel":
            return False
        parts = [_location_label(part) for part in value.split(",")]
        if not parts or not any(part in _CITY_LABELS for part in parts):
            return False
        if not all(part in (_CITY_LABELS | _COUNTRY_LABELS) for part in parts):
            # E.g. "Berlin, Israel" and unknown mixed labels are not evidence.
            return False
    return bool(options)


_EXPLICIT_LOCATION = re.compile(r"\b(?:job |work )?location\s*:\s*([^.;\n]{1,100})", re.I)


def provider_detail_worthy(hint, *, resolve_identity) -> bool:
    """Narrow high-signal prefilter for a paid provider detail call, not a decision."""
    try:
        if hint.posted_on_goozali is not False or hint.seniority_conflict is not False:
            return False
        if hint.experience_min is not None and (type(hint.experience_min) is not int
                                                or hint.experience_min != 0):
            return False
        identity = resolve_identity(hint.company, hint.apply_url)
        if identity is None or not _eligible_location(hint.city):
            return False
        title = unicodedata.normalize("NFKC", hint.title)
        if not (is_hebrew_computing_student_title(title)
                or (_STUDENT_TITLE.search(title) and _COMPUTING_TITLE.search(title))):
            return False
        job = JobPosting(title, identity.company, hint.city, identity.canonical_url,
                         clean_job_text(hint.about_role), clean_job_text(hint.requirements))
        body = "\n".join((title, job.description, job.requirements)).casefold()
        return not (_SENIOR_TITLE.search(title) or hebrew_senior_title(title)
                    or _STUDENT_CONTRADICTION.search(body)
                    or _explicit_provider_full_time(body)
                    or requires_prior_work_experience(job))
    except (AttributeError, TypeError, ValueError):
        return False


def decide_provider_review(
    job: JobPosting,
    profile: ResumeProfile,
    evidence: ProviderListingEvidence,
    *,
    resolve_identity: IdentityResolver,
) -> tuple[str, str]:
    """Return only a Needs Review pair or an existing exclusion.

    Production callers must supply the curated internal
    trusted_provider_job_identity resolver, never a boolean or a raw
    provider assertion that a URL is official. Resolve the original provider
    company/URL anew and bind its canonical company and requisition URL to
    the normalized job. The registry verifies URL identity only, not current
    first-party posting availability or eligibility.
    """
    if job.source != PROVIDER_ONLY_SOURCE or job.status != "new":
        return _EXCLUDED
    try:
        fields = (
            evidence.provider_id, evidence.company, evidence.title, evidence.city,
            evidence.apply_url, evidence.about_role, evidence.requirements,
            evidence.employment_type,
        )
        if not all(type(value) is str for value in fields):
            return _EXCLUDED
        if not all(value.strip() for value in fields[:5]):
            return _EXCLUDED
        if (evidence.posted_on_goozali is not False or evidence.seniority_conflict is not False
                or evidence.detail_confirmed is not True):
            # Member-posted content is not sufficient for this gate.
            return _EXCLUDED
        minimum = evidence.experience_min
        if minimum is not None and (type(minimum) is not int or minimum != 0):
            return _EXCLUDED
        if not _bound_content(job, evidence):
            return _EXCLUDED
        identity = resolve_identity(evidence.company, evidence.apply_url)
        if (identity is None or identity.company != job.company
                or identity.canonical_url != job.job_url
                or not all(type(value) is str and value.strip()
                           for value in (identity.namespace, identity.requisition_id))):
            return _EXCLUDED
        parts = urlsplit(identity.canonical_url)
        if (parts.scheme != "https" or not parts.hostname or not parts.path
                or parts.username is not None or parts.password is not None
                or parts.port not in (None, 443) or parts.fragment):
            return _EXCLUDED
    except (AttributeError, TypeError, ValueError):
        return _EXCLUDED

    if not _eligible_location(job.location):
        return _LOCATION_EXCLUDED
    title = unicodedata.normalize("NFKC", job.title)
    description = clean_job_text(job.description)
    requirements = clean_job_text(job.requirements)
    if any(not _eligible_location(value.strip()) for value in
           _EXPLICIT_LOCATION.findall(description + "\n" + requirements)):
        return _LOCATION_EXCLUDED
    # Goozali's structured Full Time label has been observed to contradict
    # original employer text. It is never positive eligibility evidence:
    # only the exact full original detail can route this job to manual review.
    # Preserve raw detail boundaries to catch explicit full-time headers.
    body = "\n".join((title, evidence.about_role, evidence.requirements,
                      description, requirements)).casefold()
    if (
        (_FULL_TIME_METADATA.search(evidence.employment_type)
         and " ".join(evidence.employment_type.casefold().split()) != "full time")
        or _explicit_provider_full_time(body)
        or _SENIOR_TITLE.search(title)
        or hebrew_senior_title(title)
        or hebrew_student_title_conflict(title, description, requirements)
        or _STUDENT_CONTRADICTION.search(body)
        or requires_prior_work_experience(job)
    ):
        return _EXCLUDED
    if not (
        is_hebrew_computing_student_title(title)
        or (_STUDENT_TITLE.search(title) and _COMPUTING_TITLE.search(title))
    ):
        return _EXCLUDED
    if not isinstance(profile, ResumeProfile) or not candidate_is_studying(profile):
        return _INELIGIBLE

    # A captured error/challenge page is not a credible title-only record.
    # Genuine missing description still follows canonical title-only policy.
    if not description or description_problem(description, requirements):
        return _EXCLUDED
    # Canonical Stage A fails closed for this provenance marker by design.
    # Assess a neutral, non-mutating copy using the unchanged classifier and
    # local matcher; never change a score, threshold, or eligibility rule.
    classification, reason = decide(replace(job, source=""), profile)
    if classification in {"relevant", "possible"}:
        return MISSING_DETAIL
    if classification == "excluded":
        return classification, reason
    return _EXCLUDED
