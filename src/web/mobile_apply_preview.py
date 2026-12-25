"""Synthetic mobile Apply preview. No production credentials, files, or sends."""
import hmac
import re
from urllib.parse import parse_qsl

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

PREVIEW_HOST = "preview.example.ts.net"
PREVIEW_OWNER = "demo@example.test"


def routes(preview, access, status_token):
    """Use the same strict owner boundary, exact origin and per-job CSRF."""
    async def fields(request, expected_fields):
        if (request.scope["query_string"] or request.headers.getlist("origin") != [f"https://{access.host}"]
                or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"])):
            raise HTTPException(403, "Forbidden")
        if request.headers.getlist("content-type") != ["application/x-www-form-urlencoded"]:
            raise HTTPException(400, "Invalid form content type")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 4096:
                raise HTTPException(413, "Request too large")
            data.extend(chunk)
        try:
            items = parse_qsl(data.decode("utf-8"), strict_parsing=True, keep_blank_values=True,
                              errors="strict", max_num_fields=6)
        except (UnicodeError, ValueError):
            raise HTTPException(400, "Invalid preview request") from None
        values = dict(items)
        if len(items) != len(expected_fields) or set(values) != set(expected_fields):
            raise HTTPException(400, "Invalid preview request")
        token, expected = values["csrf_token"], values["expected_status"]
        if (expected not in ("new", "reviewed", "applied") or not re.fullmatch(r"[0-9a-f]{64}", token)
                or not hmac.compare_digest(token, status_token(request.path_params["job_id"], expected))):
            raise HTTPException(403, "Forbidden")
        return values

    async def generate(request):
        data = await fields(request, ("contact", "expected_status", "csrf_token"))
        job_id = request.path_params["job_id"]
        identifier = await run_in_threadpool(preview.generate, job_id, data["contact"], data["expected_status"])
        return JSONResponse({"artifact_id": identifier})

    async def confirm(request):
        data = await fields(request, ("contact", "expected_status", "csrf_token", "artifact_id", "message_sent"))
        job_id = request.path_params["job_id"]
        await run_in_threadpool(preview.confirm, job_id, data["contact"], data["artifact_id"],
                                data["expected_status"], data["message_sent"])
        return JSONResponse({"status": "applied"})

    async def milestone(request):
        data = await fields(request, ("artifact_id", "expected_status", "csrf_token", "milestone", "recorded"))
        await run_in_threadpool(preview.record_milestone, request.path_params["job_id"], data["artifact_id"],
                                data["expected_status"], data["milestone"], data["recorded"])
        return JSONResponse({"recorded": data["milestone"]})

    def pdf(request):
        if request.scope["query_string"]:
            raise HTTPException(400, "Invalid download request")
        return preview.download(request.path_params["job_id"], request.path_params["artifact_id"])

    return [Route("/jobs/{job_id:int}/apply-preview/" + name, func, methods=["POST"])
            for name, func in (("generate", generate), ("confirm", confirm), ("milestone", milestone))] + [
                Route("/jobs/{job_id:int}/apply-preview/pdf/{artifact_id}", pdf, methods=["GET"])]


def create_mobile_preview(preview):
    from contextlib import closing
    import sqlite3
    from src.web.desktop_apply_preview import DesktopApplyPreview
    from src.web.mobile import MobileAccess, create_mobile_app
    if not isinstance(preview, DesktopApplyPreview):
        raise ValueError("Use a new synthetic preview fixture")
    # Only the new demo DB gets representative stored reasons for the existing
    # card renderer; never a production migration or normal scanner decision.
    with closing(sqlite3.connect(preview.database_path)) as db, db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(job_postings)")}
        if "stage_a_classification" not in columns:
            db.execute("ALTER TABLE job_postings ADD COLUMN stage_a_classification TEXT")
        if "stage_a_reason" not in columns:
            db.execute("ALTER TABLE job_postings ADD COLUMN stage_a_reason TEXT")
        db.execute("UPDATE job_postings SET stage_a_classification='possible', stage_a_reason='confirm_study_evidence' WHERE id=?",
                   (preview.job_ids[1],))
    return create_mobile_app(preview.repository, MobileAccess(PREVIEW_HOST, PREVIEW_OWNER),
                             apply_preview=preview)


def preview_loopback(app, port):
    """Local-only synthetic proxy for browser demos, never used by installed AJob."""
    host = f"127.0.0.1:{port}".encode("ascii")
    origin = b"http://" + host

    async def wrapped(scope, receive, send):
        if scope["type"] == "lifespan":
            return await app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        headers = scope.get("headers", [])
        values = lambda name: [value for key, value in headers if key == name]
        client = scope.get("client")
        if (not client or client[0] != "127.0.0.1" or values(b"host") != [host]
                or any(key in {b"tailscale-user-login", b"x-forwarded-proto", b"tailscale-funnel-request"}
                       for key, _ in headers)
                or (values(b"origin") and values(b"origin") != [origin])
                or values(b"sec-fetch-site") not in ([], [b"same-origin"], [b"none"])):
            return await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
        rewritten = [(key, value) for key, value in headers if key not in {b"host", b"origin"}]
        if values(b"origin"):
            rewritten.append((b"origin", ("https://" + PREVIEW_HOST).encode("ascii")))
        rewritten.extend([(b"host", PREVIEW_HOST.encode("ascii")),
                          (b"tailscale-user-login", PREVIEW_OWNER.encode("ascii")),
                          (b"x-forwarded-proto", b"https")])
        return await app({**scope, "headers": rewritten}, receive, send)

    return wrapped
