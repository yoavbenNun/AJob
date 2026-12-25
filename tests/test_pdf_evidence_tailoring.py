"""Synthetic PDF-only fixtures: never use an actual candidate's resume."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import shutil
import os

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject, TextStringObject

from src.resume.evidence_tailoring import Topic, suggest_ordering, validate_ordering
from src.resume.pdf_evidence_tailoring import (
    PdfLineSlot, PopplerPdfValidator, approve_pdf_mapping, prepare_mapped_pdf_ordering,
    discover_pdf_evidence_groups,
    _candidate, _check_layout, _check_rasters,
    _Line, _Raster, _read, build_candidate_pdf, prepare_pdf_ordering,
)


def fixture_pdf(*, different_style=False, linked=False, alternate=False, unsafe=False):
    """Small single-page A4 vector PDF with a standard WinAnsi Helvetica font."""
    writer=PdfWriter()
    page=writer.add_blank_page(595.2756, 841.8898)
    font=DictionaryObject({
        NameObject("/Type"):NameObject("/Font"),
        NameObject("/Subtype"):NameObject("/Type1"),
        NameObject("/BaseFont"):NameObject("/Helvetica"),
        NameObject("/Encoding"):NameObject("/WinAnsiEncoding"),
    })
    page[NameObject("/Resources")]=DictionaryObject({NameObject("/Font"):DictionaryObject({NameObject("/F1"):writer._add_object(font)})})
    data = b"""q
1 0 0 1 0 0 cm
BT /F1 12 Tf ET
0.8 0.3 0 rg
BT 1 0 0 1 42 803 Tm (SYNTHETIC RESUME) Tj ET
0 0 0 rg
BT /F1 10 Tf ET
BT 1 0 0 1 42 760 Tm (Python software testing) Tj ET
"""
    if different_style:
        data+=b"0.5 0.5 0.5 rg\n"
    data+=b"""BT 1 0 0 1 42 744 Tm (Embedded firmware design) Tj ET
