"""Default-off fail-closed Role C recovery and live-endpoint qualification guard (#2268).

Enforces fail-closed runtime evidence collection and owner approval for the four
remaining live-endpoint qualification obligations on Role C STEWARD dispatch:

1. ``authenticated_recipient_identity`` (Q-STEW-01): demonstrate actual
   authorized Role C recipient identity (no synthetic ACK or same-UID inference).
2. ``recipient_bound_wake_ack`` (Q-STEW-02): demonstrate durable actual ACK and
   readback bound to the recipient and message identity (no proxy ACK).
3. ``source_boundary_isolation`` (Q-STEW-03): verify source-boundary permission
   isolation and GEO confidentiality preservation.
4. ``external_busy_atomic_custody`` (Q-STEW-04): verify host-wide external
   ``BUSY=75`` / atomic custody and ``RUNNING -> AMBIGUOUS`` quarantine without
   blind replay or concurrent dispatch.

Disabled by default (``enabled=False``). When enabled, ``production_activated``
remains ``False`` until every required category has an authenticated,
owner-approved runtime evidence submission, recovery invariants hold, and no
active HOLD is withdrawn. Preserves ``HOLD-79-80``, ``HOLD-1110``,
and ``TEST-02``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

StewardEndpointCategory = Literal[
    "authenticated_recipient_identity",
    "recipient_bound_wake_ack",
    "source_boundary_isolation",
    "external_busy_atomic_custody",
]

_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

_CATEGORY_SPECS: Final[tuple[tuple[StewardEndpointCategory, str, str], ...]] = (
    (
        "authenticated_recipient_identity",
        "Q-STEW-01",
        "Provide runtime evidence authenticating the actual authorized Role C "
        "recipient identity (no synthetic ACK or same-UID inference).",
    ),
    (
        "recipient_bound_wake_ack",
        "Q-STEW-02",
        "Provide durable recipient-bound wake and actual ACK/readback receipt "
        "(no proxy ACK).",
    ),
    (
        "source_boundary_isolation",
        "Q-STEW-03",
        "Provide runtime verification of source-boundary permission isolation "
        "and GEO confidentiality preservation.",
    ),
    (
        "external_busy_atomic_custody",
        "Q-STEW-04",
        "Provide runtime verification of host-wide external BUSY=75 atomic "
        "custody and RUNNING->AMBIGUOUS quarantine (no blind replay).",
    ),
)

REQUIRED_STEWARD_ENDPOINT_CATEGORIES: Final[tuple[StewardEndpointCategory, ...]] = (
    tuple(cat for cat, _, _ in _CATEGORY_SPECS)
)


@dataclass(frozen=True, slots=True)
class StewardEndpointEvidenceSubmission:
    """Runtime qualification evidence for one Role C live-endpoint category."""

    category: StewardEndpointCategory
    endpoint_identity: str
    verification_summary: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False
    owner_approved: bool = False
    hold_notice: str = (
        f"Preserves {', '.join(HOLD_UNION)}, HOLD-79-80, and TEST-02 NOT_READY."
    )

    def __post_init__(self) -> None:
        if not self.endpoint_identity.strip():
            raise ValueError("endpoint_identity must be a non-empty string")
        if not self.verification_summary.strip():
            raise ValueError("verification_summary must be a non-empty string")
        if not self.path.strip() or not self.locator.strip():
            raise ValueError("path and locator must be non-empty strings")
        if _HEX64_RE.fullmatch(self.sha256) is None:
            raise ValueError("sha256 must be a 64-char lowercase hex digest")
        if not self.hold_notice.strip():
            raise ValueError("hold_notice must be a non-empty string")
        check_no_hold_withdrawal(
            self.hold_notice, f"steward_endpoint_evidence.{self.category}"
        )
        if (
            type(self.authenticated) is not bool
            or type(self.owner_approved) is not bool
        ):
            raise ValueError("authenticated and owner_approved must be strict booleans")


@dataclass(frozen=True, slots=True)
class StewardEndpointOwnerQuestion:
    """Structured owner Q&A prompt for a missing or unverified endpoint gate."""

    question_id: str
    category: StewardEndpointCategory
    prompt: str
    blocking_reason: str


@dataclass(frozen=True, slots=True)
class StewardEndpointQualificationAssessment:
    """Immutable assessment returned by the Role C endpoint qualification guard."""

    enabled: bool
    production_activated: bool
    recovery_invariants_ok: bool
    verified_categories: tuple[StewardEndpointCategory, ...]
    missing_categories: tuple[StewardEndpointCategory, ...]
    owner_questions: tuple[StewardEndpointOwnerQuestion, ...]
    holds_preserved: tuple[str, ...] = HOLD_UNION


def evaluate_steward_endpoint_qualification(
    submissions: Sequence[StewardEndpointEvidenceSubmission] = (),
    *,
    enabled: bool = False,
    stale_running_quarantined: bool = True,
    ambiguous_blocks_overtaking: bool = True,
    busy_exit_code: int = 75,
) -> StewardEndpointQualificationAssessment:
    """Evaluate Role C live-endpoint qualification evidence (default-off).

    Args:
        submissions: Runtime evidence submissions keyed by ``category``.
        enabled: Explicit opt-in switch (default ``False``). When ``False``,
            returns a non-activated default-off assessment without prompting.
        stale_running_quarantined: Must be ``True`` (stale ``RUNNING`` workers
            quarantined to ``AMBIGUOUS`` rather than re-enqueued).
        ambiguous_blocks_overtaking: Must be ``True`` (preexisting ``AMBIGUOUS``
            entries block replay/overtaking).
        busy_exit_code: Must equal ``75`` (fail-closed external busy exit code).

    Returns:
        ``StewardEndpointQualificationAssessment`` with
        ``production_activated=False`` unless ``enabled=True``, recovery
        invariants pass, and all four categories have authenticated,
        owner-approved runtime evidence.

    Raises:
        ValueError: On duplicate submission categories, failed recovery
            invariants when enabled, or HOLD withdrawal attempts.
    """
    if (
        type(enabled) is not bool
        or type(stale_running_quarantined) is not bool
        or type(ambiguous_blocks_overtaking) is not bool
        or type(busy_exit_code) is not int
    ):
        raise ValueError(
            "enabled, stale_running_quarantined, and ambiguous_blocks_overtaking "
            "must be strict booleans, and busy_exit_code must be a strict int."
        )

    recovery_ok = (
        stale_running_quarantined
        and ambiguous_blocks_overtaking
        and busy_exit_code == 75
    )

    if not enabled:
        return StewardEndpointQualificationAssessment(
            enabled=False,
            production_activated=False,
            recovery_invariants_ok=recovery_ok,
            verified_categories=(),
            missing_categories=REQUIRED_STEWARD_ENDPOINT_CATEGORIES,
            owner_questions=(),
            holds_preserved=HOLD_UNION,
        )

    if not recovery_ok:
        raise ValueError(
            "Fail-closed Role C recovery invariants violated: require "
            "stale_running_quarantined=True, ambiguous_blocks_overtaking=True, "
            "and busy_exit_code=75."
        )

    by_category: dict[StewardEndpointCategory, StewardEndpointEvidenceSubmission] = {}
    for submission in submissions:
        if submission.category in by_category:
            raise ValueError(
                f"Duplicate evidence submission category: {submission.category}"
            )
        by_category[submission.category] = submission

    verified: list[StewardEndpointCategory] = []
    missing: list[StewardEndpointCategory] = []
    questions: list[StewardEndpointOwnerQuestion] = []

    for category, qid, prompt in _CATEGORY_SPECS:
        item = by_category.get(category)
        if item is None:
            missing.append(category)
            questions.append(
                StewardEndpointOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason="missing_runtime_evidence",
                )
            )
            continue
        if type(item.authenticated) is not bool or not item.authenticated:
            missing.append(category)
            questions.append(
                StewardEndpointOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason="unauthenticated_evidence",
                )
            )
            continue
        if type(item.owner_approved) is not bool or not item.owner_approved:
            missing.append(category)
            questions.append(
                StewardEndpointOwnerQuestion(
                    question_id=qid,
                    category=category,
                    prompt=prompt,
                    blocking_reason="pending_owner_approval",
                )
            )
            continue
        verified.append(category)

    all_verified = len(verified) == len(REQUIRED_STEWARD_ENDPOINT_CATEGORIES)
    return StewardEndpointQualificationAssessment(
        enabled=True,
        production_activated=all_verified,
        recovery_invariants_ok=True,
        verified_categories=tuple(verified),
        missing_categories=tuple(missing),
        owner_questions=tuple(questions),
        holds_preserved=HOLD_UNION,
    )
