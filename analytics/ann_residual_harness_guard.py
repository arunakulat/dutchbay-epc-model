"""Default-off, fail-closed clean-room verification & runtime ANN Q&A guard (#2403).

Codifies residual ANN evidence-harness lots (``LOT-01``..``LOT-04``) behind a
default-off, fail-closed runtime Q&A and evidence-submission guard:

- ``LOT-01``: P0 ANN-B reusable evidence verification (retrospective receipt vs
  live execution distinction, wrong-invocation negative controls, manifest parity).
- ``LOT-02``: P0 runtime configuration/owner-decision audit (read-only field lineage
  and explicit owner decision binding on synthetic fixtures).
- ``LOT-03``: P0 historical v2 archive replay (exact digest, representation-preserving
  evidence-only replay, tampered/invalid refusal).
- ``LOT-04``: P1 custody evidence tooling (read-only checks, zero deletion authority).

Default-off: when ``ann_residual_harness_guard`` is absent or ``enabled: false``,
:func:`evaluate_ann_residual_harness_guard` returns ``None`` and alters no model
output. Enforces ``bankable=False`` and active ``HOLD_UNION`` (``#1110``,
``v15.6.1``) via :func:`analytics.run_identity.check_no_hold_withdrawal`.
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

GATE_ID = "#2403"
HARNESS_LOT_IDS: tuple[str, ...] = ("LOT-01", "LOT-02", "LOT-03", "LOT-04")

HARNESS_LOT_SUBJECTS: Mapping[str, str] = {
    "LOT-01": "ANN-B reusable evidence verification & receipt/execution distinction",
    "LOT-02": "Runtime configuration & owner-decision lineage audit (synthetic-only)",
    "LOT-03": "Historical v2 archive digest & representation-preserving replay",
    "LOT-04": "Read-only custody verification without deletion authority",
}

EXECUTION_KINDS: tuple[str, ...] = (
    "live_execution",
    "retrospective_receipt",
    "synthetic_fixture",
)

DEFAULT_OWNER_ROLE = "Owner / Role A Clean-Room Authority (ak)"

DEFAULT_NON_RELIANCE_NOTICE = (
    "Non-reliance notice: residual ANN harness outputs remain non-bankable "
    f"(bankable=False) under active HOLD_UNION ({', '.join(HOLD_UNION)}) until "
    "authenticated clean-room evidence is admitted."
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REF_KEYS = frozenset(
    {
        "lot_id",
        "harness_name",
        "path",
        "locator",
        "sha256",
        "execution_kind",
        "authenticated",
    }
)
_GUARD_KEYS = frozenset(
    {
        "enabled",
        "required_lots",
        "candidate_references",
        "authenticated_lots",
        "fail_closed",
        "allow_retrospective_execution_credit",
        "allow_custody_deletion_authority",
        "non_reliance_notice",
        "owner_role",
    }
)


class ResidualHarnessGateError(ValueError):
    """Raised when the fail-closed residual ANN harness guard blocks execution."""


def lot_evidence_key(lot_id: str) -> str:
    """Return the normalized ``audit_evidence_admissions`` key for a harness lot."""
    if lot_id not in HARNESS_LOT_IDS:
        raise ValueError(
            f"unknown lot_id {lot_id!r}; expected one of {list(HARNESS_LOT_IDS)}"
        )
    return lot_id.lower().replace("-", "_")


@dataclass(frozen=True, slots=True)
class HarnessEvidenceReference:
    """Candidate clean-room evidence pointer for a ``LOT-01..LOT-04`` harness."""

    lot_id: str
    harness_name: str
    path: str
    locator: str
    sha256: str
    execution_kind: str = "synthetic_fixture"
    authenticated: bool = False

    def __post_init__(self) -> None:
        if self.lot_id not in HARNESS_LOT_IDS:
            raise ValueError(
                f"unknown lot_id {self.lot_id!r}; expected one of "
                f"{list(HARNESS_LOT_IDS)}"
            )
        for field_name, val in (
            ("harness_name", self.harness_name),
            ("path", self.path),
            ("locator", self.locator),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(
                    f"{self.lot_id}: {field_name} must be a non-empty string"
                )
        if not isinstance(self.sha256, str) or not _SHA256_RE.match(self.sha256):
            raise ValueError(
                f"{self.lot_id}: sha256 must be a 64-character lowercase hex digest, "
                f"got {self.sha256!r}"
            )
        if self.execution_kind not in EXECUTION_KINDS:
            raise ValueError(
                f"{self.lot_id}: execution_kind must be one of "
                f"{list(EXECUTION_KINDS)}, got {self.execution_kind!r}"
            )
        if type(self.authenticated) is not bool:
            raise ValueError(
                f"{self.lot_id}: authenticated must be a bool, got "
                f"{self.authenticated!r}"
            )


@dataclass(frozen=True, slots=True)
class OwnerHarnessQuestion:
    """Structured owner decision question (``IntendedDecision``-compatible)."""

    decision_id: str
    lot_id: str
    issue_ref: str
    decision_question: str
    decision_owner_role: str
    candidate_paths: tuple[str, ...]

    def to_intended_decision_dict(self) -> dict[str, str]:
        """Return fields matching ``IntendedDecision``."""
        return {
            "decision_id": self.decision_id,
            "decision_question": self.decision_question,
            "decision_owner_role": self.decision_owner_role,
        }


@dataclass(frozen=True, slots=True)
class ResidualHarnessDecision:
    """Fail-closed runtime decision from the residual ANN harness guard."""

    enabled: bool
    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"]
    bankable: bool
    execution_credit_granted: bool
    custody_deletion_authorized: bool
    required_lots: tuple[str, ...]
    authenticated_lots: tuple[str, ...]
    missing_lots: tuple[str, ...]
    candidate_references: tuple[HarnessEvidenceReference, ...]
    owner_questions: tuple[OwnerHarnessQuestion, ...]
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        for bname, bval in (
            ("enabled", self.enabled),
            ("bankable", self.bankable),
            ("execution_credit_granted", self.execution_credit_granted),
            ("custody_deletion_authorized", self.custody_deletion_authorized),
        ):
            if type(bval) is not bool:
                raise ResidualHarnessGateError(
                    f"{bname} must be a strict bool, got {type(bval).__name__}"
                )
        if self.enabled is not True:
            raise ResidualHarnessGateError(
                "ResidualHarnessDecision.enabled must be True"
            )
        if self.custody_deletion_authorized is not False:
            raise ResidualHarnessGateError(
                "custody_deletion_authorized must remain False (#2403)"
            )
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is not None:
            raise ResidualHarnessGateError(
                f"ResidualHarnessDecision lifts a HOLD (#2679): {lifted}"
            )
        req = _normalize_lots(self.required_lots)
        if self.required_lots != req:
            raise ResidualHarnessGateError(
                "required_lots must be normalized HARNESS_LOT_IDS"
            )
        expected_missing = tuple(
            lot for lot in self.required_lots if lot not in self.authenticated_lots
        )
        expected_auth = tuple(
            lot for lot in self.required_lots if lot in self.authenticated_lots
        )
        if (
            self.authenticated_lots != expected_auth
            or self.missing_lots != expected_missing
        ):
            raise ResidualHarnessGateError(
                "authenticated_lots and missing_lots must partition required_lots"
            )
        expected_keys = tuple(lot_evidence_key(lot) for lot in self.authenticated_lots)
        if len(self.bound_evidence) != len(expected_keys):
            raise ResidualHarnessGateError(
                "decision counts authenticated lots without matching bound_evidence (#2679)"
            )
        if expected_keys:
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=expected_keys,
                facts={},
            )
            if refusal is not None:
                raise ResidualHarnessGateError(
                    f"decision carries unbound #2403 evidence (#2679): {refusal}"
                )
        expected_status: Literal[
            "HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"
        ] = (
            "HELD_UNAUTHENTICATED"
            if self.missing_lots
            else "EVIDENCE_ADMITTED_HOLD_ACTIVE"
        )
        if self.status != expected_status:
            raise ResidualHarnessGateError(
                f"status {self.status!r} disagrees with missing_lots {self.missing_lots!r}"
            )
        if not self.missing_lots and self.owner_questions:
            raise ResidualHarnessGateError(
                "admitted decision must not carry open owner_questions"
            )
        if self.missing_lots and len(self.owner_questions) != len(self.missing_lots):
            raise ResidualHarnessGateError(
                "missing_lots must surface one owner question per missing lot"
            )
        live_ok = (
            not self.missing_lots
            and bool(self.bound_evidence)
            and all(
                dict(item.claims).get("execution_kind") == "live_execution"
                for item in self.bound_evidence
            )
        )
        if self.execution_credit_granted is not live_ok:
            raise ResidualHarnessGateError(
                "execution_credit_granted disagrees with bound live_execution claims (#2679)"
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize decision metadata for runtime payloads and reports."""
        return {
            "enabled": self.enabled,
            "status": self.status,
            "bankable": self.bankable,
            "execution_credit_granted": self.execution_credit_granted,
            "custody_deletion_authorized": self.custody_deletion_authorized,
            "required_lots": list(self.required_lots),
            "authenticated_lots": list(self.authenticated_lots),
            "missing_lots": list(self.missing_lots),
            "candidate_references": [
                {
                    "lot_id": r.lot_id,
                    "harness_name": r.harness_name,
                    "path": r.path,
                    "locator": r.locator,
                    "sha256": r.sha256,
                    "execution_kind": r.execution_kind,
                    "authenticated": r.authenticated,
                }
                for r in self.candidate_references
            ],
            "owner_questions": [
                {
                    **q.to_intended_decision_dict(),
                    "lot_id": q.lot_id,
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
    check_no_hold_withdrawal(notice, "ann_residual_harness_guard")
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise ValueError(
            "ann_residual_harness_guard: non_reliance_notice lacks HOLD_UNION "
            f"token(s): {', '.join(missing_tokens)}"
        )
    return notice


def _normalize_lots(raw: Sequence[str] | None) -> tuple[str, ...]:
    if raw is None:
        return HARNESS_LOT_IDS
    if isinstance(raw, (str, bytes)):
        raise ValueError("required_lots must be a sequence of lot IDs, not a string")
    seen: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in HARNESS_LOT_IDS:
            raise ValueError(
                f"unknown lot_id {item!r}; expected one of {list(HARNESS_LOT_IDS)}"
            )
        if item not in seen:
            seen.append(item)
    if not seen:
        raise ValueError("required_lots must not be empty")
    return tuple(seen)


def collect_harness_evidence_references(
    raw_references: Sequence[Mapping[str, Any] | HarnessEvidenceReference],
) -> tuple[HarnessEvidenceReference, ...]:
    """Validate and deduplicate candidate ``LOT-01..LOT-04`` evidence references."""
    if isinstance(raw_references, (str, bytes)):
        raise ValueError("candidate_references must be a sequence, not a string")
    collected: list[HarnessEvidenceReference] = []
    seen_sha_by_key: dict[tuple[str, str, str, str], str] = {}
    seen_exact: set[tuple[str, str, str, str, str, str, bool]] = set()

    for idx, item in enumerate(raw_references):
        if isinstance(item, HarnessEvidenceReference):
            ref = item
        elif isinstance(item, Mapping):
            unknown = sorted(str(k) for k in item if str(k) not in _REF_KEYS)
            if unknown:
                raise ValueError(
                    f"candidate_references[{idx}] has unsupported keys {unknown}"
                )
            lot_id = item.get("lot_id")
            harness_name = item.get("harness_name")
            path = item.get("path")
            locator = item.get("locator")
            sha256 = item.get("sha256")
            execution_kind = item.get("execution_kind", "synthetic_fixture")
            authenticated = item.get("authenticated", False)
            for fname, val in (
                ("lot_id", lot_id),
                ("harness_name", harness_name),
                ("path", path),
                ("locator", locator),
                ("sha256", sha256),
                ("execution_kind", execution_kind),
            ):
                if not isinstance(val, str):
                    raise ValueError(
                        f"candidate_references[{idx}].{fname} must be a string"
                    )
            if type(authenticated) is not bool:
                raise ValueError(
                    f"candidate_references[{idx}].authenticated must be a bool"
                )
            assert isinstance(lot_id, str)
            assert isinstance(harness_name, str)
            assert isinstance(path, str)
            assert isinstance(locator, str)
            assert isinstance(sha256, str)
            assert isinstance(execution_kind, str)
            ref = HarnessEvidenceReference(
                lot_id=lot_id,
                harness_name=harness_name.strip(),
                path=path.strip(),
                locator=locator.strip(),
                sha256=sha256,
                execution_kind=execution_kind.strip(),
                authenticated=authenticated,
            )
        else:
            raise ValueError(
                f"candidate_references[{idx}] must be a mapping or "
                "HarnessEvidenceReference"
            )

        loc_key = (ref.lot_id, ref.harness_name, ref.path, ref.locator)
        prev_sha = seen_sha_by_key.get(loc_key)
        if prev_sha is not None and prev_sha != ref.sha256:
            raise ValueError(
                f"conflicting sha256 digests for {loc_key!r}: {prev_sha} vs {ref.sha256}"
            )
        seen_sha_by_key[loc_key] = ref.sha256

        exact_key = (
            ref.lot_id,
            ref.harness_name,
            ref.path,
            ref.locator,
            ref.sha256,
            ref.execution_kind,
            ref.authenticated,
        )
        if exact_key not in seen_exact:
            seen_exact.add(exact_key)
            collected.append(ref)

    return tuple(collected)


def build_owner_harness_questions(
    *,
    missing_lots: Sequence[str],
    candidate_references: Sequence[HarnessEvidenceReference],
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> tuple[OwnerHarnessQuestion, ...]:
    """Emit structured ``IntendedDecision``-compatible questions for unauthenticated lots."""
    if not isinstance(owner_role, str) or not owner_role.strip():
        raise ValueError("owner_role must be a non-empty string")
    questions: list[OwnerHarnessQuestion] = []
    for lot_id in missing_lots:
        if lot_id not in HARNESS_LOT_IDS:
            raise ValueError(
                f"unknown lot_id {lot_id!r}; expected one of {list(HARNESS_LOT_IDS)}"
            )
        subject = HARNESS_LOT_SUBJECTS[lot_id]
        refs = [r for r in candidate_references if r.lot_id == lot_id]
        paths = tuple(r.path for r in refs)
        if refs:
            ref_summary = "; ".join(
                f"{r.harness_name}:{r.path}@{r.locator} "
                f"[{r.execution_kind}, sha256={r.sha256[:12]}...]"
                for r in refs
            )
            question = (
                f"Confirm and admit authenticated clean-room evidence for {lot_id} "
                f"({subject}); candidate reference(s): {ref_summary}."
            )
        else:
            question = (
                f"Provide and admit authenticated clean-room evidence (harness_name, "
                f"path, locator, sha256, execution_kind) for {lot_id} ({subject}); "
                f"no candidate reference submitted."
            )
        questions.append(
            OwnerHarnessQuestion(
                decision_id=f"ANN-RESIDUAL-{lot_id}-EVIDENCE",
                lot_id=lot_id,
                issue_ref="#2403",
                decision_question=question,
                decision_owner_role=owner_role.strip(),
                candidate_paths=paths,
            )
        )
    return tuple(questions)


def evaluate_residual_harness_gate(
    *,
    candidate_references: Sequence[Mapping[str, Any] | HarnessEvidenceReference] = (),
    authenticated_lots: Sequence[str] = (),
    required_lots: Sequence[str] | None = None,
    fail_closed: bool = True,
    allow_retrospective_execution_credit: bool = False,
    allow_custody_deletion_authority: bool = False,
    non_reliance_notice: str = DEFAULT_NON_RELIANCE_NOTICE,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> ResidualHarnessDecision:
    """Evaluate the runtime ``LOT-01..LOT-04`` clean-room verification gate."""
    for bname, bval in (
        ("fail_closed", fail_closed),
        ("allow_retrospective_execution_credit", allow_retrospective_execution_credit),
        ("allow_custody_deletion_authority", allow_custody_deletion_authority),
    ):
        if type(bval) is not bool:
            raise ValueError(f"ann_residual_harness_guard.{bname} must be a bool")
    if allow_retrospective_execution_credit:
        raise ValueError(
            "ann_residual_harness_guard: retrospective execution credit is "
            "forbidden (#2403)"
        )
    if allow_custody_deletion_authority:
        raise ValueError(
            "ann_residual_harness_guard: custody deletion authority is "
            "forbidden (#2403)"
        )

    notice = _validate_notice(non_reliance_notice)
    required = _normalize_lots(required_lots)
    refs = collect_harness_evidence_references(candidate_references)

    if isinstance(authenticated_lots, (str, bytes)):
        raise ValueError("authenticated_lots must be a sequence, not a string")
    declared_auth: set[str] = set()
    for lot in authenticated_lots:
        if not isinstance(lot, str) or lot not in HARNESS_LOT_IDS:
            raise ValueError(
                f"unknown authenticated lot {lot!r}; expected one of "
                f"{list(HARNESS_LOT_IDS)}"
            )
        declared_auth.add(lot)

    bound_by_lot: dict[str, BoundEvidence] = {}
    for r in refs:
        if (
            not r.authenticated
            or r.lot_id not in declared_auth
            or r.lot_id not in required
        ):
            continue
        if r.lot_id in bound_by_lot:
            continue
        decision = check_evidence_record(
            gate=GATE_ID,
            evidence_key=lot_evidence_key(r.lot_id),
            path=r.path,
            sha256=r.sha256,
            claims={
                "lot_id": r.lot_id,
                "harness_name": r.harness_name,
                "locator": r.locator,
                "execution_kind": r.execution_kind,
            },
        )
        if decision.evidence is not None:
            bound_by_lot[r.lot_id] = decision.evidence

    effective_auth = tuple(lot for lot in required if lot in bound_by_lot)
    bound_tuple = tuple(bound_by_lot[lot] for lot in effective_auth)
    missing = tuple(lot for lot in required if lot not in effective_auth)
    questions = build_owner_harness_questions(
        missing_lots=missing,
        candidate_references=refs,
        owner_role=owner_role,
    )

    if fail_closed and missing:
        q_ids = ", ".join(q.decision_id for q in questions)
        raise ResidualHarnessGateError(
            f"ANN residual harness gate blocked / refused (#2679, bankable=False, "
            f"HOLD_UNION={list(HOLD_UNION)}): unauthenticated lot(s) "
            f"{list(missing)}; owner question(s): [{q_ids}]"
        )

    has_live_exec = (
        bool(bound_tuple)
        and not missing
        and all(
            dict(item.claims).get("execution_kind") == "live_execution"
            for item in bound_tuple
        )
    )
    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"] = (
        "HELD_UNAUTHENTICATED" if missing else "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    )
    return ResidualHarnessDecision(
        enabled=True,
        status=status,
        bankable=False,
        execution_credit_granted=has_live_exec,
        custody_deletion_authorized=False,
        required_lots=required,
        authenticated_lots=effective_auth,
        missing_lots=missing,
        candidate_references=refs,
        owner_questions=questions,
        hold_union=HOLD_UNION,
        non_reliance_notice=notice,
        bound_evidence=bound_tuple,
    )


def evaluate_ann_residual_harness_guard(
    config: Mapping[str, Any] | None,
) -> ResidualHarnessDecision | None:
    """Default-off config entry point for ``ann_residual_harness_guard``."""
    if config is None:
        return None
    if not isinstance(config, Mapping):
        raise ValueError("config must be a mapping or None")

    block = config.get("ann_residual_harness_guard")
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError("ann_residual_harness_guard must be a mapping")

    unknown = sorted(str(k) for k in block if str(k) not in _GUARD_KEYS)
    if unknown:
        raise ValueError(f"ann_residual_harness_guard has unsupported keys {unknown}")

    enabled = block.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError(
            f"ann_residual_harness_guard.enabled must be a bool, got {enabled!r}"
        )
    if not enabled:
        return None

    for bkey in (
        "fail_closed",
        "allow_retrospective_execution_credit",
        "allow_custody_deletion_authority",
    ):
        if bkey in block and type(block[bkey]) is not bool:
            raise ValueError(
                f"ann_residual_harness_guard.{bkey} must be a bool, got "
                f"{block[bkey]!r}"
            )

    notice = block.get("non_reliance_notice", DEFAULT_NON_RELIANCE_NOTICE)
    owner_role = block.get("owner_role", DEFAULT_OWNER_ROLE)
    if not isinstance(notice, str):
        raise ValueError(
            "ann_residual_harness_guard.non_reliance_notice must be a string"
        )
    if not isinstance(owner_role, str):
        raise ValueError("ann_residual_harness_guard.owner_role must be a string")

    return evaluate_residual_harness_gate(
        candidate_references=block.get("candidate_references", ()),
        authenticated_lots=block.get("authenticated_lots", ()),
        required_lots=block.get("required_lots"),
        fail_closed=block.get("fail_closed", True),
        allow_retrospective_execution_credit=block.get(
            "allow_retrospective_execution_credit", False
        ),
        allow_custody_deletion_authority=block.get(
            "allow_custody_deletion_authority", False
        ),
        non_reliance_notice=notice,
        owner_role=owner_role,
    )


__all__ = [
    "DEFAULT_NON_RELIANCE_NOTICE",
    "DEFAULT_OWNER_ROLE",
    "EXECUTION_KINDS",
    "GATE_ID",
    "HARNESS_LOT_IDS",
    "HARNESS_LOT_SUBJECTS",
    "HarnessEvidenceReference",
    "OwnerHarnessQuestion",
    "ResidualHarnessDecision",
    "ResidualHarnessGateError",
    "build_owner_harness_questions",
    "collect_harness_evidence_references",
    "evaluate_ann_residual_harness_guard",
    "evaluate_residual_harness_gate",
    "lot_evidence_key",
]
