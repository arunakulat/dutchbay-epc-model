#!/usr/bin/env python3
"""Hydra CLI: a scenario's single-turbine yield, coastal placement, setbacks, shadow flicker.

Reads the scenario named by ``scenario=<path>`` and the siting file that its ``wind_siting``
block names (``siting_config``), and prints one JSON object of derived results (CLI-01,
CLI-03). A scenario without the block prints ``"status": "not_applicable"`` with the reason
(#2698). The screen is for a turbine on a coastal lot: the siting file must name a coastline.

The power curve is confidential: it is read from a path outside the repository, de-rated by
clipping, integrated, and discarded. No curve value, no derived curve and no hash of the
file is written or printed.

The yield reuses the repository's wind maths rather than adding any:
:func:`wind_resource.aep_integral.gross_aep_farm_gwh` integrates the curve over the
Weibull, :func:`wind_resource.bankable_aep.density_velocity_factor` corrects it to site
air density, :func:`analytics.wind.losses_model.apply_losses` applies the loss stack, and
:func:`wind_resource.bankable_aep.gross_aep_weibull`, an independently written integrator,
checks the gross figure (TEST-01).

Usage::

    .venv/bin/python scripts/run_wind_siting_v14.py scenario=scenarios/<file>.yaml \\
        power_curve_csv=/outside/the/repo/curve.csv
"""

from __future__ import annotations

import csv
import json
import logging
import math
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

import hydra
import numpy as np
from omegaconf import DictConfig, OmegaConf
from omegaconf.errors import OmegaConfBaseException

from analytics.aep_reconciliation import with_study_figures
from analytics.gis.shadow_flicker import (
    TURBINE_PLACEMENT_RULES,
    CoastalSetbackConfig,
    LocalFrame,
    ShadowFlickerConfig,
    TipSetbackConfig,
    TurbineGeometry,
    coast_aligned_square_lot,
    coastline_lines_east_north,
    flicker_grid,
    grid_summary,
    place_turbine,
    receptor_as_dict,
    receptor_flicker,
    sea_side_name,
    site_feature_collection,
    solar_path,
    sunny_steps,
    tip_height_setback,
)
from analytics.loader.unique_keys import load_unique_yaml
from analytics.wind.losses_model import HOURS_PER_YEAR, apply_losses
from wind_resource.aep_integral import gross_aep_farm_gwh
from wind_resource.bankable_aep import density_velocity_factor, gross_aep_weibull

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_NAME = "scripts/run_wind_siting_v14.py"
#: The scenario block that names the siting file.
SITING_BLOCK = "wind_siting"
SITING_BLOCK_KEYS = frozenset({"siting_config", "siting_overrides"})


# ---------------------------------------------------------------------------
# Private power curve
# ---------------------------------------------------------------------------
def load_private_power_curve(
    path: Optional[str], *, repo_root: Path = REPO_ROOT
) -> Tuple[np.ndarray, np.ndarray]:
    """Read a power curve CSV from outside the repository.

    The file may carry ``#`` comment lines and must have ``wind_speed_ms`` and
    ``power_kw`` columns. Any other column is ignored and never read into memory.

    Args:
        path: Path to the CSV, or ``None``.
        repo_root: Repository root; a path inside it is refused so that a copy of a
            confidential curve cannot be staged by accident.

    Returns:
        Wind speeds (m/s) and powers (kW).

    Raises:
        ValueError: If no path is given, the path lies inside the repository, or the
            curve is malformed.
        FileNotFoundError: If the file does not exist.
    """
    if not path:
        raise ValueError(
            "No power curve: pass power_curve_csv=<path outside the repository>, or give "
            "the siting file's turbine.power_curve_csv a value."
        )
    resolved = Path(path).expanduser().resolve()
    if resolved.is_relative_to(repo_root.resolve()):
        raise ValueError(
            "The power curve must be read from outside the repository; refusing a path "
            "inside it."
        )
    if not resolved.is_file():
        raise FileNotFoundError(f"power curve not found: {resolved}")
    ws: list[float] = []
    pw: list[float] = []
    with resolved.open(newline="") as fh:
        rows = csv.DictReader(line for line in fh if not line.lstrip().startswith("#"))
        fieldnames = rows.fieldnames or []
        if "wind_speed_ms" not in fieldnames or "power_kw" not in fieldnames:
            raise ValueError("power curve needs wind_speed_ms and power_kw columns")
        for row in rows:
            ws.append(float(row["wind_speed_ms"]))
            pw.append(float(row["power_kw"]))
    w = np.asarray(ws, dtype=np.float64)
    p = np.asarray(pw, dtype=np.float64)
    if len(w) < 2 or np.any(np.diff(w) <= 0) or np.any(p < 0) or not np.any(p > 0):
        raise ValueError(
            "power curve must have >= 2 rows, strictly increasing wind speed, "
            "non-negative power and some positive power"
        )
    return w, p


