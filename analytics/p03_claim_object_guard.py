"""Default-off, fail-closed P03 claim & retained-object evidence guard (#1162).

Enforces the #1162 P03 independent source-semantic and publication-rights gate
without touching ``analytics/pipeline_v14_enhanced.py``:

1. Population contract: expects 42 claim rows and 74 retained objects unless
   explicitly overridden for bounded unit testing, and distinguishes hash-only
   checks from full semantic + rights review (``semantic_supported`` and
   ``rights_reviewed`` are required).
2. Preserves non-upgradable primary-source statuses:
   - ``PSR-0009`` -> ``analyst_judgment``
   - ``PSR-0005`` -> ``transaction_evidence_unavailable``
   - ``PSR-0012`` -> ``internal_evidence_status_limited``
3. Refuses supplier-assertion evidence-status escalation and public disclosure of
   confidential source paths.
4. Emits structured owner questions compatible with
   :class:`analytics.feasibility_report_contract.assessment_scope.IntendedDecision`.
5. Enforces ``bankable=False`` and active ``HOLD_UNION`` (``F-5``, ``#1110``,
   ``v15.6.1``) via :func:`analytics.run_identity.check_no_hold_withdrawal`.

Default-off: when ``p03_claim_object_guard`` is absent or ``enabled: false``,
:func:`evaluate_p03_claim_object_guard` returns ``None`` and alters no model
output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Sequence

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

EXPECTED_CLAIM_COUNT = 42
EXPECTED_RETAINED_OBJECT_COUNT = 74

PRESERVED_PSR_STATUSES: Mapping[str, str] = {
    "PSR-0009": "analyst_judgment",
    "PSR-0005": "transaction_evidence_unavailable",
    "PSR-0012": "internal_evidence_status_limited",
}

DEFAULT_OWNER_ROLE = "Owner / Independent P03 Review Authority (ak)"

DEFAULT_NON_RELIANCE_NOTICE = (
    "Non-reliance notice: P03 42-claim / 74-retained-object outputs remain "
    "non-bankable (bankable=False) under active HOLD_UNION (F-5, #1110, v15.6.1) "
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
        "expected_claim_count",
        "expected_retained_object_count",
        "claim_references",
        "retained_object_count",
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
            "claim_references": [
                {
                    "claim_id": r.claim_id,
                    "object_id": r.object_id,
                    "path": r.path,
                    "locator": r.locator,
                    "sha256": r.sha256,
                    "psr_status": r.psr_status,
                    "semantic_supported": r.semantic_supported,
                    "rights_reviewed": r.rights_reviewed,
                    "authenticated": r.authenticated,
                }
                for r in self.claim_references
            ],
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


def build_p03_owner_questions(
    *,
    verified_claim_count: int,
    expected_claim_count: int,
    retained_object_count: int,
    expected_retained_object_count: int,
    reviewer_id: str | None,
    sandbox_run_id: str | None,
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
    if not reviewer_id or not sandbox_run_id:
        questions.append(
            OwnerP03Question(
                decision_id="P03-INDEPENDENT-SANDBOX-ATTESTATION",
                subject_id="sandbox_identity",
                issue_ref="#1162",
                decision_question=(
                    "Record independent P03 reviewer_id and reused cloud sandbox_run_id "
                    "for the additive P03 result artifact."
                ),
                decision_owner_role=role,
            )
        )
    return tuple(questions)


def evaluate_p03_claim_object_gate(
    *,
    claim_references: Sequence[Mapping[str, Any] | P03ClaimReference] = (),
    retained_object_count: int = 0,
    expected_claim_count: int = EXPECTED_CLAIM_COUNT,
    expected_retained_object_count: int = EXPECTED_RETAINED_OBJECT_COUNT,
    reviewer_id: str | None = None,
    sandbox_run_id: str | None = None,
    fail_closed: bool = True,
    allow_supplier_escalation: bool = False,
    allow_public_confidential_disclosure: bool = False,
    non_reliance_notice: str = DEFAULT_NON_RELIANCE_NOTICE,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> P03ClaimObjectDecision:
    """Evaluate the P03 42-claim / 74-retained-object evidence gate."""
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
    for cname, cval in (
        ("retained_object_count", retained_object_count),
        ("expected_claim_count", expected_claim_count),
        ("expected_retained_object_count", expected_retained_object_count),
    ):
        if type(cval) is not int or cval < 0:
            raise ValueError(f"{cname} must be a non-negative integer, got {cval!r}")
    if expected_claim_count == 0 or expected_retained_object_count == 0:
        raise ValueError(
            "expected_claim_count and expected_retained_object_count must be positive"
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

    verified_count = sum(
        1
        for r in refs
        if r.authenticated and r.semantic_supported and r.rights_reviewed
    )
    questions = build_p03_owner_questions(
        verified_claim_count=verified_count,
        expected_claim_count=expected_claim_count,
        retained_object_count=retained_object_count,
        expected_retained_object_count=expected_retained_object_count,
        reviewer_id=clean_reviewer,
        sandbox_run_id=clean_sandbox,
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
        retained_object_count=block.get("retained_object_count", 0),
        expected_claim_count=block.get("expected_claim_count", EXPECTED_CLAIM_COUNT),
        expected_retained_object_count=block.get(
            "expected_retained_object_count", EXPECTED_RETAINED_OBJECT_COUNT
        ),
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
    "EXPECTED_CLAIM_COUNT",
    "EXPECTED_RETAINED_OBJECT_COUNT",
    "OwnerP03Question",
    "P03ClaimObjectDecision",
    "P03ClaimObjectGateError",
    "P03ClaimReference",
    "PRESERVED_PSR_STATUSES",
    "build_p03_owner_questions",
    "collect_p03_claim_references",
    "evaluate_p03_claim_object_gate",
    "evaluate_p03_claim_object_guard",
]
