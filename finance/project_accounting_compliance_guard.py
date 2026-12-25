"""Default-off, fail-closed runtime ACC-01..ACC-12 Q&A & compliance guard (#2052).

Keeps jurisdiction-bound and external accounting determinations default-off behind
a fail-closed runtime Q&A and evidence-submission guard:

1. Validates candidate source-evidence references (``determination_id``,
   ``jurisdiction``, ``entity_id``, ``path``, ``locator``, ``sha256``,
   ``authenticated``).
2. Refuses pooled debt/tax, blended tariffs, or inferred statutory consolidation.
3. Emits structured owner questions compatible with
   :class:`analytics.feasibility_report_contract.assessment_scope.IntendedDecision`.
4. Enforces ``bankable=False`` and the active ``HOLD_UNION`` non-reliance notice via
   :func:`analytics.run_identity.check_no_hold_withdrawal` until authenticated runtime
   evidence is submitted (and never lifts ``F-5`` / ``#1110`` / ``v15.6.1``).

A declared ``authenticated`` flag or list never admits a determination by itself (#2679).
The named file must exist outside the repository and match its SHA-256, and the
determination then still waits for a recorded review. No such review can be recorded yet,
so ``authenticated_determinations`` is always empty and a fail-closed gate always blocks.

Default-off: when ``project_accounting_compliance_guard`` is absent or
``enabled: false``, :func:`evaluate_project_accounting_compliance_guard` returns
``None`` and alters no model output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from analytics.evidence_document import EvidenceDocumentError, verify_file
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

ACC_DETERMINATION_IDS: tuple[str, ...] = tuple(f"ACC-{i:02d}" for i in range(1, 13))

ACC_DETERMINATION_SUBJECTS: Mapping[str, str] = {
    "ACC-01": "Accounting depreciation kept separate from tax depreciation and allowances",
    "ACC-02": "Cost lines recognised as assets or excluded, with unrecovered VAT and levies",
    "ACC-03": "Current and deferred tax, tax holiday or relief ruling, and withholding tax",
    "ACC-04": "Eligible borrowing cost and IDC, debt amortised cost and upfront fees",
    "ACC-05": "Component useful lives, residual values and available-for-use dates",
    "ACC-06": "Replacement, augmentation, major maintenance and derecognition",
    "ACC-07": "Functional and presentation currency and transaction-date FX",
    "ACC-08": "Restoration and decommissioning obligations and their reserve",
    "ACC-09": "Shared infrastructure rights, joint arrangements and intercompany fees",
    "ACC-10": "Sales and costs before the commercial operation date",
    "ACC-11": "Impairment test and disclosures",
    "ACC-12": "Applicable standards, revenue and lease class, entity boundary and audit",
}

REPO_ROOT: Path = Path(__file__).resolve().parents[1]

DEFAULT_OWNER_ROLE = "Owner / Statutory Accounting Authority (ak)"

DEFAULT_NON_RELIANCE_NOTICE = (
    "Non-reliance notice: ACC-01..ACC-12 jurisdiction-bound accounting outputs remain "
    "non-bankable (bankable=False) under active HOLD_UNION (F-5, #1110, v15.6.1) until "
    "authenticated external accounting determinations are admitted."
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REF_KEYS = frozenset(
    {
        "determination_id",
        "jurisdiction",
        "entity_id",
        "path",
        "locator",
        "sha256",
        "authenticated",
    }
)
_GUARD_KEYS = frozenset(
    {
        "enabled",
        "required_determinations",
        "candidate_references",
        "authenticated_determinations",
        "fail_closed",
        "allow_pooled_debt_or_tax",
        "allow_blended_tariff",
        "allow_inferred_statutory_consolidation",
        "non_reliance_notice",
        "owner_role",
    }
)


class AccountingComplianceGateError(ValueError):
    """Raised when the fail-closed ACC-01..ACC-12 compliance guard blocks execution."""


@dataclass(frozen=True, slots=True)
class AccountingEvidenceReference:
    """Candidate source-evidence pointer for an ``ACC-01..ACC-12`` determination."""

    determination_id: str
    jurisdiction: str
    entity_id: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False

    def __post_init__(self) -> None:
        if self.determination_id not in ACC_DETERMINATION_IDS:
            raise ValueError(
                f"unknown determination_id {self.determination_id!r}; expected one "
                f"of {list(ACC_DETERMINATION_IDS)}"
            )
        for field_name, val in (
            ("jurisdiction", self.jurisdiction),
            ("entity_id", self.entity_id),
            ("path", self.path),
            ("locator", self.locator),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(
                    f"{self.determination_id}: {field_name} must be a non-empty string"
                )
        if not isinstance(self.sha256, str) or not _SHA256_RE.match(self.sha256):
            raise ValueError(
                f"{self.determination_id}: sha256 must be a 64-character lowercase "
                f"hex digest, got {self.sha256!r}"
            )
        if type(self.authenticated) is not bool:
            raise ValueError(
                f"{self.determination_id}: authenticated must be a bool, got "
                f"{self.authenticated!r}"
            )


@dataclass(frozen=True, slots=True)
class OwnerAccountingQuestion:
    """Structured owner decision question (``IntendedDecision``-compatible)."""

    decision_id: str
    determination_id: str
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
class AccountingComplianceDecision:
    """Fail-closed runtime decision from the ACC-01..ACC-12 compliance guard."""

    enabled: bool
    status: Literal["HELD_UNAUTHENTICATED", "HELD_PENDING_EVIDENCE_REVIEW"]
    bankable: bool
    required_determinations: tuple[str, ...]
    authenticated_determinations: tuple[str, ...]
    missing_determinations: tuple[str, ...]
    file_matched_determinations: tuple[str, ...]
    candidate_references: tuple[AccountingEvidenceReference, ...]
    owner_questions: tuple[OwnerAccountingQuestion, ...]
    hold_union: tuple[str, ...]
    non_reliance_notice: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize decision metadata for runtime payloads and reports."""
        return {
            "enabled": self.enabled,
            "status": self.status,
            "bankable": self.bankable,
            "required_determinations": list(self.required_determinations),
            "authenticated_determinations": list(self.authenticated_determinations),
            "missing_determinations": list(self.missing_determinations),
            "file_matched_determinations": list(self.file_matched_determinations),
            "candidate_references": [
                {
                    "determination_id": r.determination_id,
                    "jurisdiction": r.jurisdiction,
                    "entity_id": r.entity_id,
                    "path": r.path,
                    "locator": r.locator,
                    "sha256": r.sha256,
                    "authenticated": r.authenticated,
                }
                for r in self.candidate_references
            ],
            "owner_questions": [
                {
                    **q.to_intended_decision_dict(),
                    "determination_id": q.determination_id,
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
    check_no_hold_withdrawal(notice, "project_accounting_compliance_guard")
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise ValueError(
            "project_accounting_compliance_guard: non_reliance_notice lacks HOLD_UNION "
            f"token(s): {', '.join(missing_tokens)}"
        )
    return notice


def _normalize_determinations(raw: Sequence[str] | None) -> tuple[str, ...]:
    if raw is None:
        return ACC_DETERMINATION_IDS
    if isinstance(raw, (str, bytes)):
        raise ValueError(
            "required_determinations must be a sequence of IDs, not a string"
        )
    seen: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in ACC_DETERMINATION_IDS:
            raise ValueError(
                f"unknown determination_id {item!r}; expected one of "
                f"{list(ACC_DETERMINATION_IDS)}"
            )
        if item not in seen:
            seen.append(item)
    if not seen:
        raise ValueError("required_determinations must not be empty")
    return tuple(seen)


def collect_accounting_evidence_references(
    raw_references: Sequence[Mapping[str, Any] | AccountingEvidenceReference],
) -> tuple[AccountingEvidenceReference, ...]:
    """Validate and deduplicate candidate ``ACC-01..ACC-12`` evidence references."""
    if isinstance(raw_references, (str, bytes)):
        raise ValueError("candidate_references must be a sequence, not a string")
    collected: list[AccountingEvidenceReference] = []
    seen_sha_by_key: dict[tuple[str, str, str, str, str], str] = {}
    seen_exact: set[tuple[str, str, str, str, str, str, bool]] = set()

    for idx, item in enumerate(raw_references):
        if isinstance(item, AccountingEvidenceReference):
            ref = item
        elif isinstance(item, Mapping):
            unknown = sorted(str(k) for k in item if str(k) not in _REF_KEYS)
            if unknown:
                raise ValueError(
                    f"candidate_references[{idx}] has unsupported keys {unknown}"
                )
            det_id = item.get("determination_id")
            jurisdiction = item.get("jurisdiction")
            entity_id = item.get("entity_id")
            path = item.get("path")
            locator = item.get("locator")
            sha256 = item.get("sha256")
            authenticated = item.get("authenticated", False)
            for fname, val in (
                ("determination_id", det_id),
                ("jurisdiction", jurisdiction),
                ("entity_id", entity_id),
                ("path", path),
                ("locator", locator),
                ("sha256", sha256),
            ):
                if not isinstance(val, str):
                    raise ValueError(
                        f"candidate_references[{idx}].{fname} must be a string"
                    )
            if type(authenticated) is not bool:
                raise ValueError(
                    f"candidate_references[{idx}].authenticated must be a bool"
                )
            assert isinstance(det_id, str)
            assert isinstance(jurisdiction, str)
            assert isinstance(entity_id, str)
            assert isinstance(path, str)
            assert isinstance(locator, str)
            assert isinstance(sha256, str)
            ref = AccountingEvidenceReference(
                determination_id=det_id,
                jurisdiction=jurisdiction.strip(),
                entity_id=entity_id.strip(),
                path=path.strip(),
                locator=locator.strip(),
                sha256=sha256,
                authenticated=authenticated,
            )
        else:
            raise ValueError(
                f"candidate_references[{idx}] must be a mapping or "
                "AccountingEvidenceReference"
            )

        loc_key = (
            ref.determination_id,
            ref.jurisdiction,
            ref.entity_id,
            ref.path,
            ref.locator,
        )
        prev_sha = seen_sha_by_key.get(loc_key)
        if prev_sha is not None and prev_sha != ref.sha256:
            raise ValueError(
                f"conflicting sha256 digests for {loc_key!r}: {prev_sha} vs {ref.sha256}"
            )
        seen_sha_by_key[loc_key] = ref.sha256

        exact_key = (
            ref.determination_id,
            ref.jurisdiction,
            ref.entity_id,
            ref.path,
            ref.locator,
            ref.sha256,
            ref.authenticated,
        )
        if exact_key not in seen_exact:
            seen_exact.add(exact_key)
            collected.append(ref)

    return tuple(collected)


def build_owner_accounting_questions(
    *,
    missing_determinations: Sequence[str],
    candidate_references: Sequence[AccountingEvidenceReference],
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> tuple[OwnerAccountingQuestion, ...]:
    """Emit structured ``IntendedDecision``-compatible questions for unauthenticated items."""
    if not isinstance(owner_role, str) or not owner_role.strip():
        raise ValueError("owner_role must be a non-empty string")
    questions: list[OwnerAccountingQuestion] = []
    for det_id in missing_determinations:
        if det_id not in ACC_DETERMINATION_IDS:
            raise ValueError(
                f"unknown determination_id {det_id!r}; expected one of "
                f"{list(ACC_DETERMINATION_IDS)}"
            )
        subject = ACC_DETERMINATION_SUBJECTS[det_id]
        refs = [r for r in candidate_references if r.determination_id == det_id]
        paths = tuple(r.path for r in refs)
        if refs:
            ref_summary = "; ".join(
                f"{r.entity_id}/{r.jurisdiction}:{r.path}@{r.locator} "
                f"(sha256={r.sha256[:12]}...)"
                for r in refs
            )
            question = (
                f"Confirm and admit authenticated jurisdiction-bound evidence for "
                f"{det_id} ({subject}); candidate reference(s): {ref_summary}."
            )
        else:
            question = (
                f"Provide and admit authenticated jurisdiction-bound evidence "
                f"(jurisdiction, entity_id, path, locator, sha256) for {det_id} "
                f"({subject}); no candidate reference submitted."
            )
        questions.append(
            OwnerAccountingQuestion(
                decision_id=f"{det_id}-EVIDENCE",
                determination_id=det_id,
                issue_ref="#2052",
                decision_question=question,
                decision_owner_role=owner_role.strip(),
                candidate_paths=paths,
            )
        )
    return tuple(questions)


def _files_match(refs: Sequence[AccountingEvidenceReference]) -> bool:
    """Whether every named file exists, outside the repository, with these bytes."""
    try:
        for ref in refs:
            verify_file(
                ref.determination_id, Path(ref.path), ref.sha256, repo_root=REPO_ROOT
            )
    except EvidenceDocumentError:
        return False
    return bool(refs)


def evaluate_accounting_compliance_gate(
    *,
    candidate_references: Sequence[
        Mapping[str, Any] | AccountingEvidenceReference
    ] = (),
    authenticated_determinations: Sequence[str] = (),
    required_determinations: Sequence[str] | None = None,
    fail_closed: bool = True,
    allow_pooled_debt_or_tax: bool = False,
    allow_blended_tariff: bool = False,
    allow_inferred_statutory_consolidation: bool = False,
    non_reliance_notice: str = DEFAULT_NON_RELIANCE_NOTICE,
    owner_role: str = DEFAULT_OWNER_ROLE,
) -> AccountingComplianceDecision:
    """Evaluate the runtime ``ACC-01..ACC-12`` compliance and Q&A gate."""
    if allow_pooled_debt_or_tax:
        raise ValueError(
            "project_accounting_compliance_guard: pooled debt/tax is forbidden (#2052)"
        )
    if allow_blended_tariff:
        raise ValueError(
            "project_accounting_compliance_guard: blended tariff is forbidden (#2052)"
        )
    if allow_inferred_statutory_consolidation:
        raise ValueError(
            "project_accounting_compliance_guard: inferred statutory consolidation "
            "is forbidden (#2052)"
        )

    notice = _validate_notice(non_reliance_notice)
    required = _normalize_determinations(required_determinations)
    refs = collect_accounting_evidence_references(candidate_references)

    if isinstance(authenticated_determinations, (str, bytes)):
        raise ValueError(
            "authenticated_determinations must be a sequence, not a string"
        )
    declared_auth: set[str] = set()
    for det in authenticated_determinations:
        if not isinstance(det, str) or det not in ACC_DETERMINATION_IDS:
            raise ValueError(
                f"unknown authenticated determination {det!r}; expected one of "
                f"{list(ACC_DETERMINATION_IDS)}"
            )
        declared_auth.add(det)

    # Declarations only choose which files to check. A matching file awaits its review.
    file_matched = tuple(
        d
        for d in required
        if d in declared_auth
        and _files_match(
            [r for r in refs if r.determination_id == d and r.authenticated]
        )
    )
    missing = required
    questions = build_owner_accounting_questions(
        missing_determinations=missing,
        candidate_references=refs,
        owner_role=owner_role,
    )

    if fail_closed and missing:
        q_ids = ", ".join(q.decision_id for q in questions)
        raise AccountingComplianceGateError(
            f"ACC-01..ACC-12 compliance gate blocked (bankable=False, "
            f"HOLD_UNION={list(HOLD_UNION)}): unauthenticated determination(s) "
            f"{list(missing)}; owner question(s): [{q_ids}]"
        )

    status: Literal["HELD_UNAUTHENTICATED", "HELD_PENDING_EVIDENCE_REVIEW"] = (
        "HELD_PENDING_EVIDENCE_REVIEW"
        if file_matched == required
        else "HELD_UNAUTHENTICATED"
    )
    return AccountingComplianceDecision(
        enabled=True,
        status=status,
        bankable=False,
        required_determinations=required,
        authenticated_determinations=(),
        missing_determinations=missing,
        file_matched_determinations=file_matched,
        candidate_references=refs,
        owner_questions=questions,
        hold_union=HOLD_UNION,
        non_reliance_notice=notice,
    )


def evaluate_project_accounting_compliance_guard(
    config: Mapping[str, Any] | None,
) -> AccountingComplianceDecision | None:
    """Default-off config entry point for ``project_accounting_compliance_guard``."""
    if config is None:
        return None
    if not isinstance(config, Mapping):
        raise ValueError("config must be a mapping or None")

    block = config.get("project_accounting_compliance_guard")
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise ValueError("project_accounting_compliance_guard must be a mapping")

    unknown = sorted(str(k) for k in block if str(k) not in _GUARD_KEYS)
    if unknown:
        raise ValueError(
            f"project_accounting_compliance_guard has unsupported keys {unknown}"
        )

    enabled = block.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError(
            "project_accounting_compliance_guard.enabled must be a bool, got "
            f"{enabled!r}"
        )
    if not enabled:
        return None

    for bkey in (
        "fail_closed",
        "allow_pooled_debt_or_tax",
        "allow_blended_tariff",
        "allow_inferred_statutory_consolidation",
    ):
        if bkey in block and type(block[bkey]) is not bool:
            raise ValueError(
                f"project_accounting_compliance_guard.{bkey} must be a bool, got "
                f"{block[bkey]!r}"
            )

    notice = block.get("non_reliance_notice", DEFAULT_NON_RELIANCE_NOTICE)
    owner_role = block.get("owner_role", DEFAULT_OWNER_ROLE)
    if not isinstance(notice, str):
        raise ValueError(
            "project_accounting_compliance_guard.non_reliance_notice must be a string"
        )
    if not isinstance(owner_role, str):
        raise ValueError(
            "project_accounting_compliance_guard.owner_role must be a string"
        )

    return evaluate_accounting_compliance_gate(
        candidate_references=block.get("candidate_references", ()),
        authenticated_determinations=block.get("authenticated_determinations", ()),
        required_determinations=block.get("required_determinations"),
        fail_closed=block.get("fail_closed", True),
        allow_pooled_debt_or_tax=block.get("allow_pooled_debt_or_tax", False),
        allow_blended_tariff=block.get("allow_blended_tariff", False),
        allow_inferred_statutory_consolidation=block.get(
            "allow_inferred_statutory_consolidation", False
        ),
        non_reliance_notice=notice,
        owner_role=owner_role,
    )


__all__ = [
    "ACC_DETERMINATION_IDS",
    "ACC_DETERMINATION_SUBJECTS",
    "AccountingComplianceDecision",
    "AccountingComplianceGateError",
    "AccountingEvidenceReference",
    "DEFAULT_NON_RELIANCE_NOTICE",
    "DEFAULT_OWNER_ROLE",
    "OwnerAccountingQuestion",
    "build_owner_accounting_questions",
    "collect_accounting_evidence_references",
    "evaluate_accounting_compliance_gate",
    "evaluate_project_accounting_compliance_guard",
]
