"""Durable synthetic alert pipeline; no live DB, requests or mailbox."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
import sqlite3

import pytest

from src.models import Company, JobPosting, ResumeProfile
from src.notifications.alert_intake import AlertItem, intake_alert_batch, intake_linkedin_creation_batch, intake_linkedin_daily_batch
from src.notifications.alert_inbox import AlertInbox
from src.notifications.alert_projection import VerifiedEmployerDetail

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
BOARD = "https://intel.wd1.myworkdayjobs.com/en-US/External"
URL = BOARD + "/job/Haifa/Student_JR12345"
COMPANIES = [Company("Intel", BOARD)]
TITLE = "Software Engineer Student"
PLACE = "Haifa, Israel"
PROFILE = ResumeProfile("<memory>", "Example Student", "Israel", "", "", ("Python",),
                        "B.Sc. Software Engineering, currently enrolled", "", "", "", "")


def linkedin(location=PLACE, *, auth="linkedin.com", received=NOW):
    prefix = "Your job alert has been created: Synthetic test.\nYou will receive notifications.\n\n"
    body = prefix + "Student engineer\nExample Lab\n" + location + "\nView job: "
    body += "https://www.linkedin.com/" + "comm/jobs/view/" + "1234567890"
    body += "?example=synthetic"
    return intake_linkedin_creation_batch(body, authenticated_provider=auth,
                                          received_at=received, now=NOW)


def employer(location=PLACE, title=TITLE):
    return intake_alert_batch([AlertItem("Intel", "Intel", NOW, title, URL, location)],
                              COMPANIES, now=NOW)


def detail(requirements="Currently enrolled in a B.Sc. Software Engineering degree.", title=TITLE):
    return VerifiedEmployerDetail(JobPosting(title, "Intel", PLACE, URL,
        "Develop software systems in Python.", requirements + " Part-time, 20 hours per week."),
        "Intel")


def rows(inbox, evidence=(), profile=PROFILE, now=NOW):
    return inbox.dashboard_rows(evidence, COMPANIES, profile=profile, now=now)


def test_durable_replay_and_shared_read_contract(tmp_path):
    path = tmp_path / "synthetic_alert_inbox.db"
    with closing(sqlite3.connect(path)) as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        inbox.ingest(linkedin())
        inbox.ingest(linkedin())
    with closing(sqlite3.connect(path)) as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        lead, = rows(inbox, [detail()])
        assert lead["kind"] == "needs_evidence"
        assert lead["preview_classification"] == "unclassified"
        assert lead["url"].endswith("/jobs/view/1234567890")
        assert "?" not in lead["url"]
        assert lead["company"] == "Example Lab"
        assert lead["location_claim"] == PLACE
        assert len(rows(inbox, now=NOW + timedelta(days=4))) == 0
        assert {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")} == {"alert_leads", "alert_blocks"}


def test_foreign_tombstone_survives_reopen_regardless_of_arrival_order(tmp_path):
    for idx, batches in enumerate(([linkedin(), linkedin("Munich, Germany")],
                                    [linkedin("Munich, Germany"), linkedin()])):
        path = tmp_path / f"synthetic_{idx}.db"
        with closing(sqlite3.connect(path)) as connection:
            inbox = AlertInbox(connection)
            inbox.initialize()
            for batch in batches:
                inbox.ingest(batch)
        with closing(sqlite3.connect(path)) as connection:
            inbox = AlertInbox(connection)
            inbox.ingest(linkedin())
            assert rows(inbox) == ()
            assert connection.execute("SELECT count(*) FROM alert_blocks").fetchone()[0] == 1


def test_unauthenticated_and_stale_claims_cannot_block():
    with sqlite3.connect(":memory:") as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        inbox.ingest(linkedin())
        inbox.ingest(linkedin("Munich, Germany", auth=None))
        inbox.ingest(linkedin("Munich, Germany", received=NOW-timedelta(days=5)))
        assert len(rows(inbox)) == 1
        assert connection.execute("SELECT count(*) FROM alert_blocks").fetchone()[0] == 0


def test_workday_conflicts_and_exact_detail_positive_path():
    with sqlite3.connect(":memory:") as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        inbox.ingest(employer())
        lead, = rows(inbox)
        assert lead["kind"] == "needs_evidence"
        verified = detail()
        lead, = rows(inbox, [verified])
        assert lead["kind"] == "verified_relevant_preview"
        assert lead["preview_classification"] == "relevant"
        assert verified.job.stage_a_classification is None
        # Explicit wrong-degree evidence stays separate, never a verified lead.
        lead, = rows(inbox, [detail("Currently enrolled in Electrical Engineering degree only.")])
        assert lead["kind"] == "needs_evidence"
        assert rows(inbox)[0]["preview_classification"] == "unclassified"
        inbox.ingest(employer("Munich, Germany"))
        inbox.ingest(employer())
        assert rows(inbox, [verified]) == ()


def test_conflicting_approved_location_labels_block_same_id():
    with sqlite3.connect(":memory:") as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        inbox.ingest(employer())
        inbox.ingest(employer("Tel Aviv, Israel"))
        assert rows(inbox) == ()


def daily(*, company="Example Lab", title="Student engineer", location=PLACE,
          intro_company=None, intro_title=None, tags=(), auth="linkedin.com",
          received=NOW, url=None):
    header = (f"Hi Example,\n{intro_company or company} is hiring for a {intro_title or title} role. "
              'This is based on your alert for " Synthetic search".\n')
    url = url or ("https://www.linkedin.com/" + "comm/jobs/view/" + "1234567890" + "/?example=test")
    body = "\n".join([header, title, company, location, *tags, "View job: " + url,
                      "-" * 30, "See all jobs on LinkedIn: ignored"])
    return intake_linkedin_daily_batch(body, authenticated_provider=auth,
                                       received_at=received, now=NOW)


@pytest.mark.parametrize("tags", [(), ("This company is actively hiring",),
                                  ("3 company alumni",)])
def test_daily_alert_ingest_and_creation_replay(tmp_path, tags):
    path = tmp_path / "synthetic_daily.db"
    with closing(sqlite3.connect(path)) as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        inbox.ingest(daily(tags=tags))
        inbox.ingest(linkedin())
    with closing(sqlite3.connect(path)) as connection:
        inbox = AlertInbox(connection)
        lead, = rows(inbox, [detail()])
        assert lead["kind"] == "needs_evidence"
        assert lead["preview_classification"] == "unclassified"
        assert lead["title"] == "Student engineer"
        assert lead["company"] == "Example Lab"
        assert lead["url"].endswith("/jobs/view/1234567890")
        assert "?" not in lead["url"]
        assert "Synthetic search" not in repr(lead)


@pytest.mark.parametrize("changes", [
    {"intro_company": "Different Lab"}, {"intro_title": "Other role"},
    {"tags": ("Unsupported tag",)}, {"location": "Munich, Germany"},
])
def test_daily_authenticated_conflict_blocks_prior_creation(changes):
    with closing(sqlite3.connect(":memory:")) as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        inbox.ingest(linkedin())
        inbox.ingest(daily(**changes))
        inbox.ingest(linkedin())
        assert not rows(inbox)
        assert connection.execute("SELECT count(*) FROM alert_blocks").fetchone()[0] == 1


def test_daily_untrusted_stale_and_malicious_link_do_not_block():
    with closing(sqlite3.connect(":memory:")) as connection:
        inbox = AlertInbox(connection)
        inbox.initialize()
        inbox.ingest(linkedin())
        for changes in ({"auth": None}, {"received": NOW-timedelta(days=5)},
                        {"url": "https://example.test/jobs/view/1234567890"}):
            inbox.ingest(daily(**changes))
        assert len(rows(inbox)) == 1
        assert connection.execute("SELECT count(*) FROM alert_blocks").fetchone()[0] == 0


def test_daily_observed_curly_quote_delimiters():
    body = ("Hi Example,\nExample Lab is hiring for a Student engineer role. "
            "This is based on your alert for \u201cSynthetic search\u201d.\n"
            "Student engineer\nExample Lab\nJerusalem District, Israel\n"
            "View job: " + "https://www.linkedin.com/" + "comm/jobs/view/" + "1234567891" +
            "/?example=test\n" + "-" * 30 + "\nSee all jobs on LinkedIn: ignored")
    result = intake_linkedin_daily_batch(body, authenticated_provider="linkedin.com",
                                        received_at=NOW, now=NOW)
    hint, = result.hints
    assert hint.claimed_location == "Jerusalem District, Israel"
    assert hint.classification == "unclassified"
