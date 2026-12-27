"""Default-off, fail-closed authenticated AEP/QSTS finance-wiring guard (#1078).

Implements the ``#923-B`` / ``#1078`` finance-wiring & financial-outcome evidence
guard without touching ``analytics/pipeline_v14_enhanced.py``:

1. Default-off: finance uses no real-feeder AEP/QSTS output when
   ``aep_qsts_wiring_guard`` is absent or ``enabled: false`` (returns ``None``).
2. Validates authenticated AEP/QSTS financial-outcome references (``run_id``,
   ``path``, ``locator``, ``sha256``, ``authenticated``).
3. Enforces ``#1075`` and ``#1076`` upstream acceptance, a non-placeholder
   before/after financial oracle digest (``before_after_oracle_sha256``), an
   explicit ``owner_signoff_id``, and a registered on-disk ``#1078`` admission
   record in ``config/qualification/audit_evidence_admissions.yaml`` (#2679)
   before ``EVIDENCE_ADMITTED_HOLD_ACTIVE`` or ``finance_wired=True`` is
   permitted.
4. Refuses ``allow_inferred_revenue`` and ``allow_synthetic_feeder_in_finance``.
5. Emits structured owner questions compatible with
   :class:`analytics.feasibility_report_contract.assessment_scope.IntendedDecision`
   and enforces ``bankable=False`` + active ``HOLD_UNION`` (``#1110``,
   ``v15.6.1``) via :func:`analytics.run_identity.check_no_hold_withdrawal`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Final, Literal, Mapping, Sequence

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

GATE_ID: Final[str] = "#1078"
OUTCOME_EVIDENCE_KEY: Final[str] = "aep_qsts_wiring_outcome"

WIRING_MODES: tuple[str, ...] = (
    "off",
    "advisory_oracle_only",
    "wired_with_owner_signoff",
)

DEFAULT_OWNER_ROLE = "Owner / Finance-Wiring Authority (ak)"

DEFAULT_NON_RELIANCE_NOTICE = (
    "Non-reliance notice: AEP/QSTS finance-wiring outputs remain non-bankable "
    f"(bankable=False) under active HOLD_UNION ({', '.join(HOLD_UNION)}) until "
    "authenticated real-feeder AEP/QSTS evidence and owner sign-off are admitted."
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()
_REF_KEYS = frozenset({"run_id", "path", "locator", "sha256", "authenticated"})
_GUARD_KEYS = frozenset(
    {
        "enabled",
        "finance_wiring_mode",
        "upstream_1075_accepted",
        "upstream_1076_accepted",
        "outcome_references",
        "before_after_oracle_sha256",
        "owner_signoff_id",
        "fail_closed",
        "allow_inferred_revenue",
        "allow_synthetic_feeder_in_finance",
        "non_reliance_notice",
        "owner_role",
    }
)


class AepQstsWiringGateError(ValueError):
    """Raised when the fail-closed #1078 finance-wiring guard blocks execution."""


def _is_placeholder_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


