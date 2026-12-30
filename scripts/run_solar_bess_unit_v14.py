#!/usr/bin/env python3
"""Hydra CLI: a scenario's solar + BESS unit (array, land, PV yield, hourly dispatch).

Reads the scenario named by ``scenario=<path>`` and the unit file that it names, and prints
one JSON object (CLI-01, CLI-03). The unit file is ``solar_storage_unit.unit_config``, or the
``unit_config`` of the scenario's ``solar_storage_sizing`` block. A scenario with neither
prints ``"status": "not_applicable"`` with the reason (#2698). The result holds:

* the module, string and table design, row pitch and ground coverage ratio, the land
  the unit needs, and whether it fits the lot that the unit file names
  (:mod:`analytics.gis.pv_array_layout`);
* the PV yield from the repository's producer
  (:func:`solar_resource.pv_producer.compute_solar_aep`) and its hourly series, checked
  to sum to the producer's annual energy, then derated hour by hour for the turbine's
  shadow on the laid-out tables when ``pv_yield.turbine_shading_modelled`` is true
  (:mod:`solar_resource.pv_array_turbine_shading`, input B33);
* the hourly dispatch of the battery over the TMY year, its annual energy and revenue
  by rate, the degradation path, and the engine fields that represent the unit
  (:mod:`solar_resource.pv_bess_dispatch`).

Usage::

    .venv/bin/python scripts/run_solar_bess_unit_v14.py scenario=scenarios/<file>.yaml
    .venv/bin/python scripts/run_solar_bess_unit_v14.py scenario=scenarios/<file>.yaml \\
        output.hourly_csv=<path>.csv output.layout_geojson=<path>.geojson
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

import hydra
from omegaconf import DictConfig, OmegaConf

from analytics.gis.pv_array_layout import (
    ArrayConfig,
    BessFootprintConfig,
    LandConfig,
    ModuleSpec,
    ShadingRuleConfig,
    SiteFitConfig,
    StringDesignConfig,
    as_dict,
    compact_land_area,
    design_string,
    equipment_area,
    fit_site,
    layout_feature_collection,
    row_pitch,
    site_geometry,
    size_array,
)
from analytics.gis.shadow_flicker import CoastalSetbackConfig, LocalFrame
from analytics.loader.unique_keys import load_unique_yaml
from solar_resource.pv_array_turbine_shading import shading_source_from_unit
from solar_resource.pv_bess_dispatch import (
    BessConfig,
    DispatchConfig,
    DispatchSeries,
    TariffConfig,
    WindBlock,
    degradation_path,
    dispatch,
    engine_representation,
    hourly_pv,
    summarise,
    with_array,
)
from solar_resource.pv_bess_sizing import apply_unit_overrides
from solar_resource.pv_producer import compute_solar_aep

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_NAME = "scripts/run_solar_bess_unit_v14.py"
#: The scenario block that names the unit file, and the one that may name it instead.
UNIT_BLOCK, SIZING_BLOCK = "solar_storage_unit", "solar_storage_sizing"
UNIT_BLOCK_KEYS = frozenset({"unit_config", "unit_overrides"})

#: Relative agreement required between the hourly series and the producer's annual energy.
PARITY_TOLERANCE = 1e-9


def _repo_path(rel: str) -> Path:
    """Resolve a config path against the repository root."""
    p = Path(rel)
    return p if p.is_absolute() else REPO_ROOT / p


def _load_yaml(rel: str) -> Dict[str, Any]:
    """Read a YAML mapping from the repository."""
    data = load_unique_yaml(_repo_path(rel).read_text(encoding="utf-8"), rel)
    if not isinstance(data, dict):
        raise TypeError(f"{rel} is not a YAML mapping")
    return data


def wind_block(scenario: Mapping[str, Any]) -> WindBlock:
    """The scenario's wind technology (kept unchanged by this unit).

    A scenario without one (a separate solar + BESS project) has a zero wind block,
    so the generation tariff is the unit's own other-period rate.
    """
    techs = scenario["generation"]["technologies"]
    if "wind" not in techs:
        return WindBlock(capacity_mw=0.0, capacity_factor=0.0, degradation_pct=0.0)
    wind = techs["wind"]
    return WindBlock(
        capacity_mw=float(wind["capacity_mw"]),
        capacity_factor=float(wind["capacity_factor"]),
        degradation_pct=float(wind["degradation_pct"]),
    )


def scenario_unit(scenario: Mapping[str, Any]) -> Optional[tuple[str, Dict[str, Any]]]:
    """The scenario's unit file and the unit it describes, or ``None`` if it names none.

    Raises:
        ValueError: The block is malformed, names no unit file, or overrides a path that
            the unit file does not have.
    """
    block = scenario.get(UNIT_BLOCK)
    name = UNIT_BLOCK
    if block is None:
        block, name = scenario.get(SIZING_BLOCK), SIZING_BLOCK
        if block is None:
            return None
    elif isinstance(block, Mapping) and set(block) - UNIT_BLOCK_KEYS:
        raise ValueError(f"{name} accepts only {sorted(UNIT_BLOCK_KEYS)}")
    if not isinstance(block, Mapping) or not block.get("unit_config"):
        raise ValueError(f"{name}.unit_config must name the unit file")
    label = str(block["unit_config"])
    return label, apply_unit_overrides(
        _load_yaml(label), block.get("unit_overrides") or {}
    )


def _site_label(scenario: Mapping[str, Any]) -> str:
    """The project's name, as the scenario states it."""
    name = (scenario.get("project") or {}).get("name")
    if not name:
        raise ValueError("the scenario must state project.name")
    return str(name)


