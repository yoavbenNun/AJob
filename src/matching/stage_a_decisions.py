"""Authoritative Stage A decision, with no persisted applicant evidence."""
import os
import re

from src.location.commute import classify_job_location, resolve_job_destination
from src.matching.eligibility import credible_student_role_without_verified_requirements, reviewable_student_feed_candidate
from src.matching.resume_matcher import match_resume_to_job
from src.matching.eligibility import credible_student_listing_only, has_verified_part_time_hours
from src.matching.eligibility import STUDENT_EXCLUSION, _FULL_TIME_OR_NO_PART_TIME, requires_prior_work_experience
from src.job_content import clean_job_text, description_problem
from src.scrapers.apple import job_id as apple_job_id
from src.matching.hebrew_student_title import (
    hebrew_senior_title, hebrew_student_title_conflict, is_hebrew_computing_student_title,
)

MISSING_DETAIL = ("possible", "confirm_study_evidence")
PROVIDER_ONLY_SOURCE = "goozali-provider-unverified"

LABELS = {
    ("relevant", "verified_student"): "Student eligibility supported by the posting.",
    ("possible", "confirm_student_requirement"): "Confirm the unresolved eligibility requirement in the employer posting.",
    ("possible", "confirm_study_evidence"): "Student role with computing duties; confirm the employer’s degree or enrollment requirements.",
    ("possible", "confirm_remaining_studies"): "Confirm the employer’s minimum remaining studies.",
    ("possible", "confirm_hours"): "Confirm part-time hours with the employer.",
    ("possible", "confirm_degree_experience"): "Confirm whether your degree is accepted directly or requires relevant experience.",
    ("excluded", "not_reviewable_student"): "Not an evidenced student opportunity for this feed.",
    ("excluded", "location_not_eligible"): "Location is not established as eligible.",
    ("excluded", "candidate_ineligible"): "An eligibility requirement is not met.",
}


def enabled():
    return os.getenv("AJOB_STAGE_A_DECISIONS") == "1"


def apple_formal_student_listing(job):
    """Only exact computing-domain student titles from Apple's official Israel feed."""
    return (
        job.company.casefold() == "apple"
        and job.source == "https://jobs.apple.com/en-il/search?location=israel-ISR"
        and apple_job_id(job.job_url) is not None
        and re.fullmatch(r"formal verification student", job.title.strip(), re.I) is not None
        and classify_job_location(resolve_job_destination(job.location, "")).eligible
    )


def decide_unverified_listing(job):
    return MISSING_DETAIL if apple_formal_student_listing(job) else (None, None)


