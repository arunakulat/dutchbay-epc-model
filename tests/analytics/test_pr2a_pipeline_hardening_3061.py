"""Phase 2 PR-2A (#3061): Core pipeline fixed-point NaN, zero-WACC & enrichment guards.

Covers all four Neon-High verified findings in ``analytics/pipeline_v14_enhanced.py``:
- ``W1-H2-B01`` (R3): ``_size_debt_on_levered_cfads`` and ``_settle_sweep_on_waterfall_cash``
  reject ``NaN``/``Inf``/``bool`` elements before ``max(...)`` so ``max([0.0, nan]) == 0.0``
  can never falsely report fixed-point convergence.
- ``W1-H2-M03`` (R3): ``_resolve_wacc_and_discounts`` preserves explicit ``0.0``
  ``wacc_nominal`` and ``cost_of_equity`` when ``wacc.drives_discount_rate`` is active,
  verified against an independent closed-form undiscounted-sum NPV oracle and paired
  positive-rate responsiveness control (``TEST-01``).
- ``W1-H2-M04`` (R2): ``_validate_annual_rows_structure(..., require_debt_fields=True)``,
  ``_period_value``, and ``_enrich_annual_rows_with_debt`` reject ``bool``, ``NaN``,
  ``Inf``, and non-numeric values across enriched debt columns while preserving nullable
  ``senior_fee_deferred_usd=None``.
- ``W1-H2-M02`` (R2): ``_enrich_annual_rows_with_debt`` / ``run_v14_pipeline_enhanced``
  refuse unrecognized ``bridge_period_treatment`` values even under ``validation_mode="off"``
  without falling back to ``"historical_fold"`` via ``except Exception``.
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import analytics.pipeline_v14_enhanced as pipeline
from analytics.pipeline_v14_enhanced import (
    PipelineValidationError,
    _cfads_fixed_point_tolerance,
    _enrich_annual_rows_with_debt,
    _max_finite_vector_delta,
    _period_value,
    _resolve_wacc_and_discounts,
    _settle_sweep_on_waterfall_cash,
    _size_debt_on_levered_cfads,
    _validate_annual_rows_structure,
    run_v14_pipeline_enhanced,
)
from analytics.scenario_loader import load_scenario_config

REPO_ROOT = Path(__file__).resolve().parents[2]
SOLAR_BESS_SCENARIO = REPO_ROOT / "scenarios" / "ceb_solar_bess_nightpeak_10mw.yaml"


# ---------------------------------------------------------------------------
# 1. W1-H2-B01: Fixed-point NaN/Inf/bool refusal before max(...)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "previous"),
    [
        ([100.0, float("nan")], [100.0, 200.0]),
        ([float("nan"), 200.0], [100.0, 200.0]),
        ([100.0, 200.0], [100.0, float("nan")]),
        ([100.0, float("inf")], [100.0, 200.0]),
        ([100.0, float("-inf")], [100.0, 200.0]),
        ([100.0, True], [100.0, 1.0]),
        ([100.0, False], [100.0, 0.0]),
        ([1e308, -1e308], [-1e308, 1e308]),  # overflow -> inf delta
    ],
)
def test_max_finite_vector_delta_rejects_nonfinite_and_bool(
    current: list[Any],
    previous: list[Any],
) -> None:
    """``max([0.0, nan]) == 0.0`` trap is closed element-by-element before max()."""
    with pytest.raises(PipelineValidationError):
        _max_finite_vector_delta(current, previous, "test_vec")


def test_max_finite_vector_delta_exact_and_responsive() -> None:
    """Finite vectors (including None -> 0.0) compute exact L-infinity norm."""
    assert _max_finite_vector_delta([10.0, None, -5.0], [10.0, 0.0, -5.0], "v") == 0.0
    d1 = _max_finite_vector_delta([10.0, 25.5, -5.0], [10.0, 25.0, -5.25], "v")
    d2 = _max_finite_vector_delta([10.0, 27.0, -5.0], [10.0, 25.0, -5.25], "v")
    assert d1 == pytest.approx(0.5, abs=1e-12)
    assert d2 == pytest.approx(2.0, abs=1e-12)
    assert d2 > d1


@pytest.mark.parametrize(
    "bad_poison", [float("nan"), float("inf"), float("-inf"), True, False]
)
def test_size_debt_on_levered_cfads_rejects_second_row_nan_instead_of_converging(
    monkeypatch: pytest.MonkeyPatch,
    bad_poison: Any,
) -> None:
    """W1-H2-B01 negative control: row 0 delta is 0.0 and row 1 becomes NaN/Inf/bool on pass 2."""
    calls = 0

    def _fake_build_rows(
        _cfg: MappingLike,
        interest_expense_series: list[float] | None = None,
        interest_paid_series: list[float] | None = None,
    ) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        second_cfads: Any = 200.0 if calls == 1 else bad_poison
        return [
            {"year": 1, "cfads_usd": 100.0, "fx_rate": 300.0},
            {"year": 2, "cfads_usd": second_cfads, "fx_rate": 300.0},
        ]

    def _fake_plan_debt(**_kwargs: Any) -> dict[str, Any]:
        return {
            "min_dscr": 1.35,
            "dscr_series": [1.35, 1.40],
            "balloon_remaining": 0.0,
            "debt_service_total": [50.0, 60.0],
            "interest_total": [10.0, 8.0],
            "balloon_resolution": [0.0, 0.0],
        }

    monkeypatch.setattr(pipeline, "plan_debt", _fake_plan_debt)
    cfg: dict[str, Any] = {"tax": {"interest_deductibility": True}}

    with pytest.raises(PipelineValidationError):
        _size_debt_on_levered_cfads(
            cfg,
            build_annual_rows=_fake_build_rows,
            forbid_toy_fallback=False,
        )


type MappingLike = dict[str, Any]


def test_size_debt_on_levered_cfads_valid_contraction_converges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positive & responsiveness control: a genuine contraction settles cleanly in >= 2 passes."""

    def _contracting_build_rows(
        _cfg: dict[str, Any],
        interest_expense_series: list[float] | None = None,
        interest_paid_series: list[float] | None = None,
    ) -> list[dict[str, Any]]:
        # Interest tax shield adds 30% of USD interest (fx_rate=1.0) to CFADS.
        shield_0 = (
            0.0
            if interest_expense_series is None
            else 0.30 * interest_expense_series[0]
        )
        shield_1 = (
            0.0
            if interest_expense_series is None
            else 0.30 * interest_expense_series[1]
        )
        return [
            {"year": 1, "cfads_usd": 1_000.0 + shield_0, "fx_rate": 1.0},
            {"year": 2, "cfads_usd": 1_200.0 + shield_1, "fx_rate": 1.0},
        ]

    def _proportional_plan_debt(
        annual_rows: list[dict[str, Any]], **_kwargs: Any
    ) -> dict[str, Any]:
        # Interest = 10% of row CFADS -> overall loop factor = 0.03 per pass (contraction).
        i0 = 0.10 * float(annual_rows[0]["cfads_usd"])
        i1 = 0.10 * float(annual_rows[1]["cfads_usd"])
        return {
            "min_dscr": 1.40,
            "dscr_series": [1.40, 1.40],
            "balloon_remaining": 0.0,
            "debt_service_total": [500.0, 600.0],
            "interest_total": [i0, i1],
            "balloon_resolution": [0.0, 0.0],
        }

    monkeypatch.setattr(pipeline, "plan_debt", _proportional_plan_debt)
    cfg: dict[str, Any] = {"tax": {"interest_deductibility": True}}
    _, enriched, iters = _size_debt_on_levered_cfads(
        cfg,
        build_annual_rows=_contracting_build_rows,
        forbid_toy_fallback=False,
    )
    assert iters >= 2
    # Exact geometric series closed-form fixed point: CFADS* = CFADS_0 / (1 - 0.30 * 0.10)
    assert enriched[0]["cfads_usd"] == pytest.approx(1_000.0 / 0.97, rel=1e-6)
    assert enriched[1]["cfads_usd"] == pytest.approx(1_200.0 / 0.97, rel=1e-6)


