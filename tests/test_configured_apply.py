"""Synthetic local setup/preflight tests: no real document, key, remote DB, or network."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest
from src.applications import configured_apply as cfg
from src.applications.shared_apply import ApplyStore, JobSnapshot, RenderNotStarted, Unavailable
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.real_apply import RealApplyAdapter
from starlette.testclient import TestClient
import re
from src.models import JobPosting
from src.resume.evidence_tailoring import Topic
from src.resume.openai_ordering import OrderingNotStarted
from src.resume.pdf_evidence_tailoring import PdfVariantMapping, PopplerPdfValidator
from test_pdf_evidence_tailoring import _variant_fixture


class DemoProtector:
    def seal(self, payload):
        return payload

    def open(self, payload):
        return payload


def _fixture(tmp_path):
    directory=tmp_path/"resume";directory.mkdir()
    root=tmp_path/"private";root.mkdir()
    source, groups=_variant_fixture()
    master=directory/"master.pdf";master.write_bytes(source)
    ppm=tmp_path/"pdftoppm.exe";ppm.write_bytes(b"synthetic executable")
    text=tmp_path/"pdftotext.exe";text.write_bytes(b"synthetic text executable")
    def executable(path):
        return {"path":str(path),"sha256":sha256(path.read_bytes()).hexdigest()}
    value={"version":1,"owner_approved":True,"source_filename":master.name,
           "source_sha256":sha256(source).hexdigest(),
           "renderers":{"pdftoppm":executable(ppm),"pdftotext":executable(text),"geometry_python":None},
           "groups":[{"slots":[{"operation_index":slot.operation_index,"topics":[t.value for t in slot.topics]} for slot in g.slots],
                      "variants":[{"lines":list(v.lines),"topics":[t.value for t in v.topics]} for v in g.variants]} for g in groups]}
    file=root/cfg.MAPPING_NAME
    def write():
        file.write_bytes(json.dumps(value).encode())
    write()
    return root,directory,master,ppm,value,write,groups


def test_owner_approved_strict_mapping_and_exact_paths(tmp_path):
    root,directory,master,ppm,value,write,groups=_fixture(tmp_path)
    checks=[]
    settings,path,source,validator=cfg.load_local_mapping(root,directory,guard=checks.append,protector=DemoProtector())
    assert path==master and source==master.read_bytes() and settings.mapping.groups==groups
    assert checks==[root,root/cfg.MAPPING_NAME,root/cfg.MAPPING_NAME]
    master.write_bytes(b"changed")
    with pytest.raises(ValueError):
        cfg.load_local_mapping(root,directory,guard=lambda _:None,protector=DemoProtector())


@pytest.mark.parametrize("change",[
    lambda d:d.update(owner_approved=1),
    lambda d:d.update(version=True),
    lambda d:d.update(source_filename="../master.pdf"),
    lambda d:d.update(source_filename="master.pdf:other"),
    lambda d:d["renderers"]["pdftoppm"].update(path="pdftoppm.exe"),
    lambda d:d["renderers"].update(geometry_python=d["renderers"]["pdftotext"]),
    lambda d:d["groups"][0]["slots"][0].update(operation_index=True),
    lambda d:d["groups"][0]["variants"][0].update(topics=["invented"]),
    lambda d:d["groups"][0]["variants"][0].update(lines=["bad\nline"]),
    lambda d:d.update(extra=True),
])
def test_reject_unapproved_or_untrusted_mapping(tmp_path,change):
    *_,value,write,groups=_fixture(tmp_path)
    change(value)
    with pytest.raises(ValueError):
        cfg.parse_reviewed_mapping(json.dumps(value).encode())


def test_reject_duplicate_keys_and_oversize():
    with pytest.raises(ValueError):
        cfg.parse_reviewed_mapping(b'{"version":1,"version":1}')
    with pytest.raises(ValueError):
        cfg.parse_reviewed_mapping(b" "*(cfg._MAX_MAPPING+1))


def test_renderer_binary_change_fails_before_use(tmp_path):
    root,directory,master,ppm,value,write,groups=_fixture(tmp_path)
    ppm.write_bytes(b"tampered binary")
    with pytest.raises(ValueError):
        cfg.load_local_mapping(root,directory,guard=lambda _:None,protector=DemoProtector())


def test_disabled_never_touches_paths_or_provider(monkeypatch):
    def unexpected(*a,**kw):
        pytest.fail("disabled Apply accessed config")
    for name in ("private_root","PrivateWindowsGuard","DPAPIProtector","open_windows","BudgetLedger","OpenAIOrderingProvider"):
        monkeypatch.setattr(cfg,name,unexpected)
    assert cfg.compose_real_apply(enabled=False,resume_directory=None,
        read_canonical_job=unexpected,compare_and_set=unexpected) is None
    monkeypatch.delenv(cfg.FLAG,raising=False)
    assert cfg.configured_enabled() is False
    monkeypatch.setenv(cfg.FLAG,"true")
    assert cfg.configured_enabled() is False


def _job(title="Embedded firmware testing"):
    return JobPosting(title,"Synthetic employer","Israel","https://example.test/job/1",source="https://example.test",
        description="Use Python and C++",requirements="Firmware test development",id=1,status="new")


def test_invalid_setup_keeps_owner_dashboard_available_but_blocks_real_apply(monkeypatch):
    def fail():
        raise Unavailable("do not expose private path")
    monkeypatch.setattr(cfg,"private_root",fail)
    job=_job()
    adapter=cfg.compose_real_apply(enabled=True,resume_directory=None,read_canonical_job=lambda _:job,compare_and_set=lambda *_:pytest.fail("unexpected write"))
    assert adapter is not None and adapter.available is False and not adapter.can_apply(job)
    assert adapter.transition(job,"reviewed") is False
    with pytest.raises(Unavailable):
        adapter.perform(1,"generate",{"expected_status":"new"})


def test_partial_activation_keeps_existing_desktop_and_mobile_pages(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL",raising=False)
    monkeypatch.delenv("AJOB_LOCAL_JOB_HTTPS",raising=False)
    repo=JobRepository(tmp_path/"jobs.db")
    repo.initialize()
    job_id=repo.save(_job())
    def no_setup():
        pytest.fail("Unsupported repository must not open private config")
    monkeypatch.setattr(cfg,"private_root",no_setup)
    desktop=TestClient(create_app(database_path=tmp_path/"jobs.db",outreach_database_path=tmp_path/"outreach.db",
        application_database_path=tmp_path/"applications.db", personal_notes_database_path=tmp_path/"notes.db",
        notification_recipient_updater=None,contact_people_path=tmp_path/"contacts.json",
        source_health_path=tmp_path/"health.json",strict_student_default=True,enable_configured_apply=True),
        base_url="http://127.0.0.1:8001")
    assert desktop.get("/health").json()["real_apply_ready"] is False
    detail=desktop.get(f"/jobs/{job_id}")
    assert detail.status_code==200 and "Apply unavailable" in detail.text
    token=re.search(r'name="csrf_token" value="([^"]+)"',detail.text).group(1)
    assert desktop.post(f"/jobs/{job_id}/status",data={"status":"applied","expected_status":"new","csrf_token":token}).status_code==403
    adapter=RealApplyAdapter(None,read_job=lambda jid:JobSnapshot.from_canonical_job(repo.get_by_id(jid)),
        compare_and_set=lambda *_:False,render=lambda _:None,enabled=True,available=False)
    mobile=TestClient(create_mobile_app(repo,MobileAccess("test.example.ts.net","owner@example.test"),
        status_writer=lambda *_:False,real_apply=adapter),base_url="https://test.example.ts.net",
        headers={"tailscale-user-login":"owner@example.test","x-forwarded-proto":"https"},client=("127.0.0.1",52000))
    assert mobile.get(f"/jobs/{job_id}").status_code==200
    assert "Apply unavailable" in mobile.get(f"/jobs/{job_id}").text
    assert repo.get_by_id(job_id).status=="new"


def test_no_overlap_and_stale_job_fail_before_provider(tmp_path):
    root,directory,master,ppm,value,write,groups=_fixture(tmp_path)
    settings,source_path,source,validator=cfg.load_local_mapping(root,directory,guard=lambda _:None,protector=DemoProtector())
    unrelated=replace(_job(),title="Accountant",description="",requirements="")
    class Never:
        def suggest_order(self,_):
            pytest.fail("Paid provider must not be contacted")
    renderer=cfg.LocalVariantRenderer(lambda:(settings,source_path,source,validator),lambda _:unrelated,Never())
    with pytest.raises(RenderNotStarted):
        renderer(JobSnapshot.from_canonical_job(unrelated))
    with pytest.raises(RenderNotStarted):
        renderer(JobSnapshot.from_canonical_job(_job()))


def test_fixed_vocabulary_only():
    job=_job("Embedded firmware, formal verification and C++")
    tags=cfg.target_topics(job)
    assert {Topic.EMBEDDED,Topic.VERIFICATION,Topic.PYTHON,Topic.CPP,Topic.TESTING} <= set(tags)
    assert all(type(tag) is Topic for tag in tags)
    assert Topic.C not in cfg.target_topics(replace(job,title="C++",description="",requirements=""))


@pytest.mark.skipif(not (shutil.which("pdftoppm") and (shutil.which("pdftotext") or os.environ.get("AJOB_TEST_PDF_GEOMETRY_PYTHON"))),
                    reason="Optional local PDF renderer not installed")
def test_composed_fake_provider_and_actual_pdf_rendering(tmp_path):
    root,directory,master,ppm,value,write,groups=_fixture(tmp_path)
    source=master.read_bytes()
    real_ppm=Path(shutil.which("pdftoppm")).resolve()
    real_text=shutil.which("pdftotext")
    geometry=os.environ.get("AJOB_TEST_PDF_GEOMETRY_PYTHON") if not real_text else None
    def executable(path):
        if path is None:
            return None
        path=Path(path).resolve()
        return cfg.Executable(path,sha256(path.read_bytes()).hexdigest())
    settings=cfg.ReviewedMapping(master.name,PdfVariantMapping(sha256(source).hexdigest(),groups),
        executable(real_ppm),executable(real_text),executable(geometry))
    validator=PopplerPdfValidator(Path(real_text).resolve() if real_text else None,real_ppm,Path(geometry).resolve() if geometry else None)
    calls=[]; pre_http=[]
    class Fake:
        def suggest_order(self,payload):
            if not pre_http:
                pre_http.append("definite no call")
                raise OrderingNotStarted("synthetic pre-HTTP failure")
            calls.append(payload)
            assert set(payload)=={"request_id","target_topics","facts"}
            assert all(set(fact)=={"id","topics"} for fact in payload["facts"])
            assert "Synthetic employer" not in str(payload) and "Python software tests" not in str(payload)
            # Select reviewed alternatives first in each of the two groups.
            return {"request_id":payload["request_id"],"ordered_fact_ids":["f1","f3","f0","f2"]}
    repo=JobRepository(tmp_path/"jobs.db")
    repo.initialize()
    job_id=repo.save(_job())
    def job_reader(jid):
        return repo.get_by_id(jid)
    def cas(jid,target,expected):
        return repo.update_status(jid,target,expected_status=expected) is not None
    renderer=cfg.LocalVariantRenderer(lambda:(settings,master,source,validator),job_reader,Fake())
    shared=tmp_path/"shared";shared.mkdir()
    stores=[ApplyStore(shared,DemoProtector(),lambda _:None) for _ in range(2)]
    adapters=[RealApplyAdapter(store,read_job=lambda jid:JobSnapshot.from_canonical_job(job_reader(jid)),
        compare_and_set=cas,render=renderer,enabled=True,snapshot_from_job=JobSnapshot.from_canonical_job) for store in stores]
    D="http://127.0.0.1:8001"; M="https://test.example.ts.net"
    desktop=TestClient(create_app(database_path=tmp_path/"jobs.db",outreach_database_path=tmp_path/"outreach.db",
        application_database_path=tmp_path/"applications.db",personal_notes_database_path=tmp_path/"notes.db",
        notification_recipient_updater=None,contact_people_path=tmp_path/"contacts.json",
        source_health_path=tmp_path/"health.json",strict_student_default=True,real_apply=adapters[0]),base_url=D)
    mobile=TestClient(create_mobile_app(repo,MobileAccess("test.example.ts.net","owner@example.test"),
        status_writer=cas,real_apply=adapters[1]),base_url=M,
        headers={"tailscale-user-login":"owner@example.test","x-forwarded-proto":"https"},client=("127.0.0.1",52000))
    def token(client):
        return re.search(r'data-csrf="([^"]+)"',client.get(f"/jobs/{job_id}").text).group(1)
    endpoint=f"/jobs/{job_id}/apply"
    data={"contact":"Demo Contact","expected_status":"new","csrf_token":token(desktop),"operation_id":"1"*32}
    before=desktop.post(endpoint+"/generate",data=data,headers={"origin":D})
    assert before.status_code==503 and before.json()=={"error":"generation_not_started"}
    assert not calls
    assert desktop.post(endpoint+"/resume",data={"expected_status":"new","csrf_token":token(desktop)},headers={"origin":D}).json()=={"state":"empty"}
    # A separate explicit generation click, not an automatic retry.
    data["operation_id"]="3"*32
    generated=desktop.post(endpoint+"/generate",data=data,headers={"origin":D})
    assert generated.status_code==200
    artifact=generated.json()["artifact_id"]
    assert mobile.get(endpoint+"/pdf/"+artifact).content!=source
    assert mobile.get(endpoint+"/pdf/"+artifact).content.startswith(b"%PDF-")
    confirmed=mobile.post(endpoint+"/confirm",data={**data,"csrf_token":token(mobile),"operation_id":"2"*32,
        "artifact_id":artifact,"message_sent":"yes","pdf_reviewed":"yes"},headers={"origin":M})
    assert confirmed.json()=={"status":"applied"}
    assert repo.get_by_id(job_id).status=="applied" and master.read_bytes()==source and len(calls)==1
    assert "Demo Contact" in desktop.get(f"/jobs/{job_id}").text
