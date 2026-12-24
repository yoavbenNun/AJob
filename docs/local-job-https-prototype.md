# Local desktop Jobs over HTTPS — disabled prototype

The desktop can use an explicitly selected, typed Supabase HTTPS job API instead
of a direct PostgreSQL socket. The campus-network timeout observed on 24 December
is consistent with unavailable ports 5432/6543 and working 443. It does not
justify tunneling PostgreSQL or making job tables readable by anonymous callers.

This PR is **an isolated code-only implementation**, not a live deployment. It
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
  for this client. Use the separate manual-only deployment/local-job-https.sql and rollback-local-job-https.sql, with the existing schema and role inventory reviewed first. PostgreSQL rehearsal and explicit owner approval
  are activation gates, not steps to run now.

## Local activation after separate approval

Keep normal PostgreSQL launch unchanged. The opt-in flag AJOB_LOCAL_JOB_HTTPS=1
belongs solely to the local desktop app process, with the existing transport
configuration names AJOB_SUPABASE_URL, AJOB_SUPABASE_PUBLISHABLE_KEY,
AJOB_SUPABASE_AUTH_EMAIL, AJOB_SUPABASE_AUTH_PASSWORD and
AJOB_SUPABASE_AUTH_SUBJECT. Real secrets must be supplied by a protected local
credential/launcher mechanism, never command lines, chat or Git. The published launcher selects HTTPS only when the separate
config/local_job_https.cred file exists. It decrypts current-user DPAPI JSON
containing exactly those five key/value strings, never prints or passes them
as arguments, temporarily removes DATABASE_URL for the child, and validates
the HTTPS backend through /health and normal pages. SQL credential file is
retained for rollback. Create the encrypted file only after live approval,
using local securely entered JSON and ConvertFrom-SecureString (no key,
Windows current-user DPAPI); make it owner/SYSTEM-only and install the
reviewed published launcher separately. No secret provisioning here.
Invalid config refuses to replace the current server and never silently
falls back to SQLite or direct SQL.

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

### Production prerequisites before installation

Read-only inspect actual grants, table column types, existing hook, project API
exposure and owner account before approval. Never replace a pre-existing hook.
The new schema migration deliberately aborts on name collisions or direct caller
job-table access and starts with an empty forced-RLS identity binding. Seed one
reviewed immutable Auth UUID as trusted migration admin in an explicitly
approved private transaction; no UUID is embedded in source. On a managed
project where the migration administrator lacks ownership/role-transfer rights,
stop without broadening grants. Review the no-login hook and RLS path,
verify actual default grants on all newly created objects, and revoke any
unexpected additional exposure *only* with separate approval. Apply the exact
approved job-only role/identity, hook and schema exposure in the documented
sequence, validate real gateway with a genuine provider-issued token, then
configure the separate DPAPI file and install reviewed launcher; no iPhone
changes. Do not set a flag in the existing scanner environment.

Rollback: remove the separate encrypted config to restore the previous SQL
launcher mode (keep credential in protected backup if required), disconnect
the dedicated auth identity/hook and remove the new API schema from exposed
schemas (restore reviewed prior settings), then run the reviewed rollback SQL.
The SQL intentionally refuses unrelated objects/cascade. Existing job values,
notes, scanner role grants and RLS are not changed by rollback.

### Managed Auth schema compatibility (existing v2 installations)

Managed Supabase database administrators may have `USAGE` on the provider-owned
`auth` schema without `GRANT OPTION`. The earlier v2 migration's grant to the
job-only executor could therefore be silently ineffective, producing a 42501
permission error in `auth.uid()` after successful authentication. Do not broaden
access to the managed schema. The corrected clean-install SQL instead uses
PostgREST's transaction-scoped, signature-verified top-level `request.jwt.claims`
([authentication](https://docs.postgrest.org/en/v13/references/auth.html),
[transactions](https://docs.postgrest.org/en/v13/references/transactions.html)).
Require a JSON object, string role exactly `ajob_local_api`, and the canonical
string `sub` exactly matching the immutable UUID in forced-RLS identity storage;
reject malformed, missing, other-role and other-subject claims. The caller is
NOLOGIN, has no generic SQL or setting RPC, and cannot access identity storage.

For an existing v2 installation, after explicit approval and recovery rehearsal,
execute `deployment/local-job-https-managed-claims.sql` only. It verifies the
old guard definition and replaces that one function, preserving its owner, ACL,
policies, identity, hook, exposed schemas and table grants; temporary migration
owner membership is restored exactly in the same transaction. Do not rerun the
initial schema migration. `deployment/rollback-local-job-https-managed-claims.sql`
restores precisely the former guard (which may deliberately return the old 42501
until the opt-in is disabled). Both refuse unexpected definitions. Test both
clean install and upgrade in disposable PostgreSQL with the executor's `auth`
schema `USAGE` denied, and in the pinned signed-JWT PostgREST gateway in CI.
Managed provider gateway/Auth issuance still need genuine read-only preflight
and security scope verification before local activation.