@pytest.mark.parametrize("bad_tol", [float("nan"), float("inf"), -1e-6, True])
def test_cfads_fixed_point_tolerance_rejects_invalid_values(
    monkeypatch: pytest.MonkeyPatch,
    bad_tol: Any,
) -> None:
    """Negative, non-finite, or boolean convergence tolerances fail closed."""
    import finance.cashflow_v14 as cf_mod

    monkeypatch.setattr(
        cf_mod, "covenant_cfads_convergence_tolerance_usd", lambda _cfg: bad_tol
    )
    with pytest.raises(PipelineValidationError):
        _cfads_fixed_point_tolerance({})


@pytest.mark.parametrize(
    "bad_settled",
    [
        [None, 50.0, float("nan")],
        [0.0, float("nan")],
        [None, float("inf")],
        [None, float("-inf")],
        [None, True],
        [None, False],
        "not-a-sequence",
    ],
)
def test_settle_sweep_on_waterfall_cash_rejects_nan_inf_bool_and_non_sequence(
    monkeypatch: pytest.MonkeyPatch,
    bad_settled: Any,
) -> None:
    """W1-H2-B01 negative control on waterfall sweep loop ([None, 50.0, nan] must never settle)."""
    import finance.equity_distribution_v14_hydra as eq_mod

    monkeypatch.setattr(eq_mod, "waterfall_sweep_cash", lambda **_kw: bad_settled)
    monkeypatch.setattr(
        pipeline,
        "plan_debt",
        lambda **_kw: {
            "min_dscr": 1.35,
            "dscr_series": [1.35, 1.35, 1.35],
            "balloon_remaining": 0.0,
            "debt_service_total": [40.0, 40.0, 40.0],
            "interest_total": [5.0, 4.0, 3.0],
            "balloon_resolution": [0.0, 0.0, 10.0],
        },
    )

    base_rows = [
        {"year": 1, "cfads_usd": 100.0, "fx_rate": 1.0},
        {"year": 2, "cfads_usd": 100.0, "fx_rate": 1.0},
        {"year": 3, "cfads_usd": 100.0, "fx_rate": 1.0},
    ]
    debt_res = {
        "min_dscr": 1.35,
        "dscr_series": [1.35, 1.35, 1.35],
        "balloon_remaining": 0.0,
        "debt_service_total": [40.0, 40.0, 40.0],
        "interest_total": [5.0, 4.0, 3.0],
        "balloon_resolution": [0.0, 0.0, 10.0],
    }
    sizing_rows = _enrich_annual_rows_with_debt(base_rows, debt_res)

    with pytest.raises(PipelineValidationError):
        _settle_sweep_on_waterfall_cash(
            {"tax": {"interest_deductibility": False}},
            build_annual_rows=lambda *_a, **_kw: copy.deepcopy(base_rows),
            forbid_toy_fallback=False,
            debt_result=debt_res,
            sizing_rows=sizing_rows,
            fixed_point_iterations=1,
            gearing_hints={},
        )


