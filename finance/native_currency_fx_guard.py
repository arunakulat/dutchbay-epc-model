"""Default-off runtime native-currency and FX-mismatch guard (#1629).

Collects candidate native-currency project-cost inputs (original currency,
amount, and price date for CAPEX, OPEX, and equipment, plus FX rate, source,
and date) and authenticated runtime evidence references (``path``,
``locator``, ``sha256``), emits structured ``IntendedDecision``-style owner
questions (``Q-FX-01``..``Q-FX-04``), rejects silent USD/LKR currency mixing or
unauthenticated FX quotations, and enforces ``bankable=False`` + ``HOLD_UNION``
(``check_no_hold_withdrawal``) until authenticated runtime evidence is
submitted.

Verification proves intake-guard enforcement ONLY; it never manufactures FX
quotations, converts canonical scenario baselines, lifts active HOLDs
(HOLD-79-80, HOLD-1110, TEST-02), or grants independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

MANDATORY_HOLD_GATES: Final[tuple[str, ...]] = (
    "HOLD-79-80",
    "HOLD-1110",
    "TEST-02",
)
ALLOWED_CURRENCIES: Final[frozenset[str]] = frozenset({"", "USD", "LKR"})
REQUIRED_FX_EVIDENCE_KEYS: Final[tuple[str, ...]] = (
    "capex_currency_basis",
    "opex_currency_basis",
    "equipment_currency_basis",
    "fx_quotation_source",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str, str]]] = {
    "capex_currency_basis": (
        "Q-FX-01",
        "Confirm authenticated CAPEX original currency, amount, price date, and FX conversion basis.",
        "Project Owner / Cost Estimator",
    ),
    "opex_currency_basis": (
        "Q-FX-02",
        "Confirm authenticated OPEX original currency, amount, price date, and LKR/USD separation.",
        "Project Owner / Operations Controller",
    ),
    "equipment_currency_basis": (
        "Q-FX-03",
        "Confirm authenticated equipment pricing currency, quotation date, and vendor source.",
        "Project Owner / EPC Procurement Lead",
    ),
    "fx_quotation_source": (
        "Q-FX-04",
        "Confirm authenticated LKR/USD FX rate, central-bank/dealer source, and quotation date.",
        "Project Owner / Treasury Lead",
    ),
}


class NativeCurrencyFxGuardError(ValueError):
    """Raised when native-currency or FX inputs violate the runtime guard."""


def _validate_notice_with_holds(notice: str, surface: str) -> None:
    if not notice.strip():
        raise NativeCurrencyFxGuardError(
            f"{surface}: non-reliance notice must be non-empty"
        )
    check_no_hold_withdrawal(notice, surface)
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise NativeCurrencyFxGuardError(
            f"{surface}: notice missing HOLD_UNION tokens: {', '.join(missing_tokens)}"
        )


def _check_finite_non_negative(value: float | None, field_name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NativeCurrencyFxGuardError(f"{field_name} must be a real number")
    if not math.isfinite(float(value)) or float(value) < 0.0:
        raise NativeCurrencyFxGuardError(
            f"{field_name} must be finite and non-negative, got {value!r}"
        )


@dataclass(frozen=True, slots=True)
class NativeCurrencyCandidate:
    """Default-off candidate native-currency and FX inputs awaiting evidence."""

    enabled: bool = False
    capex_original_currency: Literal["", "USD", "LKR"] = ""
    capex_original_amount: float | None = None
    capex_price_date: str = ""
    opex_original_currency: Literal["", "USD", "LKR"] = ""
    opex_original_amount: float | None = None
    opex_price_date: str = ""
    equipment_original_currency: Literal["", "USD", "LKR"] = ""
    equipment_original_amount: float | None = None
    equipment_price_date: str = ""
    fx_rate_lkr_per_usd: float | None = None
    fx_source: str = ""
    fx_rate_date: str = ""
    notice: str = F5_NON_RELIANCE_NOTICE

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise NativeCurrencyFxGuardError("enabled must be a bool")
        for cur_name, cur_val in (
            ("capex_original_currency", self.capex_original_currency),
            ("opex_original_currency", self.opex_original_currency),
            ("equipment_original_currency", self.equipment_original_currency),
        ):
            if cur_val not in ALLOWED_CURRENCIES:
                raise NativeCurrencyFxGuardError(f"Unsupported {cur_name}: {cur_val!r}")
        _check_finite_non_negative(self.capex_original_amount, "capex_original_amount")
        _check_finite_non_negative(self.opex_original_amount, "opex_original_amount")
        _check_finite_non_negative(
            self.equipment_original_amount, "equipment_original_amount"
        )
        if self.fx_rate_lkr_per_usd is not None:
            if isinstance(self.fx_rate_lkr_per_usd, bool) or not isinstance(
                self.fx_rate_lkr_per_usd, (int, float)
            ):
                raise NativeCurrencyFxGuardError(
                    "fx_rate_lkr_per_usd must be a real number"
                )
            if (
                not math.isfinite(float(self.fx_rate_lkr_per_usd))
                or float(self.fx_rate_lkr_per_usd) <= 0.0
            ):
                raise NativeCurrencyFxGuardError(
                    "fx_rate_lkr_per_usd must be finite and > 0"
                )

        uses_lkr = "LKR" in (
            self.capex_original_currency,
            self.opex_original_currency,
            self.equipment_original_currency,
        )
        if self.enabled and uses_lkr:
            if self.fx_rate_lkr_per_usd is None:
                raise NativeCurrencyFxGuardError(
                    "LKR cost inputs require explicit fx_rate_lkr_per_usd when enabled=True"
                )
            if not self.fx_source.strip() or not self.fx_rate_date.strip():
                raise NativeCurrencyFxGuardError(
                    "LKR cost inputs require non-empty fx_source and fx_rate_date when enabled=True"
                )
        _validate_notice_with_holds(self.notice, "native_currency_candidate.notice")


@dataclass(frozen=True, slots=True)
class NativeCurrencyEvidenceRef:
    """Authenticated evidence reference for one mandatory #1629 FX/cost key."""

    evidence_key: Literal[
        "capex_currency_basis",
        "opex_currency_basis",
        "equipment_currency_basis",
        "fx_quotation_source",
    ]
    evidenced: bool
    path: str = ""
    locator: str = ""
    sha256: str = ""
    owner_approved: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.evidence_key not in REQUIRED_FX_EVIDENCE_KEYS:
            raise NativeCurrencyFxGuardError(
                f"Unsupported evidence_key: {self.evidence_key!r}"
            )
        if not isinstance(self.evidenced, bool) or not isinstance(
            self.owner_approved, bool
        ):
            raise NativeCurrencyFxGuardError(
                "evidenced and owner_approved must be booleans"
            )
        if self.evidenced or self.owner_approved:
            if not self.path.strip():
                raise NativeCurrencyFxGuardError(
                    f"{self.evidence_key} requires a non-empty path when evidenced or approved"
                )
            if not self.locator.strip():
                raise NativeCurrencyFxGuardError(
                    f"{self.evidence_key} requires a non-empty locator when evidenced or approved"
                )
            if not _HEX64_RE.fullmatch(self.sha256):
                raise NativeCurrencyFxGuardError(
                    f"{self.evidence_key} requires a 64-char lowercase hex sha256"
                )
        if self.note.strip():
            check_no_hold_withdrawal(
                self.note, f"native_currency_evidence:{self.evidence_key}"
            )


