"""D-03 (#2908) independent TEST-01 verification suite:
1. Closed-form USD FX conversion oracles & +10% FX responsiveness guards across all 4
   LKR->USD sites:
   - analytics.three_statement (build_three_statement & build_three_statement_from_run)
   - finance.monthly_cascade_v14 (build_monthly_cascade, _check_reconciliation, apply_receivables_lag)
   - finance.cashflow_v14_production (opex_for_year currency_split & _calculate_opex_lkr)
   - analytics.core.metrics (_derive_cfads_series)
2. Exhaustive hostile FX refusal matrix (None, missing, 0.0, -1.0, NaN, +inf, -inf,
   True, False, np.bool_(True), np.bool_(False), string) across all 4 sites.
3. Report three-statement & waterfall tie-out gate in app.reports.report_model:
   - Valid canonical lender run passes verify_three_statement_waterfall_tieout and
     populates ctx.three_statement + ctx.cashflow_waterfall with warning=None.
   - Tampered equity_distribution (diverging distribution or DSRA reserve) or broken
     debt retirement (not tie_outs.all_pass) withholds BOTH ctx.three_statement and
     ctx.cashflow_waterfall (None) and populates ctx.three_statement_tieout_warning.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import numpy as np
import pytest

from analytics.core.metrics import _derive_cfads_series
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.three_statement import (
    build_three_statement,
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import _build_three_statement_result, build_report_context
from finance.cashflow_v14_production import _calculate_opex_lkr, opex_for_year
from finance.monthly_cascade_v14 import (
    _check_reconciliation,
    apply_receivables_lag,
    build_monthly_cascade_from_annual_rows,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_YAML = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")

HOSTILE_FX_VALUES: List[Any] = [
    None,
    0,
    0.0,
    -1.0,
    -333.79,
    float("nan"),
    float("inf"),
    float("-inf"),
    True,
    False,
    np.bool_(True),
    np.bool_(False),
    "300.0",
]

NON_FINITE_OR_BOOL_FX_VALUES: List[Any] = [
    None,
    float("nan"),
    float("inf"),
    float("-inf"),
    True,
    False,
    np.bool_(True),
    np.bool_(False),
    "300.0",
]


def _sample_three_statement_rows(fx_rate: Any = 333.79) -> List[Dict[str, Any]]:
    row: Dict[str, Any] = {
        "year": 1,
        "revenue_lkr": 333_790_000.0,
        "opex_lkr": 66_758_000.0,
        "ebitda_lkr": 267_032_000.0,
        "total_depreciation_lkr": 100_137_000.0,
        "tax_lkr": 33_379_000.0,
        "interest_usd": 100_000.0,
        "debt_service_total": 500_000.0,
        "balloon_resolution": 0.0,
    }
    if fx_rate != "<MISSING>":
        row["fx_rate"] = fx_rate
    return [row]


# --------------------------------------------------------------------------- #
# 1. Independent Closed-Form USD Conversion Oracles & +10% FX Responsiveness
# --------------------------------------------------------------------------- #
def test_closed_form_usd_conversion_and_plus_10_pct_fx_responsiveness() -> None:
    fx_base = 333.79
    fx_up_10 = (
        fx_base * 1.10
    )  # +10% LKR/USD depreciation -> USD figures scale by 1 / 1.10

    # (a) analytics.three_statement
    ts_base = build_three_statement(
        _sample_three_statement_rows(fx_base),
        debt_drawn=400_000.0,
        gross_capitalised_cost=400_000.0,
        currency="USD",
    )
    ts_up = build_three_statement(
        _sample_three_statement_rows(fx_up_10),
        debt_drawn=400_000.0,
        gross_capitalised_cost=400_000.0,
        currency="USD",
    )
    assert ts_base.income_statement[0].revenue == pytest.approx(1_000_000.0, rel=1e-12)
    assert ts_up.income_statement[0].revenue == pytest.approx(
        1_000_000.0 / 1.10, rel=1e-12
    )
    assert ts_up.income_statement[0].ebitda == pytest.approx(
        ts_base.income_statement[0].ebitda / 1.10, rel=1e-12
    )

    # LKR presentation leaves LKR lines unconverted (exact 1:1).
    ts_lkr = build_three_statement(
        _sample_three_statement_rows("<MISSING>"),
        debt_drawn=400_000.0,
        gross_capitalised_cost=400_000.0,
        fx_rates=None,
        currency="LKR",
    )
    assert ts_lkr.income_statement[0].revenue == pytest.approx(333_790_000.0, rel=1e-12)

    # (b) finance.cashflow_v14_production.opex_for_year (currency_split LKR -> USD)
    split_params: Dict[str, Any] = {
        "opex_usd_per_year": 1_000_000.0,
        "opex_vat_pct": 0.18,
        "opex_usd_share": 0.40,
        "opex_lkr_base_fx": fx_base,
        "opex_usd_escalation_pct": 0.0,
        "opex_lkr_escalation_pct": 0.0,
    }
    opex_usd_0, opex_lkr_0 = opex_for_year(split_params, 0, fx_base)
    opex_usd_10, opex_lkr_10 = opex_for_year(split_params, 0, fx_up_10)
    # Closed-form oracle: at fx_base, both USD and LKR shares translate at fx_base -> opex_usd == 1,000,000.
    assert opex_usd_0 == pytest.approx(1_000_000.0, rel=1e-12)
    assert opex_lkr_0 == pytest.approx(1_000_000.0 * fx_base * 1.18, rel=1e-12)
    # At +10% fx, 40% USD share stays $400k in USD while 60% fixed-LKR share shrinks by 1/1.10 in USD!
    expected_usd_10 = 400_000.0 + (600_000.0 / 1.10)
    assert opex_usd_10 == pytest.approx(expected_usd_10, rel=1e-12)
    assert opex_usd_10 < opex_usd_0
    assert opex_lkr_10 == pytest.approx(opex_usd_10 * fx_up_10 * 1.18, rel=1e-12)

    # (c) analytics.core.metrics._derive_cfads_series
    cf_base = _derive_cfads_series(
        [{"cfads_final_lkr": 333_790_000.0, "fx_rate": fx_base}]
    )
    cf_up = _derive_cfads_series(
        [{"cfads_final_lkr": 333_790_000.0, "fx_rate": fx_up_10}]
    )
    assert cf_base[0] == pytest.approx(1_000_000.0, rel=1e-12)
    assert cf_up[0] == pytest.approx(1_000_000.0 / 1.10, rel=1e-12)


# --------------------------------------------------------------------------- #
# 2. Hostile FX Refusal Matrix Across All 4 Sites
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad_fx", ["<MISSING>", *HOSTILE_FX_VALUES])
def test_three_statement_refuses_missing_or_invalid_fx_in_usd_mode(bad_fx: Any) -> None:
    rows = _sample_three_statement_rows(bad_fx)
    with pytest.raises(ValueError, match="FX rate"):
        build_three_statement(
            rows,
            debt_drawn=400_000.0,
            gross_capitalised_cost=400_000.0,
            fx_rates=None,
            currency="USD",
        )
    if bad_fx != "<MISSING>":
        with pytest.raises(ValueError, match="FX rate"):
            build_three_statement(
                _sample_three_statement_rows(333.79),
                debt_drawn=400_000.0,
                gross_capitalised_cost=400_000.0,
                fx_rates=[bad_fx],
                currency="USD",
            )

    run_stub = {
        "annual_rows": rows,
        "debt_result": {"debt_total": 400_000.0, "total_idc": 0.0},
    }
    with pytest.raises(ValueError, match="FX rate"):
        build_three_statement_from_run(run_stub, {"capex": {"usd_total": 400_000.0}})


def test_three_statement_refuses_mismatched_fx_rates_length() -> None:
    with pytest.raises(ValueError, match="fx_rates length"):
        build_three_statement(
            _sample_three_statement_rows(333.79) * 2,
            debt_drawn=800_000.0,
            gross_capitalised_cost=800_000.0,
            fx_rates=[333.79],
            currency="USD",
        )


@pytest.mark.parametrize("bad_fx", ["<MISSING>", *HOSTILE_FX_VALUES])
def test_derive_cfads_series_refuses_missing_or_invalid_fx_on_lkr_rows(
    bad_fx: Any,
) -> None:
    row: Dict[str, Any] = {"cfads_final_lkr": 100_000_000.0}
    if bad_fx != "<MISSING>":
        row["fx_rate"] = bad_fx
    with pytest.raises(ValueError, match="FX rate"):
        _derive_cfads_series([row])


@pytest.mark.parametrize("bad_usd", NON_FINITE_OR_BOOL_FX_VALUES[1:])
def test_derive_cfads_series_refuses_non_finite_or_bool_cfads_usd(bad_usd: Any) -> None:
    with pytest.raises(ValueError):
        _derive_cfads_series([{"cfads_usd": bad_usd}])


@pytest.mark.parametrize("bad_fx", HOSTILE_FX_VALUES)
def test_opex_for_year_currency_split_refuses_invalid_fx(bad_fx: Any) -> None:
    split_params: Dict[str, Any] = {
        "opex_usd_per_year": 1_000_000.0,
        "opex_vat_pct": 0.0,
        "opex_usd_share": 0.50,
        "opex_lkr_base_fx": 333.79,
        "opex_usd_escalation_pct": 0.0,
        "opex_lkr_escalation_pct": 0.0,
    }
    with pytest.raises(ValueError):
        opex_for_year(split_params, 0, bad_fx)


@pytest.mark.parametrize("bad_fx", NON_FINITE_OR_BOOL_FX_VALUES)
def test_opex_unsplit_and_calculate_opex_lkr_refuse_non_finite_or_bool_fx(
    bad_fx: Any,
) -> None:
    with pytest.raises(ValueError):
        opex_for_year({"opex_usd_per_year": 100_000.0}, 0, bad_fx)
    with pytest.raises(ValueError):
        _calculate_opex_lkr(100_000.0, bad_fx)


@pytest.mark.parametrize("bad_fx", ["<MISSING>", *HOSTILE_FX_VALUES])
def test_monthly_cascade_and_receivables_lag_refuse_invalid_fx(bad_fx: Any) -> None:
    from analytics.scenario_loader import load_scenario_config
    from finance.cashflow_v14 import build_annual_rows

    cfg = dict(load_scenario_config(LENDER_YAML))
    cfg["cashflow"] = {
        **dict(cfg.get("cashflow") or {}),
        "monthly": {"cod_month": 1, "receivable_days": 30},
    }
    annual_rows = build_annual_rows(cfg)

    tampered = copy.deepcopy(annual_rows)
    if bad_fx == "<MISSING>":
        tampered[0].pop("fx_rate", None)
    else:
        tampered[0]["fx_rate"] = bad_fx

    with pytest.raises(ValueError, match=r"FX rate|fx_rate"):
        build_monthly_cascade_from_annual_rows(cfg, tampered)

    with pytest.raises(ValueError, match="FX rate"):
        _check_reconciliation(
            tampered[0],
            [{k: 0.0 for k in tampered[0]} for _ in range(12)],
            0,
            risk_haircut_rule="year_sign",
            hedge_ratio=0.0,
            spread=0.0,
            forward=0.0,
        )

    hedge = SimpleNamespace(hedge_ratio=0.0, spread=0.0, forward_curve=())
    with pytest.raises(ValueError, match="FX rate"):
        apply_receivables_lag(copy.deepcopy(tampered), cfg, hedge)


# --------------------------------------------------------------------------- #
# 3. Report Three-Statement & Waterfall Tie-Out Gate (app.reports.report_model)
# --------------------------------------------------------------------------- #
def test_report_three_statement_gate_passes_canonical_and_withholds_tampered_waterfall() -> (
    None
):
    run = run_v14_pipeline(config=LENDER_YAML, validation_mode="strict")
    cfg = run["scenario_result"]["config"]
    case = CaseResult.from_pipeline_result(run, scenario_variant="lendercase")

    # 1) Valid canonical lender run -> passes tie-out gate, statements & waterfall present, no warning.
    ctx_ok = build_report_context(
        case,
        generated_at="2026-12-26T00:00:00Z",
        scenario_config=cfg,
        debt_result=run["debt_result"],
        annual_rows=run["annual_rows"],
        run_result=run,
    )
    assert ctx_ok.three_statement is not None
    assert ctx_ok.three_statement.tie_outs_pass is True
    assert ctx_ok.cashflow_waterfall is not None
    assert ctx_ok.three_statement_tieout_warning is None

    # 2) Tampered equity_distribution (year-1 distribution shifted by +$500k) -> withheld!
    bad_run = copy.deepcopy(run)
    bad_run["equity_distribution"]["annual_distributions"][0][
        "equity_distribution_usd"
    ] += 500_000.0
    ctx_tampered = build_report_context(
        case,
        generated_at="2026-12-26T00:00:00Z",
        scenario_config=cfg,
        debt_result=bad_run["debt_result"],
        annual_rows=bad_run["annual_rows"],
        run_result=bad_run,
    )
    assert ctx_tampered.three_statement is None
    assert ctx_tampered.cashflow_waterfall is None
    assert ctx_tampered.three_statement_tieout_warning is not None
    assert "withheld" in ctx_tampered.three_statement_tieout_warning

    html_tampered = render_report_html(ctx_tampered)
    assert "All tie-outs pass" not in html_tampered
    assert "withheld" in html_tampered

    # 3) Broken debt retirement (debt_total inflated so debt_retires_to_residual is False) -> withheld!
    broken_debt = copy.deepcopy(run["debt_result"])
    broken_debt["debt_total"] = float(broken_debt["debt_total"]) + 10_000_000.0
    ts_broken, warn_broken = _build_three_statement_result(
        cfg,
        broken_debt,
        run["annual_rows"],
        equity_distribution=run["equity_distribution"],
    )
    assert ts_broken is None
    assert warn_broken is not None and "withheld" in warn_broken


# --------------------------------------------------------------------------- #
# 4. Cycle 2 Regressions: NaN Tie-Out Hardening, Malformed Waterfall Status,
#    Side-Effect-Free Receivables Refusal, and NumPy Real Scalar Support
# --------------------------------------------------------------------------- #
def test_a_d3_01_nan_and_unparseable_dsra_withhold_statements_and_fail_tieout() -> None:
    run = run_v14_pipeline(config=LENDER_YAML, validation_mode="strict")
    cfg = run["scenario_result"]["config"]
    case = CaseResult.from_pipeline_result(run, scenario_variant="lendercase")
    valid_ts = build_three_statement_from_run(run, cfg)
    assert valid_ts is not None and valid_ts.tie_outs is not None
    assert valid_ts.tie_outs.all_pass is True

    # Direct verify_three_statement_waterfall_tieout NaN/Inf/bool fail-closed checks
    for bad_key in ("equity_distribution_usd", "reserve_balance_usd"):
        ed_nan = copy.deepcopy(run["equity_distribution"])
        ed_nan["annual_distributions"][0][bad_key] = float("nan")
        with pytest.raises(ValueError, match="non-finite"):
            verify_three_statement_waterfall_tieout(valid_ts, ed_nan)

        run_nan = copy.deepcopy(run)
        run_nan["equity_distribution"] = ed_nan
        ts_nan = build_three_statement_from_run(run_nan, cfg)
        assert ts_nan is not None and ts_nan.tie_outs is not None
        assert ts_nan.tie_outs.all_pass is False

    for bad_opening in (float("nan"), float("inf"), float("-inf"), True, "bad"):
        with pytest.raises(ValueError):
            verify_three_statement_waterfall_tieout(
                valid_ts,
                run["equity_distribution"],
                opening_cash=bad_opening,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="tolerance"):
        verify_three_statement_waterfall_tieout(
            valid_ts,
            run["equity_distribution"],
            tolerance=float("nan"),
        )

    # All 4 report-level reproducers (a)-(d) + ±inf/bool initial_dsra_usd
    reproducers: List[Dict[str, Any]] = []
    # (a) equity_distribution_usd = NaN
    rep_a = copy.deepcopy(run)
    rep_a["equity_distribution"]["annual_distributions"][0][
        "equity_distribution_usd"
    ] = float("nan")
    reproducers.append(rep_a)
    # (b) reserve_balance_usd = NaN
    rep_b = copy.deepcopy(run)
    rep_b["equity_distribution"]["annual_distributions"][0]["reserve_balance_usd"] = (
        float("nan")
    )
    reproducers.append(rep_b)
    # (c) & (d) initial_dsra_usd = NaN, "bad", +inf, True
    for bad_dsra in (float("nan"), "bad", float("inf"), True):
        rep_dsra = copy.deepcopy(run)
        rep_dsra["debt_result"]["funding"] = {
            "fund_at_close": True,
            "initial_dsra_usd": bad_dsra,
        }
        reproducers.append(rep_dsra)

    for tampered_run in reproducers:
        ctx = build_report_context(
            case,
            generated_at="2026-12-26T00:00:00Z",
            scenario_config=cfg,
            debt_result=tampered_run["debt_result"],
            annual_rows=tampered_run["annual_rows"],
            run_result=tampered_run,
        )
        assert ctx.three_statement is None
        assert ctx.cashflow_waterfall is None
        assert ctx.three_statement_tieout_warning is not None
        assert "withheld" in ctx.three_statement_tieout_warning
        html = render_report_html(ctx)
        assert "All tie-outs pass" not in html
        assert "$nan" not in html.lower()
        assert ">nan<" not in html.lower()
        assert "withheld" in html


@pytest.mark.parametrize(
    "bad_ed",
    [
        {"status": "failed"},
        {"status": "bogus"},
        {"status": None},
        {"status": "computed", "annual_distributions": None},
        {"status": "computed", "annual_distributions": "bad"},
        {"status": "computed", "annual_distributions": 123},
        {"status": "defaulted", "annual_distributions": [None]},
        "malformed-non-mapping",
    ],
)
def test_a_d3_02_failed_or_malformed_equity_distribution_withholds_statements(
    bad_ed: Any,
) -> None:
    run = run_v14_pipeline(config=LENDER_YAML, validation_mode="strict")
    cfg = run["scenario_result"]["config"]
    case = CaseResult.from_pipeline_result(run, scenario_variant="lendercase")

    bad_run = copy.deepcopy(run)
    bad_run["equity_distribution"] = bad_ed
    ctx = build_report_context(
        case,
        generated_at="2026-12-26T00:00:00Z",
        scenario_config=cfg,
        debt_result=bad_run["debt_result"],
        annual_rows=bad_run["annual_rows"],
        run_result=bad_run,
    )
    assert ctx.three_statement is None
    assert ctx.cashflow_waterfall is None
    assert ctx.three_statement_tieout_warning is not None
    assert "withheld" in ctx.three_statement_tieout_warning


def test_a_d3_02_kpi_only_disabled_and_tuple_schedule_supported() -> None:
    run = run_v14_pipeline(config=LENDER_YAML, validation_mode="strict")
    cfg = run["scenario_result"]["config"]

    # Legacy KPI-only (equity_distribution=None) continues to work cleanly
    ts_kpi, warn_kpi = _build_three_statement_result(
        cfg,
        run["debt_result"],
        run["annual_rows"],
        equity_distribution=None,
    )
    assert ts_kpi is not None and warn_kpi is None

    # status="disabled" continues to work cleanly
    ts_dis, warn_dis = _build_three_statement_result(
        cfg,
        run["debt_result"],
        run["annual_rows"],
        equity_distribution={"status": "disabled"},
    )
    assert ts_dis is not None and warn_dis is None

    # Tuple annual_distributions is accepted directly without silent schedule rebuild
    tuple_sched = tuple(
        copy.deepcopy(run["equity_distribution"]["annual_distributions"])
    )
    ed_tuple = {
        **dict(run["equity_distribution"]),
        "annual_distributions": tuple_sched,
    }
    ts_tuple, warn_tuple = _build_three_statement_result(
        cfg,
        run["debt_result"],
        run["annual_rows"],
        equity_distribution=ed_tuple,
    )
    assert ts_tuple is not None and warn_tuple is None

    # Verify tuple schedule is consumed directly (not rebuilt via build_equity_distribution_schedule)
    perturbed_rows = copy.deepcopy(run["equity_distribution"]["annual_distributions"])
    perturbed_rows[0]["equity_distribution_usd"] += 500_000.0
    run_with_perturbed_tuple = {
        "annual_rows": list(run["annual_rows"]),
        "debt_result": dict(run["debt_result"]),
        "equity_distribution": {
            **dict(run["equity_distribution"]),
            "annual_distributions": tuple(perturbed_rows),
        },
    }
    ts_from_tuple = build_three_statement_from_run(run_with_perturbed_tuple, cfg)
    assert ts_from_tuple is not None
    assert -ts_from_tuple.cash_flow[0].distributions == pytest.approx(
        perturbed_rows[0]["equity_distribution_usd"], rel=1e-12
    )


def test_blocking_2_apply_receivables_lag_refusal_has_zero_side_effects() -> None:
    from analytics.scenario_loader import load_scenario_config
    from finance.cashflow_v14 import build_annual_rows

    cfg = dict(load_scenario_config(LENDER_YAML))
    cfg["cashflow"] = {
        **dict(cfg.get("cashflow") or {}),
        "monthly": {"cod_month": 1, "receivable_days": 30},
    }
    rows = build_annual_rows(cfg)
    assert len(rows) >= 2
    rows[1]["fx_rate"] = 0.0
    snapshot = copy.deepcopy(rows)

    hedge = SimpleNamespace(hedge_ratio=0.0, spread=0.0, forward_curve=())
    with pytest.raises(ValueError, match="FX rate"):
        apply_receivables_lag(rows, cfg, hedge)

    assert rows == snapshot


@pytest.mark.parametrize(
    "np_fx",
    [np.float32(333.75), np.int64(334), np.int32(334)],
)
def test_non_blocking_1_numpy_real_scalars_accepted_and_complex_rejected(
    np_fx: Any,
) -> None:
    ts = build_three_statement(
        _sample_three_statement_rows(np_fx),
        debt_drawn=400_000.0,
        gross_capitalised_cost=400_000.0,
        currency="USD",
    )
    assert ts.income_statement[0].revenue == pytest.approx(
        333_790_000.0 / float(np_fx), rel=1e-12
    )

    split_params: Dict[str, Any] = {
        "opex_usd_per_year": 1_000_000.0,
        "opex_vat_pct": 0.0,
        "opex_usd_share": 0.50,
        "opex_lkr_base_fx": np_fx,
        "opex_usd_escalation_pct": 0.0,
        "opex_lkr_escalation_pct": 0.0,
    }
    opex_usd, opex_lkr = opex_for_year(split_params, 0, np_fx)
    assert opex_usd == pytest.approx(1_000_000.0, rel=1e-12)
    assert opex_lkr == pytest.approx(1_000_000.0 * float(np_fx), rel=1e-12)

    cf = _derive_cfads_series([{"cfads_final_lkr": 334_000_000.0, "fx_rate": np_fx}])
    assert cf[0] == pytest.approx(334_000_000.0 / float(np_fx), rel=1e-12)

    # Complex number rejected across all 4 FX validation helpers
    bad_complex: Any = complex(333.79, 0.0)
    with pytest.raises(ValueError):
        build_three_statement(
            _sample_three_statement_rows(bad_complex),
            debt_drawn=400_000.0,
            gross_capitalised_cost=400_000.0,
            currency="USD",
        )
    with pytest.raises(ValueError):
        opex_for_year(split_params, 0, bad_complex)
    with pytest.raises(ValueError):
        _derive_cfads_series(
            [{"cfads_final_lkr": 334_000_000.0, "fx_rate": bad_complex}]
        )
    hedge = SimpleNamespace(hedge_ratio=0.0, spread=0.0, forward_curve=())
    with pytest.raises(ValueError):
        apply_receivables_lag(
            [
                {
                    "fx_rate": bad_complex,
                    "generation_revenue_lkr": 100.0,
                    "bess_revenue_lkr": 0.0,
                    "cfads_final_lkr": 100.0,
                    "cfads_risk_adjusted_lkr": 100.0,
                    "cfads_usd": 1.0,
                }
            ],
            {"cashflow": {"monthly": {"cod_month": 1, "receivable_days": 30}}},
            hedge,
        )
