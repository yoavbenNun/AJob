"""Explicit opt-in, single-request OpenAI ordering provider.

No resume text, paths, posting text, contact details or user IDs cross this
boundary. Topic combinations are pseudonymous, not anonymous. No model call
occurs on import, initialization, dashboard load or missing credential.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from typing import Callable
from uuid import UUID

import httpx

from src.resume.evidence_tailoring import Topic

MODEL = "gpt-6.3-astra"
ENDPOINT = "https://api.openai.com/v1/responses"
CREDENTIAL_TARGET = "AJob-OpenAI-Apply"
MAX_INPUT_TOKENS = 8_000
MAX_OUTPUT_TOKENS = 2_000
# Standard short-context, USD micros per token. Ignore caching discounts.
INPUT_MICROS = 8
OUTPUT_MICROS = 40
RESERVATION_MICROS = MAX_INPUT_TOKENS * INPUT_MICROS + MAX_OUTPUT_TOKENS * OUTPUT_MICROS
BUDGET_MICROS = 5_000_000
MAX_BODY_BYTES = 4_096
MAX_RESPONSE_BYTES = 65_536
_MARKER = "ajob-openai-ordering-budget-v1"
_INSTRUCTIONS = (
    "Rank all supplied fact IDs by relevance to the target topic tags, highest first. "
    "Use the original order to break ties. Return JSON only. Return the exact request_id "
    "and a complete permutation of the IDs. Do not generate text, facts or qualifications."
)


class OrderingUnavailable(RuntimeError):
    """Fixed safe message, no raw response/request/secret in exception text."""


class OrderingNotStarted(OrderingUnavailable):
    """No HTTP model request was attempted. A later explicit retry is safe."""


def _windows_private_acl(path: Path) -> None:
    """Only current Windows user and SYSTEM may have access to this object."""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kern = ctypes.WinDLL("kernel32", use_last_error=True)

    def bind(lib, name, restype, argtypes):
        fn = getattr(lib, name)
        fn.restype = restype
        fn.argtypes = argtypes
        return fn

    ptr = ctypes.c_void_p
    dword = wintypes.DWORD
    get_process = bind(kern, "GetCurrentProcess", wintypes.HANDLE, [])
    close = bind(kern, "CloseHandle", wintypes.BOOL, [wintypes.HANDLE])
    local_free = bind(kern, "LocalFree", ptr, [ptr])
    open_token = bind(adv, "OpenProcessToken", wintypes.BOOL,
                      [wintypes.HANDLE, dword, ctypes.POINTER(wintypes.HANDLE)])
    token_info = bind(adv, "GetTokenInformation", wintypes.BOOL,
                      [wintypes.HANDLE, ctypes.c_int, ptr, dword, ctypes.POINTER(dword)])
    equal = bind(adv, "EqualSid", wintypes.BOOL, [ptr, ptr])
    system_sid = bind(adv, "CreateWellKnownSid", wintypes.BOOL,
                      [ctypes.c_int, ptr, ptr, ctypes.POINTER(dword)])
    get_security = bind(adv, "GetNamedSecurityInfoW", dword,
                        [wintypes.LPWSTR, ctypes.c_int, dword,
                         ctypes.POINTER(ptr), ptr, ctypes.POINTER(ptr), ptr, ctypes.POINTER(ptr)])
    get_ace = bind(adv, "GetAce", wintypes.BOOL, [ptr, dword, ctypes.POINTER(ptr)])

    class AclHeader(ctypes.Structure):
        _fields_ = [("revision", ctypes.c_ubyte), ("reserved", ctypes.c_ubyte),
                    ("size", ctypes.c_ushort), ("count", ctypes.c_ushort),
                    ("reserved2", ctypes.c_ushort)]

    token = wintypes.HANDLE()
    owner, dacl, descriptor = ptr(), ptr(), ptr()
    fail = OrderingUnavailable("Local budget directory or file is not owner-private.")
    try:
        if not open_token(get_process(), 0x0008, ctypes.byref(token)):
            raise fail
        needed = dword()
        token_info(token, 1, None, 0, ctypes.byref(needed))
        if not 0 < needed.value <= 4096:
            raise fail
        buf = ctypes.create_string_buffer(needed.value)
        if not token_info(token, 1, buf, needed.value, ctypes.byref(needed)):
            raise fail
        current_sid = ctypes.cast(buf, ctypes.POINTER(ptr)).contents
        sys_buf = ctypes.create_string_buffer(68)
        sys_size = dword(len(sys_buf))
        if not system_sid(22, None, sys_buf, ctypes.byref(sys_size)):  # WinLocalSystemSid
            raise fail
        if get_security(str(path), 1, 5, ctypes.byref(owner), None,
                        ctypes.byref(dacl), None, ctypes.byref(descriptor)) != 0:
            raise fail
        if not owner.value or not dacl.value or not equal(owner, current_sid):
            raise fail
        header = ctypes.cast(dacl, ctypes.POINTER(AclHeader)).contents
        if not 1 <= header.count <= 8:
            raise fail
        # ACCESS_ALLOWED_ACE starts with 4-byte header, mask, then SID.
        # Any object/conditional/deny ACE or other principal fails closed.
        owner_allowed = False
        for index in range(header.count):
            ace = ptr()
            if not get_ace(dacl, index, ctypes.byref(ace)) or not ace.value:
                raise fail
            ace_type, ace_flags = ctypes.string_at(ace, 2)
            if ace_type != 0:
                raise fail
            sid = ptr(ace.value + 8)
            if equal(sid, current_sid):
                owner_allowed = owner_allowed or not bool(ace_flags & 8)  # not inherit-only
            elif not equal(sid, sys_buf):
                raise fail
        if not owner_allowed:
            raise fail
    finally:
        if descriptor.value:
            local_free(descriptor)
        if token.value:
            close(token)


def windows_budget_path() -> Path:
    """Resolve the actual current-user Windows Known Folder; no OS env trust."""
    if os.name != "nt":
        raise OrderingUnavailable("The Apply budget requires Windows.")
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    ole = ctypes.WinDLL("ole32", use_last_error=True)
    get = shell.SHGetKnownFolderPath
    get.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                    ctypes.POINTER(ctypes.c_void_p)]
    get.restype = ctypes.c_long
    free = ole.CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    # FOLDERID_LocalAppData, the same current-user folder as composition/setup.
    folder = (ctypes.c_ubyte * 16).from_buffer_copy(
        UUID("F1B32785-6FBA-4FCF-9D55-7B8E7F157091").bytes_le)
    ptr = ctypes.c_void_p()
    try:
        if get(ctypes.byref(folder), 0, None, ctypes.byref(ptr)) != 0 or not ptr.value:
            raise OrderingUnavailable("Windows private application directory is unavailable.")
        path = Path(ctypes.wstring_at(ptr))
        if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
            raise OrderingUnavailable("Windows private application directory is invalid.")
        return path / "AJobApplyPrivate" / "openai-budget.sqlite3"
    finally:
        if ptr.value:
            free(ptr)



def _private_path(path: Path, *, exists: bool = True) -> None:
    """Reject redirected/special files. Provision private OS ACL out of band."""
    if not path.is_absolute() or path.parent == path:
        raise OrderingUnavailable("Local budget path is invalid.")
    for part in (path.parent, *path.parent.parents):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or part.is_symlink() or (
            getattr(info, "st_file_attributes", 0) & 0x400
        ):
            raise OrderingUnavailable("Local budget path is redirected.")
    if os.name == "nt":
        _windows_private_acl(path.parent)
    else:
        info = path.parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OrderingUnavailable("Local budget directory is not private.")
    if exists:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or path.is_symlink() or (
            getattr(info, "st_file_attributes", 0) & 0x400
        ) or info.st_nlink != 1:
            raise OrderingUnavailable("Local budget file is redirected.")
        if os.name == "nt":
            _windows_private_acl(path)
        elif info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OrderingUnavailable("Local budget file is not private.")


class BudgetLedger:
    """Persistent fail-closed reservations; never created/reset during normal use.

    A failed request consumes its entire reservation because it might have
    been processed/billed despite a timeout. Maximum 34 reservations at $5.
    Only random per-request nonces are recorded, not topics or provider output.
    This is an application-level safety limit, not a global account spend limit.
    """

    def __init__(self, path: Path):
        self.path = Path(path)

    @classmethod
    def initialize(cls, path: Path, *, approved: bool = False) -> BudgetLedger:
        if approved is not True:
            raise PermissionError("Explicit local budget provisioning required.")
        path = Path(path)
        try:
            _private_path(path, exists=False)
            # Exclusive creation: no reset/truncate of an existing ledger.
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            _private_path(path)
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(
                    "CREATE TABLE ledger (id INTEGER PRIMARY KEY CHECK(id=1), "
                    "marker TEXT NOT NULL, blocked INTEGER NOT NULL CHECK(blocked IN (0,1)));"
                    "CREATE TABLE reservations (nonce TEXT PRIMARY KEY, micros INTEGER NOT NULL "
                    "CHECK(micros=144000));"
                )
                db.execute("INSERT INTO ledger VALUES (1,?,0)", (_MARKER,))
        except (OSError, sqlite3.Error):
            raise OrderingUnavailable("Could not initialize a new private budget.") from None
        return cls(path)

    @contextmanager
    def _connect(self):
        try:
            _private_path(self.path)
            # Existing file only; mode=rw forbids accidental implicit reset.
            db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=3)
            db.execute("PRAGMA trusted_schema=OFF")
        except (sqlite3.Error, OSError, ValueError):
            raise OrderingUnavailable("Existing local budget is unavailable.") from None
        with closing(db), db:
            yield db

    def reserve(self, nonce: str) -> None:
        if type(nonce) is not str or re.fullmatch(r"[0-9a-f]{32}", nonce) is None:
            raise OrderingUnavailable("Invalid request identifier.")
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT marker,blocked FROM ledger WHERE id=1").fetchone() != (_MARKER, 0):
                    raise OrderingUnavailable("Local budget is blocked or invalid.")
                count, total = db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(micros),0) FROM reservations"
                ).fetchone()
                if total != count * RESERVATION_MICROS:
                    raise OrderingUnavailable("Local budget integrity check failed.")
                if total + RESERVATION_MICROS > BUDGET_MICROS:
                    raise OrderingUnavailable("Local $5 Apply allowance exhausted.")
                db.execute("INSERT INTO reservations VALUES (?,?)", (nonce, RESERVATION_MICROS))
        except sqlite3.IntegrityError:
            raise OrderingUnavailable("This request was already reserved; no automatic retry.") from None
        except sqlite3.Error:
            raise OrderingUnavailable("Could not reserve local Apply allowance.") from None

    def block(self) -> None:
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                result = db.execute("UPDATE ledger SET blocked=1 WHERE id=1 AND marker=?", (_MARKER,))
                if result.rowcount != 1:
                    raise OrderingUnavailable("Local budget integrity check failed.")
        except sqlite3.Error:
            raise OrderingUnavailable("Local budget could not be blocked.") from None

    def reserved_micros(self) -> int:
        try:
            with self._connect() as db:
                if db.execute("SELECT marker FROM ledger WHERE id=1").fetchone() != (_MARKER,):
                    raise OrderingUnavailable("Local budget integrity check failed.")
                return db.execute("SELECT COALESCE(SUM(micros),0) FROM reservations").fetchone()[0]
        except sqlite3.Error:
            raise OrderingUnavailable("Local budget is unavailable.") from None


def _read_windows_key() -> str:
    """Read only the named generic credential for the current Windows user."""
    if os.name != "nt":
        raise OrderingUnavailable("Windows Apply credential is unavailable.")

    class Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    wincred = ctypes.WinDLL("Advapi32", use_last_error=True)
    read = wincred.CredReadW
    read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                     ctypes.POINTER(ctypes.POINTER(Credential))]
    read.restype = wintypes.BOOL
    free = wincred.CredFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    record = ctypes.POINTER(Credential)()
    if not read(CREDENTIAL_TARGET, 1, 0, ctypes.byref(record)):
        raise OrderingUnavailable("Apply API credential is missing.")
    try:
        value = record.contents
        if value.Type != 1 or not 0 < value.CredentialBlobSize <= 4096:
            raise OrderingUnavailable("Apply API credential is invalid.")
        # Credentials entered using the Windows UI are Unicode strings.
        try:
            key = ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize).decode("utf-16-le")
        except UnicodeError:
            raise OrderingUnavailable("Apply API credential is invalid.") from None
        return key.rstrip("\x00")
    finally:
        free(record)


def _validated_request(request: object) -> dict:
    """Reconstruct a canonical closed wire payload, even for direct calls."""
    topics = {topic.value for topic in Topic}

    def checked_tags(raw: object) -> list[str]:
        if (type(raw) is not list or not 1 <= len(raw) <= len(topics)
                or any(type(tag) is not str or tag not in topics for tag in raw)
                or len(raw) != len(set(raw))):
            raise OrderingUnavailable("Invalid topic tags.")
        return list(raw)

    if type(request) is not dict or set(request) != {"request_id", "target_topics", "facts"}:
        raise OrderingUnavailable("Invalid ordering request.")
    nonce = request["request_id"]
    if type(nonce) is not str or re.fullmatch(r"[0-9a-f]{32}", nonce) is None:
        raise OrderingUnavailable("Invalid ordering request identifier.")
    facts = request["facts"]
    if type(facts) is not list or not 2 <= len(facts) <= 8:
        raise OrderingUnavailable("Invalid ordering facts.")
    clean = []
    for index, fact in enumerate(facts):
        expected = f"f{index}"
        if type(fact) is not dict or set(fact) != {"id", "topics"} or type(fact["id"]) is not str or fact["id"] != expected:
            raise OrderingUnavailable("Invalid ordering fact identifier.")
        clean.append({"id": expected, "topics": checked_tags(fact["topics"])})
    return {"request_id": nonce, "target_topics": checked_tags(request["target_topics"]), "facts": clean}


def _body(request: dict) -> bytes:
    ids = [fact["id"] for fact in request["facts"]]
    data = {
        "model": MODEL,
        "store": False,
        "service_tier": "default",
        "reasoning": {"effort": "low"},
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "instructions": _INSTRUCTIONS,
        "input": json.dumps(request, ensure_ascii=True, separators=(",", ":")),
        "text": {"format": {"type": "json_schema", "name": "fact_order", "strict": True,
            "schema": {"type": "object", "additionalProperties": False,
                "properties": {"request_id": {"type": "string", "enum": [request["request_id"]]},
                    "ordered_fact_ids": {"type": "array", "items": {"type": "string", "enum": ids}}},
                "required": ["request_id", "ordered_fact_ids"]}}},
    }
    encoded = json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if not 0 < len(encoded) <= MAX_BODY_BYTES:
        raise OrderingUnavailable("Ordering request exceeds its small fixed budget.")
    return encoded


def _json_no_duplicates(data: bytes | str) -> object:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    def invalid(value):
        raise ValueError("non-finite JSON")
    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


def _extract(response: object, request: dict, ledger: BudgetLedger) -> dict:
    if type(response) is not dict:
        raise OrderingUnavailable("Unexpected response envelope.")
    model = response.get("model")
    if (type(model) is not str or not re.fullmatch(r"gpt-6\.3-astra(?:-\d{4}-\d{2}-\d{2})?", model)
            or response.get("service_tier") not in (None, "default")):
        ledger.block()
        raise OrderingUnavailable("Unexpected model or pricing tier; further requests blocked.")
    usage = response.get("usage")
    if type(usage) is not dict:
        raise OrderingUnavailable("Response usage is unavailable.")
    in_tokens, out_tokens = usage.get("input_tokens"), usage.get("output_tokens")
    if (type(in_tokens) is not int or type(out_tokens) is not int
            or in_tokens < 0 or out_tokens < 0):
        raise OrderingUnavailable("Response usage is invalid.")
    if in_tokens > MAX_INPUT_TOKENS or out_tokens > MAX_OUTPUT_TOKENS:
        ledger.block()
        raise OrderingUnavailable("Unexpected token usage; further requests blocked.")
    if response.get("status") != "completed" or response.get("error") is not None:
        raise OrderingUnavailable("Model did not complete the request.")
    output = response.get("output")
    if type(output) is not list or not 1 <= len(output) <= 8:
        raise OrderingUnavailable("Unexpected model output.")
    messages = []
    for item in output:
        if type(item) is not dict or item.get("type") not in ("reasoning", "message"):
            raise OrderingUnavailable("Unexpected model output item.")
        if item["type"] == "message":
            messages.append(item)
    if len(messages) != 1:
        raise OrderingUnavailable("Expected one ordering response.")
    message = messages[0]
    content = message.get("content")
    if (message.get("role") != "assistant" or message.get("status") != "completed"
            or type(content) is not list or len(content) != 1
            or type(content[0]) is not dict or content[0].get("type") != "output_text"):
        raise OrderingUnavailable("Model refused or returned no complete ordering.")
    raw = content[0].get("text")
    if type(raw) is not str or len(raw) > 2048:
        raise OrderingUnavailable("Unexpected ordering output size.")
    try:
        result = _json_no_duplicates(raw)
    except (ValueError, RecursionError):
        raise OrderingUnavailable("Invalid ordering JSON.") from None
    expected = [fact["id"] for fact in request["facts"]]
    if type(result) is not dict or set(result) != {"request_id", "ordered_fact_ids"} or result["request_id"] != request["request_id"]:
        raise OrderingUnavailable("Ordering response did not bind this request.")
    ids = result["ordered_fact_ids"]
    if (type(ids) is not list or len(ids) != len(expected)
            or any(type(value) is not str for value in ids) or set(ids) != set(expected)):
        raise OrderingUnavailable("Ordering response is not a complete permutation.")
    return {"request_id": request["request_id"], "ordered_fact_ids": list(ids)}


class OpenAIOrderingProvider:
    """Injected only by an independently approved server-side Apply route."""

    def __init__(self, ledger: BudgetLedger, *, enabled: bool = False,
                 credential: Callable[[], str] = _read_windows_key,
                 transport: httpx.BaseTransport | None = None):
        self._ledger = ledger
        self._enabled = enabled is True
        self._credential = credential
        self._transport = transport

    def suggest_order(self, request: dict) -> object:
        if not self._enabled:
            raise PermissionError("OpenAI Apply provider is disabled.")
        try:
            request = _validated_request(request)
            body = _body(request)
            try:
                key = self._credential()
            except Exception:
                raise OrderingUnavailable("Apply API credential is unavailable.") from None
            if type(key) is not str or not re.fullmatch(r"sk-[A-Za-z0-9_-]{16,500}", key):
                raise OrderingUnavailable("Apply API credential is invalid.")
            self._ledger.reserve(request["request_id"])
        except OrderingUnavailable as error:
            # Everything above precedes client creation and HTTP transmission.
            # The reservation may conservatively remain even if a local
            # commit error occurred, but no paid request could have happened.
            raise OrderingNotStarted(str(error)) from None
        # One request only. No environment proxy, redirect, SDK retry, tool,
        # upload, response-chain, model fallback, premium tier or cached write.
        try:
            with httpx.Client(
                transport=self._transport or httpx.HTTPTransport(retries=0, verify=True, trust_env=False),
                timeout=httpx.Timeout(30.0, connect=10.0), trust_env=False,
                follow_redirects=False,
            ) as client:
                deadline = time.monotonic() + 60
                with client.stream("POST", ENDPOINT, content=body, headers={
                    "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                    "Accept": "application/json", "Accept-Encoding": "identity",
                }) as reply:
                    if reply.status_code != 200:
                        # Do not parse server messages or disclose body/account/key.
                        raise OrderingUnavailable("Model request failed; no automatic retry.")
                    if reply.headers.get("content-encoding", "identity").lower() != "identity":
                        raise OrderingUnavailable("Unexpected response encoding.")
                    result = bytearray()
                    for chunk in reply.iter_raw():
                        if time.monotonic() > deadline:
                            raise OrderingUnavailable("Model response timed out; no automatic retry.")
                        if len(result) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise OrderingUnavailable("Model response exceeded size limit.")
                        result.extend(chunk)
        except (httpx.HTTPError, httpx.StreamError, OSError):
            raise OrderingUnavailable("Model request did not finish; no automatic retry.") from None
        finally:
            del key
        try:
            response = _json_no_duplicates(bytes(result))
        except (ValueError, UnicodeError, RecursionError):
            raise OrderingUnavailable("Invalid model response.") from None
        return _extract(response, request, self._ledger)