def _survey_caveat(lot: Mapping[str, Any], lot_file: str) -> Dict[str, Any]:
    """Whether the lot is a placeholder, as the lot file states, and what follows from it."""
    placeholder = any(
        bool((f.get("properties") or {}).get("placeholder")) for f in lot["features"]
    )
    surveyed = any(
        bool((f.get("properties") or {}).get("surveyed")) for f in lot["features"]
    )
    if surveyed and not placeholder:
        text = (
            f"The land fit depends on the lot in {lot_file}, stated there as surveyed."
        )
    else:
        text = (
            f"The land fit depends on the lot in {lot_file}, which is not stated there as "
            "surveyed. Do not use it as a layout design."
        )
    return {"placeholder_site": placeholder or not surveyed, "caveat": text}


def _write_hourly_csv(
    path: Path,
    timestamps: Any,
    series: DispatchSeries,
    window_names: list[str],
    note: str,
) -> None:
    """Year-1 hourly dispatch as CSV (MW over one-hour steps, i.e. MWh per hour)."""
    names = {-1: "", **dict(enumerate(window_names))}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        fh.write(f"# {note}\n")
        fh.write(
            "time_utc,pv_mw,charge_mw,pv_export_mw,discharge_mw,curtailed_mw,soc_mwh,window\n"
        )
        for i, t in enumerate(timestamps):
            k = int(series.window[i])
            label = names.get(k, str(k))
            row = [
                t.strftime("%Y-%m-%dT%H"),
                *(
                    f"{float(arr[i]):.4f}".rstrip("0").rstrip(".")
                    for arr in (
                        series.pv_mw,
                        series.charge_mw,
                        series.pv_export_mw,
                        series.discharge_mw,
                        series.curtailed_mw,
                        series.soc_end_mwh,
                    )
                ),
                label,
            ]
            fh.write(",".join(row) + "\n")


