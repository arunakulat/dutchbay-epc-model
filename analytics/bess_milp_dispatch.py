"""Default-off deterministic LP/MILP chronological BESS economic dispatch optimizer (#3051)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Literal, Optional, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csc_matrix

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)
from analytics.storage_dispatch_contracts import ENERGY_TOLERANCE_MWH
from analytics.storage_sizing import BessSizing

_VARS_PER_STEP = 8  # arch01: MILP decision variables per chronological time step
_CONSTRAINTS_PER_STEP = 5  # arch01: linear balance/exclusion/backing rows per step

_IDX_C_REN = 0  # arch01: variable slot offset for renewable charge (MWh)
_IDX_C_GRID = 1  # arch01: variable slot offset for grid charge (MWh)
_IDX_DISCHARGE = 2  # arch01: variable slot offset for BESS discharge to POC (MWh)
_IDX_E_REN = 3  # arch01: variable slot offset for direct renewable export (MWh)
_IDX_CURT = 4  # arch01: variable slot offset for curtailed renewable energy (MWh)
_IDX_RES = 5  # arch01: variable slot offset for ancillary reserve (MW)
_IDX_SOC_END = 6  # arch01: variable slot offset for step-ending SOC (MWh)
_IDX_Z_CHARGE = 7  # arch01: variable slot offset for binary charging mode


class BessMilpInfeasibleError(ValueError):
    """Raised fail-closed when the BESS MILP solver does not reach optimality."""


def _require_finite_number(value: object, field_name: str) -> float:
    """Validate an explicit finite numeric scalar without bool/string coercion."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{field_name} must be an explicit finite number.")
    try:
        numeric = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an explicit finite number.") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{field_name} must be finite.")
    return numeric


def _coerce_finite_tuple(
    raw: object,
    field_name: str,
    *,
    non_negative: bool = False,
) -> tuple[float, ...]:
    """Validate a sequence of explicit finite numbers without bool/string coercion."""
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, Sequence):
        raise ValueError(f"{field_name} must be a sequence of finite numbers.")
    out: list[float] = []
    for index, item in enumerate(raw):
        val = _require_finite_number(item, f"{field_name}[{index}]")
        if non_negative and val < 0.0:
            raise ValueError(f"{field_name}[{index}] must be >= 0.")
        out.append(val)
    return tuple(out)


def _clean_zero(value: float) -> float:
    """Snap sub-tolerance boundary values near zero and normalize signed zero."""
    if abs(value) <= ENERGY_TOLERANCE_MWH:
        return 0.0
    return float(value)


