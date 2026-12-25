"""The build workflows read their scenarios from a list (#2698, item 18)."""

from __future__ import annotations

import subprocess
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import scenario_runs

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
PROJECTS = ("blue_whale_wind_lot5b_2026", "mullikulam_2x50mw_mannar")


def test_no_build_workflow_names_a_scenario() -> None:
    for name in ("release-run.yml", "fx-tests.yml"):
        text = (WORKFLOWS / name).read_text("utf-8")
        assert "scenario_runs.py" in text
        for path in (ROOT / "scenarios").glob("*.yaml"):
            assert path.stem not in text, f"{name} names {path.stem}"


def test_the_smoke_list_covers_several_projects() -> None:
    assert {f"scenarios/{name}.yaml" for name in PROJECTS} <= set(
        scenario_runs.scenarios("fx_smoke")
    )


def test_the_smoke_run_evaluates_every_listed_scenario(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert scenario_runs.main(["fx-smoke"]) == 0
    shown = capsys.readouterr().out
    assert all(
        f"{item}: evaluated" in shown for item in scenario_runs.scenarios("fx_smoke")
    )


def test_the_smoke_run_fails_without_results(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "analytics.pipeline_v14_enhanced.run_v14_pipeline", lambda **_: {"kpis": {}}
    )
    with pytest.raises(SystemExit, match="no project IRR"):
        scenario_runs.main(["fx-smoke"])


def _config(tmp_path: Path, **lists: Any) -> Path:
    path = tmp_path / "runs.yaml"
    path.write_text(yaml.safe_dump(lists), "utf-8")
    return path


def test_a_release_gives_each_listed_scenario_its_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = [f"scenarios/{name}.yaml" for name in PROJECTS]
    config = _config(tmp_path, release_outputs=listed, fx_smoke=listed)
    monkeypatch.setattr(
        scenario_runs, "scenarios", partial(scenario_runs.scenarios, config=config)
    )
    commands: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run", lambda command, **_: commands.append(command)
    )
    assert scenario_runs.main(["release", "out"]) == 0
    assert scenario_runs.main(["names", "release_outputs"]) == 0
    assert capsys.readouterr().out.strip() == ", ".join(listed)
    for command, name in zip(commands, PROJECTS, strict=True):
        assert f"config=scenarios/{name}.yaml" in command
        assert f"export_dir=out/{name}" in command


@pytest.mark.parametrize(
    ("listed", "message"),
    [
        ([], "at least one"),
        (["scenarios/absent.yaml"], "not a file"),
        (["../README.md"], "not a file"),
        ([f"scenarios/{PROJECTS[0]}.yaml"] * 2, "twice"),
    ],
)
def test_a_wrong_list_is_refused(
    tmp_path: Path, listed: list[str], message: str
) -> None:
    config = _config(tmp_path, release_outputs=listed, fx_smoke=listed)
    with pytest.raises(SystemExit, match=message):
        scenario_runs.scenarios("release_outputs", config)


def test_a_wrong_command_or_config_is_refused(tmp_path: Path) -> None:
    assert scenario_runs.main([]) == 2
    with pytest.raises(SystemExit, match="unknown list"):
        scenario_runs.scenarios("other")
    with pytest.raises(SystemExit, match="exactly"):
        scenario_runs.scenarios("fx_smoke", _config(tmp_path, fx_smoke=["x"]))
