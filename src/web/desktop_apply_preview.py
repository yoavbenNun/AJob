"""Isolated desktop Apply prototype. No real CV, provider, or production DB access.

An explicit preview factory creates a brand new synthetic SQLite database. PDFs
are immutable BLOB artifacts, never arbitrary paths. Final confirmation and the
synthetic job's status are recorded atomically in the same SQLite transaction.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import secrets
import sqlite3

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pypdf import PdfWriter
from pypdf.generic import (
    DictionaryObject, DecodedStreamObject, NameObject,
)

from src.models import JobPosting
from src.storage.job_repository import JobRepository


DEMO_SOURCE = "ajob-apply-preview"
DEMO_URL_PREFIX = "https://example.test/desktop-apply-preview/"
OPEN_STATUSES = ("new", "reviewed")
TOKEN_RE = re.compile(r"[0-9a-f]{32}\Z", re.ASCII)


def mock_tailored_pdf() -> bytes:
    """A conspicuously labelled mock artifact; never parses a real resume."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 17 Tf 52 720 Td (SYNTHETIC DEMO CV) Tj "
                     b"/F1 12 Tf 0 -38 Td (Mock provider - not for application) Tj "
                     b"0 -30 Td (No actual resume was read or changed.) Tj "
                     b"0 -22 Td (No external model was called.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _contact(value):
    if not isinstance(value, str):
        raise HTTPException(400, "Enter the LinkedIn contact name.")
    value = value.strip()
    if not value or len(value) > 120 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise HTTPException(400, "Enter a valid LinkedIn contact name (1-120 characters).")
    return value


def _token(value):
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        raise HTTPException(404, "Artifact not found.")
    return value


