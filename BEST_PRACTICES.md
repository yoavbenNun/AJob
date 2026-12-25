# Project Best Practices

- Pass PostgreSQL connection URIs explicitly to clients, not via PGDATABASE.
  Use BEGIN READ ONLY for inventory checks rather than assuming session-pooler
  support for PGOPTIONS. Verify dump/restore commands on disposable PG17.

- Backup inventory checks must distinguish mandatory storage from optional
  migrations; schema-wide dumps must still include optional tables when present.

- An encrypted backup still needs completeness checks: require the AJob table
  inventory, let inaccessible/RLS-filtered dumps fail, and certify recovery only
  after an error-free isolated restore. Never retain plaintext dump artifacts.

- Treat a backslash between adjacent bachelor and master degree labels as a
  source-specific alternative; unrelated path separators cannot change a
  mandatory postgraduate requirement.

- A low technical match score is not an eligibility decision. A mandatory
  previous-employment requirement excludes a posting from the student feed,
  even if a profile is unavailable to the dashboard; retain all discoveries.

- Google search context travels in detail URLs. Union bounded discovery
  searches by the numeric posting ID and reuse stored URL aliases without
  treating the search filters as evidence of employer level or eligibility.
- Treat page creation and cleanup as fallible parts of each Google query;
  either failure must preserve already collected listings and mark coverage incomplete.
  Preserve the first query diagnostic when a later query also fails.

- Provider career-level labels must be verified in the posting's structured
  header and checked against mandatory requirements before overriding title
  heuristics; missing detail must not alter an existing job's classification.
- Unranked scan emails describe roles for review, not personal matches; retry
  already-frozen notification batches without rewriting their history.

- Apple Israel listing cards have separate title and location fields plus
  duplicate detail links. Read the title anchor inside its card and retain
  the office suffix in the role ID when combining bounded search results.
- Apple detail assets can stall DOMContentLoaded after the posting is usable.
  Wait for navigation commit and verify the role number, heading and populated
  detail sections within the original timeout before replacing listing evidence.
- Validate posting ownership against the entire Apple snapshot that will be
  stored. A second role marker can occur within prose or span DOM nodes; reject
  ambiguous snapshots instead of truncating them and treating them as verified.
- A listing snippet is not verified detail. Carry enrichment validity through
  the worker event and SQL upsert; do not infer it from nonempty text.
- Apple serves verified posting fields in an exact route bootstrap even before
  rendering the body. Decode as JSON without executing it; bind the public URL,
  locale, heading, role number and populated required sections. Keep DOM validation
  as a fallback, and never count a generic loading shell as coverage.
- Apple timeout diagnostics must identify the posting and phase without logging
  URLs or exception messages. A content-verification timeout establishes no
  specific failed DOM invariant; do not infer closure or relax validation from it.

- Historical relevance recovery must compare the reviewed source snapshot and
  lifecycle status before writing. Relevance is not personal eligibility, and
  existing pending notification records remain independent of recovery.
- PostgreSQL URI query options can override the database or host; bind approvals
  to the effective target or reject overriding and ambiguous connection options.

- Amazon's Israel search treats software student, software intern, and data
  engineer intern differently. Keep bounded queries, deduplicate by requisition
  ID, and reuse stored URLs before persistence to preserve status and mail history.
  Confirm a facet affects the JSON response before relying on it; the web UI's
  Student Programs parameter alone may return unfiltered JSON.
  The old job detail URL can redirect to AtoZ; the same official search JSON
  supplies distinct full description, basic and preferred qualification fields.
  Bind those fields to the validated requisition and country. Never substitute
  description_short or mark a generic redirect/loading shell as verified detail;
  missing full fields remain incomplete coverage.

- Workday HTML cleanup can remove list markers and blank lines; test role previews
  against the stored plain text, and keep adjacent restrictions with their duties.
- Validate and preserve the entire responsibility list; blank lines do not end
  it, and restrictions can govern non-adjacent duties. Use visual expansion
  rather than selecting a subset to meet a display limit.
- A restriction keyword alone does not identify a duty qualifier: candidate
  requirements and marketing can contain the same words. Fail closed when its
  relationship to the responsibilities is ambiguous.

- Cloud dashboard sessions and login budgets must survive worker restarts in a
  private persistent store. Authenticate before serving private routes; never
  expose the loopback app as an internet entry point or trust identity headers.
- A SQL login's job-table grants do not prove isolation on managed Supabase.
  Inspect effective PUBLIC pg_net privileges too; block cloud startup on network
  queue/function access. Never revoke managed extension grants as a diagnostic.
- Map private notes/undo migrations by canonical job URL, not coincidental local
  IDs. Abort conflicts/orphans, retain backups, and commit cloud dismissal status
  plus undo metadata in one locked transaction. Keep cloud migrations manual.
- Before migrating local notes, identify the dashboard's authoritative jobs
  backend. A stale SQLite file can reuse PostgreSQL numeric IDs for unrelated
  postings; use a reviewed snapshot from the actual backend and reject ambiguity.

