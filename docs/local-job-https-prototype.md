# Local desktop Jobs over HTTPS — disabled prototype

The desktop can use an explicitly selected, typed Supabase HTTPS job API instead
of a direct PostgreSQL socket. The campus-network timeout observed on 24 December
is consistent with unavailable ports 5432/6543 and working 443. It does not
justify tunneling PostgreSQL or making job tables readable by anonymous callers.

This PR is **only a client-side prototype**, not a complete live remedy. It
reuses the existing frozen Data API transport's TLS verification, verified Auth
user, strict role/UUID/issuer/audience checks, bounded response size, no redirect
or ambient proxy, and no automatic mutation retry. It intentionally rejects the
older broad cloud-dashboard role and requires a new job-only schema/role. It
does not enable any existing cloud feature, modify database settings, create an
identity, or deploy anything.

## Required server contract (separate review and approval)

Provision only after a read-only privilege inventory, verified backup/restore,
and a disposable Postgres/Auth gateway rehearsal:

- Dedicated immutable owner machine UUID, issued by Supabase Auth, mapped only
  to a NOLOGIN role named ajob_local_api by a reviewed token hook. Preserve other
  identities/hook behavior; never grant based on editable user metadata.
- Expose only a reviewed new typed RPC schema ajob_local_api. Require verified
  subject and role server-side for every request. Use a separate nonlogin,
  non-BYPASSRLS executor with explicit job-table SELECT and UPDATE(status)
  privileges only. Where a definer wrapper is necessary, fixed search_path,
  exact subject checks and forced RLS, no generic SQL; explicitly revoke
  PUBLIC/anon/authenticated EXECUTE. No service/admin keys, scanner/outbox
  tables, notes, credentials, sessions or arbitrary network access.
- RPC ajob_preflight returns exactly {"ready":true,"version":2} only after
  verifying all job read fields, including both stage_a columns, and the
  applicable access boundary. ajob_jobs takes p_after_id and p_limit (bounded
  1..200, sorted ascending unique ID cursor); ajob_job takes p_job_id.
  Both return the existing explicit JobPosting fields **including**
  stage_a_classification and stage_a_reason (null pair allowed).
- RPC ajob_status accepts only valid lifecycle status, positive job ID and
  optional expected status. Compare-and-swap atomically; return exact updated
  row or null, with no extra writes. No blind retries after ambiguous failure.
- Verify the *entire* exposed surface, including inherited grants/net/vault,
  generic RPCs, auth hook, wrong subject/role/expired/forged credentials, direct
  table access and denied writes from anon and authenticated. Synthetic tests
  here cannot verify real gateway behavior. The historical
  deployment/data-api.sql is **not** the job-only migration; don't apply it merely
  for this client. Server implementation/rehearsal and explicit owner approval
  are activation gates, not steps to run now.

## Local activation after separate approval

Keep normal PostgreSQL launch unchanged. The opt-in flag AJOB_LOCAL_JOB_HTTPS=1
belongs solely to the local desktop app process, with the existing transport
configuration names AJOB_SUPABASE_URL, AJOB_SUPABASE_PUBLISHABLE_KEY,
AJOB_SUPABASE_AUTH_EMAIL, AJOB_SUPABASE_AUTH_PASSWORD and
AJOB_SUPABASE_AUTH_SUBJECT. Real secrets must be supplied by a protected local
credential/launcher mechanism, never command lines, chat or Git. The existing
launcher currently loads DATABASE_URL and checks for postgres readiness: a
separately reviewed launcher change is still needed to select exactly one
backend and verify HTTPS readiness. This prototype fails closed if SQL or
known privileged credentials are present instead of silently falling back.

The desktop loopback UI and local notes, dismissal, triage and manual-job
stores are unchanged. No transfer of resumes or notes. Scanner schedule,
iPhone service, existing Postgres permissions and feature #85 unchanged.
The mobile platform would need a matching separately tested adapter before
claiming both clients work outside home.

Verify on a network with ordinary permitted HTTPS, using authenticated
readiness and a controlled status compare-and-swap after approval. Verify
notes, status, Needs Review, Add Job and Dismiss through existing UI, then
return to normal SQL by removing the mode and restoring its existing local
credential settings; do not copy or migrate jobs. To remove live access after
approved staged deployment, revoke the dedicated identity and new role/RPC
grants independently, without touching existing scanner/dashboard grants.
