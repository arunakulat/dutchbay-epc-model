"""Physics-based mini-hydro resource producer and export verifier (#2634).

Implements the fundamental hydraulic power law, run-of-river dispatch, pondage
storage dispatch with strict step-level mass-balance conservation, and flow-
duration curve (FDC) piecewise-trapezoidal integration. All physical constants,
calendar lengths, conversion factors and default tolerances are loaded from
``config/hydro/physical_defaults.yaml`` (GWTF ARCH-01).
"""

from __future__ import annotations

import hashlib
import hmac
import math
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from hydro_resource.contracts import (
    HYDRO_EXPORT_SCHEMA_ID,
    HydroAssessmentExport,
    HydroError,
    HydrologySeriesInput,
    HydroMonthlyResult,
    HydroPhysicalDefaults,
    HydroPlantSpec,
    canonical_json_bytes,
    compute_hydro_export_sha256,
    is_placeholder_digest,
    load_hydro_physical_defaults,
    read_regular_file_bytes,
    resolve_gauge_source_path,
)

_DAYS_LEAP: int = 366  # arch01: calendar days in a leap year


def _unclamped_power_mw(
    flow_m3s: float,
    *,
    eta_total: float,
    net_head_m: float,
    defaults: HydroPhysicalDefaults,
) -> float:
    """Unclamped hydraulic potential power (MW) without nameplate cap or availability."""
    if flow_m3s <= 0.0:
        return 0.0
    return (
        eta_total
        * defaults.water_density_kg_m3
        * defaults.gravity_m_s2
        * net_head_m
        * flow_m3s
    ) / defaults.watts_per_mw


def _power_mw(
    flow_m3s: float,
    *,
    eta_total: float,
    net_head_m: float,
    rated_capacity_mw: float,
    defaults: HydroPhysicalDefaults,
) -> float:
    return min(
        rated_capacity_mw,
        _unclamped_power_mw(
            flow_m3s,
            eta_total=eta_total,
            net_head_m=net_head_m,
            defaults=defaults,
        ),
    )


def _dispatch_ror_step(
    inflow_m3s: float,
    *,
    plant: HydroPlantSpec,
) -> tuple[float, float, float]:
    """Return ``(q_eco_actual, q_turb, q_spill)`` with exact volume conservation."""
    q_eco_actual = min(inflow_m3s, plant.ecological_residual_flow_m3s)
    q_above_eco = max(0.0, inflow_m3s - q_eco_actual)
    if q_above_eco < plant.min_turbine_flow_m3s:
        return q_eco_actual, 0.0, q_above_eco
    q_turb = min(q_above_eco, plant.design_flow_m3s)
    q_spill = q_above_eco - q_turb
    return q_eco_actual, q_turb, q_spill


def _dispatch_pondage_step(
    inflow_m3s: float,
    storage_prev_m3: float,
    dt_sec: float,
    *,
    plant: HydroPlantSpec,
) -> tuple[float, float, float, float, float]:
    """Return ``(v_eco, v_turb, v_spill, storage_next, residual_m3)``."""
    s_max = plant.pondage_active_storage_m3
    if s_max is None:
        raise HydroError("pondage dispatch requires pondage_active_storage_m3")
    v_in = inflow_m3s * dt_sec
    v_eco = min(storage_prev_m3 + v_in, plant.ecological_residual_flow_m3s * dt_sec)
    v_avail = storage_prev_m3 + v_in - v_eco
    v_min = plant.min_turbine_flow_m3s * dt_sec
    v_design = plant.design_flow_m3s * dt_sec
    if v_avail >= v_min:
        v_turb = min(v_avail, v_design)
    else:
        v_turb = 0.0
    v_rem = v_avail - v_turb
    storage_next = min(v_rem, s_max)
    v_spill = v_rem - storage_next
    residual = abs(storage_next - (storage_prev_m3 + v_in - v_turb - v_spill - v_eco))
    return v_eco, v_turb, v_spill, storage_next, residual


