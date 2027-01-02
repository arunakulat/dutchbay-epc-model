"""Pin VERIFY-01-isolated lint modules that CI dedup must not collapse (WF-01 companion)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LINT_DIR = REPO_ROOT / "tests" / "lint"

# Modules that must stay separate files so failure messages stay attributable.
KEEP_SEPARATE_MODULES: tuple[str, ...] = (
    "test_gwtf_canonical_source.py",
    "test_security_gate_coverage.py",
    "test_nso_corpus_manifest_integrity.py",
    "test_pr_intake_policy.py",
    "test_pr_receipts_policy.py",
    "test_pr_review_pair_policy.py",
)

# Lower bounds on top-level test functions (dedup must not merge modules below these).
MIN_TEST_FUNCTIONS: dict[str, int] = {
    "test_gwtf_canonical_source.py": 35,
    "test_security_gate_coverage.py": 15,
}


def _test_function_count(module_name: str) -> int:
    path = LINT_DIR / module_name
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return sum(
        1
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    )


@pytest.mark.parametrize("module_name", KEEP_SEPARATE_MODULES)
def test_verify01_fence_module_exists_as_own_file(module_name: str) -> None:
    path = LINT_DIR / module_name
    assert path.is_file(), f"expected dedicated lint module {module_name}"


@pytest.mark.parametrize("module_name,min_count", sorted(MIN_TEST_FUNCTIONS.items()))
def test_verify01_fence_modules_retain_test_surface(
    module_name: str, min_count: int
) -> None:
    count = _test_function_count(module_name)
    assert count >= min_count, (
        f"{module_name} has {count} test_* functions; "
        f"merging/dedup must not drop below {min_count}"
    )