class BessMilpDispatchInput(BaseModel):
    """Strict, immutable input contract for chronological BESS MILP dispatch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    power_mw: float = Field(gt=0.0)
    energy_mwh: float = Field(gt=0.0)
    soh_fraction: float = Field(gt=0.0, le=1.0)
    charge_efficiency: float = Field(gt=0.0, le=1.0)
    discharge_efficiency: float = Field(gt=0.0, le=1.0)
    minimum_soc_fraction: float = Field(ge=0.0, lt=1.0)
    maximum_soc_fraction: float = Field(gt=0.0, le=1.0)
    initial_soc_fraction: float = Field(ge=0.0, le=1.0)
    terminal_soc_mode: Literal["free", "at_least_initial", "equal_initial"] = (
        "at_least_initial"
    )
    step_hours: float = Field(gt=0.0)
    renewable_generation_mwh: tuple[float, ...]
    poc_limit_mw: tuple[float, ...]
    export_price_usd_per_mwh: tuple[float, ...]
    import_price_usd_per_mwh: tuple[float, ...]
    allow_grid_charging: bool = False
    degradation_cost_usd_per_mwh: float = Field(default=0.0, ge=0.0)
    ancillary_price_usd_per_mw_h: Optional[tuple[float, ...]] = None
    ancillary_reserve_cap_mw: Optional[tuple[float, ...]] = None
    min_soc_floor_by_step: Optional[tuple[float, ...]] = None
    max_total_discharge_mwh: Optional[float] = Field(default=None, ge=0.0)

    @field_validator(
        "power_mw",
        "energy_mwh",
        "soh_fraction",
        "charge_efficiency",
        "discharge_efficiency",
        "minimum_soc_fraction",
        "maximum_soc_fraction",
        "initial_soc_fraction",
        "step_hours",
        "degradation_cost_usd_per_mwh",
        mode="before",
    )
    @classmethod
    def _validate_required_scalar(cls, value: object, info: Any) -> float:
        return _require_finite_number(value, str(info.field_name))

    @field_validator("max_total_discharge_mwh", mode="before")
    @classmethod
    def _validate_optional_scalar(cls, value: object, info: Any) -> Optional[float]:
        if value is None:
            return None
        return _require_finite_number(value, str(info.field_name))

    @field_validator("allow_grid_charging", mode="before")
    @classmethod
    def _validate_strict_bool(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("allow_grid_charging must be an explicit boolean.")
        return value

    @field_validator("renewable_generation_mwh", "poc_limit_mw", mode="before")
    @classmethod
    def _validate_nonneg_series(cls, value: object, info: Any) -> tuple[float, ...]:
        return _coerce_finite_tuple(value, str(info.field_name), non_negative=True)

    @field_validator(
        "export_price_usd_per_mwh",
        "import_price_usd_per_mwh",
        mode="before",
    )
    @classmethod
    def _validate_price_series(cls, value: object, info: Any) -> tuple[float, ...]:
        return _coerce_finite_tuple(value, str(info.field_name), non_negative=False)

    @field_validator(
        "ancillary_price_usd_per_mw_h",
        "ancillary_reserve_cap_mw",
        mode="before",
    )
    @classmethod
    def _validate_optional_nonneg_series(
        cls, value: object, info: Any
    ) -> Optional[tuple[float, ...]]:
        if value is None:
            return None
        return _coerce_finite_tuple(value, str(info.field_name), non_negative=True)

    @field_validator("min_soc_floor_by_step", mode="before")
    @classmethod
    def _validate_soc_floor_series(
        cls, value: object, info: Any
    ) -> Optional[tuple[float, ...]]:
        if value is None:
            return None
        return _coerce_finite_tuple(value, str(info.field_name), non_negative=True)

    @model_validator(mode="after")
    def _validate_cross_field_bounds(self) -> BessMilpDispatchInput:
        # Delegate nameplate rating validation to canonical BessSizing contract.
        BessSizing(
            power_mw=self.power_mw,
            duration_h=self.energy_mwh / self.power_mw,
            energy_mwh=self.energy_mwh,
        )
        if self.maximum_soc_fraction <= self.minimum_soc_fraction:
            raise ValueError("maximum_soc_fraction must exceed minimum_soc_fraction.")
        if not (
            self.minimum_soc_fraction
            <= self.initial_soc_fraction
            <= self.maximum_soc_fraction
        ):
            raise ValueError(
                "initial_soc_fraction must lie within "
                "[minimum_soc_fraction, maximum_soc_fraction]."
            )

        horizon = len(self.renewable_generation_mwh)
        if horizon == 0:
            raise ValueError("renewable_generation_mwh must be non-empty.")

        required_series: dict[str, tuple[float, ...]] = {
            "poc_limit_mw": self.poc_limit_mw,
            "export_price_usd_per_mwh": self.export_price_usd_per_mwh,
            "import_price_usd_per_mwh": self.import_price_usd_per_mwh,
        }
        for name, series in required_series.items():
            if len(series) != horizon:
                raise ValueError(
                    f"{name} length ({len(series)}) must match "
                    f"renewable_generation_mwh length ({horizon})."
                )

        optional_series: dict[str, Optional[tuple[float, ...]]] = {
            "ancillary_price_usd_per_mw_h": self.ancillary_price_usd_per_mw_h,
            "ancillary_reserve_cap_mw": self.ancillary_reserve_cap_mw,
            "min_soc_floor_by_step": self.min_soc_floor_by_step,
        }
        for name, opt_series in optional_series.items():
            if opt_series is not None and len(opt_series) != horizon:
                raise ValueError(
                    f"{name} length ({len(opt_series)}) must match "
                    f"renewable_generation_mwh length ({horizon})."
                )

        if self.min_soc_floor_by_step is not None:
            for idx, floor_frac in enumerate(self.min_soc_floor_by_step):
                if not (
                    self.minimum_soc_fraction <= floor_frac <= self.maximum_soc_fraction
                ):
                    raise ValueError(
                        f"min_soc_floor_by_step[{idx}]={floor_frac} must lie within "
                        f"[{self.minimum_soc_fraction}, {self.maximum_soc_fraction}]."
                    )
        return self


class BessMilpStep(BaseModel):
    """Single chronological step decision and energy/revenue accounting."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    step_index: int
    renewable_to_poc_mwh: float
    renewable_to_bess_mwh: float
    grid_to_bess_mwh: float
    bess_to_poc_mwh: float
    curtailed_mwh: float
    ancillary_reserve_mw: float
    soc_start_mwh: float
    soc_end_mwh: float
    charging_mode: bool
    net_revenue_usd: float


