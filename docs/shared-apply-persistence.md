# Real Apply — shared owner-local persistence (disabled integration)

This module is a provider-neutral component, not a deployed application.
No startup path instantiates it automatically. Both owner-local Windows
services must explicitly use the **same** protected directory and
applications-v1.sqlite3. The normal dashboards and scanner are unchanged.

## Interface and boundaries

- Only snapshots obtained directly from the canonical status repository are
  accepted. Local manual-import overlays (reserved IDs >= 4e12, source
  manual-url) are **not** supported by this component. Never use a merged UI
  list to prove canonical identity. Job binding is a digest of positive ID,
  exact source, and canonical URL; the rendered document also binds the
  exact title/company/location/description/requirements revision.
- A generated PDF is passed from the trusted validated renderer as bytes,
  with original revision SHA-256, no arbitrary download path or filename.
  The caller's one-time random 32 lowercase hexadecimal generation
  operation ID is also the artifact ID. Same operation/input replays
  return the same immutable artifact; a durable reservation precedes
  paid rendering. Unknown renderer callback failures, including timeouts or
  process loss, retain that reservation and block a new operation even if the
  browser is reloaded. Only the explicit RenderNotStarted signal establishes
  that no provider request or spend was attempted; known returned-invalid or
  stale render results may also permit a new explicitly initiated operation.
  No automatic repeat after any failure.
- Both desktop and mobile must call through existing owner access boundaries
  (including exact origin, per-job CSRF and no-store response headers).
  An opaque artifact ID alone is not authorization: each request must load
  the canonical job and validate its exact association. The contact is
  never passed to the renderer or API provider.
- The Windows factory is explicit and fails on a non-Windows platform,
  a missing/unprotected private root, reparse point, hardlinked state
  file, wrong owner, or any DACL principal other than current account and
  SYSTEM. Both directory and existing state files are checked. DPAPI
  encrypts contact and PDF separately in current-user scope, without
  plaintext fallback or machine scope. SQLite state and rollback journal
  live only within that directory; neither database nor artifacts belong
  in Git, synced folders, email or the scanner.
- Provision the private directory separately with the current Windows
  user's SID as owner, protected DACL, and inheritable FullControl for
  that SID and SYSTEM only. The component never changes an ACL or grants
  permissions itself. This must be explicitly reviewed before activation.

## Status and crash consistency

The existing status repository (desktop HTTPS and private mobile PostgreSQL)
and local encrypted state are different transactions. Do **not** claim
a cross-database atomic commit. Before trying the existing canonical
compare-and-set, confirmation durably reserves the artifact and exact job.
One explicit manual sent attestation is required. A confirmed record is
published only after a definite CAS success and canonical read-back, with
confirmation method cas_verified. Timeout, process crash or ambiguous
return leaves durable pending state. The same operation cannot repeat CAS;
ordinary guarded mutations and new confirmations cannot overwrite pending
or confirmed state. A definite CAS failure unlocks only that rejected
confirmation.

A pending observation reports current canonical status as evidence, not
as proof of which operation wrote it. Even observed Applied remains
uncertain. An optional owner-authorized reconciliation action can explicitly
associate the exact artifact after the owner re-attests this same
application and authoritative state is Applied; it records
manual_reconciliation and makes no remote write. It must not be exposed
until a deliberate recovery UX is approved. Pending operations observed
as not Applied remain blocked until an operator verifies the old attempt
cannot still commit; no blind retry or automatic status reversal.

All older status routes, including manual submission/drag to Applied,
must use the same legacy_transition guard when real Apply is enabled.
Both services must be updated together, with no older unguarded writer
still active. This component rejects direct entering Applied and blocks
unguarded status changes for pending/confirmed workflow jobs. It does
not modify any Supabase schema or permissions.

The two manual milestone facts (reply, referral email) are independent,
idempotent attestations associated with the confirmed artifact. A direct
referral email can mean stage 3 with only two of three recorded facts.
No outreach, message sending, application sending, scoring, or email
inference occurs in this component.

## Verification

Synthetic tests exercise the shared store across two distinct instances:
cross-dashboard persistence/download, replay and races, stale job identity,
wrong artifact/contact, explicit manual attestation, uncertain CAS,
reconciliation without a remote retry, independent milestones, legacy
guard, encrypted fixture storage, and integrity failure. Actual owner
Windows DPAPI and protected DACL were probed only in a new synthetic
directory. Production activation, real CV, model API, physical iPhone and
remote service mutation were not tested.
