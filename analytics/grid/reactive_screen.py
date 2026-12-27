"""Steady-state reactive / voltage screen at the POC (#874).

Answers the reactive-capability question the SCR screen (:mod:`analytics.grid.short_circuit`)
does not: *can the plant hold the POC power factor / voltage inside the grid-code PQ box
across the P × grid-voltage operating envelope, and if not, how many Mvar short is it?*

The screen builds a minimal ``ext_grid → POC transformer → collector bus → resources``
network in **pandapower** and runs an AC load-flow (``runpp``) over a sweep of active
power (0 → rated) × grid voltage (across the grid-code voltage window). At each operating
point it commands each converter-interfaced resource to the reactive limit that best
serves the grid-code requirement (Q-limits taken from the resource's reactive-capability
curve), reads the achieved POC power factor / voltage, and measures any Mvar shortfall
against the grid-code PQ box. The governing (worst) operating point sets the reported
shortfall + PQ-box verdict.

SCREENING ONLY — design-stage. NOT the utility-accepted bankable connection study
(CEB/NSCC require PSS/E or PowerFactory against their confidential grid base case).

CASPER: ``pandapower`` is an OPTIONAL dependency of the ``[grid]`` extra. It is NEVER
imported at module-import time; the import is deferred to :func:`_require_pandapower`
(mirroring :mod:`analytics.grid.short_circuit`), which raises an actionable ImportError
at call-time if the extra is absent. The default (grid-free) install imports this module
cleanly; the base finance engine never needs it.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Sequence, TypeGuard, cast

import yaml

from analytics.contracts_v14 import PowerFlowResult, ReactiveCapabilityResult
from analytics.grid.pandapower_screening import in_screening_worker, run_screening
from analytics.grid.screening_defaults import SCREENING_DEFAULTS, nominal_frequency_hz

#: Provenance stamped on the reactive/power-flow screen results. Mirrors the string the
#: contract dataclasses default to; kept here so the screen module owns its own provenance.
_REACTIVE_SCREEN_PROVENANCE = (
    "In-house Python design-stage reactive/voltage screen (pandapower AC load-flow; "
    "POC transformer + collector equivalent; per-resource Q-limits from the reactive-"
    "capability curve). NOT the utility-accepted bankable grid-connection study — "
    "CEB/NSCC require PSS/E or PowerFactory against their confidential grid base case."
)

#: Default grid-code voltage window (pu) when a config does not declare one. The IEC /
#: SLSEA steady-state operating window at HV connection points is conventionally ±10 %.
DEFAULT_GRID_VOLTAGE_WINDOW_PU: tuple[float, float] = (
    SCREENING_DEFAULTS["grid_voltage_low_pu"],
    SCREENING_DEFAULTS["grid_voltage_high_pu"],
)

#: Canonical shared defaults path for grid-screening parameters (ARCH-01, #2697).
_DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "defaults.yaml"


#: GWTF ARCH-01: the impedances assumed for a scenario that declares none.
REACTIVE_SCREEN_DEFAULTS_PATH = (
    Path(__file__).resolve().parents[2]
    / "config"
    / "grid"
    / "reactive_screen_defaults.yaml"
)
REACTIVE_SCREEN_DEFAULTS_SCHEMA = "dutchbay.grid.reactive_screen_defaults.v1"
_IMPEDANCE_KEYS = (
    "poc_transformer_r_ohm",
    "poc_transformer_x_ohm",
    "collector_r_ohm",
    "collector_x_ohm",
)


def load_reactive_screen_defaults(
    path: Path = REACTIVE_SCREEN_DEFAULTS_PATH,
) -> dict[str, float]:
    """Load the assumed series impedances (ohm), fail-closed.

    Every key in ``_IMPEDANCE_KEYS`` (and no other) must have a finite ``value`` of zero or
    more and a non-empty ``source``.
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if (
        not isinstance(raw, Mapping)
        or raw.get("schema") != REACTIVE_SCREEN_DEFAULTS_SCHEMA
    ):
        raise ValueError(f"{path}: schema must be {REACTIVE_SCREEN_DEFAULTS_SCHEMA}")
    block = raw.get("defaults")
    if not isinstance(block, Mapping) or set(block) != set(_IMPEDANCE_KEYS):
        raise ValueError(f"{path}: defaults must hold exactly {list(_IMPEDANCE_KEYS)}")
    values: dict[str, float] = {}
    for key in _IMPEDANCE_KEYS:
        entry = block[key]
        value = entry.get("value") if isinstance(entry, Mapping) else None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(
                f"{path}: defaults.{key}.value must be a finite number of zero or more"
            )
        if not str(entry.get("source") or "").strip():
            raise ValueError(f"{path}: defaults.{key}.source must name its source")
        values[key] = float(value)
    return values


