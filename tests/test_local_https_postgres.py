"""Real PostgreSQL rehearsal; only the opt-in disposable CI loopback fixture."""
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
import uuid

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest


ROOT = Path(__file__).resolve().parents[1]


def _verify_signed_local_gateway(c, dsn, database, roles, owner, foreign):
    """Real PostgREST; CI uses the already pinned upstream disposable image."""
    from test_data_api_gateway import POSTGREST_IMAGE, _jwt
    from test_data_api_postgres import test_database_uri

    if sys.platform != "linux" or not shutil.which("docker"):
        pytest.fail("Required local job gateway suite needs Linux Docker host networking")
    password = secrets.token_hex(24)
    c.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(roles["authenticator"]), sql.Literal(password)))
    for role in ("anon", "authenticated"):
        c.execute(sql.SQL("GRANT {} TO {} WITH SET TRUE").format(sql.Identifier(roles[role]), sql.Identifier(roles["authenticator"])))
        c.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE").format(sql.Identifier(roles[role]), sql.Identifier(roles["authenticator"])))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    name = "ajob-local-claims-test-" + uuid.uuid4().hex
    key = secrets.token_hex(32)
    schema = roles["ajob_local_api"]
    claims = {"role": schema, "sub": owner, "aud": "authenticated", "exp": int(time.time()) + 600}
    settings = dict(
        PGRST_DB_URI=test_database_uri(dsn, dbname=database, user=roles["authenticator"], password=password),
        PGRST_DB_SCHEMAS=f"public,{schema}", PGRST_DB_ANON_ROLE=roles["anon"],
        PGRST_DB_CONFIG="false", PGRST_DB_POOL="2", PGRST_DB_EXTRA_SEARCH_PATH="public",
        PGRST_SERVER_HOST="127.0.0.1", PGRST_SERVER_PORT=str(port),
        PGRST_JWT_AUD="authenticated", PGRST_JWT_SECRET=key, PGRST_LOG_LEVEL="crit")
    command = ["docker", "run", "--detach", "--pull=never", "--name", name,
               "--network", "host", "--cap-drop=ALL", "--security-opt", "no-new-privileges", "--read-only"]
    for setting in settings:
        command.extend(["--env", setting])
    command.append(POSTGREST_IMAGE)
    try:
        started = subprocess.run(command, env=dict(os.environ, **settings), capture_output=True, timeout=20)
        assert started.returncode == 0, "Disposable local gateway could not start"
        profile = {"Accept-Profile": schema, "Content-Profile": schema}
        headers = {**profile, "Authorization": "Bearer " + _jwt(key, claims)}
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=3, trust_env=False) as client:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    response = client.post("/rpc/ajob_preflight", json={}, headers=headers)
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.2)
            else:
                pytest.fail("Managed local job gateway authenticated readiness failed")
            assert response.json() == {"ready": True, "version": 2}
            result = client.post("/rpc/ajob_jobs", json={"p_limit": 1}, headers=headers)
            assert result.status_code == 200 and result.json()[0]["id"] == 1
            result = client.post("/rpc/ajob_job", json={"p_job_id": 1}, headers=headers)
            assert result.status_code == 200 and result.json()["status"] == "reviewed"
            result = client.post("/rpc/ajob_status", json={"p_job_id": 1, "p_status": "applied", "p_expected_status": "new"}, headers=headers)
            assert result.status_code == 200 and result.json() is None
            invalid = [
                profile,
                {**profile, "Authorization": "Bearer " + _jwt(key, {**claims, "sub": foreign})},
                {**profile, "Authorization": "Bearer " + _jwt(key, {**claims, "role": roles["authenticated"]})},
                {**profile, "Authorization": "Bearer " + _jwt(key, {name: value for name, value in claims.items() if name != "sub"})},
                {**profile, "Authorization": "Bearer " + _jwt(key, {**claims, "sub": [owner]})},
                {**profile, "Authorization": "Bearer " + _jwt(secrets.token_hex(32), claims)},
                {**profile, "Authorization": "Bearer " + _jwt(key, {**claims, "exp": int(time.time()) - 120})},
            ]
            for denied in invalid:
                for path, params in [("/rpc/ajob_preflight", {}), ("/rpc/ajob_jobs", {}),
                                     ("/rpc/ajob_status", {"p_job_id": 1, "p_status": "applied"})]:
                    assert client.post(path, json=params, headers=denied).status_code in {401, 403}
            assert client.get("/job_postings?select=id", headers={**headers, "Accept-Profile": "public"}).status_code in {401, 403}
            assert client.get("/identity?select=singleton", headers={**headers, "Accept-Profile": "ajob_local_private"}).status_code == 406
            assert client.post("/rpc/exec_sql", json={}, headers=headers).status_code == 404
            assert client.post("/rpc/custom_access_token_hook", json={}, headers=headers).status_code == 404
            assert c.execute("SELECT status FROM job_postings WHERE id=1").fetchone() == ("reviewed",)
    finally:
        removed = subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=15)
        assert removed.returncode == 0 or b"No such container" in removed.stderr


