"""Pin the Test Suite shard timeout (#2182).

Without ``timeout-minutes`` a hung or lost hosted runner holds the required gate for
GitHub's 360-minute default. #2147 lost ~50 minutes this way. The cap must stay above the
slowest healthy shard (about 16 minutes) and well below the lost-runner hold.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-suite.yml"

#: Minutes. Healthy shards measured 9m25s-15m14s end to end on #2147 (run 47470066608).
SHARD_TIMEOUT_MINUTES = 25


def _jobs() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    jobs: dict[str, Any] = loaded["jobs"]
    return jobs


def test_shard_job_has_a_fail_fast_timeout() -> None:
    assert _jobs()["test"].get("timeout-minutes") == SHARD_TIMEOUT_MINUTES


def test_shard_timeout_leaves_headroom_over_a_healthy_shard() -> None:
    slowest_healthy_shard_minutes = 16
    assert SHARD_TIMEOUT_MINUTES >= slowest_healthy_shard_minutes + 5
    assert SHARD_TIMEOUT_MINUTES < 50
