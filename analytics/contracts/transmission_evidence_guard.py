"""Runtime ANN Q&A and transmission investment/annuity evidence guard (#2234, #2226).

Provides a default-off, fail-closed gate for ANN-C package 12 (separate transmission
investment and annuity receipt producer). Collects candidate transmission parameters
and immutable evidence references (``path``, ``locator``, ``sha256``, same-run
binding), emits structured :class:`IntendedDecision` owner questions, and enforces
``bankable=False`` plus ``HOLD_UNION``
(:func:`analytics.run_identity.check_no_hold_withdrawal`) until authenticated
utility/concession transmission evidence is submitted at runtime.
"""

from __future__ import annotations

import hashlib
import hmac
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

SCHEMA_VERSION: str = "dutchbay.transmission_evidence_guard.v1"
DEFAULT_ENABLED: bool = False
VALID_EVIDENCE_CLASSES: frozenset[str] = frozenset(
    {
        "synthetic_placeholder",
        "test_fixture",
        "authenticated_utility_transmission",
    }
)
VALID_GUARD_STATUSES: frozenset[str] = frozenset(
    {
        "disabled_default_off",
        "held_pending_authenticated_transmission",
        "qualified_runtime_transmission",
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


def _require_non_negative_float(value: object, field_name: str) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{field_name} must be finite and >= 0")
    return num


@dataclass(frozen=True)
class TransmissionEvidenceReference:
    """Immutable reference to a transmission investment or annuity evidence artifact."""

    path: str
    locator: str
    sha256: str
    run_id: str
    evidence_class: str
    authenticated_by_utility: bool = False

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
            self.authenticated_by_utility, "evidence_ref.authenticated_by_utility"
        )
        if auth and ev_class != "authenticated_utility_transmission":
            raise ValueError(
                "authenticated_by_utility=True requires "
                "evidence_class='authenticated_utility_transmission'"
            )
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "locator", locator)
        object.__setattr__(self, "sha256", sha256)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "evidence_class", ev_class)
        object.__setattr__(self, "authenticated_by_utility", auth)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "path": self.path,
            "locator": self.locator,
            "sha256": self.sha256,
            "run_id": self.run_id,
            "evidence_class": self.evidence_class,
            "authenticated_by_utility": self.authenticated_by_utility,
        }


@dataclass(frozen=True)
class CandidateTransmissionSubmission:
    """Candidate transmission investment & annuity submission for runtime qualification."""

    run_id: str
    transmission_asset_id: str
    counterparty_utility: str
    investment_capex_usd: float
    annual_annuity_receipt_usd: float
    annuity_tenor_years: int
    separate_spv_entity: bool = True
    enabled: bool = DEFAULT_ENABLED
    evidence_refs: tuple[TransmissionEvidenceReference, ...] = ()
    narrative_summary: str = ""

    def __post_init__(self) -> None:
        run_id = _require_non_empty_str(self.run_id, "submission.run_id")
        asset_id = _require_non_empty_str(
            self.transmission_asset_id, "submission.transmission_asset_id"
        )
        utility = _require_non_empty_str(
            self.counterparty_utility, "submission.counterparty_utility"
        )
        capex_usd = _require_non_negative_float(
            self.investment_capex_usd, "submission.investment_capex_usd"
        )
        annuity_usd = _require_non_negative_float(
            self.annual_annuity_receipt_usd, "submission.annual_annuity_receipt_usd"
        )
        tenor_years = _require_positive_int(
            self.annuity_tenor_years, "submission.annuity_tenor_years"
        )
        separate_spv = _require_bool(
            self.separate_spv_entity, "submission.separate_spv_entity"
        )
        if not separate_spv:
            raise ValueError(
                "submission.separate_spv_entity must be True: transmission investment "
                "and annuity receipts cannot be commingled with generation SPV cash flows"
            )
        enabled = _require_bool(self.enabled, "submission.enabled")
        if type(self.narrative_summary) is not str:
            raise ValueError("submission.narrative_summary must be a string")
        refs = tuple(self.evidence_refs)
        for idx, ref in enumerate(refs):
            if type(ref) is not TransmissionEvidenceReference:
                raise ValueError(
                    f"submission.evidence_refs[{idx}] must be a "
                    "TransmissionEvidenceReference"
                )
        if self.narrative_summary.strip():
            check_no_hold_withdrawal(
                self.narrative_summary, "transmission_evidence_guard.narrative_summary"
            )
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "transmission_asset_id", asset_id)
        object.__setattr__(self, "counterparty_utility", utility)
        object.__setattr__(self, "investment_capex_usd", capex_usd)
        object.__setattr__(self, "annual_annuity_receipt_usd", annuity_usd)
        object.__setattr__(self, "annuity_tenor_years", tenor_years)
        object.__setattr__(self, "separate_spv_entity", separate_spv)
        object.__setattr__(self, "enabled", enabled)
        object.__setattr__(self, "evidence_refs", refs)