def test_settle_sweep_on_waterfall_cash_finite_convergence_positive_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valid finite sweep cash vector settles cleanly once delta <= fixed_point_tol."""
    import finance.equity_distribution_v14_hydra as eq_mod

    sweep_snapshots = [
        [None, 100.0, 80.0],
        [None, 100.0, 85.0],
        [None, 100.0, 85.0],
    ]
    idx = 0

    def _stepping_sweep(**_kw: Any) -> list[float | None]:
        nonlocal idx
        out = sweep_snapshots[min(idx, len(sweep_snapshots) - 1)]
        idx += 1
        return out

    monkeypatch.setattr(eq_mod, "waterfall_sweep_cash", _stepping_sweep)
    debt_res = {
        "min_dscr": 1.35,
        "dscr_series": [1.35, 1.35, 1.35],
        "balloon_remaining": 0.0,
        "debt_service_total": [40.0, 40.0, 40.0],
        "interest_total": [5.0, 4.0, 3.0],
        "balloon_resolution": [0.0, 0.0, 10.0],
    }
    monkeypatch.setattr(pipeline, "plan_debt", lambda **_kw: copy.deepcopy(debt_res))
    base_rows = [
        {"year": 1, "cfads_usd": 100.0, "fx_rate": 1.0},
        {"year": 2, "cfads_usd": 100.0, "fx_rate": 1.0},
        {"year": 3, "cfads_usd": 100.0, "fx_rate": 1.0},
    ]
    sizing_rows = _enrich_annual_rows_with_debt(base_rows, debt_res)

    _, _, _, passes = _settle_sweep_on_waterfall_cash(
        {"tax": {"interest_deductibility": False}},
        build_annual_rows=lambda *_a, **_kw: copy.deepcopy(base_rows),
        forbid_toy_fallback=False,
        debt_result=debt_res,
        sizing_rows=sizing_rows,
        fixed_point_iterations=1,
        gearing_hints={},
    )
    assert passes == 3


# ---------------------------------------------------------------------------
# 2. W1-H2-M03: Zero-WACC discount rate preservation + TEST-01 closed-form oracle
# ---------------------------------------------------------------------------


def test_resolve_wacc_and_discounts_preserves_explicit_zero_rates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit 0.0 wacc_nominal and cost_of_equity are preserved, not overwritten by truthy `or`."""
    monkeypatch.setattr(
        pipeline,
        "compute_wacc_from_config",
        lambda _cfg: {"mode": "capm", "wacc_nominal": 0.0, "cost_of_equity": 0.0},
    )
    cfg = {
        "wacc": {"drives_discount_rate": True, "mode": "capm"},
        "returns": {"project_discount_rate": 0.10},
    }
    _, project_discount, equity_discount = _resolve_wacc_and_discounts(cfg, {})
    assert project_discount == 0.0
    assert equity_discount == 0.0


