"""Default-off runtime P01 clean-room checkpoint-recovery & evidence guard (#1158).

Enforces fail-closed runtime evidence collection and owner approval across the
four P01 clean-room checkpoint recovery gates:

1. ``reviewer_independence_and_pin`` (Q-P01-01): independent conflict-free
   reviewer identity plus exact pinned commit and input hashes.
2. ``portable_materialization_and_manifests`` (Q-P01-02): fresh sandbox
   materialization from documented inputs only, verifying source, outer, inner,
   Git-bundle, and publication-manifest boundaries.
3. ``controlled_pack_validation_and_hold`` (Q-P01-03): controlled-pack
   validator output tree/root hashes, missing/extra counts, and retained
   ``release_status: HOLD``.
4. ``negative_control_missing_input`` (Q-P01-04): negative control removing one
   manifest-listed portable input and proving fail-closed failure with the exact
   missing relative path and zero absolute-path fallback.

Disabled by default (``enabled=False``). When enabled, ``bankable`` remains
``False`` (and ``release_status`` remains ``"HOLD"``) until every required
category has an authenticated, owner-approved runtime evidence submission and
no active HOLD is withdrawn. Preserves ``HOLD-79-80``, ``HOLD-1110``, ``F-5``,
and ``TEST-02``.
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
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

P01RecoveryCategory = Literal[
    "reviewer_independence_and_pin",
    "portable_materialization_and_manifests",
    "controlled_pack_validation_and_hold",
    "negative_control_missing_input",
]

GATE_ID: Final[str] = "#1158"
# One recovery run has one reviewer and one tested commit.
_SHARED_FACTS: Final[tuple[str, ...]] = ("reviewer_id", "tested_commit_sha")
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_HEX40_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")

_CATEGORY_SPECS: Final[tuple[tuple[P01RecoveryCategory, str, str], ...]] = (
    (
        "reviewer_independence_and_pin",
        "Q-P01-01",
        "Provide independent conflict-free reviewer identity and exact pinned "
        "repository commit + input hashes before clean-room execution.",
    ),
    (
        "portable_materialization_and_manifests",
        "Q-P01-02",
        "Provide fresh-sandbox materialization evidence verifying source, "
        "outer, inner, Git-bundle, and publication-manifest boundaries.",
    ),
    (
        "controlled_pack_validation_and_hold",
        "Q-P01-03",
        "Provide controlled-pack validator root/tree hashes, missing=0 and "
        "extra=0 counts, and explicit release_status='HOLD' retention.",
    ),
    (
        "negative_control_missing_input",
        "Q-P01-04",
        "Provide negative-control evidence removing one manifest-listed input "
        "and failing closed with the exact missing relative path.",
    ),
)

REQUIRED_P01_RECOVERY_CATEGORIES: Final[tuple[P01RecoveryCategory, ...]] = tuple(
    cat for cat, _, _ in _CATEGORY_SPECS
)


@dataclass(frozen=True, slots=True)
class P01RecoveryEvidenceSubmission:
    """Runtime clean-room execution evidence for one P01 recovery gate."""

    category: P01RecoveryCategory
    reviewer_id: str
    tested_commit_sha: str
    artifact_root_sha256: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False
    owner_approved: bool = False
    hold_notice: str = (
        "release_status: HOLD. Preserves F-5, #1110, v15.6.1, HOLD-79-80, "
        "and TEST-02 NOT_READY."
    )

    def __post_init__(self) -> None:
        if not self.reviewer_id.strip():
            raise ValueError("reviewer_id must be a non-empty string")
        if _HEX40_RE.fullmatch(self.tested_commit_sha) is None:
            raise ValueError(
                "tested_commit_sha must be a 40-char lowercase hex commit SHA"
            )
        if _HEX64_RE.fullmatch(self.artifact_root_sha256) is None:
            raise ValueError(
                "artifact_root_sha256 must be a 64-char lowercase hex digest"
            )
        if not self.path.strip() or not self.locator.strip():
            raise ValueError("path and locator must be non-empty strings")
        if _HEX64_RE.fullmatch(self.sha256) is None:
            raise ValueError("sha256 must be a 64-char lowercase hex digest")
        if not self.hold_notice.strip():
            raise ValueError("hold_notice must be a non-empty string")
        check_no_hold_withdrawal(
            self.hold_notice, f"p01_recovery_evidence.{self.category}"
        )


@dataclass(frozen=True, slots=True)
class P01RecoveryOwnerQuestion:
    """Structured owner/reviewer Q&A prompt for a missing or unverified P01 gate."""

    question_id: str
    category: P01RecoveryCategory
    prompt: str
    blocking_reason: str


@dataclass(frozen=True, slots=True)
class P01RecoveryEvidenceAssessment:
    """Immutable assessment returned by the P01 clean-room recovery guard."""

    enabled: bool
    bankable: bool
    checkpoint_recovery_verified: bool
    release_status: Literal["HOLD"]
    verified_categories: tuple[P01RecoveryCategory, ...]
    missing_categories: tuple[P01RecoveryCategory, ...]
    owner_questions: tuple[P01RecoveryOwnerQuestion, ...]
    holds_preserved: tuple[str, ...] = HOLD_UNION
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        """Refuse an assessment that says more than its evidence supports.

        The full admission check runs again here, so a relabelled or hand-built assessment
        cannot report a verified category, and none can lift a HOLD (#2679).
        """
        lifted = refuse_lifted_hold(bankable=self.bankable, holds=self.holds_preserved)
        if lifted is None and self.release_status != "HOLD":
            lifted = "result_changes_release_status"
        if lifted is not None:
            raise ValueError(f"assessment lifts a HOLD: {lifted}")
        keys = tuple(item.evidence_key for item in self.bound_evidence)
        open_categories = tuple(
            cat for cat in REQUIRED_P01_RECOVERY_CATEGORIES if cat not in keys
        )
        asked = tuple(
            (question.question_id, question.category, question.prompt)
            for question in self.owner_questions
        )
        expected_questions = tuple(
            (qid, cat, prompt)
            for cat, qid, prompt in _CATEGORY_SPECS
            if self.enabled and cat in open_categories
        )
        if (
            type(self.enabled) is not bool
            or (keys and not self.enabled)
            or self.checkpoint_recovery_verified is not (not open_categories)
            or self.verified_categories != keys
            or self.missing_categories != open_categories
            or asked != expected_questions
        ):
            raise ValueError("assessment disagrees with the P01 evidence it carries")
        if self.bound_evidence:
            first = dict(self.bound_evidence[0].claims)
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=keys,
                facts={name: first.get(name, "") for name in _SHARED_FACTS},
            )
            if refusal is not None:
                raise ValueError(f"assessment carries unbound P01 evidence: {refusal}")


def evaluate_p01_recovery_evidence(
    submissions: Sequence[P01RecoveryEvidenceSubmission] = (),
    *,
    enabled: bool = False,
) -> P01RecoveryEvidenceAssessment:
    """Evaluate runtime P01 clean-room checkpoint-recovery evidence (default-off).

    Args:
        submissions: Runtime evidence submissions keyed by ``category``.
        enabled: Explicit opt-in switch (default ``False``). When ``False``,
            returns a non-bankable, non-verified default-off assessment.

    Returns:
        ``P01RecoveryEvidenceAssessment`` with ``bankable=False`` and
        ``release_status="HOLD"``; ``checkpoint_recovery_verified=True`` only
        when ``enabled=True`` and all four categories are authenticated,
        owner-approved and bound to a registered record in this repository (#2679).

    Raises:
        ValueError: On duplicate submission categories, HOLD withdrawal attempts, or submissions
            that name different reviewers or tested commits.
    """
    if not enabled:
        return P01RecoveryEvidenceAssessment(
            enabled=False,
            bankable=False,
            checkpoint_recovery_verified=False,
            release_status="HOLD",
            verified_categories=(),
            missing_categories=REQUIRED_P01_RECOVERY_CATEGORIES,
            owner_questions=(),
            holds_preserved=HOLD_UNION,
        )

    by_category: dict[P01RecoveryCategory, P01RecoveryEvidenceSubmission] = {}
    for submission in submissions:
        if submission.category in by_category:
            raise ValueError(
                f"Duplicate evidence submission category: {submission.category}"
            )
        by_category[submission.category] = submission
    for name in _SHARED_FACTS:
        if len({getattr(item, name) for item in submissions}) > 1:
            raise ValueError(f"P01 recovery submissions must share one {name}")

    verified: list[P01RecoveryCategory] = []
    bound: list[BoundEvidence] = []
    missing: list[P01RecoveryCategory] = []
    questions: list[P01RecoveryOwnerQuestion] = []

    for category, qid, prompt in _CATEGORY_SPECS:
        item = by_category.get(category)
        if item is None:
            missing.append(category)
            questions.append(
                P01RecoveryOwnerQuestion(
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
                P01RecoveryOwnerQuestion(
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
                P01RecoveryOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason="pending_owner_approval",
                )
            )
            continue
        decision = check_evidence_record(
            gate=GATE_ID,
            evidence_key=category,
            path=item.path,
            sha256=item.sha256,
            claims={
                "reviewer_id": item.reviewer_id,
                "tested_commit_sha": item.tested_commit_sha,
                "artifact_root_sha256": item.artifact_root_sha256,
                "locator": item.locator,
            },
        )
        if decision.evidence is None:
            missing.append(category)
            questions.append(
                P01RecoveryOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason=decision.reason,
                )
            )
            continue
        verified.append(category)
        bound.append(decision.evidence)

    all_verified = len(verified) == len(REQUIRED_P01_RECOVERY_CATEGORIES)
    return P01RecoveryEvidenceAssessment(
        enabled=True,
        bankable=False,
        checkpoint_recovery_verified=all_verified,
        release_status="HOLD",
        verified_categories=tuple(verified),
        missing_categories=tuple(missing),
        owner_questions=tuple(questions),
        holds_preserved=HOLD_UNION,
        bound_evidence=tuple(bound),
    )
