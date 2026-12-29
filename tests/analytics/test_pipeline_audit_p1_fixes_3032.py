"""Focused TEST-01 regressions for Dolphin P1 pipeline audit fixes (#3032).

Covers:
1. F-01: ``dfi_workbook`` emission on ``scenarios/dutchbay_wind_bess_2026.yaml``
   succeeds end-to-end with exact negative >15-sig-digit float preservation
   (``fx.annual_depr == '-0.006785459727779635'`` under ``'@'`` format), passes
   ``verify_dfi_workbook`` and LibreOffice headless recalculation with zero formula
   errors, while hostile formula-injection payloads (``-SUM(A1)``, ``-1+1``, ``=A1``,
   ``+1``, ``@cmd``, ``-0.5``, or ``number_format='General'``) still fail closed.
2. F-03: A 20-trial Monte Carlo run emits ``< 50`` ``INFO`` log records and ``0``
   spurious ``equity_irr not computed`` warnings, while direct
   ``calculate_scenario_kpis(...)`` without an equity waterfall result still emits
   the ``equity_irr not computed`` warning.
3. F-08: ``_apply_wind_to_scenario`` writes transient patched scenario YAMLs inside
   an isolated ``TemporaryDirectory`` outside tracked ``scenarios/`` (creating zero
   files in ``scenarios/`` before and after cleanup), and
   ``era5_config_from_scenario`` resolves ``project.name`` (``"DutchBay Wind + BESS"``)
   when top-level ``name`` is absent.
"""

from __future__ import annotations

import importlib
import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from pydantic import ValidationError

import run_full_pipeline_v14 as rfp
from analytics.core.metrics import calculate_scenario_kpis
from analytics.dfi_workbook.foundation import WorkbookInputItem
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.scenario_loader import load_scenario_config
from wind_resource.arco_assessment import era5_config_from_scenario

REPO_ROOT = Path(__file__).resolve().parents[2]
WIND_BESS_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_wind_bess_2026.yaml"
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
_EXCEL_ERROR_TOKENS = (
    "#REF!",
    "#DIV/0!",
    "#VALUE!",
    "#NAME?",
    "#N/A",
    "#NUM!",
    "Err:",
)


def _base_input_kwargs() -> dict[str, Any]:
    return {
        "key": "fx.annual_depr",
        "section": "FX & Macro",
        "label": "Annual FX Depreciation",
        "value": "-0.006785459727779635",
        "unit": "pct/yr",
        "number_format": "@",
        "provenance": "scenario:fx.annual_depr",
    }


@pytest.mark.parametrize(
    ("bad_value", "bad_format"),
    [
        ("-SUM(A1)", "@"),
        ("-1+1", "@"),
        ("=A1", "@"),
        ("=1+1", "@"),
        ("+1", "@"),
        ("@cmd", "@"),
        ("-A1", "@"),
        ("-1", "@"),
        ("-0.5", "@"),
        (" -0.006785459727779635", "@"),
        ("-0.006785459727779635 ", "@"),
        ("-0.006785459727779635", "General"),
        ("-inf", "@"),
        ("-nan", "@"),
        ("-0.0", "@"),
        ("-1e-400", "@"),
        ("-1e400", "@"),
    ],
)
def test_f01_dfi_workbook_rejects_hostile_formula_injection_and_non_at_negative_strings(
    bad_value: str, bad_format: str
) -> None:
    """F-01 negative control: formula triggers and <=15-digit / non-'@' '-' strings fail closed."""
    payload = _base_input_kwargs() | {
        "value": bad_value,
        "number_format": bad_format,
    }
    with pytest.raises(ValidationError, match="forbidden formula-injection character"):
        WorkbookInputItem.model_validate(payload)

    valid = WorkbookInputItem.model_validate(_base_input_kwargs())
    assert valid.value == "-0.006785459727779635"
    assert valid.number_format == "@"

    # Non-value fields (key, section, label, unit, provenance) never accept leading '-'.
    for field_name in ("key", "section", "label", "unit", "provenance"):
        with pytest.raises(
            ValidationError, match="forbidden formula-injection character"
        ):
            WorkbookInputItem.model_validate(
                _base_input_kwargs() | {field_name: "-0.006785459727779635"}
            )