def _is_finite_number(value: Any) -> TypeGuard[int | float]:
    """True for a finite real int/float, excluding bool and numpy bool_."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and type(value).__name__ != "bool_"
        and math.isfinite(float(value))
    )


def _validate_p_steps(value: Any, *, source: str = "p_steps") -> int:
    """Validate a positive integer active-power sweep step count (excluding bools)."""
    if (
        isinstance(value, bool)
        or type(value).__name__ == "bool_"
        or not isinstance(value, int)
        or value < 1
    ):
        raise ValueError(f"{source} must be a positive integer, got {value!r}.")
    return int(value)


def _validate_dfig_qmin_fraction(
    value: Any, *, source: str = "dfig_qmin_fraction_at_zero_p"
) -> float:
    """Validate a Type-3 DFIG zero-P reactive reserve fraction in [0, 1]."""
    if not _is_finite_number(value) or not (0.0 <= float(value) <= 1.0):
        raise ValueError(f"{source} must be a finite number in [0, 1], got {value!r}.")
    return float(value)


def load_grid_screening_defaults(
    path: Path | None = None,
) -> dict[str, Any]:
    """Load shared grid-screening defaults from ``config/defaults.yaml``, fail-closed."""
    resolved_path = _DEFAULTS_PATH if path is None else path
    raw = yaml.safe_load(resolved_path.read_text(encoding="utf-8"))
    defaults = raw.get("defaults") if isinstance(raw, Mapping) else None
    block = defaults.get("grid_screening") if isinstance(defaults, Mapping) else None
    if not isinstance(block, Mapping):
        raise ValueError(f"{resolved_path}: missing defaults.grid_screening block")
    if "p_steps" not in block:
        raise ValueError(f"{resolved_path}: missing defaults.grid_screening.p_steps")
    if "dfig_qmin_fraction_at_zero_p" not in block:
        raise ValueError(
            f"{resolved_path}: missing defaults.grid_screening.dfig_qmin_fraction_at_zero_p"
        )
    return {
        "p_steps": _validate_p_steps(
            block["p_steps"], source=f"{resolved_path}: defaults.grid_screening.p_steps"
        ),
        "dfig_qmin_fraction_at_zero_p": _validate_dfig_qmin_fraction(
            block["dfig_qmin_fraction_at_zero_p"],
            source=f"{resolved_path}: defaults.grid_screening.dfig_qmin_fraction_at_zero_p",
        ),
    }


def resolve_p_steps(
    grid: Mapping[str, Any] | None = None,
    p_steps: int | None = None,
    *,
    defaults_path: Path | None = None,
) -> int:
    """Resolve active-power sweep steps from kwarg, scenario override, or config/defaults.yaml."""
    if p_steps is not None:
        return _validate_p_steps(p_steps, source="p_steps")
    if isinstance(grid, Mapping):
        rs_block = grid.get("reactive_screen")
        if rs_block is not None and not isinstance(rs_block, Mapping):
            raise ValueError(
                f"grid.reactive_screen must be a mapping, got {type(rs_block).__name__}."
            )
        if isinstance(rs_block, Mapping) and rs_block.get("p_steps") is not None:
            return _validate_p_steps(
                rs_block["p_steps"], source="grid.reactive_screen.p_steps"
            )
        if grid.get("p_steps") is not None:
            return _validate_p_steps(grid["p_steps"], source="grid.p_steps")
    return int(load_grid_screening_defaults(defaults_path)["p_steps"])


def resolve_dfig_qmin_fraction_at_zero_p(
    grid: Mapping[str, Any] | None = None,
    dfig_qmin_fraction_at_zero_p: float | None = None,
    *,
    defaults_path: Path | None = None,
) -> float:
    """Resolve Type-3 DFIG zero-P reactive reserve fraction from kwarg, scenario, or defaults."""
    if dfig_qmin_fraction_at_zero_p is not None:
        return _validate_dfig_qmin_fraction(
            dfig_qmin_fraction_at_zero_p, source="dfig_qmin_fraction_at_zero_p"
        )
    if isinstance(grid, Mapping):
        rs_block = grid.get("reactive_screen")
        if rs_block is not None and not isinstance(rs_block, Mapping):
            raise ValueError(
                f"grid.reactive_screen must be a mapping, got {type(rs_block).__name__}."
            )
        if (
            isinstance(rs_block, Mapping)
            and rs_block.get("dfig_qmin_fraction_at_zero_p") is not None
        ):
            return _validate_dfig_qmin_fraction(
                rs_block["dfig_qmin_fraction_at_zero_p"],
                source="grid.reactive_screen.dfig_qmin_fraction_at_zero_p",
            )
        turbine = grid.get("turbine")
        if (
            isinstance(turbine, Mapping)
            and turbine.get("dfig_qmin_fraction_at_zero_p") is not None
        ):
            return _validate_dfig_qmin_fraction(
                turbine["dfig_qmin_fraction_at_zero_p"],
                source="grid.turbine.dfig_qmin_fraction_at_zero_p",
            )
        cap = grid.get("reactive_capability")
        if (
            isinstance(cap, Mapping)
            and cap.get("dfig_qmin_fraction_at_zero_p") is not None
        ):
            return _validate_dfig_qmin_fraction(
                cap["dfig_qmin_fraction_at_zero_p"],
                source="grid.reactive_capability.dfig_qmin_fraction_at_zero_p",
            )
        if grid.get("dfig_qmin_fraction_at_zero_p") is not None:
            return _validate_dfig_qmin_fraction(
                grid["dfig_qmin_fraction_at_zero_p"],
                source="grid.dfig_qmin_fraction_at_zero_p",
            )
    return float(
        load_grid_screening_defaults(defaults_path)["dfig_qmin_fraction_at_zero_p"]
    )


def _series_impedance(
    poc_transformer: Mapping[str, Any] | None, collector: Mapping[str, Any] | None
) -> dict[str, float]:
    """The scenario's series impedances, with the governed value for each it leaves out."""
    values = load_reactive_screen_defaults()
    for prefix, block_label, declared in (
        ("poc_transformer", "poc_transformer", poc_transformer),
        ("collector", "collector_equivalent", collector),
    ):
        for part in ("r_ohm", "x_ohm"):
            if isinstance(declared, Mapping) and part in declared:
                raw_val = declared[part]
                if not _is_finite_number(raw_val) or float(raw_val) < 0.0:
                    raise ValueError(
                        f"grid.{block_label}.{part} must be a finite number >= 0, "
                        f"got {raw_val!r}."
                    )
                values[f"{prefix}_{part}"] = float(raw_val)
    return values


