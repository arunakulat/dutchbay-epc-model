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

Disabled by default (``enabled=False``). When enabled, ``bankable`` and
``bankable_cost_certified`` remain ``False`` until every required category has
an authenticated, owner-approved runtime evidence submission, optional
``WbsLifecycleCostReceipt`` binding is valid, and no active HOLD is withdrawn.
Preserves ``HOLD-79-80``, ``HOLD-1110``, ``F-5``, and ``TEST-02``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal
from finance.wbs_lifecycle_cost_verify import WbsLifecycleCostReceipt

WbsCostCategory = Literal[
    "capex",
    "opex_annual",
    "replacement",
    "decommissioning",
]

_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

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
        "Preserves F-5, #1110, v15.6.1, HOLD-79-80, and TEST-02 NOT_READY."
    )

    def __post_init__(self) -> None:
        if not self.evidence_id.strip():
            raise ValueError("evidence_id must be a non-empty string")
        if not self.vendor_or_source.strip():
            raise ValueError("vendor_or_source must be a non-empty string")
        if not self.path.strip() or not self.locator.strip():
            raise ValueError("path and locator must be non-empty strings")
        if _HEX64_RE.fullmatch(self.sha256) is None:
            raise ValueError("sha256 must be a 64-char lowercase hex digest")
        if not self.hold_notice.strip():
            raise ValueError("hold_notice must be a non-empty string")
        check_no_hold_withdrawal(
            self.hold_notice, f"wbs_lifecycle_evidence.{self.category}"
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


def evaluate_wbs_lifecycle_evidence(
    submissions: Sequence[WbsLifecycleEvidenceSubmission] = (),
    *,
    receipt: WbsLifecycleCostReceipt | None = None,
    enabled: bool = False,
) -> WbsLifecycleEvidenceAssessment:
    """Evaluate runtime ANN-C.COST.01-15 WBS lifecycle evidence (default-off).

    Args:
        submissions: Runtime evidence submissions keyed by ``category``.
        receipt: Optional ``WbsLifecycleCostReceipt`` binding the assessment
            to a verified WBS ledger's ``price_basis_id`` and ``ledger_sha256``.
        enabled: Explicit opt-in switch (default ``False``). When ``False``,
            returns a non-bankable default-off assessment without prompting.

    Returns:
        ``WbsLifecycleEvidenceAssessment`` with ``bankable=False`` and
        ``bankable_cost_certified=False`` unless ``enabled=True`` and all four
        categories have authenticated, owner-approved runtime evidence.

    Raises:
        ValueError: On invalid ``receipt``, duplicate submission categories,
            or HOLD withdrawal attempts.
    """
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
        )

    by_category: dict[WbsCostCategory, WbsLifecycleEvidenceSubmission] = {}
    for submission in submissions:
        if submission.category in by_category:
            raise ValueError(
                f"Duplicate evidence submission category: {submission.category}"
            )
        by_category[submission.category] = submission

    verified: list[WbsCostCategory] = []
    missing: list[WbsCostCategory] = []
    questions: list[WbsLifecycleOwnerQuestion] = []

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
        verified.append(category)

    all_verified = len(verified) == len(REQUIRED_WBS_COST_CATEGORIES)
    return WbsLifecycleEvidenceAssessment(
        enabled=True,
        price_basis_id=price_basis_id,
        ledger_sha256=ledger_sha256,
        bankable=all_verified,
        bankable_cost_certified=all_verified,
        independent_r3_approved=False,
        verified_categories=tuple(verified),
        missing_categories=tuple(missing),
        owner_questions=tuple(questions),
        holds_preserved=HOLD_UNION,
    )
