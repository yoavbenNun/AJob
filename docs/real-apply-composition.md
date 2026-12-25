# Real Apply composition: disabled until reviewed local setup

This code is opt-in on Windows only. Normal desktop and mobile startup do not
read this configuration or initialize an Apply store, read the credential,
or call the model. Only the two installed local entry points recognize
AJOB_REAL_APPLY=1; cloud and synthetic preview are not enabled by this flag.

## Owner review and provisioning checklist (not an automatic deployment)

1. Identify the actual original PDF inside the existing configured résumé
   directory. Use the exact owner-approved master basename and SHA-256; never
   choose a backup or inferred "newest" file. Keep the source unchanged.
2. Locally inspect candidate complete facts and corresponding source operation
   indexes. Obtain genuine owner review of each exact wording alternative and
   its fixed Topic tags. Do not claim approval by setting a programmatic bool.
   No new qualifications or fabricated information; each alternative must
   preserve the complete fact, number of lines and original layout. Use the
   actual local layout validator without an external model call.
3. Identify the trusted installed pdftoppm.exe and either pdftotext.exe or
   bundled geometry python.exe, and their SHA-256s. Pin these executable paths
   in the protected mapping. Re-review if executable or source hash changes.
   Local renderer subprocesses receive a minimal system-only environment and trusted executable-directory cwd, never the dashboard's credentials or arbitrary tool environment.
4. Use the actual current-user Windows LocalAppData Known Folder
   (not an injected environment path): AJobApplyPrivate. Provision this root
   with protected owner/SYSTEM-only DACL before any file creation. Verify
   the current owner and no reparse points. Use open_windows(root) to create the
   encrypted shared application store only as an explicit setup action, and
   BudgetLedger.initialize(root / "openai-budget.sqlite3", approved=True)
   exactly once after owner approval of the $5 cap. Existing ledgers are never
   reset. Normal startup refuses absent application or budget stores.
5. Configure the model credential separately under the dedicated Windows
   Credential Manager generic target, and the prepaid $5 account with auto
   reload disabled. Never place the key in a config file, command line, Git,
   or chat. The adapter reads that credential only on a deliberate generation.
6. Provision the mapping locally from reviewed bytes in memory using
   provision_reviewed_mapping(raw, resume_directory=approved_directory,
   owner_reviewed=True). This validates all approved alternatives before writing
   the fixed approved-pdf-mapping.dpapi file with exclusive creation and current
   user DPAPI. The protected root and file DACL are checked. There is no plaintext
   mapping in the repository or arbitrary browser path, and no automatic
   overwrite. If mapping needs replacement, stop and obtain new owner review.
   A partial or invalid file fails closed; do not overwrite it silently.

Schema for decoded **private** JSON (illustrative keys, never real CV content):

- version: integer 1; owner_approved: exact boolean true.
- source_filename: exact original PDF basename; source_sha256: lowercase 64 hex.
- renderers: exact keys pdftoppm, pdftotext, geometry_python. Each non-null value
  has absolute local path and lowercase sha256. Exactly one text/geometry
  provider is non-null. Only the corresponding executable names are accepted.
- groups: 1–4 ordered disjoint groups, each exact slots and variants keys.
  slots: 1–8 operation_index integers (ascending unique) and fixed topics list.
  variants: 2–8 reviewed alternatives per group, no more than 8 total;
  each exact lines list and topics list. First variant is the exact original fact wording. Alternatives choose evidence-bearing emphasis, never
  unconstrained model-authored text. Private input maximum 64 KB.

Before enabling either service, check both have the same exact approved source
and mapping, secure root, existing budget, and same canonical remote job store.
Both launchers use the same Windows account/root. Desktop uses its existing
job-only HTTPS status CAS or verified local PostgreSQL repository; mobile uses
its existing status-only PostgreSQL role and fresh get_current lookup. No role,
migration or remote storage changes. No manual-overlay jobs are eligible.

If the feature is enabled but configuration is invalid, the dashboard itself
remains available and the Apply controls report unavailable. No paid operation,
confirmation, or direct legacy Applied move is permitted. If the shared store
cannot be opened, canonical status writes fail closed rather than risking
overwriting an existing/pending application. With a verified existing store,
legacy non-Apply status operations still use its transition guard. The fallback
is not the synthetic PDF renderer, arbitrary document generation, or the old
drag-to-Applied shortcut.

## Deliberate generation and local review

A fresh authoritative job snapshot is bound to exact ID/source/canonical URL,
status and content digest. Local deterministic extraction identifies fixed
Topic tags only; if no approved alternate has overlapping topics, fail before
spending. Before one provider call verify protected mapping, original file and
renderer hashes, each exact approved text/layout alternative and the current
job. Then send only bounded pseudonymous tags/opaque IDs (not the actual
resume, private paths, contact, employer, job text or user identity).
The provider reserves one bounded attempt against the persistent $5 cap.
No automatic retries or fallback. A typed, proven pre-HTTP failure (invalid setup, credential, or exhausted/local budget reservation) records a failed/no-call generation and permits only a new explicit click. If the outcome is uncertain, its existing reservation
remains and a different operation cannot silently cause new spend.

Build the highest-ranked previously approved alternative per group, revalidate
the PDF source, exact facts, links, geometry and raster with the trusted local
renderer, preserve the original, and return a separate in-memory candidate to
protected application storage. User must download and explicitly attest they
reviewed the PDF and manually sent the LinkedIn message before the application
moves to Applied. Nothing is sent to LinkedIn or an employer automatically.

The initial model selection can keep the original wording. It is deliberately
not arbitrary AI rewriting. An incompatible updated CV, missing semantic
mapping, unsupported job, unavailable renderer, or ambiguous provider outcome
must not publish a false successful result.

Tests demonstrate policy and functional integration only on fictional PDFs,
fake model and isolated stores. No actual credential or network request, no
actual CV generation, no live state change, and no physical iPhone verification
is performed by this code-only rehearsal.

## Resume instead of paying twice

Opening Apply first performs an authenticated read-only resume lookup. A
completed, unconfirmed artifact is tied to one canonical job identity, exact
content/status, current approved original digest and its saved contact. Even
a different operation ID returns the existing ready artifact for matching
input, without calling the renderer or model again. Both UIs show the saved
contact, require downloading/reviewing the PDF, and support confirmation.
A mismatched contact, stale original/posting, or ambiguous old artifacts require
explicit owner review; there is no automatic discard or regeneration option.
An uncertain generation or confirmation is visible in the same workflow as
pending and blocks further charges/writes; do not infer success from status
alone. After a renderer returns, every validation, stale-source, storage, or
ambiguous commit failure preserves this reservation. A durably committed ready
artifact can be resumed without another provider call; otherwise owner recovery
is required. Only a definite pre-provider failure permits an explicit new attempt. A confirmed historical artifact stays available even after the original
CV is updated. No PDF or job history is automatically deleted.