This file records durable lessons discovered while building AJob. Read it before
making changes and update it when a new failure mode or
reusable lesson appears.

- Captured Lever headers can join a location directly to a department name;
  recognize only a structurally verified posting header, never a city mentioned
  in general prose. Keep missing graduation or completed-semester evidence
  reviewable rather than assuming eligibility.
  Mobileye Algorithms student headers use both Hybrid and On-Site. Retain the
  explicit country, bounded header position and adjacent apply control checks.

- Test mobile note editing against visualViewport changes as well as layout
  resizes; virtual keyboards and pinch zoom can otherwise hide the editor.
  Use synthetic data and distinguish WebKit engine tests from physical Safari.
- DATABASE_URL only moves job storage. Before hosting, persist dashboard-only
  SQLite notes/undo explicitly and add authenticated sessions; loopback Host and
  CSRF protections do not establish a user's identity or make public access safe.

- An empty retired Workday tenant does not establish employer coverage. Verify
  the current official portal and stable posting identity; keep academic
  prerequisites separate when repairing discovery, even for software internships.

- Repeated job links can be labeled “...Read more”. Normalize exact navigation
  labels before selecting a title; they must not overwrite a descriptive heading
  or the stable URL-slug fallback and cause a false preliminary rejection.

- Explicit code-development duties can establish software work for algorithm or
  systems student titles. Keep this evidence in responsibilities, not preferred
  qualifications or negated duties; preserve separate candidate eligibility.

- A successful empty ATS feed does not prove career-site coverage. Verify the
  employer's current listing links after recruiting migrations, and distinguish
  observed rejection decisions from filtering stages that were not evaluated.

- List and detail match views must use the same active resume revision and job
  evidence. Key presentation caches by both, never by job ID alone; test score
  reuse and invalidation when either source changes.

- Guard programmatic pytest runners with `if __name__ == '__main__'` on Windows;
  spawned test workers must not recursively start another complete pytest run.

## Environment and verification

- If a dashboard request fails inside framework telemetry before a route runs,
  compare resolved dependency versions with the last green build. Match runtime
  and CI constraints, and verify a real route rather than skipping UI tests.

- Playwright's bundled Node must start before --with-deps can install browser
  libraries. Bootstrap its loader prerequisites (such as libatomic1 on slim
  Debian) before invoking the CLI; retain actual browser installation and smoke
  tests rather than downgrading or skipping them to hide a loader failure.

- Put an explicit synthetic-fixture explanation/allowlist marker on each
  fingerprint line before committing audit exceptions. History scanning cannot
  be fixed just by annotating the latest file; keep any historical exception
  limited to exact path, detector type and known public-example fingerprint.

- Test updater preparation in the actual desktop PowerShell context. Interactive
  tooling can preload Get-FileHash while a shortcut cannot discover it; import
  the shell's own Utility module explicitly before checking dependency hashes.
  Cover unavailable module auto-loading in an isolated child-shell regression.

- Windows TCP enumeration can report a serving socket with raw state 0 rather
  than Listen (2). Treat both as candidates, retain interpreter/code-directory
  ownership and HTTP readiness checks, and test startup failure and fallback
  without accessing the live port or private data. A launcher exit code alone
  must never approve a release or a reused server.
- PowerShell regression scripts that assert an expected failing native child
  must return success explicitly after all assertions pass; otherwise Actions
  can inherit that child's LASTEXITCODE and mark passing tests as failed.

- In Windows PowerShell, pass `[NullString]::Value` rather than `$null` as the
  backup filename to `File.Replace`; otherwise atomic runtime publication can
  fail with an illegal-path error. Publish only after readiness, retain the old
  runtime, and never update the shared Python environment during activation.
- Detached Windows servers can retain inherited output pipe handles after the
  launcher exits. Bound command output reads, use verified readiness rather than
  EOF for launch completion, and independently verify the serving code directory
  before publishing a runtime pointer.

- Do not assume `python` is globally available. Use the project `.venv` after
  setup, and locate the workspace runtime when bootstrapping it.
- Installing the Playwright Python package does not install browser binaries. Run
  `playwright install chromium` and verify the executable can launch.
- A timed-out Playwright installation may leave registered but incomplete browser
  directories. Confirm installation by launching Chromium, not only by listing it.
- Keep generated SQLite databases, virtual environments, caches, and bytecode out
  of Git.
- In PowerShell conditions, wrap cmdlet calls such as `Test-Path` in parentheses
  before combining them with `-and` or `-or`; otherwise the operator may be parsed
  as a cmdlet parameter.
- A Windows dashboard launcher should use the project virtual environment by
  absolute path and probe the local URL before starting Uvicorn. This avoids
  duplicate servers and port conflicts when the shortcut is clicked twice.
- A dashboard launcher should identify the current app through a stable health
  endpoint and exercise a representative detail route, not only the home page.
  Serialize concurrent launches and stop an unhealthy listener only when its PID
  was recorded by the launcher; never kill an unrelated process sharing the port.
