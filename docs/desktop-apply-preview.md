# Desktop Apply prototype (isolated, not a live feature)

Run from this branch using the existing AJob Python environment:

```powershell
python -m scripts.preview_desktop_apply
```

Open `http://127.0.0.1:8766/`. Use **demo contact names only**. The preview creates a fresh temporary SQLite directory with three synthetic job cards and binds to loopback. It does not use the installed dashboard launcher, active resume, credentials, current jobs, notes, mobile views, scanner, job-import calls or sending settings. The directory is cleaned up on normal exit where the OS allows; if Windows holds a handle, only demo scratch data may remain in the temporary directory. No runtime environment flag enables production use.

1. Click **Apply** on a Relevant/Needs Review/Reviewed card or its detail page.
2. Enter a demo LinkedIn contact name, generate a mock PDF, and download it if desired. The PDF is conspicuously marked synthetic; it does not use a real CV or call a model. Every generation is stored as a separate immutable PDF artifact (SQLite BLOB) with a random identifier and SHA-256, not as a guessed or user-controlled path. Download returns a separate, uniquely named PDF file. The base CV is never accessed or overwritten.
3. Check the manual-message confirmation. Only then is the final **Apply** button enabled. This does **not** send a message, submit a job application, or prove a message was actually sent. The confirmed artifact, contact and synthetic Applied status are saved atomically; the detail page displays the saved contact and exact artifact download.

The old generic status route cannot mark a preview job Applied. Other bucket controls remain available; Applied remains navigable but not a drag destination. Existing dismissal history and status undo semantics are unchanged in the normal app. Production desktop and iPhone UI are unchanged by this default-off prototype. Browser and API tests use only the synthetic fixtures.

## Separate approval before real implementation

A real provider integration is intentionally absent. Decide the available OpenAI model, cost/budget, API credential storage, exact data sent externally, consent, and retention first. The existing local tailoring service creates a separate generic-format PDF/DOCX from approved factual edits, so it cannot be represented as preserving the original design without further work. The live implementation must preserve the original CV design and factual claims, verify generated files, use a private versioned artifact store, coordinate status and history with both desktop and phone without altering the phone design, and handle rollback/retries across local artifact storage and the real remote job store. No live merge or deployment approval is implied by the preview.
