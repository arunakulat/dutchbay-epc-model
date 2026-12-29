"""Focused TEST-01 verification suite for Wave P4b single-binder synthesis (#3039).

Covers:
1. Single-binder pipeline sidecar passthrough (``on_built`` callbacks on
   ``emit_interaction_grid``, ``emit_tech_comparison``, and ``emit_grid_screen``,
   plus ``resource_trend_block_from_export`` and ``_build_resource_trend`` round-trip
   from both live analysis dicts and frozen ``long_term_trend`` export blocks into
   ``executive_workbook.xlsx`` and ``lender_report.html`` / ``.pdf``).
2. Backward compatibility of default ``emit_lender_report_from_pipeline`` and
   ``build_report_context_from_case`` when sidecars are ``None`` (HTTP/API parity).
3. Governed ``lender_report.embed_gis_plates`` opt-in verification: base64
   ``<figure class="vis01-figure">`` embedding at ``<!--VIS-01:engineering-->`` and
   ``<!--VIS-01:esg-->`` (with ``executive`` slot fallback when optional sections are
   omitted), DBPL PDF image verification via PyMuPDF (``fitz``), alignment with
   ``dbpl.evidence_readiness.enabled=True``, and fail-closed rejection on non-bool
   config, inactive parent report, missing bundle, ``config_sha256`` mismatch, or
   tampered PNG bytes.
4. Compact automated-run ``evidence_readiness`` annex rendering vs full 20-row
   rendering (``compact_automated_missing=True`` vs ``False`` and non-uniform /
   human-declared review bundles), verifying PDF page reduction via ``fitz`` while
   preserving ``annex.sections`` (20 rows), ``receipt()`` (``missing: 20``,
   ``achieved_grade: ungraded``, ``release_status: hold``, ``approval_resolved: False``),
   and ``HOLD_UNION`` (``#1110``, ``v15.6.1``).
"""

from __future__ import annotations

import copy
import hashlib
import html
import importlib
import json
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import pytest
import yaml
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.contracts_v14 import (
    GridStrengthResult,
    GridStudyResult,
    HarmonicComplianceResult,
    ReactiveCapabilityResult,
    TwoFactorInteractionGrid,
)
from analytics.emit_selection import (
    EMIT_FLAGS,
    plan_emitters,
    validate_emitter_config_placement,
)
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import (
    emit_executive_workbook_from_pipeline,
    resource_trend_block_from_export,
    resource_trend_df_from_solar_export,
    resource_trend_df_from_wind_export,
    serialize_resource_trend,
)
from analytics.feasibility_report_contract.vocabulary import (
    AchievedGrade,
    PackageReleaseStatus,
    ReviewStatus,
)
from analytics.gis.visual_emitter import (
    GisCorridorWaypoint,
    GisPadPoint,
    GisVisualEmitSpec,
    emit_gis_visual_plates,
)
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import build_run_manifest
from analytics.scenario_loader import load_scenario_config
from app.reports.assembly_provenance import verify_surface_provenance_alignment
from app.reports.dbpl_evidence_readiness import (
    ANNEX_HEADING,
    DbplEvidenceReadinessError,
    DbplEvidenceReadinessSettings,
    DeclaredReviewState,
    build_dbpl_evidence_readiness_annex,
    dbpl_settings_from_config,
    render_dbpl_evidence_readiness_annex_html,
    settings_from_config,
)
from app.reports.grid_screening_emit import (
    EMT_CONFIRMATION_STAMP,
    EMT_GAP_CAVEAT,
    MANDATORY_SCREENING_CAVEAT,
    GridScreeningModel,
    emit_grid_screening_report_from_pipeline,
)
from app.reports.interaction_grid_emit import (
    emit_interaction_grid_report_from_pipeline,
)
from app.reports.lender_report_emit import (
    build_default_evidence_readiness_input,
    emit_lender_report_from_pipeline,
)
from app.reports.report_model import (
    GridScreenSummaryBlock,
    ResourceTrendBlock,
    TechComparisonBlock,
    TechComparisonRow,
    _build_grid_screen_summary,
    _build_resource_trend,
)
from app.reports.report_orchestration import (
    ReportSensitivityBundle,
    ReportSensitivityMethodMetadata,
    build_report_context_from_case,
    report_case_from_pipeline_result,
)
from app.reports.tech_comparison_emit import (
    emit_tech_comparison_report_from_pipeline,
)
from app.reports.visual_provenance_verify import VisualProvenanceError
from solar_resource.long_term_trend import analyze_long_term_solar_resource

_GENERATED_AT = "2026-12-29T00:00:00+00:00"


def _pymupdf() -> Any:
    return importlib.import_module("pymupdf")


def _stub_sensitivity(*args: Any, **kwargs: Any) -> ReportSensitivityBundle:
    del args, kwargs
    return ReportSensitivityBundle(
        profile="production_full",
        methods=(
            ReportSensitivityMethodMetadata(
                method="tornado",
                requested_evaluations=0,
                effective_evaluations=0,
                outcome="completed",
            ),
            ReportSensitivityMethodMetadata(
                method="morris",
                requested_evaluations=0,
                effective_evaluations=0,
                outcome="completed",
            ),
            ReportSensitivityMethodMetadata(
                method="pawn",
                requested_evaluations=0,
                effective_evaluations=0,
                outcome="completed",
            ),
        ),
        requested_evaluations=0,
        effective_evaluations=0,
    )


