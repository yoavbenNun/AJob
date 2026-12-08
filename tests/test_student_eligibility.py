"""Student eligibility regressions: synthetic candidate, no network or cloud DB."""

from dataclasses import replace

import pytest

from src.matching.resume_matcher import match_resume_to_job
from src.models import JobPosting
from src.resume.resume_parser import parse_resume_text


STUDENT = parse_resume_text('''Example Candidate
Third-year Software Engineering student
SKILLS
Python, C++, Java
EDUCATION
B.Sc. Software Engineering, Example University (in progress)
PROJECTS
Built Python services and Java applications.
''')
PALO_TITLE = 'Software Engineer – Graduate Program (Bootcamp)'
PALO_REQUIREMENTS = '''Qualifications
B.Sc. in Computer Science, Software Engineering, or a related technical degree with a GPA of 85 or above.
Preferred Qualifications
Python, C++, Java
'''


def posting(title, requirements='', description=''):
    return JobPosting(title, 'Example', 'Israel', 'https://example.test/jobs/1',
                      requirements=requirements, description=description, status='applied')


def test_palo_alto_degree_completion_regression():
    job = posting(PALO_TITLE, PALO_REQUIREMENTS)
    result = match_resume_to_job(STUDENT, job)
    assert result.eligibility_status == 'ineligible'
    assert not result.eligible
    assert result.score <= 25 < result.technical_score
    assert 'still studying' in ' '.join(result.disqualifiers)
    assert job.status == 'applied'  # Matching never changes lifecycle state.
    # Requirements captured only inside the full description must also count.
    assert not match_resume_to_job(STUDENT, replace(job, description=PALO_REQUIREMENTS, requirements='')).eligible


@pytest.mark.parametrize('title,requirements,description,expected', [
    ('Student Software Engineer', 'Currently pursuing a B.Sc. in Software Engineering. Python.', '', 'student_eligible'),
    ('Software Engineering Internship', 'Python, Java.', '', 'student_eligible'),
    ('Junior Software Engineer', 'Python and Java.', '', 'potentially_eligible'),
    ('Software Engineer', 'Minimum 2 years of industry experience. Python.', '', 'ineligible'),
    ('Software Engineer', 'Open to third-year students. Python.', '', 'student_eligible'),
    ('Software Engineer', 'Python.', 'Full-time position with flexibility for students.', 'student_eligible'),
    ('Junior Engineer', '', '', 'potentially_eligible'),
    ('Software Engineering Student', '', '', 'potentially_eligible'),
    ('Graduate Software Engineer', 'Python.', '', 'potentially_eligible'),
    ('Junior Software Engineer', 'Bachelor degree preferred. Python.', '', 'potentially_eligible'),
    ('Software Engineer', 'No degree required. Python.', '', 'potentially_eligible'),
    ('Student Software Engineer', 'B.Sc. degree required. Python.', '', 'potentially_eligible'),
    ('Intern', 'Completed bachelor degree required. Python.', '', 'ineligible'),
    ('Software Engineer', 'B.Sc. or currently pursuing a degree. Python.', '', 'student_eligible'),
    ('Software Engineer', 'B.Sc. or equivalent experience. Python.', '', 'potentially_eligible'),
    ('Software Engineer Intern', 'Preferred Qualifications\n2 years of industry experience.', '', 'student_eligible'),
    ('Software Engineer', 'Python.', 'Our company supports students through outreach.', 'potentially_eligible'),
    ('Junior Software Engineer', 'Python.', 'Full-time role.', 'potentially_eligible'),
    ('Software Engineer', 'Must be available 40 hours per week.', '', 'ineligible'),
    ('Software Engineer', 'Must be available 40 hours per week.', 'Flexible for students.', 'student_eligible'),
    ('Graduate Software Engineer', 'B.Sc in Software Engineering required.', '', 'ineligible'),
    ('Software Engineer', '2 years of Python experience required.', '', 'potentially_eligible'),
    ('Graduate Software Engineer', 'Preferred Qualifications\nPython.\nRequired Qualifications\nB.Sc. in Software Engineering.', '', 'ineligible'),
    ('Software Engineer', 'Not open to students. Python.', '', 'ineligible'),
    ('Software Engineering Intern', 'Graduates only. Python.', '', 'ineligible'),
    ('Software Engineer', 'Graduates only. Open to third-year students.', '', 'potentially_eligible'),
])
def test_student_eligibility_boundaries(title, requirements, description, expected):
    result = match_resume_to_job(STUDENT, posting(title, requirements, description))
    assert result.eligibility_status == expected
    assert result.eligibility_reasons
    assert result.eligible == (expected != 'ineligible')


