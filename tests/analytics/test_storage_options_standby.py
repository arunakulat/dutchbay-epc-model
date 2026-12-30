"""Standby electricity of a battery declared in a scenario's ``storage_options`` block.

``storage_options.technology.battery.standby`` is optional. When it is declared, the battery
pays for the power its idle converter and its cooling and controls draw; when it is absent,
every figure is what it was before the key existed. Expected values are worked by hand from
the block's own numbers, not read back from the code under test.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides, evaluated_scenario_config
from analytics.pipeline_v14_enhanced import PipelineValidationError
from analytics.site_analysis_blocks import resolve_site_analysis_block
from analytics.storage_headline import (
    APPLIED_KEY,
    HEADLINE_KEY,
    apply_headline_storage_option,
)
from analytics.wind import wind_bess_options as wbo
from analytics.wind import wind_bess_options_runner as runner
from finance.cashflow_v14 import build_annual_rows

REPO = Path(__file__).resolve().parents[2]
WIND_REL = "scenarios/blue_whale_wind_lot5b_2026.yaml"
#: Every committed scenario that carries a battery option in its headline KPIs.
HEADLINE_SCENARIOS = sorted(
    str(path.relative_to(REPO))
    for path in (REPO / "scenarios").glob("*.yaml")
    if HEADLINE_KEY
    in ((yaml.safe_load(path.read_text("utf-8")) or {}).get("storage_options") or {})
)
#: Round numbers chosen for hand arithmetic, not plant data.
STANDBY: Dict[str, Any] = {
    "converter_no_load_loss_fraction": 0.01,
    "auxiliary_load_kw_per_dc_mwh": 2.0,
    "hours_per_year": 8000.0,
    "tariff_lkr_per_kwh": 30.0,
}


def _load(rel: str) -> Dict[str, Any]:
    data: Dict[str, Any] = yaml.safe_load((REPO / rel).read_text(encoding="utf-8"))
    return data


def _with_standby(rel: str, **changes: Any) -> Dict[str, Any]:
    scenario = _load(rel)
    block = {k: v for k, v in (STANDBY | changes).items() if v is not None}
    scenario["storage_options"]["technology"]["battery"]["standby"] = block
    return scenario


def _headline_kwh(scenario: Dict[str, Any]) -> float:
    """Yearly standby energy of the headline option, worked from the block's numbers."""
    block = scenario["storage_options"]
    option = next(
        o for o in block["sizes"]["options"] if o["id"] == block[HEADLINE_KEY]
    )
    battery = block["technology"]["battery"]
    converter_kw = 0.01 * option["power_mw"] * 1000.0
    auxiliary_kw = 2.0 * option["energy_mwh"] * battery["dc_per_nominal"]
    return float((converter_kw + auxiliary_kw) * 8000.0)


