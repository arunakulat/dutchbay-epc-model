"""Short-circuit ratio (SCR) at the POC — the pivotal grid-strength screen (#872).

SCR = S_sc(POC) / S_plant decides whether a grid-following (GFL) inverter is viable or
a grid-forming (GFM) unit is needed. This module builds a minimal
``source -> connection -> POC`` network in **pandapower** and computes the fault level
at the POC via **IEC 60909** (both the MIN and MAX cases), then hands the MIN-case SCR
to :class:`analytics.contracts_v14.GridStrengthResult` for banding + the bankability/EMT
caveat. When pandapower is not installed a closed-form Thevenin fallback is used so the
screen still runs (flagged as ``method="closed_form"``).

SCREENING ONLY — design-stage. NOT the utility-accepted bankable connection study
(CEB/NSCC require PSS/E or PowerFactory against their confidential grid base case).

CASPER: ``pandapower`` is an OPTIONAL dependency of the ``[grid]`` extra. It is NEVER
imported at module-import time; the import is deferred to :func:`_require_pandapower`,
which raises an actionable ImportError at call-time if the extra is absent. The default
(grid-free) install imports this module cleanly and uses the closed-form fallback.
"""

from __future__ import annotations

import math
from typing import Any, cast

from analytics.contracts_v14 import GridStrengthResult
from analytics.grid.pandapower_screening import in_screening_worker, run_screening
from analytics.grid.screening_defaults import SCREENING_DEFAULTS

_SCREENING_PROVENANCE = (
    "In-house Python design-stage screen (pandapower IEC 60909; SCR@POC). "
    "NOT the utility-accepted bankable grid-connection study — CEB/NSCC require "
    "PSS/E or PowerFactory against their confidential grid base case."
)


def _require_pandapower() -> Any:
    """Return the ``pandapower`` module or raise an actionable CASPER error if absent."""
    try:
        import pandapower  # noqa: F401

        return pandapower
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "Grid short-circuit screening requires the [grid] extra: "
            "pip install 'pandapower==3.5.4'  (or  PIP_CONSTRAINT=constraints.txt "
            "pip install -e '.[grid]'). It is an OPTIONAL dependency — the base finance "
            "install never needs it (a closed-form fallback is used instead)."
        ) from exc


def _resolve_frequency_hz(nominal_frequency_hz: float | None) -> float:
    """Resolve and validate positive finite non-bool system frequency (Hz)."""
    if nominal_frequency_hz is None:
        return SCREENING_DEFAULTS["nominal_frequency_hz"]
    if (
        isinstance(nominal_frequency_hz, bool)
        or not isinstance(nominal_frequency_hz, (int, float))
        or not math.isfinite(float(nominal_frequency_hz))
        or float(nominal_frequency_hz) <= 0.0
    ):
        raise ValueError(
            "nominal_frequency_hz must be a finite positive number, "
            f"got {nominal_frequency_hz!r}."
        )
    return float(nominal_frequency_hz)


