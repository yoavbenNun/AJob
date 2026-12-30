"""Synthetic input only; no provider, employer, candidate, or database calls."""
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from scripts.stage0_benchmark import PROFILE
from src.matching.goozali_provider_review import decide_provider_review
from src.matching.stage_a_decisions import MISSING_DETAIL, PROVIDER_ONLY_SOURCE, decide, reason, stored
from src.models import JobPosting


URL = "https://example.test/jobs/synthetic-123"
MARVELL_URL = "https://marvell.wd1.myworkdayjobs.com/en-US/marvellcareers/job/Petah-Tikva/AI-engineer-intern_9990001"


@dataclass(frozen=True)
class Evidence:
    provider_id: str = "synthetic-id"
    company: str = "Example"
    title: str = "Software Engineer Intern"
    city: str = "Haifa, Israel"
    apply_url: str = URL
    about_role: str = "Develop Python software and test algorithms for an internal engineering project."
    requirements: str = "Currently pursuing a B.Sc. in Computer Science or Software Engineering. Python and Git. 20 hours per week."
    employment_type: str = "Part time"
    experience_min: int | None = 0
    posted_on_goozali: bool = False
    seniority_conflict: bool = False
    detail_confirmed: bool = True


def resolver(company, url):
    """Synthetic curated identity binding; production passes the real registry."""
    if (company, url) in {("Example", URL), ("Marvell Technology", MARVELL_URL)}:
        return SimpleNamespace(
            company="Marvell" if company == "Marvell Technology" else company,
            namespace="synthetic-ats",
            requisition_id="9990001" if url == MARVELL_URL else "synthetic-123",
            canonical_url=url,
        )
    return None


def job_for(evidence):
    receipt=resolver(evidence.company, evidence.apply_url)
    return JobPosting(evidence.title, receipt.company if receipt else evidence.company,
                      evidence.city, evidence.apply_url, evidence.about_role,
                      evidence.requirements, source=PROVIDER_ONLY_SOURCE)


def run(evidence, *, job=None, profile=PROFILE, resolve_identity=resolver):
    return decide_provider_review(job if job is not None else job_for(evidence), profile,
                                  evidence, resolve_identity=resolve_identity)


def test_verified_canonical_fit_downgraded_and_never_mutates():
    evidence=Evidence()
    job=job_for(evidence)
    before=replace(job)
    assert decide(replace(job, source=""), PROFILE)==("relevant", "verified_student")
    assert run(evidence, job=job)==MISSING_DETAIL
    assert job==before
    assert decide(job,PROFILE)==("excluded","not_reviewable_student")
    assert reason(replace(job,stage_a_classification=MISSING_DETAIL[0],stage_a_reason=MISSING_DETAIL[1])) == (
        "Goozali listing; confirm employer details, work hours and student eligibility."
    )
    assert stored(replace(job,stage_a_classification="relevant",stage_a_reason="verified_student"))==(None,None)
    assert reason(replace(job,source="",stage_a_classification=MISSING_DETAIL[0],stage_a_reason=MISSING_DETAIL[1])) != reason(
        replace(job,stage_a_classification=MISSING_DETAIL[0],stage_a_reason=MISSING_DETAIL[1]))


def test_marvell_synthetic_workday_role_identity_and_details_not_verified():
    evidence=Evidence(company="Marvell Technology",apply_url=MARVELL_URL,
                      title="AI Engineer Intern",city="Petah Tikva, Israel",
                      about_role="Develop machine learning pipelines in Python and test software.",
                      requirements="Currently pursuing a B.Sc. in Computer Science or Software Engineering. Python and Git. Familiarity with machine learning is preferred.",
                      employment_type="")
    assert run(evidence)==MISSING_DETAIL
    # Exact public Workday-style URL alone is not student/degree evidence.
    listing=replace(evidence,about_role="",requirements="")
    assert run(listing)[0]=="excluded"


def test_canonical_listing_only_rule_still_requires_full_provider_detail():
    evidence=Evidence(title="Software Engineering Student",about_role="",requirements="",employment_type="")
    assert decide(replace(job_for(evidence),source=""),PROFILE)==MISSING_DETAIL
    assert run(evidence)[0]=="excluded"


