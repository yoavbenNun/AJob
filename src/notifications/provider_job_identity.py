"""Offline employer-link identity for provider candidates (not verification).

The explicit registry controls only which URL/requisition pairs may be displayed
as candidate links. It does not authorize collection from an employer, assert a
vacancy is open, assign location/eligibility, or trigger storage or network I/O.
"""
from dataclasses import dataclass, field
import re
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from src.urls import canonical_url


# User-approved provider-positive company cohort, not a new scanner source list.
PRIORITY_WORKDAY_COMPANIES = frozenset({
    "NVIDIA", "Intel", "KLA", "Motorola Solutions", "Clarivate", "Marvell", "Cisco",
})
ADDITIONAL_PROVIDER_COMPANIES = frozenset({
    "Texas Instruments", "Altera", "Synopsys", "Cadence", "Astera Labs", "CEVA",
    "NICE", "HPE", "HP", "Axonius", "Apiiro", "Pendo", "Aqua Security",
    "Semperis", "Silverfort", "Cyera", "Coralogix", "Pentera", "IBM", "Amdocs",
    "ServiceNow", "Oracle", "Medtronic", "Philips", "GE HealthCare", "Autodesk",
    "Unity", "Salesforce", "Tower Semiconductor", "Camtek", "Nova", "Valens",
    "Innoviz Technologies", "Broadcom", "Kaltura", "Redis", "Moon Active",
    "Lemonade", "eToro", "VAST Data", "Hello Heart", "At-Bay", "Qodo", "Perion",
    "WSC Sports",
})
PROVIDER_COMPANIES = PRIORITY_WORKDAY_COMPANIES | ADDITIONAL_PROVIDER_COMPANIES
_COMPANIES = {name.casefold(): name for name in PROVIDER_COMPANIES}
_COMPANIES.update({
    "marvell technology": "Marvell",
    "texas instruments europe": "Texas Instruments",
    "synopsys inc": "Synopsys",
    "synopsys, inc.": "Synopsys",
    "ceva inc": "CEVA",
    "ceva, inc.": "CEVA",
    "hewlett packard enterprise": "HPE",
    "hp inc.": "HP",
    "pendo.io": "Pendo",
    "nova ltd": "Nova",
    "nova ltd.": "Nova",
    "valens semiconductor": "Valens",
    "perion network": "Perion",
    "perion network ltd": "Perion",
})
_TRACKING = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_id", "source", "gh_src", "ref", "referrer", "trackingid",
})
_WORKDAY_FILTERS = frozenset({"country", "locationhierarchy1", "locationcountry"})
_NUMERIC = r"[0-9]{4,20}"
_WD_ID = r"(?:JR|JREQ|R|UNI|JOBREQ-|[0-9]{2}WD)?[0-9]{4,12}(?:-[0-9]{1,3})?"
_SLUG = r"[A-Za-z0-9][A-Za-z0-9._~-]{0,240}"
_POSITION = r"[a-fA-F0-9]{2}\.[a-fA-F0-9]{3}"


