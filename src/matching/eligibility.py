"""Conservative student eligibility, independent of technology overlap and storage."""

import re
from calendar import monthrange
from decimal import Decimal
from datetime import date, datetime
from zoneinfo import ZoneInfo

from src.models import JobPosting, ResumeProfile
from src.job_content import description_problem, clean_job_text, QUALIFICATION_HEADING


DEGREE = r"\b(?:bsc|bs|bachelor'?s?|degree)\b"
STUDY = r"\b(?:students?|undergraduate|pursuing|enrolled|studying|in progress|expected)\b"
PREFERRED = r"\b(?:preferred|nice to have|advantage|bonus|not required|not strictly required)\b"
STUDENT_EXCLUSION = r'\b(?:not open to|not suitable for|do not accept|cannot accommodate)\s+(?:current |university )?students?\b'
MASTERS = r"\b(?:master'?s?|msc|ms)\b"
BACHELORS = r"\b(?:bachelor'?s?|bsc|bs|undergraduate)\b"
ENROLLED = r'\b(?:pursuing|enrolled|enrollment|studying|registered|student(?:s)?)\b'
STUDY_COUNTRIES = {
    'Israel': r'\bisrael(?:i)?\b',
    'Czech Republic': r'\bczech(?:ia| republic)?\b',
    'Germany': r'\bgerman(?:y)?\b',
    'France': r'\bfrance\b|\bfrench\b',
    'United Kingdom': r'\bunited kingdom\b|\buk\b|\bbritish\b',
    'United States': r'\bunited states\b|\busa\b|\bamerican\b',
    'Canada': r'\bcanad(?:a|ian)\b',
    'Netherlands': r'\bnetherlands\b|\bdutch\b',
    'India': r'\bindia(?:n)?\b',
    'China': r'\bchina\b|\bchinese\b',
    'Australia': r'\baustralia(?:n)?\b',
    'Poland': r'\bpoland\b|\bpolish\b',
}


def _normalize(text: str) -> str:
    text = text.casefold().replace("’", "'").replace("–", "-")
    text = re.sub(r'\bb\.?\s*sc\.?|\bb\.s\.?', 'bsc', text)
    return re.sub(r'\bm\.?\s*sc\.?|\bm\.s\.?', 'msc', text)


