"""Comprehensive TEST-01 suite for W9 (#2898): 13 Step 2 evidence guards & browser UI."""

from __future__ import annotations

import hashlib
import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from analytics.ann_pipeline_execution_guard import GATE_ID as ANN_PIPE_GATE_ID
from analytics.ann_pipeline_execution_guard import (
    package_evidence_key,
)
from analytics.ann_residual_harness_guard import GATE_ID as HARNESS_GATE_ID
from analytics.ann_residual_harness_guard import (
    HARNESS_LOT_IDS,
    lot_evidence_key,
)
from analytics.cfads_evidence_submission_guard import (
    REQUIRED_CFADS_CATEGORIES,
)
from analytics.grid.qsts_engineering_validation_guard import EVIDENCE_KEY as QSTS_EV_KEY
from analytics.grid.qsts_engineering_validation_guard import GATE_ID as QSTS_GATE_ID
from analytics.grid.qsts_engineering_validation_guard import (
    QstsTelemetrySummary,
)
from analytics.run_identity import HOLD_UNION
from analytics.run_intake import (
    load_intake_catalog,
    render_intake_html,
    synthetic_submission,
)
from analytics.run_intake_evidence_guards import (
    STEP2_EVIDENCE_REPORT_SCHEMA,
    _GuardOutcome,
    evaluate_step2_evidence_guards,
    load_evidence_guard_catalog,
    render_step2_evidence_guards_html,
    validate_evidence_submission_patch,
)
from analytics.run_intake_server import CSRF_HEADER, make_handler
from analytics.run_intake_wizard_script import RUN_INTAKE_WIZARD_SCRIPT
from finance.aep_qsts_wiring_guard import GATE_ID as WIRING_GATE_ID
from finance.aep_qsts_wiring_guard import OUTCOME_EVIDENCE_KEY as WIRING_EV_KEY
from finance.lender_terms_intake_guard import REQUIRED_TERM_KEYS
from finance.mmra_lockup_evidence_guard import GATE_ID as MMRA_GATE_ID
from finance.mmra_lockup_evidence_guard import REVIEW_EVIDENCE_KEY as MMRA_EV_KEY
from finance.native_currency_fx_guard import REQUIRED_FX_EVIDENCE_KEYS
from finance.r10_settlement_intake_guard import GATE_ID as R10_GATE_ID
from finance.r10_settlement_intake_guard import (
    REQUIRED_R10_EVIDENCE_KEYS,
)
from finance.wbs_lifecycle_evidence_guard import GATE_ID as WBS_GATE_ID
from finance.wbs_lifecycle_evidence_guard import (
    REQUIRED_WBS_COST_CATEGORIES,
)
from tests.analytics.test_p03_claim_object_guard_1162 import _block as _p03_block
from tests.analytics.test_p03_claim_object_guard_1162 import (
    _plan_claims as _p03_plan_claims,
)
from tests.analytics.test_p03_claim_object_guard_1162 import (
    _register_result as _p03_register_result,
)
from tests.analytics.test_p03_claim_object_guard_1162 import (
    use_evidence_repository,
)

_HOLD_BANNER = "Evidence not presented — Finance and Board Hold applies"
_SHA_64 = "a" * 64
_SHA_64_B = "b" * 64
_SHA_40 = "c" * 40


