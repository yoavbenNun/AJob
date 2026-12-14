from fastapi.testclient import TestClient

from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.posting_preview import summarize_mobile_job


def test_desktop_triage_moves_one_job_between_exclusive_views(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AJOB_STRICT_STUDENT_FEED", raising=False)
    db = tmp_path / "jobs.db"
    repository = JobRepository(db)
    repository.initialize()
    job_id = repository.save(JobPosting(
        "Software Student", "Example", "Tel Aviv, Israel", "https://example.test/roles/1",
        description="Build Python services.",
    ))
    app = create_app(
        db, outreach_database_path=tmp_path / "outreach.db",
        application_database_path=tmp_path / "applications.db",
        strict_student_default=True,
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        detail = client.get(f"/jobs/{job_id}")
        assert detail.status_code == 200
        csrf = detail.context["csrf_token"]
        assert 'Job status updated' in detail.text
        assert 'Find People on LinkedIn' in detail.text

        def move(stage, expected, *, fast=True, token=csrf):
            return client.post(
                f"/jobs/{job_id}/status",
                data={"status": stage, "expected_status": expected,
                      "return_to": "detail", "csrf_token": token},
                headers={"Accept": "application/json"} if fast else {},
                follow_redirects=False,
            )

        def verify(stage, backing_status):
            for view in ("relevant", "possible", "reviewed", "applied"):
                page = client.get("/", params={"relevance": view})
                assert page.status_code == 200
                assert (job_id in {job.id for job in page.context["jobs"]}) == (view == stage)
                assert page.context["dashboard_stats"][view] == int(view == stage)
            assert client.get(f"/jobs/{job_id}").context["triage_stage"] == stage
            assert repository.get_by_id(job_id).status == backing_status

        assert move("possible", "new").json() == {"stage": "possible", "status": "new"}
        verify("possible", "new")
        assert move("reviewed", "new").json() == {"stage": "reviewed", "status": "reviewed"}
        verify("reviewed", "reviewed")
        assert move("applied", "new").status_code == 409
        assert move("applied", "reviewed", token="invalid").status_code == 403
        verify("reviewed", "reviewed")
        response = move("applied", "reviewed", fast=False)
        assert response.status_code == 303
        assert response.headers["location"] == f"/jobs/{job_id}?updated=1"
        verify("applied", "applied")
        assert move("relevant", "applied").json() == {"stage": "relevant", "status": "new"}
        verify("relevant", "new")


def test_compact_posting_keeps_core_role_and_required_schedule():
    preview = summarize_mobile_job(
        "Responsibilities\nBuild data pipelines for the engineering team.",
        "Minimum qualifications\nCurrently enrolled in a Software Engineering degree.\n"
        "Must be available at least 3 days per week.",
    )
    assert "Build data pipelines" in str(preview)
    assert "3 days per week" in str(preview)
