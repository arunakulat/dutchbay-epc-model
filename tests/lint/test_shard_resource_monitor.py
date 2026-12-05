"""Guard the Test Suite shard resource monitor (#2183).

The monitor is telemetry: it must sample through the whole shard, report even when a
step failed, stay outside the coverage job's ``shard-*`` artifact pattern, and never
change the job's outcome.
"""

from __future__ import annotations

import csv
import subprocess
import time
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-suite.yml"
SCRIPT = REPO_ROOT / "scripts" / "ci" / "shard_resource_monitor.sh"


def _steps() -> list[dict[str, Any]]:
    loaded: dict[str, Any] = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = loaded["jobs"]["test"]["steps"]
    return steps


def _index(name: str) -> int:
    names = [step.get("name") for step in _steps()]
    assert names.count(name) == 1, f"expected one step {name!r}"
    return names.index(name)


def test_monitor_starts_before_install_and_reports_after_the_shard() -> None:
    start = _index("Start resource monitor")
    install = _index("Install dependencies")
    run = next(
        i
        for i, step in enumerate(_steps())
        if str(step.get("name", "")).startswith("Run test shard")
    )
    report = _index("Report shard resources")
    upload = _index("Upload shard resource samples")
    assert start < install < run < report < upload


def test_report_and_upload_run_even_when_the_shard_failed() -> None:
    for name in ("Report shard resources", "Upload shard resource samples"):
        condition = str(_steps()[_index(name)].get("if", ""))
        assert condition.startswith("always()"), name


def test_samples_artifact_stays_outside_the_coverage_download_pattern() -> None:
    upload = _steps()[_index("Upload shard resource samples")]
    name = str(upload["with"]["name"])
    assert name.startswith("resources-")
    assert not name.startswith("shard-")


def test_no_monitor_step_can_fail_or_be_ignored_silently() -> None:
    for name in ("Start resource monitor", "Report shard resources"):
        step = _steps()[_index(name)]
        assert "continue-on-error" not in step, name


def test_monitor_samples_reports_and_exits_zero(tmp_path: Path) -> None:
    out = tmp_path / "rm"
    started = subprocess.run(
        ["bash", str(SCRIPT), "start", str(out), "1"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert started.returncode == 0, started.stderr
    time.sleep(2.5)
    report = subprocess.run(
        ["bash", str(SCRIPT), "report", str(out)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert report.returncode == 0, report.stderr
    assert "::notice title=Shard resources::samples=" in report.stdout
    with (out / "samples.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) >= 2
    assert all(int(row["mem_avail_mib"]) > 0 for row in rows)
    assert (out / "summary.txt").read_text(encoding="utf-8").startswith("samples=")


def test_report_without_a_running_sampler_still_exits_zero(tmp_path: Path) -> None:
    report = subprocess.run(
        ["bash", str(SCRIPT), "report", str(tmp_path / "never-started")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert report.returncode == 0, report.stderr