@pytest.mark.parametrize(
    ("bad_wacc", "bad_ke"),
    [
        (True, 0.10),
        (False, 0.10),
        (float("nan"), 0.10),
        (float("inf"), 0.10),
        ("not-a-rate", 0.10),
        (0.08, True),
        (0.08, False),
        (0.08, float("nan")),
        (0.08, float("-inf")),
        (0.08, "not-a-rate"),
    ],
)
def test_resolve_wacc_and_discounts_rejects_bool_nonfinite_and_junk(
    monkeypatch: pytest.MonkeyPatch,
    bad_wacc: Any,
    bad_ke: Any,
) -> None:
    """Boolean, non-finite, or unparseable WACC discount rates fail closed."""
    monkeypatch.setattr(
        pipeline,
        "compute_wacc_from_config",
        lambda _cfg: {
            "mode": "capm",
            "wacc_nominal": bad_wacc,
            "cost_of_equity": bad_ke,
        },
    )
    cfg = {
        "wacc": {"drives_discount_rate": True, "mode": "capm"},
        "returns": {"project_discount_rate": 0.10},
    }
    with pytest.raises(PipelineValidationError):
        _resolve_wacc_and_discounts(cfg, {})


def test_zero_wacc_end_to_end_undiscounted_sum_oracle_and_positive_rate_responsiveness() -> (
    None
):
    """TEST-01 independent closed-form oracle: NPV(r=0) == exact undiscounted sum of cashflows,
    and positive r strictly lowers both project NPV and equity NPV relative to r=0.
    """
    base_cfg = load_scenario_config(str(SOLAR_BESS_SCENARIO))

    cfg_zero = copy.deepcopy(base_cfg)
    # Set high fallback rates on `returns` so any silent fallback to declared rates
    # would immediately diverge by millions of USD from the undiscounted sum!
    cfg_zero["returns"] = {
        **dict(cfg_zero.get("returns") or {}),
        "project_discount_rate": 0.14,
        "equity_discount_rate": 0.18,
    }
    cfg_zero["wacc"] = {
        "mode": "capm",
        "drives_discount_rate": True,
        "risk_free_rate": 0.0,
        "market_risk_premium": 0.0,
        "asset_beta": 0.0,
        "target_debt_to_equity": 1.0,
        "cost_of_debt": 0.0,
        "tax_rate": 0.30,
        "prudential_spread_bps": 0,
    }
    if isinstance(cfg_zero.get("equity_distribution"), dict):
        cfg_zero["equity_distribution"] = {
            k: v
            for k, v in cfg_zero["equity_distribution"].items()
            if str(k).lower() != "discount_rate"
        }
    if isinstance(cfg_zero.get("equity"), dict):
        cfg_zero["equity"] = {
            k: v
            for k, v in cfg_zero["equity"].items()
            if str(k).lower() != "discount_rate"
        }

    res_zero = run_v14_pipeline_enhanced(cfg_zero, validation_mode="off")
    kpis_zero = res_zero["kpis"]
    assert kpis_zero["discount_rate_used"] == 0.0

    # Independent closed-form oracle 1: Project NPV at r=0 equals -CAPEX_0 + sum(CFADS_t)
    # (verified without calling finance.irr.npv).
    capex_usd = float(cfg_zero["capex"]["usd_total"])
    annual_cfads = [float(row["cfads_usd"]) for row in res_zero["annual_rows"]]
    expected_project_npv_zero = math.fsum([-capex_usd, *annual_cfads])
    assert float(kpis_zero["project_npv"]) == pytest.approx(
        expected_project_npv_zero, rel=1e-12
    )

    # Independent closed-form oracle 2: Equity NPV at ke=0 equals undiscounted sum of
    # the equity waterfall cashflow vector ([-equity_outflow, dist_1, ..., dist_N]).
    eq_dist = res_zero["equity_distribution"]
    eq_cf_vector = [float(x) for x in eq_dist["equity_cashflows_usd"]]
    expected_equity_npv_zero = math.fsum(eq_cf_vector)
    assert float(kpis_zero["equity_npv"]) == pytest.approx(
        expected_equity_npv_zero, rel=1e-12
    )

    # Driver-responsiveness guard (TEST-01): raising risk_free_rate and cost_of_debt
    # above zero strictly increases discount_rate_used and strictly decreases both NPVs.
    cfg_pos = copy.deepcopy(cfg_zero)
    cfg_pos["wacc"] = {
        **cfg_zero["wacc"],
        "risk_free_rate": 0.08,
        "cost_of_debt": 0.06,
    }
    res_pos = run_v14_pipeline_enhanced(cfg_pos, validation_mode="off")
    kpis_pos = res_pos["kpis"]
    assert float(kpis_pos["discount_rate_used"]) > 0.0
    assert float(kpis_pos["project_npv"]) < float(kpis_zero["project_npv"])
    assert float(kpis_pos["equity_npv"]) < float(kpis_zero["equity_npv"])


