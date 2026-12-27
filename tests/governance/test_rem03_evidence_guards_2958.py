"""Adversarial TEST-01 bypass & positive-oracle suite for REM-03 (#2958).

Covers all 17 findings across B2, B3, and B4:
- FIND-B02B-01: finance/bess_contract_evidence_guard.py
- FIND-B02B-02: finance/mmra_lockup_evidence_guard.py
- FIND-B02B-03: finance/r10_settlement_intake_guard.py
- FIND-B02B-04: finance/aep_qsts_wiring_guard.py
- FIND-B02B-05: finance/trade_finance.py & finance/trade_finance_evidence_guard.py
- FIND-B02C-01: finance/wbs_lifecycle_evidence_guard.py
- FIND-B03A-01: hydro_resource/hydro_producer.py & hydro_resource/contracts.py
- FIND-B03A-02: wind_resource/resource_assurance.py
- FIND-B03A-07: hydro_resource/cashflow_adapter.py & hydro_resource/hydro_producer.py
- FIND-B03B-03: analytics/grid/qsts_engineering_validation_guard.py
- FIND-B03B-19: analytics/grid/feeder_evidence_guard.py
- FIND-B04B-01: analytics/ann_pipeline_execution_guard.py
- FIND-B04B-02: analytics/ann_residual_harness_guard.py
- FIND-B04B-03: analytics/ann_c_evidence_submission_guard.py
- FIND-B04B-04: analytics/cfads_evidence_submission_guard.py & analytics/run_intake_evidence_guards.py
- FIND-B04B-19: analytics/feasibility_sections.py
- FIND-B04B-20: analytics/bankability_readiness.py
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

import analytics.feasibility_sections as fs_mod
from analytics.ann_c_evidence_submission_guard import (
    DEFAULT_NON_RELIANCE_NOTICE as ANN_C_NOTICE,
)
from analytics.ann_c_evidence_submission_guard import (
    GATE_IDS,
    EvidenceSubmissionDecision,
    EvidenceSubmissionGateError,
    evaluate_evidence_submission_gate,
)
from analytics.ann_pipeline_execution_guard import (
    AnnPipelineExecutionGuardError,
    AnnPipelineExecutionReceipt,
    AnnPipelineExecutionRequest,
    AnnProducerExecutionRecord,
    evaluate_ann_pipeline_execution,
)
from analytics.ann_residual_harness_guard import (
    DEFAULT_NON_RELIANCE_NOTICE as HARNESS_NOTICE,
)
from analytics.ann_residual_harness_guard import (
    HARNESS_LOT_IDS,
    ResidualHarnessDecision,
    ResidualHarnessGateError,
    evaluate_residual_harness_gate,
)
from analytics.bankability_readiness import (
    BankabilityReadinessError,
    _summary_digest,
    build_bankability_readiness_summary,
    verify_bankability_readiness_summary,
)
from analytics.cfads_evidence_submission_guard import GATE_ID as CFADS_GATE_ID
from analytics.cfads_evidence_submission_guard import (
    REQUIRED_CFADS_CATEGORIES,
    CfadsEvidenceGuardError,
    CfadsEvidenceGuardReceipt,
    CfadsEvidenceRecord,
    CfadsQualificationRequest,
    evaluate_cfads_evidence_guard,
)
from analytics.feasibility_sections import (
    FeasibilitySectionsError,
    SectionArtifactBinding,
    bind_feasibility_completeness_to_artifacts,
    build_feasibility_report,
    default_feasibility_policy,
    load_feasibility_taxonomy,
)
from analytics.grid.feeder_evidence_guard import (
    CandidateFeederSubmission,
    FeederEvidenceGuardResult,
    FeederEvidenceReference,
    evaluate_feeder_evidence_guard,
)
from analytics.grid.qsts_engineering_validation_guard import (
    QstsEngineeringValidationGuardError,
    QstsEngineeringValidationReceipt,
    QstsEngineeringValidationRequest,
    QstsTelemetrySummary,
    evaluate_qsts_engineering_validation,
)
from analytics.mrm_pma_register import PmaOverrideEntry, build_pma_override_register
from analytics.p01_completion_guard import GATE_ID as P01_GATE_ID
from analytics.p01_completion_guard import (
    REQUIRED_P01_EVIDENCE_KEYS,
    P01CompletionCandidate,
    P01EvidenceRef,
    evaluate_p01_completion_guard,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_intake_evidence_guards import evaluate_step2_evidence_guards
from finance.aep_qsts_wiring_guard import DEFAULT_NON_RELIANCE_NOTICE as WIRING_NOTICE
from finance.aep_qsts_wiring_guard import (
    AepQstsWiringDecision,
    AepQstsWiringGateError,
    evaluate_aep_qsts_wiring_gate,
)
from finance.bess_contract_evidence_guard import (
    REQUIRED_BESS_EVIDENCE_CATEGORIES,
    BessContractEvidenceAssessment,
    BessContractEvidenceSubmission,
    evaluate_bess_contract_evidence,
)
from finance.covenant_replay_verify import CovenantReplayReceipt
from finance.mmra_lockup_evidence_guard import (
    CandidateMmraLockupSubmission,
    MmraLockupEvidenceGuardResult,
    MmraLockupEvidenceReference,
    evaluate_mmra_lockup_evidence_guard,
)
from finance.r10_settlement_intake_guard import MANDATORY_HOLD_GATES as R10_HOLD_GATES
from finance.r10_settlement_intake_guard import (
    REQUIRED_R10_EVIDENCE_KEYS,
    R10EvidenceRef,
    R10SettlementCandidate,
    R10SettlementIntakeGuardError,
    R10SettlementIntakeReceipt,
    evaluate_r10_settlement_intake_guard,
)
from finance.trade_finance import EvidenceKind, Instrument, Terms, evaluate
from finance.trade_finance_evidence_guard import GATE_ID as TF_GATE_ID
from finance.trade_finance_evidence_guard import (
    REQUIRED_QUOTE_CATEGORIES,
    BankQuotationEvidence,
    TradeFinanceCandidateInput,
    TradeFinanceEvidenceGuardError,
    TradeFinanceEvidenceReceipt,
    evaluate_trade_finance_evidence_guard,
)
from finance.wbs_lifecycle_cost_verify import WbsLifecycleCostReceipt
from finance.wbs_lifecycle_evidence_guard import (
    REQUIRED_WBS_COST_CATEGORIES,
    WbsLifecycleEvidenceAssessment,
    WbsLifecycleEvidenceSubmission,
    evaluate_wbs_lifecycle_evidence,
)
from hydro_resource.cashflow_adapter import (
    HydroCashflowExport,
    build_hydro_cashflow_export,
    hydro_export_to_scenario_patch,
)
from hydro_resource.contracts import (
    HydroError,
    HydrologySeriesInput,
    HydroPlantSpec,
    compute_hydro_export_sha256,
)
from hydro_resource.hydro_producer import (
    compute_hydro_assessment,
    verify_hydro_assessment_export,
)
from tests._audit_evidence import use_evidence_repository
from wind_resource.resource_assurance import (
    ConflictingUncertaintyError,
    ResourceEvidenceStatus,
    assert_labelled_fixture_only,
    assess_scenario_resource_assurance,
    build_wake_provenance_summary,
)

_ZERO_64 = "0" * 64
_REAL_64 = hashlib.sha256(b"rem03-non-placeholder-digest-1").hexdigest()
_REAL_64_B = hashlib.sha256(b"rem03-non-placeholder-digest-2").hexdigest()
_REAL_40 = hashlib.sha1(b"rem03-commit-sha-1").hexdigest()  # nosec B324


def test_find_b02b_01_bess_contract_self_cert_and_forged_receipt_refused() -> None:
    """FIND-B02B-01: forged caller DTOs, non-bools, and hand-built receipts fail closed."""
    forged = [
        BessContractEvidenceSubmission(
            category=cat,
            resolution_summary="Forged addendum claim",
            authority_source="Forged CEB",
            path="/nonexistent/ceb.pdf",
            locator="Clause 1",
            sha256=_ZERO_64,
            authenticated=True,
            owner_approved=True,
        )
        for cat in REQUIRED_BESS_EVIDENCE_CATEGORIES
    ]
    res = evaluate_bess_contract_evidence(submissions=forged, enabled=True)
    assert res.bankable is False
    assert res.settlement_qualified is False
    assert res.verified_categories == ()
    assert len(res.owner_questions) == 4

    with pytest.raises(ValueError, match="bool"):
        evaluate_bess_contract_evidence(enabled=1)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="HOLD|carry"):
        BessContractEvidenceAssessment(
            enabled=True,
            profile_id="ceb_2025_addendum2",
            tender_number="TR-1",
            bankable=False,
            settlement_qualified=True,
            independent_r3_approved=False,
            verified_categories=REQUIRED_BESS_EVIDENCE_CATEGORIES,
            missing_categories=(),
            owner_questions=(),
        )
    with pytest.raises(ValueError, match="result_claims_bankable"):
        BessContractEvidenceAssessment(
            enabled=False,
            profile_id="ceb_2025_addendum2",
            tender_number="TR-1",
            bankable=True,
            settlement_qualified=False,
            independent_r3_approved=False,
            verified_categories=(),
            missing_categories=REQUIRED_BESS_EVIDENCE_CATEGORIES,
            owner_questions=(),
        )


def test_find_b02b_02_mmra_lockup_disk_hash_symlink_and_digest_binding(
    tmp_path: Path,
) -> None:
    """FIND-B02B-02: MMRA guard verifies regular file bytes, review binding, and metadata digest."""
    # 1. Nonexistent path + placeholder digest -> held_pending_authenticated_term_sheet.
    forged_ref = MmraLockupEvidenceReference(
        path="/nonexistent/mmra.pdf",
        locator="clause_14",
        sha256="f" * 64,
        run_id="run-mmra",
        evidence_class="authenticated_lender_term_sheet",
        authenticated_by_lender=True,
    )
    base_sub = CandidateMmraLockupSubmission(
        run_id="run-mmra",
        facility_name="Senior-A",
        mmra_target_usd=1_000_000.0,
        mmra_funding_source="cash_at_close",
        soft_lockup_dscr=1.15,
        hard_lockup_dscr=1.25,
        multi_year_cure_years=2,
        enabled=True,
        evidence_refs=(forged_ref,),
    )
    res_forged = evaluate_mmra_lockup_evidence_guard(base_sub)
    assert res_forged.status == "held_pending_authenticated_term_sheet"
    assert res_forged.canonical_finance_eligible is False

    # 2. Symlinked file -> rejected even when SHA-256 matches target bytes.
    real_pdf = tmp_path / "real_mmra.pdf"
    real_pdf.write_bytes(b"real term sheet bytes")
    real_sha = hashlib.sha256(real_pdf.read_bytes()).hexdigest()
    sym_pdf = tmp_path / "sym_mmra.pdf"
    sym_pdf.symlink_to(real_pdf)
    sym_sub = replace(
        base_sub,
        evidence_refs=(replace(forged_ref, path=str(sym_pdf), sha256=real_sha),),
    )
    assert (
        evaluate_mmra_lockup_evidence_guard(sym_sub).canonical_finance_eligible is False
    )

    # 3. Real file without #1400 review record -> held_pending_evidence_review; metadata bound in digest.
    real_ref = replace(forged_ref, path=str(real_pdf), sha256=real_sha)
    sub_a = replace(base_sub, evidence_refs=(real_ref,), mmra_target_usd=1_000_000.0)
    sub_b = replace(base_sub, evidence_refs=(real_ref,), mmra_target_usd=2_000_000.0)
    res_a = evaluate_mmra_lockup_evidence_guard(sub_a)
    res_b = evaluate_mmra_lockup_evidence_guard(sub_b)
    assert res_a.status == "held_pending_evidence_review"
    assert res_a.canonical_finance_eligible is False
    assert res_a.digest_sha256 != res_b.digest_sha256

    # 4. Hand-forged qualified result refused by __post_init__.
    with pytest.raises(ValueError, match="qualified MMRA result requires"):
        MmraLockupEvidenceGuardResult(
            schema_version="dutchbay.mmra_lockup_evidence_guard.v1",
            status="qualified_runtime_mmra_lockup",
            enabled=True,
            run_id="run-mmra",
            bankable=False,
            canonical_finance_eligible=True,
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            owner_questions=(),
            missing_requirements=(),
            verified_evidence_sha256s=(real_sha,),
            digest_sha256=_REAL_64,
        )


def test_find_b02b_03_r10_settlement_self_cert_and_placeholder_replay_refused() -> None:
    """FIND-B02B-03: R10 guard refuses caller-DTO bypass, placeholder replay SHA, and forged receipts."""
    placeholder_replay = CovenantReplayReceipt(
        schema_version="r10-covenant-replay-v1",
        scenario_id="s-r10",
        period_count=5,
        lockup_dscr_threshold=1.15,
        default_dscr_threshold=1.05,
        min_dscr=1.20,
        lockup_period_count=0,
        default_breach_count=0,
        ledger_sha256=_ZERO_64,
        lender_covenant_waiver_granted=False,
        independent_r3_approved=False,
    )
    cand = R10SettlementCandidate(
        enabled=True,
        external_storage_asset_id="bess-01",
        allocated_lkr_operating_income=10.0,
        allocated_lkr_operating_cost=5.0,
        spv_count=2,
        covenant_replay_receipt=placeholder_replay,
    )
    forged_refs = tuple(
        R10EvidenceRef(
            evidence_key=k,  # type: ignore[arg-type]
            evidenced=True,
            path="/nonexistent/r10.json",
            locator="s1",
            sha256=_ZERO_64,
            owner_approved=True,
        )
        for k in REQUIRED_R10_EVIDENCE_KEYS
    )
    with pytest.raises(R10SettlementIntakeGuardError, match="refused"):
        evaluate_r10_settlement_intake_guard(cand, forged_refs)

    with pytest.raises(R10SettlementIntakeGuardError, match="counts R10 evidence"):
        R10SettlementIntakeReceipt(
            schema_version="r10.settlement_intake_guard.v1",
            evidence_count_satisfied=4,
            all_evidence_verified=True,
            bankable=False,
            lender_covenant_waiver_granted=False,
            independent_r3_approved=False,
            owner_questions=(),
            preserved_hold_union=HOLD_UNION,
            preserved_hold_gates=R10_HOLD_GATES,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            guard_sha256=_REAL_64,
        )


def test_find_b02b_04_aep_qsts_wiring_self_cert_and_non_bool_refused() -> None:
    """FIND-B02B-04: AEP/QSTS wiring guard enforces strict bools, real oracle hash, and #1078 binding."""
    with pytest.raises(ValueError, match="must be a bool"):
        evaluate_aep_qsts_wiring_gate(upstream_1075_accepted=1, fail_closed=False)  # type: ignore[arg-type]

    with pytest.raises(AepQstsWiringGateError, match="refused"):
        evaluate_aep_qsts_wiring_gate(
            finance_wiring_mode="wired_with_owner_signoff",
            upstream_1075_accepted=True,
            upstream_1076_accepted=True,
            outcome_references=[
                {
                    "run_id": "r1",
                    "path": "/nonexistent/out.json",
                    "locator": "aep",
                    "sha256": _ZERO_64,
                    "authenticated": True,
                }
            ],
            before_after_oracle_sha256=_ZERO_64,
            owner_signoff_id="sig-1",
            fail_closed=True,
        )

    with pytest.raises(ValueError, match="bound #1078 evidence"):
        AepQstsWiringDecision(
            enabled=True,
            status="EVIDENCE_ADMITTED_HOLD_ACTIVE",
            bankable=False,
            finance_wiring_mode="wired_with_owner_signoff",
            finance_wired=True,
            upstream_1075_accepted=True,
            upstream_1076_accepted=True,
            before_after_oracle_sha256=_REAL_64,
            owner_signoff_id="sig-1",
            outcome_references=(),
            owner_questions=(),
            hold_union=HOLD_UNION,
            non_reliance_notice=WIRING_NOTICE,
        )


