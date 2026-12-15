"""Bounded owner-only view preferences; no job content or credentials are stored."""

import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock

MANUAL_VIEWS = frozenset({"matches", "possible", "all"})
MAX_ENTRIES = 5000
_MAX_BYTES = 200_000
_ID = re.compile(r"[1-9][0-9]{0,17}", re.ASCII)


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate manual view key")
    return data


class ManualViews:
    """Single-service sidecar. Replace atomically, publish in-memory after disk commit."""

    def __init__(self, path):
        self._path = Path(path)
        self._entries = {}
        self._lock = Lock()
        self._healthy = True
        try:
            with self._path.open("rb") as source:
                raw = source.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise ValueError("Manual views file too large")
            values = json.loads(raw, object_pairs_hook=_object)
            if (not isinstance(values, dict) or len(values) > MAX_ENTRIES
                    or any(not _ID.fullmatch(k) or not isinstance(v, str) or v not in MANUAL_VIEWS
                           for k, v in values.items())):
                raise ValueError("Invalid manual views")
            self._entries = {int(k): v for k, v in values.items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            # Keep reads available; never replace potentially recoverable state.
            self._healthy = False

    @property
    def available(self):
        return self._healthy

    def snapshot(self):
        with self._lock:
            return self._entries.copy()

    def set(self, job_id, view):
        if not self._healthy:
            raise OSError("Manual view store unavailable")
        if not _ID.fullmatch(str(job_id)) or view not in (*MANUAL_VIEWS, "auto"):
            raise ValueError("Invalid manual view")
        with self._lock:
            if self._entries.get(job_id, "auto") == view:
                return
            updated = self._entries.copy()
            if view == "auto":
                updated.pop(job_id, None)
            else:
                updated[job_id] = view
            if len(updated) > MAX_ENTRIES:
                raise OverflowError("Manual view capacity reached")
            temp_path = None
            try:
                with NamedTemporaryFile(dir=self._path.parent, prefix=f".{self._path.name}.",
                                        suffix=".tmp", delete=False) as target:
                    temp_path = Path(target.name)
                    target.write(json.dumps(updated, separators=(",", ":"), sort_keys=True).encode("ascii"))
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temp_path, self._path)
                temp_path = None
                self._entries = updated
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
