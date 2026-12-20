"""Bounded recognition for Hebrew/mixed computing-student titles.

Title evidence is enough for detail collection or review, never enough to
prove degree fit, enrollment, availability or eligibility by itself.
"""

import re
import unicodedata


def _title_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) != "Cf"
        and not ("\u0591" <= ch <= "\u05c7" and unicodedata.category(ch) == "Mn")
    )
    return re.sub(r"\s+", " ", text.translate(str.maketrans({
        "־": "-", "‑": "-", "–": "-", "—": "-", "−": "-",
        "׳": "'", "’": "'", "‘": "'", "״": '"', "”": '"', "“": '"',
    }))).strip()


_STUDENT = (
    r"(?:סטודנט(?:ית|ים|יות|\s*[./']\s*(?:ית|ים|יות))?"
    r"(?:\s*/\s*סטודנטית)?|student)"
)
_STUDENT_ROLE = rf"(?:(?:משרת|משרה ל)\s*)?{_STUDENT}"
_FIELD = (
    r"(?:הנדסת תוכנה|מדעי המחשב|פיתוח תוכנה|"
    r"מפתח(?:ת|\s*[./']\s*ת)? תוכנה|מהנדס(?:ת|\s*[./']\s*ת)? תוכנה|"
    r"software (?:engineering|engineer|developer|development)|computer science|embedded software)"
)
_JOIN = r"(?:\s*[-,:|]\s*|\s+[לב]?)"
_GENDER = r"(?:[מזנ]\s*/\s*[מזנ]|m/f(?:/d)?)"
_GENDER_SUFFIX = rf"(?:\s*(?:\(\s*{_GENDER}\s*\)|(?:[-,]\s*)?{_GENDER}))?"
_WANTED = r"(?:(?:דרוש(?:ה|\s*[./']\s*ה)?|דרושים)\s*[:\-]?\s+)?"
_TITLE = re.compile(
    rf"{_WANTED}(?:{_STUDENT_ROLE}{_JOIN}{_FIELD}|"
    rf"{_FIELD}{_JOIN}{_STUDENT_ROLE}|{_FIELD}\s*\({_STUDENT_ROLE}\)){_GENDER_SUFFIX}"
)
_HEBREW_SENIOR = re.compile(
    r"\b(?:ראש(?:ת)?\s+צוות|מנהל(?:ת|\s*[./']\s*ת)?\s+(?:צוות|מחלקה|פיתוח)|"
    r"בכיר(?:ה|ים|ות)?|מוביל(?:ת)?\s+צוות|ארכיטקט(?:ית)?)\b"
)
_HEBREW_HARD_CONFLICT = re.compile(
    r"\b(?:משרה\s+מלאה|משרה\s+חלקית\s+אינה\s+אפשרית|"
    r"(?:לא\s+מתאי[מם](?:ה|ות|ים)?|אינ[הו]\s+מתאי[מם](?:ה|ות|ים)?)\s+לסטודנט(?:ית|ים|יות)?|"
    r"(?:תואר\s+שני|דוקטורט)\s+(?:בלבד|חובה)|"
    r"תואר\s+ראשון\s+(?:שהושלם|מושלם|מלא)\s+חובה)\b"
)
_HEBREW_EXPERIENCE = re.compile(
    r"\b(?:(?:לפחות|נדרש(?:ת|ים|ות)?|חובה)\s+)?"
    r"(?:[1-9]\d*\s*(?:\+|-\s*\d+)?\s*שנ(?:ת|ות|ים)|"
    r"שנ(?:ת|ה)\s+אחת|שנתיים|(?:שלוש|ארבע|חמש)\s+שנות)"
    r"\s+(?:של\s+)?ניסיון\b"
)
_OPTIONAL = re.compile(r"\b(?:יתרון|רצוי|לא חובה|אינו נדרש|אינה נדרשת)\b")
_NO_EXPERIENCE = re.compile(r"\b(?:ללא|לא נדרש(?:ת)?|אין צורך ב)\s*ניסיון\b")


def is_hebrew_computing_student_title(title: str) -> bool:
    title = _title_text(title)
    return bool(re.search(r"[\u05d0-\u05ea]", title) and _TITLE.fullmatch(title))


def hebrew_senior_title(title: str) -> bool:
    return bool(_HEBREW_SENIOR.search(_title_text(title)))


def hebrew_student_title_conflict(title: str, description: str, requirements: str) -> bool:
    if hebrew_senior_title(title):
        return True
    # Keep qualifications scoped: optional experience and role duties do not
    # establish a mandatory prior-employment requirement.
    for source, required in ((title, False), (description, False), (requirements, True)):
        for raw in re.split(r"[;\n.!?]|\s+אבל\s+", source):
            clause = _title_text(raw)
            if _HEBREW_HARD_CONFLICT.search(clause):
                return True
            if (_HEBREW_EXPERIENCE.search(clause)
                    and (required or re.search(r"\b(?:חובה|לפחות|נדרש(?:ת|ים|ות)?)\b", clause))
                    and not _OPTIONAL.search(clause) and not _NO_EXPERIENCE.search(clause)):
                return True
    return False