def test_find_b02b_05_trade_finance_requires_bound_evidence_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """FIND-B02B-05: Terms(eligibility_verified=True) refuses arbitrary strings without bound receipt."""
    base_terms = Terms(
        Instrument.CONFIRMED_LC,
        10_000_000,
        90,
        90,
        180,
        185,
        100,
        10,
        0.5,
        1.5,
        0.2,
        5_000,
        0,
        300,
        310,
        315,
    )
    with pytest.raises(ValueError, match="TradeFinanceEvidenceReceipt"):
        replace(
            base_terms,
            eligibility_verified=True,
            evidence_ref="any-non-empty-string",
            evidence_kind=EvidenceKind.EXTERNAL_BANK_AUTHENTICATED,
        )

    with pytest.raises(TradeFinanceEvidenceGuardError, match="counts trade-finance"):
        TradeFinanceEvidenceReceipt(
            schema_version="trade-finance.evidence-guard.v1",
            satisfied_categories=3,
            all_quotations_verified=True,
            bankable=False,
            independent_r3_approved=False,
            owner_questions=(),
            hold_union=HOLD_UNION,
            guard_sha256=_REAL_64,
        )

    repo = use_evidence_repository(monkeypatch, tmp_path)
    quotes = []
    for cat in REQUIRED_QUOTE_CATEGORIES:
        p, s = repo.add_record(
            gate=TF_GATE_ID,
            evidence_key=cat,
            claims={"category": cat, "institution_name": "Bank X", "locator": "p.1"},
        )
        quotes.append(
            BankQuotationEvidence(
                category=cat,  # type: ignore[arg-type]
                institution_name="Bank X",
                path=p,
                locator="p.1",
                sha256=s,
                authenticated=True,
                owner_approved=True,
            )
        )
    receipt = evaluate_trade_finance_evidence_guard(
        TradeFinanceCandidateInput(
            confirming_bank_name="Bank X",
            lc_tenor_days=180,
            lc_confirmation_fee_bps=150.0,
            procurement_security_pct=10.0,
            synthetic_only=False,
        ),
        tuple(quotes),
    )
    # Mismatched evidence_ref vs receipt.guard_sha256 fails closed.
    with pytest.raises(ValueError, match="TradeFinanceEvidenceReceipt"):
        replace(
            base_terms,
            eligibility_verified=True,
            evidence_ref="wrong-digest",
            evidence_kind=EvidenceKind.EXTERNAL_BANK_AUTHENTICATED,
            verification_receipt=receipt,
        )
    verified_terms = replace(
        base_terms,
        eligibility_verified=True,
        evidence_ref=receipt.guard_sha256,
        evidence_kind=EvidenceKind.EXTERNAL_BANK_AUTHENTICATED,
        verification_receipt=receipt,
    )
    assert evaluate(verified_terms, require_verified=True).eligibility_verified is True


