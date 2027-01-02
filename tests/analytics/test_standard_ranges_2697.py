"""The standard one-way bands and the FX shock are YAML figures (ARCH-01, #2697)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.analysis_ranges import resolve_one_way_sensitivity_ranges
from analytics.core.sensitivity_runner import _default_parameters
from analytics.fx.fx_builder import compute_fx_risk_profile
from analytics.fx.fx_contracts import FXCurveOutput, FXStructuredBlock, FXVolumetry
from analytics.fx.fx_fetch import default_var_shock_fraction


def _config(ranges: Any = None) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {
        "capex": {"usd_total": 40.0e6},
        "opex": {"usd_per_year": 1.0e6},
        "project": {"capacity_factor": 0.2, "curtailment_pct": 0.0},
        "tariff": {"lkr_per_kwh": 20.0},
        "tax": {"corporate_tax_rate": 0.3},
        "Financing_Terms": {"tenor_years": 12},
    }
    if ranges is not None:
        cfg["analysis_ranges"] = {"one_way_sensitivity": ranges}
    return cfg


def _bands(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        p.variable_name: (
            (p.low_pct, p.high_pct)
            if p.low_value is None
            else (p.low_value, p.high_value)
        )
        for p in _default_parameters(cfg)
    }


def test_a_scenario_without_ranges_keeps_the_former_bands(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="analytics.analysis_ranges"):
        bands = _bands(_config())
    assert bands == {
        "capex.usd_total": (-10.0, 10.0),
        "opex.usd_per_year": (-15.0, 15.0),
        "project.capacity_factor": (-10.0, 10.0),
        "tariff.lkr_per_kwh": (-10.0, 10.0),
        "tax.corporate_tax_rate": (-20.0, 20.0),
        "Financing_Terms.tenor_years": (-20.0, 20.0),
        "project.curtailment_pct": (0.0, 0.13),
    }
    assert "capex.usd_total" in caplog.text


def test_two_projects_state_their_own_bands(caplog: pytest.LogCaptureFixture) -> None:
    solar = _config(
        {
            "bands_pct": {"capex.usd_total": [-5, 20]},
            "bands_absolute": {"project.curtailment_pct": [0.0, 0.3]},
        }
    )
    hydro = _config({"bands_pct": {"project.capacity_factor": [-25.0, 5.0]}})
    with caplog.at_level(logging.INFO, logger="analytics.analysis_ranges"):
        first = _bands(solar)
    assert first["capex.usd_total"] == (-5.0, 20.0)
    assert first["project.curtailment_pct"] == (0.0, 0.3)
    assert first["opex.usd_per_year"] == (-15.0, 15.0)
    assert "capex.usd_total" not in caplog.text and "opex.usd_per_year" in caplog.text
    second = _bands(hydro)
    assert second["project.capacity_factor"] == (-25.0, 5.0)
    assert second["capex.usd_total"] == (-10.0, 10.0)


def test_capital_cost_in_its_own_currency_follows_the_stated_band() -> None:
    cfg = _config({"bands_pct": {"capex.usd_total": [-3.0, 7.0]}})
    cfg["capex"] = {"input": {"amount": 9.0e9, "currency": "LKR"}}
    assert _bands(cfg)["capex.input.amount"] == (-3.0, 7.0)


@pytest.mark.parametrize(
    ("ranges", "message"),
    [
        ({"bands_pct": {"capex.total": [-1, 1]}}, "capex.total"),
        ({"bands": {}}, "bands"),
        ({"bands_pct": {"capex.usd_total": [5, 5]}}, "low < high"),
        ({"bands_pct": {"capex.usd_total": [True, 5]}}, "capex.usd_total"),
        ({"bands_pct": {"capex.usd_total": [float("nan"), 5]}}, "capex.usd_total"),
        ({"bands_pct": {"capex.usd_total": [-5, "5"]}}, "capex.usd_total"),
        ({"bands_absolute": {"project.curtailment_pct": [0, True]}}, "curtailment"),
        ({"bands_pct": [1, 2]}, "bands_pct"),
        ({"bands_pct": []}, "bands_pct"),
        ({"bands_absolute": False}, "bands_absolute"),
    ],
)
def test_bands_that_cannot_be_used_are_refused(ranges: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        resolve_one_way_sensitivity_ranges(_config(ranges))


def _profile(shock: Any) -> float:
    row = FXVolumetry(
        period=1, total_debt_lkr=0.0, total_debt_usd=50.0e6, revenue_lkr=9.0e9
    )
    block = FXStructuredBlock(volumetry=[row], revenue_currencies=["LKR"])
    curve = FXCurveOutput(years=[1], lkr_usd=[300.0])
    return float(
        compute_fx_risk_profile(
            fx_block=block, fx_curve=curve, var_shock_pct=shock
        ).var_95_usd_million
    )


def test_the_fx_shock_is_the_stated_one_or_the_shared_one(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="analytics.fx.fx_fetch"):
        shared = _profile(None)
    assert shared == pytest.approx(_profile(0.05)) and shared > 0
    assert _profile(0.10) == pytest.approx(2 * shared)
    assert "shared default 0.05" in caplog.text


@pytest.mark.parametrize(
    "value", [None, True, "0.05", 0, -0.1, float("inf"), float("nan")]
)
def test_a_shared_shock_that_cannot_be_used_is_refused(
    tmp_path: Path, value: Any
) -> None:
    path = tmp_path / "defaults.yaml"
    path.write_text(
        yaml.safe_dump({"defaults": {"fx_risk": {"var_shock_fraction": value}}})
    )
    with pytest.raises(ValueError, match="var_shock_fraction"):
        default_var_shock_fraction(path)