def _build_all_13_valid_submissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, dict[str, Any]]:
    feeder_file = tmp_path / "Master.dss"
    feeder_file.write_bytes(b"New Circuit.utility")
    feeder_sha = hashlib.sha256(feeder_file.read_bytes()).hexdigest()

    mmra_file = tmp_path / "mmra_term_sheet.pdf"
    mmra_file.write_bytes(b"Signed MMRA Term Sheet Clause 14")
    mmra_sha = hashlib.sha256(mmra_file.read_bytes()).hexdigest()

    real_sha_a = hashlib.sha256(b"w9-engine-sha").hexdigest()
    real_sha_b = hashlib.sha256(b"w9-config-sha").hexdigest()
    real_sha_c = hashlib.sha256(b"w9-a01-register-sha").hexdigest()
    real_code_sha = hashlib.sha1(b"w9-qsts-code-sha").hexdigest()  # nosec B324

    repo = use_evidence_repository(monkeypatch, tmp_path / "p03_repo")
    p03_res = _p03_register_result(repo, _p03_plan_claims())
    p03_cfg = _p03_block(fail_closed=True, **p03_res)["p03_claim_object_guard"]

    ann_pkg_path, ann_pkg_sha = repo.add_record(
        gate=ANN_PIPE_GATE_ID,
        evidence_key=package_evidence_key("ANN-C-A01"),
        claims={
            "package_id": "ANN-C-A01",
            "scenario_id": "synth_w9_01",
            "engine_sha256": real_sha_a,
            "resolved_config_sha256": real_sha_b,
            "a01_register_sha256": real_sha_c,
            "output_sha256": real_sha_b,
        },
    )

    harness_refs = []
    for lot_id in HARNESS_LOT_IDS:
        h_name = f"harness_{lot_id.lower()}"
        h_path, h_sha = repo.add_record(
            gate=HARNESS_GATE_ID,
            evidence_key=lot_evidence_key(lot_id),
            claims={
                "lot_id": lot_id,
                "harness_name": h_name,
                "locator": "manifest:entry-1",
                "execution_kind": "retrospective_receipt",
            },
        )
        harness_refs.append(
            {
                "lot_id": lot_id,
                "harness_name": h_name,
                "path": h_path,
                "locator": "manifest:entry-1",
                "sha256": h_sha,
                "execution_kind": "retrospective_receipt",
                "authenticated": True,
            }
        )

    qsts_tel = QstsTelemetrySummary(
        attempted_steps=8760,
        converged_steps=8760,
        non_converged_steps=0,
        gross_mwh=30000.0,
        delivered_mwh=29500.0,
        self_curtailed_mwh=300.0,
        deemed_paid_mwh=200.0,
        energy_balance_residual_mwh=0.0,
    )
    qsts_ev_path, qsts_ev_sha = repo.add_record(
        gate=QSTS_GATE_ID,
        evidence_key=QSTS_EV_KEY,
        claims={
            "evidence_manifest_sha256": real_sha_a,
            "code_sha": real_code_sha,
            "model_classification": "engineer_prepared_site_model",
            "engineer_reviewer_id": "eng-rev-01",
            "locator": "#1076",
            "attempted_steps": 8760,
            "converged_steps": 8760,
            "non_converged_steps": 0,
            "telemetry_sha256": qsts_tel.telemetry_sha256(),
        },
    )

    wiring_path, wiring_sha = repo.add_record(
        gate=WIRING_GATE_ID,
        evidence_key=WIRING_EV_KEY,
        claims={
            "run_id": "qsts-run-01",
            "locator": "summary.aep_mwh",
            "finance_wiring_mode": "wired_with_owner_signoff",
            "upstream_1075_accepted": 1,
            "upstream_1076_accepted": 1,
            "before_after_oracle_sha256": real_sha_b,
            "owner_signoff_id": "owner-signoff-01",
        },
    )

    mmra_rev_path, mmra_rev_sha = repo.add_record(
        gate=MMRA_GATE_ID,
        evidence_key=MMRA_EV_KEY,
        claims={
            "run_id": "run-mmra-01",
            "facility_name": "Facility_A",
            "mmra_funding_source": "cash_at_close",
            "multi_year_cure_years": 2,
            "verified_term_sheet_sha256s": mmra_sha,
        },
    )

    r10_refs = []
    for key in REQUIRED_R10_EVIDENCE_KEYS:
        r10_claims: dict[str, str | int] = {
            "locator": "table_2",
            "external_storage_asset_id": "BESS-01",
            "spv_count": 2,
        }
        if key == "covenant_replay_ledger":
            r10_claims["ledger_sha256"] = real_sha_c
            r10_claims["scenario_id"] = "r10-w9-scen"
        r10_path, r10_sha = repo.add_record(
            gate=R10_GATE_ID,
            evidence_key=key,
            claims=r10_claims,
        )
        r10_refs.append(
            {
                "evidence_key": key,
                "evidenced": True,
                "path": r10_path,
                "locator": "table_2",
                "sha256": r10_sha,
                "owner_approved": True,
            }
        )

    wbs_subs = []
    for cat in REQUIRED_WBS_COST_CATEGORIES:
        ev_id = f"ev-{cat}"
        wbs_path, wbs_sha = repo.add_record(
            gate=WBS_GATE_ID,
            evidence_key=f"wbs_{cat}",
            claims={
                "category": cat,
                "evidence_id": ev_id,
                "vendor_or_source": "Independent_QS",
                "locator": "sheet1!A1",
            },
        )
        wbs_subs.append(
            {
                "category": cat,
                "evidence_id": ev_id,
                "vendor_or_source": "Independent_QS",
                "path": wbs_path,
                "locator": "sheet1!A1",
                "sha256": wbs_sha,
                "authenticated": True,
                "owner_approved": True,
            }
        )

    r10_replay = {
        "schema_version": "r10-covenant-replay-v1",
        "scenario_id": "r10-w9-scen",
        "period_count": 10,
        "lockup_dscr_threshold": 1.15,
        "default_dscr_threshold": 1.05,
        "min_dscr": 1.25,
        "lockup_period_count": 0,
        "default_breach_count": 0,
        "ledger_sha256": real_sha_c,
        "lender_covenant_waiver_granted": False,
        "independent_r3_approved": False,
    }

    return {
        "ann_pipeline_execution": {
            "request": {
                "scenario_id": "synth_w9_01",
                "engine_sha256": real_sha_a,
                "resolved_config_sha256": real_sha_b,
                "a01_register_sha256": real_sha_c,
                "enabled": True,
                "synthetic_only": False,
            },
            "records": [
                {
                    "package_id": "ANN-C-A01",
                    "status": "EXECUTED",
                    "source_path": ann_pkg_path,
                    "source_sha256": ann_pkg_sha,
                    "output_sha256": real_sha_b,
                    "owner_approved": True,
                }
            ],
            "runtime_evidence_verified": True,
        },
        "ann_residual_harness": {
            "enabled": True,
            "fail_closed": True,
            "candidate_references": harness_refs,
            "authenticated_lots": list(HARNESS_LOT_IDS),
        },
        "cfads_evidence_submission": {
            "request": {
                "scenario_id": "synth_cfads_w9",
                "enabled": True,
                "synthetic_only": True,
            },
            "evidence": [
                {
                    "category": cat,
                    "source_locator": f"evidence/cfads_{cat}.pdf",
                    "evidence_sha256": _SHA_64,
                    "verified": True,
                    "owner_approved": True,
                }
                for cat in REQUIRED_CFADS_CATEGORIES
            ],
            "runtime_evidence_verified": True,
        },
        "transmission_evidence": {
            "run_id": "run-tx-01",
            "transmission_asset_id": "TX-LINE-01",
            "counterparty_utility": "Utility_A",
            "investment_capex_usd": 12_000_000.0,
            "annual_annuity_receipt_usd": 1_500_000.0,
            "annuity_tenor_years": 20,
            "separate_spv_entity": True,
            "enabled": True,
            "evidence_refs": [
                {
                    "path": "evidence/tx_annuity.pdf",
                    "locator": "schedule_B",
                    "sha256": _SHA_64_B,
                    "run_id": "run-tx-01",
                    "evidence_class": "authenticated_utility_transmission",
                    "authenticated_by_utility": True,
                }
            ],
            "narrative_summary": "Transmission screening run under HOLD_UNION (#1110, v15.6.1).",
        },
        "feeder_evidence": {
            "run_id": "run-feeder-01",
            "candidate_utility": "Utility_A",
            "poc_bus_or_feeder": "BUS-01",
            "export_cap_mw": 10.0,
            "qsts_timestep_hours": 1.0,
            "bess_pcs_mw": 5.0,
            "enabled": True,
            "evidence_refs": [
                {
                    "path": str(feeder_file),
                    "locator": "feeder/Master.dss",
                    "sha256": feeder_sha,
                    "run_id": "run-feeder-01",
                    "evidence_class": "authenticated_utility_feeder",
                    "authenticated_by_utility": True,
                }
            ],
            "narrative_summary": "Feeder QSTS run under HOLD_UNION (#1110, v15.6.1).",
        },
        "qsts_engineering_validation": {
            "request": {
                "evidence_manifest_sha256": real_sha_a,
                "code_sha": real_code_sha,
                "model_classification": "engineer_prepared_site_model",
                "enabled": True,
                "engineer_reviewer_id": "eng-rev-01",
                "engineering_review_attested": True,
                "owner_approved": True,
                "evidence_record_path": qsts_ev_path,
                "evidence_record_locator": "#1076",
                "evidence_record_sha256": qsts_ev_sha,
            },
            "telemetry": {
                "attempted_steps": 8760,
                "converged_steps": 8760,
                "non_converged_steps": 0,
                "gross_mwh": 30000.0,
                "delivered_mwh": 29500.0,
                "self_curtailed_mwh": 300.0,
                "deemed_paid_mwh": 200.0,
                "energy_balance_residual_mwh": 0.0,
            },
        },
        "p03_claim_object": p03_cfg,
        "aep_qsts_wiring": {
            "enabled": True,
            "fail_closed": True,
            "finance_wiring_mode": "wired_with_owner_signoff",
            "upstream_1075_accepted": True,
            "upstream_1076_accepted": True,
            "outcome_references": [
                {
                    "run_id": "qsts-run-01",
                    "path": wiring_path,
                    "locator": "summary.aep_mwh",
                    "sha256": wiring_sha,
                    "authenticated": True,
                }
            ],
            "before_after_oracle_sha256": real_sha_b,
            "owner_signoff_id": "owner-signoff-01",
        },
        "lender_terms_intake": {
            "candidate": {
                "enabled": True,
                "dsra_funding_form": "cash",
                "dsra_fund_at_close": True,
                "dsra_target_months": 6.0,
                "coupon_rate_pct": 8.0,
                "margin_bps": 250.0,
                "daycount_convention": "ACT/365",
                "upfront_fee_basis": "commitment",
                "upfront_fee_pct": 1.0,
                "downside_debt_sizing_ratio": 1.2,
            },
            "evidence_refs": [
                {
                    "term_key": key,
                    "evidenced": True,
                    "path": f"evidence/ts_{key}.pdf",
                    "locator": "clause_1",
                    "sha256": _SHA_64,
                    "owner_approved": True,
                }
                for key in REQUIRED_TERM_KEYS
            ],
        },
        "mmra_lockup_evidence": {
            "run_id": "run-mmra-01",
            "facility_name": "Facility_A",
            "mmra_target_usd": 500_000.0,
            "mmra_funding_source": "cash_at_close",
            "soft_lockup_dscr": 1.05,
            "hard_lockup_dscr": 1.15,
            "multi_year_cure_years": 2,
            "enabled": True,
            "review_record_path": mmra_rev_path,
            "review_record_sha256": mmra_rev_sha,
            "evidence_refs": [
                {
                    "path": str(mmra_file),
                    "locator": "clause_14",
                    "sha256": mmra_sha,
                    "run_id": "run-mmra-01",
                    "evidence_class": "authenticated_lender_term_sheet",
                    "authenticated_by_lender": True,
                }
            ],
            "narrative_summary": "MMRA screening run under HOLD_UNION (#1110, v15.6.1).",
        },
        "native_currency_fx": {
            "candidate": {
                "enabled": True,
                "capex_original_currency": "USD",
                "capex_original_amount": 10_000_000.0,
                "capex_price_date": "2026-01-01",
                "opex_original_currency": "LKR",
                "opex_original_amount": 50_000_000.0,
                "opex_price_date": "2026-01-01",
                "equipment_original_currency": "USD",
                "equipment_original_amount": 7_000_000.0,
                "equipment_price_date": "2026-01-01",
                "fx_rate_lkr_per_usd": 300.0,
                "fx_source": "central_bank_ref",
                "fx_rate_date": "2026-01-01",
            },
            "evidence_refs": [
                {
                    "evidence_key": key,
                    "evidenced": True,
                    "path": f"evidence/fx_{key}.pdf",
                    "locator": "table_1",
                    "sha256": _SHA_64,
                    "owner_approved": True,
                }
                for key in REQUIRED_FX_EVIDENCE_KEYS
            ],
        },
        "r10_settlement_intake": {
            "candidate": {
                "enabled": True,
                "external_storage_asset_id": "BESS-01",
                "allocated_lkr_operating_income": 100_000_000.0,
                "allocated_lkr_operating_cost": 40_000_000.0,
                "spv_count": 2,
                "covenant_replay_receipt": r10_replay,
            },
            "evidence_refs": r10_refs,
        },
        "wbs_lifecycle_evidence": {
            "enabled": True,
            "submissions": wbs_subs,
        },
    }


