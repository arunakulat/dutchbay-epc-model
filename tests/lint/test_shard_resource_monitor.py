"""Guard the Test Suite shard resource monitor (#2183).

The monitor is telemetry: it must sample through the whole shard, report even when a
step failed, stay outside the coverage job's ``shard-*`` artifact pattern, and never
change the job's outcome.
"""

from __future__ import annotations

import csv
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from tests.lint._test_suite_workflow import (
    TEST_SUITE_WORKFLOW_PATH,
    load_test_suite_workflow_mapping,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = TEST_SUITE_WORKFLOW_PATH
SCRIPT = REPO_ROOT / "scripts" / "ci" / "shard_resource_monitor.sh"


def _steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = load_test_suite_workflow_mapping()["jobs"]["test"][
        "steps"
    ]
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


def _run_monitor(
    out: Path, env: dict[str, str] | None = None
) -> tuple[str, list[dict[str, str]]]:
    merged = {**os.environ, **(env or {})}
    started = subprocess.run(
        ["bash", str(SCRIPT), "start", str(out), "1"],
        capture_output=True,
        text=True,
        timeout=30,
        env=merged,
    )
    assert started.returncode == 0, started.stderr
    # A sampler that dies at spawn (nohup without a console on macOS) must be visible.
    assert "resource monitor started" in started.stdout, started.stdout
    time.sleep(2.5)
    report = subprocess.run(
        ["bash", str(SCRIPT), "report", str(out)],
        capture_output=True,
        text=True,
        timeout=30,
        env=merged,
    )
    assert report.returncode == 0, report.stderr
    assert "::notice title=Shard resources::samples=" in report.stdout
    with (out / "samples.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) >= 2
    summary = (out / "summary.txt").read_text(encoding="utf-8")
    assert summary.startswith("samples=")
    return summary, rows


def test_monitor_samples_reports_and_exits_zero(tmp_path: Path) -> None:
    """Runs on any host. Hosted shards are Linux, so memory must be measured there."""
    summary, rows = _run_monitor(tmp_path / "rm")
    for row in rows:
        assert row["mem_avail_mib"] == "NA" or int(row["mem_avail_mib"]) > 0
    if sys.platform.startswith("linux"):
        assert all(int(row["mem_avail_mib"]) > 0 for row in rows)
        assert "min_mem_avail_mib=NA" not in summary


def test_unreadable_fields_are_na_not_zero(tmp_path: Path) -> None:
    """A host without /proc (macOS) reports NA, never a 0 that reads as exhaustion."""
    empty_proc = tmp_path / "no-proc"
    empty_proc.mkdir()
    summary, rows = _run_monitor(
        tmp_path / "rm", {"SHARD_MONITOR_PROC": str(empty_proc)}
    )
    assert all(row["mem_avail_mib"] == "NA" for row in rows)
    assert all(row["load1"] == "NA" for row in rows)
    for field in (
        "peak_mem_used_mib",
        "min_mem_avail_mib",
        "peak_swap_used_mib",
        "peak_load1",
    ):
        assert f"{field}=NA" in summary, field


def test_report_without_a_running_sampler_still_exits_zero(tmp_path: Path) -> None:
    report = subprocess.run(
        ["bash", str(SCRIPT), "report", str(tmp_path / "never-started")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert report.returncode == 0, report.stderr
