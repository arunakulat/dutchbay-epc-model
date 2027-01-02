"""Shared lint-scoped fixtures (WF-01 test-suite workflow cache)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.lint._test_suite_workflow import (
    load_test_suite_workflow_mapping,
    load_test_suite_workflow_text,
)


@pytest.fixture(scope="session")
def cached_test_suite_workflow_text() -> str:
    return load_test_suite_workflow_text()


@pytest.fixture(scope="session")
def cached_test_suite_workflow_mapping() -> dict[str, Any]:
    return load_test_suite_workflow_mapping()