# Seven configured Workday employers plus independently identified routes.
# Boards remain explicit (an arbitrary board under a valid host is untrusted).
# See docs/provider-job-identity.md for source evidence.
_WORKDAY = {
    "NVIDIA": ("nvidia.wd5.myworkdayjobs.com", {"nvidiaexternalcareersite"}),
    "Intel": ("intel.wd1.myworkdayjobs.com", {"external"}),
    "KLA": ("kla.wd1.myworkdayjobs.com", {"israel", "search"}),
    "Motorola Solutions": ("motorolasolutions.wd5.myworkdayjobs.com", {"careers"}),
    "Clarivate": ("clarivate.wd3.myworkdayjobs.com", {"clarivate_careers"}),
    "Marvell": ("marvell.wd1.myworkdayjobs.com", {"marvellcareers"}),
    "Cisco": ("cisco.wd5.myworkdayjobs.com", {"cisco_careers"}),
    "Altera": ("altera.wd1.myworkdayjobs.com", {"altera"}),
    "Cadence": ("cadence.wd1.myworkdayjobs.com", {"external_careers"}),
    "HPE": ("hpe.wd5.myworkdayjobs.com", {"jobsathpe"}),
    "HP": ("hp.wd5.myworkdayjobs.com", {"externalcareersite"}),
    "Medtronic": ("medtronic.wd1.myworkdayjobs.com", {"medtroniccareers"}),
    "Philips": ("philips.wd3.myworkdayjobs.com", {"jobs-and-careers"}),
    "GE HealthCare": ("gehc.wd5.myworkdayjobs.com", {"gehc_externalsite"}),
    "Salesforce": ("salesforce.wd12.myworkdayjobs.com", {"external_career_site"}),
    "Broadcom": ("broadcom.wd1.myworkdayjobs.com", {"external_career"}),
    "Autodesk": ("autodesk.wd1.myworkdayjobs.com", {"ext"}),
    "Unity": ("unitytech.wd1.myworkdayjobs.com", {"unity"}),
}
_WD_PREFIX = {
    "NVIDIA": r"JR", "Intel": r"JR", "KLA": r"", "Motorola Solutions": r"R",
    "Clarivate": r"JREQ", "Marvell": r"", "Cisco": r"", "Altera": r"R",
    "Cadence": r"R", "HPE": r"", "HP": r"(?:UNI)?", "Medtronic": r"R",
    "Philips": r"", "GE HealthCare": r"R", "Salesforce": r"JR", "Broadcom": r"R",
    "Autodesk": r"[0-9]{2}WD", "Unity": r"JOBREQ-",
}
# Prior expansion inventory #104 verified these board bindings. NICE used EU
# detail links, so do not guess a US detail tenant.
_GREENHOUSE = {
    "Astera Labs": ("asteralabs", False),
    "NICE": ("nice", True),
    "Axonius": ("axonius", False),
    "Apiiro": ("apiiro", False),
    "Pendo": ("pendo", False),
    "Hello Heart": ("helloheart", False),
    "At-Bay": ("atbayjobs", False),
    "Perion": ("perionnetworkltd", False),
    "eToro": ("etoroltd", True),
}
_COMEET = {
    "Aqua Security": ("aquasec", "91.001"),
    "Silverfort": ("silverfort", "54.007"),
    "Coralogix": ("coralogix", "06.004"),
    "Pentera": ("pentera", "c5.00d"),
    "Camtek": ("camtek", "f4.00d"),
    "VAST Data": ("vastdata", "43.001"),
    "Cyera": ("cyera", "17.008"),
    "Qodo": ("qodo", "b8.00b"),
    "WSC Sports": ("wsc-sports", "93.007"),
}
_US_GREENHOUSE = frozenset({"boards.greenhouse.io", "job-boards.greenhouse.io"})
_EU_GREENHOUSE = frozenset({"boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io"})
_COMEET_HOSTS = frozenset({"comeet.com", "www.comeet.com"})
_ASHBY = {"Moon Active": "moonactive", "Lemonade": "lemonade", "Semperis": "semperis"}
_UUID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"


@dataclass(frozen=True, slots=True)
class ProviderJobIdentity:
    """Displayable official route, not verified title/location/availability.

    Equality ignores the presentation URL, and uses company + an explicit ID
    namespace + ID. Distinct ATS identifiers are not guessed to be aliases.
    """
    company: str
    namespace: str
    requisition_id: str
    canonical_url: str = field(compare=False)

    @property
    def key(self) -> tuple[str, str, str]:
        return self.company, self.namespace, self.requisition_id


def canonical_provider_company(company: str) -> str | None:
    """Resolve only the exact cohort and explicit provider label aliases."""
    if not isinstance(company, str) or len(company) > 100:
        return None
    return _COMPANIES.get(company.strip().casefold())


def _validated_parts(url: str):
    # urlsplit strips controls. Reject before parsing, never let it hide input.
    if (not isinstance(url, str) or not 0 < len(url) <= 4096
            or not url.isascii() or any(ord(c) <= 32 or ord(c) >= 127 or c == "\\" for c in url)
            or "#" in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme.casefold() != "https" or not parts.hostname
                or parts.port not in (None, 443) or parts.username is not None
                or parts.password is not None or parts.netloc.casefold()
                not in {parts.hostname.casefold(), parts.hostname.casefold() + ":443"}
                or "%" in parts.path or "//" in parts.path
                or any(s in (".", "..") for s in parts.path.split("/"))):
            return None
        query = {}
        for raw_key, value in parse_qsl(parts.query, keep_blank_values=True,
                                        strict_parsing=True, max_num_fields=24):
            key = raw_key.casefold()
            if key in query or not re.fullmatch(r"[a-z0-9_]+", key):
                return None
            query[key] = value
        return parts, query
    except (ValueError, UnicodeError):
        return None


