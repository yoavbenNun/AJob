# Verified alert promotion boundary

Code only. No caller, schedule, Gmail access, database migration, dashboard route,
template, stylesheet, or mail delivery change is included. Both
AJOB_VERIFIED_ALERT_PROMOTION and AJOB_STAGE_A_DECISIONS must be 1 to execute;
leave them unchanged for this draft.

A separately approved trusted intake must authenticate a subscribed provider's
mail and normalize it as hints, then independently resolve a unique currently
open official requisition against the approved employer origin and ATS tenant.
A provider job ID, title alone, or a caller-provided URL is not proof. An
ambiguous, closed, incomplete, or unavailable result is not promotable. Construct
VerifiedEmployerPosting from the official evidence only; the typed contract is
not an authenticator. The verifier must normalize official identity to the same
canonical URL as the scanner, retaining real identity parameters but stripping
tracking; the promotion store cannot deduplicate arbitrary different aliases.
The bridge applies the existing Earnix alias guard where supported.

The bridge uses the existing Stage A taxonomy, schema, and scanner writer.
A canonical duplicate is a no-op, including for an Applied or dismissed job.
Only relevant and possible can be inserted. This does not queue alert mail,
rewrite prior job statuses, or add an employer to scanner coverage metrics.
Verify SQLite and a disposable PostgreSQL database before proposing any live
activation. Keep private mail, profile and credentials out of logs and Git.
