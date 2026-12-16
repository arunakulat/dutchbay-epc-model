"""Per-tranche dated repayment schedule input (#2295 T8, slice 3b).

Default-off: when ``Financing_Terms.dated_schedule`` is omitted, every tranche keeps
the engine-built annuity or DSCR-sculpted schedule and nothing changes. When declared,
each tranche's ``periods`` and dated ``payments`` are validated through
:class:`finance.debt.committed_schedule.NativeFinancingSchedule` and replace that
tranche's repayment profile in :func:`finance.debt.layer.apply_debt_layer`.

Declaring a schedule here makes it a scenario input, not transaction evidence: its
``authority`` remains ``declared_native_schedule_not_authenticated`` and the DutchBay
F5-02 gate under #1110 is unchanged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from finance.debt.committed_schedule import (
    NativeCalendarPeriod,
    NativeEventKey,
    NativeFinancingSchedule,
    NativePayment,
    NativeTranche,
)
from finance.debt.tranche_currency import (
    CURRENCIES,
    TRANCHE_NAMES,
    resolve_tranche_currency,
)

_SCHEDULE_KEYS = frozenset({"currency", "source_reference", "periods", "payments"})
_PERIOD_KEYS = frozenset({"period", "start_date", "end_date", "operating_year"})
_PAYMENT_KEYS = frozenset(
    {
        "period",
        "event_date",
        "interest",
        "principal",
        "senior_fee_paid",
        "balloon_payment",
        "balloon_interest_accrued",
        "balloon_interest_paid",
    }
)
_PRINCIPAL_TOL = 1e-4


@dataclass(frozen=True)
class TrancheDatedSchedule:
    """Validated per-tranche dated repayment schedule resolved from scenario YAML."""

    tranche: str
    currency: str
    source: str
    source_reference: str
    native_schedule: NativeFinancingSchedule
    period_tuples_native: Tuple[Tuple[float, float, float], ...]
    total_interest_native: float
    total_principal_native: float
    total_service_native: float


def _financing_terms(params: Mapping[str, Any]) -> Tuple[str, Mapping[str, Any]]:
    for key, value in params.items():
        if str(key).lower() == "financing_terms" and isinstance(value, Mapping):
            return str(key), value
    return "Financing_Terms", {}


def _parse_strict_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer, got {value!r} (#2295 T8).")
    return int(value)


def _parse_optional_int(value: Any, label: str) -> Optional[int]:
    if value is None:
        return None
    return _parse_strict_int(value, label)


def _parse_strict_date(value: Any, label: str) -> date:
    if isinstance(value, datetime):
        raise ValueError(
            f"{label} must be a YYYY-MM-DD date, got {value!r} (#2295 T8)."
        )
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError as exc:
            raise ValueError(
                f"{label} must be an ISO YYYY-MM-DD date, got {value!r} (#2295 T8)."
            ) from exc
    raise ValueError(f"{label} must be a YYYY-MM-DD date, got {value!r} (#2295 T8).")


def _parse_nonneg_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{label} must be a finite non-negative number, got {value!r} (#2295 T8)."
        )
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(
            f"{label} must be a finite non-negative number, got {value!r} (#2295 T8)."
        )
    return num


def resolve_dated_schedules(
    params: Mapping[str, Any],
) -> Dict[str, TrancheDatedSchedule]:
    """Resolve ``Financing_Terms.dated_schedule`` for any declared tranches.

    Returns an empty dict when ``dated_schedule`` is absent (default-off). Malformed
    blocks, unknown keys/tranches, currency mismatches with ``tranche_currency``, or
    invalid calendar/payment schedules raise ``ValueError`` naming the YAML path.
    """
    section_name, section = _financing_terms(params)
    raw: Any = None
    declared = False
    for key, value in section.items():
        if str(key).lower() == "dated_schedule":
            raw, declared = value, True
    if not declared:
        return {}

    base = f"{section_name}.dated_schedule"
    if not isinstance(raw, Mapping) or not raw:
        raise ValueError(
            f"{base} must be a non-empty mapping of tranche name to schedule "
            f"definition, got {raw!r} (#2295 T8)."
        )

    tranche_currency = resolve_tranche_currency(params)
    resolved: Dict[str, TrancheDatedSchedule] = {}

    for name, block in raw.items():
        tranche = str(name).upper()
        path = f"{base}.{name}"
        if tranche not in TRANCHE_NAMES:
            raise ValueError(
                f"{path}: unknown tranche; use one of {list(TRANCHE_NAMES)} (#2295 T8)."
            )
        if tranche in resolved:
            raise ValueError(
                f"{path}: the {tranche} tranche is declared twice (#2295 T8)."
            )
        if not isinstance(block, Mapping):
            raise ValueError(f"{path} must be a mapping, got {block!r} (#2295 T8).")

        unknown = sorted(str(k) for k in block if str(k) not in _SCHEDULE_KEYS)
        if unknown:
            raise ValueError(
                f"{path} has keys {unknown} that are not modelled; use "
                f"{sorted(_SCHEDULE_KEYS)} (#2295 T8)."
            )

        src_ref = block.get("source_reference")
        if not isinstance(src_ref, str) or not src_ref.strip():
            raise ValueError(
                f"{path}.source_reference must be a non-empty string (#2295 T8)."
            )
        src_ref_clean = src_ref.strip()

        raw_ccy = block.get("currency")
        if not isinstance(raw_ccy, str) or raw_ccy.strip().upper() not in CURRENCIES:
            raise ValueError(
                f"{path}.currency must be one of {list(CURRENCIES)}, got {raw_ccy!r} "
                "(#2295 T8)."
            )
        currency = raw_ccy.strip().upper()
        expected_ccy = tranche_currency[tranche].denomination
        if currency != expected_ccy:
            raise ValueError(
                f"{path}.currency ({currency}) must match the resolved "
                f"tranche_currency denomination ({expected_ccy}) for {tranche} "
                "(#2295 T8)."
            )

        raw_periods = block.get("periods")
        if (
            not isinstance(raw_periods, Sequence)
            or isinstance(raw_periods, (str, bytes))
            or not raw_periods
        ):
            raise ValueError(
                f"{path}.periods must be a non-empty list of period mappings (#2295 T8)."
            )
        periods: List[NativeCalendarPeriod] = []
        for idx, item in enumerate(raw_periods):
            p_path = f"{path}.periods[{idx}]"
            if not isinstance(item, Mapping):
                raise ValueError(f"{p_path} must be a mapping (#2295 T8).")
            p_unknown = sorted(str(k) for k in item if str(k) not in _PERIOD_KEYS)
            if p_unknown:
                raise ValueError(
                    f"{p_path} has unsupported keys {p_unknown} (#2295 T8)."
                )
            periods.append(
                NativeCalendarPeriod(
                    period=_parse_strict_int(item.get("period"), f"{p_path}.period"),
                    start_date=_parse_strict_date(
                        item.get("start_date"), f"{p_path}.start_date"
                    ),
                    end_date=_parse_strict_date(
                        item.get("end_date"), f"{p_path}.end_date"
                    ),
                    operating_year=_parse_optional_int(
                        item.get("operating_year"), f"{p_path}.operating_year"
                    ),
                )
            )

        raw_payments = block.get("payments")
        if (
            not isinstance(raw_payments, Sequence)
            or isinstance(raw_payments, (str, bytes))
            or not raw_payments
        ):
            raise ValueError(
                f"{path}.payments must be a non-empty list of payment mappings (#2295 T8)."
            )
        payments: List[NativePayment] = []
        for idx, item in enumerate(raw_payments):
            pay_path = f"{path}.payments[{idx}]"
            if not isinstance(item, Mapping):
                raise ValueError(f"{pay_path} must be a mapping (#2295 T8).")
            pay_unknown = sorted(str(k) for k in item if str(k) not in _PAYMENT_KEYS)
            if pay_unknown:
                raise ValueError(
                    f"{pay_path} has unsupported keys {pay_unknown} (#2295 T8)."
                )
            event_key = NativeEventKey(
                period=_parse_strict_int(item.get("period"), f"{pay_path}.period"),
                event_date=_parse_strict_date(
                    item.get("event_date"), f"{pay_path}.event_date"
                ),
                tranche_id=tranche,
            )
            payments.append(
                NativePayment(
                    key=event_key,
                    interest_paid=_parse_nonneg_float(
                        item.get("interest"), f"{pay_path}.interest"
                    ),
                    principal_paid=_parse_nonneg_float(
                        item.get("principal"), f"{pay_path}.principal"
                    ),
                    senior_fee_paid=_parse_nonneg_float(
                        item.get("senior_fee_paid", 0.0),
                        f"{pay_path}.senior_fee_paid",
                    ),
                    balloon_payment=_parse_nonneg_float(
                        item.get("balloon_payment", 0.0),
                        f"{pay_path}.balloon_payment",
                    ),
                    balloon_interest_accrued=_parse_nonneg_float(
                        item.get("balloon_interest_accrued", 0.0),
                        f"{pay_path}.balloon_interest_accrued",
                    ),
                    balloon_interest_paid=_parse_nonneg_float(
                        item.get("balloon_interest_paid", 0.0),
                        f"{pay_path}.balloon_interest_paid",
                    ),
                )
            )

        try:
            native = NativeFinancingSchedule(
                periods=tuple(periods),
                tranches=(
                    NativeTranche(
                        tranche_id=tranche,
                        currency=currency,  # type: ignore[arg-type]
                        source_reference=src_ref_clean,
                    ),
                ),
                expected_events=tuple(p.key for p in payments),
                payments=tuple(payments),
                calendar_source_reference=src_ref_clean,
            )
        except ValueError as exc:
            raise ValueError(f"{path}: {exc} (#2295 T8).") from exc

        by_period_intr: Dict[int, List[float]] = {p.period: [] for p in native.periods}
        by_period_prin: Dict[int, List[float]] = {p.period: [] for p in native.periods}
        for pay in native.payments:
            by_period_intr[pay.key.period].append(pay.interest_paid)
            by_period_prin[pay.key.period].append(pay.principal_paid)

        tuples: List[Tuple[float, float, float]] = []
        for p_idx in range(len(native.periods)):
            intr = math.fsum(by_period_intr[p_idx])
            prin = math.fsum(by_period_prin[p_idx])
            tuples.append((intr, prin, intr + prin))

        total_intr = math.fsum(t[0] for t in tuples)
        total_prin = math.fsum(t[1] for t in tuples)
        resolved[tranche] = TrancheDatedSchedule(
            tranche=tranche,
            currency=currency,
            source=path,
            source_reference=src_ref_clean,
            native_schedule=native,
            period_tuples_native=tuple(tuples),
            total_interest_native=total_intr,
            total_principal_native=total_prin,
            total_service_native=total_intr + total_prin,
        )

    return resolved


def apply_dated_schedule_usd(
    dated: TrancheDatedSchedule,
    principal_after_idc_usd: float,
    construction_periods: int,
    timeline_periods: int,
) -> List[Tuple[float, float, float]]:
    """Expand a USD-denominated dated schedule onto the debt timeline."""
    if len(dated.period_tuples_native) > timeline_periods:
        raise ValueError(
            f"{dated.source}: schedule has {len(dated.period_tuples_native)} periods, "
            f"exceeding timeline_periods={timeline_periods} (#2295 T8)."
        )
    for period in range(min(construction_periods, len(dated.period_tuples_native))):
        intr, prin, svc = dated.period_tuples_native[period]
        if intr > 0.0 or prin > 0.0 or svc > 0.0:
            raise ValueError(
                f"{dated.source}: construction period {period} cannot carry scheduled "
                "debt service (#2295 T8)."
            )
    if dated.total_principal_native > principal_after_idc_usd + _PRINCIPAL_TOL:
        raise ValueError(
            f"{dated.source}: scheduled principal ({dated.total_principal_native:,.2f} USD) "
            f"exceeds tranche principal after IDC ({principal_after_idc_usd:,.2f} USD) "
            "(#2295 T8)."
        )
    out = list(dated.period_tuples_native)
    while len(out) < timeline_periods:
        out.append((0.0, 0.0, 0.0))
    return out


def apply_dated_schedule_lkr(
    dated: TrancheDatedSchedule,
    principal_after_idc_usd: float,
    construction_periods: int,
    timeline_periods: int,
    fx_rates: Sequence[Optional[float]],
) -> Tuple[
    List[Tuple[float, float, float]],
    List[float],
    List[float],
    Dict[str, Any],
]:
    """Convert a native-LKR dated schedule to USD at each period's ``fx_rate``."""
    if len(dated.period_tuples_native) > timeline_periods:
        raise ValueError(
            f"{dated.source}: schedule has {len(dated.period_tuples_native)} periods, "
            f"exceeding timeline_periods={timeline_periods} (#2295 T8)."
        )
    for period in range(min(construction_periods, len(dated.period_tuples_native))):
        intr, prin, svc = dated.period_tuples_native[period]
        if intr > 0.0 or prin > 0.0 or svc > 0.0:
            raise ValueError(
                f"{dated.source}: construction period {period} cannot carry scheduled "
                "debt service (#2295 T8)."
            )

    first_fx = next((fx for fx in fx_rates if fx and fx > 0.0), None)
    if first_fx is None:
        raise ValueError(
            f"{dated.source}: an LKR-denominated dated schedule requires a positive "
            "operating fx_rate (#2295 T8)."
        )
    principal_lkr_initial = principal_after_idc_usd * first_fx
    if dated.total_principal_native > principal_lkr_initial + (
        _PRINCIPAL_TOL * first_fx
    ):
        raise ValueError(
            f"{dated.source}: scheduled principal ({dated.total_principal_native:,.2f} LKR) "
            f"exceeds tranche principal after IDC ({principal_lkr_initial:,.2f} LKR) "
            "(#2295 T8)."
        )

    balance_lkr = principal_lkr_initial
    usd_schedule: List[Tuple[float, float, float]] = []
    opening_usd: List[float] = []
    closing_usd: List[float] = []
    translation_usd: List[float] = []
    service_lkr_series: List[float] = []
    balance_lkr_opening: List[float] = []
    previous_closing_usd = principal_after_idc_usd

    for period in range(timeline_periods):
        intr_lkr, prin_lkr, _ = (
            dated.period_tuples_native[period]
            if period < len(dated.period_tuples_native)
            else (0.0, 0.0, 0.0)
        )
        svc_lkr = intr_lkr + prin_lkr
        fx = fx_rates[period] if period < len(fx_rates) else None
        if fx is None or fx <= 0.0:
            if svc_lkr > 0.0:
                raise ValueError(
                    f"{dated.source}: period {period} needs a positive fx_rate to "
                    "translate the LKR dated schedule (#2295 T8)."
                )
            open_u = principal_after_idc_usd
            close_u = principal_after_idc_usd
            translation_usd.append(0.0)
            intr_u = 0.0
            prin_u = 0.0
            svc_u = 0.0
        else:
            open_u = balance_lkr / fx
            translation_usd.append(previous_closing_usd - open_u)
            balance_lkr_next = max(0.0, balance_lkr - prin_lkr)
            close_u = balance_lkr_next / fx
            intr_u = intr_lkr / fx
            prin_u = prin_lkr / fx
            svc_u = svc_lkr / fx
            balance_lkr = balance_lkr_next
            previous_closing_usd = close_u

        balance_lkr_opening.append(
            balance_lkr + prin_lkr if fx and fx > 0.0 else balance_lkr
        )
        opening_usd.append(open_u)
        closing_usd.append(close_u)
        usd_schedule.append((intr_u, prin_u, svc_u))
        service_lkr_series.append(svc_lkr)

    last_fx = next((fx for fx in reversed(fx_rates) if fx and fx > 0.0), first_fx)
    detail: Dict[str, Any] = {
        "principal_lkr_initial": principal_lkr_initial,
        "first_fx_rate": first_fx,
        "balance_lkr_remaining": balance_lkr,
        "balance_usd_remaining": balance_lkr / last_fx,
        "service_lkr": service_lkr_series,
        "balance_lkr_opening": balance_lkr_opening,
        "balance_usd_opening": opening_usd,
        "balance_usd_closing": closing_usd,
        "fx_translation_usd_by_period": translation_usd,
        "fx_translation_total_usd": math.fsum(translation_usd),
    }
    return usd_schedule, opening_usd, closing_usd, detail


__all__ = [
    "TrancheDatedSchedule",
    "apply_dated_schedule_lkr",
    "apply_dated_schedule_usd",
    "resolve_dated_schedules",
]
