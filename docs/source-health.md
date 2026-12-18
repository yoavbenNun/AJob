# Local source-health snapshot

The Windows dashboard shows its source-health panel inside the existing source
control. It can optionally display sanitized scan aggregates from
existing AJob Actions output. The private iPhone dashboard shows only the
timestamped completed/expected line. Neither dashboard queries a database or
GitHub for this report. If no snapshot is supplied, both say coverage is
unavailable; the count of configured employers is never treated as coverage.

1. Save the **Reconcile windows and retry pending notifications** step logs
   for the relevant scheduled scan attempts. Supply files in oldest-first order,
   including retries. Keep original logs private; do not commit them.
2. From the checkout, build a snapshot into a separate local JSON file:

   ```powershell
   python -m scripts.build_source_health --output data/source-health.json scan-1.log scan-2.log scan-retry.log
   ```

3. Optionally set `AJOB_SOURCE_HEALTH_PATH` to the **absolute** path of that
   JSON in the desktop and mobile processes' environment.
4. For automatic refresh, supply that option to a scheduled scanner running
   where the same file is available. After a scan window successfully commits,
   the runner writes the counts already in memory to that file atomically. It
   adds no database reads. A reporting failure logs a warning and does not alter
   scan or email outcomes. The output refuses to overwrite an existing file
   that is not an AJob coverage snapshot.

GitHub-hosted scanner storage is not shared with a local Windows dashboard. No
transfer, login, launcher, schedule, or credential change is included here.
For that topology, use the supplied-log workflow until an aggregate-only
transport has been chosen and authorized. See [the optional PostgreSQL transport proposal](postgres-source-coverage-rollout.md) for that operator-only route.

Only company names from the enabled configuration, statuses, UTC window times,
counts, and streaks reach the snapshot. A retry does not reset a completed source
in the same window. Three consecutive observed failures or successfully
completed empty windows emit a warning during local or automatic snapshot generation. Deferred
sources and absent observations do not fabricate a failure or a zero.

Raw = discovered unique listings; passed = observed final detail-filter passes;
new saved = insertions during the displayed source attempt. Missing evidence is
shown as unavailable, not zero. Counts can be partial; the timestamp is the
scheduled window, not the time the dashboard was viewed. Coverage is available
only from the scanner's reported snapshot. Email separately reports verified
matches, possible matches and incomplete coverage; it does not promise that a
deferred source will be retried in the next run.

Run `python -m pytest -q tests/test_source_health.py tests/test_email_notifier.py`
for synthetic route rendering and email composition. No remote send, live store,
production dashboard, or physical iPhone is required.
