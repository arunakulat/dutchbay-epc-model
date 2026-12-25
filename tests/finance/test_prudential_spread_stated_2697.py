"""The prudential discount rate uses the spread the scenario states (#2697 step 7)."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from finance.wacc_v14 import (
    build_wacc,
    build_wacc_build_up,
    compute_build_up_wacc,
    compute_wacc_from_config,
)

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"


def _wacc_blocks() -> Dict[str, Dict[str, Any]]:
    """The scenarios with a WACC block; the folder also holds files broken on purpose."""
    found: Dict[str, Dict[str, Any]] = {}
    for path in sorted(SCENARIOS.glob("*.yaml")):
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(loaded, dict) and loaded.get("wacc"):
            found[path.stem] = loaded
    return found


def _build_up(config: Dict[str, Any]) -> Dict[str, Any]:
    return compute_build_up_wacc(config, debt_to_value=0.6, cost_of_debt_pretax=0.08)


def test_every_committed_wacc_block_states_the_spread() -> None:
    blocks = _wacc_blocks()
    assert {name.split("_")[0] for name in blocks} >= {"dutchbay", "blue", "nso250"}
    for name, config in blocks.items():
        assert config["wacc"].get("prudential_spread_bps") is not None, name


@pytest.mark.parametrize("spread", [0, 40, 250])
@pytest.mark.parametrize(
    "name", ["dutchbay_lendercase_2025Q4", "blue_whale_wind_lot5b_2026"]
)
def test_the_build_up_rate_uses_the_stated_spread(name: str, spread: int) -> None:
    config = _wacc_blocks()[name]
    config["wacc"]["prudential_spread_bps"] = spread
    out = _build_up(config)
    assert out["wacc_prudential"] - out["wacc_nominal"] == pytest.approx(spread / 1e4)
    assert out["prudential_spread_bps"] == spread


@pytest.mark.parametrize("mode", ["fixed", "capm", "build_up"])
def test_a_block_without_the_spread_is_refused(mode: str) -> None:
    config: Dict[str, Any] = {
        "wacc": {"mode": mode, "discount_rate": 0.1, "cost_of_equity": 0.12}
    }
    if mode == "capm":
        config["wacc"] = {
            "mode": mode,
            "risk_free": 5.0,
            "market_premium": 6.0,
            "beta": 0.8,
            "gearing": 60.0,
            "cost_of_debt": 8.0,
            "tax_rate": 30.0,
        }
    compute = _build_up if mode == "build_up" else compute_wacc_from_config
    with pytest.raises(ValueError, match="wacc.prudential_spread_bps"):
        compute(config)


def test_the_builders_have_no_spread_of_their_own() -> None:
    for function in (build_wacc, build_wacc_build_up):
        spread = inspect.signature(function).parameters["prudential_spread_bps"]
        assert spread.default is inspect.Parameter.empty
