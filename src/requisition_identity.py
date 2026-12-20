"""Grounded public job identity, separate from exact URL normalization."""

import re
from urllib.parse import parse_qsl, urlsplit


# Earnix page source binds data-comeet-company-uid="93.00B" and each
# comeet-applyform's data-position-uid to the corresponding official Comeet
# tenant/position route. Do not infer this crosswalk for other employers.
_EARNIX_BOARD = "93.00b"
_POSITION = r"([a-f0-9]{2}\.[a-f0-9]{3})"
_SLUG = r"([a-z0-9]+(?:-+[a-z0-9]+)*)"
_EARNIX = re.compile(rf"/career/{_POSITION}/{_SLUG}/?")
_COMEET = re.compile(rf"/jobs/earnix/93\.00b/{_SLUG}/{_POSITION}/?")
_TRACKING = frozenset(("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content"))


def earnix_comeet_position(company: str, url: str) -> str | None:
    """Return a position UID only inside the verified Earnix/Comeet namespace."""
    if company.strip().casefold() != "earnix":
        return None
    parts = urlsplit(url)
    if parts.scheme != "https":
        return None
    if parts.netloc.casefold() == "earnix.com":
        match = _EARNIX.fullmatch(parts.path.casefold())
        if not match:
            return None
        uid, slug = match.groups()
        official = True
    elif parts.netloc.casefold() == "www.comeet.com":
        match = _COMEET.fullmatch(parts.path.casefold())
        if not match:
            return None
        slug, uid = match.groups()
        official = False
    else:
        return None

    # Unknown identity-bearing query keys, repeated keys and contradictions
    # are not evidence of aliases. Keep them in ordinary canonical URL handling.
    seen = set()
    for raw_key, raw_value in parse_qsl(parts.query, keep_blank_values=True):
        key, value = raw_key.casefold(), raw_value.casefold()
        if key in seen:
            return None
        seen.add(key)
        if key in _TRACKING:
            continue
        if not official or (key, value) not in {("jobid", uid), ("slug", slug), ("employee", "")}:
            return None
    return uid


def earnix_url_candidates(position: str) -> tuple[str, str]:
    """Portable SQL LIKE bounds; independently validate every candidate URL."""
    return (f"https://earnix.com/career/{position}/%",
            f"https://www.comeet.com/jobs/earnix/{_EARNIX_BOARD}/%/{position}%")
