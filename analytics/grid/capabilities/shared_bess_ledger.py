"""Opt-in shared storage conservation ledger; not a dispatch optimiser."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Literal, Sequence

from analytics.grid.capabilities.bess_soc import bess_soc_state, split_reserves


@dataclass(frozen=True)
class Asset:
    identity: str
    nameplate_mwh: Fraction
    soh: Fraction
    min_soc: Fraction
    max_soc: Fraction
    charge_mw: Fraction
    discharge_mw: Fraction
    charge_efficiency: Fraction
    discharge_efficiency: Fraction


@dataclass(frozen=True)
class Interval:
    asset_identity: str
    start: datetime
    end: datetime
    opening_dc_mwh: Fraction
    charge_ac_mwh: Fraction
    discharge_ac_mwh: Fraction
    auxiliary_dc_mwh: Fraction
    firming_dc_mwh: Fraction
    frequency_dc_mwh: Fraction
    absorption_dc_mwh: Fraction


@dataclass(frozen=True)
class Balance:
    start: datetime
    end: datetime
    closing_dc_mwh: Fraction
    loss_mwh: Fraction


def _label(value: str) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _rational(value: Fraction) -> bool:
    return isinstance(value, Fraction)


def _duration_hours(start: datetime, end: datetime) -> Fraction:
    if (
        not isinstance(start, datetime)
        or not isinstance(end, datetime)
        or start.utcoffset() != timedelta(0)
        or end.utcoffset() != timedelta(0)
        or end <= start
    ):
        raise ValueError("interval must have ordered UTC timestamps")
    delta = end - start
    return Fraction(
        delta.days * 86400000000 + delta.seconds * 1000000 + delta.microseconds,
        3600000000,
    )


def conserve(asset: Asset, intervals: Sequence[Interval]) -> tuple[Balance, ...]:
    """One fixed-SoH segment. Checks endpoint reserves and interval energy budgets."""
    quantities = (
        asset.nameplate_mwh,
        asset.soh,
        asset.min_soc,
        asset.max_soc,
        asset.charge_mw,
        asset.discharge_mw,
        asset.charge_efficiency,
        asset.discharge_efficiency,
    )
    if (
        not _label(asset.identity)
        or not intervals
        or not all(_rational(v) for v in quantities)
        or asset.nameplate_mwh <= 0
        or not 0 < asset.soh <= 1
        or not 0 <= asset.min_soc < asset.max_soc <= 1
        or asset.charge_mw <= 0
        or asset.discharge_mw <= 0
        or not 0 < asset.charge_efficiency <= 1
        or not 0 < asset.discharge_efficiency <= 1
    ):
        raise ValueError("invalid fixed-SoH asset or empty ledger")
    usable = asset.nameplate_mwh * asset.soh
    lower, upper = usable * asset.min_soc, usable * asset.max_soc
    grid = {
        "type": "bess",
        "energy_mwh": float(asset.nameplate_mwh),
        "soh_fraction": float(asset.soh),
        "min_soc": float(asset.min_soc),
        "max_soc": float(asset.max_soc),
    }
    out: list[Balance] = []
    for step in intervals:
        hours = _duration_hours(step.start, step.end)
        values = (
            step.opening_dc_mwh,
            step.charge_ac_mwh,
            step.discharge_ac_mwh,
            step.auxiliary_dc_mwh,
            step.firming_dc_mwh,
            step.frequency_dc_mwh,
            step.absorption_dc_mwh,
        )
        if step.asset_identity != asset.identity or any(
            not _rational(v) or v < 0 for v in values
        ):
            raise ValueError("wrong asset or invalid interval quantities")
        if out and (
            step.start != out[-1].end or step.opening_dc_mwh != out[-1].closing_dc_mwh
        ):
            raise ValueError("non-contiguous time or stored energy")
        charge, discharge = step.charge_ac_mwh, step.discharge_ac_mwh
        if charge and discharge:
            raise ValueError("simultaneous cycling unsupported")
        ec, ed = asset.charge_efficiency, asset.discharge_efficiency
        closing = (
            step.opening_dc_mwh + ec * charge - discharge / ed - step.auxiliary_dc_mwh
        )
        discharge_reserve = step.firming_dc_mwh + step.frequency_dc_mwh
        for stored in (step.opening_dc_mwh, closing):
            if not lower <= stored <= upper:
                raise ValueError("SOC outside declared window")
            state = bess_soc_state(grid, soc_fraction=float(stored / usable))
            split = split_reserves(
                state,
                firming_mwh=float(step.firming_dc_mwh),
                frequency_mwh=float(step.frequency_dc_mwh),
                curtailment_mwh=float(step.absorption_dc_mwh),
            )
            if (
                not split.feasible
                or discharge_reserve > stored - lower
                or step.absorption_dc_mwh > upper - stored
            ):
                raise ValueError("overlapping reserve claims")
        if (
            discharge + discharge_reserve * ed > asset.discharge_mw * hours
            or charge + step.absorption_dc_mwh / ec > asset.charge_mw * hours
        ):
            raise ValueError("directional converter interval energy budget exceeded")
        loss = charge * (1 - ec) + discharge * (1 / ed - 1) + step.auxiliary_dc_mwh
        if step.opening_dc_mwh + charge != closing + discharge + loss:
            raise AssertionError("energy conservation failure")
        out.append(Balance(step.start, step.end, closing, loss))
    return tuple(out)


Kind = Literal["capex", "opex", "revenue", "charging_cost"]


@dataclass(frozen=True)
class ExternalEvent:
    asset_identity: str
    source: str
    settlement_identity: str
    settlement_date: date
    currency: str
    kind: Kind
    minor_units: int
    a_bps: int
    b_bps: int


@dataclass(frozen=True)
class Allocation:
    event: ExternalEvent
    a_minor_units: Fraction
    b_minor_units: Fraction


def allocate(
    asset_identity: str, events: Sequence[ExternalEvent]
) -> tuple[Allocation, ...]:
    """Allocate each external event exactly once, before settlement rounding."""
    if not _label(asset_identity):
        raise ValueError("asset identity required")
    seen: set[str] = set()
    out: list[Allocation] = []
    for e in events:
        key = e.settlement_identity
        if (
            e.asset_identity != asset_identity
            or not _label(e.source)
            or not _label(e.settlement_identity)
            or key in seen
            or type(e.settlement_date) is not date
            or e.currency not in ("LKR", "USD")
            or e.kind not in ("capex", "opex", "revenue", "charging_cost")
            or type(e.minor_units) is not int
            or e.minor_units < 0
            or type(e.a_bps) is not int
            or type(e.b_bps) is not int
            or min(e.a_bps, e.b_bps) < 0
            or e.a_bps + e.b_bps != 10000
        ):
            raise ValueError("invalid or duplicate external settlement event")
        seen.add(key)
        a = Fraction(e.minor_units * e.a_bps, 10000)
        b = Fraction(e.minor_units * e.b_bps, 10000)
        if a + b != e.minor_units:
            raise AssertionError("monetary conservation failure")
        out.append(Allocation(e, a, b))
    return tuple(out)
