"""Fail-closed chronological PCS-limited BESS curtailment absorption qualifier (#2346).

Independently qualifies chronological per-step PCS-constrained BESS curtailment
absorption against the headroom-only advisory accounting in
``analytics.grid.curtailment_qsts.split_curtailment`` before any finance reliance.

Governance boundaries (always enforced):
- ``finance_reliance_granted`` is always ``False``.
- ``m3_closure_granted`` is always ``False``.
- ``synthetic_probe_only`` is always ``True`` unless externally qualified by an
  independent R3 review with authenticated feeder/dispatch evidence.
- ``independent_r3_approved`` is always ``False``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final, Sequence

from analytics.contracts_v14 import CurtailmentShareResult
from analytics.grid.curtailment_qsts import split_curtailment

_ENERGY_TOL: Final[float] = 1e-9
_VALID_CONNECTIONS: Final[frozenset[str]] = frozenset(
    {"ac_coupled_poc", "dc_coupled_behind_inverter", "dedicated_bess_feeder"}
)


class PCSCurtailmentQualificationError(ValueError):
    """Raised when PCS-limited BESS curtailment inputs or invariants fail closed."""


def _require_finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PCSCurtailmentQualificationError(
            f"{name} must be a real number (not bool), got {type(value).__name__}"
        )
    out = float(value)
    if not math.isfinite(out):
        raise PCSCurtailmentQualificationError(f"{name} must be finite, got {value!r}")
    return out


def _require_non_empty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PCSCurtailmentQualificationError(f"{name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True)
class BESSPCSDispatchSpec:
    """Validated physical and operating boundary for chronological PCS charging."""

    pcs_charge_mw: float
    pcs_discharge_mw: float
    nominal_energy_mwh: float
    charge_efficiency: float
    discharge_efficiency: float
    soh: float
    soc_min_frac: float
    soc_max_frac: float
    initial_soc_frac: float
    electrical_connection: str
    rated_power_evidence_ref: str

    def __post_init__(self) -> None:
        p_chg = _require_finite_number(self.pcs_charge_mw, "pcs_charge_mw")
        p_dis = _require_finite_number(self.pcs_discharge_mw, "pcs_discharge_mw")
        e_nom = _require_finite_number(self.nominal_energy_mwh, "nominal_energy_mwh")
        eta_c = _require_finite_number(self.charge_efficiency, "charge_efficiency")
        eta_d = _require_finite_number(
            self.discharge_efficiency, "discharge_efficiency"
        )
        soh = _require_finite_number(self.soh, "soh")
        soc_min = _require_finite_number(self.soc_min_frac, "soc_min_frac")
        soc_max = _require_finite_number(self.soc_max_frac, "soc_max_frac")
        soc_init = _require_finite_number(self.initial_soc_frac, "initial_soc_frac")
        conn = _require_non_empty_str(
            self.electrical_connection, "electrical_connection"
        )
        _require_non_empty_str(
            self.rated_power_evidence_ref, "rated_power_evidence_ref"
        )

        if p_chg <= 0.0:
            raise PCSCurtailmentQualificationError("pcs_charge_mw must be > 0")
        if p_dis <= 0.0:
            raise PCSCurtailmentQualificationError("pcs_discharge_mw must be > 0")
        if e_nom <= 0.0:
            raise PCSCurtailmentQualificationError("nominal_energy_mwh must be > 0")
        if not (0.0 < eta_c <= 1.0):
            raise PCSCurtailmentQualificationError(
                "charge_efficiency must be in (0, 1]"
            )
        if not (0.0 < eta_d <= 1.0):
            raise PCSCurtailmentQualificationError(
                "discharge_efficiency must be in (0, 1]"
            )
        if not (0.0 < soh <= 1.0):
            raise PCSCurtailmentQualificationError("soh must be in (0, 1]")
        if not (0.0 <= soc_min < soc_max <= 1.0):
            raise PCSCurtailmentQualificationError(
                "operating window must satisfy 0 <= soc_min_frac < soc_max_frac <= 1"
            )
        if not (soc_min - _ENERGY_TOL <= soc_init <= soc_max + _ENERGY_TOL):
            raise PCSCurtailmentQualificationError(
                "initial_soc_frac must lie within [soc_min_frac, soc_max_frac]"
            )
        if conn not in _VALID_CONNECTIONS:
            raise PCSCurtailmentQualificationError(
                f"electrical_connection must be one of {sorted(_VALID_CONNECTIONS)}, got {conn!r}"
            )

    @property
    def usable_energy_mwh(self) -> float:
        return self.nominal_energy_mwh * self.soh

    @property
    def soc_min_mwh(self) -> float:
        return self.usable_energy_mwh * self.soc_min_frac

    @property
    def soc_max_mwh(self) -> float:
        return self.usable_energy_mwh * self.soc_max_frac

    @property
    def initial_soc_mwh(self) -> float:
        return self.usable_energy_mwh * self.initial_soc_frac


@dataclass(frozen=True)
class StepCurtailmentTrace:
    """Single-step chronological energy accounting trace."""

    step_index: int
    gross_generation_mwh: float
    export_ceiling_mwh: float
    self_surplus_mwh: float
    deemed_paid_mwh: float
    pcs_charge_ceiling_mwh: float
    ac_headroom_before_mwh: float
    bess_absorbed_mwh: float
    net_self_curtailed_mwh: float
    bess_discharged_ac_mwh: float
    soc_before_mwh: float
    soc_after_mwh: float
    pcs_rate_binding: bool
    soc_ceiling_binding: bool


@dataclass(frozen=True)
class ChronologicalPCSQualificationReport:
    """Immutable qualification report for chronological PCS-limited BESS charging."""

    steps: tuple[StepCurtailmentTrace, ...]
    timestep_hours: float
    export_cap_mw: float
    gross_energy_mwh: float
    deemed_paid_energy_mwh: float
    self_curtailed_pre_bess_mwh: float
    bess_absorbed_energy_mwh: float
    net_self_curtailed_energy_mwh: float
    total_bess_discharged_ac_mwh: float
    initial_soc_mwh: float
    final_soc_mwh: float
    pcs_binding_steps: int
    soc_binding_steps: int
    electrical_connection: str
    rated_power_evidence_ref: str
    energy_conserved: bool
    finance_reliance_granted: bool = False
    m3_closure_granted: bool = False
    synthetic_probe_only: bool = True
    independent_r3_approved: bool = False


@dataclass(frozen=True)
class HeadroomVsPCSComparison:
    """Comparison between headroom-only advisory split and PCS-limited chronological split."""

    advisory_result: CurtailmentShareResult
    pcs_report: ChronologicalPCSQualificationReport
    headroom_only_absorbed_mwh: float
    pcs_qualified_absorbed_mwh: float
    over_absorption_delta_mwh: float
    exceeds_pcs_ceiling: bool
    finance_reliance_granted: bool = False
    independent_r3_approved: bool = False


def qualify_chronological_pcs_curtailment(
    *,
    generation_mwh: Sequence[float],
    export_cap_mw: float,
    grid_instructed_mwh: Sequence[float],
    timestep_hours: float,
    bess_spec: BESSPCSDispatchSpec,
    discharge_schedule_mwh: Sequence[float] | None = None,
) -> ChronologicalPCSQualificationReport:
    """Qualify chronological per-step PCS-constrained BESS curtailment absorption.

    Enforces:
    - Strict finiteness and non-boolean typing on all numeric inputs.
    - Separate accounting of plant self-shed surplus vs. operator-instructed
      deemed-paid curtailment (capped at exported energy below export_cap_mw).
    - Per-step PCS charge rate ceiling (``pcs_charge_mw * timestep_hours``),
      directional efficiency, SoH, and operating SoC window.
    - Zero simultaneous charge/discharge double-counting in any timestep.
    - Exact per-step and aggregate energy conservation.
    """
    if type(bess_spec) is not BESSPCSDispatchSpec:
        raise PCSCurtailmentQualificationError(
            "bess_spec must be an exact BESSPCSDispatchSpec instance"
        )
    cap_mw = _require_finite_number(export_cap_mw, "export_cap_mw")
    step_h = _require_finite_number(timestep_hours, "timestep_hours")
    if cap_mw <= 0.0:
        raise PCSCurtailmentQualificationError("export_cap_mw must be > 0")
    if step_h <= 0.0:
        raise PCSCurtailmentQualificationError("timestep_hours must be > 0")

    n_steps = len(generation_mwh)
    if n_steps == 0:
        raise PCSCurtailmentQualificationError("generation_mwh must be non-empty")
    if len(grid_instructed_mwh) != n_steps:
        raise PCSCurtailmentQualificationError(
            "grid_instructed_mwh must have the same length as generation_mwh"
        )
    if discharge_schedule_mwh is not None and len(discharge_schedule_mwh) != n_steps:
        raise PCSCurtailmentQualificationError(
            "discharge_schedule_mwh must have the same length as generation_mwh"
        )

    cap_mwh = cap_mw * step_h
    pcs_charge_ceiling_mwh = bess_spec.pcs_charge_mw * step_h
    pcs_discharge_ceiling_mwh = bess_spec.pcs_discharge_mw * step_h
    soc_min_mwh = bess_spec.soc_min_mwh
    soc_max_mwh = bess_spec.soc_max_mwh
    soc_mwh = bess_spec.initial_soc_mwh

    traces: list[StepCurtailmentTrace] = []
    gross_total = 0.0
    deemed_total = 0.0
    self_pre_total = 0.0
    absorbed_total = 0.0
    net_self_total = 0.0
    discharged_total = 0.0
    pcs_binding_count = 0
    soc_binding_count = 0

    for idx in range(n_steps):
        gen_t = _require_finite_number(generation_mwh[idx], f"generation_mwh[{idx}]")
        instr_t = _require_finite_number(
            grid_instructed_mwh[idx], f"grid_instructed_mwh[{idx}]"
        )
        if gen_t < 0.0:
            raise PCSCurtailmentQualificationError(
                f"generation_mwh[{idx}] must be >= 0, got {gen_t}"
            )
        if instr_t < 0.0:
            raise PCSCurtailmentQualificationError(
                f"grid_instructed_mwh[{idx}] must be >= 0, got {instr_t}"
            )

        req_discharge = 0.0
        if discharge_schedule_mwh is not None:
            req_discharge = _require_finite_number(
                discharge_schedule_mwh[idx], f"discharge_schedule_mwh[{idx}]"
            )
            if req_discharge < 0.0:
                raise PCSCurtailmentQualificationError(
                    f"discharge_schedule_mwh[{idx}] must be >= 0, got {req_discharge}"
                )

        surplus_t = max(0.0, gen_t - cap_mwh)
        exported_below_cap_t = min(gen_t, cap_mwh)
        deemed_t = min(instr_t, exported_below_cap_t)

        if surplus_t > _ENERGY_TOL and req_discharge > _ENERGY_TOL:
            raise PCSCurtailmentQualificationError(
                f"step {idx}: simultaneous surplus charging and scheduled discharge "
                "is forbidden (no double-counting)"
            )

        soc_before = soc_mwh
        remaining_dc_headroom = max(0.0, soc_max_mwh - soc_before)
        ac_headroom_before = remaining_dc_headroom / bess_spec.charge_efficiency

        absorbed_t = 0.0
        discharged_ac_t = 0.0
        pcs_binding = False
        soc_binding = False

        if surplus_t > _ENERGY_TOL:
            absorbed_t = min(surplus_t, pcs_charge_ceiling_mwh, ac_headroom_before)
            if (
                surplus_t > pcs_charge_ceiling_mwh + _ENERGY_TOL
                and absorbed_t <= pcs_charge_ceiling_mwh + _ENERGY_TOL
                and pcs_charge_ceiling_mwh <= ac_headroom_before + _ENERGY_TOL
            ):
                pcs_binding = True
                pcs_binding_count += 1
            if (
                surplus_t > ac_headroom_before + _ENERGY_TOL
                and absorbed_t <= ac_headroom_before + _ENERGY_TOL
                and ac_headroom_before <= pcs_charge_ceiling_mwh + _ENERGY_TOL
            ):
                soc_binding = True
                soc_binding_count += 1
            soc_mwh = soc_before + absorbed_t * bess_spec.charge_efficiency
        elif req_discharge > _ENERGY_TOL:
            available_ac_discharge = (
                max(0.0, soc_before - soc_min_mwh) * bess_spec.discharge_efficiency
            )
            discharged_ac_t = min(
                req_discharge, pcs_discharge_ceiling_mwh, available_ac_discharge
            )
            soc_mwh = soc_before - discharged_ac_t / bess_spec.discharge_efficiency

        net_self_t = surplus_t - absorbed_t
        if abs((absorbed_t + net_self_t) - surplus_t) > _ENERGY_TOL:
            raise PCSCurtailmentQualificationError(
                f"step {idx}: energy conservation violated"
            )
        if soc_mwh < soc_min_mwh - _ENERGY_TOL or soc_mwh > soc_max_mwh + _ENERGY_TOL:
            raise PCSCurtailmentQualificationError(
                f"step {idx}: SoC {soc_mwh:.6f} MWh outside [{soc_min_mwh:.6f}, {soc_max_mwh:.6f}]"
            )

        gross_total += gen_t
        deemed_total += deemed_t
        self_pre_total += surplus_t
        absorbed_total += absorbed_t
        net_self_total += net_self_t
        discharged_total += discharged_ac_t

        traces.append(
            StepCurtailmentTrace(
                step_index=idx,
                gross_generation_mwh=gen_t,
                export_ceiling_mwh=cap_mwh,
                self_surplus_mwh=surplus_t,
                deemed_paid_mwh=deemed_t,
                pcs_charge_ceiling_mwh=pcs_charge_ceiling_mwh,
                ac_headroom_before_mwh=ac_headroom_before,
                bess_absorbed_mwh=absorbed_t,
                net_self_curtailed_mwh=net_self_t,
                bess_discharged_ac_mwh=discharged_ac_t,
                soc_before_mwh=soc_before,
                soc_after_mwh=soc_mwh,
                pcs_rate_binding=pcs_binding,
                soc_ceiling_binding=soc_binding,
            )
        )

    if abs((absorbed_total + net_self_total) - self_pre_total) > _ENERGY_TOL * max(
        1.0, float(n_steps)
    ):
        raise PCSCurtailmentQualificationError(
            "aggregate self-curtailment conservation violated"
        )

    return ChronologicalPCSQualificationReport(
        steps=tuple(traces),
        timestep_hours=step_h,
        export_cap_mw=cap_mw,
        gross_energy_mwh=gross_total,
        deemed_paid_energy_mwh=deemed_total,
        self_curtailed_pre_bess_mwh=self_pre_total,
        bess_absorbed_energy_mwh=absorbed_total,
        net_self_curtailed_energy_mwh=net_self_total,
        total_bess_discharged_ac_mwh=discharged_total,
        initial_soc_mwh=bess_spec.initial_soc_mwh,
        final_soc_mwh=soc_mwh,
        pcs_binding_steps=pcs_binding_count,
        soc_binding_steps=soc_binding_count,
        electrical_connection=bess_spec.electrical_connection,
        rated_power_evidence_ref=bess_spec.rated_power_evidence_ref,
        energy_conserved=True,
        finance_reliance_granted=False,
        m3_closure_granted=False,
        synthetic_probe_only=True,
        independent_r3_approved=False,
    )


def compare_headroom_only_vs_pcs(
    *,
    generation_mwh: Sequence[float],
    export_cap_mw: float,
    grid_instructed_mwh: Sequence[float],
    timestep_hours: float,
    bess_spec: BESSPCSDispatchSpec,
    feeder_source: str = "synthetic_pcs_probe_2346",
) -> HeadroomVsPCSComparison:
    """Compare headroom-only ``split_curtailment`` against PCS-qualified charging."""
    pcs_report = qualify_chronological_pcs_curtailment(
        generation_mwh=generation_mwh,
        export_cap_mw=export_cap_mw,
        grid_instructed_mwh=grid_instructed_mwh,
        timestep_hours=timestep_hours,
        bess_spec=bess_spec,
    )
    advisory = split_curtailment(
        generation_mwh=generation_mwh,
        export_cap_mw=export_cap_mw,
        grid_instructed_mwh=grid_instructed_mwh,
        timestep_hours=timestep_hours,
        bess_grid={
            "type": "bess",
            "energy_mwh": bess_spec.nominal_energy_mwh,
            "soh_fraction": bess_spec.soh,
            "min_soc": bess_spec.soc_min_frac,
            "max_soc": bess_spec.soc_max_frac,
            "soc_fraction": bess_spec.initial_soc_frac,
        },
        feeder_source=feeder_source,
        feeder_input_kind="test_fixture",
        generated_input=True,
        observed_network_data=False,
        site_representative=False,
        canonical_finance_eligible=False,
    )
    if advisory.bess_absorbed_energy_mwh is None:
        raise PCSCurtailmentQualificationError(
            "advisory split_curtailment returned None for bess_absorbed_energy_mwh"
        )
    headroom_absorbed = float(advisory.bess_absorbed_energy_mwh)
    over_delta = headroom_absorbed - pcs_report.bess_absorbed_energy_mwh
    return HeadroomVsPCSComparison(
        advisory_result=advisory,
        pcs_report=pcs_report,
        headroom_only_absorbed_mwh=headroom_absorbed,
        pcs_qualified_absorbed_mwh=pcs_report.bess_absorbed_energy_mwh,
        over_absorption_delta_mwh=over_delta,
        exceeds_pcs_ceiling=over_delta > _ENERGY_TOL,
        finance_reliance_granted=False,
        independent_r3_approved=False,
    )