def assumed_inputs_note(grid: Mapping[str, Any]) -> str:
    """Name every assumed input of the load-flow, or return an empty text.

    The power factor and the voltage at the connection point rest on these inputs, so a
    result that uses an assumed one must say so. The reactive shortfall does not depend on
    the impedances unless a load-flow does not solve.
    """
    assumed: list[str] = []
    defaults = load_reactive_screen_defaults()
    for block, prefix in (
        ("poc_transformer", "poc_transformer"),
        ("collector_equivalent", "collector"),
    ):
        declared = grid.get(block)
        for part in ("r_ohm", "x_ohm"):
            if not isinstance(declared, Mapping) or part not in declared:
                value = defaults[f"{prefix}_{part}"]
                assumed.append(f"grid.{block}.{part} = {value:g} ohm")
    gridcode = grid.get("gridcode")
    window = _grid_voltage_window(grid)
    declared_window = (
        gridcode.get("voltage_window_pu") if isinstance(gridcode, Mapping) else None
    )
    if not isinstance(declared_window, Sequence) or tuple(declared_window) != window:
        assumed.append(
            f"grid.gridcode.voltage_window_pu = {window[0]:g} to {window[1]:g} pu"
        )
    if not assumed:
        return ""
    return (
        "ASSUMED, not declared by the scenario: "
        + "; ".join(assumed)
        + ". The power factor and voltage at the connection point rest on them."
    )


def _require_pandapower() -> Any:
    """Return the ``pandapower`` module or raise an actionable CASPER error if absent."""
    try:
        import pandapower  # noqa: F401

        return pandapower  # pragma: no cover - requires [grid] extra
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "Grid reactive/voltage screening requires the [grid] extra: "
            "pip install 'pandapower==3.5.4'  (or  PIP_CONSTRAINT=constraints.txt "
            "pip install -e '.[grid]'). It is an OPTIONAL dependency — the base finance "
            "install never needs it."
        ) from exc


def pf_to_qp_ratio(power_factor: float) -> float:
    """Return |Q|/P (``tan(acos(pf))``) for a power-factor magnitude in (0, 1].

    A pf of 0.95 → 0.3287 Mvar per MW. The sign convention (lagging/leading) is carried
    by the caller; this returns the magnitude ratio only.
    """
    if not _is_finite_number(power_factor):
        raise ValueError(
            f"power_factor magnitude must be in (0, 1], got {power_factor!r}."
        )
    pf = abs(float(power_factor))
    if pf <= 0.0 or pf > 1.0:
        raise ValueError(
            f"power_factor magnitude must be in (0, 1], got {power_factor!r}."
        )
    return math.tan(math.acos(pf))