@dataclass(frozen=True)
class TransmissionEvidenceGuardResult:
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

    def __post_init__(self) -> None:
        self._verify_invariants()

    def _canonical_payload(self) -> dict[str, Any]:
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
        }

    def _verify_invariants(self) -> None:
        if (
            type(self.schema_version) is not str
            or self.schema_version != SCHEMA_VERSION
        ):
            raise ValueError(
                f"result.schema_version must equal {SCHEMA_VERSION!r}; got {self.schema_version!r}"
            )
        if type(self.status) is not str or self.status not in VALID_GUARD_STATUSES:
            raise ValueError(
                f"result.status must be one of {sorted(VALID_GUARD_STATUSES)}; got {self.status!r}"
            )
        enabled = _require_bool(self.enabled, "result.enabled")
        run_id = _require_non_empty_str(self.run_id, "result.run_id")
        bankable = _require_bool(self.bankable, "result.bankable")
        if bankable is not False:
            raise ValueError(
                "result.bankable must be False under active HOLD_UNION; forged bankable=True refused"
            )
        eligible = _require_bool(
            self.canonical_finance_eligible, "result.canonical_finance_eligible"
        )
        if type(self.hold_union) is not tuple or self.hold_union != HOLD_UNION:
            raise ValueError(
                f"result.hold_union must equal active HOLD_UNION {HOLD_UNION!r}; got {self.hold_union!r}"
            )
        notice = _require_non_empty_str(
            self.non_reliance_notice, "result.non_reliance_notice"
        )
        if notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "result.non_reliance_notice must equal canonical F5_NON_RELIANCE_NOTICE"
            )
        check_no_hold_withdrawal(
            notice, "transmission_evidence_guard.non_reliance_notice"
        )
        if type(self.owner_questions) is not tuple or not self.owner_questions:
            raise ValueError(
                "result.owner_questions must be a non-empty tuple of IntendedDecision records"
            )
        for idx, q in enumerate(self.owner_questions):
            if type(q) is not IntendedDecision:
                raise ValueError(
                    f"result.owner_questions[{idx}] must be an IntendedDecision"
                )
        if type(self.missing_requirements) is not tuple or any(
            type(m) is not str or not m.strip() for m in self.missing_requirements
        ):
            raise ValueError(
                "result.missing_requirements must be a tuple of non-empty strings"
            )
        if type(self.verified_evidence_sha256s) is not tuple or any(
            type(h) is not str or not _SHA256_HEX_RE.fullmatch(h)
            for h in self.verified_evidence_sha256s
        ):
            raise ValueError(
                "result.verified_evidence_sha256s must be a tuple of 64-char lowercase hex SHA-256 digests"
            )
        if type(self.digest_sha256) is not str or not _SHA256_HEX_RE.fullmatch(
            self.digest_sha256
        ):
            raise ValueError(
                "result.digest_sha256 must be a 64-character lowercase hex SHA-256 digest"
            )
        if self.status == "disabled_default_off":
            if (
                enabled
                or eligible
                or not self.missing_requirements
                or self.verified_evidence_sha256s
            ):
                raise ValueError(
                    "disabled_default_off status is inconsistent with enabled/eligible/evidence fields"
                )
        elif self.status == "held_pending_authenticated_transmission":
            if (
                not enabled
                or eligible
                or not self.missing_requirements
                or self.verified_evidence_sha256s
            ):
                raise ValueError(
                    "held_pending_authenticated_transmission status is inconsistent with enabled/eligible/evidence fields"
                )
        else:
            # status == "qualified_runtime_transmission"
            if (
                not enabled
                or not eligible
                or self.missing_requirements
                or not self.verified_evidence_sha256s
            ):
                raise ValueError(
                    "qualified_runtime_transmission requires enabled=True, canonical_finance_eligible=True, "
                    "empty missing_requirements, and non-empty verified_evidence_sha256s"
                )
        object.__setattr__(self, "run_id", run_id)
        expected_digest = _compute_digest(self._canonical_payload())
        if not hmac.compare_digest(self.digest_sha256, expected_digest):
            raise ValueError(
                "result.digest_sha256 does not match canonical payload digest"
            )

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        out = self._canonical_payload()
        out["digest_sha256"] = self.digest_sha256
        return out