def decide(job, profile):
    # The explicit identity-bound provider gate is the only route for this
    # third-party-only provenance; generic scanner paths fail closed.
    if job.source == PROVIDER_ONLY_SOURCE:
        return "excluded", "not_reviewable_student"
    place = classify_job_location(resolve_job_destination(job.location, job.description))
    if not place.eligible:
        return "excluded", "location_not_eligible"
    if hebrew_senior_title(job.title) or re.search(
        r"\b(?:senior|staff engineer|principal|manager|team lead(?:er)?|director)\b", job.title, re.I
    ):
        return "excluded", "not_reviewable_student"
    qualifications = clean_job_text(job.requirements).casefold()
    if _FULL_TIME_OR_NO_PART_TIME.search("\n".join((
        job.title.casefold(), clean_job_text(job.description).casefold(), qualifications,
    ))) or requires_prior_work_experience(job):
        return "excluded", "not_reviewable_student"
    hebrew_title = is_hebrew_computing_student_title(job.title)
    if hebrew_title and (
        hebrew_student_title_conflict(job.title, clean_job_text(job.description), qualifications)
        or re.search(STUDENT_EXCLUSION, qualifications)
    ):
        return "excluded", "not_reviewable_student"
    # Restrict linked-degree alternatives to real job detail and adjacent applicant
    # qualifications; a distant department name cannot establish student eligibility.
    detailed_enrollment = (
        not description_problem(job.description)
        and not re.search(r"\b(?:not (?:open|available|suitable) to students|graduates only)\b", qualifications)
        and (
            bool(re.search(r"\b(?:currently pursuing|enrolled in|studying towards?)\b[^.;\n]{0,55}"
                           r"\b(?:related )?computing degree\b", qualifications))
            or (
                bool(re.search(r"\b(?:student|intern(?:ship)?)\b", job.title, re.I))
                and bool(re.search(r"\b(?:computer science|software engineering)\b[^;\n]{0,60}"
                                  r"(?:[.;]\s*)?must remain enrolled\b", qualifications))
            )
        )
    )
    explicit = reviewable_student_feed_candidate(job) or detailed_enrollment
    credible_title_and_duties = credible_student_role_without_verified_requirements(job)
    listing_only = credible_student_listing_only(job)
    formal_student = (
        apple_formal_student_listing(job)
        and not description_problem(job.description, job.requirements)
        and re.search(r"\b(?:model checking|rtl|verilog)\b", clean_job_text(job.description), re.I)
        and not re.search(STUDENT_EXCLUSION + r"|\b(?:graduates only|graduated applicants only)\b", qualifications)
    )
    if formal_student and not explicit:
        match = match_resume_to_job(profile, job)
        if match.eligibility_status == "ineligible":
            return "excluded", "candidate_ineligible"
        return "possible", "confirm_study_evidence"
    if not (explicit or credible_title_and_duties or listing_only or hebrew_title):
        return "excluded", "not_reviewable_student"
    match = match_resume_to_job(profile, job)
    if not match.eligible or match.eligibility_status == "ineligible":
        return "excluded", "candidate_ineligible"
    # An employer can accept another degree only with extra experience.
    # That is neither universal past-work exclusion nor verified eligibility.
    alternative = re.search(
        r"\b(?:alternative|other|different) degrees?\b[^.;\n]{0,90}\b(?:with|if)\b[^.;\n]{0,70}\bexperience\b",
        qualifications,
    )
    if alternative:
        direct_fields = ("computer science", "software engineering", "electrical engineering",
                         "computer engineering", "information systems", "data science")
        direct_clause = qualifications[:alternative.start()]
        curriculum = profile.education.casefold()
        if not any(field in direct_clause and field in curriculum for field in direct_fields):
            return "possible", "confirm_degree_experience"
    if not explicit:
        return "possible", "confirm_study_evidence"
    if match.eligibility_status == "student_eligible":
        hours_condition = re.search(
            r"\b(?:minimum|required|mandatory) (?:weekly )?(?:availability|working hours|hours)\b"
            r"|\b(?:schedule|hours|availability)\s+(?:will be|to be)\s+(?:confirmed|agreed|determined)\b",
            qualifications,
        )
        if hours_condition and not has_verified_part_time_hours(job):
            return "possible", "confirm_hours"
        return "relevant", "verified_student"
    if match.eligibility_status == "potentially_eligible":
        if any(re.search(r"until graduation required|academic terms are not documented", explanation) for explanation in match.eligibility_reasons):
            return "possible", "confirm_remaining_studies"
        return "possible", "confirm_student_requirement"
    return None, None


def stored(job):
    pair = (job.stage_a_classification, job.stage_a_reason)
    if job.source == PROVIDER_ONLY_SOURCE and pair != MISSING_DETAIL:
        # A malformed third-party-only row must never display as verified.
        return pair if pair in LABELS and pair[0] == "excluded" else (None, None)
    return pair if pair in LABELS else (None, None)


def reason(job):
    if job.source == PROVIDER_ONLY_SOURCE and stored(job) == MISSING_DETAIL:
        return "Goozali listing; confirm employer details, work hours and student eligibility."
    if (stored(job) == MISSING_DETAIL and not job.description and not job.requirements
            and apple_formal_student_listing(job)):
        return "Official student listing; full details could not be verified. Confirm eligibility and requirements."
    return LABELS.get(stored(job), "")