def test_find_b02c_01_wbs_lifecycle_preserves_hold_union_and_rejects_self_cert() -> (
    None
):
    """FIND-B02C-01: WBS guard refuses caller-DTO bypass and keeps bankable=False under HOLD_UNION."""
    fake_receipt = WbsLifecycleCostReceipt(
        schema_version="ann-c-wbs-lifecycle-v1",
        price_basis_id="BW-2026",
        price_vintage_date="2026-12-01",
        fx_lkr_per_usd=Decimal("300.0"),
        line_count=4,
        capex_usd=10.0,
        opex_annual_usd=1.0,
        replacement_usd=1.0,
        decommissioning_usd=1.0,
        lifecycle_total_usd=13.0,
        capex_residual_usd=0.0,
        ledger_sha256=_ZERO_64,
    )
    forged_subs = [
        WbsLifecycleEvidenceSubmission(
            category=cat,
            evidence_id=f"EV-{cat}",
            vendor_or_source="Forged EPC",
            path="/nonexistent/wbs.pdf",
            locator="p.1",
            sha256=_ZERO_64,
            authenticated=True,
            owner_approved=True,
        )
        for cat in REQUIRED_WBS_COST_CATEGORIES
    ]
    res = evaluate_wbs_lifecycle_evidence(
        forged_subs, receipt=fake_receipt, enabled=True
    )
    assert res.bankable is False
    assert res.bankable_cost_certified is False
    assert res.verified_categories == ()

    with pytest.raises(ValueError, match="result_claims_bankable"):
        WbsLifecycleEvidenceAssessment(
            enabled=False,
            price_basis_id=None,
            ledger_sha256=None,
            bankable=True,
            bankable_cost_certified=False,
            independent_r3_approved=False,
            verified_categories=(),
            missing_categories=REQUIRED_WBS_COST_CATEGORIES,
            owner_questions=(),
        )


