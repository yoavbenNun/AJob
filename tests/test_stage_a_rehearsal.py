"""Issue #95: throwaway PG, synthetic roles/profile and loopback mail only."""
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
from threading import Barrier, Thread
from urllib.parse import quote, urlencode
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
import pytest
from starlette.testclient import TestClient

from test_postgres_scan_integration import cluster
from src.main import _cloud_recommendations
from src.matching.stage_a_decisions import enabled
from src.models import JobPosting
from src.notifications.durable_scan import deliver_batch
from src.notifications.email_notifier import SmtpSettings
from src.scrapers.budgeted_scan import DurableSummary
from src.storage.postgres_job_repository import PostgresJobRepository
from src.storage.scan_store import ScanStore
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.mobile_repository import MobileJobs


@pytest.mark.parametrize("setting,wanted", [(None, False), ("0", False), ("1", True), ("yes", False)])
def test_scheduled_flag_boundaries(monkeypatch, setting, wanted):
    env = "AJOB_STAGE_A_DECISIONS"
    monkeypatch.delenv(env, raising=False)
    if setting is not None:
        monkeypatch.setenv(env, setting)
    workflow = Path(".github/workflows/scheduled-scan.yml").read_text(encoding="utf8")
    assert "vars.AJOB_STAGE_A_DECISIONS == '1' && '1' || '0'" in workflow
    for mode in ("scheduled-tick", "scan-report"):
        block = workflow.split(f"python -m src.main {mode}", 1)[0].rsplit("docker run", 1)[1]
        assert "-e AJOB_STAGE_A_DECISIONS" in block
    assert enabled() is wanted


