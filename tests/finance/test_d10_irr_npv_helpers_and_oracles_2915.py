"""Independent oracles and hostile-input refusals for D-10 (#2915, Grok Pkgs 16 & 28)."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from analytics.core.metrics import _derive_capex_usd, _derive_cfads_series
from analytics.core.returns import calculate_npv
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced
from analytics.scenario_loader import load_scenario_config
from finance.debt.helpers import _npv as debt_npv
from finance.irr import (
    _irr_bisect,
    _xirr_bisect,
    npv,
    project_npv_from_cfads,
    xnpv,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")

_BAD_RATES: tuple[Any, ...] = (
    -1.0,
    -1.5,
    float("nan"),
    float("inf"),
    float("-inf"),
    True,
    False,
    np.bool_(True),
    np.bool_(False),
    "0.1",
    None,
    10**400,
    Fraction(10**400, 1),
)
_BAD_CAPEX: tuple[Any, ...] = (
    "bad",
    None,
    True,
    False,
    np.bool_(True),
    np.bool_(False),
    float("nan"),
    float("inf"),
    float("-inf"),
    10**400,
    Fraction(10**400, 1),
)
_BAD_CONSTRUCTION_YEARS: tuple[Any, ...] = (
    "bad",
    None,
    True,
    False,
    np.bool_(True),
    np.bool_(False),
    1.5,
    float("nan"),
    float("inf"),
)


def _closed_form_project_npv(
    rate: float, cfads: list[float], capex_total: float, construction_years: int
) -> float:
    """Closed-form ``-C_0 + sum_{t=1}^{N} CFADS_t / (1 + r)^(t + c)`` oracle."""
    return -capex_total + sum(
        cf / ((1.0 + rate) ** (t + construction_years))
        for t, cf in enumerate(cfads, start=1)
    )


def test_canonical_lender_npv_matches_closed_form_and_responds_to_cfads_perturbation() -> (
    None
):
    """Independent closed-form NPV oracle and +1% CFADS responsiveness guard."""
    cfg = load_scenario_config(LENDER_SCENARIO)
    pipeline_out = run_v14_pipeline_enhanced(LENDER_SCENARIO)
    gateway_kpis = evaluate_with_overrides(LENDER_SCENARIO, {})

    cfads = [float(x) for x in _derive_cfads_series(pipeline_out["annual_rows"])]
    assert len(cfads) == 20
    capex_total = float(_derive_capex_usd(cfg))
    assert capex_total > 0.0
    discount_rate = float(gateway_kpis["discount_rate_used"])
    construction_years = int(pipeline_out["debt_result"]["construction_years"])

    closed_form = _closed_form_project_npv(
        discount_rate, cfads, capex_total, construction_years
    )
    direct = project_npv_from_cfads(
        discount_rate, cfads, capex_total, construction_years=construction_years
    )
    assert gateway_kpis["project_npv"] == pytest.approx(
        closed_form, rel=1e-12, abs=1e-6
    )
    assert direct == pytest.approx(closed_form, rel=1e-12, abs=1e-6)

    # +1% CFADS perturbation responsiveness guard: NPV moves by exact discounted delta.
    perturbation_frac = 0.01
    perturbed_cfads = [cf * (1.0 + perturbation_frac) for cf in cfads]
    perturbed_npv = project_npv_from_cfads(
        discount_rate,
        perturbed_cfads,
        capex_total,
        construction_years=construction_years,
    )
    expected_delta = perturbation_frac * sum(
        cf / ((1.0 + discount_rate) ** (t + construction_years))
        for t, cf in enumerate(cfads, start=1)
    )
    assert (perturbed_npv - direct) == pytest.approx(
        expected_delta, rel=1e-12, abs=1e-6
    )


def test_canonical_lender_dscr_matches_closed_form_and_responds_to_tariff_perturbation() -> (
    None
):
    """Independent closed-form DSCR oracle (operating, bridge, folded Y1, min, avg)."""
    cfg = load_scenario_config(LENDER_SCENARIO)
    pipeline_out = run_v14_pipeline_enhanced(LENDER_SCENARIO)
    gateway_kpis = evaluate_with_overrides(LENDER_SCENARIO, {})

    annual_rows = pipeline_out["annual_rows"]
    debt_result = pipeline_out["debt_result"]
    row_map = debt_result["annual_row_debt_period_map"]
    senior_fee_usd = [float(x) for x in debt_result["senior_fee_usd"]]
    debt_service_total = [float(x) for x in debt_result["debt_service_total"]]
    dscr_series = debt_result["dscr_series"]
    dscr_by_year = debt_result["dscr_by_year"]
    construction_periods = int(debt_result["construction_periods"])
    bridge_period = debt_result["cfads_bridge_debt_period"]

    for period in range(construction_periods):
        assert dscr_series[period] is None

    mapped_periods: set[int] = set()
    operating_period_dscrs: list[float] = []
    folded_year_dscrs: list[float] = []

    bridge_service = (
        float(debt_service_total[int(bridge_period)])
        if bridge_period is not None
        and int(bridge_period) not in {int(m["debt_period"]) for m in row_map}
        else 0.0
    )

    for row_i, entry in enumerate(row_map):
        row_idx = int(entry["annual_row_index"])
        period = int(entry["debt_period"])
        year_key = entry["year"]
        mapped_periods.add(period)

        cfads_cov = float(annual_rows[row_idx]["cfads_coverage_usd"])
        assert cfads_cov == pytest.approx(
            float(entry["cfads_usd"]), rel=1e-12, abs=1e-6
        )

        cfads_net = cfads_cov - senior_fee_usd[period]
        svc = debt_service_total[period]
        if svc > 0.0:
            expected_period_dscr = cfads_net / svc
            assert dscr_series[period] == pytest.approx(
                expected_period_dscr, rel=1e-12, abs=1e-12
            )
            operating_period_dscrs.append(expected_period_dscr)

            if row_i == 0 and bridge_service > 0.0:
                expected_year_dscr = cfads_net / (svc + bridge_service)
            else:
                expected_year_dscr = expected_period_dscr
            assert dscr_by_year[year_key] == pytest.approx(
                expected_year_dscr, rel=1e-12, abs=1e-12
            )
            folded_year_dscrs.append(expected_year_dscr)
        else:
            assert dscr_series[period] is None
            assert dscr_by_year[year_key] is None

    active_dscrs: list[float] = []
    if bridge_period is not None and int(bridge_period) not in mapped_periods:
        bp = int(bridge_period)
        bridge_svc = debt_service_total[bp]
        assert bridge_svc > 0.0
        bridge_cfads_net = (
            0.5 * float(annual_rows[0]["cfads_coverage_usd"]) - senior_fee_usd[bp]
        )
        expected_bridge_dscr = bridge_cfads_net / bridge_svc
        assert dscr_series[bp] == pytest.approx(
            expected_bridge_dscr, rel=1e-12, abs=1e-12
        )
        active_dscrs.append(expected_bridge_dscr)
    active_dscrs.extend(operating_period_dscrs)

    expected_min_dscr = min(min(operating_period_dscrs), min(folded_year_dscrs))
    expected_avg_dscr = sum(active_dscrs) / len(active_dscrs)
    assert debt_result["min_dscr"] == pytest.approx(
        expected_min_dscr, rel=1e-12, abs=1e-12
    )
    assert gateway_kpis["min_dscr"] == pytest.approx(
        expected_min_dscr, rel=1e-12, abs=1e-12
    )
    assert gateway_kpis["avg_dscr"] == pytest.approx(
        expected_avg_dscr, rel=1e-12, abs=1e-12
    )

    # +1% tariff perturbation responsiveness on canonical gateway:
    # sculpted sizing converts higher CFADS into higher NPV and debt capacity,
    # while fixed-ratio sizing raises both min_dscr and avg_dscr.
    base_tariff = float(cfg["tariff"]["lkr_per_kwh"])
    sculpted_up = evaluate_with_overrides(
        LENDER_SCENARIO, {"tariff": {"lkr_per_kwh": base_tariff * 1.01}}
    )
    assert sculpted_up["project_npv"] > gateway_kpis["project_npv"]
    assert sculpted_up["max_debt_usd"] > gateway_kpis["max_debt_usd"]

    fixed_base = evaluate_with_overrides(
        LENDER_SCENARIO, {"Financing_Terms": {"debt_sizing": "fixed_ratio"}}
    )
    fixed_up = evaluate_with_overrides(
        LENDER_SCENARIO,
        {
            "Financing_Terms": {"debt_sizing": "fixed_ratio"},
            "tariff": {"lkr_per_kwh": base_tariff * 1.01},
        },
    )
    assert fixed_up["min_dscr"] > fixed_base["min_dscr"]
    assert fixed_up["avg_dscr"] > fixed_base["avg_dscr"]


@pytest.mark.parametrize("rate", [-0.5, 0.0, 0.08, 0.25])
def test_debt_helper_npv_preserves_period_1_indexing(rate: float) -> None:
    """LLCR/PLCR helper strictly preserves t=1 discounting, distinct from t=0 npv."""
    cfs = [120.0, 140.0, 160.0, 180.0]
    closed_form_p1 = sum(cf / ((1.0 + rate) ** t) for t, cf in enumerate(cfs, start=1))
    got = debt_npv(cfs, rate)
    assert got == pytest.approx(closed_form_p1, rel=1e-12, abs=1e-12)
    assert got == pytest.approx(npv(rate, [0.0, *cfs]), rel=1e-12, abs=1e-12)
    assert got == pytest.approx(npv(rate, cfs) / (1.0 + rate), rel=1e-12, abs=1e-12)


@pytest.mark.parametrize("rate", [-0.05, -0.5, -0.9])
def test_valid_negative_rates_match_closed_form_across_npv_helpers(
    rate: float,
) -> None:
    """Valid discount rates in (-1.0, 0.0) compute exact discounted sums."""
    cfs = [-100.0, 60.0, 70.0]
    expected_p0 = sum(cf / ((1.0 + rate) ** t) for t, cf in enumerate(cfs))
    expected_shifted = sum(cf / ((1.0 + rate) ** (t + 2)) for t, cf in enumerate(cfs))

    assert npv(rate, cfs) == pytest.approx(expected_p0, rel=1e-12, abs=1e-12)
    assert calculate_npv(cfs, rate) == pytest.approx(expected_p0, rel=1e-12, abs=1e-12)
    assert calculate_npv(cfs, rate, start_period=2) == pytest.approx(
        expected_shifted, rel=1e-12, abs=1e-12
    )
    assert calculate_npv(cfs, rate) != 0.0

    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1), datetime(2027, 7, 1)]
    t0 = dates[0]
    expected_xnpv = sum(
        cf / ((1.0 + rate) ** ((d - t0).days / 365.25))
        for cf, d in zip(cfs, dates, strict=True)
    )
    assert xnpv(rate, cfs, dates) == pytest.approx(expected_xnpv, rel=1e-12, abs=1e-12)


@pytest.mark.parametrize("bad_rate", _BAD_RATES)
def test_invalid_rates_raise_value_error_everywhere(bad_rate: Any) -> None:
    """All NPV entry points refuse rate <= -1, non-finite, bool, and non-numeric."""
    cfs = [-100.0, 60.0, 70.0]
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1), datetime(2027, 1, 1)]

    with pytest.raises(ValueError):
        npv(bad_rate, cfs)
    with pytest.raises(ValueError):
        npv(bad_rate, [])
    with pytest.raises(ValueError):
        xnpv(bad_rate, cfs, dates)
    with pytest.raises(ValueError):
        xnpv(bad_rate, [], [])
    with pytest.raises(ValueError):
        project_npv_from_cfads(bad_rate, [60.0, 70.0], 100.0, construction_years=1)
    with pytest.raises(ValueError):
        project_npv_from_cfads(bad_rate, [], 100.0, construction_years=1)
    with pytest.raises(ValueError):
        debt_npv(cfs, bad_rate)
    with pytest.raises(ValueError):
        debt_npv([], bad_rate)
    with pytest.raises(ValueError):
        calculate_npv(cfs, bad_rate)
    with pytest.raises(ValueError):
        calculate_npv([], bad_rate)


@pytest.mark.parametrize("bad_capex", _BAD_CAPEX)
def test_project_npv_refuses_hostile_capex_total(bad_capex: Any) -> None:
    """project_npv_from_cfads rejects non-numeric, bool, np.bool_, and non-finite capex."""
    with pytest.raises(ValueError, match="capex_total"):
        project_npv_from_cfads(0.08, [50.0, 60.0], bad_capex, construction_years=0)


@pytest.mark.parametrize("bad_lag", _BAD_CONSTRUCTION_YEARS)
def test_project_npv_refuses_hostile_construction_years(bad_lag: Any) -> None:
    """project_npv_from_cfads rejects non-integer, bool, np.bool_, and non-finite lag."""
    with pytest.raises(ValueError, match="construction_years"):
        project_npv_from_cfads(0.08, [50.0, 60.0], 100.0, construction_years=bad_lag)


def test_irr_bisect_returns_none_when_exit_midpoint_is_not_a_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_irr_bisect never returns an unverified midpoint after loop exhaustion."""
    import finance.irr as irr_mod

    # Force a NaN interior evaluation so the bracket collapses onto hi (not a root).
    real_npv = irr_mod.npv
    calls = {"n": 0}

    def _nan_inside(rate: float, cfs: list[float]) -> float:
        calls["n"] += 1
        if calls["n"] > 2:
            return float("nan")
        return real_npv(rate, cfs)

    monkeypatch.setattr(irr_mod, "npv", _nan_inside)
    assert _irr_bisect([-100.0, 150.0], lower_bound=-0.5, upper_bound=2.0) is None

    # Restore npv and verify explicit root-check veto on exit midpoint.
    monkeypatch.setattr(irr_mod, "npv", real_npv)
    monkeypatch.setattr(irr_mod, "_is_npv_root", lambda *_a, **_k: False)
    assert (
        _irr_bisect([-3e17, 2e17, 2e17], lower_bound=-0.9999, upper_bound=5.0) is None
    )


