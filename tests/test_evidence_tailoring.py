from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from docx.shared import Pt
from lxml import etree

from src.resume.evidence_tailoring import (
    EvidenceSlot, OrderingPlan, Topic, build_candidate_docx, prepare_ordering,
    suggest_ordering, validate_ordering,
)


SLOTS = (EvidenceSlot(1, (Topic.PYTHON,)), EvidenceSlot(2, (Topic.CPP,)))


def template(*, different_style=False, split=False, table=False):
    doc = Document()
    doc.add_paragraph("Synthetic applicant | fictional@example.invalid")
    run = doc.add_paragraph().add_run("Python fixture with synthetic data")
    run.font.size = Pt(10)
    if table:
        doc.add_table(rows=1, cols=1)
    run = doc.add_paragraph().add_run("C++ fixture with synthetic data")
    run.font.size = Pt(11 if different_style else 10)
    if split:
        doc.paragraphs[-1].add_run(" split")
    doc.add_paragraph("Unchanged synthetic education")
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def prepare(source=None, slots=SLOTS):
    return prepare_ordering(source or template(), slots=slots, target_topics=(Topic.CPP,))


class MockProvider:
    def __init__(self):
        self.calls = []

    def suggest_order(self, request):
        self.calls.append(request)
        return {"request_id": request["request_id"], "ordered_fact_ids": ["f1", "f0"]}


def test_disabled_and_provider_wire_excludes_source_text_and_identifiers():
    provider = MockProvider()
    prepared = prepare()
    with pytest.raises(PermissionError):
        suggest_ordering(prepared, provider)
    assert provider.calls == []
    plan = suggest_ordering(prepared, provider, enabled=True)
    assert plan.ids == ("f1", "f0")
    assert provider.calls == [{
        "request_id": prepared.request.nonce,
        "target_topics": ["cpp"],
        "facts": [{"id": "f0", "topics": ["python"]},
                  {"id": "f1", "topics": ["cpp"]}],
    }]
    assert "fictional@example.invalid" not in str(provider.calls)
    assert "fixture" not in str(provider.calls)


@pytest.mark.parametrize("ids", [
    ["f0"], ["f0", "f0"], ["f0", "f2"], ["f0", "new claim"],
    ["f0", {"text": "invented"}], ["f0", True], "f0,f1",
])
def test_rejects_omitted_duplicate_unknown_and_free_text(ids):
    prepared = prepare()
    with pytest.raises(ValueError):
        validate_ordering(prepared, {"request_id": prepared.request.nonce, "ordered_fact_ids": ids})


def test_rejects_extra_fields_and_cross_request_response():
    old, new = prepare(), prepare()
    with pytest.raises(ValueError):
        validate_ordering(new, {"request_id": old.request.nonce, "ordered_fact_ids": ["f0", "f1"]})
    with pytest.raises(ValueError):
        validate_ordering(old, {"request_id": old.request.nonce, "ordered_fact_ids": ["f0", "f1"], "summary": "new"})


def test_explicit_exact_approval_source_preserved_and_xml_only_selected_text_changed():
    source = template()
    prepared = prepare(source)
    plan = suggest_ordering(prepared, MockProvider(), enabled=True)
    with pytest.raises(PermissionError):
        build_candidate_docx(source, prepared, plan)
    with pytest.raises(ValueError):
        build_candidate_docx(template(different_style=True), prepared, plan, approved=True)
    with pytest.raises(ValueError):
        build_candidate_docx(source, prepared, OrderingPlan(plan.request_id, "wrong", plan.ids), approved=True)
    candidate = build_candidate_docx(source, prepared, plan, approved=True)
    original = Document(BytesIO(source))
    result = Document(BytesIO(candidate))
    assert [p.text for p in result.paragraphs] == [
        original.paragraphs[i].text for i in (0, 2, 1, 3)
    ]
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with ZipFile(BytesIO(source)) as before, ZipFile(BytesIO(candidate)) as after:
        assert set(before.namelist()) == set(after.namelist())
        for name in before.namelist():
            if name == "word/document.xml":
                a, b = [etree.fromstring(z.read(name)) for z in (before, after)]
                left, right = [x.xpath("//w:body/w:p/w:r/w:t", namespaces=ns) for x in (a, b)]
                assert left[1].text == right[2].text and left[2].text == right[1].text
                right[1].text, right[2].text = right[2].text, right[1].text
                assert etree.tostring(a, method="c14n") == etree.tostring(b, method="c14n")
            else:
                assert before.read(name) == after.read(name)


@pytest.mark.parametrize("kwargs", [{"different_style": True}, {"split": True}, {"table": True}])
def test_unsupported_slot_format_fails_closed(kwargs):
    with pytest.raises(ValueError):
        prepare(template(**kwargs))


def test_unsupported_pdf_and_unknown_tags_fail_closed():
    with pytest.raises(ValueError):
        prepare(b"%PDF-1.7")
    with pytest.raises(ValueError):
        prepare_ordering(template(), slots=SLOTS, target_topics=("invented personal tag",))
    with pytest.raises(ValueError):
        prepare(template(), (EvidenceSlot(0, (Topic.PYTHON,)), EvidenceSlot(2, (Topic.CPP,))))


