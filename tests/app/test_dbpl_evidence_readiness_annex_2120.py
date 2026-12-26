"""Focused acceptance and fail-closed tests for #2120 DBPL evidence-readiness annex."""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

import pytest
import yaml
from omegaconf import OmegaConf

import analytics.evaluation_v14 as eval_v14
import analytics.pipeline_v14_enhanced as pipe_v14
import app.services.pipeline_service as pipe_svc
import run_full_pipeline_v14
from analytics.emit_selection import validate_emitter_config_placement
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.feasibility_report_contract.editorial_projection import (
    REGISTER_IDS,
    EditorialRegisterDisposition,
    EditorialRegisterProjection,
)
from analytics.feasibility_report_contract.editorial_scorecard import (
    MANDATORY_HOLD_GATES,
    EditorialHandoverManifest,
    SectionCrosswalk,
    SectionCrosswalkRow,
)
from analytics.feasibility_report_contract.package import FeasibilityReportPackage
from analytics.feasibility_report_contract.records import (
    ActorRecord,
    ActorRegister,
    ArtifactDisclosureBinding,
    ArtifactManifest,
    ArtifactRecord,
    AssumptionRegister,
    CanonicalValue,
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
    OutputReference,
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
    OutputClass,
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
    ValueType,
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
    ASSEMBLY_PROVENANCE_ATTACHMENT,
    AssemblyProvenance,
    ProvenanceMismatchError,
    RunIdentity,
    build_assembly_provenance,
    canonical_assembly_provenance,
    config_sha256,
    sha256_bytes,
    verify_surface_provenance_alignment,
)
from app.reports.dbpl import DbplDependencyError, render_dbpl_pdf
from app.reports.dbpl_evidence_readiness import (
    ANNEX_HEADING,
    DbplEditorialPreparationInput,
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
    enrich_annex_with_report_context,
    settings_from_config,
)
from app.reports.lender_report_emit import (
    dbpl_furniture_for,
    emit_lender_report_from_pipeline,
    to_dbpl_print_html,
)
from app.reports.renderer import render_report_html
from app.reports.report_model import (
    CpChecklistBlock,
    CpItemRow,
    EvidenceBlock,
    EvidenceScoreBlock,
)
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
            "interest_deductibility": True,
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

    # Explicit enabled=True when lender report is inactive must fail closed.
    inactive_lr_explicit_off = copy.deepcopy(default_cfg)
    inactive_lr_explicit_off["emit_lender_report"] = False
    inactive_lr_explicit_off["lender_report"]["dbpl"]["evidence_readiness"][
        "enabled"
    ] = True
    with pytest.raises(ValueError, match="requires an active lender report"):
        validate_emitter_config_placement(inactive_lr_explicit_off, {})

    inactive_lr_no_emit_all = copy.deepcopy(default_cfg)
    inactive_lr_no_emit_all["emit_all"] = False
    inactive_lr_no_emit_all["emit_lender_report"] = None
    inactive_lr_no_emit_all["lender_report"]["dbpl"]["evidence_readiness"][
        "enabled"
    ] = True
    with pytest.raises(ValueError, match="requires an active lender report"):
        validate_emitter_config_placement(inactive_lr_no_emit_all, {})

    inactive_no_write = copy.deepcopy(default_cfg)
    inactive_no_write["emit_all"] = True
    inactive_no_write["write_artifacts"] = False
    inactive_no_write["emit_lender_report"] = None
    inactive_no_write["lender_report"]["dbpl"]["evidence_readiness"]["enabled"] = True
    with pytest.raises(ValueError, match="requires an active lender report"):
        validate_emitter_config_placement(inactive_no_write, {})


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
    pymupdf: Any = pytest.importorskip("pymupdf")
    for output in (out_omitted, out_false):
        assert output.pdf_path is not None
        with pymupdf.open(str(output.pdf_path)) as doc:
            assert doc.embfile_names() == []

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


