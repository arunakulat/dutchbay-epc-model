"""The tests make PDFs with the font library that the product image uses (#2041)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.lint._test_suite_workflow import load_test_suite_workflow_mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "scripts/ci/install_pdf_font_library.sh"
PACKAGE = "libharfbuzz-subset0"


def test_the_image_and_the_script_name_the_same_package() -> None:
    assert f"{PACKAGE} \\\n" in (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    script = (REPO_ROOT / SCRIPT).read_text(encoding="utf-8")
    assert f"\nPACKAGE={PACKAGE}\n" in script


@pytest.mark.parametrize(
    "workflow, job",
    [
        ("test-suite.yml", "test"),
        ("test-suite.yml", "report-qualification"),
        ("quick-tests.yml", "quick"),
    ],
)
def test_a_job_that_runs_pdf_tests_installs_it_before_pytest(
    workflow: str, job: str
) -> None:
    if workflow == "test-suite.yml":
        jobs = load_test_suite_workflow_mapping()["jobs"]
    else:
        jobs = yaml.safe_load(
            (REPO_ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")
        )["jobs"]
    runs = [step.get("run", "") for step in jobs[job]["steps"]]
    installs = [i for i, run in enumerate(runs) if SCRIPT in run]
    tests = [i for i, run in enumerate(runs) if "python -m pytest" in run]
    assert installs and tests and installs[0] < tests[0]


def _run_with(tmp_path: Path, **tools: str) -> subprocess.CompletedProcess[str]:
    for name, body in {"sudo": 'exec "$@"', **tools}.items():
        tool = tmp_path / name
        tool.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        tool.chmod(0o755)
    return subprocess.run(
        ["bash", str(REPO_ROOT / SCRIPT)],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_mirror_that_is_down_warns_and_does_not_fail(tmp_path: Path) -> None:
    done = _run_with(tmp_path, ldconfig="exit 0", **{"apt-get": "exit 100"})
    assert done.returncode == 0
    assert "::warning::" in done.stdout


def test_nothing_is_downloaded_when_it_is_already_there(tmp_path: Path) -> None:
    done = _run_with(
        tmp_path,
        ldconfig="echo 'libharfbuzz-subset.so.0 => /lib/x'",
        **{"apt-get": "echo called; exit 1"},
    )
    assert done.returncode == 0
    assert "already installed" in done.stdout and "called" not in done.stdout
