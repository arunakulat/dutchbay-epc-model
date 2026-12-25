"""The equipment cost line behind a trade-finance assessment, and placeholders sized to it.

Every scenario uses the same rules (#2698). The assessment prices one procurement, so it
needs the scenario's own cost line for that equipment. A scenario that states no such line
is refused with the reason. A placeholder quotation carries no price of its own: its
shipment is a declared share of the line, and every other placeholder amount is a share of
the shipment.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Final

from finance.capex_price_basis import refuse_unapplied_price_basis
from finance.trade_finance import SyntheticQuote

#: The loan's own fees sit in the capital cost too, but a letter of credit buys equipment.
FINANCING_FEES_LINE: Final = "financing_fees_usd"

BACK_TO_BACK_SETTINGS: Final = frozenset(
    {
        "upstream_fee_pct",
        "downstream_fee_pct",
        "intermediary_margin_pct",
        "release_day",
    }
)
FUNDED_CREDIT_SETTINGS: Final = frozenset(
    {"draw_pct", "annual_interest_pct", "maturity_day", "funding_fee_pct_of_draw"}
)


class EquipmentLineError(ValueError):
    """The scenario states no usable cost for the equipment being bought."""


@dataclass(frozen=True, slots=True)
class EquipmentLine:
    """One line of ``capex.breakdown``, in the USD that the engine finances."""

    key: str
    usd: float


def _lines(config: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return ``capex.breakdown``, or refuse a scenario that has none."""
    capex = next(
        (v for k, v in config.items() if isinstance(k, str) and k.lower() == "capex"),
        None,
    )
    if not isinstance(capex, Mapping):
        raise EquipmentLineError(
            "the scenario states no capital cost, so there is no equipment to finance"
        )
    breakdown = capex.get("breakdown")
    if not isinstance(breakdown, Mapping):
        raise EquipmentLineError(
            "the scenario states its capital cost as one total and has no "
            "capex.breakdown, so the cost of the equipment is not known. Add the "
            "breakdown to assess trade finance"
        )
    return breakdown


def equipment_line(config: Mapping[str, Any], key: str) -> EquipmentLine:
    """Return the scenario's cost line ``key``, or refuse with the reason."""
    refuse_unapplied_price_basis(config, "finance.trade_finance_procurement")
    if key == FINANCING_FEES_LINE:
        raise EquipmentLineError(
            f"{FINANCING_FEES_LINE} holds the loan's own fees, not equipment"
        )
    breakdown = _lines(config)
    if key not in breakdown:
        others = sorted(str(k) for k in breakdown if k != FINANCING_FEES_LINE)
        raise EquipmentLineError(
            f"capex.breakdown has no line {key!r}, so the cost of the equipment is not "
            f"known. Its lines are: {', '.join(others)}"
        )
    raw = breakdown[key]
    if (
        isinstance(raw, bool)
        or not isinstance(raw, (int, float))
        or not math.isfinite(raw)
        or raw <= 0
    ):
        raise EquipmentLineError(
            f"capex.breakdown.{key} must be a cost above zero, got {raw!r}"
        )
    return EquipmentLine(key, float(raw))


def share_usd(pct: Any, of_usd: float, name: str) -> float:
    """Return ``pct`` percent of an amount, to the cent."""
    if (
        isinstance(pct, bool)
        or not isinstance(pct, (int, float))
        or not 0 <= pct <= 100
    ):
        raise ValueError(f"{name} must be a percentage from 0 to 100, got {pct!r}")
    return float(round(of_usd * pct / 100, 2))


def size_placeholder(
    quote: SyntheticQuote, line: EquipmentLine, shipment_pct_of_line: Any
) -> SyntheticQuote:
    """Return the synthetic quotation for a shipment that is a share of ``line``."""
    shipment = share_usd(shipment_pct_of_line, line.usd, "shipment_pct_of_line")
    if shipment <= 0:
        raise ValueError(f"the placeholder shipment on {line.key} is zero")
    return replace(quote, terms=replace(quote.terms, principal_usd=shipment))


def _settings(raw: Any, expected: frozenset[str], name: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping) or set(raw) != expected:
        raise ValueError(f"{name} must state exactly {sorted(expected)}")
    return raw


def back_to_back_amounts(raw: Any, shipment_usd: float) -> dict[str, Any]:
    """Turn the back-to-back shares into the amounts for this shipment."""
    cfg = _settings(raw, BACK_TO_BACK_SETTINGS, "back_to_back")
    return {
        "upstream_fee_usd": share_usd(
            cfg["upstream_fee_pct"], shipment_usd, "upstream_fee_pct"
        ),
        "downstream_fee_usd": share_usd(
            cfg["downstream_fee_pct"], shipment_usd, "downstream_fee_pct"
        ),
        "intermediary_margin_usd": share_usd(
            cfg["intermediary_margin_pct"], shipment_usd, "intermediary_margin_pct"
        ),
        "release_day": cfg["release_day"],
    }


def funded_credit_amounts(raw: Any, shipment_usd: float) -> dict[str, Any]:
    """Turn the funded-credit shares into the amounts for this shipment."""
    cfg = _settings(raw, FUNDED_CREDIT_SETTINGS, "funded_credit")
    draw = share_usd(cfg["draw_pct"], shipment_usd, "draw_pct")
    return {
        "draw_usd": draw,
        "annual_interest_pct": cfg["annual_interest_pct"],
        "maturity_day": cfg["maturity_day"],
        "funding_fee_usd": share_usd(
            cfg["funding_fee_pct_of_draw"], draw, "funding_fee_pct_of_draw"
        ),
    }


__all__ = [
    "EquipmentLine",
    "EquipmentLineError",
    "back_to_back_amounts",
    "equipment_line",
    "funded_credit_amounts",
    "share_usd",
    "size_placeholder",
]
