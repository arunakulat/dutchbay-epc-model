"""Tests for unified opt-in bankability pack emitter (emit_bankability_pack, #2659)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest
from omegaconf import OmegaConf

from analytics.emit_selection import (
    STATUS_NOT_RUN,
    STATUS_OFF,
    STATUS_RUN,
    plan_emitters,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.reports.bankability_pack_emit import (
    DEFAULT_BANKABILITY_PACK_NAME,
    PACK_SCHEMA_ID,
    BankabilityPackError,
    BankabilityPackReceipt,
    _pack_digest,
    build_bankability_pack,
    emit_bankability_pack,
    emit_bankability_pack_from_pipeline,
    verify_bankability_pack_receipt,
)

_BENCHMARK_KPIS: dict[str, float] = {
    "project_irr_pct": 12.41482928,
    "equity_irr_pct": 23.54649338,
    "project_npv_usd": 20781465.1809,
    "min_dscr": 1.80606382,
    "net_aep_gwh": 150.0,
}

_FULL_SCENARIO: dict[str, Any] = {
    "scenario_name": "synthetic_bankability_case",
    "fx": {"start_lkr_per_usd": 300.0},
    "Financing_Terms": {
        "enabled": True,
        "facilities": {
            "enabled": False,
            "facilities": [
                {
                    "facility_id": "senior-usd-1",
                    "label": "Synthetic DFI Tranche A",
                    "denomination_currency": "USD",
                    "repayment_currency": "USD",
                    "principal_amount": 1000.0,
                    "interest_rate_pct": 6.0,
                    "tenor_years": 2,
                    "grace_period_years": 0,
                    "evidence_tier": "indicative",
                    "source_reference": "synthetic-term-sheet-ref",
                    "committed_schedule": [
                        {
                            "payment_date": "2027-06-30",
                            "drawdown_amount": 1000.0,
                            "principal_repayment": 500.0,
                            "interest_payment": 30.0,
                            "fee_payment": 5.0,
                        },
                        {
                            "payment_date": "2028-06-30",
                            "drawdown_amount": 0.0,
                            "principal_repayment": 500.0,
                            "interest_payment": 15.0,
                            "fee_payment": 2.0,
                        },
                    ],
                }
            ],
        },
    },
}

_FULL_PACK_CONFIG: dict[str, Any] = {
    "enabled": True,
    "seasonal_sculpting": {
        "enabled": True,
        "debt_service_frequency": "semi_annual",
        "seasonal_cfads_weights": [0.6, 0.4],
        "target_dscr": 1.25,
        "annual_interest_rate_pct": 8.0,
        "tenor_years": 2,
        "dsra_months": 6,
        "currency": "USD",
        "annual_cfads": [100.0, 120.0],
    },
    "fx_hedging": {
        "enabled": True,
        "instrument": "forward",
        "hedge_ratio": 0.75,
        "hedge_tenor_years": 2,
        "spread_bps": 50.0,
        "locked_fx_rate_lkr_per_usd": 310.0,
        "debt_service_usd": [100.0, 100.0, 100.0],
        "spot_fx_lkr_per_usd": [320.0, 330.0, 350.0],
    },
    "pillar_two": {
        "enabled": True,
        "mne_threshold_met": True,
        "jurisdiction_code": "LK",
        "minimum_etr_pct": 15.0,
        "sbie_payroll_rate_pct": 5.0,
        "sbie_tangible_asset_rate_pct": 5.0,
        "qdmtt_enabled": True,
        "annual_inputs": [
            {
                "year": 1,
                "globe_income": 1000.0,
                "adjusted_covered_taxes": 100.0,
                "eligible_payroll": 400.0,
                "eligible_tangible_assets": 1600.0,
                "pre_topup_cfads": 900.0,
            }
        ],
    },
    "mrm_pma": {
        "as_of_date": "2026-12-22",
        "entries": [
            {
                "pma_id": "PMA-2026-001",
                "model_component": "debt_sizing",
                "risk_class": "R3",
                "sr_26_2_tier": "tier_1_high",
                "ss1_23_tier": "tier_1_material",
                "rationale": "Synthetic challenger review adjustment",
                "owner": "model_owner_a",
                "effective_date": "2026-12-01",
                "expiry_date": "2027-02-15",
                "challenge_status": "independently_challenged",
                "challenger_id": "independent_challenger_b",
                "quantitative_impact_note": "Zero canonical KPI impact (synthetic)",
            }
        ],
    },
    "benchmark_qualification": {
        "benchmark_ids": ["closed_form_annuity_project_10y"],
        "kpis": dict(_BENCHMARK_KPIS),
    },
}


def test_build_bankability_pack_all_seven_sections_closed_form_oracles() -> None:
    """All seven 2026 bankability surfaces run together and match independent oracles."""
    receipt = build_bankability_pack(
        scenario_config=_FULL_SCENARIO,
        pack_config=_FULL_PACK_CONFIG,
        config_sha256_hex="a" * 64,
        engine_ver="15.39.0",
    )
    verified = verify_bankability_pack_receipt(receipt)

    assert verified.schema_id == PACK_SCHEMA_ID
    assert verified.scenario_name == "synthetic_bankability_case"
    assert verified.config_sha256 == "a" * 64
    assert verified.engine_version == "15.39.0"
    assert verified.included_sections == (
        "bankability_readiness",
        "benchmark_qualification",
        "facility_inputs",
        "fx_hedging_schedule",
        "mrm_pma_register",
        "pillar_two_globe",
        "seasonal_sculpting",
    )
    assert verified.hold_union == HOLD_UNION
    assert verified.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert verified.report_go is False
    assert verified.board_release_ready is False
    assert verified.release_authorized is False
    assert verified.external_certification_granted is False
    assert verified.finance_eligible is False

    # 1. Facility reconciliation closed-form oracle (USD 1000 * 300 LKR/USD).
    fac = verified.sections["facility_inputs"]
    assert fac["facility_count"] == 1
    assert fac["used_by_model"] is False
    assert fac["authenticated_lender_commitment"] is False
    assert fac["finance_eligible"] is False
    s0 = fac["summaries"][0]
    assert math.isclose(s0["principal_lkr_equiv"], 300_000.0, rel_tol=1e-12)
    assert math.isclose(s0["total_service_repayment_native"], 1052.0, rel_tol=1e-12)
    assert math.isclose(s0["total_service_lkr_equiv"], 315_600.0, rel_tol=1e-12)
    assert math.isclose(s0["remaining_principal_balance"], 0.0, abs_tol=1e-12)

    # 2. Seasonal sculpting closed-form PV oracle: sum((cfads_t / 1.25) / 1.04^t).
    sculpt = verified.sections["seasonal_sculpting"]
    periodic_cfads = [60.0, 40.0, 72.0, 48.0]
    expected_debt = math.fsum(
        (c / 1.25) / (1.04**idx) for idx, c in enumerate(periodic_cfads, start=1)
    )
    assert math.isclose(sculpt["sculpted_debt_capacity"], expected_debt, rel_tol=1e-12)
    assert math.isclose(sculpt["min_period_dscr"], 1.25, rel_tol=1e-12)
    assert sculpt["rows"][-1]["closing_balance"] == pytest.approx(0.0, abs=1e-9)

    # 3. FX hedging closed-form forward + unhedged tail oracle.
    hedge = verified.sections["fx_hedging_schedule"]
    expected_y1_hedged = 75.0 * 310.0 + 25.0 * 320.0 + 75.0 * 310.0 * 0.005
    expected_y2_hedged = 75.0 * 310.0 + 25.0 * 330.0 + 75.0 * 310.0 * 0.005
    expected_y3_unhedged = 100.0 * 350.0
    expected_total_lkr = expected_y1_hedged + expected_y2_hedged + expected_y3_unhedged
    expected_baseline = 100.0 * (320.0 + 330.0 + 350.0)
    assert math.isclose(
        hedge["total_hedged_debt_service_lkr"], expected_total_lkr, rel_tol=1e-12
    )
    assert math.isclose(
        hedge["total_net_fx_hedge_delta_lkr"],
        expected_total_lkr - expected_baseline,
        rel_tol=1e-12,
    )
    assert math.isclose(hedge["unhedged_tail_usd"], 150.0, rel_tol=1e-12)

    # 4. Pillar Two GloBE/QDMTT closed-form oracle:
    #    SBIE = 0.05 * (400 + 1600) = 100; excess = 900; ETR = 10%; topup = 5% * 900 = 45.
    p2 = verified.sections["pillar_two_globe"]
    assert math.isclose(p2["total_sbie_carveout"], 100.0, rel_tol=1e-12)
    assert math.isclose(p2["total_excess_profit"], 900.0, rel_tol=1e-12)
    assert math.isclose(p2["total_topup_tax"], 45.0, rel_tol=1e-12)
    assert math.isclose(p2["total_qdmtt_payable"], 45.0, rel_tol=1e-12)
    assert math.isclose(p2["total_iir_utpr_payable"], 0.0, abs_tol=1e-12)
    assert math.isclose(p2["total_post_topup_cfads"], 855.0, rel_tol=1e-12)

    # 5. MRM PMA register verified and unblocked.
    pma = verified.sections["mrm_pma_register"]
    assert pma["active_count"] == 1
    assert pma["has_blocking_pma"] is False
    assert pma["board_release_ready"] is False

    # 6. Bankability readiness summary wired to PMA register and holds intact.
    readiness = verified.sections["bankability_readiness"]
    assert readiness["pma_state"]["guard_sha256"] == pma["register_sha256"]
    assert readiness["pma_state"]["status"] == "complete"
    assert readiness["release_authorized"] is False
    assert readiness["report_go"] is False
    assert readiness["hold_union"] == list(HOLD_UNION)

    # 7. Benchmark qualification challenger gate linked to PMA digest.
    bm = verified.sections["benchmark_qualification"]
    assert bm["pma_register_sha256"] == pma["register_sha256"]
    assert bm["pma_blocking_count"] == 0
    assert bm["all_benchmarks_within_tolerance"] is True
    assert bm["passed"] is True
    assert bm["external_certification_granted"] is False
    assert bm["release_authorized"] is False


def test_build_bankability_pack_minimal_default_readiness_only() -> None:
    """Minimal default pack includes bankability_readiness only."""
    receipt = build_bankability_pack(scenario_config={"scenario_name": "minimal_case"})
    verified = verify_bankability_pack_receipt(receipt)
    assert verified.included_sections == ("bankability_readiness",)
    assert verified.sections["bankability_readiness"]["pma_state"] is None
    assert verified.release_authorized is False


def test_omegaconf_normalization_preserves_listconfig() -> None:
    """OmegaConf DictConfig and ListConfig inputs normalize cleanly without dropping lists."""
    scen_oc = OmegaConf.create(_FULL_SCENARIO)
    pack_oc = OmegaConf.create(_FULL_PACK_CONFIG)
    receipt = build_bankability_pack(
        scenario_config=scen_oc,  # type: ignore[arg-type]
        pack_config=pack_oc,  # type: ignore[arg-type]
    )
    assert len(receipt.included_sections) == 7
    assert receipt.sections["mrm_pma_register"]["active_count"] == 1
    assert receipt.sections["pillar_two_globe"]["total_topup_tax"] == pytest.approx(
        45.0
    )


def test_scenario_bankability_pack_and_pipeline_fallbacks(tmp_path: Path) -> None:
    """Fallback extraction works from scenario.bankability_pack and pipeline_result."""
    scenario = {
        "fx_rate_lkr_per_usd": 310.0,
        "bankability_pack": {
            "enabled": True,
            "seasonal_sculpting": {
                "enabled": True,
                "spec": {
                    "enabled": True,
                    "target_dscr": 1.2,
                    "annual_interest_rate_pct": 0.0,
                    "tenor_years": 2,
                    "debt_service_frequency": "annual",
                },
            },
            "benchmark_qualification": {
                "benchmark_ids": ["closed_form_annuity_project_10y"]
            },
            "mrm_pma": {"enabled": False},
            "fx_hedging": {"enabled": False},
            "pillar_two": {"enabled": False},
        },
    }
    pipeline_result: dict[str, Any] = {
        "scenario_name": "from_pipeline_name",
        "run_manifest": {
            "config_sha256": "b" * 64,
            "engine_version": "15.39.0-test",
        },
        "annual_rows": [{"cfads": 120.0}, {"cfads": 120.0}],
        "kpis": dict(_BENCHMARK_KPIS),
    }
    out_path = tmp_path / "out" / DEFAULT_BANKABILITY_PACK_NAME
    written, receipt = emit_bankability_pack_from_pipeline(
        pipeline_result, scenario, out_path
    )
    assert written.is_file()
    assert receipt.scenario_name == "from_pipeline_name"
    assert receipt.config_sha256 == "b" * 64
    assert receipt.engine_version == "15.39.0-test"
    assert receipt.included_sections == (
        "bankability_readiness",
        "benchmark_qualification",
        "seasonal_sculpting",
    )
    assert receipt.sections["seasonal_sculpting"][
        "sculpted_debt_capacity"
    ] == pytest.approx(200.0)
    assert verify_bankability_pack_receipt(written) == receipt

    # Manifest with explicit null config_sha256 computes scenario digest cleanly.
    r_null = build_bankability_pack(
        scenario_config={"scenario_name": "null_manifest"},
        pipeline_result={"run_manifest": {"config_sha256": None}},
    )
    assert len(r_null.config_sha256) == 64

    # Non-mapping Financing_Terms.lkr_per_usd fallback path.
    r_ft = build_bankability_pack(
        scenario_config={
            "scenario_name": "ft_fx",
            "Financing_Terms": {
                "lkr_per_usd": 320.0,
                "facilities": _FULL_SCENARIO["Financing_Terms"]["facilities"],
            },
        }
    )
    assert r_ft.sections["facility_inputs"]["lkr_per_usd"] == 320.0

    # Explicit pack_config.lkr_per_usd overrides scenario FX.
    r_pack_fx = build_bankability_pack(
        scenario_config={
            "scenario_name": "pack_fx",
            "Financing_Terms": {
                "facilities": _FULL_SCENARIO["Financing_Terms"]["facilities"],
            },
        },
        pack_config={"lkr_per_usd": 333.0},
    )
    assert r_pack_fx.sections["facility_inputs"]["lkr_per_usd"] == 333.0

    # Top-level pipeline KPIs and scenario.fx fallback works when kpis is not nested.
    r_top_kpi = build_bankability_pack(
        scenario_config={
            "scenario_name": "top_kpi",
            "fx_rate_lkr_per_usd": 305.0,
            "Financing_Terms": {
                "facilities": _FULL_SCENARIO["Financing_Terms"]["facilities"],
            },
        },
        pack_config={
            "benchmark_qualification": {
                "benchmark_ids": ["closed_form_annuity_project_10y"]
            }
        },
        pipeline_result=dict(_BENCHMARK_KPIS),
    )
    assert r_top_kpi.sections["facility_inputs"]["lkr_per_usd"] == 305.0
    assert r_top_kpi.sections["benchmark_qualification"]["passed"] is True


def test_emit_and_verify_fail_closed_on_tampering_and_symlinks(tmp_path: Path) -> None:
    """Verification rejects digest, HOLD, notice, flag, section, and JSON tampering."""
    target = tmp_path / DEFAULT_BANKABILITY_PACK_NAME
    receipt = emit_bankability_pack(
        scenario_config=_FULL_SCENARIO,
        pack_config=_FULL_PACK_CONFIG,
        output_path=target,
    )
    assert verify_bankability_pack_receipt(target) == receipt
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert verify_bankability_pack_receipt(payload) == receipt

    # Tampered digest.
    bad_sha = dict(payload)
    bad_sha["pack_sha256"] = "0" * 64
    with pytest.raises(BankabilityPackError, match="pack_sha256 mismatch"):
        verify_bankability_pack_receipt(bad_sha)

    # Stripped hold_union.
    bad_hold = dict(payload)
    bad_hold["hold_union"] = []
    with pytest.raises(BankabilityPackError, match="hold_union"):
        verify_bankability_pack_receipt(bad_hold)

    # Altered non_reliance_notice.
    bad_notice = dict(payload)
    bad_notice["non_reliance_notice"] = "altered"
    with pytest.raises(BankabilityPackError, match="non_reliance_notice"):
        verify_bankability_pack_receipt(bad_notice)

    # Forged authority/release flags.
    for flag in (
        "report_go",
        "board_release_ready",
        "release_authorized",
        "external_certification_granted",
        "finance_eligible",
    ):
        forged = dict(payload)
        forged[flag] = True
        with pytest.raises(BankabilityPackError, match=flag):
            verify_bankability_pack_receipt(forged)

    # Mismatched, duplicate, and unknown included_sections.
    bad_sec = dict(payload)
    bad_sec["included_sections"] = ["bankability_readiness"]
    with pytest.raises(BankabilityPackError, match="included_sections"):
        verify_bankability_pack_receipt(bad_sec)

    dup_sec = dict(payload)
    dup_sec["included_sections"] = list(payload["included_sections"]) + [
        "bankability_readiness"
    ]
    with pytest.raises(BankabilityPackError, match="duplicates"):
        verify_bankability_pack_receipt(dup_sec)

    unk_sec = dict(payload)
    unk_sec["sections"] = dict(payload["sections"], unknown_x={})
    unk_sec["included_sections"] = sorted(unk_sec["sections"].keys())
    with pytest.raises(BankabilityPackError, match="unknown"):
        verify_bankability_pack_receipt(unk_sec)

    # Bad JSON files (NaN, malformed, duplicate keys, non-object) and wrong types.
    nan_file = tmp_path / "nan.json"
    nan_file.write_text('{"x": NaN}', encoding="utf-8")
    with pytest.raises(BankabilityPackError, match="bankability pack JSON"):
        verify_bankability_pack_receipt(nan_file)

    dup_key_file = tmp_path / "dup.json"
    dup_key_file.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    with pytest.raises(BankabilityPackError, match="bankability pack JSON"):
        verify_bankability_pack_receipt(dup_key_file)

    bad_json_file = tmp_path / "bad.json"
    bad_json_file.write_text("{invalid", encoding="utf-8")
    with pytest.raises(BankabilityPackError, match="bankability pack JSON"):
        verify_bankability_pack_receipt(bad_json_file)

    list_file = tmp_path / "list.json"
    list_file.write_text("[]", encoding="utf-8")
    with pytest.raises(BankabilityPackError, match="bankability pack JSON"):
        verify_bankability_pack_receipt(list_file)

    with pytest.raises(BankabilityPackError, match="BankabilityPackReceipt"):
        verify_bankability_pack_receipt(123)  # type: ignore[arg-type]

    # Symlinked target file and symlinked directory are refused.
    real_file = tmp_path / "real.json"
    real_file.write_text("{}", encoding="utf-8")
    sym_file = tmp_path / "sym.json"
    sym_file.symlink_to(real_file)
    with pytest.raises(BankabilityPackError, match="symlinked"):
        emit_bankability_pack(
            scenario_config={"scenario_name": "s"}, output_path=sym_file
        )

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(BankabilityPackError, match="symlinked"):
        emit_bankability_pack(
            scenario_config={"scenario_name": "s"},
            output_path=sym_dir / "pack.json",
        )

    dir_as_file = tmp_path / "dir_target"
    dir_as_file.mkdir()
    with pytest.raises(BankabilityPackError, match="regular file"):
        emit_bankability_pack(
            scenario_config={"scenario_name": "s"},
            output_path=dir_as_file,
        )

    with pytest.raises(BankabilityPackError, match="must be a Path"):
        emit_bankability_pack(
            scenario_config={"scenario_name": "s"},
            output_path="not_a_path.json",  # type: ignore[arg-type]
        )


def test_build_bankability_pack_error_guards() -> None:
    """Malformed inputs fail closed with BankabilityPackError."""
    with pytest.raises(BankabilityPackError, match="mapping"):
        build_bankability_pack(scenario_config="bad")  # type: ignore[arg-type]

    with pytest.raises(BankabilityPackError, match="strict bool"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={"seasonal_sculpting": {"enabled": "yes"}},
        )

    with pytest.raises(BankabilityPackError, match="lkr_per_usd"):
        build_bankability_pack(
            scenario_config={
                "scenario_name": "s",
                "Financing_Terms": _FULL_SCENARIO["Financing_Terms"],
            }
        )

    with pytest.raises(BankabilityPackError, match="positive number"):
        build_bankability_pack(
            scenario_config={
                "scenario_name": "s",
                "fx": {"start_lkr_per_usd": -1.0},
                "Financing_Terms": _FULL_SCENARIO["Financing_Terms"],
            }
        )

    with pytest.raises(BankabilityPackError, match="annual_cfads"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={"seasonal_sculpting": {"enabled": True}},
        )

    with pytest.raises(BankabilityPackError, match="debt_service_usd"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={"fx_hedging": {"enabled": True}},
        )

    with pytest.raises(BankabilityPackError, match="annual_inputs"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={"pillar_two": {"enabled": True, "annual_inputs": "bad"}},
        )

    with pytest.raises(BankabilityPackError, match="as_of_date"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={"mrm_pma": {"entries": []}},
        )

    with pytest.raises(BankabilityPackError, match="mrm_pma.entries"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={"mrm_pma": {"as_of_date": "2026-12-22", "entries": "bad"}},
        )

    with pytest.raises(BankabilityPackError, match="benchmark_qualification"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={"benchmark_qualification": {}},
        )

    with pytest.raises(BankabilityPackError, match="benchmark_ids"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"},
            pack_config={
                "benchmark_qualification": {
                    "benchmark_ids": "bad",
                    "kpis": _BENCHMARK_KPIS,
                }
            },
        )

    with pytest.raises(BankabilityPackError, match="config_sha256_hex"):
        build_bankability_pack(
            scenario_config={"scenario_name": "s"}, config_sha256_hex="BAD"
        )

    with pytest.raises(BankabilityPackError, match="engine_ver"):
        build_bankability_pack(scenario_config={"scenario_name": "s"}, engine_ver="  ")

    with pytest.raises(BankabilityPackError, match="pipeline result"):
        emit_bankability_pack_from_pipeline("bad", {}, Path("x.json"))  # type: ignore[arg-type]

    with pytest.raises(BankabilityPackError, match="effective_config"):
        emit_bankability_pack_from_pipeline({}, "bad", Path("x.json"))  # type: ignore[arg-type]

    with pytest.raises(BankabilityPackError, match="invalid Financing_Terms"):
        build_bankability_pack(
            scenario_config={
                "scenario_name": "bad_fac",
                "Financing_Terms": {"facilities": None},
            }
        )

    with pytest.raises(BankabilityPackError, match="seasonal_sculpting failed"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_sculpt"},
            pack_config={
                "seasonal_sculpting": {
                    "enabled": True,
                    "annual_cfads": [100.0],
                    "target_dscr": 1.25,
                    "annual_interest_rate_pct": 8.0,
                    "tenor_years": 2,
                }
            },
        )

    with pytest.raises(BankabilityPackError, match="fx_hedging_schedule failed"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_fx"},
            pack_config={
                "fx_hedging": {
                    "enabled": True,
                    "instrument": "forward",
                    "hedge_tenor_years": 2,
                    "debt_service_usd": [100.0],
                    "spot_fx_lkr_per_usd": [300.0, 310.0],
                }
            },
        )

    with pytest.raises(BankabilityPackError, match="pillar_two_globe failed"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_p2"},
            pack_config={
                "pillar_two": {
                    "enabled": True,
                    "jurisdiction_code": "bad",
                    "annual_inputs": [],
                }
            },
        )

    with pytest.raises(BankabilityPackError, match="mrm_pma_register failed"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_pma"},
            pack_config={
                "mrm_pma": {
                    "as_of_date": "not-a-date",
                    "entries": [],
                }
            },
        )

    with pytest.raises(BankabilityPackError, match="benchmark_qualification failed"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_bm"},
            pack_config={
                "benchmark_qualification": {
                    "benchmark_ids": ["nonexistent_benchmark"],
                    "kpis": _BENCHMARK_KPIS,
                }
            },
        )

    with pytest.raises(BankabilityPackError, match="run_manifest.config_sha256"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_manifest"},
            pipeline_result={"run_manifest": {"config_sha256": "BAD"}},
        )

    with pytest.raises(BankabilityPackError, match="annual_cfads must be a sequence"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_cfads"},
            pack_config={
                "seasonal_sculpting": {
                    "enabled": True,
                    "annual_cfads": "not-a-seq",
                }
            },
        )

    with pytest.raises(BankabilityPackError, match="must be a mapping"):
        build_bankability_pack(
            scenario_config={"scenario_name": "bad_spec"},
            pack_config={
                "seasonal_sculpting": {
                    "enabled": True,
                    "annual_cfads": [100.0],
                    "spec": "not-a-map",
                }
            },
        )

    # Locked False validated on direct model construction.
    with pytest.raises(ValueError, match="non-empty string"):
        BankabilityPackReceipt(
            scenario_name=" ",
            config_sha256="a" * 64,
            engine_version="15.39.0",
            included_sections=("bankability_readiness",),
            sections={"bankability_readiness": {}},
            pack_sha256="b" * 64,
        )

    with pytest.raises(ValueError, match="64-char"):
        BankabilityPackReceipt(
            scenario_name="ok",
            config_sha256="short",
            engine_version="15.39.0",
            included_sections=("bankability_readiness",),
            sections={"bankability_readiness": {}},
            pack_sha256="b" * 64,
        )


def test_plan_emitters_bankability_pack_modes() -> None:
    """emit_bankability_pack honors opt-in emit_all, scenario opt-in, explicit, and off."""
    # emit_all=True without block -> not_run
    p_default = plan_emitters({"emit_all": True}, {})
    assert p_default["emit_bankability_pack"].status == STATUS_NOT_RUN
    assert p_default["emit_bankability_pack"].run is False

    # emit_all=True with cfg block enabled -> run
    p_cfg = plan_emitters({"emit_all": True, "bankability_pack": {"enabled": True}}, {})
    assert p_cfg["emit_bankability_pack"].status == STATUS_RUN
    assert p_cfg["emit_bankability_pack"].run is True

    # emit_all=True with scenario block enabled -> run
    p_scen = plan_emitters({"emit_all": True}, {"bankability_pack": {"enabled": True}})
    assert p_scen["emit_bankability_pack"].status == STATUS_RUN
    assert p_scen["emit_bankability_pack"].run is True

    # emit_all=False with explicit emit_bankability_pack=True -> run
    p_explicit = plan_emitters({"emit_all": False, "emit_bankability_pack": True}, {})
    assert p_explicit["emit_bankability_pack"].status == STATUS_RUN
    assert p_explicit["emit_bankability_pack"].run is True

    # emit_all=False unset -> off
    p_off = plan_emitters({"emit_all": False}, {})
    assert p_off["emit_bankability_pack"].status == STATUS_OFF
    assert p_off["emit_bankability_pack"].run is False

    # Run-level explicit disable beats scenario-level enable (A2664-02).
    p_override_off = plan_emitters(
        {"emit_all": True, "bankability_pack": {"enabled": False}},
        {"bankability_pack": {"enabled": True}},
    )
    assert p_override_off["emit_bankability_pack"].status == STATUS_NOT_RUN
    assert p_override_off["emit_bankability_pack"].run is False


def test_scenario_and_pack_config_merge_precedence() -> None:
    """C1-D-01: pack_config overlays scenario.bankability_pack without dropping sections."""
    scenario = {
        **_FULL_SCENARIO,
        "bankability_pack": {
            "enabled": True,
            "pillar_two": _FULL_PACK_CONFIG["pillar_two"],
            "mrm_pma": _FULL_PACK_CONFIG["mrm_pma"],
        },
    }
    # pack_config={"enabled": True} preserves scenario-declared pillar_two & mrm_pma.
    r_preserved = build_bankability_pack(
        scenario_config=scenario,
        pack_config={"enabled": True},
    )
    assert verify_bankability_pack_receipt(r_preserved) == r_preserved
    assert "pillar_two_globe" in r_preserved.included_sections
    assert "mrm_pma_register" in r_preserved.included_sections
    assert "facility_inputs" in r_preserved.included_sections

    # Empty pack_config={} also preserves scenario-declared sections.
    r_empty_overlay = build_bankability_pack(scenario_config=scenario, pack_config={})
    assert "pillar_two_globe" in r_empty_overlay.included_sections
    assert "mrm_pma_register" in r_empty_overlay.included_sections

    # pack_config overrides a single section while preserving the other.
    r_override = build_bankability_pack(
        scenario_config=scenario,
        pack_config={"pillar_two": {"enabled": False}},
    )
    assert "pillar_two_globe" not in r_override.included_sections
    assert "mrm_pma_register" in r_override.included_sections


def test_verify_rejects_nested_tampering_even_with_recomputed_pack_sha256() -> None:
    """A2664-01: forged nested receipts & broken cross-links fail even if resealed."""
    receipt = build_bankability_pack(
        scenario_config=_FULL_SCENARIO,
        pack_config=_FULL_PACK_CONFIG,
    )
    base_payload = receipt.model_dump(mode="json")

    def _reseal(mutated: dict[str, Any]) -> dict[str, Any]:
        mutated["included_sections"] = sorted(mutated["sections"].keys())
        mutated["pack_sha256"] = _pack_digest(mutated)
        return mutated

    # Missing bankability_readiness section.
    p_no_ready = json.loads(json.dumps(base_payload))
    del p_no_ready["sections"]["bankability_readiness"]
    with pytest.raises(BankabilityPackError, match="bankability_readiness"):
        verify_bankability_pack_receipt(_reseal(p_no_ready))

    # Tampered bankability_readiness summary digest / content.
    p_bad_ready = json.loads(json.dumps(base_payload))
    p_bad_ready["sections"]["bankability_readiness"]["open_blocking_gate_count"] += 1
    with pytest.raises(BankabilityPackError, match="nested bankability_readiness"):
        verify_bankability_pack_receipt(_reseal(p_bad_ready))

    # Tampered mrm_pma_register digest / content.
    p_bad_pma = json.loads(json.dumps(base_payload))
    p_bad_pma["sections"]["mrm_pma_register"]["active_count"] = 99
    with pytest.raises(BankabilityPackError, match="nested mrm_pma_register"):
        verify_bankability_pack_receipt(_reseal(p_bad_pma))

    # Tampered benchmark_qualification receipt digest / content.
    p_bad_bm = json.loads(json.dumps(base_payload))
    p_bad_bm["sections"]["benchmark_qualification"]["passed"] = False
    with pytest.raises(BankabilityPackError, match="nested benchmark_qualification"):
        verify_bankability_pack_receipt(_reseal(p_bad_bm))

    # Broken cross-link: readiness pma_state mismatched with mrm_pma_register (resealed).
    p_no_pma_link = json.loads(json.dumps(base_payload))
    del p_no_pma_link["sections"]["mrm_pma_register"]
    with pytest.raises(BankabilityPackError, match="pma_state must be None"):
        verify_bankability_pack_receipt(_reseal(p_no_pma_link))

    # Broken cross-link: readiness pma_state digest replaced with another valid SHA.
    minimal_receipt = build_bankability_pack(scenario_config={"scenario_name": "m"})
    p_mismatched_ready = json.loads(json.dumps(base_payload))
    p_mismatched_ready["sections"]["bankability_readiness"] = minimal_receipt.sections[
        "bankability_readiness"
    ]
    with pytest.raises(BankabilityPackError, match="pma_state digest mismatch"):
        verify_bankability_pack_receipt(_reseal(p_mismatched_ready))

    # Broken cross-link: benchmark_qualification built without PMA paired with PMA register.
    bm_only_receipt = build_bankability_pack(
        scenario_config={"scenario_name": "bm"},
        pack_config={
            "benchmark_qualification": _FULL_PACK_CONFIG["benchmark_qualification"]
        },
    )
    p_mismatched_bm = json.loads(json.dumps(base_payload))
    p_mismatched_bm["sections"]["benchmark_qualification"] = bm_only_receipt.sections[
        "benchmark_qualification"
    ]
    with pytest.raises(BankabilityPackError, match="PMA binding mismatch"):
        verify_bankability_pack_receipt(_reseal(p_mismatched_bm))

    # Broken cross-link: facility_inputs claims finance_eligible=True.
    p_bad_fac = json.loads(json.dumps(base_payload))
    p_bad_fac["sections"]["facility_inputs"]["finance_eligible"] = True
    with pytest.raises(BankabilityPackError, match="finance_eligible=False"):
        verify_bankability_pack_receipt(_reseal(p_bad_fac))

    # Broken cross-link: benchmark_qualification keeps PMA SHA after mrm_pma_register stripped.
    p_dangling_bm = json.loads(json.dumps(base_payload))
    del p_dangling_bm["sections"]["mrm_pma_register"]
    p_dangling_bm["sections"]["bankability_readiness"] = minimal_receipt.sections[
        "bankability_readiness"
    ]
    with pytest.raises(BankabilityPackError, match="pma_register_sha256 must be None"):
        verify_bankability_pack_receipt(_reseal(p_dangling_bm))
