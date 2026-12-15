
from starlette.testclient import TestClient

from src.models import JobPosting
from src.storage.personal_notes_repository import PersonalNotesRepository
from src.web.mobile import MobileAccess, create_mobile_app

HOST = "demo.example.ts.net"
ORIGIN = "https://" + HOST
OWNER = "owner@example.test"
NOTE = "/jobs/42/personal-note"
HEADERS = {"X-AJob-Notes": "1", "Origin": ORIGIN}


class Jobs:
    def list_all(self):
        return [JobPosting("Software Student", "Example", "Tel Aviv", "https://example.test/job",
                           id=42, status="applied")]

    def get_by_id(self, job_id):
        return self.list_all()[0] if job_id == 42 else None


def test_private_iphone_notes_share_storage_and_reject_stale_updates(tmp_path):
    path = tmp_path / "personal_notes.db"
    desktop = PersonalNotesRepository(path)
    desktop.initialize()
    desktop.save(42, "Private fixture")
    app = create_mobile_app(Jobs(), MobileAccess(HOST, OWNER), status_writer=lambda *_: True,
                            shared_triage_path=tmp_path / "desktop_job_triage.db", notes_path=path)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 51800),
                    headers={"tailscale-user-login": OWNER, "x-forwarded-proto": "https"}) as phone:
        listing = phone.get("/?view=applied")
        assert listing.status_code == 200 and "card-note has-note" in listing.text
        assert "Private fixture" not in listing.text
        assert phone.get(NOTE).status_code == 403
        assert phone.get(NOTE, headers={**HEADERS, "tailscale-user-login": "other@example.test"}).status_code == 403
        assert phone.get(NOTE, headers={**HEADERS, "tailscale-funnel-request": "1"}).status_code == 403
        assert phone.get("/jobs/43/personal-note", headers=HEADERS).status_code == 404
        reply = phone.get(NOTE, headers=HEADERS)
        assert reply.headers["cache-control"] == "no-store"
        assert reply.json()["note"] == "Private fixture"
        value = {"note": "Phone update", "token": reply.json()["token"]}
        assert phone.post(NOTE, headers={**HEADERS, "Origin": "https://other.example.test"}, json=value).status_code == 403
        assert phone.post(NOTE, headers=HEADERS, json={**value, "note": "x" * 2001}).status_code == 400
        assert phone.post(NOTE, headers=HEADERS, json={**value, "note": "x" * 25000}).status_code == 413
        saved = phone.post(NOTE, headers=HEADERS, json=value)
        assert saved.status_code == 200
        assert desktop.for_jobs([42]) == {42: "Phone update"}
        desktop.save(42, "Later desktop edit")
        assert phone.post(NOTE, headers=HEADERS, json={"note": "", "token": saved.json()["token"]}).status_code == 409
        fresh = phone.get(NOTE, headers=HEADERS).json()
        assert fresh["note"] == "Later desktop edit"
        assert phone.post(NOTE, headers=HEADERS, json={"note": "", "token": fresh["token"]}).status_code == 200
        assert desktop.for_jobs([42]) == {}