def derate_by_clipping(power_kw: np.ndarray, derated_power_kw: float) -> np.ndarray:
    """Clip a power curve at the de-rated power.

    Args:
        power_kw: Power at each wind speed.
        derated_power_kw: Ceiling.

    Returns:
        ``min(power, ceiling)`` element-wise.
    """
    if derated_power_kw <= 0:
        raise ValueError("derated_power_kw must be positive")
    clipped: np.ndarray = np.asarray(
        np.minimum(power_kw, derated_power_kw), dtype=np.float64
    )
    return clipped


def weibull_scale_at_height(
    scale_ref_ms: float, ref_height_m: float, hub_height_m: float, shear_exponent: float
) -> float:
    """Move a Weibull scale to another height with the power-law shear profile.

    The shape parameter is held constant, the usual simplification for a modest change
    of height.

    Args:
        scale_ref_ms: Weibull A at the reference height.
        ref_height_m: Reference height.
        hub_height_m: Target height.
        shear_exponent: Power-law exponent.

    Returns:
        Weibull A at the target height.
    """
    if ref_height_m <= 0 or hub_height_m <= 0:
        raise ValueError("heights must be positive")
    return float(scale_ref_ms * (hub_height_m / ref_height_m) ** shear_exponent)


def operating_probability(
    wind_speed_ms: np.ndarray,
    power_kw: np.ndarray,
    weibull_a: float,
    weibull_k: float,
    density_factor: float,
) -> float:
    """Probability that hub-height wind lies in the curve's producing range.

    The range runs from the lowest wind speed with positive power to the last tabulated
    speed, both moved to site density the same way the yield is.

    Args:
        wind_speed_ms: Curve wind speeds.
        power_kw: Curve powers.
        weibull_a: Hub-height Weibull A.
        weibull_k: Weibull k.
        density_factor: IEC 61400-12-1 velocity factor.

    Returns:
        ``P(cut_in <= v <= cut_out)`` under the Weibull.
    """
    producing = wind_speed_ms[power_kw > 0]
    lo = float(producing.min()) / density_factor
    hi = float(wind_speed_ms.max()) / density_factor

    def cdf(v: float) -> float:
        return 1.0 - math.exp(-((v / weibull_a) ** weibull_k))

    return cdf(hi) - cdf(lo)