# ---------------------------------------------------------------------------
# 3. W1-H2-M04: Enriched debt-column validation & _period_value strictness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field_name",
    [
        "interest_usd",
        "balloon_resolution",
        "cf_after_debt",
        "cfads_usd",
        "senior_fee_deferred_usd",
        "balloon_interest_accrued_usd",
        "balloon_interest_paid_usd",
    ],
)
@pytest.mark.parametrize(
    "bad_val",
    [
        True,
        False,
        np.bool_(True),
        float("nan"),
        float("inf"),
        float("-inf"),
        "not-a-float",
    ],
)
def test_validate_annual_rows_structure_rejects_bad_enriched_debt_columns(
    field_name: str,
    bad_val: Any,
) -> None:
    """Every enriched debt column rejects bool, numpy bool_, NaN, Inf, and non-numeric strings."""
    row: dict[str, Any] = {
        "year": 1,
        "cf_pre_debt": 100.0,
        "debt_service_total": 40.0,
        field_name: bad_val,
    }
    with pytest.raises(PipelineValidationError):
        _validate_annual_rows_structure([row], require_debt_fields=True)


def test_validate_annual_rows_structure_allows_nullable_senior_fee_deferred() -> None:
    """Legitimate rows where no balloon path governs set senior_fee_deferred_usd=None."""
    rows = [
        {
            "year": 1,
            "cf_pre_debt": 100.0,
            "debt_service_total": 40.0,
            "interest_usd": 12.0,
            "balloon_resolution": 0.0,
            "cf_after_debt": 60.0,
            "cfads_usd": 100.0,
            "senior_fee_deferred_usd": None,
        },
        {
            "year": 2,
            "cf_pre_debt": 100.0,
            "debt_service_total": 40.0,
            "interest_usd": 10.0,
            "balloon_resolution": 5.0,
            "cf_after_debt": 55.0,
            "cfads_usd": 100.0,
            "senior_fee_deferred_usd": 2.5,
        },
    ]
    assert _validate_annual_rows_structure(rows, require_debt_fields=True) is rows