@dataclass(frozen=True, slots=True)
class NativeCurrencyOwnerQuestion:
    """Structured IntendedDecision-style question surfaced to the owner."""

    decision_id: str
    evidence_key: str
    decision_question: str
    decision_owner_role: str
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class NativeCurrencyFxReceipt:
    """Immutable read-only receipt from the runtime native-currency FX guard."""

    schema_version: str
    evidence_count_satisfied: int
    all_evidence_verified: bool
    bankable: bool
    fx_mismatch_detected: bool
    owner_questions: tuple[NativeCurrencyOwnerQuestion, ...]
    preserved_hold_union: tuple[str, ...]
    preserved_hold_gates: tuple[str, ...]
    non_reliance_notice: str
    guard_sha256: str


def evaluate_native_currency_fx_guard(
    candidate: NativeCurrencyCandidate,
    evidence_refs: Sequence[NativeCurrencyEvidenceRef] = (),
    *,
    require_authenticated_evidence: bool = True,
    claim_bankable: bool = False,
) -> NativeCurrencyFxReceipt:
    """Verify #1629 native-currency & FX evidence and emit owner questions.

    Args:
        candidate: Default-off ``NativeCurrencyCandidate`` inputs.
        evidence_refs: Optional sequence of authenticated ``NativeCurrencyEvidenceRef``.
        require_authenticated_evidence: When ``True`` (default), refuses
            ``candidate.enabled=True`` unless all 4 evidence items are
            evidenced and owner-approved.
        claim_bankable: Must remain ``False`` while ``HOLD_UNION`` is active;
            passing ``True`` fails closed.
    """
    if not isinstance(candidate, NativeCurrencyCandidate):
        raise NativeCurrencyFxGuardError(
            "candidate must be a NativeCurrencyCandidate instance"
        )
    if claim_bankable:
        raise NativeCurrencyFxGuardError(
            "Cannot claim bankable=True while HOLD_UNION "
            f"({', '.join(HOLD_UNION)}) is active"
        )

    by_key: dict[str, NativeCurrencyEvidenceRef] = {}
    for item in evidence_refs:
        if not isinstance(item, NativeCurrencyEvidenceRef):
            raise NativeCurrencyFxGuardError(
                "evidence_refs entries must be NativeCurrencyEvidenceRef instances"
            )
        if item.evidence_key in by_key:
            raise NativeCurrencyFxGuardError(
                f"Duplicate evidence_key in evidence_refs: {item.evidence_key!r}"
            )
        by_key[item.evidence_key] = item

    questions: list[NativeCurrencyOwnerQuestion] = []
    satisfied = 0
    for key in REQUIRED_FX_EVIDENCE_KEYS:
        qid, qtext, owner_role = _QUESTION_TEMPLATES[key]
        record = by_key.get(key)
        if record is None:
            questions.append(
                NativeCurrencyOwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Authenticated native-currency/FX evidence reference is missing.",
                )
            )
        elif not record.evidenced:
            questions.append(
                NativeCurrencyOwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Currency/FX input is not backed by evidenced source data.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                NativeCurrencyOwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Currency/FX evidence awaits explicit owner approval.",
                )
            )
        else:
            satisfied += 1

    all_verified = satisfied == len(REQUIRED_FX_EVIDENCE_KEYS)
    if not all_verified and require_authenticated_evidence and candidate.enabled:
        raise NativeCurrencyFxGuardError(
            f"Native-currency/FX activation refused: only {satisfied}/4 evidence items verified "
            f"({len(questions)} open owner questions)"
        )

    _validate_notice_with_holds(
        candidate.notice, "native_currency_fx_receipt.non_reliance_notice"
    )

    currencies = {
        c
        for c in (
            candidate.capex_original_currency,
            candidate.opex_original_currency,
            candidate.equipment_original_currency,
        )
        if c
    }
    fx_mismatch_detected = ("LKR" in currencies) and (
        candidate.fx_rate_lkr_per_usd is None
        or not candidate.fx_source.strip()
        or not candidate.fx_rate_date.strip()
    )

    canonical_payload = {
        "schema_version": "native_currency.fx_guard.v1",
        "enabled": candidate.enabled,
        "satisfied": satisfied,
        "all_verified": all_verified,
        "bankable": False,
        "fx_mismatch_detected": fx_mismatch_detected,
        "evidence": [
            {
                "evidence_key": key,
                "path": by_key[key].path if key in by_key else "",
                "locator": by_key[key].locator if key in by_key else "",
                "sha256": by_key[key].sha256 if key in by_key else "",
                "approved": by_key[key].owner_approved if key in by_key else False,
            }
            for key in REQUIRED_FX_EVIDENCE_KEYS
        ],
        "hold_union": list(HOLD_UNION),
        "holds": list(MANDATORY_HOLD_GATES),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return NativeCurrencyFxReceipt(
        schema_version="native_currency.fx_guard.v1",
        evidence_count_satisfied=satisfied,
        all_evidence_verified=all_verified,
        bankable=False,
        fx_mismatch_detected=fx_mismatch_detected,
        owner_questions=tuple(questions),
        preserved_hold_union=HOLD_UNION,
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        non_reliance_notice=candidate.notice,
        guard_sha256=digest,
    )
