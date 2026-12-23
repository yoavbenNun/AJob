"""Explicit trusted-adapter import command; dry-run unless --write is supplied."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

from src.notifications.alert_inbox import AlertInbox
from src.notifications.alert_intake import (
    intake_linkedin_creation_batch, intake_linkedin_daily_batch,
)

_MAX_BYTES = 160_000
_APP_ID = 0x414C5249  # ALRI: dedicated alert inbox, never a job database.
_ENVELOPE_FIELDS = {"version", "provider", "format", "received_at", "authentication", "text"}
_AUTH_FIELDS = {"dkim_domain", "dkim", "spf", "dmarc"}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _batch(payload: bytes, now: datetime):
    if len(payload) > _MAX_BYTES:
        raise ValueError("Envelope too large")
    value = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    if (not isinstance(value, dict) or set(value) != _ENVELOPE_FIELDS
            or type(value["version"]) is not int or value["version"] != 1
            or value["provider"] != "linkedin.com"
            or not isinstance(value["format"], str)
            or not isinstance(value["received_at"], str)
            or not isinstance(value["text"], str)):
        raise ValueError("Unsupported envelope")
    auth = value["authentication"]
    if (not isinstance(auth, dict) or set(auth) != _AUTH_FIELDS
            or auth != {"dkim_domain": "linkedin.com", "dkim": "pass",
                        "spf": "pass", "dmarc": "pass"}):
        raise ValueError("Authenticated provider metadata required")
    received = datetime.fromisoformat(value["received_at"])
    if received.utcoffset() is None:
        raise ValueError("Timezone required")
    parsers = {"creation_text": intake_linkedin_creation_batch,
               "daily_text": intake_linkedin_daily_batch}
    parser = parsers.get(value["format"])
    if parser is None:
        raise ValueError("Unsupported alert format")
    # The caller must independently verify these metadata. The CLI validates
    # their shape but cannot authenticate a mailbox or trust self-asserted headers.
    return parser(value["text"], authenticated_provider="linkedin.com",
                  received_at=received, now=now)


def _store(path: Path, batch) -> None:
    if not path.is_absolute() or not path.name.endswith(".alerts.sqlite3") or path.is_symlink():
        raise ValueError("Explicit dedicated absolute alert-store path required")
    if not path.parent.is_dir() or path.parent.resolve() != path.parent:
        raise ValueError("Existing dedicated directory required")
    created = False
    if not path.exists():
        # Reserve a new file exclusively; never truncate an existing database.
        with path.open("xb"):
            pass
        created = True
    if not path.is_file() or path.is_symlink():
        raise ValueError("Dedicated alert store required")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as connection:
        # Existing databases are never initialized or repurposed. Require our
        # own explicit marker plus exact table/column shape, no extra schema.
        inbox = AlertInbox(connection)
        if created:
            inbox.initialize()
            connection.execute(f"PRAGMA application_id={_APP_ID}")
            connection.commit()
        if connection.execute("PRAGMA application_id").fetchone()[0] != _APP_ID:
            raise ValueError("Not an initialized dedicated alert store")
        objects = set(connection.execute(
            "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        ).fetchall())
        if objects != {("table", "alert_leads"), ("table", "alert_blocks")}:
            raise ValueError("Unexpected alert store schema")
        columns = {
            "alert_leads": ["identity", "company", "requisition", "title", "url",
                            "location", "location_evidence", "received_at"],
            "alert_blocks": ["identity"],
        }
        for table, expected in columns.items():
            actual = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
            if actual != expected:
                raise ValueError("Unexpected alert store columns")
        inbox.ingest(batch)


def main(argv=None, *, stdin=None, stdout=None, now=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Explicit JSON file; otherwise stdin")
    parser.add_argument("--write", action="store_true", help="Opt in to isolated store writes")
    parser.add_argument("--store", type=Path, help="Absolute dedicated .alerts.sqlite3 path")
    args = parser.parse_args(argv)
    out = stdout if stdout is not None else sys.stdout
    source = stdin if stdin is not None else sys.stdin.buffer
    attempted = False
    try:
        if args.write and args.store is None:
            raise ValueError("Explicit store is required for writes")
        if args.input is None:
            payload = source.read(_MAX_BYTES + 1)
        else:
            with args.input.open("rb") as stream:
                payload = stream.read(_MAX_BYTES + 1)
        batch = _batch(payload, now if now is not None else datetime.now(timezone.utc))
        written = False
        if args.write and (batch.hints or batch.blocked_keys):
            attempted = True
            _store(args.store, batch)
            written = True
        print(json.dumps({"status": "ok", "accepted": len(batch.hints),
                          "blocked": len(batch.blocked_keys), "store_touched": written}), file=out)
        return 0
    except (ValueError, TypeError, OSError, sqlite3.Error, OverflowError):
        # Do not echo raw envelope, parser exception, file paths or private data.
        print(json.dumps({"status": "rejected", "store_touched": None if attempted else False}), file=out)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
