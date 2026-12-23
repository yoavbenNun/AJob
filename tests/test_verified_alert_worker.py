from dataclasses import replace
import io
import json
from pathlib import Path
from urllib.parse import quote, urlencode
from uuid import uuid4

import psycopg
from scripts.stage0_benchmark import PROFILE
from starlette.testclient import TestClient
from test_alert_import_cli import NOW, envelope
from test_postgres_scan_integration import cluster  # noqa: F401

from src.models import JobPosting
from src.notifications.alert_import_cli import main
from src.notifications.verified_alert_promotion import VerifiedEmployerPosting
from src.notifications.verified_alert_worker import run_verified_alert_worker
from src.storage.postgres_job_repository import PostgresJobRepository
from src.storage.scan_store import ScanStore
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_repository import MobileJobs


def test_daily_cli_to_two_existing_dashboards_with_disposable_roles(cluster, tmp_path, monkeypatch):
    monkeypatch.delenv("AJOB_VERIFIED_ALERT_PROMOTION", raising=False)
    assert run_verified_alert_worker(tmp_path / "missing", None, PROFILE,
        verifier=lambda _: None, employer_hosts={}, now=NOW) == {"disabled": 1}

    host = "official.example.test"
    employer = "Example Lab"
    role_name = "alert_" + uuid4().hex
    writer_role, reader_role = role_name + "_w", role_name + "_r"
    owner = PostgresJobRepository(cluster)
    owner.initialize()
    with psycopg.connect(cluster, autocommit=True) as admin:
        admin.execute(Path("deployment/manual-stage-a-decisions.sql").read_text())
        admin.execute(f"CREATE ROLE {writer_role} NOLOGIN")
        admin.execute(f"CREATE ROLE {reader_role} NOLOGIN")
        admin.execute("ALTER TABLE job_postings ENABLE ROW LEVEL SECURITY")
        admin.execute(f"CREATE POLICY rehearsal_writer ON job_postings TO {writer_role} USING (true) WITH CHECK (true)")
        admin.execute(f"CREATE POLICY rehearsal_reader ON job_postings FOR SELECT TO {reader_role} USING (true)")
        admin.execute(f"GRANT SELECT,INSERT ON job_postings TO {writer_role}")
        admin.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {writer_role}")
        admin.execute(f"GRANT SELECT ON job_postings TO {reader_role}")
        assert not admin.execute(f"SELECT has_table_privilege('{reader_role}','job_postings','INSERT')").fetchone()[0]
    storage = ScanStore(owner)
    storage.migrate()
    storage.close()

    def scoped(role):
        return cluster + ("&" if "?" in cluster else "?") + urlencode({"options": "-c role=" + role}, quote_via=quote)

    original = JobPosting("Original previously applied", employer, "Haifa, Israel",
                          f"https://{host}/jobs/4", description="Original evidence", status="applied")
    old_id = owner.save(original)
    old_row = owner.get_by_id(old_id)
    alert_path = tmp_path / "worker.alerts.sqlite3"
    names = ("Software Engineering Student", "Software Test Student", "Senior Software Engineer",
             "Backend Software Student", "Unverified Student Engineer")
    details = {}
    for n, title in enumerate(names, 1):
        msg = envelope()
        msg["text"] = msg["text"].replace("Student engineer", title).replace("1234567890", str(1234567890+n))
        output = io.StringIO()
        rc = main(["--write", "--store", str(alert_path)], stdin=io.BytesIO(json.dumps(msg).encode()),
                  stdout=output, now=NOW)
        assert rc == 0 and json.loads(output.getvalue())["accepted"] == 1
        requirements = "Currently studying for a B.Sc. in Software Engineering. Available 20 hours per week."
        if n == 2:
            requirements = "Currently enrolled in a Software Engineering degree. Minimum weekly availability is required."
        if n != 5:
            details[f"linkedin:{1234567890+n}"] = VerifiedEmployerPosting(
                employer, "OfficialReq-"+str(n), f"https://{host}/jobs/{n}", title, "Haifa, Israel",
                "Design and test backend applications in Python.", requirements)
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("AJOB_VERIFIED_ALERT_PROMOTION", "1")
    store = ScanStore(PostgresJobRepository(scoped(writer_role)))
    try:
        result = run_verified_alert_worker(alert_path, store, PROFILE, verifier=lambda hint: details.get(hint.requisition),
                                           employer_hosts={employer: frozenset({host})}, now=NOW)
        assert result == {"inserted": 2, "excluded": 1, "duplicate": 1, "unverified": 1}
        replay = run_verified_alert_worker(alert_path, store, PROFILE, verifier=lambda hint: details.get(hint.requisition),
                                           employer_hosts={employer: frozenset({host})}, now=NOW)
        assert replay == {"duplicate": 3, "excluded": 1, "unverified": 1}
        assert owner.get_by_id(old_id) == old_row
        with psycopg.connect(cluster) as admin:
            assert admin.execute("SELECT count(*) FROM notification_outbox").fetchone()[0] == 0
        reader = scoped(reader_role)
        monkeypatch.setattr("src.web.app.create_job_repository", lambda _: PostgresJobRepository(reader))
        desktop = TestClient(create_app(tmp_path / "notused.db", notification_recipient_updater=None),
                             base_url="http://127.0.0.1")
        fixture_file = tmp_path / "mobile-construction.db"
        fixture_file.touch()
        mobile_jobs = MobileJobs(sqlite_path=str(fixture_file))
        mobile_jobs._path, mobile_jobs._dsn = None, reader
        mobile_host, auth = "test.example.ts.net", "owner@example.test"
        mobile = TestClient(create_mobile_app(mobile_jobs, MobileAccess(mobile_host, auth),
                    shared_triage_path=tmp_path / "triage.db"), base_url="https://" + mobile_host,
                    client=("127.0.0.1", 51800), headers={"tailscale-user-login": auth, "x-forwarded-proto": "https"})
        for desktop_path, mobile_path, title in (
            ("relevant", "matches", names[0]), ("possible", "possible", names[1]),
        ):
            for page in (desktop.get("/?relevance=" + desktop_path), mobile.get("/?view=" + mobile_path)):
                assert page.status_code == 200 and title in page.text
                assert names[2] not in page.text and names[4] not in page.text
    finally:
        store.close()
        with psycopg.connect(cluster, autocommit=True) as admin:
            for role in (writer_role, reader_role):
                admin.execute(f"DROP OWNED BY {role}")
                admin.execute(f"DROP ROLE {role}")