def _academic_restrictions(clause, resume, job, *, hard, optional):
    """Use education evidence, never residence, to check study restrictions."""
    if optional:
        return [], []
    conflicts, doubts = [], []
    education = _normalize(resume.education)
    enrollment = bool(re.search(
        r'\b(?:currently\s+)?(?:pursuing|enrolled|studying|registered)\b', clause))
    masters = bool(re.search(MASTERS, clause) and re.search(
        r"\b(?:degree|students?|studies|program)\b|\b(?:msc|ms)\b|^master'?s\b", clause))
    if re.search(r'\b(?:mentor|supervise|collaborate with|work with)\b', clause) and not enrollment:
        masters = False
    graduate_student = bool(re.search(r'\b(?:postgraduate|graduate)[ -]students?\b', clause))
    # Mentioning graduate students in mentorship/responsibilities is not a
    # candidate qualification, even inside a requirements excerpt.
    graduate_requirement = graduate_student and bool(re.search(
        r'^(?:must be (?:a |an )?|currently (?:a |an )?|(?:a |an )?)'
        r'(?:postgraduate|graduate)[ -]student\b|'
        r'\b(?:postgraduate|graduate)[ -]students?\s+(?:only|required)\b|'
        r'\bmust be\s+(?:a |an )?(?:postgraduate|graduate)[ -]students?\b', clause) or enrollment)
    lower_alternative = bool(re.search(BACHELORS, clause) and re.search(
        r'\bor\b|/|\bboth\b', clause))
    # Some source postings render the B.Sc./M.Sc. alternative with a
    # backslash; require adjacent degree terms rather than accepting an
    # unrelated path separator elsewhere in the qualification.
    backslash_match = re.search(
        BACHELORS + r'\s*\\\s*' + MASTERS + r'|' + MASTERS + r'\s*\\\s*' + BACHELORS, clause)
    backslash_alternative = bool(backslash_match)
    remainder = (clause[:backslash_match.start()] + ' ' + clause[backslash_match.end():]
                 if backslash_match else clause)
    explicit_master = bool(re.search(
        r'\b(?:must\s+(?:be|have|hold)|required\s+to\s+be|only)\s+(?:(?:a|an)\s+)?'
        + MASTERS + r'\s+(?:students?|degree)\b|'
        + MASTERS + r'\s+(?:students?|degree|program|enrollment|study|studies)\s+(?:(?:is|are)\s+)?(?:required|mandatory|only)\b|'
        + r'\b(?:must|required to)\s+be\s+(?:enrolled|studying)\s+(?:in|at)\s+(?:(?:a|an)\s+)?'
        + MASTERS + r'\s+(?:program|degree|studies)\b', remainder))
    explicit_master = explicit_master or bool(re.search(
        r'\b(?:must\s+be\s+(?:(?:a|an)\s+)?|only\s+)(?:postgraduate|graduate)[ -]students?\b|'
        r'\b(?:postgraduate|graduate)[ -]students?\s+(?:only|required)\b', remainder))
    if backslash_match and not explicit_master:
        if re.search(MASTERS + r'|\b(?:postgraduate|graduate)\b', remainder):
            doubts.append('Additional postgraduate wording needs confirmation.')
    lower_alternative = lower_alternative or (backslash_alternative and not explicit_master)
    lower_alternative = lower_alternative or bool(re.search(
        BACHELORS + r'.{0,25}\band\b.{0,10}' + MASTERS
        + r'.{0,30}\b(?:students|accepted|welcome)\b', clause))
    if backslash_match and explicit_master:
        lower_alternative = False
    if (masters or graduate_requirement) and not lower_alternative:
        candidate_context = enrollment or graduate_requirement or hard
        if candidate_context:
            alternative = bool(re.search(r'\bequivalent\s+(?:experience|qualification)', clause))
            advanced = bool(re.search(MASTERS + r'|\b(?:phd|ph\.d|doctorate)\b', education))
            undergraduate = bool(re.search(BACHELORS, education)) and not advanced
            if not advanced:
                reason = 'Master\'s/postgraduate study required; candidate documents only bachelor\'s-level studies.'
                if undergraduate and (hard or enrollment) and not alternative:
                    conflicts.append(reason)
                else:
                    doubts.append('Postgraduate requirement or equivalent experience needs confirmation.')
            elif enrollment and not candidate_is_studying(resume):
                doubts.append('Current postgraduate enrollment is required but is not documented.')
        elif re.match(r"^(?:a |an )?master'?s?\s+degree\b", clause):
            # A bare degree mention outside qualifications is not a hard rule.
            doubts.append('Master\'s degree mentioned without a clear requirement; confirm accepted study levels.')

    university = bool(re.search(r'\b(?:universit\w*|college|academic institution|school)\b', clause))
    if university and re.search(ENROLLED, clause) and (hard or enrollment):
        required = {country for country, pattern in STUDY_COUNTRIES.items()
                    if re.search(pattern, clause)}
        local_only = bool(re.search(r'\blocal\s+(?:universit\w*|college|academic institution)\b', clause))
        if not required and local_only:
            required = {country for country, pattern in STUDY_COUNTRIES.items()
                        if re.search(pattern, _normalize(job.title + ' ' + job.location))}
        documented = {country for country, pattern in STUDY_COUNTRIES.items()
                      if re.search(pattern, education)}
        if required and not (required & documented):
            reason = 'University enrollment in ' + ' or '.join(sorted(required)) + ' required.'
            if documented:
                conflicts.append(reason + ' Documented education is in a different country.')
            else:
                doubts.append(reason + ' Candidate study country is not documented.')
        elif local_only and not required:
            doubts.append('Local university enrollment required; its country could not be verified.')
        unknown_adjective = re.search(
            r'(?:\b(?:at|in)\s+(?:an?\s+)?|^)([a-z]+)\s+(?:university|college)\b', clause)
        regional = unknown_adjective and unknown_adjective[1] not in {
            'a', 'an',
            'accredited', 'recognized', 'recognised', 'reputable', 'international',
            'public', 'private', 'technical', 'research', 'any', 'partner', 'local'}
        if not required and (regional or (re.search(
                r'\b(?:university|college|institution)\b.{0,30}\bin\b', clause) and not re.search(
                r'\b(?:computer|software|electrical|engineering|science|mathematics)\b', clause))):
            # Unrecognized countries/regions remain reviewable, not eligible by
            # omission. This deliberately avoids an exhaustive geography parser.
            doubts.append('Location-specific university enrollment needs confirmation.')
    return conflicts, doubts


