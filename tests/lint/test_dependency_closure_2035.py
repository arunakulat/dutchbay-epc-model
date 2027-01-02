"""Hostile resolver-report controls for CVE-2026-134019 (#2035)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "dependency_closure_2035", ROOT / "scripts/ci/check_dependency_closure.py"
)
assert SPEC is not None and SPEC.loader is not None
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)


def report() -> dict[str, Any]:
    return {
        "version": "1",
        "install": [
            {
                "metadata": {
                    "name": name,
                    "version": "2.6.19" if name == "py-wake" else "1.0",
                }
            }
            for name in sorted(guard.REQUIRED)
        ],
    }


def test_safe_resolved_population() -> None:
    assert guard.validate_report(report())["py-wake"] == "2.6.19"


def test_transitive_tables_reintroduction_is_rejected() -> None:
    data = report()
    data["install"].extend(
        [
            {
                "requested": True,
                "metadata": {
                    "name": "new-extra-dependency",
                    "version": "1.0",
                    "requires_dist": ["tables"],
                },
            },
            {"requested": False, "metadata": {"name": "Tables", "version": "3.11.1"}},
        ]
    )
    with pytest.raises(ValueError, match="resolved dependency closure contains tables"):
        guard.validate_report(data)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"version": "2", "install": []},
        {"version": "1", "install": []},
        {"version": "1", "install": [{}]},
    ],
)
def test_incomplete_reports_fail_closed(bad: Any) -> None:
    with pytest.raises(ValueError):
        guard.validate_report(bad)


def test_missing_scientific_package_is_rejected() -> None:
    data = report()
    data["install"] = [i for i in data["install"] if i["metadata"]["name"] != "h5py"]
    with pytest.raises(ValueError, match="missing required"):
        guard.validate_report(data)


def test_duplicate_identity_is_rejected() -> None:
    data = report()
    data["install"].append({"metadata": {"name": "Py_Wake", "version": "2.6.19"}})
    with pytest.raises(ValueError, match="duplicate"):
        guard.validate_report(data)


def test_unqualified_pywake_is_rejected() -> None:
    data = report()
    next(i for i in data["install"] if i["metadata"]["name"] == "py-wake")["metadata"][
        "version"
    ] = "2.6.20"
    with pytest.raises(ValueError, match="unqualified"):
        guard.validate_report(data)


def test_required_security_job_invokes_closure_guard() -> None:
    from tests.lint._test_suite_workflow import load_test_suite_workflow_mapping

    workflow = load_test_suite_workflow_mapping()
    steps = workflow["jobs"]["security"]["steps"]
    matches = [
        s
        for s in steps
        if s.get("run") == "python scripts/ci/check_dependency_closure.py"
    ]
    assert len(matches) == 1
    assert not any(
        key in matches[0]
        for key in ("if", "continue-on-error", "env", "shell", "working-directory")
    )
    assert steps.index(matches[0]) < next(
        i for i, s in enumerate(steps) if s.get("run") == "make security"
    )
