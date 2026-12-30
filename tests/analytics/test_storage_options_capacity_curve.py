"""Yearly ageing of a battery declared in a scenario's ``storage_options`` block.

``storage_options.technology.battery.capacity_curve`` is optional. A cycled option then sells
what a dispatch at each year's capacity delivers; a held option reports the energy it still
holds when the contract ends. Expected values are worked by hand from the block's numbers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from analytics.evaluation_v14 import (
    evaluate_with_overrides,
    evaluated_scenario_config,
)
from analytics.site_analysis_blocks import resolve_site_analysis_block
from analytics.storage_headline import (
    APPLIED_KEY,
    apply_headline_storage_option,
    strip_headline_option,
)
from analytics.wind import wind_bess_options as wbo
from analytics.wind import wind_bess_options_runner as runner
from finance.cashflow_v14 import build_annual_rows

REPO = Path(__file__).resolve().parents[2]
WIND_REL = "scenarios/blue_whale_wind_lot5b_2026.yaml"
PROFILE = "config/bess_profiles/envision_11mw_44mwh_synthetic_placeholder.yaml"
#: One point a year is lost: round numbers for hand arithmetic, not a cell's figures.
CURVE = [round(1.0 - 0.01 * year, 2) for year in range(15)]


def _load(rel: str) -> Dict[str, Any]:
    data: Dict[str, Any] = yaml.safe_load((REPO / rel).read_text(encoding="utf-8"))
    return data


def _rows(scenario: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list(build_annual_rows(evaluated_scenario_config(scenario)))


def _with_curve(**block: Any) -> Dict[str, Any]:
    scenario = _load(WIND_REL)
    scenario["storage_options"]["technology"]["battery"]["capacity_curve"] = block
    return scenario


def test_curve_is_restated_against_its_own_start_and_cut_to_the_contract() -> None:
    got = wbo.capacity_by_year({"soh_curve": [0.8, 0.6, 0.4]}, contract_years=2)
    assert got == pytest.approx((1.0, 0.75))


def test_profile_file_gives_the_same_curve_as_its_inline_values() -> None:
    listed = _load(PROFILE)["soh_curve"]
    assert wbo.capacity_by_year(
        {"profile_path": PROFILE}, contract_years=15
    ) == wbo.capacity_by_year({"soh_curve": listed}, contract_years=15)


def test_delivered_share_falls_by_the_reserve_arithmetic() -> None:
    assert wbo.delivered_share_by_year([4.0, 3.0, 1.0]) == (1.0, 0.75, 0.25)
    # Nothing delivered when new: nothing to scale. Nothing left later: refused.
    assert wbo.delivered_share_by_year([0.0, 0.0]) == (1.0, 1.0)
    with pytest.raises(ValueError, match="delivered energy by year"):
        wbo.delivered_share_by_year([1.0, 0.0])


def _cycled(**changes: Any) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {
        "power_mw": 0.5,
        "energy_mwh": 2.0,
        "operation": "cycled",
        "usd_per_kwh": 140.0,
        "om_usd_per_dc_kwh_year": 1.8,
        "dc_per_nominal": 1.1,
        "round_trip_efficiency": 0.85,
        "delivered_mwh": 600.0,
        "charged_mwh": 720.0,
        "peak_rate": wbo.PeakRate(50.0, 5.0),
        "wind_rate": wbo.PeakRate(20.0, 4.0),
        "contract_years": 15,
    } | changes
    return wbo.scenario_with_battery(strip_headline_option(_load(WIND_REL)), **kwargs)


@pytest.mark.parametrize("window_mwh", [0.0, 1800.0])
def test_engine_pays_each_year_for_that_years_energy(window_mwh: float) -> None:
    """The battery's own energy ages; the turbine's window exports keep their premium."""
    new = _rows(_cycled(window_wind_mwh=window_mwh))
    aged = _rows(_cycled(window_wind_mwh=window_mwh, delivered_share=CURVE))
    paid = [
        (a["bess_revenue_lkr"], b["bess_revenue_lkr"])
        for a, b in zip(aged, new, strict=True)
        if b["bess_revenue_lkr"] > 0.0
    ]
    assert len(paid) == 15
    for (got, full), share in zip(paid, CURVE, strict=True):
        want = (600.0 * share + window_mwh) / (600.0 + window_mwh)
        assert got / full == pytest.approx(want, rel=1e-12)


def test_a_share_below_the_engine_floor_is_not_lifted() -> None:
    deep = [1.0] + [0.4] * 14
    rows = [
        r["bess_revenue_lkr"]
        for r in _rows(
            _cycled(
                delivered_share=deep,
                peak_rate=wbo.PeakRate(50.0, 0.0),
                wind_rate=wbo.PeakRate(20.0, 0.0),
            )
        )
        if r["bess_revenue_lkr"] > 0.0
    ]
    assert rows[1] / rows[0] == pytest.approx(0.4)


def test_one_kind_of_ageing_only() -> None:
    with pytest.raises(ValueError, match="only one"):
        _cycled(delivered_share=CURVE, residual_fade=0.01)
    with pytest.raises(ValueError, match="every contract year"):
        _cycled(delivered_share=CURVE[:10])


def test_pretax_view_loses_the_premium_on_the_missing_energy() -> None:
    kwargs: Dict[str, Any] = {
        "energy_mwh": 1.0,
        "usd_per_kwh": 100.0,
        "om_usd_per_dc_kwh_year": 2.0,
        "dc_per_nominal": 1.0,
        "delivered_mwh": 100.0,
        "charged_mwh": 125.0,
        "peak_rate": wbo.PeakRate(50.0, 0.0),
        "wind_rate": wbo.PeakRate(20.0, 0.0),
        "contract_years": 2,
        "term_years": 3,
        "lkr_per_usd": 100.0,
        "index_rate": 0.0,
        "pre_operation_years": 0,
        "opex_escalation": 0.0,
        "capex_price_factor": 1.0,
        "construction_years": 1,
        "discount_rate": 0.10,
    }
    new = wbo.battery_pretax(**kwargs)
    aged = wbo.battery_pretax(**kwargs, delivered_share=[1.0, 0.8])
    assert new["npv_usd"] is not None and aged["npv_usd"] is not None
    # Year 2 only: 20 MWh x (50 - 20) LKR/kWh x 1,000 / 100 = $6,000.
    assert new["npv_usd"] - aged["npv_usd"] == pytest.approx(6_000.0 / 1.1**2)
    assert new["year1_net_usd"] == aged["year1_net_usd"]


def _profile(cfg: Any, scenario: Any) -> Dict[str, Any]:
    """Steady wind: the battery fills before every window and empties in it."""
    stamps = [f"202601{d + 1:02d}{h:02d}" for d in range(14) for h in range(24)]
    return {
        "stamps": stamps,
        "poi_mw": [5.0] * len(stamps),
        "window_wind_mwh": 7000.0,
        "checks": {},
    }


def _run(scenario: Dict[str, Any]) -> Dict[str, Any]:
    method: Dict[str, Any] = _load("conf/wind_bess_options.yaml")["method"]
    method["monte_carlo"] = method["monte_carlo"] | {"n_trials": 4, "rte_grid": [0.85]}
    options: List[Dict[str, Any]] = scenario["storage_options"]["sizes"]["options"]
    scenario["storage_options"]["sizes"]["options"] = [
        o for o in options if o["id"] in ("held_0_5_0_5", "cycled_0_5_2")
    ]
    return runner.run_wind_bess_options_for_scenario(
        scenario, method, scenario_label=WIND_REL, profile_builder=_profile
    )


def test_options_analysis_ages_the_energy_above_the_reserve() -> None:
    new, aged = _run(_load(WIND_REL)), _run(_with_curve(soh_curve=CURVE))
    assert new["wind_only"] == aged["wind_only"]
    row = aged["options"]["cycled_0_5_2"]
    for reading in row["readings"].values():
        # 2 MWh less the 0.5 MWh reserve is sold each day, so ageing falls on 1.5 MWh.
        assert reading["delivered_share_by_contract_year"] == pytest.approx(
            [(2.0 * s - 0.5) / 1.5 for s in CURVE]
        )
    assert row["energy_left_in_last_contract_year_mwh"] == pytest.approx(2.0 * 0.86)
    assert row["reserve_met_in_last_contract_year"] is True

    def value(run: Dict[str, Any], option: str, basis: str) -> float:
        bases = run["options"][option]["readings"]["B"]["bases"]
        return float(bases[basis]["project_npv"])

    for basis in aged["options"]["cycled_0_5_2"]["readings"]["B"]["bases"]:
        assert value(aged, "cycled_0_5_2", basis) < value(new, "cycled_0_5_2", basis)
        # A held battery sells nothing: same money, but the reserve no longer holds.
        assert value(aged, "held_0_5_0_5", basis) == value(new, "held_0_5_0_5", basis)
    held = aged["options"]["held_0_5_0_5"]
    assert held["energy_left_in_last_contract_year_mwh"] == pytest.approx(0.5 * 0.86)
    assert held["reserve_met_in_last_contract_year"] is False
    assert "reserve_met_in_last_contract_year" not in new["options"]["held_0_5_0_5"]


def test_monte_carlo_does_not_age_the_battery_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: List[Dict[str, Any]] = []
    real = wbo.scenario_with_battery

    def spy(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        seen.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(wbo, "scenario_with_battery", spy)
    _run(_with_curve(soh_curve=CURVE))
    aged = [k for k in seen if k.get("delivered_share") is not None]
    assert aged and all(not k.get("residual_fade") for k in seen)
    cycled = [k for k in seen if k["operation"] == "cycled" and k["power_mw"] > 0.0]
    assert all(k.get("delivered_share") is not None for k in cycled)


def test_a_battery_that_ages_below_its_reserve_is_refused() -> None:
    steep = [1.0] + [0.2] * 14
    with pytest.raises(ValueError, match="below its 0.5 MWh reserve"):
        _run(_with_curve(soh_curve=steep))


def test_headline_battery_keeps_its_kpis_and_reports_the_reserve() -> None:
    declared = _with_curve(soh_curve=CURVE)
    got = evaluate_with_overrides(raw_config=declared, overrides={})
    want = evaluate_with_overrides(raw_config=_load(WIND_REL), overrides={})
    for key in ("project_npv", "project_irr", "equity_irr", "min_dscr"):
        assert got[key] == want[key], key
    applied = apply_headline_storage_option(declared)["storage_options"][APPLIED_KEY]
    assert applied["energy_left_in_last_contract_year_mwh"] == pytest.approx(0.43)
    assert applied["reserve_met_in_last_contract_year"] is False
    plain = apply_headline_storage_option(_load(WIND_REL))["storage_options"]
    assert "reserve_met_in_last_contract_year" not in plain[APPLIED_KEY]


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ({}, "exactly one of"),
        ({"soh_curve": CURVE, "profile_path": PROFILE}, "exactly one of"),
        ({"soh_curve": []}, "non-empty list"),
        ({"soh_curve": [1.0, 0.9, 0.95]}, "never increase"),
        ({"soh_curve": [1.0, 0.0]}, "must be > 0"),
        ({"soh_curve": [1.1, 1.0]}, "must be <= 1"),
        ({"soh_curve": [1.0, True]}, "finite number"),
        ({"profile_path": "config/no_such_profile.yaml"}, "not found"),
        ({"fade": 0.01}, "fade"),
    ],
)
def test_a_malformed_block_is_refused(block: Dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        resolve_site_analysis_block(_with_curve(**block), "storage_options")


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ({}, "exactly one of"),
        ({"fade": 0.01}, "unknown"),
        ({"soh_curve": 0.9}, "must be a list"),
        ({"soh_curve": []}, "at least one year"),
        ({"soh_curve": [0.9] * 14 + [1.0]}, "never increase"),
        ({"soh_curve": CURVE[:14]}, "covers 14 years"),
    ],
)
def test_the_curve_checks_a_config_built_by_hand(
    block: Dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        wbo.capacity_by_year(block, contract_years=15)