def _synthetic_scenario_dict(*, with_wind_and_readiness: bool = True) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "project": {
            "name": "Synthetic Multi-Tech Screening Case",
            "capacity_mw": 50.0,
            "capacity_factor_pct": 38.0,
            "degradation_pct": 0.4,
            "grid_loss_pct": 2.0,
            "life_years": 20,
        },
        "generation": {"capacity_factor": 0.38, "degradation_pct": 0.4},
        "tariff": {"usd_per_kwh": 0.085},
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02},
        "opex": {"usd_per_year": 1_800_000.0, "escalation_pct": 2.0},
        "capex": {"usd_total": 55_000_000.0},
        "tax": {
            "corporate_tax_rate": 0.24,
            "depreciation_method": "straight_line",
            "depreciation_start_year": 1,
            "depreciation_years": 20,
            "enhanced_allowance_applies": False,
            "enhanced_capital_allowance_multiple": 1.0,
            "loss_carryforward_years": 20,
            "tax_holiday_start_year": 1,
            "tax_holiday_years": 0,
            "wht_on_interest_to_nonresidents": 0.0,
            "wht_on_interest_enabled": False,
            "wht_gross_up": False,
            "interest_deductibility": True,
        },
        "Financing_Terms": {
            "debt_ratio": 0.70,
            "interest_rate": 0.075,
            "tenor_years": 15,
            "construction_periods": 2,
            "construction_schedule": [50.0, 50.0],
            "debt_drawdown_pct": [0.5, 0.5],
            "interest_only_years": 0,
            "amortization_style": "annuity",
            "target_dscr": 1.25,
            "mix": {"lkr_max": 0.0, "dfi_max": 0.0, "usd_commercial_min": 1.0},
            "rates": {"usd_nominal": 0.075},
            "reserves": {"dsra_months": 6},
        },
        "constraints": {"max_balloon_pct": 0.10, "min_dscr_covenant": 1.20},
        "returns": {"project_discount_rate": 0.085},
        "grid": {
            "study_enabled": True,
            "allow_unvalidated_grid": True,
            "poc_voltage_kv": 220.0,
            "source_fault_level_mva": 900.0,
            "source_rx": 0.083,
            "connection_r_ohm": 0.6,
            "connection_x_ohm": 6.0,
            "plant_rating_mva": 55.0,
            "poc": {
                "bus_name": "Synthetic-220kV-POC",
                "nominal_kv": 220.0,
                "plant_rated_mva": 55.0,
            },
            "thevenin": {
                "short_circuit_mva_min": 650.0,
                "short_circuit_mva_max": 1100.0,
                "x_r": 12.0,
                "assumption_basis": "screening_estimate",
            },
            "scr": {"gfl_min": 3.0, "gfl_comfortable": 5.0},
            "gridcode": {
                "pf_range": [-0.95, 0.95],
                "voltage_control_mode": "voltage_droop",
                "lvrt_hvrt_envelope": "ceb_grid_code_2023",
                "rc_k_factor": 2.0,
                "freq_ride_through": "47.5-51.5Hz continuous",
            },
        },
        "interaction_grid": {
            "metric": "project_irr",
            "param_a": {
                "variable_name": "capex.usd_total",
                "base_value": 55_000_000.0,
                "low_pct": -10.0,
                "high_pct": 10.0,
                "points": 2,
                "label": "Total CAPEX",
            },
            "param_b": {
                "variable_name": "opex.usd_per_year",
                "base_value": 1_800_000.0,
                "low_pct": -10.0,
                "high_pct": 10.0,
                "points": 2,
                "label": "Annual OPEX",
            },
        },
    }
    if with_wind_and_readiness:
        cfg["wind"] = {
            "capacity_mw": 50.0,
            "hub_height_m": 110.0,
            "terrain_class": "flat_coastal",
        }
        cfg["development_readiness"] = {
            "grid_connection": {
                "status": "amber",
                "note": "Screening interconnection pre-check only.",
            }
        }
        cfg["evidence_register"] = {
            "capex_total": {
                "source": "Synthetic screening estimate",
                "as_of": "2026-12-01",
                "tier": "screening",
                "note": "Unit test fixture.",
            }
        }
    return cfg