def test_forged_prepared_request_cannot_send_identifying_text():
    from dataclasses import replace
    from src.resume.evidence_tailoring import FactHint

    original = prepare()
    provider = MockProvider()
    for request in (
        replace(original.request, nonce="fictional@example.invalid"),
        replace(original.request, target_topics=("fictional@example.invalid",)),
        replace(original.request, facts=(FactHint("fictional@example.invalid", (Topic.CPP,)),
                                         original.request.facts[1])),
    ):
        with pytest.raises(ValueError):
            suggest_ordering(replace(original, request=request), provider, enabled=True)
    assert provider.calls == []


def _extra_zip_member(name, data=b"x", *, method=None):
    from zipfile import ZIP_DEFLATED
    stream = BytesIO(template())
    with ZipFile(stream, "a") as archive:
        archive.writestr(name, data, compress_type=ZIP_DEFLATED if method is None else method)
    return stream.getvalue()


@pytest.mark.parametrize("name", ["../escape.xml", "/absolute.xml", "x\\evil.xml",
                                  "x/../evil.xml", "word/%64ocument.xml", "WORD/DOCUMENT.XML"])
def test_invalid_or_ambiguous_package_path_rejected_before_docx_parse(monkeypatch, name):
    import src.resume.evidence_tailoring as core

    source = (_extra_zip_member("x/evil.xml").replace(b"x/evil.xml", b"x\\evil.xml")
              if "\\" in name else _extra_zip_member(name))
    def forbidden(*args, **kwargs):
        pytest.fail("Document parser must not receive invalid ZIP")
    monkeypatch.setattr(core, "Document", forbidden)
    with pytest.raises(ValueError, match="package path"):
        prepare(source)


def test_duplicate_member_and_unsupported_compression_rejected(monkeypatch):
    from zipfile import ZIP_BZIP2
    import src.resume.evidence_tailoring as core

    with pytest.warns(UserWarning, match="Duplicate name"):
        duplicated = _extra_zip_member("word/document.xml")
    compressed = _extra_zip_member("extra.xml", method=ZIP_BZIP2)
    monkeypatch.setattr(core, "Document", lambda *args: pytest.fail("unexpected parse"))
    for source, expected in [(duplicated, "package path"), (compressed, "encoding")]:
        with pytest.raises(ValueError, match=expected):
            prepare(source)


def test_compressed_inflated_limits_and_member_count_rejected_without_large_payload(monkeypatch):
    import src.resume.evidence_tailoring as core

    source = _extra_zip_member("extra.xml", b"x" * 2048)
    with ZipFile(BytesIO(source)) as archive:
        infos = archive.infolist()
        maximum = max(info.file_size for info in infos)
        total = sum(info.file_size for info in infos)
    monkeypatch.setattr(core, "Document", lambda *args: pytest.fail("unexpected parse"))
    for name, limit in [
        ("_MAX_PACKAGE_MEMBERS", len(infos) - 1),
        ("_MAX_PACKAGE_BYTES", total - 1),
        ("_MAX_MEMBER_BYTES", maximum - 1),
    ]:
        with monkeypatch.context() as patch:
            patch.setattr(core, name, limit)
            with pytest.raises(ValueError, match="size limit|member count"):
                prepare(source)


def test_invalid_zip_encryption_flag_and_corrupt_central_header_fail_closed(monkeypatch):
    import struct
    import src.resume.evidence_tailoring as core

    source = bytearray(template())
    central = source.find(b"PK\x01\x02")
    local = source.find(b"PK\x03\x04")
    assert central >= 0 and local >= 0
    # Mark first entry encrypted in local and central headers. No secrets.
    for position, offset in [(local, 6), (central, 8)]:
        flags, = struct.unpack_from("<H", source, position + offset)
        struct.pack_into("<H", source, position + offset, flags | 1)
    monkeypatch.setattr(core, "Document", lambda *args: pytest.fail("unexpected parse"))
    with pytest.raises(ValueError, match="encoding"):
        prepare(bytes(source))
    with pytest.raises(ValueError):
        prepare(b"PK\x03\x04broken")


def test_generated_candidate_is_preflighted_before_second_docx_parse(monkeypatch):
    import src.resume.evidence_tailoring as core

    source = template()
    prepared = prepare(source)
    plan = suggest_ordering(prepared, MockProvider(), enabled=True)
    real_document = core.Document
    calls = []
    bad = _extra_zip_member("../escape.xml")

    class BadSave:
        def __init__(self, document):
            self.paragraphs = document.paragraphs
        def save(self, result):
            result.write(bad)

    def wrapped(*args, **kwargs):
        calls.append(1)
        if len(calls) > 1:
            pytest.fail("bad candidate reached DOCX parser")
        return BadSave(real_document(*args, **kwargs))

    monkeypatch.setattr(core, "Document", wrapped)
    with pytest.raises(ValueError, match="package path"):
        build_candidate_docx(source, prepared, plan, approved=True)
    assert calls == [1]


def test_forged_central_count_rejected_before_zipfile_allocation(monkeypatch):
    import struct
    import src.resume.evidence_tailoring as core

    source = bytearray(template())
    end = source.rfind(b"PK\x05\x06")
    # Claim one entry while retaining the full directory of many entries.
    struct.pack_into("<HH", source, end + 8, 1, 1)
    monkeypatch.setattr(core, "ZipFile", lambda *args: pytest.fail("unexpected ZIP allocation"))
    with pytest.raises(ValueError, match="member count"):
        prepare(bytes(source))