def test_experience_duration_unknown_is_not_an_automatic_rejection():
    resume = replace(STUDENT, experience='Developed Python services during a software internship.')
    result = match_resume_to_job(resume, posting('Software Engineer', '2 years of professional experience required.'))
    assert result.eligibility_status == 'potentially_eligible'
    assert 'unverified' in ' '.join(result.eligibility_reasons)


def test_completed_degree_does_not_trigger_student_completion_conflict():
    graduate = replace(STUDENT, education='B.Sc. Software Engineering, graduated 2024.', summary='Software developer.')
    result = match_resume_to_job(graduate, posting(PALO_TITLE, PALO_REQUIREMENTS))
    assert result.eligible


def test_generic_software_title_accepts_third_year_student_in_details():
    from src.filtering.job_filter import classify_job
    assert classify_job(posting('Software Engineer', 'Open to third-year students. Python.')).relevant


def test_email_separates_possible_matches_and_hides_ineligible():
    from types import SimpleNamespace
    from src.notifications.email_notifier import EmailJobRecommendation, SmtpSettings, compose_scan_summary

    settings = SmtpSettings('localhost', 25, '', '', 'sender@example.test', 'recipient@example.test', False)
    summary = SimpleNamespace(new_jobs=(), companies_scanned=1, jobs_found=3, jobs_saved=3, failures=0)
    recommendations = tuple(EmailJobRecommendation(
        title=title, company='Example', location='Israel', job_url='https://example.test/job',
        score=90, eligible=status != 'ineligible', reason='Python overlap.',
        eligibility_status=status, eligibility_reason='Eligibility evidence.')
        for title, status in [('Student role', 'student_eligible'), ('Junior role', 'potentially_eligible'),
                              ('Blocked role', 'ineligible')])
    message = compose_scan_summary(settings, summary, recommendations)
    body = message.get_content()
    assert '1 new matching' in message['Subject']
    assert '1 possible match' in message['Subject']
    assert body.index('Student role') < body.index('Possible Matches') < body.index('Junior role')
    assert 'Blocked role' not in body
    assert 'Eligibility evidence.' in body


def test_cloud_recommendations_keep_uncertain_roles_but_exclude_palo(monkeypatch):
    from types import SimpleNamespace
    from src import main

    from src.resume.safe_profile import build_safe_profile
    monkeypatch.setenv('CANDIDATE_PROFILE_JSON', build_safe_profile(STUDENT).to_json())
    summary = SimpleNamespace(new_jobs=(posting(PALO_TITLE, PALO_REQUIREMENTS),
                                        posting('Junior Software Engineer', 'Python.'),
                                        posting('Student Software Engineer', 'Python.')))
    recommendations = main._cloud_recommendations(summary)
    assert len(recommendations) == 2
    assert {item.eligibility_status for item in recommendations} == {'student_eligible', 'potentially_eligible'}
    assert all(item.title != PALO_TITLE for item in recommendations)


def test_safe_cloud_profile_roundtrip_preserves_ongoing_studies():
    from src.resume.safe_profile import build_safe_profile, load_safe_profile_json
    encoded = build_safe_profile(STUDENT).to_json()
    assert '(in progress)' in encoded
    assert 'Example Candidate' not in encoded
    assert 'Example University' not in encoded
    cloud_profile = load_safe_profile_json(encoded).to_resume_profile()
    assert not match_resume_to_job(cloud_profile, posting(PALO_TITLE, PALO_REQUIREMENTS)).eligible


@pytest.mark.parametrize('title,requirement,education,status', [
    ('Software Engineer Student, Virtual Platforms, Annapurna Labs',
     'B.Sc. student in Software Engineering, with at least 2 years remaining until graduation.', '2027', 'potentially_eligible'),
    ('Software Engineer Student, SPIV team',
     'B.Sc. student in Software Engineering, with at least 2 years remaining until graduation.', '2027', 'potentially_eligible'),
    ('Software Student', 'At least 3 full semesters remaining until graduation.', '2027', 'potentially_eligible'),
    ('Software Student', 'Minimum 2 years until graduation.', '', 'potentially_eligible'),
    ('Software Student', 'At least 2-years study remaining.', '', 'potentially_eligible'),
    ('Software Student', 'At least 2-years study remaining.', '2027', 'potentially_eligible'),
    ('Software Student', 'At least 2-year study remaining.', '2028-10-18', 'student_eligible'),
    ('Software Student', 'At least 2 – years of studies remaining.', '', 'potentially_eligible'),
    ('Software Student', 'Minimum 1 year until graduation.', '2027', 'potentially_eligible'),
    ('Software Student', 'Minimum two years until graduation.', '2029', 'student_eligible'),
    ('Software Student', 'Minimum 2 years of studies remaining until your graduation.', '2027', 'potentially_eligible'),
    ('Software Student', 'At least 3 semesters remaining.', '2027; 4 semesters remaining', 'student_eligible'),
    ('Software Student', 'At least 3 semesters remaining.', '2027; 2 semesters remaining', 'ineligible'),
    ('Software Student', 'At least 3 semesters remaining.', '2027; at least 2 semesters remaining', 'potentially_eligible'),
    ('Software Student', 'At least 2 years remaining until graduation.', '2028-10-18', 'student_eligible'),
    ('Software Student', 'At least 2 years remaining until graduation.', '2028-10-17', 'ineligible'),
    ('Software Student', 'At least 2 years remaining until graduation.', '2028-99-99', 'potentially_eligible'),
    ('Software Student', 'Preferred Qualifications\n3 semesters remaining until graduation.', '2027', 'student_eligible'),
    ('Software Engineer', 'Open to third-year students. Python.', '2027', 'student_eligible'),
])
def test_remaining_studies_regressions(monkeypatch, title, requirement, education, status):
    from datetime import datetime
    from src.matching import eligibility

    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2026, 10, 18, tzinfo=tz)

    monkeypatch.setattr(eligibility, 'datetime', Clock)
    resume = replace(STUDENT, education='Software Engineering (in progress). Expected graduation: ' + education)
    job = posting(title, requirement)
    result = match_resume_to_job(resume, job)
    assert result.eligibility_status == status
    assert result.eligibility_reasons
    assert job.status == 'applied'


