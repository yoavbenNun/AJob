"""Local-only manual Apply adapter. No provider or PDF dependencies."""
from datetime import datetime
from src.applications.shared_apply import JobSnapshot, Unavailable
from src.web.real_apply import RealApplyAdapter
from src.applications.manual_apply import ManualSnapshot


class ManualApplyAdapter(RealApplyAdapter):
    manual_only = True

    def __init__(self, store, *, read_job, compare_and_set, available=True):
        super().__init__(store, read_job=read_job, compare_and_set=compare_and_set,
                         render=None, enabled=True, available=available,
                         snapshot_from_job=ManualSnapshot.from_job)

    def latest(self, job):
        if job.status != "applied" or not self.available:
            return None
        try:
            record = self.store.latest(self._view_snapshot(job))
        except Exception:
            return None
        if record is None:
            return None
        result = {key: getattr(record, key) for key in (
            "artifact_id", "confirmed_at", "message_sent_at", "contact_replied_at",
            "referral_email_received_at", "stage", "revision", "return_pending")}
        for key in ("confirmed_at", "message_sent_at", "contact_replied_at", "referral_email_received_at"):
            result[key + "_display"] = datetime.fromisoformat(result[key]).strftime("%d %b %Y, %H:%M UTC") if result[key] else None
        return result

    def perform(self, job_id, action, fields):
        if not self.available:
            raise Unavailable("Manual Apply unavailable.")
        job = self._job(job_id)
        if job.status != fields["expected_status"] and not (
                action == "confirm" and job.status == "applied" and fields["expected_status"] in {"new", "reviewed"}):
            raise ValueError("Job changed")
        if action == "resume":
            return self.store.resume(job, read_job=self.read_job)
        if action == "confirm":
            record = self.store.confirm(job, fields["operation_id"],
                message_sent=fields["message_sent"] == "yes",
                read_job=self.read_job, compare_and_set=self.compare_and_set)
            if not record.confirmed_at or self._job(job_id).status != "applied":
                raise ValueError("Confirmation not verified")
            return {"status": "applied"}
        if action == "milestone":
            record = self.store.record_milestone(job, fields["artifact_id"], fields["milestone"],
                recorded=fields["recorded"] == "yes", expected_revision=int(fields["expected_revision"]),
                read_job=self.read_job)
            if bool(getattr(record, fields["milestone"] + "_at")) != (fields["recorded"] == "yes"):
                raise ValueError("Milestone not verified")
            return {"recorded": fields["milestone"], "checked": fields["recorded"] == "yes", "stage": record.stage, "revision": record.revision}
        raise ValueError("Unsupported manual action")


def compose_manual_apply(*, read_canonical_job, compare_and_set):
    # Configured private root + Windows owner-only guard used by the existing
    # Apply store; no CV mapping, account billing ledger or API credential.
    from src.applications.configured_apply import private_root
    from src.applications.apply_windows_store import PrivateWindowsGuard
    from src.applications.manual_apply import ManualApplyStore

    def snapshot(job_id):
        job = read_canonical_job(job_id)
        return ManualSnapshot.from_job(job) if job is not None else None

    try:
        root = private_root()
        store = ManualApplyStore(root, PrivateWindowsGuard(root))
        return ManualApplyAdapter(store, read_job=snapshot, compare_and_set=compare_and_set)
    except Exception:
        return ManualApplyAdapter(None, read_job=snapshot, compare_and_set=compare_and_set, available=False)