def test_normal_emitter_integration_and_full_extra_pdf_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opt-in emitter produces provenance-aligned HTML, receipt, and readable styled DBPL PDF."""
    scenario_path, _norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    result = _synthetic_result(cfg_sha)
    er_input = _make_readiness_input(cfg_sha=cfg_sha, with_bytes=True, shuffle=True)

    from weasyprint import HTML

    original_write = HTML.write_pdf
    print_calls: list[int] = []

    def count_write(self: Any, *args: Any, **kwargs: Any) -> bytes:
        print_calls.append(1)
        return original_write(self, *args, **kwargs)

    monkeypatch.setattr(HTML, "write_pdf", count_write)
    html_path = tmp_path / "enabled" / "lender_report.html"
    pdf_path = tmp_path / "enabled" / "lender_report.pdf"
    html_path.parent.mkdir()
    html_path.write_bytes(b"previous html")
    pdf_path.write_bytes(b"previous pdf")
    html_path.chmod(0o640)
    pdf_path.chmod(0o600)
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
    assert html_path.stat().st_mode & 0o777 == 0o640
    assert pdf_path.stat().st_mode & 0o777 == 0o600
    assert pdf_path.exists() and pdf_path.stat().st_size > 10_000
    assert print_calls == [1]
    verify_surface_provenance_alignment(
        er_input.assembly_provenance,
        html_text=html_path.read_text(encoding="utf-8"),
        pdf_bytes=pdf_path.read_bytes(),
    )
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

    pymupdf: Any = pytest.importorskip("pymupdf")
    doc: Any = pymupdf.open(str(pdf_path))
    try:
        assert doc.embfile_names() == [ASSEMBLY_PROVENANCE_ATTACHMENT]
        attachment = doc.embfile_get(ASSEMBLY_PROVENANCE_ATTACHMENT)
        assert attachment == canonical_assembly_provenance(er_input.assembly_provenance)
        for secret in _SECRET_TOKENS:
            assert secret.encode("utf-8") not in attachment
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
    assert "substantive_bound" in normalized_text.replace("_ ", "_")
    assert "limited" in normalized_text
    assert "src:public-grid-01" in normalized_text.replace("- ", "-")
    assert "Public Grid Interconnection Baseline Guideline" in normalized_text
    assert "3 restricted/non-public source reference(s) filtered" in normalized_text
    assert "Independent wind met-mast validation" in normalized_text

    # Canonical section titles must appear in exact taxonomy order within annex text.
    annex_start = normalized_text.index(ANNEX_HEADING)
    annex_text = (
        normalized_text[annex_start:]
        .replace("/ ", "/")
        .replace("- ", "-")
        .replace("_ ", "_")
    )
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

    pymupdf: Any = pytest.importorskip("pymupdf")
    doc: Any = pymupdf.open(stream=pdf_res.pdf, filetype="pdf")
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
    """CLI wiring keeps dbpl.evidence_readiness off under emit_all and defaults honestly when enabled."""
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
    seen_inputs: list[Optional[DbplEvidenceReadinessInput]] = []

    def _spy_emitter(
        result: Mapping[str, Any],
        scenario_config_path: str | Path,
        output_html_path: str | Path,
        **kwargs: Any,
    ) -> Any:
        from app.reports.lender_report_emit import LenderReportOutput

        del result, scenario_config_path
        seen_settings.append(kwargs["dbpl_evidence_readiness"])
        seen_inputs.append(kwargs.get("evidence_readiness_input"))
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
    assert seen_inputs == [None]
    capsys.readouterr()

    # Case B: explicit enabled=True under emit_all succeeds cleanly by passing an
    # honest NOT_REVIEWED / UNGRADED / HOLD default DbplEvidenceReadinessInput (#2871),
    # while direct emit_lender_report_from_pipeline calls without input still fail closed.
    seen_settings.clear()
    seen_inputs.clear()
    cfg_on = copy.deepcopy(cfg_off)
    cfg_on["export_dir"] = str(tmp_path / "cli_on")
    cfg_on["lender_report"]["dbpl"]["evidence_readiness"]["enabled"] = True
    run_full_pipeline_v14.cli.__wrapped__(OmegaConf.create(cfg_on))
    assert seen_settings == [DbplEvidenceReadinessSettings(enabled=True)]
    assert len(seen_inputs) == 1
    er_input = seen_inputs[0]
    assert isinstance(er_input, DbplEvidenceReadinessInput)
    assert er_input.hold_state is not None
    assert er_input.hold_state.hold_active is True
    assert set(HOLD_UNION).issubset(set(er_input.hold_state.surviving_holds))
    assert er_input.hold_state.achieved_grade is AchievedGrade.UNGRADED
    assert er_input.hold_state.release_status is PackageReleaseStatus.HOLD
    assert er_input.hold_state.approval_resolved is False
    assert er_input.review_state is not None
    assert er_input.review_state.overall_status is ReviewStatus.NOT_REVIEWED
    capsys.readouterr()

    monkeypatch.undo()
    with pytest.raises(DbplEvidenceReadinessError):
        emit_lender_report_from_pipeline(
            _synthetic_result(cfg_sha),
            scenario_path,
            tmp_path / "direct_missing" / "lender_report.html",
            require_pdf=False,
            sensitivity_computer=_stub_sensitivity,
            dbpl_evidence_readiness={"enabled": True},
            evidence_readiness_input=None,
        )


def test_round2_package_override_and_surface_kpi_integrity(tmp_path: Path) -> None:
    """Forbid caller overrides alongside FeasibilityReportPackage and enforce KPI parity."""
    _scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    payloads = _artifact_payloads()
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    pkg = _build_synthetic_package(cfg_sha=cfg_sha, artifact_bytes=payloads)
    direct_inp = _make_readiness_input(cfg_sha=cfg_sha)

    pkg_with_output = pkg.model_copy(
        update={
            "sections": (
                pkg.sections[0].model_copy(
                    update={"output_references": ("kpi:equity_irr",)}
                ),
                *pkg.sections[1:],
            ),
            "capability_registry": CapabilityRegistry(
                records=(
                    pkg.capability_registry.records[0].model_copy(
                        update={"output_ids": ("kpi:equity_irr",)}
                    ),
                    *pkg.capability_registry.records[1:],
                )
            ),
            "claim_register": ClaimRegister(
                records=(
                    pkg.claim_register.records[0].model_copy(
                        update={"output_ids": ("kpi:equity_irr",)}
                    ),
                    *pkg.claim_register.records[1:],
                )
            ),
            "output_register": OutputRegister(
                records=(
                    OutputReference(
                        output_id="kpi:equity_irr",
                        report_id="report:2120",
                        run_id=_RUN_ID,
                        section_ids=("executive_investment_thesis",),
                        producing_contract="DBAY-FIN-001",
                        producing_version="v15.6.1",
                        output_class=OutputClass.CANONICAL,
                        locator="summary.json#equity_irr",
                        value=CanonicalValue(
                            value_type=ValueType.DECIMAL,
                            value="0.145",
                            unit="fraction",
                        ),
                        derivation_ids=(),
                    ),
                )
            ),
        }
    )

    override_cases: dict[str, Any] = {
        "review_state": direct_inp.review_state,
        "hold_state": direct_inp.hold_state,
        "distribution": direct_inp.distribution,
        "sources": direct_inp.sources,
        "conditions_precedent": direct_inp.conditions_precedent,
        "evidence_gaps": direct_inp.evidence_gaps,
        "section_bindings": direct_inp.section_bindings,
        "deferred_sections": direct_inp.deferred_sections,
        "completeness_binding": direct_inp.completeness_binding,
    }
    for field_name, override_val in override_cases.items():
        bad_inp = DbplEvidenceReadinessInput(
            case_id=_CASE_ID,
            run_id=_RUN_ID,
            config_sha256=cfg_sha,
            assembly_provenance=prov,
            package=pkg,
            **{field_name: override_val},
        )
        with pytest.raises(
            DbplEvidenceReadinessError, match="cannot combine FeasibilityReportPackage"
        ):
            build_dbpl_evidence_readiness_annex(bad_inp, scenario_config=norm_cfg)

    # Matching cross-surface and package OutputReference KPIs succeed.
    matching_kpi_inp = DbplEvidenceReadinessInput(
        case_id=_CASE_ID,
        run_id=_RUN_ID,
        config_sha256=cfg_sha,
        assembly_provenance=prov,
        package=pkg_with_output,
        surface_kpis={
            "html": {"equity_irr": 0.145},
            "pdf": {"equity_irr": 0.145},
        },
    )
    annex_ok = build_dbpl_evidence_readiness_annex(
        matching_kpi_inp, scenario_config=norm_cfg
    )
    assert annex_ok.case_id == _CASE_ID

    # Cross-surface drift and package output drift fail closed.
    drift_surface = matching_kpi_inp.model_copy(
        update={
            "surface_kpis": {
                "html": {"equity_irr": 0.145},
                "pdf": {"equity_irr": 0.199},
            }
        }
    )
    with pytest.raises(DbplEvidenceReadinessError, match="cross-surface drift"):
        build_dbpl_evidence_readiness_annex(drift_surface, scenario_config=norm_cfg)

    drift_pkg = matching_kpi_inp.model_copy(
        update={"surface_kpis": {"pdf": {"equity_irr": 0.250}}}
    )
    with pytest.raises(
        DbplEvidenceReadinessError,
        match="disagrees with FeasibilityReportPackage output",
    ):
        build_dbpl_evidence_readiness_annex(drift_pkg, scenario_config=norm_cfg)


def test_round2_confidentiality_ceiling_and_multi_artifact_folding(
    tmp_path: Path,
) -> None:
    """Enforce confidentiality ceiling ordering, deterministic selection, and strictest disclosure."""
    _scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    payloads = _artifact_payloads()
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    pkg = _build_synthetic_package(cfg_sha=cfg_sha, artifact_bytes=payloads)
    taxonomy_names = load_feasibility_taxonomy().section_names
    applicable_ids = tuple(s for i, s in enumerate(taxonomy_names) if i != 15)

    # 1a. Deterministic most-public selection (PUBLIC preferred over INTERNAL).
    base_ctrl = pkg.distribution_register.records[0]
    public_src = pkg.source_register.records[0]
    multi_src = public_src.model_copy(
        update={
            "source_id": "source:multi-bound",
            "title": "SENSITIVE_MULTI_BOUND_2120",
            "confidentiality": ConfidentialityClass.INTERNAL,
            "publication_permitted": False,
        }
    )
    public_ctrl = base_ctrl.model_copy(
        update={
            "distribution_id": "dist:pkg-public",
            "artifact_ids": ("finance_summary",),
            "distribution_class": ConfidentialityClass.PUBLIC,
            "disclosure_bindings": (),
        }
    )
    pkg_updated_sections = tuple(
        (
            sec.model_copy(
                update={
                    "source_ids": (
                        "source:public",
                        "source:restricted",
                        "source:multi-bound",
                    )
                }
            )
            if sec.section_id in applicable_ids
            else sec
        )
        for sec in pkg.sections
    )
    pkg_updated_artifacts = tuple(
        art.model_copy(
            update={
                "source_ids": (
                    ("source:public",)
                    if art.artifact_id == "finance_summary"
                    else ("source:public", "source:restricted", "source:multi-bound")
                ),
                "confidentiality": (
                    ConfidentialityClass.PUBLIC
                    if art.artifact_id == "finance_summary"
                    else art.confidentiality
                ),
            }
        )
        for art in pkg.artifact_manifest.records
    )
    pkg_public_pref = pkg.model_copy(
        update={
            "sections": pkg_updated_sections,
            "source_register": SourceRegister(
                records=(
                    pkg.source_register.records[0],
                    pkg.source_register.records[1],
                    multi_src,
                )
            ),
            "artifact_manifest": ArtifactManifest(records=pkg_updated_artifacts),
            "run_manifest": pkg.run_manifest.model_copy(
                update={
                    "source_ids": (
                        "source:public",
                        "source:restricted",
                        "source:multi-bound",
                    )
                }
            ),
            "distribution_register": DistributionRegister(
                records=(
                    base_ctrl.model_copy(
                        update={
                            "disclosure_bindings": (
                                *base_ctrl.disclosure_bindings,
                                ArtifactDisclosureBinding(
                                    artifact_id="evidence_bundle",
                                    source_id="source:multi-bound",
                                    action=DisclosureAction.OMIT,
                                    reason="Multi-bound internal source omitted.",
                                    validation_id="val:1",
                                ),
                            )
                        }
                    ),
                    public_ctrl,
                )
            ),
        }
    )
    # Fail closed if PUBLIC distribution exposes unredacted non-public sources without bindings.
    with pytest.raises(
        DbplEvidenceReadinessError, match="without explicit redact/omit"
    ):
        build_dbpl_evidence_readiness_annex(
            DbplEvidenceReadinessInput(
                case_id=_CASE_ID,
                run_id=_RUN_ID,
                config_sha256=cfg_sha,
                assembly_provenance=prov,
                package=pkg_public_pref,
            ),
            scenario_config=norm_cfg,
        )

    # With explicit OMIT bindings on PUBLIC control, PUBLIC is selected deterministically.
    public_ctrl_redacted = public_ctrl.model_copy(
        update={
            "artifact_ids": ("finance_summary", "evidence_bundle"),
            "disclosure_bindings": (
                ArtifactDisclosureBinding(
                    artifact_id="evidence_bundle",
                    source_id="source:restricted",
                    action=DisclosureAction.OMIT,
                    reason="Restricted omitted.",
                    validation_id="val:1",
                ),
                ArtifactDisclosureBinding(
                    artifact_id="evidence_bundle",
                    source_id="source:multi-bound",
                    action=DisclosureAction.OMIT,
                    reason="Internal omitted on public distribution.",
                    validation_id="val:1",
                ),
            ),
        }
    )
    pkg_public_ok = pkg_public_pref.model_copy(
        update={
            "artifact_manifest": ArtifactManifest(
                records=tuple(
                    (
                        art.model_copy(
                            update={"confidentiality": ConfidentialityClass.PUBLIC}
                        )
                        if art.artifact_id == "evidence_bundle"
                        else art
                    )
                    for art in pkg_updated_artifacts
                )
            ),
            "distribution_register": DistributionRegister(
                records=(base_ctrl, public_ctrl_redacted)
            ),
        }
    )
    annex_pub = build_dbpl_evidence_readiness_annex(
        DbplEvidenceReadinessInput(
            case_id=_CASE_ID,
            run_id=_RUN_ID,
            config_sha256=cfg_sha,
            assembly_provenance=prov,
            package=pkg_public_ok,
        ),
        scenario_config=norm_cfg,
    )
    assert annex_pub.distribution.distribution_class is ConfidentialityClass.PUBLIC
    assert [s.source_id for s in annex_pub.visible_sources] == ["source:public"]
    assert annex_pub.n_restricted_sources_filtered == 2

    # 1b. Strictest-wins multi-artifact disclosure folding (OMIT overrides INCLUDE).
    pkg_multi = pkg_public_pref.model_copy(
        update={
            "source_register": SourceRegister(
                records=(
                    pkg.source_register.records[0],
                    pkg.source_register.records[1],
                    multi_src.model_copy(update={"publication_permitted": True}),
                )
            ),
            "artifact_manifest": ArtifactManifest(
                records=tuple(
                    art.model_copy(
                        update={
                            "source_ids": (
                                "source:public",
                                "source:restricted",
                                "source:multi-bound",
                            )
                        }
                    )
                    for art in pkg_updated_artifacts
                )
            ),
            "distribution_register": DistributionRegister(
                records=(
                    base_ctrl.model_copy(
                        update={
                            "disclosure_bindings": (
                                ArtifactDisclosureBinding(
                                    artifact_id="evidence_bundle",
                                    source_id="source:restricted",
                                    action=DisclosureAction.OMIT,
                                    reason="Restricted source omitted.",
                                    validation_id="val:1",
                                ),
                                ArtifactDisclosureBinding(
                                    artifact_id="evidence_bundle",
                                    source_id="source:multi-bound",
                                    action=DisclosureAction.OMIT,
                                    reason="Omit from evidence bundle.",
                                    validation_id="val:1",
                                ),
                                ArtifactDisclosureBinding(
                                    artifact_id="finance_summary",
                                    source_id="source:multi-bound",
                                    action=DisclosureAction.INCLUDE,
                                    reason="Attempt include on second artifact.",
                                ),
                            )
                        }
                    ),
                )
            ),
        }
    )
    annex_multi = build_dbpl_evidence_readiness_annex(
        DbplEvidenceReadinessInput(
            case_id=_CASE_ID,
            run_id=_RUN_ID,
            config_sha256=cfg_sha,
            assembly_provenance=prov,
            package=pkg_multi,
        ),
        scenario_config=norm_cfg,
    )
    assert [s.source_id for s in annex_multi.visible_sources] == ["source:public"]
    assert annex_multi.n_restricted_sources_filtered == 2

    # 2. Ambiguous non-restricted controls at same most-public tier must fail closed.
    pkg_ambiguous = pkg.model_copy(
        update={
            "distribution_register": DistributionRegister(
                records=(
                    base_ctrl,
                    base_ctrl.model_copy(update={"distribution_id": "dist:pkg-dup"}),
                )
            )
        }
    )
    with pytest.raises(
        DbplEvidenceReadinessError,
        match="ambiguous non-restricted distribution controls",
    ):
        build_dbpl_evidence_readiness_annex(
            DbplEvidenceReadinessInput(
                case_id=_CASE_ID,
                run_id=_RUN_ID,
                config_sha256=cfg_sha,
                assembly_provenance=prov,
                package=pkg_ambiguous,
            ),
            scenario_config=norm_cfg,
        )

    # 3. Source exceeding INTERNAL ceiling (CONFIDENTIAL, even publication_permitted=True):
    #    filtered when disclosure_action is None, refused when disclosure_action=INCLUDE.
    direct = _make_readiness_input(cfg_sha=cfg_sha)
    conf_src = DeclaredSourceReference(
        source_id="src:conf-unredacted",
        title="CONFIDENTIAL_ABOVE_INTERNAL_2120",
        section_ids=("executive_investment_thesis",),
        confidentiality=ConfidentialityClass.CONFIDENTIAL,
        publication_permitted=True,
        locator="docs/confidential/secret_above_internal.md",
        disclosure_action=None,
    )
    annex_ceiling = build_dbpl_evidence_readiness_annex(
        direct.model_copy(update={"sources": (conf_src,)}),
        scenario_config=norm_cfg,
    )
    assert annex_ceiling.visible_sources == ()
    assert annex_ceiling.n_restricted_sources_filtered == 1

    with pytest.raises(
        DbplEvidenceReadinessError, match="cannot declare disclosure_action='include'"
    ):
        build_dbpl_evidence_readiness_annex(
            direct.model_copy(
                update={
                    "sources": (
                        conf_src.model_copy(
                            update={"disclosure_action": DisclosureAction.INCLUDE}
                        ),
                    )
                }
            ),
            scenario_config=norm_cfg,
        )


def test_round2_review_consistency_and_unproduced_inheritance(tmp_path: Path) -> None:
    """Unproduced sections stay NOT_REVIEWED; per-section & overall acceptance checks align."""
    _scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    base_inp = _make_readiness_input(cfg_sha=cfg_sha, with_bytes=True)
    assert base_inp.review_state is not None

    # 1. Under overall_status=SELF_CHECKED, missing/not_run/deferred sections lacking explicit
    #    section_reviews must stay NOT_REVIEWED (never inherit SELF_CHECKED).
    self_checked_inp = base_inp.model_copy(
        update={
            "review_state": base_inp.review_state.model_copy(
                update={"overall_status": ReviewStatus.SELF_CHECKED}
            )
        }
    )
    annex_sc = build_dbpl_evidence_readiness_annex(
        self_checked_inp, scenario_config=norm_cfg
    )
    by_disp: dict[str, list[ReviewStatus]] = {}
    for row in annex_sc.sections:
        by_disp.setdefault(row.disposition, []).append(row.review_status)
    assert all(s is ReviewStatus.NOT_REVIEWED for s in by_disp["deferred"])
    assert all(s is ReviewStatus.NOT_REVIEWED for s in by_disp["not_run"])
    assert by_disp["not_applicable"] == [ReviewStatus.NOT_REQUIRED]
    assert all(s is ReviewStatus.SELF_CHECKED for s in by_disp["draft"])

    # 2. Per-section INDEPENDENTLY_ACCEPTED refused on draft, not_applicable, and metadata_only.
    draft_sec = next(r.section for r in annex_sc.sections if r.disposition == "draft")
    na_sec = next(
        r.section for r in annex_sc.sections if r.disposition == "not_applicable"
    )
    complete_sec = next(
        r.section for r in annex_sc.sections if r.disposition == "complete"
    )

    for bad_sec in (draft_sec, na_sec):
        with pytest.raises(
            DbplEvidenceReadinessError, match="cannot claim independently_accepted"
        ):
            build_dbpl_evidence_readiness_annex(
                base_inp.model_copy(
                    update={
                        "review_state": DeclaredReviewState(
                            overall_status=ReviewStatus.INDEPENDENT_REVIEW_PENDING,
                            declared_by="Coordinator",
                            summary="HOLD active.",
                            open_blocking_findings=0,
                            section_reviews=(
                                SectionReviewEntry(
                                    section=bad_sec,
                                    review_status=ReviewStatus.INDEPENDENTLY_ACCEPTED,
                                ),
                            ),
                        )
                    }
                ),
                scenario_config=norm_cfg,
            )

    # Complete section cannot claim per-section INDEPENDENTLY_ACCEPTED under metadata_only.
    with pytest.raises(DbplEvidenceReadinessError, match="metadata_only verification"):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "completeness_binding": None,
                    "artifact_bytes": None,
                    "review_state": DeclaredReviewState(
                        overall_status=ReviewStatus.INDEPENDENT_REVIEW_PENDING,
                        declared_by="Coordinator",
                        summary="HOLD active.",
                        open_blocking_findings=0,
                        section_reviews=(
                            SectionReviewEntry(
                                section=complete_sec,
                                review_status=ReviewStatus.INDEPENDENTLY_ACCEPTED,
                            ),
                        ),
                    ),
                }
            ),
            scenario_config=norm_cfg,
        )

    # 3. Overall INDEPENDENTLY_ACCEPTED with all 20 sections complete+byte_verified is still
    #    refused if any section review has open blocking findings or non-accepted status.
    payloads = _artifact_payloads()
    ev_sha = sha256_bytes(payloads["evidence_bundle"])
    all_complete = tuple(
        SectionArtifactBinding(
            section=sec,
            status="complete",
            artifact_id="evidence_bundle",
            artifact_sha256=ev_sha,
            run_id=_RUN_ID,
            config_sha256=cfg_sha,
            has_substantive_evidence=True,
            reason="Substantive output bound.",
        )
        for sec in load_feasibility_taxonomy().section_names
    )
    all_complete_inp = base_inp.model_copy(
        update={
            "section_bindings": all_complete,
            "deferred_sections": (),
            "completeness_binding": None,
        }
    )
    for bad_entry in (
        SectionReviewEntry(
            section="executive_investment_thesis",
            review_status=ReviewStatus.INDEPENDENTLY_ACCEPTED,
            open_blocking_findings=1,
        ),
        SectionReviewEntry(
            section="executive_investment_thesis",
            review_status=ReviewStatus.INDEPENDENT_REVIEW_PENDING,
            open_blocking_findings=0,
        ),
    ):
        with pytest.raises(
            DbplEvidenceReadinessError, match="cannot claim independently_accepted"
        ):
            build_dbpl_evidence_readiness_annex(
                all_complete_inp.model_copy(
                    update={
                        "review_state": DeclaredReviewState(
                            overall_status=ReviewStatus.INDEPENDENTLY_ACCEPTED,
                            declared_by="Coordinator",
                            summary="HOLD active.",
                            open_blocking_findings=0,
                            section_reviews=(bad_entry,),
                        )
                    }
                ),
                scenario_config=norm_cfg,
            )


def test_round2_merged_cp_summary_and_dbpl_dependency_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Merged ReportContext CPs/flagged/evidence/score reconcile; missing DBPL stack raises."""
    scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    result = _synthetic_result(cfg_sha)
    er_input = _make_readiness_input(cfg_sha=cfg_sha)
    annex = build_dbpl_evidence_readiness_annex(
        er_input,
        scenario_variant=_CASE_ID,
        run_manifest=result["run_manifest"],
        scenario_config=norm_cfg,
    )

    case = report_case_from_pipeline_result(
        result,
        scenario_config=norm_cfg,
        scenario_variant=_CASE_ID,
        generated_at=_GENERATED_AT,
    )
    base_ctx = build_report_context_from_case(
        case,
        _stub_sensitivity(norm_cfg, result),
        assembly_provenance=er_input.assembly_provenance,
    )
    ctx_with_cp = base_ctx.model_copy(
        update={
            "cp_checklist": CpChecklistBlock(
                rows=[
                    CpItemRow(
                        name="Financial close base tax schedule check",
                        workstream="finance",
                        status="satisfied",
                        note="Duplicate already in annex should not double count.",
                    ),
                    CpItemRow(
                        name="Grid connection agreement",
                        workstream="grid",
                        status="waived",
                        waived_reason="Waived for screening.",
                    ),
                ],
                n_outstanding=0,
                n_satisfied=1,
                n_waived=1,
                missing=["Environmental clearance certificate"],
                flagged=["typo_cp_status_item"],
                is_clean=False,
                all_satisfied=False,
            ),
            "evidence": EvidenceBlock(
                rows=[],
                missing=["met_mast_uncertainty"],
                covered=0,
                total=1,
            ),
            "evidence_score": EvidenceScoreBlock(
                score=42.5,
                band="low",
                covered=2,
                total=5,
                missing=["met_mast_uncertainty"],
                coverage_pct=40.0,
                mean_covered_strength=0.5,
                rows=[],
            ),
        }
    )
    html_text = render_report_html(ctx_with_cp)
    merged = enrich_annex_with_report_context(annex, ctx_with_cp, html_text=html_text)
    # 3 original annex CPs (1 pending, 1 missing, 1 satisfied)
    # + 1 waived row + 1 missing CP + 1 flagged CP = 6 total merged CPs.
    assert len(merged.conditions_precedent) == 6
    assert (
        merged.cp_summary_line
        == "1 satisfied, 1 waived, 1 pending, 2 missing, 1 flagged"
    )
    assert any(
        cp.name == "typo_cp_status_item" and cp.status == "flagged"
        for cp in merged.conditions_precedent
    )
    assert any(
        g.section == "evidence_register" and g.item == "met_mast_uncertainty"
        for g in merged.evidence_gaps
    )
    assert merged.evidence_score_summary == (
        "Bankability evidence score: 42.5/100 (low; 2/5 material assumptions covered)"
    )

    # Explicit enabled=True must raise DbplDependencyError even when require_pdf=False.
    import app.reports.dbpl as dbpl_pkg

    def _missing_dbpl_stack(*_args: Any, **_kwargs: Any) -> Any:
        raise DbplDependencyError("weasyprint unavailable in test")

    monkeypatch.setattr(dbpl_pkg, "render_dbpl_pdf", _missing_dbpl_stack)
    with pytest.raises(DbplDependencyError, match="weasyprint unavailable"):
        emit_lender_report_from_pipeline(
            result,
            scenario_path,
            tmp_path / "dbpl_missing" / "lender_report.html",
            capital_risk_not_run="not run: synthetic test",
            require_pdf=False,
            generated_at=_GENERATED_AT,
            sensitivity_computer=_stub_sensitivity,
            recomputed_p90_builder=lambda s, r: "not run: synthetic test",
            dbpl_evidence_readiness={"enabled": True},
            evidence_readiness_input=er_input,
        )


