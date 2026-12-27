"""Default-off runtime ANN-C.COST.01-15 WBS & lifecycle-costing evidence guard (#2226).

Enforces fail-closed runtime evidence collection and owner approval across the
four bottom-up WBS & lifecycle-costing categories of ``ANN-C.COST.01-15``:

1. ``capex`` (Q-WBS-01): bottom-up EPC/equipment/civil/grid CAPEX vendor or
   BOQ evidence with price-vintage and currency binding.
2. ``opex_annual`` (Q-WBS-02): annual O&M, insurance, SPV, and land-lease
   contract evidence.
3. ``replacement`` (Q-WBS-03): scheduled BESS, inverter, and major-component
   lifecycle replacement evidence.
4. ``decommissioning`` (Q-WBS-04): end-of-life decommissioning and site
   restoration cost/reserve evidence.

Disabled by default (``enabled=False``). Caller-supplied booleans never certify
any category on their own (#2679): ``bankable_cost_certified`` remains ``False``
unless every required category is bound to a registered, hash-verified record in
``config/qualification/audit_evidence_admissions.yaml`` AND a verified
``WbsLifecycleCostReceipt`` with a non-placeholder ``ledger_sha256`` is bound,
while ``bankable`` remains permanently ``False`` under active ``HOLD_UNION``.
Preserves ``HOLD-79-80``, ``HOLD-1110``, and ``TEST-02``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.core.strict_validation import require_strict_bool
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal
from finance.wbs_lifecycle_cost_verify import WbsLifecycleCostReceipt

WbsCostCategory = Literal[
    "capex",
    "opex_annual",
    "replacement",
    "decommissioning",
]

GATE_ID: Final[str] = "#2226"
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()

_CATEGORY_SPECS: Final[tuple[tuple[WbsCostCategory, str, str], ...]] = (
    (
        "capex",
        "Q-WBS-01",
        "Provide authenticated vendor/EPC/BOQ evidence and price-vintage "
        "binding for bottom-up CAPEX line items.",
    ),
    (
        "opex_annual",
        "Q-WBS-02",
        "Provide authenticated annual O&M, insurance, SPV, and land-lease "
        "contract evidence for opex_annual line items.",
    ),
    (
        "replacement",
        "Q-WBS-03",
        "Provide authenticated lifecycle replacement schedule and pricing "
        "evidence for BESS/inverter replacement line items.",
    ),
    (
        "decommissioning",
        "Q-WBS-04",
        "Provide authenticated end-of-life decommissioning and site "
        "restoration cost/reserve evidence.",
    ),
)

REQUIRED_WBS_COST_CATEGORIES: Final[tuple[WbsCostCategory, ...]] = tuple(
    cat for cat, _, _ in _CATEGORY_SPECS
)


def _is_placeholder_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


@dataclass(frozen=True, slots=True)
class WbsLifecycleEvidenceSubmission:
    """Runtime evidence submission for one ANN-C.COST.01-15 cost category."""

    category: WbsCostCategory
    evidence_id: str
    vendor_or_source: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False
    owner_approved: bool = False
    hold_notice: str = (
        f"Preserves {', '.join(HOLD_UNION)}, HOLD-79-80, and TEST-02 NOT_READY."
    )

    def __post_init__(self) -> None:
        if (
            type(self.category) is not str
            or self.category not in REQUIRED_WBS_COST_CATEGORIES
        ):
            raise ValueError(f"Unsupported WBS cost category: {self.category!r}")
        if type(self.evidence_id) is not str or not self.evidence_id.strip():
            raise ValueError("evidence_id must be a non-empty string")
        if type(self.vendor_or_source) is not str or not self.vendor_or_source.strip():
            raise ValueError("vendor_or_source must be a non-empty string")
        if (
            type(self.path) is not str
            or type(self.locator) is not str
            or not self.path.strip()
            or not self.locator.strip()
        ):
            raise ValueError("path and locator must be non-empty strings")
        if type(self.sha256) is not str or _HEX64_RE.fullmatch(self.sha256) is None:
            raise ValueError("sha256 must be a 64-char lowercase hex digest")
        require_strict_bool(self.authenticated, name="authenticated")
        require_strict_bool(self.owner_approved, name="owner_approved")
        if type(self.hold_notice) is not str or not self.hold_notice.strip():
            raise ValueError("hold_notice must be a non-empty string")
        check_no_hold_withdrawal(
            self.hold_notice, f"wbs_lifecycle_evidence.{self.category}"
        )
        missing_tokens = [tok for tok in HOLD_UNION if tok not in self.hold_notice]
        if missing_tokens:
            raise ValueError(
                f"hold_notice missing active HOLD_UNION tokens: {', '.join(missing_tokens)}"
            )


@dataclass(frozen=True, slots=True)
class WbsLifecycleOwnerQuestion:
    """Structured owner Q&A prompt for a missing or unverified WBS category."""

    question_id: str
    category: WbsCostCategory
    prompt: str
    blocking_reason: str


@dataclass(frozen=True, slots=True)
class WbsLifecycleEvidenceAssessment:
    """Immutable assessment returned by the WBS lifecycle evidence guard."""

    enabled: bool
    price_basis_id: str | None
    ledger_sha256: str | None
    bankable: bool
    bankable_cost_certified: bool
    independent_r3_approved: bool
    verified_categories: tuple[WbsCostCategory, ...]
    missing_categories: tuple[WbsCostCategory, ...]
    owner_questions: tuple[WbsLifecycleOwnerQuestion, ...]
    holds_preserved: tuple[str, ...] = HOLD_UNION
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        require_strict_bool(self.enabled, name="enabled")
        require_strict_bool(self.bankable, name="bankable")
        require_strict_bool(
            self.bankable_cost_certified, name="bankable_cost_certified"
        )
        require_strict_bool(
            self.independent_r3_approved, name="independent_r3_approved"
        )
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.holds_preserved,
        )
        if lifted is None and self.independent_r3_approved is not False:
            lifted = "result_claims_independent_r3_approved"
        if lifted is not None:
            raise ValueError(f"WBS assessment lifts a HOLD or authority gate: {lifted}")

        if not self.enabled:
            if (
                self.bankable_cost_certified
                or self.verified_categories
                or self.bound_evidence
                or tuple(self.missing_categories) != REQUIRED_WBS_COST_CATEGORIES
            ):
                raise ValueError("disabled WBS assessment cannot verify categories")
            return

        verified_list = list(self.verified_categories)
        missing_list = list(self.missing_categories)
        if (
            len(set(verified_list)) != len(verified_list)
            or len(set(missing_list)) != len(missing_list)
            or set(verified_list) & set(missing_list)
            or set(verified_list) | set(missing_list)
            != set(REQUIRED_WBS_COST_CATEGORIES)
        ):
            raise ValueError(
                "assessment verified_categories and missing_categories do not partition required categories"
            )
        bound_keys = [f"wbs_{cat}" for cat in verified_list]
        if [item.evidence_key for item in self.bound_evidence] != bound_keys:
            raise ValueError(
                "assessment counts WBS lifecycle evidence that it does not carry"
            )
        if self.bound_evidence:
            facts: dict[str, str | int] = {}
            if self.price_basis_id is not None and self.ledger_sha256 is not None:
                facts["price_basis_id"] = self.price_basis_id
                facts["ledger_sha256"] = self.ledger_sha256
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=bound_keys,
                facts=facts,
            )
            if refusal is not None:
                raise ValueError(
                    f"assessment carries unbound WBS lifecycle evidence: {refusal}"
                )
        receipt_bound = (
            self.price_basis_id is not None
            and bool(self.price_basis_id.strip())
            and self.ledger_sha256 is not None
            and _HEX64_RE.fullmatch(self.ledger_sha256) is not None
            and not _is_placeholder_digest(self.ledger_sha256)
        )
        expected_certified = (
            len(verified_list) == len(REQUIRED_WBS_COST_CATEGORIES) and receipt_bound
        )
        if self.bankable_cost_certified and not expected_certified:
            raise ValueError(
                "bankable_cost_certified=True requires all 4 categories bound AND a valid non-placeholder WbsLifecycleCostReceipt"
            )


def evaluate_wbs_lifecycle_evidence(
    submissions: Sequence[WbsLifecycleEvidenceSubmission] = (),
    *,
    receipt: WbsLifecycleCostReceipt | None = None,
    enabled: bool = False,
) -> WbsLifecycleEvidenceAssessment:
    """Evaluate runtime ANN-C.COST.01-15 WBS lifecycle evidence (default-off)."""
    require_strict_bool(enabled, name="enabled")
    if receipt is not None and not isinstance(receipt, WbsLifecycleCostReceipt):
        raise ValueError("receipt must be a WbsLifecycleCostReceipt instance")

    price_basis_id = receipt.price_basis_id if receipt is not None else None
    ledger_sha256 = receipt.ledger_sha256 if receipt is not None else None

    if not enabled:
        return WbsLifecycleEvidenceAssessment(
            enabled=False,
            price_basis_id=price_basis_id,
            ledger_sha256=ledger_sha256,
            bankable=False,
            bankable_cost_certified=False,
            independent_r3_approved=False,
            verified_categories=(),
            missing_categories=REQUIRED_WBS_COST_CATEGORIES,
            owner_questions=(),
            holds_preserved=HOLD_UNION,
            bound_evidence=(),
        )

    by_category: dict[WbsCostCategory, WbsLifecycleEvidenceSubmission] = {}
    for submission in submissions:
        if not isinstance(submission, WbsLifecycleEvidenceSubmission):
            raise ValueError(
                "submissions entries must be WbsLifecycleEvidenceSubmission instances"
            )
        if submission.category in by_category:
            raise ValueError(
                f"Duplicate evidence submission category: {submission.category}"
            )
        by_category[submission.category] = submission

    receipt_valid = (
        receipt is not None
        and bool(receipt.price_basis_id.strip())
        and bool(_HEX64_RE.fullmatch(receipt.ledger_sha256))
        and not _is_placeholder_digest(receipt.ledger_sha256)
    )

    verified: list[WbsCostCategory] = []
    missing: list[WbsCostCategory] = []
    questions: list[WbsLifecycleOwnerQuestion] = []
    bound: list[BoundEvidence] = []

    for category, qid, prompt in _CATEGORY_SPECS:
        item = by_category.get(category)
        if item is None:
            missing.append(category)
            questions.append(
                WbsLifecycleOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason="missing_runtime_evidence",
                )
            )
            continue
        if not item.authenticated:
            missing.append(category)
            questions.append(
                WbsLifecycleOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason="unauthenticated_evidence",
                )
            )
            continue
        if not item.owner_approved:
            missing.append(category)
            questions.append(
                WbsLifecycleOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason="pending_owner_approval",
                )
            )
            continue

        claims: dict[str, str | int] = {
            "category": category,
            "evidence_id": item.evidence_id.strip(),
            "vendor_or_source": item.vendor_or_source.strip(),
            "locator": item.locator.strip(),
        }
        if receipt_valid and price_basis_id is not None and ledger_sha256 is not None:
            claims["price_basis_id"] = price_basis_id
            claims["ledger_sha256"] = ledger_sha256

        decision = check_evidence_record(
            gate=GATE_ID,
            evidence_key=f"wbs_{category}",
            path=item.path,
            sha256=item.sha256,
            claims=claims,
        )
        if decision.evidence is None:
            missing.append(category)
            questions.append(
                WbsLifecycleOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason=f"unverified_evidence_record:{decision.reason}",
                )
            )
            continue
        verified.append(category)
        bound.append(decision.evidence)

    all_verified = len(verified) == len(REQUIRED_WBS_COST_CATEGORIES) and receipt_valid
    return WbsLifecycleEvidenceAssessment(
        enabled=True,
        price_basis_id=price_basis_id,
        ledger_sha256=ledger_sha256,
        bankable=False,
        bankable_cost_certified=all_verified,
        independent_r3_approved=False,
        verified_categories=tuple(verified),
        missing_categories=tuple(missing),
        owner_questions=tuple(questions),
        holds_preserved=HOLD_UNION,
        bound_evidence=tuple(bound),
    )
