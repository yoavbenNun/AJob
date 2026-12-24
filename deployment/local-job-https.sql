-- MANUAL ONLY. New job-only HTTPS surface; no existing role or policy changed.
-- Run after off-repo backup and review; do not apply to live automatically.
-- Does not configure the Auth hook, expose schemas, or seed an identity.
BEGIN;
DO $$ BEGIN
  IF current_setting('server_version_num')::int < 160000 THEN
    RAISE EXCEPTION 'PostgreSQL 16+ required for reviewed membership options';
  END IF;
  IF NOT EXISTS(SELECT FROM pg_class WHERE oid='public.job_postings'::regclass AND relrowsecurity) THEN
    RAISE EXCEPTION 'Existing jobs RLS required';
  END IF;
  IF EXISTS(SELECT FROM pg_roles WHERE rolname IN ('ajob_local_api','ajob_local_executor'))
    OR EXISTS(SELECT FROM pg_namespace WHERE nspname IN ('ajob_local_api','ajob_local_private'))
    OR EXISTS(SELECT FROM pg_policy WHERE polrelid='public.job_postings'::regclass
      AND polname IN ('local_job_https_read','local_job_https_status')) THEN
    RAISE EXCEPTION 'Existing local HTTPS objects require manual review';
  END IF;
END $$;
CREATE ROLE ajob_local_api NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
CREATE ROLE ajob_local_executor NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
COMMENT ON ROLE ajob_local_api IS 'AJob local HTTPS v2';
COMMENT ON ROLE ajob_local_executor IS 'AJob local HTTPS v2';
-- Role creator has ADMIN but not necessarily SET/INHERIT on PG16+. Only for
-- this transaction transfer ownership; restore creator grant options.
DO $$ DECLARE creator text:=current_user; previous_set boolean; previous_inherit boolean; BEGIN
  SELECT set_option,inherit_option INTO previous_set,previous_inherit
  FROM pg_auth_members WHERE roleid='ajob_local_executor'::regrole
  AND member=creator::regrole AND grantor=creator::regrole;
  PERFORM set_config('ajob.local_previous_set',coalesce(previous_set::text,''),true);
  PERFORM set_config('ajob.local_previous_inherit',coalesce(previous_inherit::text,''),true);
  EXECUTE format('GRANT ajob_local_executor TO %I WITH SET TRUE GRANTED BY %I',creator,creator);
  EXECUTE format('GRANT ajob_local_executor TO %I WITH INHERIT TRUE GRANTED BY %I',creator,creator);
END $$;
CREATE SCHEMA ajob_local_api;
CREATE SCHEMA ajob_local_private;
COMMENT ON SCHEMA ajob_local_api IS 'AJob local HTTPS v2';
COMMENT ON SCHEMA ajob_local_private IS 'AJob local HTTPS v2';
REVOKE ALL ON SCHEMA ajob_local_api,ajob_local_private FROM PUBLIC,anon,authenticated,service_role;
GRANT USAGE ON SCHEMA ajob_local_api TO ajob_local_api;
GRANT USAGE,CREATE ON SCHEMA ajob_local_api,ajob_local_private TO ajob_local_executor;
GRANT USAGE ON SCHEMA public TO ajob_local_executor;
-- No auth-schema grant: managed Supabase postgres cannot grant that usage.
GRANT ajob_local_api TO authenticator WITH SET TRUE;
GRANT ajob_local_api TO authenticator WITH INHERIT FALSE;
DO $$ BEGIN
  IF has_any_column_privilege('ajob_local_api','public.job_postings','SELECT,INSERT,UPDATE,REFERENCES')
    OR has_table_privilege('ajob_local_api','public.job_postings','DELETE,TRUNCATE,TRIGGER') THEN
    RAISE EXCEPTION 'Existing grants expose direct job table access to new caller';
  END IF;
END $$;