def _build_pending_owner_questions(
    submission: CandidateTransmissionSubmission,
) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="TX-01",
            decision_question=(
                f"Confirm authenticated utility/concession capex basis "
                f"(${submission.investment_capex_usd:,.2f} USD) and asset boundary "
                f"for {submission.transmission_asset_id} with {submission.counterparty_utility} "
                f"(#2234)."
            ),
            decision_owner_role="Owner / Transmission & Utility Lead",
        ),
        IntendedDecision(
            decision_id="TX-02",
            decision_question=(
                f"Confirm contractual annuity receipt schedule "
                f"(${submission.annual_annuity_receipt_usd:,.2f} USD/yr over "
                f"{submission.annuity_tenor_years} years) and payment entitlement (#2234)."
            ),
            decision_owner_role="Role A / Commercial & Finance Owner",
        ),
        IntendedDecision(
            decision_id="TX-03",
            decision_question=(
                f"Confirm separate SPV ledger isolation and no double counting with "
                f"generation WBS/debt for run {submission.run_id} (#2226, #2234)."
            ),
            decision_owner_role="Role B / Accounting & Assurance",
        ),
    )


def _build_qualified_owner_questions(
    submission: CandidateTransmissionSubmission,
) -> tuple[IntendedDecision, ...]:
    return (
        IntendedDecision(
            decision_id="TX-04",
            decision_question=(
                f"Authenticated transmission investment and annuity evidence verified "
                f"for run {submission.run_id}; confirm explicit HOLD_UNION "
                f"({', '.join(HOLD_UNION)}) disposition before circulation."
            ),
            decision_owner_role="Owner / Board Release Authority",
        ),
    )


def _compute_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def evaluate_transmission_evidence_guard(
    submission: CandidateTransmissionSubmission,
) -> TransmissionEvidenceGuardResult:
    """Evaluate a transmission investment/annuity submission against fail-closed gates."""
    if type(submission) is not CandidateTransmissionSubmission:
        raise TypeError("submission must be a CandidateTransmissionSubmission")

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
        return TransmissionEvidenceGuardResult(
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
        if ref.evidence_class == "authenticated_utility_transmission"
        and ref.authenticated_by_utility
    )

    if not authenticated_refs:
        questions = _build_pending_owner_questions(submission)
        missing = (
            "authenticated_utility_transmission_evidence_required",
            "transmission_annuity_entitlement_confirmation",
        )
        payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "held_pending_authenticated_transmission",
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
        return TransmissionEvidenceGuardResult(
            schema_version=SCHEMA_VERSION,
            status="held_pending_authenticated_transmission",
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
        "status": "qualified_runtime_transmission",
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
    return TransmissionEvidenceGuardResult(
        schema_version=SCHEMA_VERSION,
        status="qualified_runtime_transmission",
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


def require_authenticated_transmission_for_finance(
    result: TransmissionEvidenceGuardResult,
) -> None:
    """Refuse finance promotion unless authenticated transmission evidence is verified."""
    if type(result) is not TransmissionEvidenceGuardResult:
        raise TypeError("result must be a TransmissionEvidenceGuardResult")
    result._verify_invariants()
    if (
        not result.canonical_finance_eligible
        or result.status != "qualified_runtime_transmission"
        or not result.enabled
        or result.missing_requirements
        or not result.verified_evidence_sha256s
    ):
        raise PermissionError(
            f"Transmission evidence not qualified for canonical finance reliance "
            f"(status={result.status}, missing={list(result.missing_requirements)})"
        )
