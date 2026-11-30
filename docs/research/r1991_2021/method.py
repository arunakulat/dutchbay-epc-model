"""Source-independent shared BESS accounting oracle, not a dispatch optimizer."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction as F
from typing import Mapping, Sequence

from analytics.grid.capabilities.bess_soc import bess_soc_state, split_reserves


@dataclass(frozen=True)
class Asset:
    nameplate: F
    soh: F
    minimum_soc: F
    maximum_soc: F
    power_mw: F
    charge_efficiency: F
    discharge_efficiency: F


@dataclass(frozen=True)
class Interval:
    index: int
    duration_hours: F
    opening_dc: F
    charge_ac: F
    discharge_ac: F
    auxiliary_dc: F
    firming_dc: F
    frequency_dc: F
    absorption_dc: F


@dataclass(frozen=True)
class Balance:
    closing_dc: F
    loss: F


def check(asset: Asset, steps: Sequence[Interval]) -> tuple[Balance, ...]:
    if (
        not steps
        or asset.nameplate <= 0
        or not 0 < asset.soh <= 1
        or not 0 <= asset.minimum_soc < asset.maximum_soc <= 1
        or asset.power_mw <= 0
        or not 0 < asset.charge_efficiency <= 1
        or not 0 < asset.discharge_efficiency <= 1
    ):
        raise ValueError("invalid asset or empty interval ledger")
    if any(type(s.index) is not int or s.index != i for i, s in enumerate(steps)):
        raise ValueError("missing, repeated or reordered interval")
    grid = {
        "type": "bess",
        "energy_mwh": float(asset.nameplate),
        "soh_fraction": float(asset.soh),
        "min_soc": float(asset.minimum_soc),
        "max_soc": float(asset.maximum_soc),
    }
    usable = asset.nameplate * asset.soh
    out: list[Balance] = []
    for step in steps:
        if step.duration_hours <= 0 or any(
            x < 0
            for x in (
                step.opening_dc,
                step.charge_ac,
                step.discharge_ac,
                step.auxiliary_dc,
                step.firming_dc,
                step.frequency_dc,
                step.absorption_dc,
            )
        ):
            raise ValueError("invalid interval quantity")
        if out and step.opening_dc != out[-1].closing_dc:
            raise ValueError("discontinuous physical ledger")
        if step.charge_ac and step.discharge_ac:
            raise ValueError("simultaneous cycling unsupported")
        end = (
            step.opening_dc
            + asset.charge_efficiency * step.charge_ac
            - step.discharge_ac / asset.discharge_efficiency
            - step.auxiliary_dc
        )
        for stored in (step.opening_dc, end):
            if not asset.minimum_soc * usable <= stored <= asset.maximum_soc * usable:
                raise ValueError("SOC outside declared window")
            state = bess_soc_state(grid, soc_fraction=float(stored / usable))
            split = split_reserves(
                state,
                firming_mwh=float(step.firming_dc),
                frequency_mwh=float(step.frequency_dc),
                curtailment_mwh=float(step.absorption_dc),
            )
            if (
                not split.feasible
                or step.firming_dc + step.frequency_dc
                > stored - asset.minimum_soc * usable
                or step.absorption_dc > asset.maximum_soc * usable - stored
            ):
                raise ValueError("overlapping reserve claims")
        if (
            step.discharge_ac
            + (step.firming_dc + step.frequency_dc) * asset.discharge_efficiency
            > asset.power_mw * step.duration_hours
            or step.charge_ac + step.absorption_dc / asset.charge_efficiency
            > asset.power_mw * step.duration_hours
        ):
            raise ValueError("directional power/energy budget exceeded")
        loss = (
            step.charge_ac * (1 - asset.charge_efficiency)
            + step.discharge_ac * (1 / asset.discharge_efficiency - 1)
            + step.auxiliary_dc
        )
        if step.opening_dc + step.charge_ac != end + step.discharge_ac + loss:
            raise AssertionError("conservation")
        out.append(Balance(end, loss))
    return tuple(out)


@dataclass(frozen=True)
class Event:
    identity: str
    currency: str
    kind: str
    minor_units: int


def allocate(
    events: Sequence[Event], shares_bps: Mapping[str, int]
) -> tuple[dict[tuple[str, str], int], dict[str, dict[tuple[str, str], F]]]:
    if (
        set(shares_bps) != {"A", "B"}
        or any(type(v) is not int or v < 0 for v in shares_bps.values())
        or sum(shares_bps.values()) != 10000
    ):
        raise ValueError("invalid allocation")
    totals: dict[tuple[str, str], int] = {}
    allocations: dict[str, dict[tuple[str, str], F]] = {"A": {}, "B": {}}
    seen = set()
    for e in events:
        if (
            not e.identity
            or e.identity in seen
            or e.currency not in ("LKR", "USD")
            or e.kind not in ("capex", "opex", "revenue")
            or type(e.minor_units) is not int
            or e.minor_units < 0
        ):
            raise ValueError("invalid or duplicate monetary event")
        seen.add(e.identity)
        key = e.currency, e.kind
        totals[key] = totals.get(key, 0) + e.minor_units
        for spv, bps in shares_bps.items():
            allocations[spv][key] = allocations[spv].get(key, F(0)) + F(
                e.minor_units * bps, 10000
            )
    return totals, allocations
