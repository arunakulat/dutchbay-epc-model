"""Runtime ANN Q&A and POC feeder evidence-submission guard (#1075, #1076, #1078, #2346).

Provides a default-off, fail-closed gate that collects candidate utility/feeder/QSTS
inputs and authenticated POC feeder evidence references (``path``, ``locator``,
``sha256``, same-run binding), emits structured :class:`IntendedDecision` owner
questions, and enforces ``bankable=False`` plus ``HOLD_UNION``
(:func:`analytics.run_identity.check_no_hold_withdrawal`).

A declared ``authenticated_by_utility`` never qualifies a feeder by itself (#2679). The
named file must exist outside the repository and match its SHA-256, and the result still
waits for the documented evidence review that #1075 asks for. No such review can be
recorded yet, so ``canonical_finance_eligible`` is always ``False``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from analytics.audit_evidence_admission import refuse_lifted_hold
from analytics.evidence_document import EvidenceDocumentError, verify_file
from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
SCHEMA_VERSION: str = "dutchbay.feeder_evidence_guard.v1"
DEFAULT_ENABLED: bool = False
VALID_EVIDENCE_CLASSES: frozenset[str] = frozenset(
    {
        "synthetic_placeholder",
        "test_fixture",
        "authenticated_utility_feeder",
    }
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_VALID_FEEDER_STATUSES = frozenset(
    {
        "disabled_default_off",
        "held_pending_authenticated_feeder",
        "held_pending_evidence_review",
    }
)


def _is_placeholder_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


def _require_non_empty_str(value: object, field_name: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_bool(value: object, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a boolean")
    return value


def _require_finite_float(
    value: object,
    field_name: str,
    *,
    allow_zero: bool = False,
) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be finite")
    if allow_zero:
        if num < 0.0:
            raise ValueError(f"{field_name} must be >= 0")
    elif num <= 0.0:
        raise ValueError(f"{field_name} must be > 0")
    return num


@dataclass(frozen=True)
class FeederEvidenceReference:
    """Immutable reference to a POC feeder or QSTS evidence artifact."""

    path: str
    locator: str
    sha256: str
    run_id: str
    evidence_class: str
    authenticated_by_utility: bool = False

    def __post_init__(self) -> None:
        path = _require_non_empty_str(self.path, "evidence_ref.path")
        locator = _require_non_empty_str(self.locator, "evidence_ref.locator")
        sha256 = _require_non_empty_str(self.sha256, "evidence_ref.sha256").lower()
        if not _SHA256_HEX_RE.fullmatch(sha256):
            raise ValueError(
                "evidence_ref.sha256 must be a 64-character lowercase hex SHA-256 digest"
            )
        run_id = _require_non_empty_str(self.run_id, "evidence_ref.run_id")
        ev_class = _require_non_empty_str(
            self.evidence_class, "evidence_ref.evidence_class"
        )
        if ev_class not in VALID_EVIDENCE_CLASSES:
            raise ValueError(
                f"evidence_ref.evidence_class must be one of "
                f"{sorted(VALID_EVIDENCE_CLASSES)}, got {ev_class!r}"
            )
        auth = _require_bool(
            self.authenticated_by_utility, "evidence_ref.authenticated_by_utility"
        )
        if auth and ev_class != "authenticated_utility_feeder":
            raise ValueError(
                "authenticated_by_utility=True requires "
                "evidence_class='authenticated_utility_feeder'"
            )
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "locator", locator)
        object.__setattr__(self, "sha256", sha256)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "evidence_class", ev_class)
        object.__setattr__(self, "authenticated_by_utility", auth)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "path": self.path,
            "locator": self.locator,
            "sha256": self.sha256,
            "run_id": self.run_id,
            "evidence_class": self.evidence_class,
            "authenticated_by_utility": self.authenticated_by_utility,
        }


@dataclass(frozen=True)
class CandidateFeederSubmission:
    """Candidate utility, POC feeder, and QSTS submission for runtime qualification."""

    run_id: str
    candidate_utility: str
    poc_bus_or_feeder: str
    export_cap_mw: float
    qsts_timestep_hours: float
    bess_pcs_mw: float
    enabled: bool = DEFAULT_ENABLED
    evidence_refs: tuple[FeederEvidenceReference, ...] = ()
    narrative_summary: str = ""

    def __post_init__(self) -> None:
        run_id = _require_non_empty_str(self.run_id, "submission.run_id")
        utility = _require_non_empty_str(
            self.candidate_utility, "submission.candidate_utility"
        )
        poc = _require_non_empty_str(
            self.poc_bus_or_feeder, "submission.poc_bus_or_feeder"
        )
        export_cap = _require_finite_float(
            self.export_cap_mw, "submission.export_cap_mw"
        )
        step_h = _require_finite_float(
            self.qsts_timestep_hours, "submission.qsts_timestep_hours"
        )
        pcs_mw = _require_finite_float(
            self.bess_pcs_mw, "submission.bess_pcs_mw", allow_zero=True
        )
        enabled = _require_bool(self.enabled, "submission.enabled")
        if type(self.narrative_summary) is not str:
            raise ValueError("submission.narrative_summary must be a string")
        refs = tuple(self.evidence_refs)
        for idx, ref in enumerate(refs):
            if type(ref) is not FeederEvidenceReference:
                raise ValueError(
                    f"submission.evidence_refs[{idx}] must be a FeederEvidenceReference"
                )
        if self.narrative_summary.strip():
            check_no_hold_withdrawal(
                self.narrative_summary, "feeder_evidence_guard.narrative_summary"
            )
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "candidate_utility", utility)
        object.__setattr__(self, "poc_bus_or_feeder", poc)
        object.__setattr__(self, "export_cap_mw", export_cap)
        object.__setattr__(self, "qsts_timestep_hours", step_h)
        object.__setattr__(self, "bess_pcs_mw", pcs_mw)
        object.__setattr__(self, "enabled", enabled)
        object.__setattr__(self, "evidence_refs", refs)


@dataclass(frozen=True)
class FeederEvidenceGuardResult:
    """Fail-closed qualification result, owner questions, and HOLD enforcement."""

    schema_version: str
    status: str
    enabled: bool
    run_id: str
    bankable: bool
    canonical_finance_eligible: bool
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    owner_questions: tuple[IntendedDecision, ...]
    missing_requirements: tuple[str, ...]
    verified_evidence_sha256s: tuple[str, ...]
    digest_sha256: str

    def __post_init__(self) -> None:
        _require_bool(self.enabled, "result.enabled")
        _require_bool(self.bankable, "result.bankable")
        _require_bool(
            self.canonical_finance_eligible, "result.canonical_finance_eligible"
        )
        if self.status not in _VALID_FEEDER_STATUSES:
            raise ValueError(f"unsupported feeder guard status: {self.status!r}")
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is None and self.canonical_finance_eligible is not False:
            lifted = "result_claims_canonical_finance_eligible_without_review_route"
        if lifted is not None:
            raise ValueError(f"feeder guard result violates HOLD/review gate: {lifted}")

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "enabled": self.enabled,
            "run_id": self.run_id,
            "bankable": self.bankable,
            "canonical_finance_eligible": self.canonical_finance_eligible,
            "hold_union": list(self.hold_union),
            "non_reliance_notice": self.non_reliance_notice,
            "owner_questions": [q.model_dump() for q in self.owner_questions],
            "missing_requirements": list(self.missing_requirements),
            "verified_evidence_sha256s": list(self.verified_evidence_sha256s),
            "digest_sha256": self.digest_sha256,
        }


def _build_pending_owner_questions(
    submission: CandidateFeederSubmission,
) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="FD-01",
            decision_question=(
                f"Confirm authenticated utility feeder model and SHA-256 for "
                f"{submission.candidate_utility} POC {submission.poc_bus_or_feeder} "
                f"(#1075, #1076)."
            ),
            decision_owner_role="GEO / Utility Grid Lead",
        ),
        IntendedDecision(
            decision_id="FD-02",
            decision_question=(
                f"Confirm contractual POC export cap ({submission.export_cap_mw:.3f} MW) "
                f"and operator-instructed curtailment schedule vs self-curtailment "
                f"at {submission.qsts_timestep_hours:.4f}h resolution (#1076, #2346)."
            ),
            decision_owner_role="Owner / Commercial & Grid Operations",
        ),
        IntendedDecision(
            decision_id="FD-03",
            decision_question=(
                f"Confirm BESS PCS limit ({submission.bess_pcs_mw:.3f} MW) and "
                f"chronological curtailment-absorption eligibility before any "
                f"canonical finance reliance (#1078, #2346)."
            ),
            decision_owner_role="Role A / Finance & Model Owner",
        ),
    )


def _build_review_owner_questions(
    submission: CandidateFeederSubmission,
) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="FD-04",
            decision_question=(
                f"POC feeder files match their SHA-256 for run {submission.run_id}; "
                f"record the evidence review (#1075), then confirm explicit #1078 finance reliance and HOLD_UNION "
                f"({', '.join(HOLD_UNION)}) disposition before circulation."
            ),
            decision_owner_role="Owner / Board Release Authority",
        ),
    )


def _file_matches(ref: FeederEvidenceReference) -> bool:
    """Whether the named file exists, outside the repository, with these bytes."""
    if _is_placeholder_digest(ref.sha256):
        return False
    try:
        verify_file("evidence_ref", Path(ref.path), ref.sha256, repo_root=REPO_ROOT)
    except EvidenceDocumentError:
        return False
    return True


def _submission_metadata(submission: CandidateFeederSubmission) -> dict[str, Any]:
    return {
        "candidate_utility": submission.candidate_utility,
        "poc_bus_or_feeder": submission.poc_bus_or_feeder,
        "export_cap_mw": submission.export_cap_mw,
        "qsts_timestep_hours": submission.qsts_timestep_hours,
        "bess_pcs_mw": submission.bess_pcs_mw,
        "narrative_summary": submission.narrative_summary,
        "evidence_refs": [ref.to_dict() for ref in submission.evidence_refs],
    }


def _compute_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(canonical).hexdigest()


def evaluate_feeder_evidence_guard(
    submission: CandidateFeederSubmission,
) -> FeederEvidenceGuardResult:
    """Evaluate a POC feeder & QSTS submission against fail-closed evidence gates."""
    if type(submission) is not CandidateFeederSubmission:
        raise TypeError("submission must be a CandidateFeederSubmission")

    for idx, ref in enumerate(submission.evidence_refs):
        if ref.run_id != submission.run_id:
            raise ValueError(
                f"evidence_refs[{idx}] run_id {ref.run_id!r} does not match "
                f"submission.run_id {submission.run_id!r}"
            )

    sub_meta = _submission_metadata(submission)

    if not submission.enabled:
        questions = _build_pending_owner_questions(submission)
        missing: tuple[str, ...] = ("guard_disabled_default_off",)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "disabled_default_off",
            "enabled": False,
            "run_id": submission.run_id,
            "submission": sub_meta,
            "bankable": False,
            "canonical_finance_eligible": False,
            "hold_union": list(HOLD_UNION),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "owner_questions": [q.model_dump() for q in questions],
            "missing_requirements": list(missing),
            "verified_evidence_sha256s": [],
        }
        return FeederEvidenceGuardResult(
            schema_version=SCHEMA_VERSION,
            status="disabled_default_off",
            enabled=False,
            run_id=submission.run_id,
            bankable=False,
            canonical_finance_eligible=False,
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            owner_questions=questions,
            missing_requirements=missing,
            verified_evidence_sha256s=(),
            digest_sha256=_compute_digest(payload),
        )

    authenticated_refs = tuple(
        ref
        for ref in submission.evidence_refs
        if ref.evidence_class == "authenticated_utility_feeder"
        and ref.authenticated_by_utility
    )

    files_match = all([_file_matches(ref) for ref in authenticated_refs])
    if not authenticated_refs or not files_match:
        questions = _build_pending_owner_questions(submission)
        missing = (
            (
                "authenticated_utility_feeder_evidence_required"
                if not authenticated_refs
                else "evidence_file_missing_or_changed"
            ),
            "utility_poc_export_and_dispatch_schedule_confirmation",
        )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "held_pending_authenticated_feeder",
            "enabled": True,
            "run_id": submission.run_id,
            "submission": sub_meta,
            "bankable": False,
            "canonical_finance_eligible": False,
            "hold_union": list(HOLD_UNION),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "owner_questions": [q.model_dump() for q in questions],
            "missing_requirements": list(missing),
            "verified_evidence_sha256s": [],
        }
        return FeederEvidenceGuardResult(
            schema_version=SCHEMA_VERSION,
            status="held_pending_authenticated_feeder",
            enabled=True,
            run_id=submission.run_id,
            bankable=False,
            canonical_finance_eligible=False,
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            owner_questions=questions,
            missing_requirements=missing,
            verified_evidence_sha256s=(),
            digest_sha256=_compute_digest(payload),
        )

    questions = _build_review_owner_questions(submission)
    missing = ("documented_evidence_review_decision",)
    verified_hashes = tuple(ref.sha256 for ref in authenticated_refs)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "held_pending_evidence_review",
        "enabled": True,
        "run_id": submission.run_id,
        "submission": sub_meta,
        "bankable": False,
        "canonical_finance_eligible": False,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "owner_questions": [q.model_dump() for q in questions],
        "missing_requirements": list(missing),
        "verified_evidence_sha256s": list(verified_hashes),
    }
    return FeederEvidenceGuardResult(
        schema_version=SCHEMA_VERSION,
        status="held_pending_evidence_review",
        enabled=True,
        run_id=submission.run_id,
        bankable=False,
        canonical_finance_eligible=False,
        hold_union=HOLD_UNION,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
        owner_questions=questions,
        missing_requirements=missing,
        verified_evidence_sha256s=verified_hashes,
        digest_sha256=_compute_digest(payload),
    )


def require_authenticated_feeder_for_finance(
    result: FeederEvidenceGuardResult,
) -> None:
    """Refuse finance promotion unless reviewed real-feeder evidence is recorded."""
    if type(result) is not FeederEvidenceGuardResult:
        raise TypeError("result must be a FeederEvidenceGuardResult")
    if not result.canonical_finance_eligible:
        raise PermissionError(
            f"POC feeder evidence not qualified for canonical finance reliance "
            f"(status={result.status}, missing={list(result.missing_requirements)})"
        )