def _url(parts, *, path=None, query="") -> str:
    # Drop all validated tracking/filter fields, userinfo and the default port;
    # retain identity-bearing parameters only when the exact route requires them.
    return canonical_url(urlunsplit(("https", parts.hostname, parts.path if path is None else path,
                                     query, "")))


def trusted_provider_job_identity(company: str, url: str) -> ProviderJobIdentity | None:
    """Fail closed on every unregistered company/host/tenant/path/ID variant."""
    company = canonical_provider_company(company)
    validated = _validated_parts(url)
    if company is None or validated is None:
        return None
    parts, query = validated
    host = parts.hostname
    path = parts.path.rstrip("/")

    if company in _WORKDAY and host == _WORKDAY[company][0]:
        if set(query) - (_TRACKING | _WORKDAY_FILTERS):
            return None
        # The URL locale may be absent, en-US or en-GB. Treat board and route
        # case-insensitively, but remove only an exact trailing apply segment.
        # Workday requisition suffixes (e.g. -1) are not assumed redundant.
        match = re.fullmatch(
            rf"/(?:(?:en-US|en-GB)/)?({_SLUG})/job/(?:{_SLUG}/)?({_SLUG})_(?P<id>{_WD_ID})(?:/apply)?",
            path, re.IGNORECASE | re.ASCII)
        if (match and match.group(1).casefold() in _WORKDAY[company][1]
                and re.fullmatch(rf"{_WD_PREFIX[company]}[0-9]{{4,12}}(?:-[0-9]{{1,3}})?",
                                 match.group("id"), re.IGNORECASE | re.ASCII)):
            if path.casefold().endswith("/apply"):
                path = path[:-6]
            return ProviderJobIdentity(company, "workday", match.group("id").upper(),
                                       _url(parts, path=path))
        return None

    if company in _GREENHOUSE:
        tenant, eu = _GREENHOUSE[company]
        if host in (_EU_GREENHOUSE if eu else _US_GREENHOUSE):
            match = re.fullmatch(rf"/{re.escape(tenant)}/jobs/({_NUMERIC})", path, re.IGNORECASE)
            if match and not set(query) - _TRACKING:
                return ProviderJobIdentity(company, "greenhouse", match.group(1), _url(parts))
            return None

    if company in _COMEET and host in _COMEET_HOSTS:
        tenant, board = _COMEET[company]
        match = re.fullmatch(rf"/jobs/{re.escape(tenant)}/{re.escape(board)}/{_SLUG}/({_POSITION})",
                             path, re.IGNORECASE | re.ASCII)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "comeet", match.group(1).upper(), _url(parts))
        return None

    if company in _ASHBY and host == "jobs.ashbyhq.com":
        match = re.fullmatch(rf"/{_ASHBY[company]}/({_UUID})", path, re.IGNORECASE)
        if (match and not set(query) - (_TRACKING | {"embed", "action"})
                and query.get("embed", "js") == "js" and query.get("action", "apply") == "apply"):
            return ProviderJobIdentity(company, "ashby", match.group(1).lower(), _url(parts))
        return None

    if company == "CEVA" and host == "www.ceva-ip.com":
        match = re.fullmatch(rf"/career/position/({_POSITION})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "ceva-career", match.group(1).upper(), _url(parts))
        return None

    if company == "Qodo" and host == "www.qodo.ai":
        match = re.fullmatch(rf"/careers/co/{_SLUG}/({_POSITION})/{_SLUG}/all", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "qodo-career", match.group(1).upper(), _url(parts))
        return None

    if company == "Axonius" and host == "www.axonius.com":
        if (path == "/company/careers/open-jobs" and not set(query) - (_TRACKING | {"gh_jid"})
                and re.fullmatch(_NUMERIC, query.get("gh_jid", ""))):
            # Earlier employer-linked Greenhouse feed returned this exact route.
            return ProviderJobIdentity(company, "greenhouse", query["gh_jid"],
                                       _url(parts, query="gh_jid=" + query["gh_jid"]))
        return None

    if company == "Perion" and host == "perion.com":
        match = re.fullmatch(rf"/careers/{_SLUG}/({_NUMERIC})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            # Verified employer/Greenhouse crosswalk for the same posting ID.
            return ProviderJobIdentity(company, "greenhouse", match.group(1), _url(parts))
        return None

    if company == "Oracle" and host == "careers.oracle.com":
        match = re.fullmatch(rf"/en/sites/jobsearch/job/({_NUMERIC})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "oracle", match.group(1), _url(parts))
        return None

    if company == "Camtek" and host == "www.camtek.com":
        match = re.fullmatch(rf"/careers/open-positions/({_POSITION})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "camtek-career", match.group(1).upper(), _url(parts))
        return None

    if company == "Nova" and host == "www.novami.com":
        match = re.fullmatch(r"/comeetitem/(c[0-9]{4,8})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "nova-career", match.group(1).lower(), _url(parts))
        return None

    if company == "Innoviz Technologies" and host == "innoviz.tech":
        match = re.fullmatch(rf"/careers-3/co/{_SLUG}/({_POSITION})/{_SLUG}", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "innoviz-career", match.group(1).upper(), _url(parts))
        return None

    if company == "Kaltura" and host == "corp.kaltura.com":
        match = re.fullmatch(rf"/careers/{_SLUG}/({_POSITION})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "kaltura-career", match.group(1).upper(), _url(parts))
        return None

    if company == "Redis" and host == "redis.io":
        match = re.fullmatch(rf"/company/careers/{_SLUG}-({_UUID})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "redis-career", match.group(1).lower(), _url(parts))
        return None

    if company == "eToro" and host == "www.etoro.com":
        match = re.fullmatch(rf"/about/careers/position/({_NUMERIC})", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            # Do not infer Greenhouse ID equivalence without a confirmed crosswalk.
            return ProviderJobIdentity(company, "etoro-career", match.group(1), _url(parts))
        return None

    if company == "Texas Instruments" and host == "edbz.fa.us2.oraclecloud.com":
        match = re.fullmatch(rf"/hcmUI/CandidateExperience/(?:en|en-US)/sites/CX/job/({_NUMERIC})",
                             path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "oracle-recruiting", match.group(1), _url(parts))
        return None

    if company == "Synopsys" and host == "careers.synopsys.com":
        match = re.fullmatch(rf"/(?:en/)?job/{_SLUG}/{_SLUG}/[0-9]{{1,10}}/({_NUMERIC})",
                             path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "synopsys", match.group(1), _url(parts))
        return None

    if company == "IBM" and host == "careers.ibm.com":
        if (path.casefold() == "/careers/jobdetail" and not set(query) - (_TRACKING | {"jobid"})
                and re.fullmatch(_NUMERIC, query.get("jobid", ""))):
            return ProviderJobIdentity(company, "ibm", query["jobid"],
                                       _url(parts, query="jobId=" + query["jobid"]))
        return None

    if company == "ServiceNow" and host == "careers.servicenow.com":
        match = re.fullmatch(rf"/jobs/(JBR[0-9]{{4,12}})/{_SLUG}", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            return ProviderJobIdentity(company, "servicenow", match.group(1).upper(), _url(parts))
        return None

    if company == "HPE" and host == "careers.hpe.com":
        match = re.fullmatch(rf"/us/en/job/({_NUMERIC})(?:/{_SLUG})?", path, re.IGNORECASE)
        if match and not set(query) - _TRACKING:
            # Do not infer cross-ATS ID equivalence from coincidental digits.
            return ProviderJobIdentity(company, "hpe-career", match.group(1), _url(parts))
        return None

    if company == "Amdocs" and host == "jobs.amdocs.com":
        match = re.fullmatch(r"/careers/job/([0-9]{15})(?:-[A-Za-z0-9._~-]{1,240})?", path)
        if (match and not set(query) - (_TRACKING | {"domain"})
                and query.get("domain", "amdocs.com").casefold() == "amdocs.com"):
            return ProviderJobIdentity(company, "amdocs", match.group(1), _url(parts))
        return None

    if company == "Tower Semiconductor" and host == "careers.towersemi.com":
        if (path == "/job-description" and not set(query) - (_TRACKING | {"job_id"})
                and re.fullmatch(_NUMERIC, query.get("job_id", ""))):
            return ProviderJobIdentity(company, "tower", query["job_id"],
                                       _url(parts, path=path + "/", query="job_id=" + query["job_id"]))
        return None

    if company == "Salesforce" and host == "www.salesforce.com":
        match = re.fullmatch(rf"/company/careers/jobs/(JR[0-9]{{4,12}})/{_SLUG}", path, re.IGNORECASE)
        if match and not set(query) - (_TRACKING | {"bc"}) and query.get("bc", "OTH") == "OTH":
            # Keep native ID independent from ATS ID until a crosswalk is verified.
            return ProviderJobIdentity(company, "salesforce-career", match.group(1).upper(), _url(parts))
        return None

    return None
