# Desktop Apply prototype (isolated, not a live feature)

Run from this branch using the existing AJob Python environment:

```powershell
python -m scripts.preview_desktop_apply
```

Open `http://127.0.0.1:8766/`. Use **demo contact names only**. The preview creates a fresh temporary SQLite directory with three synthetic job cards and binds to loopback. It does not use the installed dashboard launcher, active resume, credentials, current jobs, notes, mobile views, scanner, job-import calls or sending settings. The directory is cleaned up on normal exit where the OS allows; if Windows holds a handle, only demo scratch data may remain in the temporary directory. No runtime environment flag enables production use.

1. Click **Apply** on a Relevant/Needs Review/Reviewed card or its detail page.
2. Enter a demo LinkedIn contact name, generate a mock PDF, and download it if desired. The PDF is conspicuously marked synthetic; it does not use a real CV or call a model. Every generation is stored as a separate immutable PDF artifact (SQLite BLOB) with a random identifier and SHA-256, not as a guessed or user-controlled path. Download returns a separate, uniquely named PDF file. The base CV is never accessed or overwritten.
3. Check **LinkedIn message sent manually** and then click the final **Apply** button. This is Stage 1, not an automated LinkedIn action or job application. The confirmed artifact, contact, Stage 1 timestamp and synthetic Applied status are saved atomically.
4. In Applied, each card shows the highest manually confirmed stage (Stage 1, 2 or 3). The detail page shows all three independent checkboxes, the saved contact, recorded timestamps, and the exact synthetic artifact under **Download PDF**. Check **Contact replied** (Stage 2) only after a genuine reply, or **Official referral email received** (Stage 3) only after the employer's official referral email. Stage 3 can be recorded without Stage 2; it never automatically marks the reply. Each confirmed timestamp is immutable and separately stored; parallel writes cannot silently overwrite one another.
5. Moving an already confirmed job out of Applied hides the applied progress but retains the immutable evidence. A second confirmation or manual unchecking remains unavailable until a separate correction/reopen policy is explicitly decided. The existing dismissal/restore and non-Applied status controls are otherwise preserved.

The old generic status route cannot mark a preview job Applied. Other bucket controls remain available; Applied remains navigable but not a drag destination. Existing dismissal history and status undo semantics are unchanged in the normal app. Production desktop and iPhone UI are unchanged by this default-off prototype. Browser and API tests use only the synthetic fixtures.

## Separate approval before real implementation

A real provider integration is intentionally absent. Decide the available OpenAI model, cost/budget, API credential storage, exact data sent externally, consent, and retention first. The existing local tailoring service creates a separate generic-format PDF/DOCX from approved factual edits, so it cannot be represented as preserving the original design without further work. The live implementation must preserve the original CV design and factual claims, verify generated files, use a private versioned artifact store, coordinate status and history with both desktop and phone without altering the phone design, and handle rollback/retries across local artifact storage and the real remote job store. No live merge or deployment approval is implied by the preview.

## Concept B focused workspace (separate synthetic preview)

Run `python -m scripts.preview_desktop_focused` and open
`http://127.0.0.1:8767/focused?relevance=possible`. Only that explicit scratch
factory enables the focused route; the regular dashboard and older demo layout
remain unchanged. The sample posting titles, companies, requirements and CV
profile are fictional. Match scores are locally calculated against that
in-memory synthetic profile, not selected by hand or read from a real CV.

Select a role to inspect evidence without a full page reload. Status tabs,
keyboard arrows/Home/End, direct selection URLs and back/forward navigation
retain the selected job and existing filters. Apply, manual progress milestones,
notes, status moves, dismissal/undo and PDF download use the same isolated
APIs as the original preview. Use the standard full-detail link as fallback.
External Add Job imports remain intentionally disabled in the synthetic demo.
No live deployment, iPhone change, model call, real CV or application.


### Third visual iteration: focused, office-grade workstation

- [Linear's design refresh](https://linear.app/now/behind-the-latest-design-refresh):
  prioritize the task area over navigation. The synthetic preview now has a
  slim workspace header and compact counted status tabs rather than a decorative
  hero and four large statistic panels.
- [Microsoft Fluent 2 layout](https://fluent2.microsoft.design/layout):
  a consistent spacing ramp and predictable master-detail layout; the row,
  selected content, command strip and matching evidence align on stable edges.
- [IBM Carbon data table guidelines](https://www.carbondesignsystem.com/building-blocks/core/components/data-table/guidelines):
  visible primary action and predictable row density, with duplicated status
  information suppressed when obvious from the active tab.
- [Nielsen Norman Group on AI prototyping](https://www.nngroup.com/articles/vague-prototyping/):
  use a specific, testable interaction model rather than decorating a generic
  dashboard. The same Apply, notes, status, dismissal, PDF and milestone flows
  remain in the synthetic fixture; the revised hierarchy puts the original
  posting and decision actions near the selected role, not below the fold.

The real AJob logo, controls, action/link classes and typography remain
shared; only focused preview layout and presentation change. Like the existing
desktop app, this preview is light-only rather than inventing a new dark theme.
