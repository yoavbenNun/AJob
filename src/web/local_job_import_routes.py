"""Bounded same-origin request shared by the two private dashboard adapters."""
import hmac
import json

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from src.web.local_job_import import ImportError

MAX_FORM = 85_000


async def import_job(request, jobs, token, origin):
    def error(message, code):
        return JSONResponse({"message": message}, status_code=code)
    if request.headers.getlist("origin") != [origin]:
        return error("This request must come from the dashboard.", 403)
    if request.headers.getlist("content-type") != ["application/json"]:
        return error("Invalid request.", 400)
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > MAX_FORM:
            return error("The posting is too large.", 413)
        body.extend(part)
    try:
        fields = json.loads(body)
    except (ValueError, RecursionError):
        return error("Invalid request.", 400)
    allowed = {"token", "url", "title", "company", "location", "description", "requirements"}
    if (not isinstance(fields, dict) or set(fields) - allowed
            or any(not isinstance(value, str) for value in fields.values())):
        return error("Invalid request.", 400)
    if not hmac.compare_digest(fields.pop("token", "").encode(), token.encode()):
        return error("Refresh the dashboard and try again.", 403)
    try:
        if not await run_in_threadpool(jobs.add, fields):
            return error("This job is already in AJob.", 409)
    except ImportError as exc:
        return error(str(exc), 422)
    except Exception:
        return error("The job could not be saved. Try again.", 503)
    return JSONResponse({"added": True}, status_code=201)