- Include the app startup time in health and compare it with the dashboard source
  files, including JavaScript, in the Windows launcher. A healthy process can still
  serve stale templates or assets after an update; restart it only when the tracked
  AJob PID is behind.
- When a local launcher selects a configured storage backend, report that backend
  from the health endpoint and include it in readiness checks. Otherwise a healthy
  server can keep serving from the wrong database after configuration changes.
- A desktop double-click can create two launcher processes. Coalesce concurrent
  invocations with a non-blocking mutex and hold it briefly after opening the URL;
  a waiting mutex only serializes duplicate browser opens.
- Version local static asset URLs when shipping visible CSS changes. A reused
  browser tab can otherwise keep stale styling even after the server restarts.
- Keep non-ASCII local paths in a UTF-8 ignored settings file instead of shortcut
  arguments; Windows shortcut automation can silently corrupt Unicode arguments.

## Agent workflow and context

- Define observable success criteria before non-trivial changes and stop when they
  are met. Do not add speculative architecture for later phases.
- Keep changes surgical and avoid unrelated refactors or formatting churn.
- Load context progressively: start with applicable instructions and directly
  relevant files, then expand based on evidence.
- Preserve context headroom for validation and failures by bounding searches, file
  reads, logs, and test output.
- Use Caveman only as an opt-in terse response skill. Do not use its proxy in this
  project unless it is separately approved and benchmarked.
- Do not stack LeanCTX, Headroom, or other context-transforming proxies without an
  isolated comparison of correctness, privacy, reversibility, and actual savings.

## Career-site scraping

- A SuccessFactors sitemap is discovery metadata, not a current-open/closure
  snapshot or a posting-date source. Cross-check the active paginated search,
  match numeric posting identity and scoped detail fields, and ignore nested CSS.
  An advertised RSS link can still be disallowed by robots.txt; use allowed public
  listings instead. Check cooperative deadlines during streamed bodies and before
  returning success; the parent source worker owns the hard termination bound.

- Career-site URL structures and rendered markup change. Keep job URL patterns in
  configuration and verify them against live rendered links before relying on them.
- Allowlist job-link hosts per company, including explicit external ATS hosts.
  Matching a URL path alone is not enough to make an external link safe to fetch.
- Some valid job anchors have no visible text. Use a deterministic URL-slug title
  fallback, while preferring rendered titles when available.
- ATS listings can link to the same job from both its title and a generic `Apply`
  button. Deduplicate by URL while retaining the most descriptive anchor text;
  first-link-wins can silently discard the real title.
- Do not treat navigation labels such as "Learn more" or "Apply now" as locations.
  Store `Not specified` when location evidence is unreliable.
- Isolate failures per company so one slow, changed, or blocked site does not abort
  the entire scan.
- Bound pagination and page timeouts. Deduplicate jobs by canonical URL across pages.
- Canonicalize query parameter ordering and encoding before deduplication. `%20`
  and `+` can represent the same query value and must not create duplicate jobs.
- Confirm that listing content actually changed after clicking a pagination control;
  a visible or enabled next button does not prove navigation succeeded.
- Career sites may use plain `.pagination a.next` links without accessibility
  labels. Test real DOM pagination and ignore disabled links. Verify country
  filters from actual results: a location-looking query parameter may be ignored.
- When an acquired company's recruiting moves to its parent, represent the shared
  coverage explicitly and scan that board once instead of duplicating listings.
- Do not claim a source is supported when its page exposes no usable job data.
  Disable it explicitly and document the need for a dedicated adapter.
- Workday search landing pages can render no job anchors even when individual
  job-detail URLs are public. Verify rendered listing anchors before enabling a
  Workday source; otherwise keep it disabled pending a dedicated adapter.
- Workday employers use different early-career labels. Search a small bounded set
  of student, intern, junior, and graduate software phrases and deduplicate by URL;
  one deep `student software` query misses legitimate entry-level roles.
- Keep exactly one configuration entry per company. A later duplicate silently
  wins in name-indexed views and can make a verified source appear disabled.

## Relevance filtering

- A software-duty phrase in a generic student description is not positive evidence
  when that duty is explicitly negated. Test negative duties together with genuine
  positive contrasts and unrelated negation to avoid trading false positives for
  false negatives; keep qualification-only evidence separate from responsibilities.

- Separate cheap title-based prefiltering from final classification based on full
  job details. This avoids opening clearly irrelevant roles without assuming every
  unlevelled software title is junior.
- Every relevance decision must have a human-readable reason.
- Match classification terms on word or phrase boundaries. Raw substring checks can
  confuse words such as `internally` with `intern` or `leadership` with `lead`.
- Require positive early-career evidence and reject clear seniority markers.
- Test both false negatives and false positives, especially titles where words such
  as "developer" describe a program or audience rather than the job itself.
- Boundary-aware matching still requires explicit common inflections. Test plural
  program titles such as `Internships`; a singular `internship` rule will not match
  them by design.
