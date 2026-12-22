"""Synthetic boundary tests only; no provider email format is assumed."""
from datetime import datetime, timedelta, timezone
import unittest

from src.models import Company
from src.notifications.alert_intake import AlertItem, intake_alerts

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
BOARD = "https://intel.wd1.myworkdayjobs.com/en-US/External"
URL = BOARD + "/job/Haifa/Student_JR12345"
COMPANY = Company("Intel", BOARD)


def item(**changes):
    values = dict(company="Intel", authenticated_company="Intel",
                  received_at=NOW, title="Student engineer", url=URL,
                  location="Haifa, Israel")
    values.update(changes)
    return AlertItem(**values)


class IntakeTests(unittest.TestCase):

    def intake(self, *items):
        return intake_alerts(items, [COMPANY], now=NOW)

    def test_partial_unclassified_with_location(self):
        hint, = self.intake(item())
        self.assertEqual((hint.requisition, hint.location_evidence), ("jr12345", "israel_claimed"))
        self.assertEqual((hint.coverage, hint.classification), ("partial", "unclassified"))

    def test_unknown_location_is_not_verified(self):
        hint, = self.intake(item(location=""))
        self.assertEqual(hint.location_evidence, "unknown")
        self.assertEqual(hint.classification, "unclassified")

    def test_foreign_is_rejected(self):
        self.assertEqual(self.intake(item(location="Munich, Germany")), ())

    def test_foreign_duplicate_cannot_survive_in_any_order(self):
        foreign = item(location="Munich, Germany")
        self.assertEqual(self.intake(item(), foreign), ())
        self.assertEqual(self.intake(foreign, item()), ())
        self.assertEqual(self.intake(item(location="Haifa, Israel; Munich, Germany")), ())

    def test_ambiguous_or_unknown_foreign_location_never_claimed_as_israel(self):
        for location in ("Unknown foreign city", "Paris, Israel",
                         "Haifa; Unrecognized place", "Haifa", "Remote worldwide"):
            with self.subTest(location=location):
                hint, = self.intake(item(location=location))
                self.assertEqual(hint.location_evidence, "unknown")

    def test_senior_full_time_even_student_titles_stay_unclassified(self):
        for title in ("Senior Software Engineer", "Backend Team Leader",
                      "Full-time Engineer", "Student Engineer"):
            hint, = self.intake(item(title=title))
            self.assertEqual(hint.classification, "unclassified")

    def test_malformed_company_does_not_crash(self):
        for malformed in ([], {}, None):
            self.assertEqual(self.intake(item(company=malformed)), ())
            self.assertEqual(self.intake(item(authenticated_company=malformed)), ())
        self.assertEqual(intake_alerts([item()], [None, {}], now=NOW), ())

    def test_untrusted_or_wrong_employer(self):
        for authenticated_company in (None, "", "NVIDIA"):
            self.assertEqual(self.intake(item(authenticated_company=authenticated_company)), ())

    def test_stale_future_and_naive(self):
        for timestamp in (NOW - timedelta(days=4), NOW + timedelta(seconds=1),
                          NOW.replace(tzinfo=None)):
            self.assertEqual(self.intake(item(received_at=timestamp)), ())

    def test_reject_bad_urls(self):
        for url in ("http://intel.wd1.myworkdayjobs.com/en-US/External/job/Haifa/Student_JR12345",
                    URL.replace("intel.wd1.myworkdayjobs.com", "intel.wd1.myworkdayjobs.com.evil.test"),
                    URL.replace("https://", "https://x@"),
                    URL.replace("/External/", "/Other/"),
                    URL.replace("Student_JR12345", "Student"),
                    URL.replace("/Haifa/", "/../"),
                    URL + "?redirect=https://example.test", URL + "#fragment",
                    URL.replace("Haifa", "%2e%2e")):
            self.assertEqual(self.intake(item(url=url)), (), url)

    def test_deduplicate_only_grounded_requisition(self):
        alias = URL.replace("/en-US/External/job/", "/job/")
        first, = self.intake(item(), item(url=alias))
        self.assertEqual(first.url, URL)
        self.assertEqual(len(self.intake(item(), item(url=URL.replace("12345", "12346")))), 2)

    def test_conflicting_title_does_not_select_winner(self):
        self.assertEqual(self.intake(item(), item(title="Different job")), ())

    def test_require_title_and_correct_config(self):
        self.assertEqual(self.intake(item(title="")), ())
        wrong = Company("Intel", BOARD.replace("/External", "/Other"))
        self.assertEqual(intake_alerts([item()], [wrong], now=NOW), ())

    def test_cross_check_disabled_company(self):
        self.assertEqual(intake_alerts([item()], [Company("Intel", BOARD, enabled=False)], now=NOW), ())


if __name__ == "__main__":
    unittest.main()
