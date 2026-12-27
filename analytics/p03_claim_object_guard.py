"""Default-off, fail-closed P03 claim & retained-object evidence guard (#1162).

Enforces the #1162 P03 independent source-semantic and publication-rights gate
without touching ``analytics/pipeline_v14_enhanced.py``:

1. Population contract: the claims and retained objects are exactly those in the
   committed P03 review plan (42 and 74 today). A caller cannot change either total.
   Hash-only checks stay distinct from full semantic + rights review
   (``semantic_supported`` and ``rights_reviewed`` are required), and nothing counts
   as verified without a registered independent result that states this submission
   (:mod:`analytics.audit_evidence_admission`, #2679).
2. Preserves non-upgradable primary-source statuses:
   - ``PSR-0009`` -> ``analyst_judgment``
   - ``PSR-0005`` -> ``transaction_evidence_unavailable``
   - ``PSR-0012`` -> ``internal_evidence_status_limited``
3. Refuses supplier-assertion evidence-status escalation and public disclosure of
   confidential source paths.
4. Emits structured owner questions compatible with
   :class:`analytics.feasibility_report_contract.assessment_scope.IntendedDecision`.
5. Enforces ``bankable=False`` and active ``HOLD_UNION`` (``#1110``,
   ``v15.6.1``) via :func:`analytics.run_identity.check_no_hold_withdrawal`.

Default-off: when ``p03_claim_object_guard`` is absent or ``enabled: false``,
:func:`evaluate_p03_claim_object_guard` returns ``None`` and alters no model
output.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

GATE_ID = "#1162"
EVIDENCE_KEY = "independent_claim_object_result"
REVIEW_PLAN_PATH: Path = (
    Path(__file__).resolve().parents[1]
    / "docs/audit/2026-08-controlled-successor/registers"
    / "primary_source_review_plan.v1.json"
)

PRESERVED_PSR_STATUSES: Mapping[str, str] = {
    "PSR-0009": "analyst_judgment",
    "PSR-0005": "transaction_evidence_unavailable",
    "PSR-0012": "internal_evidence_status_limited",
}

DEFAULT_OWNER_ROLE = "Owner / Independent P03 Review Authority (ak)"

DEFAULT_NON_RELIANCE_NOTICE = (
    "Non-reliance notice: P03 42-claim / 74-retained-object outputs remain "
    f"non-bankable (bankable=False) under active HOLD_UNION ({', '.join(HOLD_UNION)}) "
    "until independent sandbox evidence is admitted."
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CLAIM_KEYS = frozenset(
    {
        "claim_id",
        "object_id",
        "path",
        "locator",
        "sha256",
        "psr_status",
        "semantic_supported",
        "rights_reviewed",
        "authenticated",
    }
)
_GUARD_KEYS = frozenset(
    {
        "enabled",
        "claim_references",
        "retained_objects",
        "result_path",
        "result_locator",
        "result_sha256",
        "reviewer_id",
        "sandbox_run_id",
        "fail_closed",
        "allow_supplier_escalation",
        "allow_public_confidential_disclosure",
        "non_reliance_notice",
        "owner_role",
    }
)


class P03ClaimObjectGateError(ValueError):
    """Raised when the fail-closed P03 claim & retained-object guard blocks."""


def _canonical_sha256(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class P03ReviewPopulation:
    """The claims and retained objects that the committed P03 review plan lists."""

    claim_objects: Mapping[str, Mapping[str, str]]
    retained_objects: Mapping[str, str]
    plan_sha256: str


def load_p03_population() -> P03ReviewPopulation:
    """Load the claims and retained objects from the committed review plan.

    Each claim maps to the objects that support it and their digests. A claim with no retained
    object (an analyst judgement) maps its own record ID to its source-register record digest.

    Raises:
        P03ClaimObjectGateError: If the plan is absent, malformed or lists an ID twice.
    """
    try:
        data = REVIEW_PLAN_PATH.read_bytes()
        plan = json.loads(data)
        rows = {
            str(row["record_id"]): str(row["source_register_record_sha256"])
            for row in plan["review_rows"]
        }
        objects = {
            str(obj["relative_path"]): str(obj["sha256"])
            for obj in plan["manifest_objects"]
        }
        claim_objects: dict[str, dict[str, str]] = {claim: {} for claim in rows}
        for obj in plan["manifest_objects"]:
            for claim in obj["referenced_by_record_ids"]:
                claim_objects[claim][str(obj["relative_path"])] = str(obj["sha256"])
        complete = len(rows) == len(plan["review_rows"]) > 0 and (
            len(objects) == len(plan["manifest_objects"]) > 0
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise P03ClaimObjectGateError(
            f"P03 review plan is missing or malformed: {REVIEW_PLAN_PATH.name}"
        ) from exc
    if not complete:
        raise P03ClaimObjectGateError(
            "P03 review plan must list unique claims and unique retained objects"
        )
    for claim, digest in rows.items():
        if not claim_objects[claim]:
            claim_objects[claim][claim] = digest
    return P03ReviewPopulation(
        claim_objects=claim_objects,
        retained_objects=objects,
        plan_sha256=hashlib.sha256(data).hexdigest(),
    )


@dataclass(frozen=True, slots=True)
class P03ClaimReference:
    """Candidate claim/object verification record for P03."""

    claim_id: str
    object_id: str
    path: str
    locator: str
    sha256: str
    psr_status: str = "ordinary"
    semantic_supported: bool = False
    rights_reviewed: bool = False
    authenticated: bool = False

    def __post_init__(self) -> None:
        for fname, val in (
            ("claim_id", self.claim_id),
            ("object_id", self.object_id),
            ("path", self.path),
            ("locator", self.locator),
            ("psr_status", self.psr_status),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"{fname} must be a non-empty string")
        if not isinstance(self.sha256, str) or not _SHA256_RE.match(self.sha256):
            raise ValueError(
                f"{self.claim_id}: sha256 must be a 64-character lowercase hex "
                f"digest, got {self.sha256!r}"
            )
        for bname, bval in (
            ("semantic_supported", self.semantic_supported),
            ("rights_reviewed", self.rights_reviewed),
            ("authenticated", self.authenticated),
        ):
            if type(bval) is not bool:
                raise ValueError(
                    f"{self.claim_id}: {bname} must be a bool, got {bval!r}"
                )
        expected_psr = PRESERVED_PSR_STATUSES.get(self.claim_id)
        if expected_psr is not None and self.psr_status != expected_psr:
            raise ValueError(
                f"{self.claim_id}: psr_status must remain {expected_psr!r}, "
                f"got {self.psr_status!r} (#1162)"
            )

    def to_dict(self) -> dict[str, str | bool]:
        """Return the reference as the independent result and the receipt cover it."""
        return {
            "claim_id": self.claim_id,
            "object_id": self.object_id,
            "path": self.path,
            "locator": self.locator,
            "sha256": self.sha256,
            "psr_status": self.psr_status,
            "semantic_supported": self.semantic_supported,
            "rights_reviewed": self.rights_reviewed,
            "authenticated": self.authenticated,
        }


def _claims_sha256(claim_references: Sequence[P03ClaimReference]) -> str:
    ordered = sorted(claim_references, key=lambda ref: ref.claim_id)
    return _canonical_sha256([ref.to_dict() for ref in ordered])


def _fully_reviewed(claim_references: Sequence[P03ClaimReference]) -> int:
    return sum(
        ref.authenticated and ref.semantic_supported and ref.rights_reviewed
        for ref in claim_references
    )


@dataclass(frozen=True, slots=True)
class OwnerP03Question:
    """Structured owner decision question (``IntendedDecision``-compatible)."""

    decision_id: str
    subject_id: str
    issue_ref: str
    decision_question: str
    decision_owner_role: str

    def to_intended_decision_dict(self) -> dict[str, str]:
        """Return fields matching ``IntendedDecision``."""
        return {
            "decision_id": self.decision_id,
            "decision_question": self.decision_question,
            "decision_owner_role": self.decision_owner_role,
        }


@dataclass(frozen=True, slots=True)
class P03ClaimObjectDecision:
    """Fail-closed runtime decision from the P03 claim & object guard."""

    enabled: bool
    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"]
    bankable: bool
    expected_claim_count: int
    verified_claim_count: int
    expected_retained_object_count: int
    retained_object_count: int
    reviewer_id: str | None
    sandbox_run_id: str | None
    claim_references: tuple[P03ClaimReference, ...]
    owner_questions: tuple[OwnerP03Question, ...]
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    result_refusal: str | None
    receipt_sha256: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a decision that claims more than its evidence states (#2679).

        The full admission check runs again here, so a relabelled or hand-built decision cannot
        report verified claims or objects, and none can lift a HOLD.
        """
        if type(self.enabled) is not bool or type(self.bankable) is not bool:
            raise P03ClaimObjectGateError("enabled and bankable must be exact booleans")
        for count_val in (
            self.verified_claim_count,
            self.expected_claim_count,
            self.retained_object_count,
            self.expected_retained_object_count,
        ):
            if type(count_val) is not int or count_val < 0:
                raise P03ClaimObjectGateError(
                    "claim and retained-object counts must be non-negative integers"
                )
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is not None:
            raise P03ClaimObjectGateError(f"decision lifts a HOLD: {lifted}")
        population = load_p03_population()
        claim_ids = [c.claim_id for c in self.claim_references]
        if len(set(claim_ids)) != len(claim_ids):
            raise P03ClaimObjectGateError(
                "decision contains duplicate claim_id entries in claim_references"
            )
        _check_claims_in_plan(self.claim_references, population)
        role = (
            self.owner_questions[0].decision_owner_role
            if self.owner_questions
            else DEFAULT_OWNER_ROLE
        )
        expected_questions = build_p03_owner_questions(
            verified_claim_count=self.verified_claim_count,
            expected_claim_count=len(population.claim_objects),
            retained_object_count=self.retained_object_count,
            expected_retained_object_count=len(population.retained_objects),
            reviewer_id=self.reviewer_id,
            sandbox_run_id=self.sandbox_run_id,
            result_refusal=self.result_refusal,
            owner_role=role,
        )
        if (
            self.enabled is not True
            or self.expected_claim_count != len(population.claim_objects)
            or self.expected_retained_object_count != len(population.retained_objects)
            or self.owner_questions != expected_questions
            or bool(self.bound_evidence) is (self.result_refusal is not None)
            or self.status
            != (
                "HELD_UNAUTHENTICATED"
                if expected_questions
                else "EVIDENCE_ADMITTED_HOLD_ACTIVE"
            )
        ):
            raise P03ClaimObjectGateError(
                "decision disagrees with the committed P03 review plan or its own counts"
            )
        admitted = self.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE"
        if admitted and (
            self.owner_questions
            or self.verified_claim_count != self.expected_claim_count
            or self.retained_object_count != self.expected_retained_object_count
        ):
            raise P03ClaimObjectGateError(
                "decision is admitted while claims, objects or questions are open"
            )
        if not self.bound_evidence:
            if admitted or self.verified_claim_count or self.retained_object_count:
                raise P03ClaimObjectGateError(
                    "decision counts evidence that it does not carry"
                )
            return
        refusal = refuse_unbound(
            self.bound_evidence,
            gate=GATE_ID,
            evidence_keys=(EVIDENCE_KEY,),
            facts={
                "reviewer_id": self.reviewer_id or "",
                "sandbox_run_id": self.sandbox_run_id or "",
                "claim_references_sha256": _claims_sha256(self.claim_references),
                "retained_object_count": self.retained_object_count,
                "review_plan_sha256": population.plan_sha256,
            },
        )
        if refusal is None and self.verified_claim_count != _fully_reviewed(
            self.claim_references
        ):
            refusal = "verified_claim_count"
        if refusal is not None:
            raise P03ClaimObjectGateError(
                f"decision counts evidence that no registered result states: {refusal}"
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize decision metadata for runtime payloads and reports."""
        return {
            "enabled": self.enabled,
            "status": self.status,
            "bankable": self.bankable,
            "expected_claim_count": self.expected_claim_count,
            "verified_claim_count": self.verified_claim_count,
            "expected_retained_object_count": self.expected_retained_object_count,
            "retained_object_count": self.retained_object_count,
            "reviewer_id": self.reviewer_id,
            "sandbox_run_id": self.sandbox_run_id,
            "claim_references": [r.to_dict() for r in self.claim_references],
            "owner_questions": [
                {
                    **q.to_intended_decision_dict(),
                    "subject_id": q.subject_id,
                    "issue_ref": q.issue_ref,
                }
                for q in self.owner_questions
            ],
            "hold_union": list(self.hold_union),
            "non_reliance_notice": self.non_reliance_notice,
            "result_refusal": self.result_refusal,
            "bound_evidence": [item.to_dict() for item in self.bound_evidence],
            "receipt_sha256": self.receipt_sha256,
        }


def _validate_notice(notice: str) -> str:
    if not isinstance(notice, str) or not notice.strip():
        raise ValueError("non_reliance_notice must be a non-empty string")
    check_no_hold_withdrawal(notice, "p03_claim_object_guard")
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise ValueError(
            "p03_claim_object_guard: non_reliance_notice lacks HOLD_UNION "
            f"token(s): {', '.join(missing_tokens)}"
        )
    return notice


def collect_p03_claim_references(
    raw_references: Sequence[Mapping[str, Any] | P03ClaimReference],
) -> tuple[P03ClaimReference, ...]:
    """Validate and deduplicate candidate P03 claim/object references."""
    if isinstance(raw_references, (str, bytes)):
        raise ValueError("claim_references must be a sequence, not a string")
    collected: list[P03ClaimReference] = []
    seen_claims: dict[str, str] = {}

    for idx, item in enumerate(raw_references):
        if isinstance(item, P03ClaimReference):
            ref = item
        elif isinstance(item, Mapping):
            unknown = sorted(str(k) for k in item if str(k) not in _CLAIM_KEYS)
            if unknown:
                raise ValueError(
                    f"claim_references[{idx}] has unsupported keys {unknown}"
                )
            claim_id = item.get("claim_id")
            object_id = item.get("object_id")
            path = item.get("path")
            locator = item.get("locator")
            sha256 = item.get("sha256")
            psr_status = item.get("psr_status", "ordinary")
            semantic_supported = item.get("semantic_supported", False)
            rights_reviewed = item.get("rights_reviewed", False)
            authenticated = item.get("authenticated", False)
            for fname, val in (
                ("claim_id", claim_id),
                ("object_id", object_id),
                ("path", path),
                ("locator", locator),
                ("sha256", sha256),
                ("psr_status", psr_status),
            ):
                if not isinstance(val, str):
                    raise ValueError(
                        f"claim_references[{idx}].{fname} must be a string"
                    )
            for bname, bval in (
                ("semantic_supported", semantic_supported),
                ("rights_reviewed", rights_reviewed),
                ("authenticated", authenticated),
            ):
                if type(bval) is not bool:
                    raise ValueError(f"claim_references[{idx}].{bname} must be a bool")
            assert isinstance(claim_id, str)
            assert isinstance(object_id, str)
            assert isinstance(path, str)
            assert isinstance(locator, str)
            assert isinstance(sha256, str)
            assert isinstance(psr_status, str)
            assert type(semantic_supported) is bool
            assert type(rights_reviewed) is bool
            assert type(authenticated) is bool
            ref = P03ClaimReference(
                claim_id=claim_id.strip(),
                object_id=object_id.strip(),
                path=path.strip(),
                locator=locator.strip(),
                sha256=sha256,
                psr_status=psr_status.strip(),
                semantic_supported=semantic_supported,
                rights_reviewed=rights_reviewed,
                authenticated=authenticated,
            )
        else:
            raise ValueError(
                f"claim_references[{idx}] must be a mapping or P03ClaimReference"
            )

        if ref.claim_id in seen_claims:
            raise ValueError(f"duplicate claim_id {ref.claim_id!r} in claim_references")
        seen_claims[ref.claim_id] = ref.sha256
        collected.append(ref)

    return tuple(collected)


def _verified_objects(
    raw_objects: Mapping[str, str], population: P03ReviewPopulation
) -> dict[str, str]:
    """Return the declared retained objects, refusing any the plan does not list."""
    if not isinstance(raw_objects, Mapping):
        raise ValueError("retained_objects must be a mapping of path to sha256")
    for name, digest in raw_objects.items():
        if population.retained_objects.get(name) != digest:
            raise ValueError(
                f"retained_objects[{name!r}] is not an object and digest in the "
                "committed P03 review plan"
            )
    return dict(raw_objects)


def _check_claims_in_plan(
    refs: Sequence[P03ClaimReference], population: P03ReviewPopulation
) -> None:
    for ref in refs:
        objects = population.claim_objects.get(ref.claim_id)
        if objects is None:
            raise ValueError(
                f"claim_id {ref.claim_id!r} is not in the committed P03 review plan"
            )
        if objects.get(ref.object_id) != ref.sha256:
            raise ValueError(
                f"{ref.claim_id}: object_id {ref.object_id!r} and its sha256 are not "
                "linked to this claim in the committed P03 review plan"
            )


def p03_result_claims(
    *,
    claim_references: Sequence[P03ClaimReference],
    retained_objects: Mapping[str, str],
    reviewer_id: str,
    sandbox_run_id: str,
    result_locator: str,
    plan_sha256: str,
) -> dict[str, str | int]:
    """Return the facts that a registered independent result must state (#1162)."""
    return {
        "reviewer_id": reviewer_id,
        "sandbox_run_id": sandbox_run_id,
        "locator": result_locator,
        "review_plan_sha256": plan_sha256,
        "claim_references_sha256": _claims_sha256(claim_references),
        "retained_objects_sha256": _canonical_sha256(dict(retained_objects)),
        "retained_object_count": len(retained_objects),
    }


def build_p03_owner_questions(
    *,
    verified_claim_count: int,
    expected_claim_count: int,
    retained_object_count: int,
    expected_retained_object_count: int,
    reviewer_id: str | None,
    sandbox_run_id: str | None,
    result_refusal: str | None = None,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> tuple[OwnerP03Question, ...]:
    """Emit structured ``IntendedDecision``-compatible owner questions for P03 gaps."""
    if not isinstance(owner_role, str) or not owner_role.strip():
        raise ValueError("owner_role must be a non-empty string")
    role = owner_role.strip()
    questions: list[OwnerP03Question] = []

    if verified_claim_count < expected_claim_count:
        questions.append(
            OwnerP03Question(
                decision_id="P03-CLAIMS-COVERAGE",
                subject_id="claims",
                issue_ref="#1162",
                decision_question=(
                    f"Complete independent semantic + rights verification for all "
                    f"{expected_claim_count} P03 claims (currently verified: "
                    f"{verified_claim_count})."
                ),
                decision_owner_role=role,
            )
        )
    if retained_object_count < expected_retained_object_count:
        questions.append(
            OwnerP03Question(
                decision_id="P03-RETAINED-OBJECTS",
                subject_id="retained_objects",
                issue_ref="#1162",
                decision_question=(
                    f"Inspect and verify all {expected_retained_object_count} retained "
                    f"source objects in the cloud sandbox (currently verified: "
                    f"{retained_object_count})."
                ),
                decision_owner_role=role,
            )
        )
    if not reviewer_id or not sandbox_run_id or result_refusal is not None:
        questions.append(
            OwnerP03Question(
                decision_id="P03-INDEPENDENT-SANDBOX-ATTESTATION",
                subject_id="sandbox_identity",
                issue_ref="#1162",
                decision_question=(
                    "Record independent P03 reviewer_id and reused cloud sandbox_run_id, "
                    "and register the additive P03 result artifact"
                    + (f" (refused: {result_refusal})." if result_refusal else ".")
                ),
                decision_owner_role=role,
            )
        )
    return tuple(questions)


def evaluate_p03_claim_object_gate(
    *,
    claim_references: Sequence[Mapping[str, Any] | P03ClaimReference] = (),
    retained_objects: Mapping[str, str] | None = None,
    result_path: str = "",
    result_locator: str = "",
    result_sha256: str = "",
    reviewer_id: str | None = None,
    sandbox_run_id: str | None = None,
    fail_closed: bool = True,
    allow_supplier_escalation: bool = False,
    allow_public_confidential_disclosure: bool = False,
    non_reliance_notice: str = DEFAULT_NON_RELIANCE_NOTICE,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> P03ClaimObjectDecision:
    """Evaluate the P03 claim and retained-object evidence gate.

    The expected claims and objects come from the committed review plan, so a caller cannot
    change either total. Declared claims and objects count as verified only when a registered
    independent result states this exact submission (#2679).
    """
    if allow_supplier_escalation:
        raise ValueError(
            "p03_claim_object_guard: supplier-assertion evidence-status escalation "
            "is forbidden (#1162)"
        )
    if allow_public_confidential_disclosure:
        raise ValueError(
            "p03_claim_object_guard: public disclosure of confidential source paths "
            "is forbidden (#1162)"
        )
    clean_reviewer = (
        reviewer_id.strip()
        if isinstance(reviewer_id, str) and reviewer_id.strip()
        else None
    )
    clean_sandbox = (
        sandbox_run_id.strip()
        if isinstance(sandbox_run_id, str) and sandbox_run_id.strip()
        else None
    )
    notice = _validate_notice(non_reliance_notice)
    refs = collect_p03_claim_references(claim_references)

    population = load_p03_population()
    _check_claims_in_plan(refs, population)
    objects = _verified_objects(
        {} if retained_objects is None else retained_objects, population
    )
    result_claims = p03_result_claims(
        claim_references=refs,
        retained_objects=objects,
        reviewer_id=clean_reviewer or "",
        sandbox_run_id=clean_sandbox or "",
        result_locator=result_locator,
        plan_sha256=population.plan_sha256,
    )
    decision = check_evidence_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        path=result_path,
        sha256=result_sha256,
        claims=result_claims,
    )
    evidence = decision.evidence
    result_refusal = decision.reason or None
    expected_claim_count = len(population.claim_objects)
    expected_retained_object_count = len(population.retained_objects)
    retained_object_count = len(objects) if evidence is not None else 0
    verified_count = _fully_reviewed(refs) if evidence is not None else 0
    questions = build_p03_owner_questions(
        verified_claim_count=verified_count,
        expected_claim_count=expected_claim_count,
        retained_object_count=retained_object_count,
        expected_retained_object_count=expected_retained_object_count,
        reviewer_id=clean_reviewer,
        sandbox_run_id=clean_sandbox,
        result_refusal=result_refusal,
        owner_role=owner_role,
    )

    if fail_closed and questions:
        q_ids = ", ".join(q.decision_id for q in questions)
        raise P03ClaimObjectGateError(
            f"P03 claim/object gate blocked (bankable=False, "
            f"HOLD_UNION={list(HOLD_UNION)}): claims={verified_count}/"
            f"{expected_claim_count}, objects={retained_object_count}/"
            f"{expected_retained_object_count}; owner question(s): [{q_ids}]"
        )

    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"] = (
        "HELD_UNAUTHENTICATED" if questions else "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    )
    return P03ClaimObjectDecision(
        enabled=True,
        status=status,
        bankable=False,
        expected_claim_count=expected_claim_count,
        verified_claim_count=verified_count,
        expected_retained_object_count=expected_retained_object_count,
        retained_object_count=retained_object_count,
        reviewer_id=clean_reviewer,
        sandbox_run_id=clean_sandbox,
        claim_references=refs,
        owner_questions=questions,
        hold_union=HOLD_UNION,
        non_reliance_notice=notice,
        result_refusal=result_refusal,
        receipt_sha256=_canonical_sha256(
            {
                **result_claims,
                "status": status,
                "verified_claim_count": verified_count,
                "verified_object_count": retained_object_count,
                "result_sha256": result_sha256 if evidence is not None else None,
                "hold_union": list(HOLD_UNION),
            }
        ),
        bound_evidence=(evidence,) if evidence is not None else (),
    )


def evaluate_p03_claim_object_guard(
    config: Mapping[str, Any] | None,
) -> P03ClaimObjectDecision | None:
    """Default-off config entry point for ``p03_claim_object_guard``."""
    if config is None:
        return None
    if not isinstance(config, Mapping):
        raise ValueError("config must be a mapping or None")

    block = config.get("p03_claim_object_guard")
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError("p03_claim_object_guard must be a mapping")

    unknown = sorted(str(k) for k in block if str(k) not in _GUARD_KEYS)
    if unknown:
        raise ValueError(f"p03_claim_object_guard has unsupported keys {unknown}")

    enabled = block.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError(
            f"p03_claim_object_guard.enabled must be a bool, got {enabled!r}"
        )
    if not enabled:
        return None

    for skey in ("result_path", "result_locator", "result_sha256"):
        if skey in block and type(block[skey]) is not str:
            raise ValueError(f"p03_claim_object_guard.{skey} must be a string")
    for bkey in (
        "fail_closed",
        "allow_supplier_escalation",
        "allow_public_confidential_disclosure",
    ):
        if bkey in block and type(block[bkey]) is not bool:
            raise ValueError(
                f"p03_claim_object_guard.{bkey} must be a bool, got {block[bkey]!r}"
            )

    notice = block.get("non_reliance_notice", DEFAULT_NON_RELIANCE_NOTICE)
    owner_role = block.get("owner_role", DEFAULT_OWNER_ROLE)
    if not isinstance(notice, str):
        raise ValueError("p03_claim_object_guard.non_reliance_notice must be a string")
    if not isinstance(owner_role, str):
        raise ValueError("p03_claim_object_guard.owner_role must be a string")

    return evaluate_p03_claim_object_gate(
        claim_references=block.get("claim_references", ()),
        retained_objects=block.get("retained_objects"),
        result_path=block.get("result_path", ""),
        result_locator=block.get("result_locator", ""),
        result_sha256=block.get("result_sha256", ""),
        reviewer_id=block.get("reviewer_id"),
        sandbox_run_id=block.get("sandbox_run_id"),
        fail_closed=block.get("fail_closed", True),
        allow_supplier_escalation=block.get("allow_supplier_escalation", False),
        allow_public_confidential_disclosure=block.get(
            "allow_public_confidential_disclosure", False
        ),
        non_reliance_notice=notice,
        owner_role=owner_role,
    )


__all__ = [
    "DEFAULT_NON_RELIANCE_NOTICE",
    "DEFAULT_OWNER_ROLE",
    "EVIDENCE_KEY",
    "GATE_ID",
    "OwnerP03Question",
    "P03ClaimObjectDecision",
    "P03ClaimObjectGateError",
    "P03ClaimReference",
    "P03ReviewPopulation",
    "PRESERVED_PSR_STATUSES",
    "build_p03_owner_questions",
    "collect_p03_claim_references",
    "evaluate_p03_claim_object_gate",
    "evaluate_p03_claim_object_guard",
    "load_p03_population",
    "p03_result_claims",
]