def student_acceptance_evidence(text: str) -> bool:
    """Candidate-context evidence, excluding generic company student outreach."""
    text = re.sub(STUDENT_EXCLUSION, '', _normalize(text))
    return bool(re.search(
        r'\b(?:currently\s+)?(?:pursuing|enrolled (?:in|as)|studying towards)\b[^.;\n]{0,100}' + DEGREE
        + r'|\b(?:open to|suitable for|welcomes?|accepts?|flexib\w* for)\s+(?:\w+\s+){0,3}students?\b'
        + r'|\b(?:third|3rd|final)[ -]year\s+(?:\w+\s+){0,3}students?\b'
        + r'|(?:^|[.;\n]|\b(?:looking for|seeking|must be|requirements:)\s+)\s*'
          r'(?:(?:a|an|motivated|advanced|current)\s+){0,3}'
          + BACHELORS + r'\s+(?:degree\s+)?students?\b', text))


_COMPUTING_FIELD = r"\b(?:software engineering|computer science|[לב]?(?:הנדסת תוכנה|מדעי המחשב))\b"
_STUDENT_TITLE = r"\b(?:student|intern|internship|סטודנט(?:ית|ים|יות)?)\b"
_CANDIDATE_STUDY = (
    r"\b(?:pursuing|enrolled (?:in|as)|studying|students? (?:in|of|who)|"
    r"(?:bsc|bachelor'?s?|undergraduate) students?|"
    r"סטודנט(?:ית|ים|יות)? (?=[לב]?(?:הנדסת תוכנה|מדעי המחשב))|לומד(?:ת|ים|ות)?(?: לתואר)?)"
)
_STUDY_CLAUSE_EXCLUSION = (
    STUDENT_EXCLUSION + r"|\b(?:not eligible|not accepted|only graduates|"
    r"must have graduated|completed (?:bsc|bachelor'?s?|degree)|"
    r"mentor|supervise|teach|manage a team of)\b"
)


def explicit_computing_student_role(job: JobPosting) -> bool:
    """Match applicant study requirements, not tasks, team names or skill mentions."""
    if description_problem(job.description, job.requirements):
        return False
    description = clean_job_text(job.description)
    requirements = clean_job_text(job.requirements)
    heading = re.search(r"^\s*" + QUALIFICATION_HEADING, description, re.I | re.M)
    if heading:
        requirements += "\n" + description[heading.start():]
    # Employers also state who the role is for immediately above requirements.
    # Only bring in sentences that explicitly introduce applicant targeting.
    requirements += "\n" + "\n".join(
        line for line in description.splitlines()
        if re.match(r"^(?:(?:the|this) (?:position|role) is |we (?:are looking|seek)(?: for)? )"
                    r"[^.]{0,60}\bstudents?\b", line, re.I)
    )
    if not requirements.strip():
        return False
    student_title = bool(re.search(_STUDENT_TITLE, _normalize(job.title)))
    for clause in re.split(r"[\n;]|\.(?:\s+|$)", _normalize(requirements)):
        if not re.search(_COMPUTING_FIELD, clause) or re.search(_STUDY_CLAUSE_EXCLUSION, clause):
            continue
        if (re.search(_CANDIDATE_STUDY, clause)
                or (re.search(_STUDENT_TITLE, clause) and re.search(
                    r"^[-• ]*(?:a |an |current )?(?:software engineering|computer science) students?\b",
                    clause))
                or (student_title and re.search(
                    r"^[-• ]*(?:field of study|students? from|major)\s*:", clause))):
            return True
    return False


def candidate_is_studying(resume: ResumeProfile) -> bool:
    candidate = _normalize(resume.education + '\n' + resume.summary)
    years = [int(year) for year in re.findall(r'\b20\d{2}\b', _normalize(resume.education))]
    return bool(re.search(STUDY, candidate)) or any(year > date.today().year for year in years)


