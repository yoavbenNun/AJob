"""CI partitions must be complementary and fail closed on missing inventory."""
from pathlib import Path

import pytest
import yaml

from scripts.ci_test_shard import BROWSER_HEAVY, SHARDS, partition


def test_complete_complement_and_new_files_default_to_core():
    paths = sorted(BROWSER_HEAVY) * 3 + ["tests/test_new.py", "nested/test_new.py"]
    heavy, core = [partition(paths, shard) for shard in SHARDS]
    assert all(left != right for left, right in zip(heavy, core))
    assert sum(heavy) == 3 * len(BROWSER_HEAVY)
    assert sum(core) == 2


def test_named_inventory_and_unknown_shard_fail_closed():
    with pytest.raises(pytest.UsageError, match="Missing expected CI test files"):
        partition(sorted(BROWSER_HEAVY)[:-1], "core")
    with pytest.raises(pytest.UsageError, match="explicit"):
        partition(sorted(BROWSER_HEAVY), "unknown")


def test_workflow_retains_gate_and_disposable_services():
    root = Path(__file__).resolve().parents[1]
    main = yaml.safe_load((root / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    reusable = yaml.safe_load((root / ".github/workflows/ci-test-shard.yml").read_text(encoding="utf-8"))
    jobs = main["jobs"]
    gate = jobs["test"]
    shard = reusable["jobs"]["run-shard"]
    trigger = reusable[True]["workflow_call"]  # PyYAML parses the YAML 1.1 'on' key as True.
    assert trigger["inputs"]["shard"] == {"required": True, "type": "string"}
    assert trigger["outputs"]["proof"]["value"] == "${{ jobs.run-shard.outputs.proof }}"
    assert reusable["permissions"] == main["permissions"] == {"contents": "read"}
    assert jobs["test_browser_heavy"] == {"uses": "./.github/workflows/ci-test-shard.yml", "with": {"shard": "browser-heavy"}}
    assert jobs["test_core"] == {"uses": "./.github/workflows/ci-test-shard.yml", "with": {"shard": "core"}}
    assert shard["services"]["postgres"]["env"] == {"POSTGRES_HOST_AUTH_METHOD": "trust"}
    assert shard["services"]["postgres"]["ports"] == ["127.0.0.1:5432:5432"]
    assert "sha256:" in shard["services"]["postgres"]["image"]
    assert shard["outputs"]["proof"] == "${{ steps.shard-pass.outputs.shard }}"
    pass_step = shard["steps"][-1]
    assert pass_step["id"] == "shard-pass"
    assert "if" not in pass_step and "continue-on-error" not in pass_step
    assert pass_step["env"] == {"AJOB_CI_SHARD": "${{ inputs.shard }}"}
    assert pass_step["run"] == "printf 'shard=%s\\n' \"$AJOB_CI_SHARD\" >> \"$GITHUB_OUTPUT\""
    test_step = shard["steps"][-2]
    assert 'python -m pytest -p scripts.ci_test_shard --ajob-ci-shard "$AJOB_CI_SHARD" --durations=30' in test_step["run"]
    assert "continue-on-error" not in test_step
    assert gate["needs"] == ["test_browser_heavy", "test_core"]
    assert gate["if"] == "${{ always() }}"
    assert gate["steps"][0]["env"] == {
        "HEAVY_RESULT": "${{ needs.test_browser_heavy.result }}",
        "CORE_RESULT": "${{ needs.test_core.result }}",
        "HEAVY_PROOF": "${{ needs.test_browser_heavy.outputs.proof }}",
        "CORE_PROOF": "${{ needs.test_core.outputs.proof }}",
    }
    assert gate["steps"][0]["run"].splitlines() == [
        'test "$HEAVY_RESULT" = success &&',
        'test "$CORE_RESULT" = success &&',
        'test "$HEAVY_PROOF" = browser-heavy &&',
        'test "$CORE_PROOF" = core',
    ]
    assert {"launcher", "container"} <= jobs.keys()