class Sink(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        self.wfile.write(b"220 loopback test SMTP\r\n")
        while line := self.rfile.readline():
            verb = line.split()[0].upper()
            if verb == b"QUIT":
                self.wfile.write(b"221 done\r\n")
                break
            if verb == b"DATA":
                self.wfile.write(b"354 end with a dot\r\n")
                chunks = []
                while (item := self.rfile.readline()) not in (b".\r\n", b""):
                    chunks.append(item[1:] if item.startswith(b"..") else item)
                self.server.messages.append(BytesParser(policy=policy.default).parsebytes(b"".join(chunks)))
            self.wfile.write(b"250 ok\r\n")


def test_disposable_stage_a_rehearsal(cluster, tmp_path, monkeypatch):
    assert conninfo_to_dict(cluster)["dbname"].startswith("ajob_test_")
    assert conninfo_to_dict(cluster)["host"] in {"127.0.0.1", "localhost", "::1"}
    container = os.getenv("AJOB_TEST_REHEARSAL_PG", "")
    if not re.fullmatch(r"[a-f0-9]{12,64}", container):
        pytest.skip("Requires the explicitly selected disposable CI PostgreSQL service")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AJOB_SOURCE_HEALTH_PATH", raising=False)
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    profile_marker = "fixture-never-persist"
    monkeypatch.setenv("CANDIDATE_PROFILE_JSON", json.dumps(dict(
        location="Israel", skills=[], experience_skills=[], project_skills=[],
        education_level=f"B.Sc. in Software Engineering (in progress) {profile_marker}",
    )))
    dsn = cluster
    base = PostgresJobRepository(dsn)
    base.initialize()
    with psycopg.connect(dsn, autocommit=True) as admin:
        # The test changes roles only in the disposable cluster selected above.
        admin.execute((Path(__file__).resolve().parents[1] /
                       "deployment/manual-stage-a-decisions.sql").read_text(encoding="utf8"))
        for name in ("scanner", "desktop", "mobile", "anon"):
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier("a95_" + name)))
        admin.execute("ALTER TABLE public.job_postings ENABLE ROW LEVEL SECURITY")
        admin.execute("CREATE POLICY a95_scan ON job_postings TO a95_scanner USING (true) WITH CHECK (true)")
        admin.execute("CREATE POLICY a95_dashboard ON job_postings TO a95_desktop,a95_mobile USING (true) WITH CHECK (true)")
        admin.execute("REVOKE ALL ON public.job_postings FROM PUBLIC, a95_anon")
        admin.execute("GRANT SELECT,INSERT,UPDATE ON public.job_postings TO a95_scanner")
        admin.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO a95_scanner")
        admin.execute("GRANT SELECT,UPDATE(status) ON public.job_postings TO a95_desktop,a95_mobile")
    init = ScanStore(base)
    init.migrate()
    init.close()
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute("GRANT SELECT,INSERT,UPDATE ON notification_outbox,notification_batches TO a95_scanner")
        for table in ("job_postings", "notification_outbox", "notification_batches"):
            admin.execute(sql.SQL("REVOKE ALL ON {} FROM PUBLIC,a95_anon").format(sql.Identifier(table)))
        for table in ("notification_outbox", "notification_batches"):
            admin.execute(sql.SQL("CREATE POLICY a95_scan ON {} TO a95_scanner USING (true) WITH CHECK (true)").format(sql.Identifier(table)))
        assert not admin.execute(
            "SELECT has_column_privilege('a95_anon','job_postings','stage_a_reason','SELECT')"
        ).fetchone()[0]

    def scoped(role, uri=dsn):
        return uri + ("&" if "?" in uri else "?") + urlencode({"options": "-c role=a95_" + role}, quote_via=quote)

    slot = "2026-12-18T11:17:00+02:00"
    title = "Software Engineering Student"
    def posting():
        return JobPosting(title, "Synthetic", "Haifa, Israel", "https://example.test/role",
                          "Develop and test software applications.",
                          "Currently enrolled in a Software Engineering degree.\n"
                          "Minimum weekly availability is required.", is_relevant=True)

    ready = Barrier(2, timeout=10)
    def discover():
        store = ScanStore(PostgresJobRepository(scoped("scanner")))
        try:
            job = posting()
            ready.wait()
            return store.save_discovery(job, slot), job.id
        finally:
            store.close()

    with ThreadPoolExecutor(2) as pool:
        res = list(pool.map(lambda _: discover(), range(2)))
    assert sorted(x[0] for x in res) == [False, True]
    assert len({x[1] for x in res}) == 1
    job_id = res[0][1]

    scanner = ScanStore(PostgresJobRepository(scoped("scanner")))
    try:
        with socketserver.TCPServer(("127.0.0.1", 0), Sink) as server:
            server.messages = []
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                settings = SmtpSettings("127.0.0.1", server.server_address[1], "", "",
                                        "sender@example.test", "owner@example.test", False)
                for _ in range(2):
                    assert deliver_batch(scanner, slot, DurableSummary(), settings,
                                         recommendations=_cloud_recommendations) == "sent"
                assert len(server.messages) == 1
                body = server.messages[0].get_body().get_content()
                assert title in body and "Confirm part-time hours" in body and profile_marker not in body
            finally:
                server.shutdown()
                thread.join(timeout=5)
        assert scanner.execute("SELECT count(*) AS n FROM notification_outbox").fetchone()["n"] == 1
        snapshot = scanner.execute("SELECT snapshot FROM notification_outbox").fetchone()["snapshot"]
        assert profile_marker not in str(snapshot)
        assert profile_marker not in str(scanner.execute("SELECT to_jsonb(j) AS row FROM job_postings j").fetchone()["row"])
    finally:
        scanner.close()

    desktop_repo = PostgresJobRepository(scoped("desktop"))
    monkeypatch.setattr("src.web.app.create_job_repository", lambda _: desktop_repo)
    notes = tmp_path / "notes.db"
    from src.storage.personal_notes_repository import PersonalNotesRepository
    def desktop():
        return TestClient(create_app(tmp_path / "unused.db", resume_directory=tmp_path / "empty",
                                     notification_recipient_updater=None, personal_notes_database_path=notes),
                          base_url="http://127.0.0.1")
    assert "Confirm part-time hours" in desktop().get("/?relevance=possible").text
    nr = PersonalNotesRepository(notes)
    nr.initialize()
    nr.save(job_id, "synthetic persistent note")

    # Test adapter uses a trusted loopback PG service without production TLS;
    # the normal mobile SQL, authorization middleware and HTTP paths still run.
    tmp_sqlite = tmp_path / "construction-only.db"
    tmp_sqlite.touch()
    def mobile():
        jobs = MobileJobs(sqlite_path=str(tmp_sqlite))
        jobs._path, jobs._dsn = None, scoped("mobile")
        host, owner = "rehearsal.example.ts.net", "owner@example.test"
        app = create_mobile_app(jobs, MobileAccess(host, owner), status_writer=jobs.postgres_status_writer(),
                                shared_triage_path=tmp_path / "triage.db")
        return jobs, TestClient(app, base_url="https://" + host, client=("127.0.0.1", 51800),
                                headers={"tailscale-user-login": owner, "x-forwarded-proto": "https"})
    jobs, client = mobile()
    with client:
        result = client.get("/?view=possible")
        assert result.status_code == 200 and title in result.text and "Confirm part-time hours" in result.text
        detail = client.get(f"/jobs/{job_id}")
        assert detail.status_code == 200
        token = re.search(r'name="csrf_token" value="([0-9a-f]{64})"', detail.text)
        assert token
        response = client.post(f"/jobs/{job_id}/status",
                               data={"csrf_token": token[1], "status": "applied", "expected": "new"},
                               headers={"origin": "https://rehearsal.example.ts.net"}, follow_redirects=False)
        assert response.status_code == 303
    assert desktop_repo.get_by_id(job_id).status == "applied"
    assert mobile()[0].get_current(job_id).status == "applied"
    assert PersonalNotesRepository(notes).for_jobs([job_id]) == {job_id: "synthetic persistent note"}
    assert desktop().get(f"/jobs/{job_id}").status_code == 200

    # Verify table/column ACLs as dashboard and anonymous roles, not as owner.
    for role in ("desktop", "mobile", "anon"):
        with psycopg.connect(scoped(role)) as conn:
            update = conn.execute("SELECT has_column_privilege(current_user,'job_postings','stage_a_reason','UPDATE')").fetchone()[0]
            assert update is False
            assert conn.execute("SELECT has_table_privilege(current_user,'notification_outbox','SELECT')").fetchone() == (False,)

    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "0")
    legacy = ScanStore(PostgresJobRepository(scoped("scanner")))
    try:
        fresh = posting()
        fresh.job_url += "/legacy"
        assert legacy.save_discovery(fresh, "legacy")
        assert legacy.execute("SELECT stage_a_reason FROM job_postings WHERE id=?", (fresh.id,)).fetchone()["stage_a_reason"] is None
    finally:
        legacy.close()

    database = conninfo_to_dict(dsn)["dbname"]
    restored = "ajob_restore_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(restored)))
        try:
            archive = subprocess.run(["docker", "exec", container, "pg_dump", "-U", "postgres", "-Fc",
                                      "-d", database], capture_output=True, check=True, timeout=45).stdout
            assert archive.startswith(b"PGDMP")
            subprocess.run(["docker", "exec", "-i", container, "pg_restore", "-U", "postgres",
                            "--exit-on-error", "-d", restored], input=archive, capture_output=True,
                           check=True, timeout=45)
            from psycopg.conninfo import make_conninfo
            restored_dsn = make_conninfo(dsn, dbname=restored)
            with psycopg.connect(restored_dsn) as copy:
                assert copy.execute("SELECT status,stage_a_reason FROM job_postings WHERE id=%s",
                                    (job_id,)).fetchone() == ("applied", "confirm_hours")
                assert copy.execute("SELECT state FROM notification_batches WHERE slot_key=%s",
                                    (slot,)).fetchone() == ("sent",)
                assert copy.execute("SELECT has_column_privilege('a95_mobile','job_postings','status','UPDATE'), "
                                    "has_table_privilege('a95_anon','job_postings','SELECT')").fetchone() == (True, False)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(restored)))
