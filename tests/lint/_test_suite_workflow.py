"""Session-amortized load of `.github/workflows/test-suite.yml` for lint tests (WF-01)."""

from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_SUITE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-suite.yml"


@lru_cache(maxsize=1)
def load_test_suite_workflow_text() -> str:
    """Return the workflow file body (one disk read per pytest worker process)."""
    return TEST_SUITE_WORKFLOW_PATH.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def load_test_suite_workflow_mapping() -> dict[str, Any]:
    """Return the parsed workflow mapping (one YAML parse per worker process)."""
    loaded: dict[str, Any] = yaml.safe_load(load_test_suite_workflow_text())
    return loaded


def copy_test_suite_workflow_mapping() -> dict[str, Any]:
    """Deep copy for tests that mutate the workflow in memory."""
    return copy.deepcopy(load_test_suite_workflow_mapping())
