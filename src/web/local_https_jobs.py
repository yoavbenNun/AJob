"""Opt-in local desktop HTTPS client; no private notes or generic SQL API.

The separate job-only identity and RPC schema must be provisioned and reviewed
before this client can operate. It intentionally cannot use the older cloud
dashboard identity, which has session and note permissions.
"""
import os

from src.matching.stage_a_decisions import LABELS
from src.storage.data_api_repository import DataApiJobRepository, _job
from src.web.data_api_transport import DataApiClient


class LocalJobApiClient(DataApiClient):
    _api_schema = "ajob_local_api"
    _api_role = "ajob_local_api"
    _rpc_names = frozenset({"ajob_jobs", "ajob_job", "ajob_status", "ajob_preflight"})
    _preflight_version = 2


def _job_with_decision(row):
    job = _job(row)
    if job is None:
        return None
    try:
        pair = row["stage_a_classification"], row["stage_a_reason"]
        if pair != (None, None) and pair not in LABELS:
            raise ValueError
        job.stage_a_classification, job.stage_a_reason = pair
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("Invalid local job API decision response") from None
    return job


class LocalHttpsJobRepository(DataApiJobRepository):
    _map_job = staticmethod(_job_with_decision)

    @classmethod
    def from_env(cls):
        # Fail closed rather than silently falling back to another database.
        if any(os.getenv(key) for key in (
            "DATABASE_URL", "AJOB_DASHBOARD_DATABASE_URL", "PGPASSWORD",
            "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SECRET_KEY", "SUPABASE_JWT_SECRET",
        )):
            raise ValueError("Local HTTPS mode requires a job-only credential configuration")
        return cls(LocalJobApiClient.from_env())

    def representative_job_id(self):
        """Probe the authenticated job API without downloading the entire inbox."""
        rows = self.client.rpc("ajob_jobs", {"p_after_id": 0, "p_limit": 1})
        if not isinstance(rows, list) or len(rows) > 1:
            raise RuntimeError("Invalid dashboard API probe")
        if not rows:
            return None
        job = self._map_job(rows[0])
        if job is None:
            raise RuntimeError("Invalid dashboard API probe")
        return job.id

    def list_all(self):
        return sorted(super().list_all(), key=lambda j: (j.discovered_at, j.id), reverse=True)
