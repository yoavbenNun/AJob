# Stage A1: shared student-feed decisions

Off by default. Nothing in this change applies the SQL, activates the feature,
changes permissions, sends email or deploys a dashboard. Stage A is single-user
only. A future rollout must separately verify existing scanner and dashboard
table privileges, schema, and reader/writer versions before setting
`AJOB_STAGE_A_DECISIONS=1` on the three participants. The additive SQL does not
grant new access, change RLS, or read existing records. Rollback is to disable
the flag on all participants; the nullable columns can be left in place.

A verified initial scan discovery uses the scanner's existing, in-memory reduced
profile, then writes the classification and allowlisted reason code to its job
row and original outbox snapshot in one transaction. The job ID is the existing
primary key. No candidate attributes, rationale prose, or score are added to
shared storage. Older or unverified rows without a canonical pair remain in
discoveries; they are not automatically promoted from a local resume. The
desktop and iPhone use persisted classification, not a recomputed local CV
eligibility decision; manual overrides and lifecycle still take precedence.
The digest uses only new, untouched jobs from its frozen candidate batch, not
the total dashboard backlog; later manual status and already-delivered emails
are not rewritten. By design, rediscovery preserves the first decision and does
not backfill an absent one. Re-evaluation after public evidence or candidate
profile changes is deferred to a separately reviewed refresh policy; this PR
does not claim fresh parity after such changes. Enable only once the existing
reduced profile, which may omit facts such as graduation date, is available to
the scanner. Numeric scores are not required by the stored decision.

## Offline evidence (2026-12-18, noon Jerusalem)

Same fixed 70 postings, labels and fictional benchmark profile. The baseline
harness also freezes Jerusalem datetime (previously only date.today was frozen);
a replay showed this correction leaves the baseline values unchanged.

| Metric | Prior | Stage A |
|---|---:|---:|
| Filter recall, suitable passed relevance filter | 6/6 | 6/6 |
| Relevant Roles recall, suitable returned | 3/6 | 3/6 |
| Precision@10, suitable per ten slots | 3/10 | 3/10 |
| Suitable among actual returns | 3/4 | 3/4 |
| Borderline routed to Needs Review | 0/4 | 1/4 |
| Unsuitable routed to Needs Review | 0, no results | 0/1 |
| Foreign routed to Needs Review | 0, no results | 0/1 |

Run `python -m scripts.stage0_benchmark` and `python -m scripts.stage0_benchmark --stage-a`.
Benchmark results are for the decision function with the benchmark's fixed
fictional profile; digest ordering with no stored score versus benchmark's
diagnostic score ordering is not a claimed parity property. A true application
success or manual rejection rate is not measured. TestClient integration
exercises separate desktop and mobile routes, not physical iPhone or production.

The routed borderline is Algorithm Developer Student, with public technical
duties and incomplete study evidence. Junior Data Scientist has metadata only
and no student evidence. Software Engineering Student has a student title but
no verified substantive details. DirectX Intern Developer still lands in
Relevant Roles: the current matcher does not treat an alternative degree route
conditioned on relevant experience as a demonstrated conflict. This is an
unchanged false positive for later eligibility work, not a pass for PR1.
