"""Desktop score selection follows actual Stage A cards, including HTTPS rows."""
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from src.resume.resume_manager import save_active_resume
from src.web.app import create_app
from src.web.local_https_jobs import LocalHttpsJobRepository
from test_local_https_jobs import make_repository


def _resume(root: Path):
    document = Document()
    document.add_paragraph("Example Candidate\nThird-year Software Engineering student")
    document.add_paragraph("SKILLS\nPython, SystemVerilog")
    document.add_paragraph("EDUCATION\nB.Sc. Software Engineering (in progress)")
    content = BytesIO()
    document.save(content)
    save_active_resume(root, "student.docx", content.getvalue())


@pytest.mark.parametrize("match_failure", [False, True])
def test_desktop_https_possible_card_scores_even_if_legacy_flag_false(tmp_path, monkeypatch, match_failure):
    repo, requests, row = make_repository()
    row.update(is_relevant=False, title="Formal Verification Student", location="Herzliya, Israel",
               description="Develop model checking proofs for RTL.", requirements="Python. SystemVerilog.")
    monkeypatch.setenv("AJOB_LOCAL_JOB_HTTPS", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setattr(LocalHttpsJobRepository, "from_env", lambda: repo)
    _resume(tmp_path)
    import src.web.app as web_app

    original_match = web_app.match_resume_to_job
    calls = []

    def count_match(profile, job):
        calls.append(job.id)
        if match_failure:
            raise ValueError("synthetic failed match")
        return original_match(profile, job)

    monkeypatch.setattr(web_app, "match_resume_to_job", count_match)
    app = create_app(tmp_path / "unused.db", resume_directory=tmp_path,
                     outreach_database_path=tmp_path / "outreach.db",
                     application_database_path=tmp_path / "applications.db",
                     personal_notes_database_path=tmp_path / "notes.db",
                     notification_recipient_updater=None, strict_student_default=True)
    client = TestClient(app, base_url="http://127.0.0.1")
    page = client.get("/?relevance=possible")
    assert page.status_code == 200
    assert page.context["triage_buckets"][1] == "possible"
    assert page.context["candidate_profile_available"]
    assert "Formal Verification Student" in page.text
    assert "Update your resume to see a match score" not in page.text
    assert calls == [1]
    if match_failure:
        assert page.context["resume_match_failed_ids"] == {1}
        assert "Match score unavailable for this job." in page.text
    else:
        match = page.context["job_matches"][1]
        assert f"<strong>{match.score}</strong><span>/100 match</span>" in page.text
        # Repeated reads use the existing presentation cache, never rescore.
        assert client.get("/?relevance=possible").context["job_matches"][1] == match
        assert calls == [1]
    assert all(not request.url.path.endswith("/ajob_status") for request in requests)
    assert not (tmp_path / "unused.db").exists()
