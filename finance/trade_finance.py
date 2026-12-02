"""Advisory procurement payment-security and supplier-credit ledger (#2060).

This standalone screen does not alter project CAPEX, debt or covenant metrics.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from itertools import product
from math import isfinite
from typing import Sequence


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

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, Instrument):
            raise ValueError("instrument must be an Instrument")
        if not isinstance(self.eligibility_verified, bool):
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
        if self.eligibility_verified and not self.evidence_ref.strip():
            raise ValueError("verified eligibility requires an evidence reference")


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


def evaluate(terms: Terms, *, require_verified: bool = False) -> Screen:
    """Calculate ACT/365 simple fees and a conservative gross collateral ledger."""
    if require_verified and not terms.eligibility_verified:
        raise ValueError("transaction eligibility is not verified")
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
            )
        )
        for fee, margin, expiry in product(
            confirmation_annual_pcts, margin_pcts, expiry_days
        )
    )
