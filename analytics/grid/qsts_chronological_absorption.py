"""Opt-in QSTS self-shed absorption using the canonical chronological ledger.

The QSTS supplies available generation at the POC and an independent operator
schedule. This adapter is physical accounting only, not a coupled battery power
flow, discharge optimizer, payment determination or finance admission.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any

from analytics.contracts_v14 import CurtailmentShareResult
from analytics.storage_dispatch import simulate_dispatch
from analytics.storage_dispatch_contracts import (
    ENERGY_TOLERANCE_MWH,
    ChronologicalDispatchInput,
    DispatchLedger,
    number,
)
from analytics.storage_sizing import BessSizing


@dataclass(frozen=True)
class ChronologicalAbsorptionSettings:
    """Authored interval-aligned AC availability and battery operating envelope.

    Wind/solar availability is already net of resource outages; the existing
    QSTS aggregate must match it interval by interval. POC outage/topology changes
    require a separately qualified network schedule, not inferred here.
    """

    sizing: BessSizing
    timestamps_utc: tuple[datetime, ...]
    wind_available_mwh: tuple[float, ...]
    solar_available_mwh: tuple[float, ...]
    bess_outage: tuple[bool, ...]
    charge_efficiency: float
    discharge_efficiency: float
    soh_fraction: float
    minimum_soc_fraction: float
    maximum_soc_fraction: float
    initial_soc_fraction: float
    final_soc_fraction: float
    provenance: str


def _equal(actual: float, expected: float, label: str) -> None:
    if (
        not math.isfinite(actual)
        or not math.isfinite(expected)
        or not math.isclose(actual, expected, rel_tol=0, abs_tol=ENERGY_TOLERANCE_MWH)
    ):
        raise ValueError(
            f"QSTS chronological absorption {label} mismatch: {actual} != {expected}"
        )


@dataclass(frozen=True)
class AbsorptionReceipt:
    """Exact per-interval operator/self-shed custody and canonical dispatch ledger."""

    gross_generation_mwh: tuple[float, ...]
    wind_available_mwh: tuple[float, ...]
    solar_available_mwh: tuple[float, ...]
    operator_requested_mwh: tuple[float, ...]
    operator_curtailed_mwh: tuple[float, ...]
    self_shed_mwh: tuple[float, ...]
    export_cap_mw: float
    ledger: DispatchLedger

    def __post_init__(self) -> None:
        if not isinstance(self.ledger, DispatchLedger):
            raise ValueError("chronological absorption requires a typed ledger")
        self.ledger.__post_init__()
        cap = number(self.export_cap_mw, "export_cap_mw")
        if cap <= 0:
            raise ValueError("export_cap_mw must be positive")
        cfg = self.ledger.inputs
        n = len(self.ledger.steps)
        profiles = (
            self.gross_generation_mwh,
            self.wind_available_mwh,
            self.solar_available_mwh,
            self.operator_requested_mwh,
            self.operator_curtailed_mwh,
            self.self_shed_mwh,
        )
        for profile in profiles:
            if (
                type(profile) is not tuple
                or len(profile) != n
                or any(number(v, "receipt profile") < 0 for v in profile)
            ):
                raise ValueError(
                    "absorption receipt profiles must be immutable, aligned and nonnegative"
                )
        for idx, (g, w, s, request, op, shed, row) in enumerate(
            zip(*profiles, self.ledger.steps, strict=True)
        ):
            _equal(w + s, g, f"technology gross {idx}")
            _equal(op, min(request, g, cap * cfg.step_h), f"operator allocation {idx}")
            _equal(shed, max(0.0, g - cap * cfg.step_h), f"original self-shed {idx}")
            _equal(
                cfg.poc_limit_mw[idx],
                max(0.0, cap - op / cfg.step_h),
                f"net POC cap {idx}",
            )
            _equal(
                cfg.dispatch_instruction_mw[idx],
                -shed / cfg.step_h,
                f"charge request {idx}",
            )
            wind = (g - op) * (w / (w + s)) if w + s else 0.0
            _equal(cfg.wind_generation_mwh[idx], wind, f"wind custody {idx}")
            _equal(
                cfg.solar_generation_mwh[idx],
                max(0.0, g - op - wind),
                f"solar custody {idx}",
            )
            if (
                cfg.wind_outage[idx]
                or cfg.solar_outage[idx]
                or cfg.poc_outage[idx]
                or cfg.charge_source[idx] != ("renewable" if shed > 0 else "none")
            ):
                raise ValueError(
                    "receipt must use supplied net availability, renewable-only charging and explicit fixed POC envelope"
                )
            absorbed = row.wind_to_bess_mwh + row.solar_to_bess_mwh
            exported = row.wind_to_poc_mwh + row.solar_to_poc_mwh
            residual = row.wind_curtailed_mwh + row.solar_curtailed_mwh
            _equal(absorbed + residual, shed, f"self-shed partition {idx}")
            _equal(op + absorbed + residual + exported, g, f"gross custody {idx}")
            _equal(exported, min(g, cap * cfg.step_h) - op, f"export {idx}")
            _equal(
                row.grid_to_bess_mwh + row.bess_to_poc_mwh,
                0.0,
                f"no grid charging or discharge {idx}",
            )

    def model_dump(self) -> dict[str, Any]:
        return {
            "gross_generation_mwh": list(self.gross_generation_mwh),
            "wind_available_mwh": list(self.wind_available_mwh),
            "solar_available_mwh": list(self.solar_available_mwh),
            "elapsed_hours": len(self.ledger.steps) * self.ledger.inputs.step_h,
            "self_shed_hours": sum(v > 0 for v in self.self_shed_mwh)
            * self.ledger.inputs.step_h,
            "operator_requested_mwh": list(self.operator_requested_mwh),
            "operator_curtailed_mwh": list(self.operator_curtailed_mwh),
            "self_shed_mwh": list(self.self_shed_mwh),
            "export_cap_mw": self.export_cap_mw,
            "ledger": self.ledger.model_dump(),
            "bankable": False,
            "canonical_finance_eligible": False,
        }


def build_absorption_receipt(
    *,
    generation_mwh: Sequence[float],
    grid_instructed_mwh: Sequence[float],
    export_cap_mw: float,
    timestep_hours: float,
    settings: ChronologicalAbsorptionSettings,
) -> AbsorptionReceipt:
    """Derive charge-only requests from original self-shed, never operator energy."""
    if not isinstance(settings, ChronologicalAbsorptionSettings):
        raise ValueError("chronological_bess must be ChronologicalAbsorptionSettings")
    step = number(timestep_hours, "timestep_hours")
    cap = number(export_cap_mw, "export_cap_mw")
    if step not in (0.25, 1.0) or cap <= 0:
        raise ValueError(
            "chronological absorption requires positive export cap and 0.25 or 1 hour timestep"
        )
    n = len(generation_mwh)
    if not n or len(grid_instructed_mwh) != n:
        raise ValueError(
            "QSTS generation and operator profiles must be aligned and nonempty"
        )
    for name in (
        "timestamps_utc",
        "wind_available_mwh",
        "solar_available_mwh",
        "bess_outage",
    ):
        series = getattr(settings, name)
        if type(series) is not tuple or len(series) != n:
            raise ValueError(f"{name} must be an aligned immutable tuple")
    gross, requested, operator, surplus, wind_net, solar_net, caps = (
        [] for _ in range(7)
    )
    for index, (g0, i0, w0, s0) in enumerate(
        zip(
            generation_mwh,
            grid_instructed_mwh,
            settings.wind_available_mwh,
            settings.solar_available_mwh,
            strict=True,
        )
    ):
        g, i, w, s = (
            number(v, name)
            for v, name in (
                (g0, "generation_mwh"),
                (i0, "grid_instructed_mwh"),
                (w0, "wind_available_mwh"),
                (s0, "solar_available_mwh"),
            )
        )
        if min(g, i, w, s) < 0:
            raise ValueError("QSTS chronological profiles must be nonnegative")
        _equal(w + s, g, f"technology availability at interval {index}")
        # Normalize the split against the independently supplied aggregate to
        # avoid tiny rounding differences; no operator MWh enters the ledger.
        curtailed = min(i, g, cap * step)
        remaining = g - curtailed
        wind = remaining * (w / (w + s)) if w + s else 0.0
        gross.append(g)
        requested.append(i)
        operator.append(curtailed)
        surplus.append(max(0.0, g - cap * step))
        wind_net.append(wind)
        solar_net.append(max(0.0, remaining - wind))
        caps.append(max(0.0, cap - curtailed / step))
    envelope = ChronologicalDispatchInput(
        sizing=settings.sizing,
        timestamps_utc=settings.timestamps_utc,
        step_h=step,
        wind_generation_mwh=tuple(wind_net),
        solar_generation_mwh=tuple(solar_net),
        dispatch_instruction_mw=tuple(-s / step for s in surplus),
        poc_limit_mw=tuple(caps),
        wind_outage=(False,) * n,
        solar_outage=(False,) * n,
        bess_outage=settings.bess_outage,
        poc_outage=(False,) * n,
        charge_source=tuple("renewable" if s > 0 else "none" for s in surplus),
        charge_efficiency=settings.charge_efficiency,
        discharge_efficiency=settings.discharge_efficiency,
        soh_fraction=settings.soh_fraction,
        minimum_soc_fraction=settings.minimum_soc_fraction,
        maximum_soc_fraction=settings.maximum_soc_fraction,
        initial_soc_fraction=settings.initial_soc_fraction,
        final_soc_fraction=settings.final_soc_fraction,
        poc_flow_basis="gross_sum",
        allocation_policy="charge_then_generation_then_discharge",
        tariff_terms="No settlement or payment entitlement established",
        ld_terms="No LD valuation or dispatch rights established",
        provenance=settings.provenance,
    )
    ledger = simulate_dispatch(envelope)
    return AbsorptionReceipt(
        tuple(gross),
        settings.wind_available_mwh,
        settings.solar_available_mwh,
        tuple(requested),
        tuple(operator),
        tuple(surplus),
        cap,
        ledger,
    )


@dataclass(frozen=True)
class ChronologicalCurtailmentShareResult(CurtailmentShareResult):
    """Opt-in result with the actual ledger; the legacy default schema is unchanged."""

    absorption: AbsorptionReceipt | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if (
            self.absorption is None
            or self.ran is not True
            or self.bankable
            or self.canonical_finance_eligible
        ):
            raise ValueError(
                "chronological absorption result requires a nonbankable advisory ledger"
            )

        self.absorption.__post_init__()
        receipt = self.absorption
        gross = sum(receipt.gross_generation_mwh)
        operator = sum(receipt.operator_curtailed_mwh)
        shed = sum(receipt.self_shed_mwh)
        absorbed = sum(
            row.wind_to_bess_mwh + row.solar_to_bess_mwh for row in receipt.ledger.steps
        )
        residual = sum(
            row.wind_curtailed_mwh + row.solar_curtailed_mwh
            for row in receipt.ledger.steps
        )
        for name, expected in (
            ("export_cap_mw", receipt.export_cap_mw),
            ("gross_energy_mwh", gross),
            ("deemed_paid_energy_mwh", operator),
            ("self_curtailed_pre_bess_mwh", shed),
            ("curtailed_total_mwh", operator + shed),
            ("bess_absorbed_energy_mwh", absorbed),
            ("self_curtailed_energy_mwh", residual),
            ("deemed_paid_pct", operator / gross * 100 if gross else 0.0),
            ("self_curtailed_pct", residual / gross * 100 if gross else 0.0),
        ):
            _equal(number(getattr(self, name), name), expected, name)
        if self.hours_total != len(receipt.ledger.steps):
            raise ValueError("QSTS timestep count does not match chronological receipt")

    @classmethod
    def from_split(
        cls, split: CurtailmentShareResult, receipt: AbsorptionReceipt
    ) -> ChronologicalCurtailmentShareResult:
        return cls(
            **{f.name: getattr(split, f.name) for f in fields(CurtailmentShareResult)},
            absorption=receipt,
        )

    def model_dump(self) -> dict[str, Any]:
        self.__post_init__()
        result = super().model_dump()
        if self.absorption is not None:
            result["absorption"] = self.absorption.model_dump()
        return result
