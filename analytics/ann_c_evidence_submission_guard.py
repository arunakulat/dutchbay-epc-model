"""Default-off, fail-closed runtime ANN Q&A and evidence-submission guard (#2226).

Converts the ``RT-02`` (#2226), ``RT-03`` (#2234), ``RT-04`` (#2049), and ``RT-06``
(#2052) source-evidence gate into a runtime guard that:

1. Collects and strictly validates candidate source-evidence references
   (``path``, ``locator``, ``sha256``).
2. Emits structured owner questions compatible with
   :class:`analytics.feasibility_report_contract.assessment_scope.IntendedDecision`.
3. Enforces ``bankable=False`` and the active ``HOLD_UNION`` non-reliance notice via
   :func:`analytics.run_identity.check_no_hold_withdrawal` until authenticated source
   evidence is submitted at runtime (and never lifts an active hold).

Default-off: when ``ann_c_evidence_submission_guard`` is absent or ``enabled: false``,
``evaluate_ann_c_evidence_submission_guard`` returns ``None`` and changes no model
output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Sequence

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

AUDIT_GATE_ID = "#2226"
GATE_IDS: tuple[str, ...] = ("RT-02", "RT-03", "RT-04", "RT-06")

GATE_ISSUE_MAP: Mapping[str, str] = {
    "RT-02": "#2226",
    "RT-03": "#2234",
    "RT-04": "#2049",
    "RT-06": "#2052",
}

GATE_SUBJECT_MAP: Mapping[str, str] = {
    "RT-02": "ANN-C bottom-up WBS and lifecycle costing source evidence (#2226)",
    "RT-03": "ANN-C transmission investment and annuity receipt source evidence (#2234)",
    "RT-04": "R10 shared operating settlement and realized covenant replay evidence (#2049)",
    "RT-06": "ACC-01..12 project accounting and jurisdiction compliance evidence (#2052)",
}

DEFAULT_OWNER_ROLE = "Owner / Model Product Owner (ak)"

DEFAULT_NON_RELIANCE_NOTICE = (
    "Non-reliance notice: ANN-C RT-02/RT-03/RT-04/RT-06 outputs remain non-bankable "
    f"(bankable=False) under active HOLD_UNION ({', '.join(HOLD_UNION)}) until "
    "authenticated source evidence is admitted."
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REF_KEYS = frozenset({"gate_id", "path", "locator", "sha256", "authenticated"})
_GUARD_KEYS = frozenset(
    {
        "enabled",
        "required_gates",
        "candidate_references",
        "authenticated_gates",
        "fail_closed",
        "non_reliance_notice",
        "owner_role",
    }
)


class EvidenceSubmissionGateError(ValueError):
    """Raised when the fail-closed runtime evidence-submission guard blocks execution."""


def gate_evidence_key(gate_id: str) -> str:
    """Return the normalized ``audit_evidence_admissions`` key for an ``RT-*`` gate."""
    if gate_id not in GATE_IDS:
        raise ValueError(
            f"unknown gate_id {gate_id!r}; expected one of {list(GATE_IDS)}"
        )
    return gate_id.lower().replace("-", "_")


@dataclass(frozen=True, slots=True)
class CandidateEvidenceReference:
    """Candidate source-evidence pointer for an ``RT-*`` gate."""

    gate_id: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False

    def __post_init__(self) -> None:
        if self.gate_id not in GATE_IDS:
            raise ValueError(
                f"unknown gate_id {self.gate_id!r}; expected one of {list(GATE_IDS)}"
            )
        if not isinstance(self.path, str) or not self.path.strip():
            raise ValueError(
                f"{self.gate_id}: evidence path must be a non-empty string"
            )
        if not isinstance(self.locator, str) or not self.locator.strip():
            raise ValueError(
                f"{self.gate_id}: evidence locator must be a non-empty string"
            )
        if not isinstance(self.sha256, str) or not _SHA256_RE.match(self.sha256):
            raise ValueError(
                f"{self.gate_id}: evidence sha256 must be a 64-character lowercase "
                f"hex digest, got {self.sha256!r}"
            )
        if type(self.authenticated) is not bool:
            raise ValueError(
                f"{self.gate_id}: authenticated must be a bool, got "
                f"{self.authenticated!r}"
            )


@dataclass(frozen=True, slots=True)
class OwnerEvidenceQuestion:
    """Structured owner decision question (``IntendedDecision``-compatible)."""

    decision_id: str
    gate_id: str
    issue_ref: str
    decision_question: str
    decision_owner_role: str
    candidate_paths: tuple[str, ...]

    def to_intended_decision_dict(self) -> dict[str, str]:
        """Return fields matching ``IntendedDecision(decision_id, decision_question, decision_owner_role)``."""
        return {
            "decision_id": self.decision_id,
            "decision_question": self.decision_question,
            "decision_owner_role": self.decision_owner_role,
        }


@dataclass(frozen=True, slots=True)
class EvidenceSubmissionDecision:
    """Fail-closed runtime decision from the ANN Q&A & evidence-submission guard."""

    enabled: bool
    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"]
    bankable: bool
    required_gates: tuple[str, ...]
    authenticated_gates: tuple[str, ...]
    missing_gates: tuple[str, ...]
    candidate_references: tuple[CandidateEvidenceReference, ...]
    owner_questions: tuple[OwnerEvidenceQuestion, ...]
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or type(self.bankable) is not bool:
            raise EvidenceSubmissionGateError(
                "enabled and bankable must be strict bools"
            )
        if self.enabled is not True:
            raise EvidenceSubmissionGateError(
                "EvidenceSubmissionDecision.enabled must be True"
            )
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is not None:
            raise EvidenceSubmissionGateError(
                f"EvidenceSubmissionDecision lifts a HOLD (#2679): {lifted}"
            )
        req = _normalize_gates(self.required_gates)
        if self.required_gates != req:
            raise EvidenceSubmissionGateError(
                "required_gates must be normalized GATE_IDS"
            )
        expected_auth = tuple(
            g for g in self.required_gates if g in self.authenticated_gates
        )
        expected_missing = tuple(
            g for g in self.required_gates if g not in self.authenticated_gates
        )
        if (
            self.authenticated_gates != expected_auth
            or self.missing_gates != expected_missing
        ):
            raise EvidenceSubmissionGateError(
                "authenticated_gates and missing_gates must partition required_gates"
            )
        expected_keys = tuple(gate_evidence_key(g) for g in self.authenticated_gates)
        if len(self.bound_evidence) != len(expected_keys):
            raise EvidenceSubmissionGateError(
                "decision counts authenticated gates without matching bound_evidence (#2679)"
            )
        if expected_keys:
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=AUDIT_GATE_ID,
                evidence_keys=expected_keys,
                facts={},
            )
            if refusal is not None:
                raise EvidenceSubmissionGateError(
                    f"decision carries unbound #2226 RT-* evidence (#2679): {refusal}"
                )
        expected_status: Literal[
            "HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"
        ] = (
            "HELD_UNAUTHENTICATED"
            if self.missing_gates
            else "EVIDENCE_ADMITTED_HOLD_ACTIVE"
        )
        if self.status != expected_status:
            raise EvidenceSubmissionGateError(
                f"status {self.status!r} disagrees with missing_gates {self.missing_gates!r}"
            )
        if not self.missing_gates and self.owner_questions:
            raise EvidenceSubmissionGateError(
                "admitted decision must not carry open owner_questions"
            )
        if self.missing_gates and len(self.owner_questions) != len(self.missing_gates):
            raise EvidenceSubmissionGateError(
                "missing_gates must surface one owner question per missing gate"
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize decision metadata for runtime payloads and reports."""
        return {
            "enabled": self.enabled,
            "status": self.status,
            "bankable": self.bankable,
            "required_gates": list(self.required_gates),
            "authenticated_gates": list(self.authenticated_gates),
            "missing_gates": list(self.missing_gates),
            "candidate_references": [
                {
                    "gate_id": ref.gate_id,
                    "path": ref.path,
                    "locator": ref.locator,
                    "sha256": ref.sha256,
                    "authenticated": ref.authenticated,
                }
                for ref in self.candidate_references
            ],
            "owner_questions": [
                {
                    **q.to_intended_decision_dict(),
                    "gate_id": q.gate_id,
                    "issue_ref": q.issue_ref,
                    "candidate_paths": list(q.candidate_paths),
                }
                for q in self.owner_questions
            ],
            "hold_union": list(self.hold_union),
            "non_reliance_notice": self.non_reliance_notice,
        }


