"""Referral People links are deterministic, bounded, and the same on both UIs."""
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.linkedin_people import referral_keywords, linkedin_people_url
from src.web.mobile import MobileAccess, create_mobile_app

DOMAIN_ROLES = "(senior OR lead OR manager OR principal)"
GENERIC_ROLES = "(senior OR lead OR manager OR staff OR principal)"


@pytest.mark.parametrize("title,domain", [
    ("Firmware Engineer Intern - Student Position", "firmware"),
    ("Formal Verification Student (20 hours/week)", "formal verification"),
    ("סטודנט/ית אימות פורמלי", "formal verification"),
    ("סטודנט/ית RTL Verification Engineer", "RTL"),
    ("Design Verification Intern", "design verification"),
    ("Embedded Software Student - part time", "embedded"),
    ("Junior DevOps Engineer (Graduate)", "DevOps"),
    ("Security Research Internship", "security"),
    ("C++ & Python Intern", "C++"),
    ("C# Developer Student", "C#"),
    ("משרת סטודנט בהנדסת תוכנה", "software"),
    ("Backend Engineering Student", "backend"),
    ("FPGA Student", "FPGA"),
    ("ASIC design intern", "ASIC"),
    ("Graduate Python Engineer", "Python"),
])
def test_specific_title_selects_discipline_not_student_title(title, domain):
    assert referral_keywords("Example Systems", title) == f'"Example Systems" AND "{domain}" AND {DOMAIN_ROLES}'


@pytest.mark.parametrize("title", ["Intern", "Student Position (Part Time)", "Junior Graduate",
                                  "משרת סטודנט", "", "Summer Internship - Israel"])
def test_generic_or_ambiguous_title_never_invents_team(title):
    assert referral_keywords("Example Systems", title) == f'"Example Systems" AND {GENERIC_ROLES}'


def test_bounded_literals_no_untrusted_boolean_or_url_injection():
    job = JobPosting('Intern " OR (student) NOT x &keywords=evil\r\nsecurity',
                     'A & B") OR (\n Berlin\x00\u202e<script>', 'Israel', 'https://example.test/1')
    url = linkedin_people_url(job)
    split = urlsplit(url)
    assert (split.scheme, split.netloc, split.path) == ("https", "www.linkedin.com", "/search/results/people/")
    assert not split.fragment
    params = parse_qs(split.query, strict_parsing=True)
    assert set(params) == {"keywords"} and len(params["keywords"]) == 1
    assert params["keywords"][0] == f'"A & B OR Berlin script" AND "security" AND {DOMAIN_ROLES}'
    assert " NOT " not in params["keywords"][0]
    assert referral_keywords("", "Firmware intern") == f'"firmware" AND {DOMAIN_ROLES}'
    assert referral_keywords("", "") == GENERIC_ROLES
    assert len(referral_keywords("A"*5000, "firmware"*5000)) < 160
    assert referral_keywords('A & B', 'C++ student') == f'"A & B" AND "C++" AND {DOMAIN_ROLES}'


class PeopleLinks(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.links = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a" and "linkedin.com/search/results/people/" in values.get("href", ""):
            self.links.append(values)


@pytest.mark.parametrize("title,domain", [
    ("Firmware Student", "firmware"),
    ("סטודנט/ית Formal Verification (Intern)", "formal verification"),
    ("C++ Student", "C++"),
    ("Intern", None),
    ('Intern " OR manager <script> AND', None),
])
def test_every_existing_people_link_uses_shared_query(tmp_path, monkeypatch, title, domain):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AJOB_LOCAL_JOB_HTTPS", raising=False)
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "0")
    db = tmp_path / "jobs.db"
    jobs = JobRepository(db)
    jobs.initialize()
    job = JobPosting(title, "A & B", "Haifa, Israel", "https://example.test/1", status="applied")
    job_id = jobs.save(job)
    desktop = create_app(db, strict_student_default=True,
                         outreach_database_path=tmp_path/"outreach.db",
                         application_database_path=tmp_path/"apps.db",
                         personal_notes_database_path=tmp_path/"notes.db")
    owner, host = "owner@example.test", "demo.example.ts.net"
    access = MobileAccess(host, owner)
    shared = create_mobile_app(jobs, access, status_writer=lambda *_: True,
                              shared_triage_path=tmp_path/"desktop_job_triage.db")
    legacy = create_mobile_app(jobs, access)
    expected = f'"A & B" AND "{domain}" AND {DOMAIN_ROLES}' if domain else f'"A & B" AND {GENERIC_ROLES}'
    with TestClient(desktop, base_url="http://127.0.0.1") as computer:
        for path in ("/?relevance=applied", f"/jobs/{job_id}"):
            response = computer.get(path)
            assert response.status_code == 200
            links = PeopleLinks(response.text).links
            assert len(links) == 1
            assert links[0]["href"] == linkedin_people_url(job)
            assert links[0]["target"] == "_blank"
            assert set(links[0]["rel"].split()) == {"noopener", "noreferrer"}
    for app, listing in ((shared, "/?view=applied"), (legacy, "/?view=all")):
        with TestClient(app, base_url="https://"+host, client=("127.0.0.1", 51800),
                        headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"}) as phone:
            for path in (listing, f"/jobs/{job_id}"):
                response = phone.get(path)
                assert response.status_code == 200
                links = PeopleLinks(response.text).links
                assert len(links) == 1
                assert links[0]["href"] == linkedin_people_url(job)
                assert links[0]["aria-label"] == "Find People on LinkedIn"
                assert set(links[0]["rel"].split()) == {"noopener", "noreferrer"}
                assert "target" not in links[0]  # retain iOS universal link/Safari handling
                assert parse_qs(urlsplit(links[0]["href"]).query) == {"keywords": [expected]}