def _rows(scenario: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The engine's yearly rows for the scenario as the gateway evaluates it."""
    rows: List[Dict[str, Any]] = build_annual_rows(evaluated_scenario_config(scenario))
    return rows


def test_several_scenarios_are_covered() -> None:
    assert len(HEADLINE_SCENARIOS) >= 4


@pytest.mark.parametrize("rel", HEADLINE_SCENARIOS)
def test_headline_battery_pays_for_its_standby_power(rel: str) -> None:
    declared = _with_standby(rel)
    want_lkr = _headline_kwh(declared) * 30.0
    with_load = evaluate_with_overrides(raw_config=declared, overrides={})
    without = evaluate_with_overrides(raw_config=_load(rel), overrides={})
    rows, base_rows = _rows(declared), _rows(_load(rel))
    operating = [r for r in rows if r["revenue_lkr"] > 0.0]
    assert operating
    for row in operating:
        assert row["bess_standby_cost_lkr"] == pytest.approx(want_lkr, rel=1e-12)
    for row, base in zip(rows, base_rows, strict=True):
        assert base["bess_standby_cost_lkr"] == 0.0
        assert base["ebitda_lkr"] - row["ebitda_lkr"] == pytest.approx(
            row["bess_standby_cost_lkr"], rel=1e-6
        )
    assert with_load["project_npv"] < without["project_npv"]
    applied = apply_headline_storage_option(declared)["storage_options"][APPLIED_KEY]
    assert applied["standby_kwh_per_year"] == pytest.approx(
        _headline_kwh(declared), rel=1e-12
    )


def test_a_zero_load_and_an_absent_block_give_identical_kpis() -> None:
    zero = _with_standby(
        WIND_REL, converter_no_load_loss_fraction=0.0, auxiliary_load_kw_per_dc_mwh=0.0
    )
    got = evaluate_with_overrides(raw_config=zero, overrides={})
    want = evaluate_with_overrides(raw_config=_load(WIND_REL), overrides={})
    for key in ("project_npv", "project_irr", "equity_npv", "equity_irr", "min_dscr"):
        assert got[key] == want[key], key
    record = apply_headline_storage_option(_load(WIND_REL))["storage_options"][
        APPLIED_KEY
    ]
    assert "standby_kwh_per_year" not in record


def test_the_scenario_tariff_prices_the_load_year_by_year() -> None:
    scenario = _with_standby(
        WIND_REL, tariff_lkr_per_kwh=None, tariff_from_scenario_tariff=True
    )
    kwh = _headline_kwh(scenario)
    costs = [
        r["bess_standby_cost_lkr"] / kwh
        for r in _rows(scenario)
        if r["revenue_lkr"] > 0.0
    ]
    # The first year is the scenario's own tariff with its O&M part indexed to operation,
    # so the price per kWh is at least the stated tariff and rises with the index.
    assert costs[0] >= scenario["tariff"]["lkr_per_kwh"]
    assert costs[-1] > costs[0]


@pytest.mark.parametrize("operation", ["held", "cycled"])
def test_pretax_view_charges_the_load_every_year(operation: str) -> None:
    load = wbo.StandbyLoad.from_block(STANDBY, power_mw=1.0, dc_mwh=5.0)
    # (0.01 x 1,000 kW + 2 kW/MWh x 5 MWh) x 8,000 h = 160,000 kWh; x 30 / 100 = $48,000.
    assert load.energy_kwh_per_year == pytest.approx(160_000.0)
    moved = 0.0 if operation == "held" else 100.0
    kwargs: Dict[str, Any] = {
        "energy_mwh": 4.0,
        "usd_per_kwh": 100.0,
        "om_usd_per_dc_kwh_year": 2.0,
        "dc_per_nominal": 1.25,
        "delivered_mwh": moved,
        "charged_mwh": moved,
        "peak_rate": wbo.PeakRate(50.0, 0.0),
        "wind_rate": wbo.PeakRate(20.0, 0.0),
        "contract_years": 1,
        "term_years": 2,
        "lkr_per_usd": 100.0,
        "index_rate": 0.0,
        "pre_operation_years": 0,
        "opex_escalation": 0.0,
        "capex_price_factor": 1.0,
        "construction_years": 1,
        "discount_rate": 0.10,
    }
    base = wbo.battery_pretax(**kwargs)
    out = wbo.battery_pretax(**kwargs, standby=load)
    assert base["npv_usd"] is not None and out["npv_usd"] is not None
    assert base["npv_usd"] - out["npv_usd"] == pytest.approx(
        48_000.0 / 1.1 + 48_000.0 / 1.1**2
    )
    # At the wind tariff instead: 160,000 kWh x 20 / 100 = $32,000 a year.
    own = {k: v for k, v in STANDBY.items() if k != "tariff_lkr_per_kwh"}
    at_wind = wbo.battery_pretax(
        **kwargs,
        standby=wbo.StandbyLoad.from_block(
            own | {"tariff_from_scenario_tariff": True}, power_mw=1.0, dc_mwh=5.0
        ),
    )
    assert at_wind["npv_usd"] is not None
    assert base["npv_usd"] - at_wind["npv_usd"] == pytest.approx(
        32_000.0 / 1.1 + 32_000.0 / 1.1**2
    )


def _profile(cfg: Any, scenario: Any) -> Dict[str, Any]:
    """A steady wind over two weeks: enough to charge and discharge every day."""
    stamps = [f"202601{d + 1:02d}{h:02d}" for d in range(14) for h in range(24)]
    return {
        "stamps": stamps,
        "poi_mw": [5.0] * len(stamps),
        "window_wind_mwh": 7000.0,
        "checks": {},
    }


def test_the_options_analysis_charges_every_battery_and_not_the_wind_case() -> None:
    method: Dict[str, Any] = _load("conf/wind_bess_options.yaml")["method"]
    method["monte_carlo"] = method["monte_carlo"] | {"n_trials": 4, "rte_grid": [0.85]}
    runs = {}
    for name, scenario in (
        ("base", _load(WIND_REL)),
        ("load", _with_standby(WIND_REL)),
    ):
        block = scenario["storage_options"]
        block["sizes"]["options"] = [
            o
            for o in block["sizes"]["options"]
            if o["id"] in ("held_0_5_0_5", "cycled_0_5_2")
        ]
        runs[name] = runner.run_wind_bess_options_for_scenario(
            scenario, method, scenario_label=WIND_REL, profile_builder=_profile
        )
    assert runs["base"]["wind_only"] == runs["load"]["wind_only"]

    def value(run: Dict[str, Any], option: str) -> float:
        reading = run["options"][option]["readings"]["B"]
        return float(
            reading["bases"]["whole_wind_peak_rate"]["delta_project_npv_vs_wind_only"]
        )

    for option in ("held_0_5_0_5", "cycled_0_5_2"):
        assert value(runs["load"], option) < value(runs["base"], option), option
        assert (
            runs["load"]["options"][option]["readings"]["B"][
                "battery_pretax_base_basis"
            ]["year1_net_usd"]
            < runs["base"]["options"][option]["readings"]["B"][
                "battery_pretax_base_basis"
            ]["year1_net_usd"]
        ), option
    firming = {
        k: r["down_ramp_illustrative"]["firming_unit_base_basis"]
        for k, r in runs.items()
    }
    for unit, row in firming["load"].items():
        assert (
            row["kpis"]["project_npv"] < firming["base"][unit]["kpis"]["project_npv"]
        ), unit
    # The headline KPIs and the options analysis agree on the same battery.
    headline = evaluate_with_overrides(raw_config=_with_standby(WIND_REL), overrides={})
    held = runs["load"]["options"]["held_0_5_0_5"]["readings"]["B"]["bases"]
    assert headline["project_npv"] == pytest.approx(
        held["whole_wind_peak_rate"]["project_npv"], rel=1e-12
    )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"hours_per_year": None}, "hours_per_year"),
        ({"hours_per_year": 9000.0}, "hours_per_year"),
        ({"converter_no_load_loss_fraction": 1.0}, "converter_no_load_loss_fraction"),
        ({"converter_no_load_loss_fraction": True}, "converter_no_load_loss_fraction"),
        ({"auxiliary_load_kw_per_dc_mwh": -1.0}, "auxiliary_load_kw_per_dc_mwh"),
        ({"tariff_lkr_per_kwh": None}, "exactly one of"),
        ({"tariff_from_scenario_tariff": True}, "exactly one of"),
        (
            {"tariff_lkr_per_kwh": None, "tariff_from_scenario_tariff": False},
            "must be true",
        ),
        ({"standby_kw": 5.0}, "standby_kw"),
    ],
)
def test_a_malformed_block_is_refused(changes: Dict[str, Any], message: str) -> None:
    scenario = _with_standby(WIND_REL, **changes)
    with pytest.raises(ValueError, match=message):
        resolve_site_analysis_block(scenario, "storage_options")
    with pytest.raises(PipelineValidationError, match=message):
        evaluate_with_overrides(raw_config=scenario, overrides={})


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"hours_per_year": None}, "missing"),
        ({"standby_kw": 5.0}, "unknown"),
        ({"converter_no_load_loss_fraction": 1.5}, "<= 1.0"),
        ({"hours_per_year": -1.0}, ">= 0.0"),
        ({"tariff_from_scenario_tariff": True}, "exactly one of"),
        (
            {"tariff_lkr_per_kwh": None, "tariff_from_scenario_tariff": False},
            "must be true",
        ),
    ],
)
def test_the_load_checks_a_config_built_by_hand(
    changes: Dict[str, Any], message: str
) -> None:
    """The single-site options config does not pass through the scenario block's checks."""
    block = copy.deepcopy(_with_standby(WIND_REL, **changes))["storage_options"][
        "technology"
    ]["battery"]["standby"]
    with pytest.raises(ValueError, match=message):
        wbo.StandbyLoad.from_block(block, power_mw=1.0, dc_mwh=1.0)


def test_the_load_refuses_a_non_mapping() -> None:
    with pytest.raises(ValueError, match="must be a mapping"):
        wbo.StandbyLoad.from_block([], power_mw=1.0, dc_mwh=1.0)  # type: ignore[arg-type]
