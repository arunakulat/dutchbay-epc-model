"""ARCH-01: the FX drift tolerance comes from the scenario or the shared settings file."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.fx.fx_fetch import (
    FX_SOURCE_DEFAULTS_PATH,
    FXRequestConfig,
    default_drift_tolerance_pct,
)

SCENARIOS_DIR = Path(__file__).resolve().parents[2] / "scenarios"


def _with_source() -> Dict[str, Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    for path in sorted(SCENARIOS_DIR.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:  # a multi-document example file, not a scenario
            continue
        fx = data.get("fx") if isinstance(data, dict) else None
        if isinstance(fx, dict) and isinstance(fx.get("source"), dict):
            found[path.stem] = data
    return found


WITH_SOURCE = _with_source()


def test_the_shared_value_is_unchanged_and_labelled() -> None:
    assert default_drift_tolerance_pct() == 5.0
    entry = yaml.safe_load(FX_SOURCE_DEFAULTS_PATH.read_text(encoding="utf-8"))
    assert entry["defaults"]["drift_tolerance_pct"]["source"].startswith("ASSUMPTION")


@pytest.mark.parametrize("name", sorted(WITH_SOURCE))
def test_every_scenario_uses_its_own_value_or_the_shared_one(name: str) -> None:
    scenario = copy.deepcopy(WITH_SOURCE[name])
    source = scenario["fx"]["source"]
    used = FXRequestConfig.from_scenario(scenario).drift_tolerance_pct
    declared = source.pop("drift_tolerance_pct", None)
    shared = FXRequestConfig.from_scenario(scenario).drift_tolerance_pct
    assert shared == default_drift_tolerance_pct()
    assert used == (shared if declared is None else declared)
    source["drift_tolerance_pct"] = 2.5
    assert FXRequestConfig.from_scenario(scenario).drift_tolerance_pct == 2.5


def test_the_scenarios_cover_more_than_one_project() -> None:
    assert len({name.split("_")[0] for name in WITH_SOURCE}) >= 2


@pytest.mark.parametrize("bad", ["5", True, float("nan"), -1.0])
def test_a_bad_scenario_value_is_refused(bad: Any) -> None:
    scenario = copy.deepcopy(next(iter(WITH_SOURCE.values())))
    scenario["fx"]["source"]["drift_tolerance_pct"] = bad
    with pytest.raises(ValueError, match="drift_tolerance_pct must be a finite"):
        FXRequestConfig.from_scenario(scenario)


@pytest.mark.parametrize(
    "text, message",
    [
        ("schema: other\n", "schema must be"),
        ("schema: dutchbay.fx.source_defaults.v1\n", "must give a value"),
        (
            "schema: dutchbay.fx.source_defaults.v1\n"
            "defaults: {drift_tolerance_pct: {value: 5.0}}\n",
            "must give a value and its source",
        ),
        (
            "schema: dutchbay.fx.source_defaults.v1\n"
            "defaults: {drift_tolerance_pct: {source: x}}\n",
            "must be a finite",
        ),
    ],
)
def test_a_missing_shared_value_is_refused(
    tmp_path: Path, text: str, message: str
) -> None:
    path = tmp_path / "defaults.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        default_drift_tolerance_pct(path)
