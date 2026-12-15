"""Compact, extractive previews for the private job detail (no external calls)."""

from dataclasses import dataclass
import re
from unicodedata import normalize

from src.job_content import clean_job_text

_MAX_INPUT = 65_536
_MAX_LINE = 360
_MAX_OVERVIEW = 430

_LIST_MARK = re.compile(r"^(?:[•●▪‣*–—-]\s*|\d{1,2}[.)]\s+)")
_REQUIRED = (
    r"(?:basic|minimum|required|essential|mandatory)\s+(?:qualifications|requirements|skills)"
    r"|qualifications|requirements|what (?:you(?:['’]ll| will) need|we(?:['’]re| are) looking for)"
    r"|דרישות(?:\s+(?:המשרה|התפקיד|חובה|סף))?|תנאי סף|כישורי חובה"
)
_PREFERRED = (
    r"(?:preferred|desired|additional|nice[- ]to[- ]have)\s+(?:qualifications|requirements|skills)"
    r"|preferred|nice[- ]to[- ]have|bonus points|יתרון(?: משמעותי)?|דרישות יתרון|כישורים רצויים"
)
_DUTIES = r"(?:key |main |primary )?(?:job |role )?responsibilities|what you(?:['’]ll| will) do|מה תעשו|מה עושים בתפקיד|תחומי אחריות|אחריות בתפקיד"
_ROLE = (
    r"(?:key |main |primary )?(?:job |role )?responsibilities"
    r"|(?:job |role )?description|job summary|(?:about )?the role|about (?:the |this )?(?:job|position)"
    r"|what you(?:['’]ll| will) do|a day in the life|תיאור(?:\s+(?:המשרה|התפקיד))?"
    r"|מה תעשו|מה עושים בתפקיד|תחומי אחריות|אחריות בתפקיד"
)
_OTHER = (
    r"about (?:us|(?:the |our )?(?:team|company))|who we are|benefits|what we offer|compensation"
    r"|equal opportunity(?: employer)?|additional information|how to apply|company description"
    r"|על החברה|על הצוות|הטבות|איך להגיש מועמדות"
)
_OPTIONAL = re.compile(
    r"\b(?:preferred|nice[- ]to[- ]have|a (?:big |strong )?plus|an advantage|desirable"
    r"|not (?:strictly )?required|not mandatory|is optional)\b|(?:יתרון|לא חובה)", re.I
)
_EXPLICIT = re.compile(
    r"\b(?:you must|must have|we require|applicants? must|candidates? must"
    r"|(?:is|are) required|minimum of|must be available)\b|(?:חובה|נדרש(?:ת|ים|ות)?|תנאי סף)", re.I
)
_GATE_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    r"\b(?:enrolled|student|degree|bachelor|master|phd|university|semester|graduat\w*)\b|(?:תואר|סטודנט|סמסטר|לימודים)",
    r"\b(?:\d+\s*(?:[+–-]\s*\d*)?\s*(?:years?|months?)|prior (?:work |professional )?experience)\b|(?:שנות ניסיון|שנים של ניסיון)",
    r"\b(?:part[- ]time|full[- ]time|hours?(?:/week| per week)?|availability|days? (?:per|a) week|internship duration)\b|(?:שעות|משרה חלקית|משרה מלאה|ימים בשבוע|זמינות)",
    r"\b(?:english|hebrew|fluen(?:t|cy)|language proficiency|native speaker)\b|(?:עברית|אנגלית|שליטה בשפה)",
))
_ROLE_SIGNAL = re.compile(
    r"\b(?:you(?:['’]ll| will)|in this role|as an? |responsible for|build|design|develop|write|test|implement"
    r"|maintain|create|deliver|analy[sz]e|collaborate|operate|support|work with|research|own|automate)\b"
    r"|(?:תפקיד|פיתוח|תפתח|תכנון|בדיקות|תעבד|יישום|ניתוח)", re.I
)
_ROLE_IDENTITY = re.compile(
    r"\b(?:we(?:['’]re| are) (?:looking|hiring) for|is looking for|as an? .{1,65}, you|in this role)\b"
    r"|(?:בתפקיד זה|אנחנו מחפשים|אנו מחפשים)", re.I
)
_MARKETING = re.compile(
    r"\b(?:think big|world of tomorrow|define tomorrow|customer-centric company|"
    r"grow into|future leader|exciting new challenges|personal growth|join us|"
    r"personal and professional development|apply now)\b", re.I
)
_SCHEDULE_EVIDENCE = re.compile(
    r"\b(?:(?:the|this) (?:internship|role|position) is (?:part[- ]time|full[- ]time)|"
    r"(?:at least|minimum of) \d+ (?:hours?|days?) (?:per|a) week|"
    r"\d+ (?:hours?|days?) (?:per|a) week (?:are )?required)\b"
    r"|(?:המשרה (?:חלקית|מלאה)|לפחות [0-9]+ (?:שעות|ימים) בשבוע)", re.I
)
_DANGLING = re.compile(r"(?:[,:;…]|\.\.\.|\b(?:and|or|with|such as|including|for))$", re.I)
_SENTENCE = re.compile(r"(?<=[.!?。！？])\s+(?=[A-Z\u0590-\u05FF])")
_SECTIONS = (
    ("preferred", _PREFERRED), ("required", _REQUIRED),
    ("duty", _DUTIES), ("role", _ROLE), ("other", _OTHER),
)
_HEADINGS = tuple((kind, re.compile(rf"^(?:{pattern})(?:\s*[:：]\s*(.*)|[.?!]?)$", re.I))
                  for kind, pattern in _SECTIONS)


