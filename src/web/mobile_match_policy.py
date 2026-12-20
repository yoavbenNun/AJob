"""Private mobile matching verdicts, scoped to one in-memory startup profile."""
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from threading import Lock

from src.matching.eligibility import reviewable_student_feed_candidate
from src.matching.resume_matcher import match_resume_to_job
from src.matching.stage_a_decisions import enabled, stored

@dataclass(frozen=True, slots=True)
class Verdict:
    score: int | None = None
    strict: bool = False
    possible: bool = False


class MobileMatchPolicy:
    """Bounded digest-key LRU, no persisted text/keys/results or shared profiles."""
    def __init__(self, profile, *, capacity=2048):
        self._profile = profile
        self._capacity = max(0, min(capacity, 2048))
        self._verdicts = OrderedDict()
        self._lock = Lock()

    def verdict(self, job):
        if enabled():
            classification, _ = stored(job)
            if job.status != "new":
                return Verdict()
            return Verdict(None, classification == "relevant", classification == "possible")
        if self._profile is None or not job.is_relevant:
            return Verdict()
        fields = (job.title, job.location, job.description, job.requirements)
        if not self._capacity or sum(map(len, fields)) > 131_072:
            return self._calculate(job)
        digest = sha256()
        for field in fields:
            value = field.encode("utf-8", errors="surrogatepass")
            digest.update(len(value).to_bytes(4, "big"))
            digest.update(value)
        key = (date.today(), digest.digest())
        with self._lock:
            if key in self._verdicts:
                self._verdicts.move_to_end(key)
                return self._verdicts[key]
            verdict = self._calculate(job)
            self._verdicts[key] = verdict
            if len(self._verdicts) > self._capacity:
                self._verdicts.popitem(last=False)
            return verdict

    def _calculate(self, job):
        if not reviewable_student_feed_candidate(job):
            return Verdict()
        result = match_resume_to_job(self._profile, job)
        strict = result.eligible and result.eligibility_status == "student_eligible"
        possible = result.eligible and result.eligibility_status == "potentially_eligible"
        return Verdict(result.score if strict or possible else None, strict, possible)