def test_round3_package_surface_kpis_parity_and_collisions(tmp_path: Path) -> None:
    """Reject empty/asymmetric surface_kpis, enforce 1e-9 parity, and refuse short-key collisions."""
    _scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    payloads = _artifact_payloads()
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    pkg = _build_synthetic_package(cfg_sha=cfg_sha, artifact_bytes=payloads)

    pkg_with_outputs = pkg.model_copy(
        update={
            "sections": (
                pkg.sections[0].model_copy(
                    update={"output_references": ("kpi:equity_irr", "alt:equity_irr")}
                ),
                *pkg.sections[1:],
            ),
            "capability_registry": CapabilityRegistry(
                records=(
                    pkg.capability_registry.records[0].model_copy(
                        update={"output_ids": ("kpi:equity_irr", "alt:equity_irr")}
                    ),
                    *pkg.capability_registry.records[1:],
                )
            ),
            "claim_register": ClaimRegister(
                records=(
                    pkg.claim_register.records[0].model_copy(
                        update={"output_ids": ("kpi:equity_irr", "alt:equity_irr")}
                    ),
                    *pkg.claim_register.records[1:],
                )
            ),
            "output_register": OutputRegister(
                records=(
                    OutputReference(
                        output_id="kpi:equity_irr",
                        report_id="report:2120",
                        run_id=_RUN_ID,
                        section_ids=("executive_investment_thesis",),
                        producing_contract="DBAY-FIN-001",
                        producing_version="v15.6.1",
                        output_class=OutputClass.CANONICAL,
                        locator="summary.json#equity_irr",
                        value=CanonicalValue(
                            value_type=ValueType.DECIMAL,
                            value="0.145",
                            unit="fraction",
                        ),
                        derivation_ids=(),
                    ),
                    OutputReference(
                        output_id="alt:equity_irr",
                        report_id="report:2120",
                        run_id=_RUN_ID,
                        section_ids=("executive_investment_thesis",),
                        producing_contract="DBAY-FIN-001",
                        producing_version="v15.6.1",
                        output_class=OutputClass.CANONICAL,
                        locator="summary.json#alt_equity_irr",
                        value=CanonicalValue(
                            value_type=ValueType.DECIMAL,
                            value="0.118",
                            unit="fraction",
                        ),
                        derivation_ids=(),
                    ),
                )
            ),
        }
    )

    def _run_pkg(surface_kpis: Mapping[str, Mapping[str, float]]) -> Any:
        return build_dbpl_evidence_readiness_annex(
            DbplEvidenceReadinessInput(
                case_id=_CASE_ID,
                run_id=_RUN_ID,
                config_sha256=cfg_sha,
                assembly_provenance=prov,
                package=pkg_with_outputs,
                surface_kpis=surface_kpis,
            ),
            scenario_config=norm_cfg,
        )

    # 1. Empty per-surface mappings fail closed.
    empty_cases: tuple[dict[str, dict[str, float]], ...] = (
        {"html": {}, "pdf": {}},
        {"html": {"kpi:equity_irr": 0.145}, "pdf": {}},
    )
    for empty_kpis in empty_cases:
        with pytest.raises(
            DbplEvidenceReadinessError, match="must be a non-empty mapping"
        ):
            _run_pkg(empty_kpis)

    # 2. Asymmetric / disjoint key sets across surfaces fail closed.
    with pytest.raises(DbplEvidenceReadinessError, match="missing between"):
        _run_pkg({"html": {"kpi:equity_irr": 0.145}, "pdf": {"alt:equity_irr": 0.118}})

    # 3. 1e-9 parity tolerance rejects 1e-8 drift (which previously passed 1e-6).
    with pytest.raises(DbplEvidenceReadinessError, match="cross-surface drift"):
        _run_pkg(
            {
                "html": {"kpi:equity_irr": 0.145},
                "pdf": {"kpi:equity_irr": 0.145 + 1e-8},
            }
        )
    with pytest.raises(
        DbplEvidenceReadinessError,
        match="disagrees with FeasibilityReportPackage output",
    ):
        _run_pkg({"pdf": {"kpi:equity_irr": 0.145 + 1e-8}})

    # Within 1e-9 passes.
    annex_close = _run_pkg(
        {
            "html": {"kpi:equity_irr": 0.145},
            "pdf": {"kpi:equity_irr": 0.145 + 1e-11},
        }
    )
    assert annex_close.case_id == _CASE_ID

    # 4. Short-key suffix collision across ':' fails closed; full qualified keys pass.
    with pytest.raises(
        DbplEvidenceReadinessError, match="ambiguous surface_kpis key 'equity_irr'"
    ):
        _run_pkg({"html": {"equity_irr": 0.145}, "pdf": {"equity_irr": 0.145}})

    annex_qualified = _run_pkg(
        {
            "html": {"kpi:equity_irr": 0.145, "alt:equity_irr": 0.118},
            "pdf": {"kpi:equity_irr": 0.145, "alt:equity_irr": 0.118},
        }
    )
    assert annex_qualified.case_id == _CASE_ID


