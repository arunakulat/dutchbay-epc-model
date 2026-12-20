"""Tests for cross-technology yield-consistency certificate, Hydra CLI, and emitter (#2631)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
import yaml
from omegaconf import OmegaConf
from pydantic import ValidationError

from analytics.emit_selection import (
    STATUS_NOT_RUN,
    STATUS_RUN,
    plan_emitters,
    validate_emitter_config_placement,
)
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.scenario_loader import load_scenario_config
from analytics.yield_consistency import (
    TechYieldCheck,
    YieldConsistencyError,
    _canonical_cert_sha256,
    build_yield_consistency_certificate,
    read_regular_file_bytes,
    verify_yield_consistency_certificate,
    write_regular_file_bytes,
)
from app.reports.yield_consistency_emit import (
    DEFAULT_YIELD_CERTIFICATE_NAME,
    emit_yield_consistency_from_pipeline,
    write_certificate_json,
)
from scripts.check_yield_consistency_hydra import run_check

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
BLUE_WHALE_SCENARIO = REPO_ROOT / "scenarios" / "blue_whale_wind_lot5b_2026.yaml"
CLI_SCRIPT = REPO_ROOT / "scripts" / "check_yield_consistency_hydra.py"


def _hand_gross_gwh(cap_mw: float, cf: float) -> float:
    return cap_mw * cf * 8.760


def _hand_net_gwh(
    cap_mw: float,
    cf: float,
    grid_loss_pct: float = 0.0,
    curtailment_pct: float = 0.0,
    grid_outage_pct: float = 0.0,
) -> float:
    return (
        _hand_gross_gwh(cap_mw, cf)
        * (1.0 - grid_loss_pct)
        * (1.0 - curtailment_pct)
        * (1.0 - grid_outage_pct)
    )


def test_committed_scenarios_closed_form_oracles_and_verification() -> None:
    # Single-tech wind lender case (with committed aep_summary_path + expected_results).
    lender_cfg = load_scenario_config(LENDER_SCENARIO)
    lender_res = cast(
        dict[str, Any],
        evaluate_with_overrides(LENDER_SCENARIO, return_full_result=True),
    )
    cert_lender = build_yield_consistency_certificate(
        lender_res["scenario_result"]["config"],
        config_path=LENDER_SCENARIO,
        pipeline_result=lender_res,
    )
    verified_lender = verify_yield_consistency_certificate(cert_lender)
    assert verified_lender.overall_status == "VERIFIED"
    assert verified_lender.hold_union == HOLD_UNION
    assert verified_lender.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert verified_lender.release_authorized is False
    by_tech = {c.technology: c for c in verified_lender.checks}
    assert by_tech["wind"].status == "VERIFIED"
    assert by_tech["wind"].reference_sha256 is not None
    assert len(by_tech["wind"].reference_sha256) == 64
    assert by_tech["hybrid_portfolio"].status == "VERIFIED"
    row0_lender_gwh = float(lender_res["annual_rows"][0]["net_kwh"]) / 1e6
    assert by_tech["hybrid_portfolio"].billed_year1_gwh == pytest.approx(
        row0_lender_gwh
    )
    expected_lender_wind = _hand_gross_gwh(
        float(lender_cfg["project"]["capacity_mw"]),
        float(lender_cfg["project"]["capacity_factor"]),
    )
    assert by_tech["wind"].billed_year1_gwh == pytest.approx(expected_lender_wind)

    # Multi-tech wind + BESS (Blue Whale Lot 5B).
    bw_res = cast(
        dict[str, Any],
        evaluate_with_overrides(BLUE_WHALE_SCENARIO, return_full_result=True),
    )
    cert_bw = build_yield_consistency_certificate(
        bw_res["scenario_result"]["config"],
        config_path=BLUE_WHALE_SCENARIO,
        pipeline_result=bw_res,
    )
    verify_yield_consistency_certificate(cert_bw)
    bw_by_tech = {c.technology: c for c in cert_bw.checks}
    assert bw_by_tech["wind"].status == "VERIFIED"
    assert bw_by_tech["wind"].billed_year1_gwh == pytest.approx(
        _hand_gross_gwh(9.5, 0.48756)
    )
    assert bw_by_tech["bess"].status == "SKIPPED_NO_REFERENCE"
    assert bw_by_tech["hybrid_portfolio"].status == "VERIFIED"
    assert cert_bw.overall_status == "VERIFIED"


def test_hybrid_wind_solar_bess_and_responsiveness(tmp_path: Path) -> None:
    wind_ref = tmp_path / "wind_export.json"
    solar_ref = tmp_path / "solar_export.json"
    wind_gwh = _hand_gross_gwh(40.0, 0.35)
    solar_gwh = _hand_gross_gwh(10.0, 0.20)
    wind_ref.write_text(json.dumps({"net_site_aep_gwh": wind_gwh}), encoding="utf-8")
    solar_ref.write_text(
        json.dumps({"capacity_mw": 10.0, "capacity_factor_pct": 20.0}),
        encoding="utf-8",
    )
    expected_wind_sha = hashlib.sha256(wind_ref.read_bytes()).hexdigest()
    expected_solar_sha = hashlib.sha256(solar_ref.read_bytes()).hexdigest()

    blended_cf = (wind_gwh + solar_gwh) / (50.0 * 8.760)
    hybrid_cfg: dict[str, Any] = {
        "project": {
            "capacity_mw": 50.0,
            "capacity_factor": blended_cf,
            "grid_loss_pct": 0.02,
            "curtailment_pct": 0.01,
            "grid_outage_pct": 0.005,
        },
        "generation": {
            "technologies": {
                "wind": {
                    "capacity_mw": 40.0,
                    "capacity_factor": 0.35,
                    "aep_gwh": wind_gwh,
                },
                "solar": {
                    "type": "solar",
                    "capacity_mw": 10.0,
                    "capacity_factor": 0.20,
                    "aep_gwh": solar_gwh,
                },
                "bess_1": {"type": "bess", "power_mw": 5.0, "energy_mwh": 10.0},
            }
        },
        "resource": {
            "power_curve": {"source_id": "iea_10mw_reference"},
            "solar": {"aep_gwh": solar_gwh},
        },
        "aep_provenance": {"enforce": False},
    }
    expected_net_gwh = _hand_net_gwh(
        50.0,
        blended_cf,
        grid_loss_pct=0.02,
        curtailment_pct=0.01,
        grid_outage_pct=0.005,
    )
    cert = build_yield_consistency_certificate(
        hybrid_cfg,
        annual_rows=[{"net_energy_gwh": expected_net_gwh}],
        wind_export={"net_aep_p50_gwh": wind_gwh},
        wind_export_path=wind_ref,
        solar_export={"net_aep_gwh": solar_gwh},
        solar_export_path=solar_ref,
        bess_dispatch={
            "charge_gwh": 10.0,
            "discharge_gwh": 8.5,
            "round_trip_efficiency": 0.85,
            "expected_discharge_gwh": 8.5,
        },
    )
    verify_yield_consistency_certificate(cert)
    assert cert.overall_status == "VERIFIED"
    assert cert.provenance_status == "SKIPPED"
    by_tech = {c.technology: c for c in cert.checks}
    assert by_tech["wind"].reference_sha256 == expected_wind_sha
    assert by_tech["solar"].reference_sha256 == expected_solar_sha
    assert by_tech["bess"].status == "VERIFIED"
    assert by_tech["bess"].relative_delta_pct == pytest.approx(0.0)
    assert by_tech["hybrid_portfolio"].status == "VERIFIED"
    assert by_tech["hybrid_portfolio"].billed_year1_gwh == pytest.approx(
        expected_net_gwh
    )

    # TEST-01 responsiveness: perturb wind CF beyond tolerance -> FAILED; widen -> audited override.
    bad_cfg = copy.deepcopy(hybrid_cfg)
    bad_cfg["generation"]["technologies"]["wind"]["capacity_factor"] = 0.45
    failed_cert = build_yield_consistency_certificate(
        bad_cfg, wind_export_path=wind_ref
    )
    assert failed_cert.overall_status == "FAILED"
    assert any(
        c.technology == "wind" and c.status == "FAILED" for c in failed_cert.checks
    )

    widened = copy.deepcopy(bad_cfg)
    widened["aep_reconciliation"] = {"tolerance_pct": 40.0}
    widened_cert = build_yield_consistency_certificate(
        widened, wind_export_path=wind_ref
    )
    assert widened_cert.overall_status == "VERIFIED"
    assert all(c.audited_tolerance_override is True for c in widened_cert.checks)

    # Degenerate config with zero technologies / rows -> SKIPPED_NO_REFERENCE.
    empty_cert = build_yield_consistency_certificate({})
    assert empty_cert.overall_status == "SKIPPED_NO_REFERENCE"
    assert empty_cert.checks[0].technology == "hybrid_portfolio"


def test_provenance_bess_and_certificate_tamper_controls(tmp_path: Path) -> None:
    # Unknown provenance source_id -> provenance_status FAILED -> overall FAILED.
    bad_prov_cfg: dict[str, Any] = {
        "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
        "resource": {"power_curve": {"source_id": "unapproved_source_xyz"}},
    }
    bad_prov_cert = build_yield_consistency_certificate(bad_prov_cfg)
    assert bad_prov_cert.provenance_status == "FAILED"
    assert bad_prov_cert.overall_status == "FAILED"

    # Valid approved provenance source_id -> VERIFIED.
    good_prov_cfg: dict[str, Any] = {
        "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
        "resource": {"power_curve": {"source_id": "ECMWF_ERA5_2020_2024_DUTCHBAY"}},
    }
    good_prov_cert = build_yield_consistency_certificate(good_prov_cfg)
    assert good_prov_cert.provenance_status == "VERIFIED"
    assert good_prov_cert.overall_status == "SKIPPED_NO_REFERENCE"

    # BESS hostile controls.
    bess_cases: list[tuple[dict[str, Any], dict[str, Any] | None, str]] = [
        (
            {"b": {"type": "bess", "capacity_factor": 0.2}},
            None,
            "FAILED",
        ),
        (
            {"b": {"type": "bess", "annual_discharge_gwh": -1.0}},
            None,
            "FAILED",
        ),
        (
            {"b": {"type": "bess", "annual_discharge_gwh": 5.0}},
            None,
            "SKIPPED_NO_REFERENCE",
        ),
        (
            {"b": {"type": "bess"}},
            {"charge_gwh": 10.0},
            "FAILED",
        ),
        (
            {"b": {"type": "bess"}},
            {"charge_gwh": -1.0, "discharge_gwh": 0.0},
            "FAILED",
        ),
        (
            {"b": {"type": "bess"}},
            {"charge_gwh": 10.0, "discharge_gwh": 5.0, "round_trip_efficiency": 1.5},
            "FAILED",
        ),
        (
            {"b": {"type": "bess"}},
            {"charge_gwh": 10.0, "discharge_gwh": 9.5, "round_trip_efficiency": 0.85},
            "FAILED",
        ),
        (
            {"b": {"type": "bess"}},
            {"charge_gwh": 10.0, "discharge_gwh": 8.0, "round_trip_efficiency": 0.85},
            "VERIFIED",
        ),
        (
            {"b": {"type": "bess"}},
            {
                "charge_gwh": 10.0,
                "discharge_gwh": 8.0,
                "round_trip_efficiency": 0.85,
                "expected_discharge_gwh": -1.0,
            },
            "FAILED",
        ),
    ]
    for stor, dispatch, expected_status in bess_cases:
        c = build_yield_consistency_certificate(
            {"generation": {"technologies": stor}}, bess_dispatch=dispatch
        )
        assert c.checks[0].technology == "bess"
        assert c.checks[0].status == expected_status

    # Tamper controls on verify_yield_consistency_certificate.
    base_map = good_prov_cert.model_dump(mode="json")
    for label, mutate in (
        ("billed", lambda d: d["checks"][0].__setitem__("billed_year1_gwh", 999.0)),
        ("status", lambda d: d.__setitem__("overall_status", "VERIFIED")),
        ("hold", lambda d: d.__setitem__("hold_union", ["F-5"])),
        ("release", lambda d: d.__setitem__("release_authorized", True)),
        ("sha", lambda d: d.__setitem__("certificate_sha256", "0" * 64)),
        ("extra", lambda d: d.__setitem__("unexpected", 1)),
    ):
        tampered = copy.deepcopy(base_map)
        mutate(tampered)
        with pytest.raises(YieldConsistencyError, match="."):
            verify_yield_consistency_certificate(tampered)
        assert label

    with pytest.raises(YieldConsistencyError, match="mapping"):
        verify_yield_consistency_certificate("bad")  # type: ignore[arg-type]

    # Strict Pydantic schema checks (bool, NaN, frozen, bad hex, negative).
    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="wind",
            billed_year1_gwh=True,  # type: ignore[arg-type]
            tolerance_pct=1.0,
            audited_tolerance_override=False,
            status="SKIPPED_NO_REFERENCE",
        )
    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="wind",
            billed_year1_gwh=float("nan"),
            tolerance_pct=1.0,
            audited_tolerance_override=False,
            status="SKIPPED_NO_REFERENCE",
        )
    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="wind",
            billed_year1_gwh=-1.0,
            tolerance_pct=1.0,
            audited_tolerance_override=False,
            status="SKIPPED_NO_REFERENCE",
        )
    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="wind",
            billed_year1_gwh=10.0,
            reference_sha256="not-hex",
            tolerance_pct=1.0,
            audited_tolerance_override=False,
            status="SKIPPED_NO_REFERENCE",
        )
    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="wind",
            billed_year1_gwh=10.0,
            reference_net_aep_gwh=0.0,
            tolerance_pct=1.0,
            audited_tolerance_override=False,
            status="FAILED",
        )
    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="bess",
            billed_year1_gwh=0.0,
            reference_net_aep_gwh=-0.1,
            tolerance_pct=1.0,
            audited_tolerance_override=False,
            status="FAILED",
        )
    with pytest.raises(ValidationError):
        good_prov_cert.overall_status = "VERIFIED"  # type: ignore[misc]

    # File custody controls: symlink, FIFO, directory, corrupt/dup/non-finite JSON.
    real_file = tmp_path / "ref.json"
    real_file.write_text('{"net_site_aep_gwh": 10.0}', encoding="utf-8")
    sym_file = tmp_path / "sym.json"
    sym_file.symlink_to(real_file)
    fifo_file = tmp_path / "pipe.fifo"
    os.mkfifo(fifo_file)
    for bad_path in (sym_file, fifo_file, tmp_path):
        with pytest.raises(YieldConsistencyError):
            read_regular_file_bytes(bad_path)
    with pytest.raises(YieldConsistencyError):
        read_regular_file_bytes("str")  # type: ignore[arg-type]

    for name, content in (
        ("dup.json", '{"net_site_aep_gwh": 1.0, "net_site_aep_gwh": 2.0}'),
        ("nan.json", '{"net_site_aep_gwh": NaN}'),
        ("list.json", "[1, 2, 3]"),
        ("broken.json", "{not json"),
        ("empty.json", "{}"),
    ):
        p = tmp_path / name
        p.write_text(content, encoding="utf-8")
        c = build_yield_consistency_certificate(
            {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
            wind_export_path=p,
        )
        assert c.overall_status == "FAILED"

    with pytest.raises(YieldConsistencyError, match="tolerance_pct"):
        build_yield_consistency_certificate(
            {
                "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
                "aep_reconciliation": {"tolerance_pct": -1.0},
            }
        )
    with pytest.raises(YieldConsistencyError, match="mapping"):
        build_yield_consistency_certificate("bad")  # type: ignore[arg-type]

    # Missing/bad wind/solar/annual_rows edge cases.
    bad_wind = build_yield_consistency_certificate(
        {"generation": {"technologies": {"wind": {"capacity_mw": 10.0}}}}
    )
    assert bad_wind.overall_status == "FAILED"
    neg_wind = build_yield_consistency_certificate(
        {
            "generation": {
                "technologies": {"wind": {"capacity_mw": -1.0, "capacity_factor": 0.3}}
            }
        }
    )
    assert neg_wind.overall_status == "FAILED"
    bad_solar = build_yield_consistency_certificate(
        {
            "generation": {
                "technologies": {"solar": {"capacity_mw": -1.0, "capacity_factor": 0.2}}
            }
        }
    )
    assert bad_solar.overall_status == "FAILED"
    bad_exp = build_yield_consistency_certificate(
        {
            "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
            "expected_results": {"net_aep_p50_gwh": "bad"},
        }
    )
    assert bad_exp.overall_status == "FAILED"
    bad_row = build_yield_consistency_certificate(
        {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
        annual_rows=[{"unknown_col": 1.0}],
    )
    assert bad_row.overall_status == "FAILED"
    bad_w_export = build_yield_consistency_certificate(
        {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
        wind_export={},
    )
    assert bad_w_export.overall_status == "FAILED"
    bad_s_export = build_yield_consistency_certificate(
        {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
        solar_export={},
    )
    assert bad_s_export.overall_status == "FAILED"
    bad_s_path = tmp_path / "bad_solar.json"
    bad_s_path.write_text("{}", encoding="utf-8")
    assert (
        build_yield_consistency_certificate(
            {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
            solar_export_path=bad_s_path,
        ).overall_status
        == "FAILED"
    )
    assert (
        build_yield_consistency_certificate(
            {
                "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
                "resource": {"aep_summary_path": str(tmp_path / "missing.json")},
            }
        ).overall_status
        == "FAILED"
    )

    # Extra coverage: config-relative summary path, 0/0 BESS delta, non-positive wind ref,
    # missing gen block CF, zero headline CF, annual_rows without capacity, bad tol string.
    rel_dir = tmp_path / "rel_case"
    rel_dir.mkdir()
    rel_scen = rel_dir / "scen.yaml"
    rel_scen.write_text("project: {}\n", encoding="utf-8")
    (rel_dir / "aep_local.json").write_text(
        json.dumps({"net_site_aep_gwh": _hand_gross_gwh(10.0, 0.3)}), encoding="utf-8"
    )
    rel_cert = build_yield_consistency_certificate(
        {
            "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
            "resource": {"aep_summary_path": "aep_local.json"},
        },
        config_path=rel_scen,
    )
    assert rel_cert.overall_status == "VERIFIED"
    assert rel_cert.checks[0].reference_sha256 is not None

    bess_zero = build_yield_consistency_certificate(
        {"generation": {"technologies": {"b": {"type": "bess"}}}},
        bess_dispatch={
            "charge_gwh": 0.0,
            "discharge_gwh": 0.0,
            "expected_discharge_gwh": 0.0,
        },
    )
    assert bess_zero.checks[0].relative_delta_pct == 0.0
    assert (
        build_yield_consistency_certificate(
            {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
            wind_export={"net_site_aep_gwh": 0.0},
        ).overall_status
        == "FAILED"
    )
    assert (
        build_yield_consistency_certificate(
            {
                "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
                "generation": {"technologies": {"wind": {"capacity_mw": 10.0}}},
            }
        ).overall_status
        == "FAILED"
    )
    assert (
        build_yield_consistency_certificate(
            {
                "project": {"capacity_mw": 10.0, "capacity_factor": 0.0},
                "generation": {
                    "technologies": {
                        "wind": {"capacity_mw": 10.0, "capacity_factor": 0.3}
                    }
                },
            }
        ).overall_status
        == "FAILED"
    )
    assert (
        build_yield_consistency_certificate(
            {}, annual_rows=[{"net_energy_gwh": 10.0}]
        ).overall_status
        == "FAILED"
    )
    with pytest.raises(YieldConsistencyError, match="numeric"):
        build_yield_consistency_certificate(
            {
                "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
                "aep_reconciliation": {"tolerance_pct": "bad"},
            }
        )
    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="wind",
            billed_year1_gwh=10.0,
            tolerance_pct=-1.0,
            audited_tolerance_override=False,
            status="SKIPPED_NO_REFERENCE",
        )
    with pytest.raises(YieldConsistencyError, match="finite"):
        build_yield_consistency_certificate(
            {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
            wind_export={"net_site_aep_gwh": True},
        )
    assert (
        build_yield_consistency_certificate(
            {"project": {"capacity_mw": -10.0, "capacity_factor": 0.3}}
        ).overall_status
        == "FAILED"
    )


def test_emitter_and_hydra_cli_and_default_off_pipeline(tmp_path: Path) -> None:
    lender_res = cast(
        dict[str, Any],
        evaluate_with_overrides(LENDER_SCENARIO, return_full_result=True),
    )
    eff_cfg = lender_res["scenario_result"]["config"]

    # Direct emitter positive & tamper/strict/symlink refusals.
    out_file = tmp_path / DEFAULT_YIELD_CERTIFICATE_NAME
    written, cert = emit_yield_consistency_from_pipeline(lender_res, eff_cfg, out_file)
    assert written == out_file
    assert (
        verify_yield_consistency_certificate(
            json.loads(out_file.read_text(encoding="utf-8"))
        ).certificate_sha256
        == cert.certificate_sha256
    )

    sym_out = tmp_path / "sym_out.json"
    sym_out.symlink_to(out_file)
    with pytest.raises(YieldConsistencyError, match="symlink"):
        write_certificate_json(sym_out, cert)
    with pytest.raises(YieldConsistencyError, match="regular file"):
        write_certificate_json(tmp_path, cert)

    bad_manifest = copy.deepcopy(lender_res)
    bad_manifest["run_manifest"]["config_sha256"] = "0" * 64
    with pytest.raises(YieldConsistencyError, match="disagrees"):
        emit_yield_consistency_from_pipeline(
            bad_manifest, eff_cfg, tmp_path / "bad_m.json"
        )
    with pytest.raises(YieldConsistencyError, match="FAILED"):
        emit_yield_consistency_from_pipeline(
            {"annual_rows": []},
            {
                "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
                "resource": {"power_curve": {"source_id": "bad_source"}},
            },
            tmp_path / "bad_f.json",
        )
    with pytest.raises(YieldConsistencyError, match="strict_require_reference"):
        emit_yield_consistency_from_pipeline(
            {"annual_rows": []},
            {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}},
            tmp_path / "bad_s.json",
            strict_require_reference=True,
        )
    with pytest.raises(YieldConsistencyError, match="strict bool"):
        emit_yield_consistency_from_pipeline(
            lender_res,
            eff_cfg,
            tmp_path / "bad_b.json",
            strict_require_reference=1,  # type: ignore[arg-type]
        )
    with pytest.raises(YieldConsistencyError, match="mapping"):
        emit_yield_consistency_from_pipeline("bad", eff_cfg, tmp_path / "bad_r.json")  # type: ignore[arg-type]
    with pytest.raises(YieldConsistencyError, match="mapping"):
        emit_yield_consistency_from_pipeline(lender_res, "bad", tmp_path / "bad_c.json")  # type: ignore[arg-type]

    # Hydra CLI in-process checks (summary.json, annual_rows.csv, strict skip, mismatch).
    run_dir = tmp_path / "run_dir"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(
        json.dumps(
            {
                "run_manifest": {"config_sha256": cert.config_sha256},
                "annual_rows": lender_res["annual_rows"],
            }
        ),
        encoding="utf-8",
    )
    cli_out = tmp_path / "cli_cert.json"
    code, payload = run_check(
        OmegaConf.create(
            {
                "config": str(LENDER_SCENARIO),
                "run_dir": str(run_dir),
                "output_path": str(cli_out),
                "strict_require_reference": True,
            }
        )
    )
    assert code == 0
    assert payload["overall_status"] == "VERIFIED"
    assert verify_yield_consistency_certificate(
        json.loads(cli_out.read_text(encoding="utf-8"))
    )

    # Mismatched summary.json config_sha256 fails loudly.
    bad_run_dir = tmp_path / "bad_run_dir"
    bad_run_dir.mkdir()
    (bad_run_dir / "summary.json").write_text(
        json.dumps({"run_manifest": {"config_sha256": "f" * 64}}), encoding="utf-8"
    )
    with pytest.raises(YieldConsistencyError, match="does not match"):
        run_check(
            OmegaConf.create(
                {"config": str(LENDER_SCENARIO), "run_dir": str(bad_run_dir)}
            )
        )

    # Minimal scenario with no ref: SKIPPED_NO_REFERENCE -> 0 (non-strict), 1 (strict).
    no_ref_yaml = tmp_path / "no_ref.yaml"
    no_ref_yaml.write_text(
        yaml.safe_dump({"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}}),
        encoding="utf-8",
    )
    code_ok, payload_skip = run_check(
        OmegaConf.create(
            {"config": str(no_ref_yaml), "strict_require_reference": False}
        )
    )
    assert code_ok == 0 and payload_skip["overall_status"] == "SKIPPED_NO_REFERENCE"
    code_strict, _ = run_check(
        OmegaConf.create({"config": str(no_ref_yaml), "strict_require_reference": True})
    )
    assert code_strict == 1

    # annual_rows.csv path (incl. empty cell) + CLI input guards + FAILED return 1.
    csv_dir = tmp_path / "csv_dir"
    csv_dir.mkdir()
    (csv_dir / "annual_rows.csv").write_text(
        "year,net_kwh,label,empty_col\n1,417221280.0,ok,\n", encoding="utf-8"
    )
    code_csv, payload_csv = run_check(
        OmegaConf.create({"config": str(LENDER_SCENARIO), "run_dir": str(csv_dir)})
    )
    assert code_csv == 0 and payload_csv["overall_status"] == "VERIFIED"

    for bad_cli_cfg in (
        {},
        {"config": str(LENDER_SCENARIO), "strict_require_reference": "yes"},
        {"config": str(LENDER_SCENARIO), "run_dir": "   "},
        {"config": str(LENDER_SCENARIO), "run_dir": str(tmp_path / "no_dir")},
        {"config": str(LENDER_SCENARIO), "output_path": "   "},
    ):
        with pytest.raises(YieldConsistencyError):
            run_check(OmegaConf.create(bad_cli_cfg))

    bad_csv_dir = tmp_path / "bad_csv_dir"
    bad_csv_dir.mkdir()
    (bad_csv_dir / "annual_rows.csv").write_text(
        "year,net_kwh\n1,1.0\n", encoding="utf-8"
    )
    code_fail, payload_fail = run_check(
        OmegaConf.create({"config": str(no_ref_yaml), "run_dir": str(bad_csv_dir)})
    )
    assert code_fail == 1 and payload_fail["overall_status"] == "FAILED"

    # In-process Hydra wrapped main() checks for exact CLI exit codes & JSON stdout.
    from scripts.check_yield_consistency_hydra import main as hydra_main

    inner_main = getattr(hydra_main, "__wrapped__", None)
    if callable(inner_main):
        inner_main(OmegaConf.create({"config": str(LENDER_SCENARIO)}))
        with pytest.raises(SystemExit) as exc_err:
            inner_main(OmegaConf.create({}))
        assert exc_err.value.code == 1
        with pytest.raises(SystemExit) as exc_fail:
            inner_main(
                OmegaConf.create(
                    {"config": str(no_ref_yaml), "run_dir": str(bad_csv_dir)}
                )
            )
        assert exc_fail.value.code == 1

    # Subprocess Hydra CLI test under clean PATH="/usr/bin:/bin".
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            f"config={LENDER_SCENARIO}",
            f"output_path={tmp_path / 'sub_cert.json'}",
            "strict_require_reference=true",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    sub_payload = json.loads(proc.stdout)
    assert (
        verify_yield_consistency_certificate(sub_payload).overall_status == "VERIFIED"
    )

    proc_err = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            f"config={no_ref_yaml}",
            "strict_require_reference=true",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_err.returncode == 1

    proc_missing = subprocess.run(
        [sys.executable, str(CLI_SCRIPT)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_missing.returncode == 1
    assert json.loads(proc_missing.stdout)["status"] == "ERROR"

    # Default-off emitter selection and validate_emitter_config_placement.
    default_plan = plan_emitters({"emit_all": True}, {})
    assert default_plan["emit_yield_consistency"].status == STATUS_NOT_RUN
    opt_in_plan = plan_emitters(
        {"emit_all": True, "yield_consistency": {"enabled": True}}, {}
    )
    assert opt_in_plan["emit_yield_consistency"].status == STATUS_RUN
    validate_emitter_config_placement(
        {"emit_all": True, "yield_consistency": {"enabled": False, "path": None}}, {}
    )
    with pytest.raises(ValueError, match="yield_consistency"):
        validate_emitter_config_placement({"emit_all": True}, {"yield_consistency": {}})
    with pytest.raises(ValueError, match="Unknown yield_consistency"):
        validate_emitter_config_placement({"yield_consistency": {"bogus": 1}}, {})
    with pytest.raises(ValueError, match="strict bool"):
        validate_emitter_config_placement({"yield_consistency": {"enabled": "yes"}}, {})
    with pytest.raises(ValueError, match="non-empty string"):
        validate_emitter_config_placement({"yield_consistency": {"path": "   "}}, {})
    with pytest.raises(ValueError, match="mapping"):
        validate_emitter_config_placement({"yield_consistency": "bad"}, {})

    # End-to-end default-off vs opt-in pipeline CLI KPI invariance on both scenarios.
    for tag, scen_path in (
        ("lender", LENDER_SCENARIO),
        ("bw", BLUE_WHALE_SCENARIO),
    ):
        off_dir = tmp_path / f"pipe_{tag}_off"
        on_dir = tmp_path / f"pipe_{tag}_on"
        for out_dir, extra in (
            (off_dir, []),
            (on_dir, ["emit_yield_consistency=true"]),
        ):
            p = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "run_full_pipeline_v14.py"),
                    f"config={scen_path}",
                    f"export_dir={out_dir}",
                    "emit_all=false",
                    *extra,
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert p.returncode == 0, p.stdout + p.stderr
        kpis_off = json.loads((off_dir / "kpis.json").read_text(encoding="utf-8"))
        kpis_on = json.loads((on_dir / "kpis.json").read_text(encoding="utf-8"))
        assert kpis_off == kpis_on
        assert not (off_dir / DEFAULT_YIELD_CERTIFICATE_NAME).exists()
        cert_file = on_dir / DEFAULT_YIELD_CERTIFICATE_NAME
        assert cert_file.is_file()
        assert (
            verify_yield_consistency_certificate(
                json.loads(cert_file.read_text(encoding="utf-8"))
            ).overall_status
            == "VERIFIED"
        )


def test_cycle2_parity_mapping_bounds_and_no_self_compare(tmp_path: Path) -> None:
    # C1-D-01(a): first_year_grid_unavailable_months scales Year-1 expected net energy.
    cfg_delay: dict[str, Any] = {
        "project": {
            "capacity_mw": 20.0,
            "capacity_factor": 0.35,
            "grid_loss_pct": 0.02,
            "curtailment_pct": 0.01,
            "grid_outage_pct": 0.0,
            "first_year_grid_unavailable_months": 3.0,
        },
        "aep_provenance": {"enforce": False},
    }
    full_year_gwh = _hand_net_gwh(20.0, 0.35, grid_loss_pct=0.02, curtailment_pct=0.01)
    scaled_gwh = full_year_gwh * (1.0 - 3.0 / 12.0)
    cert_delay = build_yield_consistency_certificate(
        cfg_delay, annual_rows=[{"net_energy_gwh": scaled_gwh}]
    )
    assert cert_delay.overall_status == "VERIFIED"
    assert cert_delay.checks[-1].reference_net_aep_gwh == pytest.approx(scaled_gwh)
    # Responsiveness: omitting the unavailable-months scaling fails loudly.
    cert_delay_bad = build_yield_consistency_certificate(
        cfg_delay, annual_rows=[{"net_energy_gwh": full_year_gwh}]
    )
    assert cert_delay_bad.overall_status == "FAILED"
    for bad_months in (12.0, -1.0, True):
        bad_m_cfg = copy.deepcopy(cfg_delay)
        bad_m_cfg["project"]["first_year_grid_unavailable_months"] = bad_months
        with pytest.raises(YieldConsistencyError):
            build_yield_consistency_certificate(
                bad_m_cfg, annual_rows=[{"net_energy_gwh": scaled_gwh}]
            )

    # C1-D-01(b): non-dict Mapping traversal (MappingProxyType & DictConfig) + bool/range guards.
    proxy_cfg = MappingProxyType(
        {
            "project": MappingProxyType(
                {
                    "capacity_mw": 20.0,
                    "capacity_factor": 0.35,
                    "grid_loss_pct": 0.05,
                    "curtailment_pct": 0.02,
                    "grid_outage_pct": 0.01,
                    "first_year_grid_unavailable_months": 2.0,
                }
            ),
            "aep_provenance": MappingProxyType({"enforce": False}),
        }
    )
    proxy_expected = _hand_net_gwh(
        20.0,
        0.35,
        grid_loss_pct=0.05,
        curtailment_pct=0.02,
        grid_outage_pct=0.01,
    ) * (10.0 / 12.0)
    assert (
        build_yield_consistency_certificate(
            proxy_cfg, annual_rows=[{"net_energy_gwh": proxy_expected}]
        ).overall_status
        == "VERIFIED"
    )
    dc_cfg = OmegaConf.create(
        {
            "project": {
                "capacity_mw": 20.0,
                "capacity_factor": 0.35,
                "grid_loss_pct": 0.05,
                "curtailment_pct": 0.02,
                "grid_outage_pct": 0.01,
            },
            "aep_provenance": {"enforce": False},
        }
    )
    dc_expected = _hand_net_gwh(
        20.0, 0.35, grid_loss_pct=0.05, curtailment_pct=0.02, grid_outage_pct=0.01
    )
    assert (
        build_yield_consistency_certificate(
            dc_cfg,  # type: ignore[arg-type]
            annual_rows=[{"net_energy_gwh": dc_expected}],
        ).overall_status
        == "VERIFIED"
    )
    for bad_loss in (True, 150.0, -0.05):
        bad_loss_cfg = {
            "project": {
                "capacity_mw": 10.0,
                "capacity_factor": 0.3,
                "grid_loss_pct": bad_loss,
            }
        }
        with pytest.raises(YieldConsistencyError):
            build_yield_consistency_certificate(
                bad_loss_cfg, annual_rows=[{"net_energy_gwh": 20.0}]
            )

    # C1-D-01(c)-(d): negative enum-only blocks & pct_to_decimal > 100 never leak raw ValueError.
    for bad_block_cfg in (
        {
            "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
            "generation": {
                "technologies": {
                    "hydro_1": {
                        "type": "hydro",
                        "capacity_mw": -5.0,
                        "capacity_factor": 0.4,
                    }
                }
            },
        },
        {
            "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
            "generation": {
                "technologies": {
                    "tidal_1": {
                        "type": "tidal",
                        "capacity_mw": 5.0,
                        "capacity_factor": -0.2,
                    }
                }
            },
        },
        {
            "project": {"capacity_mw": 10.0, "capacity_factor": 0.3},
            "generation": {
                "technologies": {
                    "hydro_2": {
                        "type": "hydro",
                        "capacity_mw": 5.0,
                        "capacity_factor": 150.0,
                    }
                }
            },
        },
        {
            "generation": {
                "technologies": {
                    "wind": {"capacity_mw": 10.0, "capacity_factor": 150.0}
                }
            }
        },
        {
            "generation": {
                "technologies": {
                    "solar": {"capacity_mw": 10.0, "capacity_factor": 150.0}
                }
            }
        },
        {"resource": {"solar": {"capacity_mw": 10.0, "capacity_factor": 150.0}}},
        {"resource": {"solar": {"capacity_mw": -10.0, "capacity_factor": 0.2}}},
        {"project": {"capacity_mw": 10.0, "capacity_factor": 150.0}},
    ):
        res_bad = build_yield_consistency_certificate(
            bad_block_cfg, annual_rows=[{"net_energy_gwh": 10.0}]
        )
        assert res_bad.overall_status == "FAILED"

    # C1-D-02 & N2: Solar no-self-compare, generation intent check, export validation.
    solar_intent_missing = build_yield_consistency_certificate(
        {"generation": {"technologies": {"solar": {"type": "solar", "aep_gwh": 17.5}}}}
    )
    assert solar_intent_missing.checks[0].status == "FAILED"

    solar_standalone = build_yield_consistency_certificate(
        {"resource": {"solar": {"aep_gwh": 17.52}}},
        solar_export={"capacity_mw": 10.0, "capacity_factor_pct": 20.0},
    )
    assert solar_standalone.checks[0].technology == "solar"
    assert solar_standalone.checks[0].status == "SKIPPED_NO_REFERENCE"
    assert solar_standalone.checks[0].relative_delta_pct is None

    solar_single = build_yield_consistency_certificate(
        {}, solar_export={"capacity_mw": 10.0, "capacity_factor": 0.20}
    )
    assert solar_single.checks[0].status == "SKIPPED_NO_REFERENCE"

    solar_disagree = build_yield_consistency_certificate(
        {"resource": {"solar": {"aep_gwh": 25.0}}},
        solar_export={"capacity_mw": 10.0, "capacity_factor_pct": 20.0},
    )
    assert solar_disagree.checks[0].status == "FAILED"

    solar_nonpos = build_yield_consistency_certificate(
        {"resource": {"solar": {"aep_gwh": 0.0}}}
    )
    assert solar_nonpos.checks[0].status == "FAILED"

    for bad_solar_export in (
        {"capacity_mw": 10.0, "capacity_factor": 1.5},
        {"capacity_mw": -1.0, "capacity_factor": 0.2},
        {"capacity_mw": 10.0, "capacity_factor": -0.2},
        {"capacity_mw": 10.0, "capacity_factor_pct": -5.0},
        {"capacity_mw": 10.0, "capacity_factor_pct": 150.0},
        {
            "capacity_mw": 10.0,
            "capacity_factor": 0.20,
            "capacity_factor_pct": 30.0,
        },
    ):
        sc = build_yield_consistency_certificate({}, solar_export=bad_solar_export)
        assert sc.checks[0].status == "FAILED"

    # C1-D-02: BESS standalone discharge -> SKIPPED_NO_REFERENCE; conservation-only -> None delta + RTE disclosure.
    bess_solo = build_yield_consistency_certificate(
        {
            "generation": {
                "technologies": {"b": {"type": "bess", "annual_discharge_gwh": 5.0}}
            }
        }
    )
    assert bess_solo.checks[0].status == "SKIPPED_NO_REFERENCE"
    assert bess_solo.checks[0].reference_net_aep_gwh is None
    assert bess_solo.checks[0].relative_delta_pct is None

    bess_cons = build_yield_consistency_certificate(
        {"generation": {"technologies": {"b": {"type": "bess"}}}},
        bess_dispatch={"charge_gwh": 10.0, "discharge_gwh": 8.0},
    )
    assert bess_cons.checks[0].status == "VERIFIED"
    assert bess_cons.checks[0].relative_delta_pct is None
    assert bess_cons.checks[0].detail is not None
    assert "defaulted to 1.0 upper thermodynamic bound" in bess_cons.checks[0].detail

    bess_cons_fail = build_yield_consistency_certificate(
        {"generation": {"technologies": {"b": {"type": "bess"}}}},
        bess_dispatch={"charge_gwh": 10.0, "discharge_gwh": 12.0},
    )
    assert bess_cons_fail.checks[0].status == "FAILED"
    assert bess_cons_fail.checks[0].detail is not None
    assert (
        "defaulted to 1.0 upper thermodynamic bound" in bess_cons_fail.checks[0].detail
    )

    # A2636-02 & C1-D-03(a): non_reliance_notice check, unique technologies, non-negative relative_delta_pct.
    base_cert = build_yield_consistency_certificate(
        {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}}
    )
    bad_notice = base_cert.model_dump(mode="json")
    bad_notice["non_reliance_notice"] = "TAMPERED"
    bad_notice["certificate_sha256"] = _canonical_cert_sha256(bad_notice)
    with pytest.raises(YieldConsistencyError, match="non_reliance_notice"):
        verify_yield_consistency_certificate(bad_notice)

    dup_tech = base_cert.model_dump(mode="json")
    dup_tech["checks"] = [dup_tech["checks"][0], copy.deepcopy(dup_tech["checks"][0])]
    dup_tech["certificate_sha256"] = _canonical_cert_sha256(dup_tech)
    with pytest.raises(YieldConsistencyError, match="duplicate technology"):
        verify_yield_consistency_certificate(dup_tech)

    with pytest.raises(ValidationError):
        TechYieldCheck(
            technology="wind",
            billed_year1_gwh=10.0,
            relative_delta_pct=-0.1,
            tolerance_pct=1.0,
            audited_tolerance_override=False,
            status="VERIFIED",
        )

    # A2636-03: FIFO target refused without blocking on atomic write helper.
    fifo_target = tmp_path / "out.fifo"
    os.mkfifo(fifo_target)
    with pytest.raises(YieldConsistencyError, match="regular file"):
        write_regular_file_bytes(fifo_target, b"{}")
    with pytest.raises(YieldConsistencyError, match="Path"):
        write_regular_file_bytes("str_path", b"{}")  # type: ignore[arg-type]

    # A2636-01 & C1-D-03(b): strict CLI summary.json, annual_rows.csv, and override guards.
    no_ref_yaml = tmp_path / "c2_no_ref.yaml"
    no_ref_yaml.write_text(
        yaml.safe_dump({"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}}),
        encoding="utf-8",
    )
    for bad_summary_name, content in (
        ("dup_key", '{"a": 1, "a": 2}'),
        ("nan_val", '{"x": NaN}'),
        ("non_dict", "[1, 2, 3]"),
        ("manifest_list", '{"run_manifest": []}'),
        ("manifest_missing_sha", '{"run_manifest": {}}'),
        ("manifest_blank_sha", '{"run_manifest": {"config_sha256": ""}}'),
        ("manifest_int_sha", '{"run_manifest": {"config_sha256": 123}}'),
        ("bad_rows", '{"annual_rows": [1, 2]}'),
    ):
        d = tmp_path / f"sum_{bad_summary_name}"
        d.mkdir()
        (d / "summary.json").write_text(content, encoding="utf-8")
        with pytest.raises(YieldConsistencyError):
            run_check(OmegaConf.create({"config": str(no_ref_yaml), "run_dir": str(d)}))

    for bad_csv_name, content in (
        ("empty", ""),
        ("blank_hdr", "year,,net_kwh\n1,x,2.0\n"),
        ("dup_hdr", "year,net_kwh,net_kwh\n1,2.0,3.0\n"),
        ("ragged", "year,net_kwh\n1\n"),
        ("bad_energy", "year,net_kwh\n1,abc\n"),
        ("nan_cell", "year,net_kwh\n1,NaN\n"),
        ("inf_cell", "year,net_kwh\n1,Inf\n"),
    ):
        d = tmp_path / f"csv_{bad_csv_name}"
        d.mkdir()
        (d / "annual_rows.csv").write_text(content, encoding="utf-8")
        with pytest.raises(YieldConsistencyError):
            run_check(OmegaConf.create({"config": str(no_ref_yaml), "run_dir": str(d)}))

    bad_utf8_dir = tmp_path / "csv_utf8"
    bad_utf8_dir.mkdir()
    (bad_utf8_dir / "annual_rows.csv").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(YieldConsistencyError, match="UTF-8"):
        run_check(
            OmegaConf.create({"config": str(no_ref_yaml), "run_dir": str(bad_utf8_dir)})
        )

    for key in ("wind_assessment_json", "solar_assessment_json"):
        for bad_val in ("   ", 123, True):
            with pytest.raises(YieldConsistencyError, match=key):
                run_check(OmegaConf.create({"config": str(no_ref_yaml), key: bad_val}))
