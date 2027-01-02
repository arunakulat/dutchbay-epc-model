"""Pin the Test Suite shard timeout (#2182).

Without ``timeout-minutes`` a hung or lost hosted runner holds the required gate for
GitHub's 360-minute default. #2147 lost ~50 minutes this way. Recent healthy shards
have taken almost 25 minutes (#2364), so the cap needs measured headroom while staying
below the previously observed 50-56-minute lost-runner hold.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.lint._test_suite_workflow import (
    TEST_SUITE_WORKFLOW_PATH,
    load_test_suite_workflow_mapping,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = TEST_SUITE_WORKFLOW_PATH

#: Minutes. Shard 3 completed in 24m46s on run 48664300619 (#2364).
SHARD_TIMEOUT_MINUTES = 35


def _jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = load_test_suite_workflow_mapping()["jobs"]
    return jobs


def test_shard_job_has_a_fail_fast_timeout() -> None:
    assert _jobs()["test"].get("timeout-minutes") == SHARD_TIMEOUT_MINUTES


def test_shard_timeout_leaves_headroom_over_a_healthy_shard() -> None:
    slowest_healthy_shard_minutes = 25  # 24m46s, rounded up.
    assert SHARD_TIMEOUT_MINUTES >= slowest_healthy_shard_minutes + 10
    assert SHARD_TIMEOUT_MINUTES < 50