def test_round3_merge_context_real_unknown_item_cp_declarations(
    tmp_path: Path,
) -> None:
    """Real build_cp_report unknown_item CPs normalize blank workstreams and stay flagged."""
    from analytics.conditions_precedent import load_cp_taxonomy

    raw_cfg = _synthetic_scenario_dict()
    raw_cfg["conditions_precedent"] = {
        "enforce": False,
        "items": {
            "unknown_blank_ws_cp": {
                "status": "satisfied",
                "note": "Blank workstream unknown CP.",
            },
            "unknown_named_ws_cp": {
                "workstream": "custom_ws",
                "status": "satisfied",
                "note": "Explicit workstream unknown CP.",
            },
        },
    }
    scenario_path = tmp_path / f"{_CASE_ID}_cp.yaml"
    scenario_path.write_text(yaml.safe_dump(raw_cfg, sort_keys=False), encoding="utf-8")
    loaded = dict(load_scenario_config(str(scenario_path)))
    norm_cfg = evaluated_scenario_config(loaded)
    cfg_sha = config_sha256(norm_cfg)

    result = _synthetic_result(cfg_sha)
    er_input = _make_readiness_input(cfg_sha=cfg_sha)
    annex = build_dbpl_evidence_readiness_annex(
        er_input,
        scenario_variant=_CASE_ID,
        run_manifest=result["run_manifest"],
        scenario_config=norm_cfg,
    )

    case = report_case_from_pipeline_result(
        result,
        scenario_config=norm_cfg,
        scenario_variant=_CASE_ID,
        generated_at=_GENERATED_AT,
    )
    ctx = build_report_context_from_case(
        case,
        _stub_sensitivity(norm_cfg, result),
        assembly_provenance=er_input.assembly_provenance,
    )
    assert ctx.cp_checklist is not None
    # Both unknown items are produced by real build_cp_report in BOTH rows and flagged.
    by_row_name = {row.name: row for row in ctx.cp_checklist.rows}
    assert by_row_name["unknown_blank_ws_cp"].workstream == ""
    assert by_row_name["unknown_blank_ws_cp"].status == "satisfied"
    assert by_row_name["unknown_named_ws_cp"].workstream == "custom_ws"
    assert by_row_name["unknown_named_ws_cp"].status == "satisfied"
    assert set(ctx.cp_checklist.flagged) >= {
        "unknown_blank_ws_cp",
        "unknown_named_ws_cp",
    }

    html_text = render_report_html(ctx)
    merged = enrich_annex_with_report_context(annex, ctx, html_text=html_text)
    merged_by_name = [
        c for c in merged.conditions_precedent if c.name.startswith("unknown_")
    ]
    assert len(merged_by_name) == 2

    blank_cp = next(
        c for c in merged.conditions_precedent if c.name == "unknown_blank_ws_cp"
    )
    assert blank_cp.workstream == "Unclassified"
    assert blank_cp.status == "flagged"

    named_cp = next(
        c for c in merged.conditions_precedent if c.name == "unknown_named_ws_cp"
    )
    assert named_cp.workstream == "custom_ws"
    assert named_cp.status == "flagged"

    # Original annex had 3 CPs (1 satisfied, 1 pending, 1 missing); missing additions come
    # from canonical taxonomy minus items already declared on the annex.
    taxonomy_items = set(load_cp_taxonomy().item_names)
    expected_missing = 1 + len(
        taxonomy_items - {c.name for c in annex.conditions_precedent}
    )
    assert (
        merged.cp_summary_line
        == f"1 satisfied, 0 waived, 1 pending, {expected_missing} missing, 2 flagged"
    )


