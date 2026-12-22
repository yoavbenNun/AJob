# Source expansion: candidate inventory (not enabled)

Status: hold for policy/scope, full feed compatibility, and runtime review. No change to the 52 existing enabled companies or the disabled Check Point entry. No recurring requests, job storage, or new production scanning have been authorized by this inventory.

## Discovery evidence

Fourteen Greenhouse board API GET requests, one per candidate, returned HTTP 200 during initial investigation. Twelve were initial primary candidates and two were separate checks. Total postings and coarse Israel indicators are observations, not eligible student matches; location heuristics varied, so these counts should not be interpreted as exact comparable coverage. They do not establish permission to automate repeated access, retain descriptions, or claim complete coverage. Full payload host sets were not retained by investigators. Direct board/official employer link evidence was checked; candidate details are illustrative of observed routes, not production config.

| Candidate | Board tenant | Total | Coarse IL | Hold reason |
|---|---|---:|---:|---|
| Astera Labs | asteralabs | 186 | 45 | Employer automated-collection/copy restriction or scope ambiguity; policy review pending |
| Hello Heart | helloheart | 35 | 4 | Employer automated-collection/copy restriction or scope ambiguity; policy review pending |
| Perion | perionnetworkltd | 6 | 2 | Employer automated-collection/copy restriction or scope ambiguity; policy review pending |
| NICE | nice | 153 | 17 explicit IL | Policy scope plus EU detail-host routing compatibility; hold |
| Axonius | axonius | 19 | 7 | Public API and employer linkage observed; third-party storage permission not established |
| Apiiro | apiiro | 4 | 4 | Employer automated-collection/copy restriction or scope ambiguity; policy review pending |
| Tenable | tenableinc | 52 | 4 coarse/mixed | Restrictions or unclear ATS scope; mixed-country location semantics also need testing |
| Pendo | pendo | 21 | 2 | Restrictions or unclear ATS scope |
| ERGO NEXT | nextinsurance66 | 32 | 6 | Employer automated-collection/copy restriction or scope ambiguity; policy review pending |
| At-Bay | atbayjobs | 22 | 1 | Restrictions or unclear ATS scope |
| Descope | not retained here | 8 | 1 | Observed local posting was non-student sales; no activation |
| Bringg | not retained here | 2 | 0 | No observed IL postings; no activation |
| Teads (separate check) | not retained here | 44 | 0 explicit IL | Uncertain EU/merged source scope; hold |
| DoubleVerify (separate check) | not retained here | 0 | 0 | Empty result; hold, not evidence of zero eligible roles |

NICE detail links observed on `boards.eu.greenhouse.io`, even though the US API board responded. Axonius detail links observed on `www.axonius.com` in its public careers path. These differences must be verified with a complete feed before any source is activated. All other candidate hosts also require a complete-feed check. No candidate is declared compatible by this document.

## Policy review references and alternatives

Nine candidates (Astera Labs, Hello Heart, Perion, NICE, Apiiro, Tenable, Pendo, ERGO NEXT, and At-Bay) are held for explicit restrictions or unresolved scope; the remaining five are not approved either. Applicable terms for the intended automated use and storage need confirmation. Provider documentation on the public [Greenhouse Job Board API](https://developers.greenhouse.io/job-board.html) does not by itself resolve an employer's applicable terms.

- [Astera Labs](https://www.asteralabs.com/terms-of-use/), [Hello Heart](https://www.helloheart.com/terms), [Perion](https://www.perion.com/terms-of-use/), [NICE](https://www.nice.com/company/legal/terms-of-use), [Apiiro](https://apiiro.ai/terms-of-use/)
- [Tenable](https://www.tenable.com/legal), [Pendo](https://www.pendo.io/legal/terms-of-use/), [ERGO NEXT](https://www.nextinsurance.com/terms-of-service/), [At-Bay](https://www.at-bay.com/terms-of-service/)

MyGreenhouse official alerts may serve opted-in employers; an account or signup requires separate owner approval and was not performed. Arm and Insightec are also held pending applicable policy verification. Other ATS routes remain separate: [Ashby](https://developers.ashbyhq.com/docs/integration-partners) says it does not support aggregation using its public Job Postings API; [Comeet](https://developers.comeet.com/reference/careers-api-overview) requires an employer-issued token; Workday is currently rate limited. No credentials will be extracted, retained or used without authorization.

## Before implementation or activation

1. Establish that the specific employer and ATS route allow the intended personal recurring access, and distinguish viewing/public API access from permission to retain content. Do not bypass bot blocks, authentication, or throttling. Hold any ambiguous source; consider a provider-approved feed or user-approved permission request instead.
2. Consider a minimal-data model: source, stable tenant/requisition identity, original URL, discovery timestamp, and only those title/location/employment-type signals that may be retained. No raw HTML, full-text description, credentials, cookies, or contact fields. Read additional details only if permitted, and prefer the original posting link for user review. This is a design proposal, not an approved data change.
3. Validate full-feed payload shape, expected count, all canonical detail hosts and tenant-specific paths, explicit empty versus malformed/blocked, duplicates by stable identity, and mixed or foreign location handling. Do not convert unknown details into a suitable match.
4. Replay the unchanged 70-posting benchmark and synthetic source/worker fixtures; retain honest incomplete coverage and no regression from current classification metrics. No live scans during code validation.
5. Measure capacity against the existing 3,600-second total scanner budget and 600-second notification reserve. Verify unchanged existing-source coverage and keep at least 20% scanner budget headroom. Do not increase concurrency, alter schedules, or relax cooldowns to admit more sources.
6. Keep candidate activation a separate reviewed change. Require explicit owner approval and green checks before production configuration is changed.