class BessMilpResult(BaseModel):
    """Verified deterministic BESS MILP dispatch receipt with active HOLD notices."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["OPTIMAL"] = "OPTIMAL"
    solver: str = "scipy.optimize.milp (HiGHS)"
    steps: tuple[BessMilpStep, ...]
    total_net_revenue_usd: float
    total_export_revenue_usd: float
    total_grid_import_cost_usd: float
    total_ancillary_revenue_usd: float
    total_degradation_cost_usd: float
    total_renewable_charged_mwh: float
    total_grid_charged_mwh: float
    total_discharged_mwh: float
    total_curtailed_mwh: float
    equivalent_full_cycles: float
    mass_balance_max_error_mwh: float
    simultaneous_charge_discharge_count: int
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    bankable: bool = False
    release_authorized: bool = False

    @model_validator(mode="after")
    def _enforce_active_hold_and_invariants(self) -> BessMilpResult:
        if HOLD_UNION and (self.bankable or self.release_authorized):
            raise ValueError(
                "Active HOLD union prohibits setting bankable=True or "
                "release_authorized=True on BessMilpResult."
            )
        if self.hold_union != HOLD_UNION:
            raise ValueError("hold_union must equal canonical HOLD_UNION.")
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE."
            )
        check_no_hold_withdrawal(
            self.non_reliance_notice,
            "analytics.bess_milp_dispatch.BessMilpResult",
        )
        if self.simultaneous_charge_discharge_count != 0:
            raise ValueError(
                "simultaneous_charge_discharge_count must be 0 on a valid MILP receipt."
            )
        return self


def optimize_bess_dispatch(inputs: BessMilpDispatchInput) -> BessMilpResult:
    """Solve the deterministic chronological BESS economic dispatch MILP via HiGHS."""
    horizon = len(inputs.renewable_generation_mwh)
    dt = inputs.step_hours
    p_max = inputs.power_mw
    step_energy_cap = p_max * dt
    eta_c = inputs.charge_efficiency
    eta_d = inputs.discharge_efficiency
    usable = inputs.energy_mwh * inputs.soh_fraction
    s_min = usable * inputs.minimum_soc_fraction
    s_max = usable * inputs.maximum_soc_fraction
    s_init = usable * inputs.initial_soc_fraction
    anc_prices = inputs.ancillary_price_usd_per_mw_h
    anc_caps = inputs.ancillary_reserve_cap_mw
    soc_floors = inputs.min_soc_floor_by_step

    n_vars = horizon * _VARS_PER_STEP
    cost = np.zeros(n_vars, dtype=float)
    lb = np.zeros(n_vars, dtype=float)
    ub = np.zeros(n_vars, dtype=float)
    integrality = np.zeros(n_vars, dtype=int)

    for t in range(horizon):
        base = t * _VARS_PER_STEP
        gen_t = inputs.renewable_generation_mwh[t]
        poc_energy_cap = inputs.poc_limit_mw[t] * dt
        p_exp = inputs.export_price_usd_per_mwh[t]
        p_imp = inputs.import_price_usd_per_mwh[t]

        # Variable objective coefficients (HiGHS minimizes c^T x = -net_revenue).
        cost[base + _IDX_C_GRID] = p_imp
        cost[base + _IDX_DISCHARGE] = inputs.degradation_cost_usd_per_mwh - p_exp
        cost[base + _IDX_E_REN] = -p_exp
        if anc_prices is not None:
            cost[base + _IDX_RES] = -anc_prices[t] * dt

        # Variable bounds.
        ub[base + _IDX_C_REN] = min(gen_t, step_energy_cap)
        ub[base + _IDX_C_GRID] = (
            min(poc_energy_cap, step_energy_cap) if inputs.allow_grid_charging else 0.0
        )
        ub[base + _IDX_DISCHARGE] = min(poc_energy_cap, step_energy_cap)
        ub[base + _IDX_E_REN] = min(gen_t, poc_energy_cap)
        ub[base + _IDX_CURT] = gen_t

        if anc_prices is None:
            ub[base + _IDX_RES] = 0.0
        elif anc_caps is None:
            ub[base + _IDX_RES] = p_max
        else:
            ub[base + _IDX_RES] = min(p_max, anc_caps[t])

        soc_lb = usable * soc_floors[t] if soc_floors is not None else s_min
        soc_ub = s_max
        if t == horizon - 1:
            if inputs.terminal_soc_mode == "at_least_initial":
                soc_lb = max(soc_lb, s_init)
            elif inputs.terminal_soc_mode == "equal_initial":
                soc_lb = max(soc_lb, s_init)
                soc_ub = s_init
                if soc_lb > soc_ub + ENERGY_TOLERANCE_MWH:
                    raise BessMilpInfeasibleError(
                        "Terminal SOC floor exceeds initial SOC under equal_initial mode."
                    )
                if soc_lb > soc_ub:
                    soc_lb = soc_ub

        lb[base + _IDX_SOC_END] = soc_lb
        ub[base + _IDX_SOC_END] = soc_ub

        lb[base + _IDX_Z_CHARGE] = 0.0
        ub[base + _IDX_Z_CHARGE] = 1.0
        integrality[base + _IDX_Z_CHARGE] = 1

    # Assemble sparse constraint matrix A (n_rows x n_vars).
    has_cap = inputs.max_total_discharge_mwh is not None
    n_rows = horizon * _CONSTRAINTS_PER_STEP + (1 if has_cap else 0)
    row_lb = np.full(n_rows, -np.inf, dtype=float)
    row_ub = np.full(n_rows, np.inf, dtype=float)
    rows: list[int] = []
    cols: list[int] = []
    data: list[float] = []

    def add_entry(r_idx: int, c_idx: int, val: float) -> None:
        rows.append(r_idx)
        cols.append(c_idx)
        data.append(val)

    inv_eta_d = 1.0 / eta_d
    reserve_energy_coeff = dt / eta_d

    for t in range(horizon):
        base = t * _VARS_PER_STEP
        r0 = t * _CONSTRAINTS_PER_STEP
        gen_t = inputs.renewable_generation_mwh[t]
        poc_energy_cap = inputs.poc_limit_mw[t] * dt

        # 1. Renewable balance: c_ren + e_ren + u == gen_t
        row_a = r0
        add_entry(row_a, base + _IDX_C_REN, 1.0)
        add_entry(row_a, base + _IDX_E_REN, 1.0)
        add_entry(row_a, base + _IDX_CURT, 1.0)
        row_lb[row_a] = gen_t
        row_ub[row_a] = gen_t

        # 2. Shared conservative POC envelope: e_ren + d + c_grid <= poc_limit_mw * dt
        row_b = r0 + 1
        add_entry(row_b, base + _IDX_E_REN, 1.0)
        add_entry(row_b, base + _IDX_DISCHARGE, 1.0)
        add_entry(row_b, base + _IDX_C_GRID, 1.0)
        row_ub[row_b] = poc_energy_cap

        # 3a. Mutual exclusion (charge side): c_ren + c_grid - (P_max * dt) * z <= 0
        row_c = r0 + 2
        add_entry(row_c, base + _IDX_C_REN, 1.0)
        add_entry(row_c, base + _IDX_C_GRID, 1.0)
        add_entry(row_c, base + _IDX_Z_CHARGE, -step_energy_cap)
        row_ub[row_c] = 0.0

        # 3b. Mutual exclusion (discharge + reserve): d + dt * r + (P_max * dt) * z <= P_max * dt
        row_d = r0 + 3
        add_entry(row_d, base + _IDX_DISCHARGE, 1.0)
        add_entry(row_d, base + _IDX_RES, dt)
        add_entry(row_d, base + _IDX_Z_CHARGE, step_energy_cap)
        row_ub[row_d] = step_energy_cap

        # 4. Exact SOC conservation:
        #    s_end[t] - s_start[t] - eta_c * (c_ren + c_grid) + d / eta_d == 0
        row_e = r0 + 4
        add_entry(row_e, base + _IDX_SOC_END, 1.0)
        add_entry(row_e, base + _IDX_C_REN, -eta_c)
        add_entry(row_e, base + _IDX_C_GRID, -eta_c)
        add_entry(row_e, base + _IDX_DISCHARGE, inv_eta_d)
        if t == 0:
            row_lb[row_e] = s_init
            row_ub[row_e] = s_init
        else:
            prev_base = (t - 1) * _VARS_PER_STEP
            add_entry(row_e, prev_base + _IDX_SOC_END, -1.0)
            row_lb[row_e] = 0.0
            row_ub[row_e] = 0.0

    # 5. Physical reserve + active discharge energy backing:
    #    d[t] / eta_d + r[t] * dt / eta_d - s_start[t] <= -s_min
    #    Append as a separate block of `horizon` rows cleanly after the main 5*T rows.
    res_start_row = n_rows
    n_rows_with_res = n_rows + horizon
    row_lb = np.concatenate([row_lb, np.full(horizon, -np.inf, dtype=float)])
    row_ub = np.concatenate([row_ub, np.full(horizon, np.inf, dtype=float)])

    for t in range(horizon):
        base = t * _VARS_PER_STEP
        r_res = res_start_row + t
        add_entry(r_res, base + _IDX_DISCHARGE, inv_eta_d)
        add_entry(r_res, base + _IDX_RES, reserve_energy_coeff)
        if t == 0:
            row_ub[r_res] = s_init - s_min
        else:
            prev_base = (t - 1) * _VARS_PER_STEP
            add_entry(r_res, prev_base + _IDX_SOC_END, -1.0)
            row_ub[r_res] = -s_min

    # 6. Optional total discharge throughput cap: sum(d[t]) <= max_total_discharge_mwh
    if inputs.max_total_discharge_mwh is not None:
        cap_row = horizon * _CONSTRAINTS_PER_STEP
        for t in range(horizon):
            add_entry(cap_row, t * _VARS_PER_STEP + _IDX_DISCHARGE, 1.0)
        row_ub[cap_row] = inputs.max_total_discharge_mwh

    matrix = csc_matrix(
        (np.asarray(data, dtype=float), (np.asarray(rows), np.asarray(cols))),
        shape=(n_rows_with_res, n_vars),
    )

    result = milp(
        c=cost,
        integrality=integrality,
        bounds=Bounds(lb, ub),
        constraints=LinearConstraint(matrix, row_lb, row_ub),
        options={"presolve": True, "mip_rel_gap": 0.0},
    )
    if not result.success or result.x is None:
        raise BessMilpInfeasibleError(
            f"HiGHS failed to find an optimal BESS dispatch solution "
            f"(status={result.status}: {result.message})."
        )

    x = np.asarray(result.x, dtype=float)
    steps: list[BessMilpStep] = []
    max_mass_err = 0.0
    max_res_over = 0.0
    max_poc_over = 0.0
    sim_count = 0
    total_exp_rev = 0.0
    total_imp_cost = 0.0
    total_anc_rev = 0.0
    total_deg_cost = 0.0
    total_ren_ch = 0.0
    total_grid_ch = 0.0
    total_dis = 0.0
    total_curt = 0.0

    for t in range(horizon):
        base = t * _VARS_PER_STEP
        s_start_raw = (
            s_init if t == 0 else float(x[(t - 1) * _VARS_PER_STEP + _IDX_SOC_END])
        )
        c_ren_raw = float(x[base + _IDX_C_REN])
        c_grid_raw = float(x[base + _IDX_C_GRID])
        d_raw = float(x[base + _IDX_DISCHARGE])
        e_ren_raw = float(x[base + _IDX_E_REN])
        u_raw = float(x[base + _IDX_CURT])
        r_raw = float(x[base + _IDX_RES])
        s_end_raw = float(x[base + _IDX_SOC_END])

        ren_err = abs(
            (c_ren_raw + e_ren_raw + u_raw) - inputs.renewable_generation_mwh[t]
        )
        soc_err = abs(
            s_end_raw
            - s_start_raw
            - eta_c * (c_ren_raw + c_grid_raw)
            + d_raw * inv_eta_d
        )
        max_mass_err = max(max_mass_err, ren_err, soc_err)
        res_backing_over = (
            d_raw * inv_eta_d + r_raw * reserve_energy_coeff - (s_start_raw - s_min)
        )
        max_res_over = max(max_res_over, res_backing_over)
        poc_over = (e_ren_raw + d_raw + c_grid_raw) - inputs.poc_limit_mw[t] * dt
        max_poc_over = max(max_poc_over, poc_over)

        c_ren = _clean_zero(c_ren_raw)
        c_grid = _clean_zero(c_grid_raw)
        d = _clean_zero(d_raw)
        e_ren = _clean_zero(e_ren_raw)
        u = _clean_zero(u_raw)
        r = _clean_zero(r_raw)
        s_start = _clean_zero(s_start_raw)
        s_end = _clean_zero(s_end_raw)

        total_charge_step = c_ren + c_grid
        if total_charge_step > ENERGY_TOLERANCE_MWH and d > ENERGY_TOLERANCE_MWH:
            sim_count += 1

        exp_rev_t = inputs.export_price_usd_per_mwh[t] * (e_ren + d)
        imp_cost_t = inputs.import_price_usd_per_mwh[t] * c_grid
        anc_rev_t = anc_prices[t] * dt * r if anc_prices is not None else 0.0
        deg_cost_t = inputs.degradation_cost_usd_per_mwh * d
        net_rev_t = exp_rev_t - imp_cost_t + anc_rev_t - deg_cost_t

        total_exp_rev += exp_rev_t
        total_imp_cost += imp_cost_t
        total_anc_rev += anc_rev_t
        total_deg_cost += deg_cost_t
        total_ren_ch += c_ren
        total_grid_ch += c_grid
        total_dis += d
        total_curt += u

        steps.append(
            BessMilpStep(
                step_index=t,
                renewable_to_poc_mwh=e_ren,
                renewable_to_bess_mwh=c_ren,
                grid_to_bess_mwh=c_grid,
                bess_to_poc_mwh=d,
                curtailed_mwh=u,
                ancillary_reserve_mw=r,
                soc_start_mwh=s_start,
                soc_end_mwh=s_end,
                charging_mode=bool(total_charge_step > ENERGY_TOLERANCE_MWH),
                net_revenue_usd=float(net_rev_t),
            )
        )

    if max_mass_err > ENERGY_TOLERANCE_MWH:
        raise BessMilpInfeasibleError(
            f"Post-solve energy mass-balance residual ({max_mass_err:.3e} MWh) "
            f"exceeds ENERGY_TOLERANCE_MWH ({ENERGY_TOLERANCE_MWH:.3e})."
        )
    if max_res_over > ENERGY_TOLERANCE_MWH:
        raise BessMilpInfeasibleError(
            f"Post-solve discharge + reserve energy backing violation ({max_res_over:.3e} MWh) "
            f"exceeds ENERGY_TOLERANCE_MWH ({ENERGY_TOLERANCE_MWH:.3e})."
        )
    if max_poc_over > ENERGY_TOLERANCE_MWH:
        raise BessMilpInfeasibleError(
            f"Post-solve POC envelope violation ({max_poc_over:.3e} MWh) "
            f"exceeds ENERGY_TOLERANCE_MWH ({ENERGY_TOLERANCE_MWH:.3e})."
        )
    if (
        inputs.max_total_discharge_mwh is not None
        and total_dis > inputs.max_total_discharge_mwh + ENERGY_TOLERANCE_MWH
    ):
        raise BessMilpInfeasibleError(
            f"Post-solve total discharge ({total_dis:.6g} MWh) exceeds "
            f"max_total_discharge_mwh ({inputs.max_total_discharge_mwh:.6g} MWh)."
        )

    total_net_rev = total_exp_rev - total_imp_cost + total_anc_rev - total_deg_cost
    efc = (total_dis * inv_eta_d) / usable

    return BessMilpResult(
        steps=tuple(steps),
        total_net_revenue_usd=float(total_net_rev),
        total_export_revenue_usd=float(total_exp_rev),
        total_grid_import_cost_usd=float(total_imp_cost),
        total_ancillary_revenue_usd=float(total_anc_rev),
        total_degradation_cost_usd=float(total_deg_cost),
        total_renewable_charged_mwh=float(total_ren_ch),
        total_grid_charged_mwh=float(total_grid_ch),
        total_discharged_mwh=float(total_dis),
        total_curtailed_mwh=float(total_curt),
        equivalent_full_cycles=float(efc),
        mass_balance_max_error_mwh=float(max_mass_err),
        simultaneous_charge_discharge_count=sim_count,
    )


def evaluate_bess_milp_dispatch(
    config: Mapping[str, Any],
) -> Optional[BessMilpResult]:
    """Run only an explicitly enabled standalone MILP block; absent/disabled is inert."""
    if "bess_milp_dispatch" not in config:
        return None
    block = config["bess_milp_dispatch"]
    if not isinstance(block, Mapping):
        raise ValueError("bess_milp_dispatch must be a mapping.")
    if set(block) - {"enabled", "inputs"}:
        raise ValueError("bess_milp_dispatch has unknown fields.")
    if type(block.get("enabled")) is not bool:
        raise ValueError("bess_milp_dispatch.enabled must be an explicit boolean.")
    if not block["enabled"]:
        return None
    raw = block.get("inputs")
    if not isinstance(raw, Mapping):
        raise ValueError("bess_milp_dispatch.inputs is required when enabled.")
    inputs = BessMilpDispatchInput.model_validate(dict(raw))
    return optimize_bess_dispatch(inputs)


__all__ = [
    "BessMilpDispatchInput",
    "BessMilpInfeasibleError",
    "BessMilpResult",
    "BessMilpStep",
    "evaluate_bess_milp_dispatch",
    "optimize_bess_dispatch",
]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(0)