@pytest.mark.parametrize(
    "bad_item",
    [
        True,
        False,
        np.bool_(False),
        float("nan"),
        float("inf"),
        float("-inf"),
        "garbage",
    ],
)
def test_period_value_refuses_bool_nan_inf_and_non_numeric(bad_item: Any) -> None:
    """_period_value refuses bool, NaN, Inf, and non-numeric strings instead of coercing to 0.0."""
    with pytest.raises(PipelineValidationError):
        _period_value([10.0, bad_item], 1)


def test_period_value_valid_bounds_and_none() -> None:
    """_period_value returns 0.0 outside range or for None, and exact float for valid numbers."""
    series: list[Any] = [0.0, -12.5, None, 42]
    assert _period_value(series, -1) == 0.0
    assert _period_value(series, 99) == 0.0
    assert _period_value(series, 0) == 0.0
    assert _period_value(series, 1) == -12.5
    assert _period_value(series, 2) == 0.0
    assert _period_value(series, 3) == 42.0


@pytest.mark.parametrize(
    ("debt_key", "bad_series"),
    [
        ("interest_total", [True]),
        ("interest_total", [False]),
        ("interest_total", [float("nan")]),
        ("balloon_resolution", [True]),
        ("balloon_resolution", [float("inf")]),
        ("balloon_interest", [float("nan")]),
        ("balloon_interest_paid", [False]),
        ("senior_fee_deferred_usd", [True]),
        ("senior_fee_deferred_usd", [float("nan")]),
    ],
)
def test_enrich_annual_rows_with_debt_rejects_poisoned_debt_series(
    debt_key: str,
    bad_series: list[Any],
) -> None:
    """Poisoned debt vectors cannot smuggle True->1.0, False->0.0, or NaN into enriched rows."""
    annual_rows = [{"year": 1, "cfads_usd": 100.0}]
    debt_result: dict[str, Any] = {
        "debt_service_total": [25.0],
        "balloon_resolution": [0.0],
        debt_key: bad_series,
    }
    with pytest.raises(PipelineValidationError):
        _enrich_annual_rows_with_debt(annual_rows, debt_result)