def _build_synthetic_case(
    tmp_path: Path, *, with_wind_and_readiness: bool = True
) -> tuple[Path, dict[str, Any], dict[str, Any], str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    raw_cfg = _synthetic_scenario_dict(with_wind_and_readiness=with_wind_and_readiness)
    cfg_path = tmp_path / "p4b_synthetic.yaml"
    cfg_path.write_text(yaml.safe_dump(raw_cfg, sort_keys=True), encoding="utf-8")
    norm_cfg = evaluated_scenario_config(dict(load_scenario_config(str(cfg_path))))
    result = dict(run_v14_pipeline(config=str(cfg_path), validation_mode="strict"))
    manifest = dict(result.get("run_manifest") or {})
    if not manifest:
        manifest = build_run_manifest(
            norm_cfg,
            validation_mode="strict",
            generated_at=_GENERATED_AT,
        ).as_dict()
    manifest["run_id"] = "run-p4b-3039"
    manifest["generated_at"] = _GENERATED_AT
    result["run_manifest"] = manifest
    cfg_sha = str(manifest["config_sha256"])
    return cfg_path, norm_cfg, result, cfg_sha


def _synthetic_solar_trend_analysis() -> dict[str, Any]:
    years = pd.date_range("2001-01-01", periods=24, freq="YS")
    ghi = [1880.0 + 1.5 * i + (8.0 if i % 2 == 0 else -6.0) for i in range(24)]
    series = pd.DataFrame({"ghi_kwh_m2": ghi}, index=years)
    return analyze_long_term_solar_resource(
        series,
        base_energy_gwh=166.44,
        base_cf=0.38,
        source="Synthetic SARAH-3 test series",
    )


def _synthetic_interaction_grid() -> TwoFactorInteractionGrid:
    return TwoFactorInteractionGrid(
        metric_name="project_irr",
        param_a_name="capex.usd_total",
        param_b_name="opex.usd_per_year",
        a_labels=["-10%", "+10%"],
        b_labels=["-10%", "+10%"],
        base_metric=0.104,
        values=[[0.118, 0.112], [0.094, 0.089]],
        interaction=[[0.001, -0.001], [-0.001, 0.001]],
        max_abs_interaction=0.001,
        metadata={
            "param_a_label": "Total CAPEX",
            "param_b_label": "Annual OPEX",
            "n_evaluations": 5,
            "n_failed_cells": 0,
            "base_mismatch": False,
            "unresolved_drivers": [],
            "base_config_path": "p4b_synthetic.yaml",
        },
    )


def _synthetic_grid_model(*, marginal_scr: bool = True) -> GridScreeningModel:
    scr_val = 2.45 if marginal_scr else 6.20
    band = "weak" if marginal_scr else "strong"
    study = GridStudyResult(
        strength=GridStrengthResult(
            scr=scr_val,
            scr_band=band,
            gfl_gfm_recommendation=(
                "GFM recommended" if marginal_scr else "GFL suitable"
            ),
            fault_level_poc_mva=134.75 if marginal_scr else 341.0,
            fault_level_poc_max_mva=450.0,
            plant_rating_mva=55.0,
            method="closed_form_iec60909",
            emt_confirmation_required=marginal_scr,
            bankable=False,
        ),
        reactive=ReactiveCapabilityResult(
            pf_required_min=-0.95,
            pf_required_max=0.95,
            mvar_required=18.08,
            mvar_available=22.0,
            mvar_shortfall=0.0,
            pf_at_poc=0.95,
            inside_pq_box=True,
            governing_p_mw=50.0,
            governing_grid_v_pu=1.0,
            governing_converged=True,
            method="closed_form_pq_box",
            notes="Synthetic advisory reactive check.",
            bankable=False,
        ),
        bankable=False,
    )
    harmonics = HarmonicComplianceResult(
        scr=scr_val,
        isc_il_ratio=12.5,
        worst_harmonic_order=5,
        worst_harmonic_voltage_pct=1.1,
        harmonic_voltage_limit_pct=1.5,
        thd_voltage_pct=1.85,
        thd_voltage_limit_pct=3.0,
        current_tdd_pct=2.4,
        current_tdd_limit_pct=5.0,
        flicker_pst=0.28,
        flicker_pst_limit=0.35,
        poc_ssc_mva=134.75 if marginal_scr else 341.0,
        harmonic_within_limits=True,
        flicker_within_limits=True,
        freq_response_headroom_mw=2.5,
        energy_foregone_mwh_yr=0.0,
        disclaimer="SCR-coupled screening approximation.",
        bankable=False,
    )
    return GridScreeningModel(
        scenario="p4b_synthetic",
        generated_at=_GENERATED_AT,
        poc_bus_name="Synthetic-220kV-POC",
        study=study,
        harmonics=harmonics,
        degraded_screens={"curtailment": "no feeder time-series configured"},
    )


def _emit_synthetic_gis_bundle(tmp_path: Path, cfg_sha: str | None) -> Any:
    spec = GisVisualEmitSpec(
        scenario_name="p4b_synthetic",
        pads=(
            GisPadPoint(
                pad_id="T01",
                entity="spv_a",
                lon_deg=79.820,
                lat_deg=8.240,
                wake_loss_pct=4.2,
            ),
            GisPadPoint(
                pad_id="T02",
                entity="spv_a",
                lon_deg=79.826,
                lat_deg=8.245,
                wake_loss_pct=5.1,
            ),
            GisPadPoint(
                pad_id="T03",
                entity="spv_a",
                lon_deg=79.832,
                lat_deg=8.250,
                wake_loss_pct=3.8,
            ),
        ),
        corridor_waypoints=(
            GisCorridorWaypoint(name="SUB", lon_deg=79.820, lat_deg=8.240),
            GisCorridorWaypoint(name="POC", lon_deg=79.900, lat_deg=8.210),
        ),
        safety_radius_m=300.0,
        config_sha256=cfg_sha,
    )
    return emit_gis_visual_plates(spec, tmp_path / "gis_visual_plates")


def test_emit_flags_places_emit_lender_report_last_for_single_binder() -> None:
    assert EMIT_FLAGS[0] == "emit_executive_workbook"
    assert EMIT_FLAGS[-1] == "emit_lender_report"
    assert EMIT_FLAGS.index("emit_gis_visual_plates") < EMIT_FLAGS.index(
        "emit_lender_report"
    )
    assert EMIT_FLAGS.index("emit_grid_screen") < EMIT_FLAGS.index("emit_lender_report")
    assert EMIT_FLAGS.index("emit_interaction_grid") < EMIT_FLAGS.index(
        "emit_lender_report"
    )
    assert EMIT_FLAGS.index("emit_tech_comparison") < EMIT_FLAGS.index(
        "emit_lender_report"
    )


def test_sidecar_emitters_invoke_on_built_once_without_double_compute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path, _, result, _ = _build_synthetic_case(tmp_path)

    ig_grid = _synthetic_interaction_grid()
    ig_build_calls = 0

    def fake_build_ig(*args: Any, **kwargs: Any) -> TwoFactorInteractionGrid:
        nonlocal ig_build_calls
        del args, kwargs
        ig_build_calls += 1
        return ig_grid

    monkeypatch.setattr(
        "app.reports.interaction_grid_emit.build_interaction_grid_for_scenario",
        fake_build_ig,
    )
    captured_ig: list[TwoFactorInteractionGrid] = []
    ig_out = emit_interaction_grid_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "ig.html",
        generated_at=_GENERATED_AT,
        on_built=captured_ig.append,
    )
    assert ig_out.is_file()
    assert ig_build_calls == 1
    assert captured_ig == [ig_grid]

    tc_block = TechComparisonBlock(
        rows=[
            TechComparisonRow(
                label="Case A",
                project_irr=0.104,
                equity_irr=0.138,
                min_dscr=1.36,
                project_npv=8_250_000.0,
                total_cfads_usd=62_000_000.0,
                gearing=0.70,
            )
        ]
    )
    tc_build_calls = 0

    def fake_build_tc(*args: Any, **kwargs: Any) -> TechComparisonBlock:
        nonlocal tc_build_calls
        del args, kwargs
        tc_build_calls += 1
        return tc_block

    monkeypatch.setattr(
        "app.reports.tech_comparison_emit.build_tech_comparison_for_scenarios",
        fake_build_tc,
    )
    captured_tc: list[TechComparisonBlock] = []
    tc_out = emit_tech_comparison_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "tc.html",
        scenarios=[{"label": "Case A", "config": str(cfg_path)}],
        generated_at=_GENERATED_AT,
        on_built=captured_tc.append,
    )
    assert tc_out.is_file()
    assert tc_build_calls == 1
    assert captured_tc == [tc_block]

    captured_gs: list[GridScreeningModel] = []
    gs_out = emit_grid_screening_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "gs.html",
        use_pandapower=False,
        generated_at=_GENERATED_AT,
        on_built=captured_gs.append,
    )
    assert gs_out.is_file()
    assert len(captured_gs) == 1
    assert captured_gs[0].poc_bus_name == "Synthetic-220kV-POC"


