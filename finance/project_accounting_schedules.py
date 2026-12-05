"""Opt-in, exact fixed-period accounting schedules and asset event register.

Source declarations are not authenticated contracts. Equal annual periods only,
fixed functional-currency payments in arrears; no modifications, options,
variable payments, impairment of loans, or hedge accounting.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Sequence


def _amount(*values: Fraction) -> None:
    if any(not isinstance(x, Fraction) or x < 0 for x in values):
        raise ValueError("nonnegative exact rational amounts required")


def _source(s: str) -> None:
    if not isinstance(s, str) or not s.strip():
        raise ValueError("explicit identity and source required")


@dataclass(frozen=True)
class FixedPayment:
    """Annual contractual fixed cash payment for an assessment year."""

    year: int
    cash: Fraction

    def __post_init__(self) -> None:
        if type(self.year) is not int or not 2023 <= self.year <= 9998:
            raise ValueError("explicit assessment start year required")
        _amount(self.cash)


@dataclass(frozen=True)
class LiabilityPeriod:
    """Single assessment-year amortised-cost liability rollforward row."""

    year: int
    opening: Fraction
    effective_interest: Fraction
    cash_payment: Fraction
    closing: Fraction


def present_value(payments: Sequence[FixedPayment], rate: Fraction) -> Fraction:
    """Compute exact rational present value of consecutive annual fixed payments."""
    _amount(rate)
    if not payments or any(
        b.year != a.year + 1 for a, b in zip(payments[:-1], payments[1:], strict=True)
    ):
        raise ValueError("complete consecutive annual payment population required")
    if not payments[-1].cash:
        raise ValueError("positive terminal payment required")
    return sum(
        (p.cash / (1 + rate) ** i for i, p in enumerate(payments, 1)), Fraction(0)
    )


def amortised_cost(
    payments: Sequence[FixedPayment],
    rate: Fraction,
    initial_carrying: Fraction,
    *,
    source: str,
) -> tuple[LiabilityPeriod, ...]:
    """Verify effective interest against the actual contractual cash population.

    The caller supplies a declared EIR and net initial carrying amount. They
    must agree exactly with contractual PV; no automatic fee classification.
    """
    _source(source)
    _amount(initial_carrying)
    if initial_carrying <= 0 or present_value(payments, rate) != initial_carrying:
        raise ValueError(
            "initial carrying amount and EIR do not reconcile contractual payments"
        )
    out = []
    balance = initial_carrying
    for p in payments:
        interest = balance * rate
        closing = balance + interest - p.cash
        if closing < 0:
            raise ValueError("liability overpayment")
        out.append(LiabilityPeriod(p.year, balance, interest, p.cash, closing))
        balance = closing
    if (
        balance
        or sum(r.cash_payment - r.effective_interest for r in out) != initial_carrying
    ):
        raise AssertionError("liability amortisation does not conserve principal")
    return tuple(out)


@dataclass(frozen=True)
class LeasePeriod:
    """Single assessment-year SLFRS 16 lease liability and ROU asset row."""

    liability: LiabilityPeriod
    rou_opening: Fraction
    depreciation: Fraction
    rou_closing: Fraction


def lease_schedule(
    payments: Sequence[FixedPayment],
    rate: Fraction,
    *,
    prepaid: Fraction,
    incentives: Fraction,
    initial_direct_cost: Fraction,
    restoration: Fraction,
    source: str,
    control_confirmed: bool,
    term_confirmed: bool,
) -> tuple[LeasePeriod, ...]:
    """Declared identified-asset right-of-use, fixed term, no transfer of title.

    Payments exclude commencement cash; separate advance payments, incentives,
    eligible direct cost and restoration form initial ROU asset. No option,
    variable, index-linked or remeasurement case is inferred.
    """
    if control_confirmed is not True or term_confirmed is not True:
        raise ValueError("lease control and fixed term must be explicitly confirmed")
    _amount(prepaid, incentives, initial_direct_cost, restoration)
    liability = present_value(payments, rate)
    initial = liability + prepaid - incentives + initial_direct_cost + restoration
    if initial < 0 or incentives > liability + prepaid:
        raise ValueError("negative right-of-use asset or unsupported incentive")
    amort = amortised_cost(payments, rate, liability, source=source)
    dep = initial / len(amort)
    out = []
    rou = initial
    for row in amort:
        out.append(LeasePeriod(row, rou, dep, rou - dep))
        rou -= dep
    if rou:
        raise AssertionError("right-of-use asset not exhausted")
    return tuple(out)


@dataclass(frozen=True)
class AssetComponent:
    """Depreciable PPE component with recognition, availability, and useful-end dates."""

    component_id: str
    asset_id: str
    category: str
    recognized_on: date
    available_on: date
    useful_end: date
    cost: Fraction
    residual: Fraction
    source: str

    def __post_init__(self) -> None:
        for v in (self.component_id, self.asset_id, self.category, self.source):
            _source(v)
        _amount(self.cost, self.residual)
        if (
            any(
                type(v) is not date
                for v in (self.recognized_on, self.available_on, self.useful_end)
            )
            or not self.recognized_on <= self.available_on < self.useful_end
            or self.residual > self.cost
        ):
            raise ValueError("invalid component dates or residual")

    def depreciation_to(self, day: date) -> Fraction:
        """Compute cumulative straight-line depreciation from availability to ``day``."""
        return (self.cost - self.residual) * Fraction(
            max(0, (min(day, self.useful_end) - self.available_on).days),
            (self.useful_end - self.available_on).days,
        )


@dataclass(frozen=True)
class Replacement:
    """Dated physical component replacement retiring one asset for another."""

    event_id: str
    retired_component_id: str
    new_component_id: str
    day: date
    proceeds: Fraction
    physical_event_reference: str
    source: str

    def __post_init__(self) -> None:
        for v in (
            self.event_id,
            self.retired_component_id,
            self.new_component_id,
            self.physical_event_reference,
            self.source,
        ):
            _source(v)
        _amount(self.proceeds)
        if type(self.day) is not date:
            raise ValueError("explicit replacement date required")


@dataclass(frozen=True)
class AssetYear:
    """Annual book PPE rollforward including additions, depreciation, and disposals."""

    year: int
    opening: Fraction
    additions: Fraction
    depreciation: Fraction
    derecognized: Fraction
    disposal_proceeds: Fraction
    disposal_gain_loss: Fraction
    closing: Fraction


def asset_rollforward(
    components: Sequence[AssetComponent],
    replacements: Sequence[Replacement],
    years: Sequence[int],
) -> tuple[AssetYear, ...]:
    """Assessment years Apr–Mar; physical event references mandatory.

    Replacement must retire one old component and introduce one distinct new
    component of the same asset. Additions, retirement and gain/loss remain
    distinct. No cash assumption for recognized acquisition cost.
    """
    if (
        not years
        or any(type(y) is not int or not 2023 <= y <= 9998 for y in years)
        or any(b != a + 1 for a, b in zip(years[:-1], years[1:], strict=True))
    ):
        raise ValueError("complete consecutive assessment years required")
    by = {c.component_id: c for c in components}
    if len(by) != len(components) or not components:
        raise ValueError("unique nonempty component population required")
    start, end = date(years[0], 4, 1), date(years[-1] + 1, 4, 1)
    if any(not start <= c.recognized_on < end for c in components):
        raise ValueError("component recognition outside complete population")
    retired = {}
    new = set()
    events = set()
    for r in replacements:
        old = by.get(r.retired_component_id)
        replacement = by.get(r.new_component_id)
        if (
            r.event_id in events
            or r.retired_component_id in retired
            or r.new_component_id in new
            or old is None
            or replacement is None
            or old == replacement
        ):
            raise ValueError("duplicate or missing replacement identity")
        if (
            not old.available_on < r.day < end
            or replacement.recognized_on != r.day
            or replacement.asset_id != old.asset_id
        ):
            raise ValueError("replacement event date or asset mismatch")
        retired[old.component_id] = r
        new.add(replacement.component_id)
        events.add(r.event_id)
    out = []
    balance = Fraction(0)
    for y in years:
        lo, hi = date(y, 4, 1), date(y + 1, 4, 1)
        addition = dep = removed = proceeds = Fraction(0)
        for c in components:
            event = retired.get(c.component_id)
            if lo <= c.recognized_on < hi:
                addition += c.cost
            if event is not None and event.day < lo:
                continue
            stop = min(hi, event.day) if event else hi
            dep += c.depreciation_to(stop) - c.depreciation_to(lo)
            if event is not None and lo <= event.day < hi:
                removed += c.cost - c.depreciation_to(event.day)
                proceeds += event.proceeds
        closing = balance + addition - dep - removed
        if closing < 0:
            raise AssertionError("negative asset balance")
        out.append(
            AssetYear(
                y,
                balance,
                addition,
                dep,
                removed,
                proceeds,
                proceeds - removed,
                closing,
            )
        )
        balance = closing
    return tuple(out)
