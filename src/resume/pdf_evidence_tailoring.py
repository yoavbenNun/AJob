"""Owner-local, opt-in single-page PDF evidence permutation.

The source must be an explicitly reviewed, hash-bound local master. No user
file, model text, network, arbitrary filename or generic PDF fallback is used.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from secrets import token_hex
import math
import json
import re
import subprocess
from typing import Sequence
from xml.etree import ElementTree

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, TextStringObject

from src.resume.evidence_tailoring import (
    EvidenceSlot, FactHint, OrderingPlan, OrderingRequest, PreparedOrdering,
    Topic, _topics, validate_ordering,
)

_MAX_SOURCE = 2_000_000
_MAX_CONTENT = 1_000_000
_DPI = 120
_MAX_PIXELS = 1_500_000
_MAX_WORDS = 2500
_MAX_OPERATIONS = 5000
_FONTS = {"/Helvetica", "/Helvetica-Bold", "/Helvetica-Oblique", "/Helvetica-BoldOblique"}


@dataclass(frozen=True, slots=True)
class PdfLineSlot:
    """Explicitly confirmed matching Tj operation index, plus topic tags."""
    operation_index: int
    topics: tuple[Topic, ...]


@dataclass(frozen=True, slots=True)
class PreparedPdf:
    ordering: PreparedOrdering
    slots: tuple[PdfLineSlot, ...]


@dataclass(frozen=True, slots=True)
class PdfTemplateMapping:
    """Private, one-time owner-approved source revision and equivalent slot group."""
    source_digest: str
    slots: tuple[PdfLineSlot, ...]


@dataclass(frozen=True, slots=True)
class PdfLineChoice:
    # LOCAL ONLY: never serialize to a provider or GitHub.
    operation_index: int
    text: str


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    left: float
    top: float
    right: float
    bottom: float


@dataclass(frozen=True, slots=True)
class _Raster:
    width: int
    height: int
    rgb: bytes


def _read(source: bytes):
    if type(source) is not bytes or not 0 < len(source) <= _MAX_SOURCE or not source.startswith(b"%PDF-"):
        raise ValueError("Unsupported local PDF master.")
    try:
        reader = PdfReader(BytesIO(source), strict=True)
        if reader.is_encrypted or len(reader.pages) != 1:
            raise ValueError("A single unencrypted PDF page is required.")
        root = reader.trailer["/Root"]
        if any(key in root for key in ("/AcroForm", "/OpenAction", "/AA", "/Names")):
            raise ValueError("Interactive or active PDF templates are unsupported.")
        page = reader.pages[0]
        if page.rotation or "/AA" in page or "/UserUnit" in page:
            raise ValueError("Unsupported PDF page geometry.")
        box = tuple(float(value) for value in page.mediabox)
        crop = tuple(float(value) for value in page.cropbox)
        if box != crop or box[:2] != (0, 0) or not (580 <= box[2] <= 620 and 820 <= box[3] <= 860):
            raise ValueError("The reviewed master must be one unrotated A4 page.")
        resources = page["/Resources"]
        if "/XObject" in resources or "/ExtGState" in resources or "/Pattern" in resources:
            raise ValueError("Complex PDF drawing resources are unsupported.")
        fonts = resources["/Font"].get_object()
        if not fonts or len(fonts) > 24:
            raise ValueError("Unsupported PDF fonts.")
        for ref in fonts.values():
            font = ref.get_object()
            if (str(font.get("/Subtype")) != "/Type1"
                    or str(font.get("/BaseFont")) not in _FONTS
                    or str(font.get("/Encoding")) != "/WinAnsiEncoding"):
                raise ValueError("Unsupported PDF font encoding.")
        links = _links(page)
        stream = page.get_contents()
        if stream is None or len(stream.get_data()) > _MAX_CONTENT:
            raise ValueError("Unsupported PDF content size.")
        operations = ContentStream(stream, reader).operations
        if not 0 < len(operations) <= _MAX_OPERATIONS:
            raise ValueError("Unsupported PDF operation count.")
        if any(op in (b"TJ", b"'", b'"', b"Do", b"BI", b"INLINE IMAGE",
                      b"BDC", b"BMC", b"EMC", b"Tr", b"Ts", b"Tc", b"Tw", b"Tz") for _, op in operations):
            raise ValueError("Unsupported PDF text or drawing operators.")
        return reader, page, box, operations, links
    except ValueError:
        raise
    except Exception:
        raise ValueError("Invalid or unsupported local PDF master.") from None


def _links(page) -> tuple:
    result = []
    for item in page.get("/Annots", []):
        annot = item.get_object()
        action = annot.get("/A")
        if (str(annot.get("/Subtype")) != "/Link" or not action
                or str(action.get("/S")) != "/URI" or "/AA" in annot or "/Dest" in annot
                or "/Next" in action):
            raise ValueError("Unsupported PDF annotation.")
        uri = str(action.get("/URI", ""))
        if not uri.startswith(("https://", "http://", "mailto:")) or not uri:
            raise ValueError("Unsupported PDF link.")
        rect = tuple(float(value) for value in annot["/Rect"])
        if len(rect) != 4 or not all(math.isfinite(n) for n in rect):
            raise ValueError("Invalid PDF link rectangle.")
        result.append((uri, rect))
    return tuple(result)


def _normalized(text: str) -> str:
    return " ".join(text.split())


def _selected(operations, slots: tuple[PdfLineSlot, ...]) -> tuple[str, ...]:
    if type(slots) is not tuple or not 2 <= len(slots) <= 8:
        raise ValueError("Choose two to eight reviewed equivalent lines.")
    if any(type(slot) is not PdfLineSlot or type(slot.operation_index) is not int for slot in slots):
        raise ValueError("Invalid local PDF slot.")
    indexes = [slot.operation_index for slot in slots]
    if indexes != sorted(set(indexes)) or indexes[0] < 0 or indexes[-1] >= len(operations):
        raise ValueError("Invalid PDF operation selection.")
    # Graphical state may survive BT/ET (ReportLab uses a separate font BT).
    # Accept only selected simple Tj operands with equal current font and RGB.
    font = None
    color = None
    stack = []
    state = []
    texts = []
    for index, (operands, operator) in enumerate(operations):
        if operator == b"q":
            stack.append((font, color))
        elif operator == b"Q":
            if not stack:
                raise ValueError("Unbalanced PDF graphic state.")
            font, color = stack.pop()
        elif operator == b"Tf":
            font = tuple(str(operand) for operand in operands)
        elif operator in (b"rg", b"g", b"k"):
            color = operator, tuple(str(operand) for operand in operands)
        if index not in indexes:
            continue
        if (operator != b"Tj" or len(operands) != 1
                or not isinstance(operands[0], TextStringObject) or not font):
            raise ValueError("Select simple single-line PDF evidence.")
        value = str(operands[0])
        if not value.strip() or value != value.strip() or len(value) > 300 or any(ord(c) < 32 for c in value):
            raise ValueError("Invalid PDF evidence text.")
        # Reject text requiring a different PDF font or encoding.
        try:
            value.encode("cp1252", errors="strict")
        except UnicodeError:
            raise ValueError("Unsupported text encoding.") from None
        state.append((font, color))
        texts.append(value)
    if stack or len(set(state)) != 1 or len(set(map(_normalized, texts))) != len(texts):
        raise ValueError("Selected PDF lines are ambiguous or have different styles.")
    for slot in slots:
        _topics(slot.topics)
    return tuple(texts)


def prepare_pdf_ordering(
    source: bytes, *, slots: tuple[PdfLineSlot, ...], target_topics: tuple[Topic, ...],
) -> PreparedPdf:
    """Local-only snapshot. Provider call is prepared.ordering.request.to_payload()."""
    _, _, _, operations, _ = _read(source)
    texts = _selected(operations, slots)
    request = OrderingRequest(
        nonce=token_hex(16), target_topics=_topics(target_topics),
        facts=tuple(FactHint(f"f{index}", slot.topics) for index, slot in enumerate(slots)),
    )
    ordering = PreparedOrdering(
        request, sha256(source).hexdigest(),
        tuple(EvidenceSlot(slot.operation_index, slot.topics) for slot in slots), texts,
    )
    return PreparedPdf(ordering, slots)


def _candidate(source: bytes, prepared: PreparedPdf, plan: OrderingPlan) -> tuple[bytes, tuple[str, ...], tuple[float, ...], tuple]:
    if type(prepared) is not PreparedPdf or type(plan) is not OrderingPlan or sha256(source).hexdigest() != prepared.ordering.source_digest:
        raise ValueError("Source changed; review a fresh PDF proposal.")
    checked = validate_ordering(prepared.ordering, {"request_id": plan.request_id, "ordered_fact_ids": list(plan.ids)})
    if checked != plan:
        raise ValueError("Ordering plan does not bind the reviewed master.")
    reader, _, box, original_ops, links = _read(source)
    original_texts = _selected(original_ops, prepared.slots)
    if (original_texts != prepared.ordering.source_text
            or prepared.ordering.slots != tuple(EvidenceSlot(slot.operation_index, slot.topics) for slot in prepared.slots)
            or tuple(slot.topics for slot in prepared.slots) != tuple(fact.topics for fact in prepared.ordering.request.facts)):
        raise ValueError("PDF source evidence changed.")
    by_id = dict(zip((fact.id for fact in prepared.ordering.request.facts), original_texts))
    expected = tuple(by_id[fact_id] for fact_id in checked.ids)
    # Clone source, replace exactly the text-show operands, not the stream
    # geometry, color, font, vector artwork, existing links or text elsewhere.
    try:
        writer = PdfWriter(clone_from=reader)
        page = writer.pages[0]
        stream = ContentStream(page.get_contents(), writer)
        for slot, text in zip(prepared.slots, expected, strict=True):
            # Reuse the exact source PDF string object for the selected fact.
            # This preserves the source bytes and WinAnsi text encoding.
            old_text_index = original_texts.index(text)
            operand = original_ops[prepared.slots[old_text_index].operation_index][0][0]
            stream.operations[slot.operation_index] = ([operand], b"Tj")
        page.replace_contents(stream)
        output = BytesIO()
        writer.write(output)
        candidate = output.getvalue()
    except Exception:
        raise ValueError("PDF candidate creation failed.") from None
    _, _, candidate_box, generated_ops, generated_links = _read(candidate)
    actual = _selected(generated_ops, prepared.slots)
    if candidate_box != box or links != generated_links or actual != expected:
        raise ValueError("PDF candidate changed page geometry, links or evidence.")
    if len(original_ops) != len(generated_ops):
        raise ValueError("PDF candidate changed drawing structure.")
    selected_indexes = {slot.operation_index for slot in prepared.slots}
    for index, (before, after) in enumerate(zip(original_ops, generated_ops, strict=True)):
        if index not in selected_indexes and before != after:
            raise ValueError("PDF candidate changed unapproved content.")
    return candidate, expected, box, links


@dataclass(frozen=True, slots=True)
class PopplerPdfValidator:
    """Explicit locally trusted renderer paths. No input/output files on disk."""
    pdftotext: Path | None
    pdftoppm: Path
    geometry_python: Path | None = None

    def _run(self, executable: Path, command: Sequence[str], source: bytes, limit: int) -> bytes:
        if not isinstance(executable, Path):
            raise ValueError("Configure a trusted local Poppler executable.")
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError("Trusted local PDF renderer unavailable.")
        # Subprocess stdin/stdout only: no private file names, arguments, stderr
        # or shell. Timeout bounds a malformed or unsupported master.
        try:
            result = subprocess.run(
                [str(executable), *command], input=source, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=15, check=True, shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Local PDF layout validation failed.") from None
        if not 0 < len(result.stdout) <= limit:
            raise ValueError("Invalid local PDF renderer output size.")
        return result.stdout

    def lines(self, source: bytes) -> tuple[_Line, ...]:
        if self.pdftotext is None:
            return self._geometry_lines(source)
        xml = self._run(self.pdftotext, ("-bbox-layout", "-enc", "UTF-8", "-", "-"), source, 1_000_000)
        if b"<!ENTITY" in xml.upper():
            raise ValueError("Invalid local PDF text output.")
        try:
            root = ElementTree.fromstring(xml)
            pages = list(root.iter("{*}page"))
            if len(pages) != 1:
                raise ValueError("PDF must render as one page.")
            lines = []
            word_count = 0
            for elem in pages[0].iter("{*}line"):
                words = list(elem.iter("{*}word"))
                word_count += len(words)
                coords = tuple(float(elem.attrib[key]) for key in ("xMin", "yMin", "xMax", "yMax"))
                if not all(math.isfinite(n) for n in coords) or coords[0] >= coords[2] or coords[1] >= coords[3]:
                    raise ValueError("Invalid rendered text rectangle.")
                if words:
                    lines.append(_Line(_normalized(" ".join(word.text or "" for word in words)), *coords))
            if not 0 < word_count <= _MAX_WORDS:
                raise ValueError("Invalid rendered text count.")
            return tuple(lines)
        except (ElementTree.ParseError, KeyError, TypeError, ValueError):
            raise ValueError("Local PDF text validation failed.") from None

    def _geometry_lines(self, source: bytes) -> tuple[_Line, ...]:
        # The trusted bundled PDF skill Python provides pdfplumber. A fixed
        # isolated script receives only PDF bytes and returns in-memory line
        # geometry. No arbitrary commands, private paths, files or network.
        if self.geometry_python is None:
            raise ValueError("Local PDF geometry renderer unavailable.")
        worker = (
            "import io,json,sys,pdfplumber\n"
            "with pdfplumber.open(io.BytesIO(sys.stdin.buffer.read())) as pdf:\n"
            " assert len(pdf.pages)==1\n"
            " lines=pdf.pages[0].extract_text_lines(layout=False,return_chars=False)\n"
            " print(json.dumps([[x['text'],x['x0'],x['top'],x['x1'],x['bottom']] for x in lines]))\n"
        )
        data = self._run(self.geometry_python, ("-I", "-c", worker), source, 1_000_000)
        try:
            result = json.loads(data)
            lines = []
            for entry in result:
                if type(entry) is not list or len(entry) != 5 or type(entry[0]) is not str:
                    raise ValueError("Invalid PDF geometry entry.")
                coords = tuple(float(num) for num in entry[1:])
                if not all(math.isfinite(n) for n in coords) or coords[0] >= coords[2] or coords[1] >= coords[3]:
                    raise ValueError("Invalid PDF geometry.")
                lines.append(_Line(_normalized(entry[0]), *coords))
            if not 0 < sum(len(line.text.split()) for line in lines) <= _MAX_WORDS:
                raise ValueError("Invalid rendered text count.")
            return tuple(lines)
        except (ValueError, TypeError):
            raise ValueError("Local PDF text validation failed.") from None

    def raster(self, source: bytes) -> _Raster:
        # PPM raw RGB avoids a new image parser or Pillow dependency.
        data = self._run(self.pdftoppm, ("-r", str(_DPI), "-f", "1", "-l", "1", "-singlefile", "-"), source, _MAX_PIXELS * 3 + 1024)
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\n", data[:128])
        if header is None:
            raise ValueError("Unsupported PDF raster format.")
        width, height = map(int, header.groups())
        pixels = data[header.end():]
        if width <= 0 or height <= 0 or width * height > _MAX_PIXELS or len(pixels) != width * height * 3:
            raise ValueError("Invalid PDF raster dimensions.")
        return _Raster(width, height, pixels)


def _check_layout(
    before: tuple[_Line, ...], after: tuple[_Line, ...], originals: tuple[str, ...],
    expected: tuple[str, ...], box: tuple[float, ...], links: tuple,
) -> tuple[tuple[float, float, float, float], ...]:
    def located(lines, strings):
        result = []
        for value in strings:
            matches = [index for index, line in enumerate(lines) if line.text == _normalized(value)]
            if len(matches) != 1:
                raise ValueError("PDF evidence does not occupy one unique rendered line.")
            result.append(matches[0])
        return result

    original_idx = located(before, originals)
    candidate_idx = located(after, expected)
    if original_idx != candidate_idx or original_idx != list(range(original_idx[0], original_idx[0] + len(original_idx))):
        raise ValueError("Reviewed lines must be one contiguous rendered group.")
    if len(before) != len(after):
        raise ValueError("PDF candidate changed line count.")
    original = [before[index] for index in original_idx]
    candidate = [after[index] for index in candidate_idx]
    right = max(line.right for line in original)
    # Require same horizontal alignment, same line height and return each fact
    # entirely inside the pre-existing group's horizontal extent.
    left = original[0].left
    if any(abs(line.left - left) > 0.5 for line in original):
        raise ValueError("Reviewed lines do not share a common text column.")
    allowed = []
    for index, (old, new) in enumerate(zip(before, after, strict=True)):
        if index not in original_idx:
            if old != new:
                raise ValueError("PDF layout or text changed outside reviewed evidence.")
            continue
        if (abs(new.left - old.left) > .5 or abs(new.top - old.top) > .5
                or abs(new.bottom - old.bottom) > .5 or new.right > right + .5):
            raise ValueError("PDF evidence exceeded its original line layout.")
        rect = (left - 1.2, old.top - 1.2, right + 1.2, old.bottom + 1.2)
        if rect[0] < 0 or rect[1] < 0 or rect[2] > box[2] or rect[3] > box[3]:
            raise ValueError("PDF evidence exceeds page bounds.")
        # Link rectangles use PDF bottom origin; Poppler text uses top origin.
        for _, (x0, y0, x1, y1) in links:
            converted = (min(x0,x1), box[3]-max(y0,y1), max(x0,x1), box[3]-min(y0,y1))
            if _overlaps(rect, converted):
                raise ValueError("PDF evidence intersects an existing link.")
        for i, line in enumerate(before):
            if i not in original_idx and _overlaps(rect, (line.left, line.top, line.right, line.bottom)):
                raise ValueError("PDF evidence intersects immutable rendered text.")
        allowed.append(rect)
    return tuple(allowed)


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _check_rasters(before: _Raster, after: _Raster, box, allowed) -> None:
    if before.width != after.width or before.height != after.height:
        raise ValueError("PDF raster dimensions changed.")
    sx, sy = before.width / box[2], before.height / box[3]
    spans = [
        (math.floor(left*sx), math.floor(top*sy), math.ceil(right*sx), math.ceil(bottom*sy))
        for left, top, right, bottom in allowed
    ]
    # Compare exact RGB pixels anywhere outside the confirmed evidence rows.
    # The original artwork and immutable regions must render identically.
    for y in range(before.height):
        intervals = sorted((x0, x1) for x0, y0, x1, y1 in spans if y0 <= y < y1)
        cursor = 0
        row = y * before.width * 3
        for x0, x1 in intervals + [(before.width, before.width)]:
            if before.rgb[row + cursor*3:row + x0*3] != after.rgb[row + cursor*3:row + x0*3]:
                raise ValueError("PDF pixels changed outside reviewed evidence.")
            cursor = max(cursor, x1)


def discover_pdf_evidence_groups(
    source: bytes, *, validator: PopplerPdfValidator,
) -> tuple[tuple[PdfLineChoice, ...], ...]:
    """Enumerate layout-compatible groups for local owner review, not approval.

    A contiguous geometry match cannot establish independent complete facts:
    the owner must select same-context lines that may truthfully change order.
    Returned text must stay in the authenticated local setup UI.
    """
    if type(validator) is not PopplerPdfValidator:
        raise ValueError("Explicit local PDF layout validator required.")
    _, _, box, operations, links = _read(source)
    lines = validator.lines(source)
    validator.raster(source)
    matching: dict[int, list[int]] = {}
    by_text: dict[str, list[int]] = {}
    for index, line in enumerate(lines):
        by_text.setdefault(line.text, []).append(index)
    for index, (operands, operator) in enumerate(operations):
        if operator == b"Tj" and len(operands) == 1 and isinstance(operands[0], TextStringObject):
            found = by_text.get(_normalized(str(operands[0])), [])
            if len(found) == 1:
                matching.setdefault(found[0], []).append(index)
    groups = []
    for count in range(2, 9):
        for start in range(len(lines) - count + 1):
            indexes = [matching.get(position, []) for position in range(start, start + count)]
            if any(len(choices) != 1 for choices in indexes):
                continue
            # Placeholder tag is only for compatibility checking, not sent
            # externally. Actual topics must be chosen at approval time.
            slots = tuple(PdfLineSlot(choices[0], (Topic.SOFTWARE,)) for choices in indexes)
            try:
                texts = _selected(operations, slots)
                _check_layout(lines, lines, texts, texts, box, links)
            except ValueError:
                continue
            groups.append(tuple(PdfLineChoice(slot.operation_index, text) for slot, text in zip(slots, texts, strict=True)))
            if len(groups) > 250:
                raise ValueError("Too many PDF groups; select a simpler reviewed template.")
    return tuple(groups)


def approve_pdf_mapping(source: bytes, *, slots: tuple[PdfLineSlot, ...],
                        validator: PopplerPdfValidator, approved: bool = False) -> PdfTemplateMapping:
    """Call only after showing the owner the exact selected complete facts locally.

    Persist just the digest, operation indexes and fixed vocabulary tags in a
    protected local store. Never persist the PDF or extracted text here.
    """
    if approved is not True:
        raise PermissionError("Review the exact PDF evidence group first.")
    if type(validator) is not PopplerPdfValidator:
        raise ValueError("Explicit local PDF layout validator required.")
    _, _, box, operations, links = _read(source)
    texts = _selected(operations, slots)
    lines = validator.lines(source)
    _check_layout(lines, lines, texts, texts, box, links)
    return PdfTemplateMapping(sha256(source).hexdigest(), slots)


def prepare_mapped_pdf_ordering(
    source: bytes, mapping: PdfTemplateMapping, *, target_topics: tuple[Topic, ...],
    validator: PopplerPdfValidator,
) -> PreparedPdf:
    """Use a reviewed template mapping for subsequent per-job requests."""
    if type(source) is not bytes or type(mapping) is not PdfTemplateMapping or sha256(source).hexdigest() != mapping.source_digest:
        raise ValueError("The master PDF changed; review a fresh mapping.")
    # Confirm local render capability before a metered provider request.
    approved = approve_pdf_mapping(source, slots=mapping.slots, validator=validator, approved=True)
    if approved != mapping:
        raise ValueError("PDF template mapping changed.")
    validator.raster(source)
    return prepare_pdf_ordering(source, slots=mapping.slots, target_topics=target_topics)


def build_candidate_pdf(
    source: bytes, prepared: PreparedPdf, plan: OrderingPlan, *,
    validator: PopplerPdfValidator, approved: bool = False,
) -> bytes:
    """Generate verified PDF bytes in memory; no publish or status transition."""
    if approved is not True:
        raise PermissionError("Review and approve the exact PDF ordering before generation.")
    if type(validator) is not PopplerPdfValidator:
        raise ValueError("Explicit local PDF layout validator required.")
    candidate, expected, box, links = _candidate(source, prepared, plan)
    allowed = _check_layout(
        validator.lines(source), validator.lines(candidate),
        prepared.ordering.source_text, expected, box, links,
    )
    _check_rasters(validator.raster(source), validator.raster(candidate), box, allowed)
    return candidate