@pytest.mark.parametrize("changes", [
    {"title":"Intern"},
    {"title":"Student"},
    {"title":"Engineer Intern"},
    {"title":"Software Developer"},
    {"title":"Staff Software Engineer Intern"},
    {"title":"Principal Software Engineer Intern"},
    {"title":"Software Engineering Team Leader Student"},
    {"title":"Sales Intern"},
    {"title":"AI Engineer Intern","about_role":"Develop AI tooling.","requirements":""},
    {"city":"Jerusalem, Israel"},
    {"city":"\u05d9\u05e8\u05d5\u05e9\u05dc\u05d9\u05dd"},
    {"city":"Galway, Ireland"},
    {"city":"Haifa, Israel / London, United Kingdom"},
    {"city":"Haifa, Israel; Jerusalem, Israel"},
    {"city":"Remote"},
    {"city":"Anywhere"},
    {"city":"Unknown"},
    {"city":"Israel"},
    {"city":"Berlin, Israel"},
    {"city":"Haifa, Israel, Berlin"},
    {"about_role":"Location: London, UK. Develop Python software."},
    {"requirements":"Currently pursuing a B.Sc. in Computer Science. Job location: Jerusalem, Israel."},
    {"employment_type":"Full-time"},
    {"employment_type":"FULLTIME"},
    {"employment_type":"Full time / Part time"},
    {"employment_type":"\u05de\u05e9\u05e8\u05d4 \u05de\u05dc\u05d0\u05d4"},
    {"about_role":"Full-time internship. Develop Python software."},
    {"requirements":"Currently pursuing a B.Sc. in Computer Science. 40 hours per week."},
    {"requirements":"Currently pursuing a B.Sc. in Computer Science. Minimum 2 years of professional work experience."},
    {"requirements":"Must be enrolled in a Master's degree in Computer Science."},
    {"requirements":"Currently pursuing a B.Sc. in Computer Science. Graduates only."},
    {"requirements":"Currently pursuing a B.Sc. in Computer Science. Not open to current students."},
    {"about_role":"Access denied","requirements":""},
    {"requirements":"Access denied","about_role":""},
    {"experience_min":1},
    {"experience_min":True},
    {"experience_min":-1},
    {"experience_min":"0"},
    {"posted_on_goozali":True},
    {"posted_on_goozali":None},
    {"provider_id":""},
    {"company":"Unknown"},
    {"apply_url":"https://evil.example/jobs/synthetic-123"},
])
def test_exclusions(changes):
    evidence=replace(Evidence(),**changes)
    assert run(evidence)[0]=="excluded"


@pytest.mark.parametrize("updates", [
    {"title":"Software Engineer Intern edited"},
    {"location":"Tel Aviv"},
    {"description":"Injected detail"},
    {"requirements":"Injected qualification"},
    {"company":"Wrong Employer"},
    {"job_url":"https://example.test/jobs/other-id"},
    {"source":"Jobs data: Goozali"},
    {"status":"applied"},
])
def test_reject_tampered_normalized_fields(updates):
    evidence=Evidence()
    assert run(evidence,job=replace(job_for(evidence),**updates))[0]=="excluded"


@pytest.mark.parametrize("bad", [
    None, True, {},
    SimpleNamespace(company="Example",namespace="",requisition_id="id",canonical_url=URL),
    SimpleNamespace(company="Example",namespace="ats",requisition_id="",canonical_url=URL),
])
def test_identity_not_a_provider_assertion(bad):
    evidence=Evidence()
    assert run(evidence,resolve_identity=lambda company,url:bad)[0]=="excluded"


def test_wrong_user_profile_and_mandatory_degree_conflict():
    professional=replace(PROFILE,education="B.Sc. in Software Engineering, graduated.",summary="")
    assert run(Evidence(),profile=professional)==("excluded","candidate_ineligible")
    assert run(Evidence(requirements="Currently pursuing a PhD in Computer Science."))[0]=="excluded"


def test_resolver_receives_original_claim_and_job_is_bound_to_canonical_url():
    evidence=replace(Evidence(),apply_url=URL+"?utm_source=provider")
    calls=[]
    def resolve(company,url):
        calls.append((company,url))
        return SimpleNamespace(company="Example",namespace="synthetic",requisition_id="synthetic-123",canonical_url=URL)
    job=replace(job_for(evidence),job_url=URL)
    assert run(evidence,job=job,resolve_identity=resolve)==MISSING_DETAIL
    assert calls==[("Example", evidence.apply_url)]


def test_negative_structured_seniority_is_excluded():
    assert run(Evidence(seniority_conflict=True))[0] == "excluded"


@pytest.mark.parametrize("title", ["AI Engineer Intern", "Backend Intern", "Software Engineering Intern"])
def test_full_time_label_alone_uncertain_after_exact_full_detail(title):
    evidence=Evidence(title=title, employment_type="Full Time")
    assert run(evidence)==MISSING_DETAIL
    assert run(replace(evidence, detail_confirmed=False))[0]=="excluded"
    assert run(replace(evidence, about_role="Full-time position. Develop Python services."))[0]=="excluded"
    assert run(replace(evidence, about_role="Employment type: Full Time. Develop Python services."))[0]=="excluded"
    assert run(replace(evidence, about_role="We offer 40 hours per week. Develop Python services."))[0]=="excluded"


@pytest.mark.parametrize("statement", [
    "This internship requires full-time employment.",
    "This internship follows a full-time schedule.",
    "Interns must be full-time.",
    "Full-time employment is required.",
    "Schedule: Full time.",
    "This position is on a full-time basis.",
    "This internship requires a full-time commitment.",
    "The working schedule is full-time.",
    "Candidates must be available on a full-time basis.",
])
def test_provider_only_explicit_current_full_time_obligation_is_excluded(statement):
    from src.matching.goozali_provider_review import provider_detail_worthy
    base = Evidence(employment_type="Full Time")
    evidence = replace(base, about_role=base.about_role + " " + statement)
    assert run(evidence)[0] == "excluded"
    assert not provider_detail_worthy(evidence, resolve_identity=resolver)


@pytest.mark.parametrize("statement", [
    "After graduation, there may be a path to full-time employment.",
    "The internship offers an optional opportunity for full-time employment after graduation.",
    "A future full-time schedule may be available after completing your studies.",
])
def test_provider_only_future_optional_full_time_mention_is_not_current_obligation(statement):
    from src.matching.goozali_provider_review import provider_detail_worthy
    base = Evidence(employment_type="Full Time")
    evidence = replace(base, about_role=base.about_role + " " + statement)
    assert provider_detail_worthy(evidence, resolve_identity=resolver)
    assert run(evidence) == MISSING_DETAIL
