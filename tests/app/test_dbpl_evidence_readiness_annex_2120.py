"""Focused acceptance and fail-closed tests for #2120 DBPL evidence-readiness annex."""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

import pymupdf
import pytest
import yaml
from omegaconf import OmegaConf

import analytics.evaluation_v14 as eval_v14
import analytics.pipeline_v14_enhanced as pipe_v14
import app.services.pipeline_service as pipe_svc
import run_full_pipeline_v14
from analytics.emit_selection import validate_emitter_config_placement
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.feasibility_report_contract.package import FeasibilityReportPackage
from analytics.feasibility_report_contract.records import (
    ActorRecord,
    ActorRegister,
    ArtifactDisclosureBinding,
    ArtifactManifest,
    ArtifactRecord,
    AssumptionRegister,
    CapabilityRegistry,
    ClaimRecord,
    ClaimRegister,
    DecisionRecord,
    DecisionRegister,
    DeferredCapability,
    DegradedCapability,
    DerivationRegister,
    Digest,
    DistributionControl,
    DistributionRegister,
    ErrorRecord,
    ErrorRegister,
    EvidenceRecord,
    EvidenceRegister,
    InputRecord,
    InputRegister,
    JudgementRegister,
    JurisdictionSubjectBinding,
    LimitationRecord,
    LimitationRegister,
    MissingDependencyCapability,
    MissingInputCapability,
    NotApplicableCapability,
    OutputRegister,
    PackageRelease,
    PackBinding,
    PackEvidenceMinimum,
    PackRegistry,
    ReconciliationRecord,
    ReconciliationRegister,
    ReportIdentity,
    ReportSubjectBinding,
    ResponsibilityRegister,
    ReviewFindingRecord,
    ReviewFindingRegister,
    ReviewRecord,
    ReviewRegister,
    RunManifest,
    ScopeDeclaration,
    SectionRecord,
    SourceLocator,
    SourceRecord,
    SourceRegister,
    ValidationRecord,
    ValidationRegister,
)
from analytics.feasibility_report_contract.vocabulary import (
    FEASIBILITY_REPORT_CONTRACT_VERSION,
    AchievedGrade,
    ActorKind,
    Applicability,
    ArtifactFormat,
    AssessmentGrade,
    AuthenticityStatus,
    ConfidentialityClass,
    DecisionKind,
    DecisionOutcome,
    DisclosureAction,
    EvidenceStatus,
    FindingStatus,
    GovernedSubjectKind,
    IndependenceStatus,
    InputKind,
    InputResolutionStatus,
    Materiality,
    PackageReleaseStatus,
    PackKind,
    PackStatus,
    ProductionStatus,
    ReconciliationFamily,
    ReconciliationStatus,
    ReviewStatus,
    SectionAchievedGrade,
    SectionReleaseStatus,
    SourceClass,
    ValidationStatus,
)
from analytics.feasibility_sections import (
    SectionArtifactBinding,
    bind_feasibility_completeness_to_artifacts,
    load_feasibility_taxonomy,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_modes import RunMode
from analytics.scenario_loader import load_scenario_config
from app.reports.assembly_provenance import (
    AssemblyProvenance,
    RunIdentity,
    build_assembly_provenance,
    config_sha256,
    sha256_bytes,
)
from app.reports.dbpl import render_dbpl_pdf
from app.reports.dbpl_evidence_readiness import (
    ANNEX_HEADING,
    DbplEvidenceReadinessAnnex,
    DbplEvidenceReadinessError,
    DbplEvidenceReadinessInput,
    DbplEvidenceReadinessSettings,
    DeclaredConditionPrecedentGap,
    DeclaredDistributionControl,
    DeclaredEvidenceGap,
    DeclaredHoldAndGradeState,
    DeclaredReviewState,
    DeclaredSourceReference,
    DeferredSectionDisposition,
    SectionReviewEntry,
    build_dbpl_evidence_readiness_annex,
    dbpl_settings_from_config,
    settings_from_config,
)
from app.reports.lender_report_emit import (
    dbpl_furniture_for,
    emit_lender_report_from_pipeline,
    to_dbpl_print_html,
)
from app.reports.renderer import render_report_html
from app.reports.report_orchestration import (
    ReportSensitivityBundle,
    ReportSensitivityMethodMetadata,
    build_report_context_from_case,
    report_case_from_pipeline_result,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_GENERATED_AT = "2026-12-06T00:00:00+00:00"
_CASE_ID = "synthetic_case_2120"
_RUN_ID = "run-synthetic-2120-001"
_SECRET_TOKENS = (
    "RESTRICTED_LOCATOR_SECRET_2120_ALPHA",
    "RESTRICTED_TITLE_SECRET_2120_ALPHA",
    "RESTRICTED_NOTE_SECRET_2120_ALPHA",
    "NONPUBLIC_LOCATOR_SECRET_2120_BETA",
    "NONPUBLIC_TITLE_SECRET_2120_BETA",
    "REFONLY_LOCATOR_SECRET_2120_GAMMA",
)


def _synthetic_scenario_dict() -> dict[str, Any]:
    return {
        "project": {
            "jurisdiction": "Sri Lanka",
            "capacity_mw": 50.0,
            "capacity_factor_pct": 40.0,
            "degradation_pct": 0.5,
            "grid_loss_pct": 2.0,
            "life_years": 20,
        },
        "tariff": {"lkr_per_kwh": 45.0},
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.03},
        "opex": {"usd_per_year": 5_000_000.0},
        "capex": {"usd_total": 60_000_000.0},
        "tax": {
            "corporate_tax_rate": 0.24,
            "depreciation_method": "straight_line",
            "depreciation_start_year": 1,
            "depreciation_years": 20,
            "enhanced_allowance_applies": False,
            "enhanced_capital_allowance_multiple": 1.0,
            "loss_carryforward_years": 25,
            "tax_holiday_start_year": 1,
            "tax_holiday_years": 5,
            "wht_on_interest_to_nonresidents": 0.0,
            "wht_on_interest_enabled": False,
            "wht_gross_up": False,
            "pack_overrides": {
                "corporate_tax_rate": "synthetic_fixture: unit-test scenario (#2120)",
                "loss_carryforward_years": "synthetic_fixture: unit-test scenario (#2120)",
                "wht_on_interest_to_nonresidents": "synthetic_fixture: unit-test scenario (#2120)",
            },
        },
        "risk": {"haircut_pct": 10.0},
        "Financing_Terms": {
            "debt_ratio": 0.70,
            "tenor_years": 15,
            "construction_periods": 2,
            "construction_schedule": [50.0, 50.0],
            "debt_drawdown_pct": [0.6, 0.4],
            "interest_only_years": 0,
            "amortization_style": "annuity",
            "target_dscr": 1.25,
            "mix": {"lkr_max": 0.0, "dfi_max": 0.0, "usd_commercial_min": 1.0},
            "rates": {"usd_nominal": 0.08},
            "reserves": {"dsra_months": 6},
        },
        "constraints": {"max_balloon_pct": 0.10, "min_dscr_covenant": 1.25},
        "returns": {"project_discount_rate": 0.10},
    }


def _write_synthetic_scenario(tmp_path: Path) -> tuple[Path, dict[str, Any], str]:
    raw_cfg = _synthetic_scenario_dict()
    path = tmp_path / f"{_CASE_ID}.yaml"
    path.write_text(yaml.safe_dump(raw_cfg, sort_keys=False), encoding="utf-8")
    loaded = dict(load_scenario_config(str(path)))
    norm_cfg = evaluated_scenario_config(loaded)
    cfg_sha = config_sha256(norm_cfg)
    return path, norm_cfg, cfg_sha


def _synthetic_result(cfg_sha: str, run_id: str = _RUN_ID) -> dict[str, Any]:
    annual_rows = [
        {
            "year": yr,
            "generation_gwh": 150.0,
            "revenue_usd": 12_000_000.0,
            "opex_usd": 2_000_000.0,
            "cfads_usd": 10_000_000.0,
            "debt_service_usd": 7_400_000.0,
            "dscr": 1.3514,
            "tax_usd": 600_000.0,
            "fcfe_usd": 2_000_000.0,
        }
        for yr in range(1, 16)
    ]
    return {
        "project_irr": 0.118,
        "equity_irr": 0.145,
        "irr": 0.145,
        "npv": 9_500_000.0,
        "project_npv": 14_200_000.0,
        "equity_npv": 9_500_000.0,
        "min_dscr": 1.3514,
        "min_dscr_period": 1,
        "avg_dscr": 1.3514,
        "dscr_min": 1.3514,
        "dscr_mean": 1.3514,
        "dscr_median": 1.3514,
        "dscr_p10": 1.3514,
        "dscr_p90": 1.3514,
        "dscr_max": 1.3514,
        "dscr_std": 0.0,
        "llcr": 1.42,
        "plcr": 1.55,
        "max_debt_usd": 49_000_000.0,
        "balloon_pct": 0.0,
        "balloon_residual": 0.0,
        "balloon_covenant_breach": False,
        "equity_moic": 1.95,
        "equity_multiple": 1.95,
        "equity_payback_period_years": 7.5,
        "average_equity_cash_on_cash": 0.11,
        "equity_covenant_locked_years": 0,
        "equity_debt_service_shortfall_years": 0,
        "equity_sponsor_cure_usd": 0.0,
        "total_cfads_usd": 150_000_000.0,
        "mean_operational_cfads_usd": 10_000_000.0,
        "final_cfads_usd": 10_000_000.0,
        "total_equity_distributed_usd": 30_000_000.0,
        "total_idc_usd": 2_100_000.0,
        "senior_fee_deferred_residual": 0.0,
        "discount_rate_used": 0.12,
        "wacc_is_real": False,
        "annual_rows": annual_rows,
        "debt_result": {
            "debt_amount_usd": 49_000_000.0,
            "equity_amount_usd": 21_000_000.0,
            "total_idc_usd": 2_100_000.0,
            "balloon_pct": 0.0,
            "min_dscr": 1.3514,
            "avg_dscr": 1.3514,
        },
        "run_manifest": {
            "run_id": run_id,
            "config_sha256": cfg_sha,
            "engine_version": "v15.6.1",
            "generated_at": _GENERATED_AT,
        },
    }


def _stub_sensitivity(
    scenario_cfg: Mapping[str, Any],
    base_result: Optional[Mapping[str, Any]] = None,
    *,
    profile: Any = None,
    scenario_config_path: Optional[Path] = None,
) -> ReportSensitivityBundle:
    del scenario_cfg, base_result, profile, scenario_config_path
    return ReportSensitivityBundle(
        profile="production",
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


def _artifact_payloads() -> dict[str, bytes]:
    return {
        "evidence_bundle": b'{"synthetic": true, "scope": "2120-evidence"}',
        "finance_summary": b'{"equity_irr": 0.145, "min_dscr": 1.3514}',
    }


def _make_provenance(
    *,
    case_id: str = _CASE_ID,
    run_id: str = _RUN_ID,
    cfg_sha: str,
    artifact_bytes: Mapping[str, bytes],
) -> AssemblyProvenance:
    digests = {k: sha256_bytes(v) for k, v in artifact_bytes.items()}
    return build_assembly_provenance(
        original_run=RunIdentity(
            run_id=run_id,
            computed_at=_GENERATED_AT,
            config_sha256=cfg_sha,
            scenario_variant=case_id,
            model_version="v15.6.1",
            source_digest=digests["finance_summary"],
        ),
        assembly_id="asm-synthetic-2120-001",
        assembled_at=_GENERATED_AT,
        assembler_version="dbpl-evidence-readiness-test-1.0",
        assembly_method="canonical_cli",
        is_replay=False,
        input_artifact_digests=digests,
        artifact_bytes=artifact_bytes,
    )


def _make_20_section_bindings(
    *,
    run_id: str,
    cfg_sha: str,
    artifact_bytes: Mapping[str, bytes],
    shuffle: bool = True,
) -> tuple[tuple[SectionArtifactBinding, ...], tuple[DeferredSectionDisposition, ...]]:
    """Build 20-section bindings covering complete, draft, N/A, not_run, deferred, missing."""
    names = load_feasibility_taxonomy().section_names
    ev_sha = sha256_bytes(artifact_bytes["evidence_bundle"])
    bindings: list[SectionArtifactBinding] = []
    deferred: list[DeferredSectionDisposition] = []

    for idx, sec in enumerate(names):
        if idx < 12:
            bindings.append(
                SectionArtifactBinding(
                    section=sec,
                    status="complete",
                    artifact_id="evidence_bundle",
                    artifact_sha256=ev_sha,
                    run_id=run_id,
                    config_sha256=cfg_sha,
                    has_substantive_evidence=True,
                    reason=f"Substantive synthetic output bound for {sec}.",
                )
            )
        elif idx < 15:
            bindings.append(
                SectionArtifactBinding(
                    section=sec,
                    status="draft",
                    artifact_id="evidence_bundle",
                    artifact_sha256=ev_sha,
                    run_id=run_id,
                    config_sha256=cfg_sha,
                    has_substantive_evidence=False,
                    reason=f"Draft narrative pending independent field confirmation ({sec}).",
                )
            )
        elif idx == 15:
            bindings.append(
                SectionArtifactBinding(
                    section=sec,
                    status="not_applicable",
                    reason="Excluded by single-technology synthetic test scope.",
                )
            )
        elif idx == 16:
            bindings.append(
                SectionArtifactBinding(
                    section=sec,
                    status="not_run",
                    reason="Grid power-flow solver intentionally omitted in baseline run.",
                )
            )
        elif idx in {17, 18}:
            bindings.append(
                SectionArtifactBinding(
                    section=sec,
                    status="missing",
                    reason=f"Deferred to Phase 2 diligence gate ({sec}).",
                )
            )
            deferred.append(
                DeferredSectionDisposition(
                    section=sec,
                    reason=f"Deferred pending lender technical advisor scope ({sec}).",
                    decision_ref=f"DEC-2120-{idx}",
                )
            )
        else:
            bindings.append(
                SectionArtifactBinding(
                    section=sec,
                    status="missing",
                    reason="Required independent vendor evidence not yet supplied.",
                )
            )

    if shuffle:
        bindings = list(reversed(bindings))
    return tuple(bindings), tuple(deferred)


def _make_sources() -> tuple[DeclaredSourceReference, ...]:
    ev_hash = sha256_bytes(b"public-source-payload-2120")
    return (
        DeclaredSourceReference(
            source_id="src:public-grid-01",
            title="Public Grid Interconnection Baseline Guideline",
            section_ids=(
                "grid_interconnection_curtailment",
                "executive_investment_thesis",
            ),
            confidentiality=ConfidentialityClass.PUBLIC,
            publication_permitted=True,
            locator="docs/public/grid_baseline_guideline.md",
            content_sha256=ev_hash,
            disclosure_action=DisclosureAction.INCLUDE,
            access_note="Public reference document.",
        ),
        DeclaredSourceReference(
            source_id="src:restricted-oem-01",
            title=_SECRET_TOKENS[1],
            section_ids=("resource_and_energy_yield",),
            confidentiality=ConfidentialityClass.RESTRICTED,
            publication_permitted=False,
            locator=_SECRET_TOKENS[0],
            disclosure_action=DisclosureAction.OMIT,
            access_note=_SECRET_TOKENS[2],
        ),
        DeclaredSourceReference(
            source_id="src:internal-epc-02",
            title=_SECRET_TOKENS[4],
            section_ids=("capex_opex_contingency_procurement",),
            confidentiality=ConfidentialityClass.INTERNAL,
            publication_permitted=False,
            locator=_SECRET_TOKENS[3],
            disclosure_action=DisclosureAction.REDACT,
            access_note="Internal pricing basis withheld.",
        ),
        DeclaredSourceReference(
            source_id="src:ref-only-03",
            title="Tariff Reference Pointer",
            section_ids=("revenue_ppa_tariff_assumptions",),
            confidentiality=ConfidentialityClass.INTERNAL,
            publication_permitted=True,
            locator=_SECRET_TOKENS[5],
            disclosure_action=DisclosureAction.REFERENCE_ONLY,
            access_note="Hash-only pointer.",
        ),
    )


def _make_readiness_input(
    *,
    cfg_sha: str,
    case_id: str = _CASE_ID,
    run_id: str = _RUN_ID,
    with_bytes: bool = True,
    shuffle: bool = True,
) -> DbplEvidenceReadinessInput:
    payloads = _artifact_payloads()
    prov = _make_provenance(
        case_id=case_id,
        run_id=run_id,
        cfg_sha=cfg_sha,
        artifact_bytes=payloads,
    )
    bindings, deferred = _make_20_section_bindings(
        run_id=run_id,
        cfg_sha=cfg_sha,
        artifact_bytes=payloads,
        shuffle=shuffle,
    )
    completeness = bind_feasibility_completeness_to_artifacts(
        run_id=run_id,
        config_sha256=cfg_sha,
        bindings=bindings,
        hold_active=True,
        artifact_bytes=payloads if with_bytes else None,
        enforce=True,
    )
    return DbplEvidenceReadinessInput(
        case_id=case_id,
        run_id=run_id,
        config_sha256=cfg_sha,
        assembly_provenance=prov,
        section_bindings=bindings,
        completeness_binding=completeness,
        artifact_bytes=payloads if with_bytes else None,
        deferred_sections=deferred,
        review_state=DeclaredReviewState(
            overall_status=ReviewStatus.INDEPENDENT_REVIEW_PENDING,
            declared_by="Lender Technical Review Coordinator",
            summary=(
                "Independent domain and assurance review pending external "
                "resource and EPC confirmations; all F-5/#1110/v15.6.1 HOLDs remain active."
            ),
            open_blocking_findings=1,
            open_non_blocking_findings=2,
            section_reviews=(
                SectionReviewEntry(
                    section="executive_investment_thesis",
                    review_status=ReviewStatus.SELF_CHECKED,
                    reviewer_role="Model Analyst",
                    review_id="rev-2120-exec",
                    open_blocking_findings=0,
                ),
                SectionReviewEntry(
                    section="appendices_provenance_audit_trail",
                    review_status=ReviewStatus.NOT_REVIEWED,
                    reviewer_role="Independent Assurance",
                    review_id="rev-2120-appx",
                    open_blocking_findings=1,
                ),
            ),
        ),
        hold_state=DeclaredHoldAndGradeState(
            hold_active=True,
            surviving_holds=HOLD_UNION,
            target_grade=AssessmentGrade.SCREENING,
            achieved_grade=AchievedGrade.UNGRADED,
            release_status=PackageReleaseStatus.HOLD,
            approval_resolved=False,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
        ),
        distribution=DeclaredDistributionControl(
            distribution_id="dist-lender-draft-2120",
            distributable=True,
            distribution_class=ConfidentialityClass.INTERNAL,
            intended_audience="Internal model reviewers and technical advisors",
            permitted_reliance=(
                "Non-reliance screening projection only; F-5/#1110/v15.6.1 HOLDs survive."
            ),
            redaction_policy="Restricted third-party source titles/locators filtered.",
        ),
        sources=_make_sources(),
        conditions_precedent=(
            DeclaredConditionPrecedentGap(
                name="Independent wind met-mast validation",
                workstream="technical",
                status="pending",
                note="12-month calibrated dataset awaited.",
            ),
            DeclaredConditionPrecedentGap(
                name="Executed power purchase addendum",
                workstream="legal",
                status="missing",
                note="Signed PPA tariff schedule not supplied.",
            ),
            DeclaredConditionPrecedentGap(
                name="Financial close base tax schedule check",
                workstream="finance",
                status="satisfied",
                note="Synthetic baseline verified.",
            ),
        ),
        evidence_gaps=(
            DeclaredEvidenceGap(
                section="resource_and_energy_yield",
                item="independent_wind_study",
                severity="blocking",
                detail="Synthetic met parameters used; lender reliance held.",
            ),
        ),
    )


def _build_synthetic_package(
    *,
    case_id: str = _CASE_ID,
    run_id: str = _RUN_ID,
    cfg_sha: str,
    artifact_bytes: Mapping[str, bytes],
    achieved_grade: AchievedGrade = AchievedGrade.UNGRADED,
    release_status: PackageReleaseStatus = PackageReleaseStatus.HOLD,
    section_grade_override: Optional[SectionAchievedGrade] = None,
    section_release_override: Optional[SectionReleaseStatus] = None,
) -> FeasibilityReportPackage:
    now = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    day = date(2026, 12, 6)
    taxonomy = load_feasibility_taxonomy()
    section_names = taxonomy.section_names
    ev_sha = sha256_bytes(artifact_bytes["evidence_bundle"])
    fin_sha = sha256_bytes(artifact_bytes["finance_summary"])

    actor = ActorRecord(
        actor_id="actor:model-assembler",
        kind=ActorKind.SOFTWARE,
        name="Synthetic Feasibility Assembler",
        organization="Test Harness",
        version="1.0.0",
        operation="synthetic-assembly",
    )
    reviewer = ActorRecord(
        actor_id="actor:independent-reviewer",
        kind=ActorKind.HUMAN,
        name="Independent Synthetic Reviewer",
        organization="Test Assurance",
        identity_verified=True,
        authority_basis="Authorized scope signatory.",
    )
    scope_decision = DecisionRecord(
        decision_id="decision:scope",
        kind=DecisionKind.SCOPE,
        outcome=DecisionOutcome.APPROVED,
        authority_actor_id=reviewer.actor_id,
        authority_basis="Authorized scope signatory.",
        scope="Test scope",
        subject_binding=ReportSubjectBinding(
            report_id="report:2120",
            run_id=run_id,
            section_ids=(section_names[15],),
        ),
        decision="Exclude single non-applicable synthetic section.",
        conditions=("Surviving F-5/#1110/v15.6.1 holds remain active.",),
        evidence_ids=(),
        decided_at=now,
    )
    defer_decision = DecisionRecord(
        decision_id="decision:defer",
        kind=DecisionKind.SCOPE,
        outcome=DecisionOutcome.DEFERRED,
        authority_actor_id=reviewer.actor_id,
        authority_basis="Authorized scope signatory.",
        scope="Test deferral",
        subject_binding=ReportSubjectBinding(
            report_id="report:2120",
            run_id=run_id,
            section_ids=(section_names[17],),
        ),
        decision="Defer risk register pending technical advisor input.",
        conditions=("Surviving F-5/#1110/v15.6.1 holds remain active.",),
        evidence_ids=(),
        decided_at=now,
    )

    sections: list[SectionRecord] = []
    capabilities: list[Any] = []
    inputs: list[InputRecord] = []
    claims: list[ClaimRecord] = []
    evidence: list[EvidenceRecord] = []

    for idx, sec_id in enumerate(section_names):
        cap_id = f"cap:{sec_id}"
        if idx == 15:
            capabilities.append(
                NotApplicableCapability(
                    capability_id=cap_id,
                    section_ids=(sec_id,),
                    owning_contract="DBAY-FRC-001",
                    implementation_version="1.0.0",
                    pack_ids=("pack:jur", "pack:tech"),
                    activation_predicate="outside synthetic scope",
                    reason="Excluded in single-technology synthetic test.",
                    decision_id=scope_decision.decision_id,
                )
            )
            sections.append(
                SectionRecord(
                    section_id=sec_id,
                    applicability=Applicability.NOT_APPLICABLE,
                    applicability_reason="Single-technology fixture scope.",
                    production_status=ProductionStatus.NOT_REQUIRED_BY_SCOPE,
                    evidence_status=EvidenceStatus.NOT_REQUIRED,
                    review_status=ReviewStatus.NOT_REQUIRED,
                    release_status=SectionReleaseStatus.NOT_APPLICABLE,
                    target_grade=AssessmentGrade.SCREENING,
                    achieved_grade=SectionAchievedGrade.NOT_APPLICABLE,
                    materiality=Materiality.NON_MATERIAL,
                    summary="Excluded from scope.",
                    output_references=(),
                    required_inputs=(),
                    resolved_inputs=(),
                    derived_inputs=(),
                    capability_dispositions=(cap_id,),
                    jurisdiction_pack_ids=("pack:jur",),
                    technology_pack_ids=("pack:tech",),
                    source_ids=(),
                    claim_ids=(),
                    evidence_ids=(),
                    assumption_ids=(),
                    judgement_ids=(),
                    limitation_ids=(),
                    error_ids=(),
                    review_ids=(),
                    decision_ids=(scope_decision.decision_id,),
                )
            )
        else:
            in_id = f"input:{sec_id}"
            clm_id = f"claim:{sec_id}"
            ev_id = f"evidence:{sec_id}"
            if idx == 16:
                prod_status = ProductionStatus.NOT_RUN_MISSING_DEPENDENCY
                ev_status = EvidenceStatus.LIMITED
                cap_obj: Any = MissingDependencyCapability(
                    capability_id=cap_id,
                    section_ids=(sec_id,),
                    owning_contract="DBAY-FRC-001",
                    implementation_version="1.0.0",
                    pack_ids=("pack:jur", "pack:tech"),
                    activation_predicate="grid extra",
                    dependency="powerflow_solver",
                    error_id="error:grid-dep",
                    consequence="Grid section not run.",
                    remedy="Install grid extra.",
                )
            elif idx == 17:
                prod_status = ProductionStatus.INTENTIONALLY_DEFERRED
                ev_status = EvidenceStatus.LIMITED
                cap_obj = DeferredCapability(
                    capability_id=cap_id,
                    section_ids=(sec_id,),
                    owning_contract="DBAY-FRC-001",
                    implementation_version="1.0.0",
                    pack_ids=("pack:jur", "pack:tech"),
                    activation_predicate="deferred gate",
                    decision_id=defer_decision.decision_id,
                    owner_actor_id=actor.actor_id,
                    reason="Intentionally deferred to Phase 2 diligence.",
                    target_date_or_gate="Phase 2 lender gate",
                    consequence="Intentionally deferred section.",
                )
            elif idx == 18:
                prod_status = ProductionStatus.NOT_RUN_MISSING_INPUT
                ev_status = EvidenceStatus.MISSING
                cap_obj = MissingInputCapability(
                    capability_id=cap_id,
                    section_ids=(sec_id,),
                    owning_contract="DBAY-FRC-001",
                    implementation_version="1.0.0",
                    pack_ids=("pack:jur", "pack:tech"),
                    activation_predicate="required external data",
                    missing_input_ids=(in_id,),
                    consequence="Missing input.",
                    remedy="Provide external evidence.",
                )
            else:
                prod_status = ProductionStatus.DEGRADED
                ev_status = EvidenceStatus.SYNTHETIC_ONLY
                cap_obj = DegradedCapability(
                    capability_id=cap_id,
                    section_ids=(sec_id,),
                    owning_contract="DBAY-FRC-001",
                    implementation_version="1.0.0",
                    pack_ids=("pack:jur", "pack:tech"),
                    activation_predicate="draft screening",
                    failed_path="external_field_validation",
                    sanctioned_substitute="synthetic_baseline",
                    warning="Synthetic diligence parameters only.",
                    limitation_id="limitation:draft",
                    output_ids=(),
                    grade_ceiling=AchievedGrade.SCREENING,
                )
            capabilities.append(cap_obj)
            inputs.append(
                InputRecord(
                    input_id=in_id,
                    kind=InputKind.SUPPLIED,
                    resolution_status=InputResolutionStatus.MISSING,
                    name=f"Input for {sec_id}",
                    affected_claim_ids=(clm_id,),
                    affected_section_ids=(sec_id,),
                    reason="Synthetic fixture placeholder.",
                    remedy="Supply field evidence.",
                )
            )
            claims.append(
                ClaimRecord(
                    claim_id=clm_id,
                    section_id=sec_id,
                    statement=f"Synthetic claim for {sec_id}",
                    materiality=Materiality.MATERIAL,
                    jurisdictions=("LK",),
                    technology_ids=("wind",),
                    project_boundary="Synthetic boundary",
                    evidence_ids=(ev_id,),
                )
            )
            evidence.append(
                EvidenceRecord(
                    evidence_id=ev_id,
                    claim_id=clm_id,
                    locator="Synthetic request",
                    authenticity_status=AuthenticityStatus.UNVERIFIED,
                    relevance="Required evidence.",
                    jurisdictions=("LK",),
                    technology_ids=("wind",),
                    project_boundary="Synthetic boundary",
                    period="As at cutoff",
                    independence_status=IndependenceStatus.NOT_ASSESSED,
                    sufficiency=ev_status,
                    source_id=(
                        "source:public"
                        if ev_status is not EvidenceStatus.MISSING
                        else None
                    ),
                    required_external_item=f"External item for {sec_id}",
                )
            )
            sections.append(
                SectionRecord(
                    section_id=sec_id,
                    applicability=Applicability.APPLICABLE,
                    applicability_reason="Applicable under DBAY-FRC-001.",
                    production_status=prod_status,
                    evidence_status=ev_status,
                    review_status=(
                        ReviewStatus.INDEPENDENT_REVIEW_PENDING
                        if idx == 0
                        else ReviewStatus.NOT_REVIEWED
                    ),
                    release_status=(
                        section_release_override
                        if idx == 0 and section_release_override is not None
                        else SectionReleaseStatus.HOLD
                    ),
                    target_grade=AssessmentGrade.SCREENING,
                    achieved_grade=(
                        section_grade_override
                        if idx == 0 and section_grade_override is not None
                        else SectionAchievedGrade.UNGRADED
                    ),
                    materiality=Materiality.MATERIAL,
                    summary=f"Status for {sec_id}: {prod_status.value}",
                    output_references=(),
                    required_inputs=(in_id,),
                    resolved_inputs=(),
                    derived_inputs=(),
                    capability_dispositions=(cap_id,),
                    jurisdiction_pack_ids=("pack:jur",),
                    technology_pack_ids=("pack:tech",),
                    source_ids=("source:public", "source:restricted"),
                    claim_ids=(clm_id,),
                    evidence_ids=(ev_id,),
                    assumption_ids=(),
                    judgement_ids=(),
                    limitation_ids=(
                        ("limitation:draft",)
                        if prod_status
                        in {
                            ProductionStatus.DEGRADED,
                            ProductionStatus.INTENTIONALLY_DEFERRED,
                        }
                        else ()
                    ),
                    error_ids=(
                        ("error:grid-dep",)
                        if prod_status is ProductionStatus.NOT_RUN_MISSING_DEPENDENCY
                        else ()
                    ),
                    review_ids=("review:domain",) if idx == 0 else (),
                    decision_ids=(
                        (defer_decision.decision_id,)
                        if prod_status is ProductionStatus.INTENTIONALLY_DEFERRED
                        else ()
                    ),
                )
            )

    applicable_ids = tuple(s for i, s in enumerate(section_names) if i != 15)
    sources = (
        SourceRecord(
            source_id="source:public",
            title="Public Grid Guideline Reference",
            issuer_or_author="Synthetic Authority",
            document_or_dataset_id="grid-guideline-v1",
            revision="1",
            retrieval_date=day,
            locator=SourceLocator(
                evidence_path="docs/public/grid_baseline.md", pinpoint="sec 1"
            ),
            source_class=SourceClass.OFFICIAL_PRIMARY,
            authenticity_status=AuthenticityStatus.VERIFIED,
            authority="Public guideline.",
            jurisdictions=("LK",),
            technology_ids=("wind",),
            project_boundary="Synthetic boundary",
            section_ids=applicable_ids,
            period="As at cutoff",
            licence_or_publication_rights="Public.",
            publication_permitted=True,
            access_restrictions="None",
            confidentiality=ConfidentialityClass.PUBLIC,
            extraction_method="Direct reference.",
            extracting_actor_id=actor.actor_id,
            quality_checks=("Checked.",),
        ),
        SourceRecord(
            source_id="source:restricted",
            title=_SECRET_TOKENS[1],
            issuer_or_author="Vendor Secret",
            document_or_dataset_id="restricted-vendor-v1",
            revision="1",
            retrieval_date=day,
            locator=SourceLocator(evidence_path=_SECRET_TOKENS[0], pinpoint="table 1"),
            source_class=SourceClass.VENDOR,
            authenticity_status=AuthenticityStatus.UNVERIFIED,
            authority="Vendor confidential.",
            jurisdictions=("LK",),
            technology_ids=("wind",),
            project_boundary="Synthetic boundary",
            section_ids=applicable_ids,
            period="As at cutoff",
            licence_or_publication_rights="Internal only.",
            publication_permitted=False,
            access_restrictions=_SECRET_TOKENS[2],
            confidentiality=ConfidentialityClass.RESTRICTED,
            extraction_method="Hash recorded only.",
            extracting_actor_id=actor.actor_id,
            quality_checks=("Sha recorded.",),
        ),
    )

    validations = (
        ValidationRecord(
            validation_id="val:1",
            name="Schema validation",
            status=ValidationStatus.PASSED,
            checked_at=now,
            detail="Passed.",
        ),
    )
    cap_ids = tuple(c.capability_id for c in capabilities)
    in_ids = tuple(i.input_id for i in inputs)
    limitations = (
        LimitationRecord(
            limitation_id="limitation:draft",
            statement="Synthetic baseline awaits independent field validation.",
            materiality=Materiality.MATERIAL,
            affected_claim_ids=("claim:executive_investment_thesis",),
            affected_section_ids=("executive_investment_thesis",),
            consequence="No feasibility conclusion is authorized.",
            grade_ceiling=AchievedGrade.SCREENING,
            owner_actor_id=actor.actor_id,
            remedy="Supply authenticated project evidence.",
        ),
    )
    pack_common: dict[str, Any] = {
        "status": PackStatus.SUPPORTED,
        "version": "1.0.0",
        "owner_actor_id": actor.actor_id,
        "effective_date": day,
        "review_date": day,
        "compatible_contract_versions": (FEASIBILITY_REPORT_CONTRACT_VERSION,),
        "project_stages": ("screening",),
        "section_ids": section_names,
        "capability_ids": cap_ids,
        "required_input_ids": in_ids,
        "evidence_minima": tuple(
            PackEvidenceMinimum(
                section_id=s,
                target_grade=AssessmentGrade.SCREENING,
                requirement="Explicit evidence status required.",
            )
            for s in section_names
        ),
        "validation_ids": ("val:1",),
        "source_ids": ("source:public",),
        "limitation_ids": ("limitation:draft",),
        "permitted_degradations": ("HOLD active.",),
        "grade_ceiling": AchievedGrade.SCREENING,
        "cross_field_rules": ("Pack axis checked.",),
        "prohibited_substitutions": ("No substitution.",),
    }
    jur_pack = PackBinding(
        pack_id="pack:jur",
        kind=PackKind.JURISDICTION,
        jurisdiction_codes=("LK",),
        **pack_common,
    )
    tech_pack = PackBinding(
        pack_id="pack:tech",
        kind=PackKind.TECHNOLOGY,
        technology_ids=("wind",),
        **pack_common,
    )
    reconciliations = tuple(
        ReconciliationRecord(
            reconciliation_id=f"rec:{fam.value}",
            family=fam,
            name=fam.value,
            status=ReconciliationStatus.NOT_APPLICABLE,
            section_ids=(),
            output_ids=(),
            detail="Synthetic reconciliation placeholder.",
        )
        for fam in ReconciliationFamily
    )
    findings = (
        ReviewFindingRecord(
            finding_id="finding:block-1",
            status=FindingStatus.OPEN_BLOCKING,
            statement="Synthetic met calibration awaited.",
            affected_claim_ids=("claim:executive_investment_thesis",),
            affected_section_ids=("executive_investment_thesis",),
        ),
    )
    reviews = (
        ReviewRecord(
            review_id="review:domain",
            reviewer_actor_id=reviewer.actor_id,
            independence_status=IndependenceStatus.INDEPENDENT,
            scope="Synthetic review",
            subject_binding=ReportSubjectBinding(
                report_id="report:2120",
                run_id=run_id,
                section_ids=("executive_investment_thesis",),
            ),
            method="Synthetic check",
            finding_ids=("finding:block-1",),
            response="Awaiting calibration.",
        ),
    )
    artifacts = (
        ArtifactRecord(
            artifact_id="evidence_bundle",
            report_id="report:2120",
            run_id=run_id,
            format=ArtifactFormat.JSON,
            mime_type="application/json",
            producer="synthetic-test",
            producer_version="1.0",
            created_at=now,
            content_digest=Digest(value=ev_sha),
            completeness_profile="Evidence bundle bytes.",
            is_full_package=False,
            source_ids=("source:public", "source:restricted"),
            disclosure_exceptions=(),
            confidentiality=ConfidentialityClass.INTERNAL,
        ),
        ArtifactRecord(
            artifact_id="finance_summary",
            report_id="report:2120",
            run_id=run_id,
            format=ArtifactFormat.JSON,
            mime_type="application/json",
            producer="synthetic-test",
            producer_version="1.0",
            created_at=now,
            content_digest=Digest(value=fin_sha),
            completeness_profile="Finance summary bytes.",
            is_full_package=False,
            source_ids=("source:public",),
            disclosure_exceptions=(),
            confidentiality=ConfidentialityClass.INTERNAL,
        ),
    )

    return FeasibilityReportPackage(
        identity=ReportIdentity(
            report_id="report:2120",
            project_id="project:synthetic-2120",
            case_id=case_id,
            run_id=run_id,
            issue=1,
            revision=0,
            created_at=now,
        ),
        scope=ScopeDeclaration(
            project_boundary="Synthetic boundary",
            technology_ids=("wind",),
            jurisdictions=("LK",),
            project_stage="screening",
            intended_audiences=("Internal reviewers",),
            intended_uses=("DBPL annex test",),
            run_mode=RunMode.LENDER,
            target_grade=AssessmentGrade.SCREENING,
            valuation_date=day,
            evidence_cutoff=day,
            reporting_currency="USD",
            price_basis="Real 2026 USD",
            materiality_rule="All gaps disclosed.",
            jurisdiction_pack_ids=("pack:jur",),
            technology_pack_ids=("pack:tech",),
        ),
        target_grade=AssessmentGrade.SCREENING,
        achieved_grade=achieved_grade,
        captured_at=now,
        sections=tuple(sections),
        jurisdiction_subject_bindings=(
            JurisdictionSubjectBinding(
                binding_id="jbind:1",
                jurisdiction="LK",
                subject_id="project:synthetic-2120",
                subject_kind=GovernedSubjectKind.PROJECT,
                disposition_pack_id="pack:jur",
                contribution_section_ids=tuple(
                    s for i, s in enumerate(section_names) if i != 15
                ),
            ),
        ),
        actor_register=ActorRegister(records=(actor, reviewer)),
        responsibility_register=ResponsibilityRegister(records=()),
        pack_registry=PackRegistry(records=(jur_pack, tech_pack)),
        capability_registry=CapabilityRegistry(records=tuple(capabilities)),
        input_register=InputRegister(records=tuple(inputs)),
        source_register=SourceRegister(records=sources),
        output_register=OutputRegister(records=()),
        claim_register=ClaimRegister(records=tuple(claims)),
        evidence_register=EvidenceRegister(records=tuple(evidence)),
        assumption_register=AssumptionRegister(records=()),
        judgement_register=JudgementRegister(records=()),
        derivation_register=DerivationRegister(records=()),
        limitation_register=LimitationRegister(records=limitations),
        error_register=ErrorRegister(
            records=(
                ErrorRecord(
                    error_id="error:grid-dep",
                    code="MISSING_DEPENDENCY",
                    capability_id=f"cap:{section_names[16]}",
                    section_ids=(section_names[16],),
                    safe_user_message="Optional dependency absent.",
                    technical_cause_reference="Missing powerflow_solver.",
                    remedy="Install optional extra.",
                    partial_output_valid=False,
                    consequence="Section not executed.",
                    grade_ceiling=AchievedGrade.SCREENING,
                    release_blocking=False,
                ),
            )
        ),
        review_finding_register=ReviewFindingRegister(records=findings),
        review_register=ReviewRegister(records=reviews),
        decision_register=DecisionRegister(records=(scope_decision, defer_decision)),
        reconciliation_register=ReconciliationRegister(records=reconciliations),
        validation_register=ValidationRegister(records=validations),
        run_manifest=RunManifest(
            report_id="report:2120",
            project_id="project:synthetic-2120",
            case_id=case_id,
            run_id=run_id,
            engine_version="v15.6.1",
            code_commit="6616d43c038bfa773536bf51ee32f7f8d7f82d5d",
            dirty_worktree=False,
            resolved_config_digest=Digest(value=cfg_sha),
            pack_ids=("pack:jur", "pack:tech"),
            input_ids=in_ids,
            source_ids=("source:public", "source:restricted"),
            assumption_ids=(),
            capability_ids=cap_ids,
            environment=("python=3.12",),
            dependency_versions=("pydantic=2",),
            validation_ids=("val:1",),
            reconciliation_ids=tuple(r.reconciliation_id for r in reconciliations),
            created_at=now,
            valuation_date=day,
            evidence_cutoff=day,
            report_issue=1,
            report_revision=0,
        ),
        artifact_manifest=ArtifactManifest(records=artifacts),
        distribution_register=DistributionRegister(
            records=(
                DistributionControl(
                    distribution_id="dist:pkg-internal",
                    artifact_ids=("evidence_bundle", "finance_summary"),
                    intended_audiences=("Internal reviewers",),
                    permitted_uses=("DBPL annex test",),
                    permitted_reliance=(
                        "Non-reliance projection; F-5/#1110/v15.6.1 HOLDs active."
                    ),
                    distribution_class=ConfidentialityClass.INTERNAL,
                    confidentiality="Internal draft.",
                    publication_rights="No external publication.",
                    reliance_exclusions=("Not bankable.",),
                    expiry_or_review_date=date(2027, 12, 31),
                    redaction_policy="Omit restricted third-party source details.",
                    disclosure_bindings=(
                        ArtifactDisclosureBinding(
                            artifact_id="evidence_bundle",
                            source_id="source:restricted",
                            action=DisclosureAction.OMIT,
                            reason="Restricted source excluded before render.",
                            validation_id="val:1",
                        ),
                    ),
                ),
            )
        ),
        package_release=PackageRelease(
            report_id="report:2120",
            artifact_ids=("evidence_bundle", "finance_summary"),
            status=release_status,
            scope="Synthetic 20-section package",
            conditions=("Complete external met-mast calibration.",),
            reason="Package held pending independent evidence.",
        ),
    )


def test_switch_defaults_strict_bool_and_emit_all_isolation() -> None:
    """Strict literal-Boolean opt-in switch rejects non-bools and stays off under emit_all."""
    default_cfg = yaml.safe_load(
        (_REPO_ROOT / "conf" / "run_full_pipeline_v14.yaml").read_text(encoding="utf-8")
    )
    assert (
        default_cfg["lender_report"]["dbpl"]["evidence_readiness"]["enabled"] is False
    )
    resolved_default = validate_emitter_config_placement(default_cfg, {})
    assert set(resolved_default) == {
        "capital_structure",
        "sensitivities",
        "cost_storage",
        "what_if_lender_risk",
    }

    assert settings_from_config(None) == DbplEvidenceReadinessSettings(enabled=False)
    assert settings_from_config({}) == DbplEvidenceReadinessSettings(enabled=False)
    assert dbpl_settings_from_config(None) == DbplEvidenceReadinessSettings(
        enabled=False
    )
    assert dbpl_settings_from_config({}) == DbplEvidenceReadinessSettings(enabled=False)
    assert settings_from_config({"enabled": True}) == DbplEvidenceReadinessSettings(
        enabled=True
    )

    bad_vals: tuple[Any, ...] = (1, 0, "true", "false", None, 1.0, [])
    for bad_val in bad_vals:
        with pytest.raises(DbplEvidenceReadinessError, match="literal boolean"):
            settings_from_config({"enabled": bad_val})
        with pytest.raises(DbplEvidenceReadinessError, match="literal boolean"):
            dbpl_settings_from_config({"evidence_readiness": {"enabled": bad_val}})

        bad_run_cfg = copy.deepcopy(default_cfg)
        bad_run_cfg["lender_report"]["dbpl"]["evidence_readiness"]["enabled"] = bad_val
        with pytest.raises(ValueError, match="strict Boolean"):
            validate_emitter_config_placement(bad_run_cfg, {})

    with pytest.raises(DbplEvidenceReadinessError, match="unknown key"):
        dbpl_settings_from_config(
            {"evidence_readiness": {"enabled": False}, "extra_key": 1}
        )
    with pytest.raises(ValueError, match="Unknown lender_report.dbpl key"):
        validate_emitter_config_placement(
            {"lender_report": {"dbpl": {"unknown_subkey": {}}}}, {}
        )

    # emit_all=True must NOT implicitly enable dbpl.evidence_readiness.
    emit_all_cfg = copy.deepcopy(default_cfg)
    emit_all_cfg["emit_all"] = True
    validate_emitter_config_placement(emit_all_cfg, {})
    assert (
        dbpl_settings_from_config(emit_all_cfg["lender_report"]["dbpl"]).enabled
        is False
    )


def test_disabled_and_omitted_byte_parity(tmp_path: Path) -> None:
    """When omitted or False (even under visual_emit_all=True), HTML & print HTML are byte-identical."""
    scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    result = _synthetic_result(cfg_sha)
    er_input = _make_readiness_input(cfg_sha=cfg_sha)

    out_omitted = emit_lender_report_from_pipeline(
        result,
        scenario_path,
        tmp_path / "omitted" / "lender_report.html",
        capital_risk_not_run="not run: synthetic test",
        require_pdf=False,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: synthetic test",
    )
    out_false = emit_lender_report_from_pipeline(
        result,
        scenario_path,
        tmp_path / "false" / "lender_report.html",
        capital_risk_not_run="not run: synthetic test",
        require_pdf=False,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: synthetic test",
        visual_emit_all=True,
        dbpl_evidence_readiness={"enabled": False},
        evidence_readiness_input=er_input,
    )

    html_omitted = out_omitted.html_path.read_text(encoding="utf-8")
    html_false = out_false.html_path.read_text(encoding="utf-8")
    assert html_omitted == html_false
    assert "dutchbay-assembly-provenance" not in html_omitted
    assert ANNEX_HEADING not in html_omitted
    assert out_omitted.evidence_readiness is None
    assert out_false.evidence_readiness is None
    assert "evidence_readiness" not in out_omitted.as_dict()
    assert "evidence_readiness" not in out_false.as_dict()

    case = report_case_from_pipeline_result(
        result,
        scenario_config=norm_cfg,
        scenario_variant=_CASE_ID,
        generated_at=_GENERATED_AT,
    )
    context = build_report_context_from_case(
        case,
        _stub_sensitivity(norm_cfg, result),
        sections_not_run=out_omitted.sections_not_run,
    )
    furniture = dbpl_furniture_for(context)
    print_omitted = to_dbpl_print_html(html_omitted, furniture)
    print_false = to_dbpl_print_html(
        html_false, furniture, evidence_readiness_annex=None
    )
    assert print_omitted == print_false
    assert ANNEX_HEADING not in print_omitted


def test_normal_emitter_integration_and_full_extra_pdf_render(tmp_path: Path) -> None:
    """Opt-in emitter produces provenance-aligned HTML, receipt, and readable styled DBPL PDF."""
    scenario_path, _norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    result = _synthetic_result(cfg_sha)
    er_input = _make_readiness_input(cfg_sha=cfg_sha, with_bytes=True, shuffle=True)

    html_path = tmp_path / "enabled" / "lender_report.html"
    pdf_path = tmp_path / "enabled" / "lender_report.pdf"
    out = emit_lender_report_from_pipeline(
        result,
        scenario_path,
        html_path,
        output_pdf_path=pdf_path,
        capital_risk_not_run="not run: synthetic test",
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: synthetic test",
        dbpl_evidence_readiness=DbplEvidenceReadinessSettings(enabled=True),
        evidence_readiness_input=er_input,
    )

    assert out.pdf_path == pdf_path
    assert pdf_path.exists() and pdf_path.stat().st_size > 10_000
    assert out.evidence_readiness is not None
    assert out.as_dict()["evidence_readiness"] == out.evidence_readiness
    receipt = out.evidence_readiness
    assert receipt["case_id"] == _CASE_ID
    assert receipt["run_id"] == _RUN_ID
    assert receipt["config_sha256"] == cfg_sha
    assert receipt["assembly_id"] == "asm-synthetic-2120-001"
    assert receipt["verification_state"] == "byte_verified"
    assert receipt["achieved_grade"] == "ungraded"
    assert receipt["release_status"] == "hold"
    assert receipt["hold_active"] is True
    assert set(HOLD_UNION) <= set(receipt["surviving_holds"])
    assert receipt["restricted_sources_filtered"] == 3
    assert receipt["section_counts"] == {
        "total": 20,
        "complete": 12,
        "draft": 3,
        "not_applicable": 1,
        "not_run": 1,
        "deferred": 2,
        "missing": 1,
    }

    html_text = html_path.read_text(encoding="utf-8")
    assert "dutchbay-assembly-provenance" in html_text
    assert _RUN_ID in html_text
    for secret in _SECRET_TOKENS:
        assert secret not in html_text

    doc: Any = pymupdf.open(str(pdf_path))  # type: ignore[no-untyped-call]
    try:
        full_text = "\n".join(doc[p].get_text("text") for p in range(doc.page_count))
        font_names = {
            font[3] for p in range(doc.page_count) for font in doc.get_page_fonts(p)
        }
    finally:
        doc.close()

    # Project house fonts embedded with zero missing/unknown substitutions
    joined_fonts = " ".join(sorted(font_names))
    assert any(tok in joined_fonts for tok in ("Source-Serif-4", "Source-Sans-3"))

    normalized_text = " ".join(full_text.split())
    # Readable annex structure, canonical 20-section order, HOLDs, and secret filtering
    assert ANNEX_HEADING in normalized_text
    assert _RUN_ID in normalized_text
    assert "asm-synthetic-2120-001" in normalized_text
    assert cfg_sha in normalized_text
    assert "byte_verified" in normalized_text
    assert "ungraded" in normalized_text
    assert "hold" in normalized_text
    for token in HOLD_UNION:
        assert token in normalized_text
    assert "not_run" in normalized_text
    assert "deferred" in normalized_text
    assert "missing" in normalized_text
    assert "src:public-grid-01" in normalized_text.replace("- ", "-")
    assert "Public Grid Interconnection Baseline Guideline" in normalized_text
    assert "3 restricted/non-public source reference(s) filtered" in normalized_text
    assert "Independent wind met-mast validation" in normalized_text

    # Canonical section titles must appear in exact taxonomy order within annex text.
    annex_start = normalized_text.index(ANNEX_HEADING)
    annex_text = normalized_text[annex_start:]
    last_pos = -1
    for sec in load_feasibility_taxonomy().sections:
        pos = annex_text.find(sec.title)
        assert pos > last_pos, f"Section {sec.title!r} out of canonical order in PDF"
        last_pos = pos

    raw_pdf_bytes = pdf_path.read_bytes()
    for secret in _SECRET_TOKENS:
        assert secret not in full_text
        assert secret.encode("utf-8") not in raw_pdf_bytes


def test_direct_dbpl_pdf_metadata_only_and_font_tiers(tmp_path: Path) -> None:
    """Direct render_dbpl_pdf checks metadata_only state and bundled font tiers."""
    _scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    result = _synthetic_result(cfg_sha)
    er_input = _make_readiness_input(cfg_sha=cfg_sha, with_bytes=False, shuffle=True)
    annex = build_dbpl_evidence_readiness_annex(
        er_input,
        scenario_variant=_CASE_ID,
        run_manifest=result["run_manifest"],
        scenario_config=norm_cfg,
    )
    assert isinstance(annex, DbplEvidenceReadinessAnnex)
    assert annex.verification_state == "metadata_only"
    assert annex.n_missing == 1
    assert annex.n_deferred == 2
    assert annex.n_not_run == 1

    case = report_case_from_pipeline_result(
        result,
        scenario_config=norm_cfg,
        scenario_variant=_CASE_ID,
        generated_at=_GENERATED_AT,
    )
    context = build_report_context_from_case(
        case,
        _stub_sensitivity(norm_cfg, result),
        assembly_provenance=er_input.assembly_provenance,
    )
    html = render_report_html(context)
    print_html = to_dbpl_print_html(
        html, dbpl_furniture_for(context), evidence_readiness_annex=annex
    )
    pdf_res = render_dbpl_pdf(print_html)
    assert pdf_res.font_tiers
    for fam, tier in pdf_res.font_tiers.items():
        assert ": bundled" in tier, f"Expected bundled tier for {fam}, got {tier}"

    doc: Any = pymupdf.open(stream=pdf_res.pdf, filetype="pdf")  # type: ignore[no-untyped-call]
    try:
        pdf_text = " ".join(
            " ".join(doc[p].get_text("text").split()) for p in range(doc.page_count)
        )
    finally:
        doc.close()
    assert "metadata_only" in pdf_text
    assert "raw bytes not verified at PDF edge" in pdf_text


def test_feasibility_report_package_path_projection(tmp_path: Path) -> None:
    """Producer FeasibilityReportPackage path verifies digests, HOLDs, dispositions, and filters."""
    _scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    payloads = _artifact_payloads()
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    pkg = _build_synthetic_package(cfg_sha=cfg_sha, artifact_bytes=payloads)

    er_bytes = DbplEvidenceReadinessInput(
        case_id=_CASE_ID,
        run_id=_RUN_ID,
        config_sha256=cfg_sha,
        assembly_provenance=prov,
        package=pkg,
        artifact_bytes=payloads,
    )
    annex_bytes = build_dbpl_evidence_readiness_annex(
        er_bytes,
        scenario_variant=_CASE_ID,
        scenario_config=norm_cfg,
    )
    assert annex_bytes.verification_state == "byte_verified"
    assert annex_bytes.n_not_applicable == 1
    assert annex_bytes.n_not_run == 1
    assert annex_bytes.n_deferred == 1
    assert annex_bytes.n_missing == 1
    assert annex_bytes.n_draft == 16
    assert annex_bytes.n_restricted_sources_filtered == 1
    assert [s.source_id for s in annex_bytes.visible_sources] == ["source:public"]
    assert annex_bytes.review_state.open_blocking_findings == 1
    assert annex_bytes.conditions_precedent[0].name == (
        "Complete external met-mast calibration."
    )

    er_meta = DbplEvidenceReadinessInput(
        case_id=_CASE_ID,
        run_id=_RUN_ID,
        config_sha256=cfg_sha,
        assembly_provenance=prov,
        package=pkg,
        artifact_bytes=None,
    )
    annex_meta = build_dbpl_evidence_readiness_annex(
        er_meta,
        scenario_variant=_CASE_ID,
        scenario_config=norm_cfg,
    )
    assert annex_meta.verification_state == "metadata_only"


def test_fail_closed_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse absent, wrong-digest, forged-completion, grade/approval-escalated, or leaky inputs."""
    scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    result = _synthetic_result(cfg_sha)
    base_inp = _make_readiness_input(cfg_sha=cfg_sha)

    # 1. Enabled in emitter with absent evidence_readiness_input refuses BEFORE sensitivity runs.
    called_sensitivity = False

    def _boom_sensitivity(*args: Any, **kwargs: Any) -> ReportSensitivityBundle:
        nonlocal called_sensitivity
        called_sensitivity = True
        raise AssertionError("sensitivity should not run on absent readiness input")

    with pytest.raises(DbplEvidenceReadinessError, match="not supplied"):
        emit_lender_report_from_pipeline(
            result,
            scenario_path,
            tmp_path / "missing_inp.html",
            require_pdf=False,
            sensitivity_computer=_boom_sensitivity,
            dbpl_evidence_readiness={"enabled": True},
            evidence_readiness_input=None,
        )
    assert called_sensitivity is False

    # 2. Wrong scenario_variant / case_id.
    with pytest.raises(DbplEvidenceReadinessError, match="case_id"):
        build_dbpl_evidence_readiness_annex(
            base_inp,
            scenario_variant="other_case",
            scenario_config=norm_cfg,
        )

    # 3. Wrong run_id in run_manifest.
    bad_manifest = dict(result["run_manifest"], run_id="run-wrong-999")
    with pytest.raises(DbplEvidenceReadinessError, match="run_id"):
        build_dbpl_evidence_readiness_annex(
            base_inp,
            scenario_variant=_CASE_ID,
            run_manifest=bad_manifest,
            scenario_config=norm_cfg,
        )

    # 4. Mutated scenario_config digest mismatch.
    mutated_cfg = copy.deepcopy(norm_cfg)
    mutated_cfg["project"]["capacity_mw"] = 75.0
    with pytest.raises(DbplEvidenceReadinessError, match="Provenance binding failed"):
        build_dbpl_evidence_readiness_annex(
            base_inp,
            scenario_variant=_CASE_ID,
            scenario_config=mutated_cfg,
        )

    # 5. Tampered artifact bytes SHA-256 mismatch.
    tampered_bytes = base_inp.model_copy(
        update={
            "artifact_bytes": {
                "evidence_bundle": b"tampered",
                "finance_summary": _artifact_payloads()["finance_summary"],
            }
        }
    )
    with pytest.raises(DbplEvidenceReadinessError, match="SHA-256 mismatch"):
        build_dbpl_evidence_readiness_annex(tampered_bytes, scenario_config=norm_cfg)

    # 6. Claimed byte_verified without bytes.
    fake_byte_claim = base_inp.model_copy(
        update={
            "artifact_bytes": None,
            "claimed_verification_state": "byte_verified",
        }
    )
    with pytest.raises(DbplEvidenceReadinessError, match="claimed_verification_state"):
        build_dbpl_evidence_readiness_annex(fake_byte_claim, scenario_config=norm_cfg)

    # 7. Missing required sub-states when package is omitted.
    for missing_field in ("review_state", "hold_state", "distribution"):
        with pytest.raises(DbplEvidenceReadinessError, match="required"):
            build_dbpl_evidence_readiness_annex(
                base_inp.model_copy(update={missing_field: None}),
                scenario_config=norm_cfg,
            )

    # 8. Forged heading-only completion (complete + has_substantive_evidence=False, #2144).
    forged_bindings = list(base_inp.section_bindings)
    first_complete_idx = next(
        i for i, b in enumerate(forged_bindings) if b.status == "complete"
    )
    forged_bindings[first_complete_idx] = forged_bindings[
        first_complete_idx
    ].model_copy(update={"has_substantive_evidence": False})
    with pytest.raises(DbplEvidenceReadinessError, match="failed closed"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "section_bindings": tuple(forged_bindings),
                    "completeness_binding": None,
                }
            ),
            scenario_config=norm_cfg,
        )

    # 9. Forged review acceptance against open blockers / incomplete / metadata_only.
    forged_review = base_inp.model_copy(
        update={
            "review_state": DeclaredReviewState(
                overall_status=ReviewStatus.INDEPENDENTLY_ACCEPTED,
                declared_by="Forger",
                summary="Claimed complete acceptance.",
                open_blocking_findings=0,
            )
        }
    )
    with pytest.raises(DbplEvidenceReadinessError, match="independently_accepted"):
        build_dbpl_evidence_readiness_annex(forged_review, scenario_config=norm_cfg)

    # 10. Grade escalation and approval resolution (direct + package paths).
    with pytest.raises(DbplEvidenceReadinessError, match="grade escalation"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "hold_state": base_inp.hold_state.model_copy(  # type: ignore[union-attr]
                        update={"achieved_grade": AchievedGrade.SCREENING}
                    )
                }
            ),
            scenario_config=norm_cfg,
        )
    with pytest.raises(DbplEvidenceReadinessError, match="grade escalation"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "claimed_section_grades": {
                        "executive_investment_thesis": SectionAchievedGrade.SCREENING
                    }
                }
            ),
            scenario_config=norm_cfg,
        )
    with pytest.raises(DbplEvidenceReadinessError, match="approval/release"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "hold_state": base_inp.hold_state.model_copy(  # type: ignore[union-attr]
                        update={"release_status": PackageReleaseStatus.AUTHORIZED}
                    )
                }
            ),
            scenario_config=norm_cfg,
        )
    with pytest.raises(DbplEvidenceReadinessError, match="approval resolution"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "hold_state": base_inp.hold_state.model_copy(  # type: ignore[union-attr]
                        update={"approval_resolved": True}
                    )
                }
            ),
            scenario_config=norm_cfg,
        )

    payloads = _artifact_payloads()
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    valid_pkg = _build_synthetic_package(
        cfg_sha=cfg_sha,
        artifact_bytes=payloads,
    )
    bad_pkg_grade = valid_pkg.model_copy(
        update={"achieved_grade": AchievedGrade.SCREENING}
    )
    # Bypass Pydantic input coercion via model_construct to prove annex defense-in-depth.
    bad_grade_input = DbplEvidenceReadinessInput.model_construct(
        case_id=_CASE_ID,
        run_id=_RUN_ID,
        config_sha256=cfg_sha,
        assembly_provenance=prov,
        section_bindings=(),
        completeness_binding=None,
        package=bad_pkg_grade,
        artifact_bytes=None,
        surface_kpis=None,
        deferred_sections=(),
        review_state=None,
        hold_state=None,
        distribution=None,
        sources=(),
        conditions_precedent=(),
        evidence_gaps=(),
        claimed_verification_state=None,
        claimed_section_grades={},
    )
    with pytest.raises(DbplEvidenceReadinessError, match="achieved_grade"):
        build_dbpl_evidence_readiness_annex(bad_grade_input, scenario_config=norm_cfg)

    bad_pkg_rel = valid_pkg.model_copy(
        update={
            "package_release": valid_pkg.package_release.model_copy(
                update={"status": PackageReleaseStatus.AUTHORIZED}
            )
        }
    )
    bad_rel_input = bad_grade_input.model_copy(update={"package": bad_pkg_rel})
    with pytest.raises(DbplEvidenceReadinessError, match="release_status"):
        build_dbpl_evidence_readiness_annex(bad_rel_input, scenario_config=norm_cfg)

    # 11. HOLD weakening / withdrawal.
    with pytest.raises(DbplEvidenceReadinessError, match="hold_active=False"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "completeness_binding": None,
                    "hold_state": base_inp.hold_state.model_copy(  # type: ignore[union-attr]
                        update={"hold_active": False}
                    ),
                }
            ),
            scenario_config=norm_cfg,
        )
    with pytest.raises(DbplEvidenceReadinessError, match="surviving_holds"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "hold_state": base_inp.hold_state.model_copy(  # type: ignore[union-attr]
                        update={"surviving_holds": ("F-5", "#1110")}
                    )
                }
            ),
            scenario_config=norm_cfg,
        )

    # 12. Non-distributable / restricted distribution boundary.
    with pytest.raises(DbplEvidenceReadinessError, match="non-distributable"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "distribution": base_inp.distribution.model_copy(  # type: ignore[union-attr]
                        update={"distributable": False}
                    )
                }
            ),
            scenario_config=norm_cfg,
        )
    with pytest.raises(DbplEvidenceReadinessError, match="restricted distribution"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "distribution": base_inp.distribution.model_copy(  # type: ignore[union-attr]
                        update={"distribution_class": ConfidentialityClass.RESTRICTED}
                    )
                }
            ),
            scenario_config=norm_cfg,
        )
    bad_src = list(base_inp.sources)
    bad_src[1] = bad_src[1].model_copy(
        update={"disclosure_action": DisclosureAction.INCLUDE}
    )
    with pytest.raises(DbplEvidenceReadinessError, match="disclosure_action='include'"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(update={"sources": tuple(bad_src)}),
            scenario_config=norm_cfg,
        )
    del monkeypatch


def test_zero_evaluator_calls_invariant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proof of zero evaluator/pipeline calls when building and rendering the annex."""
    scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    result = _synthetic_result(cfg_sha)
    er_input = _make_readiness_input(cfg_sha=cfg_sha)

    eval_calls: list[str] = []

    def _forbidden_eval(*args: Any, **kwargs: Any) -> Any:
        eval_calls.append("called")
        raise AssertionError("Evaluator must never be called by #2120 annex projection")

    monkeypatch.setattr(eval_v14, "evaluate_with_overrides", _forbidden_eval)
    monkeypatch.setattr(pipe_v14, "run_v14_pipeline", _forbidden_eval)
    monkeypatch.setattr(pipe_svc, "run_finance_case", _forbidden_eval)

    annex = build_dbpl_evidence_readiness_annex(
        er_input,
        scenario_variant=_CASE_ID,
        run_manifest=result["run_manifest"],
        scenario_config=norm_cfg,
    )
    assert isinstance(annex, DbplEvidenceReadinessAnnex)

    out = emit_lender_report_from_pipeline(
        result,
        scenario_path,
        tmp_path / "zero_eval" / "lender_report.html",
        capital_risk_not_run="not run: synthetic test",
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: synthetic test",
        dbpl_evidence_readiness={"enabled": True},
        evidence_readiness_input=er_input,
    )
    assert out.pdf_path is not None and out.pdf_path.exists()
    assert eval_calls == []


def test_run_full_pipeline_v14_cli_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI wiring keeps dbpl.evidence_readiness off under emit_all and fails closed when enabled."""
    scenario_path, _norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    base_raw = yaml.safe_load(
        (_REPO_ROOT / "conf" / "run_full_pipeline_v14.yaml").read_text(encoding="utf-8")
    )
    base_raw.pop("defaults", None)
    base_raw.pop("hydra", None)

    monkeypatch.setattr(
        run_full_pipeline_v14,
        "run_v14_pipeline",
        lambda **_kwargs: _synthetic_result(cfg_sha),
    )

    # Case A: emit_all=True keeps dbpl.evidence_readiness.enabled=False when default/false.
    seen_settings: list[DbplEvidenceReadinessSettings] = []

    def _spy_emitter(
        result: Mapping[str, Any],
        scenario_config_path: str | Path,
        output_html_path: str | Path,
        **kwargs: Any,
    ) -> Any:
        from app.reports.lender_report_emit import LenderReportOutput

        del result, scenario_config_path
        seen_settings.append(kwargs["dbpl_evidence_readiness"])
        out_html = Path(output_html_path)
        out_html.parent.mkdir(parents=True, exist_ok=True)
        out_html.write_text("<html><body>ok</body></html>", encoding="utf-8")
        return LenderReportOutput(
            html_path=out_html,
            pdf_path=None,
            pdf_not_written="test spy",
            sections_not_run=(),
        )

    import app.reports.lender_report_emit as lr_emit

    monkeypatch.setattr(lr_emit, "emit_lender_report_from_pipeline", _spy_emitter)

    cfg_off = copy.deepcopy(base_raw)
    cfg_off["config"] = str(scenario_path)
    cfg_off["export_dir"] = str(tmp_path / "cli_off")
    cfg_off["write_artifacts"] = True
    cfg_off["emit_all"] = True
    cfg_off["emit_tornado"] = False
    cfg_off["emit_morris"] = False
    cfg_off["emit_pawn"] = False
    cfg_off["emit_capital_risk_report"] = False
    cfg_off["emit_grid_screen"] = False
    cfg_off["emit_comparison_pack"] = False
    cfg_off["emit_executive_workbook"] = False
    cfg_off["emit_integrated_portfolio"] = False
    cfg_off["emit_joint_spv"] = False
    cfg_off["emit_accounting"] = False
    cfg_off["emit_shared_bess"] = False
    cfg_off["emit_interaction_grid"] = False
    cfg_off["emit_tech_comparison"] = False
    cfg_off["emit_lender_report"] = None
    run_full_pipeline_v14.cli.__wrapped__(OmegaConf.create(cfg_off))
    assert seen_settings == [DbplEvidenceReadinessSettings(enabled=False)]
    capsys.readouterr()

    # Case B: explicit enabled=True under emit_all fails closed instead of swallowing error.
    monkeypatch.undo()
    monkeypatch.setattr(
        run_full_pipeline_v14,
        "run_v14_pipeline",
        lambda **_kwargs: _synthetic_result(cfg_sha),
    )
    cfg_on = copy.deepcopy(cfg_off)
    cfg_on["export_dir"] = str(tmp_path / "cli_on")
    cfg_on["lender_report"]["dbpl"]["evidence_readiness"]["enabled"] = True
    with pytest.raises(SystemExit) as exc_info:
        run_full_pipeline_v14.cli.__wrapped__(OmegaConf.create(cfg_on))
    assert exc_info.value.code == 1
    stdout = capsys.readouterr().out
    payload = json.loads(stdout)
    assert payload["error_type"] == "DbplEvidenceReadinessError"