def test_resource_trend_frozen_and_legacy_roundtrip_into_workbook_and_report(
    tmp_path: Path,
) -> None:
    cfg_path, _, result, _ = _build_synthetic_case(tmp_path)
    del cfg_path

    live_analysis = _synthetic_solar_trend_analysis()
    serialized = serialize_resource_trend(live_analysis)
    assert set(serialized) == {"analyzed", "summary_records"}
    assert serialized["analyzed"] is True
    assert isinstance(serialized.get("summary_records"), list)

    wind_export = {"cashflow_export": {"long_term_trend": serialized}}
    solar_export = {"solar_export": {"long_term_trend": serialized}}
    assert resource_trend_df_from_wind_export(wind_export) is not None
    assert resource_trend_df_from_solar_export(solar_export) is not None
    assert resource_trend_block_from_export(None, solar_export) == serialized

    # Precedence: wind beats solar when both carry analyzed blocks.
    alt_wind = copy.deepcopy(serialized)
    alt_wind["summary_records"][0]["Value"] = "Wind Precedence Marker"
    picked = resource_trend_block_from_export(
        {"long_term_trend": alt_wind}, solar_export
    )
    assert (
        picked is not None
        and picked["summary_records"][0]["Value"] == "Wind Precedence Marker"
    )
    assert (
        resource_trend_block_from_export(
            {"long_term_trend": {"analyzed": False, "reason": "short"}}, None
        )
        is None
    )

    # Executive workbook gets the ResourceTrend sheet from the frozen export.
    wb_path = emit_executive_workbook_from_pipeline(
        result,
        tmp_path / "exec.xlsx",
        solar_export=solar_export,
    )
    wb = openpyxl.load_workbook(wb_path, read_only=True)
    try:
        assert "ResourceTrend" in wb.sheetnames
    finally:
        wb.close()

    # _build_resource_trend accepts live, canonical 2-key serialized, rich dict, and ResourceTrendBlock.
    live_block = _build_resource_trend(live_analysis)
    frozen_block = _build_resource_trend(serialized)
    rich_mapping = {
        "analyzed": True,
        "summary_records": serialized["summary_records"],
        "markdown": live_analysis["markdown"],
        "trend": {
            "start_year": live_analysis["trend"].start_year,
            "end_year": live_analysis["trend"].end_year,
            "n_years": live_analysis["trend"].n_years,
            "mk_tau": live_analysis["trend"].mk_tau,
            "mk_pvalue": live_analysis["trend"].mk_pvalue,
            "significant": live_analysis["trend"].significant,
            "sen_slope_per_decade": live_analysis["trend"].sen_slope_per_decade,
            "ols_r2": live_analysis["trend"].ols_r2,
            "classification": live_analysis["trend"].classification,
            "classification_note": live_analysis["trend"].classification_note,
        },
        "recommendation": dict(live_analysis["recommendation"]),
    }
    rich_block = _build_resource_trend(rich_mapping)
    assert isinstance(live_block, ResourceTrendBlock)
    assert isinstance(frozen_block, ResourceTrendBlock)
    assert isinstance(rich_block, ResourceTrendBlock)
    assert _build_resource_trend(frozen_block) is frozen_block
    assert _build_resource_trend({"analyzed": False, "reason": "short"}) is None
    assert frozen_block.reference_period == live_block.reference_period
    assert frozen_block.mk_tau == pytest.approx(live_block.mk_tau, rel=1e-12, abs=1e-12)
    assert rich_block.reference_period == live_block.reference_period
    assert rich_block.mk_tau == pytest.approx(live_block.mk_tau, rel=1e-12, abs=1e-12)
    assert rich_block.markdown == live_block.markdown


def test_single_binder_passthrough_and_default_backward_compatibility(
    tmp_path: Path,
) -> None:
    cfg_path, raw_cfg, result, _ = _build_synthetic_case(tmp_path)

    # 1. Default / HTTP-parity path: no sidecars passed -> all 4 blocks are None.
    case = report_case_from_pipeline_result(
        result,
        scenario_config=raw_cfg,
        scenario_variant="p4b_synthetic",
        generated_at=_GENERATED_AT,
    )
    default_ctx = build_report_context_from_case(case, _stub_sensitivity())
    assert default_ctx.interaction_grid is None
    assert default_ctx.tech_comparison is None
    assert default_ctx.grid_screen is None
    assert default_ctx.resource_trend is None

    default_out = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "default_lender.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=False,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: unit test",
    )
    default_html = default_out.html_path.read_text(encoding="utf-8")
    assert "Grid Interconnection Screening Summary (Advisory)" not in default_html
    assert "Two-Factor Sensitivity" not in default_html
    assert "Cross-Technology Comparison" not in default_html
    assert "Long-Term Wind Resource" not in default_html

    # 2. Single-binder passthrough with all 4 sidecars populated -> all 4 render in HTML & PDF.
    ig_grid = _synthetic_interaction_grid()
    tc_block = TechComparisonBlock(
        rows=[
            TechComparisonRow(
                label="Primary Screening Case",
                project_irr=0.104,
                equity_irr=0.138,
                min_dscr=1.36,
                project_npv=8_250_000.0,
                total_cfads_usd=62_000_000.0,
                gearing=0.70,
            )
        ]
    )
    gs_model = _synthetic_grid_model(marginal_scr=True)
    gs_summary = _build_grid_screen_summary(gs_model)
    assert isinstance(gs_summary, GridScreenSummaryBlock)
    assert gs_summary.emt_confirmation_required is True
    assert gs_summary.emt_confirmation_stamp == EMT_CONFIRMATION_STAMP

    trend_serialized = serialize_resource_trend(_synthetic_solar_trend_analysis())

    binder_out = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "binder" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        interaction_grid=ig_grid,
        tech_comparison=tc_block,
        grid_screen=gs_model,
        resource_trend=trend_serialized,
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: unit test",
    )
    assert binder_out.pdf_path is not None and binder_out.pdf_path.is_file()
    binder_html = binder_out.html_path.read_text(encoding="utf-8")
    unescaped_html = html.unescape(binder_html)
    for expected in (
        "Two-Factor Sensitivity",
        "Cross-Technology Comparison",
        "Grid Interconnection Screening Summary (Advisory)",
        MANDATORY_SCREENING_CAVEAT,
        EMT_GAP_CAVEAT,
        EMT_CONFIRMATION_STAMP,
        "Synthetic-220kV-POC",
        "NO — advisory screening only",
        "Long-Term Wind Resource & Trend",
    ):
        assert expected in unescaped_html

    with _pymupdf().open(binder_out.pdf_path) as pdf:
        pdf_text = "\n".join(page.get_text() for page in pdf)
    assert "Grid Interconnection Screening Summary (Advisory)" in pdf_text
    assert "SCREENING / DESIGN-STAGE ONLY" in pdf_text
    assert "EMT GAP:" in pdf_text
    assert "Synthetic-220kV-POC" in pdf_text
    assert "Cross-Technology Comparison" in pdf_text
    assert "Two-Factor Sensitivity" in pdf_text


