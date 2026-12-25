"""Owner-approved, local-only composition for the real Apply workflow.

No config, CV, provider credentials, storage or network are touched when disabled.
The encrypted mapping is provisioned separately after genuine owner review.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import uuid

from src.applications.shared_apply import JobSnapshot, PreparedPDF, RenderNotStarted, Unavailable
from src.applications.apply_windows_store import DPAPIProtector, PrivateWindowsGuard, open_windows
from src.resume.evidence_tailoring import Topic, suggest_ordering
from src.resume.openai_ordering import BudgetLedger, OpenAIOrderingProvider
from src.resume.pdf_evidence_tailoring import (
    PdfApprovedVariant, PdfLineSlot, PdfVariantGroup, PdfVariantMapping, PopplerPdfValidator,
    approve_pdf_variant_mapping, prepare_mapped_pdf_variants, build_candidate_variant_pdf,
)
from src.web.real_apply import RealApplyAdapter

FLAG = "AJOB_REAL_APPLY"
MAPPING_NAME = "approved-pdf-mapping.dpapi"
_LEDGER_NAME = "openai-budget.sqlite3"
_STORE_NAME = "applications-v1.sqlite3"
_MAX_MAPPING = 64 * 1024
_MAX_SOURCE = 2_000_000
_DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
_PUBLIC_FAILURE = "Real Apply setup is unavailable. Check the approved local setup."


def configured_enabled() -> bool:
    return os.environ.get(FLAG) == "1"


def private_root() -> Path:
    """Resolve the actual current-user Windows Known Folder, not an env path."""
    if os.name != "nt":
        raise Unavailable(_PUBLIC_FAILURE)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    ole = ctypes.WinDLL("ole32", use_last_error=True)
    get = shell.SHGetKnownFolderPath
    get.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                    ctypes.POINTER(ctypes.c_void_p)]
    get.restype = ctypes.c_long
    free = ole.CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    folder_id = (ctypes.c_ubyte * 16).from_buffer_copy(
        uuid.UUID("F1B32785-6FBA-4FCF-9D55-7B8E7F157091").bytes_le)
    ptr = ctypes.c_void_p()
    try:
        if get(ctypes.byref(folder_id), 0, None, ctypes.byref(ptr)) != 0 or not ptr.value:
            raise Unavailable(_PUBLIC_FAILURE)
        return Path(ctypes.wstring_at(ptr)) / "AJobApplyPrivate"
    finally:
        if ptr.value:
            free(ptr)


def _require(condition):
    if not condition:
        raise ValueError(_PUBLIC_FAILURE)


def _keys(value, keys):
    _require(type(value) is dict and set(value) == set(keys))
    return value


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _digest(value):
    _require(type(value) is str and _DIGEST.fullmatch(value) is not None)
    return value


def _topics(value):
    _require(type(value) is list and 1 <= len(value) <= len(Topic))
    _require(all(type(v) is str for v in value) and len(set(value)) == len(value))
    return tuple(Topic(v) for v in value)


def _filename(value):
    _require(type(value) is str and 1 <= len(value) <= 200 and value == value.strip()
             and not value.startswith(".") and value.lower().endswith(".pdf")
             and not any(c in value for c in '\\/:*?<>|"') and all(ord(c) >= 32 and ord(c) != 127 for c in value))
    return value


@dataclass(frozen=True)
class Executable:
    path: Path
    digest: str


@dataclass(frozen=True)
class ReviewedMapping:
    source_filename: str
    mapping: PdfVariantMapping
    ppm: Executable
    text: Executable | None
    geometry: Executable | None


def _executable(value, name):
    _keys(value, {"path", "sha256"})
    raw = value["path"]
    _require(type(raw) is str and 1 <= len(raw) <= 1000 and not raw.startswith(("\\\\", "//"))
             and all(ord(c) >= 32 and ord(c) != 127 for c in raw))
    path = Path(raw)
    _require(path.is_absolute() and path.name.casefold() == name and ".." not in path.parts)
    return Executable(path, _digest(value["sha256"]))


def parse_reviewed_mapping(raw: bytes) -> ReviewedMapping:
    """Strict schema; raw is private owner-approved JSON after DPAPI decryption."""
    try:
        _require(type(raw) is bytes and 0 < len(raw) <= _MAX_MAPPING)
        cfg = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
        _keys(cfg, {"version", "owner_approved", "source_filename", "source_sha256", "renderers", "groups"})
        _require(type(cfg["version"]) is int and cfg["version"] == 1 and cfg["owner_approved"] is True)
        source_name, source_digest = _filename(cfg["source_filename"]), _digest(cfg["source_sha256"])
        rs = _keys(cfg["renderers"], {"pdftoppm", "pdftotext", "geometry_python"})
        _require((rs["pdftotext"] is None) != (rs["geometry_python"] is None))
        ppm = _executable(rs["pdftoppm"], "pdftoppm.exe")
        text = _executable(rs["pdftotext"], "pdftotext.exe") if rs["pdftotext"] is not None else None
        geometry = _executable(rs["geometry_python"], "python.exe") if rs["geometry_python"] is not None else None
        source_groups = cfg["groups"]
        _require(type(source_groups) is list and 1 <= len(source_groups) <= 4)
        groups, indexes, total = [], [], 0
        for group in source_groups:
            _keys(group, {"slots", "variants"})
            _require(type(group["slots"]) is list and 1 <= len(group["slots"]) <= 8)
            _require(type(group["variants"]) is list and 2 <= len(group["variants"]) <= 8)
            slots, variants = [], []
            for slot in group["slots"]:
                _keys(slot, {"operation_index", "topics"})
                pos = slot["operation_index"]
                _require(type(pos) is int and 0 <= pos < 5000)
                indexes.append(pos)
                slots.append(PdfLineSlot(pos, _topics(slot["topics"])))
            for variant in group["variants"]:
                _keys(variant, {"lines", "topics"})
                lines = variant["lines"]
                _require(type(lines) is list and len(lines) == len(slots))
                _require(all(type(line) is str and 0 < len(line) <= 300 and line == line.strip()
                             and all(ord(c) >= 32 and ord(c) != 127 for c in line) for line in lines))
                variants.append(PdfApprovedVariant(tuple(lines), _topics(variant["topics"])))
            total += len(variants)
            groups.append(PdfVariantGroup(tuple(slots), tuple(variants)))
        _require(indexes == sorted(set(indexes)) and 2 <= total <= 8)
        return ReviewedMapping(source_name, PdfVariantMapping(source_digest, tuple(groups)), ppm, text, geometry)
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError, OverflowError):
        raise ValueError(_PUBLIC_FAILURE) from None


def _local_path(path, *, regular=True):
    path = Path(path)
    _require(path.is_absolute() and not str(path).startswith(("\\\\", "//")) and ".." not in path.parts)
    for position in (*reversed(path.parents), path):
        info = position.lstat()
        _require(not position.is_symlink() and not getattr(info, "st_file_attributes", 0) & 0x400)
        if position != path or not regular:
            _require(stat.S_ISDIR(info.st_mode))
        else:
            _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return path


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _revision(info):
    return (*_identity(info), info.st_ctime_ns)


def _read_file(path: Path, limit: int) -> bytes:
    _local_path(path)
    before = path.lstat()
    _require(0 < before.st_size <= limit)
    with path.open("rb") as f:
        opened = os.fstat(f.fileno())
        _require(_identity(opened) == _identity(before))
        payload = f.read(limit + 1)
        _require(_revision(os.fstat(f.fileno())) == _revision(opened))
    _require(len(payload) == before.st_size and _revision(path.lstat()) == _revision(before))
    _local_path(path)
    return payload


def _check_executable(exe: Executable | None) -> Path | None:
    if exe is None:
        return None
    # Bound the verified executable hash without keeping executables in memory.
    path = _local_path(exe.path)
    before = path.lstat()
    _require(0 < before.st_size <= 200_000_000)
    digest = sha256()
    with path.open("rb") as f:
        opened = os.fstat(f.fileno())
        _require(_identity(opened) == _identity(before))
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
        _require(_revision(os.fstat(f.fileno())) == _revision(opened))
    _require(_revision(path.lstat()) == _revision(before) and digest.hexdigest() == exe.digest)
    return _local_path(path)


def load_local_mapping(root: Path, resume_directory: Path, *, guard, protector):
    """Load only the fixed protected mapping file; source is pinned to its basename."""
    file = root / MAPPING_NAME
    guard(root)
    guard(file)
    sealed = _read_file(file, _MAX_MAPPING + 4096)
    guard(file)
    settings = parse_reviewed_mapping(protector.open(sealed))
    directory = _local_path(Path(resume_directory), regular=False)
    source_path = directory / settings.source_filename
    source = _read_file(source_path, _MAX_SOURCE)
    _require(sha256(source).hexdigest() == settings.mapping.source_digest)
    validator = PopplerPdfValidator(_check_executable(settings.text), _check_executable(settings.ppm),
                                    _check_executable(settings.geometry))
    return settings, source_path, source, validator


# Fixed local topic lexicon. Neither raw job text nor evidence text is sent.
_TERMS = {
    Topic.SOFTWARE: r"\b(?:software|programming|developer|development)\b",
    Topic.EMBEDDED: r"\b(?:embedded|firmware|microcontroller|rtos|stm32)\b",
    Topic.VERIFICATION: r"\b(?:verification|formal verification|rtl verification|model checking)\b",
    Topic.TESTING: r"\b(?:testing|tests?|qa|validation|quality assurance)\b",
    Topic.PYTHON: r"\bpython\b",
    Topic.CPP: r"(?<!\w)(?:c\+\+|cpp)(?!\w)",
    Topic.C: r"(?<!\w)c(?:/c\+\+| language| programming| code| and c\+\+)(?!\w)|\bembedded c\b",
    Topic.SQL: r"\b(?:sql|postgresql|mysql)\b",
    Topic.LINUX: r"\b(?:linux|unix)\b",
    Topic.NETWORKING: r"\b(?:networking|tcp/ip|networks?|protocols?)\b",
    Topic.ALGORITHMS: r"\b(?:algorithm|algorithms|algorithmic)\b",
    Topic.DATA_STRUCTURES: r"\bdata structures?\b",
    Topic.HARDWARE: r"\b(?:hardware|fpga|asic|rtl|vlsi|digital design)\b",
    Topic.WEB: r"\b(?:web|frontend|backend|full.stack|rest api|http)\b",
    Topic.AUTOMATION: r"\b(?:automation|automated|ci/cd|devops)\b",
}


def target_topics(job):
    fields = (job.title, job.description, job.requirements)
    _require(all(type(value) is str for value in fields) and sum(map(len, fields)) <= 100_000)
    text = "\n".join(fields).casefold()
    return tuple(t for t, pattern in _TERMS.items() if re.search(pattern, text, re.ASCII))


class LocalVariantRenderer:
    """Paid call only after local, factual, exact-source preflight."""

    def __init__(self, load_mapping, read_canonical_job, provider):
        self.load_mapping = load_mapping
        self.read_canonical_job = read_canonical_job
        self.provider = provider

    def verify_original(self, digest):
        try:
            settings, _, source, _ = self.load_mapping()
            return settings.mapping.source_digest == digest and sha256(source).hexdigest() == digest
        except Exception:
            return False

    def _current(self, expected):
        job = self.read_canonical_job(expected.job_id)
        _require(job is not None and JobSnapshot.from_canonical_job(job) == expected)
        return job

    def __call__(self, expected: JobSnapshot):
        try:
            job = self._current(expected)
            settings, source_path, source, validator = self.load_mapping()
            target = target_topics(job)
            alternate_tags = {t for g in settings.mapping.groups for variant in g.variants[1:] for t in variant.topics}
            _require(bool(set(target) & alternate_tags))
            # Validate every reviewed alternative before billing; no generic fallback.
            approved = approve_pdf_variant_mapping(source, groups=settings.mapping.groups,
                                                    validator=validator, approved=True)
            _require(approved == settings.mapping)
            prepared = prepare_mapped_pdf_variants(source, approved, target_topics=target, validator=validator)
            self._current(expected)
            _require(sha256(_read_file(source_path, _MAX_SOURCE)).hexdigest() == approved.source_digest)
            _check_executable(settings.ppm); _check_executable(settings.text); _check_executable(settings.geometry)
        except Exception:
            # Definite no-provider/no-spend failure. Never disclose private paths or text.
            raise RenderNotStarted("The approved PDF setup or posting is no longer valid, or there is no appropriate confirmed topic.") from None
        # From here an exception can mean a charged request; persistence retains
        # unknown reservation, and the provider budget has its own durable guard.
        try:
            plan = suggest_ordering(prepared.ordering, self.provider, enabled=True)
            self._current(expected)
            _require(sha256(_read_file(source_path, _MAX_SOURCE)).hexdigest() == approved.source_digest)
            _check_executable(settings.ppm); _check_executable(settings.text); _check_executable(settings.geometry)
            candidate = build_candidate_variant_pdf(source, prepared, plan, validator=validator, approved=True)
            _require(sha256(_read_file(source_path, _MAX_SOURCE)).hexdigest() == approved.source_digest)
            return PreparedPDF(candidate, approved.source_digest)
        except Exception:
            raise Unavailable("The PDF generation outcome is uncertain; do not submit a new paid request.") from None


def compose_real_apply(*, enabled, resume_directory, read_canonical_job, compare_and_set):
    if enabled is not True:
        return None

    def read_snapshot(job_id):
        job = read_canonical_job(job_id)
        return JobSnapshot.from_canonical_job(job) if job is not None else None

    # Keep ordinary dashboards alive if the opt-in setup is invalid, but deny
    # paid generation/confirmation and legacy Applied transitions. Existing
    # records remain readable when the independent store is still healthy.
    store = None
    try:
        root = private_root()
        guard = PrivateWindowsGuard(root)
        protector = DPAPIProtector()
        store_file = root / _STORE_NAME
        guard(store_file)
        _require(store_file.is_file())  # never initialize at startup
        store = open_windows(root)
        ledger = BudgetLedger(root / _LEDGER_NAME)
        ledger.reserved_micros()  # verify existing ledger; do not reserve or read key
        loader = lambda: load_local_mapping(root, Path(resume_directory), guard=guard, protector=protector)
        loader()  # verify mapping/source pins and renderer paths before exposing Generate
        provider = OpenAIOrderingProvider(ledger, enabled=True)
        renderer = LocalVariantRenderer(loader, read_canonical_job, provider)
        return RealApplyAdapter(store, read_job=read_snapshot, compare_and_set=compare_and_set,
                                render=renderer, enabled=True, snapshot_from_job=JobSnapshot.from_canonical_job,
                                verify_original=renderer.verify_original)
    except Exception:
        def unavailable(_):
            raise RenderNotStarted(_PUBLIC_FAILURE)
        return RealApplyAdapter(store, read_job=read_snapshot, compare_and_set=compare_and_set,
                                render=unavailable, enabled=True, available=False,
                                snapshot_from_job=JobSnapshot.from_canonical_job, verify_original=lambda _: False)


def provision_reviewed_mapping(raw: bytes, *, resume_directory: Path, owner_reviewed=False):
    """One-time local provisioning only; caller must obtain genuine owner review.

    The caller supplies local JSON bytes in memory, never command line or logs.
    The owner-only root and budget/application stores are provisioned separately.
    Refuse to overwrite a previous mapping.
    """
    if owner_reviewed is not True:
        raise PermissionError("Explicit owner review required")
    try:
        root = private_root()
        guard, protector = PrivateWindowsGuard(root), DPAPIProtector()
        guard(root)
        settings = parse_reviewed_mapping(raw)
        directory = _local_path(Path(resume_directory), regular=False)
        source = _read_file(directory / settings.source_filename, _MAX_SOURCE)
        _require(sha256(source).hexdigest() == settings.mapping.source_digest)
        validator = PopplerPdfValidator(_check_executable(settings.text), _check_executable(settings.ppm),
                                        _check_executable(settings.geometry))
        _require(approve_pdf_variant_mapping(source, groups=settings.mapping.groups, validator=validator,
                                             approved=True) == settings.mapping)
        file = root / MAPPING_NAME
        guard(file)
        sealed = protector.seal(raw)
        _require(0 < len(sealed) <= _MAX_MAPPING + 4096)
        with file.open("xb") as f:
            f.write(sealed)
            f.flush()
            os.fsync(f.fileno())
        guard(file)
    except Exception:
        raise Unavailable(_PUBLIC_FAILURE) from None