@dataclass(frozen=True, slots=True)
class MobileJobSummary:
    description: str = ""
    required: tuple[str, ...] = ()
    preferred: tuple[str, ...] = ()


def _text_lines(text):
    # Do not summarize a raw last line sliced in the middle.
    if len(text) > _MAX_INPUT:
        text = text[:_MAX_INPUT].rsplit("\n", 1)
        text = text[0] if len(text) == 2 else ""
    for raw in clean_job_text(text).splitlines():
        line = " ".join(raw.split())
        if line:
            yield line


def _parse(text, initial):
    section = initial
    result = []
    for line in _text_lines(text):
        match = next(((kind, m) for kind, expr in _HEADINGS if (m := expr.fullmatch(line))), None)
        if match:
            section, heading = match
            line = heading.group(1) or ""
            if not line:
                continue
        # Unexpected short section markers must not inherit the previous official category.
        elif len(line) < 80 and line.endswith((":", "：")) and not _ROLE_SIGNAL.search(line):
            section = "other"
            continue
        bullet = bool(_LIST_MARK.match(line))
        line = _LIST_MARK.sub("", line, count=1).strip()
        if line:
            result.append((section, bullet, line))
    # Keep attached wrapped qualifiers: never show an incomplete clause alone.
    merged = []
    for section, bullet, line in result:
        if (merged and merged[-1][0] == section and not bullet
                and (_DANGLING.search(merged[-1][1]) or line[0].islower()
                     or re.match(r"^(?:and|or|only|unless|except|provided that)\b|^(?:או|בלבד|למעט)\s", line, re.I))
                and not merged[-1][1].endswith((".", "!", "?"))):
            old = merged.pop()[1]
            merged.append((section, f"{old} {line}"))
        else:
            merged.append((section, line))
    return merged


def _key(line):
    return normalize("NFKC", line).casefold().strip(" .!?;:")


def _choose_required(rows):
    # Greedily cover distinct screening gates (e.g. hours plus degree, not four degree bullets).
    masks = [frozenset(i for i, regex in enumerate(_GATE_PATTERNS) if regex.search(line))
             for line in rows]
    indices, covered = [], set()
    for _ in range(min(4, len(rows))):
        i = max((i for i in range(len(rows)) if i not in indices),
                key=lambda j: (len(masks[j] - covered), len(masks[j]), bool(_EXPLICIT.search(rows[j])), -j))
        covered.update(masks[i])
        indices.append(i)
    return tuple(rows[i] for i in sorted(indices))


def summarize_mobile_job(description: str, requirements: str) -> MobileJobSummary:
    desc_rows = _parse(description or "", "intro")
    desc_requirements = []
    for section, line in desc_rows:
        if section in ("role", "duty", "intro"):
            desc_requirements.extend(("required", sentence) for sentence in _SENTENCE.split(line)
                                     if len(sentence) <= 260 and not _OPTIONAL.search(sentence)
                                     and (_EXPLICIT.search(sentence) or _SCHEDULE_EVIDENCE.search(sentence)))
        else:
            desc_requirements.append((section, line))
    qualification_rows = (*_parse(requirements or "", "required"), *desc_requirements)
    required, preferred, seen = [], [], set()
    # Explicit preferred evidence wins across duplicated source fields.
    optional_keys = {_key(line) for section, line in qualification_rows
                     if section == "preferred" or _OPTIONAL.search(line)}
    for section, line in qualification_rows:
        if not 5 <= len(line) <= _MAX_LINE or _DANGLING.search(line):
            continue
        key = _key(line)
        if key in seen:
            continue
        if section == "preferred" or (section == "required" and key in optional_keys):
            preferred.append(line)
        elif section == "required":
            required.append(line)
        else:
            continue
        seen.add(key)

    candidates, included = [], set()
    for section, line in desc_rows:
        if section not in ("role", "duty", "intro"):
            continue
        for sentence in _SENTENCE.split(line):
            identity = bool(_ROLE_IDENTITY.search(sentence))
            key = _key(sentence)
            if (not 15 <= len(sentence) <= 290 or _DANGLING.search(sentence)
                    or key in included or _EXPLICIT.search(sentence) or _SCHEDULE_EVIDENCE.search(sentence)
                    or _MARKETING.search(sentence) or sentence.endswith(("?", "？"))
                    or not (identity or section == "duty" or _ROLE_SIGNAL.search(sentence))):
                continue
            priority = 0 if identity else 1 if section == "duty" else 2
            candidates.append((priority, len(candidates), sentence))
            included.add(key)

    preview, length = [], 0
    for _, _, sentence in sorted(candidates):
        if len(preview) == 3:
            break
        if length + len(sentence) + bool(preview) <= _MAX_OVERVIEW:
            preview.append(sentence)
            length += len(sentence) + 1

    return MobileJobSummary("\n".join(preview), _choose_required(required), tuple(preferred[:2]))
