"""Deterministic, complementary CI shards; never a test skip.

Both runners collect the entire suite using the same normal pytest arguments.
All new files default to core. An absent named browser-heavy file fails closed
instead of silently shrinking the known test inventory.
"""
import pytest


# Balanced against measured #117 file timings: about 132 seconds versus 142.
BROWSER_HEAVY = frozenset({
    "tests/test_apple_detail.py",
    "tests/test_apple_discovery.py",
    "tests/test_google_discovery.py",
    "tests/test_independent_mobile_audit.py",
})
SHARDS = ("browser-heavy", "core")


def pytest_addoption(parser):
    parser.addoption("--ajob-ci-shard", choices=SHARDS, help="Run an exact CI partition")


def partition(paths, shard):
    if shard not in SHARDS:
        raise pytest.UsageError("AJob CI shard must be explicit and valid")
    missing = BROWSER_HEAVY.difference(paths)
    if missing:
        raise pytest.UsageError(f"Missing expected CI test files: {', '.join(sorted(missing))}")
    return [((path in BROWSER_HEAVY) == (shard == "browser-heavy")) for path in paths]


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    # Collect every test before choosing its runner; preserve collection order
    # and report deselection explicitly rather than converting it to skips.
    nodeids = [item.nodeid for item in items]
    if len(nodeids) != len(set(nodeids)):
        raise pytest.UsageError("Duplicate node IDs in AJob CI collection")
    paths = [item.path.relative_to(config.rootpath).as_posix() for item in items]
    mask = partition(paths, config.getoption("--ajob-ci-shard"))
    selected = [item for item, included in zip(items, mask) if included]
    deselected = [item for item, included in zip(items, mask) if not included]
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected
