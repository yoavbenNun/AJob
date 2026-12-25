# Apply: evidence-only tailoring core (disconnected draft)

This is not an active Apply service. No model, external endpoint, browser,
credential, résumé source, API billing, UI, or live storage is wired. The
existing generic PDF writer in `src/resume/tailored_resume.py` starts a fresh
layout. It must not be used as a fallback for a design-preserving Apply flow.

## Narrow tested contract

1. The local user selects an editable DOCX and confirms an evidence grouping
   of two to eight contiguous, single-run paragraphs with identical formatting
   and an explicit set of fixed vocabulary topic tags. The source is kept
   local. Unsupported shapes, differing formatting, missing or changed facts,
   duplicate content, PDFs without an editable source, and unexpected package
   changes fail rather than generating a new layout. ZIP input is bounded to
   10 MB compressed, 256 members, 16 MB/member and 40 MB total inflated bytes;
   central directory validated before archive entry allocation, paths/encoding
   checked and members streamed for CRC/size before any DOCX/XML parse.
2. `prepare_ordering` builds a local snapshot and generates a random request
   token. The provider receives only the request token, fixed vocabulary
   target tags, opaque sequential fact IDs and fixed vocabulary evidence tags.
   No text from the résumé or posting, name, email, phone, employer, address,
   link, source digest, CV file or proprietary claimant history is transferred.
   Tags must be confirmed locally; deriving reliable tags automatically is
   not implemented. The tag combinations and ordering are potentially personal,
   pseudonymous information and can permit indirect inference; they are not
   anonymous. The provider is injected, explicitly disabled by default,
   and only a fake provider has run in tests.
3. The provider response can only specify one complete permutation of known
   IDs for the same request. No authored claims, summary, skill, date, metric,
   credential, deletion, substitution, or free text is accepted. Unknown
   fields, bogus IDs, duplicates, omitted facts and stale requests fail closed.
   A strong model cannot override these rules. This first core supports
   **reordering**, not free-text rewriting. A later reviewed extension could
   select verified pre-approved alternative phrases, not unverified model text.
4. The reviewer sees the exact before/after on device and explicitly approves
   the exact source/plan. The core generates candidate DOCX bytes in memory
   only. Its programmatic approval argument is not a production human
   authorization or a substitute for route/session security. It verifies
   the same original fact text is present, and ZIP package parts plus document
   XML are identical outside the approved text-node permutation. The original
   source is not modified. The proof is structural, not a visual guarantee.
5. Production PDF export remains **blocked**. It needs a separately approved
   editable-source compatibility check (no personal CV was accessed), same
   trusted local rendering engine as the source, independent PDF render and
   visual/layout validation (page count, no overflow, title/section positions,
   line wrapping, immutable contact/header areas, preserved links and fonts),
   explicit review and atomic exclusive output to a separate file. No
   template-compatible renderer or baseline is configured; no generic PDF
   fallback and no output approved for use. On any rendering/verification
   failure, keep the original and do not publish or transition status.

## Decisions before production activation

- Confirm which editable format/source the user actually maintains, and which
  local fact groups may be reordered or reworded. The core deliberately never
  opens a real résumé. A PDF-only or unsupported source requires a separate,
  user-approved editable-template plan. A structural DOCX check alone cannot
  certify PDF rendering quality.
- Separate consent for model/provider, API billing, request budget, permitted
  data transfer, retention and API key storage. After consent, verify the
  strongest appropriate currently available official OpenAI model and pricing
  against official documentation; do not silently substitute a model. The
  request shape above is minimal and supports structured selection, not a
  full résumé upload. Model quality is not yet measured.
- Preview, final human approval, secure download endpoint and no submission.
  Bind the final artifact digest to owner/session/job, immutable exact source
  version, approval and plan; use existing CSRF + owner checks and prevent path
  traversal, replay, duplicate output and accidental replacement. Milestone
  state must be manual, never inferred from provider suggestions.
- Current main's `ApplicationRepository` is local SQLite and records prepared
  packages containing PDF/DOCX paths and hashes; it stores private candidate
  profile data. The desktop app initializes the local repository, whereas
  cloud services omit it. It is not a shared application-artifact sync
  mechanism. Do not upload existing package rows, paths, files or profile.
  For personal Windows + private iPhone service, a minimal future option is a
  separately reviewed local owner-authenticated milestone store/service shared
  by both dashboards (PDF kept local; explicit owner-only authenticated
  download if required). A cross-device/new-server deployment would instead
  need a narrow metadata-only schema/RLS/private storage design, independent
  authorization and separate migration/rollback approval. No schema changes,
  live inspection, service or status sync implemented here.
- Test production preview/download, rendering and approval on synthetic
  fixtures before any real résumé, then request explicit activation approval.
  No auto LinkedIn message, email or submission. A real PDF file is not
  generated by this draft.

## Local PDF renderer availability (Windows, 2026-12-25)

Read-only inventory: Microsoft Word executable is installed. LibreOffice
headless converter is absent from standard installation locations and PATH;
no committed local DOCX-to-PDF utility was found. The existing HTML browser
PDF export reconstructs content and is not a template-preserving converter.
No Word/COM automation was launched because isolation from the user's existing
Office session and documents has not been approved or established. No software
was installed. Production requires an explicitly approved independent local
renderer, for example a tested isolated LibreOffice headless installation with
a per-run temporary profile, or an isolated Word rendering service whose owner
and session behavior can be proved without touching the user's normal Word
session. Renderer output must match the actual baseline format after user
approval and synthetic page/geometry/immutable text-region/overflow tests.
No synthetic PDF was produced in this check: it would require a compatible
approved renderer first, not a visually different HTML conversion.
