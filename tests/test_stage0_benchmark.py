"""Offline replay: fixtures and a synthetic profile only."""
import json
from pathlib import Path

import pytest

from scripts.stage0_benchmark import DEFAULT, evaluate, load_snapshot, rate


def test_public_snapshot_keeps_real_provenance_and_label_mix():
    _, rows = load_snapshot()
    assert 60 <= len(rows) <= 100
    assert {row["label"] for row in rows} == {"suitable", "borderline", "unsuitable"}
    assert len({row["company"] for row in rows}) >= 5
    assert all(row["evidence"] in {"public_listing_metadata", "public_posting_summary"} for row in rows)


def test_offline_baseline_matches_snapshot():
    baseline = DEFAULT.with_name("stage0_baseline.json")
    assert evaluate(*load_snapshot()) == json.loads(baseline.read_text(encoding="utf-8"))


def test_snapshot_rejects_duplicates(tmp_path):
    snapshot = json.loads(DEFAULT.read_text(encoding="utf-8"))
    snapshot["postings"].append(snapshot["postings"][0])
    path = tmp_path / "duplicate.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    with pytest.raises(ValueError, match="unique HTTPS"):
        load_snapshot(path)


def test_empty_denominator_is_unavailable_not_zero():
    assert rate(0, 0) == {"numerator": 0, "denominator": 0, "value": None}
    assert rate(0, 5)["value"] == 0
