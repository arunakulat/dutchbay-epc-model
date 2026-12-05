"""Independent statutory arithmetic oracles, not runtime rules or legal admission."""

from __future__ import annotations

from datetime import date
from fractions import Fraction


def _nonnegative(*values: Fraction) -> None:
    if any(not isinstance(v, Fraction) or v < 0 for v in values):
        raise ValueError("nonnegative exact rational amounts required")


def new_undertaking_eca_band(
    total_usd: Fraction, assessment_start: date, *, northern: bool
) -> Fraction | None:
    """Second Schedule para 1(2), (2A), (3), (4): threshold screen only.

    None means no band in this narrow oracle; not an eligibility determination.
    Investment completion, ownership/use, qualifying person, timing, election,
    non-stacking and separate ECA-loss provisions require further admission.
    """
    _nonnegative(total_usd)
    if (
        type(assessment_start) is not date
        or (assessment_start.month, assessment_start.day) != (4, 1)
        or type(northern) is not bool
    ):
        raise ValueError("explicit April assessment year and region required")
    if assessment_start < date(2018, 4, 1):
        raise ValueError("historical law outside this screen")
    if total_usd > 3_000_000:
        return (
            Fraction(2)
            if northern
            else Fraction(3, 2) if total_usd > 100_000_000 else Fraction(1)
        )
    if assessment_start >= date(2026, 4, 1) and total_usd > 250_000:
        return Fraction(1)
    return None


def financial_cost_current_limit(
    cost: Fraction, instruments: Fraction, capital_and_reserves: Fraction
) -> tuple[Fraction, Fraction]:
    """Section 18(2)(b) ordinary current-year cap; no carryforward computation."""
    _nonnegative(cost, instruments, capital_and_reserves)
    if instruments <= 0:
        raise ValueError("explicit positive financial instrument base required")
    deductible = min(cost, cost * 4 * capital_and_reserves / instruments)
    return deductible, cost - deductible


def import_value_and_cost(
    cif: Fraction,
    duty: Fraction,
    cess: Fraction,
    pal: Fraction,
    excise: Fraction,
    surcharge: Fraction,
    vat_rate: Fraction,
    sscl_rate: Fraction,
    recoverable_vat_share: Fraction,
) -> dict[str, Fraction]:
    """Unconditional ad-valorem arithmetic on declared payable levy amounts.

    VAT Act s6 and SSCL import valuation; Customs guide pp11–12.
    No customs classification, valuation FX, relief, suspension or statutory
    entitlement inferred. No unit-based duties or special commodity levy.
    """
    _nonnegative(
        cif,
        duty,
        cess,
        pal,
        excise,
        surcharge,
        vat_rate,
        sscl_rate,
        recoverable_vat_share,
    )
    if any(v > 1 for v in (vat_rate, sscl_rate, recoverable_vat_share)):
        raise ValueError("rates and recoverable share must be in [0,1]")
    other = duty + cess + pal + excise + surcharge
    base = cif * Fraction(11, 10) + other
    vat = base * vat_rate
    sscl = base * sscl_rate
    recoverable = vat * recoverable_vat_share
    return {
        "tax_base": base,
        "vat": vat,
        "sscl": sscl,
        "recoverable_vat": recoverable,
        "gross_cash": cif + other + vat + sscl,
        "cost_excluding_recoverable_vat": cif + other + vat + sscl - recoverable,
    }