def test_embed_gis_plates_config_validation_and_end_to_end_verification(
    tmp_path: Path,
) -> None:
    # Config placement & strict bool guards.
    bad_values: tuple[Any, ...] = (None, 1, 0, "true", [])
    for bad_val in bad_values:
        with pytest.raises(
            ValueError, match="embed_gis_plates must be a strict Boolean"
        ):
            validate_emitter_config_placement(
                {"lender_report": {"embed_gis_plates": bad_val}}, {}
            )
    for inactive_cfg in (
        {"emit_lender_report": False, "lender_report": {"embed_gis_plates": True}},
        {"emit_all": False, "lender_report": {"embed_gis_plates": True}},
        {"write_artifacts": False, "lender_report": {"embed_gis_plates": True}},
    ):
        with pytest.raises(ValueError, match="requires an active lender report"):
            validate_emitter_config_placement(inactive_cfg, {})

    # emit_all never implicitly enables embed_gis_plates.
    default_conf = OmegaConf.load("conf/run_full_pipeline_v14.yaml")
    assert default_conf.lender_report.embed_gis_plates is False
    plan = plan_emitters(default_conf, {"scenario_name": "t"})
    assert plan["emit_gis_visual_plates"].run is False

    cfg_path, _, result, cfg_sha = _build_synthetic_case(
        tmp_path, with_wind_and_readiness=True
    )
    gis_receipt = _emit_synthetic_gis_bundle(tmp_path, cfg_sha)

    # Non-bool passed directly to Python API fails closed.
    with pytest.raises(ValueError, match="strict Boolean"):
        emit_lender_report_from_pipeline(
            result,
            cfg_path,
            tmp_path / "bad_bool.html",
            embed_gis_plates=1,  # type: ignore[arg-type]
            gis_visual_bundle=gis_receipt,
            require_pdf=False,
            sensitivity_computer=_stub_sensitivity,
        )

    # Missing GIS bundle fails closed.
    with pytest.raises(ValueError, match="requires a same-run GIS visual bundle"):
        emit_lender_report_from_pipeline(
            result,
            cfg_path,
            tmp_path / "missing_bundle.html",
            embed_gis_plates=True,
            gis_visual_bundle=None,
            require_pdf=False,
            sensitivity_computer=_stub_sensitivity,
        )

    # End-to-end embed_gis_plates=True WITH dbpl.evidence_readiness.enabled=True!
    er_input = build_default_evidence_readiness_input(result, cfg_path)
    out = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "gis_report" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: unit test",
        embed_gis_plates=True,
        gis_visual_bundle=gis_receipt,
        dbpl_evidence_readiness={"enabled": True},
        evidence_readiness_input=er_input,
    )
    assert out.pdf_path is not None and out.pdf_path.is_file()
    assert out.visuals is not None
    assert out.visuals["status"] == "gis_plates_embedded"
    assert out.visuals["figure_count"] == 4
    assert out.visuals["admission"] == "candidate"
    assert out.visuals["visual_review"] == "unreviewed"
    assert out.visuals["release_authorized"] is False
    assert out.visuals["lender_acceptance_granted"] is False
    assert "manifest_path" not in out.visuals  # disjoint from emit_gis_visual_plates

    html_text = out.html_path.read_text(encoding="utf-8")
    pdf_bytes = out.pdf_path.read_bytes()
    assert "<!--VIS-01:" not in html_text
    for fig_idx in range(1, 5):
        assert f'id="GIS-PLATE-00{fig_idx}"' in html_text
    assert "CANDIDATE / UNREVIEWED GIS PLATE" in html_text
    assert (
        "admission=candidate, visual_review=unreviewed, release_authorized=false"
        in html_text
    )
    for hold in HOLD_UNION:
        assert hold in html_text

    # Surface provenance alignment across HTML + DBPL PDF passes after GIS augmentation.
    verify_surface_provenance_alignment(
        er_input.assembly_provenance,
        html_text=html_text,
        pdf_bytes=pdf_bytes,
    )

    with _pymupdf().open(stream=pdf_bytes, filetype="pdf") as pdf:
        total_images = sum(len(page.get_images(full=True)) for page in pdf)
        pdf_text = "\n".join(page.get_text() for page in pdf)
    assert total_images >= 4
    assert "GIS-PLATE-001" in pdf_text
    assert "GIS-PLATE-004" in pdf_text
    assert "CANDIDATE / UNREVIEWED GIS PLATE" in pdf_text

    # Fallback slot test: scenario without wind/per_tech_chapters still embeds all 4 plates cleanly at executive/esg.
    cfg_no_wind, _, res_no_wind, sha_no_wind = _build_synthetic_case(
        tmp_path / "nowind", with_wind_and_readiness=False
    )
    gis_no_wind = _emit_synthetic_gis_bundle(tmp_path / "nowind", sha_no_wind)
    out_no_wind = emit_lender_report_from_pipeline(
        res_no_wind,
        cfg_no_wind,
        tmp_path / "nowind" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=False,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: unit test",
        embed_gis_plates=True,
        gis_visual_bundle=gis_no_wind,
    )
    assert out_no_wind.visuals is not None and out_no_wind.visuals["figure_count"] == 4
    assert "<!--VIS-01:" not in out_no_wind.html_path.read_text(encoding="utf-8")

    # Fail-closed on config_sha256 mismatch between GIS catalogue and active run_manifest.
    wrong_sha = "f" * 64 if cfg_sha != "f" * 64 else "e" * 64
    mismatched_gis = _emit_synthetic_gis_bundle(tmp_path / "mismatch", wrong_sha)
    with pytest.raises(VisualProvenanceError, match="config_sha256"):
        emit_lender_report_from_pipeline(
            result,
            cfg_path,
            tmp_path / "mismatch_out.html",
            capital_risk_not_run="not run: unit test",
            require_pdf=False,
            sensitivity_computer=_stub_sensitivity,
            embed_gis_plates=True,
            gis_visual_bundle=mismatched_gis,
        )

    # Fail-closed on tampered PNG bytes inside the GIS bundle directory.
    tampered_dir = tmp_path / "tampered_gis"
    tampered_gis = emit_gis_visual_plates(
        GisVisualEmitSpec(
            scenario_name="p4b_synthetic",
            pads=(
                GisPadPoint(
                    pad_id="T01", entity="spv_a", lon_deg=79.820, lat_deg=8.240
                ),
                GisPadPoint(
                    pad_id="T02", entity="spv_a", lon_deg=79.826, lat_deg=8.245
                ),
            ),
            config_sha256=cfg_sha,
        ),
        tampered_dir,
    )
    Path(tampered_gis.plate_paths["pad_layout"]).write_bytes(b"corrupted-png")
    with pytest.raises(VisualProvenanceError, match="SHA-256 mismatch"):
        emit_lender_report_from_pipeline(
            result,
            cfg_path,
            tmp_path / "tampered_out.html",
            capital_risk_not_run="not run: unit test",
            require_pdf=False,
            sensitivity_computer=_stub_sensitivity,
            embed_gis_plates=True,
            gis_visual_bundle=tampered_gis,
        )


