"""Integrated rehearsal: two independent shared Apply stores + actual dashboard entry points."""
from hashlib import sha256
import hmac
from io import BytesIO
import re
from pypdf import PdfWriter
from starlette.testclient import TestClient
from src.applications.shared_apply import ApplyStore, JobSnapshot, PreparedPDF, Unavailable
from src.models import JobPosting
from src.storage.job_repository import JobRepository
from src.web.app import create_app
from src.web.mobile import MobileAccess, create_mobile_app
from src.web.real_apply import RealApplyAdapter

D="http://127.0.0.1:8001"
M="https://test.example.ts.net"
OWNER={"tailscale-user-login":"owner@example.test","x-forwarded-proto":"https"}


class DemoProtector:
    """Fixture only, never production encryption."""
    def seal(self, data):
        return hmac.digest(b"test-only",data,"sha256")+data

    def open(self,data):
        if not hmac.compare_digest(data[:32],hmac.digest(b"test-only",data[32:],"sha256")):
            raise Unavailable("Synthetic integrity failure")
        return data[32:]


def test_shared_actual_apply_routes_and_stage_across_apps(tmp_path, monkeypatch):
    for name in ("DATABASE_URL","AJOB_LOCAL_JOB_HTTPS","AJOB_SOURCE_HEALTH_PATH","AJOB_CANDIDATE_PROFILE_JSON"):
        monkeypatch.delenv(name,raising=False)
    repo=JobRepository(tmp_path/"jobs.db")
    repo.initialize()
    one,two=[repo.save(JobPosting(f"Demo student {i}","Example employer","Tel Aviv, Israel",
        f"https://example.test/{i}",description="Synthetic job",source="https://example.test",is_relevant=True,status="new")) for i in range(2)]
    root=tmp_path/"synthetic-shared";root.mkdir()
    stores=[ApplyStore(root,DemoProtector(),lambda path:None) for _ in range(2)]
    writer=PdfWriter();writer.add_blank_page(width=612,height=792)
    stream=BytesIO();writer.write(stream);pdf=stream.getvalue()
    renders=[]; writes=[]
    def read_job(jid):
        job=repo.get_by_id(jid)
        return JobSnapshot.from_canonical_job(job) if job else None
    def cas(jid,target,expected):
        writes.append((jid,target,expected))
        return repo.update_status(jid,target,expected_status=expected) is not None
    def render(snapshot):
        renders.append(snapshot.job_id)
        if snapshot.job_id == two:
            raise TimeoutError("Synthetic provider outcome unknown")
        return PreparedPDF(pdf,sha256(b"synthetic source").hexdigest())
    desktop_adapter,mobile_adapter=[RealApplyAdapter(store,read_job=read_job,compare_and_set=cas,render=render,enabled=True,snapshot_from_job=JobSnapshot.from_canonical_job) for store in stores]
    desktop=TestClient(create_app(database_path=tmp_path/"jobs.db",outreach_database_path=tmp_path/"outreach.db",
        application_database_path=tmp_path/"applications.db",personal_notes_database_path=tmp_path/"notes.db",
        notification_recipient_updater=None,contact_people_path=tmp_path/"contacts.json",
        source_health_path=tmp_path/"health.json",strict_student_default=True,real_apply=desktop_adapter),base_url=D)
    mobile=TestClient(create_mobile_app(repo,MobileAccess("test.example.ts.net","owner@example.test"),
        status_writer=cas,real_apply=mobile_adapter),base_url=M,headers=OWNER,client=("127.0.0.1",52000))

    def token(client,jid):
        return re.search(r'data-csrf="([^"]+)"',client.get(f"/jobs/{jid}").text).group(1)

    g="1"*32;c="2"*32
    path=f"/jobs/{one}/apply"
    fields={"contact":"Synthetic Person","expected_status":"new","csrf_token":token(desktop,one),"operation_id":g}
    assert desktop.post(path+"/generate",data=fields,headers={"origin":D}).json()=={"artifact_id":g}
    assert desktop.post(path+"/generate",data=fields,headers={"origin":D}).status_code==200
    assert renders==[one]
    resume={"expected_status":"new","csrf_token":token(mobile,one)}
    assert mobile.post(path+"/resume",data=resume,headers={"origin":M}).json()=={
        "state":"ready","artifact_id":g,"contact":"Synthetic Person"}
    assert mobile.post(path+"/resume",data=resume,headers={"origin":"https://evil.test"}).status_code==403
    assert mobile.post(path+"/resume",data={**resume,"csrf_token":"bad"},headers={"origin":M}).status_code==403
    assert mobile.post(path+"/generate",data={**fields,"csrf_token":resume["csrf_token"],"operation_id":"3"*32},headers={"origin":M}).json()=={"artifact_id":g}
    assert renders==[one]
    assert mobile.get(path+"/pdf/"+g).content==pdf
    assert mobile.get(f"/jobs/{two}/apply/pdf/{g}").status_code==404
    confirm={**fields,"csrf_token":token(mobile,one),"operation_id":c,"artifact_id":g,"message_sent":"yes","pdf_reviewed":"yes"}
    assert mobile.post(path+"/confirm",data=confirm,headers={"origin":M}).json()=={"status":"applied"}
    assert mobile.post(path+"/confirm",data=confirm,headers={"origin":M}).status_code==200
    assert writes==[(one,"applied","new")]
    assert "Synthetic Person" in desktop.get(f"/jobs/{one}").text
    applied_token=token(desktop,one)
    milestone={"artifact_id":g,"expected_status":"applied","csrf_token":applied_token,"milestone":"referral_email_received","recorded":"yes"}
    assert desktop.post(path+"/milestone",data=milestone,headers={"origin":D}).json()=={"recorded":"referral_email_received"}
    record=stores[1].latest(read_job(one))
    assert record.stage==3 and record.contact_replied_at is None and record.confirmed_count==2
    assert "Stage 3" in mobile.get(f"/jobs/{one}").text
    assert desktop.get(path+"/pdf/"+g).content==pdf
    # All normal status paths refuse moving a confirmed application backwards.
    assert desktop.post(f"/jobs/{one}/status",data={"status":"reviewed","expected_status":"applied","csrf_token":applied_token},
                        headers={"origin":D}).status_code==409
    assert writes==[(one,"applied","new")]


    # A lost generation response is ambiguous. Different op IDs or a second
    # dashboard cannot silently pay again, even if the page was refreshed.
    path2=f"/jobs/{two}/apply/generate"
    second={"contact":"Synthetic Person","expected_status":"new","csrf_token":token(desktop,two),"operation_id":"4"*32}
    assert desktop.post(path2,data=second,headers={"origin":D}).status_code==409
    # Pending generation stays visible after reload; no second render from
    # either dashboard or a fresh nonce.
    assert 'data-desktop-apply-open' in desktop.get(f"/jobs/{two}").text
    assert mobile.post(f"/jobs/{two}/apply/resume",data={"expected_status":"new","csrf_token":token(mobile,two)},
                       headers={"origin":M}).json()=={"state":"pending_generation"}
    result=desktop.post(path2,data={**second,"operation_id":"5"*32},headers={"origin":D})
    assert result.status_code==409 and result.json()["error"]=="pending_operation"
    assert renders==[one,two]
    assert writes==[(one,"applied","new")]