def _validate_notice(notice: str) -> str:
    if not isinstance(notice, str) or not notice.strip():
        raise ValueError("non_reliance_notice must be a non-empty string")
    check_no_hold_withdrawal(notice, "ann_c_evidence_submission_guard")
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise ValueError(
            "ann_c_evidence_submission_guard: non_reliance_notice lacks HOLD_UNION "
            f"token(s): {', '.join(missing_tokens)}"
        )
    return notice


def _normalize_gates(raw_gates: Sequence[str] | None) -> tuple[str, ...]:
    if raw_gates is None:
        return GATE_IDS
    if isinstance(raw_gates, (str, bytes)):
        raise ValueError("required_gates must be a sequence of gate IDs, not a string")
    seen: list[str] = []
    for item in raw_gates:
        if not isinstance(item, str) or item not in GATE_IDS:
            raise ValueError(
                f"unknown gate_id {item!r}; expected one of {list(GATE_IDS)}"
            )
        if item not in seen:
            seen.append(item)
    if not seen:
        raise ValueError("required_gates must not be empty")
    return tuple(seen)


def collect_candidate_evidence_references(
    raw_references: Sequence[Mapping[str, Any] | CandidateEvidenceReference],
) -> tuple[CandidateEvidenceReference, ...]:
    """Validate and deduplicate candidate ``RT-*`` source-evidence references."""
    if isinstance(raw_references, (str, bytes)):
        raise ValueError("candidate_references must be a sequence, not a string")
    collected: list[CandidateEvidenceReference] = []
    seen_sha_by_key: dict[tuple[str, str, str], str] = {}
    seen_exact: set[tuple[str, str, str, str, bool]] = set()

    for idx, item in enumerate(raw_references):
        if isinstance(item, CandidateEvidenceReference):
            ref = item
        elif isinstance(item, Mapping):
            unknown = sorted(str(k) for k in item if str(k) not in _REF_KEYS)
            if unknown:
                raise ValueError(
                    f"candidate_references[{idx}] has unsupported keys {unknown}"
                )
            gate_id = item.get("gate_id")
            path = item.get("path")
            locator = item.get("locator")
            sha256 = item.get("sha256")
            authenticated = item.get("authenticated", False)
            if not isinstance(gate_id, str):
                raise ValueError(
                    f"candidate_references[{idx}].gate_id must be a string"
                )
            if not isinstance(path, str):
                raise ValueError(f"candidate_references[{idx}].path must be a string")
            if not isinstance(locator, str):
                raise ValueError(
                    f"candidate_references[{idx}].locator must be a string"
                )
            if not isinstance(sha256, str):
                raise ValueError(f"candidate_references[{idx}].sha256 must be a string")
            if type(authenticated) is not bool:
                raise ValueError(
                    f"candidate_references[{idx}].authenticated must be a bool"
                )
            ref = CandidateEvidenceReference(
                gate_id=gate_id,
                path=path.strip(),
                locator=locator.strip(),
                sha256=sha256,
                authenticated=authenticated,
            )
        else:
            raise ValueError(
                f"candidate_references[{idx}] must be a mapping or CandidateEvidenceReference"
            )

        loc_key = (ref.gate_id, ref.path, ref.locator)
        prev_sha = seen_sha_by_key.get(loc_key)
        if prev_sha is not None and prev_sha != ref.sha256:
            raise ValueError(
                f"conflicting sha256 digests for {loc_key!r}: {prev_sha} vs {ref.sha256}"
            )
        seen_sha_by_key[loc_key] = ref.sha256

        exact_key = (
            ref.gate_id,
            ref.path,
            ref.locator,
            ref.sha256,
            ref.authenticated,
        )
        if exact_key not in seen_exact:
            seen_exact.add(exact_key)
            collected.append(ref)

    return tuple(collected)


