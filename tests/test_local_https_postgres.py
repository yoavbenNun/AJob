"""Real PostgreSQL rehearsal; only the opt-in disposable CI loopback fixture."""
import json
import os
from pathlib import Path
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_local_https_migration_and_rollback_preserve_existing_access():
    dsn = os.getenv("AJOB_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Requires disposable loopback PostgreSQL")
    settings = conninfo_to_dict(dsn)
    if settings.get("host") not in {"localhost", "127.0.0.1", "::1"} or settings.get("hostaddr") not in {None, "127.0.0.1", "::1"} or settings.get("service"):
        pytest.fail("Refusing non-loopback database")
    suffix = uuid.uuid4().hex[:12]
    db = "ajob_local_test_" + suffix
    names = ("ajob_local_api", "ajob_local_executor", "anon", "authenticated", "service_role",
             "authenticator", "supabase_auth_admin", "synthetic_scanner")
    roles = {name: name + "_" + suffix for name in names}
    target = make_conninfo(dsn, dbname=db)
    owner = str(uuid.uuid4())
    foreign = str(uuid.uuid4())
    schema = roles["ajob_local_api"]
    def migration(path):
        import re
        text = (ROOT / path).read_text(encoding="utf-8")
        # Replace complete tokens, including jwt roles, but not comments/partial identifiers.
        return re.sub(r"\b(" + "|".join(sorted(roles, key=len, reverse=True)) + r")\b", lambda m: roles[m.group(0)], text)

    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
    try:
        with psycopg.connect(target, autocommit=True) as c:
            for name in names[2:]:
                c.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(roles[name])))
            c.execute("CREATE SCHEMA auth")
            c.execute("""CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
                SELECT (nullif(current_setting('request.jwt.claims',true),'')::jsonb->>'sub')::uuid $$""")
            c.execute("""CREATE TABLE job_postings(id bigint PRIMARY KEY, title text, company text, location text,
               job_url text, description text, requirements text, source text, discovered_at timestamptz,
               is_relevant boolean, status text, stage_a_classification text, stage_a_reason text)""")
            c.execute("""INSERT INTO job_postings VALUES (1,'Student','Demo','Israel','https://example.test/job',
               'Synthetic','Synthetic','example',now(),true,'new','possible','confirm_study_evidence')""")
            c.execute("ALTER TABLE job_postings ENABLE ROW LEVEL SECURITY")
            c.execute(sql.SQL("CREATE POLICY existing_scanner ON job_postings FOR ALL TO {} USING(true) WITH CHECK(true)").format(sql.Identifier(roles["synthetic_scanner"])))
            c.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE ON job_postings TO {}").format(sql.Identifier(roles["synthetic_scanner"])))
            c.execute("CREATE TABLE synthetic_outbox(private_value text)")
            before = c.execute("SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='job_postings'::regclass").fetchone()
            policy = c.execute("SELECT pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid),polroles FROM pg_policy WHERE polname='existing_scanner'").fetchone()
            c.execute(migration("deployment/local-job-https.sql"))
            c.execute("INSERT INTO ajob_local_private.identity VALUES(true,%s)", (owner,))
            def rpc(role, subject, name, *args, claim_role=None):
                with psycopg.connect(target) as cc:
                    cc.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(roles[role])))
                    cc.execute("SELECT set_config('request.jwt.claims',%s,false)",
                               (json.dumps({"sub": subject, "role": roles[claim_role or role]}),))
                    return cc.execute(sql.SQL("SELECT {}.{}({})").format(sql.Identifier(schema), sql.Identifier(name),
                         sql.SQL(",").join(sql.Placeholder() for _ in args)), args).fetchone()[0]
            assert rpc("ajob_local_api", owner, "ajob_preflight") == {"ready": True, "version": 2}
            assert rpc("ajob_local_api", owner, "ajob_jobs", 0, 200)[0]["stage_a_classification"] == "possible"
            assert rpc("ajob_local_api", owner, "ajob_job", 1)["stage_a_reason"] == "confirm_study_evidence"
            assert rpc("ajob_local_api", owner, "ajob_status", 1, "reviewed", "new")["status"] == "reviewed"
            assert rpc("ajob_local_api", owner, "ajob_status", 1, "applied", "new") is None
            for role, subject, claim_role in (("anon",owner,"ajob_local_api"), ("authenticated",owner,"ajob_local_api"),
                                                ("service_role",owner,"ajob_local_api"), ("ajob_local_api",foreign,"ajob_local_api"),
                                                ("ajob_local_api",owner,"authenticated")):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    rpc(role, subject, "ajob_preflight", claim_role=claim_role)
            for statement in ("SELECT * FROM job_postings", "UPDATE job_postings SET status='new'", "SELECT * FROM synthetic_outbox",
                              "SELECT * FROM ajob_local_private.identity"):
                with psycopg.connect(target) as cc:
                    cc.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(roles["ajob_local_api"])))
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        cc.execute(statement)
            # Executor has no broad writes/other table grants; only status update.
            assert c.execute("SELECT has_column_privilege(%s,'job_postings','status','UPDATE'),has_column_privilege(%s,'job_postings','title','UPDATE'),has_table_privilege(%s,'job_postings','INSERT')",
                             (roles["ajob_local_executor"],)*3).fetchone() == (True,False,False)
            assert c.execute("SELECT rolcanlogin,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=%s",(roles["ajob_local_executor"],)).fetchone() == (False,False,False)
            # Hook only grants immutable binding; unrelated claims unchanged.
            with psycopg.connect(target) as cc:
                cc.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(roles["supabase_auth_admin"])))
                for uid in (owner,foreign):
                    event = {"user_id":uid,"claims":{"sub":uid,"role":roles["authenticated"]}}
                    result = cc.execute("SELECT ajob_local_private.custom_access_token_hook(%s::jsonb)",(json.dumps(event),)).fetchone()[0]
                    assert result["claims"]["role"] == roles["ajob_local_api" if uid == owner else "authenticated"]
            assert c.execute("SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='job_postings'::regclass").fetchone() == before
            assert c.execute("SELECT pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid),polroles FROM pg_policy WHERE polname='existing_scanner'").fetchone() == policy
            assert c.execute("SELECT has_table_privilege(%s,'job_postings','INSERT,SELECT,UPDATE')",(roles["synthetic_scanner"],)).fetchone()[0]
            c.execute(migration("deployment/rollback-local-job-https.sql"))
            assert c.execute("SELECT to_regnamespace(%s)",(schema,)).fetchone()[0] is None
            assert c.execute("SELECT status,stage_a_reason FROM job_postings").fetchone() == ("reviewed","confirm_study_evidence")
            assert c.execute("SELECT pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid),polroles FROM pg_policy WHERE polname='existing_scanner'").fetchone() == policy
    finally:
        with psycopg.connect(dsn,autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(db)))
            for role in roles.values():
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
