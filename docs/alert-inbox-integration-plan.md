# Alert inbox integration plan (draft, disabled)

The isolated inbox accepts only authenticated normalized batches; it is not the
existing jobs database and does not change its schema, scan coverage, schedules,
mail recipients or eligibility rules. The read contract is AlertInbox.dashboard_rows.
It returns only company/title/canonical URL, location claim, partial coverage and
an independently computed preview. It never returns profile or raw email content.

## Before activating any provider

1. Verify the user's official subscription, actual daily job-bearing format,
   authenticated sender provenance and stable canonical posting IDs. LinkedIn
   creation and the observed one-card daily text format are supported today;
   other daily variations and HTML are not assumed.
   Employer mail templates must be validated independently; 53 subscriptions
   do not establish 53 parsers. No browser scraping or access bypass.
2. Build a trusted adapter with explicitly approved mailbox scope/identity;
   convert to AlertBatch and retain rejection identities in the same transaction.
   Reject spoofed, unsupported, stale, malformed and foreign evidence. Never
   treat self-asserted headers or tracking links as authentication.
3. Choose an owner-only dedicated SQLite path on the Windows host reachable
   by both local dashboard processes. Restrict ACL, approve retention/backup,
   verify concurrent writes and restore. Initialize only with explicit approval.
   Never use the live job_postings database. Keep unverified hints and tombstones
   separate; no automatic promotion on restart or repeated messages.
4. With separate explicit owner approval, add an opt-in authenticated read
   endpoint to each existing dashboard service backed by the same read contract.
   No UI or design changes are authorized by this draft. Present the owner with
   separate desktop and iPhone design proposals before any interface work.
   Any approved view must distinguish partial/unverified and verified-relevant
   previews, and never attach job-status controls or send digests for hints.
5. Independently verify official employer detail and identity before computing
   Stage A. LinkedIn IDs cannot yet map to official requisitions automatically.
   The current matcher also returns possible for some wrong degree domains;
   these remain needs-evidence, not a verified lead. Profile/evidence is passed
   transiently for read-time evaluation, never stored in this inbox.
6. Authorize a single synthetic rehearsal first, then a controlled real alert
   intake and read-only dashboard test; check both services and owner's physical
   iPhone. Only a separate later decision can enable verified-posting promotion
   or digest integration. Confirm rollback disables the adapter and separate
   views with no edits to existing job state.

The isolated code does not implement or enable steps 1–6 on a live system.
