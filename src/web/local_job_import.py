"""Owner-initiated import of public job posting metadata into a local-only store."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from html.parser import HTMLParser
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import json
import re
import socket
import sqlite3
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

from src.models import JOB_STATUSES, JobPosting

SOURCE = "manual-url"
LOCAL_ID_BASE = 4_000_000_000_000
MAX_URL = 1800
MAX_PAGE = 1_500_000


class ImportError(ValueError):
    pass


def public_https(value):
    try:
        value = value.strip()
        if len(value) > MAX_URL or not value.isascii() or any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
            raise ValueError()
        u = urlsplit(value)
        host = u.hostname or ""
        if (u.scheme != "https" or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", host)
                or u.netloc.lower() not in (host, host + ":443")):
            raise ValueError()
        return urlunsplit(("https", host, u.path or "/", u.query, ""))
    except (ValueError, AttributeError):
        raise ImportError("Paste a public HTTPS link to a job posting.") from None


def _fetch_page(url):
    deadline = monotonic() + 12
    for _ in range(3):
        host = urlsplit(url).hostname
        connection = HTTPSConnection(host, timeout=5)
        # Pin the socket to the validated address; TLS still verifies the hostname.
        def connect_public(_address, _timeout, _source_address):
            addresses = list(dict.fromkeys(row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
            if not addresses or any(not ip_address(ip).is_global or ip_address(ip).is_multicast for ip in addresses):
                raise ImportError("That link is not a public employer page.")
            for address in addresses[:4]:
                left = deadline - monotonic()
                if left <= 0:
                    break
                try:
                    return socket.create_connection((address, 443), timeout=min(left, 2))
                except OSError:
                    continue
            raise TimeoutError()
        connection._create_connection = connect_public
        try:
            u = urlsplit(url)
            connection.request("GET", urlunsplit(("", "", u.path, u.query, "")),
                               headers={"Accept": "text/html, application/xhtml+xml", "Accept-Encoding": "identity",
                                        "User-Agent": "AJob local job import"})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                url = public_https(urljoin(url, response.getheader("Location")))
                continue
            if (response.status != 200
                    or response.headers.get_content_type() not in ("text/html", "application/xhtml+xml")
                    or response.getheader("Content-Encoding", "identity").lower() != "identity"):
                break
            body = bytearray()
            while len(body) <= MAX_PAGE:
                left = deadline - monotonic()
                if left <= 0:
                    raise TimeoutError()
                # http.client may release the socket when the remote server declares Connection: close.
                if connection.sock is not None:
                    connection.sock.settimeout(min(4, left))
                chunk = response.read1(min(65536, MAX_PAGE + 1 - len(body)))
                if not chunk:
                    return url, body.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
                body.extend(chunk)
            break
        except (OSError, HTTPException, LookupError):
            break
        finally:
            connection.close()
    raise ImportError("Could not read this posting. Try the public employer link, or enter the details below.")


class _StructuredData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.blocks = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type", "").lower() == "application/ld+json":
            self.current = []

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.blocks.append("".join(self.current))
            self.current = None

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, _):
        if tag in {"script", "style"}:
            self.skip += 1
        if not self.skip and tag in {"p", "li", "br", "div", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _plain(value, limit):
    if isinstance(value, list):
        value = "\n".join(item for item in value if isinstance(item, str))
    if not isinstance(value, str):
        return ""
    parser = _VisibleText()
    parser.feed(value)
    return "\n".join(line for part in "".join(parser.parts).splitlines()
                     if (line := " ".join(part.split())))[:limit]


def _posting(data):
    queue = [data]
    for _ in range(1000):
        if not queue:
            return None
        item = queue.pop()
        if isinstance(item, list):
            queue.extend(item[:1000])
        elif isinstance(item, dict):
            kinds = item.get("@type", [])
            if isinstance(kinds, str):
                kinds = [kinds]
            if isinstance(kinds, list) and "JobPosting" in kinds:
                return item
            queue.extend(item[k] for k in ("@graph", "mainEntity", "itemListElement", "item") if k in item)
    return None


def parse_posting(url, html):
    parser = _StructuredData()
    parser.feed(html)
    for block in parser.blocks[:100]:
        try:
            data = _posting(json.loads(block))
        except (ValueError, RecursionError):
            continue
        if not data:
            continue
        organization = data.get("hiringOrganization")
        company = _plain(organization.get("name") if isinstance(organization, dict) else organization, 140)
        title = _plain(data.get("title") or data.get("name"), 180)
        locations = data.get("jobLocation")
        if not isinstance(locations, list):
            locations = [locations]
        names = []
        for loc in locations[:12]:
            address = loc.get("address") if isinstance(loc, dict) else loc
            if isinstance(address, dict):
                country = address.get("addressCountry")
                if isinstance(country, dict):
                    country = country.get("name")
                address = ", ".join(str(v) for v in [address.get("addressLocality"), address.get("addressRegion"), country] if isinstance(v, str) and v)
            name = _plain(address, 160)
            if name and name not in names:
                names.append(name)
        description = _plain(data.get("description"), 18000)
        requirements = "\n".join(filter(None, (_plain(data.get(key), 3500) for key in (
            "qualifications", "skills", "experienceRequirements", "educationRequirements"))))
        if title and company and description:
            return JobPosting(title, company, ("; ".join(names))[:240] or "Location not specified", url, description, requirements, SOURCE)
    raise ImportError("This page did not expose the job details. Paste them below to add it.")


class LocalJobs:
    """Overlay manual postings on the existing read/status store, without cloud writes."""
    def __init__(self, upstream, path):
        self.upstream = upstream
        self.path = path

    def _db(self):
        db = sqlite3.connect(self.path, timeout=4)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS local_jobs (
            id INTEGER PRIMARY KEY, job_url TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
            company TEXT NOT NULL, location TEXT NOT NULL, description TEXT NOT NULL,
            requirements TEXT NOT NULL, discovered_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new')""")
        return db

    @staticmethod
    def _job(row):
        values = dict(row)
        values["id"] += LOCAL_ID_BASE
        values["discovered_at"] = datetime.fromisoformat(values["discovered_at"])
        return JobPosting(**values, source=SOURCE)

    def _all(self):
        if not self.path.is_file():
            return []
        with closing(self._db()) as db:
            return [self._job(row) for row in db.execute("SELECT * FROM local_jobs")]

    def _coalesced(self, upstream):
        from src.matching.stage_a_decisions import PROVIDER_ONLY_SOURCE
        from src.notifications.provider_job_identity import trusted_provider_job_identity
        manual = self._all()
        if not manual:
            return list(upstream)
        identities = {identity.key for job in manual
                      if (identity := trusted_provider_job_identity(job.company, job.job_url)) is not None}
        urls = {job.job_url for job in manual}
        visible = []
        for job in upstream:
            if job.source == PROVIDER_ONLY_SOURCE:
                identity = trusted_provider_job_identity(job.company, job.job_url)
                if job.job_url in urls or (identity is not None and identity.key in identities):
                    # Display the previously imported local job and preserve
                    # its local identity, status and notes; no storage updates.
                    continue
            visible.append(job)
        return [*visible, *manual]

    def list_all(self):
        return self._coalesced(self.upstream.list_all())

    def list_current(self):
        reader = getattr(self.upstream, "list_current", self.upstream.list_all)
        return self._coalesced(reader())

    def get_by_id(self, job_id):
        return self._get(job_id, self.upstream.get_by_id)

    def get_current(self, job_id):
        return self._get(job_id, getattr(self.upstream, "get_current", self.upstream.get_by_id))

    def _get(self, job_id, other):
        if job_id <= LOCAL_ID_BASE:
            return other(job_id)
        if not self.path.is_file():
            return None
        with closing(self._db()) as db:
            row = db.execute("SELECT * FROM local_jobs WHERE id=?", (job_id - LOCAL_ID_BASE,)).fetchone()
            return self._job(row) if row else None

    def update_status(self, job_id, status, *, expected_status=None):
        if job_id <= LOCAL_ID_BASE:
            return self.upstream.update_status(job_id, status, expected_status=expected_status)
        if status not in JOB_STATUSES:
            return None
        with closing(self._db()) as db, db:
            result = db.execute("UPDATE local_jobs SET status=? WHERE id=? AND (? IS NULL OR status=?)",
                                (status, job_id - LOCAL_ID_BASE, expected_status, expected_status))
        return self.get_by_id(job_id) if result.rowcount else None

    def status_writer(self, writer):
        def write(job_id, status, expected):
            if job_id <= LOCAL_ID_BASE:
                return writer(job_id, status, expected)
            return self.update_status(job_id, status, expected_status=expected) is not None
        return write

    def add(self, data):
        url = public_https(data.get("url", ""))
        manual = any(key in data for key in ("title", "company", "location", "description", "requirements"))
        if manual:
            fields = [_plain(data.get(key), cap) for key, cap in (
                ("title", 180), ("company", 140), ("location", 240), ("description", 18000), ("requirements", 14000))]
            if not all((fields[0], fields[1], fields[3])):
                raise ImportError("Enter a title, a company, and a description.")
            job = JobPosting(fields[0], fields[1], fields[2] or "Location not specified", url, fields[3], fields[4], SOURCE)
        else:
            final_url, html = _fetch_page(url)
            job = parse_posting(final_url, html)
        if any(existing.job_url in {url, job.job_url} for existing in self.upstream.list_all()):
            return False
        with closing(self._db()) as db, db:
            result = db.execute("""INSERT INTO local_jobs
                (job_url,title,company,location,description,requirements,discovered_at)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(job_url) DO NOTHING""",
                (job.job_url, job.title, job.company, job.location, job.description, job.requirements,
                 job.discovered_at.isoformat()))
        return bool(result.rowcount)
