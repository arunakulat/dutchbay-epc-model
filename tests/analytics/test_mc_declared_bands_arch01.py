"""ARCH-01: a Monte Carlo band comes from the scenario; a missing end is refused."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.mc.engine import MonteCarloConfigError, MonteCarloEngine

SCENARIOS_DIR = Path(__file__).resolve().parents[2] / "scenarios"


def _with_bands() -> Dict[str, Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    for path in sorted(SCENARIOS_DIR.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:  # a multi-document example file, not a scenario
            continue
        mc = data.get("monte_carlo") if isinstance(data, dict) else None
        if isinstance(mc, dict) and isinstance(mc.get("parameters"), list):
            found[path.stem] = data
    return found


WITH_BANDS = _with_bands()


def _extract(config: Dict[str, Any]) -> Any:
    return MonteCarloEngine._extract_param_definitions(config)


@pytest.mark.parametrize("name", sorted(WITH_BANDS))
def test_every_committed_band_is_declared_and_used_as_written(name: str) -> None:
    config = WITH_BANDS[name]
    names, bounds, kinds = _extract(config)[:3]
    declared = {str(p["name"]): p for p in config["monte_carlo"]["parameters"]}
    assert len(names) == len(declared)
    for key, (low, high), kind in zip(names, bounds, kinds, strict=True):
        if kind == "fx_calibrated":  # the calibration sets this band, not the author
            continue
        entry = declared[key]
        assert low == float(entry.get("low", entry.get("min")))
        assert high == float(entry.get("high", entry.get("max")))


def test_the_scenarios_cover_more_than_one_project() -> None:
    assert len({name.split("_")[0] for name in WITH_BANDS}) >= 2


@pytest.mark.parametrize("keys", [("low", "min"), ("high", "max")])
@pytest.mark.parametrize("name", ["dutchbay_lendercase_2025Q4", "nso250_ltl_unit_base"])
def test_a_missing_or_bad_end_is_refused(name: str, keys: tuple[str, str]) -> None:
    config = copy.deepcopy(WITH_BANDS[name])
    entry = next(
        p
        for p in config["monte_carlo"]["parameters"]
        if p.get("distribution") != "fx_calibrated"
    )
    for key in keys:
        entry.pop(key, None)
    with pytest.raises(MonteCarloConfigError, match=f"declare '{keys[0]}'"):
        _extract(config)
    for bad in ("wide", True, float("inf")):
        entry[keys[0]] = bad
        with pytest.raises(MonteCarloConfigError, match="must be a finite number"):
            _extract(config)