def test_find_b03a_01_and_07_hydro_gauge_verification_adapter_hash_and_month0_storage(
    tmp_path: Path,
) -> None:
    """FIND-B03A-01 & FIND-B03A-07: hydro gauge IO verification, adapter SHA recompute, month-0 storage."""
    ror = HydroPlantSpec(
        gross_head_m=80.0,
        penstock_head_loss_pct=4.0,
        design_flow_m3s=8.0,
        min_turbine_flow_m3s=1.5,
        ecological_residual_flow_m3s=0.5,
        rated_capacity_mw=5.0,
        turbine_efficiency_pct=90.0,
        generator_efficiency_pct=96.0,
        transformer_availability_pct=98.0,
        scheme_type="run_of_river",
    )
    # 1. Nonexistent authenticated_gauge file fails closed.
    bad_gauge = HydrologySeriesInput(
        series_mode="monthly_flow_m3s",
        monthly_inflow_m3s=(5.0,) * 12,
        source_locator=str(tmp_path / "missing_gauge.csv"),
        hydrology_sha256=_REAL_64,
        data_mode="authenticated_gauge",
    )
    with pytest.raises(HydroError):
        compute_hydro_assessment(ror, bad_gauge, allow_authenticated_gauge=True)

    # 2. Symlinked gauge file fails closed; mismatched SHA-256 fails closed.
    real_csv = tmp_path / "gauge.csv"
    real_csv.write_bytes(b"m,q\n1,5.0\n")
    real_sha = hashlib.sha256(real_csv.read_bytes()).hexdigest()
    sym_csv = tmp_path / "sym_gauge.csv"
    sym_csv.symlink_to(real_csv)
    with pytest.raises(HydroError):
        compute_hydro_assessment(
            ror,
            bad_gauge.model_copy(
                update={"source_locator": str(sym_csv), "hydrology_sha256": real_sha}
            ),
            allow_authenticated_gauge=True,
        )
    with pytest.raises(HydroError, match="mismatch"):
        compute_hydro_assessment(
            ror,
            bad_gauge.model_copy(
                update={"source_locator": str(real_csv), "hydrology_sha256": _REAL_64_B}
            ),
            allow_authenticated_gauge=True,
        )

    # 3. Verified gauge file keeps bankable=False under active HOLD_UNION.
    auth_exp = compute_hydro_assessment(
        ror,
        bad_gauge.model_copy(
            update={"source_locator": str(real_csv), "hydrology_sha256": real_sha}
        ),
        allow_authenticated_gauge=True,
    )
    assert auth_exp.bankable is False

    # 4. cashflow_adapter recomputes upstream export_sha256 & seals cashflow_export_sha256.
    tampered_upstream = auth_exp.model_dump(mode="json")
    tampered_upstream["net_aep_p50_gwh"] += 1.0
    tampered_upstream["capacity_factor_p50_decimal"] = (
        tampered_upstream["net_aep_p50_gwh"] * 1000.0 / (5.0 * 8760.0)
    )
    tampered_upstream["capacity_factor_p50_pct"] = (
        tampered_upstream["capacity_factor_p50_decimal"] * 100.0
    )
    with pytest.raises(ValueError, match="export_sha256 mismatch"):
        build_hydro_cashflow_export(tampered_upstream)

    cf_exp = build_hydro_cashflow_export(auth_exp.model_dump(mode="json"))
    tampered_cf = dict(cf_exp)
    tampered_cf["net_aep_p50_gwh"] += 0.5
    tampered_cf["capacity_factor_p50_decimal"] = (
        tampered_cf["net_aep_p50_gwh"] * 1000.0 / (5.0 * 8760.0)
    )
    with pytest.raises((ValidationError, ValueError)):
        HydroCashflowExport.model_validate(tampered_cf)
    with pytest.raises(ValueError):
        hydro_export_to_scenario_patch({}, tampered_cf, adapter_mode="overwrite")

    # 5. Month-0 (month == 1) pondage end_storage_m3 tamper caught against initial_pondage_storage_m3.
    pond = HydroPlantSpec(
        gross_head_m=80.0,
        penstock_head_loss_pct=4.0,
        design_flow_m3s=8.0,
        min_turbine_flow_m3s=2.0,
        ecological_residual_flow_m3s=0.5,
        rated_capacity_mw=5.0,
        turbine_efficiency_pct=90.0,
        generator_efficiency_pct=96.0,
        transformer_availability_pct=98.0,
        scheme_type="pondage",
        pondage_active_storage_m3=10_000_000.0,
        initial_pondage_storage_m3=4_000_000.0,
    )
    pond_exp = compute_hydro_assessment(
        pond,
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(5.0,) * 12,
            source_locator="synthetic://pond-m0",
            hydrology_sha256=_REAL_64,
            data_mode="synthetic_screening",
        ),
    )
    raw_pond = json.loads(json.dumps(pond_exp.model_dump(mode="json")))
    # Shift ALL 12 months' end_storage_m3 by +500,000 m3 so month 1..11 deltas match,
    # isolating month-0 telescoping conservation against initial_pondage_storage_m3!
    for row in raw_pond["monthly_results"]:
        row["end_storage_m3"] += 500_000.0
    raw_pond["export_sha256"] = compute_hydro_export_sha256(raw_pond)
    with pytest.raises(HydroError, match="month 1"):
        verify_hydro_assessment_export(raw_pond)


