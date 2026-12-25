"""Real HTTP paths use fake store and canonical isolated jobs; no CV, API or live services."""
from types import SimpleNamespace
import re
import secrets
import pytest
from starlette.testclient import TestClient
from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.real_apply import RealApplyAdapter

ORIGIN = "http://127.0.0.1:8001"
MOBILE_ORIGIN = "https://test.example.ts.net"
OWNER = {"tailscale-user-login": "owner@example.test", "x-forwarded-proto": "https"}
PDF = b"%PDF-1.7\nsynthetic fixture\n%%EOF"


class FakeStore:
    def __init__(self):
        self.generated = {}
        self.records = {}
        self.calls = 0

    def can_apply(self, job):
        return job.status in {"new", "reviewed"} and job.job_id not in self.records

    def workflow_visible(self, job):
        return self.can_apply(job)

    def resume(self, job, *, read_job, verify_original=None):
        for artifact, (jid, contact, status) in self.generated.items():
            if jid == job.job_id and status == job.status:
                return {'state':'ready','artifact_id':artifact,'contact':contact}
        return {'state':'empty'}

    def generate(self, job, contact, operation_id, *, read_job, render, verify_original=None):
        if not self.can_apply(job):
            raise ValueError("stale")
        value = self.generated.get(operation_id)
        expected = (job.job_id, contact, job.status)
        if value is not None and value != expected:
            raise ValueError("wrong owner")
        if value is None:
            self.calls += 1
            self.generated[operation_id] = expected
        return operation_id

    def download(self, job, artifact, *, verify_original=None):
        if self.generated.get(artifact, (None,))[0] != job.job_id:
            raise ValueError("wrong job")
        return PDF

    def confirm(self, job, contact, artifact_id, operation_id, *, message_sent, read_job, compare_and_set, verify_original=None):
        prior = self.records.get(job.job_id)
        if prior:
            if prior.operation_id != operation_id:
                raise ValueError("already applied")
            return prior
        if not message_sent or self.generated.get(artifact_id) != (job.job_id, contact, job.status):
            raise ValueError("wrong artifact")
        if not compare_and_set(job.job_id, "applied", job.status):
            raise ValueError("changed")
        record = SimpleNamespace(artifact_id=artifact_id, contact=contact, operation_id=operation_id,
                                 confirmed_at="2026-01-01T00:00:00+00:00", contact_replied_at=None,
                                 referral_email_received_at=None, stage=1)
        self.records[job.job_id] = record
        return record

    def latest(self, job):
        return self.records.get(job.job_id) if job.status == "applied" else None

    def record_milestone(self, job, artifact_id, milestone, *, recorded, read_job):
        record = self.latest(job)
        if not recorded or not record or record.artifact_id != artifact_id:
            raise ValueError("wrong milestone")
        setattr(record, milestone + "_at", "2026-01-02T00:00:00+00:00")
        record.stage = 3 if record.referral_email_received_at else 2
        return record

    def legacy_transition(self, job, target, *, read_job, compare_and_set):
        return job.job_id not in self.records and compare_and_set(job.job_id, target, job.status)


@pytest.fixture
def apps(tmp_path, monkeypatch):
    for key in ("DATABASE_URL", "AJOB_LOCAL_JOB_HTTPS", "AJOB_SOURCE_HEALTH_PATH", "AJOB_CANDIDATE_PROFILE_JSON"):
        monkeypatch.delenv(key, raising=False)
    repo = JobRepository(tmp_path / "jobs.db")
    repo.initialize()
    one, two = [repo.save(JobPosting(f"Synthetic {i}", "Sample Co", "Tel Aviv, Israel",
        f"https://example.test/{i}", description="Synthetic student", source="fixture", is_relevant=True, status="new"))
        for i in range(2)]
    store = FakeStore()
    def snapshot(job_id):
        job = repo.get_by_id(job_id)
        return SimpleNamespace(job_id=job.id, status=job.status, url=job.job_url, source=job.source) if job else None
    def cas(job_id, target, expected):
        return repo.update_status(job_id, target, expected_status=expected) is not None
    adapter=RealApplyAdapter(store, read_job=snapshot, compare_and_set=cas, render=lambda job: None, enabled=True)
    app=create_app(database_path=tmp_path/"jobs.db", outreach_database_path=tmp_path/"outreach.db",
                   application_database_path=tmp_path/"application.db", personal_notes_database_path=tmp_path/"notes.db",
                   notification_recipient_updater=None, contact_people_path=tmp_path/"contacts.json",
                   source_health_path=tmp_path/"health.json", strict_student_default=True, real_apply=adapter)
    mobile=create_mobile_app(repo, MobileAccess("test.example.ts.net", "owner@example.test"),
                             status_writer=cas, real_apply=adapter)
    return (store, repo, one, two, TestClient(app,base_url=ORIGIN),
            TestClient(mobile,base_url=MOBILE_ORIGIN,headers=OWNER,client=("127.0.0.1", 52100)), mobile)


