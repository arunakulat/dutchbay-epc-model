"""Validated, immutable financial-close model schedules (#2009).

The existing engine's LKR/USD/DFI tranche labels are NOT currency denominations:
all its schedule amounts share the USD model numeraire. This adapter snapshots
that representation without turning an assumption into a signed commitment.
Native obligations have a separate explicitly denominated value type. Neither
path changes sizing, tax, cashflow, P90, or MC by importing this module.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Sequence


def _amount(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}: expected a finite nonnegative amount")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label}: amount overflow") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{label}: expected a finite nonnegative amount")
    return number


def _index(value: Any, label: str) -> int:
    number = _amount(value, label)
    if not number.is_integer():
        raise ValueError(f"{label}: expected an integral index")
    return int(number)


def _sequence(value: Any, label: str) -> Sequence[Any]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label}: expected a sequence")
    return value


def _close(a: float, b: float, label: str) -> None:
    if not math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-7):
        raise ValueError(f"{label}: inconsistent amounts ({a!r}, {b!r})")


@dataclass(frozen=True, slots=True)
class NativeAmount:
    """Explicitly declared native amount, NOT authenticated by this value type.

    A tranche name or USD-equivalent model schedule cannot construct evidence
    of native denomination. Source admission remains outside this pure adapter.
    """

    currency: Literal["LKR", "USD"]
    amount: float
    source_reference: str

    def __post_init__(self) -> None:
        if self.currency not in ("LKR", "USD"):
            raise ValueError("unsupported or unknown native currency")
        if (
            not isinstance(self.source_reference, str)
            or not self.source_reference.strip()
        ):
            raise ValueError("native denomination requires a declared source reference")
        object.__setattr__(self, "amount", _amount(self.amount, "native amount"))

    def value_lkr(self, lkr_per_usd: float) -> float:
        fx = _amount(lkr_per_usd, "trial FX")
        if fx <= 0:
            raise ValueError("trial FX must be positive")
        return _amount(
            self.amount if self.currency == "LKR" else self.amount * fx,
            "native amount in LKR",
        )


@dataclass(frozen=True, slots=True)
class ModelTranchePeriod:
    tranche_label: str
    interest_usd: float
    principal_usd: float
    service_usd: float


@dataclass(frozen=True, slots=True)
class ModelDebtPeriod:
    period: int
    annual_row_index: int | None
    operating_year: int | None
    kind: Literal["construction", "bridge", "operating", "unmapped"]
    tranches: tuple[ModelTranchePeriod, ...]
    scheduled_interest_usd: float
    scheduled_service_usd: float
    fee_paid_usd: float
    fee_deferred_usd: float | None
    balloon_payment_usd: float
    balloon_interest_accrued_usd: float
    balloon_interest_paid_usd: float


@dataclass(frozen=True, slots=True)
class OperatingObligation:
    annual_row_index: int
    operating_year: int
    debt_period: int
    scheduled_interest_usd: float
    scheduled_service_usd: float
    covenant_service_usd: float
    fee_paid_usd: float
    fee_deferred_usd: float | None
    balloon_payment_usd: float
    balloon_interest_accrued_usd: float
    balloon_interest_paid_usd: float

    def interest_lkr(
        self, *, lkr_per_usd: float, balloon_basis: Literal["paid", "accrued", "none"]
    ) -> tuple[float, float]:
        """Deductible-interest input and cash-paid interest for WHT.

        This is translation only, not a tax calculation. All model amounts are
        USD-equivalent, even if their source tranche label is LKR.
        """
        fx = _amount(lkr_per_usd, "trial FX")
        if fx <= 0:
            raise ValueError("trial FX must be positive")
        if balloon_basis not in ("paid", "accrued", "none"):
            raise ValueError("unsupported balloon interest tax basis")
        extra = (
            self.balloon_interest_paid_usd
            if balloon_basis == "paid"
            else (
                self.balloon_interest_accrued_usd if balloon_basis == "accrued" else 0.0
            )
        )
        return (
            _amount((self.scheduled_interest_usd + extra) * fx, "deductible interest"),
            _amount(
                (self.scheduled_interest_usd + self.balloon_interest_paid_usd) * fx,
                "cash paid interest",
            ),
        )


@dataclass(frozen=True, slots=True)
class ModelFinancingSchedule:
    """A financial-close assumption in model USD, not an authenticated loan.

    Periods retain the engine's relative calendar; no settlement dates are
    fabricated. Bridge cashflow treatment and covenant folding are separate.
    """

    periods: tuple[ModelDebtPeriod, ...]
    operating_rows: tuple[OperatingObligation, ...]
    bridge_treatment: str
    balloon_treatment: str
    calendar_basis: str = field(default="model_relative_operating_year", init=False)
    amount_basis: str = field(default="model_usd_equivalent_not_native", init=False)
    authority: str = field(
        default="model_assumption_not_authenticated_commitment", init=False
    )


def freeze_model_schedule(
    debt: Mapping[str, Any],
    annual_rows: Sequence[Mapping[str, Any]],
    *,
    bridge_treatment: Literal[
        "historical_fold", "equity_cfads_match", "construction_capitalized"
    ],
) -> ModelFinancingSchedule:
    """Validate the published debt timeline, mapping and tranche arithmetic.

    Missing tails, duplicate/nonintegral identity, incomplete mappings,
    conflicting totals or unknown basis raise ValueError. No positional
    fallback for a missing operating row. Explicit zero padding is allowed
    only after the engine's complete scheduled tranche tenor.
    """
    if bridge_treatment not in (
        "historical_fold",
        "equity_cfads_match",
        "construction_capitalized",
    ):
        raise ValueError("unsupported bridge treatment")
    n = _index(debt.get("timeline_periods"), "timeline_periods")
    construction = _index(debt.get("construction_periods"), "construction_periods")
    tenor = _index(debt.get("tenor_years"), "tenor_years")
    if not n or construction > n:
        raise ValueError("invalid debt timeline")
    if "bridge_debt_period" not in debt:
        raise ValueError("missing bridge period")
    raw_bridge = debt["bridge_debt_period"]
    bridge = None if raw_bridge is None else _index(raw_bridge, "bridge")
    if bridge is not None and (bridge != construction or bridge >= n):
        raise ValueError("invalid bridge period")
    first = _index(debt.get("first_operating_period"), "first operating period")
    if first != construction + int(bridge is not None):
        raise ValueError("inconsistent first operating period")
    row_map = _sequence(debt.get("annual_row_debt_period_map"), "row map")
    if not annual_rows or len(row_map) != len(annual_rows):
        raise ValueError("incomplete operating row map")
    rows: dict[int, tuple[int, int]] = {}
    years: set[int] = set()
    for entry in row_map:
        if not isinstance(entry, Mapping):
            raise ValueError("invalid row map entry")
        i = _index(entry.get("annual_row_index"), "annual row index")
        p = _index(entry.get("debt_period"), "debt period")
        year = _index(entry.get("year"), "operating year")
        if (
            i >= len(annual_rows)
            or p != first + i
            or p >= n
            or i in rows
            or year in years
            or year == 0
        ):
            raise ValueError("duplicate, missing or misaligned operating row")
        if not isinstance(annual_rows[i], Mapping):
            raise ValueError("invalid annual row")
        if _index(annual_rows[i].get("year"), "annual row year") != year:
            raise ValueError("annual row year disagrees with debt map")
        if (
            "bridge_period_treatment" in annual_rows[i]
            and annual_rows[i]["bridge_period_treatment"] != bridge_treatment
        ):
            raise ValueError("bridge treatment disagrees with annual row")
        rows[i] = (p, year)
        years.add(year)
    if set(rows) != set(range(len(annual_rows))):
        raise ValueError("incomplete operating row identities")
    if [rows[i][1] for i in range(len(rows))] != list(range(1, len(rows) + 1)):
        raise ValueError("unsupported operating-year calendar")

    def vector(key: str) -> tuple[float, ...]:
        raw = _sequence(debt.get(key), key)
        if len(raw) != n:
            raise ValueError(f"{key}: incomplete period vector")
        return tuple(_amount(x, key) for x in raw)

    interest = vector("interest_total")
    service = vector("debt_service_total")
    fees = vector("senior_fee_usd")
    payment = vector("balloon_resolution")
    accrued = vector("balloon_interest")
    paid = vector("balloon_interest_paid")
    raw_deferred = _sequence(debt.get("senior_fee_deferred_usd"), "deferred fees")
    if len(raw_deferred) != n:
        raise ValueError("incomplete deferred fee vector")
    deferred = tuple(
        None if x is None else _amount(x, "deferred fee") for x in raw_deferred
    )
    schedules = debt.get("debt_schedules")
    if not isinstance(schedules, Mapping) or set(schedules) != {"LKR", "USD", "DFI"}:
        raise ValueError("incomplete model tranche schedules")
    scheduled_n = construction + tenor
    if debt.get("quarterly_sculpting") is not None:
        scheduled_n += int(bridge is not None)
    if scheduled_n > n:
        raise ValueError("scheduled tenor exceeds published timeline")
    tranches: dict[str, tuple[ModelTranchePeriod, ...]] = {}
    for label in ("DFI", "LKR", "USD"):
        schedule = _sequence(schedules[label], label)
        if len(schedule) != scheduled_n:
            raise ValueError(f"{label}: incomplete scheduled tenor")
        entries = []
        for triplet in schedule:
            triple = _sequence(triplet, label)
            if len(triple) != 3:
                raise ValueError(f"{label}: invalid schedule triple")
            intr, principal, svc = (_amount(v, label) for v in triple)
            _close(intr + principal, svc, f"{label} service")
            entries.append(ModelTranchePeriod(label, intr, principal, svc))
        entries.extend(
            ModelTranchePeriod(label, 0, 0, 0) for _ in range(n - scheduled_n)
        )
        tranches[label] = tuple(entries)
    period_map = {p: (i, year) for i, (p, year) in rows.items()}
    periods: list[ModelDebtPeriod] = []
    cum_interest = 0.0
    cum_paid = 0.0
    for p in range(n):
        entries_at_p = tuple(tranches[label][p] for label in ("DFI", "LKR", "USD"))
        _close(
            math.fsum(t.interest_usd for t in entries_at_p),
            interest[p],
            "aggregate scheduled interest",
        )
        _close(
            math.fsum(t.service_usd for t in entries_at_p),
            service[p],
            "aggregate scheduled service",
        )
        cum_interest += accrued[p]
        cum_paid += paid[p]
        if paid[p] > payment[p] + 1e-7 or cum_paid > cum_interest + 1e-7:
            raise ValueError(
                "balloon paid interest exceeds payment or accrued liability"
            )
        row_index, period_year = period_map.get(p, (None, None))
        kind: Literal["construction", "bridge", "operating", "unmapped"]
        if row_index is not None:
            kind = "operating"
        elif p == bridge:
            kind = "bridge"
            if any((fees[p], payment[p], accrued[p], paid[p], deferred[p] or 0)):
                raise ValueError("unallocated bridge fees or balloon obligation")
        else:
            kind = "construction" if p < construction else "unmapped"
            if any(
                (
                    service[p],
                    interest[p],
                    fees[p],
                    payment[p],
                    accrued[p],
                    paid[p],
                    deferred[p] or 0,
                )
            ):
                raise ValueError("unmapped positive debt obligation")
        periods.append(
            ModelDebtPeriod(
                p,
                row_index,
                period_year,
                kind,
                entries_at_p,
                interest[p],
                service[p],
                fees[p],
                deferred[p],
                payment[p],
                accrued[p],
                paid[p],
            )
        )
    treatment = debt.get("balloon_treatment")
    if treatment not in (
        "cash_sweep",
        "bullet",
        "refinance",
        "amortize",
        "legacy_ignore",
    ):
        raise ValueError("unsupported balloon treatment")
    # Historical ignore is not an admissible committed obligation.
    if treatment == "legacy_ignore":
        raise ValueError("legacy-ignore balloon treatment has no committed schedule")
    bridge_service = 0.0 if bridge is None else service[bridge]
    bridge_interest = 0.0 if bridge is None else interest[bridge]
    fold_cash = bridge_treatment != "construction_capitalized"
    obligations: list[OperatingObligation] = []
    for i in range(len(rows)):
        p, year = rows[i]
        annual_row = annual_rows[i]
        cash_interest = interest[p] + (bridge_interest if i == 0 and fold_cash else 0.0)
        cash_service = service[p] + (bridge_service if i == 0 and fold_cash else 0.0)
        # Cross-check the actual enriched-row own-schedule identities, not a guessed calendar.
        for key, expected in (
            ("interest_usd", cash_interest),
            ("debt_service_total", cash_service),
            ("balloon_resolution", payment[p]),
            ("balloon_interest_accrued_usd", accrued[p]),
            ("balloon_interest_paid_usd", paid[p]),
        ):
            _close(_amount(annual_row.get(key), key), expected, key)
        obligations.append(
            OperatingObligation(
                i,
                year,
                p,
                cash_interest,
                cash_service,
                service[p] + (bridge_service if i == 0 else 0.0),
                fees[p],
                deferred[p],
                payment[p],
                accrued[p],
                paid[p],
            )
        )
    return ModelFinancingSchedule(
        tuple(periods), tuple(obligations), bridge_treatment, treatment
    )
