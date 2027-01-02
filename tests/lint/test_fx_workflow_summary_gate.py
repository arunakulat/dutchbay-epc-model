"""Pin fail-closed `== "success"` enforcement on `.github/workflows/fx-tests.yml` (W1-H5-M03)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
FX_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "fx-tests.yml"
REQUIRED_JOBS = ("fx-tests", "code-quality", "smoke-test")


def _check_step_script() -> str:
    workflow: dict[str, Any] = yaml.safe_load(FX_WORKFLOW.read_text(encoding="utf-8"))
    summary_job = workflow["jobs"]["test-summary"]
    assert summary_job["name"] == "FX Test Summary"
    assert summary_job["if"] == "always()"
    assert summary_job["needs"] == list(REQUIRED_JOBS)
    steps = [
        step
        for step in summary_job["steps"]
        if step.get("name") == "Check test results"
    ]
    assert len(steps) == 1
    script = str(steps[0]["run"])
    assert '== "success"' in script
    assert '== "failure"' not in script
    for job_id in REQUIRED_JOBS:
        assert f"${{{{ needs.{job_id}.result }}}}" in script
    return script


def _render_script(
    template: str, *, fx_tests: str, code_quality: str, smoke_test: str
) -> str:
    return (
        template.replace("${{ needs.fx-tests.result }}", fx_tests)
        .replace("${{ needs.code-quality.result }}", code_quality)
        .replace("${{ needs.smoke-test.result }}", smoke_test)
    )


def test_fx_test_summary_passes_when_all_upstream_jobs_succeed() -> None:
    """Positive control: FX Test Summary exits 0 when every upstream job is `success`."""
    script = _render_script(
        _check_step_script(),
        fx_tests="success",
        code_quality="success",
        smoke_test="success",
    )
    proc = subprocess.run(
        ["/bin/bash", "-eo", "pipefail", "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "All tests passed" in proc.stdout


@pytest.mark.parametrize("bad_status", ["failure", "cancelled", "skipped", ""])
@pytest.mark.parametrize("failing_job", REQUIRED_JOBS)
def test_fx_test_summary_fails_closed_on_any_non_success_upstream_job(
    failing_job: str, bad_status: str
) -> None:
    """W1-H5-M03: `cancelled`, `skipped`, `failure`, and empty statuses all exit non-zero."""
    statuses = {job_id: "success" for job_id in REQUIRED_JOBS}
    statuses[failing_job] = bad_status
    script = _render_script(
        _check_step_script(),
        fx_tests=statuses["fx-tests"],
        code_quality=statuses["code-quality"],
        smoke_test=statuses["smoke-test"],
    )
    proc = subprocess.run(
        ["/bin/bash", "-eo", "pipefail", "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "All tests passed" not in proc.stdout
