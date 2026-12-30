#!/usr/bin/env python3
"""Hydra CLI: a scenario's capex blend and solar resource.

Reads the scenario named by ``scenario=<path>`` and the inputs file that its
``capex_solar_resource`` block names (``inputs_config``), and prints one JSON object (CLI-01,
CLI-03). A scenario without the block prints ``"status": "not_applicable"`` with the reason
(#2698). The inputs file holds one or both of these parts, and ``parts`` can select one:

* ``capex``: the wind single-turbine and BESS all-in capex (low, mode, high) from
  :func:`solar_resource.site_inputs.wind_all_in` and
  :func:`solar_resource.site_inputs.bess_all_in`, and the four pricing build-up lines. A
  blend that names private anchors reads them from ``private_anchors_path`` (a file OUTSIDE
  the repository, refused otherwise); only blended results are printed or written.
* ``solar``: the resource and yield at the PV centroid from
  :func:`solar_resource.site_inputs.solar_resource_summary`, the same chain at the TMY's own
  point checked against :func:`solar_resource.pv_producer.compute_solar_aep`, and the
  cross-check table (PVGIS, Global Solar Atlas, NASA POWER) frozen in the inputs file.

Usage::

    .venv/bin/python scripts/run_capex_solar_resource_v14.py scenario=scenarios/<file>.yaml \\
        private_anchors_path=/outside/the/repo/private_anchors.yaml \\
        output.capex_summary_json=<path>.json output.solar_summary_json=<path>.json \\
        output.solar_monthly_csv=<path>.csv
    .venv/bin/python scripts/run_capex_solar_resource_v14.py scenario=scenarios/<file>.yaml \\
        parts=[solar]
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import hydra
import yaml
from omegaconf import DictConfig, OmegaConf

from analytics.loader.unique_keys import load_unique_yaml
from solar_resource.pv_producer import (
    SolarResourceConfig,
    _load_tmy,
    compute_solar_aep,
)
from solar_resource.site_inputs import (
    CASES,
    bess_all_in,
    parse_levy_postures,
    pricing_build_up,
    solar_resource_summary,
    wind_all_in,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
#: The scenario block that names the inputs file.
INPUTS_BLOCK = "capex_solar_resource"
PARTS = ("capex", "solar")
#: Schema families: the inputs' and the private file's ``schema_version`` is the family, or
#: ``<site>_<family>``. The site is the file's to name, never this script's.
INPUTS_SCHEMA = "capex_solar_resource_v1"
ANCHORS_SCHEMA = "private_anchors_v1"
#: Suffix of the balance-of-plant anchor that shares a wind anchor's private block.
BOP_SUFFIX = "-BOP"

#: The stepped chain must reproduce the producer's annual energy to this relative tolerance.
PRODUCER_PARITY = 1e-9

#: Days per year for converting NASA POWER's kWh/m2/day.
DAYS_PER_YEAR = (
    365.0  # arch01: calendar days per standard year for kWh/m2/day unit conversion
)


def _repo_path(rel: str) -> Path:
    """Resolve a config path against the repository root."""
    p = Path(rel)
    return p if p.is_absolute() else REPO_ROOT / p


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance on the mean Earth sphere (6,371,008.8 m)."""
    r = 6371008.8  # arch01: the Earth's mean radius in metres, a physical constant
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


def _check_schema(value: Any, family: str, where: str) -> None:
    """Refuse a ``schema_version`` that is neither ``family`` nor ``<site>_<family>``."""
    if not isinstance(value, str) or not re.fullmatch(rf"(\w+_)?{family}", value):
        raise ValueError(
            f"{where}: schema_version must be {family} or <site>_{family}; got {value!r}"
        )


def _private_names(anchors: Mapping[str, Any]) -> List[str]:
    return [n for n, a in anchors.items() if a.get("kind") == "private"]


def _unstated_dc_shares(anchors: Mapping[str, Any]) -> List[str]:
    """The equipment anchors whose DC-block share the inputs file does not state."""
    return [name for name, a in anchors.items() if "dc_block_share" not in a]


def needs_private_anchors(cfg: Mapping[str, Any]) -> bool:
    """True when the inputs file leaves out an anchor's value or its DC-block share."""
    wind, bess = cfg.get("wind"), cfg.get("bess")
    return bool(
        (wind and _private_names(wind["turbine_supply"]["anchors"]))
        or (wind and _private_names(wind["bop"]["anchors"]))
        or (bess and _private_names(bess["equipment"]["anchors"]))
        or (bess and _unstated_dc_shares(bess["equipment"]["anchors"]))
    )