def test_compact_automated_evidence_readiness_annex_vs_full_rendering(
    tmp_path: Path,
) -> None:
    # Settings validation for compact_automated_missing.
    assert settings_from_config({"enabled": True}).compact_automated_missing is True
    assert (
        dbpl_settings_from_config(
            {
                "evidence_readiness": {
                    "enabled": True,
                    "compact_automated_missing": False,
                }
            }
        ).compact_automated_missing
        is False
    )
    with pytest.raises(DbplEvidenceReadinessError, match="compact_automated_missing"):
        settings_from_config({"enabled": True, "compact_automated_missing": "yes"})
    with pytest.raises(ValueError, match="compact_automated_missing"):
        validate_emitter_config_placement(
            {
                "emit_lender_report": True,
                "lender_report": {
                    "dbpl": {
                        "evidence_readiness": {
                            "enabled": True,
                            "compact_automated_missing": 1,
                        }
                    }
                },
            },
            {},
        )

    cfg_path, raw_cfg, result, _ = _build_synthetic_case(tmp_path)
    er_auto = build_default_evidence_readiness_input(result, cfg_path)
    annex_auto = build_dbpl_evidence_readiness_annex(
        er_auto,
        scenario_variant="p4b_synthetic",
        run_manifest=result["run_manifest"],
        scenario_config=evaluated_scenario_config(dict(raw_cfg)),
    )

    # Canonical data model and receipt remain 100% intact (all 20 rows, missing=20, hold/ungraded).
    assert len(annex_auto.sections) == 20
    receipt = annex_auto.receipt()
    assert receipt["section_counts"]["missing"] == 20
    assert receipt["achieved_grade"] == AchievedGrade.UNGRADED.value
    assert receipt["release_status"] == PackageReleaseStatus.HOLD.value
    assert receipt["hold_active"] is True
    assert set(HOLD_UNION).issubset(set(receipt["surviving_holds"]))

    compact_html = render_dbpl_evidence_readiness_annex_html(
        annex_auto, compact_automated_missing=True
    )
    full_html = render_dbpl_evidence_readiness_annex_html(
        annex_auto, compact_automated_missing=False
    )
    assert "Automated-run compact disposition rollup:" in compact_html
    assert "all_20_canonical_sections" in compact_html
    assert "Automated-run compact disposition rollup:" not in full_html
    assert "all_20_canonical_sections" not in full_html
    assert len(compact_html) < len(full_html)

    # Human/explicit review bundle (declared_by != pipeline:run_full_pipeline_v14) ALWAYS renders full 20 rows!
    er_human = er_auto.model_copy(
        update={
            "review_state": DeclaredReviewState(
                overall_status=ReviewStatus.NOT_REVIEWED,
                declared_by="human_review_coordinator",
                summary="Explicit human review bundle under active HOLDs (#1110, v15.6.1).",
                open_blocking_findings=0,
                open_non_blocking_findings=0,
                section_reviews=(),
            )
        }
    )
    annex_human = build_dbpl_evidence_readiness_annex(
        er_human,
        scenario_variant="p4b_synthetic",
        run_manifest=result["run_manifest"],
        scenario_config=evaluated_scenario_config(dict(raw_cfg)),
    )
    human_html = render_dbpl_evidence_readiness_annex_html(
        annex_human, compact_automated_missing=True
    )
    assert "Automated-run compact disposition rollup:" not in human_html
    assert "Executive investment thesis" in human_html

    # End-to-end DBPL PDF comparison: compact default vs full 20-row mode reduces PDF page count!
    out_compact = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "compact_pdf" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: unit test",
        dbpl_evidence_readiness=DbplEvidenceReadinessSettings(
            enabled=True, compact_automated_missing=True
        ),
        evidence_readiness_input=er_auto,
    )
    out_full = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        tmp_path / "full_pdf" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: unit test",
        dbpl_evidence_readiness=DbplEvidenceReadinessSettings(
            enabled=True, compact_automated_missing=False
        ),
        evidence_readiness_input=er_auto,
    )
    assert out_compact.pdf_path is not None and out_full.pdf_path is not None
    assert out_compact.evidence_readiness == out_full.evidence_readiness
    with (
        _pymupdf().open(out_compact.pdf_path) as pdf_c,
        _pymupdf().open(out_full.pdf_path) as pdf_f,
    ):
        pages_compact = len(pdf_c)
        pages_full = len(pdf_f)
        text_compact = "\n".join(p.get_text() for p in pdf_c)
    assert pages_compact < pages_full
    assert (pages_full - pages_compact) >= 3
    assert ANNEX_HEADING in text_compact
    assert "#1110" in text_compact and "v15.6.1" in text_compact
    assert F5_NON_RELIANCE_NOTICE[:40] in text_compact


