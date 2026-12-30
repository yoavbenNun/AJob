# Goozali provider-only Needs Review decision gate

This is code-only, pure and has no production caller in this change. It does not
fetch Goozali or employer pages, write jobs or modify the schema, send messages,
alter schedules, or read/upload resumes. The caller supplies a locally available
ResumeProfile and the normalized adapter hint.

Use decide_provider_review(job, profile, evidence,
resolve_identity=trusted_provider_job_identity) with the curated internal
provider_job_identity registry. The gate calls that resolver on the original
provider company's URL, checks the exact canonical employer/requisition-bound URL,
and requires the normalized title, city, description and requirements to match the
provider evidence. Do not create the identity receipt from raw provider claims.
A known URL identity still does not prove the employer page is open or its
requirements current.

The only positive outcome is (possible, confirm_study_evidence), already allowed
by the Stage A constraint. It requires a specific computing student/intern title,
the existing canonical classifier's relevant or genuine possible result, a
documented student profile, a known non-Jerusalem Israeli city, no contradictory
location/experience/student/full-time evidence, and non-member-posted provider
evidence. Unknown, mixed/adversarial location labels, country-only or unrestricted
remote claims remain held; no new geography or scoring rule enters existing Stage A.
A strong canonical title-only student listing can remain possible; an AI Engineer
Intern title alone is insufficient without genuine computing student evidence.

The integration must separately verify the user-authorized provider scope, require
the feature and Stage A flags on, persist source=goozali-provider-unverified and
is_relevant=False with exactly the positive gate pair, preserve any existing job,
and never create an email/outbox entry just for provider-only discovery. Do not use
the generic scanner's discovery method for these rows. Generic Stage A decide()
and stored() fail closed for this exact unverified marker rather than labeling
it verified. The shared reason is “Goozali listing; confirm employer details and
student eligibility.” The verified first-party adapter path remains separate and
uses its own attribution marker. All added fixtures are synthetic; the existing benchmark is an offline snapshot.