def private_anchor_values(
    raw: Mapping[str, Any], cfg: Mapping[str, Any]
) -> Dict[str, Dict[str, float]]:
    """Normalise the private file's raw figures to the blend's units.

    The inputs file says which anchors are private; the private file holds one block for each.
    A wind anchor and its balance-of-plant anchor (``<name>-BOP``) share a block. A BESS
    equipment anchor, public ones included, has a block with its DC-block share unless the
    inputs file states ``dc_block_share`` beside it.

    Args:
        raw: The private file's content.
        cfg: The inputs file's content.

    Returns:
        ``values`` (USD/kW or USD/kWh contracted by anchor name) and ``dc_share`` (the DC
        block's share of equipment by anchor name).

    Raises:
        ValueError: If the private file has another schema or lacks an anchor.
    """
    _check_schema(raw.get("schema_version"), ANCHORS_SCHEMA, "private anchors")

    def block(name: str) -> Mapping[str, Any]:
        found = raw["anchors"].get(name)
        if not isinstance(found, Mapping):
            raise ValueError(f"private anchors: no block for {name}")
        return found

    values: Dict[str, float] = {}
    dc_share: Dict[str, float] = {}
    wind, bess = cfg.get("wind"), cfg.get("bess")
    if wind:
        for name in _private_names(wind["turbine_supply"]["anchors"]):
            a = block(name)
            kw = float(a["turbine_units"]) * float(a["unit_rating_kw"])
            values[name] = (
                float(a["turbine_equipment"]) * float(a["unit_multiplier_usd"]) / kw
            )
        for name in _private_names(wind["bop"]["anchors"]):
            a = block(name.removesuffix(BOP_SUFFIX))
            kw = float(a["turbine_units"]) * float(a["unit_rating_kw"])
            values[name] = (
                (float(a["wind_plant_total"]) - float(a["turbine_equipment"]))
                * float(a["unit_multiplier_usd"])
                / kw
            )
    if bess:
        equipment = bess["equipment"]["anchors"]
        for name in _private_names(equipment):
            a = block(name)
            values[name] = float(a["total_usd"]) / float(a["contracted_kwh"])
        for name in _unstated_dc_shares(equipment):
            a = block(name)
            dc_share[name] = float(a["dc_block_usd"]) / float(a["total_usd"])
    return {"values": values, "dc_share": dc_share}


def run_capex(cfg: Mapping[str, Any], private_path: Optional[str]) -> Dict[str, Any]:
    """The blended capex of the technologies the inputs file holds (no private figure)."""
    wind_cfg, bess_cfg = cfg.get("wind"), cfg.get("bess")
    if not wind_cfg and not bess_cfg:
        raise ValueError("the capex blend needs a wind or a bess block")
    priv: Dict[str, Dict[str, float]] = {"values": {}, "dc_share": {}}
    if needs_private_anchors(cfg):
        if not private_path:
            raise ValueError(
                "private_anchors_path is required for the capex blend: the inputs file "
                "leaves out an anchor's value or its DC-block share"
            )
        path = Path(private_path).resolve()
        if REPO_ROOT.resolve() in path.parents:
            raise ValueError("private_anchors_path must be outside the repository")
        priv = private_anchor_values(
            yaml.safe_load(path.read_text(encoding="utf-8")), cfg
        )
    postures = parse_levy_postures(cfg["levy_postures"])
    fx = float(cfg["fx"]["cny_per_usd"])
    out: Dict[str, Any] = {
        "disclosure_note": " ".join(str(cfg["disclosure_note"]).split()),
        "fx_cny_per_usd": fx,
        "levy_posture_by_case": {},
        "private_anchor_count": len(priv["values"]) + len(priv["dc_share"]),
    }
    if wind_cfg:
        out["wind_usd_per_kw"] = wind_all_in(wind_cfg, postures, fx, priv["values"])
        out["levy_posture_by_case"]["wind"] = dict(wind_cfg["levy_posture"])
    if bess_cfg:
        bess = bess_all_in(bess_cfg, postures, fx, priv["values"], priv["dc_share"])
        land = float(bess_cfg["land_and_auxiliaries_share"])
        out["bess_usd_per_kwh_contracted"] = bess
        out["pricing_build_up_mode"] = pricing_build_up(bess["mode"], land)
        out["levy_posture_by_case"]["bess"] = dict(bess_cfg["levy_posture"])
    return out