def _integrate_fdc_energy_gwh(
    plant: HydroPlantSpec,
    hydrology: HydrologySeriesInput,
    *,
    eta_total: float,
    net_head_m: float,
    avail_frac: float,
    defaults: HydroPhysicalDefaults,
) -> tuple[float, float]:
    """Exact kink-split analytical integration of run-of-river power across an FDC.

    Subdivides each linear exceedance segment ``[p0, p1]`` at every internal dispatch
    kink (ecological residual, minimum turbine threshold jump, design flow cap, and
    rated-capacity flow cap) so each sub-interval integrates its continuous linear
    piece to machine precision. Bypassed energy measures unclamped hydraulic potential
    of ``(Q_eco + Q_spill)`` with no nameplate cap or availability derate.
    """
    if plant.scheme_type != "run_of_river":
        raise HydroError(
            "fdc_quantiles_m3s is only admitted for run_of_river; "
            "pondage requires chronological monthly or daily inflow series"
        )
    if hydrology.fdc_quantiles_m3s is None:
        raise HydroError("fdc_quantiles_m3s missing for FDC series mode")
    pct = defaults.pct_scale
    sorted_pts = sorted(
        (int(k[1:]) / pct, q) for k, q in hydrology.fdc_quantiles_m3s.items()
    )
    # Clamp endpoints at p=0.0 and p=1.0 to the outermost exceedance quantiles.
    knots: list[tuple[float, float]] = [
        (0.0, sorted_pts[0][1]),
        *sorted_pts,
        (1.0, sorted_pts[-1][1]),
    ]
    power_per_m3s = (
        eta_total * defaults.water_density_kg_m3 * defaults.gravity_m_s2 * net_head_m
    ) / defaults.watts_per_mw
    q_for_rated_mw = plant.rated_capacity_mw / power_per_m3s
    q_kinks = (
        plant.ecological_residual_flow_m3s,
        plant.ecological_residual_flow_m3s + plant.min_turbine_flow_m3s,
        plant.ecological_residual_flow_m3s + plant.design_flow_m3s,
        plant.ecological_residual_flow_m3s + q_for_rated_mw,
    )
    half = 0.5  # arch01: midpoint rule is exact on each continuous linear sub-segment
    mean_net_mw = 0.0
    mean_bypass_mw = 0.0
    for (p0, q0), (p1, q1) in zip(knots, knots[1:], strict=False):
        dp_seg = p1 - p0
        if dp_seg <= 0.0:
            continue
        splits = [p0, p1]
        if q0 > q1:
            dq = q0 - q1
            for q_k in q_kinks:
                if q1 < q_k < q0:
                    splits.append(p0 + dp_seg * (q0 - q_k) / dq)
        splits = sorted(set(splits))
        for pa, pb in zip(splits, splits[1:], strict=False):
            dp = pb - pa
            p_mid = half * (pa + pb)
            q_mid = q0 + (q1 - q0) * (p_mid - p0) / dp_seg
            q_eco, q_turb, q_spill = _dispatch_ror_step(q_mid, plant=plant)
            p_net = _power_mw(
                q_turb,
                eta_total=eta_total,
                net_head_m=net_head_m,
                rated_capacity_mw=plant.rated_capacity_mw,
                defaults=defaults,
            )
            p_bypass = _unclamped_power_mw(
                q_eco + q_spill,
                eta_total=eta_total,
                net_head_m=net_head_m,
                defaults=defaults,
            )
            mean_net_mw += p_net * dp
            mean_bypass_mw += p_bypass * dp

    net_gwh = (
        mean_net_mw * defaults.hours_per_year * avail_frac
    ) / defaults.mwh_per_gwh
    bypass_gwh = (mean_bypass_mw * defaults.hours_per_year) / defaults.mwh_per_gwh
    return net_gwh, bypass_gwh