def test_find_b03a_02_wind_resource_assurance_self_cert_wake_and_conflict() -> None:
    """FIND-B03A-02: wind resource guard refuses caller-only list, nonexistent wake file, and conflicts."""
    with pytest.raises(ValueError, match="evidence_references"):
        assert_labelled_fixture_only(
            {
                "site": "DutchBay",
                "evidence_status": ResourceEvidenceStatus.CERTIFIED_BANKABLE,
                "satisfied_evidence_requests": ["EV-REQ-01", "EV-REQ-02", "EV-REQ-03"],
            }
        )

    missing_wake = build_wake_provenance_summary(
        {"wake_basis": {"study_output": "docs/wind/does_not_exist_9999.json"}}
    )
    assert missing_wake["wake_basis_declared"] is False

    conflict_cfg = {
        "generation": {"technologies": {"wind": {"type": "wind"}}},
        "wind_resource": {
            "data_confidence": "provisional",
            "data_source": "mast",
            "uncertainty_pct": 14.0,
        },
        "storage_options": {"uncertainty": {"wind_yield_sigma": 0.09}},
    }
    with pytest.raises(ConflictingUncertaintyError):
        assess_scenario_resource_assurance(conflict_cfg)


def test_find_b03b_03_qsts_validation_recomputes_energy_balance_and_binds_digest() -> (
    None
):
    """FIND-B03B-03: QSTS guard rejects float steps, false residual, unbound DTOs, and binds telemetry."""
    with pytest.raises(QstsEngineeringValidationGuardError, match="int"):
        QstsTelemetrySummary(
            attempted_steps=8760.0,  # type: ignore[arg-type]
            converged_steps=8760,
            non_converged_steps=0,
            gross_mwh=100.0,
            delivered_mwh=100.0,
            self_curtailed_mwh=0.0,
            deemed_paid_mwh=0.0,
            energy_balance_residual_mwh=0.0,
        )

    # Declared residual=0.0 while gross(100) != delivered(50) + curtailed(0) + deemed(0) fails loud.
    with pytest.raises(QstsEngineeringValidationGuardError, match="recomputed"):
        QstsTelemetrySummary(
            attempted_steps=8760,
            converged_steps=8760,
            non_converged_steps=0,
            gross_mwh=100.0,
            delivered_mwh=50.0,
            self_curtailed_mwh=0.0,
            deemed_paid_mwh=0.0,
            energy_balance_residual_mwh=0.0,
        )

    tel_a = QstsTelemetrySummary(
        attempted_steps=8760,
        converged_steps=8760,
        non_converged_steps=0,
        gross_mwh=100.0,
        delivered_mwh=95.0,
        self_curtailed_mwh=3.0,
        deemed_paid_mwh=2.0,
        energy_balance_residual_mwh=0.0,
    )
    tel_b = replace(tel_a, gross_mwh=200.0, delivered_mwh=195.0)
    req = QstsEngineeringValidationRequest(
        evidence_manifest_sha256=_REAL_64,
        code_sha=_REAL_40,
        model_classification="utility_observed_model",
        enabled=True,
        engineer_reviewer_id="rev-a",
        engineering_review_attested=True,
        owner_approved=True,
    )
    rec_a = evaluate_qsts_engineering_validation(req, tel_a)
    rec_b = evaluate_qsts_engineering_validation(req, tel_b)
    assert rec_a.telemetry_verified is False
    assert rec_a.engineering_validated is False
    assert rec_a.receipt_sha256 != rec_b.receipt_sha256

    with pytest.raises(QstsEngineeringValidationGuardError, match="bound #1076"):
        QstsEngineeringValidationReceipt(
            schema_version="grid.qsts-engineering-validation.v1",
            enabled=True,
            model_classification="utility_observed_model",
            telemetry_verified=True,
            engineering_validated=True,
            bankable=False,
            independent_r3_approved=False,
            owner_questions=(),
            hold_union=HOLD_UNION,
            receipt_sha256=_REAL_64,
        )


