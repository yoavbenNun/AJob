"""Exact provider labels are mapped only by a trusted caller (synthetic data)."""
from dataclasses import replace

import pytest

from scripts.stage0_benchmark import PROFILE
from test_alert_import_cli import NOW, envelope, invoke
from test_verified_alert_promotion import POSTING, storage  # noqa: F401

from src.notifications.verified_alert_worker import run_verified_alert_worker


HOSTS = {"Marvell": frozenset({"jobs.example.test"})}
ALIASES = {"Marvell Technology": "Marvell"}
DETAIL = replace(POSTING, company="Marvell", title="Student engineer")


def stage(tmp_path, company="Marvell Technology"):
    path = tmp_path / "alias.alerts.sqlite3"
    msg = envelope()
    msg["text"] = msg["text"].replace("Example Lab", company)
    result, summary = invoke(["--write", "--store", str(path)], msg)
    assert result == 0 and summary["accepted"] == 1
    return path


def run(path, store, verifier, **kwargs):
    return run_verified_alert_worker(path, store, PROFILE, verifier=verifier,
                                     employer_hosts=HOSTS, now=NOW, **kwargs)


def test_explicit_alias_preserves_original_evidence_and_canonical_record(tmp_path, storage):
    store, repo = storage
    path = stage(tmp_path)
    seen = []

    def verifier(hint):
        assert hint.company == "Marvell Technology"
        assert hint.requisition == "linkedin:1234567890"
        seen.append(hint.company)
        return DETAIL

    assert run(path, store, verifier, employer_aliases=ALIASES) == {"inserted": 1}
    row, = repo.list_all()
    assert row.company == "Marvell"
    assert row.job_url == DETAIL.canonical_job_url
    repo.update_status(row.id, "applied")
    original = repo.get_by_id(row.id)
    assert run(path, store, verifier, employer_aliases=ALIASES) == {"duplicate": 1}
    assert repo.list_all() == [original]
    assert len(seen) == 2
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()


@pytest.mark.parametrize("company,aliases", [
    ("Marvell Technology", None),
    ("Marvell technology", ALIASES),
    ("Marvell Technologies", ALIASES),
])
def test_no_implicit_alias_lookup(tmp_path, storage, company, aliases):
    store, repo = storage
    path = stage(tmp_path, company)
    assert run(path, store, lambda _: pytest.fail("Unconfigured label reached verifier"),
               employer_aliases=aliases) == {"unverified": 1}
    assert not repo.list_all()


@pytest.mark.parametrize("mapping", [
    {"Marvell Technology": "Unconfigured Company"},
    {"Marvell": "Marvell"},
    {"Marvell Technology ": "Marvell"},
    {"Marvell Technology": None},
    [("Marvell Technology", "Marvell")],
])
def test_rejects_invalid_alias_map_before_verification(tmp_path, storage, mapping):
    store, repo = storage
    path = stage(tmp_path)
    with pytest.raises(ValueError, match="alias|Aliases"):
        run(path, store, lambda _: pytest.fail("Invalid map reached verifier"),
            employer_aliases=mapping)
    assert not repo.list_all()


@pytest.mark.parametrize("detail,outcome", [
    (None, "unverified"),
    (replace(DETAIL, company="Marvell Technology"), "unverified"),
    (replace(DETAIL, company="Other"), "unverified"),
    (replace(DETAIL, title="Different role"), "unverified"),
    (replace(DETAIL, canonical_job_url="https://other.example.test/jobs/1"), "invalid"),
])
def test_alias_does_not_relax_official_verification(tmp_path, storage, detail, outcome):
    store, repo = storage
    assert run(stage(tmp_path), store, lambda _: detail,
               employer_aliases=ALIASES) == {outcome: 1}
    assert not repo.list_all()
    assert not store.execute("SELECT 1 FROM notification_outbox").fetchone()


def test_exact_canonical_company_path_still_works_without_aliases(tmp_path, storage):
    store, repo = storage
    assert run(stage(tmp_path, "Marvell"), store, lambda _: DETAIL) == {"inserted": 1}
    assert repo.list_all()[0].company == "Marvell"
