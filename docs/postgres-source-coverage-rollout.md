# Optional automatic source coverage over existing PostgreSQL

This is an operator-only migration proposal. A push, PR build, dashboard boot,
or automatic scanner migration does not grant access or apply it. GitHub CI
may apply the SQL to its disposable, loopback test cluster only.

## Data and access

The separate, **unexposed** `ajob_scan_coverage` schema has one table with a
12-window ring. It contains only the scheduled window time (necessary for
freshness and retry coalescing), counts and small status codes, and fixed
opaque operational IDs (such as `source-01`), explicitly assigned in code.
IDs contain no names, hashes of names, or catalog-order information at runtime. There is no
arbitrary message, source URL, job row, personal data, candidate information,
credential or error field. SQL validates the ID catalog and constraints; source
catalog additions require a reviewed migration revision. Zero is a count; SQL
NULL means no measurement. A report older than 30 hours is unavailable.

The table is RLS-enabled and forced. The migration's two NOLOGIN roles grant
only this table/schema. The coverage reader can SELECT; the writer can
INSERT/UPDATE and read the same counts table to preserve completed sources on
retry, but cannot DELETE, TRUNCATE, or create objects. PUBLIC and Supabase
`anon`, `authenticated`, and `service_role` receive no access through this
migration. Do not expose this schema in the Data API or create a public view.
No existing tables, role privileges on existing objects, or default grants
are modified.

## Operator checklist (after separate approval only)

1. Keep both scanner and dashboards' `AJOB_SOURCE_HEALTH_POSTGRES` unset.
   Verify the roles/schema names are unused and that the schema is not exposed.
   Review and apply `deployment/manual-source-health-transport.sql` as admin
   inside the intended project, only after approval. Standard startup will not
   install it.
2. Verify the actual existing scanner and dashboard SQL login identities and
   privileges with the operator. Do not guess from configuration or use a
   scanner/admin login for the dashboards. Grant **only** membership in
   `ajob_coverage_writer` to the scanner's existing SQL login and membership in
   `ajob_coverage_reader` to the existing restricted desktop/private-mobile SQL
   login(s), with permission to SET ROLE. No passwords, API keys, or grants on
   other tables are needed. Separate membership actions require approval.
3. Verify under disposable fixture identities first: anon cannot read;
   dashboard cannot write; scanner cannot delete; baseline unrelated grants
   are unchanged. A privileged migration owner or Supabase administrator is
   not a stand-in for role testing.
4. In the existing scanner process, pass `AJOB_SOURCE_HEALTH_POSTGRES=1` through
   the approved GitHub Action container configuration. This PR does not edit the
   scheduled workflow or repository/host settings. Set the same opt-in for both
   local dashboards and restart them only after approval. Verify fresh counts
   after a real scheduled scan and check both dashboard service endpoints. No
   new server or API proxy is required.

The scanner uses its existing server-side connection and temporarily assumes the
coverage writer in a short, separate transaction after a successful finalization.
Windows and private mobile use their existing server-side SQL connection settings,
with the coverage reader role and a read-only transaction. They never need the
Supabase service-role key. Failures degrade to “coverage unavailable” without
affecting jobs, mail delivery, or the scanner's outcome. The same-host JSON path
still works when the SQL transport option is off; SQL mode does not silently
substitute an older manual snapshot.

## Rollback

First unset the opt-in on scanner and dashboards (retain the original scanner
and port settings). Stop the optional transport before running the operator-only
`deployment/rollback-source-health-transport.sql`. It explicitly drops the
new table, schema, and two new roles (and their memberships); no CASCADE.
A dependency on an unrelated object causes rollback to fail atomically. If you
need the new counts history for troubleshooting, use an approved backup before
rolling back; the application does not archive it automatically.