def test_f01_end_to_end_dfi_workbook_emission_on_dutchbay_wind_bess_2026(
    tmp_path: Path,
) -> None:
    """F-01 oracle: live CLI dfi_workbook emission on dutchbay_wind_bess_2026 succeeds cleanly."""
    export_dir = tmp_path / "export"
    receipt_path = tmp_path / "native_receipt.json"
    workbook_path = tmp_path / "dfi_workbook.xlsx"

    cmd = [
        sys.executable,
        str(REPO_ROOT / "run_full_pipeline_v14.py"),
        "config=scenarios/dutchbay_wind_bess_2026.yaml",
        f"export_dir={export_dir}",
        "write_artifacts=true",
        "run_scoped=true",
        "emit_all=false",
        "emit_executive_workbook=true",
        "emit_ann_c_joint=false",
        "run_intake.required=false",
        f"native_receipt.path={receipt_path}",
        f"dfi_workbook.path={workbook_path}",
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert (
        proc.returncode == 0
    ), f"Pipeline failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    json_start = proc.stdout.find("{\n")
    assert json_start != -1, f"Missing JSON payload in stdout:\n{proc.stdout}"
    payload = json.loads(proc.stdout[json_start:])
    assert payload["status"] == "success"
    assert workbook_path.is_file()
    assert receipt_path.is_file()

    # Inspect Inputs sheet for exact '-0.006785459727779635' string under '@' format.
    wb = openpyxl.load_workbook(workbook_path, data_only=False)
    try:
        inputs_ws = wb["Inputs"]
        found_fx_depr = False
        for row_idx in range(2, inputs_ws.max_row + 1):
            if inputs_ws.cell(row=row_idx, column=1).value == "fx.annual_depr":
                val_cell = inputs_ws.cell(row=row_idx, column=4)
                assert val_cell.value == "-0.006785459727779635"
                assert val_cell.data_type == "s"
                assert val_cell.number_format == "@"
                found_fx_depr = True
                break
        assert (
            found_fx_depr
        ), "fx.annual_depr missing from emitted DFI workbook Inputs sheet"
    finally:
        wb.close()

    # Independently re-verify via verify_dfi_workbook consumer.
    scoped_dirs = [p for p in export_dir.iterdir() if p.is_dir()]
    assert len(scoped_dirs) == 1
    native_root = scoped_dirs[0].resolve()
    receipt_mod = importlib.import_module("scripts.verify_native_artifact_receipt")
    ledger_mod = importlib.import_module("scripts.ann_b_native_ledger")
    adapter_mod = importlib.import_module("scripts.dfi_native_adapter")
    consumer_mod = importlib.import_module("scripts.dfi_workbook_consumer")
    expected = receipt_mod.closed_native_expectation_from_summary(native_root)

    resolved_cfg = payload["scenario_result"]["config"]
    reconciliation = ledger_mod.reconcile_verified_native_emitters(
        native_root,
        receipt_path.read_bytes(),
        trusted_sha256=payload["native_receipt"]["sha256"],
        expected=expected,
    )
    projected_inputs = adapter_mod.project_scenario_inputs(
        resolved_cfg,
        resolved_config_sha256=expected.run_identity.config_sha256,
    )
    verification = consumer_mod.verify_dfi_workbook(
        workbook_path,
        trusted_sha256=payload["dfi_workbook"]["sha256"],
        metadata={
            "project_name": "DutchBay Wind + BESS",
            "scenario_name": "dutchbay_wind_bess_2026",
            "run_mode": expected.run_identity.validation_mode,
            "config_sha256": expected.run_identity.config_sha256,
            "engine_version": expected.run_identity.engine_version,
            "generated_at": expected.run_identity.generated_at,
        },
        inputs=projected_inputs,
        execution_records=reconciliation.ledger,
    )
    assert verification["workbook_sha256"] == payload["dfi_workbook"]["sha256"]

    # LibreOffice headless formula recalculation oracle when soffice is available.
    soffice = shutil.which("soffice")
    if soffice is not None:
        recalc_dir = tmp_path / "recalc"
        recalc_dir.mkdir()
        lo_proc = subprocess.run(
            [
                soffice,
                f"-env:UserInstallation={(tmp_path / 'lo_profile').as_uri()}",
                "--headless",
                "--convert-to",
                "xlsx",
                "--outdir",
                str(recalc_dir),
                str(workbook_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert lo_proc.returncode == 0, lo_proc.stderr
        recalc_wb = openpyxl.load_workbook(
            recalc_dir / workbook_path.name, data_only=True
        )
        try:
            for ws in recalc_wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for cell_val in row:
                        if isinstance(cell_val, str):
                            for err_tok in _EXCEL_ERROR_TOKENS:
                                assert (
                                    err_tok not in cell_val
                                ), f"Formula error {err_tok} in {ws.title}: {cell_val!r}"
            # Confirm Module_Ledger Status Rollup total recalculated to a positive integer.
            ledger_ws = recalc_wb["Module_Ledger"]
            total_row = None
            for r in range(2, ledger_ws.max_row + 1):
                if ledger_ws.cell(row=r, column=9).value == "Total":
                    total_row = r
                    break
            assert total_row is not None
            total_count = ledger_ws.cell(row=total_row, column=10).value
            assert isinstance(total_count, (int, float)) and total_count > 0
        finally:
            recalc_wb.close()


def test_f03_mc_20_trials_log_hygiene_and_direct_equity_irr_warning_preserved(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F-03 oracle: 20-trial MC emits <50 INFO lines and 0 spurious equity_irr warnings."""
    cfg = load_scenario_config(WIND_BESS_SCENARIO)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        mc_res = run_monte_carlo_analysis(base_config=cfg, n_trials=20, seed=42)

    assert mc_res.iterations == 20
    info_records = [r for r in caplog.records if r.levelno == logging.INFO]
    equity_irr_warnings = [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and "equity_irr not computed" in r.getMessage()
    ]
    assert (
        len(info_records) < 50
    ), f"Expected < 50 INFO lines for 20-trial MC run, got {len(info_records)}"
    assert (
        len(equity_irr_warnings) == 0
    ), f"Unexpected spurious equity_irr warnings: {[r.getMessage() for r in equity_irr_warnings]}"

    # Direct caller omitting equity distribution must STILL emit the warning.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="analytics.core.metrics"):
        direct_kpis = calculate_scenario_kpis(
            config=cfg,
            cfads_series_usd=[25_000_000.0] * 20,
            discount_rate=0.08,
        )
    assert direct_kpis["equity_irr"] is None
    assert any(
        "equity_irr not computed" in r.getMessage() for r in caplog.records
    ), "Direct calculate_scenario_kpis without equity waterfall must still warn"

    # Also verify non-deductible interest & validation_mode='off' inline evaluation stay quiet at INFO.
    from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced

    no_ded_cfg = dict(cfg, tax=dict(cfg["tax"], interest_deductibility=False))
    caplog.clear()
    with caplog.at_level(logging.INFO):
        off_res = run_v14_pipeline_enhanced(no_ded_cfg, validation_mode="off")
    assert off_res["status"] == "success"
    assert not [
        r
        for r in caplog.records
        if r.levelno == logging.INFO and r.name == "analytics.pipeline_v14_enhanced"
    ]


def test_f08_wind_patch_writes_outside_scenarios_and_era5_resolves_project_name(
    tmp_path: Path,
) -> None:
    """F-08 oracle: _apply_wind_to_scenario creates 0 files in scenarios/ and era5 reads project.name."""
    scenarios_dir = REPO_ROOT / "scenarios"
    before_files = set(scenarios_dir.iterdir())

    # Build a matching WindCashflowExport JSON for dutchbay_lendercase_2025Q4 (validate_only).
    lender_cfg = load_scenario_config(LENDER_SCENARIO)
    cap_mw = float(lender_cfg["project"]["capacity_mw"])
    cf = float(lender_cfg["project"]["capacity_factor"])
    net_aep_mwh = cap_mw * 8760.0 * cf
    n_turbines = int(lender_cfg["turbine"]["n_turbines"])
    ppa_years = int(lender_cfg["project"]["life_years"])
    tariff_lkr = float(lender_cfg["tariff"]["lkr_per_kwh"])
    fx_lkr = float(lender_cfg["fx"]["start_lkr_per_usd"])
    rev_usd = (net_aep_mwh * 1000.0 * tariff_lkr) / fx_lkr
    wind_export = {
        "scenario": "P50",
        "annual_generation_mwh": net_aep_mwh,
        "capacity_factor_percent": cf * 100.0,
        "revenue_annual_usd": rev_usd,
        "revenue_cumulative_usd": rev_usd * ppa_years,
        "project_capacity_mw": cap_mw,
        "num_turbines": n_turbines,
        "rated_capacity_per_turbine_kw": (cap_mw * 1000.0) / n_turbines,
        "ppa_years": ppa_years,
        "tariff_lkr_per_kwh": tariff_lkr,
        "exchange_rate_lkr_usd": fx_lkr,
    }
    wind_json = tmp_path / "wind_export.json"
    wind_json.write_text(json.dumps(wind_export), encoding="utf-8")

    patched_path = rfp._apply_wind_to_scenario(
        scenario_path=LENDER_SCENARIO,
        wind_export_path=wind_json,
        adapter_mode="validate_only",
        tolerance_pct=1.0,
        scenario_name="P50",
    )
    try:
        during_files = set(scenarios_dir.iterdir())
        assert (
            during_files == before_files
        ), f"_apply_wind_to_scenario created file(s) inside scenarios/: {during_files - before_files}"
        assert patched_path.is_file()
        assert scenarios_dir.resolve() not in patched_path.resolve().parents
        patched_parent = patched_path.parent
        assert patched_parent.exists()
    finally:
        rfp._cleanup_patched_scenarios([patched_path])

    assert not patched_path.exists()
    assert not patched_parent.exists()
    assert set(scenarios_dir.iterdir()) == before_files

    # Verify era5_config_from_scenario reads project.name when top-level name is absent.
    wind_bess_cfg = load_scenario_config(WIND_BESS_SCENARIO)
    assert "name" not in wind_bess_cfg
    era5_req = era5_config_from_scenario(wind_bess_cfg)
    assert era5_req.project_name == "DutchBay Wind + BESS"

    # Precedence check: top-level name and era5.project_name still override project.name.
    with_top_name = dict(wind_bess_cfg, name="Top Level Wind Name")
    assert (
        era5_config_from_scenario(with_top_name).project_name == "Top Level Wind Name"
    )

    fallback_cfg = dict(wind_bess_cfg, project={})
    assert era5_config_from_scenario(fallback_cfg).project_name == "site"

    # Relative approved_sources_yaml is resolved against source scenario parent when written to TemporaryDirectory.
    rel_src = tmp_path / "src_dir" / "scen.yaml"
    rel_src.parent.mkdir(parents=True, exist_ok=True)
    rel_src.write_text("project:\n  name: Test\n", encoding="utf-8")
    approved_file = rel_src.parent / "local_sources.yaml"
    approved_file.write_text("{}\n", encoding="utf-8")
    patched_rel = rfp._write_temp_patched_scenario_yaml(
        rel_src,
        {
            "project": {"name": "Test"},
            "resource": {
                "power_curve": {"approved_sources_yaml": "local_sources.yaml"}
            },
        },
    )
    try:
        import yaml as _yaml

        loaded_rel = _yaml.safe_load(patched_rel.read_text(encoding="utf-8"))
        assert loaded_rel["resource"]["power_curve"]["approved_sources_yaml"] == str(
            approved_file.resolve()
        )
    finally:
        rfp._cleanup_patched_scenarios([patched_rel])
    assert not patched_rel.exists()

    # Unserializable payload cleans up its TemporaryDirectory on error without leaking.
    import yaml as _yaml_err

    with pytest.raises(_yaml_err.representer.RepresenterError):
        rfp._write_temp_patched_scenario_yaml(rel_src, {"bad": object()})