def test_round4_review_blocking_floor_and_unproduced_na_invariants(
    tmp_path: Path,
) -> None:
    """Enforce blocking floor, not_applicable=NOT_REQUIRED, and unproduced review bounds."""
    _scenario_path, norm_cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    base_inp = _make_readiness_input(cfg_sha=cfg_sha, with_bytes=True)
    annex = build_dbpl_evidence_readiness_annex(base_inp, scenario_config=norm_cfg)

    complete_sec = next(
        r.section for r in annex.sections if r.disposition == "complete"
    )
    na_sec = next(
        r.section for r in annex.sections if r.disposition == "not_applicable"
    )
    missing_sec = next(r.section for r in annex.sections if r.disposition == "missing")
    not_run_sec = next(r.section for r in annex.sections if r.disposition == "not_run")
    deferred_sec = next(
        r.section for r in annex.sections if r.disposition == "deferred"
    )

    # 1. Overall open_blocking_findings=0 with section open_blocking_findings=2 fails closed.
    with pytest.raises(
        DbplEvidenceReadinessError,
        match="cannot be less than section open_blocking_findings",
    ):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "review_state": DeclaredReviewState(
                        overall_status=ReviewStatus.INDEPENDENT_REVIEW_COMPLETED_WITH_FINDINGS,
                        declared_by="Coordinator",
                        summary="Findings active.",
                        open_blocking_findings=0,
                        section_reviews=(
                            SectionReviewEntry(
                                section=complete_sec,
                                review_status=ReviewStatus.INDEPENDENT_REVIEW_COMPLETED_WITH_FINDINGS,
                                open_blocking_findings=2,
                            ),
                        ),
                    )
                }
            ),
            scenario_config=norm_cfg,
        )

    # 2. not_applicable section must stay NOT_REQUIRED (no SELF_CHECKED / WITH_FINDINGS / blockers).
    for bad_status in (
        ReviewStatus.SELF_CHECKED,
        ReviewStatus.INDEPENDENT_REVIEW_COMPLETED_WITH_FINDINGS,
    ):
        with pytest.raises(
            DbplEvidenceReadinessError,
            match="not_applicable section .* must have review_status='not_required'",
        ):
            build_dbpl_evidence_readiness_annex(
                base_inp.model_copy(
                    update={
                        "review_state": DeclaredReviewState(
                            overall_status=ReviewStatus.INDEPENDENT_REVIEW_PENDING,
                            declared_by="Coordinator",
                            summary="HOLD active.",
                            open_blocking_findings=0,
                            section_reviews=(
                                SectionReviewEntry(
                                    section=na_sec,
                                    review_status=bad_status,
                                ),
                            ),
                        )
                    }
                ),
                scenario_config=norm_cfg,
            )

    with pytest.raises(
        DbplEvidenceReadinessError,
        match="not_applicable section .* cannot have open_blocking_findings > 0",
    ):
        build_dbpl_evidence_readiness_annex(
            base_inp.model_copy(
                update={
                    "review_state": DeclaredReviewState(
                        overall_status=ReviewStatus.INDEPENDENT_REVIEW_PENDING,
                        declared_by="Coordinator",
                        summary="HOLD active.",
                        open_blocking_findings=1,
                        section_reviews=(
                            SectionReviewEntry(
                                section=na_sec,
                                review_status=ReviewStatus.NOT_REQUIRED,
                                open_blocking_findings=1,
                            ),
                        ),
                    )
                }
            ),
            scenario_config=norm_cfg,
        )

    # 3. Unproduced sections (missing / not_run / deferred) disallow SELF_CHECKED under non-accepted overall_status.
    for unproduced_sec in (missing_sec, not_run_sec, deferred_sec):
        with pytest.raises(
            DbplEvidenceReadinessError,
            match="unproduced section .* cannot declare review_status='self_checked'",
        ):
            build_dbpl_evidence_readiness_annex(
                base_inp.model_copy(
                    update={
                        "review_state": DeclaredReviewState(
                            overall_status=ReviewStatus.INDEPENDENT_REVIEW_PENDING,
                            declared_by="Coordinator",
                            summary="HOLD active.",
                            open_blocking_findings=0,
                            section_reviews=(
                                SectionReviewEntry(
                                    section=unproduced_sec,
                                    review_status=ReviewStatus.SELF_CHECKED,
                                ),
                            ),
                        )
                    }
                ),
                scenario_config=norm_cfg,
            )


def test_coverage_repair_readiness_ingress_and_snapshot(tmp_path: Path) -> None:
    """Refuse malformed ingress and keep byte and grade snapshots immutable."""
    _, cfg, sha = _write_synthetic_scenario(tmp_path)
    base = _make_readiness_input(cfg_sha=sha)
    fields = {name: getattr(base, name) for name in type(base).model_fields}
    for reader in (settings_from_config, dbpl_settings_from_config):
        with pytest.raises(DbplEvidenceReadinessError, match="must be a mapping"):
            reader("enabled")  # type: ignore[arg-type]
    with pytest.raises(DbplEvidenceReadinessError, match="unknown key"):
        settings_from_config({"extra": True})

    invalid: tuple[tuple[str, Any, str], ...] = (
        ("case_id", " ", "non-empty string"),
        ("config_sha256", 3, "64-char"),
        ("config_sha256", "xyz", "64-char"),
        ("sources", "not a sequence", "tuple or list"),
        ("artifact_bytes", [], "must be a mapping"),
        ("artifact_bytes", {"": b"bytes"}, "keys must be non-empty"),
        ("artifact_bytes", {"artifact": "text"}, "must be bytes"),
        ("claimed_section_grades", [], "must be a mapping"),
    )
    for field, value, message in invalid:
        with pytest.raises(DbplEvidenceReadinessError, match=message):
            build_dbpl_evidence_readiness_annex(
                dict(fields, **{field: value}), scenario_config=cfg
            )

    # JSON-like sequences and mutable byte buffers must not survive as aliases.
    buffers = {key: bytearray(val) for key, val in _artifact_payloads().items()}
    snapshot = DbplEvidenceReadinessInput.model_validate(
        dict(
            fields,
            artifact_bytes=buffers,
            sources=list(base.sources),
            claimed_section_grades=None,
        )
    )
    buffers["evidence_bundle"][:] = b"changed"
    assert snapshot.artifact_bytes == _artifact_payloads()
    assert snapshot.sources == base.sources
    assert snapshot.claimed_section_grades == {}
    assert (
        build_dbpl_evidence_readiness_annex(
            snapshot, scenario_config=cfg
        ).verification_state
        == "byte_verified"
    )
    with pytest.raises(DbplEvidenceReadinessError, match="or mapping"):
        build_dbpl_evidence_readiness_annex(None, scenario_config=cfg)  # type: ignore[arg-type]


def test_coverage_repair_declaration_identity_and_uniqueness() -> None:
    """Unknown, empty or duplicate declaration keys cannot enter an annex."""
    section = "executive_investment_thesis"
    with pytest.raises(ValueError, match="not in config"):
        DeferredSectionDisposition(section="unknown", reason="synthetic")
    assert (
        DeferredSectionDisposition(
            section=section, reason="synthetic", decision_ref=None
        ).decision_ref
        is None
    )
    with pytest.raises(ValueError, match="not in config"):
        SectionReviewEntry(section="unknown", review_status=ReviewStatus.NOT_REVIEWED)
    review = SectionReviewEntry(
        section=section, review_status=ReviewStatus.NOT_REVIEWED
    )
    with pytest.raises(ValueError, match="duplicate section"):
        DeclaredReviewState(
            overall_status=ReviewStatus.NOT_REVIEWED,
            declared_by="test",
            summary="synthetic",
            section_reviews=(review, review),
        )
    source = _make_sources()[0]
    data = {name: getattr(source, name) for name in type(source).model_fields}
    for ids, match in (((), "at least one"), (("unknown",), "unknown section")):
        with pytest.raises(ValueError, match=match):
            DeclaredSourceReference.model_validate(dict(data, section_ids=ids))


def test_coverage_repair_bound_run_and_completeness(tmp_path: Path) -> None:
    """Reject inconsistent identity, absent bytes and conflicting dispositions."""
    _, cfg, sha = _write_synthetic_scenario(tmp_path)
    base = _make_readiness_input(cfg_sha=sha)
    cases: tuple[tuple[dict[str, Any], str], ...] = (
        ({"run_id": "wrong"}, "original_run.run_id"),
        ({"config_sha256": "f" * 64}, "original_run.config_sha256"),
        ({"case_id": "wrong"}, "original_run.scenario_variant"),
        ({"artifact_bytes": {}}, "missing declared assembly input"),
        ({"section_bindings": ()}, "requires validated section_bindings"),
        (
            {"claimed_section_grades": {"unknown": SectionAchievedGrade.UNGRADED}},
            "unknown section",
        ),
        (
            {"deferred_sections": (*base.deferred_sections, base.deferred_sections[0])},
            "duplicate deferred_sections",
        ),
        (
            {
                "deferred_sections": (
                    DeferredSectionDisposition(
                        section="executive_investment_thesis",
                        reason="synthetic conflict",
                    ),
                )
            },
            "cannot be both deferred",
        ),
    )
    for updates, message in cases:
        with pytest.raises(DbplEvidenceReadinessError, match=message):
            build_dbpl_evidence_readiness_annex(
                base.model_copy(update=updates), scenario_config=cfg
            )
    with pytest.raises(DbplEvidenceReadinessError, match="must be supplied"):
        build_dbpl_evidence_readiness_annex(base)
    with pytest.raises(
        DbplEvidenceReadinessError, match="run_manifest must be a mapping"
    ):
        build_dbpl_evidence_readiness_annex(base, run_manifest=[], scenario_config=cfg)  # type: ignore[arg-type]
    assert base.completeness_binding is not None
    bad = base.completeness_binding.model_copy(update={"run_id": "wrong"})
    with pytest.raises(DbplEvidenceReadinessError, match="disagrees with validated"):
        build_dbpl_evidence_readiness_annex(
            base.model_copy(update={"completeness_binding": bad}), scenario_config=cfg
        )