def build_owner_evidence_questions(
    *,
    missing_gates: Sequence[str],
    candidate_references: Sequence[CandidateEvidenceReference],
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> tuple[OwnerEvidenceQuestion, ...]:
    """Build structured ``IntendedDecision``-compatible owner questions for missing gates."""
    if not isinstance(owner_role, str) or not owner_role.strip():
        raise ValueError("owner_role must be a non-empty string")
    questions: list[OwnerEvidenceQuestion] = []
    for gate_id in missing_gates:
        if gate_id not in GATE_IDS:
            raise ValueError(
                f"unknown gate_id {gate_id!r}; expected one of {list(GATE_IDS)}"
            )
        issue_ref = GATE_ISSUE_MAP[gate_id]
        subject = GATE_SUBJECT_MAP[gate_id]
        refs = [r for r in candidate_references if r.gate_id == gate_id]
        paths = tuple(r.path for r in refs)
        if refs:
            ref_summary = "; ".join(
                f"{r.path}@{r.locator} (sha256={r.sha256[:12]}...)" for r in refs
            )
            question = (
                f"Confirm and admit authenticated source evidence for {gate_id} "
                f"({subject}); candidate reference(s): {ref_summary}."
            )
        else:
            question = (
                f"Provide and admit authenticated source evidence (path, locator, "
                f"sha256) for {gate_id} ({subject}); no candidate reference submitted."
            )
        questions.append(
            OwnerEvidenceQuestion(
                decision_id=f"ANN-C-{gate_id}-EVIDENCE",
                gate_id=gate_id,
                issue_ref=issue_ref,
                decision_question=question,
                decision_owner_role=owner_role.strip(),
                candidate_paths=paths,
            )
        )
    return tuple(questions)


def evaluate_evidence_submission_gate(
    *,
    candidate_references: Sequence[Mapping[str, Any] | CandidateEvidenceReference] = (),
    authenticated_gates: Sequence[str] = (),
    required_gates: Sequence[str] | None = None,
    fail_closed: bool = True,
    non_reliance_notice: str = DEFAULT_NON_RELIANCE_NOTICE,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> EvidenceSubmissionDecision:
    """Evaluate the runtime ANN Q&A and evidence-submission gate.

    A gate is considered authenticated only if it appears in ``authenticated_gates``
    AND has at least one ``CandidateEvidenceReference`` with ``authenticated=True``
    whose bytes and claims are registered in ``audit_evidence_admissions.yaml`` (#2679).
    ``bankable`` is always ``False`` under the active ``HOLD_UNION``.
    """
    if type(fail_closed) is not bool:
        raise ValueError(
            f"ann_c_evidence_submission_guard.fail_closed must be a bool, got {fail_closed!r}"
        )
    notice = _validate_notice(non_reliance_notice)
    gates = _normalize_gates(required_gates)
    refs = collect_candidate_evidence_references(candidate_references)

    if isinstance(authenticated_gates, (str, bytes)):
        raise ValueError("authenticated_gates must be a sequence, not a string")
    declared_auth: set[str] = set()
    for gate in authenticated_gates:
        if not isinstance(gate, str) or gate not in GATE_IDS:
            raise ValueError(
                f"unknown authenticated gate {gate!r}; expected one of {list(GATE_IDS)}"
            )
        declared_auth.add(gate)

    bound_by_gate: dict[str, BoundEvidence] = {}
    for r in refs:
        if (
            not r.authenticated
            or r.gate_id not in declared_auth
            or r.gate_id not in gates
        ):
            continue
        if r.gate_id in bound_by_gate:
            continue
        decision = check_evidence_record(
            gate=AUDIT_GATE_ID,
            evidence_key=gate_evidence_key(r.gate_id),
            path=r.path,
            sha256=r.sha256,
            claims={
                "gate_id": r.gate_id,
                "issue_ref": GATE_ISSUE_MAP[r.gate_id],
                "locator": r.locator,
            },
        )
        if decision.evidence is not None:
            bound_by_gate[r.gate_id] = decision.evidence

    effective_auth = tuple(g for g in gates if g in bound_by_gate)
    bound_tuple = tuple(bound_by_gate[g] for g in effective_auth)
    missing = tuple(g for g in gates if g not in effective_auth)
    questions = build_owner_evidence_questions(
        missing_gates=missing,
        candidate_references=refs,
        owner_role=owner_role,
    )

    if fail_closed and missing:
        question_ids = ", ".join(q.decision_id for q in questions)
        raise EvidenceSubmissionGateError(
            f"ANN-C evidence-submission gate blocked / refused (#2679, bankable=False, "
            f"HOLD_UNION={list(HOLD_UNION)}): unauthenticated gate(s) "
            f"{list(missing)}; owner question(s): [{question_ids}]"
        )

    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"] = (
        "HELD_UNAUTHENTICATED" if missing else "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    )
    return EvidenceSubmissionDecision(
        enabled=True,
        status=status,
        bankable=False,
        required_gates=gates,
        authenticated_gates=effective_auth,
        missing_gates=missing,
        candidate_references=refs,
        owner_questions=questions,
        hold_union=HOLD_UNION,
        non_reliance_notice=notice,
        bound_evidence=bound_tuple,
    )


def evaluate_ann_c_evidence_submission_guard(
    config: Mapping[str, Any] | None,
) -> EvidenceSubmissionDecision | None:
    """Default-off config entry point for ``ann_c_evidence_submission_guard``.

    Returns ``None`` when the guard block is absent or ``enabled`` is ``False``.
    """
    if config is None:
        return None
    if not isinstance(config, Mapping):
        raise ValueError("config must be a mapping or None")

    block = config.get("ann_c_evidence_submission_guard")
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError("ann_c_evidence_submission_guard must be a mapping")

    unknown = sorted(str(k) for k in block if str(k) not in _GUARD_KEYS)
    if unknown:
        raise ValueError(
            f"ann_c_evidence_submission_guard has unsupported keys {unknown}"
        )

    enabled = block.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError(
            "ann_c_evidence_submission_guard.enabled must be a bool, got "
            f"{enabled!r}"
        )
    if not enabled:
        return None

    fail_closed = block.get("fail_closed", True)
    if type(fail_closed) is not bool:
        raise ValueError(
            "ann_c_evidence_submission_guard.fail_closed must be a bool, got "
            f"{fail_closed!r}"
        )

    raw_refs = block.get("candidate_references", ())
    raw_auth = block.get("authenticated_gates", ())
    raw_req = block.get("required_gates")
    notice = block.get("non_reliance_notice", DEFAULT_NON_RELIANCE_NOTICE)
    owner_role = block.get("owner_role", DEFAULT_OWNER_ROLE)

    if not isinstance(notice, str):
        raise ValueError(
            "ann_c_evidence_submission_guard.non_reliance_notice must be a string"
        )
    if not isinstance(owner_role, str):
        raise ValueError("ann_c_evidence_submission_guard.owner_role must be a string")

    return evaluate_evidence_submission_gate(
        candidate_references=raw_refs,
        authenticated_gates=raw_auth,
        required_gates=raw_req,
        fail_closed=fail_closed,
        non_reliance_notice=notice,
        owner_role=owner_role,
    )


__all__ = [
    "AUDIT_GATE_ID",
    "CandidateEvidenceReference",
    "DEFAULT_NON_RELIANCE_NOTICE",
    "DEFAULT_OWNER_ROLE",
    "EvidenceSubmissionDecision",
    "EvidenceSubmissionGateError",
    "GATE_IDS",
    "GATE_ISSUE_MAP",
    "GATE_SUBJECT_MAP",
    "OwnerEvidenceQuestion",
    "build_owner_evidence_questions",
    "collect_candidate_evidence_references",
    "evaluate_ann_c_evidence_submission_guard",
    "evaluate_evidence_submission_gate",
    "gate_evidence_key",
]