def _run_chronological(
    plant: HydroPlantSpec,
    hydrology: HydrologySeriesInput,
    *,
    eta_total: float,
    net_head_m: float,
    avail_frac: float,
    defaults: HydroPhysicalDefaults,
) -> tuple[tuple[HydroMonthlyResult, ...], float, float, float, float]:
    """Run monthly or daily chronological dispatch and return monthly rows & totals."""
    days_per_month = list(defaults.days_per_month)
    step_groups: list[tuple[int, list[tuple[float, float]]]] = []
    if hydrology.series_mode == "monthly_flow_m3s":
        if hydrology.monthly_inflow_m3s is None:
            raise HydroError("monthly_inflow_m3s missing")
        for idx, q in enumerate(hydrology.monthly_inflow_m3s):
            dt_hours = float(days_per_month[idx] * defaults.hours_per_day)
            step_groups.append((idx + 1, [(q, dt_hours)]))
    else:
        if hydrology.daily_inflow_m3s is None:
            raise HydroError("daily_inflow_m3s missing")
        daily = hydrology.daily_inflow_m3s
        if len(daily) == _DAYS_LEAP:
            days_per_month[1] += 1
        offset = 0
        dt_day = float(defaults.hours_per_day)
        for idx, n_days in enumerate(days_per_month):
            step_groups.append(
                (idx + 1, [(q, dt_day) for q in daily[offset : offset + n_days]])
            )
            offset += n_days

    storage_m3 = plant.initial_pondage_storage_m3
    monthly_rows: list[HydroMonthlyResult] = []
    total_net_gwh = 0.0
    total_spill_gwh = 0.0
    total_hours = 0.0
    max_residual = 0.0

    for month, steps in step_groups:
        m_v_in = 0.0
        m_v_eco = 0.0
        m_v_turb = 0.0
        m_v_spill = 0.0
        m_sec = 0.0
        m_net_gwh = 0.0
        m_spill_gwh = 0.0
        m_max_res = 0.0

        for q_in, dt_hours in steps:
            dt_sec = dt_hours * defaults.seconds_per_hour
            if plant.scheme_type == "run_of_river":
                q_eco, q_turb, q_spill = _dispatch_ror_step(q_in, plant=plant)
                v_in = q_in * dt_sec
                v_eco = q_eco * dt_sec
                v_turb = q_turb * dt_sec
                v_spill = q_spill * dt_sec
                residual = abs(v_in - (v_eco + v_turb + v_spill))
                storage_m3 = 0.0
            else:
                v_eco, v_turb, v_spill, storage_m3, residual = _dispatch_pondage_step(
                    q_in, storage_m3, dt_sec, plant=plant
                )
                q_eco = v_eco / dt_sec
                q_turb = v_turb / dt_sec
                q_spill = v_spill / dt_sec
                v_in = q_in * dt_sec

            if residual > defaults.mass_balance_tol_m3:
                raise HydroError(
                    f"month {month} mass-balance residual {residual} exceeds "
                    f"tolerance {defaults.mass_balance_tol_m3}"
                )

            p_mw = _power_mw(
                q_turb,
                eta_total=eta_total,
                net_head_m=net_head_m,
                rated_capacity_mw=plant.rated_capacity_mw,
                defaults=defaults,
            )
            p_bypass_mw = _unclamped_power_mw(
                q_eco + q_spill,
                eta_total=eta_total,
                net_head_m=net_head_m,
                defaults=defaults,
            )
            e_net = (p_mw * dt_hours * avail_frac) / defaults.mwh_per_gwh
            e_spill = (p_bypass_mw * dt_hours) / defaults.mwh_per_gwh

            m_v_in += v_in
            m_v_eco += v_eco
            m_v_turb += v_turb
            m_v_spill += v_spill
            m_sec += dt_sec
            m_net_gwh += e_net
            m_spill_gwh += e_spill
            m_max_res = max(m_max_res, residual)
            total_hours += dt_hours

        monthly_rows.append(
            HydroMonthlyResult(
                month=month,
                mean_inflow_m3s=m_v_in / m_sec,
                mean_turbined_flow_m3s=m_v_turb / m_sec,
                mean_eco_flow_m3s=m_v_eco / m_sec,
                mean_spill_flow_m3s=m_v_spill / m_sec,
                net_energy_gwh=m_net_gwh,
                eco_spill_energy_gwh=m_spill_gwh,
                end_storage_m3=storage_m3,
                mass_balance_residual_m3=m_max_res,
            )
        )
        total_net_gwh += m_net_gwh
        total_spill_gwh += m_spill_gwh
        max_residual = max(max_residual, m_max_res)

    return (
        tuple(monthly_rows),
        total_net_gwh,
        total_spill_gwh,
        max_residual,
        total_hours,
    )


