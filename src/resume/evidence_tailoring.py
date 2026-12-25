"""Disconnected, opt-in résumé ordering core. No network or storage adapters.

A provider receives only finite vocabulary skill/role tags and opaque IDs.
It may suggest a permutation of an explicitly selected set of existing facts;
it cannot author, delete, or add any text. Actual PDF rendering and independent
layout validation are activation blockers, not a generic export fallback.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from io import BytesIO
from secrets import token_hex
import re
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import stat
import struct
import zlib
import unicodedata
from lxml import etree
from typing import Protocol

from docx import Document
from docx.oxml.ns import qn


class Topic(str, Enum):
    """Closed, non-identifying vocabulary. No externally supplied text."""

    SOFTWARE = "software"
    EMBEDDED = "embedded"
    VERIFICATION = "verification"
    TESTING = "testing"
    PYTHON = "python"
    CPP = "cpp"
    C = "c"
    SQL = "sql"
    LINUX = "linux"
    NETWORKING = "networking"
    ALGORITHMS = "algorithms"
    DATA_STRUCTURES = "data_structures"
    HARDWARE = "hardware"
    WEB = "web"
    AUTOMATION = "automation"


@dataclass(frozen=True, slots=True)
class EvidenceSlot:
    """Local reviewer-selected paragraph and confirmed topic tags."""

    paragraph_index: int
    topics: tuple[Topic, ...]


@dataclass(frozen=True, slots=True)
class FactHint:
    id: str
    topics: tuple[Topic, ...]


@dataclass(frozen=True, slots=True)
class OrderingRequest:
    nonce: str
    target_topics: tuple[Topic, ...]
    facts: tuple[FactHint, ...]

    def to_payload(self) -> dict:
        return {
            "request_id": self.nonce,
            "target_topics": [topic.value for topic in self.target_topics],
            "facts": [
                {"id": fact.id, "topics": [topic.value for topic in fact.topics]}
                for fact in self.facts
            ],
        }


class OrderingProvider(Protocol):
    def suggest_order(self, request: dict) -> object: ...


@dataclass(frozen=True, slots=True)
class PreparedOrdering:
    request: OrderingRequest
    source_digest: str
    slots: tuple[EvidenceSlot, ...]
    # Local-only evidence. Never place this object in a provider call.
    source_text: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OrderingPlan:
    request_id: str
    source_digest: str
    ids: tuple[str, ...]


def _topics(values: tuple[Topic, ...]) -> tuple[Topic, ...]:
    if type(values) is not tuple or not 1 <= len(values) <= len(Topic):
        raise ValueError("Choose confirmed topic tags.")
    if any(type(value) is not Topic for value in values) or len(set(values)) != len(values):
        raise ValueError("Invalid or duplicate topic tags.")
    return values


def _properties(element, allowed):
    return tuple(child.tag for child in element) in allowed


def _plain_run(paragraph):
    # Reject hyperlinks, fields, drawings, line breaks, tracked changes and
    # split runs. Avoid silently rewriting formatting or unsupported structures.
    if not _properties(paragraph._p, ((qn("w:r"),), (qn("w:pPr"), qn("w:r")))):
        raise ValueError("Unsupported editable template paragraph.")
    run, = paragraph.runs
    if not _properties(run._r, ((qn("w:t"),), (qn("w:rPr"), qn("w:t")))):
        raise ValueError("Unsupported editable template run.")
    if not run.text.strip() or run.text != run.text.strip() or len(run.text) > 2000:
        raise ValueError("Empty or oversized evidence slot.")
    return run


def _style_signature(paragraph, run):
    ppr = paragraph._p.pPr
    rpr = run._r.rPr
    # c14n eliminates irrelevant lexical formatting; strict equality otherwise.
    from lxml import etree
    return tuple(etree.tostring(node, method="c14n") if node is not None else None
                 for node in (ppr, rpr))


_MAX_SOURCE_BYTES = 10_000_000
_MAX_PACKAGE_MEMBERS = 256
_MAX_MEMBER_BYTES = 16_000_000
_MAX_PACKAGE_BYTES = 40_000_000
_READ_CHUNK_BYTES = 64 * 1024


def _bounded_central_directory(source: bytes) -> int:
    # ZipFile builds its member list before callers can inspect infolist().
    # Bound even malformed archives before allocating directory entries.
    end = source.rfind(b"PK\x05\x06", max(0, len(source) - 65557))
    if end < 0 or end + 22 > len(source):
        raise ValueError("Missing document package directory.")
    disk, start_disk, disk_entries, count, size, offset, comment = struct.unpack_from(
        "<HHHHIIH", source, end + 4
    )
    if (disk or start_disk or disk_entries != count or not 0 < count <= _MAX_PACKAGE_MEMBERS
            or end + 22 + comment != len(source) or offset + size != end):
        raise ValueError("Unsupported document package member count or directory.")
    cursor = offset
    for _ in range(count):
        if cursor + 46 > end or source[cursor:cursor + 4] != b"PK\x01\x02":
            raise ValueError("Invalid document package directory.")
        name, extra, note = struct.unpack_from("<HHH", source, cursor + 28)
        cursor += 46 + name + extra + note
        if cursor > end:
            raise ValueError("Invalid document package directory entry.")
    if cursor != end:
        raise ValueError("Mismatched document package member count.")
    return count


def _preflight_docx(source: bytes) -> None:
    """Bound inflated document packages before python-docx or XML parsing."""

    if type(source) is not bytes or not 0 < len(source) <= _MAX_SOURCE_BYTES:
        raise ValueError("Unsupported editable template.")
    try:
        expected_count = _bounded_central_directory(source)
        with ZipFile(BytesIO(source)) as archive:
            members = archive.infolist()
            if len(members) != expected_count:
                raise ValueError("Unsupported document package member count.")
            seen = set()
            total = 0
            for member in members:
                name = member.filename
                # OPC parts must be relative; this strict profile declines
                # directories, ambiguous encoded aliases and special files.
                normalized = unicodedata.normalize("NFC", name).casefold()
                components = name.split("/")
                mode = stat.S_IFMT(member.external_attr >> 16)
                if (member.orig_filename != name or not name or name != unicodedata.normalize("NFC", name)
                        or normalized in seen or "\\" in name or ":" in name or "%" in name
                        or any(ord(char) < 32 or ord(char) == 127 for char in name)
                        or any(part in {"", ".", ".."} or part != part.strip()
                               or part.endswith(".") for part in components)
                        or mode not in (0, stat.S_IFREG) or member.is_dir()):
                    raise ValueError("Invalid or duplicate document package path.")
                seen.add(normalized)
                if member.flag_bits & 1 or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError("Unsupported document package encoding.")
                if not 0 <= member.file_size <= _MAX_MEMBER_BYTES or not 0 <= member.compress_size <= len(source):
                    raise ValueError("Document package member exceeds size limit.")
                total += member.file_size
                if total > _MAX_PACKAGE_BYTES:
                    raise ValueError("Document package exceeds inflated size limit.")
            if not {"[content_types].xml", "_rels/.rels", "word/document.xml"} <= seen:
                raise ValueError("Missing required editable document parts.")
            # Check all headers, decompression, CRCs and real byte counts, not
            # merely claimed central directory sizes. No extraction to disk.
            for member in members:
                read = 0
                with archive.open(member) as stream:
                    while data := stream.read(_READ_CHUNK_BYTES):
                        read += len(data)
                        if read > member.file_size or read > _MAX_MEMBER_BYTES:
                            raise ValueError("Document package member exceeded declared size.")
                if read != member.file_size:
                    raise ValueError("Document package member size did not match.")
    except (BadZipFile, OSError, RuntimeError, NotImplementedError, OverflowError, EOFError,
            struct.error, zlib.error, UnicodeError):
        raise ValueError("Invalid or unsupported editable document package.") from None


def _inspect_template(source: bytes, slots: tuple[EvidenceSlot, ...]):
    _preflight_docx(source)
    if type(slots) is not tuple or not 2 <= len(slots) <= 8:
        raise ValueError("Choose two to eight equivalent evidence slots.")
    if any(type(slot) is not EvidenceSlot or type(slot.paragraph_index) is not int for slot in slots):
        raise ValueError("Invalid local slot selection.")
    indexes = [slot.paragraph_index for slot in slots]
    if indexes[0] < 0 or indexes != list(range(indexes[0], indexes[0] + len(indexes))):
        raise ValueError("Evidence slots must be contiguous in one ranked group.")
    for slot in slots:
        _topics(slot.topics)

    try:
        document = Document(BytesIO(source))
    except Exception:
        raise ValueError("An editable DOCX template is required.") from None
    # Bound group to consecutive body paragraphs, not paragraphs separated by
    # a table or other body element hidden by python-docx's paragraphs accessor.
    paragraphs = document.paragraphs
    if indexes[-1] >= len(paragraphs):
        raise ValueError("Evidence slot is absent from template.")
    selected = [paragraphs[index] for index in indexes]
    if any(left._p.getnext() is not right._p for left, right in zip(selected, selected[1:])):
        raise ValueError("Evidence group crosses an unsupported document element.")
    runs = [_plain_run(paragraph) for paragraph in selected]
    signature = _style_signature(selected[0], runs[0])
    if any(_style_signature(paragraph, run) != signature
           for paragraph, run in zip(selected, runs)):
        raise ValueError("Evidence slots have different formatting.")
    texts = tuple(run.text for run in runs)
    if len(set(texts)) != len(texts):
        raise ValueError("Duplicate evidence text is ambiguous.")
    return document, runs, texts


def prepare_ordering(
    source: bytes, *, slots: tuple[EvidenceSlot, ...], target_topics: tuple[Topic, ...]
) -> PreparedOrdering:
    """Build a local-only snapshot and identifier-free topic request."""

    _, _, texts = _inspect_template(source, slots)
    request = OrderingRequest(
        nonce=token_hex(16),
        target_topics=_topics(target_topics),
        facts=tuple(FactHint(f"f{index}", slot.topics) for index, slot in enumerate(slots)),
    )
    return PreparedOrdering(request, sha256(source).hexdigest(), slots, texts)


def _validate_request(prepared: PreparedOrdering) -> None:
    # Recheck the non-identifying wire boundary even if a caller constructs a
    # dataclass directly instead of using prepare_ordering().
    if type(prepared) is not PreparedOrdering or type(prepared.request) is not OrderingRequest:
        raise ValueError("Invalid ordering snapshot.")
    request = prepared.request
    if type(request.nonce) is not str or re.fullmatch(r"[0-9a-f]{32}", request.nonce) is None:
        raise ValueError("Invalid request token.")
    _topics(request.target_topics)
    if type(request.facts) is not tuple or not 2 <= len(request.facts) <= 8:
        raise ValueError("Invalid fact hints.")
    for index, fact in enumerate(request.facts):
        if type(fact) is not FactHint or type(fact.id) is not str or fact.id != f"f{index}":
            raise ValueError("Invalid evidence ID.")
        _topics(fact.topics)


def validate_ordering(prepared: PreparedOrdering, response: object) -> OrderingPlan:
    """Strict wire schema and complete permutation; free text is forbidden."""

    _validate_request(prepared)
    if type(response) is not dict or set(response) != {"request_id", "ordered_fact_ids"}:
        raise ValueError("Unexpected provider response schema.")
    if type(response["request_id"]) is not str or response["request_id"] != prepared.request.nonce:
        raise ValueError("Provider response does not bind this request.")
    ids = response["ordered_fact_ids"]
    expected = tuple(fact.id for fact in prepared.request.facts)
    if (type(ids) is not list or len(ids) != len(expected)
            or any(type(value) is not str for value in ids) or set(ids) != set(expected)):
        raise ValueError("Provider response must be a complete permutation of confirmed facts.")
    return OrderingPlan(prepared.request.nonce, prepared.source_digest, tuple(ids))


def suggest_ordering(
    prepared: PreparedOrdering, provider: OrderingProvider, *, enabled: bool = False
) -> OrderingPlan:
    """Provider is injected and disconnected by default; no built-in API client."""

    if enabled is not True:
        raise PermissionError("Evidence ordering provider is disabled.")
    _validate_request(prepared)
    return validate_ordering(prepared, provider.suggest_order(prepared.request.to_payload()))


def build_candidate_docx(
    source: bytes, prepared: PreparedOrdering, plan: OrderingPlan, *, approved: bool = False
) -> bytes:
    """Local unrendered candidate only; no path writes or generic PDF output."""

    if approved is not True:
        raise PermissionError("Review and approve the exact ordering before generation.")
    if type(plan) is not OrderingPlan or sha256(source).hexdigest() != prepared.source_digest:
        raise ValueError("Source template changed; review a fresh proposal.")
    checked = validate_ordering(prepared, {
        "request_id": plan.request_id, "ordered_fact_ids": list(plan.ids)
    })
    if checked != plan:
        raise ValueError("Ordering plan does not bind this template.")
    document, runs, texts = _inspect_template(source, prepared.slots)
    if texts != prepared.source_text:
        raise ValueError("Evidence changed; review a fresh proposal.")
    by_id = dict(zip((fact.id for fact in prepared.request.facts), texts))
    for run, fact_id in zip(runs, checked.ids):
        run.text = by_id[fact_id]
    result = BytesIO()
    document.save(result)
    candidate = result.getvalue()
    # Re-open and verify exact text permutation and compatible slot formatting.
    _, _, actual = _inspect_template(candidate, prepared.slots)
    if actual != tuple(by_id[fact_id] for fact_id in checked.ids):
        raise ValueError("Generated candidate failed evidence verification.")
    _verify_only_slot_text_changed(source, candidate, prepared.slots)
    return candidate


def _verify_only_slot_text_changed(source: bytes, candidate: bytes, slots: tuple[EvidenceSlot, ...]):
    # Fail closed if the editable package changed anywhere beyond the exact
    # selected text nodes (including run properties, sections, links and styles).
    _preflight_docx(source)
    _preflight_docx(candidate)
    path = "word/document.xml"
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with ZipFile(BytesIO(source)) as original, ZipFile(BytesIO(candidate)) as generated:
        names = original.namelist()
        if len(set(names)) != len(names) or sorted(names) != sorted(generated.namelist()):
            raise ValueError("Candidate changed editable document package.")
        for name in names:
            if name != path and original.read(name) != generated.read(name):
                raise ValueError("Candidate changed an unapproved document part.")
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        before = etree.fromstring(original.read(path), parser)
        after = etree.fromstring(generated.read(path), parser)
        for slot in slots:
            query = f"./w:body/w:p[{slot.paragraph_index + 1}]/w:r/w:t"
            old_nodes, new_nodes = before.xpath(query, namespaces=ns), after.xpath(query, namespaces=ns)
            if len(old_nodes) != 1 or len(new_nodes) != 1:
                raise ValueError("Candidate changed editable document structure.")
            new_nodes[0].text = old_nodes[0].text
        if etree.tostring(before, method="c14n") != etree.tostring(after, method="c14n"):
            raise ValueError("Candidate changed unapproved formatting or text.")
