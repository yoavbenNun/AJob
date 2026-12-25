# Apply: opt-in OpenAI evidence ordering

This is a disconnected provider adapter. It is not called by either installed
dashboard or scanner. Never enable it without the separately reviewed Apply
route, owner/CSRF checks, artifact review, private budget setup and explicit
permission to send the limited metadata described below.

## Interface and boundaries

Use one canonical Windows budget ledger and one owner-only credential:

    from src.resume.openai_ordering import (
        BudgetLedger, OpenAIOrderingProvider, windows_budget_path
    )
    provider = OpenAIOrderingProvider(
        BudgetLedger(windows_budget_path()), enabled=True
    )

The adapter implements the evidence core's OrderingProvider protocol:
suggest_order(request) -> {"request_id": ..., "ordered_fact_ids": [...]}
where the input has exactly request_id (random 128-bit nonce), target_topics
(fixed vocabulary), and facts (two to eight opaque IDs + fixed vocabulary).
The complete permutation is independently checked here and by the evidence
core. No user/resume names, contact info, CV bytes, paths, posting title,
employer, URLs, raw requirements, credentials or other text fields enter
the model prompt. Locally derive and verify tags before using the adapter.
Tags and combinations are potentially identifying metadata; this is
pseudonymous disclosure, not anonymity. The model cannot rewrite claims.
Never expose the key or place the adapter in a browser/mobile client.

One foreground HTTPS POST to api.openai.com/v1/responses. Model
gpt-6.3-astra, standard/default tier, low reasoning (small ranking task),
store:false, strict JSON schema, no tools, previous response, prompt-cache
write or redirects. No model fallback or automatic retry. Customer-content
retention for ordinary API abuse monitoring may still be up to 30 days; no
promise of Zero Data Retention. See OpenAI's official data-control guidance.
The server response is bounded, checked for completed assistant output,
pricing tier, model, reported token usage, duplicate keys, refusal and exact
permutation. It is never persisted or printed by this adapter.

## $5 safety policy

At the verified Standard short-context prices ($8/M input, $40/M output),
reserve $0.144 BEFORE each call for the conservative 8,000-input-token and
2,000-output-token allowance. The request is at most 4,096 ASCII JSON bytes
from a closed vocabulary, including the schema/instructions; actual input
token count is only known from the server and the 8,000 reservation is a
conservative allowance, not a guaranteed remote input limit.
max_output_tokens=2000 covers reasoning and visible tokens. No caching
discount assumed. At most 34 attempts ($4.896 reserved); failed/timeout/
refused attempts keep their full reservation. Duplicate request nonce is
blocked; a new explicitly authorized attempt needs a new nonce. Unexpected
reported model, tier or usage beyond the allowance blocks further calls.
Never reset the ledger automatically, even when the user buys more credits.
It contains only random request IDs and reserved amounts, not any CV or
model data. Concurrent desktop/mobile processes serialize reservation in
SQLite with BEGIN IMMEDIATE. Missing, redirected, invalid or exhausted
ledger fails closed. The ledger is an app-side guard, not a guarantee about
account charges, pricing changes, taxes, credit balance delays, other apps
or a leaked key. Use provider-side hard spend controls if available.

## Owner setup after approval; no payment or key in this change

1. On https://platform.openai.com/settings/organization/billing/overview
   create/sign into the API account. Add $5 prepaid credit only, leave Use
   auto-reload OFF; verify actual estimated charge/tax. No payment submitted
   by this adapter.
2. In https://platform.openai.com/settings/organization/projects create a
   dedicated AJob project if available. Restrict model availability to
   GPT-6.3 Astra if the controls permit. Set a $5 hard spend limit for the
   project/key if available (ordinary budget alerts are not hard limits).
   In the project API Keys page create a restricted key allowing Responses
   write only, no unrelated endpoint scopes. Set an expiration if supported.
   Do not silently fall back to broad access if required controls are absent.
3. On Windows open Credential Manager > Windows Credentials > Add a generic
   credential. Internet/network address: AJob-OpenAI-Apply. Username: AJob.
   Password: the newly created API key. Never paste it into chat, code,
   command line, environment settings, GitHub, log or a browser extension.
   The owner should clear the clipboard after saving; do not print or read
   the stored credential except inside the authorized API call.
4. Using the exact reviewed code, create the canonical private ledger ONCE
   using the supplied scripts/initialize_openai_apply_budget.ps1 and its
   explicit approval flag. The directory and file must be owned by the
   current Windows user with only current user/SYSTEM ACEs; runtime refuses
   all reparse paths, wrong or extra ACL principals. Do not put this data
   under a repository, shared folder or cloud sync; do not recreate after
   a missing file or utilization exhaustion. Owner reviews spend before any
   new budget. No automatic key read or paid request is performed by setup.
5. Enable only after synthetic integration, UI/privacy review, explicit
   approval to transmit pseudonymous evidence tags and actual model access
   verification. First paid request must be a separately controlled action.

Official references (verified 2026-12-25):
- https://developers.openai.com/api/docs/models/gpt-6.3-astra
- https://developers.openai.com/api/docs/guides/structured-outputs
- https://developers.openai.com/api/reference/resources/responses/methods/create
- https://developers.openai.com/api/docs/guides/reasoning
- https://developers.openai.com/api/docs/guides/your-data
- https://help.openai.com/en/articles/8264644-setting-up-and-managing-prepaid-api-billing
- https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform

All tests use fake credentials and mocked HTTP; no genuine API request, account
or CV was read. Runtime access to the chosen model/pricing cannot be verified
before owner provisioning and approved canary.