def test_remaining_studies_leap_year_boundary():
    from datetime import date
    from src.matching.eligibility import _remaining_studies
    resume = replace(STUDENT, education='Expected graduation 2029-02-28')
    assert _remaining_studies('at least 1 year until graduation', resume, date(2028, 2, 29)) is None


def test_student_cloud_operations_without_coding_goes_to_email(monkeypatch):
    from types import SimpleNamespace
    from src.filtering.job_filter import classify_job, prefilter_job
    from src.main import _cloud_recommendations
    from src.notifications.email_notifier import compose_scan_summary
    from src.resume.safe_profile import build_safe_profile

    job = posting("Cloud Operations Analyst - Student")
    assert prefilter_job(job).relevant  # No description at discovery.
    job.description = (
        "Handle support tickets and monitor cloud services. No programming duties.\n"
        "This position is suited for students who are studying Computer Science or Engineering.\n"
        "Qualifications\nAvailable for 2 days per week."
    )
    assert classify_job(job).reason == "job explicitly accepts computing students"
    monkeypatch.setenv('CANDIDATE_PROFILE_JSON', build_safe_profile(STUDENT).to_json())
    summary = SimpleNamespace(new_jobs=[job], companies_scanned=1, jobs_found=1,
                              jobs_saved=1, failures=0)
    recommendations = _cloud_recommendations(summary)
    assert len(recommendations) == 1
    assert recommendations[0].eligibility_status == 'student_eligible'
    settings = SimpleNamespace(sender='agent@example.test', recipient='candidate@example.test')
    assert job.title in compose_scan_summary(settings, summary, recommendations).get_content()


@pytest.mark.parametrize('title,requirements,description,expected', [
    ('QA Analyst Student', 'Currently studying for a BSc in Software Engineering.', 'Perform manual tests.', True),
    ('Security Operations Intern', 'Student in Computer Science or Software Engineering.', 'Triage alerts.', True),
    ('Support Specialist', 'Currently enrolled in a Software Engineering degree.', 'Handle requests.', True),
    ('סטודנט תמיכה', 'סטודנט להנדסת תוכנה', 'תמיכה בצוות', True),
    ('QA Analyst Student', 'Mentor students in Computer Science.', 'Perform manual tests.', False),
    ('QA Analyst Student', 'Computer Science coursework is an advantage.', 'Perform manual tests.', False),
    ('Finance Analyst Intern', 'Student in accounting.', 'Prepare financial reports.', False),
    ('Operations Intern', 'Completed BSc in Computer Science required.', 'Operate equipment.', False),
    ('Helpdesk Student', 'Students in Computer Science are not eligible.', 'Handle requests.', False),
    ('Senior Support Analyst', 'Currently enrolled in a Software Engineering degree.', 'Handle requests.', False),
    ('QA Analyst Student', '', 'Our employees mentor students studying Software Engineering.', False),
])
def test_non_coding_degree_route_checks_applicant_requirements(title, requirements, description, expected):
    from src.filtering.job_filter import classify_job

    assert classify_job(posting(title, requirements, description)).relevant is expected


