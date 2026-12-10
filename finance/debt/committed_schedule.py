"""Validated, immutable financial-close model schedules (#2009).

The existing engine's LKR/USD/DFI tranche labels are NOT currency denominations:
all its schedule amounts share the USD model numeraire. This adapter snapshots
that representation without turning an assumption into a signed commitment.
Native obligations have a separate explicitly denominated value type. Neither
path changes sizing, tax, cashflow, P90, or MC by importing this module.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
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
    currency = debt.get("tranche_currency")
    if isinstance(currency, Mapping) and any(
        isinstance(terms, Mapping) and terms.get("denomination") == "LKR"
        for terms in currency.values()
    ):
        # #2295 T7: an LKR-denominated tranche is not on the USD model numeraire this
        # snapshot represents; its native schedule is a NativeFinancingSchedule.
        raise ValueError(
            "LKR-denominated tranche: the model schedule snapshot covers the USD "
            "numeraire only"
        )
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


@dataclass(frozen=True, slots=True)
class NativeTranche:
    """Declared denomination and documentary reference, not an admission decision."""

    tranche_id: str
    currency: Literal["LKR", "USD"]
    source_reference: str

    def __post_init__(self) -> None:
        if not isinstance(self.tranche_id, str) or not self.tranche_id.strip():
            raise ValueError("native tranche requires a unique nonempty identifier")
        NativeAmount(self.currency, 0.0, self.source_reference)


@dataclass(frozen=True, slots=True)
class NativeCalendarPeriod:
    """Explicit inclusive period boundaries; no fabricated settlement dates."""

    period: int
    start_date: date
    end_date: date
    operating_year: int | None


@dataclass(frozen=True, slots=True, order=True)
class NativeEventKey:
    period: int
    event_date: date
    tranche_id: str


@dataclass(frozen=True, slots=True)
class NativePayment:
    """Native amounts attributable to the declared event date.

    An accrual and its later settlement must be separate dated entries when
    their dates differ. Scheduled service excludes post-maturity resolution
    and senior fees, exactly as on the model covenant basis.
    """

    key: NativeEventKey
    interest_paid: float
    principal_paid: float
    senior_fee_paid: float
    balloon_payment: float
    balloon_interest_accrued: float
    balloon_interest_paid: float
    # Closing liability snapshot on this event date, not an incremental cash flow.
    senior_fee_deferred_balance: float | None = None

    def __post_init__(self) -> None:
        for name in (
            "interest_paid",
            "principal_paid",
            "senior_fee_paid",
            "balloon_payment",
            "balloon_interest_accrued",
            "balloon_interest_paid",
        ):
            object.__setattr__(self, name, _amount(getattr(self, name), name))
        if self.balloon_interest_paid > self.balloon_payment:
            raise ValueError("balloon interest paid exceeds balloon payment")
        if self.senior_fee_deferred_balance is not None:
            object.__setattr__(
                self,
                "senior_fee_deferred_balance",
                _amount(
                    self.senior_fee_deferred_balance,
                    "native deferred senior fee balance",
                ),
            )


@dataclass(frozen=True, slots=True)
class NativePeriodValue:
    period: int
    operating_year: int | None
    deductible_interest_lkr: float
    paid_interest_lkr: float
    scheduled_service_lkr: float
    senior_fee_paid_lkr: float
    balloon_payment_lkr: float
    # Only known when all tranche closing balances are explicitly supplied for the date.
    senior_fee_deferred_balance_lkr: float | None = None


@dataclass(frozen=True, slots=True)
class NativeFinancingSchedule:
    """Structurally complete against a separately supplied declared calendar.

    No self-asserted source reference authenticates an agreement. The caller
    must separately establish documentary authority and completeness of the
    expected event keys against that agreement. No model tranche is promoted
    into this native contract by its label. This adapter does not calculate
    covenant DSCR, bridge folding, tax, or a contingent cash-sweep path.
    """

    periods: tuple[NativeCalendarPeriod, ...]
    tranches: tuple[NativeTranche, ...]
    expected_events: tuple[NativeEventKey, ...]
    payments: tuple[NativePayment, ...]
    calendar_source_reference: str
    authority: str = field(
        default="declared_native_schedule_not_authenticated", init=False
    )

    def __post_init__(self) -> None:
        for name in ("periods", "tranches", "expected_events", "payments"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        if (
            not isinstance(self.calendar_source_reference, str)
            or not self.calendar_source_reference.strip()
        ):
            raise ValueError("native calendar requires a declared source reference")
        if not self.periods or not self.tranches or not self.expected_events:
            raise ValueError(
                "native schedule requires periods, tranches and expected events"
            )
        if any(not isinstance(p, NativeCalendarPeriod) for p in self.periods):
            raise ValueError("invalid calendar period")
        if any(not isinstance(t, NativeTranche) for t in self.tranches):
            raise ValueError("invalid tranche declaration")
        if any(not isinstance(k, NativeEventKey) for k in self.expected_events):
            raise ValueError("invalid expected event key")
        if any(not isinstance(p, NativePayment) for p in self.payments):
            raise ValueError("invalid native payment")
        periods = tuple(sorted(self.periods, key=lambda p: p.period))
        tranches = {t.tranche_id: t for t in self.tranches}
        if len(tranches) != len(self.tranches):
            raise ValueError("duplicate native tranche")
        seen_years: list[int] = []
        for i, p in enumerate(periods):
            if type(p.period) is not int or p.period != i:
                raise ValueError("missing, duplicate or fractional native period")
            if (
                type(p.start_date) is not date
                or type(p.end_date) is not date
                or p.end_date < p.start_date
            ):
                raise ValueError("invalid native period dates")
            if i and p.start_date - periods[i - 1].end_date != timedelta(days=1):
                raise ValueError(
                    "native calendar must be contiguous and nonoverlapping"
                )
            if p.operating_year is not None:
                if type(p.operating_year) is not int or p.operating_year <= 0:
                    raise ValueError("invalid native operating year")
                seen_years.append(p.operating_year)
        if seen_years != list(range(1, len(seen_years) + 1)):
            raise ValueError("unsupported native operating-year mapping")
        expected = set(self.expected_events)
        if len(expected) != len(self.expected_events):
            raise ValueError("duplicate expected native event")
        for key in expected:
            if type(key.period) is not int or not 0 <= key.period < len(periods):
                raise ValueError("unknown native debt period")
            if key.tranche_id not in tranches or type(key.event_date) is not date:
                raise ValueError("unknown native tranche or invalid event date")
            period = periods[key.period]
            if not period.start_date <= key.event_date <= period.end_date:
                raise ValueError("native event date outside declared period")
        if {k.tranche_id for k in expected} != set(tranches):
            raise ValueError("declared tranche missing from event calendar")
        keys = [p.key for p in self.payments]
        if any(
            not isinstance(key, NativeEventKey)
            or type(key.period) is not int
            or type(key.event_date) is not date
            or not isinstance(key.tranche_id, str)
            for key in keys
        ):
            raise ValueError("invalid native payment identity")
        if len(set(keys)) != len(keys) or set(keys) != expected:
            raise ValueError("native payments do not exactly cover expected events")
        payments = tuple(sorted(self.payments, key=lambda p: p.key))
        cumulative: dict[str, float] = {}
        for payment in payments:
            tranche_id = payment.key.tranche_id
            cumulative[tranche_id] = math.fsum(
                (
                    cumulative.get(tranche_id, 0.0),
                    payment.balloon_interest_accrued,
                    -payment.balloon_interest_paid,
                )
            )
            if (
                not math.isfinite(cumulative[tranche_id])
                or cumulative[tranche_id] < -1e-7
            ):
                raise ValueError(
                    "native balloon interest paid exceeds accrued liability"
                )
        object.__setattr__(self, "periods", periods)
        object.__setattr__(
            self, "tranches", tuple(sorted(self.tranches, key=lambda t: t.tranche_id))
        )
        object.__setattr__(self, "expected_events", tuple(sorted(expected)))
        object.__setattr__(self, "payments", payments)

    def value_lkr(
        self,
        *,
        fx_by_date: Mapping[date, float],
        balloon_basis: Literal["paid", "accrued", "none"],
    ) -> tuple[NativePeriodValue, ...]:
        """Value at explicit event-date FX; native LKR never needs a conversion.

        Foreign obligations are not frozen at base FX. Missing/invalid foreign
        FX refuses the valuation, never silently uses an annual average.
        """
        if balloon_basis not in ("paid", "accrued", "none"):
            raise ValueError("unsupported balloon interest tax basis")
        currencies = {t.tranche_id: t.currency for t in self.tranches}
        buckets: dict[int, list[list[float]]] = {
            p.period: [[] for _ in range(5)] for p in self.periods
        }
        period_end = {p.period: p.end_date for p in self.periods}
        closing_balances: dict[int, dict[str, float]] = {
            p.period: {} for p in self.periods
        }
        for payment in self.payments:
            if currencies[payment.key.tranche_id] == "LKR":
                fx = 1.0
            else:
                fx = _amount(fx_by_date.get(payment.key.event_date), "native event FX")
                if fx <= 0:
                    raise ValueError("native event FX must be positive")
            extra = (
                payment.balloon_interest_paid
                if balloon_basis == "paid"
                else (
                    payment.balloon_interest_accrued
                    if balloon_basis == "accrued"
                    else 0.0
                )
            )
            amounts = (
                payment.interest_paid + extra,
                payment.interest_paid + payment.balloon_interest_paid,
                payment.interest_paid + payment.principal_paid,
                payment.senior_fee_paid,
                payment.balloon_payment,
            )
            for values, amount in zip(
                buckets[payment.key.period], amounts, strict=True
            ):
                values.append(_amount(amount * fx, "valued native event"))
            if (
                payment.key.event_date == period_end[payment.key.period]
                and payment.senior_fee_deferred_balance is not None
            ):
                closing_balances[payment.key.period][payment.key.tranche_id] = _amount(
                    payment.senior_fee_deferred_balance * fx,
                    "valued native fee balance",
                )
        result = []
        for period in self.periods:
            amounts_lkr = [
                _amount(math.fsum(vals), "native period total")
                for vals in buckets[period.period]
            ]
            balances = closing_balances[period.period]
            closing = (
                _amount(math.fsum(balances.values()), "native closing fee balance")
                if set(balances) == set(currencies)
                else None
            )
            deductible, paid, service, fees, balloon = amounts_lkr
            result.append(
                NativePeriodValue(
                    period=period.period,
                    operating_year=period.operating_year,
                    deductible_interest_lkr=deductible,
                    paid_interest_lkr=paid,
                    scheduled_service_lkr=service,
                    senior_fee_paid_lkr=fees,
                    balloon_payment_lkr=balloon,
                    senior_fee_deferred_balance_lkr=closing,
                )
            )
        return tuple(result)


def reconcile_native_source_register(
    schedule: NativeFinancingSchedule,
    principal_by_tranche: Sequence[tuple[str, float]],
    register: Mapping[str, Any],
) -> dict[str, Any]:
    """Reconcile a separately declared source extract in integer native minor units.

    The caller supplies the expected register, never derives it inside the
    validator from the replay schedule. All tranche-period pairs, even after
    retirement, require an explicit control. The hash binds the supplied
    document identity and extract; it does NOT authenticate either or prove
    that the extract faithfully represents a signed agreement. Only fully
    amortizing, fixed-payment schedules with no additional operating draws,
    balloon resolution or post-retirement obligations are admitted here.
    """
    import hashlib
    import json
    import re
    from decimal import Decimal

    def exact(value: Any, keys: set[str]) -> None:
        if not isinstance(value, Mapping) or set(value) != keys:
            raise ValueError("native source register has unexpected or missing fields")

    def label(value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("explicit native source reference required")
        return value

    def minor(value: Any) -> int:
        if type(value) is not int or value < 0 or value > 10**18:
            raise ValueError(
                "native source amounts must be bounded nonnegative integer minor units"
            )
        return value

    def payment_minor(value: float) -> int:
        n = Decimal(str(value)) * 100
        if n != n.to_integral_value():
            raise ValueError("native schedule amount exceeds minor-unit precision")
        return minor(int(n))

    def digest(value: Any) -> str:
        return hashlib.sha256(
            json.dumps(
                value, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()

    exact(register, {"document_sha256", "source_reference", "rows", "extract_sha256"})
    if not isinstance(register["document_sha256"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", register["document_sha256"]
    ):
        raise ValueError("declared native source document SHA-256 required")
    label(register["source_reference"])
    if register["extract_sha256"] != digest(
        {k: v for k, v in register.items() if k != "extract_sha256"}
    ):
        raise ValueError("native source extract digest mismatch")
    if not isinstance(register["rows"], list):
        raise ValueError("explicit native control rows required")
    if not isinstance(schedule, NativeFinancingSchedule):
        raise ValueError("native schedule required")
    tranches = {t.tranche_id: t.currency for t in schedule.tranches}
    principal = dict(principal_by_tranche)
    if len(principal) != len(principal_by_tranche) or set(principal) != set(tranches):
        raise ValueError("native control principal population mismatch")
    opening = {
        k: payment_minor(_amount(v, "native control principal"))
        for k, v in principal.items()
    }
    if any(v <= 0 for v in opening.values()):
        raise ValueError("positive native opening principal required")
    controls = {}
    for row in register["rows"]:
        exact(
            row,
            {
                "period",
                "tranche_id",
                "currency",
                "source_reference",
                "opening_principal_minor",
                "closing_principal_minor",
                "zero_service_reason",
                "events",
            },
        )
        if (
            type(row["period"]) is not int
            or row["tranche_id"] not in tranches
            or row["currency"] != tranches[row["tranche_id"]]
        ):
            raise ValueError("native control period/tranche/currency identity mismatch")
        label(row["source_reference"])
        key = (row["period"], row["tranche_id"])
        if key in controls:
            raise ValueError("duplicate native source control row")
        controls[key] = row
    expected = {(p.period, t) for p in schedule.periods for t in tranches}
    if set(controls) != expected:
        raise ValueError("native source register must cover every tranche-period")
    actual = {p.key: p for p in schedule.payments}
    seen = set()
    audited = []
    for period in schedule.periods:
        for tranche in sorted(tranches):
            row = controls[(period.period, tranche)]
            start, end = (
                minor(row["opening_principal_minor"]),
                minor(row["closing_principal_minor"]),
            )
            if start != opening[tranche] or end > start:
                raise ValueError("native principal roll-forward mismatch")
            if not isinstance(row["events"], list):
                raise ValueError("native source events must be explicit lists")
            amounts = [0, 0, 0]
            dates = []
            for event in row["events"]:
                exact(
                    event,
                    {
                        "event_date",
                        "source_reference",
                        "interest_minor",
                        "principal_minor",
                        "fee_minor",
                    },
                )
                label(event["source_reference"])
                day = date.fromisoformat(event["event_date"])
                if (
                    day.isoformat() != event["event_date"]
                    or not period.start_date <= day <= period.end_date
                ):
                    raise ValueError("native source event outside period")
                k = NativeEventKey(period.period, day, tranche)
                if k in seen or k not in actual:
                    raise ValueError(
                        "native source event missing from replay or duplicate"
                    )
                seen.add(k)
                payment = actual[k]
                if any(
                    (
                        payment.balloon_payment,
                        payment.balloon_interest_accrued,
                        payment.balloon_interest_paid,
                    )
                ):
                    raise ValueError(
                        "balloon obligations require a separate admitted source control"
                    )
                declared = [
                    minor(event[n])
                    for n in ("interest_minor", "principal_minor", "fee_minor")
                ]
                if not any(declared) or declared != [
                    payment_minor(x)
                    for x in (
                        payment.interest_paid,
                        payment.principal_paid,
                        payment.senior_fee_paid,
                    )
                ]:
                    raise ValueError("native source dated payment amount mismatch")
                amounts = [a + b for a, b in zip(amounts, declared, strict=True)]
                dates.append(day.isoformat())
            interest, paid, fee = amounts
            if start - paid != end:
                raise ValueError(
                    "native source principal payment does not reconcile closing balance"
                )
            if start == 0 and any(amounts):
                raise ValueError("post-retirement native obligation not admitted")
            reason = row["zero_service_reason"]
            if interest + paid:
                if reason is not None:
                    raise ValueError(
                        "positive native service cannot have zero-service reason"
                    )
            elif (
                fee
                or row["events"]
                or reason != ("retired" if start == 0 else "documented_grace")
            ):
                raise ValueError(
                    "zero native service requires explicit retirement or documented grace"
                )
            opening[tranche] = end
            audited.append(
                {
                    "period": period.period,
                    "tranche_id": tranche,
                    "currency": tranches[tranche],
                    "opening_principal_minor": start,
                    "closing_principal_minor": end,
                    "interest_minor": interest,
                    "principal_minor": paid,
                    "fee_minor": fee,
                    "event_dates": sorted(dates),
                    "events": [
                        dict(e)
                        for e in sorted(row["events"], key=lambda e: e["event_date"])
                    ],
                    "zero_service_reason": reason,
                    "source_reference": row["source_reference"],
                }
            )
    if seen != set(actual) or any(opening.values()):
        raise ValueError(
            "native source register must cover every replay event and fully retire principal"
        )
    result = {
        "schema": "declared-native-source-control-v1",
        "authority": "declared_extract_reconciled_not_authenticated",
        "document_sha256": register["document_sha256"],
        "source_reference": register["source_reference"],
        "extract_sha256": register["extract_sha256"],
        "control_count": len(audited),
        "event_count": len(seen),
        "rows": audited,
    }
    return {**result, "receipt_sha256": digest(result)}


def _source_sha256(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("source document requires a lowercase SHA-256 digest")


@dataclass(frozen=True, slots=True)
class NativeAgreementManifest:
    """Declared normalized agreement extract; a digest is identity, not authentication.

    The upstream documentary admission process must establish provenance, signature,
    rights, currency, completeness and the normalization of these expected events.
    This pure adapter cannot establish any of those facts by inspecting a string.
    """

    tranche: NativeTranche
    source_sha256: str
    maturity_date: date
    expected_payments: tuple[NativePayment, ...]
    contingent_obligations: Literal["none_declared", "unresolved"]
    deferred_fee_status: Literal["none_declared", "scheduled", "unresolved"]

    def __post_init__(self) -> None:
        if not isinstance(self.tranche, NativeTranche):
            raise ValueError("invalid agreement tranche identity")
        _source_sha256(self.source_sha256)
        if type(self.maturity_date) is not date:
            raise ValueError("agreement requires an explicit maturity date")
        if self.contingent_obligations not in ("none_declared", "unresolved"):
            raise ValueError("invalid contingent-obligation disposition")
        if self.deferred_fee_status not in ("none_declared", "scheduled", "unresolved"):
            raise ValueError("invalid deferred fee disposition")
        payments = tuple(self.expected_payments)
        if not payments or any(
            not isinstance(p, NativePayment)
            or not isinstance(p.key, NativeEventKey)
            or p.key.tranche_id != self.tranche.tranche_id
            for p in payments
        ):
            raise ValueError(
                "agreement requires explicit expected payments for its tranche"
            )
        if any(
            type(p.key.period) is not int or type(p.key.event_date) is not date
            for p in payments
        ):
            raise ValueError("invalid source payment identity")
        if len({p.key for p in payments}) != len(payments):
            raise ValueError("duplicate agreement expected payment")
        object.__setattr__(
            self, "expected_payments", tuple(sorted(payments, key=lambda p: p.key))
        )


@dataclass(frozen=True, slots=True)
class NativeSourceReconciliation:
    """Structural match only; explicitly not a documentary admission or approval."""

    schedule: NativeFinancingSchedule
    calendar_sha256: str
    agreements: tuple[NativeAgreementManifest, ...]
    authority: str = field(
        default="declared_source_manifest_match_not_authenticated", init=False
    )
    requires_external_admission: bool = field(default=True, init=False)


def reconcile_native_source_manifest(
    schedule: NativeFinancingSchedule,
    *,
    calendar_sha256: str,
    calendar_source_reference: str,
    expected_periods: Sequence[NativeCalendarPeriod],
    agreements: Sequence[NativeAgreementManifest],
) -> NativeSourceReconciliation:
    """Compare independent declared terms with all native dated obligations.

    Reject incomplete sources, unresolved conditional service/fees and regular
    post-maturity service. Explicit balloon resolution and fee arrears settlement
    may occur after maturity without being classified as scheduled covenant service.
    A passing structural match never asserts that any agreement was admitted or
    signed; the eventual contractual consumer must require separate source authority.
    """
    if not isinstance(schedule, NativeFinancingSchedule):
        raise ValueError(
            "native source reconciliation requires an explicit native schedule"
        )
    _source_sha256(calendar_sha256)
    if calendar_source_reference != schedule.calendar_source_reference:
        raise ValueError("native calendar source reference mismatch")
    periods = tuple(expected_periods)
    if any(not isinstance(p, NativeCalendarPeriod) for p in periods):
        raise ValueError("invalid source calendar period")
    if tuple(sorted(periods, key=lambda p: p.period)) != schedule.periods:
        raise ValueError("native source calendar differs from declared schedule")
    terms = tuple(agreements)
    if any(not isinstance(t, NativeAgreementManifest) for t in terms):
        raise ValueError("invalid native agreement manifest")
    by_id = {t.tranche.tranche_id: t for t in terms}
    if len(by_id) != len(terms) or set(by_id) != {
        t.tranche_id for t in schedule.tranches
    }:
        raise ValueError(
            "native source manifests must cover every tranche exactly once"
        )
    final_date = schedule.periods[-1].end_date
    for tranche in schedule.tranches:
        term = by_id[tranche.tranche_id]
        if term.tranche != tranche:
            raise ValueError("native source tranche denomination or reference mismatch")
        if not schedule.periods[0].start_date <= term.maturity_date <= final_date:
            raise ValueError("native source calendar does not cover tranche maturity")
        if term.contingent_obligations != "none_declared":
            raise ValueError(
                "unresolved contingent obligations cannot define fixed service"
            )
        if term.deferred_fee_status == "unresolved":
            raise ValueError("unresolved deferred fees cannot define fixed obligations")
        payments = tuple(
            p for p in schedule.payments if p.key.tranche_id == tranche.tranche_id
        )
        if payments != term.expected_payments:
            raise ValueError(
                "native payments differ from declared agreement obligations"
            )
        for payment in payments:
            if payment.key.event_date > term.maturity_date and (
                payment.interest_paid or payment.principal_paid
            ):
                raise ValueError("unsupported regular service after declared maturity")
        if term.deferred_fee_status == "none_declared":
            if any(p.senior_fee_deferred_balance not in (None, 0.0) for p in payments):
                raise ValueError("deferred fee balance contradicts source disposition")
        else:
            balances = {
                p.key.event_date: p.senior_fee_deferred_balance
                for p in payments
                if p.senior_fee_deferred_balance is not None
            }
            if any(p.end_date not in balances for p in schedule.periods):
                raise ValueError(
                    "scheduled deferred fees require explicit period closing balances"
                )
            if balances[final_date] != 0.0:
                raise ValueError("unresolved closing deferred fee balance")
        # An explicit accrual is a liability until settled; a source calendar
        # ending with an outstanding balloon-interest balance is not complete.
        if not math.isclose(
            math.fsum(
                p.balloon_interest_accrued - p.balloon_interest_paid for p in payments
            ),
            0.0,
            abs_tol=1e-7,
        ):
            raise ValueError("unresolved closing balloon interest liability")
    return NativeSourceReconciliation(
        schedule,
        calendar_sha256,
        tuple(sorted(terms, key=lambda t: t.tranche.tranche_id)),
    )
