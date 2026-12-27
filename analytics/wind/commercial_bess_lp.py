"""Config-first commercial BESS capacity-charge + night-peak LP/MILP optimizer (#2872).

Deterministic HiGHS optimizer over an hourly horizon (``t = 0..T-1``) supporting:

* Night-peak / time-of-use (ToU) discharge revenue minus wind-opportunity or grid
  charging cost, optional linear cycle degradation, and standby auxiliary load cost.
* Two commercial capacity-charge modes (driven solely by caller inputs):
  - **Availability tolling** (``commercial_load_mw is None``): credits
    ``capacity_charge_lkr_per_mw_month * power_mw * billing_months * availability_factor * soh``.
  - **Behind-the-meter peak shaving** (``commercial_load_mw is not None``): minimizes
    billed peak demand ``max_t(load_mw[t] - wind_mw[t] - p_dis[t] + p_chg[t])``.
* Hard physical constraints: SOC dynamics (symmetric or asymmetric efficiency),
  optional hourly self-discharge, power/energy ratings scaled by ``soh_fraction``,
  optional POC export limit, and optional cyclic terminal SOC (``soc[T] >= soc[0]``).

Solves as a sparse HiGHS LP first (``scipy.optimize.linprog``). Whenever the LP
exhibits simultaneous charge+discharge (which can arise when ``tou_tariff * rte >
charge_cost`` in the same hour), automatically re-solves with HiGHS MILP binary
complementarity constraints (``scipy.optimize.milp``) on the arbitrage hours so no
phantom free energy can ever be booked.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal, Optional, Sequence, Tuple, Union, cast

import numpy as np
from numpy.typing import NDArray
from scipy import sparse
from scipy.optimize import Bounds, LinearConstraint, linprog, milp

from analytics.run_identity import HOLD_UNION

FloatArray = NDArray[np.float64]

_KWH_PER_MWH = 1000.0  # arch01: SI kWh per MWh unit conversion
_KW_PER_MW = 1000.0  # arch01: SI kW per MW unit conversion
_HOURS_PER_MONTH = 730.0  # arch01: mean calendar hours per month (8760 / 12)
_SOLVER_TOL = 1e-6  # arch01: HiGHS primal feasibility / overlap tolerance


def _require_finite_scalar(
    value: object,
    name: str,
    *,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
    strict_min: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite real number; got {value!r}.")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite; got {value!r}.")
    if min_value is not None:
        if (strict_min and out <= min_value) or (not strict_min and out < min_value):
            op = ">" if strict_min else ">="
            raise ValueError(f"{name}={out} must satisfy {name} {op} {min_value}.")
    if max_value is not None and out > max_value:
        raise ValueError(f"{name}={out} must satisfy {name} <= {max_value}.")
    return out


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean; got {value!r}.")
    return value


def _to_1d_array(
    value: Union[FloatArray, Sequence[float]],
    name: str,
    *,
    expected_len: Optional[int] = None,
    non_negative: bool = False,
) -> FloatArray:
    if isinstance(value, np.ndarray) and (
        value.dtype == np.bool_
        or (value.dtype == object and any(isinstance(v, bool) for v in value.flat))
    ):
        raise ValueError(f"{name} must not contain boolean values.")
    if not isinstance(value, np.ndarray):
        try:
            items = list(value)
        except TypeError as exc:
            raise ValueError(f"{name} must be a 1D numeric sequence.") from exc
        if any(isinstance(v, bool) for v in items):
            raise ValueError(f"{name} must not contain boolean values.")
        value = items
    try:
        arr = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a 1D numeric sequence.") from exc
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError(f"{name} must be a non-empty 1D sequence.")
    if expected_len is not None and arr.size != expected_len:
        raise ValueError(
            f"{name} length {arr.size} does not match expected horizon {expected_len}."
        )
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{name} contains non-finite values.")
    if non_negative and np.any(arr < 0.0):
        raise ValueError(f"{name} must be non-negative.")
    return arr


@dataclass(frozen=True)
class CommercialBessLpSpec:
    """Strict config-first specification for commercial BESS LP/MILP optimization."""

    wind_mw: FloatArray
    tou_tariff_lkr_per_kwh: FloatArray
    power_mw: float
    energy_mwh: float
    round_trip_efficiency: float
    charge_cost_lkr_per_kwh: Union[FloatArray, float] = 0.0
    commercial_load_mw: Optional[FloatArray] = None
    capacity_charge_lkr_per_mw_month: float = 0.0
    availability_factor: float = (
        1.0  # arch01: multiplicative identity when unconfigured
    )
    soh_fraction: float = 1.0  # arch01: full BoL state-of-health identity default
    soc_min_fraction: float = 0.0
    soc_max_fraction: float = 1.0  # arch01: full usable SOC window upper bound
    initial_soc_fraction: Optional[float] = None
    allow_grid_charge: bool = False
    poc_limit_mw: Optional[float] = None
    self_discharge_fraction_per_hour: float = 0.0
    standby_load_kw: float = 0.0
    standby_tariff_lkr_per_kwh: float = 0.0
    cycle_degradation_cost_lkr_per_mwh: float = 0.0
    enforce_cyclic_soc: bool = True
    dt_hours: float = 1.0  # arch01: standard hourly dispatch timestep (1 h)
    billing_months: Optional[float] = None
    eta_charge: Optional[float] = None
    eta_discharge: Optional[float] = None


@dataclass(frozen=True)
class CommercialBessLpResult:
    """Optimal dispatch schedules, commercial value breakdown, and physical audits."""

    p_charge_mw: FloatArray
    p_discharge_mw: FloatArray
    soc_mwh: FloatArray
    net_commercial_value_lkr: float
    discharge_revenue_lkr: float
    charge_cost_lkr: float
    capacity_credit_lkr: float
    degradation_cost_lkr: float
    standby_cost_lkr: float
    charged_mwh: float
    discharged_mwh: float
    usable_energy_mwh: float
    baseline_peak_mw: Optional[float]
    optimized_peak_mw: Optional[float]
    energy_conservation_residual_mwh: float
    max_simultaneous_mw: float
    solver_mode: Literal["highs_lp", "highs_milp"]
    bankable: Literal[False] = False
    lender_reliance_granted: Literal[False] = False
    screening_only: Literal[True] = True
    hold_union: tuple[str, ...] = HOLD_UNION

    def __post_init__(self) -> None:
        if self.bankable is not False:
            raise ValueError(
                f"CommercialBessLpResult.bankable must remain False; got {self.bankable!r}"
            )
        if self.lender_reliance_granted is not False:
            raise ValueError(
                "CommercialBessLpResult.lender_reliance_granted must remain False; "
                f"got {self.lender_reliance_granted!r}"
            )
        if self.screening_only is not True:
            raise ValueError(
                "CommercialBessLpResult.screening_only must remain True; "
                f"got {self.screening_only!r}"
            )
        if not isinstance(self.hold_union, (tuple, list)) or any(
            type(item) is not str for item in self.hold_union
        ):
            raise ValueError(
                f"CommercialBessLpResult.hold_union must equal active HOLD_UNION {HOLD_UNION!r}; "
                f"got {self.hold_union!r}"
            )
        normalized_holds = tuple(self.hold_union)
        if normalized_holds != HOLD_UNION:
            raise ValueError(
                f"CommercialBessLpResult.hold_union must equal active HOLD_UNION {HOLD_UNION!r}; "
                f"got {self.hold_union!r}"
            )
        if type(self.hold_union) is not tuple:
            object.__setattr__(self, "hold_union", normalized_holds)


def _resolve_efficiencies(spec: CommercialBessLpSpec) -> Tuple[float, float, float]:
    rte = _require_finite_scalar(
        spec.round_trip_efficiency,
        "round_trip_efficiency",
        min_value=0.0,
        max_value=1.0,
        strict_min=True,
    )
    if (spec.eta_charge is None) != (spec.eta_discharge is None):
        raise ValueError(
            "eta_charge and eta_discharge must either both be supplied or both omitted."
        )
    if spec.eta_charge is not None and spec.eta_discharge is not None:
        eta_c = _require_finite_scalar(
            spec.eta_charge,
            "eta_charge",
            min_value=0.0,
            max_value=1.0,
            strict_min=True,
        )
        eta_d = _require_finite_scalar(
            spec.eta_discharge,
            "eta_discharge",
            min_value=0.0,
            max_value=1.0,
            strict_min=True,
        )
        if not math.isclose(eta_c * eta_d, rte, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(
                f"eta_charge * eta_discharge ({eta_c * eta_d}) disagrees with "
                f"round_trip_efficiency ({rte})."
            )
        return rte, eta_c, eta_d
    root = math.sqrt(rte)
    return rte, root, root


def _build_soc_matrix(
    horizon: int,
    n_vars: int,
    *,
    eta_c: float,
    eta_d: float,
    dt_hours: float,
    retention: float,
) -> sparse.csc_matrix:
    """Build sparse SOC transition equality matrix ``A_eq @ x == 0``."""
    idx = np.arange(horizon, dtype=np.int64)
    rows = np.concatenate([idx, idx, idx, idx])
    cols = np.concatenate(
        [
            2 * horizon + idx + 1,  # soc[t+1]
            2 * horizon + idx,  # soc[t]
            idx,  # p_chg[t]
            horizon + idx,  # p_dis[t]
        ]
    )
    data = np.concatenate(
        [
            np.ones(horizon, dtype=np.float64),
            np.full(horizon, -retention, dtype=np.float64),
            np.full(horizon, -eta_c * dt_hours, dtype=np.float64),
            np.full(horizon, dt_hours / eta_d, dtype=np.float64),
        ]
    )
    return sparse.csc_matrix((data, (rows, cols)), shape=(horizon, n_vars))


def _build_inequality_matrix(
    horizon: int,
    n_vars: int,
    *,
    wind_mw: FloatArray,
    poc_limit_mw: Optional[float],
    load_mw: Optional[FloatArray],
) -> Tuple[Optional[sparse.csc_matrix], Optional[FloatArray]]:
    """Build sparse POC export-cap and peak-demand shaving inequality rows."""
    blocks: list[sparse.csc_matrix] = []
    rhs_parts: list[FloatArray] = []
    idx = np.arange(horizon, dtype=np.int64)

    if poc_limit_mw is not None:
        # wind_mw[t] - p_chg[t] + p_dis[t] <= poc_limit_mw
        rows = np.concatenate([idx, idx])
        cols = np.concatenate([idx, horizon + idx])
        data = np.concatenate(
            [
                np.full(horizon, -1.0, dtype=np.float64),
                np.ones(horizon, dtype=np.float64),
            ]
        )
        blocks.append(sparse.csc_matrix((data, (rows, cols)), shape=(horizon, n_vars)))
        rhs_parts.append(poc_limit_mw - wind_mw)

    if load_mw is not None:
        # p_chg[t] - p_dis[t] - P_peak_billed <= wind_mw[t] - load_mw[t]
        peak_col = 3 * horizon + 1
        rows = np.concatenate([idx, idx, idx])
        cols = np.concatenate(
            [idx, horizon + idx, np.full(horizon, peak_col, dtype=np.int64)]
        )
        data = np.concatenate(
            [
                np.ones(horizon, dtype=np.float64),
                np.full(horizon, -1.0, dtype=np.float64),
                np.full(horizon, -1.0, dtype=np.float64),
            ]
        )
        blocks.append(sparse.csc_matrix((data, (rows, cols)), shape=(horizon, n_vars)))
        rhs_parts.append(wind_mw - load_mw)

    if not blocks:
        return None, None
    return sparse.vstack(blocks, format="csc"), np.concatenate(rhs_parts)


def _solve_milp_no_overlap(
    *,
    c: FloatArray,
    a_eq: sparse.csc_matrix,
    b_eq: FloatArray,
    a_ub: Optional[sparse.csc_matrix],
    b_ub: Optional[FloatArray],
    lb: FloatArray,
    ub: FloatArray,
    horizon: int,
    power_mw: float,
    binary_hours: NDArray[np.int64],
) -> Tuple[FloatArray, int]:
    """Re-solve with binary complementarity indicators on candidate overlap hours."""
    n_base = c.size
    n_bin = int(binary_hours.size)
    n_total = n_base + n_bin

    c_m = np.zeros(n_total, dtype=np.float64)
    c_m[:n_base] = c
    integrality = np.zeros(n_total, dtype=np.int64)
    integrality[n_base:] = 1
    lb_m = np.zeros(n_total, dtype=np.float64)
    ub_m = np.ones(n_total, dtype=np.float64)
    lb_m[:n_base] = lb
    ub_m[:n_base] = ub

    a_eq_m = sparse.hstack(
        [a_eq, sparse.csc_matrix((a_eq.shape[0], n_bin))], format="csc"
    )
    constraints = [LinearConstraint(a_eq_m, b_eq, b_eq)]

    k_idx = np.arange(n_bin, dtype=np.int64)
    # p_chg[t] - P * z[k] <= 0  and  p_dis[t] + P * z[k] <= P
    rows = np.concatenate([2 * k_idx, 2 * k_idx, 2 * k_idx + 1, 2 * k_idx + 1])
    cols = np.concatenate(
        [binary_hours, n_base + k_idx, horizon + binary_hours, n_base + k_idx]
    )
    data = np.concatenate(
        [
            np.ones(n_bin, dtype=np.float64),
            np.full(n_bin, -power_mw, dtype=np.float64),
            np.ones(n_bin, dtype=np.float64),
            np.full(n_bin, power_mw, dtype=np.float64),
        ]
    )
    comp_mat = sparse.csc_matrix((data, (rows, cols)), shape=(2 * n_bin, n_total))
    comp_ub = np.empty(2 * n_bin, dtype=np.float64)
    comp_ub[0::2] = 0.0
    comp_ub[1::2] = power_mw

    if a_ub is not None and b_ub is not None:
        a_ub_m = sparse.hstack(
            [a_ub, sparse.csc_matrix((a_ub.shape[0], n_bin))], format="csc"
        )
        full_ub_mat = sparse.vstack([a_ub_m, comp_mat], format="csc")
        full_ub_rhs = np.concatenate([b_ub, comp_ub])
    else:
        full_ub_mat = comp_mat
        full_ub_rhs = comp_ub

    constraints.append(
        LinearConstraint(
            full_ub_mat,
            np.full(full_ub_rhs.size, -np.inf, dtype=np.float64),
            full_ub_rhs,
        )
    )
    res = milp(
        c_m,
        integrality=integrality,
        bounds=Bounds(lb_m, ub_m),
        constraints=constraints,
    )
    if not res.success or res.x is None:
        raise ValueError(f"HiGHS MILP failed (status={res.status}): {res.message}")
    return np.asarray(res.x[:n_base], dtype=np.float64), int(res.status)


def solve_commercial_bess_lp(spec: CommercialBessLpSpec) -> CommercialBessLpResult:
    """Solve the commercial capacity-charge + night-peak dispatch problem via HiGHS."""
    wind = _to_1d_array(spec.wind_mw, "wind_mw", non_negative=True)
    horizon = int(wind.size)
    tou = _to_1d_array(
        spec.tou_tariff_lkr_per_kwh,
        "tou_tariff_lkr_per_kwh",
        expected_len=horizon,
        non_negative=False,
    )
    if np.ndim(spec.charge_cost_lkr_per_kwh) == 0:
        chg_scalar = _require_finite_scalar(
            spec.charge_cost_lkr_per_kwh,
            "charge_cost_lkr_per_kwh",
            min_value=0.0,
        )
        chg_cost = np.full(horizon, chg_scalar, dtype=np.float64)
    else:
        chg_cost = _to_1d_array(
            spec.charge_cost_lkr_per_kwh,  # type: ignore[arg-type]
            "charge_cost_lkr_per_kwh",
            expected_len=horizon,
            non_negative=True,
        )

    load: Optional[FloatArray] = None
    if spec.commercial_load_mw is not None:
        load = _to_1d_array(
            spec.commercial_load_mw,
            "commercial_load_mw",
            expected_len=horizon,
            non_negative=True,
        )

    power_mw = _require_finite_scalar(spec.power_mw, "power_mw", min_value=0.0)
    energy_mwh = _require_finite_scalar(spec.energy_mwh, "energy_mwh", min_value=0.0)
    rte, eta_c, eta_d = _resolve_efficiencies(spec)
    cap_rate = _require_finite_scalar(
        spec.capacity_charge_lkr_per_mw_month,
        "capacity_charge_lkr_per_mw_month",
        min_value=0.0,
    )
    if load is None and cap_rate > 0.0 and power_mw > 0.0 and energy_mwh <= 0.0:
        raise ValueError(
            "energy_mwh must be > 0 when capacity_charge_lkr_per_mw_month > 0 in tolling mode."
        )
    avail = _require_finite_scalar(
        spec.availability_factor, "availability_factor", min_value=0.0, max_value=1.0
    )
    soh = _require_finite_scalar(
        spec.soh_fraction, "soh_fraction", min_value=0.0, max_value=1.0, strict_min=True
    )
    soc_min_f = _require_finite_scalar(
        spec.soc_min_fraction, "soc_min_fraction", min_value=0.0, max_value=1.0
    )
    soc_max_f = _require_finite_scalar(
        spec.soc_max_fraction, "soc_max_fraction", min_value=0.0, max_value=1.0
    )
    if soc_min_f > soc_max_f:
        raise ValueError(
            f"soc_min_fraction ({soc_min_f}) must be <= soc_max_fraction ({soc_max_f})."
        )
    init_f = (
        soc_min_f
        if spec.initial_soc_fraction is None
        else _require_finite_scalar(
            spec.initial_soc_fraction,
            "initial_soc_fraction",
            min_value=soc_min_f,
            max_value=soc_max_f,
        )
    )
    allow_grid = _require_bool(spec.allow_grid_charge, "allow_grid_charge")
    enforce_cyclic = _require_bool(spec.enforce_cyclic_soc, "enforce_cyclic_soc")
    poc_limit = (
        None
        if spec.poc_limit_mw is None
        else _require_finite_scalar(spec.poc_limit_mw, "poc_limit_mw", min_value=0.0)
    )
    self_dis = _require_finite_scalar(
        spec.self_discharge_fraction_per_hour,
        "self_discharge_fraction_per_hour",
        min_value=0.0,
        max_value=1.0,
    )
    if self_dis >= 1.0:
        raise ValueError("self_discharge_fraction_per_hour must be < 1.0.")
    standby_kw = _require_finite_scalar(
        spec.standby_load_kw, "standby_load_kw", min_value=0.0
    )
    standby_tariff = _require_finite_scalar(
        spec.standby_tariff_lkr_per_kwh, "standby_tariff_lkr_per_kwh", min_value=0.0
    )
    deg_cost = _require_finite_scalar(
        spec.cycle_degradation_cost_lkr_per_mwh,
        "cycle_degradation_cost_lkr_per_mwh",
        min_value=0.0,
    )
    dt = _require_finite_scalar(
        spec.dt_hours, "dt_hours", min_value=0.0, strict_min=True
    )
    months = (
        (horizon * dt) / _HOURS_PER_MONTH
        if spec.billing_months is None
        else _require_finite_scalar(
            spec.billing_months, "billing_months", min_value=0.0
        )
    )

    usable_mwh = energy_mwh * soh
    soc_min_mwh = usable_mwh * soc_min_f
    soc_max_mwh = usable_mwh * soc_max_f
    soc0_mwh = usable_mwh * init_f

    n_vars = 3 * horizon + 1 + (1 if load is not None else 0)
    c = np.zeros(n_vars, dtype=np.float64)
    c[:horizon] = chg_cost * _KWH_PER_MWH * dt
    c[horizon : 2 * horizon] = -(tou * _KWH_PER_MWH - deg_cost) * dt
    if load is not None:
        c[3 * horizon + 1] = cap_rate * months

    lb = np.zeros(n_vars, dtype=np.float64)
    ub = np.full(n_vars, np.inf, dtype=np.float64)
    ub[:horizon] = power_mw if allow_grid else np.minimum(power_mw, wind)
    ub[horizon : 2 * horizon] = power_mw
    lb[2 * horizon : 3 * horizon + 1] = soc_min_mwh
    ub[2 * horizon : 3 * horizon + 1] = soc_max_mwh
    lb[2 * horizon] = soc0_mwh
    ub[2 * horizon] = soc0_mwh
    if enforce_cyclic:
        lb[3 * horizon] = soc0_mwh

    a_eq = _build_soc_matrix(
        horizon,
        n_vars,
        eta_c=eta_c,
        eta_d=eta_d,
        dt_hours=dt,
        retention=1.0 - self_dis,
    )
    b_eq = np.zeros(horizon, dtype=np.float64)
    a_ub, b_ub = _build_inequality_matrix(
        horizon,
        n_vars,
        wind_mw=wind,
        poc_limit_mw=poc_limit,
        load_mw=load,
    )

    lp_res = linprog(
        c,
        A_ub=cast(Any, a_ub),
        b_ub=b_ub,
        A_eq=cast(Any, a_eq),
        b_eq=b_eq,
        bounds=list(zip(lb.tolist(), ub.tolist(), strict=True)),
        method="highs",
    )
    if not lp_res.success or lp_res.x is None:
        raise ValueError(f"HiGHS LP failed (status={lp_res.status}): {lp_res.message}")

    x = np.asarray(lp_res.x, dtype=np.float64)
    solver_mode: Literal["highs_lp", "highs_milp"] = "highs_lp"
    overlap_mask = np.minimum(x[:horizon], x[horizon : 2 * horizon]) > _SOLVER_TOL
    if np.any(overlap_mask):
        # Resolve only on hours where the relaxed LP exhibited overlap or where
        # simultaneous charge/discharge yields positive net margin.
        arb_mask = (tou * _KWH_PER_MWH - deg_cost) * rte >= chg_cost * _KWH_PER_MWH
        bin_hours = np.flatnonzero(overlap_mask | arb_mask).astype(np.int64)
        if power_mw > 0.0 and bin_hours.size > 0:
            x, _ = _solve_milp_no_overlap(
                c=c,
                a_eq=a_eq,
                b_eq=b_eq,
                a_ub=a_ub,
                b_ub=b_ub,
                lb=lb,
                ub=ub,
                horizon=horizon,
                power_mw=power_mw,
                binary_hours=bin_hours,
            )
            solver_mode = "highs_milp"

    p_chg = np.maximum(0.0, x[:horizon])
    p_dis = np.maximum(0.0, x[horizon : 2 * horizon])
    soc = x[2 * horizon : 3 * horizon + 1]

    max_overlap = float(np.max(np.minimum(p_chg, p_dis)))
    if max_overlap > _SOLVER_TOL:
        raise ValueError(
            f"Simultaneous charge/discharge violation ({max_overlap:.6g} MW > "
            f"{_SOLVER_TOL})."
        )
    if float(np.min(soc)) < soc_min_mwh - _SOLVER_TOL or float(np.max(soc)) > (
        soc_max_mwh + _SOLVER_TOL
    ):
        raise ValueError("Optimized SOC trajectory violated [soc_min, soc_max] bounds.")

    charged_mwh = float(np.sum(p_chg) * dt)
    discharged_mwh = float(np.sum(p_dis) * dt)
    soc_delta = float(soc[-1] - soc[0])
    residual = (discharged_mwh / rte) + soc_delta - charged_mwh
    if soc_delta >= -_SOLVER_TOL and residual > _SOLVER_TOL:
        raise ValueError(
            f"Energy conservation violated: residual={residual:.6g} MWh > {_SOLVER_TOL}."
        )
    if soc_delta < -_SOLVER_TOL:
        # When ending below initial SOC, discharged <= rte * charged + eta_d * (soc0 - socT).
        exact_rhs = rte * charged_mwh + eta_d * (float(soc[0]) - float(soc[-1]))
        if discharged_mwh > exact_rhs + _SOLVER_TOL:
            raise ValueError(
                f"Energy conservation violated: discharged={discharged_mwh:.6g} > "
                f"bound={exact_rhs:.6g} MWh."
            )

    discharge_rev = float(np.sum(tou * p_dis) * _KWH_PER_MWH * dt)
    charge_cost_total = float(np.sum(chg_cost * p_chg) * _KWH_PER_MWH * dt)
    degradation_total = discharged_mwh * deg_cost
    standby_total = standby_kw * (horizon * dt) * standby_tariff

    baseline_peak: Optional[float] = None
    optimized_peak: Optional[float] = None
    if load is not None:
        baseline_peak = max(0.0, float(np.max(load - wind)))
        optimized_peak = max(0.0, float(np.max(load - wind - p_dis + p_chg)))
        cap_credit = cap_rate * months * (baseline_peak - optimized_peak)
    else:
        cap_credit = cap_rate * power_mw * months * avail * soh

    net_value = (
        discharge_rev
        - charge_cost_total
        + cap_credit
        - degradation_total
        - standby_total
    )

    return CommercialBessLpResult(
        p_charge_mw=p_chg,
        p_discharge_mw=p_dis,
        soc_mwh=soc,
        net_commercial_value_lkr=net_value,
        discharge_revenue_lkr=discharge_rev,
        charge_cost_lkr=charge_cost_total,
        capacity_credit_lkr=cap_credit,
        degradation_cost_lkr=degradation_total,
        standby_cost_lkr=standby_total,
        charged_mwh=charged_mwh,
        discharged_mwh=discharged_mwh,
        usable_energy_mwh=usable_mwh,
        baseline_peak_mw=baseline_peak,
        optimized_peak_mw=optimized_peak,
        energy_conservation_residual_mwh=residual,
        max_simultaneous_mw=max_overlap,
        solver_mode=solver_mode,
        bankable=False,
        lender_reliance_granted=False,
        screening_only=True,
        hold_union=HOLD_UNION,
    )


__all__ = [
    "CommercialBessLpResult",
    "CommercialBessLpSpec",
    "solve_commercial_bess_lp",
]
