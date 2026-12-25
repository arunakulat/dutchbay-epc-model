"""The Monte Carlo command takes its trial count from its settings only (#2697)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from omegaconf import DictConfig, OmegaConf

import analytics.cli.cli_monte_carlo_hydra as cli
import analytics.mc.engine as engine_mod

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "conf" / "cli_monte_carlo.yaml"
PROJECTS = ["dutchbay_lendercase_2025Q4", "blue_whale_wind_lot5b_2026"]


def _settings(name: str, **changes: Any) -> DictConfig:
    own = OmegaConf.create(
        {
            "config": str(ROOT / "scenarios" / f"{name}.yaml"),
            "write_artifacts": False,
            **changes,
        }
    )
    merged = OmegaConf.merge(OmegaConf.load(SETTINGS), own)
    assert isinstance(merged, DictConfig)
    return merged


class _Asked(Exception):
    """Stops the command once it has asked for its trials."""


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize("override", [None, 7])
def test_the_count_is_the_one_in_the_settings(
    name: str, override: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []

    def _engine(**kwargs: Any) -> None:
        asked.append(kwargs["n_trials"])
        raise _Asked

    monkeypatch.setattr(engine_mod, "run_monte_carlo_analysis", _engine)
    monkeypatch.setattr(cli, "run_monte_carlo_analysis", _engine, raising=False)
    changes = {} if override is None else {"n_trials": override}
    with pytest.raises((_Asked, SystemExit)):
        cli.main.__wrapped__(_settings(name, **changes))
    assert asked == [override or _settings(name)["n_trials"]]


@pytest.mark.parametrize("missing", ["config", "n_trials"])
def test_a_missing_setting_is_named(
    missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main.__wrapped__(_settings(PROJECTS[0], **{missing: None}))
    answer = json.loads(capsys.readouterr().out)
    assert answer["status"] == "error"
    assert answer["error"] == f"Missing '{missing}' parameter"
