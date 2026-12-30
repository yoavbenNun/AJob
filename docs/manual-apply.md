# Manual Apply (no paid model)

Opt-in local Windows mode: set AJOB_MANUAL_APPLY=1 in both installed desktop
and private mobile processes only after testing and owner approval. Leave
AJOB_REAL_APPLY disabled. Both modes default off and are mutually exclusive. Stop both local
dashboard processes before changing either mode flag and start both services
with the same flags; mixed running versions/modes are unsupported. Future
paid-mode reactivation with manual history needs explicit review, not an
in-place switch. A requested manual mode without a canonical mobile status
writer refuses startup.

Manual Apply has no contact-name input, PDF generation or download, source CV
mapping, credential, budget ledger, external request or outreach. It uses the
existing status-only canonical job CAS and the same owner/SYSTEM-only local
AJobApplyPrivate known folder. A separate private manual-applications-v1.sqlite3
stores only hashed canonical job identity/content, operation ID, three milestone
timestamps, status intent and revision. No schema or permission change remotely;
no new contact, resume, private data transfer or employer contact.

Click Apply to move directly to Applied. Only a verified CAS transitions the
canonical job to Applied; this does not attest that a message was sent. Mark
the message, reply and official referral-email milestones in order, clearing
them in reverse order. Stale edits conflict rather than silently overwriting
another device. Existing out-of-order historical timestamps remain intact and
can be repaired by adding missing earlier milestones or clearing later ones.
Historical Applied jobs can explicitly record milestones without another status
write, and are never silently presumed to have sent a message.

Returning to Relevant Roles, Needs Review or Reviewed retires the previous
manual tracking record and clears all three milestones only after verified
status CAS. A durable return reservation blocks concurrent edits and re-Apply;
a known failed return preserves the recorded timestamps. An uncertain outcome
requires owner review, not automatic retry or guessed reset. Reapply creates a
fresh record; retired operation IDs cannot replay. Version 3 adds only a nullable
return-target column to the existing private store; coordinate both dashboard
updates and back up the store beforehand. Older versions do not open version 3.

Both dashboard owners share one local record. Standard drag/status controls
cannot move a job straight to Applied while this mode is enabled. A pending
ambiguous canonical CAS blocks repeat confirmation; refresh is not a retry,
and owner review is required. Unsupported manually overlaid job identities are
not guessed or promoted into the canonical job store.

The paid workflow remains separate and disabled. If either mode has prior
records, do not switch to the other mode before explicit review/migration;
switching modes never removes historic paid contact/PDF or manual application history. If the
private store is inaccessible or invalid, Apply fails closed. No live deployment
or data migration is part of this branch. Synthetic tests cover both real
dashboard routes and separate browser layouts.