@dataclass(frozen=True, slots=True)
class AepQstsOutcomeReference:
    """Candidate authenticated AEP/QSTS financial-outcome reference (#1078)."""

    run_id: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False

    def __post_init__(self) -> None:
        for fname, val in (
            ("run_id", self.run_id),
            ("path", self.path),
            ("locator", self.locator),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(
                    f"outcome_reference.{fname} must be a non-empty string"
                )
        if not isinstance(self.sha256, str) or not _SHA256_RE.match(self.sha256):
            raise ValueError(
                f"{self.run_id}: sha256 must be a 64-character lowercase hex digest, "
                f"got {self.sha256!r}"
            )
        if type(self.authenticated) is not bool:
            raise ValueError(
                f"{self.run_id}: authenticated must be a bool, got "
                f"{self.authenticated!r}"
            )


@dataclass(frozen=True, slots=True)
class OwnerWiringQuestion:
    """Structured owner decision question (``IntendedDecision``-compatible)."""

    decision_id: str
    prerequisite: str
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
class AepQstsWiringDecision:
    """Fail-closed runtime decision from the #1078 finance-wiring guard."""

    enabled: bool
    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"]
    bankable: bool
    finance_wiring_mode: str
    finance_wired: bool
    upstream_1075_accepted: bool
    upstream_1076_accepted: bool
    before_after_oracle_sha256: str | None
    owner_signoff_id: str | None
    outcome_references: tuple[AepQstsOutcomeReference, ...]
    owner_questions: tuple[OwnerWiringQuestion, ...]
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        for bname, bval in (
            ("enabled", self.enabled),
            ("bankable", self.bankable),
            ("finance_wired", self.finance_wired),
            ("upstream_1075_accepted", self.upstream_1075_accepted),
            ("upstream_1076_accepted", self.upstream_1076_accepted),
        ):
            if type(bval) is not bool:
                raise ValueError(f"decision.{bname} must be a bool")
        if self.status not in ("HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"):
            raise ValueError(f"unsupported decision.status: {self.status!r}")
        if self.finance_wiring_mode not in WIRING_MODES:
            raise ValueError(
                f"unsupported finance_wiring_mode: {self.finance_wiring_mode!r}"
            )
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is not None:
            raise ValueError(f"AEP/QSTS wiring decision lifts a HOLD: {lifted}")
        if self.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE" or self.finance_wired:
            if (
                not self.enabled
                or self.status != "EVIDENCE_ADMITTED_HOLD_ACTIVE"
                or self.owner_questions
                or not self.upstream_1075_accepted
                or not self.upstream_1076_accepted
                or not self.before_after_oracle_sha256
                or _is_placeholder_digest(self.before_after_oracle_sha256)
                or not self.owner_signoff_id
                or not self.bound_evidence
            ):
                raise ValueError(
                    "admitted/wired AEP-QSTS decision requires bound #1078 evidence and all prerequisites"
                )
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=(OUTCOME_EVIDENCE_KEY,),
                facts={
                    "finance_wiring_mode": self.finance_wiring_mode,
                    "upstream_1075_accepted": 1,
                    "upstream_1076_accepted": 1,
                    "before_after_oracle_sha256": self.before_after_oracle_sha256,
                    "owner_signoff_id": self.owner_signoff_id,
                },
            )
            if refusal is not None:
                raise ValueError(
                    f"decision carries unbound #1078 wiring evidence: {refusal}"
                )
            if (
                self.finance_wired
                and self.finance_wiring_mode != "wired_with_owner_signoff"
            ):
                raise ValueError(
                    "finance_wired=True requires finance_wiring_mode='wired_with_owner_signoff'"
                )
        elif self.bound_evidence:
            raise ValueError(
                "unauthenticated AEP/QSTS wiring decision must not carry bound evidence"
            )

    def to_dict(self) -> dict[str, Any]:
        """Serialize decision metadata for runtime payloads and reports."""
        return {
            "enabled": self.enabled,
            "status": self.status,
            "bankable": self.bankable,
            "finance_wiring_mode": self.finance_wiring_mode,
            "finance_wired": self.finance_wired,
            "upstream_1075_accepted": self.upstream_1075_accepted,
            "upstream_1076_accepted": self.upstream_1076_accepted,
            "before_after_oracle_sha256": self.before_after_oracle_sha256,
            "owner_signoff_id": self.owner_signoff_id,
            "outcome_references": [
                {
                    "run_id": r.run_id,
                    "path": r.path,
                    "locator": r.locator,
                    "sha256": r.sha256,
                    "authenticated": r.authenticated,
                }
                for r in self.outcome_references
            ],
            "owner_questions": [
                {
                    **q.to_intended_decision_dict(),
                    "prerequisite": q.prerequisite,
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
    check_no_hold_withdrawal(notice, "aep_qsts_wiring_guard")
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise ValueError(
            "aep_qsts_wiring_guard: non_reliance_notice lacks HOLD_UNION token(s): "
            f"{', '.join(missing_tokens)}"
        )
    return notice


def collect_aep_qsts_outcome_references(
    raw_references: Sequence[Mapping[str, Any] | AepQstsOutcomeReference],
) -> tuple[AepQstsOutcomeReference, ...]:
    """Validate and deduplicate candidate AEP/QSTS outcome references."""
    if isinstance(raw_references, (str, bytes)):
        raise ValueError("outcome_references must be a sequence, not a string")
    collected: list[AepQstsOutcomeReference] = []
    seen_sha_by_key: dict[tuple[str, str, str], str] = {}
    seen_exact: set[tuple[str, str, str, str, bool]] = set()

    for idx, item in enumerate(raw_references):
        if isinstance(item, AepQstsOutcomeReference):
            ref = item
        elif isinstance(item, Mapping):
            unknown = sorted(str(k) for k in item if str(k) not in _REF_KEYS)
            if unknown:
                raise ValueError(
                    f"outcome_references[{idx}] has unsupported keys {unknown}"
                )
            run_id = item.get("run_id")
            path = item.get("path")
            locator = item.get("locator")
            sha256 = item.get("sha256")
            authenticated = item.get("authenticated", False)
            for fname, val in (
                ("run_id", run_id),
                ("path", path),
                ("locator", locator),
                ("sha256", sha256),
            ):
                if not isinstance(val, str):
                    raise ValueError(
                        f"outcome_references[{idx}].{fname} must be a string"
                    )
            if type(authenticated) is not bool:
                raise ValueError(
                    f"outcome_references[{idx}].authenticated must be a bool"
                )
            assert isinstance(run_id, str)
            assert isinstance(path, str)
            assert isinstance(locator, str)
            assert isinstance(sha256, str)
            assert type(authenticated) is bool
            ref = AepQstsOutcomeReference(
                run_id=run_id.strip(),
                path=path.strip(),
                locator=locator.strip(),
                sha256=sha256,
                authenticated=authenticated,
            )
        else:
            raise ValueError(
                f"outcome_references[{idx}] must be a mapping or "
                "AepQstsOutcomeReference"
            )

        loc_key = (ref.run_id, ref.path, ref.locator)
        prev_sha = seen_sha_by_key.get(loc_key)
        if prev_sha is not None and prev_sha != ref.sha256:
            raise ValueError(
                f"conflicting sha256 digests for {loc_key!r}: {prev_sha} vs {ref.sha256}"
            )
        seen_sha_by_key[loc_key] = ref.sha256

        exact_key = (
            ref.run_id,
            ref.path,
            ref.locator,
            ref.sha256,
            ref.authenticated,
        )
        if exact_key not in seen_exact:
            seen_exact.add(exact_key)
            collected.append(ref)

    return tuple(collected)


def build_owner_wiring_questions(
    *,
    upstream_1075_accepted: bool,
    upstream_1076_accepted: bool,
    has_authenticated_outcome: bool,
    has_oracle: bool,
    has_owner_signoff: bool,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> tuple[OwnerWiringQuestion, ...]:
    """Emit structured ``IntendedDecision``-compatible owner questions for #1078."""
    if not isinstance(owner_role, str) or not owner_role.strip():
        raise ValueError("owner_role must be a non-empty string")
    role = owner_role.strip()
    questions: list[OwnerWiringQuestion] = []

    if not upstream_1075_accepted:
        questions.append(
            OwnerWiringQuestion(
                decision_id="AEP-QSTS-UPSTREAM-1075",
                prerequisite="upstream_1075_accepted",
                issue_ref="#1078",
                decision_question=(
                    "Confirm #1075 validated real-feeder QSTS grid run is accepted."
                ),
                decision_owner_role=role,
            )
        )
    if not upstream_1076_accepted:
        questions.append(
            OwnerWiringQuestion(
                decision_id="AEP-QSTS-UPSTREAM-1076",
                prerequisite="upstream_1076_accepted",
                issue_ref="#1078",
                decision_question=(
                    "Confirm #1076 authenticated AEP/curtailment run is accepted."
                ),
                decision_owner_role=role,
            )
        )
    if not has_authenticated_outcome:
        questions.append(
            OwnerWiringQuestion(
                decision_id="AEP-QSTS-AUTHENTICATED-OUTCOME",
                prerequisite="authenticated_outcome_reference",
                issue_ref="#1078",
                decision_question=(
                    "Submit authenticated, registered AEP/QSTS financial-outcome "
                    "reference (run_id, path, locator, sha256) for #1078 (#2679)."
                ),
                decision_owner_role=role,
            )
        )
    if not has_oracle:
        questions.append(
            OwnerWiringQuestion(
                decision_id="AEP-QSTS-BEFORE-AFTER-ORACLE",
                prerequisite="before_after_oracle_sha256",
                issue_ref="#1078",
                decision_question=(
                    "Provide non-placeholder SHA-256 of the before/after financial "
                    "oracle diff comparing baseline vs real-feeder AEP/QSTS wiring."
                ),
                decision_owner_role=role,
            )
        )
    if not has_owner_signoff:
        questions.append(
            OwnerWiringQuestion(
                decision_id="AEP-QSTS-OWNER-TREATMENT-SIGNOFF",
                prerequisite="owner_signoff_id",
                issue_ref="#1078",
                decision_question=(
                    "Record explicit owner financial-treatment decision "
                    "(wired_with_owner_signoff vs off) and sign-off ID."
                ),
                decision_owner_role=role,
            )
        )
    return tuple(questions)


def evaluate_aep_qsts_wiring_gate(
    *,
    finance_wiring_mode: str = "off",
    upstream_1075_accepted: bool = False,
    upstream_1076_accepted: bool = False,
    outcome_references: Sequence[Mapping[str, Any] | AepQstsOutcomeReference] = (),
    before_after_oracle_sha256: str | None = None,
    owner_signoff_id: str | None = None,
    fail_closed: bool = True,
    allow_inferred_revenue: bool = False,
    allow_synthetic_feeder_in_finance: bool = False,
    non_reliance_notice: str = DEFAULT_NON_RELIANCE_NOTICE,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> AepQstsWiringDecision:
    """Evaluate the runtime #1078 AEP/QSTS finance-wiring evidence gate."""
    for bkey, bval in (
        ("upstream_1075_accepted", upstream_1075_accepted),
        ("upstream_1076_accepted", upstream_1076_accepted),
        ("fail_closed", fail_closed),
        ("allow_inferred_revenue", allow_inferred_revenue),
        ("allow_synthetic_feeder_in_finance", allow_synthetic_feeder_in_finance),
    ):
        if type(bval) is not bool:
            raise ValueError(f"{bkey} must be a bool, got {bval!r}")

    if allow_inferred_revenue:
        raise ValueError(
            "aep_qsts_wiring_guard: inferred revenue from unauthenticated AEP/QSTS "
            "is forbidden (#1078)"
        )
    if allow_synthetic_feeder_in_finance:
        raise ValueError(
            "aep_qsts_wiring_guard: synthetic feeder data cannot enter finance (#1078)"
        )
    if (
        not isinstance(finance_wiring_mode, str)
        or finance_wiring_mode not in WIRING_MODES
    ):
        raise ValueError(
            f"finance_wiring_mode must be one of {list(WIRING_MODES)}, got "
            f"{finance_wiring_mode!r}"
        )
    if before_after_oracle_sha256 is not None:
        if not isinstance(before_after_oracle_sha256, str) or not _SHA256_RE.match(
            before_after_oracle_sha256
        ):
            raise ValueError(
                "before_after_oracle_sha256 must be a 64-character lowercase hex "
                f"digest, got {before_after_oracle_sha256!r}"
            )
    if owner_signoff_id is not None and not isinstance(owner_signoff_id, str):
        raise ValueError("owner_signoff_id must be a string or None")
    clean_signoff = (
        owner_signoff_id.strip()
        if isinstance(owner_signoff_id, str) and owner_signoff_id.strip()
        else None
    )

    notice = _validate_notice(non_reliance_notice)
    refs = collect_aep_qsts_outcome_references(outcome_references)
    has_oracle = before_after_oracle_sha256 is not None and not _is_placeholder_digest(
        before_after_oracle_sha256
    )
    has_signoff = clean_signoff is not None

    bound: list[BoundEvidence] = []
    if (
        upstream_1075_accepted
        and upstream_1076_accepted
        and has_oracle
        and has_signoff
        and before_after_oracle_sha256 is not None
        and clean_signoff is not None
    ):
        for r in refs:
            if not r.authenticated:
                continue
            ev_decision = check_evidence_record(
                gate=GATE_ID,
                evidence_key=OUTCOME_EVIDENCE_KEY,
                path=r.path,
                sha256=r.sha256,
                claims={
                    "run_id": r.run_id,
                    "locator": r.locator,
                    "finance_wiring_mode": finance_wiring_mode,
                    "upstream_1075_accepted": 1,
                    "upstream_1076_accepted": 1,
                    "before_after_oracle_sha256": before_after_oracle_sha256,
                    "owner_signoff_id": clean_signoff,
                },
            )
            if ev_decision.evidence is not None:
                bound = [ev_decision.evidence]
                break

    has_auth_outcome = bool(bound)

    questions = build_owner_wiring_questions(
        upstream_1075_accepted=upstream_1075_accepted,
        upstream_1076_accepted=upstream_1076_accepted,
        has_authenticated_outcome=has_auth_outcome,
        has_oracle=has_oracle,
        has_owner_signoff=has_signoff,
        owner_role=owner_role,
    )

    if fail_closed and questions:
        q_ids = ", ".join(q.decision_id for q in questions)
        raise AepQstsWiringGateError(
            f"AEP/QSTS finance-wiring gate blocked / refused (#2679, bankable=False, "
            f"HOLD_UNION={list(HOLD_UNION)}): missing or unverified prerequisite(s); "
            f"owner question(s): [{q_ids}]"
        )

    finance_wired = (
        finance_wiring_mode == "wired_with_owner_signoff"
        and not questions
        and has_auth_outcome
    )
    status: Literal["HELD_UNAUTHENTICATED", "EVIDENCE_ADMITTED_HOLD_ACTIVE"] = (
        "HELD_UNAUTHENTICATED" if questions else "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    )
    return AepQstsWiringDecision(
        enabled=True,
        status=status,
        bankable=False,
        finance_wiring_mode=finance_wiring_mode,
        finance_wired=finance_wired,
        upstream_1075_accepted=upstream_1075_accepted,
        upstream_1076_accepted=upstream_1076_accepted,
        before_after_oracle_sha256=before_after_oracle_sha256,
        owner_signoff_id=clean_signoff,
        outcome_references=refs,
        owner_questions=questions,
        hold_union=HOLD_UNION,
        non_reliance_notice=notice,
        bound_evidence=tuple(bound),
    )


def evaluate_aep_qsts_wiring_guard(
    config: Mapping[str, Any] | None,
) -> AepQstsWiringDecision | None:
    """Default-off config entry point for ``aep_qsts_wiring_guard``."""
    if config is None:
        return None
    if not isinstance(config, Mapping):
        raise ValueError("config must be a mapping or None")

    block = config.get("aep_qsts_wiring_guard")
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError("aep_qsts_wiring_guard must be a mapping")

    unknown = sorted(str(k) for k in block if str(k) not in _GUARD_KEYS)
    if unknown:
        raise ValueError(f"aep_qsts_wiring_guard has unsupported keys {unknown}")

    enabled = block.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError(
            f"aep_qsts_wiring_guard.enabled must be a bool, got {enabled!r}"
        )
    if not enabled:
        return None

    for bkey in (
        "upstream_1075_accepted",
        "upstream_1076_accepted",
        "fail_closed",
        "allow_inferred_revenue",
        "allow_synthetic_feeder_in_finance",
    ):
        if bkey in block and type(block[bkey]) is not bool:
            raise ValueError(
                f"aep_qsts_wiring_guard.{bkey} must be a bool, got {block[bkey]!r}"
            )

    notice = block.get("non_reliance_notice", DEFAULT_NON_RELIANCE_NOTICE)
    owner_role = block.get("owner_role", DEFAULT_OWNER_ROLE)
    if not isinstance(notice, str):
        raise ValueError("aep_qsts_wiring_guard.non_reliance_notice must be a string")
    if not isinstance(owner_role, str):
        raise ValueError("aep_qsts_wiring_guard.owner_role must be a string")

    return evaluate_aep_qsts_wiring_gate(
        finance_wiring_mode=block.get("finance_wiring_mode", "off"),
        upstream_1075_accepted=block.get("upstream_1075_accepted", False),
        upstream_1076_accepted=block.get("upstream_1076_accepted", False),
        outcome_references=block.get("outcome_references", ()),
        before_after_oracle_sha256=block.get("before_after_oracle_sha256"),
        owner_signoff_id=block.get("owner_signoff_id"),
        fail_closed=block.get("fail_closed", True),
        allow_inferred_revenue=block.get("allow_inferred_revenue", False),
        allow_synthetic_feeder_in_finance=block.get(
            "allow_synthetic_feeder_in_finance", False
        ),
        non_reliance_notice=notice,
        owner_role=owner_role,
    )


__all__ = [
    "AepQstsOutcomeReference",
    "AepQstsWiringDecision",
    "AepQstsWiringGateError",
    "DEFAULT_NON_RELIANCE_NOTICE",
    "DEFAULT_OWNER_ROLE",
    "GATE_ID",
    "OUTCOME_EVIDENCE_KEY",
    "OwnerWiringQuestion",
    "WIRING_MODES",
    "build_owner_wiring_questions",
    "collect_aep_qsts_outcome_references",
    "evaluate_aep_qsts_wiring_gate",
    "evaluate_aep_qsts_wiring_guard",
]