def _remaining_studies(clause: str, resume: ResumeProfile, today: date):
    requirement = re.search(
        r'(?<![\d.])(\d+(?:[.,]\d+)?|one|two|three|four|five|six)(?:\s+|\s*-\s*)(?:(?:full|academic)\s+)?'
        r'(years?|semesters?|terms?)\s+(?:(?:of\s+)?(?:studies|study|your degree)\s+)?'
        r'(?:remaining|left|(?:until|till|before|to)\s+(?:your\s+)?graduation)\b',
        clause,
    )
    if not requirement:
        return None
    number, unit = requirement.groups()
    count = Decimal(number.replace(',', '.')) if number[0].isdigit() else {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6}[number]
    if unit.startswith('year') and not re.search(r'graduat|degree|stud', clause):
        return None
    if not unit.startswith('year'):
        if count != int(count):
            return False, 'Confirm the fractional academic term requirement.'
        stated = re.search(r'\b(?:(at least|minimum)\s+)?(\d+)\s+(?:(?:full|academic)\s+)?'
                           r'(semesters?|terms?)\s+(?:remaining|left)\b',
                           _normalize(resume.education + '\n' + resume.summary))
        if stated and stated[3].rstrip('s') == unit.rstrip('s'):
            if int(stated[2]) >= count:
                return None
            if not stated[1]:
                return True, f'{count} {unit} remaining required; candidate documents only {stated[2]}.'
        # Calendar time does not establish completed/full academic semesters.
        return False, f'{count} {unit} remaining required; remaining academic terms are not documented.'
    candidate = resume.education + '\n' + resume.summary
    exact = re.findall(r'\b(20\d{2}-\d{2}-\d{2})\b', candidate)
    years = re.findall(r'\b(20\d{2})\b', candidate)
    try:
        if exact and max(date.fromisoformat(value).year for value in exact) == max(int(value) for value in years):
            earliest = latest = max(date.fromisoformat(value) for value in exact)
        elif years:
            year = max(int(value) for value in years)
            earliest, latest = date(year, 1, 1), date(year, 12, 31)
        else:
            return False, f'{count} years until graduation required; graduation date is not documented.'
        months = count * 12
        if months != int(months):
            return False, 'Confirm the exact date for the fractional years of study required.'
        offset = today.month - 1 + int(months)
        target_year, target_month = today.year + offset // 12, offset % 12 + 1
        required = date(target_year, target_month,
                        min(today.day, monthrange(target_year, target_month)[1]))
    except ValueError:
        return False, 'Graduation date could not be verified against the remaining-study requirement.'
    if latest < required:
        if earliest != latest:
            return False, f'{count} years until graduation required; confirm the current expected graduation date.'
        return True, f'{count} years until graduation required; the documented graduation date is too early.'
    if earliest < required:
        return False, f'{count} years until graduation required; graduation year alone cannot establish eligibility.'
    return None


def _completed_semesters(clause: str, resume: ResumeProfile):
    required = re.search(r'\bcompleted\s+(?:at least\s+)?(\d+)\s+(?:academic\s+)?semesters?\b', clause)
    if not required:
        return None
    candidate = _normalize(resume.education + '\n' + resume.summary)
    for statement in re.split(r'[\n;.]', candidate):
        completed = re.search(r'\bcompleted\s+(?:at least\s+)?(\d+)\s+(?:academic\s+)?semesters?\b', statement)
        if (completed and not re.search(r"\b(?:not|never|will|would|expect|expected|expects|future|yet)\b|n['’]t", statement)
                and int(completed[1]) >= int(required[1])):
            return None
    return f'At least {required[1]} completed semesters required; completion is not verified.'


