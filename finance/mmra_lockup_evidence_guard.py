"""Runtime ANN Q&A and MMRA / multi-tier lock-up evidence guard (#1400, P3-COV-08).

Provides a default-off, fail-closed gate for transaction-gated major-maintenance
reserve account (MMRA) and multi-tier DSCR lock-up terms. Collects candidate MMRA and
lock-up parameters plus immutable evidence references (``path``, ``locator``,
``sha256``, same-run binding), emits structured :class:`IntendedDecision` owner
questions, and enforces ``bankable=False`` plus ``HOLD_UNION``
(:func:`analytics.run_identity.check_no_hold_withdrawal`).

A caller-declared ``authenticated_by_lender`` flag never qualifies a term sheet on its
own (#2679). Each referenced external term-sheet file must exist as a non-symlink
regular file outside the repository and match its non-placeholder SHA-256; even then,
the submission stays ``held_pending_evidence_review`` with
``canonical_finance_eligible=False`` unless bound to a registered review decision in
``config/qualification/audit_evidence_admissions.yaml`` (while ``bankable`` remains
permanently ``False`` under ``HOLD_UNION``).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.evidence_document import EvidenceDocumentError, verify_file
from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
GATE_ID: Final[str] = "#1400"
REVIEW_EVIDENCE_KEY: Final[str] = "mmra_lockup_review_decision"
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
_VALID_RESULT_STATUSES: Final[frozenset[str]] = frozenset(
    {
        "disabled_default_off",
        "held_pending_authenticated_term_sheet",
        "held_pending_evidence_review",
        "qualified_runtime_mmra_lockup",
    }
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()


def _is_placeholder_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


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
    review_record_path: str = ""
    review_record_sha256: str = ""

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
        if (
            type(self.review_record_path) is not str
            or type(self.review_record_sha256) is not str
        ):
            raise ValueError(
                "submission.review_record_path and review_record_sha256 must be strings"
            )
        rev_path = self.review_record_path.strip()
        rev_sha = self.review_record_sha256.strip().lower()
        if bool(rev_path) != bool(rev_sha):
            raise ValueError(
                "submission.review_record_path and review_record_sha256 must be supplied together"
            )
        if rev_sha and not _SHA256_HEX_RE.fullmatch(rev_sha):
            raise ValueError(
                "submission.review_record_sha256 must be a 64-character lowercase hex digest"
            )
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
        object.__setattr__(self, "review_record_path", rev_path)
        object.__setattr__(self, "review_record_sha256", rev_sha)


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
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        _require_bool(self.enabled, "result.enabled")
        _require_bool(self.bankable, "result.bankable")
        _require_bool(
            self.canonical_finance_eligible, "result.canonical_finance_eligible"
        )
        if self.status not in _VALID_RESULT_STATUSES:
            raise ValueError(f"unsupported result.status: {self.status!r}")
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is not None:
            raise ValueError(f"MMRA result lifts a HOLD: {lifted}")
        if not self.enabled and (
            self.canonical_finance_eligible
            or self.status != "disabled_default_off"
            or self.verified_evidence_sha256s
            or self.bound_evidence
        ):
            raise ValueError("disabled MMRA result cannot qualify evidence")
        if (
            self.canonical_finance_eligible
            or self.status == "qualified_runtime_mmra_lockup"
        ):
            if (
                not self.enabled
                or not self.canonical_finance_eligible
                or self.status != "qualified_runtime_mmra_lockup"
                or self.missing_requirements
                or not self.verified_evidence_sha256s
                or not self.bound_evidence
            ):
                raise ValueError(
                    "qualified MMRA result requires verified term-sheet files and bound review evidence"
                )
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=(REVIEW_EVIDENCE_KEY,),
                facts={
                    "run_id": self.run_id,
                    "verified_term_sheet_sha256s": ",".join(
                        self.verified_evidence_sha256s
                    ),
                },
            )
            if refusal is not None:
                raise ValueError(
                    f"MMRA result carries unbound review evidence: {refusal}"
                )
        elif self.bound_evidence:
            raise ValueError(
                "unqualified MMRA result must not carry bound review evidence"
            )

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
                f"MMRA and multi-tier lock-up term-sheet files match their SHA-256 "
                f"for run {submission.run_id}; record the documented #1400 evidence "
                f"review decision and confirm explicit HOLD_UNION "
                f"({', '.join(HOLD_UNION)}) disposition before circulation."
            ),
            decision_owner_role="Owner / Board Release Authority",
        ),
    )


def _file_matches(ref: MmraLockupEvidenceReference) -> bool:
    """Whether ``ref`` names a regular non-symlink file outside the repository matching its real SHA-256."""
    if _is_placeholder_digest(ref.sha256):
        return False
    try:
        verify_file("evidence_ref", Path(ref.path), ref.sha256, repo_root=REPO_ROOT)
    except EvidenceDocumentError:
        return False
    return True


def _submission_metadata(submission: CandidateMmraLockupSubmission) -> dict[str, Any]:
    return {
        "facility_name": submission.facility_name,
        "mmra_target_usd": submission.mmra_target_usd,
        "mmra_funding_source": submission.mmra_funding_source,
        "soft_lockup_dscr": submission.soft_lockup_dscr,
        "hard_lockup_dscr": submission.hard_lockup_dscr,
        "multi_year_cure_years": submission.multi_year_cure_years,
        "narrative_summary": submission.narrative_summary,
        "review_record_path": submission.review_record_path,
        "review_record_sha256": submission.review_record_sha256,
        "evidence_refs": [ref.to_dict() for ref in submission.evidence_refs],
    }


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

    sub_meta = _submission_metadata(submission)

    if not submission.enabled:
        questions = _build_pending_owner_questions(submission)
        missing: tuple[str, ...] = ("guard_disabled_default_off",)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "disabled_default_off",
            "enabled": False,
            "run_id": submission.run_id,
            "submission": sub_meta,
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

    files_match = bool(authenticated_refs) and all(
        [_file_matches(ref) for ref in authenticated_refs]
    )
    if not authenticated_refs or not files_match:
        questions = _build_pending_owner_questions(submission)
        missing = (
            (
                "authenticated_lender_term_sheet_evidence_required"
                if not authenticated_refs
                else "evidence_file_missing_or_changed"
            ),
            "mmra_and_multitier_lockup_covenant_confirmation",
        )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "held_pending_authenticated_term_sheet",
            "enabled": True,
            "run_id": submission.run_id,
            "submission": sub_meta,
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

    verified_hashes = tuple(ref.sha256 for ref in authenticated_refs)
    questions = _build_qualified_owner_questions(submission)

    bound: tuple[BoundEvidence, ...] = ()
    if submission.review_record_path and submission.review_record_sha256:
        decision = check_evidence_record(
            gate=GATE_ID,
            evidence_key=REVIEW_EVIDENCE_KEY,
            path=submission.review_record_path,
            sha256=submission.review_record_sha256,
            claims={
                "run_id": submission.run_id,
                "facility_name": submission.facility_name,
                "mmra_funding_source": submission.mmra_funding_source,
                "multi_year_cure_years": submission.multi_year_cure_years,
                "verified_term_sheet_sha256s": ",".join(verified_hashes),
            },
        )
        if decision.evidence is not None:
            bound = (decision.evidence,)

    if not bound:
        missing = ("documented_evidence_review_decision",)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "held_pending_evidence_review",
            "enabled": True,
            "run_id": submission.run_id,
            "submission": sub_meta,
            "bankable": False,
            "canonical_finance_eligible": False,
            "hold_union": list(HOLD_UNION),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "owner_questions": [q.model_dump() for q in questions],
            "missing_requirements": list(missing),
            "verified_evidence_sha256s": list(verified_hashes),
        }
        return MmraLockupEvidenceGuardResult(
            schema_version=SCHEMA_VERSION,
            status="held_pending_evidence_review",
            enabled=True,
            run_id=submission.run_id,
            bankable=False,
            canonical_finance_eligible=False,
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            owner_questions=questions,
            missing_requirements=missing,
            verified_evidence_sha256s=verified_hashes,
            digest_sha256=_compute_digest(payload),
        )

    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "qualified_runtime_mmra_lockup",
        "enabled": True,
        "run_id": submission.run_id,
        "submission": sub_meta,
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
        bound_evidence=bound,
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