def run(
    cfg: Mapping[str, Any],
    scenario: Mapping[str, Any],
    *,
    config_label: str,
    output: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Run the unit and return the JSON-ready result.

    Args:
        cfg: The unit: its design, site files, yield, dispatch and tariff inputs.
        scenario: The scenario of the unit; its wind technology shares the connection.
        config_label: The unit file's path, for the result and the written files.
        output: Optional ``hourly_csv`` and ``layout_geojson`` paths to write.

    Raises:
        RuntimeError: If the hourly PV series does not sum to the producer's energy.
    """
    module = ModuleSpec.from_mapping(cfg["module"])
    strings = design_string(
        module, StringDesignConfig.from_mapping(cfg["string_design"])
    )
    array = ArrayConfig.from_mapping(cfg["array"])
    sizing = size_array(module, strings, array)
    land = LandConfig.from_mapping(cfg["land"])
    bess = BessConfig.from_mapping(cfg["bess"])
    equipment = equipment_area(
        bess_power_mw=bess.power_mw,
        bess_energy_mwh=bess.energy_mwh,
        bess=BessFootprintConfig.from_mapping(cfg["bess_footprint"]),
        land=land,
    )

    # Site: the frame, lot, turbine and coastal setback of the unit's siting files.
    fit_cfg = SiteFitConfig.from_mapping(cfg["site_fit"])
    wind_siting = _load_yaml(fit_cfg.wind_siting_config)
    frame = LocalFrame(
        float(wind_siting["site"]["reference_lat_deg"]),
        float(wind_siting["site"]["reference_lon_deg"]),
    )
    lot = json.loads(_repo_path(fit_cfg.site_geojson).read_text())
    coastal = CoastalSetbackConfig.from_mapping(wind_siting["coastal_setback"])
    site = site_geometry(
        lot,
        json.loads(_repo_path(fit_cfg.coastline_geojson).read_text()),
        frame,
    )
    ce = sum(p[0] for p in site.lot_ring) / len(site.lot_ring)
    cn = sum(p[1] for p in site.lot_ring) / len(site.lot_ring)
    lot_lon, lot_lat = frame.to_lon_lat(ce, cn)

    pitch = row_pitch(
        lat_deg=lot_lat,
        lon_deg=lot_lon,
        sizing=sizing,
        array=array,
        rule=ShadingRuleConfig.from_mapping(cfg["shading_rule"]),
    )
    area = compact_land_area(
        sizing=sizing, pitch=pitch, array=array, land=land, equipment=equipment
    )
    layout = fit_site(
        site,
        coastal=coastal,
        cfg=fit_cfg,
        sizing=sizing,
        pitch=pitch,
        array=array,
        land=land,
        equipment=equipment,
        required_fenced_area_m2=area.fenced_area_m2,
    )

    # PV yield: the producer, then its hourly series pinned to it.
    pv_cfg = cfg["pv_yield"]
    solar = with_array(
        pv_cfg["resource_solar"],
        dc_capacity_mw=sizing.dc_capacity_mw,
        dc_ac_ratio=sizing.dc_ac_ratio,
        tilt_deg=array.tilt_deg,
        azimuth_deg=array.azimuth_deg,
        gamma_pdc_per_c=module.temp_coeff_pmax_pct_per_c / 100.0,
    )
    aep = compute_solar_aep(solar)
    unshaded = hourly_pv(solar)
    gap = (
        abs(unshaded.annual_mwh / 1000.0 - aep.annual_energy_gwh)
        / aep.annual_energy_gwh
    )
    if gap > PARITY_TOLERANCE:
        raise RuntimeError(
            f"hourly PV sums to {unshaded.annual_mwh} MWh, "
            f"producer {aep.annual_energy_gwh} GWh"
        )
    # The turbine's shadow on the laid-out tables (input B33), hour by hour, before the
    # battery sees the PV.
    shade = shading_source_from_unit(
        pv_cfg,
        turbine=wind_siting["turbine"],
        turbine_en=site.turbine,
        read_text=lambda rel: _repo_path(rel).read_text(),
    )
    shading_report: Dict[str, Any] | None = None
    pv = unshaded
    if shade is not None:
        if len(layout.tables) < sizing.tables:
            raise ValueError(
                f"the lot takes {len(layout.tables)} tables, the array needs "
                f"{sizing.tables}: the turbine shadow needs every table placed"
            )
        pv = hourly_pv(
            solar, poa_retention=shade.retention(layout.tables, sizing.tables, solar)
        )
        shading_report = shade.report(layout.tables, sizing.tables, solar)
        shading_report["ac_energy_loss"] = 1.0 - pv.annual_mwh / unshaded.annual_mwh
    years = int(pv_cfg["degradation_years"])
    factors = [module.warranted_power_fraction(y) for y in range(1, years + 1)]

    # Dispatch.
    dcfg = DispatchConfig.from_mapping(cfg["dispatch"])
    tariff = TariffConfig.from_mapping(cfg["tariff"])
    year1 = dispatch(pv.ac_mw * factors[0], pv.timestamps_utc, bess, dcfg)
    summary = summarise(year1, bess, dcfg, tariff, year=1, pv_factor=factors[0])
    other_policy = "evening_need" if dcfg.charge_policy == "fill" else "fill"
    alt_cfg = DispatchConfig(
        timezone=dcfg.timezone,
        windows=dcfg.windows,
        export_limit_mw=dcfg.export_limit_mw,
        charge_policy=other_policy,
        cyclic_soc_tolerance_mwh=dcfg.cyclic_soc_tolerance_mwh,
        cyclic_soc_max_iterations=dcfg.cyclic_soc_max_iterations,
    )
    alt = summarise(
        dispatch(pv.ac_mw * factors[0], pv.timestamps_utc, bess, alt_cfg),
        bess,
        alt_cfg,
        tariff,
        year=1,
        pv_factor=factors[0],
    )
    path = degradation_path(pv, factors, bess, dcfg, tariff)

    # Engine representation against the scenario's (unchanged) wind block.
    engine = engine_representation(
        path,
        wind=wind_block(scenario),
        capacity_mw=array.ac_capacity_mw,
        bess=bess,
        tariff=tariff,
    )

    out_cfg = output or {}
    site_label = _site_label(scenario)
    generated = f"Generated by {SCRIPT_NAME} from {config_label}."
    if out_cfg.get("hourly_csv"):
        _write_hourly_csv(
            _repo_path(str(out_cfg["hourly_csv"])),
            pv.timestamps_utc,
            year1,
            [w.name for w in dcfg.windows],
            f"Solar + BESS unit of {site_label}, year 1 (PV at the warranted year-1 "
            "factor), hourly over the typical year in the unit file. Hour-start UTC labels; "
            f"the dispatch windows are in {dcfg.timezone}. MW over one hour = MWh. "
            f"{generated}",
        )
    layout_doc = layout_feature_collection(
        layout,
        frame,
        required=sizing.tables,
        decimals=fit_cfg.geojson_decimals,
        note=(
            f"Indicative packing of the PV tables and BESS group of {site_label} on the "
            f"lot in {fit_cfg.site_geojson}. {generated} Not a layout design."
        ),
    )
    if out_cfg.get("layout_geojson"):
        target = _repo_path(str(out_cfg["layout_geojson"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(layout_doc, indent=1) + "\n")

    fit = as_dict(layout.fit)
    return {
        "model_version": (REPO_ROOT / "VERSION").read_text().strip(),
        "config": config_label,
        "project": site_label,
        **_survey_caveat(lot, fit_cfg.site_geojson),
        "module": {
            "name": module.name,
            "pmax_w": module.pmax_w,
            "area_m2": module.area_m2,
            "warranted_power_fraction": {str(y): f for y, f in enumerate(factors, 1)},
        },
        "strings": as_dict(strings),
        "array": as_dict(sizing),
        "row_pitch": as_dict(pitch),
        "lot_centroid": {"lat_deg": lot_lat, "lon_deg": lot_lon},
        "equipment": as_dict(equipment),
        "land": as_dict(area),
        "site_fit": fit,
        "pv_yield": {
            "producer_annual_energy_gwh": aep.annual_energy_gwh,
            "producer_capacity_factor_dc": aep.capacity_factor,
            "capacity_factor_ac": aep.annual_energy_gwh
            * 1000.0
            / (array.ac_capacity_mw * 8760.0),
            "specific_yield_kwh_per_kwp": aep.specific_yield_kwh_per_kwp,
            "poa_kwh_m2": aep.poa_kwh_m2,
            "ghi_kwh_m2": aep.ghi_kwh_m2,
            "hourly_sum_gwh": unshaded.annual_mwh / 1000.0,
            "hourly_parity_relative_gap": gap,
            "loss_factor": pv.loss_factor,
            "dc_clipped_mwh": float(pv.dc_clipped_mw.sum()),
            "peak_ac_mw": float(pv.ac_mw.max()),
            "shaded_annual_energy_gwh": pv.annual_mwh / 1000.0,
            "year1_energy_gwh": aep.annual_energy_gwh
            * (pv.annual_mwh / unshaded.annual_mwh)
            * factors[0],
            "bifacial_modelled": bool(pv_cfg["bifacial_modelled"]),
            "turbine_shading_modelled": shade is not None,
            "turbine_shading": shading_report,
        },
        "dispatch": {
            "policy": dcfg.charge_policy,
            "initial_soc_mwh": year1.initial_soc_mwh,
            "cyclic_iterations": year1.iterations,
            "year1": as_dict(summary),
            "alternative_policy": {"policy": other_policy, "year1": as_dict(alt)},
        },
        "degradation_path": [
            {
                "year": a.year,
                "pv_factor": a.pv_factor,
                "pv_mwh": a.pv_mwh,
                "unit_export_mwh": a.unit_export_mwh,
                "priority_export_mwh": a.export_mwh_by_rate["priority"],
                "revenue_lkr": a.revenue_lkr,
            }
            for a in path
        ],
        "engine": as_dict(engine),
        "layout_features": len(layout_doc["features"]),
    }


def run_for_scenario(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Run the unit of the scenario that ``raw`` names, or say why there is none.

    Raises:
        ValueError: No scenario is named, or its unit block is malformed.
    """
    label = raw.get("scenario")
    if not label:
        raise ValueError("scenario=<path> is required")
    scenario = _load_yaml(str(label))
    unit = scenario_unit(scenario)
    if unit is None:
        return {
            "scenario": str(label),
            "status": "not_applicable",
            "reason": f"the scenario declares no {UNIT_BLOCK} or {SIZING_BLOCK} block",
        }
    config_label, cfg = unit
    cfg = apply_unit_overrides(cfg, raw.get("unit_overrides") or {})
    result = run(cfg, scenario, config_label=config_label, output=raw.get("output"))
    return {"scenario": str(label), "status": "completed", **result}


@hydra.main(version_base="1.3", config_path="../conf", config_name="solar_bess_unit")
def main(cfg: DictConfig) -> None:
    """Run the scenario's unit and print one JSON object.

    Args:
        cfg: Hydra-composed config.

    Raises:
        TypeError: If the config does not resolve to a mapping.
    """
    logging.disable(logging.INFO)
    raw: Any = OmegaConf.to_container(cfg, resolve=True)
    if not isinstance(raw, dict):
        raise TypeError("expected the Hydra config to resolve to a mapping")
    container = {str(k): v for k, v in raw.items()}
    print(json.dumps(run_for_scenario(container), sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