def single_turbine_yield(
    wind_speed_ms: np.ndarray,
    power_kw: np.ndarray,
    *,
    derated_power_kw: float,
    weibull_a_hub: float,
    weibull_k: float,
    rho_site_kgm3: float,
    rho_curve_kgm3: float,
    losses: Mapping[str, Any],
    integrator_tolerance_pct: float,
) -> Dict[str, Any]:
    """Gross and net yield of one de-rated turbine, with the integrator cross-check.

    Args:
        wind_speed_ms: Curve wind speeds.
        power_kw: Curve powers (before de-rating).
        derated_power_kw: De-rated rating; also the capacity-factor denominator.
        weibull_a_hub: Weibull A at hub height.
        weibull_k: Weibull k.
        rho_site_kgm3: Site air density.
        rho_curve_kgm3: Air density the curve is stated at.
        losses: Loss stack for :func:`analytics.wind.losses_model.apply_losses`.
        integrator_tolerance_pct: Largest allowed gap between the two integrators.

    Returns:
        Derived scalars only.

    Raises:
        ValueError: If the two integrators disagree by more than the tolerance.
    """
    clipped = derate_by_clipping(power_kw, derated_power_kw)
    factor = density_velocity_factor(rho_site_kgm3, rho_curve_kgm3)
    gross = gross_aep_farm_gwh(
        weibull_a_hub, weibull_k, wind_speed_ms / factor, clipped, 1
    )
    oracle = gross_aep_weibull(
        wind_speed_ms=[float(v) for v in wind_speed_ms],
        power_kw=[float(p) for p in clipped],
        weibull_a=weibull_a_hub,
        weibull_k=weibull_k,
        rated_power_kw=derated_power_kw,
        n_turbines=1,
        cut_in_ms=0.0,
        cut_out_ms=float(wind_speed_ms.max()) / factor,
        rho_site_kgm3=rho_site_kgm3,
        rho_ref_kgm3=rho_curve_kgm3,
    ).aep_gwh_farm
    gap_pct = 100.0 * abs(gross - oracle) / oracle
    if gap_pct > integrator_tolerance_pct:
        raise ValueError(
            f"gross AEP integrators disagree by {gap_pct:.4f}% "
            f"(> {integrator_tolerance_pct}%)"
        )
    net = apply_losses(gross, losses)
    capacity_mw = derated_power_kw / 1000.0
    return {
        "gross_aep_gwh": gross,
        "net_aep_gwh": net.net_aep_gwh,
        "gross_capacity_factor": gross * 1000.0 / (capacity_mw * HOURS_PER_YEAR),
        "net_capacity_factor": net.net_aep_gwh
        * 1000.0
        / (capacity_mw * HOURS_PER_YEAR),
        "total_loss_pct": net.total_loss_pct,
        "loss_retention_by_line": dict(net.components),
        "density_velocity_factor": factor,
        "integrator_gap_pct": gap_pct,
    }


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------
def _repo_path(rel: str) -> Path:
    path = Path(rel)
    return path if path.is_absolute() else REPO_ROOT / path


def apply_siting_overrides(siting: Mapping[str, Any], overrides: Any) -> Dict[str, Any]:
    """The siting file with dotted-path replacements (each path must already exist).

    Raises:
        ValueError: ``overrides`` is not a mapping, or a path is not in the siting file.
    """
    if not isinstance(overrides, Mapping):
        raise ValueError("siting_overrides must be a mapping")
    conf = OmegaConf.create(dict(siting))
    OmegaConf.set_struct(conf, True)
    for path, value in overrides.items():
        try:
            OmegaConf.update(conf, str(path), value, merge=False)
        except OmegaConfBaseException as exc:
            raise ValueError(
                f"siting_overrides: {path} is not in the siting file"
            ) from exc
    out: Any = OmegaConf.to_container(conf, resolve=True)
    return {str(k): v for k, v in out.items()}


