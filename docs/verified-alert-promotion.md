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

## Operator checklist for a bounded live pilot (requires approval)

1. The authorized mailbox adapter retrieves only subscribed LinkedIn job alerts.
   Verify provider identity with trusted mailbox-authentication metadata, never
   in-body headers. Hand v1 daily_text JSON to the existing importer on stdin.
   Dry-run first, then explicitly `--write --store /absolute/private/inbox.alerts.sqlite3`.
   Keep store in a private existing directory; never use the job database here.
2. Implement and approve an independent verifier for each pilot employer. Build
   the company-to-canonical-host map from approved official sources. Resolve the
   unique exact official requisition, tenant, active detail/title and destination;
   return None if unresolved. LinkedIn numeric alert IDs are not employer IDs.
   If a provider company label differs from the configured canonical employer
   (e.g. Marvell Technology vs Marvell), a trusted caller may supply an exact
   employer_aliases mapping to run_verified_alert_worker. A mapping must
   target an existing canonical employer in employer_hosts; it cannot shadow
   a canonical name or be inferred from the alert. No aliases are configured
   by default. A mapping alone is not proof of an official requisition.
3. Invoke a one-pass run_verified_alert_worker on the host/process with the
   existing scanner database writer (ScanStore) and approved Stage A profile,
   not the dashboard role or its credentials. Dashboard processes only read the
   existing jobs store as usual. Use a small bounded pilot below the input limit.
4. Approve the exact callers and deployment before enabling both required flags
   for the writer. Leave email delivery and scheduler unchanged; check one
   Relevant and one Needs Review result on both dashboards and repeat input to
   confirm no duplicate or outbox. Turn off promotion-to-stop writes. Do not
   infer that enabled, subscribed, staged, verified, and promoted mean the same.
5. This worker is a bounded pass with no cursor or automatic schedule. Do not
   schedule it blindly when more than its bounded number of leads are active;
   older leads can otherwise starve. No real Gmail collector, verified employer
   adapter, or live execution is supplied by this PR.

## Separate manual Workday URL workflow

Before any controlled write, identify the approved public employer posting
and verify the scope of the pilot. Run the workflow on main; the default
write=false validates only the URL (no network detail fetch or DB connection).
For a separately approved live run set write=true and enable both existing
Stage A and verified promotion switches. The workflow uses the existing scanner
database connection and reduced profile secrets internally. Never pass a mail
body, resume/profile, tracked URL, account token, or credential as an input.

This path accepts a single configured enabled official Workday tenant
posting, independently validates the requisition and canonical official detail,
extracts qualifications with the common role parser, and uses the normal
Stage A insert-only promotion. It changes neither regular scans nor email,
dashboard layout, grants or schemas. Supported companies are precisely the
enabled Workday entries in config/companies.yaml, not every alert subscriber.
A recorded Workday cooldown prevents even a detail request. A new 429 stops
after one request and prints the bounded retry delay; do not retry before it.
Unavailable, closed, ambiguous or incomplete detail stays staged rather than
triggering any browser fallback. Outcome logs contain no posting or profile.

The workflow does not authenticate Gmail or discover official links from
LinkedIn IDs. An operator or separately approved trusted adapter must provide
the exact untracked public official URL. Disable promotion to stop writes.