def test_coverage_repair_render_boundary(tmp_path: Path) -> None:
    """The final renderer independently refuses invalid constructed annexes."""
    from app.reports.dbpl_evidence_readiness import (
        render_dbpl_evidence_readiness_annex_html,
    )

    _, cfg, sha = _write_synthetic_scenario(tmp_path)
    base = _make_readiness_input(cfg_sha=sha)
    annex = build_dbpl_evidence_readiness_annex(
        base.model_copy(update={"conditions_precedent": ()}), scenario_config=cfg
    )
    assert annex.cp_summary_line == "No conditions-precedent items declared"
    assert ANNEX_HEADING in render_dbpl_evidence_readiness_annex_html(annex)
    fields = {name: getattr(annex, name) for name in type(annex).model_fields}
    for updates, match in (
        ({"sections": tuple(reversed(annex.sections))}, "exact config"),
        ({"n_complete": annex.n_complete + 1}, "counts do not sum"),
        ({"surviving_holds": ()}, "preserve all surviving HOLDs"),
    ):
        with pytest.raises(ValueError, match=match):
            DbplEvidenceReadinessAnnex.model_validate(dict(fields, **updates))
    for render_updates, match in (
        ({"hold_active": False}, "without surviving HOLDs"),
        ({"approval_resolved": True}, "escalated grade or resolved approval"),
        ({"sections": tuple(reversed(annex.sections))}, "non-canonical section order"),
    ):
        with pytest.raises(DbplEvidenceReadinessError, match=match):
            render_dbpl_evidence_readiness_annex_html(
                annex.model_copy(update=render_updates)
            )
    with pytest.raises(
        DbplEvidenceReadinessError, match="must be a DbplEvidenceReadinessAnnex"
    ):
        render_dbpl_evidence_readiness_annex_html({})  # type: ignore[arg-type]


def test_coverage_repair_context_identity(tmp_path: Path) -> None:
    """Both context entry points enforce provenance and reject stale HTML."""
    _, cfg, sha = _write_synthetic_scenario(tmp_path)
    base = _make_readiness_input(cfg_sha=sha)
    result = _synthetic_result(sha)
    annex = build_dbpl_evidence_readiness_annex(base, scenario_config=cfg)
    case = report_case_from_pipeline_result(
        result,
        scenario_config=cfg,
        scenario_variant=_CASE_ID,
        generated_at=_GENERATED_AT,
    )
    ctx = build_report_context_from_case(
        case,
        _stub_sensitivity(cfg, result),
        assembly_provenance=base.assembly_provenance,
    )
    assert (
        build_dbpl_evidence_readiness_annex(
            base,
            scenario_config=cfg,
            report_context=ctx,
            html_text=render_report_html(ctx),
        ).assembly_id
        == annex.assembly_id
    )
    wrong_case = ctx.model_copy(update={"scenario_variant": "wrong"})
    wrong_prov = ctx.model_copy(
        update={
            "assembly_provenance": _make_provenance(
                run_id="other", cfg_sha=sha, artifact_bytes=_artifact_payloads()
            )
        }
    )
    for candidate, html, match in (
        (wrong_case, None, "scenario_variant"),
        (wrong_prov, None, "assembly_provenance disagrees"),
        (ctx, "<html>no provenance</html>", "HTML assembly provenance mismatch"),
    ):
        with pytest.raises(DbplEvidenceReadinessError, match=match):
            build_dbpl_evidence_readiness_annex(
                base, scenario_config=cfg, report_context=candidate, html_text=html
            )
        with pytest.raises(DbplEvidenceReadinessError, match=match):
            enrich_annex_with_report_context(annex, candidate, html_text=html)


def test_coverage_repair_package_binding_and_kpi_types(tmp_path: Path) -> None:
    """A package cannot substitute identity, distribution or malformed KPI evidence."""
    _, cfg, sha = _write_synthetic_scenario(tmp_path)
    payloads = _artifact_payloads()
    pkg = _build_synthetic_package(cfg_sha=sha, artifact_bytes=payloads)
    base = DbplEvidenceReadinessInput(
        case_id=_CASE_ID,
        run_id=_RUN_ID,
        config_sha256=sha,
        assembly_provenance=_make_provenance(cfg_sha=sha, artifact_bytes=payloads),
        package=pkg,
        artifact_bytes=payloads,
    )
    for field, message in (("case_id", "case_id"), ("run_id", "run_id")):
        bad = pkg.model_copy(
            update={"identity": pkg.identity.model_copy(update={field: "wrong"})}
        )
        with pytest.raises(DbplEvidenceReadinessError, match=message):
            build_dbpl_evidence_readiness_annex(
                base.model_copy(update={"package": bad}), scenario_config=cfg
            )
    bad = pkg.model_copy(
        update={
            "run_manifest": pkg.run_manifest.model_copy(
                update={
                    "resolved_config_digest": pkg.run_manifest.resolved_config_digest.model_copy(
                        update={"value": "f" * 64}
                    )
                }
            )
        }
    )
    with pytest.raises(DbplEvidenceReadinessError, match="config digest"):
        build_dbpl_evidence_readiness_annex(
            base.model_copy(update={"package": bad}), scenario_config=cfg
        )
    for metrics, match in (
        ({}, "non-empty mapping"),
        ({"pdf": {"irr": True}}, "finite real number"),
        ({"pdf": {"irr": float("nan")}}, "must be finite"),
    ):
        with pytest.raises(DbplEvidenceReadinessError, match=match):
            build_dbpl_evidence_readiness_annex(
                base.model_copy(update={"surface_kpis": metrics}), scenario_config=cfg
            )
    assert (
        build_dbpl_evidence_readiness_annex(
            base.model_copy(update={"surface_kpis": {"pdf": {"unbound_metric": 1.0}}}),
            scenario_config=cfg,
        ).case_id
        == _CASE_ID
    )
    control = pkg.distribution_register.records[0]
    for replacement, match in (
        (
            control.model_copy(
                update={"distribution_class": ConfidentialityClass.RESTRICTED}
            ),
            "only restricted",
        ),
        (
            control.model_copy(update={"expiry_or_review_date": date(2000, 1, 1)}),
            "expired",
        ),
    ):
        bad = pkg.model_copy(
            update={
                "distribution_register": DistributionRegister.model_construct(
                    records=(replacement,)
                )
            }
        )
        with pytest.raises(DbplEvidenceReadinessError, match=match):
            build_dbpl_evidence_readiness_annex(
                base.model_copy(update={"package": bad}), scenario_config=cfg
            )


@pytest.mark.parametrize("fault", ["missing", "wrong_name", "duplicate", "tampered"])
def test_dbpl_provenance_rejects_corrupt_pdf(tmp_path: Path, fault: str) -> None:
    _, _, cfg_sha = _write_synthetic_scenario(tmp_path)
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=_artifact_payloads())
    pymupdf: Any = pytest.importorskip("pymupdf")
    result = render_dbpl_pdf(
        "<html lang='en'><head><title>Held test</title></head><body><p>HOLD</p></body></html>",
        assembly_provenance=prov,
    )
    verify_surface_provenance_alignment(prov, pdf_bytes=result.pdf)
    name = ASSEMBLY_PROVENANCE_ATTACHMENT
    with pymupdf.open(stream=result.pdf, filetype="pdf") as doc:
        payload = doc.embfile_get(name)
        if fault == "missing":
            doc.embfile_del(name)
        elif fault == "wrong_name":
            doc.embfile_del(name)
            doc.embfile_add(
                "wrong.json", payload, filename="wrong.json", ufilename="wrong.json"
            )
        elif fault == "duplicate":
            doc.embfile_add("duplicate.json", payload, filename=name, ufilename=name)
        else:
            tampered = payload.replace(b'"run_id":"', b'"run_id":"tampered-')
            assert tampered != payload
            doc.embfile_del(name)
            doc.embfile_add(name, tampered, filename=name, ufilename=name)
        invalid = doc.tobytes()
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(prov, pdf_bytes=invalid)


def _emit_held_pair(tmp_path: Path, html_path: Path, pdf_path: Path | None) -> Any:
    scenario_path, _, cfg_sha = _write_synthetic_scenario(tmp_path)
    return emit_lender_report_from_pipeline(
        _synthetic_result(cfg_sha),
        scenario_path,
        html_path,
        output_pdf_path=pdf_path,
        capital_risk_not_run="not run: synthetic test",
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: synthetic test",
        dbpl_evidence_readiness={"enabled": True},
        evidence_readiness_input=_make_readiness_input(cfg_sha=cfg_sha),
    )


@pytest.mark.parametrize("existing", [False, True])
def test_dbpl_emitter_refuses_missing_provenance_before_pdf_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    import app.reports.dbpl as dbpl_pkg

    actual_render = dbpl_pkg.render_dbpl_pdf
    calls: list[int] = []

    def strip_provenance(html: str, **kwargs: Any) -> Any:
        calls.append(1)
        assert kwargs.pop("assembly_provenance") is not None
        return actual_render(html, **kwargs)

    monkeypatch.setattr(dbpl_pkg, "render_dbpl_pdf", strip_provenance)
    html_path = tmp_path / "refused.html"
    pdf_path = tmp_path / "refused.pdf"
    if existing:
        html_path.write_bytes(b"previous html")
        pdf_path.write_bytes(b"previous pdf")
    with pytest.raises(ProvenanceMismatchError, match="exactly one.*attachment"):
        _emit_held_pair(tmp_path, html_path, pdf_path)
    assert calls == [1]
    if existing:
        assert html_path.read_bytes() == b"previous html"
        assert pdf_path.read_bytes() == b"previous pdf"
    else:
        assert not html_path.exists()
        assert not pdf_path.exists()


def test_dbpl_emitter_preflights_missing_pymupdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from weasyprint import HTML

    print_calls: list[bool] = []
    write_pdf = HTML.write_pdf

    def track_print(self: Any, *args: Any, **kwargs: Any) -> bytes:
        print_calls.append(True)
        return write_pdf(self, *args, **kwargs)

    monkeypatch.setattr(HTML, "write_pdf", track_print)
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    html_path = tmp_path / "report.html"
    pdf_path = tmp_path / "report.pdf"
    html_path.write_bytes(b"previous html")
    pdf_path.write_bytes(b"previous pdf")
    with pytest.raises(ProvenanceMismatchError, match=r"PyMuPDF.*\[ingestion\]"):
        _emit_held_pair(tmp_path, html_path, pdf_path)
    assert print_calls == []
    assert html_path.read_bytes() == b"previous html"
    assert pdf_path.read_bytes() == b"previous pdf"