def _verify_authenticated_gauge_bytes(
    source_locator: str, declared_sha256: str
) -> None:
    """Read regular non-symlink gauge file bytes and verify SHA-256 (#2679)."""
    gauge_path = resolve_gauge_source_path(source_locator)
    if is_placeholder_digest(declared_sha256):
        raise HydroError(
            "data_mode='authenticated_gauge' refuses placeholder hydrology_sha256"
        )
    raw = read_regular_file_bytes(
        gauge_path, label="authenticated_gauge source_locator"
    )
    if not raw:
        raise HydroError(
            f"authenticated_gauge source_locator file must not be empty: {gauge_path}"
        )
    actual_sha = hashlib.sha256(raw).hexdigest()
    if not hmac.compare_digest(actual_sha, declared_sha256):
        raise HydroError(
            f"authenticated_gauge hydrology_sha256 mismatch for {gauge_path}: "
            f"declared={declared_sha256}, actual={actual_sha}"
        )


def compute_hydro_assessment(
    plant: HydroPlantSpec,
    hydrology: HydrologySeriesInput,
    *,
    defaults: HydroPhysicalDefaults | None = None,
    allow_authenticated_gauge: bool = False,
) -> HydroAssessmentExport:
    """Compute a sealed mini-hydro energy & capacity-factor export."""
    defs = load_hydro_physical_defaults() if defaults is None else defaults
    if not isinstance(plant, HydroPlantSpec):
        raise HydroError("plant must be a HydroPlantSpec instance")
    if not isinstance(hydrology, HydrologySeriesInput):
        raise HydroError("hydrology must be a HydrologySeriesInput instance")
    if type(allow_authenticated_gauge) is not bool:
        raise HydroError("allow_authenticated_gauge must be a bool")
    if hydrology.data_mode == "authenticated_gauge":
        if not allow_authenticated_gauge:
            raise HydroError(
                "data_mode='authenticated_gauge' requires explicit "
                "allow_authenticated_gauge=True opt-in"
            )
        _verify_authenticated_gauge_bytes(
            hydrology.source_locator, hydrology.hydrology_sha256
        )

    pct = defs.pct_scale
    net_head_m = plant.gross_head_m * (1.0 - plant.penstock_head_loss_pct / pct)
    eta_total = (plant.turbine_efficiency_pct / pct) * (
        plant.generator_efficiency_pct / pct
    )
    avail_frac = plant.transformer_availability_pct / pct

    if hydrology.series_mode == "fdc_quantiles_m3s":
        monthly_rows: tuple[HydroMonthlyResult, ...] = ()
        net_p50_gwh, spill_gwh = _integrate_fdc_energy_gwh(
            plant,
            hydrology,
            eta_total=eta_total,
            net_head_m=net_head_m,
            avail_frac=avail_frac,
            defaults=defs,
        )
        max_residual = 0.0
        total_hours = float(defs.hours_per_year)
    else:
        (
            monthly_rows,
            net_p50_gwh,
            spill_gwh,
            max_residual,
            total_hours,
        ) = _run_chronological(
            plant,
            hydrology,
            eta_total=eta_total,
            net_head_m=net_head_m,
            avail_frac=avail_frac,
            defaults=defs,
        )

    p75_mult = (
        defs.p75_default_multiplier
        if hydrology.p75_multiplier is None
        else hydrology.p75_multiplier
    )
    p90_mult = (
        defs.p90_default_multiplier
        if hydrology.p90_multiplier is None
        else hydrology.p90_multiplier
    )
    net_p75_gwh = net_p50_gwh * p75_mult
    net_p90_gwh = net_p50_gwh * p90_mult

    max_annual_gwh = (plant.rated_capacity_mw * total_hours) / defs.mwh_per_gwh
    cf_p50_dec = net_p50_gwh / max_annual_gwh
    cf_p75_dec = net_p75_gwh / max_annual_gwh
    cf_p90_dec = net_p90_gwh / max_annual_gwh

    cfg_sha = hashlib.sha256(
        canonical_json_bytes(
            {
                "plant": plant.model_dump(mode="json"),
                "hydrology": hydrology.model_dump(mode="json"),
            }
        )
    ).hexdigest()

    # Active HOLD_UNION (#1110, v15.6.1) forbids bankable=True even on verified gauge bytes.
    bankable = False
    unsigned: dict[str, Any] = {
        "schema_id": HYDRO_EXPORT_SCHEMA_ID,
        "rated_capacity_mw": plant.rated_capacity_mw,
        "scheme_type": plant.scheme_type,
        "net_head_m": net_head_m,
        "pondage_active_storage_m3": plant.pondage_active_storage_m3,
        "initial_pondage_storage_m3": plant.initial_pondage_storage_m3,
        "monthly_results": [r.model_dump(mode="json") for r in monthly_rows],
        "net_aep_p50_gwh": net_p50_gwh,
        "net_aep_p75_gwh": net_p75_gwh,
        "net_aep_p90_gwh": net_p90_gwh,
        "capacity_factor_p50_pct": cf_p50_dec * pct,
        "capacity_factor_p75_pct": cf_p75_dec * pct,
        "capacity_factor_p90_pct": cf_p90_dec * pct,
        "capacity_factor_p50_decimal": cf_p50_dec,
        "capacity_factor_p75_decimal": cf_p75_dec,
        "capacity_factor_p90_decimal": cf_p90_dec,
        "annual_hours": int(total_hours),
        "ecological_flow_spill_gwh": spill_gwh,
        "penstock_loss_pct": plant.penstock_head_loss_pct,
        "transformer_availability_pct": plant.transformer_availability_pct,
        "max_mass_balance_residual_m3": max_residual,
        "data_mode": hydrology.data_mode,
        "source_locator": hydrology.source_locator,
        "hydrology_sha256": hydrology.hydrology_sha256,
        "config_sha256": cfg_sha,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "bankable": bankable,
        "release_authorized": False,
    }
    digest = compute_hydro_export_sha256(unsigned)
    return verify_hydro_assessment_export(
        HydroAssessmentExport(**unsigned, export_sha256=digest),
        defaults=defs,
        allow_authenticated_gauge=allow_authenticated_gauge,
    )


