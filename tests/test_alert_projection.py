"""Synthetic-only projection tests: no mailbox, database, web or digest calls."""
from datetime import datetime, timezone

import pytest

from src.matching.stage_a_decisions import decide
from src.models import Company, JobPosting, ResumeProfile
from src.notifications.alert_intake import AlertItem, intake_alerts, intake_linkedin_creation_text
from src.notifications.alert_projection import VerifiedEmployerDetail, project_alert_leads


NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
BOARD = "https://intel.wd1.myworkdayjobs.com/en-US/External"
URL = BOARD + "/job/Haifa/Student_JR12345"
COMPANIES = [Company("Intel", BOARD)]
PROFILE = ResumeProfile("<memory>", "Example Student", "Israel", "", "",
                        ("Python",), "B.Sc. Software Engineering, currently enrolled", "",
                        "", "", "")
TITLE = "Software Engineer Student"
PLACE = "Haifa, Israel"


def employer_hint(title=TITLE, location=PLACE):
    return intake_alerts([AlertItem("Intel", "Intel", NOW, title, URL, location)],
                         COMPANIES, now=NOW)[0]


def detail(title=TITLE, location=PLACE, requirements=None):
    return VerifiedEmployerDetail(
        JobPosting(title, "Intel", location, URL,
                   "Develop software systems using Python.",
                   requirements if requirements is not None else
                   "Currently enrolled in Software Engineering degree. Part-time, 20 hours per week."),
        "Intel",
    )


def project(hints, details=(), profile=PROFILE):
    return project_alert_leads(hints, details, COMPANIES, profile=profile, now=NOW)


def test_authenticated_creation_mail_to_deduplicated_unclassified_projection():
    prefix = "Your job alert has been created: Synthetic test.\nYou will receive notifications.\n\n"
    card = "Junior Engineer\nExample Lab\nHaifa, Israel\n\nView job: "
    url = "https://www.linkedin.com/" + "comm/jobs/view/" + "1234567890"
    hints = intake_linkedin_creation_text(prefix + card + url + "?example=test",
                                          authenticated_provider="linkedin.com",
                                          received_at=NOW, now=NOW)
    lead, = project(hints + hints, [detail()])
    assert lead.hint.claimed_location == PLACE
    assert lead.hint.url.endswith("/jobs/view/1234567890")
    assert lead.preview_classification == "unclassified"
    assert lead.preview_reason == "needs_verified_employer_detail"
    assert lead.hint.coverage == "partial"


def test_independent_exact_employer_detail_uses_existing_decision_contract():
    verified = detail()
    expected = decide(verified.job, PROFILE)
    assert expected[0] in ("relevant", "possible")
    lead, = project([employer_hint(), employer_hint()], [verified])
    assert (lead.preview_classification, lead.preview_reason) == expected
    assert lead.hint.classification == "unclassified"
    assert verified.job.stage_a_classification is None
    assert verified.job.stage_a_reason is None


@pytest.mark.parametrize("verified", [
    detail(requirements=""), detail(location="Munich, Germany"),
    detail(location="Tel Aviv, Israel"), detail(title="Other role"),
    VerifiedEmployerDetail(detail().job, "NVIDIA"),
])
def test_missing_foreign_or_conflicting_evidence_never_promotes(verified):
    lead, = project([employer_hint()], [verified])
    assert lead.preview_classification == "unclassified"


def test_conflicting_adapters_fail_closed_and_order_independent():
    good, bad = detail(), detail(location="Munich, Germany")
    for records in ([good, bad], [bad, good]):
        lead, = project([employer_hint()], records)
        assert lead.preview_classification == "unclassified"
    assert not project([employer_hint(), employer_hint(location="Tel Aviv, Israel")])


def test_senior_never_auto_matches_even_with_verified_detail():
    title = "Senior Software Engineer"
    lead, = project([employer_hint(title)], [detail(title)])
    assert lead.preview_classification == "excluded"
    assert lead.hint.classification == "unclassified"


def test_without_profile_or_detail_remains_unclassified():
    assert project([employer_hint()])[0].preview_classification == "unclassified"
    assert project([employer_hint()], [detail()], profile=None)[0].preview_classification == "unclassified"


@pytest.mark.parametrize("requirement, expected", [
    ("Currently enrolled in a bachelor's degree in Mechanical Engineering or Biomedical Engineering only.",
     ("possible", "confirm_study_evidence")),
    ("Currently enrolled in a Medical Science degree. Clinical ultrasound background is required.",
     ("possible", "confirm_study_evidence")),
    ("Currently enrolled in an M.Sc. or Ph.D. program only.",
     ("excluded", "candidate_ineligible")),
    ("Currently enrolled in Electrical Engineering degree only.",
     ("possible", "confirm_study_evidence")),
    ("Currently enrolled in a B.Sc. Software Engineering degree.",
     ("relevant", "verified_student")),
])
def test_degree_scope_preview_is_not_a_posting_decision(monkeypatch, requirement, expected):
    """Document Stage A's domain-mismatch limitation without altering its rules."""
    from src.notifications.alert_intake import _BOARDS

    company = "Example Lab"
    board = "examplelab.wd5.myworkdayjobs.com/en-US/External"
    monkeypatch.setitem(_BOARDS, company, board)
    config = [Company(company, "https://" + board)]
    url = config[0].careers_url + "/job/Haifa/Student_JR22222"
    hint, = intake_alerts(
        [AlertItem(company, company, NOW, TITLE, url, PLACE)], config, now=NOW
    )
    job = JobPosting(TITLE, company, PLACE, url,
                     "Develop synthetic software test systems in Python.",
                     requirement + " Part-time, 20 hours per week.")
    assert decide(job, PROFILE) == expected
    lead, = project_alert_leads(
        [hint], [VerifiedEmployerDetail(job, company)], config, profile=PROFILE, now=NOW
    )
    assert (lead.preview_classification, lead.preview_reason) == expected
    # The synthetic label is not an actual inbox or eligibility status, even
    # when Stage A's preview is possible for an explicit degree mismatch.
    assert lead.hint.classification == "unclassified"
    assert job.stage_a_classification is None
    assert job.stage_a_reason is None
