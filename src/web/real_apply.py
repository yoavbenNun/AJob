"""Explicit, default-off real Apply HTTP adapter. No credentials or storage initialization."""
from __future__ import annotations
from datetime import datetime
import hmac
import re
from urllib.parse import parse_qsl
from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

_TOKEN = re.compile(r"[0-9a-f]{32}", re.ASCII)
_STATES = {"new", "reviewed", "applied"}


class RealApplyAdapter:
    def __init__(self, store, *, read_job, compare_and_set, render, enabled=False, snapshot_from_job=None, available=True, verify_original=None):
        if enabled is not True:
            raise ValueError("Explicit real Apply activation required")
        self.store, self.read_job, self.compare_and_set, self.render = store, read_job, compare_and_set, render
        self.snapshot_from_job = snapshot_from_job
        self.available = available is True
        self.verify_original = verify_original

    def _job(self, job_id):
        if isinstance(job_id, bool) or not isinstance(job_id, int) or not 0 < job_id < 10**18:
            raise ValueError("Invalid job")
        job = self.read_job(job_id)
        if job is None or job.job_id != job_id:
            raise ValueError("Job unavailable")
        return job

    def supports(self, job):
        try:
            canonical = self._job(job.id)
            return canonical.url == job.job_url and canonical.source == job.source
        except Exception:
            return False

    def _view_snapshot(self, job):
        # Job is server-sourced. No extra remote reads on each rendered card.
        snapshot = self.snapshot_from_job(job) if self.snapshot_from_job is not None else self._job(job.id)
        if snapshot.job_id != job.id or snapshot.url != job.job_url or snapshot.source != job.source:
            raise ValueError("Job unavailable")
        return snapshot

    def can_apply(self, job):
        if not self.available or job.status not in {"new", "reviewed", "applied"}:
            return False
        try:
            return self.store.workflow_visible(self._view_snapshot(job))
        except Exception:
            return False

    def latest(self, job):
        if job.status != "applied":
            return None
        try:
            record = self.store.latest(self._view_snapshot(job))
        except Exception:
            return None
        if record is None:
            return None
        result = {key: getattr(record, key) for key in
                  ("artifact_id", "contact", "confirmed_at", "contact_replied_at", "referral_email_received_at", "stage")}
        for key in ("confirmed_at", "contact_replied_at", "referral_email_received_at"):
            value = result[key]
            result[key + "_display"] = (datetime.fromisoformat(value).strftime("%d %b %Y, %H:%M UTC")
                                         if isinstance(value, str) else value.strftime("%d %b %Y, %H:%M UTC") if value else None)
        return result

    def transition(self, job, target):
        if target == "applied":
            return False
        canonical = self._job(job.id)
        if canonical.status != job.status or canonical.url != job.job_url or canonical.source != job.source:
            return False
        try:
            return self.store.legacy_transition(canonical, target,
                read_job=self.read_job, compare_and_set=self.compare_and_set)
        except Exception as exc:
            try:
                from src.applications.shared_apply import Conflict
                if isinstance(exc, Conflict):
                    return False
            except ImportError:
                pass
            # Generic unavailable error, never propagate private diagnostic details.
            return False

    def perform(self, job_id, action, fields):
        if not self.available and action in {'generate', 'confirm'}:
            from src.applications.shared_apply import Unavailable
            raise Unavailable('Real Apply setup is unavailable.')
        job = self._job(job_id)
        if job.status != fields["expected_status"] and not (action == "confirm" and job.status == "applied" and fields["expected_status"] in {"new", "reviewed"}):
            raise ValueError("Job changed")
        if action == "resume":
            return self.store.resume(job, read_job=self.read_job, verify_original=self.verify_original)
        if action == "generate":
            artifact = self.store.generate(job, fields["contact"], fields["operation_id"],
                read_job=self.read_job, render=self.render, verify_original=self.verify_original)
            if not _TOKEN.fullmatch(artifact):
                raise ValueError("Invalid artifact")
            return {"artifact_id": artifact}
        if action == "confirm":
            record = self.store.confirm(job, fields["contact"], fields["artifact_id"],
                fields["operation_id"], message_sent=fields["message_sent"] == "yes",
                read_job=self.read_job, compare_and_set=self.compare_and_set, verify_original=self.verify_original)
            if record is None or not record.confirmed_at or self._job(job_id).status != "applied":
                raise ValueError("Confirmation not verified")
            return {"status": "applied"}
        record = self.store.record_milestone(job, fields["artifact_id"], fields["milestone"],
            recorded=fields["recorded"] == "yes", read_job=self.read_job)
        if record is None or not getattr(record, fields["milestone"] + "_at", None):
            raise ValueError("Milestone not verified")
        return {"recorded": fields["milestone"]}

    def pdf(self, job_id, artifact):
        if not _TOKEN.fullmatch(artifact):
            raise ValueError("Invalid artifact")
        payload = self.store.download(self._job(job_id), artifact, verify_original=self.verify_original)
        if not isinstance(payload, bytes) or not payload.startswith(b"%PDF-") or len(payload) > 20_000_000:
            raise ValueError("Invalid PDF")
        return Response(payload, media_type="application/pdf", headers={
            "Content-Disposition": f'attachment; filename="tailored-{artifact}.pdf"',
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })


