"""Transactional provider-only possible rows; no first-party verification claims."""
import hashlib
import os
import re
from collections import Counter
from datetime import datetime

from src.job_content import clean_job_text
from src.matching.goozali_provider_review import decide_provider_review
from src.matching.stage_a_decisions import MISSING_DETAIL, PROVIDER_ONLY_SOURCE, enabled
from src.models import JobPosting
from src.notifications.goozali import FLAG
from src.notifications.goozali_scope import PROVIDER_SCOPE
from src.notifications.provider_job_identity import trusted_provider_job_identity, canonical_provider_company

_PROVIDER_LOCK = 0x476F6F7A  # Separate two-int advisory lock namespace.


def _lock(store, identity):
    if store.postgres:
        hash_key = int.from_bytes(hashlib.sha256("\0".join(identity.key).encode()).digest()[:4],
                                  "big", signed=True)
        store.execute("SELECT pg_advisory_xact_lock(?,?)", (_PROVIDER_LOCK, hash_key))


def _matches(existing, identity):
    other = trusted_provider_job_identity(existing["company"], existing["job_url"])
    return other is not None and other.key == identity.key


def existing_provider_alias(store, job):
    """Called by direct SaveDiscovery within its transaction before an update.

    Once a provider-only row exists, a direct rediscovery may not silently
    change its saved decision, source or status. A separate re-verification
    policy can be reviewed later. No query for unrelated direct employers.
    """
    identity = trusted_provider_job_identity(job.company, job.job_url)
    if identity is None:
        if canonical_provider_company(job.company) is None:
            return ()
        rows = store.execute("SELECT id FROM job_postings WHERE job_url=? AND source=?",
                             (job.job_url, PROVIDER_ONLY_SOURCE)).fetchall()
        return tuple(int(row["id"]) for row in rows)
    _lock(store, identity)
    rows = store.execute(
        "SELECT id,company,job_url FROM job_postings WHERE source=?",
        (PROVIDER_ONLY_SOURCE,),
    ).fetchall()
    return tuple(int(row["id"]) for row in rows if row["job_url"] == job.job_url or _matches(row, identity))


def _duplicate_outcome(store, job, identity):
    rows = store.execute("SELECT id,company,title,job_url FROM job_postings").fetchall()
    if any(row["job_url"] == job.job_url or _matches(row, identity) for row in rows):
        return "duplicate"
    # Unresolved legacy identity + exact same company/title is a hold, never a merge.
    for row in rows:
        if (canonical_provider_company(row["company"]) == identity.company
                and " ".join(row["title"].casefold().split()) == " ".join(job.title.casefold().split())
                and trusted_provider_job_identity(row["company"], row["job_url"]) is None):
            return "unverified_duplicate_risk"
    return None


def _store_hint(store, slot, hint, identity, profile, observed_at, *, write=True):
    job = JobPosting(hint.title, identity.company, hint.city, identity.canonical_url,
                     clean_job_text(hint.about_role), clean_job_text(hint.requirements),
                     source=PROVIDER_ONLY_SOURCE, discovered_at=observed_at, is_relevant=False)
    if re.search(r"\bfull[-\s]+time\s+work\s+only\b", "\n".join((job.description, job.requirements)), re.I):
        return "excluded"
    decision = decide_provider_review(job, profile, hint,
                                      resolve_identity=trusted_provider_job_identity)
    if decision != MISSING_DETAIL:
        return "excluded"
    if not write:
        return (_duplicate_outcome(store, job, identity) if store is not None else None) or "possible_preview"
    job.stage_a_classification, job.stage_a_reason = MISSING_DETAIL
    # The same transaction validates the current scheduled-window lease,
    # checks stable requisition identity, inserts and queues the existing
    # normal-window outbox snapshot. No UPDATE or standalone email.
    with store.transaction():
        store.validate_write()
        if not getattr(store, "scan_owner", None) or store.scan_owner[0] != slot:
            raise RuntimeError("Provider discovery requires an owned scheduled window")
        _lock(store, identity)
        duplicate = _duplicate_outcome(store, job, identity)
        if duplicate:
            return duplicate
        inserted = store.execute("""INSERT INTO job_postings
            (title,company,location,job_url,description,requirements,source,discovered_at,
             is_relevant,status,stage_a_classification,stage_a_reason)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(job_url) DO NOTHING RETURNING id""",
            (job.title, job.company, job.location, job.job_url, job.description, job.requirements,
             job.source, job.discovered_at.isoformat(), False if store.postgres else 0, job.status,
             job.stage_a_classification, job.stage_a_reason)).fetchone()
        if not inserted:
            return "duplicate"
        job.id = int(inserted["id"])
        store.execute("INSERT INTO notification_outbox(job_id,origin_slot,snapshot) VALUES (?,?,?)",
                      (job.id, slot, store._snapshot(job)))
        return "inserted"


def _claim(hint):
    return (hint.company, hint.title, hint.city, hint.about_role, hint.requirements,
            hint.employment_type, hint.experience_min, hint.posted_on_goozali, hint.seniority_conflict, hint.detail_confirmed)


def ingest_provider_company(store, slot, batch, profile, observed_at, *, write=True, cancelled=lambda: False):
    """One completed exact-company provider snapshot; partial data never inserted."""
    if write and (os.getenv(FLAG) != "1" or not enabled()):
        return {"disabled": 1}
    if batch.state != "complete" or batch.scope != "company" or len({hint.company for hint in batch.hints}) > 1:
        return {"incomplete": 1}
    if not isinstance(observed_at, datetime) or observed_at.utcoffset() is None:
        raise ValueError("Timezone-aware provider observation required")
    counts = Counter()
    selected, conflicts = {}, set()
    for hint in batch.hints:
        if hint.company not in PROVIDER_SCOPE:
            counts["outside_scope"] += 1
            continue
        identity = trusted_provider_job_identity(hint.company, hint.apply_url)
        if identity is None or identity.company != canonical_provider_company(hint.company):
            counts["unverified_identity"] += 1
            continue
        previous = selected.get(identity.key)
        if previous and _claim(previous[1]) != _claim(hint):
            conflicts.add(identity.key)
        elif previous:
            counts["duplicate_provider_claim"] += 1
        else:
            selected[identity.key] = (identity, hint)
    counts["conflicting_claims"] += len(conflicts)
    candidates = [(identity, hint) for key, (identity, hint) in selected.items() if key not in conflicts]
    for index, (identity, hint) in enumerate(candidates):
        if cancelled():
            counts["deferred"] += len(candidates) - index
            break
        outcome = _store_hint(store, slot, hint, identity, profile, observed_at, write=write)
        counts[outcome] += 1
    return {key: value for key, value in counts.items() if value}
