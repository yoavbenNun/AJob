-- MANUAL ONLY. Restore the exact previous v2 owner guard (may intentionally refuse access); no changes to live data, RLS, RPC grants,
-- Auth hooks, exposed schemas, or persistent role membership.
BEGIN;
DO $patch$ DECLARE
  creator text:=current_user;
  prior_inherit boolean;
  prior_set boolean;
  prior_admin boolean;
  prior_member boolean;
  elevated boolean:=false;
BEGIN
  IF NOT EXISTS (SELECT FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
    WHERE p.oid='ajob_local_private.allowed()'::regprocedure
      AND p.proowner='ajob_local_executor'::regrole
      AND l.lanname='plpgsql' AND p.provolatile='s' AND NOT p.prosecdef
      AND p.proconfig=ARRAY['search_path=pg_catalog']
      AND trim(regexp_replace(p.prosrc,'\s+',' ','g'))=trim(regexp_replace($before$DECLARE claims jsonb; BEGIN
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
END$before$,'\s+',' ','g'))) THEN
    RAISE EXCEPTION 'Unexpected local HTTPS owner guard; review before changing';
  END IF;
  SELECT inherit_option,set_option,admin_option INTO prior_inherit,prior_set,prior_admin
    FROM pg_auth_members WHERE roleid='ajob_local_executor'::regrole
      AND member=creator::regrole AND grantor=creator::regrole;
  prior_member:=FOUND;
  -- Managed migration owner may have ADMIN but not INHERIT. Restore the exact
  -- existing membership after replacing the owned function in this transaction.
  IF NOT pg_has_role(creator,'ajob_local_executor','USAGE') THEN
    EXECUTE format('GRANT ajob_local_executor TO %I WITH INHERIT TRUE GRANTED BY %I',creator,creator);
    elevated:=true;
  END IF;
  EXECUTE $ddl$CREATE OR REPLACE FUNCTION ajob_local_private.allowed() RETURNS boolean
    LANGUAGE sql STABLE SET search_path=pg_catalog AS $body$
SELECT coalesce((nullif(current_setting('request.jwt.claims',true),'')::jsonb->>'role')='ajob_local_api'
    AND EXISTS(SELECT FROM ajob_local_private.identity WHERE singleton AND auth_user_id=auth.uid()),false)
$body$$ddl$;
  IF elevated THEN
    IF prior_member THEN
      EXECUTE format('GRANT ajob_local_executor TO %I WITH INHERIT %s GRANTED BY %I',creator,prior_inherit,creator);
    ELSE
      EXECUTE format('REVOKE ajob_local_executor FROM %I GRANTED BY %I',creator,creator);
    END IF;
  END IF;
  IF prior_member THEN
    IF NOT EXISTS(SELECT FROM pg_auth_members WHERE roleid='ajob_local_executor'::regrole
      AND member=creator::regrole AND grantor=creator::regrole
      AND inherit_option=prior_inherit AND set_option=prior_set AND admin_option=prior_admin) THEN
      RAISE EXCEPTION 'Migration membership was not restored exactly';
    END IF;
  ELSIF EXISTS(SELECT FROM pg_auth_members WHERE roleid='ajob_local_executor'::regrole
      AND member=creator::regrole AND grantor=creator::regrole) THEN
    RAISE EXCEPTION 'Unexpected persistent migration membership';
  END IF;
END $patch$;
COMMIT;