def test_find_b03b_19_feeder_digest_binds_submission_metadata_and_ref_locators(
    tmp_path: Path,
) -> None:
    """FIND-B03B-19: feeder digest_sha256 changes on any metadata or ref locator/path mutation."""
    dss = tmp_path / "Master.dss"
    dss.write_bytes(b"New Circuit.ceb_feeder")
    sha = hashlib.sha256(dss.read_bytes()).hexdigest()

    ref_1 = FeederEvidenceReference(
        path=str(dss),
        locator="feeder/Master.dss#L1",
        sha256=sha,
        run_id="run-f1",
        evidence_class="authenticated_utility_feeder",
        authenticated_by_utility=True,
    )
    ref_2 = replace(ref_1, locator="feeder/Master.dss#L99")
    sub_base = CandidateFeederSubmission(
        run_id="run-f1",
        candidate_utility="CEB",
        poc_bus_or_feeder="BUS-132",
        export_cap_mw=100.0,
        qsts_timestep_hours=1.0,
        bess_pcs_mw=25.0,
        enabled=True,
        evidence_refs=(ref_1,),
    )
    d_base = evaluate_feeder_evidence_guard(sub_base).digest_sha256
    d_cap = evaluate_feeder_evidence_guard(
        replace(sub_base, export_cap_mw=120.0)
    ).digest_sha256
    d_loc = evaluate_feeder_evidence_guard(
        replace(sub_base, evidence_refs=(ref_2,))
    ).digest_sha256
    assert len({d_base, d_cap, d_loc}) == 3

    with pytest.raises(ValueError, match="canonical_finance_eligible"):
        FeederEvidenceGuardResult(
            schema_version="dutchbay.feeder_evidence_guard.v1",
            status="held_pending_evidence_review",
            enabled=True,
            run_id="run-f1",
            bankable=False,
            canonical_finance_eligible=True,
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            owner_questions=(),
            missing_requirements=(),
            verified_evidence_sha256s=(sha,),
            digest_sha256=_REAL_64,
        )


def test_find_b04b_01_02_03_ann_guards_refuse_self_cert_and_forged_receipts() -> None:
    """FIND-B04B-01, 02, 03: ANN pipeline, residual harness, and ANN-C guards fail closed."""
    # B04B-01: placeholder digest in non-synthetic request & forged receipt refused.
    with pytest.raises(AnnPipelineExecutionGuardError, match="placeholder"):
        AnnPipelineExecutionRequest(
            scenario_id="s1",
            engine_sha256=_ZERO_64,
            resolved_config_sha256=_REAL_64,
            a01_register_sha256=_REAL_64_B,
            enabled=True,
            synthetic_only=False,
        )
    req = AnnPipelineExecutionRequest(
        scenario_id="s1",
        engine_sha256=_REAL_64,
        resolved_config_sha256=_REAL_64_B,
        a01_register_sha256=_REAL_64,
        enabled=True,
        synthetic_only=False,
    )
    rec = AnnProducerExecutionRecord(
        package_id="ANN-C-A01",
        status="EXECUTED",
        source_path="/nonexistent/a01.json",
        source_sha256=_REAL_64,
        output_sha256=_REAL_64_B,
        owner_approved=True,
    )
    with pytest.raises(AnnPipelineExecutionGuardError, match="refused"):
        evaluate_ann_pipeline_execution(req, (rec,), runtime_evidence_verified=True)
    with pytest.raises(AnnPipelineExecutionGuardError, match="bound evidence"):
        AnnPipelineExecutionReceipt(
            schema_version="ann.pipeline-execution-guard.v1",
            scenario_id="s1",
            enabled=True,
            baseline_preserved=False,
            executed_count=1,
            total_packages=1,
            effective_admitted=True,
            bankable=False,
            independent_r3_approved=False,
            owner_questions=(),
            hold_union=HOLD_UNION,
            receipt_sha256=_REAL_64,
        )

    # B04B-02: residual harness caller-DTO bypass & forged execution_credit_granted refused.
    forged_lots = [
        {
            "lot_id": lot,
            "harness_name": "forged",
            "path": "/nonexistent/lot.py",
            "locator": "L1",
            "sha256": _ZERO_64,
            "execution_kind": "live_execution",
            "authenticated": True,
        }
        for lot in HARNESS_LOT_IDS
    ]
    with pytest.raises(ResidualHarnessGateError, match="refused"):
        evaluate_residual_harness_gate(
            candidate_references=forged_lots,
            authenticated_lots=HARNESS_LOT_IDS,
            fail_closed=True,
        )
    advisory_harness = evaluate_residual_harness_gate(
        candidate_references=forged_lots,
        authenticated_lots=HARNESS_LOT_IDS,
        fail_closed=False,
    )
    assert advisory_harness.status == "HELD_UNAUTHENTICATED"
    assert advisory_harness.execution_credit_granted is False
    assert advisory_harness.authenticated_lots == ()
    with pytest.raises(ResidualHarnessGateError, match="bound_evidence"):
        ResidualHarnessDecision(
            enabled=True,
            status="EVIDENCE_ADMITTED_HOLD_ACTIVE",
            bankable=False,
            execution_credit_granted=True,
            custody_deletion_authorized=False,
            required_lots=HARNESS_LOT_IDS,
            authenticated_lots=HARNESS_LOT_IDS,
            missing_lots=(),
            candidate_references=(),
            owner_questions=(),
            hold_union=HOLD_UNION,
            non_reliance_notice=HARNESS_NOTICE,
        )

    # B04B-03: ANN-C RT-02..RT-06 caller-DTO bypass & forged decision refused.
    forged_rt = [
        {
            "gate_id": gid,
            "path": "/nonexistent/rt.pdf",
            "locator": "p1",
            "sha256": _ZERO_64,
            "authenticated": True,
        }
        for gid in GATE_IDS
    ]
    with pytest.raises(EvidenceSubmissionGateError, match="refused"):
        evaluate_evidence_submission_gate(
            candidate_references=forged_rt,
            authenticated_gates=GATE_IDS,
            fail_closed=True,
        )
    with pytest.raises(EvidenceSubmissionGateError, match="bound_evidence"):
        EvidenceSubmissionDecision(
            enabled=True,
            status="EVIDENCE_ADMITTED_HOLD_ACTIVE",
            bankable=False,
            required_gates=GATE_IDS,
            authenticated_gates=GATE_IDS,
            missing_gates=(),
            candidate_references=(),
            owner_questions=(),
            hold_union=HOLD_UNION,
            non_reliance_notice=ANN_C_NOTICE,
        )


