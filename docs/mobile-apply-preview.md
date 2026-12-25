# Mobile Apply — isolated preview

From this checkout, run `python -m scripts.preview_mobile_apply` with the project dependencies installed and visit `http://127.0.0.1:8767/`. The preview binds exclusively to loopback, starts with a disposable fixture, and deletes its temporary state on exit. It is not the private mobile service or an installation procedure.

The prototype retains the existing mobile theme, cards, header, status navigation, typography, and action positions. The current `mobile.css` and `mobile_theme.js` are unchanged. Preview-only controls add an Apply button to an eligible card and its detail, a native bottom sheet with contact, mock PDF download, and manual sent confirmation, plus independent reply/referral milestones and a small Applied progress badge. Stage 3 means referral email explicitly marked received; reply may still be unmarked. No activity is inferred or sent automatically. Other existing status transitions, notes and dismissal stay in their current places; direct transitions into Applied are blocked by the preview backend.

The PDF is a mock synthetic file; no original CV, live data, production credentials, model/API call, actual LinkedIn message, referral, email, application, external Add Job fetch, or production scanner is used. The preview-only routes are absent from the normal mobile app. Real provider, private storage/sync, and deployment remain separate decisions.

Tests use disposable state and a headless Chromium mobile viewport at 390×844 and 430×932, check touch control sizes, keyboard-height simulation, PDF download, prerequisites, status-bypass protection and direct referral without reply. This exercises browser emulation, not a physical iPhone or Safari keyboard.
