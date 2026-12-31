"""How the loan's upfront fee is paid in cash at financial close (#1629).

``fees.upfront_pct`` has always entered the cost of debt that builds the discount rate. By
itself it moves no cash. The optional ``fees.upfront_paid_from`` key, next to it, says who
pays the cash:

* absent: no cash payment is modelled, as before;
* ``equity``: the shareholders pay the fee at close, on top of their share of the cost;
* ``capex_line``: the fee is already inside ``capex.breakdown.financing_fees_usd``, so no
  further cash is added.

A fee paid by the loan is refused. The loan is sized before the fee, so paying the fee from
it needs a new sizing.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from finance.debt.dsra_terms import _financing_section
from finance.debt.helpers import _case_insensitive_key, _section_case_insensitive

PAID_FROM_KEY: Final = "upfront_paid_from"
FROM_EQUITY: Final = "equity"
FROM_CAPEX_LINE: Final = "capex_line"
PAYMENT_SOURCES: Final = (FROM_EQUITY, FROM_CAPEX_LINE)
CAPEX_FEE_PATH: Final = "capex.breakdown.financing_fees_usd"
_CENT_USD: Final = 0.01  # arch01: one cent, a rounding tolerance


@dataclass(frozen=True, slots=True)
class UpfrontFeePayment:
    """The declared fee fraction, who pays it, and the key that says so."""

    fraction: float
    paid_from: str
    source: str


def _number(raw: Any, path: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{path} must be a number; got {raw!r}.")
    value = float(raw)
    if not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{path} must be finite and not negative; got {raw!r}.")
    return value


def _fees_in_capex_usd(config: Mapping[str, Any]) -> float:
    """The financing fees the scenario already carries inside its capital cost."""
    capex = _section_case_insensitive(config, "capex") or {}
    breakdown = _section_case_insensitive(capex, "breakdown") or {}
    fee_key = _case_insensitive_key(breakdown, "financing_fees_usd")
    return 0.0 if fee_key is None else _number(breakdown[fee_key], CAPEX_FEE_PATH)


def resolve_upfront_fee_payment(
    config: Mapping[str, Any],
) -> UpfrontFeePayment | None:
    """Return who pays the upfront fee in cash, or ``None`` when the scenario is silent.

    Raises:
        ValueError: If the key is misspelled in case, names a source that is not modelled,
            has no fee to pay, or would count a fee twice or not at all.
    """
    section, prefix = _financing_section(config)
    fees = section.get("fees")
    if not isinstance(fees, Mapping):
        return None
    path = f"{prefix}fees.{PAID_FROM_KEY}"
    for key in fees:
        if (
            isinstance(key, str)
            and key != PAID_FROM_KEY
            and key.strip().lower() == PAID_FROM_KEY
        ):
            raise ValueError(
                f"{prefix}fees contains non-canonical key {key!r}; use {PAID_FROM_KEY!r}."
            )
    if PAID_FROM_KEY not in fees:
        return None
    paid_from = fees[PAID_FROM_KEY]
    if paid_from == "loan":
        raise ValueError(
            f"{path} is 'loan', which the engine does not model yet: the loan is sized "
            "before the fee, so paying the fee from it needs a new sizing. Leave the key "
            f"out, or use one of {', '.join(PAYMENT_SOURCES)}."
        )
    if paid_from not in PAYMENT_SOURCES:
        raise ValueError(
            f"{path} must be one of {', '.join(PAYMENT_SOURCES)}; got {paid_from!r}."
        )
    fee_path = f"{prefix}fees.upfront_pct"
    if "upfront_pct" not in fees:
        raise ValueError(f"{path} is set but {fee_path} states no fee.")
    fraction = _number(fees["upfront_pct"], fee_path)
    if not 0.0 < fraction < 1.0:
        raise ValueError(
            f"{path} is set, so {fee_path} must be a fraction between 0 and 1 "
            f"(0.01 is 1%); got {fraction!r}."
        )
    in_capex = _fees_in_capex_usd(config)
    if paid_from == FROM_EQUITY and in_capex > 0.0:
        raise ValueError(
            f"{path} is 'equity', but {CAPEX_FEE_PATH} already puts {in_capex:,.2f} USD of "
            "financing fees in the capital cost, so the fee could be counted twice. Take "
            "the fee out of that line and set the line to 0, or use 'capex_line'."
        )
    if paid_from == FROM_CAPEX_LINE and in_capex <= 0.0:
        raise ValueError(
            f"{path} is 'capex_line', but {CAPEX_FEE_PATH} holds no fee, so nobody would "
            "pay it. State the fee there, or use 'equity'."
        )
    return UpfrontFeePayment(fraction, str(paid_from), path)


def upfront_fee_cash(
    config: Mapping[str, Any], senior_debt_usd: float
) -> tuple[float, dict[str, Any] | None]:
    """Return the extra cash equity pays at close, and the disclosure for the run.

    The fee is charged on the whole senior loan, interest capitalised during construction
    included. The model draws the whole loan, so the committed and drawn amounts are equal.

    Raises:
        ValueError: If the capital cost line that should hold the fee is smaller than it.
    """
    # Imported here because finance.capex_price_basis imports finance.debt_v14.
    from finance.capex_price_basis import refuse_unapplied_price_basis

    payment = resolve_upfront_fee_payment(config)
    if payment is None:
        return 0.0, None
    fee = payment.fraction * senior_debt_usd
    refuse_unapplied_price_basis(config, "finance.debt.upfront_fee")
    in_capex = _fees_in_capex_usd(config)
    if payment.paid_from == FROM_CAPEX_LINE and in_capex + _CENT_USD < fee:
        raise ValueError(
            f"{payment.source} is 'capex_line', but {CAPEX_FEE_PATH} is {in_capex:,.2f} "
            f"USD and the fee is {fee:,.2f} USD."
        )
    extra = fee if payment.paid_from == FROM_EQUITY else 0.0
    return extra, {
        "upfront_pct": payment.fraction,
        "charged_on_usd": round(senior_debt_usd, 2),
        "fee_usd": round(fee, 2),
        "paid_from": payment.paid_from,
        "paid_from_source": payment.source,
        "added_equity_usd": extra,
        "tax_treatment": "no_tax_relief_modelled",
    }


def equity_paid_upfront_fee_usd(debt_result: Mapping[str, Any]) -> float:
    """The fee the shareholders paid at close in this run, 0 when none is modelled."""
    funding = debt_result.get("funding")
    fee = funding.get("upfront_fee") if isinstance(funding, Mapping) else None
    if fee is None:
        return 0.0
    if not isinstance(fee, Mapping) or "added_equity_usd" not in fee:
        raise ValueError("funding.upfront_fee must state added_equity_usd")
    return _number(fee["added_equity_usd"], "funding.upfront_fee.added_equity_usd")


__all__ = [
    "PAYMENT_SOURCES",
    "UpfrontFeePayment",
    "equity_paid_upfront_fee_usd",
    "resolve_upfront_fee_payment",
    "upfront_fee_cash",
]
