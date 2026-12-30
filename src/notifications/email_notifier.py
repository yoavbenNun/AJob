"""SMTP scan-summary notifications configured exclusively through environment variables."""

from __future__ import annotations

import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from enum import Enum
from typing import Callable, Mapping

from src.location.commute import classify_job_location, resolve_job_destination


@dataclass(frozen=True, slots=True)
class EmailJobRecommendation:
    title: str
    company: str
    location: str
    job_url: str
    score: int | None
    eligible: bool
    reason: str
    eligibility_status: str = 'student_eligible'
    eligibility_reason: str = ''
    source_credit: str = ''


class RecommendationUnavailable(Enum):
    PROFILE = "profile_unavailable"


@dataclass(frozen=True, slots=True)
class SmtpSettings:
    """Validated SMTP configuration; never log this object's password."""

    host: str
    port: int
    username: str
    password: str
    sender: str
    recipient: str
    use_tls: bool = True


def load_smtp_settings(environ: Mapping[str, str] | None = None) -> SmtpSettings:
    """Load required SMTP settings from the process environment.

    SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM, and SMTP_TO
    are required. SMTP_USE_TLS defaults to true and accepts true or false.
    """
    values = os.environ if environ is None else environ
    required = (
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USERNAME",
        "SMTP_PASSWORD",
        "SMTP_FROM",
        "SMTP_TO",
    )
    missing = [name for name in required if not values.get(name, "").strip()]
    if missing:
        raise ValueError("Missing required SMTP environment variable(s): " + ", ".join(missing))

    try:
        port = int(values["SMTP_PORT"])
    except ValueError as error:
        raise ValueError("SMTP_PORT must be an integer.") from error
    if not 1 <= port <= 65_535:
        raise ValueError("SMTP_PORT must be between 1 and 65535.")

    tls_value = values.get("SMTP_USE_TLS", "true").strip().casefold()
    if tls_value not in {"true", "false"}:
        raise ValueError("SMTP_USE_TLS must be true or false.")
    if tls_value == "false" and values["SMTP_HOST"].strip().casefold() not in {
        "localhost", "127.0.0.1", "::1",
    }:
        raise ValueError("SMTP_USE_TLS=false is restricted to a local development server.")
    return SmtpSettings(
        host=values["SMTP_HOST"].strip(),
        port=port,
        username=values["SMTP_USERNAME"].strip(),
        password=values["SMTP_PASSWORD"],
        sender=values["SMTP_FROM"].strip(),
        recipient=values["SMTP_TO"].strip(),
        use_tls=tls_value == "true",
    )