def _error(exc):
    try:
        from src.applications.shared_apply import Conflict, Pending, RenderNotStarted, Unavailable
        if isinstance(exc, RenderNotStarted):
            return JSONResponse({"error": "generation_not_started"}, status_code=503)
        if isinstance(exc, Pending):
            return JSONResponse({"error": "pending_operation"}, status_code=409)
        if isinstance(exc, Conflict):
            return JSONResponse({"error": "job_or_artifact_changed"}, status_code=409)
        if isinstance(exc, Unavailable):
            return JSONResponse({"error": "apply_unavailable"}, status_code=503)
    except ImportError:
        pass
    if isinstance(exc, ValueError):
        return JSONResponse({"error": "invalid_or_changed_application"}, status_code=409)
    return JSONResponse({"error": "apply_unavailable"}, status_code=503)


def routes(adapter, *, origin, token, desktop_guard=None):
    """Exact owner/origin is enforced by app boundary plus per-route form checks."""
    expected = {
        "resume": {"expected_status", "csrf_token"},
        "generate": {"contact", "expected_status", "csrf_token", "operation_id"},
        "confirm": {"contact", "artifact_id", "expected_status", "csrf_token", "operation_id", "message_sent", "pdf_reviewed"},
        "milestone": {"artifact_id", "expected_status", "csrf_token", "milestone", "recorded"},
    }

    manual = getattr(adapter, "manual_only", False)
    if manual:
        expected = {
            "resume": {"expected_status", "csrf_token"},
            "confirm": {"expected_status", "csrf_token", "operation_id", "message_sent"},
            "milestone": {"artifact_id", "expected_status", "csrf_token", "milestone", "recorded", "expected_revision"},
        }

    async def post(request: Request):
        path = request.scope["path"]
        action = path.rsplit("/", 1)[-1]
        job_id = request.path_params["job_id"]
        canonical = f"/jobs/{job_id}/apply/{action}"
        if (path != canonical or request.scope.get("raw_path", canonical.encode()) != canonical.encode()
                or request.scope.get("query_string")
                or request.headers.getlist("origin") != [origin]
                or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"])):
            return Response(status_code=403)
        if request.headers.getlist("content-type") != ["application/x-www-form-urlencoded"]:
            return Response(status_code=400)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            pairs = parse_qsl(body.decode("utf-8"), strict_parsing=True, keep_blank_values=True,
                              errors="strict", max_num_fields=7)
            fields = dict(pairs)
            allowed = expected[action]
            guarded = desktop_guard is not None and manual and action == "confirm" and "expected_view" in fields
            if guarded:
                allowed = allowed | {"expected_view"}
                if fields["expected_view"] not in {"", "relevant", "possible", "reviewed", "applied"}:
                    return Response(status_code=400)
            if len(pairs) != len(allowed) or set(fields) != allowed:
                return Response(status_code=400)
            stage, csrf = fields["expected_status"], fields["csrf_token"]
            if stage not in _STATES or not csrf.isascii() or not hmac.compare_digest(csrf, token(job_id, stage)):
                return Response(status_code=403)
            for key in ("artifact_id", "operation_id"):
                if key in fields and not _TOKEN.fullmatch(fields[key]):
                    return Response(status_code=400)
            if "contact" in fields and (not fields["contact"].strip() or len(fields["contact"]) > 120
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in fields["contact"])):
                return Response(status_code=400)
            if action == "confirm" and (fields["message_sent"] not in ({"yes","no"} if manual else {"yes"}) or (not manual and fields["pdf_reviewed"] != "yes")):
                return Response(status_code=400)
            if action == "milestone" and (fields["milestone"] not in
                    ({"contact_replied", "referral_email_received", "message_sent"} if manual else {"contact_replied", "referral_email_received"}) or fields["recorded"] not in ({"yes", "no"} if manual else {"yes"})):
                return Response(status_code=400)
            if manual and action == "milestone" and not re.fullmatch(r"0|[1-9][0-9]{0,9}", fields["expected_revision"]):
                return Response(status_code=400)
        except (UnicodeError, ValueError, KeyError):
            return Response(status_code=400)
        try:
            perform = desktop_guard if guarded else adapter.perform
            return JSONResponse(await run_in_threadpool(perform, job_id, action, fields))
        except Exception as exc:
            return _error(exc)

    def download(request: Request):
        job_id, artifact = request.path_params["job_id"], request.path_params["artifact_id"]
        canonical = f"/jobs/{job_id}/apply/pdf/{artifact}"
        if (request.scope.get("query_string") or request.scope.get("raw_path", canonical.encode()) != canonical.encode()
                or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"], ["none"])):
            return Response(status_code=403)
        try:
            return adapter.pdf(job_id, artifact)
        except Exception:
            return Response(status_code=404, headers={"Cache-Control": "no-store"})

    return [Route("/jobs/{job_id:int}/apply/" + action, post, methods=["POST"])
            for action in expected] + ([] if manual else [Route("/jobs/{job_id:int}/apply/pdf/{artifact_id}", download, methods=["GET"])])
