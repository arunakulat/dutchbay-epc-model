"""Step 2 (ANN / run-intake) orchestrator across all 13 readiness & evidence guards (#2898).

Imports and invokes all 13 canonical guard modules read-only without modifying any guard
module or lifting active HOLDs. Every unsubmitted or invalid guard keeps
``all_evidence_submitted=False``, ``hold_applies=True``, and the exact banner
``"Evidence not presented — Finance and Board Hold applies"``; even when all 13 guards
validate submitted evidence, ``release_authorized`` stays ``False`` and ``HOLD_UNION`` is
preserved for separate owner release.
"""

from __future__ import annotations

import html as html_lib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from analytics.ann_pipeline_execution_guard import (
    AnnPipelineExecutionGuardError,
    AnnPipelineExecutionRequest,
    AnnProducerExecutionRecord,
    evaluate_ann_pipeline_execution,
)
from analytics.ann_residual_harness_guard import (
    ResidualHarnessGateError,
    evaluate_ann_residual_harness_guard,
)
from analytics.cfads_evidence_submission_guard import (
    CfadsEvidenceGuardError,
    CfadsEvidenceRecord,
    CfadsQualificationRequest,
    evaluate_cfads_evidence_guard,
)
from analytics.contracts.transmission_evidence_guard import (
    CandidateTransmissionSubmission,
    TransmissionEvidenceReference,
    evaluate_transmission_evidence_guard,
)
from analytics.grid.feeder_evidence_guard import (
    CandidateFeederSubmission,
    FeederEvidenceReference,
    evaluate_feeder_evidence_guard,
)
from analytics.grid.qsts_engineering_validation_guard import (
    QstsEngineeringValidationRequest,
    QstsTelemetrySummary,
    evaluate_qsts_engineering_validation,
)
from analytics.p03_claim_object_guard import evaluate_p03_claim_object_guard
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.aep_qsts_wiring_guard import (
    AepQstsWiringGateError,
    evaluate_aep_qsts_wiring_guard,
)
from finance.covenant_replay_verify import CovenantReplayReceipt
from finance.lender_terms_intake_guard import (
    LenderTermsCandidate,
    LenderTermsIntakeGuardError,
    TermSheetEvidenceRef,
    evaluate_lender_terms_intake_guard,
)
from finance.mmra_lockup_evidence_guard import (
    CandidateMmraLockupSubmission,
    MmraLockupEvidenceReference,
    evaluate_mmra_lockup_evidence_guard,
)
from finance.native_currency_fx_guard import (
    NativeCurrencyCandidate,
    NativeCurrencyEvidenceRef,
    evaluate_native_currency_fx_guard,
)
from finance.r10_settlement_intake_guard import (
    R10EvidenceRef,
    R10SettlementCandidate,
    R10SettlementIntakeGuardError,
    evaluate_r10_settlement_intake_guard,
)
from finance.wbs_lifecycle_evidence_guard import (
    WbsLifecycleEvidenceSubmission,
    evaluate_wbs_lifecycle_evidence,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_GUARDS_CONFIG_PATH = (
    REPO_ROOT / "config" / "run_intake" / "evidence_guards.yaml"
)
EVIDENCE_GUARDS_CONFIG_SCHEMA = "dutchbay.run_intake.evidence_guards.v1"
STEP2_EVIDENCE_REPORT_SCHEMA = "dutchbay.run_intake.step2_evidence_guards.v1"
_ZERO_SHA = "0" * 64
_PLACEHOLDER_SCENARIO_ID = "unsubmitted-step2"
_PATH_KEYS = frozenset({"path", "result_path", "source_path"})
_LOCATOR_PATH_KEY = "source_locator"
_TOP_LEVEL_YAML_KEYS = frozenset({"schema", "hold_banner", "complete_banner", "guards"})
_SINGLE_PATCH_KEYS = frozenset({"guard_id", "submission"})
_BATCH_PATCH_KEYS = frozenset({"submissions"})

_VERIFICATION_TIER_LABELS: Dict[str, str] = {
    "independently_file_verified": "Independently file-verified (registered evidence file + SHA-256)",
    "file_sha256_verified_pending_review": "File SHA-256 verified on disk; pending #1075 FD-04 review decision (not accepted)",
    "caller_asserted_dto": "Caller-asserted DTO (not independently file-authenticated)",
    "refused_2679": "Refused under #2679 (declared flag/hash is not authenticated evidence)",
    "disabled_default_off": "Disabled (enabled=false)",
    "unsubmitted": "Unsubmitted",
    "invalid_payload": "Invalid or incomplete submission",
}


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader subclass that rejects duplicate mapping keys."""

    def construct_mapping(
        self, node: yaml.nodes.MappingNode, deep: bool = False
    ) -> Dict[Any, Any]:
        mapping: Dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                hash(key)
            except TypeError as exc:
                raise ValueError(f"unhashable YAML key: {key!r}") from exc
            if key in mapping:
                raise ValueError(f"duplicate YAML key: {key!r}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


@dataclass(frozen=True)
class _GuardOutcome:
    """Normalized internal result from dispatching one Step 2 guard."""

    accepted: bool
    guard_result_status: str
    reason: str
    verification_tier: str
    row_status: Optional[str] = None
    missing_requirements: Tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceGuardSpec:
    """Config-first metadata for one Step 2 evidence/readiness guard."""

    guard_id: str
    module: str
    title: str
    issue_scope: str
    required_evidence: str
    expected_payload_hint: str


@dataclass(frozen=True)
class EvidenceGuardCatalog:
    """Loaded configuration for Step 2 evidence guards and status banners."""

    hold_banner: str
    complete_banner: str
    guards: Tuple[EvidenceGuardSpec, ...]

    @property
    def guard_ids(self) -> frozenset[str]:
        return frozenset(g.guard_id for g in self.guards)


@dataclass(frozen=True)
class Step2EvidenceGuardReport:
    """Structured Step 2 evaluation across all 13 readiness & evidence guards."""

    total_guards: int
    submitted_count: int
    independently_verified_count: int
    pending_review_count: int
    missing_count: int
    invalid_count: int
    all_guards_schema_submitted: bool
    all_evidence_independently_verified: bool
    all_evidence_submitted: bool
    step2_evidence_complete: bool
    step2_missing_evidence_hold_applies: bool
    hold_applies: bool
    notice_banner: str
    acknowledgement: str
    missing_evidence: Tuple[Dict[str, Any], ...]
    guards: Tuple[Dict[str, Any], ...]
    hold_union: Tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    release_authorized: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the Step 2 guard report to a JSON-ready dictionary."""
        return {
            "schema": STEP2_EVIDENCE_REPORT_SCHEMA,
            "total_guards": self.total_guards,
            "submitted_count": self.submitted_count,
            "independently_verified_count": self.independently_verified_count,
            "pending_review_count": self.pending_review_count,
            "missing_count": self.missing_count,
            "invalid_count": self.invalid_count,
            "all_guards_schema_submitted": self.all_guards_schema_submitted,
            "all_evidence_independently_verified": self.all_evidence_independently_verified,
            "all_evidence_submitted": self.all_evidence_submitted,
            "step2_evidence_complete": self.step2_evidence_complete,
            "step2_missing_evidence_hold_applies": self.step2_missing_evidence_hold_applies,
            "hold_applies": self.hold_applies,
            "notice_banner": self.notice_banner,
            "acknowledgement": self.acknowledgement,
            "missing_evidence": [dict(item) for item in self.missing_evidence],
            "guards": [dict(item) for item in self.guards],
            "hold_union": list(self.hold_union),
            "non_reliance_notice": self.non_reliance_notice,
            "release_authorized": False,
        }


def load_evidence_guard_catalog(
    path: Path = EVIDENCE_GUARDS_CONFIG_PATH,
) -> EvidenceGuardCatalog:
    """Load and strictly validate ``config/run_intake/evidence_guards.yaml``."""
    raw = yaml.load(
        path.read_text(encoding="utf-8"), Loader=_UniqueSafeLoader
    )  # nosec B506
    if (
        not isinstance(raw, Mapping)
        or raw.get("schema") != EVIDENCE_GUARDS_CONFIG_SCHEMA
    ):
        raise ValueError(f"{path}: schema must be {EVIDENCE_GUARDS_CONFIG_SCHEMA!r}")
    extra_top = set(raw) - _TOP_LEVEL_YAML_KEYS
    if extra_top:
        raise ValueError(
            f"{path}: unexpected top-level key(s): "
            f"{', '.join(sorted(str(k) for k in extra_top))}"
        )
    hold_banner = raw.get("hold_banner")
    complete_banner = raw.get("complete_banner")
    if not isinstance(hold_banner, str) or not hold_banner.strip():
        raise ValueError(f"{path}: hold_banner must be a non-empty string")
    if not isinstance(complete_banner, str) or not complete_banner.strip():
        raise ValueError(f"{path}: complete_banner must be a non-empty string")
    raw_guards = raw.get("guards")
    if not isinstance(raw_guards, list) or not raw_guards:
        raise ValueError(f"{path}: guards must be a non-empty list")
    specs: List[EvidenceGuardSpec] = []
    seen: set[str] = set()
    req_keys = (
        "guard_id",
        "module",
        "title",
        "issue_scope",
        "required_evidence",
        "expected_payload_hint",
    )
    req_key_set = frozenset(req_keys)
    for idx, entry in enumerate(raw_guards):
        if not isinstance(entry, Mapping):
            raise ValueError(f"{path}: guards[{idx}] must be a mapping")
        extra_entry = set(entry) - req_key_set
        if extra_entry:
            raise ValueError(
                f"{path}: guards[{idx}] unexpected key(s): "
                f"{', '.join(sorted(str(k) for k in extra_entry))}"
            )
        for key in req_keys:
            val = entry.get(key)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(
                    f"{path}: guards[{idx}].{key} must be a non-empty string"
                )
        gid = entry["guard_id"].strip()
        if gid in seen:
            raise ValueError(f"{path}: duplicate guard_id {gid!r}")
        seen.add(gid)
        specs.append(
            EvidenceGuardSpec(
                guard_id=gid,
                module=entry["module"].strip(),
                title=entry["title"].strip(),
                issue_scope=entry["issue_scope"].strip(),
                required_evidence=entry["required_evidence"].strip(),
                expected_payload_hint=entry["expected_payload_hint"].strip(),
            )
        )
    return EvidenceGuardCatalog(
        hold_banner=hold_banner.strip(),
        complete_banner=complete_banner.strip(),
        guards=tuple(specs),
    )


def _is_allowed_host_mount_symlink(ancestor: Path) -> bool:
    """Allow macOS /private firmlinks and direct /Users/<user>/<mount> -> /Volumes/... symlinks."""
    try:
        resolved = ancestor.resolve()
    except (OSError, RuntimeError):
        return False
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    return (
        ancestor.parent.parent == Path("/Users")
        and ancestor.is_dir()
        and resolved.parts[:2] == ("/", "Volumes")
        and resolved != Path("/Volumes")
    )


def _check_candidate_no_symlink(
    value: str,
    where: str,
    key: str,
    *,
    only_if_local_path: bool,
) -> None:
    candidate = Path(value)
    if os.path.islink(value) or candidate.is_symlink():
        raise ValueError(f"{where}.{key} must not be a symlink: {value!r}")
    if only_if_local_path:
        has_local_ancestor = candidate.is_absolute() or any(
            str(anc) not in ("", ".") and (anc.exists() or anc.is_symlink())
            for anc in candidate.parents
        )
        if not candidate.exists() and not has_local_ancestor:
            return
    for ancestor in candidate.parents:
        if ancestor.is_symlink() and not _is_allowed_host_mount_symlink(ancestor):
            raise ValueError(
                f"{where}.{key} ancestor must not be a symlink: {ancestor}"
            )


def _reject_symlinked_paths(obj: Any, where: str = "submission") -> None:
    """Recursively reject symlinked filesystem paths referenced in a payload."""
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if key in _PATH_KEYS and isinstance(value, str) and value.strip():
                _check_candidate_no_symlink(
                    value, where, str(key), only_if_local_path=False
                )
            elif key == _LOCATOR_PATH_KEY and isinstance(value, str) and value.strip():
                _check_candidate_no_symlink(
                    value, where, str(key), only_if_local_path=True
                )
            else:
                _reject_symlinked_paths(value, f"{where}.{key}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _reject_symlinked_paths(item, f"{where}[{idx}]")


def _require_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a JSON object; got {type(value).__name__}")
    return value


def _require_sequence(value: Any, name: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
        value, Sequence
    ):
        raise ValueError(f"{name} must be a JSON array; got {type(value).__name__}")
    return list(value)


def _eval_ann_pipeline(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        receipt = evaluate_ann_pipeline_execution(
            AnnPipelineExecutionRequest(
                scenario_id=_PLACEHOLDER_SCENARIO_ID,
                engine_sha256=_ZERO_SHA,
                resolved_config_sha256=_ZERO_SHA,
                a01_register_sha256=_ZERO_SHA,
                enabled=False,
            ),
            (),
            runtime_evidence_verified=False,
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason=f"Not submitted ({len(receipt.owner_questions)} owner question(s) open)",
            verification_tier="unsubmitted",
        )
    req_raw = _require_mapping(payload.get("request"), "request")
    recs_raw = _require_sequence(payload.get("records", ()), "records")
    runtime_verified = payload.get("runtime_evidence_verified", False)
    if type(runtime_verified) is not bool:
        raise ValueError("runtime_evidence_verified must be a boolean")
    request = AnnPipelineExecutionRequest(**dict(req_raw))
    records = tuple(
        AnnProducerExecutionRecord(**dict(_require_mapping(r, f"records[{i}]")))
        for i, r in enumerate(recs_raw)
    )
    receipt = evaluate_ann_pipeline_execution(
        request, records, runtime_evidence_verified=runtime_verified
    )
    if not request.enabled:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="ANN pipeline execution guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    ok = (
        receipt.effective_admitted
        and receipt.total_packages > 0
        and receipt.executed_count == receipt.total_packages
    )
    if ok:
        return _GuardOutcome(
            accepted=True,
            guard_result_status="admitted_hold_active",
            reason=(
                "Independently file-verified ("
                f"{receipt.executed_count}/{receipt.total_packages} packages bound via #2249 register; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    tier = "refused_2679" if request.synthetic_only else "invalid_payload"
    return _GuardOutcome(
        accepted=False,
        guard_result_status="incomplete",
        reason=(
            f"Incomplete execution ({receipt.executed_count}/{receipt.total_packages} executed, "
            f"effective_admitted={receipt.effective_admitted}, synthetic_only={request.synthetic_only})"
        ),
        verification_tier=tier,
    )


def _eval_ann_residual_harness(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        evaluate_ann_residual_harness_guard(None)
        return _GuardOutcome(
            accepted=False,
            guard_result_status="not_submitted",
            reason="Not submitted (residual harness evidence config missing)",
            verification_tier="unsubmitted",
        )
    wrapped = (
        dict(payload)
        if "ann_residual_harness_guard" in payload
        else {"ann_residual_harness_guard": dict(payload)}
    )
    decision = evaluate_ann_residual_harness_guard(wrapped)
    if decision is None:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="Harness guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE":
        return _GuardOutcome(
            accepted=True,
            guard_result_status=decision.status,
            reason=(
                "Independently file-verified ("
                f"{len(decision.authenticated_lots)}/{len(decision.required_lots)} lot(s) bound via #2403 register; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    claimed_auth = any(r.authenticated for r in decision.candidate_references)
    return _GuardOutcome(
        accepted=False,
        guard_result_status=decision.status,
        reason=f"Incomplete (missing lots: {', '.join(decision.missing_lots) or 'none'})",
        verification_tier="refused_2679" if claimed_auth else "invalid_payload",
        missing_requirements=tuple(decision.missing_lots),
    )


def _eval_cfads(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        receipt = evaluate_cfads_evidence_guard(
            CfadsQualificationRequest(
                scenario_id=_PLACEHOLDER_SCENARIO_ID, enabled=False
            ),
            (),
            runtime_evidence_verified=False,
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason=f"Not submitted ({len(receipt.owner_questions)} CFADS evidence categories open)",
            verification_tier="unsubmitted",
        )
    req_raw = _require_mapping(payload.get("request"), "request")
    ev_raw = _require_sequence(payload.get("evidence", ()), "evidence")
    runtime_verified = payload.get("runtime_evidence_verified", False)
    if type(runtime_verified) is not bool:
        raise ValueError("runtime_evidence_verified must be a boolean")
    request = CfadsQualificationRequest(**dict(req_raw))
    evidence = tuple(
        CfadsEvidenceRecord(**dict(_require_mapping(r, f"evidence[{i}]")))
        for i, r in enumerate(ev_raw)
    )
    receipt = evaluate_cfads_evidence_guard(
        request, evidence, runtime_evidence_verified=runtime_verified
    )
    if not request.enabled:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="CFADS guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if request.synthetic_only:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="refused_synthetic_only_2679",
            reason=(
                "Synthetic-only CFADS submission refused (#2679): "
                f"{receipt.satisfied_categories}/4 categories verified, "
                "synthetic_only=True; non-synthetic authenticated file evidence is required"
            ),
            verification_tier="refused_2679",
        )
    return _GuardOutcome(
        accepted=True,
        guard_result_status="verified_hold_active",
        reason=(
            "Independently file-verified ("
            f"{receipt.satisfied_categories}/4 CFADS categories bound via #1991 register; HOLDs preserved)"
        ),
        verification_tier="independently_file_verified",
    )


def _eval_transmission(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        result = evaluate_transmission_evidence_guard(
            CandidateTransmissionSubmission(
                run_id=_PLACEHOLDER_SCENARIO_ID,
                transmission_asset_id="unsubmitted",
                counterparty_utility="unsubmitted",
                investment_capex_usd=0.0,
                annual_annuity_receipt_usd=0.0,
                annuity_tenor_years=1,  # arch01: disabled_default_off schema sentinel
                enabled=False,
            )
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status=result.status,
            reason=f"Not submitted ({', '.join(result.missing_requirements) or 'transmission evidence required'})",
            verification_tier="unsubmitted",
            missing_requirements=tuple(result.missing_requirements),
        )
    data = dict(payload)
    refs_raw = _require_sequence(data.pop("evidence_refs", ()), "evidence_refs")
    refs = tuple(
        TransmissionEvidenceReference(
            **dict(_require_mapping(r, f"evidence_refs[{i}]"))
        )
        for i, r in enumerate(refs_raw)
    )
    result = evaluate_transmission_evidence_guard(
        CandidateTransmissionSubmission(**data, evidence_refs=refs)
    )
    if result.status == "qualified_runtime_transmission":
        return _GuardOutcome(
            accepted=True,
            guard_result_status=result.status,
            reason=(
                "Schema submitted (caller-asserted DTO; not independently file-authenticated; "
                f"{len(result.verified_evidence_sha256s)} utility-declared ref(s); HOLDs preserved)"
            ),
            verification_tier="caller_asserted_dto",
        )
    tier = (
        "disabled_default_off"
        if result.status == "disabled_default_off"
        else "invalid_payload"
    )
    return _GuardOutcome(
        accepted=False,
        guard_result_status=result.status,
        reason=f"Incomplete ({', '.join(result.missing_requirements) or result.status})",
        verification_tier=tier,
        missing_requirements=tuple(result.missing_requirements),
    )


def _eval_feeder(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        result = evaluate_feeder_evidence_guard(
            CandidateFeederSubmission(
                run_id=_PLACEHOLDER_SCENARIO_ID,
                candidate_utility="unsubmitted",
                poc_bus_or_feeder="unsubmitted",
                export_cap_mw=1.0,  # arch01: disabled_default_off schema sentinel
                qsts_timestep_hours=1.0,  # arch01: disabled_default_off schema sentinel
                bess_pcs_mw=1.0,  # arch01: disabled_default_off schema sentinel
                enabled=False,
            )
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status=result.status,
            reason=f"Not submitted ({', '.join(result.missing_requirements) or 'feeder evidence required'})",
            verification_tier="unsubmitted",
            missing_requirements=tuple(result.missing_requirements),
        )
    data = dict(payload)
    refs_raw = _require_sequence(data.pop("evidence_refs", ()), "evidence_refs")
    refs = tuple(
        FeederEvidenceReference(**dict(_require_mapping(r, f"evidence_refs[{i}]")))
        for i, r in enumerate(refs_raw)
    )
    result = evaluate_feeder_evidence_guard(
        CandidateFeederSubmission(**data, evidence_refs=refs)
    )
    if result.status == "held_pending_evidence_review":
        missing_list = ", ".join(result.missing_requirements) or "none"
        return _GuardOutcome(
            accepted=False,
            guard_result_status=result.status,
            reason=(
                f"Pending evidence review ({len(result.verified_evidence_sha256s)} file(s) "
                f"SHA-256 verified on disk; #1075 FD-04 missing={missing_list}; "
                f"canonical_finance_eligible={result.canonical_finance_eligible}; HOLDs preserved)"
            ),
            verification_tier="file_sha256_verified_pending_review",
            row_status="pending_review",
            missing_requirements=tuple(result.missing_requirements),
        )
    tier = (
        "disabled_default_off"
        if result.status == "disabled_default_off"
        else "invalid_payload"
    )
    return _GuardOutcome(
        accepted=False,
        guard_result_status=result.status,
        reason=f"Incomplete ({', '.join(result.missing_requirements) or result.status})",
        verification_tier=tier,
        missing_requirements=tuple(result.missing_requirements),
    )


def _eval_qsts_validation(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        receipt = evaluate_qsts_engineering_validation(
            QstsEngineeringValidationRequest(
                evidence_manifest_sha256=_ZERO_SHA,
                code_sha=_ZERO_SHA,
                model_classification="engineer_prepared_site_model",
                enabled=False,
            ),
            None,
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason=f"Not submitted ({len(receipt.owner_questions)} QSTS validation question(s) open)",
            verification_tier="unsubmitted",
        )
    req_raw = _require_mapping(payload.get("request"), "request")
    tel_raw = payload.get("telemetry")
    telemetry = (
        QstsTelemetrySummary(**dict(_require_mapping(tel_raw, "telemetry")))
        if tel_raw is not None
        else None
    )
    request = QstsEngineeringValidationRequest(**dict(req_raw))
    receipt = evaluate_qsts_engineering_validation(request, telemetry)
    if not request.enabled:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="QSTS validation guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if receipt.engineering_validated:
        return _GuardOutcome(
            accepted=True,
            guard_result_status="engineering_validated_hold_active",
            reason=(
                "Independently file-verified (QSTS telemetry & #1076 engineering validation record bound; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    claimed_unverified = (
        request.engineering_review_attested
        and request.owner_approved
        and not receipt.bound_evidence
    )
    return _GuardOutcome(
        accepted=False,
        guard_result_status="incomplete",
        reason=(
            f"Incomplete (telemetry_verified={receipt.telemetry_verified}, "
            f"engineering_validated={receipt.engineering_validated}; #2679 record required)"
        ),
        verification_tier="refused_2679" if claimed_unverified else "invalid_payload",
    )


def _eval_p03(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        evaluate_p03_claim_object_guard(None)
        return _GuardOutcome(
            accepted=False,
            guard_result_status="not_submitted",
            reason="Not submitted (P03 claim & retained-object evidence missing)",
            verification_tier="unsubmitted",
        )
    wrapped = (
        dict(payload)
        if "p03_claim_object_guard" in payload
        else {"p03_claim_object_guard": dict(payload)}
    )
    decision = evaluate_p03_claim_object_guard(wrapped)
    if decision is None:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="P03 guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE":
        return _GuardOutcome(
            accepted=True,
            guard_result_status=decision.status,
            reason=(
                f"Independently file-verified ({decision.verified_claim_count}/{decision.expected_claim_count} claims, "
                f"{decision.retained_object_count}/{decision.expected_retained_object_count} retained objects; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    return _GuardOutcome(
        accepted=False,
        guard_result_status=decision.status,
        reason=f"Incomplete ({decision.verified_claim_count}/{decision.expected_claim_count} claims, {decision.retained_object_count}/{decision.expected_retained_object_count} retained objects)",
        verification_tier="invalid_payload",
    )


def _eval_aep_qsts_wiring(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        evaluate_aep_qsts_wiring_guard(None)
        return _GuardOutcome(
            accepted=False,
            guard_result_status="not_submitted",
            reason="Not submitted (AEP/QSTS finance-wiring evidence missing)",
            verification_tier="unsubmitted",
        )
    wrapped = (
        dict(payload)
        if "aep_qsts_wiring_guard" in payload
        else {"aep_qsts_wiring_guard": dict(payload)}
    )
    decision = evaluate_aep_qsts_wiring_guard(wrapped)
    if decision is None:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="Wiring guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE":
        return _GuardOutcome(
            accepted=True,
            guard_result_status=decision.status,
            reason=(
                "Independently file-verified (AEP/QSTS #1078 wiring outcome bound via register; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    claimed_auth = any(r.authenticated for r in decision.outcome_references)
    return _GuardOutcome(
        accepted=False,
        guard_result_status=decision.status,
        reason=f"Incomplete (upstream_1075={decision.upstream_1075_accepted}, upstream_1076={decision.upstream_1076_accepted}, {len(decision.owner_questions)} question(s) open)",
        verification_tier="refused_2679" if claimed_auth else "invalid_payload",
    )


def _eval_lender_terms(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        receipt = evaluate_lender_terms_intake_guard(
            LenderTermsCandidate(enabled=False), ()
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason=f"Not submitted ({len(receipt.owner_questions)} term-sheet item(s) missing)",
            verification_tier="unsubmitted",
        )
    cand_raw = _require_mapping(payload.get("candidate"), "candidate")
    refs_raw = _require_sequence(payload.get("evidence_refs", ()), "evidence_refs")
    req_auth = payload.get("require_authenticated_evidence", True)
    if type(req_auth) is not bool or not req_auth:
        raise ValueError("require_authenticated_evidence must remain true")
    candidate = LenderTermsCandidate(**dict(cand_raw))
    refs = tuple(
        TermSheetEvidenceRef(**dict(_require_mapping(r, f"evidence_refs[{i}]")))
        for i, r in enumerate(refs_raw)
    )
    receipt = evaluate_lender_terms_intake_guard(
        candidate,
        refs,
        require_authenticated_evidence=True,
        claim_bankable=False,
    )
    if not candidate.enabled:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="Lender terms guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if receipt.all_terms_verified:
        return _GuardOutcome(
            accepted=True,
            guard_result_status="verified_hold_active",
            reason=(
                "Schema submitted (caller-asserted DTO; not independently file-authenticated; "
                f"{receipt.evidence_count_satisfied} term-sheet evidence items; HOLDs preserved)"
            ),
            verification_tier="caller_asserted_dto",
        )
    return _GuardOutcome(
        accepted=False,
        guard_result_status="incomplete",
        reason=f"Incomplete ({receipt.evidence_count_satisfied} verified; {len(receipt.owner_questions)} open question(s))",
        verification_tier="invalid_payload",
    )


def _eval_mmra_lockup(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        result = evaluate_mmra_lockup_evidence_guard(
            CandidateMmraLockupSubmission(
                run_id=_PLACEHOLDER_SCENARIO_ID,
                facility_name="unsubmitted",
                mmra_target_usd=1.0,  # arch01: disabled_default_off schema sentinel
                mmra_funding_source="cash_at_close",
                soft_lockup_dscr=1.0,  # arch01: disabled_default_off schema sentinel
                hard_lockup_dscr=1.0,  # arch01: disabled_default_off schema sentinel
                multi_year_cure_years=1,  # arch01: disabled_default_off schema sentinel
                enabled=False,
            )
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status=result.status,
            reason=f"Not submitted ({', '.join(result.missing_requirements) or 'MMRA/lock-up evidence required'})",
            verification_tier="unsubmitted",
            missing_requirements=tuple(result.missing_requirements),
        )
    data = dict(payload)
    refs_raw = _require_sequence(data.pop("evidence_refs", ()), "evidence_refs")
    refs = tuple(
        MmraLockupEvidenceReference(**dict(_require_mapping(r, f"evidence_refs[{i}]")))
        for i, r in enumerate(refs_raw)
    )
    result = evaluate_mmra_lockup_evidence_guard(
        CandidateMmraLockupSubmission(**data, evidence_refs=refs)
    )
    if result.status == "qualified_runtime_mmra_lockup":
        return _GuardOutcome(
            accepted=True,
            guard_result_status=result.status,
            reason=(
                "Independently file-verified ("
                f"{len(result.verified_evidence_sha256s)} lender file(s) + #1400 review record bound; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    if result.status == "held_pending_evidence_review":
        missing_list = ", ".join(result.missing_requirements) or "none"
        return _GuardOutcome(
            accepted=False,
            guard_result_status=result.status,
            reason=(
                f"Pending evidence review ({len(result.verified_evidence_sha256s)} file(s) "
                f"SHA-256 verified on disk; #1400 missing={missing_list}; "
                f"canonical_finance_eligible={result.canonical_finance_eligible}; HOLDs preserved)"
            ),
            verification_tier="file_sha256_verified_pending_review",
            row_status="pending_review",
            missing_requirements=tuple(result.missing_requirements),
        )
    tier = (
        "disabled_default_off"
        if result.status == "disabled_default_off"
        else "invalid_payload"
    )
    return _GuardOutcome(
        accepted=False,
        guard_result_status=result.status,
        reason=f"Incomplete ({', '.join(result.missing_requirements) or result.status})",
        verification_tier=tier,
        missing_requirements=tuple(result.missing_requirements),
    )


def _eval_native_currency_fx(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        receipt = evaluate_native_currency_fx_guard(
            NativeCurrencyCandidate(enabled=False), ()
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason=f"Not submitted ({len(receipt.owner_questions)} currency/FX item(s) missing)",
            verification_tier="unsubmitted",
        )
    cand_raw = _require_mapping(payload.get("candidate"), "candidate")
    refs_raw = _require_sequence(payload.get("evidence_refs", ()), "evidence_refs")
    req_auth = payload.get("require_authenticated_evidence", True)
    if type(req_auth) is not bool or not req_auth:
        raise ValueError("require_authenticated_evidence must remain true")
    candidate = NativeCurrencyCandidate(**dict(cand_raw))
    refs = tuple(
        NativeCurrencyEvidenceRef(**dict(_require_mapping(r, f"evidence_refs[{i}]")))
        for i, r in enumerate(refs_raw)
    )
    receipt = evaluate_native_currency_fx_guard(
        candidate,
        refs,
        require_authenticated_evidence=True,
        claim_bankable=False,
    )
    if not candidate.enabled:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="Native currency/FX guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if receipt.all_evidence_verified:
        return _GuardOutcome(
            accepted=True,
            guard_result_status="verified_hold_active",
            reason=(
                "Schema submitted (caller-asserted DTO; not independently file-authenticated; "
                f"{receipt.evidence_count_satisfied} currency/FX evidence items declared; HOLDs preserved)"
            ),
            verification_tier="caller_asserted_dto",
        )
    return _GuardOutcome(
        accepted=False,
        guard_result_status="incomplete",
        reason=f"Incomplete ({receipt.evidence_count_satisfied} verified; {len(receipt.owner_questions)} open question(s))",
        verification_tier="invalid_payload",
    )


def _eval_r10_settlement(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        receipt = evaluate_r10_settlement_intake_guard(
            R10SettlementCandidate(enabled=False), ()
        )
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason=f"Not submitted ({len(receipt.owner_questions)} R10 settlement item(s) missing)",
            verification_tier="unsubmitted",
        )
    cand_raw = _require_mapping(payload.get("candidate"), "candidate")
    refs_raw = _require_sequence(payload.get("evidence_refs", ()), "evidence_refs")
    req_auth = payload.get("require_authenticated_evidence", True)
    if type(req_auth) is not bool or not req_auth:
        raise ValueError("require_authenticated_evidence must remain true")
    cand_dict = dict(cand_raw)
    crr_raw = cand_dict.get("covenant_replay_receipt")
    if isinstance(crr_raw, Mapping):
        cand_dict["covenant_replay_receipt"] = CovenantReplayReceipt(**dict(crr_raw))
    candidate = R10SettlementCandidate(**cand_dict)
    refs = tuple(
        R10EvidenceRef(**dict(_require_mapping(r, f"evidence_refs[{i}]")))
        for i, r in enumerate(refs_raw)
    )
    receipt = evaluate_r10_settlement_intake_guard(
        candidate,
        refs,
        require_authenticated_evidence=True,
        claim_bankable=False,
    )
    if not candidate.enabled:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="R10 settlement guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
        )
    if receipt.all_evidence_verified:
        return _GuardOutcome(
            accepted=True,
            guard_result_status="verified_hold_active",
            reason=(
                "Independently file-verified ("
                f"{receipt.evidence_count_satisfied} R10 settlement evidence items bound via #2049 register; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    return _GuardOutcome(
        accepted=False,
        guard_result_status="incomplete",
        reason=f"Incomplete ({receipt.evidence_count_satisfied} verified; {len(receipt.owner_questions)} open question(s))",
        verification_tier="invalid_payload",
    )


def _eval_wbs_lifecycle(payload: Optional[Mapping[str, Any]]) -> _GuardOutcome:
    if payload is None:
        assessment = evaluate_wbs_lifecycle_evidence((), enabled=False)
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason=f"Not submitted (missing categories: {', '.join(assessment.missing_categories)})",
            verification_tier="unsubmitted",
            missing_requirements=tuple(assessment.missing_categories),
        )
    enabled = payload.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    subs_raw = _require_sequence(payload.get("submissions", ()), "submissions")
    submissions = tuple(
        WbsLifecycleEvidenceSubmission(**dict(_require_mapping(s, f"submissions[{i}]")))
        for i, s in enumerate(subs_raw)
    )
    assessment = evaluate_wbs_lifecycle_evidence(submissions, enabled=enabled)
    if not enabled or not assessment.enabled:
        return _GuardOutcome(
            accepted=False,
            guard_result_status="disabled_default_off",
            reason="WBS lifecycle guard remained disabled (enabled=false)",
            verification_tier="disabled_default_off",
            missing_requirements=tuple(assessment.missing_categories),
        )
    if not assessment.missing_categories:
        return _GuardOutcome(
            accepted=True,
            guard_result_status="verified_hold_active",
            reason=(
                "Independently file-verified ("
                f"{len(assessment.verified_categories)} WBS categories bound via #2226 register; HOLDs preserved)"
            ),
            verification_tier="independently_file_verified",
        )
    claimed_wbs = any(s.authenticated and s.owner_approved for s in submissions)
    return _GuardOutcome(
        accepted=False,
        guard_result_status="incomplete",
        reason=f"Incomplete (missing categories: {', '.join(assessment.missing_categories)}; #2679 record required)",
        verification_tier="refused_2679" if claimed_wbs else "invalid_payload",
        missing_requirements=tuple(assessment.missing_categories),
    )


_DISPATCH: Dict[str, Callable[[Optional[Mapping[str, Any]]], _GuardOutcome]] = {
    "ann_pipeline_execution": _eval_ann_pipeline,
    "ann_residual_harness": _eval_ann_residual_harness,
    "cfads_evidence_submission": _eval_cfads,
    "transmission_evidence": _eval_transmission,
    "feeder_evidence": _eval_feeder,
    "qsts_engineering_validation": _eval_qsts_validation,
    "p03_claim_object": _eval_p03,
    "aep_qsts_wiring": _eval_aep_qsts_wiring,
    "lender_terms_intake": _eval_lender_terms,
    "mmra_lockup_evidence": _eval_mmra_lockup,
    "native_currency_fx": _eval_native_currency_fx,
    "r10_settlement_intake": _eval_r10_settlement,
    "wbs_lifecycle_evidence": _eval_wbs_lifecycle,
}


def validate_evidence_submission_patch(
    payload: Mapping[str, Any],
    *,
    catalog: Optional[EvidenceGuardCatalog] = None,
) -> Dict[str, Dict[str, Any]]:
    """Validate a ``POST /api/evidence/submit`` request body fail-closed.

    Accepts either ``{"guard_id": "...", "submission": {...}}`` or
    ``{"submissions": {"<guard_id>": {...}, ...}}`` and rejects unknown guard IDs,
    unexpected top-level keys, non-object payloads, conflicting modes, empty updates,
    and symlinked paths.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("evidence submission body must be a JSON object")
    cat = catalog or load_evidence_guard_catalog()
    has_single = "guard_id" in payload or "submission" in payload
    has_batch = "submissions" in payload
    if has_single and has_batch:
        raise ValueError(
            "pass either single {'guard_id', 'submission'} or batch {'submissions'}, not both"
        )
    if not has_single and not has_batch:
        raise ValueError(
            "body must contain {'guard_id', 'submission'} or {'submissions'}"
        )

    patch: Dict[str, Dict[str, Any]] = {}
    if has_single:
        extra_single = set(payload) - _SINGLE_PATCH_KEYS
        if extra_single:
            raise ValueError(
                "unexpected top-level key(s): "
                f"{', '.join(sorted(str(k) for k in extra_single))}"
            )
        gid = payload.get("guard_id")
        if not isinstance(gid, str) or gid not in cat.guard_ids:
            raise ValueError(f"unknown guard_id: {gid!r}")
        sub = _require_mapping(payload.get("submission"), "submission")
        _reject_symlinked_paths(sub, f"submissions.{gid}")
        patch[gid] = dict(sub)
        return patch

    extra_batch = set(payload) - _BATCH_PATCH_KEYS
    if extra_batch:
        raise ValueError(
            "unexpected top-level key(s): "
            f"{', '.join(sorted(str(k) for k in extra_batch))}"
        )
    raw_batch = _require_mapping(payload.get("submissions"), "submissions")
    if not raw_batch:
        raise ValueError("submissions must contain at least one guard entry")
    for gid, sub_raw in raw_batch.items():
        if not isinstance(gid, str) or gid not in cat.guard_ids:
            raise ValueError(f"unknown guard_id: {gid!r}")
        sub = _require_mapping(sub_raw, f"submissions.{gid}")
        _reject_symlinked_paths(sub, f"submissions.{gid}")
        patch[gid] = dict(sub)
    return patch


def evaluate_step2_evidence_guards(
    evidence_submissions: Optional[Mapping[str, Any]] = None,
    *,
    catalog: Optional[EvidenceGuardCatalog] = None,
) -> Step2EvidenceGuardReport:
    """Evaluate all 13 Step 2 readiness & evidence guards without lifting any HOLD."""
    cat = catalog or load_evidence_guard_catalog()
    if set(_DISPATCH) != cat.guard_ids:
        raise ValueError(
            "evidence_guards.yaml guard IDs do not match Step 2 dispatcher registry"
        )
    submitted_map: Mapping[str, Any]
    if evidence_submissions is None:
        submitted_map = {}
    elif isinstance(evidence_submissions, Mapping):
        non_str = [k for k in evidence_submissions if not isinstance(k, str)]
        if non_str:
            raise ValueError(
                "evidence_submissions keys must be strings; got: "
                f"{', '.join(sorted(repr(k) for k in non_str))}"
            )
        unknown = sorted(str(k) for k in (set(evidence_submissions) - cat.guard_ids))
        if unknown:
            raise ValueError(f"unknown guard_id(s): {', '.join(unknown)}")
        submitted_map = evidence_submissions
    else:
        raise ValueError("evidence_submissions must be a mapping or None")

    records: List[Dict[str, Any]] = []
    missing_records: List[Dict[str, Any]] = []
    submitted_count = 0
    pending_review_count = 0
    missing_count = 0
    invalid_count = 0
    file_verified_count = 0
    caller_asserted_count = 0

    for spec in cat.guards:
        raw_entry = submitted_map.get(spec.guard_id)
        if raw_entry is None:
            outcome = _DISPATCH[spec.guard_id](None)
            status = "missing"
            missing_count += 1
        elif not isinstance(raw_entry, Mapping):
            outcome = _GuardOutcome(
                accepted=False,
                guard_result_status="invalid_payload_type",
                reason=(
                    f"ValueError: expected JSON object for {spec.guard_id}; "
                    f"got {type(raw_entry).__name__}"
                ),
                verification_tier="invalid_payload",
            )
            status = "invalid"
            invalid_count += 1
        else:
            try:
                _reject_symlinked_paths(raw_entry, spec.guard_id)
                outcome = _DISPATCH[spec.guard_id](raw_entry)
            except Exception as exc:  # noqa: BLE001 - reported fail-closed as invalid
                tier = (
                    "refused_2679"
                    if isinstance(
                        exc,
                        (
                            CfadsEvidenceGuardError,
                            LenderTermsIntakeGuardError,
                            AnnPipelineExecutionGuardError,
                            ResidualHarnessGateError,
                            AepQstsWiringGateError,
                            R10SettlementIntakeGuardError,
                        ),
                    )
                    and "refused" in str(exc).lower()
                    else "invalid_payload"
                )
                outcome = _GuardOutcome(
                    accepted=False,
                    guard_result_status="validation_error",
                    reason=f"{type(exc).__name__}: {exc}",
                    verification_tier=tier,
                )
            if outcome.accepted:
                status = "submitted"
                submitted_count += 1
                if outcome.verification_tier == "independently_file_verified":
                    file_verified_count += 1
                else:
                    caller_asserted_count += 1
            elif outcome.row_status == "pending_review":
                status = "pending_review"
                pending_review_count += 1
            else:
                status = "invalid"
                invalid_count += 1

        verification_label = _VERIFICATION_TIER_LABELS.get(
            outcome.verification_tier, outcome.verification_tier
        )
        row = {
            "guard_id": spec.guard_id,
            "module": spec.module,
            "title": spec.title,
            "issue_scope": spec.issue_scope,
            "status": status,
            "guard_result_status": outcome.guard_result_status,
            "verification_tier": outcome.verification_tier,
            "verification_label": verification_label,
            "missing_requirements": list(outcome.missing_requirements),
            "required_evidence": spec.required_evidence,
            "expected_payload_hint": spec.expected_payload_hint,
            "reason": outcome.reason,
        }
        records.append(row)
        if status != "submitted":
            missing_records.append(
                {
                    "guard_id": spec.guard_id,
                    "module": spec.module,
                    "title": spec.title,
                    "issue_scope": spec.issue_scope,
                    "status": status,
                    "verification_tier": outcome.verification_tier,
                    "verification_label": verification_label,
                    "missing_requirements": list(outcome.missing_requirements),
                    "required_evidence": spec.required_evidence,
                    "reason": outcome.reason,
                }
            )

    total = len(cat.guards)
    independently_verified_count = sum(
        1 for r in records if r["verification_tier"] == "independently_file_verified"
    )
    all_guards_schema_submitted = (
        submitted_count == total
        and pending_review_count == 0
        and missing_count == 0
        and invalid_count == 0
    )
    all_evidence_independently_verified = (
        all_guards_schema_submitted and independently_verified_count == total
    )
    step2_missing_hold = not all_evidence_independently_verified
    hold_applies = bool(HOLD_UNION) or step2_missing_hold
    if all_evidence_independently_verified:
        banner = cat.complete_banner
        acknowledgement = (
            f"All {total} Step 2 evidence guard checks independently file-verified "
            f"({independently_verified_count}/{total}); surviving HOLD_UNION "
            f"({', '.join(HOLD_UNION)}) remains active and release_authorized=False."
        )
    elif all_guards_schema_submitted:
        banner = (
            f"All {total} Step 2 guards schema-submitted "
            f"({independently_verified_count} independently file-verified, "
            f"{caller_asserted_count} caller-asserted DTO — not independently file-authenticated); "
            "Step 2 evidence is NOT complete and active HOLD_UNION remains in force"
        )
        acknowledgement = (
            f"All {total} Step 2 guards schema-submitted "
            f"({independently_verified_count} independently file-verified, "
            f"{caller_asserted_count} caller-asserted DTO — not independently file-authenticated); "
            f"step2_evidence_complete=False, surviving HOLD_UNION ({', '.join(HOLD_UNION)}) "
            "remains active and release_authorized=False."
        )
    else:
        banner = cat.hold_banner
        incomplete = pending_review_count + missing_count + invalid_count
        acknowledgement = (
            f"{incomplete} of {total} evidence packages missing/incomplete "
            f"({submitted_count} accepted, {pending_review_count} pending review, "
            f"{missing_count} missing, {invalid_count} invalid)."
        )
    return Step2EvidenceGuardReport(
        total_guards=total,
        submitted_count=submitted_count,
        independently_verified_count=independently_verified_count,
        pending_review_count=pending_review_count,
        missing_count=missing_count,
        invalid_count=invalid_count,
        all_guards_schema_submitted=all_guards_schema_submitted,
        all_evidence_independently_verified=all_evidence_independently_verified,
        all_evidence_submitted=all_evidence_independently_verified,
        step2_evidence_complete=all_evidence_independently_verified,
        step2_missing_evidence_hold_applies=step2_missing_hold,
        hold_applies=hold_applies,
        notice_banner=banner,
        acknowledgement=acknowledgement,
        missing_evidence=tuple(missing_records),
        guards=tuple(records),
    )


def render_step2_evidence_guards_html(report: Step2EvidenceGuardReport) -> str:
    """Render the server-side Step 2 evidence-guard notice, missing list, and submit controls."""
    banner_cls = "warn" if report.hold_applies else "ok"
    hold_union_text = ", ".join(report.hold_union) if report.hold_union else "none"
    items_html = "".join(
        "<li><strong>"
        f"{html_lib.escape(str(item['title']))}</strong> "
        f"(<code>{html_lib.escape(str(item['guard_id']))}</code> · "
        f"<code>{html_lib.escape(str(item['module']))}</code> · "
        f"{html_lib.escape(str(item['status']))} · "
        f"<code>{html_lib.escape(str(item.get('verification_tier', '')))}</code>): "
        f"{html_lib.escape(str(item['required_evidence']))} — "
        f"<em>{html_lib.escape(str(item['reason']))}</em>"
        + (
            " [missing_requirements: "
            f"<code>{html_lib.escape(', '.join(str(r) for r in item['missing_requirements']))}</code>]"
            if item.get("missing_requirements")
            else ""
        )
        + "</li>"
        for item in report.missing_evidence
    )
    if not items_html:
        if report.all_evidence_independently_verified:
            items_html = (
                "<li>None — all 13 Step 2 evidence guard checks independently "
                "file-verified (surviving HOLD_UNION remains active and "
                "release_authorized=False).</li>"
            )
        else:
            items_html = (
                "<li>No unsubmitted/invalid rows, but NOT independently verified "
                f"({report.independently_verified_count}/{report.total_guards} "
                "independently file-verified; caller-asserted DTOs remain unverified; "
                "surviving HOLD_UNION remains active and release_authorized=False).</li>"
            )
    options_html = "".join(
        f'<option value="{html_lib.escape(str(g["guard_id"]), quote=True)}">'
        f"{html_lib.escape(str(g['title']))} ({html_lib.escape(str(g['guard_id']))})</option>"
        for g in report.guards
    )
    return (
        '<section class="panel" id="step2-evidence-guards">'
        "<h2>Step 2 Readiness &amp; Evidence Guards (13 Checks)</h2>"
        f'<div id="evidence-notice-banner" class="{banner_cls}" role="status">'
        f"{html_lib.escape(report.notice_banner)}</div>"
        f'<p id="evidence-acknowledgement" class="muted">'
        f"{html_lib.escape(report.acknowledgement)}</p>"
        f'<p id="evidence-hold-union" class="muted">'
        f"Active HOLD_UNION: {html_lib.escape(hold_union_text)} — "
        "release_authorized=false.</p>"
        "<h3>Missing / Incomplete Evidence</h3>"
        f'<ul id="evidence-missing-list">{items_html}</ul>'
        '<div id="evidence-submit-panel">'
        "<h3>Submit Evidence &amp; Re-check</h3>"
        '<label for="evidence-guard-select">Evidence guard</label>'
        f'<select id="evidence-guard-select">{options_html}</select>'
        '<label for="evidence-payload-input">Structured evidence JSON (guard payload or batch <code>{"submissions": {...}}</code>)</label>'
        '<textarea id="evidence-payload-input" rows="5" placeholder="{}"></textarea>'
        '<p><button type="button" id="evidence-submit-btn" class="primary">Submit Evidence &amp; Re-check</button></p>'
        '<p id="evidence-submit-status" class="muted" role="status"></p>'
        "</div>"
        "</section>"
    )


__all__ = [
    "EVIDENCE_GUARDS_CONFIG_PATH",
    "EVIDENCE_GUARDS_CONFIG_SCHEMA",
    "STEP2_EVIDENCE_REPORT_SCHEMA",
    "EvidenceGuardCatalog",
    "EvidenceGuardSpec",
    "Step2EvidenceGuardReport",
    "evaluate_step2_evidence_guards",
    "load_evidence_guard_catalog",
    "render_step2_evidence_guards_html",
    "validate_evidence_submission_patch",
]