@pytest.mark.parametrize("alias", ["same", "default", "symlink", "hardlink", "case"])
def test_dbpl_rejects_aliased_destinations_before_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alias: str
) -> None:
    import app.reports.dbpl as dbpl_pkg

    def refuse_render(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("aliased output reached the renderer")

    monkeypatch.setattr(dbpl_pkg, "render_dbpl_pdf", refuse_render)
    html_path = tmp_path / "report.pdf"
    html_path.write_bytes(b"previous report")
    pdf_path: Path | None = tmp_path / "other.pdf"
    if alias == "same":
        pdf_path = html_path
    elif alias == "default":
        pdf_path = None
    elif alias == "symlink":
        pdf_path.symlink_to(tmp_path / "absent.pdf")
    elif alias == "hardlink":
        pdf_path.hardlink_to(html_path)
    else:
        pdf_path = tmp_path / "REPORT.pdf"
    with pytest.raises(ValueError, match="destination"):
        _emit_held_pair(tmp_path, html_path, pdf_path)
    assert html_path.read_bytes() == b"previous report"


@pytest.mark.parametrize(
    "label",
    [
        "private/offer.json",
        "private\\offer.json",
        "file:private",
        "private-offer.json",
        "restricted",
        "restricted_identity",
    ],
)
def test_dbpl_annex_refuses_private_provenance_labels(
    tmp_path: Path, label: str
) -> None:
    _, cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    data = _make_readiness_input(cfg_sha=cfg_sha)
    secret = "PRIVATE_OEM_ALIAS"
    sources = tuple(
        (
            src.model_copy(update={"locator": secret})
            if src.confidentiality is ConfidentialityClass.RESTRICTED
            else src
        )
        for src in data.sources
    )
    payloads = _artifact_payloads()
    if label != "restricted_identity":
        payloads[secret if label == "restricted" else label] = (
            b"synthetic private material"
        )
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    if label == "restricted_identity":
        prov = prov.model_copy(update={"assembly_id": f"report-{secret}"})
    updated = data.model_copy(
        update={
            "sources": sources,
            "artifact_bytes": payloads,
            "assembly_provenance": prov,
        }
    )
    with pytest.raises(DbplEvidenceReadinessError, match="provenance"):
        build_dbpl_evidence_readiness_annex(updated, scenario_config=cfg)


def test_dbpl_annex_preserves_symbolic_producer_artifact_keys(tmp_path: Path) -> None:
    _, cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    data = _make_readiness_input(cfg_sha=cfg_sha)
    payloads = {**_artifact_payloads(), "artifact:json": b"synthetic artifact"}
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    annex = build_dbpl_evidence_readiness_annex(
        data.model_copy(
            update={"artifact_bytes": payloads, "assembly_provenance": prov}
        ),
        scenario_config=cfg,
    )
    assert annex.assembly_provenance == prov
    assert dict(annex.input_artifact_digests) == {
        label: sha256_bytes(payload) for label, payload in payloads.items()
    }


@pytest.mark.parametrize(
    "disclosure", ["none", "artifact-digest", "run-digest", "source-alias"]
)
def test_package_short_pinpoint_and_withheld_fingerprint(
    tmp_path: Path, disclosure: str
) -> None:
    _, cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    payloads = _artifact_payloads()
    withheld_bytes = b"synthetic privately held source"
    fingerprint = sha256_bytes(withheld_bytes)
    pkg = _build_synthetic_package(cfg_sha=cfg_sha, artifact_bytes=payloads)
    public, restricted = pkg.source_register.records
    restricted = restricted.model_copy(
        update={
            "locator": restricted.locator.model_copy(
                update={"pinpoint": "1" if disclosure == "none" else "section 42"}
            ),
            "content_digest": Digest(value=fingerprint),
        }
    )
    if disclosure == "source-alias":
        public = public.model_copy(update={"content_digest": Digest(value=fingerprint)})
    pkg = pkg.model_copy(
        update={
            "source_register": SourceRegister(records=(public, restricted)),
        }
    )
    if disclosure == "artifact-digest":
        payloads["evidence_alias"] = withheld_bytes
    prov = _make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads)
    if disclosure == "run-digest":
        prov = prov.model_copy(
            update={
                "original_run": prov.original_run.model_copy(
                    update={"source_digest": fingerprint}
                )
            }
        )
    data = DbplEvidenceReadinessInput(
        case_id=_CASE_ID,
        run_id=_RUN_ID,
        config_sha256=cfg_sha,
        assembly_provenance=prov,
        package=pkg,
        artifact_bytes=payloads,
    )
    if disclosure == "none":
        annex = build_dbpl_evidence_readiness_annex(data, scenario_config=cfg)
        assert annex.n_restricted_sources_filtered == 1
        assert annex.assembly_provenance == prov
    else:
        with pytest.raises(DbplEvidenceReadinessError, match="withheld.*fingerprint"):
            build_dbpl_evidence_readiness_annex(data, scenario_config=cfg)


@pytest.mark.parametrize(
    "operation", ["before-html", "after-html", "before-pdf", "after-pdf"]
)
def test_dbpl_pair_recovers_from_keyboard_interrupt_at_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    html, pdf = tmp_path / "report.html", tmp_path / "report.pdf"
    before = {html: b"old HTML", pdf: b"old PDF"}
    for path, data in before.items():
        path.write_bytes(data)
    original_inodes = {path: path.stat().st_ino for path in before}
    original_replace = Path.replace

    def interrupted_replace(path: Path, target: Path) -> Path:
        if path.name != "next":
            return original_replace(path, target)
        suffix = target.suffix[1:]
        if operation == f"before-{suffix}":
            raise KeyboardInterrupt
        output = original_replace(path, target)
        if operation == f"after-{suffix}":
            raise KeyboardInterrupt
        return output

    monkeypatch.setattr(Path, "replace", interrupted_replace)
    with pytest.raises(KeyboardInterrupt):
        _emit_held_pair(tmp_path, html, pdf)
    assert {path: path.read_bytes() for path in before} == before
    assert {path: path.stat().st_ino for path in before} == original_inodes
    assert not list(tmp_path.glob(".dbpl-publish-*"))


def test_dbpl_refuses_existing_macos_acl_before_replacing_either_file(
    tmp_path: Path,
) -> None:
    import subprocess
    import sys

    if sys.platform != "darwin":
        pytest.skip("macOS ACL syntax")
    html, pdf = tmp_path / "report.html", tmp_path / "report.pdf"
    html.write_bytes(b"old HTML")
    pdf.write_bytes(b"old PDF")
    subprocess.run(["/bin/chmod", "+a", "everyone allow read", str(pdf)], check=True)
    before = subprocess.check_output(["/bin/ls", "-le", str(pdf)])
    assert b" allow read" in before
    with pytest.raises(OSError, match="security metadata"):
        _emit_held_pair(tmp_path, html, pdf)
    assert html.read_bytes() == b"old HTML"
    assert pdf.read_bytes() == b"old PDF"
    assert subprocess.check_output(["/bin/ls", "-le", str(pdf)]) == before


def test_dbpl_interrupted_rollback_retains_previous_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    html, pdf = tmp_path / "report.html", tmp_path / "report.pdf"
    html.write_bytes(b"old HTML")
    pdf.write_bytes(b"old PDF")
    old_html_inode = html.stat().st_ino
    original_replace = Path.replace

    def interrupt_twice(path: Path, target: Path) -> Path:
        if target == pdf or path.name == "previous":
            raise KeyboardInterrupt
        return original_replace(path, target)

    monkeypatch.setattr(Path, "replace", interrupt_twice)
    with pytest.raises(KeyboardInterrupt) as failure:
        _emit_held_pair(tmp_path, html, pdf)
    (backup,) = tmp_path.glob(".dbpl-publish-*/previous")
    assert backup.stat().st_ino == old_html_inode
    assert backup.read_bytes() == b"old HTML"
    assert pdf.read_bytes() == b"old PDF"
    assert str(backup.parent) in " ".join(failure.value.__notes__)


def test_dbpl_new_pair_uses_owner_only_permissions(tmp_path: Path) -> None:
    html, pdf = tmp_path / "new.html", tmp_path / "new.pdf"
    _emit_held_pair(tmp_path, html, pdf)
    assert html.stat().st_mode & 0o777 == 0o600
    assert pdf.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("failure", "existing"),
    [
        ("write", False),
        ("write", True),
        ("replace-first", False),
        ("replace-first", True),
        ("replace-second", False),
        ("replace-second", True),
        ("restore", True),
    ],
)
def test_dbpl_pair_publication_recovers_after_io_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, existing: bool
) -> None:
    html_path = tmp_path / "html" / "report.html"
    pdf_path = tmp_path / "pdf" / "report.pdf"
    if existing:
        for path in (html_path, pdf_path):
            path.parent.mkdir()
            path.write_bytes(path.suffix.encode())
    write_bytes = Path.write_bytes
    replace = Path.replace

    def fail_pdf_stage(path: Path, data: bytes) -> int:
        if path.parent.name.startswith(".dbpl-publish-") and data.startswith(b"%PDF-"):
            write_bytes(path, data[:10])
            raise OSError("injected staged PDF write failure")
        return write_bytes(path, data)

    def fail_selected_replace(path: Path, target: Path) -> Path:
        if (
            failure == "replace-first"
            and target == html_path
            or failure in {"replace-second", "restore"}
            and target == pdf_path
            or failure == "restore"
            and path.name == "previous"
        ):
            raise OSError("injected replace failure")
        return replace(path, target)

    if failure == "write":
        monkeypatch.setattr(Path, "write_bytes", fail_pdf_stage)
    else:
        monkeypatch.setattr(Path, "replace", fail_selected_replace)
    with pytest.raises(
        OSError, match="manual recovery" if failure == "restore" else "injected"
    ):
        _emit_held_pair(tmp_path, html_path, pdf_path)
    retained = list(tmp_path.glob("*/.dbpl-publish-*"))
    if failure == "restore":
        assert not html_path.exists()
        (backup_directory,) = retained
        assert (backup_directory / "previous").read_bytes() == b".html"
    else:
        assert not retained
        if existing:
            assert html_path.read_bytes() == b".html"
        else:
            assert not html_path.exists()
    if existing:
        assert pdf_path.read_bytes() == b".pdf"
    else:
        assert not pdf_path.exists()


