"""Authoritative Stage A decision, with no persisted applicant evidence."""
import os
import re

from src.location.commute import classify_job_location, resolve_job_destination
from src.matching.eligibility import credible_student_role_without_verified_requirements, reviewable_student_feed_candidate
from src.matching.resume_matcher import match_resume_to_job

LABELS = {
    ("relevant", "verified_student"): "Student eligibility supported by the posting.",
    ("possible", "confirm_student_requirement"): "Confirm the unresolved eligibility requirement in the employer posting.",
    ("possible", "confirm_study_evidence"): "Student role with computing duties; confirm the employer’s degree or enrollment requirements.",
    ("excluded", "not_reviewable_student"): "Not an evidenced student opportunity for this feed.",
    ("excluded", "location_not_eligible"): "Location is not established as eligible.",
    ("excluded", "candidate_ineligible"): "An eligibility requirement is not met.",
}


def enabled():
    return os.getenv("AJOB_STAGE_A_DECISIONS") == "1"


def decide(job, profile):
    place = classify_job_location(resolve_job_destination(job.location, job.description))
    if not place.eligible:
        return "excluded", "location_not_eligible"
    if re.search(r"\b(?:senior|staff engineer|principal|manager|team lead(?:er)?|director)\b", job.title, re.I):
        return "excluded", "not_reviewable_student"
    explicit = reviewable_student_feed_candidate(job)
    if not explicit and not credible_student_role_without_verified_requirements(job):
        return "excluded", "not_reviewable_student"
    match = match_resume_to_job(profile, job)
    if not match.eligible or match.eligibility_status == "ineligible":
        return "excluded", "candidate_ineligible"
    if not explicit:
        return "possible", "confirm_study_evidence"
    if match.eligibility_status == "student_eligible":
        return "relevant", "verified_student"
    if match.eligibility_status == "potentially_eligible":
        return "possible", "confirm_student_requirement"
    return None, None


def stored(job):
    pair = (job.stage_a_classification, job.stage_a_reason)
    return pair if pair in LABELS else (None, None)


def reason(job):
    return LABELS.get(stored(job), "")
