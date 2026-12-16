"""Default-off runtime BESS contract-profile Q&A and evidence-submission guard (#2062).

Enforces fail-closed runtime evidence collection and owner approval for the four
open contractual-resolution gates on the CEB 2025 / NSO 2026 BESS profiles:

1. ``ceb_cap_interaction`` (Q-BESS-01): whether monthly availability LD sits
   inside or outside the monthly LD cap.
2. ``first_year_storage_basis`` (Q-BESS-02): Year 0 / first-year contracted
   storage basis.
3. ``annual_reconciliation_details`` (Q-BESS-03): annual availability
   denominator, partial-year, and refund mechanics.
4. ``grte_source_precedence`` (Q-BESS-04): NSO Volume I 85% monthly RTE vs.
   ESA FEC-band GRTE precedence.

Disabled by default (``enabled=False``). When enabled, ``bankable`` and
``settlement_qualified`` remain ``False`` until every required category has an
authenticated, owner-approved runtime evidence submission and no active HOLD is
withdrawn. Preserves ``HOLD-79-80``, ``HOLD-1110``, ``F-5``, and ``TEST-02``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal
from finance.bess_contract_profiles import (
    BessContractProfile,
    load_bess_contract_profile,
)

BessEvidenceCategory = Literal[
    "ceb_cap_interaction",
    "first_year_storage_basis",
    "annual_reconciliation_details",
    "grte_source_precedence",
]

_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

_CATEGORY_SPECS: Final[tuple[tuple[BessEvidenceCategory, str, str], ...]] = (
    (
        "ceb_cap_interaction",
        "Q-BESS-01",
        "Provide signed CEB addendum/clarification resolving whether monthly "
        "availability liquidated damages sit inside or outside the monthly LD cap.",
    ),
    (
        "first_year_storage_basis",
        "Q-BESS-02",
        "Provide executed contract evidence resolving Year 0 / first-year "
        "contracted storage capacity basis.",
    ),
    (
        "annual_reconciliation_details",
        "Q-BESS-03",
        "Provide executed contract/ESA schedule resolving the annual "
        "availability denominator, partial-year proration, and refund rules.",
    ),
    (
        "grte_source_precedence",
        "Q-BESS-04",
        "Provide authoritative procurement/ESA ruling resolving NSO Volume I "
        "85% monthly RTE vs. ESA FEC-band GRTE precedence.",
    ),
)

REQUIRED_BESS_EVIDENCE_CATEGORIES: Final[tuple[BessEvidenceCategory, ...]] = tuple(
    cat for cat, _, _ in _CATEGORY_SPECS
)


@dataclass(frozen=True, slots=True)
class BessContractEvidenceSubmission:
    """Runtime evidence submission for one unresolved BESS contractual gate."""

    category: BessEvidenceCategory
    resolution_summary: str
    authority_source: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False
    owner_approved: bool = False
    hold_notice: str = (
        "Preserves F-5, #1110, v15.6.1, HOLD-79-80, and TEST-02 NOT_READY."
    )

    def __post_init__(self) -> None:
        if not self.resolution_summary.strip():
            raise ValueError("resolution_summary must be a non-empty string")
        if not self.authority_source.strip():
            raise ValueError("authority_source must be a non-empty string")
        if not self.path.strip() or not self.locator.strip():
            raise ValueError("path and locator must be non-empty strings")
        if _HEX64_RE.fullmatch(self.sha256) is None:
            raise ValueError("sha256 must be a 64-char lowercase hex digest")
        if not self.hold_notice.strip():
            raise ValueError("hold_notice must be a non-empty string")
        check_no_hold_withdrawal(
            self.hold_notice, f"bess_contract_evidence.{self.category}"
        )


@dataclass(frozen=True, slots=True)
class BessContractOwnerQuestion:
    """Structured owner Q&A prompt for a missing or unverified BESS gate."""

    question_id: str
    category: BessEvidenceCategory
    profile_id: str
    prompt: str
    blocking_reason: str


@dataclass(frozen=True, slots=True)
class BessContractEvidenceAssessment:
    """Immutable assessment returned by the BESS contract evidence guard."""

    enabled: bool
    profile_id: str
    tender_number: str
    bankable: bool
    settlement_qualified: bool
    independent_r3_approved: bool
    verified_categories: tuple[BessEvidenceCategory, ...]
    missing_categories: tuple[BessEvidenceCategory, ...]
    owner_questions: tuple[BessContractOwnerQuestion, ...]
    holds_preserved: tuple[str, ...] = HOLD_UNION


def evaluate_bess_contract_evidence(
    profile: BessContractProfile | None = None,
    submissions: Sequence[BessContractEvidenceSubmission] = (),
    *,
    enabled: bool = False,
    profile_id: Literal["ceb_2025_addendum2", "nso_2026_250mw"] = "ceb_2025_addendum2",
) -> BessContractEvidenceAssessment:
    """Evaluate runtime BESS contractual evidence submissions (default-off).

    Args:
        profile: Optional pre-loaded ``BessContractProfile``. When ``None``,
            loads ``profile_id`` via ``load_bess_contract_profile``.
        submissions: Runtime evidence submissions keyed by ``category``.
        enabled: Explicit opt-in switch (default ``False``). When ``False``,
            returns a non-bankable default-off assessment without prompting.
        profile_id: Profile identifier to load when ``profile`` is ``None``.

    Returns:
        ``BessContractEvidenceAssessment`` with ``bankable=False`` and
        ``settlement_qualified=False`` unless ``enabled=True`` and all four
        categories have authenticated, owner-approved submissions.

    Raises:
        ValueError: On duplicate submission categories or HOLD withdrawal attempts.
    """
    resolved_profile = (
        profile if profile is not None else load_bess_contract_profile(profile_id)
    )
    if not isinstance(resolved_profile, BessContractProfile):
        raise ValueError("profile must be a BessContractProfile instance")

    if not enabled:
        return BessContractEvidenceAssessment(
            enabled=False,
            profile_id=resolved_profile.profile_id,
            tender_number=resolved_profile.tender_number,
            bankable=False,
            settlement_qualified=False,
            independent_r3_approved=False,
            verified_categories=(),
            missing_categories=REQUIRED_BESS_EVIDENCE_CATEGORIES,
            owner_questions=(),
            holds_preserved=HOLD_UNION,
        )

    by_category: dict[BessEvidenceCategory, BessContractEvidenceSubmission] = {}
    for submission in submissions:
        if submission.category in by_category:
            raise ValueError(
                f"Duplicate evidence submission category: {submission.category}"
            )
        by_category[submission.category] = submission

    verified: list[BessEvidenceCategory] = []
    missing: list[BessEvidenceCategory] = []
    questions: list[BessContractOwnerQuestion] = []

    for category, qid, prompt in _CATEGORY_SPECS:
        sub = by_category.get(category)
        if sub is None:
            missing.append(category)
            questions.append(
                BessContractOwnerQuestion(
                    question_id=qid,
                    category=category,
                    profile_id=resolved_profile.profile_id,
                    prompt=prompt,
                    blocking_reason="missing_runtime_evidence",
                )
            )
            continue
        if not sub.authenticated:
            missing.append(category)
            questions.append(
                BessContractOwnerQuestion(
                    question_id=qid,
                    category=category,
                    profile_id=resolved_profile.profile_id,
                    prompt=prompt,
                    blocking_reason="unauthenticated_evidence",
                )
            )
            continue
        if not sub.owner_approved:
            missing.append(category)
            questions.append(
                BessContractOwnerQuestion(
                    question_id=qid,
                    category=category,
                    profile_id=resolved_profile.profile_id,
                    prompt=prompt,
                    blocking_reason="pending_owner_approval",
                )
            )
            continue
        verified.append(category)

    all_verified = len(verified) == len(REQUIRED_BESS_EVIDENCE_CATEGORIES)
    return BessContractEvidenceAssessment(
        enabled=True,
        profile_id=resolved_profile.profile_id,
        tender_number=resolved_profile.tender_number,
        bankable=all_verified,
        settlement_qualified=all_verified,
        independent_r3_approved=False,
        verified_categories=tuple(verified),
        missing_categories=tuple(missing),
        owner_questions=tuple(questions),
        holds_preserved=HOLD_UNION,
    )
