# Dashboard navigation performance, December 30

Scope: local desktop and private iPhone workspace, based on deployed commit
`d4faacaf`. No database migration, permissions,
scanner/schedule, live status, candidate information, layout or deployment
changes. Measurements use read-only requests, aggregate counts, and synthetic
fixtures. Times are observations on this Windows computer, not guarantees.

## Baseline and diagnosis

15 navigation GETs per dashboard (three repetitions of five tabs) all returned
200. Median server time-to-first-byte in seconds:

| View | Desktop | Private mobile |
| --- | ---: | ---: |
| Relevant / Matches | 1.946 | 2.112 |
| Needs Review | 1.646 | 0.998 |
| Reviewed | 1.604 | 0.941 |
| Applied | 1.742 | 1.073 |
| All Discoveries | 2.392 | 1.216 |

HTTP response completion followed first byte by about 0–24 ms. Desktop
/health's one-row RPC was approximately 114 ms median. Mobile stylesheet
request was 185 ms cold and 75–88 ms warm. Thus most latency is backend
and not body download alone. Headless Edge baseline is additionally
measured; this is not physical iPhone coverage.

The read-only aggregate count at measurement was 597 canonical postings,
545 with the older relevance flag and about 2.66 million description /
requirement characters. Each desktop list needs three authenticated,
bounded 200-row keyset requests. The local dashboard was also computing fit
for candidates that could not appear in the selected local bucket, and
refreshing strict eligibility checks even when stored Stage A, status or
manual choice made them unnecessary. The mobile view reopened a PostgreSQL
read connection for each navigation, including a redundant status read after a
fresh full snapshot.

## Candidate implementation and measurements

- Desktop local parity determines authoritative buckets first: match only
  automatic legacy candidates that need a score to classify, then all
  actually rendered cards. This preserves visible fit scores (including
  manual and Stage A cards), counters, status/reason, and separate legacy/cloud
  behavior. Fit cache now includes Israel's calendar day for time-dependent
  eligibility. No cached canonical job rows or statuses.
- Restore the previously isolated fresh cursor-prefetch experiment from
  `4ab8880`. It remains **off by default**.
  When explicitly enabled, it uses at most two extra workers and retains
  only integer cursor hints. Each accepted page must match the current
  preceding fresh page's exact last ID. No response reused between requests,
  no silent retry/skip, no background polling. Existing shared hosted
  repository remains serial.
- Private mobile reuses one lock-protected, read-only SQL connection for up to
  30 seconds between uses; each read is a new transaction with the existing
  local statement timeout. Connection failure is not retried and never
  returns stale data. A fresh full read already contains canonical statuses.
  Warm reads fetch status plus built-in SHA-256 revisions of the exact
  currently authorized posting columns (Stage A columns only when enabled).
  Changed rows, new or removed IDs force a fresh full read even within the
  previous TTL. Digests remain in memory, never logged or stored. No changes
  to grants/RLS, no extensions; status writes still use separate existing CAS.
  The local SQLite source reads fresh rows directly. Pure location-label
  interpretation is bounded and deterministic; no status or score is cached
  by that helper. The shared mobile mutation gate checks current canonical
  status, not the legacy snapshot.

Read-only benchmark against existing restricted roles, isolated code (not
installed): 597 rows for every measurement, desktop prefetch returned identical
IDs/statuses/classifications/reasons on each comparison. Desktop serial
0.903/0.733 s versus prefetched 0.633/0.530 s, median 0.818 → 0.582 s
(29% less); three RPCs either way, cold learning 1.471 s. Mobile repository
cold 1.965 → 1.218 s; warm 0.644/0.673/0.726 → 0.340/0.297/0.301 s, median
0.673 → 0.301 s (55% less). New mobile query tested with Stage A on in an
isolated process using the existing read role; no live flags changed.

Separate synthetic 597-job request benchmarks on identical generated inputs
with fake RPC, excluding transport: desktop warm median 3683 → 146 ms.
Reviewed/Applied/Possible no longer repeatedly score hundreds of hidden jobs.
All Discoveries still correctly calculates scores for 394 actually displayed
synthetic cards (2.8–3.1 s warm in this deliberately heavy fixture); the real
view has fewer cards. Mobile warm pure rendering 65 → 13 ms. These are
fixture-specific times and must not be presented as measured deployed latency.

## Freshness and tests

Cross-dashboard status and notes remain authoritative. Separate paginated
HTTPS calls are not a single database transaction, as before; prefetched
pages each contain fresh data and follow the exact current cursor chain.
Read-only SQL revision checks represent the current transaction, not changes
that occur after the response. No content is prefetched into the browser.
The physical iPhone and post-deployment full navigation remain untested.

Near-instant desktop navigation for very large histories may require a
separately reviewed read-only compact revision/status endpoint or a server
snapshot protocol. That would be a separate activation/migration decision;
this change neither adds nor enables one. Prefetch activation also remains a
separate owner decision.


Headless Edge navigation load (seconds): desktop relevant / possible / applied
2.987 / 2.189 / 2.145 (TTFB 2.350 / 1.938 / 1.815). Private mobile matches /
possible / applied 3.023 / 1.306 / 1.359 (TTFB 2.322 / 1.047 / 1.161).
Focused regressions: 131 passed, 22 skipped because the specific packaged
Chromium/WebKit browsers were not installed; the available Microsoft Edge
headless Apply tests did run. No failures. CI/security review still required.
