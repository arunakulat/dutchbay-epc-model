"""Smoke tests for the restored V12 multi-objective capital-structure optimiser.

`scripts/research/optimization.py` was unimportable on main (its `legacy_v12` /
`charts` siblings had been deleted in the Sprint 9 legacy purge). The siblings are
restored here from git history and several latent bugs were fixed so the tool runs:
  - the Pareto path passed a dict to build_financial_model (expects dataclasses),
  - it did float(None) on non-convergent grid points,
  - the V12 IRR solver returned None for project_irr (brentq's wide bracket
    overflows on 20-yr project streams) — now has a numpy-financial fallback.

These tests assert the tool IMPORTS and RUNS end-to-end with the expected result
SHAPE. They deliberately do NOT pin the V12 model's economic values: it is a
vintage (150 MW-era) research instrument whose absolute numbers are not canonical
(the live economics are analytics.optimization_v14 / the v14 pipeline).
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

pytest.importorskip("scipy")
pytest.importorskip("pandas")
pytest.importorskip("matplotlib")

from scripts.research import optimization as opt  # noqa: E402
from scripts.research.legacy_v12 import (  # noqa: E402
    _calculate_dscr,
    build_financial_model,
    create_default_debt_structure,
    create_default_parameters,
)


def test_dscr_matches_scalar_conditional_at_service_boundaries() -> None:
    """Undefined service stays NaN without evaluating invalid divisions."""
    cashflows = np.array([2.0, 0.0, 2.0, 2.0, 2.0, 2.0, -2.0, 0.0, np.nan])
    service = np.array(
        [
            0.0,
            0.0,
            -1.0,
            np.nextafter(1e-6, 0.0),
            1e-6,
            np.nextafter(1e-6, np.inf),
            1.0,
            1.0,
            1.0,
        ]
    )
    expected = np.array(
        [
            float(cf) / float(ds) if ds > 1e-6 else np.nan
            for cf, ds in zip(cashflows, service, strict=True)
        ]
    )
    with np.errstate(divide="raise", invalid="raise"):
        actual = _calculate_dscr(cashflows, service)
    np.testing.assert_array_equal(actual, expected, strict=True)


@pytest.mark.parametrize("all_lkr", [False, True], ids=["default", "all-lkr"])
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_model_dscr_matches_annual_cashflow_and_service(all_lkr: bool) -> None:
    """Real schedules retain their scalar DSCRs and five undefined final years."""
    debt = create_default_debt_structure()
    if all_lkr:
        debt = replace(debt, usd_debt=0.0, lkr_debt=debt.total_debt)
    annual = build_financial_model(create_default_parameters(), debt)["annual_data"]
    expected = np.array(
        [
            float(cf) / float(ds) if ds > 1e-6 else np.nan
            for cf, ds in zip(annual["Op_CF"], annual["Total_DS"], strict=True)
        ]
    )
    np.testing.assert_array_equal(annual["DSCR"].to_numpy(), expected, strict=True)
    assert annual.loc[annual["Year"] > debt.debt_tenor_years, "DSCR"].isna().all()
    assert annual["DSCR"].isna().sum() == 5


def test_module_imports():
    # Regression for the ModuleNotFoundError that made this unimportable on main.
    for name in ("optimize_capital_structure", "optimize_debt_pareto"):
        assert hasattr(opt, name)


def test_build_financial_model_returns_both_irrs():
    # Regression for project_irr coming back None (brentq overflow) on defaults.
    res = build_financial_model(
        create_default_parameters(), create_default_debt_structure()
    )
    assert res["equity_irr"] is not None and res["equity_irr"] > 0
    assert res["project_irr"] is not None and res["project_irr"] > 0


def test_optimize_capital_structure_defaults_to_npv():
    import inspect

    sig = inspect.signature(opt.optimize_capital_structure)
    assert sig.parameters["objective"].default == "npv"
    res = opt.optimize_capital_structure(
        constraints={"min_irr": 0.10, "min_dscr": 1.30}
    )
    assert res["convergence"] is True
    assert 0.0 <= res["optimal_debt_ratio"] <= 1.0


def test_default_objective_selects_npv_when_rankings_conflict(monkeypatch):
    """Controlled oracle: choose the higher NPV, not the higher equity IRR."""
    from types import SimpleNamespace

    def model(params, debt):
        ratio = debt.total_debt / params.total_capex
        return {
            "npv_12pct": 100.0 - 50.0 * ratio,
            "equity_irr": 0.1 + ratio,
            "project_irr": 0.12,
            "min_dscr": 2.0,
        }

    def minimize_two_points(fun, x0, **kwargs):
        points = [np.array([0.5, 0.0, 0.1]), np.array([0.8, 0.0, 0.1])]
        winner = min(points, key=fun)
        return SimpleNamespace(success=True, x=winner, message="synthetic oracle")

    monkeypatch.setattr(opt, "build_financial_model", model)
    monkeypatch.setattr(opt, "minimize", minimize_two_points)
    constraints = {"min_irr": 0.10, "min_dscr": 1.30}
    default = opt.optimize_capital_structure(constraints=constraints)
    explicit_irr = opt.optimize_capital_structure(
        objective="equity_irr", constraints=constraints
    )
    assert default["optimal_debt_ratio"] == pytest.approx(0.5)
    assert explicit_irr["optimal_debt_ratio"] == pytest.approx(0.8)
    assert default["optimized_npv"] > explicit_irr["optimized_npv"]
    assert default["optimized_equity_irr"] < explicit_irr["optimized_equity_irr"]


def test_optimize_capital_structure_runs():
    res = opt.optimize_capital_structure(
        objective="equity_irr", constraints={"min_irr": 0.10, "min_dscr": 1.30}
    )
    assert res["convergence"] is True
    for k in (
        "optimal_debt_ratio",
        "optimal_usd_pct",
        "optimal_dfi_pct",
        "optimized_equity_irr",
        "optimized_project_irr",
        "optimized_min_dscr",
    ):
        assert k in res
    assert 0.0 <= res["optimal_debt_ratio"] <= 1.0


def test_optimize_debt_pareto_produces_frontier():
    # Regression for the dict-arg bug + the float(None) crash on the Pareto path.
    res = opt.optimize_debt_pareto(
        grid_dr="0.50:0.80:0.10", grid_tenor="10:16:2", grid_grace="0:1:1"
    )
    assert res["grid_count"] > 0
    assert res["frontier_count"] > 0
    pt = res["frontier"][0]
    for k in (
        "debt_ratio",
        "tenor_years",
        "equity_irr",
        "min_dscr",
        "project_irr",
        "npv_12pct",
    ):
        assert k in pt
    assert pt["project_irr"] is not None


def test_grace_above_supported_is_rejected():
    # The vintage V12 amortisation cannot fully retire USD debt for grace > 3
    # (USD principal is not tenor-bound), so the sweep must reject it rather than
    # report DSCR/IRR inflated by stranded principal.
    with pytest.raises(ValueError, match="grace"):
        opt.optimize_debt_pareto(
            grid_dr="0.7:0.7:0.1", grid_tenor="15:15:1", grid_grace="4:4:1"
        )


def test_supported_grace_grid_runs():
    # The default-style grid (grace 0..3) is within the supported range and runs.
    res = opt.optimize_debt_pareto(
        grid_dr="0.6:0.8:0.1", grid_tenor="12:16:2", grid_grace="0:3:1"
    )
    assert res["frontier_count"] > 0


def test_frontier_excludes_stranded_usd_principal():
    # The grace<=3 guard is necessary but not sufficient: the debt_ratio x grace
    # interaction (e.g. dr=0.9, grace=3) strands USD principal even within the
    # supported grace range. Such points must be dropped from the frontier — their
    # DSCR/IRR are inflated by principal never billed into Total_DS. This grid
    # includes the stranding point (dr=0.9, grace=3) alongside clean ones.
    res = opt.optimize_debt_pareto(
        grid_dr="0.8:0.9:0.1", grid_tenor="10:14:2", grid_grace="2:3:1"
    )
    assert res["skipped_unamortised"] > 0  # the dr=0.9/grace=3 points were dropped
    for r in res["frontier"]:
        assert not (abs(r["debt_ratio"] - 0.9) < 1e-9 and r["grace_years"] == 3)