#: Keys that would be a second copy of the turbine point in ``solar_resource.site``.
TURBINE_POINT_COPIES = ("turbine_latitude", "turbine_longitude")


def siting_turbine_point(site: Mapping[str, Any]) -> tuple[float, float]:
    """The turbine's ``(latitude, longitude)``, read from the siting config (#1578 L-16).

    ``solar_resource.site.turbine_siting_config`` names the siting config, and the point is
    where that config places the turbine (:func:`analytics.gis.shadow_flicker.placed_turbine_lat_lon`).
    A copy beside the reference is refused, because an earlier one went stale when the
    turbine moved.

    Raises:
        ValueError: If the site block repeats the turbine point, or names no siting config.
    """
    from analytics.gis.shadow_flicker import placed_turbine_lat_lon

    copies = [k for k in TURBINE_POINT_COPIES if k in site]
    if copies:
        raise ValueError(
            f"solar_resource.site must not repeat the turbine point ({', '.join(copies)}); "
            "it is read from turbine_siting_config"
        )
    rel = site.get("turbine_siting_config")
    if not rel:
        raise ValueError("solar_resource.site.turbine_siting_config is required")
    siting = yaml.safe_load(_repo_path(str(rel)).read_text(encoding="utf-8"))
    coast = json.loads(
        _repo_path(str(siting["site"]["coastline_geojson"])).read_text(encoding="utf-8")
    )
    return placed_turbine_lat_lon(siting["site"], siting["coastal_setback"], coast)


#: The published resource estimates that the solar part compares its own result with.
CROSS_CHECKS = ("pvgis", "global_solar_atlas", "nasa_power")


def _require_cross_checks(sr: Mapping[str, Any]) -> None:
    """Refuse an inputs file that leaves out one of the three cross-checks."""
    held = sr.get("cross_checks") or {}
    absent = [name for name in CROSS_CHECKS if not held.get(name)]
    if absent:
        raise ValueError(
            f"solar_resource.cross_checks needs {', '.join(absent)}: the solar part "
            "compares its result with all three published estimates"
        )


def _tmy_database(sr: Mapping[str, Any]) -> tuple[str, str]:
    """The TMY's database in short and in full.

    ``solar_resource.site.tmy_database`` states it. Without that key the TMY is the one that
    the PVGIS cross-check describes.
    """
    stated = sr["site"].get("tmy_database")
    if stated:
        return str(stated), str(stated)
    pvgis = sr["cross_checks"]["pvgis"]
    release = str(pvgis["source"]).removeprefix("PVGIS-API-")
    return (
        str(pvgis["database"]),
        f"{pvgis['database']} ({pvgis['years']}), per the PVGIS {release} TMY API metadata",
    )


def _cross_check_names(cfg: Mapping[str, Any]) -> Dict[str, str]:
    """What each cross-check is, from the figures the inputs file states."""
    cc = cfg["solar_resource"]["cross_checks"]
    pvgis, gsa, nasa = cc["pvgis"], cc["global_solar_atlas"], cc["nasa_power"]
    title = str(((cfg.get("sources") or {}).get(gsa["source"]) or {}).get("title", ""))
    model = re.search(r"Solargis model ([\d.]+)", title)
    return {
        "pvgis": (
            f"PVGIS {str(pvgis['source']).removeprefix('PVGIS-API-')} PVcalc, "
            f"{pvgis['database']} {pvgis['years']}, {float(pvgis['tilt_deg']):g} deg, "
            f"{float(pvgis['system_loss_pct']):g}% loss"
        ),
        "gsa": (
            f"Global Solar Atlas{f' (Solargis {model.group(1)})' if model else ''}, "
            f"optimum tilt {float(gsa['opta_deg']):g} deg, GSA losses"
        ),
        "nasa": "NASA POWER SYN1DEG climatology "
        + str(nasa["period"]).removesuffix(" climatology"),
    }


def _nasa_annual_means(nasa: Mapping[str, Any]) -> tuple[str, List[float]]:
    """The period and the values of ``annual_<first>_<last>_kwh_m2_day``."""
    for key, values in nasa.items():
        match = re.fullmatch(r"annual_(\d{4})_(\d{4})_kwh_m2_day", str(key))
        if match:
            return f"{match.group(1)}-{match.group(2)}", [float(v) for v in values]
    raise ValueError(
        "cross_checks.nasa_power needs annual_<first>_<last>_kwh_m2_day values"
    )