def compose_scan_summary(
    settings: SmtpSettings,
    summary,
    recommendations: tuple[EmailJobRecommendation, ...] | RecommendationUnavailable | None = None,
) -> EmailMessage:
    """Build a plain-text scan summary without including application data."""
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = settings.recipient
    discovered = tuple(getattr(summary, "new_jobs", ()))
    dismissed_urls = {job.job_url for job in discovered if job.status == "ignored"}
    new_jobs = tuple(job for job in discovered if job.status != "ignored")
    profile_unavailable = recommendations is RecommendationUnavailable.PROFILE
    if profile_unavailable:
        recommendations = ()
    if recommendations is not None:
        recommendations = tuple(item for item in recommendations
                                if item.eligible and item.eligibility_status != 'ineligible'
                                and item.job_url not in dismissed_urls)
    else:
        from src.matching.stage_a_decisions import PROVIDER_ONLY_SOURCE
        location_verified_jobs = tuple(
            job for job in new_jobs
            if job.source != PROVIDER_ONLY_SOURCE and classify_job_location(resolve_job_destination(job.location, job.description)).eligible
        )
    notified_count = len(location_verified_jobs) if recommendations is None else sum(
        item.eligibility_status == 'student_eligible' for item in recommendations)
    message["Subject"] = (f"AJob: {notified_count} new matching job(s)" if recommendations is not None
                          else f"AJob: {notified_count} new role(s) for review")
    possible_count = sum(item.eligibility_status == 'potentially_eligible' for item in (recommendations or ()))
    if profile_unavailable:
        message.replace_header("Subject", "AJob: student matching unavailable")
    if possible_count:
        message.replace_header('Subject', f'{message["Subject"]}; {possible_count} possible match(es)')
    status = getattr(summary, "status", "complete")
    coverage = getattr(summary, "source_coverage", None)
    partial = status in {"partial", "failed"}
    if coverage is not None:
        completed, expected = coverage["completed"], coverage["expected"]
        deferred = coverage["deferred"]
        partial = partial or completed < expected
        progress = f"{completed}/{expected} sources completed"
        message.replace_header("Subject", f'{message["Subject"]} | {progress}')
        coverage_detail = f"Coverage at report time: {progress}.\n"
        if completed < expected:
            coverage_detail += f"Sources not completed at report time: {expected - completed}.\n"
        if deferred:
            coverage_detail += f"Deferred during the latest attempt (rate-limit cooldown): {deferred}.\n"
    else:
        coverage_detail = "Coverage at report time: exact source counts unavailable.\n" if partial else ""
        if partial:
            message.replace_header("Subject", f'{message["Subject"]} | incomplete coverage')
    if partial:
        if not notified_count and not profile_unavailable:
            coverage_detail += "Zero reported matches does not mean all sources were checked.\n"
        coverage_detail += ("Sources may be retried during recovery; this email does not promise a retry "
                            "or reflect its outcome.\n")
        coverage_detail += "Any later scan retry is not reflected in this email.\n"
    provider = getattr(summary, "provider_discovery", None)
    if provider is not None:
        coverage_detail += (f"Goozali discovery (separate, not direct employer coverage): "
                            f'{provider["completed"]}/{provider["expected"]} company lookups complete; '
                            f'{provider["provider_candidates"]} listings; '
                            f'{provider["counts"].get("detail_complete", 0)}/'
                            f'{provider["counts"].get("detail_candidates", 0)} full details confirmed; '
                            f'{provider["counts"].get("inserted", 0)} new possible roles. '
                            f'Provider status: {provider["state"]}.\n')
    if profile_unavailable:
        details = "Discovered jobs are still available separately in All discoveries."
    elif recommendations is not None:
        groups = []
        for status, heading in (('student_eligible', 'Student eligible'),
                                ('potentially_eligible', 'Possible Matches — confirm eligibility')):
            entries = [
                (f"- {item.score}/100 - " if item.score is not None else "- ")
                + f"{item.title} at {item.company}\n"
                f"  {item.location} | {heading}\n"
                f"  {item.eligibility_reason}\n  {item.reason}\n  {item.job_url}"
                + ("\n  Jobs data: Goozali" if item.source_credit == "Jobs data: Goozali" else "")
                for item in sorted(recommendations, key=lambda item: item.score if item.score is not None else -1, reverse=True)
                if item.eligibility_status == status
            ]
            if entries:
                groups.append(heading + '\n' + '\n'.join(entries))
        details = '\n\n'.join(groups) or "No new jobs passed both resume and location eligibility checks."
    else:
        details = "\n".join(
            f"- {job.title} at {job.company}\n  {job.location}\n  {job.job_url}"
            for job in location_verified_jobs
        ) or "No new jobs have a verified eligible location."
    eligibility_summary = (f"Verified student matches: {notified_count}\n"
                           f"Possible matches requiring review: {possible_count}\n"
                           if recommendations is not None else
                           "Eligibility not assessed; discovered roles require review.\n")
    if profile_unavailable:
        eligibility_summary = (
            "Strict student matching was not evaluated: no candidate profile is "
            "configured. No personal recommendations were sent.\n"
        )
    message.set_content(
        f"AJob scan {status}.\n"
        f"{coverage_detail}\n"
        f"Companies attempted in the latest run: {summary.companies_scanned}\n"
        f"Candidates found: {summary.jobs_found}\n"
        f"Relevant roles saved: {summary.jobs_saved}\n"
        f"New relevant roles: {len(new_jobs)}\n"
        f"{eligibility_summary}"
        f"Incomplete results in the latest run (including deferred): {summary.failures}\n"
        f"Failure reason: {getattr(summary, 'failure_reason', '') or 'none'}\n"
        f"\n{details}\n"
    )
    return message


def send_scan_summary(
    settings: SmtpSettings,
    summary,
    recommendations: tuple[EmailJobRecommendation, ...] | RecommendationUnavailable | None = None,
    smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP,
) -> None:
    """Send a scan summary using explicit TLS when enabled."""
    message = compose_scan_summary(settings, summary, recommendations)
    with smtp_factory(settings.host, settings.port, timeout=30) as client:
        if settings.use_tls:
            client.starttls(context=ssl.create_default_context())
        if settings.username:
            client.login(settings.username, settings.password)
        client.send_message(message)


class DeliveryError(RuntimeError):
    def __init__(self, error, uncertain):
        super().__init__(type(error).__name__)
        self.uncertain = uncertain


def send_prepared_summary(settings, message, smtp_factory=smtplib.SMTP):
    """A disconnect after DATA starts may mean accepted mail; never auto-retry it."""
    started = accepted = False
    try:
        with smtp_factory(settings.host, settings.port, timeout=30) as client:
            if settings.use_tls:
                client.starttls(context=ssl.create_default_context())
            if settings.username:
                client.login(settings.username, settings.password)
            started = True
            refused = client.send_message(message)
            if refused:
                # A returned refusal dictionary means OTHER recipients may have
                # accepted DATA. Retrying the whole message could duplicate it.
                raise smtplib.SMTPException('Partial recipient acceptance')
            accepted = True
    except Exception as error:
        # QUIT failure does not undo a positive DATA acknowledgement.
        if accepted:
            return
        definite = isinstance(error, (smtplib.SMTPDataError,
            smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused))
        raise DeliveryError(error, started and not definite) from error