BT 1 0 0 1 42 710 Tm (Immutable example section) Tj ET
0.8 0.3 0 RG 1 w 42 698 m 400 698 l S
Q
"""
    if alternate:
        data=data.replace(b"Immutable example section",b"Unapproved revised section")
    stream=DecodedStreamObject()
    stream.set_data(data)
    page[NameObject("/Contents")]=writer._add_object(stream)
    rect=[42,740,500,755] if linked else [40,705,200,723]
    annot=DictionaryObject({
        NameObject("/Type"):NameObject("/Annot"),NameObject("/Subtype"):NameObject("/Link"),
        NameObject("/Rect"):ArrayObject([FloatObject(n) for n in rect]),
        NameObject("/Border"):ArrayObject([FloatObject(n) for n in [0,0,0]]),
        NameObject("/A"):DictionaryObject({NameObject("/S"):NameObject("/URI"), NameObject("/URI"):TextStringObject("https://example.com/synthetic")}),
    })
    page[NameObject("/Annots")]=ArrayObject([writer._add_object(annot)])
    if unsafe:
        writer.root_object[NameObject("/OpenAction")]=DictionaryObject()
    out=BytesIO()
    writer.write(out)
    return out.getvalue()


def prepared_pdf(**kwargs):
    source=fixture_pdf(**kwargs)
    ops=_read(source)[3]
    indexes=[index for index,(operands,op) in enumerate(ops) if op==b"Tj"]
    prepared=prepare_pdf_ordering(
        source, slots=(PdfLineSlot(indexes[1], (Topic.PYTHON, Topic.TESTING)),
                       PdfLineSlot(indexes[2], (Topic.EMBEDDED, Topic.HARDWARE))),
        target_topics=(Topic.EMBEDDED,),
    )
    plan=validate_ordering(prepared.ordering, {
        "request_id":prepared.ordering.request.nonce,
        "ordered_fact_ids":["f1","f0"],
    })
    return source, prepared, plan


def test_provider_only_gets_confirmed_topic_ids():
    source,prepared,_=prepared_pdf()
    class Provider:
        def suggest_order(self,payload):
            assert set(payload)=={"request_id","target_topics","facts"}
            assert all(set(fact)=={"id","topics"} for fact in payload["facts"])
            assert "Python software testing" not in str(payload)
            return {"request_id":payload["request_id"],"ordered_fact_ids":["f1","f0"]}
    assert suggest_ordering(prepared.ordering,Provider(),enabled=True).ids==("f1","f0")


def test_exact_content_permutation_preserves_links_and_unselected_operators():
    source,prepared,plan=prepared_pdf()
    original=bytes(source)
    candidate,expected,box,links=_candidate(source,prepared,plan)
    assert expected==("Embedded firmware design","Python software testing")
    assert box[:2]==(0,0)
    assert len(links)==1
    text=PdfReader(BytesIO(candidate)).pages[0].extract_text()
    assert text.index(expected[0])<text.index(expected[1])
    assert text.count(expected[0])==text.count(expected[1])==1
    assert "Immutable example section" in text
    assert source==original


def test_source_or_plan_changes_fail_closed():
    source,prepared,plan=prepared_pdf()
    with pytest.raises(ValueError):
        _candidate(fixture_pdf(alternate=True),prepared,plan)
    with pytest.raises(ValueError):
        _candidate(source,prepared,replace(plan,ids=("f0","f0")))
    with pytest.raises(PermissionError):
        build_candidate_pdf(source,prepared,plan,validator=None)


def test_different_styles_and_active_objects_rejected():
    with pytest.raises(ValueError,match="different styles"):
        prepared_pdf(different_style=True)
    with pytest.raises(ValueError,match="active"):
        _read(fixture_pdf(unsafe=True))


def lines():
    return (
        _Line("Python software testing",42,75,151,85),
        _Line("Embedded firmware design",42,91,160,101),
        _Line("Immutable example section",42,125,166,135),
    )


def test_layout_scope_and_invalid_renders():
    before=lines()
    after=(
        replace(before[0],text=before[1].text,right=before[1].right),
        replace(before[1],text=before[0].text,right=before[0].right),
        before[2],
    )
    originals=tuple(line.text for line in before[:2])
    expected=originals[::-1]
    box=(0,0,595.2756,841.8898)
    assert len(_check_layout(before,after,originals,expected,box,()))==2
    for bad in (
        (replace(after[0],right=300),*after[1:]),
        (replace(after[0],left=45),*after[1:]),
        (*after[:2],replace(after[2],text="different")),
        (after[0],after[0],*after[1:]),
    ):
        with pytest.raises(ValueError):
            _check_layout(before,bad,originals,expected,box,())
    with pytest.raises(ValueError,match="link"):
        _check_layout(before,after,originals,expected,box,(("https://example.com", (40,754,180,770)),))


def test_raster_changes_outside_whitelist_rejected():
    before=_Raster(10,10,bytes(10*10*3))
    permitted=bytearray(before.rgb)
    permitted[3*(3*10+3)]=255
    box=(0,0,10,10)
    allowed=((2,2,5,5),)
    _check_rasters(before,_Raster(10,10,bytes(permitted)),box,allowed)
    permitted[0]=255
    with pytest.raises(ValueError,match="pixels"):
        _check_rasters(before,_Raster(10,10,bytes(permitted)),box,allowed)


_LOCALLY_CONFIGURED_GEOMETRY=os.environ.get("AJOB_TEST_PDF_GEOMETRY_PYTHON")
_POPPLER=shutil.which("pdftoppm") and (shutil.which("pdftotext") or _LOCALLY_CONFIGURED_GEOMETRY)


@pytest.mark.skipif(not _POPPLER,reason="Optional real local Poppler renderer absent; structural and layout rejection tests still run")
def test_real_poppler_text_and_full_raster_validation():
    source,prepared,plan=prepared_pdf()
    pdftotext=shutil.which("pdftotext")
    validator=PopplerPdfValidator(Path(pdftotext).resolve() if pdftotext else None,Path(shutil.which("pdftoppm")).resolve(),Path(_LOCALLY_CONFIGURED_GEOMETRY).resolve() if _LOCALLY_CONFIGURED_GEOMETRY else None)
    groups=discover_pdf_evidence_groups(source,validator=validator)
    indexes=tuple(slot.operation_index for slot in prepared.slots)
    assert any(tuple(choice.operation_index for choice in group)==indexes for group in groups)
    with pytest.raises(PermissionError):
        approve_pdf_mapping(source,slots=prepared.slots,validator=validator)
    mapping=approve_pdf_mapping(source,slots=prepared.slots,validator=validator,approved=True)
    new=prepare_mapped_pdf_ordering(source,mapping,target_topics=(Topic.EMBEDDED,),validator=validator)
    assert new.ordering.source_digest==mapping.source_digest
    with pytest.raises(ValueError,match="changed"):
        prepare_mapped_pdf_ordering(fixture_pdf(alternate=True),mapping,target_topics=(Topic.EMBEDDED,),validator=validator)
    candidate=build_candidate_pdf(source,prepared,plan,validator=validator,approved=True)
    assert validator.lines(candidate)[1].text=="Embedded firmware design"
    assert validator.raster(candidate).rgb!=validator.raster(source).rgb
    source,prepared,plan=prepared_pdf(linked=True)
    with pytest.raises(ValueError,match="link"):
        build_candidate_pdf(source,prepared,plan,validator=validator,approved=True)


def _variant_fixture():
    from src.resume.pdf_evidence_tailoring import PdfApprovedVariant, PdfVariantGroup
    source=fixture_pdf()
    indexes=[index for index,(operands,op) in enumerate(_read(source)[3]) if op==b"Tj"]
    # Two separate complete source sentences (fictional skills). The alternatives
    # only emphasize different wording from the same approved underlying fact.
    groups=(
        PdfVariantGroup((PdfLineSlot(indexes[1],(Topic.PYTHON,)),),(
            PdfApprovedVariant(("Python software testing",),(Topic.PYTHON,)),
            PdfApprovedVariant(("Python software tests",),(Topic.TESTING,)),
        )),
        PdfVariantGroup((PdfLineSlot(indexes[2],(Topic.EMBEDDED,)),),(
            PdfApprovedVariant(("Embedded firmware design",),(Topic.EMBEDDED,)),
            PdfApprovedVariant(("Embedded FW design",),(Topic.HARDWARE,)),
        )),
    )
    return source,groups


def test_variant_structural_checks_and_multiple_groups():
    from hashlib import sha256
    from src.resume.pdf_evidence_tailoring import PdfVariantMapping,_replace_variant_groups
    source,groups=_variant_fixture()
    mapping=PdfVariantMapping(sha256(source).hexdigest(),groups)
    candidate,_,links,originals,expected=_replace_variant_groups(source,mapping,(1,1))
    assert expected==(groups[0].variants[1].lines,groups[1].variants[1].lines)
    assert len(links)==1
    text=PdfReader(BytesIO(candidate)).pages[0].extract_text()
    assert "Python software tests" in text and "Embedded FW design" in text
    assert "Python software testing" not in text and "Embedded firmware design" not in text
    assert "Immutable example section" in text
    with pytest.raises(ValueError):
        _replace_variant_groups(source,replace(mapping,groups=(groups[0],groups[0])),(1,1))
    with pytest.raises(ValueError):
        _replace_variant_groups(source,mapping,(1,9))


@pytest.mark.skipif(not _POPPLER,reason="Real local PDF renderer not available")
def test_approved_variants_ranked_in_one_request_and_rendered_locally():
    from src.resume.pdf_evidence_tailoring import (
        approve_pdf_variant_mapping,prepare_mapped_pdf_variants,build_candidate_variant_pdf,
    )
    source,groups=_variant_fixture()
    pdftotext=shutil.which("pdftotext")
    validator=PopplerPdfValidator(Path(pdftotext).resolve() if pdftotext else None,Path(shutil.which("pdftoppm")).resolve(),Path(_LOCALLY_CONFIGURED_GEOMETRY).resolve() if _LOCALLY_CONFIGURED_GEOMETRY else None)
    with pytest.raises(PermissionError):
        approve_pdf_variant_mapping(source,groups=groups,validator=validator)
    mapping=approve_pdf_variant_mapping(source,groups=groups,validator=validator,approved=True)
    prepared=prepare_mapped_pdf_variants(source,mapping,target_topics=(Topic.TESTING,Topic.HARDWARE),validator=validator)
    data=prepared.ordering.request.to_payload()
    assert len(data["facts"])==4
    assert "Firmware design" not in str(data)
    plan=validate_ordering(prepared.ordering,{"request_id":data["request_id"],"ordered_fact_ids":["f3","f1","f2","f0"]})
    candidate=build_candidate_variant_pdf(source,prepared,plan,validator=validator,approved=True)
    text=PdfReader(BytesIO(candidate)).pages[0].extract_text()
    assert groups[0].variants[1].lines[0] in text and groups[1].variants[1].lines[0] in text
    assert "SYNTHETIC RESUME" in text
    with pytest.raises(ValueError):
        build_candidate_variant_pdf(source,prepared,replace(plan,ids=("f0","f0","f2","f3")),validator=validator,approved=True)
    too_long=replace(groups[0].variants[1],lines=("Python software tests alongside an extremely long unsupported phrase",))
    bad=replace(groups[0],variants=(groups[0].variants[0],too_long))
    with pytest.raises(ValueError):
        approve_pdf_variant_mapping(source,groups=(bad,groups[1]),validator=validator,approved=True)


def test_renderer_subprocess_does_not_inherit_service_environment(monkeypatch):
    import os
    import subprocess
    from src.resume.pdf_evidence_tailoring import PopplerPdfValidator
    import sys
    executable = Path(sys.executable).resolve()
    forbidden = ("DATABASE_URL", "AJOB_MOBILE_DATABASE_URL", "SUPABASE_SERVICE_ROLE_KEY",
                 "OPENAI_API_KEY", "PATH", "PYTHONPATH", "POPPLER_DATADIR",
                 "LD_PRELOAD", "TEMP", "SYSTEMROOT")
    for key in forbidden:
        monkeypatch.setenv(key, "synthetic-inheritance-guard")
    calls = []
    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, b"synthetic-output", b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    validator = PopplerPdfValidator(executable, executable, executable)
    assert validator._run(executable, ("-fixture",), b"synthetic", 1024) == b"synthetic-output"
    args, kwargs = calls[0]
    assert args == [str(executable.resolve()), "-fixture"]
    assert kwargs["cwd"] == str(executable.resolve().parent)
    assert kwargs["shell"] is False
    assert kwargs["check"] is True
    assert set(kwargs["env"]) == ({"SystemRoot"} if os.name == "nt" else set())
    assert "synthetic-inheritance-guard" not in kwargs["env"].values()
    assert not any(key.casefold() in {value.casefold() for value in forbidden[:-1]}
                   for key in kwargs["env"])
    assert kwargs["timeout"] == 15


def test_real_renderer_child_cannot_read_service_marker_or_parent_cwd(monkeypatch):
    import json
    import sys
    from src.resume.pdf_evidence_tailoring import PopplerPdfValidator
    # Actual process launch in every CI environment, with a fake marker rather
    # than accessing any real credential. Test only the marker and working dir;
    # do not dump environment variables.
    executable = Path(sys.executable).resolve()
    monkeypatch.setenv("AJOB_SYNTHETIC_PRIVATE_MARKER", "fixture-only-value")
    code = ("import json,os;"
            "print(json.dumps({'marker_present':'AJOB_SYNTHETIC_PRIVATE_MARKER' in os.environ,"
            "'cwd':os.getcwd()}))")
    validator = PopplerPdfValidator(None, executable)
    result = json.loads(validator._run(executable, ("-I", "-c", code), b"synthetic", 4096))
    assert result["marker_present"] is False
    assert Path(result["cwd"]).resolve() == executable.parent.resolve()
