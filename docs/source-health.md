# Local source-health snapshot

The Windows dashboard can optionally display sanitized scan aggregates from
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
   JSON in the desktop and mobile processes' environment. Refresh when new logs
   are available. This PR deliberately does not add an automated log download,
   alter launchers, access scan tables, or change credentials/delivery settings.

Only company names from the enabled configuration, statuses, UTC window times,
counts, and streaks reach the snapshot. A retry does not reset a completed source
in the same window. Three consecutive observed failures or successfully
completed empty windows emit a warning during snapshot generation. Deferred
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
