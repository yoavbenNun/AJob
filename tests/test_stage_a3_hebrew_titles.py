from dataclasses import replace

import pytest

from scripts.stage0_benchmark import PROFILE
from src.filtering.job_filter import classify_job, prefilter_job
from src.matching.hebrew_student_title import is_hebrew_computing_student_title
from src.matching.stage_a_decisions import decide
from src.models import JobPosting


REVIEW = ("possible", "confirm_study_evidence")
EXCLUDED = ("excluded", "not_reviewable_student")


def posting(title, **changes):
    job = JobPosting(title, "Synthetic", "Tel Aviv, Israel",
                     "https://example.test/hebrew-student",
                     "Develop and test new software features alongside the engineering team.", "")
    return replace(job, **changes)


@pytest.mark.parametrize("title", [
    "משרת סטודנט להנדסת תוכנה",
    "סטודנטית למדעי המחשב",
    "פיתוח תוכנה לסטודנטים",
    "מפתח/ת תוכנה – משרת סטודנט/ית (מ/נ)",
    "דרוש/ה מהנדס.ת תוכנה־סטודנט.ית",
    "משרת סטודנט׳ית — Software Engineering",
    "Software Developer — משרת סטודנט/ית",
    "Student – פיתוח תוכנה",
    "הנדסת תוכנה (משרת סטודנט)",
    "סטוּדנט\u200f/ית\u00a0למדעי המחשב",
])
def test_hebrew_and_mixed_student_titles_enter_review_only(title):
    job = posting(title)
    assert is_hebrew_computing_student_title(title)
    assert prefilter_job(job).relevant
    assert classify_job(job).relevant
    assert decide(job, PROFILE) == REVIEW
    assert job.title == title


@pytest.mark.parametrize("title", [
    "רכז/ת גיוס סטודנטים – צוות פיתוח תוכנה",
    "מנהל צוות פיתוח תוכנה – משרת סטודנט",
    "מתאם סטודנטים למדעי המחשב",
    "מפתח/ת תוכנה בכיר/ה – סטודנטים בצוות",
    "בודק/ת תוכנה לשעבר – סטודנט",
    "סטודנט להנדסת חשמל",
    "סטודנט",
    "ג׳וניור תוכנה",
    "רשימת משרות סטודנטים בפיתוח תוכנה",
    "Software Engineering Q&A | סטודנט",
    "Junior Software Engineer / בוגר",
    "סטודנט לתוכנהאחר",
])
def test_unsupported_titles_do_not_create_review_evidence(title):
    assert not is_hebrew_computing_student_title(title)
    assert decide(posting(title), PROFILE) == EXCLUDED


@pytest.mark.parametrize("updates,expected", [
    ({"location": "Dublin, Ireland"}, ("excluded", "location_not_eligible")),
    ({"location": "Not specified"}, ("excluded", "location_not_eligible")),
    ({"requirements": "משרה מלאה בלבד."}, EXCLUDED),
    ({"requirements": "Full-time position."}, EXCLUDED),
    ({"requirements": "נדרשות לפחות שנתיים ניסיון בפיתוח."}, EXCLUDED),
    ({"requirements": "2 שנות ניסיון בפיתוח תוכנה."}, EXCLUDED),
    ({"requirements": "2 years of professional software development experience required."}, EXCLUDED),
    ({"requirements": "לא מתאים לסטודנטים."}, EXCLUDED),
    ({"requirements": "Not suitable for students."}, EXCLUDED),
    ({"requirements": "תואר שני בלבד."}, EXCLUDED),
    ({"requirements": "שנתיים ניסיון בפיתוח תוכנה – יתרון."}, REVIEW),
    ({"requirements": "ללא ניסיון נדרש."}, REVIEW),
    ({"description": ""}, REVIEW),
    ({"requirements": "Currently enrolled in a Software Engineering degree."},
     ("relevant", "verified_student")),
])
def test_existing_guards_and_independent_eligibility_requirements(updates, expected):
    assert decide(posting("סטודנטית להנדסת תוכנה", **updates), PROFILE) == expected
