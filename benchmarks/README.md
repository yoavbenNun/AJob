# Stage 0: offline filter/ranker benchmark

From the repository root, use the project virtual environment and run:

```powershell
python -m scripts.stage0_benchmark
```

The default command reads only the tracked JSON snapshot. It does not open the
database, read a candidate's resume, start a scanner, or use the network. The
profile in the evaluator is fictional and the eligibility date is pinned to
the snapshot date. Job records contain public employer URLs and listing
metadata, or concise paraphrases of public details. Some vacancies may no
longer be live. No contact, application, or user history is included.

## What the numbers mean

- **Filter recall** is the suitable set retained by the current relevance
  filter, without applying the later geography and eligibility gates.
- **Recall** is the suitable set reaching Relevant Roles after those gates.
- **Precision@10** uses a fixed denominator of ten; empty slots are not
  counted as hits. The output also reports the actual number returned. On this
  baseline, three of four returned results are suitable.
- **Borderline routing** is the share of borderline labels reaching Needs
  Review instead of Relevant Roles or exclusion.
- **Manual rejection from Relevant Roles** is unavailable: the public corpus
  has neither user actions nor an exposure denominator. It is not zero.

## Snapshot and limitations

This convenience sample contains 70 distinct employer postings: 6 suitable,
4 borderline and 60 unsuitable. The labels were assigned from metadata or
public requirements and reflect a fictional Israel-based computing student,
not a decision for a specific person. It includes obvious negatives on
purpose, so it is imbalanced and is not a representative market sample.
Borderline means a meaningful qualification or student status remains
uncertain in the evidence captured. A metadata-only row deliberately leaves
the description and requirements empty; missing details are not evidence
that the employer omitted the requirements.

This is a deterministic regression baseline, not production performance:
it gives the engine already found postings, uses summarized rather than raw
advert text, and does not test discovery coverage, crawling, freshness, or
real applicant outcomes. The rank order is current match score with URL as a
stable tie-break for a benchmark that has no database IDs. Review new
candidate snapshots before adding them and record any evidence changes.

## Local dismissal reasons

The Windows card and private iPhone card use different reason menus. Each
button performs one dismissal with one of six fixed reasons; dismissal without
a reason remains available. The selected reason is recorded only after the
status update succeeds. The two local dashboards share an ignored SQLite file,
`data/dismissal_reasons.db`, alongside their existing triage data. It is created
lazily. The store keeps a local job ID, surface, enumerated reason, and timestamp
for each event. It stores no posting text, candidate details or free text, and
is never read by the default offline benchmark or sent to the cloud.

Undo restores job status as before and does not erase the historical reason
event. If the separate local reason write fails, the dashboard says the job
was dismissed but the reason could not be saved. Reason events alone do not
establish how many jobs were exposed in Relevant Roles, so that rate remains
unavailable until a separately valid denominator exists.
