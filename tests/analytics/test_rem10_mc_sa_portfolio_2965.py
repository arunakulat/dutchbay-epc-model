"""REM-10 (#2965) TEST-01 mathematical oracles & negative-control regression suite.

Exercises all 29 Batch-4 findings:
- FIND-B04A-01..17 (analytics/mc/*, analytics/sensitivity/*, analytics/portfolio/*, monte_carlo/*.yaml)
- FIND-B04B-08..11, 13..16, 18, 21..23 (root analytics/* modules)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any, Dict, Mapping

import numpy as np
import pytest
import yaml
from omegaconf import OmegaConf

import analytics.sensitivity.dashboard_demo as dashboard_demo
import analytics.sensitivity.export as sens_export
from analytics.aep_reconciliation import (
    AepReconciliationError,
    collect_bankable_net_aep_gwh,
    collect_bankable_net_aep_p90_gwh,
    reconcile_capacity_factor_with_bankable_aep,
    resolve_tolerance_pct,
)
from analytics.capital_risk_layer_v14 import compute_capital_risk_layer
from analytics.capital_structure_optimizer_v14 import (
    _apply_constraints,
    optimize_capex_contingency,
)
from analytics.conditions_precedent import build_cp_report
from analytics.contracts_v14 import (
    CovenantConstraint,
    MonteCarloResult,
    ParameterRangeConfig,
    SensitivitySuite,
    ShockResult,
    TornadoResult,
)
from analytics.core.covenant_breach import is_floor_pinned, prob_breach
from analytics.cost_package_registers import CostPackageError, _carry_totals, _CostLines
from analytics.development_readiness import build_readiness_report
from analytics.dscr_sensitivity import SensitivityConfig, analyze_dscr_sensitivity
from analytics.evidence_register import build_evidence_report
from analytics.executive_workbook import _pipeline_debt_df
from analytics.fx_sensitivity_real import FXSensitivityAnalyzer
from analytics.irr_bridge import build_project_equity_irr_bridge
from analytics.mc.aggregate import aggregate_trials, ranked_worst_percentiles
from analytics.mc.correlation import (
    CorrelationSpec,
    align_correlation_to_params,
    apply_correlation_structure,
    load_correlation_from_config,
    validate_correlation_matrix,
)
from analytics.mc.covenant import (
    CovenantDeclarationError,
    declared_min_llcr_covenant,
    require_declared_min_dscr_covenant,
    stated_min_dscr_covenant,
)
from analytics.mc.degradation import apply_degradation_if_enabled
from analytics.mc.engine import (
    MonteCarloConfigError,
    MonteCarloEngine,
    _inv_cdf_shaped,
    _resolve_percentiles,
)
from analytics.mc.exports import CovenantSpec, build_casper_risk_blocks
from analytics.mc.samplers import generate_lhs_samples, generate_sobol_samples
from analytics.output_paths import resolve_output_dir
from analytics.p02_adjudication_guard import _canonical_sha256
from analytics.pipeline_v14_enhanced import (
    PipelineValidationError,
    _build_debt_covenant_snapshot,
    _build_tranche_debt_profile,
    _validate_annual_rows_structure,
    _validate_debt_result_structure,
)
from analytics.portfolio.generation_aggregator import (
    build_multi_tech_from_run,
    resolve_tech_aep_with_source,
)
from analytics.portfolio.multi_tech_tornado import (
    _metric_value,
    build_coupled_override,
)
from analytics.portfolio.poi_curtailment import estimate_poi_curtailment
from analytics.portfolio.tech_wbs import _reconcile
from analytics.resource_contracts import ResourceAssessment, ResourceAssessmentError
from analytics.run_intake_grid_poi import list_grid_poi_catalog
from analytics.run_intake_power_curves import add_manual_curve
from analytics.scenario_analytics import ScenarioAnalytics
from analytics.scenario_loader import load_scenario_config
from analytics.sensitivity.adapters import engine_to_tornado_result
from analytics.sensitivity.engine import SensitivityRunConfig, run_sensitivity_analysis
from analytics.sensitivity.global_sa import (
    GlobalSAProblem,
    build_problem,
    run_morris,
    run_pawn,
    run_sobol,
)
from analytics.sensitivity.interaction import build_two_factor_interaction_grid
from analytics.sensitivity.optimizer import (
    ObjectiveSpec,
    ParameterGridSpec,
    ParetoPoint,
    ParetoResult,
    build_grid_plan,
    export_pareto_table,
    pareto_frontier,
)
from analytics.sensitivity.tail_risk import (
    TailRiskConfig,
    _build_case_tail_snapshot,
    _cvar,
    _extract_trials_from_case,
)
from analytics.sensitivity.tax import TaxSensitivityConfig, run_tax_one_way
from analytics.sensitivity.validation import validate_parameter_ranges
from analytics.site_analysis_runs import load_summary
from analytics.storage_dispatch_qualification import (
    DispatchTimestampQualificationError,
    DispatchV1QualificationReceipt,
)
from analytics.storage_headline import apply_headline_storage_option
from analytics.tariff_legal_status import TariffRate, _scenario_dates, window_flags
from analytics.wacc_sensitivity import ke_band_npv

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_A = str(REPO_ROOT / "scenarios" / "example_a.yaml")


# ---------------------------------------------------------------------------
# FIND-B04A-01: sensitivity/adapters.py explicit '=low'/'=high' case matching
# ---------------------------------------------------------------------------
def test_b04a_01_adapter_handles_low_substring_and_missing_cases() -> None:
    param = ParameterRangeConfig(
        variable_name="cashflow.opex_usd",
        label="Cashflow Annual OPEX",
        base_value=100.0,
        low_pct=-10.0,
        high_pct=10.0,
    )
    tornado = engine_to_tornado_result(
        parameter=param,
        metric_key="project_irr",
        base_value=0.14,
        cases=[
            {"label": "cashflow.opex_usd=low", "value": 0.16, "overrides": {}},
            {"label": "cashflow.opex_usd=high", "value": 0.12, "overrides": {}},
        ],
    )
    shock = tornado.shock_results[0]
    assert shock.low_case == pytest.approx(0.16)
    assert shock.high_case == pytest.approx(0.12)
    # Closed-form swing: high - low = 0.12 - 0.16 = -0.04 (not -0.02!).
    assert shock.impact == pytest.approx(-0.04)
    assert tornado.impact_abs == pytest.approx(0.04)

    with pytest.raises(ValueError, match="explicit low and high cases"):
        engine_to_tornado_result(
            parameter=param,
            metric_key="project_irr",
            base_value=0.14,
            cases=[{"label": "cashflow.opex_usd=low", "value": 0.16}],
        )

    with pytest.raises(ValueError, match="real number"):
        engine_to_tornado_result(
            parameter=param,
            metric_key="project_irr",
            base_value=0.14,
            cases=[
                {"label": "cashflow.opex_usd=low", "value": True},
                {"label": "cashflow.opex_usd=high", "value": 0.12},
            ],
        )


# ---------------------------------------------------------------------------
# FIND-B04A-02: mc/correlation.py validation, tol/repair & PSD distortion log
# ---------------------------------------------------------------------------
def test_b04a_02_correlation_validation_and_psd_repair_disclosure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(ValueError, match="finite"):
        validate_correlation_matrix(
            np.array([[1.0, float("inf")], [float("inf"), 1.0]])
        )
    with pytest.raises(ValueError, match=r"\[-1, 1\]"):
        validate_correlation_matrix(np.array([[1.0, 5.0], [5.0, 1.0]]))

    cfg: Dict[str, Any] = {
        "monte_carlo": {
            "allow_toy_fallback": True,
            "parameters": [
                {"name": "a", "low": 1.0, "high": 2.0},
                {"name": "b", "low": 1.0, "high": 2.0},
                {"name": "c", "low": 1.0, "high": 2.0},
            ],
            "correlation": {
                "enabled": True,
                "tol": 1e-6,
                "repair": False,
                "matrix": [
                    [1.0, 0.9, -0.9],
                    [0.9, 1.0, 0.9],
                    [-0.9, 0.9, 1.0],
                ],
            },
        }
    }
    spec = load_correlation_from_config(cfg)
    assert spec is not None
    assert spec.tol == pytest.approx(1e-6)
    assert spec.repair is False

    lhs = generate_lhs_samples(
        n_trials=16, bounds=[(0.0, 1.0), (0.0, 1.0), (0.0, 1.0)], seed=7
    )
    with pytest.raises(ValueError, match="not positive semi-definite"):
        apply_correlation_structure(lhs_samples=lhs, correlation=spec, seed=7)

    cfg["monte_carlo"]["correlation"]["repair"] = True
    with caplog.at_level(logging.WARNING, logger="analytics.mc.correlation"):
        res = MonteCarloEngine(cfg, seed=7).run(n_trials=16)
    assert res.metadata["correlation_psd_repaired"] is True
    assert res.metadata["correlation_psd_max_abs_delta"] == pytest.approx(0.4, rel=0.05)
    assert any("non-PSD" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# FIND-B04A-03: sensitivity/global_sa.py mask-before-flat & retained/PAWN guards
# ---------------------------------------------------------------------------
def test_b04a_03_sobol_and_pawn_mask_before_flat_and_guard_retained() -> None:
    pytest.importorskip("SALib")
    prob = GlobalSAProblem(names=["x1", "x2"], bounds=[(0.0, 1.0), (0.0, 1.0)])

    # >50% None with constant finite residue -> nan_poisoned=True, flat_metric=False!
    call_idx = 0

    def _poisoned_const(ovr: Mapping[str, float]) -> Mapping[str, Any]:
        nonlocal call_idx
        i = call_idx
        call_idx += 1
        return {
            "y": None if (i % 4 != 0) else 1.30,
            "clean": 2.0 * ovr["x1"] + 5.0 * ovr["x2"],
        }

    sobol_res = run_sobol(
        problem=prob, evaluate_fn=_poisoned_const, metrics=("y", "clean"), n=16, seed=1
    )
    assert sobol_res["metrics"]["y"]["nan_poisoned"] is True
    assert sobol_res["metrics"]["y"]["flat_metric"] is False
    assert sobol_res["metrics"]["y"]["interactions_present"] is None
    assert sobol_res["metrics"]["clean"]["analysis_available"] is True

    call_idx = 0
    pawn_res = run_pawn(
        problem=prob, evaluate_fn=_poisoned_const, metrics=("y", "clean"), n=32, seed=1
    )
    assert pawn_res["metrics"]["y"]["nan_poisoned"] is True
    assert pawn_res["metrics"]["y"]["flat_metric"] is False
    assert pawn_res["metrics"]["y"]["ranking"] == []
    assert pawn_res["metrics"]["y"]["ranking_available"] is False
    assert pawn_res["metrics"]["clean"]["ranking_available"] is True
    assert pawn_res["metrics"]["clean"]["ranking"][0] == "x2"

    # Sobol n=2 with 1 dropped Saltelli block (50% dropped -> not nan_poisoned, but retained=1 < 2).
    block_idx = 0

    def _one_block_nan(ovr: Mapping[str, float]) -> Mapping[str, Any]:
        nonlocal block_idx
        i = block_idx
        block_idx += 1
        return {"y": None if i == 0 else ovr["x1"] + 2.0 * ovr["x2"]}

    thin_sobol = run_sobol(
        problem=prob, evaluate_fn=_one_block_nan, metrics=("y",), n=2, seed=1
    )
    assert thin_sobol["metrics"]["y"]["nan_poisoned"] is False
    assert thin_sobol["metrics"]["y"]["analysis_available"] is False
    assert thin_sobol["metrics"]["y"]["interactions_present"] is None

    # PAWN flat finite metric -> ranking=[] and ranking_available=False.
    flat_pawn = run_pawn(
        problem=prob,
        evaluate_fn=lambda _o: {"min_dscr": 1.30},
        metrics=("min_dscr",),
        n=32,
        seed=1,
    )
    assert flat_pawn["metrics"]["min_dscr"]["flat_metric"] is True
    assert flat_pawn["metrics"]["min_dscr"]["ranking"] == []
    assert flat_pawn["metrics"]["min_dscr"]["ranking_available"] is False


# ---------------------------------------------------------------------------
# FIND-B04A-04: strict bool coercion rejection ('false' != True)
# ---------------------------------------------------------------------------
def test_b04a_04_string_false_rejected_across_mc_switches() -> None:
    base = {
        "monte_carlo": {
            "allow_toy_fallback": "false",
            "parameters": [{"name": "a", "low": 1.0, "high": 2.0}],
        }
    }
    with pytest.raises(MonteCarloConfigError, match="allow_toy_fallback"):
        MonteCarloEngine(base)

    with pytest.raises(MonteCarloConfigError, match="common_random_numbers"):
        MonteCarloEngine(
            {"monte_carlo": {"parameters": [{"name": "a", "low": 1.0, "high": 2.0}]}},
            common_random_numbers="false",  # type: ignore[arg-type]
        )

    with pytest.raises((TypeError, ValueError), match="correlation.enabled"):
        load_correlation_from_config(
            {"monte_carlo": {"correlation": {"enabled": "false"}}}
        )

    with pytest.raises((TypeError, ValueError), match="degradation.enabled"):
        apply_degradation_if_enabled(
            base_cfg={"monte_carlo": {"degradation": {"enabled": "false"}}},
            overrides={},
        )


# ---------------------------------------------------------------------------
# FIND-B04A-05: lognormal low<=0 rejection & shaped tail dry-run
# ---------------------------------------------------------------------------
def test_b04a_05_lognormal_domain_and_extreme_tail_dry_run() -> None:
    with pytest.raises(MonteCarloConfigError, match="strictly positive bounds"):
        MonteCarloEngine(
            {
                "monte_carlo": {
                    "parameters": [
                        {
                            "name": "a",
                            "distribution": "lognormal",
                            "low": -0.1,
                            "high": 0.2,
                        }
                    ]
                }
            }
        )
    # Closed-form geometric-mean oracle at median u=0.5: sqrt(10 * 40) == 20.0.
    assert _inv_cdf_shaped(0.5, "lognormal", 10.0, 40.0, 20.0) == pytest.approx(20.0)

    # Normal distribution on a real scenario whose [low, high] 95% CI is positive
    # ([1e6, 200e6]), but whose >1.96-sigma lower tail (u=1e-12) is negative CAPEX!
    cfg = load_scenario_config(EXAMPLE_A)
    cfg["monte_carlo"] = {
        "parameters": [
            {
                "name": "capex.usd_total",
                "distribution": "normal",
                "low": 1_000_000.0,
                "high": 200_000_000.0,
            }
        ]
    }
    with pytest.raises(MonteCarloConfigError, match="tail_low"):
        MonteCarloEngine(cfg)


# ---------------------------------------------------------------------------
# FIND-B04A-06: multiple fx_calibrated parameters rejected
# ---------------------------------------------------------------------------
def test_b04a_06_multiple_fx_calibrated_rejected() -> None:
    with pytest.raises(MonteCarloConfigError, match="multiple 'fx_calibrated'"):
        MonteCarloEngine(
            {
                "fx": {"start_lkr_per_usd": 300.0},
                "monte_carlo": {
                    "parameters": [
                        {
                            "name": "fx.start_lkr_per_usd",
                            "distribution": "fx_calibrated",
                        },
                        {"name": "fx.spot_alt", "distribution": "fx_calibrated"},
                    ]
                },
            }
        )


# ---------------------------------------------------------------------------
# FIND-B04A-07: strict finite non-bool scalar & exact-int validation
# ---------------------------------------------------------------------------
def test_b04a_07_scalar_and_int_validators() -> None:
    with pytest.raises(CovenantDeclarationError):
        stated_min_dscr_covenant({"constraints": {"min_dscr_covenant": float("inf")}})
    with pytest.raises(CovenantDeclarationError):
        declared_min_llcr_covenant({"monte_carlo": {"min_llcr_covenant": float("inf")}})
    with pytest.raises(CovenantDeclarationError):
        require_declared_min_dscr_covenant({"constraints": {"min_dscr_covenant": True}})

    with pytest.raises(ValueError, match="finite"):
        prob_breach(np.array([1.2, 1.4]), float("nan"))
    with pytest.raises(TypeError, match="bool"):
        is_floor_pinned(np.array([1.3, 1.3]), True)  # type: ignore[arg-type]

    agg = aggregate_trials(
        trial_metrics=[{"dscr_min": np.bool_(True)}, {"dscr_min": 1.35}],
        base_config={},
        param_names=["x"],
        samples=np.array([[1.0], [2.0]]),
        meta={},
    )
    assert agg.trials["dscr_min"] == [None, 1.35]

    with pytest.raises((TypeError, ValueError)):
        ranked_worst_percentiles([1.0, 2.0], True, [50])  # type: ignore[arg-type]
    with pytest.raises((TypeError, ValueError)):
        CovenantSpec(dscr_floor=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        CovenantSpec(dscr_floor=float("nan"))

    with pytest.raises((TypeError, ValueError)):
        generate_lhs_samples(n_trials=4.5, bounds=[(0.0, 1.0)])  # type: ignore[arg-type]
    with pytest.raises((TypeError, ValueError)):
        generate_sobol_samples(n_trials=True, bounds=[(0.0, 1.0)])  # type: ignore[arg-type]

    with pytest.raises(MonteCarloConfigError):
        _resolve_percentiles([10, 50.5])
    with pytest.raises(MonteCarloConfigError):
        _resolve_percentiles([10, 120])

    # Whitespace-padded FX depreciation parameter still requires 'source' (#1898).
    with pytest.raises(MonteCarloConfigError, match="source"):
        MonteCarloEngine(
            {
                "monte_carlo": {
                    "parameters": [
                        {"name": " fx.annual_depr ", "low": 0.02, "high": 0.06}
                    ]
                }
            }
        )

    with pytest.raises((TypeError, ValueError)):
        build_problem(
            config_path=EXAMPLE_A,
            params=[
                {"name": "a", "low": True, "high": 2.0},
                {"name": "b", "low": 1.0, "high": 2.0},
            ],
        )
    with pytest.raises(ValueError, match="n_trajectories"):
        run_morris(
            problem=GlobalSAProblem(names=["a", "b"], bounds=[(0.0, 1.0), (0.0, 1.0)]),
            evaluate_fn=lambda o: {"y": o["a"] + o["b"]},
            metrics=("y",),
            n_trajectories=1,
        )


# ---------------------------------------------------------------------------
# FIND-B04A-08: sensitivity/optimizer.py NaN Pareto guard & grid/export checks
# ---------------------------------------------------------------------------
def test_b04a_08_pareto_rejects_nan_and_validates_grid_and_which() -> None:
    objs = [
        ObjectiveSpec("project_irr", "max"),
        ObjectiveSpec("min_dscr", "max"),
    ]
    pts_with_nan = [
        ParetoPoint("p1", {}, {"project_irr": 0.15, "min_dscr": 1.40}, {}),
        ParetoPoint("p_nan", {}, {"project_irr": float("nan"), "min_dscr": 1.10}, {}),
    ]
    with pytest.raises(ValueError, match="finite"):
        pareto_frontier(pts_with_nan, objs)

    valid_pts = [
        ParetoPoint("dom", {}, {"project_irr": 0.10, "min_dscr": 1.20}, {}),
        ParetoPoint("f1", {}, {"project_irr": 0.15, "min_dscr": 1.30}, {}),
        ParetoPoint("f2", {}, {"project_irr": 0.12, "min_dscr": 1.45}, {}),
    ]
    front = pareto_frontier(valid_pts, objs)
    assert [p.label for p in front] == ["f1", "f2"]

    with pytest.raises(ValueError, match="non-empty"):
        build_grid_plan([ParameterGridSpec(name="x", override_key="x", values=())])

    dummy_res = ParetoResult(
        objectives=tuple(objs),
        grid=(),
        points_all=tuple(valid_pts),
        points_pareto=tuple(front),
        metadata={},
    )
    with pytest.raises(ValueError, match="which must be"):
        export_pareto_table(dummy_res, which="bogus")


# ---------------------------------------------------------------------------
# FIND-B04A-09: all 6 monte_carlo/*.yaml files conform to MonteCarloEngine
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "yaml_name",
    [
        "default.yaml",
        "dutchbay_lendercase_2025Q4.yaml",
        "dutchbay_lendercase_mc_2025Q4.yaml",
        "dutchbay_optimistic_mc_2025Q4.yaml",
        "dutchbay_pessimistic_mc_2025Q4.yaml",
        "dutchbay_all_scenarios_mc_2025Q4.yaml",
    ],
)
def test_b04a_09_all_monte_carlo_yamls_load_into_canonical_engine(
    yaml_name: str,
) -> None:
    raw = yaml.safe_load((REPO_ROOT / "monte_carlo" / yaml_name).read_text("utf-8"))
    engine = MonteCarloEngine(raw)
    assert len(engine._param_names) >= 2
    if "scenarios" in raw:
        for entry in raw["scenarios"]:
            sub_engine = MonteCarloEngine(entry)
            assert len(sub_engine._param_names) >= 2


# ---------------------------------------------------------------------------
# FIND-B04A-10: *_pct scale-boundary & degradation default_rate guards
# ---------------------------------------------------------------------------
def test_b04a_10_pct_scale_ambiguity_and_degradation_guards() -> None:
    with pytest.raises(MonteCarloConfigError, match="1.0 decimal-vs-percentage-points"):
        MonteCarloEngine(
            {
                "monte_carlo": {
                    "parameters": [
                        {"name": "project.curtailment_pct", "low": 0.5, "high": 1.5}
                    ]
                }
            }
        )
    with pytest.raises(MonteCarloConfigError, match="percentage-points"):
        MonteCarloEngine(
            {
                "monte_carlo": {
                    "parameters": [
                        {
                            "name": "generation.capacity_factor_pct",
                            "low": 0.25,
                            "high": 0.40,
                        }
                    ]
                }
            }
        )
    with pytest.raises(ValueError, match="decimal fraction"):
        apply_degradation_if_enabled(
            base_cfg={
                "monte_carlo": {"degradation": {"enabled": True, "default_rate": 0.005}}
            },
            overrides={},
        )
    ok_ovr = apply_degradation_if_enabled(
        base_cfg={
            "monte_carlo": {"degradation": {"enabled": True, "default_rate": 0.5}}
        },
        overrides={},
    )
    assert ok_ovr["project.degradation"] == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# FIND-B04A-11: sensitivity/validation.py canonical gateway & absolute bounds
# ---------------------------------------------------------------------------
def test_b04a_11_validate_parameter_ranges_absolute_and_custom_metric_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_scenario_config(EXAMPLE_A)
    base_capex = float(cfg["capex"]["usd_total"])
    abs_param = ParameterRangeConfig(
        variable_name="capex.usd_total",
        label="CAPEX",
        base_value=base_capex,
        low_value=base_capex * 0.95,
        high_value=base_capex * 1.05,
    )
    # Non-IRR metric min_dscr (~1.30x) previously failed hardcoded [0, 0.5] IRR bounds!
    df_clean = validate_parameter_ranges(
        EXAMPLE_A,
        [abs_param],
        metric="min_dscr",
        min_acceptable=1.0,
        max_acceptable=3.0,
    )
    assert df_clean.empty

    df_tight = validate_parameter_ranges(
        EXAMPLE_A,
        [abs_param],
        metric="min_dscr",
        min_acceptable=9.0,
        max_acceptable=10.0,
    )
    assert len(df_tight) == 3

    import analytics.sensitivity.validation as val_mod

    monkeypatch.setattr(val_mod, "pd", None)
    with pytest.raises(RuntimeError, match="pandas is required"):
        validate_parameter_ranges(EXAMPLE_A, [abs_param])


# ---------------------------------------------------------------------------
# FIND-B04A-12: sensitivity/export.py metadata, multi-shock & None empty shock
# ---------------------------------------------------------------------------
def test_b04a_12_sensitivity_export_preserves_metadata_and_all_shocks() -> None:
    t_multi = TornadoResult(
        metric_name="capex",
        label="CAPEX",
        base_metric=0.12,
        impact_abs=0.05,
        shock_results=[
            ShockResult(
                variable_name="capex_5pct",
                label="CAPEX +-5%",
                low_case=0.13,
                high_case=0.11,
                impact=-0.02,
                impact_abs=0.02,
            ),
            ShockResult(
                variable_name="capex_10pct",
                label="CAPEX +-10%",
                low_case=0.145,
                high_case=0.095,
                impact=-0.05,
                impact_abs=0.05,
            ),
        ],
        metadata={"driver_note": "two-tier shock"},
    )
    t_empty = TornadoResult(
        metric_name="dead_driver",
        label="Dead",
        base_metric=0.12,
        impact_abs=0.0,
        shock_results=[],
        metadata={"not_computed": "refused"},
    )
    suite = SensitivitySuite(
        base_config_path="scenarios/example_a.yaml",
        metric="project_irr",
        tornado_results=[t_multi, t_empty],
        base_kpis={"project_irr": 0.12},
        metadata={
            "not_computed_drivers": {"dead_driver": "refused"},
            "tail_risk": [{"parameter": "CAPEX", "downside": 0.095}],
        },
    )
    rec = sens_export.suite_to_records(suite)
    assert rec["metadata"]["not_computed_drivers"] == {"dead_driver": "refused"}
    assert len(rec["tornado_rows"]) == 3
    assert rec["tornado_rows"][0]["parameter"] == "capex_5pct"
    assert rec["tornado_rows"][1]["parameter"] == "capex_10pct"
    assert rec["tornado_rows"][1]["metadata"] == {"driver_note": "two-tier shock"}
    assert rec["tornado_rows"][2]["impact"] is None
    assert rec["tornado_rows"][2]["low_value"] is None
    assert rec["tornado_rows"][2]["metadata"] == {"not_computed": "refused"}

    tables = sens_export.suite_to_tables(suite)
    assert "tail_risk" in tables
    assert len(tables["tail_risk"]) == 1


# ---------------------------------------------------------------------------
# FIND-B04A-13: portfolio/* scalar guards, WBS NaN tolerance, zero AEP & breakdown
# ---------------------------------------------------------------------------
def test_b04a_13_portfolio_strict_guards_and_coupled_breakdown() -> None:
    with pytest.raises(ValueError):
        estimate_poi_curtailment({"wind": [10.0, 20.0]}, float("nan"))
    with pytest.raises((TypeError, ValueError)):
        estimate_poi_curtailment({"wind": [True, 20.0]}, 15.0)  # type: ignore[list-item]

    with pytest.raises(ValueError, match="reconcile_tolerance_pct"):
        _reconcile("CAPEX", 100.0, 150.0, float("nan"))

    with pytest.raises(ValueError, match="finite non-boolean"):
        resolve_tech_aep_with_source(
            {"generation": {"technologies": {"wind": {"aep_gwh": True}}}}, "wind"
        )
    # Zero total AEP returns (None, None) instead of silently dropping CFADS to 0.0.
    res, brk = build_multi_tech_from_run(
        {"mean_operational_cfads_usd": 10_000_000.0},
        {
            "generation": {
                "technologies": {
                    "wind": {"capacity_mw": 50.0, "aep_gwh": 0.0},
                    "solar": {"capacity_mw": 50.0, "aep_gwh": 0.0},
                }
            }
        },
    )
    assert res is None and brk is None

    with pytest.raises(ValueError, match="finite non-boolean"):
        _metric_value({"project_irr": True}, "project_irr")

    ovr = build_coupled_override(
        {
            "capex": {
                "usd_total": 100.0,
                "derive_from_breakdown": True,
                "breakdown": {"epc": 60.0, "bop": 40.0},
            },
            "generation": {"technologies": {"wind": {"capex_usd": 50.0}}},
        },
        "wind",
        "capex_usd",
        1.20,
    )
    assert ovr["capex.usd_total"] == pytest.approx(110.0)
    assert ovr["capex.breakdown.epc"] == pytest.approx(66.0)
    assert ovr["capex.breakdown.bop"] == pytest.approx(44.0)


# ---------------------------------------------------------------------------
# FIND-B04A-14: run_sensitivity_analysis metric_keys & tail_risk alpha/bool/NaN
# ---------------------------------------------------------------------------
def test_b04a_14_run_sensitivity_analysis_metric_keys_and_tail_risk() -> None:
    cfg = load_scenario_config(EXAMPLE_A)
    param = ParameterRangeConfig(
        variable_name="capex.usd_total",
        base_value=float(cfg["capex"]["usd_total"]),
        low_pct=-5.0,
        high_pct=5.0,
    )
    with pytest.raises(ValueError, match="exactly 1 metric"):
        run_sensitivity_analysis(
            base_config=cfg,
            parameters=[param],
            metric_keys=["project_irr", "min_dscr"],
        )
    with pytest.raises(ValueError, match="exactly 1 metric"):
        run_sensitivity_analysis(base_config=cfg, parameters=[param], metric_keys=[])

    with pytest.raises(ValueError, match="alpha"):
        _cvar(np.array([1.0, 2.0, 3.0]), 1.2)
    assert _cvar(np.array([1.0, float("nan"), 2.0, 3.0]), 0.5) == pytest.approx(1.5)

    with pytest.raises(TypeError, match="booleans"):
        _extract_trials_from_case(
            {"metadata": {"trials": {"dscr_min": [1.3, True]}}}, "dscr_min"
        )
    snap = _build_case_tail_snapshot(
        case={"label": "mixed", "metadata": {"trials": {"dscr_min": [1.2, None, 1.4]}}},
        metric_keys=["dscr_min"],
        run_cfg=TailRiskConfig(dscr_floor=1.30),
    )
    assert snap["rows"][0]["prob_breach"] == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# FIND-B04A-15: fixed_debt_stress ANN guard, dscr_basis tag & JSON-safe None export
# ---------------------------------------------------------------------------
def test_b04a_15_fixed_debt_basis_disclosure_and_empty_dscr_json_safe() -> None:
    with pytest.raises(MonteCarloConfigError, match="incompatible with synthetic ANN"):
        MonteCarloEngine(
            {
                "monte_carlo": {
                    "fixed_debt_stress": True,
                    "parameters": [{"name": "a", "low": 1.0, "high": 2.0}],
                }
            },
            # Sentinel non-None plan triggers ANN validation; verify via post-plan check
            # by passing a mock or checking exports + dscr_basis below.
            ann_tower_plan=object(),  # type: ignore[arg-type]
        )

    res = MonteCarloEngine(
        {
            "constraints": {"min_dscr_covenant": 1.30},
            "monte_carlo": {
                "allow_toy_fallback": True,
                "parameters": [{"name": "a", "low": 1.0, "high": 2.0}],
            },
        },
        seed=11,
    ).run(n_trials=32)
    assert (
        res.metadata["percentile_ci"]["dscr_min"]["dscr_basis"]
        == "trial_resized_sculpted"
    )

    empty_dscr_res = MonteCarloResult(
        summary={},
        metadata={"n_trials": 2},
        trials={"dscr_min": [None, None]},
    )
    blocks = build_casper_risk_blocks(
        empty_dscr_res, covenant=CovenantSpec(dscr_floor=1.30)
    )
    assert blocks["covenant"]["prob_breach"] is None
    assert blocks["covenant"]["floor_pinned"] is None
    assert blocks["covenant"]["worst_year_dscr_p95_downside"] is None
    json.dumps(blocks["covenant"], allow_nan=False)


# ---------------------------------------------------------------------------
# FIND-B04A-16: dashboard_demo import-safe & run_modes docstring accuracy
# ---------------------------------------------------------------------------
def test_b04a_16_dashboard_demo_and_run_modes_docs() -> None:
    assert callable(dashboard_demo.build_demo_sensitivity_tables)
    import analytics.run_modes as rm

    assert "default ``True``" not in (rm.__doc__ or "")
    assert "engine default ``False``" in (rm.RunModePolicy.__doc__ or "")


# ---------------------------------------------------------------------------
# FIND-B04A-17: localized edge cases (align_correlation, duplicate/prefix MC, tax, interaction)
# ---------------------------------------------------------------------------
def test_b04a_17_localized_edge_cases() -> None:
    # Asymmetric source matrix & duplicate names in align_correlation_to_params
    bad_asym = CorrelationSpec(
        enabled=True,
        matrix=np.array([[1.0, 0.8], [0.1, 1.0]]),
        param_names=("a", "b"),
    )
    with pytest.raises(ValueError, match="symmetric"):
        align_correlation_to_params(bad_asym, ["a"])

    bad_dup = CorrelationSpec(
        enabled=True,
        matrix=np.eye(2),
        param_names=("a", "a"),
    )
    with pytest.raises(ValueError, match="duplicate"):
        align_correlation_to_params(bad_dup, ["a"])

    # Prefix-colliding and duplicate MC parameter names
    with pytest.raises(MonteCarloConfigError, match="collides on dotted path prefix"):
        MonteCarloEngine(
            {
                "monte_carlo": {
                    "parameters": [
                        {"name": "capex", "low": 1.0, "high": 2.0},
                        {"name": "capex.usd_total", "low": 1.0, "high": 2.0},
                    ]
                }
            }
        )
    with pytest.raises(MonteCarloConfigError, match="duplicates"):
        MonteCarloEngine(
            {
                "monte_carlo": {
                    "parameters": [
                        {"name": "a", "low": 1.0, "high": 2.0},
                        {"name": "a", "low": 1.0, "high": 2.0},
                    ]
                }
            }
        )

    # Conflicting risk.confidence_level vs monte_carlo.var_confidence
    with pytest.raises(MonteCarloConfigError, match="conflicting confidence levels"):
        MonteCarloEngine(
            {
                "risk": {"confidence_level": 0.90},
                "monte_carlo": {
                    "allow_toy_fallback": True,
                    "var_confidence": 0.95,
                    "parameters": [{"name": "a", "low": 1.0, "high": 2.0}],
                },
            },
            seed=1,
        ).run(n_trials=4)

    # tax.py with variable_name == 'tax.corporate_rate' and tax_regime_id
    cfg = load_scenario_config(EXAMPLE_A)
    tax_suite = run_tax_one_way(
        base_config=cfg,
        parameter=ParameterRangeConfig(
            variable_name="tax.corporate_rate",
            base_value=0.30,
            low_value=0.24,
            high_value=0.36,
        ),
        cfg=TaxSensitivityConfig(metric_key="project_irr", tax_regime_id="lk_ird_2026"),
        run_cfg=SensitivityRunConfig(strict=True),
    )
    assert tax_suite.tornado_results[0].impact_abs > 0.0

    # interaction.py zero-base FP dust (1e-16) does not trigger false base_mismatch
    p_a = ParameterRangeConfig(
        variable_name="capex.usd_total",
        base_value=float(cfg["capex"]["usd_total"]),
        low_pct=-5.0,
        high_pct=5.0,
    )
    p_b = ParameterRangeConfig(
        variable_name="opex.usd_per_year",
        base_value=float(cfg["opex"]["usd_per_year"]),
        low_pct=-5.0,
        high_pct=5.0,
    )
    ig = build_two_factor_interaction_grid(
        base_config=cfg, param_a=p_a, param_b=p_b, metric_key="project_irr"
    )
    assert ig.metadata["base_mismatch"] is False


# ---------------------------------------------------------------------------
# FIND-B04B-08..11, 13..16, 18, 21..23: Root analytics/* hardening
# ---------------------------------------------------------------------------
def test_b04b_08_capital_structure_optimizer_nan_none_bool() -> None:
    cons = [CovenantConstraint(key="min_dscr", minimum=1.30)]
    _, feasible_nan, binding_nan = _apply_constraints({"min_dscr": float("nan")}, cons)
    assert feasible_nan is False and binding_nan == ("min_dscr",)
    none_kpis: Dict[str, Any] = {"min_dscr": None}
    _, feasible_none, binding_none = _apply_constraints(none_kpis, cons)
    assert feasible_none is False and binding_none == ("min_dscr",)
    _, feasible_bool, _ = _apply_constraints({"min_dscr": True}, cons)
    assert feasible_bool is False

    with pytest.raises(ValueError, match="base_capex_usd"):
        optimize_capex_contingency(
            EXAMPLE_A,
            base_capex_usd=True,  # type: ignore[arg-type]
            constraints=cons,
        )


def test_b04b_09_aep_reconciliation_nan_bool_and_traversal() -> None:
    with pytest.raises(ValueError):
        resolve_tolerance_pct({"aep_reconciliation": {"tolerance_pct": float("nan")}})
    with pytest.raises(ValueError):
        resolve_tolerance_pct({"aep_reconciliation": {"tolerance_pct": True}})
    with pytest.raises(ValueError):
        resolve_tolerance_pct({"aep_reconciliation": {"tolerance_pct": -0.5}})

    with pytest.raises(AepReconciliationError, match="finite real number"):
        collect_bankable_net_aep_gwh(
            {"expected_results": {"net_aep_p50_gwh": float("nan")}}
        )
    with pytest.raises(AepReconciliationError, match="finite real number"):
        collect_bankable_net_aep_p90_gwh(
            {"expected_results": {"net_aep_p90_gwh": float("nan")}}
        )
    with pytest.raises(AepReconciliationError, match="traverse"):
        reconcile_capacity_factor_with_bankable_aep(
            {
                "project": {"capacity_mw": 100.0, "capacity_factor": 0.40},
                "resource": {"aep_summary_path": "../escape.json"},
            }
        )


def test_b04b_10_storage_headline_nan_guards() -> None:
    wind_cfg = yaml.safe_load(
        (REPO_ROOT / "scenarios" / "blue_whale_wind_lot5b_2026.yaml").read_text("utf-8")
    )
    # In-memory copy only (byte-pinned YAML file on disk is untouched!).
    from analytics.site_analysis_blocks import resolve_site_analysis_block

    block = resolve_site_analysis_block(wind_cfg, "storage_options")
    assert block is not None
    held_id = next(
        str(o["id"]) for o in block["sizes"]["options"] if o["operation"] == "held"
    )
    wind_cfg["storage_options"] = dict(wind_cfg["storage_options"])
    wind_cfg["storage_options"]["headline_option"] = held_id
    wind_cfg["capex"] = dict(wind_cfg["capex"])
    wind_cfg["capex"]["usd_total"] = float("nan")
    with pytest.raises(ValueError, match="finite number"):
        apply_headline_storage_option(wind_cfg)


def test_b04b_11_pipeline_enhanced_strict_rows_rates_and_balloon() -> None:
    with pytest.raises(PipelineValidationError, match="annual_rows\\[1\\]"):
        _validate_annual_rows_structure(
            [{"year": 1}, {"year": float("nan")}], require_debt_fields=False
        )
    with pytest.raises(PipelineValidationError, match="balloon_remaining"):
        _validate_debt_result_structure(
            {
                "min_dscr": 1.30,
                "dscr_series": [1.30],
                "balloon_remaining": float("nan"),
            }
        )
    # Explicit 0.0 nominal debt rate preserved instead of falling through `or`
    profile = _build_tranche_debt_profile(
        {
            "Financing_Terms": {
                "rates": {"lkr_nominal": 0.0, "lkr_min": 0.12, "usd_nominal": 0.05},
                "target_dscr": 1.30,
            }
        },
        {"principal_by_tranche": {"lkr": 10.0}},
    )
    assert profile.lkr_rate == 0.0

    with pytest.raises(PipelineValidationError, match="balloon_remaining"):
        _build_debt_covenant_snapshot(
            {"Financing_Terms": {"target_dscr": 1.30}},
            {
                "min_dscr": 1.30,
                "dscr_series": [1.30],
                "annual_row_debt_period_map": [
                    {"annual_row_index": 0, "debt_period": 0, "year": 1}
                ],
                "dscr_by_year": {1: 1.30},
                "dscr_periods": [
                    {
                        "period": 0,
                        "annual_row_index": 0,
                        "operating_year": 1,
                        "dscr": 1.30,
                        "covenant_dscr": 1.30,
                    }
                ],
                "balloon_remaining": float("nan"),
            },
        )


def test_b04b_13_yield_consistency_bess_zero_expected_discharge() -> None:
    from analytics.yield_consistency import _build_bess_check

    chk = _build_bess_check(
        {},
        bess_dispatch={
            "charge_gwh": 10.0,
            "discharge_gwh": 5.0,
            "expected_discharge_gwh": 0.0,
        },
        tolerance_pct=1.0,
        audited_override=False,
    )
    assert chk is not None
    assert chk.status == "FAILED"
    assert chk.relative_delta_pct is None


def test_b04b_14_resource_assessment_nan_and_bool_guards() -> None:
    with pytest.raises(ResourceAssessmentError, match="finite"):
        ResourceAssessment(
            selected_p_level="P50",
            report_grade="screening",
            capacity_mw=float("nan"),
            n_turbines=10,
            hours_per_year=8760.0,
            net_aep_p50_gwh=350.4,
            net_aep_p75_gwh=330.0,
            net_aep_p90_gwh=310.0,
            capacity_factor_p50=0.40,
            capacity_factor_p75=0.3767,
            capacity_factor_p90=0.3539,
        )
    with pytest.raises(ResourceAssessmentError, match="n_turbines"):
        ResourceAssessment(
            selected_p_level="P50",
            report_grade="screening",
            capacity_mw=100.0,
            n_turbines=True,  # type: ignore[arg-type]
            hours_per_year=8760.0,
            net_aep_p50_gwh=350.4,
            net_aep_p75_gwh=330.0,
            net_aep_p90_gwh=310.0,
            capacity_factor_p50=0.40,
            capacity_factor_p75=0.3767,
            capacity_factor_p90=0.3539,
        )


def test_b04b_15_wacc_sensitivity_preserves_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import analytics.wacc_sensitivity as ws

    monkeypatch.setattr(
        ws,
        "evaluate_with_overrides",
        lambda *_a, **_kw: {
            "project_npv": 1000.0,
            "equity_npv": None,
            "project_irr": 0.12,
            "equity_irr": None,
        },
    )
    rows = ke_band_npv("scenarios/example_a.yaml", [0.14])
    assert rows[0]["equity_npv"] is None
    assert rows[0]["wacc"] is None

    with pytest.raises((TypeError, ValueError)):
        ke_band_npv("scenarios/example_a.yaml", [True])  # type: ignore[list-item]


def test_b04b_16_cost_package_registers_divzero_and_fx_guards() -> None:
    cfg: Dict[str, Any] = {
        "capex": {"usd_total": 0.0, "capex_per_kw_usd": 1200.0},
        "opex": {"usd_per_year": 100.0},
    }
    lines = _CostLines(cfg)
    with pytest.raises(CostPackageError, match="non-positive base total"):
        _carry_totals(
            lines, {"capex": 0.0, "opex": 100.0}, {"capex": 50.0, "opex": 0.0}
        )


def test_b04b_18_trade_finance_postcod_nan_principal_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import analytics.trade_finance_postcod as tfp

    class _FakeLine:
        key = "wind_turbines"
        usd = 10_000_000.0

    class _FakeCredit:
        name = "funded_credit"
        principal_usd = float("nan")

    monkeypatch.setattr(tfp, "equipment_line", lambda *_a, **_kw: _FakeLine())
    monkeypatch.setattr(tfp, "assess", lambda *_a, **_kw: object())
    fake_result = {
        "status": "success",
        "scenario_result": {"config": {}},
        "debt_result": {"construction_years": 2, "balloon_treatment": "none"},
        "annual_rows": [{"bridge_period_treatment": "historical_fold"}],
    }
    with pytest.raises(ValueError, match="finite, positive"):
        tfp.replay(
            fake_result,
            _FakeCredit(),  # type: ignore[arg-type]
            wbs_key="wind_turbines",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )


def test_b04b_21_dscr_sensitivity_bounds_and_empty_variables() -> None:
    with pytest.raises(ValueError, match="perturbation_range_pct"):
        SensitivityConfig(
            base_capex=200e6,
            base_aep_p50=100_000.0,
            base_aep_p99=85_000.0,
            base_tariff=50.0,
            base_opex=2.5e6,
            base_degradation=0.006,
            project_life=20,
            perturbation_range_pct=120.0,
            n_steps=5,
            dscr_target_p50=1.30,
            dscr_target_p99=1.00,
            debt_ratio_max=0.70,
            debt_rate=0.08,
        )
    cfg = OmegaConf.create(
        {
            "project": {"capex_usd": 200e6, "degradation": 0.006, "life_years": 20},
            "wind_resource": {"aep_p50_mwh": 100_000.0, "aep_p99_mwh": 85_000.0},
            "revenue": {"tariff_usd_mwh": 50.0},
            "operations": {"opex_usd_year": 2.5e6},
            "financing": {
                "dscr_target_p50": 1.30,
                "dscr_target_p99": 1.00,
                "debt_ratio_max": 0.70,
                "debt_rate": 0.08,
            },
            "sensitivity": {"perturbation_range_pct": 20.0, "n_steps": 5},
        }
    )
    empty_out = analyze_dscr_sensitivity(cfg, variables=[])
    assert empty_out["summary"]["most_sensitive_variable"] is None
    assert empty_out["summary"]["variables_analyzed"] == 0


def test_b04b_22_helper_edge_cases() -> None:
    with pytest.raises(ValueError, match="path traversal"):
        resolve_output_dir("/tmp/out", run_scoped=True, run_id="../escape")
    with pytest.raises(TypeError, match="run_scoped"):
        resolve_output_dir("/tmp/out", run_scoped="false")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="construction_years"):
        build_project_equity_irr_bridge(
            project_irr=0.10,
            equity_irr=0.14,
            capex_usd=100.0,
            equity_investment_usd=30.0,
            cfads_usd=[15.0, 15.0],
            interest_usd=[3.0, 3.0],
            effective_tax_rate=[0.2, 0.2],
            equity_cashflows_usd=[-30.0, 10.0, 10.0],
            construction_years=True,  # type: ignore[arg-type]
        )

    with pytest.raises(TypeError, match="boolean"):
        compute_capital_risk_layer(
            equity_irr_samples=[True] * 25,  # type: ignore[list-item]
            min_dscr_samples=[1.35] * 25,
            dscr_covenant=1.30,
        )

    analyzer = FXSensitivityAnalyzer(EXAMPLE_A)
    analyzer.base_config = {"fx": {"start_lkr_per_usd": True}}
    with pytest.raises(ValueError, match="numeric"):
        analyzer._base_fx()

    df = _pipeline_debt_df(
        {"timeline_periods": True, "debt_service_total": [10.0, 10.0]}
    )
    assert len(df) == 2


def test_b04b_23_defense_in_depth_cluster(tmp_path: Path) -> None:
    # evidence_register rejects bool / whitespace required fields
    ev_rep = build_evidence_report(
        {
            "evidence_register": {
                "entries": {"wind_resource": {"source": True, "status": "   "}}
            }
        }
    )
    assert any(f.kind == "missing_field" for f in ev_rep.findings)

    # conditions_precedent flags bool status and duplicate items
    cp_rep = build_cp_report(
        {
            "conditions_precedent": {
                "items": [
                    {"name": "ppa_executed", "status": "satisfied"},
                    {"name": "ppa_executed", "status": True},
                ]
            }
        }
    )
    kinds = {f.kind for f in cp_rep.findings}
    assert "duplicate_item" in kinds and "unknown_status" in kinds

    # development_readiness rejects bool status
    dr_rep = build_readiness_report(
        {"development_readiness": {"items": {"land": {"status": True}}}}
    )
    assert any(f.kind == "unknown_status" for f in dr_rep.findings)

    # tariff_legal_status normalizes datetime.datetime signing_date to datetime.date
    cod, signing = _scenario_dates(
        {
            "project": {"cod_year": 2027},
            "ppa": {"signing_date": dt.datetime(2026, 6, 15, 12, 0)},
        }
    )
    assert cod == 2027 and type(signing) is dt.date
    rate = TariffRate(
        rate_id="test_rate",
        status="enacted",
        lkr_per_kwh=20.0,
        instrument="Cabinet",
        clause="s.1",
        source="Gazette",
        effective_from=dt.date(2026, 1, 1),
        effective_to=dt.date(2028, 12, 31),
    )
    assert window_flags([rate], cod_year=cod, signing_date=signing) == ()

    # storage_dispatch_qualification refuses bankable=True receipt construction
    with pytest.raises(DispatchTimestampQualificationError, match="bankable"):
        DispatchV1QualificationReceipt(
            schema="s",
            receipt_version="v1",
            qualification_mode="m",
            input_sha256="a" * 64,
            replayed_input_sha256="a" * 64,
            step_count=1,
            first_timestamp_utc="2026-01-01T00:00:00Z",
            last_timestamp_utc="2026-01-01T00:00:00Z",
            bankable=True,
        )

    # p02_adjudication_guard refuses NaN in canonical digest
    with pytest.raises(ValueError):
        _canonical_sha256({"x": float("nan")})

    # run_intake_grid_poi tolerates malformed voltage_kv in user catalog without crashing sort
    user_cat = tmp_path / "poi.yaml"
    user_cat.write_text(
        "substations:\n  - label: TestSub\n    voltage_kv: true\n", encoding="utf-8"
    )
    pois = list_grid_poi_catalog(user_path=user_cat)
    assert any(p["label"] == "TestSub" for p in pois)

    # run_intake_power_curves rejects bool rated_capacity_kw and string overwrite
    store = tmp_path / "curves.yaml"
    with pytest.raises(ValueError, match="rated_capacity_kw"):
        add_manual_curve(
            {
                "key": "t1",
                "manufacturer": "M",
                "model": "X",
                "rated_capacity_kw": True,
                "wind_speeds_ms": [3.0, 12.0],
                "power_kw": [0.0, 3000.0],
            },
            store_path=store,
        )

    # scenario_analytics rejects bool discount_rate and falls back cleanly
    sa = ScenarioAnalytics(scenarios_dir=tmp_path, global_default_discount_rate=0.095)
    assert sa._effective_discount_rate(
        {"scenario": {"override": {"discount_rate": True}}}
    ) == pytest.approx(0.095)

    # site_analysis_runs refuses symlinks and NaN JSON constants
    nan_json = tmp_path / "summary.json"
    nan_json.write_text('{"aep": NaN}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="non-standard JSON constant"):
        load_summary(nan_json)
    sym = tmp_path / "sym.json"
    sym.symlink_to(nan_json)
    with pytest.raises(ValueError, match="symlink"):
        load_summary(sym)
