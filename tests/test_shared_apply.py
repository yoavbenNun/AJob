"""Synthetic provider-neutral shared Apply persistence and sync tests."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import hmac
from io import BytesIO
from pathlib import Path
import sqlite3
import threading
from urllib.parse import urlunsplit

from pypdf import PdfWriter
import pytest

from src.applications.shared_apply import (
    ApplyStore, Conflict, JobSnapshot, Pending, PreparedPDF, RenderNotStarted, Unavailable,
)
from src.models import JobPosting

G1 = "1" * 32
G2 = "2" * 32
C1 = "3" * 32
C2 = "4" * 32


class SyntheticProtector:
    """Fixture only; intentionally not a production crypto implementation."""
    def seal(self, value):
        body = bytes(c ^ 0xA9 for c in value)
        return hmac.digest(b"test-only", body, "sha256") + body

    def open(self, value):
        tag, body = value[:32], value[32:]
        if not hmac.compare_digest(tag, hmac.digest(b"test-only", body, "sha256")):
            raise Unavailable("Fixture integrity error.")
        return bytes(c ^ 0xA9 for c in body)


def make_pdf():
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "private-synthetic"
    root.mkdir(mode=0o700)
    guard = lambda path: None  # synthetic fixture only
    desktop = ApplyStore(root, SyntheticProtector(), guard)
    mobile = ApplyStore(root, SyntheticProtector(), guard)
    job = JobSnapshot.from_canonical_job(JobPosting(
        "Synthetic developer", "Mock employer", "Test location",
        "https://example.test/jobs/1?lang=en", source="https://example.test/jobs",
        description="Synthetic", id=1))
    jobs = {1: job}
    cas_calls = []
    pdf = make_pdf()
    renders = []

    def read_job(job_id):
        return jobs.get(job_id)

    def render(snapshot):
        renders.append(snapshot)
        return PreparedPDF(pdf, sha256(b"synthetic source").hexdigest())

    def cas(job_id, target, expected):
        cas_calls.append((job_id, target, expected))
        if jobs[job_id].status != expected:
            return False
        jobs[job_id] = replace(jobs[job_id], status=target)
        return True

    return desktop, mobile, job, jobs, read_job, render, cas, pdf, renders, cas_calls


def test_shared_lifecycle_pdf_and_independent_progress(setup):
    d, m, job, jobs, read, render, cas, pdf, renders, calls = setup
    artifact = d.generate(job, "Demo Contact", G1, read_job=read, render=render)
    assert artifact == G1
    assert m.download(job, artifact) == pdf
    assert m.generate(job, "Demo Contact", G1, read_job=read, render=render) == G1
    assert renders == [job]
    assert not d.latest(job)
    result = m.confirm(job, "Demo Contact", G1, C1, message_sent=True, read_job=read, compare_and_set=cas)
    assert result.stage == result.confirmed_count == 1
    assert d.latest(jobs[1]) == result
    assert d.download(jobs[1], G1) == pdf
    direct = d.record_milestone(jobs[1], G1, "referral_email_received", recorded=True, read_job=read)
    assert direct.stage == 3 and direct.confirmed_count == 2 and direct.contact_replied_at is None
    duplicate = m.record_milestone(jobs[1], G1, "referral_email_received", recorded=True, read_job=read)
    assert duplicate == direct
    complete = m.record_milestone(jobs[1], G1, "contact_replied", recorded=True, read_job=read)
    assert complete.stage == complete.confirmed_count == 3
    assert d.latest(jobs[1]) == complete
    assert calls == [(1, "applied", "new")]


def test_duplicate_confirmation_no_second_cas(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls = setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    first=d.confirm(job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)
    assert m.confirm(jobs[1],"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)==first
    with pytest.raises(Conflict):
        m.confirm(jobs[1],"Demo",G1,C2,message_sent=True,read_job=read,compare_and_set=cas)
    assert len(calls)==1


def test_attestation_contact_wrong_artifact_and_canonical_identity(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls = setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    for invalid in (replace(job, job_id=2), replace(job,url="https://example.test/jobs/2"),
                    replace(job,source="https://other.test/jobs")):
        with pytest.raises(Conflict):
            m.download(invalid,G1)
    with pytest.raises(Conflict):
        d.confirm(job,"Demo",G1,C1,message_sent=False,read_job=read,compare_and_set=cas)
    with pytest.raises(Conflict):
        d.confirm(job,"Other",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)
    assert calls==[]


@pytest.mark.parametrize("mutation", ["status","content","url","source"])
def test_stale_snapshot_never_writes(setup,mutation):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    changes={"status":{"status":"reviewed"},"content":{"content_sha256":"a"*64},
             "url":{"url":"https://example.test/jobs/2"},"source":{"source":"other"}}
    jobs[1]=replace(job,**changes[mutation])
    with pytest.raises(Conflict):
        d.confirm(job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)
    assert calls == []


def test_legacy_apply_blocked_and_pending_preserved(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    with pytest.raises(Conflict):
        m.legacy_transition(job,"applied",read_job=read,compare_and_set=cas)
    def uncertain(*args):
        cas(*args)
        raise TimeoutError("synthetic lost response")
    with pytest.raises(Pending):
        d.confirm(job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=uncertain)
    assert jobs[1].status == "applied"
    assert d.latest(jobs[1]) is None and m.latest(jobs[1]) is None
    observed=m.pending_observation(jobs[1],read_job=read)
    assert observed == {"operation_id":C1,"artifact_id":G1,"observed_status":"applied","outcome":"unknown"}
    for token in (C1,C2):
        with pytest.raises(Conflict):
            m.confirm(jobs[1],"Demo",G1,token,message_sent=True,read_job=read,compare_and_set=cas)
    with pytest.raises(Conflict):
        m.legacy_transition(jobs[1],"reviewed",read_job=read,compare_and_set=cas)
    assert len(calls)==1
    with pytest.raises(Pending):
        m.reconcile_applied(jobs[1],C1,G1,owner_attests_same_application=False,read_job=read)
    adopted=m.reconcile_applied(jobs[1],C1,G1,owner_attests_same_application=True,read_job=read)
    assert adopted.confirmation_method == "manual_reconciliation"
    assert d.latest(jobs[1])==adopted and len(calls)==1


def test_false_cas_rejects_and_replay_cannot_repeat(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    attempt=[]
    def reject(*args):
        attempt.append(args)
        return False
    for _ in range(2):
        with pytest.raises(Conflict):
            d.confirm(job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=reject)
    assert len(attempt)==1
    assert m.pending_observation(job,read_job=read) is None
    assert d.confirm(job,"Demo",G1,C2,message_sent=True,read_job=read,compare_and_set=cas).stage == 1


def test_generation_race_only_one_renderer(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    entered, release = threading.Event(), threading.Event()
    def slow_render(snapshot):
        entered.set()
        assert release.wait(5)
        return render(snapshot)
    with ThreadPoolExecutor(2) as pool:
        work=pool.submit(d.generate,job,"Demo",G1,read_job=read,render=slow_render)
        assert entered.wait(5)
        try:
            for token in (G1,G2):
                with pytest.raises(Pending):
                    m.generate(job,"Demo",token,read_job=read,render=render)
        finally:
            release.set()
        assert work.result()==G1
    assert renders==[job]


def test_confirm_race_with_other_dashboard_and_legacy_guard(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    entered, release=threading.Event(),threading.Event()
    def slow_cas(*args):
        entered.set()
        assert release.wait(5)
        return cas(*args)
    with ThreadPoolExecutor(2) as pool:
        work=pool.submit(d.confirm,job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=slow_cas)
        assert entered.wait(5)
        try:
            with pytest.raises(Pending):
                m.confirm(job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)
            with pytest.raises(Conflict):
                m.confirm(job,"Demo",G1,C2,message_sent=True,read_job=read,compare_and_set=cas)
            with pytest.raises(Conflict):
                m.legacy_transition(job,"reviewed",read_job=read,compare_and_set=cas)
        finally:
            release.set()
        assert work.result().stage==1
    assert len(calls)==1


@pytest.mark.parametrize("failure", ["invalid_pdf", "stale_status", "stale_source", "seal", "store", "commit"])
def test_post_render_failure_never_rebills_after_reload(setup, failure, monkeypatch):
    from contextlib import contextmanager

    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    # The render callback has returned a billable result before any of these
    # failures occur. The second dashboard must observe the existing reservation.
    original_transaction = d._transaction
    original_seal = d.protector.seal

    @contextmanager
    def failing_transaction():
        if failure == "store":
            raise sqlite3.OperationalError("synthetic unavailable store")
        with original_transaction() as db:
            yield db
        # The commit happened, but the caller never got a successful response.
        raise sqlite3.OperationalError("synthetic ambiguous commit")

    def result(snapshot):
        prepared = render(snapshot)
        if failure == "invalid_pdf":
            return PreparedPDF(b"not PDF", "a"*64)
        if failure == "stale_status":
            jobs[1] = replace(snapshot, status="reviewed")
        if failure == "seal":
            monkeypatch.setattr(d.protector, "seal",
                                lambda _: (_ for _ in ()).throw(Unavailable("synthetic seal failure")))
        if failure in {"store", "commit"}:
            monkeypatch.setattr(d, "_transaction", failing_transaction)
        return prepared

    verify = lambda _: failure != "stale_source"
    with pytest.raises(Pending):
        d.generate(job,"Demo",G1,read_job=read,render=result,verify_original=verify)
    monkeypatch.setattr(d,"_transaction",original_transaction)
    monkeypatch.setattr(d.protector,"seal",original_seal)
    current = jobs[1]
    if failure == "commit":
        assert m.resume(current,read_job=read)=={"state":"ready","artifact_id":G1,"contact":"Demo"}
        assert m.generate(current,"Demo",G2,read_job=read,render=render)==G1
        assert m.download(current,G1)==pdf
    else:
        assert m.resume(current,read_job=read)=={"state":"pending_generation"}
        with pytest.raises(Conflict):
            m.generate(current,"Demo",G1,read_job=read,render=render)
        with pytest.raises(Pending):
            m.generate(current,"Demo",G2,read_job=read,render=render)
        with pytest.raises(Conflict):
            m.download(current,G1)
    assert renders == [job] and not calls


def test_store_payload_encrypted_and_pdf_integrity_fail_closed(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    d.generate(job,"Synthetic Unique Contact",G1,read_job=read,render=render)
    raw=d.path.read_bytes()
    assert b"Synthetic Unique Contact" not in raw
    assert b"%PDF-" not in raw
    with sqlite3.connect(d.path) as db:
        db.execute("UPDATE artifacts SET pdf=X'010203'")
    with pytest.raises(Unavailable):
        m.download(job,G1)
    with pytest.raises(Unavailable):
        m.confirm(job,"Synthetic Unique Contact",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)
    assert calls==[]


def test_milestones_only_confirmed_same_artifact(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    assert d.generate(job,"Demo",G2,read_job=read,render=render)==G1
    assert renders==[job]
    with pytest.raises(Conflict):
        m.record_milestone(job,G1,"contact_replied",recorded=True,read_job=read)
    d.confirm(job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)
    with pytest.raises(Conflict):
        m.record_milestone(jobs[1],G2,"contact_replied",recorded=True,read_job=read)
    with pytest.raises(Conflict):
        m.record_milestone(jobs[1],G1,"contact_replied",recorded=False,read_job=read)
    assert d.latest(jobs[1]).stage==1


def test_overlay_and_untrusted_identity_rejected(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    # Construct invalid userinfo using nonsecret synthetic components; never publish a credential-shaped literal.
    userinfo = ":".join(("synthetic-user", "synthetic-value"))
    invalid_userinfo_url = urlunsplit(("https", "@".join((userinfo, "example.test")), "/", "", ""))
    for invalid in (replace(job,job_id=-1),replace(job,job_id=0),replace(job,job_id=4_000_000_000_001),replace(job,source="manual-url"),
                    replace(job,source=""),replace(job,url=invalid_userinfo_url),
                    replace(job,url="file:///secret"),replace(job,content_sha256="invalid")):
        with pytest.raises(Conflict):
            d.generate(invalid,"Demo",G1,read_job=read,render=render)
    assert renders==[]


def test_unrecognized_database_refused(tmp_path):
    with sqlite3.connect(tmp_path/"applications-v1.sqlite3") as db:
        db.execute("CREATE TABLE unexpected(id INTEGER)")
    with pytest.raises(Unavailable):
        ApplyStore(tmp_path,SyntheticProtector(),lambda p:None)


def test_can_apply_and_legacy_non_apply_status(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    assert d.can_apply(job)
    assert m.legacy_transition(job,"reviewed",read_job=read,compare_and_set=cas)
    assert d.can_apply(jobs[1])
    d.generate(jobs[1],"Demo",G1,read_job=read,render=render)
    d.confirm(jobs[1],"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas)
    assert not m.can_apply(jobs[1])
    assert d.latest(jobs[1]).confirmation_method=="cas_verified"
    with pytest.raises(Conflict):
        m.legacy_transition(jobs[1],"reviewed",read_job=read,compare_and_set=cas)


def test_unknown_render_outcome_blocks_new_operation_even_after_reload(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    attempts=[]
    def timeout(snapshot):
        attempts.append(snapshot)
        raise TimeoutError("remote operation may have been billed")
    with pytest.raises(Pending):
        d.generate(job,"Demo",G1,read_job=read,render=timeout)
    for token in (G1,G2):
        with pytest.raises(Pending):
            m.generate(job,"Demo",token,read_job=read,render=render)
    assert attempts==[job] and renders==[]
    assert not m.can_apply(job)


def test_definite_pre_provider_failure_allows_explicit_new_operation(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    def no_call(snapshot):
        raise RenderNotStarted("no provider attempt")
    with pytest.raises(RenderNotStarted):
        d.generate(job,"Demo",G1,read_job=read,render=no_call)
    assert m.resume(job,read_job=read)=={"state":"empty"}
    with pytest.raises(Pending):
        m.generate(job,"Demo",G1,read_job=read,render=render)
    assert m.generate(job,"Demo",G2,read_job=read,render=render)==G2
    assert renders==[job]


def test_ready_artifact_new_nonce_lost_response_resumes_without_spend(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    digest=sha256(b"synthetic source").hexdigest()
    same=lambda value:value==digest
    assert d.resume(job,read_job=read,verify_original=same)=={"state":"empty"}
    assert d.generate(job,"Demo",G1,read_job=read,render=render,verify_original=same)==G1
    # The first HTTP response can be lost. A new nonce from a different client
    # never reserves another generation for the same verified input.
    assert m.resume(job,read_job=read,verify_original=same)=={"state":"ready","artifact_id":G1,"contact":"Demo"}
    assert m.generate(job,"Demo",G2,read_job=read,render=render,verify_original=same)==G1
    assert m.download(job,G1,verify_original=same)==pdf
    with pytest.raises(Conflict):
        m.generate(job,"Other Contact",G2,read_job=read,render=render,verify_original=same)
    assert renders==[job] and not calls
    assert m.confirm(job,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas,verify_original=same).stage==1
    # Historical confirmed artifact remains accessible when master changes later.
    assert d.download(jobs[1],G1,verify_original=lambda _:False)==pdf


@pytest.mark.parametrize("change",["status","content","source_digest"])
def test_ready_stale_input_cannot_resume_rebill_download_or_confirm(setup,change):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    d.generate(job,"Demo",G1,read_job=read,render=render)
    if change=="status":
        jobs[1]=replace(job,status="reviewed")
    if change=="content":
        jobs[1]=replace(job,content_sha256="b"*64)
    current=jobs[1]
    verify=lambda _:change!="source_digest"
    for action in (
        lambda:m.resume(current,read_job=read,verify_original=verify),
        lambda:m.generate(current,"Demo",G2,read_job=read,render=render,verify_original=verify),
        lambda:m.download(current,G1,verify_original=verify),
        lambda:m.confirm(current,"Demo",G1,C1,message_sent=True,read_job=read,compare_and_set=cas,verify_original=verify),
    ):
        with pytest.raises(Conflict):
            action()
    assert renders==[job] and calls==[]


def test_pending_generation_remains_visible_read_only(setup):
    d,m,job,jobs,read,render,cas,pdf,renders,calls=setup
    with pytest.raises(Pending):
        d.generate(job,"Demo",G1,read_job=read,render=lambda _:(_ for _ in ()).throw(TimeoutError()))
    assert m.workflow_visible(job)
    assert m.resume(job,read_job=read)=={"state":"pending_generation"}
    with pytest.raises(Pending):
        m.generate(job,"Demo",G2,read_job=read,render=render)
    assert not renders
