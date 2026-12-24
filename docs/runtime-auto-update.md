# Desktop runtime updates

The installed shortcut keeps pointing to `.local-runtime/start_dashboard.ps1`.
Install copies of `scripts/update_dashboard_runtime.ps1` at that path and
`scripts/launch_published_dashboard.ps1` alongside it. Keep the existing
`runtime-version.json`, initial `code/` worktree and protected local configuration.
The installed scripts are a stable bootstrap and are not replaced by fetched code.

Each launch checks the exact public main SHA using the anonymous, fixed
`https://api.github.com/repos/yoavbenNun/AJob/` API. Both `ci.yml` and
`security.yml` must have completed successful push-to-main runs for that exact
SHA; the same approval is checked again after staging. No `gh` credential is
read. Private/unavailable repositories, network errors, rate limits, missing
checks and failed or pending checks retain the installed version.

Every newly activated release gets a separate permanent
`.local-runtime/environments/<sha>/` virtual environment. The base interpreter
comes from the original `.venv`, which is never updated in place. Preparation
uses wheels from PyPI with ordinary requirements only, checks dependency
consistency, records the exact requirements hash, and probes import, health and
home against synthetic local data. No migrations run. This is not a lockfile:
normal PyPI dependency resolution still applies on first preparation. Missing
compatible wheels and unsupported requirements retain the installed version. An
incomplete environment is not reused or deleted automatically; inspect it first,
confirm it is neither active nor retained as previous, then manually move it
aside before retrying.

A dedicated bare repository under `.local-runtime/repository.git` creates detached
`releases/<sha>` worktrees without touching development checkouts or refs. Dirty
active/candidate trees are not updated. A synthetic, cloud-free import/HTTP probe
precedes activation. Existing listeners are reused when no new release is approved.
A staged, approved candidate may replace only a verified published AJob server. Concurrent shortcut launches coalesce under a nonblocking mutex.

Start the candidate and check health, home and an existing job detail on port
8001 (when the database has a job). Only then atomically replace the version pointer, retaining
the previous SHA, code path and interpreter. Startup or publication failure starts the previous version.
The updater independently checks the listener's interpreter, Uvicorn command,
published code directory and health before publication or reuse; a coalesced
launcher exit alone is insufficient. Windows raw TCP states 0 and 2 identify
candidate owners only, never proof of a healthy AJob server.

Each listener check can use a fresh native Windows IP Helper socket-table snapshot
of both IPv4 and IPv6 (GetExtendedTcpTable with TCP_TABLE_OWNER_PID_ALL),
including wildcard bindings, and retains exactly the positive PID/raw state
0-or-2 candidate predicate. There is no cached ownership. A missing, malformed,
or unsupported snapshot falls back to the previous CIM enumeration; ambiguous
positive owners are passed through, never retried away. Only CIM's known
no-port result may prove empty; other enumeration errors fail closed. All
process/interpreter, creation-time, port recheck, health, home, job-detail,
backend, freshness, and approved-update checks remain required. Native helper
code is identical in both independently installed bootstrap scripts, with no
new executable or runtime dependency. The Windows synthetic fixture includes
IPv4/IPv6 wildcard and loopback listeners, distinct owners on one port,
PID-zero/duplicate/state predicates and fallback. Actual owner parity must
be evaluated as a time-varying observation: an empty CIM sample on the
serving port was followed by a matching positive sample; the native path
never treats its own empty sample as evidence that the port is free.

A failed startup
reaps only the verified processes created by that attempt before rollback.
Never prune old releases automatically. If the launcher is interrupted before
publication, the old pointer remains authoritative on the next launch.
If the active pointer itself cannot start, the recorded previous runtime is
started and verified before restoring its pointer. If both versions fail, neither
is marked healthy. Exited startup processes fail without waiting the full timeout.
Updater error categories and source line numbers are recorded in
`data/runtime-updater.log`; Python startup output remains in
`data/dashboard.stderr.log`. Credentials and command arguments are not logged.

Existing Python, working directory, databases, resumes and DPAPI credentials stay
in their original locations; only candidate Python libraries go under the new
release environment. No secrets enter Git arguments or release directories. A foreign or development server on port 8001 is never stopped by an update.

Run focused offline regressions with Windows PowerShell:
`powershell -NoProfile -File tests/test_runtime_updater.ps1`.
Also run `powershell -NoProfile -File tests/test_published_launcher.ps1`.
Also run `powershell -NoProfile -File tests/test_runtime_release_pair.ps1`.
All three run in the Windows launcher CI job. Their process/network fixtures never
contact the personal dashboard or require cloud credentials.
Validate a real shortcut launch and concurrent launch separately; no scan/mail is
needed. Bootstrap upgrades remain a deliberate local installation step.

## One-time bootstrap upgrade from the legacy launcher

1. Confirm the bootstrap files come from an independently verified exact public
   main commit with successful push runs of CI and Security, including the
   Windows launcher tests. Do not use a PR head or unreviewed file.
2. Prevent concurrent shortcut launches during installation. Back up the
   two current bootstrap scripts and `runtime-version.json` under a private
   local backup location. Leave the original release, `.venv`, configuration,
   credentials and database untouched. Do not save or export registry/token/
   credential contents. The existing listener can continue serving during this
   file-only installation.
3. Stage the new scripts in the same directory and atomically replace
   `.local-runtime/launch_published_dashboard.ps1` **first** (it still supports
   the old updater's arguments), then `.local-runtime/start_dashboard.ps1`
   (the copy of `scripts/update_dashboard_runtime.ps1`). Keep the shortcut and
   runtime pointer unchanged. If a replacement fails, restore the two scripts
   from backup before using the shortcut.
4. Launch the existing shortcut. Wait for preparation and confirm the
   published pointer, listening interpreter and code, `/health`, home and a
   representative job detail. If strict mode is intended for the desktop,
   verify `/health` reports the expected setting as well. No scanner or email
   test is necessary for desktop publication.
5. Use the new bootstrap's paired previous-version recovery if startup fails.
   Do not restore the old scripts alone once a new-environment pair is
   published: the old scripts cannot select it. A manual rollback must first
   restore the matching prior pointer while no update can run and then start
   and verify that prior runtime. Never delete prior releases or environments.

Verification completed on 2026-10-30: 34 offline assertions, including actual
synthetic Git worktree preparation; real approved-main preparation/import; actual
missing-candidate startup failure and fallback to the approved release. The live
release remained at SHA `8bc112091868376e31d90a1483b88efc8861a6be` because main
had no newer approved commit. This exercised release-directory activation without
claiming a newer product version was available.
Concurrent installed launches and the real desktop shortcut succeeded without
restarting the active server. Home and job detail returned 200 from the selected
release, and five existing local data/configuration files retained their hashes.
