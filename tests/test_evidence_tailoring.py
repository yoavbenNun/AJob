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