@pytest.mark.parametrize('requirements,description,blocked', [
    ('2+ years of experience in software development.', '', True),
    ('At least two years of software development experience.', '', True),
    ('', "What you’ll need:\n1 year of professional experience.", True),
    ('Prior work experience required.', '', True),
    ('Preferred Qualifications\n2 years of industry experience.', '', False),
    ('2 years of professional experience is an advantage.', '', False),
    ('No prior professional experience required.', '', False),
    ('0-2 years of work experience.', '', False),
    ('2 years of studies remaining until graduation.', '', False),
    ('Experience with Python and SQL.', '', False),
    ('', 'Qualifications\nHelp desk experience, including PC support, networking, permissions, etc.', True),
    ('Help-desk experience is a plus.', '', False),
    ('No help-desk experience required.', '', False),
    ('Helpdesk experience; coursework counts.', '', False),
    ('Service desk experience is required.', '', True),
    ('Experience with help-desk software.', '', False),
    ('', 'Responsibilities\nHelp desk experience for customers and staff.', False),
    ('2 years of Python experience.', '', False),
    ('', 'Our team has two years of experience with its tooling.', False),
])
def test_personal_feed_mandatory_experience_scope(requirements, description, blocked):
    from src.matching.eligibility import requires_prior_work_experience
    assert requires_prior_work_experience(posting('Software Student', requirements, description)) is blocked


def test_personal_cloud_feed_differentiates_required_from_optional_work_experience(monkeypatch):
    from types import SimpleNamespace
    from src.main import _cloud_recommendations
    from src.resume.safe_profile import build_safe_profile

    monkeypatch.setenv('CANDIDATE_PROFILE_JSON', build_safe_profile(STUDENT).to_json())
    blocked = posting('Software Student', '2 years of experience in software development.')
    included = posting('QA Student', 'Python.\nPreferred Qualifications\n2 years of industry experience.')
    assert [r.title for r in _cloud_recommendations(SimpleNamespace(new_jobs=[blocked, included]))] == [
        'QA Student'
    ]


def test_strict_student_email_requires_verified_hours_and_study(monkeypatch):
    from types import SimpleNamespace
    from src.main import _cloud_recommendations
    from src.resume.safe_profile import build_safe_profile

    monkeypatch.setenv('AJOB_STRICT_STUDENT_FEED', '1')
    monkeypatch.setenv('CANDIDATE_PROFILE_JSON', build_safe_profile(STUDENT).to_json())
    baseline = 'Currently pursuing a bachelor degree in software engineering.'
    positive = posting('Valid Student', baseline, 'Time type: Part Time\nDevelop Python utilities.')
    absent = posting('Hours Unknown Student', baseline, 'Develop Python utilities.')
    full = posting('Full-Time Student', baseline, 'Time type: Full Time\nPart-time student projects.')
    wrong_degree = posting('Other Degree Student', 'B.Sc. student in mechanical engineering only.',
                           'Time type: Part Time\nDevelop Python utilities.')
    required = posting('Experienced Student', baseline + '\n2 years of experience.',
                       'Time type: Part Time\nDevelop Python utilities.')
    summary = SimpleNamespace(new_jobs=(positive, absent, full, wrong_degree, required))
    assert [item.title for item in _cloud_recommendations(summary)] == ['Valid Student', 'Hours Unknown Student']
    monkeypatch.delenv('CANDIDATE_PROFILE_JSON')
    from src.notifications.email_notifier import RecommendationUnavailable
    assert _cloud_recommendations(summary) is RecommendationUnavailable.PROFILE


def test_sap_qualification_wording_at_student_email_entrypoint(monkeypatch):
    from types import SimpleNamespace
    from src.main import _cloud_recommendations
    from src.matching.eligibility import requires_prior_work_experience
    from src.resume.safe_profile import build_safe_profile

    monkeypatch.setenv('AJOB_STRICT_STUDENT_FEED', '1')
    monkeypatch.setenv('CANDIDATE_PROFILE_JSON', build_safe_profile(STUDENT).to_json())
    common = (
        'Develop internal support tools and document technical problems for users.\n'
        'Employment type: Part-time\n'
        'Qualifications\n'
        'Currently pursuing a bachelor degree in software engineering.\n'
    )
    # Employer wording under test. The common body provides an unambiguous
    # qualifying degree and hours, so neither can mask the two regressions.
    help_desk = 'Help desk experience, including PC support, networking, permissions, etc.\n'
    studies = 'At least 2-years study remaining.\n'
    sap = posting('SAP-style Student', description=common + help_desk + studies)
    academic_only = posting('Academic Gate Student', description=common + studies)
    experience_only = posting('Support Gate Student', description=common + help_desk)
    positive = posting('Valid Student', description=common + 'Experience with Python.')
    optional = posting('Optional Work Student', description=common + 'Help desk experience is a plus.')
    assert requires_prior_work_experience(sap)
    assert match_resume_to_job(STUDENT, sap).eligibility_status == 'potentially_eligible'
    assert [entry.title for entry in _cloud_recommendations(SimpleNamespace(
        new_jobs=[sap, academic_only, experience_only, positive, optional]
    ))] == ['Academic Gate Student', 'Valid Student', 'Optional Work Student']