def verify_hydro_assessment_export(
    export_or_mapping: HydroAssessmentExport | Mapping[str, Any],
    *,
    defaults: HydroPhysicalDefaults | None = None,
    allow_authenticated_gauge: bool = False,
) -> HydroAssessmentExport:
    """Verify invariants, single-calendar CF/AEP parity, conservation and SHA-256."""
    defs = load_hydro_physical_defaults() if defaults is None else defaults
    if type(allow_authenticated_gauge) is not bool:
        raise HydroError("allow_authenticated_gauge must be a bool")
    if isinstance(export_or_mapping, HydroAssessmentExport):
        export = export_or_mapping
    elif isinstance(export_or_mapping, Mapping):
        try:
            export = HydroAssessmentExport.model_validate(dict(export_or_mapping))
        except ValidationError as exc:
            raise HydroError(f"invalid hydro assessment export: {exc}") from exc
    else:
        raise HydroError("expected HydroAssessmentExport or mapping")

    if export.hold_union != HOLD_UNION:
        raise HydroError(
            f"hold_union tampered: expected {HOLD_UNION!r}, got {export.hold_union!r}"
        )
    if export.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise HydroError("non_reliance_notice disagrees with F5_NON_RELIANCE_NOTICE")
    if export.release_authorized is not False:
        raise HydroError("release_authorized must be False")
    if export.bankable is not False:
        raise HydroError(
            "bankable disagrees with active HOLD_UNION: bankable must remain False"
        )
    if export.data_mode == "authenticated_gauge":
        if not allow_authenticated_gauge:
            raise HydroError(
                "authenticated_gauge export refused without "
                "allow_authenticated_gauge=True"
            )
        _verify_authenticated_gauge_bytes(
            export.source_locator, export.hydrology_sha256
        )

    tol = 1e-9  # arch01: float parity verification tolerance
    max_annual_gwh = (export.rated_capacity_mw * export.annual_hours) / defs.mwh_per_gwh
    for label, aep_gwh, cf_dec, cf_pct in (
        (
            "p50",
            export.net_aep_p50_gwh,
            export.capacity_factor_p50_decimal,
            export.capacity_factor_p50_pct,
        ),
        (
            "p75",
            export.net_aep_p75_gwh,
            export.capacity_factor_p75_decimal,
            export.capacity_factor_p75_pct,
        ),
        (
            "p90",
            export.net_aep_p90_gwh,
            export.capacity_factor_p90_decimal,
            export.capacity_factor_p90_pct,
        ),
    ):
        if not math.isclose(cf_dec, aep_gwh / max_annual_gwh, rel_tol=tol, abs_tol=tol):
            raise HydroError(
                f"capacity_factor_{label}_decimal ({cf_dec}) disagrees with AEP ({aep_gwh}) "
                f"under annual_hours={export.annual_hours}"
            )
        if not math.isclose(cf_pct, cf_dec * defs.pct_scale, rel_tol=tol, abs_tol=tol):
            raise HydroError(
                f"capacity_factor_{label}_pct ({cf_pct}) disagrees with decimal ({cf_dec})"
            )

    if export.monthly_results:
        sum_net = sum(r.net_energy_gwh for r in export.monthly_results)
        sum_spill = sum(r.eco_spill_energy_gwh for r in export.monthly_results)
        max_row_res = max(r.mass_balance_residual_m3 for r in export.monthly_results)
        if not math.isclose(sum_net, export.net_aep_p50_gwh, rel_tol=tol, abs_tol=tol):
            raise HydroError(
                f"monthly net_energy_gwh sum ({sum_net}) disagrees with P50 ({export.net_aep_p50_gwh})"
            )
        if not math.isclose(
            sum_spill, export.ecological_flow_spill_gwh, rel_tol=tol, abs_tol=tol
        ):
            raise HydroError(
                f"monthly eco_spill_energy_gwh sum ({sum_spill}) disagrees with export "
                f"({export.ecological_flow_spill_gwh})"
            )
        if not math.isclose(
            max_row_res, export.max_mass_balance_residual_m3, rel_tol=tol, abs_tol=tol
        ):
            raise HydroError(
                "max_mass_balance_residual_m3 disagrees with monthly_results max"
            )
        if export.scheme_type == "run_of_river":
            for row in export.monthly_results:
                if row.end_storage_m3 != 0.0:
                    raise HydroError(
                        f"run_of_river month {row.month} must have end_storage_m3 == 0.0"
                    )
                outflow = (
                    row.mean_turbined_flow_m3s
                    + row.mean_eco_flow_m3s
                    + row.mean_spill_flow_m3s
                )
                flow_tol = max(tol, tol * row.mean_inflow_m3s)
                if abs(row.mean_inflow_m3s - outflow) > flow_tol:
                    raise HydroError(
                        f"run_of_river month {row.month} flow conservation violated: "
                        f"inflow={row.mean_inflow_m3s} vs outflow={outflow}"
                    )
        else:
            days = list(defs.days_per_month)
            if export.annual_hours == defs.hours_per_year + defs.hours_per_day:
                days[1] += 1
            for idx, row in enumerate(export.monthly_results):
                prev_storage_m3 = (
                    export.initial_pondage_storage_m3
                    if idx == 0
                    else export.monthly_results[idx - 1].end_storage_m3
                )
                if (
                    export.pondage_active_storage_m3 is not None
                    and row.end_storage_m3
                    > export.pondage_active_storage_m3 + defs.mass_balance_tol_m3
                ):
                    raise HydroError(
                        f"pondage month {row.month} end_storage_m3 ({row.end_storage_m3}) "
                        f"exceeds pondage_active_storage_m3 ({export.pondage_active_storage_m3})"
                    )
                dt_sec = days[idx] * defs.hours_per_day * defs.seconds_per_hour
                dv_storage = row.end_storage_m3 - prev_storage_m3
                dv_flux = (
                    row.mean_inflow_m3s
                    - row.mean_turbined_flow_m3s
                    - row.mean_eco_flow_m3s
                    - row.mean_spill_flow_m3s
                ) * dt_sec
                scale = max(
                    abs(row.end_storage_m3),
                    abs(prev_storage_m3),
                    abs(row.mean_inflow_m3s * dt_sec),
                    1.0,
                )
                vol_tol = max(
                    defs.mass_balance_tol_m3,
                    1e-6 * scale,  # arch01: relative volume conservation tolerance
                )
                if abs(dv_storage - dv_flux) > vol_tol:
                    raise HydroError(
                        f"pondage month {row.month} telescoping volume conservation "
                        f"violated: dS={dv_storage} vs flux={dv_flux}"
                    )

    expected_sha = compute_hydro_export_sha256(export.model_dump(mode="json"))
    if not hmac.compare_digest(export.export_sha256, expected_sha):
        raise HydroError("export_sha256 mismatch")
    return export


__all__ = ["compute_hydro_assessment", "verify_hydro_assessment_export"]