def test_find_b04b_04_cfads_synthetic_and_step2_registered_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """FIND-B04B-04: synthetic CFADS never verifies caller flags; registered #1991 verifies in Step 2."""
    forged_cfads = tuple(
        CfadsEvidenceRecord(
            category=cat,  # type: ignore[arg-type]
            source_locator=f"/nonexistent/{cat}.pdf",
            evidence_sha256=_ZERO_64,
            verified=True,
            owner_approved=True,
        )
        for cat in REQUIRED_CFADS_CATEGORIES
    )
    synth_rec = evaluate_cfads_evidence_guard(
        CfadsQualificationRequest(
            scenario_id="s-cfads", enabled=True, synthetic_only=True
        ),
        forged_cfads,
        runtime_evidence_verified=True,
    )
    assert synth_rec.satisfied_categories == 0
    assert synth_rec.all_categories_verified is False
    assert len(synth_rec.owner_questions) == 4

    with pytest.raises(CfadsEvidenceGuardError, match="bound_evidence"):
        CfadsEvidenceGuardReceipt(
            schema_version="cfads.evidence-guard.v1",
            scenario_id="s-cfads",
            enabled=True,
            satisfied_categories=4,
            all_categories_verified=True,
            bankable=False,
            independent_r3_approved=False,
            owner_questions=(),
            hold_union=HOLD_UNION,
            guard_sha256=_REAL_64,
        )

    repo = use_evidence_repository(monkeypatch, tmp_path)
    ev_payload = []
    for cat in REQUIRED_CFADS_CATEGORIES:
        p, s = repo.add_record(
            gate=CFADS_GATE_ID,
            evidence_key=cat,
            claims={"category": cat, "scenario_id": "step2-cfads"},
        )
        ev_payload.append(
            {
                "category": cat,
                "source_locator": p,
                "evidence_sha256": s,
                "verified": True,
                "owner_approved": True,
            }
        )
    step2 = evaluate_step2_evidence_guards(
        {
            "cfads_evidence_submission": {
                "request": {
                    "scenario_id": "step2-cfads",
                    "enabled": True,
                    "synthetic_only": False,
                },
                "evidence": ev_payload,
                "runtime_evidence_verified": True,
            }
        }
    )
    cfads_row = next(
        g for g in step2.guards if g["guard_id"] == "cfads_evidence_submission"
    )
    assert cfads_row["status"] == "submitted"
    assert cfads_row["verification_tier"] == "independently_file_verified"