def test_enrich_annual_rows_with_debt_rejects_poisoned_quarterly_bridge_cfads() -> None:
    """Poisoned quarterly_sculpting.bridge_period.cfads_usd fails closed."""
    annual_rows = [{"year": 1, "cfads_usd": 100.0}]
    debt_result: dict[str, Any] = {
        "debt_service_total": [25.0, 10.0],
        "balloon_resolution": [0.0, 0.0],
        "annual_row_debt_period_map": [{"annual_row_index": 0, "debt_period": 0}],
        "cfads_bridge_debt_period": 1,
        "quarterly_sculpting": {"bridge_period": {"cfads_usd": float("nan")}},
    }
    with pytest.raises(PipelineValidationError):
        _enrich_annual_rows_with_debt(annual_rows, debt_result)


# ---------------------------------------------------------------------------
# 4. W1-H2-M02: bridge_period_treatment fails loudly without except Exception
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_config",
    [
        {"Financing_Terms": {"bridge_period_treatment": "bogus_mode"}},
        {"Financing_Terms": {"bridge_period_treatment": ""}},
        {"Financing_Terms": {"bridge_period_treatment": "   "}},
        {"Financing_Terms": {"bridge_period_treatment": False}},
        {"Financing_Terms": {"bridge_period_treatment": True}},
        {"Financing_Terms": {"bridge_period_treatment": 0}},
        {"debt": {"bridge_period_treatment": "not_valid"}},
        {"finance": {"debt": {"bridge_period_treatment": ""}}},
        {"finance": {"debt": {"bridge_period_treatment": 42}}},
    ],
)
def test_enrich_refuses_invalid_bridge_period_treatment_in_config(
    bad_config: dict[str, Any],
) -> None:
    """Invalid bridge_period_treatment in config raises PipelineValidationError directly."""
    rows = [{"year": 1, "cfads_usd": 100.0}]
    debt = {"debt_service_total": [25.0], "balloon_resolution": [0.0]}
    with pytest.raises(PipelineValidationError, match="bridge_period_treatment"):
        _enrich_annual_rows_with_debt(rows, debt, config=bad_config)


def test_enrich_refuses_non_mapping_config_and_invalid_debt_result_treatment() -> None:
    """Non-mapping config or invalid bridge_period_treatment on debt_result fails closed."""
    rows = [{"year": 1, "cfads_usd": 100.0}]
    with pytest.raises(PipelineValidationError, match="Mapping"):
        _enrich_annual_rows_with_debt(
            rows,
            {"debt_service_total": [25.0], "balloon_resolution": [0.0]},
            config="not-a-mapping",  # type: ignore[arg-type]
        )

    for bad_dt in ("invented_treatment", "", False, True, 99):
        with pytest.raises(PipelineValidationError, match="bridge_period_treatment"):
            _enrich_annual_rows_with_debt(
                rows,
                {
                    "debt_service_total": [25.0],
                    "balloon_resolution": [0.0],
                    "bridge_period_treatment": bad_dt,
                },
                config=None,
            )

    # Explicit None on debt_result falls back to historical_fold cleanly.
    enriched = _enrich_annual_rows_with_debt(
        rows,
        {
            "debt_service_total": [25.0],
            "balloon_resolution": [0.0],
            "bridge_period_treatment": None,
        },
        config=None,
    )
    assert enriched[0]["bridge_period_treatment"] == "historical_fold"


def test_pipeline_validation_mode_off_still_refuses_invalid_bridge_treatment() -> None:
    """Even with validation_mode='off', invalid bridge_period_treatment is refused."""
    cfg = load_scenario_config(str(SOLAR_BESS_SCENARIO))
    cfg_bad = copy.deepcopy(cfg)
    cfg_bad["Financing_Terms"] = {
        **dict(cfg_bad.get("Financing_Terms") or {}),
        "bridge_period_treatment": "bogus_unrecognized_treatment",
    }
    with pytest.raises(PipelineValidationError, match="bridge_period_treatment"):
        run_v14_pipeline_enhanced(cfg_bad, validation_mode="off")