_WORK_YEARS = re.compile(
    r"\b([1-9]\d*|one|two|three|four|five|six|seven|eight|nine|ten)\s*"
    r"(?:\+|[-–]\s*\d+|to\s*\d+)?\s+years?\b"
    r"\s*(?:of\s+)?(?:prior\s+)?"
    r"(?:professional\s+|industry\s+|industrial\s+|commercial\s+|relevant\s+|"
    r"work\s+|post[- ]graduation\s+|software (?:engineering|development)\s+|"
    r"production\s+|hands[- ]on\s+){0,3}experience\b"
)
_PRIOR_EMPLOYMENT = re.compile(
    r"\b(?:(?:prior|previous) (?:professional |industry |commercial )?work|"
    r"(?:prior |previous )?(?:professional|industry|commercial)|"
    r"prior employment) experience\b"
)
# An occupational support requirement is different from familiarity with equipment
# or tools. Keep this targeted: bare "experience with Python" is a skill.
_OCCUPATIONAL_EXPERIENCE = re.compile(
    r"\b(?:help[ -]?desk|service[ -]desk) experience\b|"
    r"\bexperience (?:working|providing support) (?:on |in |at |for )"
    r"(?:a |an |the )?(?:help[ -]?desk|service[ -]desk)\b"
)
_NON_EMPLOYMENT_ALTERNATIVE = re.compile(
    r"\b(?:coursework|(?:classroom|academic|personal|school) projects?|"
    r"volunteer(?:ing)? (?:experience|work)) (?:also )?"
    r"(?:counts?|qualifies|is accepted|is sufficient|is fine)\b"
)
_OPTIONAL_SECTION = r"^(?:preferred (?:qualifications|requirements)|nice to have|(?:an )?advantage|what sets you apart)\b"
_OTHER_SECTION = r"^(?:responsibilities|what you(?:'ll| will) do|benefits|about us|what we offer)\b"


def requires_prior_work_experience(job: JobPosting) -> bool:
    """Personal feed constraint, independent of score and resume availability."""
    for source, initially_required in ((job.description, False), (job.requirements, True)):
        required, preferred = initially_required, False
        for raw in _normalize(clean_job_text(source)).splitlines():
            line = raw.strip(' -•\t')
            if re.match(_OPTIONAL_SECTION, line):
                required, preferred = False, True
            elif re.match(QUALIFICATION_HEADING, line):
                required, preferred = True, False
            elif re.match(_OTHER_SECTION, line):
                required, preferred = False, False
            for clause in re.split(r';|[.!?]\s+|\s+but\s+', line):
                if preferred or re.search(PREFERRED, clause):
                    continue
                if not (required or re.search(r'\b(?:must|required|mandatory|minimum|at least)\b', clause)):
                    continue
                if re.search(r'\b(?:no|without)\s+(?:[\w-]+\s+){0,4}experience\b|'
                             r'\b(?:0|zero)\s*(?:[-–]|to)\s*\d+\s+years?\b', clause):
                    continue
                if _WORK_YEARS.search(clause) or _PRIOR_EMPLOYMENT.search(clause):
                    return True
                if (_OCCUPATIONAL_EXPERIENCE.search(clause)
                        and not re.search(r'\b(?:a plus|desirable|optional)\b', clause)
                        and not _NON_EMPLOYMENT_ALTERNATIVE.search(line)):
                    return True
    return False


def has_verified_part_time_hours(job: JobPosting) -> bool:
    """Use role metadata or explicit hours, never infer hours from 'student'."""
    body = _normalize(job.title + '\n' + clean_job_text(job.description)
                      + '\n' + clean_job_text(job.requirements))
    full_time = re.search(r'(?m)^(?:time type\s*:\s*)?full[ -]time[.!]?\s*$|'
                          r'\b(?:full[ -]time (?:position|role|job|internship)|40\s*hours? per week)\b', body)
    if full_time or re.search(r"\b(?:not available|not offered|not eligible) (?:on a |for )?part[ -]time\b", body):
        return False
    return bool(re.search(
        r'(?m)^(?:(?:time type|employment type|job type)\s*:\s*)?part[ -]time(?:[.!]?\s*$|\s*,\s*(?:[1-3](?:\s*[-–]\s*[1-3])?\s+days?|(?:[1-2]\d|30)\s+hours?)\s+per week\b)|'
        r'\bpart[ -]time (?:position|role|job|internship|student)\b|\bמשרה חלקית\b|'
        r'\b(?:available|availability|work(?:ing)?)\s*(?:(?:for|of|minimum of)\s+)?'
        r'(?:[1-3]|one|two|three)\s+days?\s+(?:per|a)\s+week\b|'
        r'^\s*(?:weekly hours\s*:\s*)?(?:[1-2]\d|30)\s+hours?\s+per week\b',
        body))


