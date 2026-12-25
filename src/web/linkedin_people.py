"""Deterministic referral-oriented LinkedIn people links (no network calls).

The domain is a conservative title-derived hint, not a confirmed team. Only
fixed Boolean operators and domain terms are emitted; company names are
sanitized and enclosed in a literal quoted phrase.
"""
import re
import unicodedata
from urllib.parse import urlencode

_PEOPLE = "https://www.linkedin.com/search/results/people/"
# Longest/specialized disciplines precede more generic matches. Match only
# recognizable professional domains, not title seniority or employment terms.
_DOMAINS = (
    ("formal verification", r"\bformal[\s-]+verification\b|אימות\s+פורמלי"),
    ("design verification", r"\bdesign[\s-]+verification\b|\bfunctional[\s-]+verification\b"),
    ("RTL", r"\brtl\b"),
    ("DFT", r"\bdft\b|\bdesign[\s-]+for[\s-]+test\b"),
    ("verification", r"\bverification\b|\bverif\b|אימות"),
    ("firmware", r"\bfirmware\b|פירמוור|קושחה"),
    ("embedded", r"\bembedded\b|מערכות\s+משובצות"),
    ("analog", r"\banalog(?:ue)?\b|\bmixed[\s-]+signal\b|אנלוגי"),
    ("VLSI", r"\bvlsi\b|\bphysical[\s-]+design\b"),
    ("ASIC", r"\basic\b"),
    ("FPGA", r"\bfpga\b"),
    ("DevOps", r"\bdevops\b|\bsre\b|\bsite[\s-]+reliability\b"),
    ("security", r"\b(?:cyber[\s-]*security|security|infosec)\b|אבטחת\s+מידע|סייבר"),
    ("machine learning", r"\bmachine[\s-]+learning\b|\bdeep[\s-]+learning\b|\bml\b|למידת\s+מכונה"),
    ("data engineering", r"\bdata[\s-]+(?:engineer(?:ing)?|platform|pipeline)\b"),
    ("data science", r"\bdata[\s-]+(?:scientist|science)\b"),
    ("AI", r"\bai\b|\bartificial[\s-]+intelligence\b|בינה\s+מלאכותית"),
    ("backend", r"\bback[\s-]*end\b"),
    ("frontend", r"\bfront[\s-]*end\b"),
    ("full stack", r"\bfull[\s-]*stack\b"),
    ("platform engineering", r"\bplatform[\s-]+engineering\b|\bplatform[\s-]+engineer\b"),
    ("cloud", r"\bcloud\b"),
    ("networking", r"\bnetwork(?:ing)?\b|\bcommunications?\b|תקשורת"),
    ("C++", r"(?<!\w)c\+\+(?![\w+])"),
    ("C#", r"(?<!\w)c#(?![\w#])"),
    ("Python", r"\bpython\b"),
    ("QA", r"\bqa\b|\bquality[\s-]+assurance\b|בדיקות\s+תוכנה"),
    ("hardware", r"\bhardware\b|חומרה"),
    ("software", r"\bsoftware\b|\bdeveloper\b|תוכנה"),
)
_PATTERNS = tuple((term, re.compile(pattern, re.IGNORECASE)) for term, pattern in _DOMAINS)
# LinkedIn consumer search limits Boolean operators; these queries use at most
# five. See linkedin.com/help/linkedin/answer/a524335 and /a524411.
# Avoid a generic engineer alternative: profile keywords may include intern
# engineer. Domain plus positive seniority terms narrows toward referral contacts,
# but does not prove current role or team. The domain query stays within five
# operators; generic company-only fallback can include staff as a fifth role.
_DOMAIN_ROLES = "(senior OR lead OR manager OR principal)"
_GENERIC_ROLES = "(senior OR lead OR manager OR staff OR principal)"


def _company_phrase(company: str) -> str:
    """Normalize a bounded company literal, stripping syntax/control characters."""
    source = unicodedata.normalize("NFKC", (company or "")[:256])
    allowed = frozenset("&+.-'")
    clean = "".join(char if unicodedata.category(char)[0] in "LNM" or char in allowed
                    else " " for char in source)
    clean = " ".join(clean.split())[:80].strip(" .-'&+")
    return f'"{clean}"' if any(char.isalnum() for char in clean) else ""


def referral_keywords(company: str, title: str) -> str:
    """Company + recognized discipline + positive employee-role alternatives.

    Student, intern, graduate, junior and part-time tokens are never used as
    search terms. If the title has no supported discipline, search senior
    roles at the company instead of guessing. No NOT/student exclusion: a
    senior employee may still list past student experience.
    """
    normalized = unicodedata.normalize("NFKC", (title or "")[:256])
    # Treat punctuation/control characters like separators. Keep +/# because
    # they are meaningful in language names (C++ / C#).
    normalized = "".join(char if unicodedata.category(char)[0] in "LNM" or char in "+#-" else " "
                         for char in normalized)
    discipline = next((term for term, pattern in _PATTERNS if pattern.search(normalized)), "")
    terms = [_company_phrase(company)]
    if discipline:
        terms.append(f'"{discipline}"')
    terms.append(_DOMAIN_ROLES if discipline else _GENERIC_ROLES)
    return " AND ".join(term for term in terms if term)


def linkedin_people_url(job) -> str:
    """External HTTPS People link; the user decides whether to open it."""
    return _PEOPLE + "?" + urlencode({"keywords": referral_keywords(job.company, job.title)})