def fields(client, jid):
    page=client.get(f"/jobs/{jid}")
    assert page.status_code == 200
    return {"expected_status":"new", "contact":"Sample Contact",
            "csrf_token":re.search(r'data-csrf="([^"]+)"',page.text).group(1),
            "operation_id":secrets.token_hex(16)}


def test_explicit_same_job_real_apply_cross_device(apps):
    store, repo, one, two, desktop, mobile, _ = apps
    fields_d=fields(desktop,one)
    url=f"/jobs/{one}/apply"
    assert 'data-apply-mode="real"' in desktop.get(f"/jobs/{one}").text
    assert 'data-apply-mode="real"' in mobile.get(f"/jobs/{one}").text
    assert desktop.post(url+"/generate",data=fields_d,headers={"origin":ORIGIN}).status_code==200
    assert desktop.post(url+"/generate",data=fields_d,headers={"origin":ORIGIN}).status_code==200
    assert store.calls==1
    artifact=fields_d["operation_id"]
    pdf=mobile.get(url+"/pdf/"+artifact)
    assert pdf.status_code==200 and pdf.content==PDF and "no-store" in pdf.headers["Cache-Control"]
    assert mobile.get(f"/jobs/{two}/apply/pdf/{artifact}").status_code==404
    fields_m=fields(mobile,one)
    confirm={**fields_m,"artifact_id":artifact,"message_sent":"yes","pdf_reviewed":"yes"}
    assert mobile.post(url+"/confirm",data={**confirm,"pdf_reviewed":"no"},headers={"origin":MOBILE_ORIGIN}).status_code==400
    assert mobile.post(url+"/confirm",data=confirm,headers={"origin":MOBILE_ORIGIN}).status_code==200
    assert repo.get_by_id(one).status=="applied"
    assert mobile.post(url+"/confirm",data=confirm,headers={"origin":MOBILE_ORIGIN}).status_code==200
    assert "Sample Contact" in desktop.get(f"/jobs/{one}").text


def test_invalid_origin_csrf_owner_and_old_routes(apps):
    store, repo, one, two, desktop, mobile, app=apps
    url=f"/jobs/{one}/apply/generate"
    d=fields(desktop,one)
    m=fields(mobile,one)
    assert desktop.post(url,data=d,headers={"origin":"https://evil.test"}).status_code==403
    assert desktop.post(url,data={**d,"csrf_token":"bad"},headers={"origin":ORIGIN}).status_code==403
    assert desktop.post(url+"?x=y",data=d,headers={"origin":ORIGIN}).status_code==403
    assert desktop.post(url,data={**d,"arbitrary_path":"forbidden"},headers={"origin":ORIGIN}).status_code==400
    assert mobile.post(url,data=m,headers={"origin":"https://evil.test"}).status_code==403
    wrong=TestClient(app,base_url=MOBILE_ORIGIN,client=("127.0.0.1",52100),
                     headers={**OWNER,"tailscale-user-login":"other@example.test"})
    assert wrong.post(url,data=m,headers={"origin":MOBILE_ORIGIN}).status_code==403
    assert wrong.get(f"/jobs/{one}/apply/pdf/"+d["operation_id"]).status_code==403
    assert mobile.post(f"/jobs/{one}/status",data={"status":"applied","expected":"new","csrf_token":m["csrf_token"]},headers={"origin":MOBILE_ORIGIN}).status_code==403
    assert desktop.post(f"/jobs/{one}/status",data={"status":"applied","expected_status":"new","csrf_token":d["csrf_token"]},headers={"origin":ORIGIN}).status_code==403
    assert desktop.post(f"/jobs/{one}/apply-preview/generate",data=d).status_code==404
    assert mobile.post(f"/jobs/{one}/apply-preview/generate",data=m,headers={"origin":MOBILE_ORIGIN}).status_code==404
    assert store.calls==0 and repo.get_by_id(one).status=="new"


def test_factory_requires_explicit_activation():
    with pytest.raises(ValueError):
        RealApplyAdapter(None,read_job=None,compare_and_set=None,render=None)