CREATE TABLE ajob_local_private.identity(singleton boolean PRIMARY KEY CHECK(singleton), auth_user_id uuid NOT NULL UNIQUE);
REVOKE ALL ON TABLE ajob_local_private.identity FROM PUBLIC,anon,authenticated,service_role,ajob_local_api;
ALTER TABLE ajob_local_private.identity ENABLE ROW LEVEL SECURITY;
ALTER TABLE ajob_local_private.identity FORCE ROW LEVEL SECURITY;
CREATE POLICY local_https_identity_read ON ajob_local_private.identity FOR SELECT TO ajob_local_executor USING(true);
GRANT SELECT ON ajob_local_private.identity TO ajob_local_executor;
CREATE FUNCTION ajob_local_private.allowed() RETURNS boolean
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE claims jsonb; BEGIN
  -- PostgREST sets this transaction-local context only after verifying the JWT.
  -- Use the signed top-level claims, never user metadata or raw headers. The
  -- dedicated caller is NOLOGIN and has no generic SQL/claim-setting RPC.
  BEGIN
    claims:=nullif(current_setting('request.jwt.claims',true),'')::jsonb;
  EXCEPTION WHEN invalid_text_representation THEN RETURN false;
  END;
  IF jsonb_typeof(claims) IS DISTINCT FROM 'object'
    OR jsonb_typeof(claims->'role') IS DISTINCT FROM 'string'
    OR jsonb_typeof(claims->'sub') IS DISTINCT FROM 'string'
    OR claims->>'role' IS DISTINCT FROM 'ajob_local_api' THEN RETURN false;
  END IF;
  RETURN EXISTS(SELECT FROM ajob_local_private.identity
    WHERE singleton AND auth_user_id::text=claims->>'sub');
END
$$;
CREATE FUNCTION ajob_local_private.require_owner() RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$ BEGIN
  IF NOT ajob_local_private.allowed() THEN RAISE EXCEPTION 'Job API access denied' USING ERRCODE='42501'; END IF;
END $$;
ALTER FUNCTION ajob_local_private.allowed() OWNER TO ajob_local_executor;
ALTER FUNCTION ajob_local_private.require_owner() OWNER TO ajob_local_executor;
REVOKE ALL ON FUNCTION ajob_local_private.allowed(),ajob_local_private.require_owner() FROM PUBLIC,anon,authenticated,service_role,ajob_local_api;

-- New policies only for the new non-owner executor. Existing RLS settings,
-- policies and ACLs on all existing roles are unchanged.
CREATE POLICY local_job_https_read ON public.job_postings FOR SELECT TO ajob_local_executor
  USING (ajob_local_private.allowed());
CREATE POLICY local_job_https_status ON public.job_postings FOR UPDATE TO ajob_local_executor
  USING (ajob_local_private.allowed()) WITH CHECK (ajob_local_private.allowed());
GRANT SELECT(id,title,company,location,job_url,description,requirements,source,discovered_at,is_relevant,status,stage_a_classification,stage_a_reason),
  UPDATE(status) ON public.job_postings TO ajob_local_executor;

-- Hook only prepares a separate immutable owner binding. Do not install it
-- over another hook; integrate in a separate review if one already exists.
CREATE FUNCTION ajob_local_private.custom_access_token_hook(event jsonb) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog SET statement_timeout='10s' SET lock_timeout='3s'
AS $$ DECLARE claims jsonb:=event->'claims'; BEGIN
  IF jsonb_typeof(claims) IS DISTINCT FROM 'object' THEN RAISE EXCEPTION 'Missing token claims' USING ERRCODE='22023'; END IF;
  IF EXISTS(SELECT FROM ajob_local_private.identity WHERE singleton AND auth_user_id=(event->>'user_id')::uuid
      AND auth_user_id=(claims->>'sub')::uuid) THEN
    claims:=jsonb_set(claims,'{role}',to_jsonb('ajob_local_api'::text));
  END IF;
  RETURN jsonb_set(event,'{claims}',claims);
END $$;
ALTER FUNCTION ajob_local_private.custom_access_token_hook(jsonb) OWNER TO ajob_local_executor;
REVOKE ALL ON FUNCTION ajob_local_private.custom_access_token_hook(jsonb) FROM PUBLIC,anon,authenticated,service_role,ajob_local_api;
GRANT USAGE ON SCHEMA ajob_local_private TO supabase_auth_admin;
GRANT EXECUTE ON FUNCTION ajob_local_private.custom_access_token_hook(jsonb) TO supabase_auth_admin;