_FULL_TIME_OR_NO_PART_TIME = re.compile(
    r"(?m)^\s*(?:(?:time type|employment type|job type)\s*:\s*)?full[-\s]+time[.!]?\s*$"
    r"|\bfull[-\s]+time\s+(?:position|role|job|internship|only|availability|hours)\b"
    r"|\b(?:work(?:ing)?|available|availability)\s+(?:on a\s+)?full[-\s]+time\b"
    r"|\b(?:3[6-9]|[4-9]\d)\s*(?:hours?|hrs?)\s*(?:per|a|/)\s*week\b"
    r"|\b(?:not available|not offered|not eligible|not permitted|not supported|no)\s+"
    r"(?:(?:on a|for)\s+)?part[-\s]+time\b"
    r"|\bpart[-\s]+time\s+(?:(?:work|hours|option|schedule)\s+)?"
    r"(?:is\s+)?(?:not available|not offered|not allowed|not possible|unavailable)\b"
    r"|משרה מלאה"
)

def credible_student_listing_only(job: JobPosting) -> bool:
    """A domain-specific student title can justify review, never eligibility."""
    title = _normalize(job.title)
    qualifications = clean_job_text(job.requirements)
    evidence = "\n".join((title, qualifications)).casefold()
    return (
        not clean_job_text(job.description).strip()
        and bool(re.search(r"\b(?:software engineering|computer science|embedded software) student\b", title))
        and not re.search(r"\b(?:senior|staff|principal|manager|team lead(?:er)?|director)\b", title)
        and (not qualifications or not description_problem(qualifications))
        and not _FULL_TIME_OR_NO_PART_TIME.search(evidence)
        and not re.search(STUDENT_EXCLUSION, evidence)
        and not requires_prior_work_experience(job)
    )


def credible_student_role_without_verified_requirements(job: JobPosting) -> bool:
    """An explicitly student-titled computing job with substantive technical duties."""
    title = _normalize(job.title)
    duties = clean_job_text(job.description)
    evidence = "\n".join((title, duties, clean_job_text(job.requirements))).casefold()
    return (
        bool(re.search(r"\bstudent\b", title))
        and bool(re.search(r"\b(?:software|algorithms?|programming|developer|computer science)\b", title))
        and not re.search(r"\b(?:senior|staff|principal|manager|team lead(?:er)?|director)\b", title)
        and not description_problem(duties)
        and bool(re.search(r"\b(?:develop|build|implement|test|design|maintain)\b[^.\n]{0,95}"
                           r"\b(?:software|algorithms?|code|python|programs?|firmware)\b", duties.casefold()))
        and not _FULL_TIME_OR_NO_PART_TIME.search(evidence)
        and not requires_prior_work_experience(job)
    )


def reviewable_student_feed_candidate(job: JobPosting) -> bool:
    """A missing schedule is not a bar, but a known full-time schedule is."""
    evidence = "\n".join((job.title, clean_job_text(job.description), clean_job_text(job.requirements)))
    return (explicit_computing_student_role(job)
            and not _FULL_TIME_OR_NO_PART_TIME.search(evidence.casefold())
            and not requires_prior_work_experience(job))


def meets_strict_student_feed(job: JobPosting, status: str) -> bool:
    return status == 'student_eligible' and reviewable_student_feed_candidate(job)