def _resource_q_limits_mvar(resource: Mapping[str, Any]) -> tuple[float, float]:
    """Resolve (min_q_mvar, max_q_mvar) for one resource from its reactive-capability curve.

    Accepts either an explicit ``reactive_capability: {min_q_mvar, max_q_mvar}`` block or
    a ``pf_range: [pf_lag, pf_lead]`` + ``rated_mva`` pair (the OEM grid-code envelope,
    e.g. the Envision ENPCS01 fixture's ``pf_range: [-0.95, 0.95]``), from which the ±Q
    headroom is Q = P·tan(acos(pf)) evaluated at the resource rating. Strict (CESSPIT):
    an unusable/absent curve raises rather than silently assuming full capability.
    """
    cap = resource.get("reactive_capability")
    if isinstance(cap, Mapping) and "min_q_mvar" in cap and "max_q_mvar" in cap:
        raw_min = cap["min_q_mvar"]
        raw_max = cap["max_q_mvar"]
        if not _is_finite_number(raw_min) or not _is_finite_number(raw_max):
            raise ValueError(
                "reactive_capability min_q_mvar and max_q_mvar must be finite numbers, "
                f"got ({raw_min!r}, {raw_max!r})."
            )
        min_q = float(raw_min)
        max_q = float(raw_max)
        if min_q > max_q:
            raise ValueError(
                f"reactive_capability min_q_mvar ({min_q}) must be <= max_q_mvar ({max_q})."
            )
        return min_q, max_q

    pf_range = resource.get("pf_range")
    rated_mva = resource.get("rated_mva")
    if (
        isinstance(pf_range, Sequence)
        and not isinstance(pf_range, (str, bytes))
        and len(pf_range) == 2
        and all(_is_finite_number(v) for v in pf_range)
        and _is_finite_number(rated_mva)
        and float(rated_mva) > 0.0
    ):
        pf_lag, pf_lead = float(pf_range[0]), float(pf_range[1])
        # |Q| headroom at rated MW ≈ rated_mva · tan(acos(pf)) (P ≈ rated at pf near 1).
        q_lag = float(rated_mva) * pf_to_qp_ratio(pf_lag)
        q_lead = float(rated_mva) * pf_to_qp_ratio(pf_lead)
        return -abs(q_lag), abs(q_lead)

    raise ValueError(
        "resource reactive capability is undetermined — supply either "
        "reactive_capability {min_q_mvar, max_q_mvar} or pf_range [lag, lead] + rated_mva."
    )


def _required_mvar_at_p(p_mw: float, pf_required: float) -> float:
    """Mvar the grid code demands at active power ``p_mw`` for a required pf magnitude."""
    return abs(p_mw) * pf_to_qp_ratio(pf_required)


def _pf_from_pq(p_mw: float, q_mvar: float) -> float:
    """Signed power factor from (P, Q): sign follows Q (positive Q → leading, +pf)."""
    s = math.hypot(p_mw, q_mvar)
    if s <= 0.0:
        return 1.0
    pf = abs(p_mw) / s
    return math.copysign(pf, q_mvar) if q_mvar != 0.0 else 1.0


def _grid_voltage_window(grid: Mapping[str, Any]) -> tuple[float, float]:
    """Resolve the grid-code steady-state voltage window (pu) from config, default ±10 %."""
    gridcode = grid.get("gridcode")
    if isinstance(gridcode, Mapping):
        window = gridcode.get("voltage_window_pu")
        if (
            isinstance(window, Sequence)
            and not isinstance(window, (str, bytes))
            and len(window) == 2
            and all(_is_finite_number(v) and float(v) > 0.0 for v in window)
        ):
            lo, hi = float(window[0]), float(window[1])
            if lo < hi:
                return lo, hi
    return DEFAULT_GRID_VOLTAGE_WINDOW_PU


def _required_pf_magnitude(grid: Mapping[str, Any]) -> tuple[float, float, float]:
    """Return (pf_required_magnitude, pf_required_min, pf_required_max) from ``gridcode``.

    The binding requirement magnitude is the tighter (closer to 1 in absolute terms is
    *looser*; further from 1 is *tighter*) of the signed pf_range endpoints. Strict: an
    absent/ill-formed ``gridcode.pf_range`` raises (CESSPIT — no silent full-capability).
    """
    gridcode = grid.get("gridcode")
    pf_range = gridcode.get("pf_range") if isinstance(gridcode, Mapping) else None
    if (
        not isinstance(pf_range, Sequence)
        or isinstance(pf_range, (str, bytes))
        or len(pf_range) != 2
    ):
        raise ValueError(
            "grid.gridcode.pf_range [pf_lag, pf_lead] is required for the reactive screen "
            "(the grid-code power-factor envelope the plant must hold at the POC)."
        )
    if not all(_is_finite_number(v) for v in pf_range):
        raise ValueError(
            f"grid.gridcode.pf_range endpoints must be finite numbers in (0, 1], got {pf_range!r}."
        )
    pf_min, pf_max = float(pf_range[0]), float(pf_range[1])
    if not (0.0 < abs(pf_min) <= 1.0 and 0.0 < abs(pf_max) <= 1.0):
        raise ValueError(
            f"grid.gridcode.pf_range endpoints must have magnitude in (0, 1], got {pf_range!r}."
        )
    # The binding pf magnitude is the smaller |pf| (the tighter reactive demand).
    pf_required = min(abs(pf_min), abs(pf_max))
    return pf_required, pf_min, pf_max