def scenario_siting(
    scenario: Mapping[str, Any],
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """The scenario's siting file and its content, or ``None`` if it names none.

    Raises:
        ValueError: The block is malformed, names no siting file, or overrides a path that
            the siting file does not have.
    """
    block = scenario.get(SITING_BLOCK)
    if block is None:
        return None
    if not isinstance(block, Mapping) or not block.get("siting_config"):
        raise ValueError(f"{SITING_BLOCK}.siting_config must name the siting file")
    if set(block) - SITING_BLOCK_KEYS:
        raise ValueError(f"{SITING_BLOCK} accepts only {sorted(SITING_BLOCK_KEYS)}")
    label = str(block["siting_config"])
    siting: Any = OmegaConf.to_container(
        OmegaConf.load(_repo_path(label)), resolve=True
    )
    if not isinstance(siting, dict):
        raise ValueError(f"{label} is not a YAML mapping")
    return label, apply_siting_overrides(siting, block.get("siting_overrides") or {})


def _json_matches(expected: Any, actual: Any, *, abs_tol: float = 1e-9) -> bool:
    """Compare two parsed JSON trees with a tight absolute tolerance on floats."""
    if type(expected) is not type(actual):
        if (
            isinstance(expected, (int, float))
            and not isinstance(expected, bool)
            and isinstance(actual, (int, float))
            and not isinstance(actual, bool)
        ):
            return math.isclose(
                float(expected), float(actual), rel_tol=0.0, abs_tol=abs_tol
            )
        return False
    if isinstance(expected, dict):
        if expected.keys() != actual.keys():
            return False
        return all(
            _json_matches(expected[k], actual[k], abs_tol=abs_tol) for k in expected
        )
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return False
        return all(
            _json_matches(e, a, abs_tol=abs_tol)
            for e, a in zip(expected, actual, strict=True)
        )
    if isinstance(expected, float):
        return math.isclose(expected, actual, rel_tol=0.0, abs_tol=abs_tol)
    return bool(expected == actual)


def resource_basis(resource_cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """Read the wind basis and loss stack from the source scenario.

    Args:
        resource_cfg: The ``resource`` block of the CLI config.

    Returns:
        Weibull A and k, their reference height, shear exponent, site density, and the
        loss stack with the configured overrides applied.
    """
    scenario_path = str(resource_cfg["source_scenario"])
    scen = with_study_figures(
        load_unique_yaml(
            _repo_path(scenario_path).read_text(encoding="utf-8"), scenario_path
        )
    )
    wind = scen["wind_resource"]
    losses = dict(scen["resource"]["losses"])
    losses.update(dict(resource_cfg["loss_overrides"]))
    return {
        "source_scenario": scenario_path,
        "weibull_a_ref_ms": float(wind["weibull_a"]),
        "weibull_k": float(wind["weibull_k"]),
        "reference_height_m": float(scen["resource"]["era5"]["hub_height_m"]),
        "shear_exponent": float(wind["shear_exponent"]),
        "air_density_site_kgm3": float(wind["air_density_kgm3"]),
        "losses": losses,
    }


LABEL_KEYS: Tuple[str, ...] = (
    "lot_name",
    "lot_input_owed",
    "turbine_name",
    "reference_label",
    "coastline_source",
    "setback_name",
    "lot_derivation",
    "turbine_derivation",
)


def label_fields(
    site: Mapping[str, Any],
    labels: Mapping[str, Any],
    *,
    setback_m: float,
    distance_m: float,
) -> Dict[str, str]:
    """The values the site GeoJSON's label templates are filled with.

    Every number comes from the config or the run, so a label cannot go stale when the
    config changes (#1530 domain D-2).

    Args:
        site: The ``site`` block of the CLI config.
        labels: The ``labels`` block of the CLI config.
        setback_m: Required distance from the coastline to the tower centre.
        distance_m: The placed tower's distance from the coastline.

    Returns:
        Template field name to text.

    Raises:
        ValueError: If the ``labels`` block is missing a key or has an unknown one.
    """
    missing = sorted(set(LABEL_KEYS) - set(labels))
    extra = sorted(set(labels) - set(LABEL_KEYS))
    if missing or extra:
        raise ValueError(
            f"labels: missing keys {missing} and unknown keys {extra}; "
            f"expected exactly {sorted(LABEL_KEYS)}."
        )
    lat = float(site["reference_lat_deg"])
    return {
        "area_ha": f"{float(site['lot_area_m2']) / 10_000.0:.4f}",
        "sea_side": sea_side_name(float(site["sea_side_bearing_deg"])),
        "coastline_source": str(labels["coastline_source"]),
        "reference_label": str(labels["reference_label"]),
        "reference_name": str(site["reference_point_name"]),
        "reference_lat": f"{abs(lat):.6f} {'N' if lat >= 0 else 'S'}",
        "setback_name": str(labels["setback_name"]),
        "setback_m": f"{setback_m:g}",
        "distance_m": f"{distance_m:.1f}",
    }


def turbine_derivation(
    labels: Mapping[str, Any], rule: str, fields_: Mapping[str, str]
) -> str:
    """The site GeoJSON's account of how the turbine position was chosen."""
    texts = labels["turbine_derivation"]
    if set(texts) != set(TURBINE_PLACEMENT_RULES):
        raise ValueError(
            "labels.turbine_derivation needs exactly one text per placement rule "
            f"{sorted(TURBINE_PLACEMENT_RULES)}; got {sorted(texts)}"
        )
    return str(texts[rule]).format(**fields_)


def run(
    cfg: Mapping[str, Any], *, project_name: str, config_label: str
) -> Dict[str, Any]:
    """Run the whole screen from a resolved siting mapping.

    Args:
        cfg: The siting file, resolved.
        project_name: The project's name, as its scenario states it.
        config_label: Path of the siting file, for the outputs' provenance.

    Returns:
        The JSON-serialisable summary.

    Raises:
        ValueError: The siting file names no coastline.
    """
    site = cfg["site"]
    if not site.get("coastline_geojson"):
        raise ValueError(
            "site.coastline_geojson must name a coastline: this screen places a turbine on "
            "a coastal lot"
        )
    tcfg = cfg["turbine"]
    turbine = TurbineGeometry(
        hub_height_m=float(tcfg["hub_height_m"]),
        rotor_diameter_m=float(tcfg["rotor_diameter_m"]),
    )
    derated_kw = float(tcfg["derated_power_kw"])
    basis = resource_basis(cfg["resource"])

    # Yield
    ws, pw = load_private_power_curve(tcfg["power_curve_csv"])
    a_hub = weibull_scale_at_height(
        basis["weibull_a_ref_ms"],
        basis["reference_height_m"],
        turbine.hub_height_m,
        basis["shear_exponent"],
    )
    yield_ = single_turbine_yield(
        ws,
        pw,
        derated_power_kw=derated_kw,
        weibull_a_hub=a_hub,
        weibull_k=basis["weibull_k"],
        rho_site_kgm3=basis["air_density_site_kgm3"],
        rho_curve_kgm3=float(tcfg["power_curve_air_density_kgm3"]),
        losses=basis["losses"],
        integrator_tolerance_pct=float(cfg["resource"]["integrator_tolerance_pct"]),
    )
    p_operating = operating_probability(
        ws, pw, a_hub, basis["weibull_k"], yield_["density_velocity_factor"]
    )
    del ws, pw  # the curve goes no further

    # Placement and lot
    frame = LocalFrame(
        float(site["reference_lat_deg"]), float(site["reference_lon_deg"])
    )
    coast_doc = json.loads(_repo_path(str(site["coastline_geojson"])).read_text())
    lines = coastline_lines_east_north(coast_doc, frame)
    coastal = CoastalSetbackConfig.from_mapping(cfg["coastal_setback"])
    rule = str(site["turbine_placement"])
    sea_bearing = float(site["sea_side_bearing_deg"])
    sea_side = sea_side_name(sea_bearing)
    placement = place_turbine(
        lines,
        rule=rule,
        min_distance_m=coastal.tower_distance_from_coastline_m,
        search_east_m=float(site["placement_search_east_m"]),
        sea_side_bearing_deg=sea_bearing,
    )
    lot = coast_aligned_square_lot(
        lines,
        north_m=0.0,
        area_m2=float(site["lot_area_m2"]),
        sample_step_m=float(site["coastline_sample_step_m"]),
        sea_side_bearing_deg=sea_bearing,
    )
    tower = (placement.turbine_east_m, placement.turbine_north_m)
    tip = tip_height_setback(
        lot, tower, turbine, TipSetbackConfig.from_mapping(cfg["tip_setback"])
    )
    lon_t, lat_t = frame.to_lon_lat(*tower)

    labels = cfg["labels"]
    texts = label_fields(
        site,
        labels,
        setback_m=coastal.tower_distance_from_coastline_m,
        distance_m=placement.distance_to_coastline_m,
    )
    site_doc = site_feature_collection(
        frame=frame,
        lot=lot,
        placement=placement,
        properties={
            "name": str(labels["lot_name"]),
            "surveyed": False,
            "placeholder": True,
            "input_owed": str(labels["lot_input_owed"]),
            "area_m2": float(site["lot_area_m2"]),
            "side_m": lot.side_m,
            f"{sea_side}_edge_bearing_deg": lot.edge_bearing_deg,
            "derivation": str(labels["lot_derivation"]).format(**texts),
            "every_result_depends_on_this_placeholder": True,
        },
        turbine_properties={
            "name": str(labels["turbine_name"]),
            "placeholder": True,
            "derivation": turbine_derivation(labels, rule, texts),
        },
        decimals=int(site["geojson_decimals"]),
    )
    committed = _repo_path(str(site["site_geojson"]))
    matches = committed.is_file() and _json_matches(
        json.loads(committed.read_text()), site_doc
    )

    # Shadow flicker
    fcfg = ShadowFlickerConfig.from_mapping(cfg["shadow_flicker"])
    sun = solar_path(lat_t, lon_t, fcfg)
    sunny = (
        sunny_steps(
            sun, str(_repo_path(fcfg.sunshine_tmy_csv)), fcfg.sunshine_dni_threshold_wm2
        )
        if fcfg.sunshine_tmy_csv
        else None
    )
    p_op = p_operating if sunny is not None else None
    receptors = [
        receptor_as_dict(
            receptor_flicker(
                name,
                pt,
                tower_en=tower,
                turbine=turbine,
                cfg=fcfg,
                sun=sun,
                sunny=sunny,
                operating_probability=p_op,
            )
        )
        for name, pt in lot.receptors().items()
    ]
    grid = flicker_grid(
        tower_en=tower,
        turbine=turbine,
        cfg=fcfg,
        sun=sun,
        sunny=sunny,
        operating_probability=p_op,
    )

    out_cfg = cfg["output"]
    if out_cfg.get("site_geojson"):
        path = _repo_path(str(out_cfg["site_geojson"]))
        path.write_text(json.dumps(site_doc, indent=2) + "\n")
    if out_cfg.get("flicker_grid_csv"):
        _write_grid_csv(
            _repo_path(str(out_cfg["flicker_grid_csv"])),
            grid,
            note=(
                f"{project_name}: shadow-flicker grid. PLACEHOLDER SITE: offsets are "
                "metres from the placeholder turbine position. Generated by "
                f"{SCRIPT_NAME} ({config_label})."
            ),
        )

    version = (REPO_ROOT / "VERSION").read_text().strip()
    return {
        "model_version": version,
        "project": project_name,
        "config": config_label,
        "placeholder_site": True,
        "caveat": (
            "Every figure depends on a placeholder lot (assumed square) and the "
            f"{labels['coastline_source']} coastline; no survey is used. Input owed: "
            f"{labels['lot_input_owed']}."
        ),
        "turbine": {
            "model": str(tcfg["model"]),
            "derated_power_mw": derated_kw / 1000.0,
            "derate_rule": "power curve clipped at the de-rated power (assumption)",
            "hub_height_m": turbine.hub_height_m,
            "rotor_diameter_m": turbine.rotor_diameter_m,
            "tip_height_m": turbine.tip_height_m,
            "placement_rule": rule,
            "lat_deg": lat_t,
            "lon_deg": lon_t,
            "east_of_reference_m": tower[0],
            "north_of_reference_m": tower[1],
        },
        "resource": {
            "source_scenario": basis["source_scenario"],
            "weibull_a_ref_ms": basis["weibull_a_ref_ms"],
            "reference_height_m": basis["reference_height_m"],
            "shear_exponent": basis["shear_exponent"],
            "weibull_a_hub_ms": a_hub,
            "weibull_k": basis["weibull_k"],
            "air_density_site_kgm3": basis["air_density_site_kgm3"],
            "air_density_curve_kgm3": float(tcfg["power_curve_air_density_kgm3"]),
            "losses": basis["losses"],
            "operating_probability": p_operating,
        },
        "yield": yield_,
        "coastal_placement": {
            "setback": {
                "reservation_m": coastal.reservation_m,
                "restricted_m": coastal.restricted_m,
                "seaward_reference_offset_m": coastal.seaward_reference_offset_m,
                "foundation_clearance_m": coastal.foundation_clearance_m,
                "source": coastal.source,
            },
            "coastline_crossing_east_of_reference_m": placement.coastline_crossing_east_m,
            "tower_distance_to_coastline_m": placement.distance_to_coastline_m,
            "tower_distance_to_setback_line_m": placement.distance_to_coastline_m
            - coastal.seaward_reference_offset_m
            - coastal.total_setback_m,
            "rotor_reach_seaward_of_coastline_m": max(
                turbine.rotor_radius_m - placement.distance_to_coastline_m, 0.0
            ),
            "rotor_reach_seaward_of_setback_line_m": max(
                turbine.rotor_radius_m
                - (
                    placement.distance_to_coastline_m
                    - coastal.seaward_reference_offset_m
                    - coastal.total_setback_m
                ),
                0.0,
            ),
        },
        "lot": {
            "area_m2": float(site["lot_area_m2"]),
            "side_m": lot.side_m,
            f"{sea_side}_edge_bearing_deg": lot.edge_bearing_deg,
            f"{sea_side}_edge_max_deviation_from_coastline_m": lot.edge_max_deviation_m,
            "site_geojson_matches_committed": matches,
        },
        "tip_setback": {
            "multiple": float(cfg["tip_setback"]["tip_height_multiple"]),
            "source": str(cfg["tip_setback"]["source"]),
            **asdict(tip),
        },
        "shadow_flicker": {
            "receptors": receptors,
            "grid": grid_summary(grid, fcfg),
            "sun_steps_above_floor": int(sun.elevation_deg.size),
        },
    }


def _write_grid_csv(path: Path, grid: list[Any], *, note: str) -> None:
    """Write the flicker grid as CSV (east/north offsets from the tower)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        fh.write(f"# {note}\n")
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(
            [
                "east_m",
                "north_m",
                "worst_case_hours_per_year",
                "worst_case_max_minutes_per_day",
                "expected_hours_per_year",
            ]
        )
        for g in grid:
            writer.writerow(
                [
                    f"{g.east_m:.0f}",
                    f"{g.north_m:.0f}",
                    f"{g.worst_case_hours_per_year:.2f}",
                    f"{g.worst_case_max_minutes_per_day:.0f}",
                    (
                        ""
                        if g.expected_hours_per_year is None
                        else f"{g.expected_hours_per_year:.2f}"
                    ),
                ]
            )


def run_for_scenario(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Run the siting of the scenario that ``raw`` names, or say why there is none.

    Raises:
        ValueError: No scenario is named, its siting block is malformed, or it states no
            project name.
    """
    label = raw.get("scenario")
    if not label:
        raise ValueError("scenario=<path> is required")
    scenario = load_unique_yaml(
        _repo_path(str(label)).read_text(encoding="utf-8"), label
    )
    siting = scenario_siting(scenario)
    if siting is None:
        return {
            "scenario": str(label),
            "status": "not_applicable",
            "reason": f"the scenario declares no {SITING_BLOCK} block",
        }
    config_label, cfg = siting
    cfg = apply_siting_overrides(cfg, raw.get("siting_overrides") or {})
    if raw.get("power_curve_csv"):
        cfg["turbine"]["power_curve_csv"] = str(raw["power_curve_csv"])
    name = (scenario.get("project") or {}).get("name")
    if not name:
        raise ValueError("the scenario must state project.name")
    result = run(cfg, project_name=str(name), config_label=config_label)
    return {"scenario": str(label), "status": "completed", **result}


@hydra.main(version_base="1.3", config_path="../conf", config_name="wind_siting")
def main(cfg: DictConfig) -> None:
    """Run the screen and print one JSON object.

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
