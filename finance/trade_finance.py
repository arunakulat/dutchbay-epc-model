"""Advisory procurement payment-security and supplier-credit ledger (#2060).

This standalone screen does not alter project CAPEX, debt or covenant metrics.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, replace
from datetime import date
from enum import Enum
from itertools import product
from math import isfinite
from pathlib import Path
from typing import Any, Sequence

from analytics.audit_evidence_admission import refuse_unbound
from finance.trade_finance_evidence_guard import GATE_ID as _TF_GATE_ID
from finance.trade_finance_evidence_guard import (
    REQUIRED_QUOTE_CATEGORIES,
    TradeFinanceEvidenceReceipt,
)

MAX_SYNTHETIC_QUOTE_BYTES = 64 * 1024
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class Instrument(str, Enum):
    """Supported economic structures; a guarantee is not a loan."""

    LC = "lc"
    CONFIRMED_LC = "confirmed_lc"
    INTERMEDIATED_LC = "intermediated_lc"
    GUARANTEE = "guarantee"
    SBLC = "sblc"
    BACK_TO_BACK_LC = "back_to_back_lc"
    SUPPLIER_CREDIT = "supplier_credit"
    MULTILATERAL_LC = "multilateral_lc"


class EvidenceKind(str, Enum):
    """Provenance classification, not independent authentication."""

    UNSPECIFIED = "UNSPECIFIED"
    OWNER_AUTHORIZED_SYNTHETIC = "OWNER_AUTHORIZED_SYNTHETIC"
    #: At least one bank quotation was supplied, but nobody has authenticated it.
    SUPPLIED_NOT_AUTHENTICATED = "SUPPLIED_NOT_AUTHENTICATED"
    EXTERNAL_BANK_AUTHENTICATED = "EXTERNAL_BANK_AUTHENTICATED"


@dataclass(frozen=True)
class Terms:
    """Explicit USD-equivalent terms; percentages use 0–100 units.

    Day zero is issuance, shipment is the ordinary payment date, and
    settlement is the actual buyer payment date. Fees are paid at issuance.
    Collateral is assumed fully returned, not applied to settlement.
    """

    instrument: Instrument
    principal_usd: float
    shipment_day: int
    settlement_day: int
    expiry_day: int
    release_day: int
    security_pct: float
    margin_pct: float
    issuance_fee_pct: float
    confirmation_fee_annual_pct: float
    intermediary_fee_pct: float
    fixed_fee_usd: float
    supplier_interest_annual_pct: float
    fx_issue_lkr_per_usd: float
    fx_settle_lkr_per_usd: float
    fx_release_lkr_per_usd: float
    evidence_ref: str = ""
    eligibility_verified: bool = False
    evidence_kind: EvidenceKind = EvidenceKind.UNSPECIFIED
    verification_receipt: TradeFinanceEvidenceReceipt | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, Instrument):
            raise ValueError("instrument must be an Instrument")
        if type(self.eligibility_verified) is not bool:
            raise ValueError("eligibility_verified must be boolean")
        for name in (
            "principal_usd",
            "fixed_fee_usd",
            "issuance_fee_pct",
            "confirmation_fee_annual_pct",
            "intermediary_fee_pct",
            "supplier_interest_annual_pct",
            "security_pct",
            "margin_pct",
            "fx_issue_lkr_per_usd",
            "fx_settle_lkr_per_usd",
            "fx_release_lkr_per_usd",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be numeric")
            if not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")
        if (
            min(
                self.principal_usd,
                self.fx_issue_lkr_per_usd,
                self.fx_settle_lkr_per_usd,
                self.fx_release_lkr_per_usd,
            )
            <= 0
        ):
            raise ValueError("principal and FX rates must be positive")
        if max(self.security_pct, self.margin_pct) > 100:
            raise ValueError("security and cash margin cannot exceed 100 percent")
        for day in (
            self.shipment_day,
            self.settlement_day,
            self.expiry_day,
            self.release_day,
        ):
            if type(day) is not int or day < 0:
                raise ValueError("days must be non-negative integers")
        if (
            not self.shipment_day
            <= self.settlement_day
            <= self.expiry_day
            <= self.release_day
        ):
            raise ValueError("require shipment <= settlement <= expiry <= release")
        if self.instrument is Instrument.SUPPLIER_CREDIT:
            if self.security_pct or self.margin_pct or self.confirmation_fee_annual_pct:
                raise ValueError(
                    "unsecured supplier credit cannot include security or margin"
                )
        elif (
            self.supplier_interest_annual_pct
            or self.settlement_day != self.shipment_day
        ):
            raise ValueError(
                "deferred funding requires a separate funded-credit contract"
            )
        if not self.security_pct and (
            self.margin_pct or self.confirmation_fee_annual_pct
        ):
            raise ValueError("security fees and margin require positive security")
        if not isinstance(self.evidence_ref, str):
            raise ValueError("evidence_ref must be a string")
        if not isinstance(self.evidence_kind, EvidenceKind):
            raise ValueError("invalid evidence kind")
        if self.evidence_kind is EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC:
            if not self.evidence_ref.startswith("TF-SYN-"):
                raise ValueError("synthetic evidence requires a TF-SYN reference")
        if self.evidence_kind is EvidenceKind.SUPPLIED_NOT_AUTHENTICATED:
            if not self.evidence_ref.startswith("TF-QTE-"):
                raise ValueError("supplied quotations require a TF-QTE reference")
        if self.verification_receipt is not None and not isinstance(
            self.verification_receipt, TradeFinanceEvidenceReceipt
        ):
            raise ValueError(
                "verification_receipt must be a TradeFinanceEvidenceReceipt or None"
            )
        if self.eligibility_verified:
            if (
                self.evidence_kind is not EvidenceKind.EXTERNAL_BANK_AUTHENTICATED
                or not self.evidence_ref.strip()
                or self.evidence_ref.strip().upper().startswith(("TF-SYN-", "TF-QTE-"))
                or self.verification_receipt is None
                or self.verification_receipt.all_quotations_verified is not True
                or self.verification_receipt.satisfied_categories
                != len(REQUIRED_QUOTE_CATEGORIES)
                or self.evidence_ref.strip() != self.verification_receipt.guard_sha256
                or refuse_unbound(
                    self.verification_receipt.bound_evidence,
                    gate=_TF_GATE_ID,
                    evidence_keys=REQUIRED_QUOTE_CATEGORIES,
                    facts={},
                )
                is not None
            ):
                raise ValueError(
                    "verified eligibility requires authenticated external bank evidence "
                    "bound to a verified TradeFinanceEvidenceReceipt (#2679)"
                )


@dataclass(frozen=True)
class CashEvent:
    """Signed buyer cash movement; restricted cash is not a procurement cost."""

    day: int
    kind: str
    cash_usd: float
    cash_lkr: float


@dataclass(frozen=True)
class Screen:
    """Economic totals and signed cash events, not an executable bank quote."""

    instrument: Instrument
    eligibility_verified: bool
    evidence_ref: str
    face_security_usd: float
    peak_restricted_cash_usd: float
    fees_usd: float
    supplier_interest_usd: float
    incremental_cost_usd: float
    events: tuple[CashEvent, ...]
    evidence_kind: EvidenceKind = EvidenceKind.UNSPECIFIED
    scenario_eligible: bool = False


def evaluate(
    terms: Terms,
    *,
    require_verified: bool = False,
    verification_receipt: TradeFinanceEvidenceReceipt | None = None,
) -> Screen:
    """Calculate ACT/365 simple fees and a conservative gross collateral ledger."""
    if type(require_verified) is not bool:
        raise ValueError("require_verified must be boolean")
    effective_receipt = (
        verification_receipt
        if verification_receipt is not None
        else terms.verification_receipt
    )
    if require_verified:
        if (
            not terms.eligibility_verified
            or terms.evidence_kind is not EvidenceKind.EXTERNAL_BANK_AUTHENTICATED
            or not isinstance(effective_receipt, TradeFinanceEvidenceReceipt)
            or effective_receipt.all_quotations_verified is not True
            or effective_receipt.satisfied_categories != len(REQUIRED_QUOTE_CATEGORIES)
            or terms.evidence_ref.strip() != effective_receipt.guard_sha256
            or refuse_unbound(
                effective_receipt.bound_evidence,
                gate=_TF_GATE_ID,
                evidence_keys=REQUIRED_QUOTE_CATEGORIES,
                facts={},
            )
            is not None
        ):
            raise ValueError(
                "transaction eligibility is not verified by a bound TradeFinanceEvidenceReceipt"
            )
    face = terms.principal_usd * terms.security_pct / 100
    margin = face * terms.margin_pct / 100
    fees = (
        terms.principal_usd
        * (terms.issuance_fee_pct + terms.intermediary_fee_pct)
        / 100
        + face * terms.confirmation_fee_annual_pct / 100 * terms.expiry_day / 365
        + terms.fixed_fee_usd
    )
    interest = (
        terms.principal_usd
        * terms.supplier_interest_annual_pct
        / 100
        * (terms.settlement_day - terms.shipment_day)
        / 365
    )
    events = (
        CashEvent(0, "fees", -fees, -fees * terms.fx_issue_lkr_per_usd),
        CashEvent(0, "margin_post", -margin, -margin * terms.fx_issue_lkr_per_usd),
        CashEvent(
            terms.settlement_day,
            "supplier_principal",
            -terms.principal_usd,
            -terms.principal_usd * terms.fx_settle_lkr_per_usd,
        ),
        CashEvent(
            terms.settlement_day,
            "supplier_interest",
            -interest,
            -interest * terms.fx_settle_lkr_per_usd,
        ),
        CashEvent(
            terms.release_day,
            "margin_release",
            margin,
            margin * terms.fx_release_lkr_per_usd,
        ),
    )
    if not all(
        isfinite(value)
        for event in events
        for value in (event.cash_usd, event.cash_lkr)
    ):
        raise ValueError("cash ledger overflow")
    if not isfinite(fees + interest):
        raise ValueError("incremental cost overflow")
    return Screen(
        terms.instrument,
        terms.eligibility_verified,
        terms.evidence_ref,
        face,
        margin,
        fees,
        interest,
        fees + interest,
        events,
        terms.evidence_kind,
    )


def sensitivity(
    terms: Terms,
    confirmation_annual_pcts: Sequence[float],
    margin_pcts: Sequence[float],
    expiry_days: Sequence[int],
) -> tuple[Screen, ...]:
    """Evaluate a deterministic Cartesian grid, retaining release lag.

    Invalid combinations fail instead of silently dropping cases. Changed
    terms are hypothetical; original transaction eligibility does not transfer.
    """
    if not confirmation_annual_pcts or not margin_pcts or not expiry_days:
        raise ValueError("sensitivity axes must be non-empty")
    return tuple(
        evaluate(
            replace(
                terms,
                confirmation_fee_annual_pct=fee,
                margin_pct=margin,
                expiry_day=expiry,
                release_day=expiry + terms.release_day - terms.expiry_day,
                eligibility_verified=False,
                evidence_ref="",
                evidence_kind=EvidenceKind.UNSPECIFIED,
                verification_receipt=None,
            )
        )
        for fee, margin, expiry in product(
            confirmation_annual_pcts, margin_pcts, expiry_days
        )
    )


@dataclass(frozen=True)
class SyntheticQuote:
    """Owner-authorized hypothetical offer; never an actual bank commitment."""

    quote_id: str
    quote_date: date
    valid_until: date
    assumed_eligible: bool
    authorization_ref: str
    terms: Terms

    def __post_init__(self) -> None:
        if not isinstance(self.quote_id, str) or not self.quote_id.startswith(
            "TF-SYN-"
        ):
            raise ValueError("synthetic quote ID must start TF-SYN-")
        if type(self.quote_date) is not date or type(self.valid_until) is not date:
            raise ValueError("quote dates must be strict date objects, not datetime")
        if self.valid_until < self.quote_date:
            raise ValueError("quote validity precedes issuance")
        if type(self.assumed_eligible) is not bool:
            raise ValueError("assumed eligibility must be boolean")
        if (
            not isinstance(self.authorization_ref, str)
            or not self.authorization_ref.strip()
        ):
            raise ValueError("owner authorization reference required")
        if (
            self.terms.evidence_kind is not EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC
            or self.terms.eligibility_verified
            or self.terms.evidence_ref != self.quote_id
        ):
            raise ValueError("synthetic quote provenance mismatch")


def _strict_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key in synthetic quote: {key}")
        out[key] = value
    return out


def _reject_nonfinite(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant in synthetic quote: {token}")


def _read_regular_quote_bytes(
    path: Path, *, limit: int = MAX_SYNTHETIC_QUOTE_BYTES
) -> bytes:
    if not isinstance(path, Path):
        raise ValueError("synthetic quote path must be a Path")
    if path.is_symlink():
        raise ValueError("synthetic quote symlink refused")
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    try:
        fd = os.open(path, open_flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("synthetic quote must be a regular file")
        if st.st_size == 0 or st.st_size > limit:
            raise ValueError("synthetic quote file empty or exceeds byte limit")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            data = handle.read(limit + 1)
    except ValueError:
        if fd is not None:
            os.close(fd)
        raise
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        raise ValueError("cannot read regular non-symlink synthetic quote") from exc
    if not 0 < len(data) <= limit:
        raise ValueError("synthetic quote file empty or exceeds byte limit")
    return data


def _parse_strict_iso_date(raw_value: str, field_name: str) -> date:
    if _ISO_DATE_RE.fullmatch(raw_value) is None:
        raise ValueError(f"{field_name} must use strict YYYY-MM-DD ISO format")
    return date.fromisoformat(raw_value)


def parse_synthetic_quote_bytes(data: bytes) -> SyntheticQuote:
    """Parse and validate bounded JSON quote bytes without re-reading disk."""
    if (
        not isinstance(data, (bytes, bytearray))
        or not 0 < len(data) <= MAX_SYNTHETIC_QUOTE_BYTES
    ):
        raise ValueError("synthetic quote file empty or exceeds byte limit")
    try:
        raw = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_strict_json_object,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid synthetic quote JSON") from exc
    expected = {
        "quote_id",
        "quote_date",
        "valid_until",
        "assumed_eligible",
        "authorization_ref",
        "evidence_kind",
        "issuing_bank",
        "confirming_bank",
        "beneficiary",
        "terms",
    }
    if not isinstance(raw, dict) or set(raw) != expected:
        raise ValueError("invalid synthetic quote fields")
    if raw["evidence_kind"] != EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC.value:
        raise ValueError("fixture must be explicitly synthetic")
    for key in (
        "quote_id",
        "quote_date",
        "valid_until",
        "authorization_ref",
        "issuing_bank",
        "confirming_bank",
        "beneficiary",
    ):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise ValueError(f"{key} must be a nonempty string")
    for key in ("issuing_bank", "confirming_bank", "beneficiary"):
        if not raw[key].startswith("HYPOTHETICAL:"):
            raise ValueError("synthetic parties must be marked hypothetical")
        if not raw[key].removeprefix("HYPOTHETICAL:").strip():
            raise ValueError(
                f"{key} must include a non-empty party label after HYPOTHETICAL:"
            )
    values = raw["terms"]
    expected_terms = set(Terms.__dataclass_fields__) - {
        "evidence_ref",
        "evidence_kind",
        "eligibility_verified",
        "verification_receipt",
    }
    if not isinstance(values, dict) or set(values) != expected_terms:
        raise ValueError("invalid synthetic quote terms")
    if not isinstance(values["instrument"], str):
        raise ValueError("instrument must be a string")
    terms = Terms(
        **{**values, "instrument": Instrument(values["instrument"])},
        evidence_kind=EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC,
        evidence_ref=raw["quote_id"],
        eligibility_verified=False,
    )
    return SyntheticQuote(
        raw["quote_id"],
        _parse_strict_iso_date(raw["quote_date"], "quote_date"),
        _parse_strict_iso_date(raw["valid_until"], "valid_until"),
        raw["assumed_eligible"],
        raw["authorization_ref"],
        terms,
    )


def load_synthetic_quote(path: Path) -> SyntheticQuote:
    """Load a bounded JSON fixture; reject missing, duplicate, or unsafe inputs."""
    return parse_synthetic_quote_bytes(_read_regular_quote_bytes(path))


def evaluate_synthetic_quote(quote: SyntheticQuote, *, as_of: date) -> Screen:
    """Allow scenario use only within the hypothetical offer validity window."""
    if type(as_of) is not date:
        raise ValueError("as_of must be a strict date object, not datetime")
    if not quote.quote_date <= as_of <= quote.valid_until:
        raise ValueError("synthetic quote outside validity window")
    if not quote.assumed_eligible:
        raise ValueError("synthetic bank eligibility not assumed")
    return replace(evaluate(quote.terms), scenario_eligible=True)