def _iter_resources(grid: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return the per-resource reactive descriptors for the screen.

    Prefers an explicit ``grid.resources`` list; otherwise synthesises a single aggregate
    resource from the POC rating + the grid-code pf_range (so a config that only declares
    the flat block still screens the aggregate plant).
    """
    resources = grid.get("resources")
    if isinstance(resources, Sequence) and not isinstance(resources, (str, bytes)):
        out = [r for r in resources if isinstance(r, Mapping)]
        if out:
            return out

    poc = grid.get("poc")
    plant_mva = None
    if isinstance(poc, Mapping):
        plant_mva = poc.get("plant_rated_mva")
    if plant_mva is None:
        plant_mva = grid.get("plant_rating_mva")
    gridcode = grid.get("gridcode")
    pf_range = gridcode.get("pf_range") if isinstance(gridcode, Mapping) else None
    if plant_mva is not None and pf_range is not None:
        return [
            {
                "name": "aggregate_plant",
                "rated_mva": float(plant_mva),
                "pf_range": list(pf_range),
            }
        ]
    raise ValueError(
        "reactive screen has no resources — supply grid.resources [...] or a "
        "grid.poc.plant_rated_mva + grid.gridcode.pf_range aggregate."
    )


def _resolve_grid_frequency_hz(grid: Mapping[str, Any]) -> float:
    """Resolve system frequency (Hz) from ``grid`` or governed screening defaults."""
    if grid.get("nominal_frequency_hz") is not None or "frequency_hz" not in grid:
        return nominal_frequency_hz(grid)
    freq = grid.get("frequency_hz")
    if freq is None:
        return nominal_frequency_hz(grid)
    if (
        isinstance(freq, bool)
        or not isinstance(freq, (int, float))
        or not math.isfinite(float(freq))
        or float(freq) <= 0.0
    ):
        raise ValueError(f"grid.frequency_hz must be a number above zero, got {freq!r}")
    return float(freq)


def _build_network(  # pragma: no cover - requires [grid] extra
    pp: Any,
    *,
    poc_kv: float,
    p_mw: float,
    q_mvar_total: float,
    grid_v_pu: float,
    poc_transformer: Mapping[str, Any] | None,
    collector: Mapping[str, Any] | None,
    f_hz: float | None = None,
) -> tuple[Any, int, int]:
    """Build ext_grid → POC transformer → collector bus network with the plant injection.

    Returns ``(net, poc_bus, collector_bus)``. The aggregate plant injection is modelled
    as a negative load (generation) of (``p_mw``, ``q_mvar_total``) at the collector bus;
    the collector-equivalent series impedance and POC transformer are taken from config
    when present, else from ``config/grid/reactive_screen_defaults.yaml`` (labelled
    assumptions, screening-grade).
    """
    resolved_f_hz = (
        SCREENING_DEFAULTS["nominal_frequency_hz"]
        if f_hz is None
        else nominal_frequency_hz({"nominal_frequency_hz": f_hz})
    )
    net = pp.create_empty_network(f_hz=resolved_f_hz, sn_mva=max(abs(p_mw), 1.0))
    b_grid = pp.create_bus(net, vn_kv=poc_kv, name="GRID")
    b_poc = pp.create_bus(net, vn_kv=poc_kv, name="POC")

    raw_coll_kv = (
        collector.get("nominal_kv", poc_kv)
        if isinstance(collector, Mapping)
        else poc_kv
    )
    if raw_coll_kv is None:
        raw_coll_kv = poc_kv
    if not _is_finite_number(raw_coll_kv) or float(raw_coll_kv) <= 0.0:
        raise ValueError(
            f"grid.collector_equivalent.nominal_kv must be a finite number > 0, got {raw_coll_kv!r}."
        )
    collector_kv = float(raw_coll_kv)
    # Refer the collector equivalent series impedance (declared in ohms at collector_kv)
    # onto the POC voltage base ``poc_kv`` so pandapower's per-unitization uses the exact
    # ``(V_poc / V_collector)^2`` step-up impedance referral instead of mixing unmatched
    # bus nominal voltages across a transformerless line (which previously mis-scaled by
    # ``(poc_kv / collector_kv)^2``, e.g. 16x on a 132/33 kV plant).
    b_coll = pp.create_bus(net, vn_kv=poc_kv, name="COLLECTOR")

    pp.create_ext_grid(net, b_grid, vm_pu=grid_v_pu, name="upstream")

    impedance = _series_impedance(poc_transformer, collector)
    base_scale = (poc_kv / collector_kv) ** 2

    # POC interconnection transformer: series R/X (ohms @ poc_kv).
    pp.create_line_from_parameters(
        net,
        from_bus=b_grid,
        to_bus=b_poc,
        length_km=1.0,
        r_ohm_per_km=impedance["poc_transformer_r_ohm"],
        x_ohm_per_km=max(impedance["poc_transformer_x_ohm"], 1e-6),
        c_nf_per_km=0.0,
        max_i_ka=10.0,
    )

    # Collector equivalent: series R/X referred to poc_kv (ohms @ poc_kv) POC → collector bus.
    pp.create_line_from_parameters(
        net,
        from_bus=b_poc,
        to_bus=b_coll,
        length_km=1.0,
        r_ohm_per_km=impedance["collector_r_ohm"] * base_scale,
        x_ohm_per_km=max(impedance["collector_x_ohm"] * base_scale, 1e-6),
        c_nf_per_km=0.0,
        max_i_ka=10.0,
    )

    # Aggregate plant injection at the collector bus (generation = negative load).
    pp.create_load(
        net, b_coll, p_mw=-float(p_mw), q_mvar=-float(q_mvar_total), name="plant"
    )
    return net, b_poc, b_coll


def _poc_pf_and_voltage(  # pragma: no cover - requires [grid] extra
    pp: Any, net: Any, poc_bus: int
) -> tuple[bool, float, float, float]:
    """Run ``runpp`` and read (converged, poc_v_pu, poc_p_mw, poc_q_mvar) at the POC.

    The POC P/Q are read from the line feeding the POC from the grid (the ext_grid
    injection through the transformer), so the pf is the pf *seen by the grid* at the POC.
    """
    try:
        # Keep the vendor's NumPy solver path. The isolated screening worker also
        # adapts the unconditional auxiliary dispatchers that this flag does not cover.
        pp.runpp(net, calculate_voltage_angles=True, init="flat", numba=False)
    except Exception:  # pragma: no cover - non-convergence path
        return False, float("nan"), 0.0, 0.0
    if not bool(net["converged"]):
        return False, float("nan"), 0.0, 0.0
    poc_v = float(net.res_bus.at[poc_bus, "vm_pu"])
    # Line 0 is GRID → POC; its to-bus (POC) P/Q gives the flow arriving at the POC.
    p_poc = float(net.res_line.at[0, "p_to_mw"])
    q_poc = float(net.res_line.at[0, "q_to_mvar"])
    return True, poc_v, p_poc, q_poc


def screen_reactive_capability(
    grid: Mapping[str, Any],
    *,
    p_steps: int | None = None,
    use_pandapower: bool = True,
    provenance: str = _REACTIVE_SCREEN_PROVENANCE,
) -> tuple[ReactiveCapabilityResult, PowerFlowResult | None]:
    """Screen the plant's reactive capability at the POC over a P × grid-voltage sweep.

    Args:
        grid: the top-level ``grid`` config block (D2 structured schema). Reads
            ``poc`` (nominal_kv, plant_rated_mva), ``gridcode.pf_range`` (required),
            ``gridcode.voltage_window_pu`` (optional, default ±10 %), and the optional
            ``poc_transformer`` / ``collector_equivalent`` / ``resources`` /
            ``reactive_screen`` descriptors.
        p_steps: number of active-power steps in the 0 → rated sweep (falls back to
            ``grid.reactive_screen.p_steps`` then ``config/defaults.yaml``).
        use_pandapower: when True (default) run the pandapower AC load-flow; when False
            (or pandapower absent) fall back to a closed-form reactive-headroom screen.

    Returns:
        ``(ReactiveCapabilityResult, PowerFlowResult | None)`` — the reactive verdict at
        the governing (worst) operating point plus the load-flow snapshot there
        (``None`` in the closed-form fallback). Both are advisory (``bankable=False``).
    """
    poc = grid.get("poc")
    poc_kv = None
    plant_mva = None
    if isinstance(poc, Mapping):
        poc_kv = poc.get("nominal_kv")
        plant_mva = poc.get("plant_rated_mva")
    if poc_kv is None:
        poc_kv = grid.get("poc_voltage_kv")
    if plant_mva is None:
        plant_mva = grid.get("plant_rating_mva")
    if not _is_finite_number(poc_kv) or float(poc_kv) <= 0.0:
        raise ValueError("reactive screen requires grid.poc.nominal_kv (kV; > 0).")
    if not _is_finite_number(plant_mva) or float(plant_mva) <= 0.0:
        raise ValueError(
            "reactive screen requires grid.poc.plant_rated_mva (MVA; > 0)."
        )
    resolved_p_steps = resolve_p_steps(grid, p_steps)
    poc_kv = float(poc_kv)
    plant_mva = float(plant_mva)
    f_hz = _resolve_grid_frequency_hz(grid)

    pf_required, pf_min, pf_max = _required_pf_magnitude(grid)
    v_lo, v_hi = _grid_voltage_window(grid)
    resources = _iter_resources(grid)

    poc_transformer = grid.get("poc_transformer")
    collector = grid.get("collector_equivalent")
    series_imp = _series_impedance(
        poc_transformer if isinstance(poc_transformer, Mapping) else None,
        collector if isinstance(collector, Mapping) else None,
    )
    if isinstance(collector, Mapping) and collector.get("nominal_kv") is not None:
        raw_ckv = collector.get("nominal_kv")
        if not _is_finite_number(raw_ckv) or float(raw_ckv) <= 0.0:
            raise ValueError(
                f"grid.collector_equivalent.nominal_kv must be a finite number > 0, got {raw_ckv!r}."
            )

    # Aggregate reactive headroom (Mvar) available in leading (+Q, voltage-supporting) and
    # lagging (-Q, overvoltage-absorbing) directions.
    q_limits = [_resource_q_limits_mvar(r) for r in resources]
    mvar_available_lead = max(0.0, sum(max_q for (_min_q, max_q) in q_limits))
    mvar_available_lag = max(0.0, sum(-min_q for (min_q, _max_q) in q_limits))
    # The binding symmetric available headroom is the smaller of the two directions.
    mvar_available = min(mvar_available_lead, mvar_available_lag)

    steps = max(2, resolved_p_steps)
    p_points = [plant_mva * i / (steps - 1) for i in range(steps)]
    v_points = [v_lo, 1.0, v_hi]

    pp = None
    if use_pandapower:
        try:
            pp = _require_pandapower()
        except ImportError:
            pp = None

    if pp is not None and not in_screening_worker():
        return cast(
            tuple[ReactiveCapabilityResult, PowerFlowResult | None],
            run_screening(
                "reactive",
                {"grid": grid, "p_steps": steps, "provenance": provenance},
            ),
        )

    best_rank: tuple[float, float, float, float] | None = None
    governing_p: float | None = None
    governing_v: float | None = None
    governing_pf_poc = 1.0
    governing_mvar_req = 0.0
    governing_converged = True
    governing_pf_result: PowerFlowResult | None = None
    method = "pandapower_runpp" if pp is not None else "closed_form"
    tx_x_ohm = max(series_imp["poc_transformer_x_ohm"], 1e-6)

    for p_mw in p_points:
        mvar_req = _required_mvar_at_p(p_mw, pf_required)
        shortfall = max(0.0, mvar_req - mvar_available)

        if pp is not None:  # pragma: no cover - requires [grid] extra
            for grid_v in v_points:
                # Voltage-coordinated reactive dispatch: absorb lagging (-Q) on high grid
                # voltage (grid_v > 1.0 pu) so the plant opposes overvoltage rather than
                # driving POC above v_hi, and inject leading (+Q) at/below nominal voltage.
                if grid_v > 1.0:
                    q_cmd = -min(mvar_available_lag, mvar_req)
                    dir_avail = mvar_available_lag
                else:
                    q_cmd = min(mvar_available_lead, mvar_req)
                    dir_avail = mvar_available_lead
                dir_shortfall = max(0.0, mvar_req - dir_avail)

                net, poc_bus, _coll = _build_network(
                    pp,
                    poc_kv=poc_kv,
                    p_mw=p_mw,
                    q_mvar_total=q_cmd,
                    grid_v_pu=grid_v,
                    poc_transformer=(
                        poc_transformer
                        if isinstance(poc_transformer, Mapping)
                        else None
                    ),
                    collector=collector if isinstance(collector, Mapping) else None,
                    f_hz=f_hz,
                )
                converged, poc_v, p_poc, q_poc = _poc_pf_and_voltage(pp, net, poc_bus)
                pf_poc = _pf_from_pq(p_poc, q_poc)
                point_mvar_req = mvar_req
                if not converged:
                    effective_shortfall = max(shortfall, dir_shortfall, mvar_req, 1e-6)
                    voltage_margin = -float("inf")
                else:
                    v_excess = max(0.0, poc_v - v_hi, v_lo - poc_v)
                    if v_excess > 1e-9 and (
                        (poc_v > v_hi and q_cmd > -mvar_available_lag + 1e-9)
                        or (poc_v < v_lo and q_cmd < mvar_available_lead - 1e-9)
                    ):
                        # Re-solve using full directional reactive capability to verify
                        # whether the plant's remaining Q reserve can hold [v_lo, v_hi].
                        q_full = (
                            -mvar_available_lag if poc_v > v_hi else mvar_available_lead
                        )
                        net_f, poc_bus_f, _ = _build_network(
                            pp,
                            poc_kv=poc_kv,
                            p_mw=p_mw,
                            q_mvar_total=q_full,
                            grid_v_pu=grid_v,
                            poc_transformer=(
                                poc_transformer
                                if isinstance(poc_transformer, Mapping)
                                else None
                            ),
                            collector=(
                                collector if isinstance(collector, Mapping) else None
                            ),
                            f_hz=f_hz,
                        )
                        conv_f, poc_v_f, p_poc_f, q_poc_f = _poc_pf_and_voltage(
                            pp, net_f, poc_bus_f
                        )
                        if conv_f:
                            net, poc_bus = net_f, poc_bus_f
                            converged, poc_v, p_poc, q_poc = (
                                conv_f,
                                poc_v_f,
                                p_poc_f,
                                q_poc_f,
                            )
                            pf_poc = _pf_from_pq(p_poc, q_poc)
                            v_excess = max(0.0, poc_v - v_hi, v_lo - poc_v)
                    if v_excess > 1e-9:
                        v_shortfall = max(1e-6, v_excess * (poc_kv**2) / tx_x_ohm)
                        point_mvar_req = max(mvar_req, mvar_available + v_shortfall)
                        effective_shortfall = point_mvar_req - mvar_available
                    else:
                        effective_shortfall = max(shortfall, dir_shortfall)
                        if effective_shortfall > 0.0:
                            point_mvar_req = max(
                                mvar_req, mvar_available + effective_shortfall
                            )
                    voltage_margin = min(poc_v - v_lo, v_hi - poc_v)

                rank = (effective_shortfall, point_mvar_req, -voltage_margin, p_mw)
                if best_rank is None or rank > best_rank:
                    best_rank = rank
                    governing_p = p_mw
                    governing_v = grid_v
                    governing_pf_poc = pf_poc
                    governing_mvar_req = point_mvar_req
                    governing_converged = converged
                    governing_pf_result = PowerFlowResult(
                        converged=converged,
                        bus_voltages_pu=(
                            {
                                str(net.bus.at[i, "name"]): float(
                                    net.res_bus.at[i, "vm_pu"]
                                )
                                for i in net.bus.index
                            }
                            if converged
                            else {}
                        ),
                        poc_voltage_pu=poc_v if converged else float("nan"),
                        poc_pf=pf_poc,
                        governing_p_mw=p_mw,
                        governing_grid_v_pu=grid_v,
                        provenance=provenance,
                    )
        else:
            # Closed-form fallback: break zero-shortfall ties by highest reactive demand / P
            # so a feasible sweep reports the tightest active operating point, not P=0.
            rank_cf = (shortfall, mvar_req, 0.0, p_mw)
            if best_rank is None or rank_cf > best_rank:
                best_rank = rank_cf
                governing_p = p_mw
                governing_v = None
                governing_mvar_req = mvar_req
                governing_pf_poc = _pf_from_pq(p_mw, min(mvar_available, mvar_req))

    # The closed-form screen builds no network, so it uses none of these inputs.
    assumed = assumed_inputs_note(grid) if pp is not None else ""
    reactive = ReactiveCapabilityResult.from_screen(
        pf_required_min=pf_min,
        pf_required_max=pf_max,
        mvar_required=governing_mvar_req,
        mvar_available=mvar_available,
        pf_at_poc=governing_pf_poc,
        governing_p_mw=governing_p,
        governing_grid_v_pu=governing_v,
        governing_converged=governing_converged,
        method=method,
        provenance=provenance,
        notes=(
            "Reactive screen over P(0→rated) × grid-V(code window). Mvar shortfall is the "
            "gap at the governing (worst) operating point — the STATCOM/MSC sizing figure. "
            "Design-stage screen — confirm with the utility's PQ requirement + base case."
            + (f" {assumed}" if assumed else "")
        ),
    )
    return reactive, governing_pf_result


__all__ = [
    "assumed_inputs_note",
    "load_grid_screening_defaults",
    "resolve_dfig_qmin_fraction_at_zero_p",
    "resolve_p_steps",
    "screen_reactive_capability",
    "pf_to_qp_ratio",
    "DEFAULT_GRID_VOLTAGE_WINDOW_PU",
]
