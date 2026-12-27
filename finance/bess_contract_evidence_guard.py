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

Disabled by default (``enabled=False``). Caller-supplied booleans never satisfy
any category on their own (#2679): ``settlement_qualified`` remains ``False``
unless every required category is bound to a registered, hash-verified record in
``config/qualification/audit_evidence_admissions.yaml``, and ``bankable``
remains permanently ``False`` while ``HOLD_UNION`` is active. Preserves
``HOLD-79-80``, ``HOLD-1110``, and ``TEST-02``.
"""

from __future__ import annotations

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

GATE_ID: Final[str] = "#2062"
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
        f"Preserves {', '.join(HOLD_UNION)}, HOLD-79-80, and TEST-02 NOT_READY."
    )

    def __post_init__(self) -> None:
        if (
            type(self.category) is not str
            or self.category not in REQUIRED_BESS_EVIDENCE_CATEGORIES
        ):
            raise ValueError(f"Unsupported BESS evidence category: {self.category!r}")
        if (
            type(self.resolution_summary) is not str
            or not self.resolution_summary.strip()
        ):
            raise ValueError("resolution_summary must be a non-empty string")
        if type(self.authority_source) is not str or not self.authority_source.strip():
            raise ValueError("authority_source must be a non-empty string")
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
            self.hold_notice, f"bess_contract_evidence.{self.category}"
        )
        missing_tokens = [tok for tok in HOLD_UNION if tok not in self.hold_notice]
        if missing_tokens:
            raise ValueError(
                f"hold_notice missing active HOLD_UNION tokens: {', '.join(missing_tokens)}"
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
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        require_strict_bool(self.enabled, name="enabled")
        require_strict_bool(self.bankable, name="bankable")
        require_strict_bool(self.settlement_qualified, name="settlement_qualified")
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
            raise ValueError(f"assessment lifts a HOLD or authority gate: {lifted}")

        if not self.enabled:
            if (
                self.settlement_qualified
                or self.verified_categories
                or self.bound_evidence
                or tuple(self.missing_categories) != REQUIRED_BESS_EVIDENCE_CATEGORIES
            ):
                raise ValueError(
                    "disabled BESS contract assessment cannot verify categories"
                )
            return

        verified_list = list(self.verified_categories)
        missing_list = list(self.missing_categories)
        if (
            len(set(verified_list)) != len(verified_list)
            or len(set(missing_list)) != len(missing_list)
            or set(verified_list) & set(missing_list)
            or set(verified_list) | set(missing_list)
            != set(REQUIRED_BESS_EVIDENCE_CATEGORIES)
        ):
            raise ValueError(
                "assessment verified_categories and missing_categories do not partition required categories"
            )
        bound_keys = [item.evidence_key for item in self.bound_evidence]
        if bound_keys != verified_list:
            raise ValueError(
                "assessment counts BESS contract evidence that it does not carry"
            )
        if self.bound_evidence:
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=bound_keys,
                facts={
                    "profile_id": self.profile_id,
                    "tender_number": self.tender_number,
                },
            )
            if refusal is not None:
                raise ValueError(
                    f"assessment carries unbound BESS contract evidence: {refusal}"
                )
        expected_qualified = len(verified_list) == len(
            REQUIRED_BESS_EVIDENCE_CATEGORIES
        )
        asked_categories = [q.category for q in self.owner_questions]
        if (
            self.settlement_qualified is not expected_qualified
            or asked_categories != missing_list
        ):
            raise ValueError(
                "assessment settlement_qualified or owner_questions disagrees with bound evidence"
            )


def evaluate_bess_contract_evidence(
    profile: BessContractProfile | None = None,
    submissions: Sequence[BessContractEvidenceSubmission] = (),
    *,
    enabled: bool = False,
    profile_id: Literal["ceb_2025_addendum2", "nso_2026_250mw"] = "ceb_2025_addendum2",
) -> BessContractEvidenceAssessment:
    """Evaluate runtime BESS contractual evidence submissions (default-off)."""
    require_strict_bool(enabled, name="enabled")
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
            bound_evidence=(),
        )

    by_category: dict[BessEvidenceCategory, BessContractEvidenceSubmission] = {}
    for submission in submissions:
        if not isinstance(submission, BessContractEvidenceSubmission):
            raise ValueError(
                "submissions entries must be BessContractEvidenceSubmission instances"
            )
        if submission.category in by_category:
            raise ValueError(
                f"Duplicate evidence submission category: {submission.category}"
            )
        by_category[submission.category] = submission

    verified: list[BessEvidenceCategory] = []
    missing: list[BessEvidenceCategory] = []
    questions: list[BessContractOwnerQuestion] = []
    bound: list[BoundEvidence] = []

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

        decision = check_evidence_record(
            gate=GATE_ID,
            evidence_key=category,
            path=sub.path,
            sha256=sub.sha256,
            claims={
                "profile_id": resolved_profile.profile_id,
                "tender_number": resolved_profile.tender_number,
                "locator": sub.locator,
                "authority_source": sub.authority_source.strip(),
                "resolution_summary": sub.resolution_summary.strip(),
            },
        )
        if decision.evidence is None:
            missing.append(category)
            questions.append(
                BessContractOwnerQuestion(
                    question_id=qid,
                    category=category,
                    profile_id=resolved_profile.profile_id,
                    prompt=prompt,
                    blocking_reason=f"unverified_evidence_record:{decision.reason}",
                )
            )
            continue
        verified.append(category)
        bound.append(decision.evidence)

    all_verified = len(verified) == len(REQUIRED_BESS_EVIDENCE_CATEGORIES)
    return BessContractEvidenceAssessment(
        enabled=True,
        profile_id=resolved_profile.profile_id,
        tender_number=resolved_profile.tender_number,
        bankable=False,
        settlement_qualified=all_verified,
        independent_r3_approved=False,
        verified_categories=tuple(verified),
        missing_categories=tuple(missing),
        owner_questions=tuple(questions),
        holds_preserved=HOLD_UNION,
        bound_evidence=tuple(bound),
    )