def test_cli_forwards_built_sidecars_and_gis_bundle_to_lender_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path, raw_cfg, result, cfg_sha = _build_synthetic_case(tmp_path)
    trend_block = serialize_resource_trend(_synthetic_solar_trend_analysis())
    solar_json = tmp_path / "frozen_solar_export.json"
    solar_json.write_text(
        json.dumps(
            {
                "solar_export": {
                    "net_aep_p50_gwh": 166.44,
                    "capacity_factor_p50": 0.38,
                },
                "long_term_trend": trend_block,
            }
        ),
        encoding="utf-8",
    )
    gis_receipt = _emit_synthetic_gis_bundle(tmp_path, cfg_sha)
    ig_grid = _synthetic_interaction_grid()
    tc_block = TechComparisonBlock(
        rows=[TechComparisonRow(label="Case A", project_irr=0.104)]
    )
    gs_model = _synthetic_grid_model(marginal_scr=False)

    monkeypatch.setattr(rfp, "run_v14_pipeline", lambda **kw: copy.deepcopy(result))
    monkeypatch.setattr(rfp, "_load_solar_export", lambda p: {})
    monkeypatch.setattr(
        rfp,
        "_apply_solar_to_scenario",
        lambda *a, **kw: Path(cfg_path),
    )

    def fake_ig(res: Any, scen: Any, out: Path, **kw: Any) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("<html>ig</html>", encoding="utf-8")
        if kw.get("on_built"):
            kw["on_built"](ig_grid)
        return out

    def fake_tc(res: Any, scen: Any, out: Path, **kw: Any) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("<html>tc</html>", encoding="utf-8")
        if kw.get("on_built"):
            kw["on_built"](tc_block)
        return out

    def fake_gs(res: Any, scen: Any, out: Path, **kw: Any) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("<html>gs</html>", encoding="utf-8")
        if kw.get("on_built"):
            kw["on_built"](gs_model)
        return out

    def fake_gis(res: Any, scen_cfg: Any, target: Path, **kw: Any) -> Any:
        return gis_receipt, {"status": "ok", "release_authorized": False}

    observed_lr_kwargs: dict[str, Any] = {}

    def fake_lr(res: Any, scen: Any, out: Path, **kw: Any) -> Any:
        from app.reports.lender_report_emit import LenderReportOutput

        observed_lr_kwargs.update(kw)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("<html>lr</html>", encoding="utf-8")
        pdf = out.with_suffix(".pdf")
        pdf.write_bytes(b"%PDF-1.4\n")
        return LenderReportOutput(
            html_path=out,
            pdf_path=pdf,
            pdf_not_written=None,
            sections_not_run=(),
            visuals={"status": "gis_plates_embedded", "figure_count": 4},
        )

    monkeypatch.setattr(
        "app.reports.interaction_grid_emit.emit_interaction_grid_report_from_pipeline",
        fake_ig,
    )
    monkeypatch.setattr(
        "app.reports.tech_comparison_emit.emit_tech_comparison_report_from_pipeline",
        fake_tc,
    )
    monkeypatch.setattr(
        "app.reports.grid_screening_emit.emit_grid_screening_report_from_pipeline",
        fake_gs,
    )
    monkeypatch.setattr(
        "analytics.gis.visual_emitter.emit_gis_visual_plates_from_pipeline",
        fake_gis,
    )
    monkeypatch.setattr(
        "app.reports.lender_report_emit.emit_lender_report_from_pipeline",
        fake_lr,
    )

    cli_cfg = OmegaConf.merge(
        OmegaConf.load("conf/run_full_pipeline_v14.yaml"),
        OmegaConf.create(
            {
                "config": str(cfg_path),
                "export_dir": str(tmp_path / "cli_out"),
                "write_artifacts": True,
                "run_scoped": False,
                "validation_mode": "off",
                "run_intake": {"required": False},
                "solar_assessment_json": str(solar_json),
                "emit_all": False,
                "emit_executive_workbook": False,
                "emit_interaction_grid": True,
                "emit_tech_comparison": True,
                "tech_comparison": {
                    "scenarios": [{"label": "Case A", "config": str(cfg_path)}]
                },
                "emit_grid_screen": True,
                "emit_gis_visual_plates": True,
                "gis_visual_emitter": {"enabled": True},
                "emit_lender_report": True,
                "lender_report": {"embed_gis_plates": True},
            }
        ),
    )
    rfp.cli.__wrapped__(cli_cfg)
    out_json = json.loads(capsys.readouterr().out)

    assert observed_lr_kwargs["interaction_grid"] is ig_grid
    assert observed_lr_kwargs["tech_comparison"] is tc_block
    assert observed_lr_kwargs["grid_screen"] is gs_model
    assert observed_lr_kwargs["resource_trend"] == trend_block
    assert observed_lr_kwargs["embed_gis_plates"] is True
    assert observed_lr_kwargs["gis_visual_bundle"] is gis_receipt
    assert out_json["emitter_receipt"]["all_planned_succeeded"] is True
    assert (
        hashlib.sha256(json.dumps(raw_cfg, sort_keys=True).encode("utf-8")).hexdigest()
        != ""
    )