def test_find_b04b_19_feasibility_metadata_only_and_strict_bool_str(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """FIND-B04B-19: metadata-only mode cannot set is_complete_bound=True; non-bool/non-str rejected."""
    names = load_feasibility_taxonomy().section_names
    # 1. Forged placeholder artifact_sha256='0'*64 fails closed with invalid_digest.
    placeholder_bindings = [
        SectionArtifactBinding(
            section=name,
            status="complete",
            artifact_id="summary.json",
            artifact_sha256=_ZERO_64,
            run_id="r-2958",
            config_sha256=_REAL_64,
            has_substantive_evidence=True,
        )
        for name in names
    ]
    with pytest.raises(FeasibilitySectionsError, match="invalid_digest"):
        bind_feasibility_completeness_to_artifacts(
            run_id="r-2958",
            config_sha256=_REAL_64,
            bindings=placeholder_bindings,
            hold_active=False,
            artifact_bytes=None,
            enforce=True,
        )

    # 2. Even with a real digest and hold_active=False, artifact_bytes=None cannot set is_complete_bound.
    real_bindings = [
        b.model_copy(update={"artifact_sha256": _REAL_64_B})
        for b in placeholder_bindings
    ]
    meta_res = bind_feasibility_completeness_to_artifacts(
        run_id="r-2958",
        config_sha256=_REAL_64,
        bindings=real_bindings,
        hold_active=False,
        artifact_bytes=None,
        enforce=True,
    )
    assert meta_res.is_clean is True
    assert meta_res.artifact_bytes_verified is False
    assert meta_res.is_complete_bound is False

    # 3. build_feasibility_report rejects non-str status values (bool / int) as unknown_status.
    rep = build_feasibility_report(
        {
            "feasibility_sections": {
                "sections": {
                    names[0]: {"status": 123},
                    names[1]: {"status": True},
                }
            }
        }
    )
    assert len(rep.findings) == 2
    assert all(f.kind == "unknown_status" for f in rep.findings)

    # 4. default_feasibility_policy rejects non-bool enforce / require_complete in defaults YAML.
    bad_defaults = tmp_path / "bad_defaults.yaml"
    bad_defaults.write_text(
        yaml.safe_dump(
            {
                "defaults": {
                    "feasibility_sections": {
                        "enforce": "yes",
                        "require_complete": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    default_feasibility_policy.cache_clear()
    try:
        with monkeypatch.context() as mp:
            mp.setattr(fs_mod, "_DEFAULTS_PATH", bad_defaults)
            with pytest.raises(ValueError, match="must be a boolean"):
                default_feasibility_policy()
    finally:
        default_feasibility_policy.cache_clear()


def test_find_b04b_20_readiness_summary_refuses_unregistered_claims_and_replays_receipts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """FIND-B04B-20: re-hashed summary claiming satisfied P01/CAMP/P02 without #2679 records fails."""
    base = build_bankability_readiness_summary()
    raw = copy.deepcopy(base.model_dump(mode="json"))

    # Forged P01 completion with recomputed open_blocking_gate_count and summary_sha256 -> refused!
    forged_p01 = copy.deepcopy(raw)
    forged_p01["p01_state"]["status"] = "complete"
    forged_p01["p01_state"]["evidence_satisfied"] = 4
    forged_p01["p01_state"]["open_question_count"] = 0
    forged_p01["open_blocking_gate_count"] = raw["open_blocking_gate_count"] - 1
    forged_p01["summary_sha256"] = _summary_digest(forged_p01)
    with pytest.raises(BankabilityReadinessError, match="audit_evidence_admissions"):
        verify_bankability_readiness_summary(forged_p01)

    # Forged CAMP completion with recomputed summary_sha256 -> refused!
    forged_camp = copy.deepcopy(raw)
    forged_camp["camp_clean_room_state"]["status"] = "complete"
    forged_camp["camp_clean_room_state"]["evidence_satisfied"] = 4
    forged_camp["camp_clean_room_state"]["open_question_count"] = 0
    forged_camp["open_blocking_gate_count"] = raw["open_blocking_gate_count"] - 1
    forged_camp["summary_sha256"] = _summary_digest(forged_camp)
    with pytest.raises(BankabilityReadinessError, match="audit_evidence_admissions"):
        verify_bankability_readiness_summary(forged_camp)

    # Genuine registered P01 + PMA summary passes both default verification and full receipt replay,
    # and fails closed if require_upstream_evidence_replay=True omits required upstream objects.
    repo = use_evidence_repository(monkeypatch, tmp_path)
    p01_cand = P01CompletionCandidate(
        enabled=True,
        clean_room_recovery_sha256=_REAL_64,
        manifest_attestation_sha256=_REAL_64_B,
        reviewed_commit_sha=_REAL_40,
        reviewer_identity="Independent Reviewer A",
        independence_statement="No authorship conflict; #1110 and v15.6.1 remain in force.",
        decision_timestamp="2026-12-27T00:00:00Z",
        review_scope="P01 gate replay test",
        immutable_inputs_resolved=True,
        population_complete=True,
    )
    p01_refs = []
    for idx, key in enumerate(REQUIRED_P01_EVIDENCE_KEYS, start=1):
        loc = f"sec-{idx}"
        claims: dict[str, str | int] = {
            "locator": loc,
            "reviewed_commit_sha": _REAL_40,
        }
        if key == "p01_clean_room_recovery_execution":
            claims["clean_room_recovery_sha256"] = _REAL_64
        elif key == "p01_manifest_attestation":
            claims["manifest_attestation_sha256"] = _REAL_64_B
        elif key == "p01_independent_reviewer_attestation":
            claims["reviewer_identity"] = p01_cand.reviewer_identity
            claims["independence_statement"] = p01_cand.independence_statement
            claims["decision_timestamp"] = p01_cand.decision_timestamp
            claims["review_scope"] = p01_cand.review_scope
        else:
            claims["immutable_inputs_resolved"] = True
            claims["population_complete"] = True
        p, s = repo.add_record(gate=P01_GATE_ID, evidence_key=key, claims=claims)
        p01_refs.append(
            P01EvidenceRef(
                evidence_key=key,  # type: ignore[arg-type]
                evidenced=True,
                path=p,
                locator=loc,
                sha256=s,
                owner_approved=True,
            )
        )
    p01_rec = evaluate_p01_completion_guard(p01_cand, tuple(p01_refs))
    pma_reg = build_pma_override_register(
        as_of_date=date(2026, 12, 27),
        entries=[
            PmaOverrideEntry(
                pma_id="PMA-REM03-01",
                model_component="debt_sizing",
                risk_class="R3",
                sr_26_2_tier="tier_1_high",
                ss1_23_tier="tier_1_material",
                rationale="Synthetic replay check",
                owner="owner_a",
                effective_date=date(2026, 12, 1),
                expiry_date=date(2027, 3, 1),
                challenge_status="independently_challenged",
                challenger_id="challenger_b",
                quantitative_impact_note="Zero KPI shift",
            )
        ],
    )
    bound_summary = build_bankability_readiness_summary(
        p01_receipt=p01_rec, pma_register=pma_reg
    )
    assert verify_bankability_readiness_summary(bound_summary) == bound_summary
    with pytest.raises(BankabilityReadinessError, match="requires p01_receipt"):
        verify_bankability_readiness_summary(
            bound_summary, require_upstream_evidence_replay=True
        )
    assert (
        verify_bankability_readiness_summary(
            bound_summary,
            p01_receipt=p01_rec,
            pma_register=pma_reg,
            require_upstream_evidence_replay=True,
        )
        == bound_summary
    )