def test_irr_bisect_rejects_tiny_same_sign_series_without_root() -> None:
    """_irr_bisect does not treat |NPV| < 1e-12 as a root without relative cancellation."""
    assert _irr_bisect([1e-13, 1e-13], lower_bound=-0.5, upper_bound=5.0) is None


def test_xirr_bisect_returns_none_when_exit_midpoint_is_not_a_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_xirr_bisect never returns an unverified midpoint after loop exhaustion."""
    import finance.irr as irr_mod

    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1), datetime(2027, 1, 1)]
    real_xnpv = irr_mod.xnpv
    calls = {"n": 0}

    def _nan_inside(rate: float, cfs: list[float], ds: list[datetime]) -> float:
        calls["n"] += 1
        if calls["n"] > 2:
            return float("nan")
        return real_xnpv(rate, cfs, ds)

    monkeypatch.setattr(irr_mod, "xnpv", _nan_inside)
    assert (
        _xirr_bisect([-100.0, 75.0, 75.0], dates, lower_bound=-0.5, upper_bound=2.0)
        is None
    )

    monkeypatch.setattr(irr_mod, "xnpv", real_xnpv)
    monkeypatch.setattr(irr_mod, "_xnpv_cancels", lambda *_a, **_k: False)
    assert (
        _xirr_bisect([-3e17, 2e17, 2e17], dates, lower_bound=-0.9999, upper_bound=2.0)
        is None
    )