- Do not treat prose such as "mentor junior team members" as evidence that the
  role itself is junior. Detail-page early-career markers need candidate context.
- Hardware employers and accepted Electrical/Computer Engineering degrees do not
  establish a hardware role: classify responsibilities separately from candidate
  degree eligibility. Reject explicit RTL/ASIC/physical-design roles even when
  their tooling includes Python; inspect generic student titles for actual
  software-development responsibilities before accepting them.
- Candidate-context language such as "currently pursuing a degree" is reliable
  early-career evidence; a bare "pursuing" in company prose is not. Keep degree
  eligibility wording such as "related technical field" open to related majors.

## Data safety

- A dashboard database role needs job read access and lifecycle-status updates,
  not schema ownership. Verify required columns without DDL at dashboard startup;
  keep PostgreSQL schema migrations in the scanner's privileged initialization.
- Use idempotent URL-based upserts for discovered jobs.
- Never delete or rewrite an existing jobs database merely because filtering rules
  changed. Introduce an explicit migration or relevance state when needed.
- Treat legacy rows as relevance-unknown during schema migration. Do not silently
  rank old unfiltered discoveries as approved job matches.
- Resume changes and application submission must always require human approval.
- Treat resume-change approval and application submission as separate consent
  events. A generated resume never authorizes sending an external application;
  show the complete form and require a final submission approval.
- Application-package approval must be short-lived and single-use. Recompute its
  fingerprint from the current stored job and current resume file hashes before
  persistence; never trust paths, profile fields, or hashes posted back by the browser.
- Enumerate application files server-side and expose only opaque pair identifiers in
  forms. Re-enumerate on submission so stale, forged, nested, or symlink-escaped paths
  never become trusted merely because the browser posted them.
- Never trust proposed resume text or scores posted by the browser. Recompute the
  proposal from the stored job and allowed local resume, and accept only stable
  server-known change IDs.
- Preflight every requested output and publish a DOCX/PDF pair from temporary
  files only after both pass structural verification. A partial export must not
  look like a completed application artifact.
- Local-only web interfaces still need CSRF protection. Never place resume paths
  in query strings, and restrict dashboard file access to an explicit directory.
- Every job-detail response must rebuild the application and outreach workspace
  context. POST responses that render the page directly must not silently disable
  unrelated sections by omitting their template state.
- Storage adapters must agree on canonical URL identity. Legacy canonicalization
  may update unambiguous rows, but duplicate conflicts require a manual merge and
  must never be silently deleted.
- Keep match scoring deterministic and explainable before adding an LLM. Every
  point should map to visible resume/job evidence.
- Do not present formatting or reordering suggestions as score improvements.
  Show that the score stays unchanged and explain that only accurate new resume
  evidence, followed by a fresh match, can change it.
- Do not award fit points merely because a resume section exists. Experience and
  project points require explicit evidence tied to recognized job skills.
- Never turn a missing skill into a resume claim. Suggest learning it or adding it
  only when the user can support it truthfully.
- Resume uploads must be size-bounded, structurally validated, written through a
  same-directory temporary file, and published under a server-generated name.
  Preserve prior versions and never expose configured filesystem paths in HTML.
- Do not include raw resume text or contact details in match output or logs.
- Keep resume matching independent of storage and network services so the same
  domain service can run locally, in a container, or behind a future API.
- Validate parsing against the rendered resume, not extracted text alone. Styled
  PDF text can split a person's name or heading into separate extraction lines.
- PDF text extraction does not preserve hyperlink annotations. Extract and carry
  explicit LinkedIn, portfolio, and project URLs separately so regenerated resumes
  do not silently replace useful links with dead labels.
- Calibrate the canonical skill dictionary with real resume vocabulary, but keep
  aliases boundary-aware to avoid substring false positives.
- Treat hard eligibility requirements separately from fit score. A strong skill
  overlap must not rank a PhD-only role above an eligible bachelor's-level role.
- A degree being pursued is not an awarded degree. Interpret qualifications in
  context, including completion, preferred requirements and student alternatives.
  Keep ambiguous eligibility reviewable and visible separately in dashboard/mail;
  never delete discoveries or change application status when matching rules change.
- Enforce a degree-field mismatch only for explicit closed hard requirements and
  recognized candidate majors. Wording such as "related field" or "equivalent"
  must remain eligible for human review instead of causing a false rejection.
- The default "relevant" dashboard must combine role classification, active
  resume eligibility, and a meaningful resume-match score; keep an explicit
  all-discoveries view for lower-fit and education-ineligible jobs. When resume
  matches are available, retain their scores while sorting by application status
  (Applied, New, Reviewed, others), then insertion ID descending. `discovered_at`
  is refreshed by upserts and must not determine discovery order. Isolate
  match failures per posting so one malformed job cannot disable the filter.
- Classify job geography independently of routing. A confirmed Israeli location
  stays eligible at any driving distance and during routing outages. Keep unknown
  locations reviewable, and do not replay historical notifications after a policy change.