def assess_student_eligibility(resume: ResumeProfile, job: JobPosting) -> tuple[str, tuple[str, ...]]:
    """Reject demonstrated conflicts; unknown facts remain reviewable.

    Full-time and Graduate alone never establish ineligibility. A degree in a
    required qualifications list means an awarded degree unless the advert
    explicitly accepts ongoing studies or equivalent experience.
    """
    studying = candidate_is_studying(resume)
    problem = description_problem(job.description, job.requirements)
    if problem:
        return 'potentially_eligible', (problem + '; student eligibility cannot be verified.',)
    text = _normalize(clean_job_text(job.description) + '\n' + clean_job_text(job.requirements))
    title = _normalize(job.title)
    # Student references in company boilerplate are not candidate evidence.
    student_evidence = student_acceptance_evidence(text) or explicit_computing_student_role(job)
    student_role = student_evidence or bool(re.search(r'\b(?:student|intern|internship|internships|working student)\b', title))
    conflicts, doubts = [], []
    today = datetime.now(ZoneInfo('Asia/Jerusalem')).date()
    # Process both sources, preserving each source's heading scope. Description
    # starts outside qualifications; requirements excerpts start inside them.
    for source, initial in ((job.description, 'unknown'), (job.requirements, 'required')):
        mode = initial
        normalized = _normalize(clean_job_text(source))
        for clause in re.split(r'[\n;]|(?<!\d)\.|\.(?!\d)|\s+but\s+', normalized):
            clause = clause.strip(' -•\t')
            if not clause:
                continue
            if re.search(r'preferred qualifications|nice to have', clause):
                mode = 'preferred'
            elif re.match(r'(?:(?:minimum|basic|required)\s+)?(?:qualifications|requirements)\b', clause):
                mode = 'required'
            elif re.match(r'responsibilities|our commitment|who we are|benefits|about us', clause):
                mode = 'unknown'
            optional = (bool(re.search(PREFERRED, clause)) or mode == 'preferred'
                        or bool(re.search(r'\bno\b[^.;\n]{0,70}\brequired\b', clause)))
            hard = not optional and (mode == 'required' or bool(re.search(r'\b(?:must|required|minimum|at least)\b', clause)))
            academic_conflicts, academic_doubts = _academic_restrictions(
                clause, resume, job, hard=hard, optional=optional)
            conflicts.extend(academic_conflicts)
            doubts.extend(academic_doubts)
            remaining = _remaining_studies(clause, resume, today) if hard else None
            if remaining:
                rejected, reason = remaining
                (conflicts if rejected else doubts).append(reason)
            completed_semesters = _completed_semesters(clause, resume) if hard else None
            if completed_semesters:
                doubts.append(completed_semesters)
            if studying and not optional and re.search(STUDENT_EXCLUSION + r'|\bgraduates only\b|\bmust have graduated\b', clause):
                if student_evidence:
                    doubts.append('Conflicting student acceptance and graduation requirements; confirm eligibility.')
                else:
                    conflicts.append('Posting explicitly excludes current students or requires graduation.')
            if studying and re.search(DEGREE, clause) and hard:
                accepts_study = bool(re.search(STUDY, clause)) or bool(re.search(r'\b(?:remaining|left)\b', clause))
                alternative = bool(re.search(r'\bor\s+(?:\w+\s+){0,3}equivalent|equivalent experience', clause))
                completed = bool(re.search(r'\b(?:completed|awarded|earned|graduated|graduate[s]?)\b', clause))
                if not accepts_study and not alternative:
                    if completed or not student_role:
                        conflicts.append('Completed bachelor\'s degree required; candidate is still studying.')
                    else:
                        doubts.append('Degree requirement conflicts with student wording; confirm whether ongoing studies qualify.')
            years = re.search(r'\b(\d+)\s*(?:\+|-(?:\s*\d+))?\s+years?\b[^.;\n]{0,60}\bexperience\b', clause)
            if years and int(years[1]) >= 2 and hard:
                experience = _normalize(resume.experience)
                shown = re.search(r'\b(\d+)\+?\s+years?\b[^.;\n]{0,40}\b(?:professional|industry|industrial|software|development)\b', experience)
                professional = bool(re.search(r'\b(?:professional|industry|industrial|commercial|production)\b', clause))
                if professional and (not experience.strip() or (shown and int(shown[1]) < int(years[1]))):
                    conflicts.append(f'{years[1]} years of professional experience required; not demonstrated by the resume.')
                elif not shown:
                    doubts.append(f'{years[1]} years of experience required; duration is unverified.')
            if studying and hard and re.search(r'\b(?:40\s*hours?|five days|5 days)\b', clause) and not student_evidence:
                conflicts.append('Mandatory full-week availability conflicts with ongoing studies; no student flexibility stated.')
    if conflicts:
        return 'ineligible', tuple(dict.fromkeys(conflicts))
    if doubts:
        return 'potentially_eligible', tuple(dict.fromkeys(doubts))
    if student_role and text.strip():
        reasons = ['Posting accepts students or internships; no demonstrated prerequisite conflict.']
        if not re.search(r'\bpart[ -]time\b|\bflexib\w*\s+(?:working\s+)?hours\b', text):
            reasons.append('Student eligibility does not imply part-time work; confirm working hours and compatibility with studies.')
        return 'student_eligible', tuple(reasons)
    return 'potentially_eligible', ('Student eligibility or availability is not explicit; confirm with the employer.',)
