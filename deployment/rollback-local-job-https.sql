-- MANUAL ONLY. Disable the dedicated Auth hook/binding and remove the exposed
-- ajob_local_api schema setting first; verify no clients use the new path.
-- No DROP CASCADE, DROP OWNED, scanner changes or restoration of job values.
BEGIN;
DO $$ BEGIN
  IF (SELECT shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname='ajob_local_api') IS DISTINCT FROM 'AJob local HTTPS v2'
    OR (SELECT shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname='ajob_local_executor') IS DISTINCT FROM 'AJob local HTTPS v2'
    OR obj_description('ajob_local_api'::regnamespace,'pg_namespace') IS DISTINCT FROM 'AJob local HTTPS v2'
    OR obj_description('ajob_local_private'::regnamespace,'pg_namespace') IS DISTINCT FROM 'AJob local HTTPS v2'
    THEN RAISE EXCEPTION 'Local HTTPS rollback provenance mismatch'; END IF;
END $$;
REVOKE ajob_local_api FROM authenticator;
DROP POLICY local_job_https_read ON public.job_postings;
DROP POLICY local_job_https_status ON public.job_postings;
REVOKE SELECT(id,title,company,location,job_url,description,requirements,source,discovered_at,is_relevant,status,stage_a_classification,stage_a_reason),
  UPDATE(status) ON public.job_postings FROM ajob_local_executor;
DROP FUNCTION ajob_local_api.ajob_status(bigint,text,text);
DROP FUNCTION ajob_local_api.ajob_job(bigint);
DROP FUNCTION ajob_local_api.ajob_jobs(bigint,integer);
DROP FUNCTION ajob_local_api.ajob_preflight();
DROP FUNCTION ajob_local_private.custom_access_token_hook(jsonb);
DROP FUNCTION ajob_local_private.require_owner();
DROP FUNCTION ajob_local_private.allowed();
DROP TABLE ajob_local_private.identity;
DROP SCHEMA ajob_local_api;
DROP SCHEMA ajob_local_private;
REVOKE EXECUTE ON FUNCTION auth.uid() FROM ajob_local_executor;
REVOKE USAGE ON SCHEMA public,auth FROM ajob_local_executor;
DROP ROLE ajob_local_api;
DROP ROLE ajob_local_executor;
COMMIT;