- Keep foreign discoveries in storage for auditability, but default the dashboard
  to explicit Israel and safe-remote locations. Provide an opt-in all-locations
  view instead of deleting historical rows.
- Driving estimates must name their routing source and limitations. Do not present
  an OSRM estimate as live-traffic travel time.
- Extract a candidate location only from an explicit resume-header location line.
  Do not persist the home location, coordinates, or route details in the jobs DB.
- Detail pages can contain a reliable location even when listing cards do not.
  Prefer explicit accessibility markers such as `place` over guessing from prose.
- Career pages often leak navigation labels and duplicate headings into captured
  descriptions. Remove only exact, known page-chrome lines for display, preserve
  every factual job line, and test that cleanup never rewrites stored source text.

## Notifications and scheduled runs

- Persist a completed/expected source count per scheduled slot from distinct
  enabled sources with full metrics across its attempts. Deferred sources do not
  count as complete. A frozen one-per-slot email is a snapshot; label incomplete
  coverage next to the match total and never rewrite sent mail after a scan retry.

- A report may contain aged FINAL_FAILURE warnings alongside fresh operational
  failures. Identify which rows actually affect the exit before blaming history.
  SMTP acceptance, a verified Actions failure receipt and inbox delivery are
  distinct facts. Optional RLS tables require runtime-role policy checks as well
  as table grants before activation.

- A pending alert row written before exit is not proof of a GitHub failure.
  Suppress duplicates only after verifying the exact prior workflow attempt and
  business-step failure. Preserve the current pending observation even if receipt
  verification fails, so cancelled/deleted attempts cannot pin alerts forever.
  Keep window outcomes immutable and gate optional schema/activation separately.
- In receipt-based alert reporting, age is not acknowledgement: even an aged
  scan-only incident needs verified reporting evidence before suppression.
  Keep legacy strict health-check aging separate from that opt-in guarantee.

- Pass an explicit `ssl.create_default_context()` to SMTP STARTTLS before login;
  encryption without certificate and hostname validation does not authenticate
  the server. Keep plaintext SMTP restricted to loopback development servers.
- Loopback binding alone is not a browser trust boundary. Allowlist local Host
  values, reject cross-origin mutations, keep CSRF checks, and deny framing.
  Exercise these protections without calling real recipient or mail services.
- Portfolio screenshots must use disposable synthetic stores and resumes, remove
  cloud configuration before importing the default app, and block external browser
  traffic. Never capture the personal dashboard as a shortcut to demo assets.
- Test the secret scanner against ordinary source and a synthetic token before
  scanning history. detect-secrets' eager string API differs from its file API;
  use normal file scanning and bound redacted findings to avoid unusable output.
- When running pytest from an isolated temporary working directory, set explicit
  project root/confcutdir boundaries and copy required public config fixtures.
  Otherwise parent discovery can stall and relative fixture paths fail even when
  the code is correct; never solve isolation by connecting tests to real cloud data.

- Keep SMTP settings exclusively in environment variables or secret stores; do not
  place credentials in YAML, source code, images, or test fixtures that resemble
  real credentials.
- Store Windows-only local service credentials with current-user DPAPI encryption,
  exclude the encrypted file from Git, and decrypt only into the launched process
  environment. Do not place secrets in launcher command-line arguments.
- When launching Windows PowerShell from PowerShell 7, import its Security module
  from its own PSHOME explicitly; inherited module paths can break DPAPI cmdlets.
  Validate Supabase TLS with its official database CA and verify-full, rather
  than disabling certificate verification when the system trust store rejects it.
- Make notification delivery explicit and test SMTP interactions with injected
  clients. A scheduled GitHub-hosted runner has ephemeral local storage, so it
  cannot reliably determine which jobs are new without a persistent store.
- A cloud workflow whose purpose includes email must fail visibly when any SMTP
  secret is missing. Do not silently fall back to a successful no-email scan.
- Cloud matching should use a privacy-reduced profile containing only location,
  canonical skills, section-level skill evidence, and education level. Never put
  contact details or raw resume prose in repository files or workflow logs.
- GitHub Actions cron expressions are evaluated in UTC and do not follow Israel
  daylight-saving transitions. For fixed Israel local scan times, schedule both
  possible UTC offsets as distinct cron entries and gate using the intended
  `github.event.schedule` slot, not the runner's actual start hour. Otherwise a
  delayed GitHub runner can skip every expensive step while reporting success.
  Manual dispatch must bypass that gate. GitHub may still delay starts, so do not
  represent this as a hard real-time guarantee.
- Avoid scheduling GitHub Actions at minute zero. Hosted cron load can delay or
  drop top-of-hour runs; use a non-zero minute and verify actual run creation,
  not merely that the workflow is active.
- Give each scheduled notification a stable local-time slot stored in the
  persistent database. Retry from a second cron and atomically claim the slot so
  a successful primary run turns the retry into a no-op. Treat SMTP delivery as
  at-least-once: a network failure after server acceptance can still duplicate a
  message, so never promise mathematically exact-once email.
