# Goozali scheduled intake (disabled by default)

This integration includes the exact dependency heads from draft #137
(504dbc4e8be27eb1d64b979682051901b0f51c7e), #138
(bedb98a97976ead601e70ca90323ed0e7b97c997), and #140
(1c33b4a81b577daa17bf9216b01ad825e803165e). Review/merge **this integrated
change only**; do not independently merge overlapping dependencies.

## Scope and semantics

- The existing 52 direct source configuration and three normal scheduled
  slots stay unchanged. No new Workday probe, scraping, IP or CAPTCHA workaround.
- 52 exact provider company labels (seven blocked direct sources plus 45
  additional) are mapped to explicit canonical employer identities, not fuzzy
  matches. No outside-105 or future generic expansion in this phase.
- Account audit established provider return for these labels, not complete
  employer coverage. Stable employer URL rules exist for 51/52; Valens slug-only
  identity is held. Provider data is attributed as "Jobs data: Goozali".
- Only complete exact-company snapshots pass to intake. Pagination duplicates,
  changing totals, provider-degraded/capped results, missing identity, conflicting
  claims or ambiguous requirements never assert complete coverage or close jobs.
- Only a credible local student/intern listing with exact employer requisition
  identity and a positive independent eligibility gate can become **Needs Review**
  (stored possible/confirm_study_evidence). It is explicitly unverified, not
  Relevant, with readable reason. Company list snippets never promote:
  only high-signal computing student titles with trusted identity receive an
  exact authenticated GET /api/v1/jobs/{id}. The response must bind the same
  employer, requisition, provider ID, title, city and open state; no degraded,
  missing or malformed original full description. The known structured
  "Full Time" provider label alone is uncertain (confirmed by user decision);
  explicit full-time text, mandatory prior experience, foreign/remote ambiguity,
  Jerusalem and seniority/team leadership remain hard exclusions. Any possible
  role warns the owner to confirm work hours and student eligibility. Malformed experience or management metadata fails closed; contradictory seniority is negative-only. Provider score is never used; no CV sent.
- Direct/provider duplicate keys use employer, namespace and requisition;
  lock/insert/outbox occurs in one owned-window transaction. Existing statuses,
  notes, decisions and source remain untouched. An unresolved legacy URL with
  an identical title is held, not merged. No standalone mail. The existing
  normal delivery slot can report the newly committed possible row once.
- Both dashboards suppress a provider-only duplicate of a manual local entry by
  exact URL or trusted identity, retaining the manual entry and its status/notes.
  Cloud mail cannot see the private local manual overlay, so it may announce a
  previously manual lead once. Do not upload manual IDs/statuses or claim
  complete email-vs-manual deduplication. Verify this in the preactivation dry run.

## Budgets, failures and deployment

- The disabled default requires both AJOB_GOOZALI_INGESTION=1 and the existing
  Stage A flag plus a local safe candidate profile and separately configured
  GOOZALI_API_KEY. The workflow only references a secret name; it neither creates
  nor reads the account key here. No production configuration was modified.
- Current pass: at most 300 seconds and 130 reserved requests. A request is
  reserved durably before network, including crashes/timeouts. Local UTC-day
  max 450 and server reported ceiling 480 retain headroom below the 500/day plan;
  cross-company 1.1s pacing under 60/min. First page reserve for each remaining
  company, up to 40 pages/company within pass budget. Detail enrichment
  uses the identical reservation and timeout transport, with first-list-page
  priority for unvisited companies. List coverage is reported separately from
  confirmed details and incomplete/deferred details. HTTP 429/Retry-After
  cooldown persists across windows; all HTTP 5xx stop the pass. A complete final page retains valid data but an exhausted minute/daily header stops the next company; smaller advertised daily limits persist a hold to UTC reset. No retry. Missing/invalid keys, subscription,
  quota/partial responses fail closed; never claim a direct success from them.
  This local scanner ledger does not account for future use of the same account
  by other applications between requests; provider authoritative quota applies.
- Separate provider metrics are stored inside one existing real direct metric
  JSON row with scheduled lease fencing; no new tables/roles and no pseudo
  direct source. A slot is attempted at most once; if no real carrier exists,
  provider is skipped. Existing direct completeness and schedule stay unchanged.
- Before enablement: review exact integration SHA, green hosted CI/security,
  exercise isolated PostgreSQL roles and concurrency, run bounded read-only
  provider dry run under separate approval; compare candidate identities against
  existing direct rows and local manual overlay without disclosing private
  identifiers. Report partial/held companies, classify counts, and verify both
  dashboard rendering and normal mail with synthetic destination. Activation,
  secret setup, production scan, physical iPhone verification and any permission
  changes are separate user-approved steps.

