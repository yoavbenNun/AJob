"""Real SQL authorization tests; repository's disposable loopback test cluster only."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

import psycopg
from psycopg import errors
import pytest

from test_postgres_scan_integration import cluster, repository
from test_window_recovery import Clock, SETTINGS
from src.storage.postgres_source_coverage import (
    PostgresCoverageReader, publish_scan_coverage, source_id,
)
from src.config_loader import load_companies
from src.models import Company
from src.scrapers.budgeted_scan import DurableSummary
from src.scheduling.window_runner import scheduled_tick


SQL = Path("deployment/manual-source-health-transport.sql")
ROLLBACK = Path("deployment/rollback-source-health-transport.sql")
NAMES = ("Earnix", "Stratasys")
SLOT = "2026-01-01T08:17:00+02:00"
LATER = datetime(2026, 1, 1, 7, 30, tzinfo=timezone.utc)
COUNTS = {"completed": 1, "expected": 2, "deferred": 1}


@pytest.fixture
def scope(cluster):
    with psycopg.connect(cluster, autocommit=True) as connection:
        # API fixture privileges before migration emulate a Supabase project's
        # existing roles/default grants. Data and credentials are synthetic.
        connection.execute("CREATE ROLE anon NOLOGIN")
        connection.execute("CREATE ROLE authenticated NOLOGIN")
        connection.execute("CREATE ROLE service_role NOLOGIN BYPASSRLS")
        connection.execute("CREATE ROLE fixture_scan_login NOLOGIN")
        connection.execute("CREATE ROLE fixture_dash_login NOLOGIN")
        connection.execute("ALTER DEFAULT PRIVILEGES GRANT ALL ON TABLES TO anon, authenticated, service_role")
        connection.execute("CREATE TABLE public.coverage_unrelated_fixture(n integer)")
        connection.execute("REVOKE ALL ON public.coverage_unrelated_fixture FROM PUBLIC")
        connection.execute("GRANT SELECT ON public.coverage_unrelated_fixture TO fixture_dash_login")
        connection.execute(SQL.read_text(encoding="utf-8"), prepare=False)
        connection.execute("GRANT ajob_coverage_reader TO fixture_dash_login")
        connection.execute("GRANT ajob_coverage_writer TO fixture_scan_login")
    try:
        yield cluster
    finally:
        with psycopg.connect(cluster, autocommit=True) as connection:
            connection.execute(ROLLBACK.read_text(encoding="utf-8"), prepare=False)
            assert connection.execute("SELECT to_regnamespace('ajob_scan_coverage')").fetchone() == (None,)
            assert connection.execute("SELECT to_regclass('public.coverage_unrelated_fixture') IS NOT NULL").fetchone() == (True,)
            assert connection.execute(
                "SELECT has_table_privilege('fixture_dash_login', 'public.coverage_unrelated_fixture', 'SELECT')"
            ).fetchone() == (True,)
            connection.execute("DROP TABLE public.coverage_unrelated_fixture")
            connection.execute("ALTER DEFAULT PRIVILEGES REVOKE ALL ON TABLES FROM anon, authenticated, service_role")
            connection.execute("DROP ROLE anon, authenticated, service_role, fixture_scan_login, fixture_dash_login")


def connected(dsn, role):
    # Role identifiers are test constants, not user data. Session authorization,
    # unlike SET ROLE from superuser, tests real restricted SET ROLE capability.
    assert role in {"anon", "authenticated", "service_role", "fixture_scan_login", "fixture_dash_login"}
    connection = psycopg.connect(dsn, autocommit=True)
    connection.execute(f"SET SESSION AUTHORIZATION {role}")
    connection.autocommit = False
    return connection


def test_disposable_coverage_roles_allowlist_retries_and_rollback(scope):
    query = "SELECT * FROM ajob_scan_coverage.scan_window"
    with psycopg.connect(scope) as admin:
        assert admin.execute("""SELECT relrowsecurity, relforcerowsecurity FROM pg_class
            WHERE oid = 'ajob_scan_coverage.scan_window'::regclass""").fetchone() == (True, True)
        assert admin.execute(
            "SELECT has_table_privilege('ajob_coverage_reader', 'public.coverage_unrelated_fixture', 'SELECT'),"
            "has_table_privilege('ajob_coverage_writer', 'public.coverage_unrelated_fixture', 'UPDATE')"
        ).fetchone() == (False, False)

    for role in ("anon", "authenticated", "service_role"):
        with connected(scope, role) as connection:
            with pytest.raises(errors.InsufficientPrivilege):
                with connection.transaction():
                    connection.execute(query)
            with pytest.raises(errors.InsufficientPrivilege):
                with connection.transaction():
                    connection.execute("SET LOCAL ROLE ajob_coverage_reader")

    with connected(scope, "fixture_scan_login") as writer:
        writer.autocommit = True
        publish_scan_coverage(writer, SLOT,
            [{"company": "Earnix", "status": "full", "discovered_unique": 3,
              "filtering": {"detail_passed": 1}, "new_jobs_saved": 0, "ignored_dummy_title": "Must not persist"}],
            ["Stratasys"], COUNTS, NAMES)
        assert writer.execute("SELECT current_user").fetchone() == ("fixture_scan_login",)
        with pytest.raises(errors.InsufficientPrivilege):
            with writer.transaction():
                writer.execute("SET LOCAL ROLE ajob_coverage_writer")
                writer.execute("DELETE FROM ajob_scan_coverage.scan_window")
        with pytest.raises(errors.CheckViolation):
            with writer.transaction():
                writer.execute("SET LOCAL ROLE ajob_coverage_writer")
                writer.execute("UPDATE ajob_scan_coverage.scan_window SET source_ids=ARRAY['private text','private text']")
        publish_scan_coverage(writer, SLOT,
            [{"company": "Stratasys", "status": "full", "discovered_unique": None}],
            [], {"completed": 2, "expected": 2, "deferred": 0}, NAMES)

    reader = PostgresCoverageReader(lambda: connected(scope, "fixture_dash_login"), clock=lambda: LATER)
    snapshot = reader.read(NAMES)
    assert snapshot["coverage"] == {"completed": 2, "expected": 2, "deferred": 0}
    assert snapshot["sources"]["Earnix"]["new"] == 0
    assert snapshot["sources"]["Stratasys"]["raw"] is None
    assert "Must not persist" not in str(snapshot)
    with connected(scope, "fixture_dash_login") as user:
        with pytest.raises(errors.InsufficientPrivilege):
            with user.transaction():
                user.execute("SET LOCAL ROLE ajob_coverage_reader")
                user.execute("UPDATE ajob_scan_coverage.scan_window SET completed=0")
        with pytest.raises(errors.InsufficientPrivilege):
            with user.transaction():
                user.execute("SET LOCAL ROLE ajob_coverage_writer")

    stale_reader = PostgresCoverageReader(lambda: connected(scope, "fixture_dash_login"),
                                          clock=lambda: LATER + timedelta(days=2))
    assert stale_reader.read(NAMES) is None
    with connected(scope, "fixture_scan_login") as writer:
        writer.autocommit = True
        publish_scan_coverage(writer, "2026-01-03T08:17:00+02:00",
                              [{"company": "Earnix", "status": "partial"}], [],
                              {"completed": 0, "expected": 2, "deferred": 0}, NAMES)
    fresh_reader = PostgresCoverageReader(lambda: connected(scope, "fixture_dash_login"),
                                          clock=lambda: LATER + timedelta(days=2))
    historical = fresh_reader.read(NAMES)
    assert historical["coverage"]["completed"] == 0
    assert historical["sources"]["Earnix"]["last_success"] == datetime(2026, 1, 1, 6, 17, tzinfo=timezone.utc).isoformat()



def test_migration_static_catalog_covers_public_configuration():
    data = SQL.read_text(encoding="utf-8")
    names = [company.name for company in load_companies(Path("config/companies.yaml"))]
    identifiers = [source_id(name) for name in names]
    assert len(set(identifiers)) == len(names)
    assert set(re.findall(r"'(source-\d{2})'", data)) == set(identifiers)
    assert source_id("Earnix") == "source-01"
    assert source_id("Stratasys") == "source-02"
    assert source_id("not-in-the-operational-catalog") is None
    assert list(reversed([source_id(name) for name in reversed(names)])) == identifiers
    assert SQL not in list(Path("src/storage/migrations").glob("*.sql"))


def test_scheduled_scanner_publishes_under_opt_in_without_sending_real_mail(scope, repository, monkeypatch):
    monkeypatch.setenv("AJOB_SOURCE_HEALTH_POSTGRES", "1")
    clock = Clock()
    synthetic_mail = []
    def scan(companies, store, run_id, _slot, **_options):
        event = {"company": companies[0].name, "status": "full", "discovered_unique": 1,
                 "filtering": {"detail_passed": 0}, "new_jobs_saved": 0}
        store.record_metrics(run_id, companies[0].name, event)
        return DurableSummary(status="full", metrics=[event])

    assert scheduled_tick([Company("Earnix", "https://example.test/")], repository, SETTINGS,
                          clock=clock, scanner=scan, sender=lambda _settings, msg: synthetic_mail.append(msg)) == 0
    reader = PostgresCoverageReader(lambda: connected(scope, "fixture_dash_login"), clock=clock)
    snapshot = reader.read(["Earnix"])
    assert snapshot["coverage"] == {"completed": 1, "expected": 1, "deferred": 0}
    assert snapshot["sources"]["Earnix"]["passed"] == 0
