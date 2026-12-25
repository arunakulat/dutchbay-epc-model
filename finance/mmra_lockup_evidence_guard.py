"""Runtime ANN Q&A and MMRA / multi-tier lock-up evidence guard (#1400, P3-COV-08).

Provides a default-off, fail-closed gate for transaction-gated major-maintenance
reserve account (MMRA) and multi-tier DSCR lock-up terms. Collects candidate MMRA and
lock-up parameters plus immutable evidence references (``path``, ``locator``,
``sha256``, same-run binding), emits structured :class:`IntendedDecision` owner
questions, and enforces ``bankable=False`` plus ``HOLD_UNION``
(:func:`analytics.run_identity.check_no_hold_withdrawal`) until authenticated
lender term-sheet evidence is submitted at runtime.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any

from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

SCHEMA_VERSION: str = "dutchbay.mmra_lockup_evidence_guard.v1"
DEFAULT_ENABLED: bool = False
VALID_EVIDENCE_CLASSES: frozenset[str] = frozenset(
    {
        "synthetic_placeholder",
        "test_fixture",
        "authenticated_lender_term_sheet",
    }
)
VALID_FUNDING_SOURCES: frozenset[str] = frozenset(
    {
        "cfads_waterfall",
        "cash_at_close",
        "standby_lc",
    }
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _require_non_empty_str(value: object, field_name: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_bool(value: object, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a boolean")
    return value


def _require_positive_int(value: object, field_name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _require_finite_float(
    value: object,
    field_name: str,
    *,
    allow_zero: bool = False,
) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be finite")
    if allow_zero:
        if num < 0.0:
            raise ValueError(f"{field_name} must be >= 0")
    elif num <= 0.0:
        raise ValueError(f"{field_name} must be > 0")
    return num


@dataclass(frozen=True)
class MmraLockupEvidenceReference:
    """Immutable reference to an MMRA or multi-tier lock-up evidence artifact."""

    path: str
    locator: str
    sha256: str
    run_id: str
    evidence_class: str
    authenticated_by_lender: bool = False

    def __post_init__(self) -> None:
        path = _require_non_empty_str(self.path, "evidence_ref.path")
        locator = _require_non_empty_str(self.locator, "evidence_ref.locator")
        sha256 = _require_non_empty_str(self.sha256, "evidence_ref.sha256").lower()
        if not _SHA256_HEX_RE.fullmatch(sha256):
            raise ValueError(
                "evidence_ref.sha256 must be a 64-character lowercase hex SHA-256 digest"
            )
        run_id = _require_non_empty_str(self.run_id, "evidence_ref.run_id")
        ev_class = _require_non_empty_str(
            self.evidence_class, "evidence_ref.evidence_class"
        )
        if ev_class not in VALID_EVIDENCE_CLASSES:
            raise ValueError(
                f"evidence_ref.evidence_class must be one of "
                f"{sorted(VALID_EVIDENCE_CLASSES)}, got {ev_class!r}"
            )
        auth = _require_bool(
            self.authenticated_by_lender, "evidence_ref.authenticated_by_lender"
        )
        if auth and ev_class != "authenticated_lender_term_sheet":
            raise ValueError(
                "authenticated_by_lender=True requires "
                "evidence_class='authenticated_lender_term_sheet'"
            )
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "locator", locator)
        object.__setattr__(self, "sha256", sha256)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "evidence_class", ev_class)
        object.__setattr__(self, "authenticated_by_lender", auth)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "path": self.path,
            "locator": self.locator,
            "sha256": self.sha256,
            "run_id": self.run_id,
            "evidence_class": self.evidence_class,
            "authenticated_by_lender": self.authenticated_by_lender,
        }


@dataclass(frozen=True)
class CandidateMmraLockupSubmission:
    """Candidate MMRA & multi-tier lock-up submission for runtime qualification."""

    run_id: str
    facility_name: str
    mmra_target_usd: float
    mmra_funding_source: str
    soft_lockup_dscr: float
    hard_lockup_dscr: float
    multi_year_cure_years: int
    enabled: bool = DEFAULT_ENABLED
    evidence_refs: tuple[MmraLockupEvidenceReference, ...] = ()
    narrative_summary: str = ""

    def __post_init__(self) -> None:
        run_id = _require_non_empty_str(self.run_id, "submission.run_id")
        facility = _require_non_empty_str(
            self.facility_name, "submission.facility_name"
        )
        mmra_usd = _require_finite_float(
            self.mmra_target_usd, "submission.mmra_target_usd", allow_zero=True
        )
        funding_src = _require_non_empty_str(
            self.mmra_funding_source, "submission.mmra_funding_source"
        )
        if funding_src not in VALID_FUNDING_SOURCES:
            raise ValueError(
                f"submission.mmra_funding_source must be one of "
                f"{sorted(VALID_FUNDING_SOURCES)}, got {funding_src!r}"
            )
        soft_dscr = _require_finite_float(
            self.soft_lockup_dscr, "submission.soft_lockup_dscr"
        )
        hard_dscr = _require_finite_float(
            self.hard_lockup_dscr, "submission.hard_lockup_dscr"
        )
        if hard_dscr < soft_dscr:
            raise ValueError(
                "submission.hard_lockup_dscr must be >= submission.soft_lockup_dscr"
            )
        cure_years = _require_positive_int(
            self.multi_year_cure_years, "submission.multi_year_cure_years"
        )
        enabled = _require_bool(self.enabled, "submission.enabled")
        if type(self.narrative_summary) is not str:
            raise ValueError("submission.narrative_summary must be a string")
        refs = tuple(self.evidence_refs)
        for idx, ref in enumerate(refs):
            if type(ref) is not MmraLockupEvidenceReference:
                raise ValueError(
                    f"submission.evidence_refs[{idx}] must be a "
                    "MmraLockupEvidenceReference"
                )
        if self.narrative_summary.strip():
            check_no_hold_withdrawal(
                self.narrative_summary, "mmra_lockup_evidence_guard.narrative_summary"
            )
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "facility_name", facility)
        object.__setattr__(self, "mmra_target_usd", mmra_usd)
        object.__setattr__(self, "mmra_funding_source", funding_src)
        object.__setattr__(self, "soft_lockup_dscr", soft_dscr)
        object.__setattr__(self, "hard_lockup_dscr", hard_dscr)
        object.__setattr__(self, "multi_year_cure_years", cure_years)
        object.__setattr__(self, "enabled", enabled)
        object.__setattr__(self, "evidence_refs", refs)


@dataclass(frozen=True)
class MmraLockupEvidenceGuardResult:
    """Fail-closed qualification result, owner questions, and HOLD enforcement."""

    schema_version: str
    status: str
    enabled: bool
    run_id: str
    bankable: bool
    canonical_finance_eligible: bool
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    owner_questions: tuple[IntendedDecision, ...]
    missing_requirements: tuple[str, ...]
    verified_evidence_sha256s: tuple[str, ...]
    digest_sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "enabled": self.enabled,
            "run_id": self.run_id,
            "bankable": self.bankable,
            "canonical_finance_eligible": self.canonical_finance_eligible,
            "hold_union": list(self.hold_union),
            "non_reliance_notice": self.non_reliance_notice,
            "owner_questions": [q.model_dump() for q in self.owner_questions],
            "missing_requirements": list(self.missing_requirements),
            "verified_evidence_sha256s": list(self.verified_evidence_sha256s),
            "digest_sha256": self.digest_sha256,
        }


def _build_pending_owner_questions(
    submission: CandidateMmraLockupSubmission,
) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="MM-01",
            decision_question=(
                f"Confirm authenticated MMRA target (${submission.mmra_target_usd:,.2f} USD) "
                f"and funding source ({submission.mmra_funding_source}) for "
                f"{submission.facility_name} (#1400)."
            ),
            decision_owner_role="Owner / Senior Lender & Finance Lead",
        ),
        IntendedDecision(
            decision_id="MM-02",
            decision_question=(
                f"Confirm multi-tier DSCR lock-up thresholds "
                f"(soft={submission.soft_lockup_dscr:.2f}x, "
                f"hard={submission.hard_lockup_dscr:.2f}x) and "
                f"{submission.multi_year_cure_years}-year cure mechanics (#1400)."
            ),
            decision_owner_role="Role A / Debt & Covenant Owner",
        ),
        IntendedDecision(
            decision_id="MM-03",
            decision_question=(
                f"Confirm waterfall non-reliance ({', '.join(HOLD_UNION)}) and separation from "
                f"canonical DSCR/equity distributions for run {submission.run_id}."
            ),
            decision_owner_role="Role B / Model Risk & Assurance",
        ),
    )


def _build_qualified_owner_questions(
    submission: CandidateMmraLockupSubmission,
) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="MM-04",
            decision_question=(
                f"Authenticated MMRA and multi-tier lock-up term-sheet evidence "
                f"verified for run {submission.run_id}; confirm explicit HOLD_UNION "
                f"({', '.join(HOLD_UNION)}) disposition before circulation."
            ),
            decision_owner_role="Owner / Board Release Authority",
        ),
    )


def _compute_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(canonical).hexdigest()


def evaluate_mmra_lockup_evidence_guard(
    submission: CandidateMmraLockupSubmission,
) -> MmraLockupEvidenceGuardResult:
    """Evaluate an MMRA & multi-tier lock-up submission against fail-closed gates."""
    if type(submission) is not CandidateMmraLockupSubmission:
        raise TypeError("submission must be a CandidateMmraLockupSubmission")

    for idx, ref in enumerate(submission.evidence_refs):
        if ref.run_id != submission.run_id:
            raise ValueError(
                f"evidence_refs[{idx}] run_id {ref.run_id!r} does not match "
                f"submission.run_id {submission.run_id!r}"
            )

    if not submission.enabled:
        questions = _build_pending_owner_questions(submission)
        missing: tuple[str, ...] = ("guard_disabled_default_off",)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "disabled_default_off",
            "enabled": False,
            "run_id": submission.run_id,
            "bankable": False,
            "canonical_finance_eligible": False,
            "hold_union": list(HOLD_UNION),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "owner_questions": [q.model_dump() for q in questions],
            "missing_requirements": list(missing),
            "verified_evidence_sha256s": [],
        }
        return MmraLockupEvidenceGuardResult(
            schema_version=SCHEMA_VERSION,
            status="disabled_default_off",
            enabled=False,
            run_id=submission.run_id,
            bankable=False,
            canonical_finance_eligible=False,
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            owner_questions=questions,
            missing_requirements=missing,
            verified_evidence_sha256s=(),
            digest_sha256=_compute_digest(payload),
        )

    authenticated_refs = tuple(
        ref
        for ref in submission.evidence_refs
        if ref.evidence_class == "authenticated_lender_term_sheet"
        and ref.authenticated_by_lender
    )

    if not authenticated_refs:
        questions = _build_pending_owner_questions(submission)
        missing = (
            "authenticated_lender_term_sheet_evidence_required",
            "mmra_and_multitier_lockup_covenant_confirmation",
        )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "held_pending_authenticated_term_sheet",
            "enabled": True,
            "run_id": submission.run_id,
            "bankable": False,
            "canonical_finance_eligible": False,
            "hold_union": list(HOLD_UNION),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "owner_questions": [q.model_dump() for q in questions],
            "missing_requirements": list(missing),
            "verified_evidence_sha256s": [],
        }
        return MmraLockupEvidenceGuardResult(
            schema_version=SCHEMA_VERSION,
            status="held_pending_authenticated_term_sheet",
            enabled=True,
            run_id=submission.run_id,
            bankable=False,
            canonical_finance_eligible=False,
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            owner_questions=questions,
            missing_requirements=missing,
            verified_evidence_sha256s=(),
            digest_sha256=_compute_digest(payload),
        )

    questions = _build_qualified_owner_questions(submission)
    verified_hashes = tuple(ref.sha256 for ref in authenticated_refs)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "qualified_runtime_mmra_lockup",
        "enabled": True,
        "run_id": submission.run_id,
        "bankable": False,
        "canonical_finance_eligible": True,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "owner_questions": [q.model_dump() for q in questions],
        "missing_requirements": [],
        "verified_evidence_sha256s": list(verified_hashes),
    }
    return MmraLockupEvidenceGuardResult(
        schema_version=SCHEMA_VERSION,
        status="qualified_runtime_mmra_lockup",
        enabled=True,
        run_id=submission.run_id,
        bankable=False,
        canonical_finance_eligible=True,
        hold_union=HOLD_UNION,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
        owner_questions=questions,
        missing_requirements=(),
        verified_evidence_sha256s=verified_hashes,
        digest_sha256=_compute_digest(payload),
    )


def require_authenticated_mmra_lockup_for_finance(
    result: MmraLockupEvidenceGuardResult,
) -> None:
    """Refuse finance promotion unless authenticated term-sheet evidence is verified."""
    if type(result) is not MmraLockupEvidenceGuardResult:
        raise TypeError("result must be a MmraLockupEvidenceGuardResult")
    if not result.canonical_finance_eligible:
        raise PermissionError(
            f"MMRA/lock-up evidence not qualified for canonical finance reliance "
            f"(status={result.status}, missing={list(result.missing_requirements)})"
        )
