"""Render the current desktop and iPhone views from offline fictional fixtures."""

import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-channel", default=None)
    args = parser.parse_args()
    for key in tuple(os.environ):
        if key.startswith(("AJOB_", "SMTP_")) or key in {
            "DATABASE_URL", "RESUME_DIRECTORY", "CANDIDATE_PROFILE_JSON",
        }:
            os.environ.pop(key)
    sys.path.insert(0, str(ROOT))
    output = ROOT / "docs" / "images"
    previous = Path.cwd()
    with TemporaryDirectory(prefix="ajob-portfolio-", ignore_cleanup_errors=True) as temp:
        data = Path(temp)
        os.chdir(data)
        try:
            render(data, output, args.browser_channel)
        finally:
            os.chdir(previous)


def render(data, output, channel):
    from docx import Document
    from fastapi.testclient import TestClient
    from playwright.sync_api import expect, sync_playwright
    from src.models import JobPosting
    from src.resume.resume_parser import parse_resume
    from src.storage.job_repository import JobRepository
    from src.storage.personal_notes_repository import PersonalNotesRepository
    from src.web.app import create_app
    from src.web.mobile import MobileAccess, create_mobile_app
    from src.web.mobile_shared_triage import SharedTriage

    resume_dir = data / "resume"
    resume_dir.mkdir()
    resume = Document()
    for line in (
        "Alex Example", "SUMMARY", "Software engineering student building backend services.",
        "TECHNICAL SKILLS", "Python, FastAPI, PostgreSQL, Docker, Git, TypeScript",
        "PROJECTS", "Built Python REST APIs with FastAPI and PostgreSQL.",
        "EDUCATION", "B.Sc. Software Engineering, Example University",
    ):
        resume.add_paragraph(line)
    resume_path = resume_dir / "demo-resume.docx"
    resume.save(resume_path)
    from src.resume.resume_manager import save_active_resume
    save_active_resume(resume_dir, resume_path.name, resume_path.read_bytes())
    companies = data / "companies.yaml"
    companies.write_text("companies:\n" + "".join(
        f"  - name: {name}\n    careers_url: https://example.test/{i}/jobs\n"
        for i, name in enumerate(("Example Systems", "Sample Labs", "Demo Cloud", "Harbor Software"))
    ), encoding="utf-8")

    repo = JobRepository(data / "jobs.db")
    repo.initialize()
    entries = [
        ("Backend Software Engineering Intern", "Example Systems", "Tel Aviv, Israel", "new"),
        ("Platform Engineering Student", "Sample Labs", "Haifa, Israel", "new"),
        ("Data Engineering Intern", "Demo Cloud", "Herzliya, Israel", "new"),
        ("Software Tools Student", "Harbor Software", "Petah Tikva, Israel", "new"),
        ("Cloud Automation Intern", "Example Systems", "Tel Aviv, Israel", "reviewed"),
        ("Infrastructure Software Intern", "Demo Cloud", "Haifa, Israel", "applied"),
    ]
    ids = []
    for i, (title, company, location, status) in enumerate(entries, 1):
        repo.save(JobPosting(
            title, company, location, f"https://example.test/jobs/{i}", status=status,
            description=("Design, test and maintain Python APIs for a fictional developer platform. "
                         "Collaborate with engineers on service reliability and integration tests. "
                         "This is a part-time internship of 20 hours per week."),
            requirements=("Currently pursuing a B.Sc. in software engineering or computer science. "
                          "Familiarity with Python, REST APIs and Git. Knowledge of PostgreSQL is a plus."),
        ))
        ids.append(repo.get_by_url(f"https://example.test/jobs/{i}").id)

    notes_path = data / "personal_notes.db"
    notes = PersonalNotesRepository(notes_path)
    notes.initialize()
    notes.save(ids[3], "Ask about the team’s testing workflow and the 20-hour schedule.")
    triage_path = data / "desktop_job_triage.db"
    triage = SharedTriage(triage_path)

    def write_status(job_id, target, previous):
        return repo.update_status(job_id, target, expected_status=previous) is not None

    for index, job_id in enumerate(ids[:4]):
        assert triage.move(job_id, "possible" if index == 0 else "matches", "new", {}, write_status)
    desktop = create_app(
        data / "jobs.db", resume_directory=resume_dir, company_config_path=companies,
        personal_notes_database_path=notes_path, outreach_database_path=data / "outreach.db",
        application_database_path=data / "applications.db", notification_recipient_updater=None,
        strict_student_default=True,
    )
    phone_host = "demo.example.ts.net"
    phone_url = "https://" + phone_host
    account = "demo@example.test"
    phone = create_mobile_app(
        repo, MobileAccess(phone_host, account), profile=parse_resume(resume_path),
        status_writer=write_status, shared_triage_path=triage_path, notes_path=notes_path,
    )

    with TestClient(desktop, base_url="http://127.0.0.1:8001") as desk, TestClient(
        phone, base_url=phone_url, client=("127.0.0.1", 51800),
        headers={"tailscale-user-login": account, "x-forwarded-proto": "https"},
    ) as mobile, sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel)

        def capture(client, origin, width, height, touch=False):
            tab = browser.new_page(viewport={"width": width, "height": height}, is_mobile=touch,
                                   has_touch=touch, device_scale_factor=1, color_scheme="light")

            def respond(route):
                req = route.request
                if not req.url.startswith(origin + "/") or req.method != "GET":
                    route.abort()
                    return
                response = client.get(req.url, headers=req.headers)
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

            tab.route("**/*", respond)
            return tab

        def shot(tab, filename, marker):
            expect(tab.locator(marker).first).to_be_visible()
            tab.evaluate("document.fonts.ready.then(() => true)")
            tab.screenshot(path=str(output / filename), animations="disabled")

        desk_url = "http://127.0.0.1:8001"
        tab = capture(desk, desk_url, 1440, 1080)
        assert tab.goto(desk_url + "/?relevance=relevant", wait_until="load").ok
        shot(tab, "dashboard.png", ".desktop-card-linkedin")
        assert tab.goto(f"{desk_url}/jobs/{ids[3]}", wait_until="load").ok
        shot(tab, "job-detail.png", "#job-content h1")
        match = tab.locator("#resume-match")
        if match.count():
            match.evaluate("e => { e.open = true; e.scrollIntoView({block:'start'}); }")
            shot(tab, "resume-match.png", "#resume-match")
        tab.close()

        tab = capture(mobile, phone_url, 390, 844, touch=True)
        assert tab.goto(phone_url + "/?view=matches", wait_until="load").ok
        note = tab.locator(".card-note.has-note").first
        note.tap()
        expect(tab.locator(".card-note-input:visible")).to_have_value(
            "Ask about the team’s testing workflow and the 20-hour schedule.")
        shot(tab, "iphone-dashboard.png", ".card-note-preview:visible")
        assert tab.goto(f"{phone_url}/jobs/{ids[3]}", wait_until="load").ok
        shot(tab, "iphone-job-detail.png", ".detail-heading")
        browser.close()
    print("Rendered desktop and iPhone screenshots from fictional local fixtures.")


if __name__ == "__main__":
    main()
