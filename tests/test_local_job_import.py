import pytest

from fastapi.testclient import TestClient

from src.storage.job_repository import JobRepository
from src.web import local_job_import
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app

HOST = "demo.example.ts.net"
PHONE = "https://" + HOST
DESKTOP = "http://127.0.0.1:8001"
OWNER = "owner@example.test"
URL = "https://employer.example/jobs/abc"
HTML = """<script type="application/ld+json">{
  "@type": "JobPosting", "title": "Tools Intern",
  "hiringOrganization":{"name":"Demo Employer"},
  "description":"<p>Build internal software.</p><p>Test the API.</p>",
  "qualifications":"Python",
  "jobLocation":{"address":{"addressLocality":"Tel Aviv","addressCountry":"IL"}}
}</script>"""


def mobile_client(tmp_path, jobs):
    return TestClient(
        create_mobile_app(
            jobs, MobileAccess(HOST, OWNER),
            status_writer=lambda *_: True,
            shared_triage_path=tmp_path / "desktop_job_triage.db",
            manual_import_path=tmp_path / "manual_jobs.db",
        ),
        base_url=PHONE, client=("127.0.0.1", 51800),
        headers={"tailscale-user-login": OWNER, "x-forwarded-proto": "https"},
    )


def token(response):
    import re
    return re.search(r'name="token" value="([^"]+)"', response.text).group(1)


@pytest.mark.parametrize("stage_a", ["0", "1"])
def test_desktop_and_phone_share_imports_without_cloud_writes(tmp_path, monkeypatch, stage_a):
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", stage_a)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    def fetch(url):
        assert url == URL
        return URL, HTML

    monkeypatch.setattr(local_job_import, "_fetch_page", fetch)
    jobs = JobRepository(tmp_path / "jobs.db")
    jobs.initialize()
    desktop = create_app(tmp_path / "jobs.db", strict_student_default=True,
                         outreach_database_path=tmp_path / "outreach.db",
                         application_database_path=tmp_path / "applications.db",
                         notification_recipient_updater=None)
    with TestClient(desktop, base_url=DESKTOP) as desk, mobile_client(tmp_path, jobs) as phone:
        desktop_home, phone_home = desk.get("/"), phone.get("/")
        assert 'class="desktop-add-job"' in desktop_home.text and "data-inline-job-bubble" in desktop_home.text
        assert 'class="mobile-add-job-row"' in phone_home.text and "data-inline-job-bubble" not in phone_home.text
        d = {"url": URL, "token": token(desktop_home)}
        assert desk.post("/jobs/import", json={**d, "token": "invalid"},
                         headers={"Origin": DESKTOP}).status_code == 403
        assert desk.post("/jobs/import", json=d, headers={"Origin": PHONE}).status_code == 403
        assert phone.post("/jobs/import", json={**d, "token": token(phone_home)},
                          headers={"Origin": PHONE, "tailscale-user-login": "other@example.test"}).status_code in (401, 403)
        assert not (tmp_path / "manual_jobs.db").exists()
        assert desk.post("/jobs/import", json=d, headers={"Origin": DESKTOP}).status_code == 201
        assert desk.post("/jobs/import", json=d, headers={"Origin": DESKTOP}).status_code == 409
        assert "Tools Intern" in desk.get("/?relevance=possible").text
        assert "Tools Intern" in phone.get("/?view=possible").text
        assert "Tools Intern" not in phone.get("/?view=matches").text
        assert not jobs.list_all()
        local_path = tmp_path / "manual_jobs.db"
        local = local_job_import.LocalJobs(jobs, local_path)
        job = local.list_all()[0]
        assert job.requirements == "Python"
        assert "Build internal software." in phone.get(f"/jobs/{job.id}").text
        assert "Tools Intern" in desk.get(f"/jobs/{job.id}").text

        form = {"url": "https://employer.example/jobs/another", "title": "System Intern",
                "description": "Build tools for engineers.", "requirements": "C++",
                "company": "Demo Employer", "token": token(phone.get("/"))}
        assert phone.post("/jobs/import", json=form).status_code == 403
        assert phone.post("/jobs/import", json=form, headers={"Origin": PHONE}).status_code == 201
        assert "System Intern" in desk.get("/?relevance=possible").text
        assert "System Intern" in phone.get("/?view=possible").text
        assert not jobs.list_all()

        import re
        status_html = phone.get(f"/jobs/{job.id}").text
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', status_html).group(1)
        assert phone.post(f"/jobs/{job.id}/status", data={
            "csrf_token": csrf, "expected": "new", "status": "applied",
        }, headers={"Origin": PHONE}, follow_redirects=False).status_code == 303
        assert "Tools Intern" in desk.get("/?relevance=applied").text
        assert "Tools Intern" not in desk.get("/?relevance=possible").text


def test_import_only_interprets_job_metadata_and_rejects_non_https():
    import pytest
    assert local_job_import.parse_posting(URL, HTML).company == "Demo Employer"
    with pytest.raises(local_job_import.ImportError):
        local_job_import.parse_posting(URL, "<title>Company homepage</title>")
    with pytest.raises(local_job_import.ImportError):
        local_job_import.public_https("http://employer.example/jobs/abc")