@pytest.mark.parametrize("managed_upgrade", [False, True], ids=["clean-install", "existing-managed-upgrade"])
def test_local_https_migration_and_rollback_preserve_existing_access(managed_upgrade):
    dsn = os.getenv("AJOB_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Requires disposable loopback PostgreSQL")
    settings = conninfo_to_dict(dsn)
    if settings.get("host") not in {"localhost", "127.0.0.1", "::1"} or settings.get("hostaddr") not in {None, "127.0.0.1", "::1"} or settings.get("service"):
        pytest.fail("Refusing non-loopback database")
    suffix = uuid.uuid4().hex[:12]
    db = "ajob_local_test_" + suffix
    names = ("ajob_local_api", "ajob_local_executor", "anon", "authenticated", "service_role",
             "authenticator", "supabase_auth_admin", "synthetic_scanner",
             "synthetic_migration_admin", "synthetic_auth_owner")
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
            c.execute(sql.SQL("ALTER ROLE {} CREATEROLE").format(sql.Identifier(roles["synthetic_migration_admin"])))
            c.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(sql.Identifier(db), sql.Identifier(roles["synthetic_migration_admin"])))
            c.execute(sql.SQL("GRANT USAGE,CREATE ON SCHEMA public TO {} WITH GRANT OPTION").format(sql.Identifier(roles["synthetic_migration_admin"])))
            c.execute(sql.SQL("CREATE SCHEMA auth AUTHORIZATION {}").format(sql.Identifier(roles["synthetic_auth_owner"])))
            c.execute(sql.SQL("GRANT USAGE ON SCHEMA auth TO {}").format(sql.Identifier(roles["synthetic_migration_admin"])))
            c.execute("""CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
                SELECT (nullif(current_setting('request.jwt.claims',true),'')::jsonb->>'sub')::uuid $$""")
            c.execute(sql.SQL("ALTER FUNCTION auth.uid() OWNER TO {}").format(sql.Identifier(roles["synthetic_auth_owner"])))
            c.execute("""CREATE TABLE job_postings(id bigint PRIMARY KEY, title text, company text, location text,
               job_url text, description text, requirements text, source text, discovered_at timestamptz,
               is_relevant boolean, status text, stage_a_classification text, stage_a_reason text)""")
            c.execute("""INSERT INTO job_postings VALUES (1,'Student','Demo','Israel','https://example.test/job',
               'Synthetic','Synthetic','example',now(),true,'new','possible','confirm_study_evidence')""")
            c.execute("ALTER TABLE job_postings ENABLE ROW LEVEL SECURITY")
            c.execute(sql.SQL("CREATE POLICY existing_scanner ON job_postings FOR ALL TO {} USING(true) WITH CHECK(true)").format(sql.Identifier(roles["synthetic_scanner"])))
            c.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE ON job_postings TO {}").format(sql.Identifier(roles["synthetic_scanner"])))
            c.execute("CREATE TABLE synthetic_outbox(private_value text)")
            c.execute(sql.SQL("ALTER TABLE job_postings OWNER TO {}").format(sql.Identifier(roles["synthetic_migration_admin"])))
            before = c.execute("SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='job_postings'::regclass").fetchone()
            policy = c.execute("SELECT pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid),polroles FROM pg_policy WHERE polname='existing_scanner'").fetchone()
            def run_migration(path):
                # Model the managed DB: migration admin owns job table and new
                # schemas; only managed auth owner can grant auth usage.
                c.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(roles["synthetic_migration_admin"])))
                try:
                    c.execute(migration(path))
                except psycopg.Error:
                    c.execute("ROLLBACK")
                    raise
                finally:
                    c.execute("RESET ROLE")
            assert c.execute("SELECT has_schema_privilege(%s,'auth','USAGE'),has_schema_privilege(%s,'auth','USAGE WITH GRANT OPTION')",
                             (roles["synthetic_migration_admin"],)*2).fetchone() == (True, False)
            run_migration("deployment/local-job-https.sql")
            assert c.execute("SELECT has_schema_privilege(%s,'auth','USAGE'),has_schema_privilege(%s,'auth','USAGE')",
                             (roles["ajob_local_executor"], roles["ajob_local_api"])).fetchone() == (False, False)
            c.execute("INSERT INTO ajob_local_private.identity VALUES(true,%s)", (owner,))
            def rpc(role, subject, name, *args, claim_role=None, raw_claims=None):
                with psycopg.connect(target) as cc:
                    cc.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(roles[role])))
                    cc.execute("SELECT set_config('request.jwt.claims',%s,false)",
                               (raw_claims if raw_claims is not None else json.dumps({"sub": subject, "role": roles[claim_role or role]}),))
                    return cc.execute(sql.SQL("SELECT {}.{}({})").format(sql.Identifier(schema), sql.Identifier(name),
                         sql.SQL(",").join(sql.Placeholder() for _ in args)), args).fetchone()[0]
            def access_snapshot():
                return (
                    c.execute("SELECT p.proowner,p.proacl::text,p.proconfig,p.prosecdef FROM pg_proc p WHERE p.oid='ajob_local_private.allowed()'::regprocedure").fetchone(),
                    c.execute("SELECT roleid,member,grantor,admin_option,inherit_option,set_option FROM pg_auth_members WHERE roleid=%s::regrole ORDER BY member,grantor",(roles["ajob_local_executor"],)).fetchall(),
                    c.execute("SELECT nspname,nspacl::text FROM pg_namespace WHERE nspname IN ('auth','public','ajob_local_private',%s) ORDER BY nspname",(schema,)).fetchall(),
                    c.execute("SELECT relacl::text,relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='job_postings'::regclass").fetchone(),
                    c.execute("SELECT polname,polroles,pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid) FROM pg_policy WHERE polrelid='job_postings'::regclass ORDER BY polname").fetchall(),
                    c.execute("SELECT auth_user_id::text FROM ajob_local_private.identity").fetchall(),
                )
            if managed_upgrade:
                # Rollback installs byte-equivalent old SQL owner guard and must
                # recreate the managed 42501 failure. Reapply just the patch.
                before_upgrade = access_snapshot()
                run_migration("deployment/rollback-local-job-https-managed-claims.sql")
                assert access_snapshot() == before_upgrade
                with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied for schema auth"):
                    rpc("ajob_local_api", owner, "ajob_preflight")
                run_migration("deployment/local-job-https-managed-claims.sql")
                assert access_snapshot() == before_upgrade
                with pytest.raises(psycopg.errors.RaiseException, match="Unexpected local HTTPS owner guard"):
                    run_migration("deployment/local-job-https-managed-claims.sql")
                assert access_snapshot() == before_upgrade
                assert c.execute("SELECT has_schema_privilege(%s,'auth','USAGE')",(roles["ajob_local_executor"],)).fetchone() == (False,)
            with psycopg.connect(target) as cc:
                cc.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(roles["ajob_local_api"])))
                with pytest.raises(psycopg.errors.InsufficientPrivilege, match="Job API access denied"):
                    cc.execute(sql.SQL("SELECT {}.ajob_preflight()").format(sql.Identifier(schema)))
            for malformed in ("", "not-json", "null", "[]", "{}", json.dumps({"role": roles["ajob_local_api"]}),
                              json.dumps({"role": roles["ajob_local_api"], "sub": "invalid-uuid"}),
                              json.dumps({"role": roles["ajob_local_api"], "sub": [owner]}),
                              json.dumps({"role": [roles["ajob_local_api"]], "sub": owner}),
                              json.dumps({"role": roles["anon"], "user_metadata": {"role": roles["ajob_local_api"], "sub": owner}})):
                with pytest.raises(psycopg.errors.InsufficientPrivilege, match="Job API access denied"):
                    rpc("ajob_local_api", owner, "ajob_preflight", raw_claims=malformed)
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
            if managed_upgrade and os.environ.get("AJOB_TEST_DATA_API_GATEWAY") == "1":
                _verify_signed_local_gateway(c, dsn, db, roles, owner, foreign)
            run_migration("deployment/rollback-local-job-https.sql")
            assert c.execute("SELECT to_regnamespace(%s)",(schema,)).fetchone()[0] is None
            assert c.execute("SELECT status,stage_a_reason FROM job_postings").fetchone() == ("reviewed","confirm_study_evidence")
            assert c.execute("SELECT pg_get_expr(polqual,polrelid),pg_get_expr(polwithcheck,polrelid),polroles FROM pg_policy WHERE polname='existing_scanner'").fetchone() == policy
    finally:
        with psycopg.connect(dsn,autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(db)))
            for role in roles.values():
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