def _require_finite_number(
    value: Any,
    field: str,
    *,
    strictly_positive: bool = False,
) -> float:
    """Validate a finite real non-bool float parameter."""
    if (
        isinstance(value, bool)
        or type(value).__name__ == "bool_"
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise ValueError(f"{field} must be a finite real number, got {value!r}.")
    out = float(value)
    if strictly_positive and out <= 0.0:
        raise ValueError(f"{field} must be > 0, got {value!r}.")
    if not strictly_positive and out < 0.0:
        raise ValueError(f"{field} must be >= 0, got {value!r}.")
    return out


def _closed_form_fault_level_mva(
    *,
    poc_voltage_kv: float,
    source_fault_level_mva: float,
    connection_r_ohm: float,
    connection_x_ohm: float,
    source_rx: float = 0.0,
) -> float:
    """Closed-form Thevenin fault level at the POC (MVA) using complex phasor sum.

    Series-adds the complex source Thevenin impedance ``Z_src = R_src + j X_src`` (from
    ``S_sc,src`` and ``R/X = source_rx``) and the complex connection impedance
    ``Z_conn = R_conn + j X_conn``, both referred to the POC voltage, then evaluates
    ``S_sc(POC) = V_poc^2 / |Z_src + Z_conn|``.
    """
    poc_kv = _require_finite_number(
        poc_voltage_kv, "poc_voltage_kv", strictly_positive=True
    )
    src_mva = _require_finite_number(
        source_fault_level_mva, "source_fault_level_mva", strictly_positive=True
    )
    rx = _require_finite_number(source_rx, "source_rx", strictly_positive=False)
    r_conn = _require_finite_number(
        connection_r_ohm, "connection_r_ohm", strictly_positive=False
    )
    x_conn = _require_finite_number(
        connection_x_ohm, "connection_x_ohm", strictly_positive=False
    )
    # Source Thevenin phasor referred to POC voltage: |Z_src| = V^2 / S_sc.
    z_src = (poc_kv**2) / src_mva
    x_src = z_src / math.sqrt(1.0 + rx * rx)
    r_src = x_src * rx
    z_total = math.hypot(r_src + r_conn, x_src + x_conn)
    if z_total <= 0.0:
        return float("inf")
    return (poc_kv**2) / z_total


def _pandapower_fault_level_mva(
    pp: Any,
    *,
    poc_voltage_kv: float,
    source_fault_level_mva: float,
    source_rx: float,
    connection_r_ohm: float,
    connection_x_ohm: float,
    plant_rating_mva: float,
    case: str,
    f_hz: float | None = None,
) -> float:
    """Fault level at the POC (MVA) via pandapower IEC 60909, for ``case`` in {min,max}."""
    import pandapower.shortcircuit as sc

    resolved_f_hz = _resolve_frequency_hz(f_hz)
    net = pp.create_empty_network(f_hz=resolved_f_hz, sn_mva=max(plant_rating_mva, 1.0))
    b_src = pp.create_bus(net, vn_kv=poc_voltage_kv, name="SRC")
    b_poc = pp.create_bus(net, vn_kv=poc_voltage_kv, name="POC")
    # Upstream grid Thevenin equivalent (its own short-circuit level). For the MIN
    # case pandapower needs the *_min short-circuit inputs; supply the same nominal
    # level to both so the min case is a genuine (weakest-credible) lower bound.
    pp.create_ext_grid(
        net,
        b_src,
        vm_pu=1.0,
        s_sc_max_mva=source_fault_level_mva,
        s_sc_min_mva=source_fault_level_mva,
        rx_max=source_rx,
        rx_min=source_rx,
    )
    # Connection impedance source -> POC (line + interconnection transformer lumped),
    # ohms referred to the POC voltage. ``endtemp_degree`` (conductor end-temperature,
    # deg C) is REQUIRED by IEC 60909 for the MIN case: it applies the R-temperature
    # correction that makes the min-case fault level a genuine (weakest) lower bound.
    # 80 deg C is the IEC default maximum operating temperature for standard conductors.
    pp.create_line_from_parameters(
        net,
        from_bus=b_src,
        to_bus=b_poc,
        length_km=1.0,
        r_ohm_per_km=connection_r_ohm,
        x_ohm_per_km=connection_x_ohm,
        c_nf_per_km=0.0,
        max_i_ka=10.0,
        endtemp_degree=80.0,
    )
    sc.calc_sc(net, case=case, ip=False, ith=False, branch_results=False)
    ikss_ka = float(net.res_bus_sc.at[b_poc, "ikss_ka"])
    return math.sqrt(3.0) * poc_voltage_kv * ikss_ka


def screen_grid_strength(
    *,
    poc_voltage_kv: float,
    source_fault_level_mva: float,
    source_rx: float,
    connection_r_ohm: float,
    connection_x_ohm: float,
    plant_rating_mva: float,
    scr_weak_below: float = SCREENING_DEFAULTS["scr_weak_below"],
    scr_strong_above: float = SCREENING_DEFAULTS["scr_strong_above"],
    emt_confirmation_scr: float = SCREENING_DEFAULTS["scr_emt_confirmation_below"],
    nominal_frequency_hz: float | None = None,
    use_pandapower: bool = True,
    provenance: str = _SCREENING_PROVENANCE,
    limits_note: str = "",
    stated_min_fault_level_mva: float | None = None,
) -> GridStrengthResult:
    """Screen grid strength at the POC and return the advisory contract.

    Builds a ``source -> connection -> POC`` Thevenin network and computes the IEC 60909
    fault level at the POC. The BANKABLE-governing SCR is taken from the IEC 60909 MIN
    case (weakest credible grid); the MAX case is reported for context only. The result
    is an ADVISORY only — it never feeds the finance engine.

    Args:
        poc_voltage_kv: Point-of-connection nominal voltage (kV).
        source_fault_level_mva: Short-circuit level at the upstream (source) busbar (MVA).
        source_rx: R/X ratio of the source Thevenin equivalent.
        connection_r_ohm: Connection (line + interconnection TX) resistance, ohms @ POC kV.
        connection_x_ohm: Connection reactance, ohms @ POC kV.
        plant_rating_mva: Aggregate plant rating (MVA) — the SCR denominator.
        scr_weak_below / scr_strong_above: SCR band thresholds (config-overridable).
        emt_confirmation_scr: SCR below which an EMT confirmation is mandated.
        nominal_frequency_hz: System nominal frequency (Hz); defaults to the governed
            ``screening_defaults.yaml`` value when omitted.
        use_pandapower: When True (default) use pandapower IEC 60909; when False (or when
            pandapower is absent) use the closed-form Thevenin fallback.
        limits_note: Says which limits were used and where they come from; added to
            the notes of the result.
        stated_min_fault_level_mva: The lowest fault level at the POC that the scenario
            states (``grid.thevenin.short_circuit_mva_min``). It governs when it is below
            the calculated one; a stated level never raises the ratio.

    Returns:
        GridStrengthResult — advisory SCR/band/GFL-GFM/EMT screen (``bankable=False``).
    """
    poc_voltage_kv = _require_finite_number(
        poc_voltage_kv, "poc_voltage_kv", strictly_positive=True
    )
    source_fault_level_mva = _require_finite_number(
        source_fault_level_mva, "source_fault_level_mva", strictly_positive=True
    )
    source_rx = _require_finite_number(source_rx, "source_rx", strictly_positive=False)
    connection_r_ohm = _require_finite_number(
        connection_r_ohm, "connection_r_ohm", strictly_positive=False
    )
    connection_x_ohm = _require_finite_number(
        connection_x_ohm, "connection_x_ohm", strictly_positive=False
    )
    plant_rating_mva = _require_finite_number(
        plant_rating_mva, "plant_rating_mva", strictly_positive=True
    )
    scr_weak_below = _require_finite_number(
        scr_weak_below, "scr_weak_below", strictly_positive=True
    )
    scr_strong_above = _require_finite_number(
        scr_strong_above, "scr_strong_above", strictly_positive=True
    )
    if scr_strong_above <= scr_weak_below:
        raise ValueError(
            "scr_strong_above must be > scr_weak_below, "
            f"got ({scr_weak_below!r}, {scr_strong_above!r})."
        )
    emt_confirmation_scr = _require_finite_number(
        emt_confirmation_scr, "emt_confirmation_scr", strictly_positive=True
    )
    resolved_f_hz = _resolve_frequency_hz(nominal_frequency_hz)
    if stated_min_fault_level_mva is not None:
        stated_min_fault_level_mva = _require_finite_number(
            stated_min_fault_level_mva,
            "stated_min_fault_level_mva",
            strictly_positive=True,
        )

    method = "closed_form"
    fault_min_mva: float
    fault_max_mva: float | None

    if use_pandapower:
        try:
            pp = _require_pandapower()
        except ImportError:
            pp = None
        if pp is not None:
            if not in_screening_worker():
                return cast(
                    GridStrengthResult,
                    run_screening(
                        "strength",
                        {
                            "poc_voltage_kv": poc_voltage_kv,
                            "source_fault_level_mva": source_fault_level_mva,
                            "source_rx": source_rx,
                            "connection_r_ohm": connection_r_ohm,
                            "connection_x_ohm": connection_x_ohm,
                            "plant_rating_mva": plant_rating_mva,
                            "scr_weak_below": scr_weak_below,
                            "scr_strong_above": scr_strong_above,
                            "emt_confirmation_scr": emt_confirmation_scr,
                            "nominal_frequency_hz": resolved_f_hz,
                            "provenance": provenance,
                            "limits_note": limits_note,
                            "stated_min_fault_level_mva": stated_min_fault_level_mva,
                        },
                    ),
                )
            fault_min_mva = _pandapower_fault_level_mva(
                pp,
                poc_voltage_kv=poc_voltage_kv,
                source_fault_level_mva=source_fault_level_mva,
                source_rx=source_rx,
                connection_r_ohm=connection_r_ohm,
                connection_x_ohm=connection_x_ohm,
                plant_rating_mva=plant_rating_mva,
                case="min",
                f_hz=resolved_f_hz,
            )
            fault_max_mva = _pandapower_fault_level_mva(
                pp,
                poc_voltage_kv=poc_voltage_kv,
                source_fault_level_mva=source_fault_level_mva,
                source_rx=source_rx,
                connection_r_ohm=connection_r_ohm,
                connection_x_ohm=connection_x_ohm,
                plant_rating_mva=plant_rating_mva,
                case="max",
                f_hz=resolved_f_hz,
            )
            method = "pandapower_iec60909"
        else:
            fault_min_mva = _closed_form_fault_level_mva(
                poc_voltage_kv=poc_voltage_kv,
                source_fault_level_mva=source_fault_level_mva,
                source_rx=source_rx,
                connection_r_ohm=connection_r_ohm,
                connection_x_ohm=connection_x_ohm,
            )
            fault_max_mva = None
    else:
        fault_min_mva = _closed_form_fault_level_mva(
            poc_voltage_kv=poc_voltage_kv,
            source_fault_level_mva=source_fault_level_mva,
            source_rx=source_rx,
            connection_r_ohm=connection_r_ohm,
            connection_x_ohm=connection_x_ohm,
        )
        fault_max_mva = None

    governing_note = ""
    if stated_min_fault_level_mva is not None:
        if stated_min_fault_level_mva < fault_min_mva:
            governing_note = (
                f" The stated lowest fault level, {stated_min_fault_level_mva:g} MVA, "
                f"governs; the calculated one is {fault_min_mva:.1f} MVA."
            )
            fault_min_mva = stated_min_fault_level_mva
        else:
            governing_note = (
                f" The calculated fault level governs; the stated lowest one, "
                f"{stated_min_fault_level_mva:g} MVA, is not below it."
            )
    scr_min = fault_min_mva / plant_rating_mva

    return GridStrengthResult.from_screen(
        scr_min=scr_min,
        fault_level_poc_min_mva=fault_min_mva,
        plant_rating_mva=plant_rating_mva,
        fault_level_poc_max_mva=fault_max_mva,
        method=method,
        provenance=provenance,
        weak_below=scr_weak_below,
        strong_above=scr_strong_above,
        emt_confirmation_scr=emt_confirmation_scr,
        notes=(
            "SCR from the IEC 60909 MIN case (weakest credible grid). "
            "Design-stage screen — confirm the connection point with the TSO base case."
            + governing_note
            + (f" {limits_note}" if limits_note else "")
        ),
    )


__all__ = ["screen_grid_strength"]
