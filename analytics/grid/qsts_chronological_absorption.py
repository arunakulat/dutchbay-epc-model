"""Opt-in QSTS self-shed absorption using the canonical chronological ledger.

The QSTS supplies available generation at the POC and an independent operator
schedule. This adapter is physical accounting only, not a coupled battery power
flow, discharge optimizer, payment determination or finance admission.
"""

from __future__ import annotations

import hashlib
import json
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
    # Optional directional ratings may narrow the shared nameplate ceiling.
    # Evidence text identifies the authored rating, not an authenticated OEM approval.
    pcs_charge_mw: float | None = None
    pcs_discharge_mw: float | None = None
    electrical_connection: str = "ac_coupled_poc"
    rated_power_evidence_ref: str | None = None


def _equal(actual: float, expected: float, label: str) -> None:
    if (
        not math.isfinite(actual)
        or not math.isfinite(expected)
        or not math.isclose(actual, expected, rel_tol=0, abs_tol=ENERGY_TOLERANCE_MWH)
    ):
        raise ValueError(
            f"QSTS chronological absorption {label} mismatch: {actual} != {expected}"
        )


def _sha256(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _ratings(settings: ChronologicalAbsorptionSettings) -> tuple[float, float]:
    if settings.electrical_connection != "ac_coupled_poc":
        raise ValueError("Only the AC-coupled POC accounting envelope is supported.")
    if not isinstance(settings.sizing, BessSizing):
        raise ValueError("sizing must be the canonical BessSizing contract.")
    settings.sizing.__post_init__()
    nameplate = settings.sizing.power_mw
    explicit = (
        settings.pcs_charge_mw is not None or settings.pcs_discharge_mw is not None
    )
    if explicit and (
        settings.pcs_charge_mw is None or settings.pcs_discharge_mw is None
    ):
        raise ValueError("Explicit PCS ratings require both directions.")
    ref = settings.rated_power_evidence_ref
    if (explicit or ref is not None) and (not isinstance(ref, str) or not ref.strip()):
        raise ValueError("Explicit PCS ratings require rated_power_evidence_ref.")
    charge = number(settings.pcs_charge_mw if explicit else nameplate, "pcs_charge_mw")
    discharge = number(
        settings.pcs_discharge_mw if explicit else nameplate, "pcs_discharge_mw"
    )
    if not (0 < charge <= nameplate and 0 < discharge <= nameplate):
        raise ValueError(
            "Directional PCS ratings must be positive and no greater than nameplate."
        )
    return charge, discharge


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
    pcs_charge_mw: float
    pcs_discharge_mw: float
    discharge_requested_mwh: tuple[float, ...]
    electrical_connection: str
    rated_power_evidence_ref: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.ledger, DispatchLedger):
            raise ValueError("chronological absorption requires a typed ledger")
        self.ledger.__post_init__()
        cap = number(self.export_cap_mw, "export_cap_mw")
        if cap <= 0:
            raise ValueError("export_cap_mw must be positive")
        cfg = self.ledger.inputs
        n = len(self.ledger.steps)
        charge = number(self.pcs_charge_mw, "pcs_charge_mw")
        discharge = number(self.pcs_discharge_mw, "pcs_discharge_mw")
        if not (
            0 < charge <= cfg.sizing.power_mw and 0 < discharge <= cfg.sizing.power_mw
        ):
            raise ValueError("Invalid directional PCS ratings.")
        if self.electrical_connection != "ac_coupled_poc":
            raise ValueError("Unsupported electrical connection.")
        ref = self.rated_power_evidence_ref
        if (
            ref is not None
            or charge != cfg.sizing.power_mw
            or discharge != cfg.sizing.power_mw
        ) and (not isinstance(ref, str) or not ref.strip()):
            raise ValueError(
                "Directional PCS ratings require rated_power_evidence_ref."
            )
        if self.ledger.steps != simulate_dispatch(cfg).steps:
            raise ValueError("Receipt must equal canonical dispatch replay.")
        profiles = (
            self.gross_generation_mwh,
            self.wind_available_mwh,
            self.solar_available_mwh,
            self.operator_requested_mwh,
            self.operator_curtailed_mwh,
            self.self_shed_mwh,
            self.discharge_requested_mwh,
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
        for idx, (g, w, s, request, op, shed, discharge_request, row) in enumerate(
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
            if shed > 0 and discharge_request > 0:
                raise ValueError(
                    "Simultaneous surplus charging and discharge is forbidden."
                )
            instruction = (
                min(discharge_request / cfg.step_h, discharge)
                if discharge_request
                else -min(shed / cfg.step_h, charge)
            )
            _equal(
                cfg.dispatch_instruction_mw[idx], instruction, f"PCS instruction {idx}"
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
            _equal(row.grid_to_bess_mwh, 0.0, f"no grid charging {idx}")
            if (
                row.bess_to_poc_mwh
                > min(
                    discharge_request,
                    discharge * cfg.step_h,
                    max(0.0, cap * cfg.step_h - g),
                )
                + ENERGY_TOLERANCE_MWH
            ):
                raise ValueError(
                    "Discharge exceeds request, PCS or uncurtailed POC headroom."
                )
            if absorbed > charge * cfg.step_h + ENERGY_TOLERANCE_MWH:
                raise ValueError("Absorption exceeds directional PCS rating.")

    def model_dump(self) -> dict[str, Any]:
        self.__post_init__()
        payload = {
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
            "pcs_charge_mw": self.pcs_charge_mw,
            "pcs_discharge_mw": self.pcs_discharge_mw,
            "discharge_requested_mwh": list(self.discharge_requested_mwh),
            "unmet_original_discharge_mwh": [
                max(0.0, requested - row.bess_to_poc_mwh)
                for requested, row in zip(
                    self.discharge_requested_mwh, self.ledger.steps, strict=True
                )
            ],
            "unmet_original_self_shed_charge_mwh": [
                max(0.0, shed - row.wind_to_bess_mwh - row.solar_to_bess_mwh)
                for shed, row in zip(self.self_shed_mwh, self.ledger.steps, strict=True)
            ],
            "electrical_connection": self.electrical_connection,
            "rated_power_evidence_ref": self.rated_power_evidence_ref,
            "bankable": False,
            "canonical_finance_eligible": False,
            "finance_reliance_granted": False,
            "m3_closure_granted": False,
            "independent_r3_approved": False,
            "scheduled_discharge_synthetic_only": True,
        }
        return {**payload, "receipt_sha256": _sha256(payload)}


def build_absorption_receipt(
    *,
    generation_mwh: Sequence[float],
    grid_instructed_mwh: Sequence[float],
    export_cap_mw: float,
    timestep_hours: float,
    settings: ChronologicalAbsorptionSettings,
    synthetic_discharge_schedule_mwh: Sequence[float] | None = None,
) -> AbsorptionReceipt:
    """Use canonical dispatch for self-shed charging; optional discharge is a synthetic probe.

    QSTS never supplies discharge. The separate explicit schedule exercises physical
    PCS/SOC/POC limits, not dispatch rights, settlement or coupled battery power flow.
    """
    if not isinstance(settings, ChronologicalAbsorptionSettings):
        raise ValueError("chronological_bess must be ChronologicalAbsorptionSettings")
    step = number(timestep_hours, "timestep_hours")
    cap = number(export_cap_mw, "export_cap_mw")
    if step not in (0.25, 1.0) or cap <= 0:
        raise ValueError(
            "chronological absorption requires positive export cap and 0.25 or 1 hour timestep"
        )
    charge_power, discharge_power = _ratings(settings)
    n = len(generation_mwh)
    discharge_requests = (
        tuple(
            number(v, "synthetic_discharge_schedule_mwh")
            for v in synthetic_discharge_schedule_mwh
        )
        if synthetic_discharge_schedule_mwh is not None
        else (0.0,) * n
    )
    if len(discharge_requests) != n or any(v < 0 for v in discharge_requests):
        raise ValueError("Discharge schedule must be aligned and nonnegative.")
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
    if any(s > 0 and d > 0 for s, d in zip(surplus, discharge_requests, strict=True)):
        raise ValueError("Simultaneous surplus charging and discharge is forbidden.")
    envelope = ChronologicalDispatchInput(
        sizing=settings.sizing,
        timestamps_utc=settings.timestamps_utc,
        step_h=step,
        wind_generation_mwh=tuple(wind_net),
        solar_generation_mwh=tuple(solar_net),
        dispatch_instruction_mw=tuple(
            min(d / step, discharge_power) if d else -min(s / step, charge_power)
            for s, d in zip(surplus, discharge_requests, strict=True)
        ),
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
        charge_power,
        discharge_power,
        discharge_requests,
        settings.electrical_connection,
        settings.rated_power_evidence_ref,
    )


def _binding(base: CurtailmentShareResult, receipt: AbsorptionReceipt) -> str:
    # Bind exact ordered raw/derived inputs, actual canonical output, manifest,
    # telemetry and enclosing provenance; not a signature or external authentication.
    return _sha256(
        {
            "schema": "dutchbay.qsts_absorption_binding.v1",
            "source_result": base.model_dump(),
            "absorption": receipt.model_dump(),
        }
    )


def absorption_provenance(has_telemetry: bool) -> str:
    evidence = (
        "QSTS feeder solve telemetry supplied"
        if has_telemetry
        else "Precomputed generation accounting; feeder solve not established"
    )
    return (
        evidence + "; canonical chronological AC accounting only. "
        "Operator reduction is not proven payment; no coupled battery flow, "
        "utility acceptance, settlement or finance eligibility."
    )


@dataclass(frozen=True)
class ChronologicalCurtailmentShareResult(CurtailmentShareResult):
    """Opt-in result with the actual ledger; the legacy default schema is unchanged."""

    absorption: AbsorptionReceipt | None = None
    absorption_binding_sha256: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if (
            not isinstance(self.absorption, AbsorptionReceipt)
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
        if any(receipt.discharge_requested_mwh):
            raise ValueError(
                "QSTS absorption is charge-only; discharge is synthetic probe only."
            )
        if (
            type(self.hours_total) is not int
            or self.hours_total != len(receipt.ledger.steps)
            or type(self.hours_self_curtailed) is not int
            or self.hours_self_curtailed != sum(v > 0 for v in receipt.self_shed_mwh)
        ):
            raise ValueError("QSTS timestep count does not match chronological receipt")
        telemetry = self.qsts_solve_telemetry
        if telemetry is not None:
            telemetry.__post_init__()
            if (
                telemetry.attempted_steps != self.hours_total
                or self.n_nonconverged_steps != telemetry.nonconverged_steps
                or self.solver_converged_all_steps
                is not (telemetry.nonconverged_steps == 0)
            ):
                raise ValueError("QSTS telemetry mismatch.")
        elif (
            self.n_nonconverged_steps is not None
            or self.solver_converged_all_steps is not None
        ):
            raise ValueError("Solver claims require QSTS telemetry.")
        if self.qsts_run_manifest is not None:
            self.qsts_run_manifest.__post_init__()
        if self.provenance != absorption_provenance(telemetry is not None):
            raise ValueError("Chronological advisory provenance mismatch.")
        base = CurtailmentShareResult(
            **{f.name: getattr(self, f.name) for f in fields(CurtailmentShareResult)}
        )
        if self.absorption_binding_sha256 != _binding(base, receipt):
            raise ValueError("Chronological absorption source binding mismatch.")

    @classmethod
    def from_split(
        cls, split: CurtailmentShareResult, receipt: AbsorptionReceipt
    ) -> ChronologicalCurtailmentShareResult:
        return cls(
            **{f.name: getattr(split, f.name) for f in fields(CurtailmentShareResult)},
            absorption=receipt,
            absorption_binding_sha256=_binding(split, receipt),
        )

    def model_dump(self) -> dict[str, Any]:
        self.__post_init__()
        result = super().model_dump()
        if self.absorption is not None:
            result["absorption"] = self.absorption.model_dump()
        return result
