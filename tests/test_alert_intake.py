"""Synthetic boundary tests only; no provider email format is assumed."""
from datetime import datetime, timedelta, timezone
import unittest

from src.models import Company
from src.notifications.alert_intake import AlertItem, intake_alerts, intake_linkedin_creation_text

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


class LinkedInCreationTests(unittest.TestCase):
    base = "https://www.linkedin.com/"
    job_id = "1234567890"
    header = "Your job alert has been created: Synthetic test.\nYou will receive notifications.\n\n"
    separator = "\n\n" + "-" * 30 + "\n\n"

    def card(self, *, title="Junior engineer", company="Example Lab",
             location="Haifa, Israel", url=None, repeat=1):
        url = url or self.base + "comm/jobs/view/" + self.job_id
        return "\r\n".join([title, company, location, "",
                            "This company is actively hiring"] +
                           ["View job: " + url] * repeat)

    def intake(self, *cards, auth="linkedin.com", received_at=NOW):
        body = self.header + self.separator.join(cards) + "\n\nSee all jobs: ignored"
        return intake_linkedin_creation_text(body, authenticated_provider=auth,
                                              received_at=received_at, now=NOW)

    def test_multi_card_repeated_links_and_stripping(self):
        first = self.card(url=self.base + "comm/jobs/view/" + self.job_id +
                          "?example=synthetic#fragment", repeat=3)
        second = self.card(url=self.base + "jobs/view/1234567891")
        hints = self.intake(first, second, first)
        self.assertEqual(len(hints), 2)
        self.assertEqual(hints[0].url, self.base + "jobs/view/" + self.job_id)
        self.assertEqual(hints[0].requisition, "linkedin:" + self.job_id)
        self.assertTrue(all(h.coverage == "partial" and h.classification == "unclassified"
                            for h in hints))

    def test_reject_untrusted_provider_and_stale_mail(self):
        for auth in (None, "evil.test", "LinkedIn.com"):
            self.assertEqual(self.intake(self.card(), auth=auth), ())
        for time in (NOW - timedelta(days=4), NOW + timedelta(seconds=1),
                     NOW.replace(tzinfo=None)):
            self.assertEqual(self.intake(self.card(), received_at=time), ())

    def test_malicious_and_noncanonical_paths_rejected(self):
        good = self.base + "comm/jobs/view/" + self.job_id
        for url in (good.replace("https://", "http://"),
                    good.replace("www.linkedin.com", "www.linkedin.com.evil.test"),
                    good.replace("https://", "https://user@"),
                    good.replace("linkedin.com", "linkedin.com:443"),
                    good.replace("linkedin.com", "linkedin.com:444"),
                    good.replace("/comm/", "/redirect/"),
                    good.replace("/view/", "/view/%32"),
                    good + "/extra",
                    good.replace(self.job_id, "1234")):
            self.assertEqual(self.intake(self.card(url=url)), ())

    def test_conflicting_id_rejected_regardless_of_order(self):
        good = self.card()
        for changes in ({"title": "Different title"}, {"company": "Other Lab"},
                        {"location": "Tel Aviv, Israel"}, {"location": "Paris, France"}):
            other = self.card(**changes)
            self.assertEqual(self.intake(good, other), ())
            self.assertEqual(self.intake(other, good), ())
        mixed = good + "\nView job: " + self.base + "jobs/view/1234567891"
        self.assertEqual(self.intake(mixed), ())

    def test_missing_fields_and_unsupported_body_rejected(self):
        for changes in ({"title": ""}, {"company": ""}, {"location": ""}):
            self.assertEqual(self.intake(self.card(**changes)), ())
        self.assertEqual(intake_linkedin_creation_text(self.card(),
                         authenticated_provider="linkedin.com", received_at=NOW, now=NOW), ())

    def test_geography_and_unclassified(self):
        foreign = self.card(location="Paris, France")
        unknown = self.card(location="Some city")
        self.assertEqual(self.intake(foreign), ())
        hint, = self.intake(unknown)
        self.assertEqual(hint.location_evidence, "unknown")
        senior, = self.intake(self.card(title="Senior team lead"))
        self.assertEqual(senior.classification, "unclassified")


if __name__ == "__main__":
    unittest.main()