def test_defensive_edge_branches_for_trend_grid_gis_and_compact_annex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.reports.lender_report_emit import _embed_verified_gis_plates_html

    cfg_path, raw_cfg, result, cfg_sha = _build_synthetic_case(tmp_path)
    gis_receipt = _emit_synthetic_gis_bundle(tmp_path, cfg_sha)

    # 1. serialize_resource_trend preserves exact 2-key contract; _build_resource_trend accepts rich Mapping trend & non-numeric recommendation value.
    live = _synthetic_solar_trend_analysis()
    ser_map = serialize_resource_trend(live)
    assert set(ser_map) == {"analyzed", "summary_records"}
    mapping_analysis = {
        "analyzed": True,
        "summary_records": ser_map["summary_records"],
        "markdown": live["markdown"],
        "trend": {
            "start_year": 2001,
            "end_year": 2024,
            "n_years": 24,
            "mk_tau": 0.25,
            "mk_pvalue": 0.04,
            "significant": True,
            "sen_slope_per_decade": 1.2,
            "ols_r2": 0.18,
            "classification": "secular_trend",
            "classification_note": "Mapping trend input.",
        },
        "recommendation": {
            "central_basis": "recent_5yr",
            "p50_gwh": "not-a-float",
            "p50_cf": 0.38,
        },
    }
    built_map = _build_resource_trend(mapping_analysis)
    assert built_map is not None
    assert built_map.reference_period == "2001-2024 (24 yr)"
    assert built_map.recommended_p50_gwh is None

    # 2. _build_resource_trend string booleans, empty records, and invalid input types.
    legacy_str_true = {
        "analyzed": True,
        "summary_records": [
            {
                "Metric": r["Metric"],
                "Value": (
                    "true" if r["Metric"] == "Trend significant (5%)" else r["Value"]
                ),
            }
            for r in ser_map["summary_records"]
        ],
    }
    legacy_str_false = {
        "analyzed": True,
        "summary_records": [
            {
                "Metric": r["Metric"],
                "Value": (
                    "no" if r["Metric"] == "Trend significant (5%)" else r["Value"]
                ),
            }
            for r in ser_map["summary_records"]
        ],
    }
    b_true = _build_resource_trend(legacy_str_true)
    b_false = _build_resource_trend(legacy_str_false)
    assert b_true is not None and b_true.trend_significant is True
    assert b_false is not None and b_false.trend_significant is False
    assert _build_resource_trend({"analyzed": True, "summary_records": []}) is None
    assert (
        _build_resource_trend({"analyzed": True, "summary_records": [{"bad": 1}]})
        is None
    )
    with pytest.raises(TypeError, match="summary_df"):
        _build_resource_trend({"analyzed": True})

    # 3. _build_grid_screen_summary passthrough & invalid object rejection.
    gs_block = _build_grid_screen_summary(_synthetic_grid_model(marginal_scr=True))
    assert gs_block is not None
    assert _build_grid_screen_summary(gs_block) is gs_block
    with pytest.raises(TypeError, match="study.strength"):
        _build_grid_screen_summary(object())

    # 4. _embed_verified_gis_plates_html defensive validations (run_manifest, bundle shapes, missing anchor).
    base_html = "<html><body><h2>Executive</h2><!--VIS-01:executive--></body></html>"
    with pytest.raises(VisualProvenanceError, match="mapping run_manifest"):
        _embed_verified_gis_plates_html(
            base_html, gis_visual_bundle=gis_receipt, run_manifest=None
        )
    with pytest.raises(VisualProvenanceError, match="config_sha256 is required"):
        _embed_verified_gis_plates_html(
            base_html,
            gis_visual_bundle=gis_receipt,
            run_manifest={"config_sha256": "bad"},
        )
    with pytest.raises(ValueError, match="non-empty manifest_path"):
        _embed_verified_gis_plates_html(
            base_html,
            gis_visual_bundle={"manifest_path": ""},
            run_manifest=result["run_manifest"],
        )
    with pytest.raises(ValueError, match="expose a non-empty manifest_path"):
        _embed_verified_gis_plates_html(
            base_html,
            gis_visual_bundle=object(),
            run_manifest=result["run_manifest"],
        )
    with pytest.raises(VisualProvenanceError, match="missing from rendered"):
        _embed_verified_gis_plates_html(
            "<html><body>no anchors</body></html>",
            gis_visual_bundle=gis_receipt,
            run_manifest=result["run_manifest"],
        )
    # Path and Mapping bundle inputs both succeed cleanly.
    emb_from_path, rec_p = _embed_verified_gis_plates_html(
        base_html,
        gis_visual_bundle=Path(gis_receipt.manifest_path),
        run_manifest=result["run_manifest"],
    )
    emb_from_map, rec_m = _embed_verified_gis_plates_html(
        base_html,
        gis_visual_bundle={"manifest_path": gis_receipt.manifest_path},
        run_manifest=result["run_manifest"],
    )
    assert rec_p["figure_count"] == 4 and rec_m["figure_count"] == 4
    assert "GIS-PLATE-001" in emb_from_path and "GIS-PLATE-004" in emb_from_map

    # 5. _is_uniform_automated_missing_run negative branches (open findings, custom gaps).
    er_auto = build_default_evidence_readiness_input(result, cfg_path)
    er_with_finding = er_auto.model_copy(
        update={
            "review_state": DeclaredReviewState(
                overall_status=ReviewStatus.NOT_REVIEWED,
                declared_by="pipeline:run_full_pipeline_v14",
                summary="Automated run with synthetic non-blocking note.",
                open_blocking_findings=0,
                open_non_blocking_findings=1,
                section_reviews=(),
            )
        }
    )
    annex_finding = build_dbpl_evidence_readiness_annex(
        er_with_finding,
        scenario_variant="p4b_synthetic",
        run_manifest=result["run_manifest"],
        scenario_config=raw_cfg,
    )
    html_finding = render_dbpl_evidence_readiness_annex_html(
        annex_finding, compact_automated_missing=True
    )
    assert "Automated-run compact disposition rollup:" not in html_finding

    # 6. CLI emit_all re-raises when explicit lender_report.embed_gis_plates=True fails!
    monkeypatch.setattr(rfp, "run_v14_pipeline", lambda **kw: copy.deepcopy(result))

    def failing_lr(*a: Any, **kw: Any) -> Any:
        del a, kw
        raise RuntimeError("explicit GIS embedding failure")

    monkeypatch.setattr(
        "app.reports.lender_report_emit.emit_lender_report_from_pipeline",
        failing_lr,
    )
    fail_cli_cfg = OmegaConf.merge(
        OmegaConf.load("conf/run_full_pipeline_v14.yaml"),
        OmegaConf.create(
            {
                "config": str(cfg_path),
                "export_dir": str(tmp_path / "cli_fail"),
                "write_artifacts": True,
                "run_scoped": False,
                "validation_mode": "off",
                "run_intake": {"required": False},
                "emit_all": True,
                "emit_executive_workbook": False,
                "emit_interaction_grid": False,
                "emit_grid_screen": False,
                "lender_report": {"embed_gis_plates": True},
            }
        ),
    )
    with pytest.raises(SystemExit) as excinfo:
        rfp.cli.__wrapped__(fail_cli_cfg)
    assert excinfo.value.code == 1
    assert "explicit GIS embedding failure" in capsys.readouterr().out

    # 7. Additional defensive branches: empty GIS catalogue, non-missing section annex, and CLI non-bool embed_gis_plates.
    empty_gis_dir = tmp_path / "empty_gis"
    empty_gis_dir.mkdir(parents=True, exist_ok=True)
    empty_cat_bytes = b'{\n  "assets": [],\n  "schema_version": "1.0"\n}\n'
    (empty_gis_dir / "admitted-gis-catalogue.json").write_bytes(empty_cat_bytes)
    empty_cat_sha = hashlib.sha256(empty_cat_bytes).hexdigest()
    (empty_gis_dir / "MANIFEST.sha256").write_text(
        f"{empty_cat_sha}  admitted-gis-catalogue.json\n", encoding="utf-8"
    )
    with pytest.raises(VisualProvenanceError, match="zero assets"):
        _embed_verified_gis_plates_html(
            base_html,
            gis_visual_bundle=empty_gis_dir / "MANIFEST.sha256",
            run_manifest=result["run_manifest"],
        )

    from analytics.feasibility_sections import (
        SectionArtifactBinding,
        load_feasibility_taxonomy,
    )

    tax = load_feasibility_taxonomy()
    er_partial_na = er_auto.model_copy(
        update={
            "section_bindings": tuple(
                SectionArtifactBinding(
                    section=sec,
                    status="not_applicable" if i == 0 else "missing",
                    has_substantive_evidence=False,
                    reason=(
                        "Not applicable to synthetic screening case."
                        if i == 0
                        else "No section artifact supplied."
                    ),
                )
                for i, sec in enumerate(tax.section_names)
            )
        }
    )
    annex_partial_na = build_dbpl_evidence_readiness_annex(
        er_partial_na,
        scenario_variant="p4b_synthetic",
        run_manifest=result["run_manifest"],
        scenario_config=raw_cfg,
    )
    assert (
        "Automated-run compact disposition rollup:"
        not in render_dbpl_evidence_readiness_annex_html(
            annex_partial_na, compact_automated_missing=True
        )
    )