def test_dbpl_print_core_import_is_independent_of_provenance_and_engine() -> None:
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import app.reports.dbpl.print_core; "
            "assert 'app.reports.assembly_provenance' not in sys.modules; "
            "assert 'analytics.run_manifest' not in sys.modules; "
            "assert 'pymupdf' not in sys.modules",
        ],
        check=True,
    )


@pytest.mark.parametrize("prior", ["none", "html", "pair", "acl"])
def test_omitted_provenance_needs_no_pymupdf_and_preserves_an_existing_pair_on_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prior: str
) -> None:
    import sys

    import app.reports.dbpl as dbpl_pkg

    def unavailable(*args: Any, **kwargs: Any) -> Any:
        assert kwargs["assembly_provenance"] is None
        raise DbplDependencyError("report extra unavailable in synthetic test")

    monkeypatch.setattr(dbpl_pkg, "render_dbpl_pdf", unavailable)
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    scenario_path, _, cfg_sha = _write_synthetic_scenario(tmp_path)
    html_path = tmp_path / "report.html"
    pdf_path = html_path.with_suffix(".pdf")
    if prior != "none":
        html_path.write_bytes(b"previous html")
        html_path.chmod(0o640)
    if prior == "pair":
        pdf_path.write_bytes(b"previous pdf")
    if prior == "acl":
        import subprocess

        if sys.platform != "darwin":
            pytest.skip("macOS ACL syntax")
        subprocess.run(
            ["/bin/chmod", "+a", "everyone allow read", str(html_path)], check=True
        )

    def emit() -> Any:
        return emit_lender_report_from_pipeline(
            _synthetic_result(cfg_sha),
            scenario_path,
            html_path,
            capital_risk_not_run="not run: synthetic test",
            require_pdf=False,
            generated_at=_GENERATED_AT,
            sensitivity_computer=_stub_sensitivity,
            recomputed_p90_builder=lambda s, r: "not run: synthetic test",
        )

    if prior == "pair":
        with pytest.raises(DbplDependencyError, match="report extra unavailable"):
            emit()
        assert html_path.read_bytes() == b"previous html"
        assert pdf_path.read_bytes() == b"previous pdf"
    elif prior == "acl":
        with pytest.raises(OSError, match="security metadata"):
            emit()
        assert html_path.read_bytes() == b"previous html"
        assert not pdf_path.exists()
    else:
        assert emit().pdf_path is None
        assert html_path.read_bytes().startswith(b"<!DOCTYPE html>")
        assert html_path.stat().st_mode & 0o777 == (0o600 if prior == "none" else 0o640)
        assert not pdf_path.exists()


def _rw2_input(cfg_sha: str) -> DbplEvidenceReadinessInput:
    payloads = _artifact_payloads()
    package = _build_synthetic_package(cfg_sha=cfg_sha, artifact_bytes=payloads)
    identity = package.identity
    section_ids = load_feasibility_taxonomy().section_names
    projection = EditorialRegisterProjection(
        report_id=identity.report_id,
        run_id=identity.run_id,
        dispositions=tuple(
            EditorialRegisterDisposition(
                register_id=rid,
                status="artifact_bound" if i == 0 else "held",
                reason="PRIVATE_EDITORIAL_REASON",
                artifact_id="evidence_bundle" if i == 0 else None,
            )
            for i, rid in enumerate(REGISTER_IDS)
        ),
    )
    crosswalk = SectionCrosswalk(
        report_id=identity.report_id,
        run_id=identity.run_id,
        rows=tuple(
            SectionCrosswalkRow(
                section_id=sec,
                status="skeleton_ready" if i == 0 else "pending",
                reason="PRIVATE_CROSSWALK_REASON",
                claim_ref=f"claim:{sec}" if i == 0 else None,
            )
            for i, sec in enumerate(section_ids)
        ),
    )
    handover = EditorialHandoverManifest(
        report_id=identity.report_id,
        run_id=identity.run_id,
        predecessor_record_id="private:predecessor",
        successor_record_id="private:successor",
        master_revision="PRIVATE_MASTER_REVISION",
        source_manifest_sha256="a" * 64,
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        successor_readback_verified=False,
        unresolved_blockers=("PRIVATE_EDITORIAL_BLOCKER",),
    )
    editorial = DbplEditorialPreparationInput(
        projection=projection,
        crosswalk=crosswalk,
        handover=handover,
        expected_digests=(
            ("evidence_bundle", sha256_bytes(payloads["evidence_bundle"])),
        ),
    )
    return DbplEvidenceReadinessInput(
        case_id=_CASE_ID,
        run_id=_RUN_ID,
        config_sha256=cfg_sha,
        assembly_provenance=_make_provenance(cfg_sha=cfg_sha, artifact_bytes=payloads),
        package=package,
        artifact_bytes=payloads,
        editorial_preparation=editorial,
    )


def test_rw2_actual_held_pdf_emitter(tmp_path: Path) -> None:
    import pymupdf

    scenario, cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    data = _rw2_input(cfg_sha)
    annex = build_dbpl_evidence_readiness_annex(data, scenario_config=cfg)
    omitted = build_dbpl_evidence_readiness_annex(
        data.model_copy(update={"editorial_preparation": None}), scenario_config=cfg
    )
    assert "editorial_preparation" not in omitted.receipt()
    assert annex.receipt()["editorial_preparation"]["register_artifact_bound"] == 1
    assert annex.receipt()["editorial_preparation"]["section_skeleton_ready"] == 1
    assert (
        annex.receipt()["editorial_preparation"]["declared_cold_start_status"]
        == "blocked"
    )
    html_path = tmp_path / "rw2" / "lender_report.html"
    out = emit_lender_report_from_pipeline(
        _synthetic_result(cfg_sha),
        scenario,
        html_path,
        capital_risk_not_run="not run: synthetic test",
        require_pdf=True,
        generated_at=_GENERATED_AT,
        sensitivity_computer=_stub_sensitivity,
        recomputed_p90_builder=lambda s, r: "not run: synthetic test",
        dbpl_evidence_readiness=DbplEvidenceReadinessSettings(enabled=True),
        evidence_readiness_input=data,
    )
    assert out.pdf_path is not None and out.evidence_readiness is not None
    receipt = out.evidence_readiness["editorial_preparation"]
    assert receipt == annex.receipt()["editorial_preparation"]
    assert receipt["qualification"] == "not_evaluated"
    assert receipt["report_go"] is False and receipt["release_authorized"] is False
    assert out.evidence_readiness["hold_active"] is True
    verify_surface_provenance_alignment(
        data.assembly_provenance,
        html_text=html_path.read_text(),
        pdf_bytes=out.pdf_path.read_bytes(),
    )
    with pymupdf.open(out.pdf_path) as pdf:
        text = " ".join(" ".join(page.get_text().split()) for page in pdf)
    assert "Editorial preparation (held; not independently qualified)" in text
    assert "1 artifact-bound" in text and "1 declared blockers" in text
    assert "qualification not evaluated" in text
    for marker in (
        "PRIVATE_EDITORIAL_REASON",
        "PRIVATE_CROSSWALK_REASON",
        "PRIVATE_MASTER_REVISION",
        "PRIVATE_EDITORIAL_BLOCKER",
        "private:predecessor",
        "private:successor",
    ):
        assert marker not in text
        assert marker not in json.dumps(receipt)


@pytest.mark.parametrize(
    "fault",
    [
        "no_bytes",
        "wrong_pin",
        "wrong_run",
        "foreign_claim",
        "no_assembly_pin",
        "false_na",
        "duplicate_pin",
        "no_package",
    ],
)
def test_rw2_refuses_invalid_binding(tmp_path: Path, fault: str) -> None:
    _, cfg, cfg_sha = _write_synthetic_scenario(tmp_path)
    data = _rw2_input(cfg_sha)
    editorial = data.editorial_preparation
    assert editorial is not None
    if fault == "no_bytes":
        data = data.model_copy(update={"artifact_bytes": None})
    elif fault == "wrong_pin":
        editorial = editorial.model_copy(
            update={"expected_digests": (("evidence_bundle", "b" * 64),)}
        )
    elif fault == "wrong_run":
        editorial = editorial.model_copy(
            update={
                "handover": editorial.handover.model_copy(
                    update={"run_id": "wrong-run"}
                )
            }
        )
    elif fault == "foreign_claim":
        rows = editorial.crosswalk.rows
        row = rows[0].model_copy(update={"claim_ref": f"claim:{rows[1].section_id}"})
        editorial = editorial.model_copy(
            update={
                "crosswalk": editorial.crosswalk.model_copy(
                    update={"rows": (row, *rows[1:])}
                )
            }
        )
    elif fault == "no_assembly_pin":
        prov = data.assembly_provenance
        data = data.model_copy(
            update={
                "assembly_provenance": prov.model_copy(
                    update={
                        "input_artifact_digests": {
                            "finance_summary": prov.input_artifact_digests[
                                "finance_summary"
                            ]
                        }
                    }
                )
            }
        )
    elif fault == "false_na":
        rows = editorial.crosswalk.rows
        row = rows[0].model_copy(update={"status": "not_applicable", "claim_ref": None})
        editorial = editorial.model_copy(
            update={
                "crosswalk": editorial.crosswalk.model_copy(
                    update={"rows": (row, *rows[1:])}
                )
            }
        )
    elif fault == "duplicate_pin":
        editorial = editorial.model_copy(
            update={"expected_digests": editorial.expected_digests * 2}
        )
    elif fault == "no_package":
        data = _make_readiness_input(cfg_sha=cfg_sha, with_bytes=True)
    data = data.model_copy(update={"editorial_preparation": editorial})
    with pytest.raises(DbplEvidenceReadinessError, match="editorial preparation"):
        build_dbpl_evidence_readiness_annex(data, scenario_config=cfg)