- Treat hosted-runner deprecation annotations as maintenance work even when a run
  succeeds. Keep first-party actions on a runtime-supported major version.
- When a local settings form updates a hosted secret, pass the secret value over
  standard input rather than process arguments so it does not appear in command
  history or process listings. Preserve the old value when validation or the
  remote update fails.

## Job detail presentation

- Test extractive role summaries against narrative prose, lowercase sentences,
  long duties and action-only fragments. Do not identify essential scope from a
  keyword list: preserve every content sentence or use the fallback. A short
  overview requires 2–3 complete source sentences with meaningful duties; longer
  passages need semantic rewriting that the deterministic renderer cannot prove.

- Condensed job summaries must stay source-faithful, preserve short technical and
  eligibility facts, and keep the complete captured source available behind an
  explicit disclosure. Never trade a hard requirement for cleaner typography.

## Career platform adapters

- Earnix embeds its complete search cards in hidden markup. Verify their unique
  count against the advertised total, retain explicit card locations, and bind
  scoped description/requirements to the canonical URL, title and Comeet ID.
  A coded-test duty in an existing Python framework can establish software work;
  separate manual testing and qualification-only language cannot establish it.

- A healthy empty retired ATS can hide an employer's recruiting migration.
  Follow the employer's current official careers links to verify the replacement;
  preserve old rows/statuses and do not infer closure or cross-ATS identity matches.
- Workday can return full later pages with total=0. Fall back to page length,
  retain explicit pagination caps, and distinguish raw cross-query counts from
  unique postings. Cached search hits do not establish currently open vacancies.

- JSON decoding errors alone cannot establish an ATS outage or blocking. Keep
  bounded, allowlisted HTTP status/media-type/body-category diagnostics, never raw
  responses or URLs. Diagnostic reads must preserve known 403/429 failures even
  when the error body times out, and must not trigger bypasses or closure evidence.

- Workday listing pages may expose no useful rendered anchors while their public
  careers JSON endpoint remains available. Keep that API handling in a dedicated
  adapter and validate the tenant, site, returned paths, and allowed host.
- A search-engine result is evidence that a job detail page exists, not proof that
  the configured listing can enumerate it. Keep sources disabled until the actual
  listing path or official feed is verified end to end.
- Require a persistent `DATABASE_URL` for scheduled cloud scans; do not silently
  fall back to runner-local SQLite. GitHub Actions scheduled cron is UTC and does
  not support a per-schedule timezone field, so document daylight-saving effects.
- Do not make automatic PostgreSQL migrations delete or merge existing job rows.
  URL normalization must preserve user-managed lifecycle status and audit history.
- Show configured scan coverage from the same company configuration used by the
  scanner. Do not infer the source list from stored jobs: an enabled company with
  zero discoveries still runs, while paused companies must be labeled separately.
- Keep disclosure popovers in their owning `<details>` subtree so the summary and
  panel stay semantically associated. Use the Popover API for top-layer display,
  synchronize light-dismiss back to `details.open`, and keep an outside-click
  fallback for browsers without Popover API support.

## Professional outreach

- Public people data is not automatic reuse permission. Keep reviewed provenance,
  company/job scope and verification age separate from syntactic URL checks;
  never equate synthetic UI screenshots with real discovery coverage. Keep
  contact queries/drafts local and do not load remote avatar tracking URLs.
- When local private assets live under a copied source directory, exclude them
  from Docker context as well as Git. Test the effective ignore policy for every
  Dockerfile, including any Dockerfile-specific override.

- Legacy outreach labels and generic company matches are not profile
  verification. Show cards only when trusted evidence ties a normalized
  LinkedIn person URL to the specific job, team, or hiring company. Keep
  unverified contacts and approved drafts intact without displaying them.

- Do not scrape LinkedIn, automate logged-in browsing, or send connection requests
  and messages. Accept user-supplied public profile URLs and keep sending manual.
- Store outreach contacts separately from scheduled cloud job data. Minimize
  personal data, strip tracking query parameters, and never fetch profile URLs.
- Treat draft approval and actual sending as separate consent events. Recompute
  drafts from server-known job/contact facts and bind approval to a short-lived
  fingerprint so stale previews cannot be approved.
- Treat edited outreach text as user-authored. Validate its type and length,
  require explicit approval of the exact text, preserve that approved snapshot,
  and store copied/sent/replied events separately without inferring delivery.
- Search shortcuts may construct public search-engine URLs but must never fetch,
  parse, or enrich profile results. Opening a result and selecting a contact stays
  under the user's control.
- Add a `.dockerignore` before building locally; build context can otherwise carry
  resumes, databases, environment files, and repository history even when the
  Dockerfile does not copy those paths into the final image.
- Reject missing or oversized upload request lengths before multipart parsing, and
  validate that upload directories are real descendants rather than links or
  junctions before writing sensitive resume files.

