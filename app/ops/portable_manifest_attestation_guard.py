"""Runtime ANN Q&A and P01 portable-manifest / evidence-integrity guard (#1159).

Provides a default-off, fail-closed gate for independent attestation of portable
manifests and evidence integrity (P01). Collects candidate portable-manifest metadata
and immutable attestation references (``path``, ``locator``, ``sha256``, same-run
binding, independent attester distinct from producer), emits structured
:class:`IntendedDecision` owner questions, and enforces ``bankable=False`` plus
``HOLD_UNION`` (:func:`analytics.run_identity.check_no_hold_withdrawal`) until
independent manifest/evidence attestation is bound at runtime. A declared reference is not
enough: :mod:`analytics.audit_evidence_admission` must find the record in this repository, match
its bytes to the declared digest and find it in the committed admission register (#2679).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from typing import Any

from analytics.audit_evidence_admission import (
    BoundEvidence,
    EvidenceDecision,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

SCHEMA_VERSION: str = "dutchbay.portable_manifest_attestation_guard.v2"
DEFAULT_ENABLED: bool = False
GATE_ID: str = "#1159"
QUALIFIED_STATUS: str = "qualified_runtime_attestation"
EVIDENCE_KEY: str = "independent_manifest_attestation"
VALID_EVIDENCE_CLASSES: frozenset[str] = frozenset(
    {
        "synthetic_placeholder",
        "test_fixture",
        "authenticated_independent_attestation",
    }
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _require_non_empty_str(value: object, field_name: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_sha256_hex(value: object, field_name: str) -> str:
    digest = _require_non_empty_str(value, field_name).lower()
    if not _SHA256_HEX_RE.fullmatch(digest):
        raise ValueError(
            f"{field_name} must be a 64-character lowercase hex SHA-256 digest"
        )
    return digest


def _require_bool(value: object, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a boolean")
    return value


def _require_positive_int(value: object, field_name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


@dataclass(frozen=True)
class PortableManifestAttestationReference:
    """Immutable reference to an independent portable-manifest attestation."""

    path: str
    locator: str
    sha256: str
    run_id: str
    attester_id: str
    evidence_class: str
    independent_attestation: bool = False

    def __post_init__(self) -> None:
        path = _require_non_empty_str(self.path, "attestation_ref.path")
        locator = _require_non_empty_str(self.locator, "attestation_ref.locator")
        sha256 = _require_sha256_hex(self.sha256, "attestation_ref.sha256")
        run_id = _require_non_empty_str(self.run_id, "attestation_ref.run_id")
        attester_id = _require_non_empty_str(
            self.attester_id, "attestation_ref.attester_id"
        )
        ev_class = _require_non_empty_str(
            self.evidence_class, "attestation_ref.evidence_class"
        )
        if ev_class not in VALID_EVIDENCE_CLASSES:
            raise ValueError(
                f"attestation_ref.evidence_class must be one of "
                f"{sorted(VALID_EVIDENCE_CLASSES)}, got {ev_class!r}"
            )
        indep = _require_bool(
            self.independent_attestation, "attestation_ref.independent_attestation"
        )
        if indep and ev_class != "authenticated_independent_attestation":
            raise ValueError(
                "independent_attestation=True requires "
                "evidence_class='authenticated_independent_attestation'"
            )
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "locator", locator)
        object.__setattr__(self, "sha256", sha256)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "attester_id", attester_id)
        object.__setattr__(self, "evidence_class", ev_class)
        object.__setattr__(self, "independent_attestation", indep)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "path": self.path,
            "locator": self.locator,
            "sha256": self.sha256,
            "run_id": self.run_id,
            "attester_id": self.attester_id,
            "evidence_class": self.evidence_class,
            "independent_attestation": self.independent_attestation,
        }


@dataclass(frozen=True)
class CandidatePortableManifestSubmission:
    """Candidate P01 portable-manifest submission for runtime attestation."""

    run_id: str
    manifest_id: str
    producer_id: str
    declared_artifact_count: int
    parent_manifest_sha256: str
    enabled: bool = DEFAULT_ENABLED
    attestation_refs: tuple[PortableManifestAttestationReference, ...] = ()
    narrative_summary: str = ""

    def __post_init__(self) -> None:
        run_id = _require_non_empty_str(self.run_id, "submission.run_id")
        manifest_id = _require_non_empty_str(self.manifest_id, "submission.manifest_id")
        producer_id = _require_non_empty_str(self.producer_id, "submission.producer_id")
        artifact_count = _require_positive_int(
            self.declared_artifact_count, "submission.declared_artifact_count"
        )
        parent_sha = _require_sha256_hex(
            self.parent_manifest_sha256, "submission.parent_manifest_sha256"
        )
        enabled = _require_bool(self.enabled, "submission.enabled")
        if type(self.narrative_summary) is not str:
            raise ValueError("submission.narrative_summary must be a string")
        refs = tuple(self.attestation_refs)
        for idx, ref in enumerate(refs):
            if type(ref) is not PortableManifestAttestationReference:
                raise ValueError(
                    f"submission.attestation_refs[{idx}] must be a "
                    "PortableManifestAttestationReference"
                )
        if self.narrative_summary.strip():
            check_no_hold_withdrawal(
                self.narrative_summary,
                "portable_manifest_attestation_guard.narrative_summary",
            )
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "manifest_id", manifest_id)
        object.__setattr__(self, "producer_id", producer_id)
        object.__setattr__(self, "declared_artifact_count", artifact_count)
        object.__setattr__(self, "parent_manifest_sha256", parent_sha)
        object.__setattr__(self, "enabled", enabled)
        object.__setattr__(self, "attestation_refs", refs)


@dataclass(frozen=True)
class PortableManifestAttestationGuardResult:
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
    verified_attestation_sha256s: tuple[str, ...]
    digest_sha256: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {**self.sealed_payload(), "digest_sha256": self.digest_sha256}

    def sealed_payload(self) -> dict[str, Any]:
        """Return every field that ``digest_sha256`` covers."""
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
            "verified_attestation_sha256s": list(self.verified_attestation_sha256s),
            "bound_evidence": [item.to_dict() for item in self.bound_evidence],
        }


def _build_pending_owner_questions(
    submission: CandidatePortableManifestSubmission,
) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="P01-01",
            decision_question=(
                f"Confirm parent manifest {submission.manifest_id} "
                f"(sha256={submission.parent_manifest_sha256[:12]}...) covers all "
                f"{submission.declared_artifact_count} tracked artifacts and nested "
                f"manifests (#1159)."
            ),
            decision_owner_role="Role B / Evidence & Corpus Custodian",
        ),
        IntendedDecision(
            decision_id="P01-02",
            decision_question=(
                f"Confirm independent attester (distinct from producer "
                f"{submission.producer_id}) verified SHA-256 integrity and handling "
                f"notes for run {submission.run_id} (#1159)."
            ),
            decision_owner_role="Independent Assurance / P01 Reviewer",
        ),
        IntendedDecision(
            decision_id="P01-03",
            decision_question=(
                f"Confirm no unverified or restricted evidence is promoted into "
                f"canonical finance or public surfaces under HOLD_UNION "
                f"({', '.join(HOLD_UNION)})."
            ),
            decision_owner_role="Role C / Protected Integration Lead",
        ),
    )


def _build_qualified_owner_questions(run_id: str) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="P01-04",
            decision_question=(
                f"Independent P01 portable-manifest attestation verified for run "
                f"{run_id}; confirm explicit HOLD_UNION "
                f"({', '.join(HOLD_UNION)}) disposition before circulation."
            ),
            decision_owner_role="Owner / Board Release Authority",
        ),
    )


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _compute_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(payload)).hexdigest()


def _check_attestation(
    submission: CandidatePortableManifestSubmission,
    ref: PortableManifestAttestationReference,
) -> EvidenceDecision:
    """Check one claimed attestation against the facts of this submission."""
    return check_evidence_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        path=ref.path,
        sha256=ref.sha256,
        claims={
            "run_id": submission.run_id,
            "manifest_id": submission.manifest_id,
            "parent_manifest_sha256": submission.parent_manifest_sha256,
            "declared_artifact_count": submission.declared_artifact_count,
            "producer_id": submission.producer_id,
            "attester_id": ref.attester_id,
            "locator": ref.locator,
        },
    )


def _seal_result(
    *,
    run_id: str,
    enabled: bool,
    status: str,
    questions: tuple[IntendedDecision, ...],
    missing: tuple[str, ...],
    bound: tuple[BoundEvidence, ...] = (),
) -> PortableManifestAttestationGuardResult:
    """Build a result and the digest that covers all of its other fields."""
    draft = PortableManifestAttestationGuardResult(
        schema_version=SCHEMA_VERSION,
        status=status,
        enabled=enabled,
        run_id=run_id,
        bankable=False,
        canonical_finance_eligible=status == QUALIFIED_STATUS,
        hold_union=HOLD_UNION,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
        owner_questions=questions,
        missing_requirements=missing,
        verified_attestation_sha256s=tuple(item.sha256 for item in bound),
        digest_sha256="",
        bound_evidence=bound,
    )
    return replace(draft, digest_sha256=_compute_digest(draft.sealed_payload()))


def _qualified_result(
    run_id: str, bound: tuple[BoundEvidence, ...]
) -> PortableManifestAttestationGuardResult:
    """Build the only qualified result that this evidence supports for this run."""
    return _seal_result(
        run_id=run_id,
        enabled=True,
        status=QUALIFIED_STATUS,
        questions=_build_qualified_owner_questions(run_id),
        missing=(),
        bound=bound,
    )


def evaluate_portable_manifest_attestation_guard(
    submission: CandidatePortableManifestSubmission,
) -> PortableManifestAttestationGuardResult:
    """Evaluate a P01 portable-manifest submission against fail-closed gates."""
    if type(submission) is not CandidatePortableManifestSubmission:
        raise TypeError("submission must be a CandidatePortableManifestSubmission")

    for idx, ref in enumerate(submission.attestation_refs):
        if ref.run_id != submission.run_id:
            raise ValueError(
                f"attestation_refs[{idx}] run_id {ref.run_id!r} does not match "
                f"submission.run_id {submission.run_id!r}"
            )
        if ref.attester_id == submission.producer_id:
            raise ValueError(
                f"attestation_refs[{idx}] attester_id {ref.attester_id!r} must be "
                f"distinct from submission.producer_id {submission.producer_id!r}"
            )

    refs = submission.attestation_refs
    if len({ref.path for ref in refs}) != len(refs) or len(
        {ref.sha256 for ref in refs}
    ) != len(refs):
        raise ValueError("attestation_refs must not name the same record twice")

    if not submission.enabled:
        return _seal_result(
            run_id=submission.run_id,
            enabled=submission.enabled,
            status="disabled_default_off",
            questions=_build_pending_owner_questions(submission),
            missing=("guard_disabled_default_off",),
        )

    decisions = [
        _check_attestation(submission, ref)
        for ref in submission.attestation_refs
        if ref.evidence_class == "authenticated_independent_attestation"
        and ref.independent_attestation
    ]
    bound = tuple(d.evidence for d in decisions if d.evidence is not None)
    if not bound or len(bound) != len(decisions):
        return _seal_result(
            run_id=submission.run_id,
            enabled=submission.enabled,
            status="held_pending_independent_attestation",
            questions=_build_pending_owner_questions(submission),
            missing=(
                "independent_manifest_attestation_required",
                "portable_manifest_integrity_verification",
                *(d.reason for d in decisions if d.refusal is not None),
            ),
        )
    return _qualified_result(submission.run_id, bound)


def _refuse_dependent_attester(bound: tuple[BoundEvidence, ...]) -> str | None:
    """Refuse evidence unless its attester and producer are both stated and differ."""
    for item in bound:
        claims = dict(item.claims)
        attester, producer = claims.get("attester_id"), claims.get("producer_id")
        if not attester or not producer or attester == producer:
            return f"attester_not_independent_of_producer:{item.path}"
    return None


def require_independent_manifest_attestation_for_reliance(
    result: PortableManifestAttestationGuardResult,
) -> None:
    """Refuse reliance promotion unless independent P01 attestation is verified.

    Nothing in the result is trusted on its own word (#2679). Its evidence must pass the full
    admission check again for the same run, and its attester must differ from the producer. The
    gate then builds the result that this evidence
    supports, with the canonical HOLD list, notice and owner question, and refuses any other.
    """
    if type(result) is not PortableManifestAttestationGuardResult:
        raise TypeError("result must be a PortableManifestAttestationGuardResult")
    if not result.canonical_finance_eligible:
        raise PermissionError(
            f"Portable manifest not qualified for reliance "
            f"(status={result.status}, missing={list(result.missing_requirements)})"
        )
    refusal = refuse_lifted_hold(
        bankable=result.bankable,
        holds=result.hold_union,
        notice=result.non_reliance_notice,
    ) or refuse_unbound(
        result.bound_evidence,
        gate=GATE_ID,
        evidence_keys=(EVIDENCE_KEY,),
        facts={"run_id": result.run_id},
    )
    refusal = refusal or _refuse_dependent_attester(result.bound_evidence)
    if refusal is None:
        expected = _qualified_result(result.run_id, result.bound_evidence)
        # The serialized forms are compared, because in Python 1 equals True.
        if _canonical_json(result.to_dict()) != _canonical_json(expected.to_dict()):
            refusal = "result_differs_from_its_evidence"
    if refusal is not None:
        raise PermissionError(
            "Portable manifest not qualified for reliance: no registered attestation "
            f"record supports this result ({refusal})"
        )