@pytest.fixture
def live_intake_server(tmp_path: Path) -> Iterator[tuple[int, str, Path, Path]]:
    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    (scen_dir / "synthetic.yaml").write_text(
        "project:\n  name: Synthetic Basin\n", encoding="utf-8"
    )
    rt_dir = tmp_path / "outputs" / "run_intake"
    token = "w9-csrf-token-abcdef"
    html = render_intake_html(
        scenarios=[
            {
                "file": "synthetic.yaml",
                "name": "Synthetic Basin",
                "config": {"project": {"name": "Synthetic Basin"}},
            }
        ],
        scenario_dir=scen_dir,
        csrf_token=token,
    )
    handler = make_handler(
        html=html,
        repo_root=tmp_path,
        csrf_token=token,
        runtime_dir=rt_dir,
        scenario_dir=scen_dir,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port, token, tmp_path, rt_dir
    finally:
        server.shutdown()
        server.server_close()


def _http(
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = dict(headers or {})
    raw = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
        hdrs["Content-Length"] = str(len(raw))
    conn.request(method, path, body=raw, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read().decode("utf-8")
    conn.close()
    return resp.status, data


def test_empty_submission_holds_and_lists_all_13_missing() -> None:
    report = evaluate_step2_evidence_guards({})
    assert report.total_guards == 13
    assert report.submitted_count == 0
    assert report.pending_review_count == 0
    assert report.missing_count == 13
    assert report.invalid_count == 0
    assert report.all_evidence_submitted is False
    assert report.step2_evidence_complete is False
    assert report.step2_missing_evidence_hold_applies is True
    assert report.hold_applies is True
    assert report.notice_banner == _HOLD_BANNER
    assert "13 of 13 evidence packages missing/incomplete" in report.acknowledgement
    assert len(report.missing_evidence) == 13
    assert all(
        item["verification_tier"] == "unsubmitted" for item in report.missing_evidence
    )
    assert report.release_authorized is False
    assert report.hold_union == HOLD_UNION
    serialized = report.to_dict()
    assert serialized["schema"] == STEP2_EVIDENCE_REPORT_SCHEMA
    assert serialized["pending_review_count"] == 0
    assert serialized["step2_evidence_complete"] is False
    assert serialized["step2_missing_evidence_hold_applies"] is True
    assert serialized["hold_applies"] is True


def test_partial_and_full_valid_submissions_via_real_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    all_13 = _build_all_13_valid_submissions(tmp_path, monkeypatch)
    assert set(all_13) == load_evidence_guard_catalog().guard_ids

    # Partial submission: 3 accepted (caller-asserted DTOs), 10 remain missing.
    partial_keys = (
        "ann_pipeline_execution",
        "transmission_evidence",
        "qsts_engineering_validation",
    )
    partial = evaluate_step2_evidence_guards({k: all_13[k] for k in partial_keys})
    assert partial.submitted_count == 3
    assert partial.pending_review_count == 0
    assert partial.missing_count == 10
    assert partial.invalid_count == 0
    assert partial.all_evidence_submitted is False
    assert partial.step2_evidence_complete is False
    assert partial.step2_missing_evidence_hold_applies is True
    assert partial.hold_applies is True
    assert partial.notice_banner == _HOLD_BANNER
    assert len(partial.missing_evidence) == 10
    assert partial.release_authorized is False
    for gid in partial_keys:
        row = next(g for g in partial.guards if g["guard_id"] == gid)
        if gid == "transmission_evidence":
            assert row["verification_tier"] == "caller_asserted_dto"
            assert "not independently file-authenticated" in row["reason"]
        else:
            assert row["verification_tier"] == "independently_file_verified"
            assert "Independently file-verified" in row["reason"]

    # Real-guard submission of all 13 payloads:
    # - 10/13 accepted (1 independently_file_verified P03 + 9 caller_asserted_dto),
    # - feeder_evidence stays pending_review (SHA-256 verified on disk; #1075 FD-04 open),
    # - cfads_evidence_submission refuses synthetic_only=True under #2679,
    # - lender_terms_intake refuses activation under #2679.
    real_full = evaluate_step2_evidence_guards(all_13)
    by_id = {g["guard_id"]: g for g in real_full.guards}
    non_submitted = [
        g["guard_id"] for g in real_full.guards if g["status"] != "submitted"
    ]
    assert set(non_submitted) == {
        "cfads_evidence_submission",
        "feeder_evidence",
        "lender_terms_intake",
    }
    assert real_full.submitted_count == 10
    assert real_full.pending_review_count == 1
    assert real_full.missing_count == 0
    assert real_full.invalid_count == 2
    assert real_full.all_evidence_submitted is False
    assert real_full.step2_evidence_complete is False
    assert real_full.step2_missing_evidence_hold_applies is True
    assert real_full.hold_applies is True
    assert real_full.notice_banner == _HOLD_BANNER
    assert real_full.release_authorized is False
    assert real_full.hold_union == HOLD_UNION
    assert "1 pending review" in real_full.acknowledgement
    assert "2 invalid" in real_full.acknowledgement

    # Verification tiers are strictly honest across all 13 rows.
    assert (
        by_id["p03_claim_object"]["verification_tier"] == "independently_file_verified"
    )
    assert by_id["feeder_evidence"]["status"] == "pending_review"
    assert (
        by_id["feeder_evidence"]["verification_tier"]
        == "file_sha256_verified_pending_review"
    )
    assert by_id["feeder_evidence"]["missing_requirements"] == [
        "documented_evidence_review_decision"
    ]
    assert "FD-04" in by_id["feeder_evidence"]["reason"]
    assert "canonical_finance_eligible=False" in by_id["feeder_evidence"]["reason"]
    assert any(
        item["guard_id"] == "feeder_evidence"
        and item["status"] == "pending_review"
        and item["missing_requirements"] == ["documented_evidence_review_decision"]
        for item in real_full.missing_evidence
    )

    assert by_id["cfads_evidence_submission"]["status"] == "invalid"
    assert by_id["cfads_evidence_submission"]["verification_tier"] == "refused_2679"
    assert "#2679" in by_id["cfads_evidence_submission"]["reason"]
    assert "synthetic_only=True" in by_id["cfads_evidence_submission"]["reason"]

    assert by_id["lender_terms_intake"]["status"] == "invalid"
    assert by_id["lender_terms_intake"]["verification_tier"] == "refused_2679"
    assert "LenderTermsIntakeGuardError" in by_id["lender_terms_intake"]["reason"]

    # Non-synthetic CFADS submission also refuses under #2679.
    non_synth_cfads = dict(all_13["cfads_evidence_submission"])
    non_synth_cfads["request"] = {
        **non_synth_cfads["request"],
        "synthetic_only": False,
    }
    ns_report = evaluate_step2_evidence_guards(
        {"cfads_evidence_submission": non_synth_cfads}
    )
    ns_row = next(
        g for g in ns_report.guards if g["guard_id"] == "cfads_evidence_submission"
    )
    assert ns_row["status"] == "invalid"
    assert ns_row["verification_tier"] == "refused_2679"
    assert "CfadsEvidenceGuardError" in ns_row["reason"]

    # HTML keeps active HOLD_UNION notice, verification_tier, and missing_requirements visible.
    rendered = render_step2_evidence_guards_html(real_full)
    assert _HOLD_BANNER in rendered
    assert "evidence-hold-union" in rendered
    for hold_tok in HOLD_UNION:
        assert hold_tok in rendered
    assert "documented_evidence_review_decision" in rendered
    assert "file_sha256_verified_pending_review" in rendered
    assert "refused_2679" in rendered


def test_complete_banner_formatter_preserves_surviving_hold_union(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Isolated formatter test: caller-asserted DTOs never set step2_evidence_complete=True."""
    from analytics import run_intake_evidence_guards as reg

    dummy_payloads = {
        gid: {"enabled": True} for gid in load_evidence_guard_catalog().guard_ids
    }

    # Case 1: 1 independently_file_verified + 12 caller_asserted_dto -> schema-submitted,
    # NOT independently verified and NOT complete.
    for gid in load_evidence_guard_catalog().guard_ids:
        tier = (
            "independently_file_verified"
            if gid == "p03_claim_object"
            else "caller_asserted_dto"
        )

        def _fake_outcome(payload: Any, _tier: str = tier) -> _GuardOutcome:
            return _GuardOutcome(
                accepted=True,
                guard_result_status="accepted_formatter_test",
                reason="Isolated formatter test outcome",
                verification_tier=_tier,
            )

        monkeypatch.setitem(reg._DISPATCH, gid, _fake_outcome)

    schema_only = evaluate_step2_evidence_guards(dummy_payloads)
    assert schema_only.submitted_count == 13
    assert schema_only.independently_verified_count == 1
    assert schema_only.all_guards_schema_submitted is True
    assert schema_only.all_evidence_independently_verified is False
    assert schema_only.all_evidence_submitted is False
    assert schema_only.step2_evidence_complete is False
    assert schema_only.step2_missing_evidence_hold_applies is True
    assert schema_only.hold_applies is True
    assert schema_only.release_authorized is False
    assert "NOT complete" in schema_only.notice_banner
    assert "1 independently file-verified" in schema_only.acknowledgement
    assert "12 caller-asserted DTO" in schema_only.acknowledgement
    rendered_schema = render_step2_evidence_guards_html(schema_only)
    assert 'id="evidence-notice-banner" class="warn"' in rendered_schema
    assert "NOT independently verified" in rendered_schema

    # Case 2: All 13 independently_file_verified -> complete=True, hold_applies STILL True.
    for gid in load_evidence_guard_catalog().guard_ids:

        def _fake_verified(payload: Any) -> _GuardOutcome:
            return _GuardOutcome(
                accepted=True,
                guard_result_status="verified_formatter_test",
                reason="Isolated independently verified formatter test",
                verification_tier="independently_file_verified",
            )

        monkeypatch.setitem(reg._DISPATCH, gid, _fake_verified)

    full = evaluate_step2_evidence_guards(dummy_payloads)
    assert full.submitted_count == 13
    assert full.independently_verified_count == 13
    assert full.pending_review_count == 0
    assert full.missing_count == 0
    assert full.invalid_count == 0
    assert full.all_guards_schema_submitted is True
    assert full.all_evidence_independently_verified is True
    assert full.all_evidence_submitted is True
    assert full.step2_evidence_complete is True
    assert full.step2_missing_evidence_hold_applies is False
    # Surviving HOLD_UNION keeps hold_applies=True and release_authorized=False.
    assert full.hold_union == HOLD_UNION
    assert full.hold_applies is True
    assert full.release_authorized is False
    assert "caller-asserted DTOs are not independently file-authenticated" in (
        full.notice_banner
    )
    assert "independently file-verified (13/13)" in full.acknowledgement
    for hold_tok in HOLD_UNION:
        assert hold_tok in full.acknowledgement
    assert full.missing_evidence == ()
    rendered = render_step2_evidence_guards_html(full)
    assert 'id="evidence-notice-banner" class="warn"' in rendered
    assert "evidence-hold-union" in rendered
    assert "release_authorized=false" in rendered

    # Case 3: Pure caller_asserted_dto across all 13 guards also stays NOT complete.
    for gid in load_evidence_guard_catalog().guard_ids:

        def _fake_dto(payload: Any) -> _GuardOutcome:
            return _GuardOutcome(
                accepted=True,
                guard_result_status="dto_formatter_test",
                reason="Isolated DTO-only formatter test",
                verification_tier="caller_asserted_dto",
            )

        monkeypatch.setitem(reg._DISPATCH, gid, _fake_dto)
    all_dto = evaluate_step2_evidence_guards(dummy_payloads)
    assert all_dto.all_guards_schema_submitted is True
    assert all_dto.independently_verified_count == 0
    assert all_dto.all_evidence_independently_verified is False
    assert all_dto.step2_evidence_complete is False
    assert all_dto.all_evidence_submitted is False
    assert all_dto.hold_applies is True


def test_disabled_candidates_fail_closed_for_fx_r10_and_wbs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    all_13 = _build_all_13_valid_submissions(tmp_path, monkeypatch)
    disabled_subset: dict[str, dict[str, Any]] = {
        "native_currency_fx": {
            **all_13["native_currency_fx"],
            "candidate": {
                **all_13["native_currency_fx"]["candidate"],
                "enabled": False,
            },
        },
        "r10_settlement_intake": {
            **all_13["r10_settlement_intake"],
            "candidate": {
                **all_13["r10_settlement_intake"]["candidate"],
                "enabled": False,
            },
        },
        "wbs_lifecycle_evidence": {
            **all_13["wbs_lifecycle_evidence"],
            "enabled": False,
        },
    }
    report = evaluate_step2_evidence_guards(disabled_subset)
    assert report.submitted_count == 0
    assert report.invalid_count == 3
    for gid in disabled_subset:
        row = next(g for g in report.guards if g["guard_id"] == gid)
        assert row["status"] == "invalid"
        assert row["guard_result_status"] == "disabled_default_off"
        assert row["verification_tier"] == "disabled_default_off"


def test_hostile_and_invalid_evidence_submissions_fail_closed(tmp_path: Path) -> None:
    # Malformed guard payload -> status='invalid', never silently accepted.
    rep = evaluate_step2_evidence_guards(
        {"transmission_evidence": {"enabled": True, "evidence_refs": "not-a-list"}}
    )
    row = next(g for g in rep.guards if g["guard_id"] == "transmission_evidence")
    assert row["status"] == "invalid"
    assert row["verification_tier"] == "invalid_payload"
    assert rep.invalid_count == 1
    assert rep.all_evidence_submitted is False
    assert rep.hold_applies is True
    assert rep.notice_banner == _HOLD_BANNER

    # Unknown guard_id rejected.
    with pytest.raises(ValueError, match="unknown guard_id"):
        validate_evidence_submission_patch(
            {"guard_id": "nonexistent_guard", "submission": {}}
        )

    # Unexpected top-level keys rejected in both single and batch modes.
    with pytest.raises(ValueError, match="unexpected top-level key"):
        validate_evidence_submission_patch(
            {"guard_id": "transmission_evidence", "submission": {}, "extra": True}
        )
    with pytest.raises(ValueError, match="unexpected top-level key"):
        validate_evidence_submission_patch(
            {"submissions": {"transmission_evidence": {}}, "extra": True}
        )

    # Non-string keys raise ValueError cleanly (never TypeError).
    with pytest.raises(ValueError, match="keys must be strings"):
        evaluate_step2_evidence_guards({123: {}})  # type: ignore[dict-item]

    # Symlinked evidence paths rejected on path, source_path, and local source_locator.
    real_file = tmp_path / "real.pdf"
    real_file.write_bytes(b"pdf")
    link_file = tmp_path / "link.pdf"
    link_file.symlink_to(real_file)
    for key in ("path", "source_path", "source_locator"):
        with pytest.raises(ValueError, match="must not be a symlink"):
            validate_evidence_submission_patch(
                {
                    "guard_id": "transmission_evidence",
                    "submission": {"evidence_refs": [{key: str(link_file)}]},
                }
            )
    # Symlinked ancestor directory on source_locator also rejected.
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="ancestor must not be a symlink"):
        validate_evidence_submission_patch(
            {
                "guard_id": "cfads_evidence_submission",
                "submission": {
                    "evidence": [{"source_locator": str(link_dir / "doc.pdf")}]
                },
            }
        )
    # Non-path URI / manifest locators remain accepted by the symlink screen.
    ok_patch = validate_evidence_submission_patch(
        {
            "guard_id": "cfads_evidence_submission",
            "submission": {
                "evidence": [
                    {"source_locator": "manifest:entry-1"},
                    {"source_locator": "https://example.invalid/doc.pdf"},
                ]
            },
        }
    )
    assert "cfads_evidence_submission" in ok_patch

    # Home-level volume-mount symlink (e.g., /Users/<user>/Downloads -> /Volumes/...)
    # must be accepted as an ancestor, while a nested symlink below it is refused.
    home_dl = Path.home() / "Downloads"
    repo_candidate = home_dl / "dutchbay-epc-model"
    if home_dl.is_symlink() and home_dl.resolve().parts[:2] == ("/", "Volumes"):
        ok_mount = validate_evidence_submission_patch(
            {
                "guard_id": "cfads_evidence_submission",
                "submission": {
                    "evidence": [{"source_path": str(repo_candidate / "README.md")}]
                },
            }
        )
        assert "cfads_evidence_submission" in ok_mount
    from analytics import run_intake_evidence_guards as reg

    assert not reg._is_allowed_host_mount_symlink(repo_candidate / "nested_link")

    # Catalog loader rejects duplicate YAML keys and unknown top-level / entry keys.
    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        "schema: dutchbay.run_intake.evidence_guards.v1\n"
        "hold_banner: a\n"
        "hold_banner: b\n"
        "complete_banner: c\n"
        "guards: []\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate YAML key"):
        load_evidence_guard_catalog(dup_yaml)

    unknown_top_yaml = tmp_path / "unk_top.yaml"
    unknown_top_yaml.write_text(
        "schema: dutchbay.run_intake.evidence_guards.v1\n"
        "hold_banner: a\n"
        "complete_banner: b\n"
        "extra_key: oops\n"
        "guards:\n"
        "  - guard_id: g1\n"
        "    module: m\n"
        "    title: t\n"
        "    issue_scope: '#1'\n"
        "    required_evidence: r\n"
        "    expected_payload_hint: '{}'\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unexpected top-level key"):
        load_evidence_guard_catalog(unknown_top_yaml)

    unknown_entry_yaml = tmp_path / "unk_entry.yaml"
    unknown_entry_yaml.write_text(
        "schema: dutchbay.run_intake.evidence_guards.v1\n"
        "hold_banner: a\n"
        "complete_banner: b\n"
        "guards:\n"
        "  - guard_id: g1\n"
        "    module: m\n"
        "    title: t\n"
        "    issue_scope: '#1'\n"
        "    required_evidence: r\n"
        "    expected_payload_hint: '{}'\n"
        "    bogus_field: oops\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unexpected key"):
        load_evidence_guard_catalog(unknown_entry_yaml)


def test_http_browser_round_trip_and_security_controls(
    live_intake_server: tuple[int, str, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port, token, _, _ = live_intake_server
    all_13 = _build_all_13_valid_submissions(tmp_path, monkeypatch)

    # GET / serves exact banner + all 13 missing guards + interactive controls.
    status, page = _http(port, "GET", "/")
    assert status == 200
    assert _HOLD_BANNER in page
    assert "evidence-submit-btn" in page
    assert "evidence-missing-list" in page
    for gid in load_evidence_guard_catalog().guard_ids:
        assert gid in page
    # Zero innerHTML added by our W9 evidence-guards panel JS.
    assert "renderEvidenceGuardsPanel" in RUN_INTAKE_WIZARD_SCRIPT
    panel_js = RUN_INTAKE_WIZARD_SCRIPT.split("function renderEvidenceGuardsPanel")[1]
    assert "innerHTML" not in panel_js

    # GET /api/evidence/status starts 0/13.
    st, raw = _http(port, "GET", "/api/evidence/status")
    assert st == 200
    data = json.loads(raw)
    assert data["total_guards"] == 13
    assert data["submitted_count"] == 0
    assert data["notice_banner"] == _HOLD_BANNER

    # Missing CSRF -> 403.
    st_csrf, _ = _http(
        port,
        "POST",
        "/api/evidence/submit",
        body={
            "guard_id": "transmission_evidence",
            "submission": all_13["transmission_evidence"],
        },
    )
    assert st_csrf == 403

    # Unknown guard_id -> 400.
    st_unk, _ = _http(
        port,
        "POST",
        "/api/evidence/submit",
        body={"guard_id": "bogus", "submission": {}},
        headers={CSRF_HEADER: token},
    )
    assert st_unk == 400

    # Non-dict JSON body -> 400.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(
        "POST",
        "/api/evidence/submit",
        body=b"[1, 2, 3]",
        headers={
            "Content-Type": "application/json",
            CSRF_HEADER: token,
            "Content-Length": "9",
        },
    )
    assert conn.getresponse().status == 400
    conn.close()

    # Symlinked source_path and source_locator -> HTTP 400.
    real_file = tmp_path / "http_real.pdf"
    real_file.write_bytes(b"pdf")
    link_file = tmp_path / "http_link.pdf"
    link_file.symlink_to(real_file)
    for bad_key in ("source_path", "source_locator"):
        st_sym, raw_sym = _http(
            port,
            "POST",
            "/api/evidence/submit",
            body={
                "guard_id": "cfads_evidence_submission",
                "submission": {"evidence": [{bad_key: str(link_file)}]},
            },
            headers={CSRF_HEADER: token},
        )
        assert st_sym == 400
        assert "symlink" in json.loads(raw_sym)["error"]

    # Accepted single submission -> submission_accepted=True.
    st_tx, raw_tx = _http(
        port,
        "POST",
        "/api/evidence/submit",
        body={
            "guard_id": "transmission_evidence",
            "submission": all_13["transmission_evidence"],
        },
        headers={CSRF_HEADER: token},
    )
    assert st_tx == 200
    assert json.loads(raw_tx)["submission_accepted"] is True

    # Valid batch submission of all 13 payloads over HTTP: 10/13 accepted, 1 pending_review,
    # 2 refused under #2679 -> submission_accepted=False, HOLD banner stays active.
    st_all, raw_all = _http(
        port,
        "POST",
        "/api/evidence/submit",
        body={"submissions": all_13},
        headers={CSRF_HEADER: token},
    )
    assert st_all == 200
    all_payload = json.loads(raw_all)
    assert all_payload["submission_accepted"] is False
    updated = all_payload["evidence_guards"]
    assert updated["submitted_count"] == 10
    assert updated["pending_review_count"] == 1
    assert updated["invalid_count"] == 2
    assert updated["missing_count"] == 0
    assert updated["all_evidence_submitted"] is False
    assert updated["step2_evidence_complete"] is False
    assert updated["step2_missing_evidence_hold_applies"] is True
    assert updated["hold_applies"] is True
    assert updated["release_authorized"] is False
    assert updated["notice_banner"] == _HOLD_BANNER

    # GET /api/evidence/status reflects persisted live state.
    st_after, raw_after = _http(port, "GET", "/api/evidence/status")
    assert st_after == 200
    assert json.loads(raw_after)["submitted_count"] == 10

    # POST /api/intake/finish includes additive evidence_guards snapshot.
    cat = load_intake_catalog()
    sub = synthetic_submission(cat)
    st_fin, raw_fin = _http(
        port,
        "POST",
        "/api/intake/finish",
        body=sub,
        headers={CSRF_HEADER: token},
    )
    assert st_fin == 200
    fin = json.loads(raw_fin)
    assert fin["ok"] is True
    assert fin["evidence_guards"]["submitted_count"] == 10
    assert fin["evidence_guards"]["pending_review_count"] == 1
    assert fin["evidence_guards"]["invalid_count"] == 2
    assert fin["evidence_guards"]["release_authorized"] is False


def test_malformed_initial_evidence_status_returns_400(tmp_path: Path) -> None:
    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    token = "w9-bad-init-token"
    bad_inits: tuple[dict[Any, Any], ...] = ({"unknown_guard": {}}, {123: {}})
    for bad_init in bad_inits:
        handler = make_handler(
            html="<html></html>",
            repo_root=tmp_path,
            csrf_token=token,
            runtime_dir=tmp_path / "rt",
            scenario_dir=scen_dir,
            initial_evidence_submissions=bad_init,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = int(server.server_address[1])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            st, raw = _http(port, "GET", "/api/evidence/status")
            assert st == 400
            assert "error" in json.loads(raw)
        finally:
            server.shutdown()
            server.server_close()
