"""R03-C synthetic tax/coverage acceptance oracle. Not the canonical tax engine."""

from __future__ import annotations

from fractions import Fraction as F
from typing import Any, Sequence

import numpy as np

from analytics.core.covenant_breach import prob_breach
from analytics.mc.fixed_debt_coverage import fixed_debt_coverage_by_row


def synthetic_cfads(
    operating_cash: Sequence[F], deductible_interest: Sequence[F], tax_rate: F
) -> tuple[F, ...]:
    """Artificial unlimited loss-carryforward regime; no WHT, cap or expiry."""
    if (
        not operating_cash
        or len(operating_cash) != len(deductible_interest)
        or not 0 <= tax_rate <= 1
        or any(v < 0 for v in deductible_interest)
    ):
        raise ValueError("invalid synthetic tax inputs")
    loss = F(0)
    values = []
    for cash, interest in zip(operating_cash, deductible_interest, strict=True):
        income = cash - interest
        taxable = max(F(0), income - loss)
        loss = max(F(0), loss - income)
        values.append(cash - tax_rate * taxable)
    return tuple(values)


def stress(
    base: dict[str, Any], trials: Sequence[dict[str, Any]], floor: float
) -> float | None:
    """Complete-population reference using the delivered R01 helper."""
    if not trials or not np.isfinite(floor) or floor <= 0:
        raise ValueError("invalid trial set/covenant")
    minima = []
    for trial in trials:
        rows = fixed_debt_coverage_by_row(base, trial)
        if not rows:
            return None
        minima.append(min(dscr for _, _, dscr in rows))
    return prob_breach(np.array(minima), floor)
