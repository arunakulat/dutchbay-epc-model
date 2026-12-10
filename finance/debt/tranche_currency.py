"""Per-tranche currency of denomination and repayment (#2295 T7, slice 3).

Before this module every tranche label (``LKR``, ``USD``, ``DFI``) shared the USD model
numeraire: the "LKR" tranche was a USD amount carrying the LKR interest rate
(:mod:`finance.debt.committed_schedule` says so). A scenario can now declare, per
tranche, the currency it is denominated in and the currency it is repaid in::

    Financing_Terms:
      tranche_currency:
        LKR: {denomination: LKR, repayment_currency: LKR}

Default-off: without ``tranche_currency`` every tranche stays on the USD numeraire and
nothing changes. The modelled combinations are USD/USD for any tranche (today's
treatment) and LKR/LKR for the ``LKR`` tranche. An LKR tranche is converted to LKR at the
first operating year's ``fx_rate``, keeps the repayment profile the engine builds (each
period repays the same share of the original principal), accrues interest at its LKR rate
on its LKR balance, and has each period's service converted back to USD at that period's
``fx_rate``. Anything else (LKR denomination repaid in USD, an LKR-denominated USD or DFI
tranche, an unknown tranche or currency) is refused, naming its YAML path.

Declaring a term here makes it a scenario input, not transaction evidence: the
DutchBay F5-02 gate under #1110 is unchanged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

TRANCHE_NAMES = ("LKR", "USD", "DFI")
CURRENCIES = ("LKR", "USD")
_TRANCHE_KEYS = frozenset({"denomination", "repayment_currency"})
#: (denomination, repayment_currency) pairs the engine models, per tranche.
_MODELLED: Mapping[str, frozenset[Tuple[str, str]]] = {
    "LKR": frozenset({("USD", "USD"), ("LKR", "LKR")}),
    "USD": frozenset({("USD", "USD")}),
    "DFI": frozenset({("USD", "USD")}),
}


@dataclass(frozen=True)
class TrancheCurrency:
    """The resolved currency terms of one tranche."""

    denomination: str
    repayment_currency: str
    source: str

    @property
    def native_lkr(self) -> bool:
        return self.denomination == "LKR" and self.repayment_currency == "LKR"


def _financing_terms(params: Mapping[str, Any]) -> Tuple[str, Mapping[str, Any]]:
    for key, value in params.items():
        if str(key).lower() == "financing_terms" and isinstance(value, Mapping):
            return str(key), value
    return "Financing_Terms", {}


def resolve_tranche_currency(params: Mapping[str, Any]) -> Dict[str, TrancheCurrency]:
    """Resolve ``Financing_Terms.tranche_currency`` for every tranche.

    Each tranche not declared is USD/USD with source ``not_declared``. A declared tranche
    has source ``<section>.tranche_currency.<name>``. Malformed or unmodelled terms raise
    ``ValueError`` naming the YAML path.
    """
    section_name, section = _financing_terms(params)
    resolved = {
        name: TrancheCurrency("USD", "USD", "not_declared") for name in TRANCHE_NAMES
    }
    raw: Any = None
    declared = False
    for key, value in section.items():
        if str(key).lower() == "tranche_currency":
            raw, declared = value, True
    if not declared:
        return resolved
    base = f"{section_name}.tranche_currency"
    if not isinstance(raw, Mapping) or not raw:
        raise ValueError(
            f"{base} must be a non-empty mapping of tranche name to "
            f"{{denomination, repayment_currency}}, got {raw!r} (#2295 T7)."
        )
    for name, terms in raw.items():
        tranche = str(name).upper()
        path = f"{base}.{name}"
        if tranche not in TRANCHE_NAMES:
            raise ValueError(
                f"{path}: unknown tranche; use one of {list(TRANCHE_NAMES)} (#2295 T7)."
            )
        if not isinstance(terms, Mapping):
            raise ValueError(f"{path} must be a mapping, got {terms!r} (#2295 T7).")
        unknown = sorted(str(k) for k in terms if str(k) not in _TRANCHE_KEYS)
        if unknown:
            raise ValueError(
                f"{path} has keys {unknown} that are not modelled; use "
                f"{sorted(_TRANCHE_KEYS)} (#2295 T7)."
            )
        currencies = []
        for field in ("denomination", "repayment_currency"):
            value = terms.get(field)
            if not isinstance(value, str) or value.strip().upper() not in CURRENCIES:
                raise ValueError(
                    f"{path}.{field} must be one of {list(CURRENCIES)}, got {value!r} "
                    "(#2295 T7)."
                )
            currencies.append(value.strip().upper())
        pair = (currencies[0], currencies[1])
        if pair not in _MODELLED[tranche]:
            raise ValueError(
                f"{path}: denomination {pair[0]} repaid in {pair[1]} is not modelled for "
                f"the {tranche} tranche; modelled: "
                f"{sorted(f'{d}/{r}' for d, r in _MODELLED[tranche])} (#2295 T7)."
            )
        if resolved[tranche].source != "not_declared":
            raise ValueError(
                f"{path}: the {tranche} tranche is declared twice (#2295 T7)."
            )
        resolved[tranche] = TrancheCurrency(pair[0], pair[1], path)
    return resolved


def fx_by_debt_period(
    annual_rows: Sequence[Mapping[str, Any]],
    annual_row_debt_period_map: Sequence[Mapping[str, Any]],
    timeline_periods: int,
    bridge_debt_period: Optional[int] = None,
) -> List[Optional[float]]:
    """LKR per USD for each debt period, read from the operating rows' ``fx_rate``.

    A period mapped to an operating row takes that row's rate. The half-year bridge
    period (``bridge_debt_period``, which maps to no row) takes the first row's rate,
    and a period after the last row takes the last row's rate. Construction periods are
    ``None``: the tranche is on the USD numeraire until operations start. Refuses a row
    whose ``fx_rate`` is missing, non-finite or not positive.
    """
    rates: Dict[int, float] = {}
    for mapping in annual_row_debt_period_map:
        index = int(mapping["annual_row_index"])
        raw = annual_rows[index].get("fx_rate") if index < len(annual_rows) else None
        try:
            fx = (
                float(raw)
                if raw is not None and not isinstance(raw, bool)
                else math.nan
            )
        except (TypeError, ValueError):
            fx = math.nan
        if not math.isfinite(fx) or fx <= 0.0:
            raise ValueError(
                f"operating row {index + 1} has fx_rate {raw!r}; an LKR-denominated "
                "tranche needs a positive LKR-per-USD rate on every operating row "
                "(#2295 T7)."
            )
        rates[int(mapping["debt_period"])] = fx
    if not rates:
        raise ValueError(
            "an LKR-denominated tranche needs operating rows with fx_rate (#2295 T7)."
        )
    first_period = min(rates)
    last_period = max(rates)
    out: List[Optional[float]] = []
    for period in range(timeline_periods):
        if period in rates:
            out.append(rates[period])
        elif period > last_period:
            out.append(rates[last_period])
        elif bridge_debt_period is not None and period == int(bridge_debt_period):
            out.append(rates[first_period])
        else:
            out.append(None)
    return out


def native_lkr_schedule(
    schedule_usd: Sequence[Tuple[float, float, float]],
    principal_usd: float,
    rate: float,
    fx: Sequence[Optional[float]],
) -> Tuple[List[Tuple[float, float, float]], List[float], List[float], Dict[str, Any]]:
    """Re-express a tranche schedule built on the USD numeraire as an LKR facility.

    ``schedule_usd`` is the engine's (interest, principal, service) per debt period for
    this tranche, ``principal_usd`` its principal after IDC, ``rate`` its LKR interest
    rate and ``fx`` the LKR-per-USD rate per period (``None`` before operations).

    The principal is converted to LKR at the first operating period's rate. Each
    operating period repays the same share of the original principal the USD schedule
    repays, accrues ``rate`` on the opening LKR balance, and is converted back to USD at
    that period's rate. Construction periods are returned unchanged.

    Returns the USD-equivalent schedule, the USD-equivalent opening and closing balance
    per period, and a disclosure mapping.
    """
    operating = [i for i, value in enumerate(fx) if value is not None]
    if not operating or principal_usd <= 0.0:
        balances = [principal_usd] * len(schedule_usd)
        return list(schedule_usd), balances, balances, {}
    first = operating[0]
    fx_close = float(fx[first])  # type: ignore[arg-type]  # operating => not None
    principal_lkr = principal_usd * fx_close
    balance_lkr = principal_lkr
    out: List[Tuple[float, float, float]] = []
    opening_usd: List[float] = []
    closing_usd: List[float] = []
    interest_lkr_total = 0.0
    # USD value change of the LKR balance between periods from the move in fx_rate (a
    # translation gain when the LKR weakens): last period's closing USD value less this
    # period's opening USD value of the same LKR balance.
    translation_usd: List[float] = []
    previous_closing_usd = principal_usd
    # Walk every period the rates cover, past the end of the repayment schedule too, so
    # an unpaid LKR balance keeps its translation to the last period.
    padded = list(schedule_usd) + [(0.0, 0.0, 0.0)] * max(
        0, len(fx) - len(schedule_usd)
    )
    for period, (interest_usd, principal_paid_usd, service_usd) in enumerate(padded):
        period_fx = fx[period] if period < len(fx) else None
        if period_fx is None:
            out.append((interest_usd, principal_paid_usd, service_usd))
            opening_usd.append(principal_usd)
            closing_usd.append(principal_usd)
            translation_usd.append(0.0)
            continue
        opening_usd.append(balance_lkr / period_fx)
        translation_usd.append(previous_closing_usd - opening_usd[-1])
        share = principal_paid_usd / principal_usd
        principal_lkr_paid = min(balance_lkr, share * principal_lkr)
        interest_lkr = balance_lkr * rate
        balance_lkr -= principal_lkr_paid
        interest_lkr_total += interest_lkr
        out.append(
            (
                interest_lkr / period_fx,
                principal_lkr_paid / period_fx,
                (interest_lkr + principal_lkr_paid) / period_fx,
            )
        )
        closing_usd.append(balance_lkr / period_fx)
        previous_closing_usd = closing_usd[-1]
    last_fx = float(fx[operating[-1]])  # type: ignore[arg-type]  # operating
    disclosure = {
        "denomination": "LKR",
        "repayment_currency": "LKR",
        "fx_basis": "first operating year's fx_rate at conversion; each period's fx_rate for service",
        "conversion_fx_lkr_per_usd": fx_close,
        "principal_usd_at_conversion": principal_usd,
        "principal_lkr": principal_lkr,
        "interest_lkr_total": interest_lkr_total,
        "balance_lkr_remaining": balance_lkr,
        "balance_usd_remaining": balance_lkr / last_fx,
        "fx_translation_usd_by_period": translation_usd,
        "fx_translation_total_usd": float(sum(translation_usd)),
    }
    return out, opening_usd, closing_usd, disclosure


__all__ = [
    "CURRENCIES",
    "TRANCHE_NAMES",
    "TrancheCurrency",
    "fx_by_debt_period",
    "native_lkr_schedule",
    "resolve_tranche_currency",
]
