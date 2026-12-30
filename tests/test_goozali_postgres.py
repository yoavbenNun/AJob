"""Goozali proof against the existing CI disposable loopback PostgreSQL fixture."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
import pytest

from src.models import JobPosting
from src.matching.stage_a_decisions import MISSING_DETAIL, PROVIDER_ONLY_SOURCE
from src.storage.provider_quota import ProviderLedger, provider_report_for_slot
from src.storage.window_store import WindowStore, LeaseLost
from test_postgres_scan_integration import cluster, repository, ScopedRepository
from test_goozali_scheduled import Clock, HINT, DIRECT_URL, claim, finish, ingest, run, packet, fetch_row, detail_packet


@pytest.fixture
def restricted_provider(repository, monkeypatch):
    monkeypatch.setenv("AJOB_GOOZALI_INGESTION", "1")
    monkeypatch.setenv("AJOB_STAGE_A_DECISIONS", "1")
    monkeypatch.setenv("GOOZALI_API_KEY", "gzj_synthetic_fixture")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CANDIDATE_PROFILE_JSON", raising=False)
    role = 'provider_scan_' + uuid.uuid4().hex
    with psycopg.connect(repository.database_url, autocommit=True) as admin:
        schema = sql.Identifier(repository.schema)
        user = sql.Identifier(role)
        # Runtime scanner currently uses an owner/BYPASSRLS role. The synthetic
        # role retains this RLS behavior, with explicit restricted table grants.
        admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN BYPASSRLS").format(user))
        # Apply the exact established Stage A columns/constraint only to this
        # random test schema, never a real public database.
        stage_a = Path("deployment/manual-stage-a-decisions.sql").read_text()
        stage_a = "\n".join(line for line in stage_a.splitlines() if not line.startswith("--"))
        alter = next(part.strip() for part in stage_a.split(";") if part.strip().startswith("ALTER TABLE"))
        admin.execute(alter.replace("public.job_postings", repository.schema + ".job_postings"))
        admin.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, user))
        # Existing scanner runtime tables only, no DDL, grant option or DELETE.
        for table in ("job_postings", "scan_windows", "scan_runs", "scan_source_metrics",
                      "notification_batches", "notification_outbox", "delivery_leases"):
            admin.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE ON {}.{} TO {}").format(
                schema, sql.Identifier(table), user))
        admin.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(schema, user))
    limited = ScopedRepository(repository.database_url, repository.schema, role=role)
    try:
        yield limited
    finally:
        with psycopg.connect(repository.database_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_postgres_restricted_provider_window_and_idempotent_outbox(restricted_provider, monkeypatch):
    monkeypatch.setattr("src.scheduling.goozali_window.PROVIDER_SCOPE", {"Marvell": "Marvell"})
    clock = Clock()
    store = WindowStore(restricted_provider, clock)
    try:
        store.seed_windows()
        slot, run_id = claim(store)
        data = run(store, run_id, slot, clock, lambda url, *_: detail_packet()
                   if url.endswith(HINT.provider_id) else packet([fetch_row(HINT)]))
        assert data["state"] == "complete" and data["counts"]["inserted"] == 1 and data["counts"]["detail_complete"] == 1
        assert data["pass_calls"] == 2
        assert ingest(store, slot) == {"duplicate": 1}
        saved, = restricted_provider.list_all()
        assert (saved.stage_a_classification, saved.stage_a_reason) == MISSING_DETAIL
        assert saved.source == PROVIDER_ONLY_SOURCE and not saved.is_relevant
        assert store.execute("SELECT count(*) AS n FROM notification_outbox").fetchone()["n"] == 1
        finish(store, run_id)
        assert len(store.prepare_batch(slot)) == 1
        assert len(store.prepare_batch(slot)) == 1
        assert provider_report_for_slot(store, slot)["completed"] == 1
        assert not store.execute("SELECT has_schema_privilege(current_user,current_schema(),'CREATE') AS ok").fetchone()["ok"]
        assert not store.execute("SELECT has_table_privilege(current_user,'job_postings','DELETE') AS ok").fetchone()["ok"]
    finally:
        store.close()


def test_postgres_direct_provider_alias_race_and_lease_fencing(restricted_provider):
    clock = Clock()
    store = WindowStore(restricted_provider, clock)
    try:
        store.seed_windows()
        slot, run_id = claim(store)
        barrier = Barrier(2)
        def insert(provider):
            other = WindowStore(restricted_provider, clock)
            try:
                # Same token is deliberately shared in this synthetic race.
                # Real duplicate claimants are rejected separately below.
                other.scan_owner = (slot, run_id)
                barrier.wait(timeout=5)
                if provider:
                    return ingest(other, slot).get("inserted", 0)
                job = JobPosting("Software Engineer Intern", "Marvell", HINT.city, DIRECT_URL,
                                 HINT.about_role, HINT.requirements, source="direct")
                return int(other.save_discovery(job, slot))
            finally:
                other.close()
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(insert, (True, False))) == [0, 1]
        assert len(restricted_provider.list_all()) == 1
        assert store.execute("SELECT count(*) AS n FROM notification_outbox").fetchone()["n"] == 1
        competing = WindowStore(restricted_provider, clock)
        try:
            assert competing.claim_window() is None
        finally:
            competing.close()
        ledger = ProviderLedger.claim(store, run_id, slot, 52)
        ledger.reserve()
        clock.sleep(180)
        with pytest.raises(LeaseLost):
            ledger.reserve()
        assert provider_report_for_slot(store, slot)["pass_calls"] == 1
        # A later legal slot can claim after recovery; old owner cannot write.
        clock.value = datetime(2026, 12, 30, 9, 17, tzinfo=timezone.utc)
        newer = WindowStore(restricted_provider, clock)
        try:
            newer.recover()
            next_slot, next_run = claim(newer)
            assert next_slot != slot
            new_ledger = ProviderLedger.claim(newer, next_run, next_slot, 52)
            assert new_ledger.state["day_reserved"] == 1
            with pytest.raises(LeaseLost):
                ledger.reserve()
        finally:
            newer.close()
    finally:
        store.close()
