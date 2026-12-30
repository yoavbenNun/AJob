# Goozali personal job discovery (feature off)

Goozali's [Jobs API](https://goozali.com/developers) and [terms](https://goozali.com/terms)
expressly permit use in personal tools and alerts, with the credit
“Jobs data: Goozali”. Do not scrape the site, redistribute bulk data, share
the key, or treat provider observations as complete direct employer scans.

## Implemented, not wired

- A bounded read-only client for `GET /api/v1/jobs/today` (new jobs) and
  `GET /api/v1/jobs?company=<exact provider name>` (paid open company lookup).
  It refuses incomplete, capped, degraded, changing or malformed snapshots;
  validates company and counts; does not retry 401/402/429/503; reports the
  numerical Retry-After without logging response bodies or credentials.
  It also stops if the provider reports no minute budget remains.
  40 page local maximum (provider caps: 40 today, 400 company), 1.1 seconds
  between sequential requests, server quota headers checked against 500/day.
  60/min is per key, 500/day per account; future orchestration must serialize
  the worker across processes and honor account-wide cooldown across runs.
  No API call is made unless `AJOB_GOOZALI_INGESTION=1` and a key in the
  `GOOZALI_API_KEY` environment variable is present. No credentials are
  accepted from browsers, URL parameters or files. No redirects.
- The user-approved 52 provider-positive labels are maintained separately in
  `goozali_scope.py`, with only explicit aliases from the provider audit.
  Unlisted companies are excluded from returned hints and counted separately;
  an outside-scope exact-company lookup makes no request. This does not change
  the 43 successful direct sources or any existing source configuration.
- Only in-memory lead hints are returned. The list snippets are incomplete
  individual claims, not verified qualifications, location or completeness.
  In-scope provider-only leads, member-posted roles, unsupported employer verification paths and ambiguous links remain
  unclassified rather than being discarded or called eligible. No raw API
  response is persisted, and no source counts, scanner SLO or closure evidence
  are changed. Explicit provider full-time or mandatory prior-work claims
  block automatic promotion and remain unverified, not positive match signals.
  The isolated bridge also holds the explicit “full-time work only” wording
  that the existing canonical matcher does not yet recognize; a future
  canonical regression fix is separate. A zero result means a provider lookup returned zero; not proof
  the employer is not hiring.
- An isolated verified promotion boundary (also requires Stage A enabled)
  accepts explicit trusted canonical company/alias and tenant-specific route
  configuration, plus an independently trusted verifier returning a unique
  open employer posting with the same requisition identity and title.
  It refuses unknown companies/hosts, credentials, encoded paths, query
  semantics, unverified details or location conflicts. Only exact approved
  route prefixes and stable requisition tails are supported. A verifier is
  intentionally not wired: do not turn a provider snippet into a first-party
  posting. Workday experiments remain frozen; there is no Workday request.
- Canonical verified posts go through the existing Stage A classifier and
  duplicate-preserving insert. Direct+provider duplicates retain the earlier
  source and status. The provider credit appears conditionally alongside
  location in both existing dashboards' list/detail views. Nothing changes
  for existing jobs. No outbox, email or schedule updates.

## Remaining release gate

Deployment is a separate decision. Establish a trusted employer-specific
identity/verification route for each supported tenant; no arbitrary external
URL fetching or evasion. Expand the review registry independently of the
existing 52 direct scanner sources. A provider-only Needs Review workflow
for credible student listings without independent details requires a
separate reviewed provenance and reason contract, preserving manual access
to original links and never labeling the result first-party verified.
Add account-wide rate coordination, compare complete API snapshots with
source availability and existing identities, and validate candidate
collection and privacy with synthetic data before enabling. Provider
coverage must be measured separately from direct coverage. No production
key, network call, database migration or source activation in this PR.