def run_solar(cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """The solar resource summary and the cross-check table."""
    sr = cfg["solar_resource"]
    _require_cross_checks(sr)
    unit = yaml.safe_load(_repo_path(sr["unit_config"]).read_text(encoding="utf-8"))
    rs = unit["pv_yield"]["resource_solar"]
    array = unit["array"]
    gamma = float(unit["module"]["temp_coeff_pmax_pct_per_c"]) / 100.0
    tmy = _load_tmy(str(rs["tmy_path"]))
    common: Dict[str, Any] = dict(
        altitude_m=float(rs["altitude_m"]),
        timezone=str(rs["timezone"]),
        tilt_deg=float(array["tilt_deg"]),
        azimuth_deg=float(array["azimuth_deg"]),
        dc_mwp=float(sr["dc_mwp"]),
        ac_mw=float(sr["ac_mw"]),
        inverter_eff_nom=float(sr["inverter_eff_nom"]),
        gamma_pdc_per_c=gamma,
        system_loss_pct=float(rs["system_loss_pct"]),
        albedo=float(sr["albedo"]),
    )
    site = sr["site"]
    turbine = siting_turbine_point(site)
    at_centroid = solar_resource_summary(
        tmy,
        latitude=float(site["latitude"]),
        longitude=float(site["longitude"]),
        **common,
    )
    at_tmy = solar_resource_summary(
        tmy, latitude=float(rs["latitude"]), longitude=float(rs["longitude"]), **common
    )
    producer = compute_solar_aep(
        SolarResourceConfig(
            latitude=float(rs["latitude"]),
            longitude=float(rs["longitude"]),
            annual_ghi_kwh_m2=float(rs["annual_ghi_kwh_m2"]),
            dc_capacity_mw=float(sr["dc_mwp"]),
            timezone=str(rs["timezone"]),
            altitude_m=float(rs["altitude_m"]),
            tilt_deg=float(array["tilt_deg"]),
            azimuth_deg=float(array["azimuth_deg"]),
            dc_ac_ratio=float(sr["dc_mwp"]) / float(sr["ac_mw"]),
            gamma_pdc_per_c=gamma,
            system_loss_pct=float(rs["system_loss_pct"]),
            inverter_eff_nom=float(sr["inverter_eff_nom"]),
            tmy_path=str(rs["tmy_path"]),
        )
    )
    stepped_gwh = at_tmy["annual"]["net_ac_mwh"] / 1000.0
    rel = abs(stepped_gwh - producer.annual_energy_gwh) / producer.annual_energy_gwh
    if rel > PRODUCER_PARITY:
        raise RuntimeError(f"stepped chain differs from the producer by {rel:.3e}")
    cc = sr["cross_checks"]
    ann = at_centroid["annual"]
    nasa = cc["nasa_power"]
    nasa_years, nasa_values = _nasa_annual_means(nasa)
    nasa_mean = sum(nasa_values) / len(nasa_values)
    names = _cross_check_names(cfg)
    tmy_short, tmy_full = _tmy_database(sr)
    table: List[Dict[str, Any]] = [
        {
            "source": f"pvlib on the frozen {tmy_short} TMY (this run)",
            "ghi_kwh_m2": ann["ghi_kwh_m2"],
            "dni_kwh_m2": ann["dni_kwh_m2"],
            "dhi_kwh_m2": ann["dhi_kwh_m2"],
            "poa_kwh_m2": ann["poa_kwh_m2"],
            "specific_yield_kwh_per_kwp": ann["specific_yield_kwh_per_kwp"],
        },
        {
            "source": names["pvgis"],
            "ghi_kwh_m2": None,
            "dni_kwh_m2": None,
            "dhi_kwh_m2": None,
            "poa_kwh_m2": cc["pvgis"]["h_i_y_kwh_m2"],
            "specific_yield_kwh_per_kwp": cc["pvgis"]["e_y_kwh_per_kwp"],
        },
        {
            "source": names["gsa"],
            "ghi_kwh_m2": cc["global_solar_atlas"]["ghi_kwh_m2"],
            "dni_kwh_m2": cc["global_solar_atlas"]["dni_kwh_m2"],
            "dhi_kwh_m2": cc["global_solar_atlas"]["dif_kwh_m2"],
            "poa_kwh_m2": cc["global_solar_atlas"]["gti_opta_kwh_m2"],
            "specific_yield_kwh_per_kwp": cc["global_solar_atlas"]["pvout_kwh_per_kwp"],
        },
        {
            "source": names["nasa"],
            "ghi_kwh_m2": nasa["ghi_kwh_m2_day"] * DAYS_PER_YEAR,
            "dni_kwh_m2": nasa["dni_kwh_m2_day"] * DAYS_PER_YEAR,
            "dhi_kwh_m2": nasa["dhi_kwh_m2_day"] * DAYS_PER_YEAR,
            "poa_kwh_m2": None,
            "specific_yield_kwh_per_kwp": None,
        },
        {
            "source": f"NASA POWER SYN1DEG annual mean {nasa_years}",
            "ghi_kwh_m2": nasa_mean * DAYS_PER_YEAR,
            "dni_kwh_m2": None,
            "dhi_kwh_m2": None,
            "poa_kwh_m2": None,
            "specific_yield_kwh_per_kwp": None,
        },
    ]
    for row in table:
        for key in ("ghi_kwh_m2", "specific_yield_kwh_per_kwp", "poa_kwh_m2"):
            val, ref = row[key], table[0][key]
            row[f"{key}_vs_pvlib"] = None if val is None else val / ref - 1.0
    return {
        "site": {
            "pv_centroid": [float(site["latitude"]), float(site["longitude"])],
            "distance_to_turbine_m": _haversine_m(
                site["latitude"], site["longitude"], *turbine
            ),
            "distance_to_tmy_point_m": _haversine_m(
                site["latitude"],
                site["longitude"],
                site["tmy_latitude"],
                site["tmy_longitude"],
            ),
            "tmy_path": str(rs["tmy_path"]),
            "tmy_sha256": _sha256(_repo_path(str(rs["tmy_path"]))),
            "tmy_database": tmy_full,
        },
        "array": {
            "module": unit["module"]["name"],
            "dc_mwp": float(sr["dc_mwp"]),
            "ac_mw": float(sr["ac_mw"]),
            "tilt_deg": float(array["tilt_deg"]),
            "azimuth_deg": float(array["azimuth_deg"]),
            "inverter_eff_nom": float(sr["inverter_eff_nom"]),
            "gamma_pdc_per_c": gamma,
            "system_loss_pct": float(rs["system_loss_pct"]),
            "transposition": "Hay-Davies",
            "cell_temperature": "Faiman",
        },
        "at_pv_centroid": at_centroid,
        "at_tmy_point": {
            "annual": at_tmy["annual"],
            "producer_annual_energy_gwh": producer.annual_energy_gwh,
            "relative_difference_to_producer": rel,
        },
        "cross_checks": table,
    }


def _write_monthly_csv(path: Path, solar: Mapping[str, Any]) -> None:
    rows = solar["at_pv_centroid"]["monthly"]
    gsa = solar["_gsa_monthly"]
    pvgis = solar["_pvgis_monthly"]
    nasa = solar["_nasa_monthly"]
    fields = [
        "month",
        "ghi_kwh_m2",
        "dni_kwh_m2",
        "dhi_kwh_m2",
        "poa_kwh_m2",
        "net_ac_mwh",
        "specific_yield_kwh_per_kwp",
        "performance_ratio",
        "pvgis_h_i_kwh_m2",
        "pvgis_e_kwh_per_kwp",
        "gsa_ghi_kwh_m2",
        "gsa_pvout_kwh_per_kwp",
        "nasa_ghi_kwh_m2_day",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(fields)
        for i, r in enumerate(rows):
            w.writerow(
                [int(r["month"])]
                + [repr(float(r[k])) for k in fields[1:8]]
                + [
                    repr(float(pvgis[0][i])),
                    repr(float(pvgis[1][i])),
                    repr(float(gsa[0][i])),
                    repr(float(gsa[1][i])),
                    repr(float(nasa[i])),
                ]
            )


def scenario_inputs(
    scenario: Mapping[str, Any],
) -> Optional[tuple[str, Dict[str, Any]]]:
    """The scenario's inputs file and its content, or ``None`` if it names none.

    Raises:
        ValueError: The block is malformed, or the inputs file has another schema.
    """
    block = scenario.get(INPUTS_BLOCK)
    if block is None:
        return None
    if not isinstance(block, Mapping) or set(block) != {"inputs_config"}:
        raise ValueError(f"{INPUTS_BLOCK} must hold inputs_config and nothing else")
    label = str(block["inputs_config"])
    cfg = yaml.safe_load(_repo_path(label).read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError(f"{label} is not a YAML mapping")
    _check_schema(cfg.get("schema_version"), INPUTS_SCHEMA, label)
    return label, cfg


def _parts(cfg: Mapping[str, Any], wanted: Any) -> List[str]:
    """The parts to run: every one the inputs file holds, or those asked for."""
    held = {
        "capex": bool(cfg.get("wind") or cfg.get("bess")),
        "solar": bool(cfg.get("solar_resource")),
    }
    asked = [p for p in PARTS if held[p]] if wanted is None else list(wanted)
    bad = [p for p in asked if p not in PARTS]
    absent = [p for p in asked if p in PARTS and not held[p]]
    if not asked or bad or absent:
        raise ValueError(
            f"parts: unknown {bad}, not in the inputs file {absent}; choose from "
            f"{[p for p in PARTS if held[p]]}"
        )
    return asked


def _write_json(rel: str, doc: Mapping[str, Any]) -> None:
    _repo_path(rel).write_text(
        json.dumps(doc, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def run_for_scenario(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Run the parts for the scenario that ``raw`` names, or say why there are none.

    Raises:
        ValueError: No scenario is named, its block is malformed, an output is asked of a part
            that does not run, or a needed private file is missing.
    """
    label = raw.get("scenario")
    if not label:
        raise ValueError("scenario=<path> is required")
    scenario = load_unique_yaml(
        _repo_path(str(label)).read_text(encoding="utf-8"), label
    )
    inputs = scenario_inputs(scenario)
    if inputs is None:
        return {
            "scenario": str(label),
            "status": "not_applicable",
            "reason": f"the scenario declares no {INPUTS_BLOCK} block",
        }
    config_label, cfg = inputs
    parts = _parts(cfg, raw.get("parts"))
    out_cfg = raw.get("output") or {}
    for key, part in (
        ("capex_summary_json", "capex"),
        ("solar_summary_json", "solar"),
        ("solar_monthly_csv", "solar"),
    ):
        if out_cfg.get(key) and part not in parts:
            raise ValueError(f"output.{key} needs the {part} part")
    out: Dict[str, Any] = {"scenario": str(label), "status": "completed"}
    if "capex" in parts:
        out["capex"] = run_capex(cfg, raw.get("private_anchors_path"))
    if "solar" in parts:
        out["solar"] = run_solar(cfg)
    envelope = {
        "model_version": (REPO_ROOT / "VERSION").read_text().strip(),
        "config": config_label,
        "config_sha256": _sha256(_repo_path(config_label)),
    }
    if out_cfg.get("capex_summary_json"):
        _write_json(
            out_cfg["capex_summary_json"],
            {
                "schema": "dutchbay.epc.capex_blend.v1",
                "cases": list(CASES),
                **envelope,
                **out["capex"],
            },
        )
    if out_cfg.get("solar_summary_json"):
        _write_json(
            out_cfg["solar_summary_json"],
            {
                "schema": "dutchbay.epc.solar_resource.v1",
                **envelope,
                "scenario": str(label),
                **out["solar"],
            },
        )
    if out_cfg.get("solar_monthly_csv"):
        cc = cfg["solar_resource"]["cross_checks"]
        _write_monthly_csv(
            _repo_path(out_cfg["solar_monthly_csv"]),
            {
                **out["solar"],
                "_gsa_monthly": (
                    cc["global_solar_atlas"]["ghi_monthly_kwh_m2"],
                    cc["global_solar_atlas"]["pvout_monthly_kwh_per_kwp"],
                ),
                "_pvgis_monthly": (
                    cc["pvgis"]["h_i_m_kwh_m2"],
                    cc["pvgis"]["e_m_kwh_per_kwp"],
                ),
                "_nasa_monthly": cc["nasa_power"]["ghi_monthly_kwh_m2_day"],
            },
        )
    return out


@hydra.main(
    version_base="1.3", config_path="../conf", config_name="capex_solar_resource"
)
def main(cfg: DictConfig) -> None:
    """Run the scenario's parts and print one JSON object."""
    logging.disable(logging.WARNING)
    container = OmegaConf.to_container(cfg, resolve=True)
    if not isinstance(container, dict):
        raise TypeError("expected the Hydra config to resolve to a mapping")
    raw = {str(k): v for k, v in container.items()}
    print(json.dumps(run_for_scenario(raw), sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
