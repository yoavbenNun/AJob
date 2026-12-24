"""Deterministic, complementary CI shards; never a test skip.

All runners collect the entire suite using the same normal pytest arguments.
All new files default to core. An absent named non-core file fails closed
instead of silently shrinking the known test inventory.
"""
import pytest


# Balanced against actual #119 hosted file timings: ~85s (+6s smoke),
# ~93s and ~91s, with every file retained.
BROWSER_HEAVY = frozenset({
    "tests/test_apple_detail.py",
    "tests/test_independent_mobile_audit.py",
})
BROWSER_DISCOVERY = frozenset({
    "tests/test_apple_discovery.py",
    "tests/test_google_discovery.py",
    "tests/test_mobile_workspace_browser.py",
    "tests/test_scan_reliability.py",
})
SHARDS = ("browser-heavy", "browser-discovery", "core")


def pytest_addoption(parser):
    parser.addoption("--ajob-ci-shard", choices=SHARDS, help="Run an exact CI partition")


def partition(paths, shard):
    if shard not in SHARDS:
        raise pytest.UsageError("AJob CI shard must be explicit and valid")
    if BROWSER_HEAVY & BROWSER_DISCOVERY:
        raise pytest.UsageError("Overlapping named file inventories in AJob CI")
    named = BROWSER_HEAVY | BROWSER_DISCOVERY
    missing = named.difference(paths)
    if missing:
        raise pytest.UsageError(f"Missing expected CI test files: {', '.join(sorted(missing))}")
    if shard == "browser-heavy":
        return [path in BROWSER_HEAVY for path in paths]
    if shard == "browser-discovery":
        return [path in BROWSER_DISCOVERY for path in paths]
    return [path not in named for path in paths]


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