# Cloud schedule retries

- pg_net's pending request table can expose Authorization headers through
  platform-owned PUBLIC grants that project postgres cannot revoke. For requests
  carrying reusable credentials, use Supabase's synchronous `http` extension or
  move dispatch outside the database; never rely on a successful-looking REVOKE.
  Verify the installed extension's API with a real request: Supabase may lack
  newer upstream helpers such as `http_headers`; typed header arrays work.

- Independent dispatchers must pass the same canonical Israel delivery-slot key
  as GitHub cron, validated before scanning. A blank manual dispatch intentionally
  bypasses scheduled deduplication; never use it for automated retries. Keep the
  dispatcher credential restricted to repository Actions write access in Vault.

- GitHub cron can be delayed or dropped. Use the existing independent pg_cron
  watchdog and durable DB windows to select current work. Keep only one pending
  GitHub wake-up; do not queue every retry with `queue: max`. Coalescing wake-ups
  is safe only when the DB, rather than an individual event, owns pending work.
- Scan and mail retries are separate. Bound attempts/backoff; expire/fence leases.
  Protect scan claiming with a short transaction lock, not a session lock held
  for the whole scan: an expired but connected owner must not block later windows.

## Durable scan notification boundaries

- Commit each discovery and its outbox row atomically. Scan completion and SMTP
  acceptance are separate states. An interrupted DATA exchange is uncertain;
  never expire that state back to pending. Use frozen messages and reconcile it.
- Bound whole source workers, not just individual HTTP calls. Only the parent
  writes DB state, so killing a stuck browser cannot strand discoveries in memory.
- Session advisory locks require a session pooler or direct PostgreSQL connection;
  transaction pooling cannot safely provide this scanner ownership guarantee.

- Freeze batch membership atomically at preparation, including an empty batch.
  Freezing only the rendered message allows a concurrent retry to attach unseen
  jobs while another sender renders, silently consuming jobs absent from its mail.
- Validate PostgreSQL concurrency with separate connections/processes and injected
  transaction failures. Verify session-lock release through an actual session
  pooler; SQLite success or direct PostgreSQL tests alone do not establish it.
- Test rollback semantics, not only additive schema access: old job storage can
  remain compatible while its sender ignores the durable outbox. Pause/drain mixed
  versions and preserve pending/uncertain state; do not replay mail after restore.

- On client-rendered career sites, wait for the scoped search response rather than
  a fixed delay. Keep collection relevance separate from user application status.

- Workday listing locationsText can be an aggregate count. Read explicit detail
  location/additionalLocations and preserve semicolon-separated alternatives;
  neither a location count nor a URL city slug establishes geography.

- Prefer the complete public feed actually used by an employer career page over
  its paginated cards. Project only job fields; extended ATS metadata can contain
  unrelated staff details. Decode only verified city identifiers; unknown IDs
  remain unverified, and collection does not establish candidate eligibility.

- Infer job closure only from validated complete official snapshots and stable ATS
  identities, never failed or filtered searches. Keep report-only startup free of
  writes; atomically audit optional dismissals and preserve later manual Restore.

- Do not turn retryable partial scans green without an independently verified
  terminal-failure monitor. Retain unresolved historical windows in read-only
  health checks; dispatch acceptance and sent mail do not establish full recovery.

- Separate operational alerts from finalized scan-only history: after seven days
  past deadline, an expired scan with sent mail remains a visible FINAL_FAILURE
  warning without failing unrelated runs. Never age out unfinished delivery,
  unknown records, active/expired leases or recovery that is still actionable.

- Referrer policy affects native form Origin headers: no-referrer can produce
  Origin: null even for same-origin POSTs. Use same-origin to preserve local
  provenance and external privacy; keep rejecting null/foreign origins and test
  real browser forms, not only fetch/TestClient requests.

- Install Chromium explicitly in CI when browser regressions guard critical user
  flows. A green suite with missing-browser skips does not validate native forms,
  notes or dismissal behavior; keep local and CI browser coverage observable.

## Data-only cloud boundaries

- A NOLOGIN API role still inherits PUBLIC database grants. Prove isolation at
  the whole exposed PostgREST surface, not only an application's chosen profile.
  Validate provider-issued identity before trusting claims; never put a project
  signing key, service_role or SQL password in the public dashboard.
- Test manual role/function migrations as a non-superuser too. PostgreSQL 16+
  role creation grants ADMIN without SET/INHERIT; restore temporary membership
  options by grantor and keep FORCE-RLS identity seeding explicit and atomic.

- Do not use punctuation insertion as evidence of sentence completeness. Unknown
  unterminated continuations require fallback; only validated duty clauses may
  receive a final period. Deterministic checks cannot certify arbitrary grammar.

- Role previews must retain complete adjacent source context; extract required and
  preferred qualifications only from explicit sections and stop at the next heading.

- A running dashboard must not skip update checks: validate the exact approved
  candidate before the ownership-checking launcher replaces its listener.

- Ashby public postings need not include a top-level ID. Validate stable IDs
  against the exact official job URL and distinguish feed validation failures
  without logging response contents or hiding incomplete scans.

- History secret-scan exceptions must identify the exact immutable blob, path,
  line and detector; never exempt an entire fixture or a current working file.
- Git rev-list --objects emits each blob once under one selected path. Do not
  interpret it as a complete inventory of every historical pathname for a blob.

- An Ashby feed can return a differently cased board slug from its endpoint.
  Verify both public paths and normalize only that board segment while keeping
  the exact official host, UUID and any supplied identity consistent.

- Retain valid Melio discoveries from a mixed feed, but treat rejected invalid
  listings as incomplete coverage so recovery does not mark the source full.

- Production database diagnostics must prove READ ONLY inside the transaction;
  report missing, inaccessible and RLS-hidden metadata as distinct unknowns.

- A Workday listing 429 must stop further requests to that company in the
  current scan, including detail requests for already discovered candidates.
  Keep those candidates unverified and coverage incomplete. Persist only a
  bounded retry time, use a 30-minute fallback without a usable Retry-After,
  and lengthen consecutive no-hint cooldowns to two and then six hours.
  A deferred wake is not a new probe; a usable Retry-After takes precedence.
  Let healthy companies proceed and never count a deferred source as covered.

- The installed Windows updater launches through its separate, previously copied
  PowerShell script. Put dashboard feed defaults in the versioned Uvicorn entry
  point; verify the serving runtime and its effective mode independently of the
  scheduled scanner's mode. An unavailable profile must not fall back to
  unverified recommendations when strict mode is active.

- Test academic availability and employment history independently with real
  qualification wording: accept hyphenated counts and omitted "of" in study
  requirements, and distinguish required help-desk experience from preferred
  experience, accepted coursework, or familiarity with tools.
- A secondary job-alert channel is supplemental discovery, not proof of an
  employer's coverage. Verify the official listing, deduplicate by requisition,
  and never replace a deferred or blocked source status with a single alert.
  Do not treat an alternative public front end as a supported automation feed
  unless access and enumeration are verified.

- Private iPhone notes must use the same desktop job backend and local notes store.
  Keep note text out of list HTML, require a fresh revision on mobile saves, and
  verify both directions with synthetic notes. Public screenshots render offline
  using only fictional listings, notes and profile data.

- Scan coverage snapshots must distinguish an absent observation or a deferred
  retry from zero listings. Preserve fully observed sources across attempts in
  the same window, and display only timestamped sanitized aggregates.

- Treat an anchored Hebrew/mixed computing-student title as review evidence,
  not proof of hours, degree fit, or graduation timing. Test RTL marks,
  geresh and gender punctuation separately from confirmed eligibility and
  preserve explicit geography, full-time and experience exclusions.

- A cross-host requisition match must bind the ATS tenant and position to
  employer-provided public evidence. A slug, display/custom ID, or title is not
  sufficient. Preserve the first stored row and outbox on alias sightings, and
  never pick an arbitrary historical survivor when multiple rows already match.

- Stage A review reasons are card-local content, not sibling grid items. Test
  both the owning job ID and multi-card grid layout on the real desktop route.
- Desktop shortcut readiness must authenticate and probe one representative job,
  not paginate the entire HTTPS feed. Preserve owner and creation-time rechecks.
  Keep fresh job status/decisions/notes reads on every dashboard request; reuse
  only immutable listing evidence and the active local resume's verified file
  revision in memory. A no-browser launcher does not need a browser-open delay.

- Manual application milestones are independently attested facts, not implied
  by a later step. Bind each immutable timestamp to the confirmed job/artifact
  and current Applied status; reject replays and retain evidence on status moves.
- Native TCP enumeration is positive evidence only: compare IPv4 and IPv6
  ALL tables against CIM, preserve both state 0 and 2, deduplicate positive
  PIDs, fall back on empty/error, and never drop ambiguous owners or weaken
  repeated process identity and HTTP readiness checks.
- To shorten CI without reducing tests, partition the complete pytest collection
  by stable file paths on independent disposable runners. The existing test
  check must require all explicit job dependencies and distinct completion
  proofs; matrix aggregate success alone is insufficient. New files default
  to core; missing known heavy files fail closed. Measure actual slowest-job
  wall time separately from total runner minutes and retain independent security,
  Windows launcher, container, Chromium/WebKit and PostgreSQL checks.
- When rebalancing CI shards, use measured per-file durations rather than
  test counts. Browser-heavy and discovery files have disproportionately long
  real timeout and interaction fixtures; preserve those waits and test cases.
  Require every explicit completion proof and verify the union of collected node
  IDs with zero overlap before measuring hosted wall time again.

- A PDF-only master must not be silently rebuilt from extracted text. Bind a
  locally reviewed complete-fact group to the exact source digest and validate
  PDF operands, links, independent line geometry and full raster outside the
  approved text regions. Geometry alone cannot establish semantic context.