CREATE FUNCTION ajob_local_api.ajob_jobs(p_after_id bigint DEFAULT 0,p_limit integer DEFAULT 200) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog SET statement_timeout='10s' SET lock_timeout='3s'
AS $$ DECLARE result jsonb; BEGIN
  PERFORM ajob_local_private.require_owner();
  IF p_after_id IS NULL OR p_after_id<0 OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'Invalid jobs page' USING ERRCODE='22023';
  END IF;
  SELECT coalesce(jsonb_agg(to_jsonb(page) ORDER BY page.id),'[]'::jsonb) INTO result
  FROM (SELECT id,title,company,location,job_url,description,requirements,source,discovered_at,is_relevant,status,stage_a_classification,stage_a_reason
    FROM public.job_postings WHERE id>p_after_id ORDER BY id LIMIT p_limit) page;
  RETURN result;
END $$;
CREATE FUNCTION ajob_local_api.ajob_job(p_job_id bigint) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog SET statement_timeout='10s' SET lock_timeout='3s'
AS $$ DECLARE result jsonb; BEGIN
  PERFORM ajob_local_private.require_owner();
  IF p_job_id IS NULL OR p_job_id<=0 THEN RAISE EXCEPTION 'Invalid job ID' USING ERRCODE='22023'; END IF;
  SELECT to_jsonb(j) INTO result FROM (SELECT id,title,company,location,job_url,description,requirements,source,discovered_at,is_relevant,status,stage_a_classification,stage_a_reason
    FROM public.job_postings WHERE id=p_job_id) j;
  RETURN result;
END $$;
CREATE FUNCTION ajob_local_api.ajob_status(p_job_id bigint,p_status text,p_expected_status text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog SET statement_timeout='10s' SET lock_timeout='3s'
AS $$ DECLARE updated_id bigint; BEGIN
  PERFORM ajob_local_private.require_owner();
  IF p_job_id IS NULL OR p_job_id<=0 OR p_status IS NULL OR p_status NOT IN ('new','reviewed','applied','ignored','rejected')
    OR (p_expected_status IS NOT NULL AND p_expected_status NOT IN ('new','reviewed','applied','ignored','rejected')) THEN
      RAISE EXCEPTION 'Invalid status mutation' USING ERRCODE='22023';
  END IF;
  UPDATE public.job_postings SET status=p_status WHERE id=p_job_id AND (p_expected_status IS NULL OR status=p_expected_status)
    RETURNING id INTO updated_id;
  IF NOT FOUND THEN RETURN NULL; END IF;
  RETURN ajob_local_api.ajob_job(updated_id);
END $$;
CREATE FUNCTION ajob_local_api.ajob_preflight() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog SET statement_timeout='10s' SET lock_timeout='3s'
AS $$ BEGIN
  PERFORM ajob_local_private.require_owner();
  PERFORM id,title,company,location,job_url,description,requirements,source,discovered_at,is_relevant,status,stage_a_classification,stage_a_reason
    FROM public.job_postings LIMIT 0;
  RETURN jsonb_build_object('ready',true,'version',2);
END $$;
ALTER FUNCTION ajob_local_api.ajob_jobs(bigint,integer) OWNER TO ajob_local_executor;
ALTER FUNCTION ajob_local_api.ajob_job(bigint) OWNER TO ajob_local_executor;
ALTER FUNCTION ajob_local_api.ajob_status(bigint,text,text) OWNER TO ajob_local_executor;
ALTER FUNCTION ajob_local_api.ajob_preflight() OWNER TO ajob_local_executor;
REVOKE ALL ON FUNCTION ajob_local_api.ajob_jobs(bigint,integer),ajob_local_api.ajob_job(bigint),
  ajob_local_api.ajob_status(bigint,text,text),ajob_local_api.ajob_preflight() FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION ajob_local_api.ajob_jobs(bigint,integer),ajob_local_api.ajob_job(bigint),
  ajob_local_api.ajob_status(bigint,text,text),ajob_local_api.ajob_preflight() TO ajob_local_api;
REVOKE CREATE ON SCHEMA ajob_local_api,ajob_local_private FROM ajob_local_executor;
DO $$ DECLARE creator text:=current_user; BEGIN
  IF current_setting('ajob.local_previous_set',true)='' THEN
    EXECUTE format('REVOKE ajob_local_executor FROM %I GRANTED BY %I',creator,creator);
  ELSE
    EXECUTE format('GRANT ajob_local_executor TO %I WITH SET %s GRANTED BY %I',creator,current_setting('ajob.local_previous_set'),creator);
    EXECUTE format('GRANT ajob_local_executor TO %I WITH INHERIT %s GRANTED BY %I',creator,current_setting('ajob.local_previous_inherit'),creator);
  END IF;
END $$;
COMMIT;