class DesktopApplyPreview:
    """All application artifacts and status updates stay inside this demo DB."""

    def __init__(self, root: Path, *, focused_workspace: bool = False):
        self.focused_workspace = focused_workspace
        # Refuse to adopt an existing directory or database. Production callers
        # have no environment switch to activate this feature accidentally.
        self.root = root.resolve()
        self.root.mkdir(mode=0o700, parents=False, exist_ok=False)
        self.database_path = self.root / "preview-jobs.db"
        self.repository = JobRepository(self.database_path)
        self.repository.initialize()
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE preview_application_artifacts (
                artifact_id TEXT PRIMARY KEY, job_id INTEGER NOT NULL,
                job_url TEXT NOT NULL, expected_status TEXT NOT NULL,
                contact TEXT NOT NULL, pdf BLOB NOT NULL, fingerprint TEXT NOT NULL,
                created_at TEXT NOT NULL, confirmed_at TEXT,
                contact_replied_at TEXT, referral_email_received_at TEXT,
                CHECK(confirmed_at IS NOT NULL OR
                    (contact_replied_at IS NULL AND referral_email_received_at IS NULL)),
                FOREIGN KEY(job_id) REFERENCES job_postings(id))""")
            db.execute("""CREATE UNIQUE INDEX preview_one_confirmed_application
                ON preview_application_artifacts(job_id) WHERE confirmed_at IS NOT NULL""")
        if focused_workspace:
            # An explicitly fictional workspace with varied evidence. Scores are
            # calculated from an in-memory fictional profile, not invented or
            # read from the owner's active CV.
            from src.resume.resume_parser import parse_resume_text
            self.demo_profile = parse_resume_text(
                "Demo Candidate\nTel Aviv, Israel\nEducation\n"
                "B.Sc. Software Engineering, currently studying\n"
                "Skills\nPython, C++, REST APIs, Git, Linux, SQL, Unit Testing\n"
                "Projects\nBuilt Python REST APIs and automated tests; C++ systems project.",
                source_path="<fictional focused preview>",
            )
            fixtures = (
                ("research", "Systems Research Assistant", "Example Systems", "Haifa, Israel",
                 "Explore distributed software tools and document experiments.",
                 "Research experience preferred.", "new", None),
                ("reviewed", "Software Test Student", "Example Robotics", "Netanya, Israel",
                 "Build automated test suites for software releases.",
                 "Currently pursuing a software degree. Python and Git. 20 hours per week.", "reviewed", None),
                ("relevant", "Platform Engineering Student", "Demo Platform", "Ramat Gan, Israel",
                 "Develop Python tooling and APIs on a Linux platform.",
                 "Currently pursuing a software degree. Python, REST APIs and Linux. 20 hours per week.", "new", "relevant"),
                ("fieldstone", "Verification Student", "Fieldstone Tech", "Rehovot, Israel",
                 "Validate software components and develop verification scripts.",
                 "Software-related degree. Python and C++. Confirm ongoing studies and availability.", "new", "possible"),
                ("orbit", "Embedded Software Intern", "Orbit Logic", "Herzliya, Israel",
                 "Develop and test embedded C++ software and debugging tools.",
                 "Currently pursuing a related B.Sc. C++, Linux and debugging. Working hours not specified.", "new", "possible"),
                ("novabyte", "Software Engineering Student", "NovaByte Labs", "Tel Aviv, Israel",
                 "Build and test software features in a part-time student role. Work on APIs, internal tooling and automated test coverage.",
                 "Currently pursuing a software-related B.Sc.\nPython or C++ programming experience.\nFamiliarity with REST APIs and Git.\nAvailability for 20 hours per week.\nConfirm remaining study duration.", "new", "possible"),
            )
        else:
            fixtures = tuple((slug, title, "Example Robotics", "Tel Aviv, Israel",
                              "Synthetic student role for isolated interface testing.",
                              "Sample Python and verification coursework; no actual employment.", stage, bucket)
                             for slug, title, stage, bucket in (
                                 ("verification", "Verification Student", "new", "relevant"),
                                 ("platform", "Platform Engineering Student", "new", "possible"),
                                 ("test", "Software Test Student", "reviewed", None),
                             ))
        ids = []
        choices = []
        for slug, title, company, location, description, requirements, status, bucket in fixtures:
            job_id = self.repository.save(JobPosting(
                title, company, location, DEMO_URL_PREFIX + slug,
                description=description, requirements=requirements, source=DEMO_SOURCE,
                is_relevant=True, status=status,
            ))
            ids.append(job_id)
            if bucket:
                choices.append((job_id, bucket))
        self.job_ids = tuple(ids)
        # Seed the familiar desktop buckets independently of environment flags.
        with closing(sqlite3.connect(self.root / "desktop_job_triage.db")) as db, db:
            db.execute("""CREATE TABLE desktop_triage (
                 job_id INTEGER PRIMARY KEY, stage TEXT NOT NULL CHECK(stage IN ('relevant','possible')),
                 phone_stage TEXT)""")
            db.executemany("INSERT INTO desktop_triage VALUES(?, ?, NULL)", choices)

    def focused_review_reason(self, job):
        # These are known uncertainties in the fictional posting fixtures.
        return {
            DEMO_URL_PREFIX + 'novabyte': 'Confirm the remaining study duration required by the employer.',
            DEMO_URL_PREFIX + 'orbit': 'The posting does not state working hours; confirm compatibility with studies.',
            DEMO_URL_PREFIX + 'fieldstone': 'Confirm current enrollment and availability alongside studies.',
        }.get(job.job_url, 'Review eligibility and working hours before applying.')

    def focused_match(self, job):
        if not self.focused_workspace or not self.supports(job):
            return None
        from src.matching.resume_matcher import match_resume_to_job
        return match_resume_to_job(self.demo_profile, job)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def supports(self, job):
        return (job.id in self.job_ids and job.source == DEMO_SOURCE
                and job.job_url.startswith(DEMO_URL_PREFIX))

    @staticmethod
    def _confirmed(db, job_id):
        return db.execute("SELECT 1 FROM preview_application_artifacts "
                          "WHERE job_id=? AND confirmed_at IS NOT NULL", (job_id,)).fetchone()

    def can_apply(self, job):
        if not self.supports(job) or job.status not in OPEN_STATUSES:
            return False
        with closing(self._connect()) as db:
            return self._confirmed(db, job.id) is None

    def _job(self, db, job_id):
        row = db.execute("SELECT id, status, job_url, source FROM job_postings WHERE id=?",
                         (job_id,)).fetchone()
        if (row is None or job_id not in self.job_ids or row["source"] != DEMO_SOURCE
                or not row["job_url"].startswith(DEMO_URL_PREFIX)):
            raise HTTPException(404, "Preview job not found.")
        return row

    @staticmethod
    def _artifact(db, job, artifact_id):
        row = db.execute("SELECT * FROM preview_application_artifacts "
                         "WHERE artifact_id=? AND job_id=? AND job_url=?",
                         (_token(artifact_id), job["id"], job["job_url"])).fetchone()
        if row is None:
            raise HTTPException(404, "Artifact not found.")
        if sha256(row["pdf"]).hexdigest() != row["fingerprint"]:
            raise HTTPException(409, "The generated artifact no longer matches its fingerprint.")
        return row

    def generate(self, job_id, contact, expected_status):
        contact = _contact(contact)
        pdf = mock_tailored_pdf()
        artifact = secrets.token_hex(16)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            if (job["status"] != expected_status or expected_status not in OPEN_STATUSES
                    or self._confirmed(db, job_id) is not None):
                raise HTTPException(409, "Job changed. Refresh before applying.")
            db.execute("""INSERT INTO preview_application_artifacts
                (artifact_id,job_id,job_url,expected_status,contact,pdf,fingerprint,created_at)
                VALUES(?,?,?,?,?,?,?,?)""", (artifact, job_id, job["job_url"], expected_status,
                    contact, pdf, sha256(pdf).hexdigest(), datetime.now(timezone.utc).isoformat()))
        return artifact

    def confirm(self, job_id, contact, artifact_id, expected_status, message_sent):
        contact = _contact(contact)
        if message_sent != "yes":
            raise HTTPException(400, "Confirm that you sent the LinkedIn message manually.")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            artifact = self._artifact(db, job, artifact_id)
            if (job["status"] != expected_status or expected_status not in OPEN_STATUSES
                    or self._confirmed(db, job_id) is not None
                    or artifact["confirmed_at"] is not None or artifact["contact"] != contact
                    or artifact["expected_status"] != expected_status):
                raise HTTPException(409, "Job, contact or artifact changed. Generate again after refreshing.")
            count = db.execute("UPDATE job_postings SET status='applied' WHERE id=? AND status=?",
                               (job_id, expected_status)).rowcount
            if count != 1:
                raise HTTPException(409, "Job changed. Refresh before applying.")
            db.execute("UPDATE preview_application_artifacts SET confirmed_at=? WHERE artifact_id=?",
                       (datetime.now(timezone.utc).isoformat(), artifact_id))

    def record_milestone(self, job_id, artifact_id, expected_status, milestone, recorded):
        # Each manual fact is independently attested. Stage 1 is immutable and
        # neither a recorded referral nor a reply implies another milestone.
        columns = {"contact_replied": "contact_replied_at",
                   "referral_email_received": "referral_email_received_at"}
        if milestone not in columns or recorded != "yes":
            raise HTTPException(400, "Confirm exactly one supported milestone.")
        column = columns[milestone]
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            job = self._job(db, job_id)
            artifact = self._artifact(db, job, artifact_id)
            if (expected_status != "applied" or job["status"] != "applied"
                    or artifact["confirmed_at"] is None):
                raise HTTPException(409, "Application changed. Refresh before recording progress.")
            if artifact[column] is not None:
                raise HTTPException(409, "Milestone already recorded.")
            now = datetime.now(timezone.utc).isoformat()
            # Only the two fixed names above can become SQL identifiers.
            changed = db.execute(f"UPDATE preview_application_artifacts SET {column}=? "
                                 f"WHERE artifact_id=? AND {column} IS NULL AND confirmed_at IS NOT NULL",
                                 (now, artifact_id)).rowcount
            if changed != 1:
                raise HTTPException(409, "Milestone changed. Refresh before recording progress.")

    @staticmethod
    def _record(row):
        record = dict(row)
        record["stage"] = (3 if record["referral_email_received_at"] else
                           2 if record["contact_replied_at"] else 1)
        for column in ("confirmed_at", "contact_replied_at", "referral_email_received_at"):
            value = record[column]
            record[column + "_display"] = (datetime.fromisoformat(value).strftime("%d %b %Y, %H:%M UTC")
                                             if value else None)
        return record

    def latest(self, job):
        if not self.supports(job) or job.status != "applied":
            return None
        with closing(self._connect()) as db:
            row = db.execute("SELECT artifact_id, contact, confirmed_at, contact_replied_at, referral_email_received_at "
                             "FROM preview_application_artifacts WHERE job_id=? AND job_url=? "
                             "AND confirmed_at IS NOT NULL ORDER BY confirmed_at DESC LIMIT 1",
                             (job.id, job.job_url)).fetchone()
            return self._record(row) if row else None

    def download(self, job_id, artifact_id):
        with closing(self._connect()) as db:
            artifact = self._artifact(db, self._job(db, job_id), artifact_id)
            return Response(artifact["pdf"], media_type="application/pdf", headers={
                "Content-Disposition": f'attachment; filename="prototype-tailored-{artifact_id}.pdf"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    def mount(self, app, csrf_token):
        """Only mounted by the isolated preview factory, never normal AJob."""
        from urllib.parse import parse_qs

        async def fields(request: Request, allowed):
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > 4096:
                    raise HTTPException(413, "Preview request too large.")
                body.extend(chunk)
            try:
                values = parse_qs(body.decode("utf-8"), keep_blank_values=True, strict_parsing=True,
                                  max_num_fields=6)
            except (UnicodeError, ValueError):
                raise HTTPException(400, "Invalid preview request.") from None
            if any(len(value) != 1 for value in values.values()) or set(values) != set(allowed):
                raise HTTPException(400, "Invalid preview request.")
            token = values["csrf_token"][0]
            if not token.isascii() or not secrets.compare_digest(token, csrf_token):
                raise HTTPException(403, "Invalid form token.")
            return {key: value[0] for key, value in values.items()}

        @app.post("/jobs/{job_id}/apply-preview/generate", include_in_schema=False)
        async def generate(request: Request, job_id: int):
            values = await fields(request, ("contact", "expected_status", "csrf_token"))
            artifact = self.generate(job_id, values["contact"], values["expected_status"])
            return JSONResponse({"artifact_id": artifact,
                "download_url": f"/jobs/{job_id}/apply-preview/pdf/{artifact}"})

        @app.post("/jobs/{job_id}/apply-preview/confirm", include_in_schema=False)
        async def confirm(request: Request, job_id: int):
            values = await fields(request, ("contact", "expected_status", "csrf_token",
                                            "artifact_id", "message_sent"))
            self.confirm(job_id, values["contact"], values["artifact_id"],
                         values["expected_status"], values["message_sent"])
            return JSONResponse({"status": "applied", "redirect": f"/jobs/{job_id}"})

        @app.post("/jobs/{job_id}/apply-preview/milestone", include_in_schema=False)
        async def record_milestone(request: Request, job_id: int):
            values = await fields(request, ("artifact_id", "expected_status", "milestone",
                                            "recorded", "csrf_token"))
            self.record_milestone(job_id, values["artifact_id"], values["expected_status"],
                                  values["milestone"], values["recorded"])
            return JSONResponse({"recorded": values["milestone"]}, headers={"Cache-Control": "no-store"})

        @app.get("/jobs/{job_id}/apply-preview/pdf/{artifact_id}", include_in_schema=False)
        def download(job_id: int, artifact_id: str):
            return self.download(job_id, artifact_id)


def create_preview_app(root: Path, *, focused_workspace: bool = False):
    """Use a new scratch directory, never any installed AJob configuration."""
    from src.web.app import create_app
    preview = DesktopApplyPreview(root, focused_workspace=focused_workspace)
    return create_app(preview.database_path, outreach_database_path=preview.root / "outreach.db",
                      application_database_path=preview.root / "applications.db",
                      personal_notes_database_path=preview.root / "notes.db",
                      contact_people_path=preview.root / "contact_people.json",
                      source_health_path=preview.root / "no-source-health.json",
                      notification_recipient_updater=None, strict_student_default=True,
                      desktop_apply_preview=preview)
