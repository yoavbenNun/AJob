from collections import Counter

from fastapi.testclient import TestClient

from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web import app as web_app


def test_desktop_scores_only_cards_and_domestic_counter_candidates(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("AJOB_STRICT_STUDENT_FEED", "1")
    resume = tmp_path / "student.txt"
    resume.write_text("Candidate\nEDUCATION\nB.Sc. Software Engineering (in progress)", encoding="utf-8")
    monkeypatch.setattr(web_app, "get_active_resume", lambda _: resume)
    repo = JobRepository(tmp_path / "jobs.db")
    repo.initialize()
    degree = "Currently pursuing a bachelor degree in software engineering."
    part_time = "Time type: Part Time\nDevelop software."
    calls = Counter()
    actual_match = web_app.match_resume_to_job

    def track_scoring(profile, job):
        calls[job.title] += 1
        return actual_match(profile, job)

    monkeypatch.setattr(web_app, "match_resume_to_job", track_scoring)

    def add(title, *, place="Haifa, Israel", status="new", is_relevant=True,
            description=part_time, requirements=degree):
        repo.save(JobPosting(title, "Example", place, f"https://example.com/{title}",
                             status=status, is_relevant=is_relevant, description=description,
                             requirements=requirements))

    add("Verified Student Role")
    add("Second Student Role", status="applied")
    add("Unknown Hours", description="Student role, develop software.")
    add("Needs work history", requirements=degree + "\n2 years of experience in software development.")
    add("Confirm remaining studies", requirements=degree + "\nAt least 2 years till graduation.")
    add("Ignored Student Role", status="ignored")
    for seq in range(275):
        add(f"Foreign role {seq}", place="Warsaw, Poland")
        add(f"Not relevant role {seq}", is_relevant=False)

    client = TestClient(web_app.create_app(
        tmp_path / "jobs.db", resume_directory=tmp_path,
        outreach_database_path=tmp_path / "outreach.db",
        application_database_path=tmp_path / "applications.db",
        personal_notes_database_path=tmp_path / "notes.db",
        notification_recipient_updater=None,
    ), base_url="http://127.0.0.1")
    response = client.get("/", params={"status": "new"})
    assert response.status_code == 200
    assert [j.title for j in response.context["jobs"]] == ["Unknown Hours", "Verified Student Role"]
    assert response.context["dashboard_stats"] == {
        "relevant": 2, "possible": 1, "new": 1, "reviewed": 0, "applied": 1,
    }
    # Applied membership needs no fit computation until that card is rendered.
    assert calls == {"Verified Student Role": 1,
                     "Confirm remaining studies": 1, "Unknown Hours": 1}
    applied = client.get("/?relevance=applied")
    assert [j.title for j in applied.context["jobs"]] == ["Second Student Role"]
    assert len(applied.context["job_matches"]) >= 1
    assert all(j.id in applied.context["job_matches"] for j in applied.context["jobs"])
    assert calls["Second Student Role"] == 1

    response = client.get("/", params={"relevance": "possible"})
    assert [j.title for j in response.context["jobs"]] == ["Confirm remaining studies"]
    assert calls.get("Unknown Hours") == 1
    assert "Needs work history" not in calls

    response = client.get("/", params={"relevance": "all", "query": "Needs work history"})
    assert [j.title for j in response.context["jobs"]] == ["Needs work history"]
    assert calls["Needs work history"] == 1
    assert not any(title.startswith(("Foreign", "Not relevant")) for title in calls)
