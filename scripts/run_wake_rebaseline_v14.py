#!/usr/bin/env python3
"""Hydra CLI: re-derive a frozen farm wake loss after its layout changes (#1577, #2698).

The scenario named by ``scenario=`` names its study file in its ``wake_studies`` block
(``rebaseline_config``), and this script prints one JSON object (CLI-01, CLI-03). A scenario
that names none gets ``"status": "not_applicable"`` and the reason; there is no default
project.

A frozen wake loss is a figure for every turbine of the recorded layout. When some of those
positions pass to another project, the turbines there leave the energy count but still wake
the others. The frozen value is scaled by the ratio of two live PyWake runs on the same
inputs: the loss over the counted turbines with the others standing, over the loss of all.
Two sensitivities are reported: the other project's turbines removed from the flow, and,
where the study names one, the synthetic single row the frozen value cites. A further block,
``per_turbine_sensitivity``, gives each turbine's live wake loss and its waked rose as a
labelled resource sensitivity (#1589); ``per_turbine_rose_png=<path>`` also draws the roses.

No wake maths is written here: :func:`wind_resource.bankable_aep.model_wake_loss` runs every
case and :class:`analytics.gis.shadow_flicker.LocalFrame` projects the layout.

Usage::

    .venv/bin/python scripts/run_wake_rebaseline_v14.py scenario=scenarios/<file>.yaml
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import hydra
import numpy as np
from omegaconf import DictConfig, OmegaConf

from analytics.gis.shadow_flicker import LocalFrame
from analytics.loader.unique_keys import load_unique_yaml
from analytics.power_curves.oem_parser import (
    IEC_REFERENCE_AIR_DENSITY_KGM3,
    parse_power_curve,
)
from wind_resource.bankable_aep import model_wake_loss

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The scenario's block, and the study file each of the three wake scripts reads from it.
STUDIES_BLOCK = "wake_studies"
STUDY_KEYS = ("rebaseline_config", "gap_config", "neighbour_config")

#: counted = the scenario's own turbines, whose energy is counted (#1775: the role names
#: no site); external_waker = stands in the flow and is not counted.
_ROLES = ("counted", "external_waker")


def repo_path(path: str) -> Path:
    """``path`` itself when absolute, else under the repository root."""
    p = Path(path)
    return p if p.is_absolute() else REPO_ROOT / p


def load_mapping(label: str) -> Dict[str, Any]:
    """Read a YAML file that must hold a mapping.

    Raises:
        ValueError: If it does not.
    """
    raw: Any = load_unique_yaml(repo_path(label).read_text(encoding="utf-8"), label)
    if not isinstance(raw, dict):
        raise ValueError(f"{label} is not a YAML mapping")
    return raw


def scenario_study(label: Any, key: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """The study that the scenario at ``label`` states under ``wake_studies.<key>``.

    The scenario names the study's file, or holds the study itself.

    Args:
        label: The scenario's path, relative to the repository root.
        key: One of :data:`STUDY_KEYS`.

    Returns:
        The study and the path of the file that holds it, or ``None`` and the reason there
        is none.

    Raises:
        ValueError: If no scenario is named or its block is malformed.
    """
    if not label:
        raise ValueError("scenario=<path> is required")
    block = load_mapping(str(label)).get(STUDIES_BLOCK)
    if block is None:
        return None, f"the scenario declares no {STUDIES_BLOCK} block"
    if not isinstance(block, Mapping) or set(block) - set(STUDY_KEYS):
        raise ValueError(f"{STUDIES_BLOCK} accepts only {sorted(STUDY_KEYS)}")
    if not block.get(key):
        return None, f"the scenario's {STUDIES_BLOCK} block names no {key}"
    if isinstance(block[key], Mapping):
        return dict(block[key]), str(label)
    path = str(block[key])
    return load_mapping(path), path


def not_applicable(label: Any, reason: str) -> Dict[str, Any]:
    """The result for a scenario that does not name the study."""
    return {"scenario": str(label), "status": "not_applicable", "reason": reason}


def with_layout(study: Mapping[str, Any]) -> Dict[str, Any]:
    """``study`` with the re-baseline block of the file its ``layout_config`` names."""
    path = study.get("layout_config")
    if not path:
        raise ValueError("the study must name its layout_config")
    return {**study, "wake_rebaseline": load_mapping(str(path))["wake_rebaseline"]}


def project_layout(
    turbines: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Project the WGS84 turbine list to local metres about its centroid.

    Args:
        turbines: Entries with ``id``, ``lat_deg``, ``lon_deg`` and ``role``.

    Returns:
        ``ids``, ``x_m``, ``y_m`` and ``roles`` lists in input order, and the frame origin.

    Raises:
        ValueError: On an unknown role or a repeated id.
    """
    ids = [str(t["id"]) for t in turbines]
    if len(set(ids)) != len(ids):
        raise ValueError(f"turbine ids repeat: {ids}")
    roles = [str(t["role"]) for t in turbines]
    for tid, role in zip(ids, roles, strict=True):
        if role not in _ROLES:
            raise ValueError(f"turbine {tid}: role {role!r} is not one of {_ROLES}")
    lats = [float(t["lat_deg"]) for t in turbines]
    lons = [float(t["lon_deg"]) for t in turbines]
    frame = LocalFrame(
        origin_lat_deg=float(np.mean(lats)), origin_lon_deg=float(np.mean(lons))
    )
    xy = [frame.to_east_north(lon, lat) for lat, lon in zip(lats, lons, strict=True)]
    return {
        "ids": ids,
        "roles": roles,
        "x_m": [p[0] for p in xy],
        "y_m": [p[1] for p in xy],
        "origin_lat_deg": frame.origin_lat_deg,
        "origin_lon_deg": frame.origin_lon_deg,
    }


def _loss(
    curve: Mapping[str, List[float]],
    turbine: Mapping[str, Any],
    resource: Mapping[str, Any],
    x_m: Sequence[float],
    y_m: Sequence[float],
    counted: Optional[Sequence[bool]],
) -> Dict[str, Any]:
    res = model_wake_loss(
        wind_speed_ms=curve["wind_speed_ms"],
        power_kw=curve["power_kw"],
        thrust_coefficient=curve["thrust_coefficient"],
        rotor_diameter_m=float(turbine["rotor_diameter_m"]),
        hub_height_m=float(turbine["hub_height_m"]),
        layout_x_m=x_m,
        layout_y_m=y_m,
        weibull_a=float(resource["weibull_a"]),
        weibull_k=float(resource["weibull_k"]),
        wind_rose_freq=[float(v) for v in resource["wind_rose_freq"]],
        turbulence_intensity=float(resource["turbulence_intensity"]),
        deficit_model=str(resource["deficit_model"]),
        counted=counted,
    )
    return {
        "wake_loss_pct": res.wake_loss_pct,
        "n_turbines_counted": res.n_turbines,
        "aep_gross_gwh": res.aep_gross_gwh,
        "aep_wake_gwh": res.aep_wake_gwh,
        "deficit_model": res.deficit_model,
        "_per_turbine": res.per_turbine,
    }


def per_turbine_label(wakers: Sequence[str], note: str) -> str:
    """The per-turbine block is a labelled resource sensitivity, never the basis (#1589).

    Args:
        wakers: Ids of the turbines that stand in the flow and are not counted.
        note: What the project's study file says about its live and frozen figures.
    """
    standing = f", with {', '.join(wakers)} standing and waking" if wakers else ""
    return (
        "Resource sensitivity, not the lender basis. Live PyWake wake loss for each turbine "
        f"on the real layout{standing}. The lender basis is rebaselined_wake_pct. {note} The "
        "live figures are shown beside a share scaled to the lender basis: each turbine's "
        "live loss times rebaselined_wake_pct over the live farm loss, which keeps the farm "
        "total on the basis."
    )


def per_turbine_block(
    ids: Sequence[str],
    roles: Sequence[str],
    case: Mapping[str, Any],
    basis_pct: float,
    n_sectors: int,
    decimals: int,
    *,
    note: str,
    work_item: str,
) -> Dict[str, Any]:
    """Each turbine's live wake loss, its loss scaled to the lender basis, and its roses.

    Args:
        ids: Turbine ids in layout order.
        roles: Each turbine's role, aligned to ``ids``.
        case: A :func:`_loss` result whose ``_per_turbine`` covers the same layout.
        basis_pct: The farm wake loss the lender case carries (``rebaselined_wake_pct``).
        n_sectors: Wind-rose sectors, North-centred.
        decimals: Rounding for the printed figures.
        note: The project's own statement about its live and frozen figures.
        work_item: The record of the per-turbine figures.

    Returns:
        A JSON-serialisable block with the label, the scale factor and one row per turbine.
    """
    live_farm = float(case["wake_loss_pct"])
    scale = basis_pct / live_farm if live_farm > 0 else 0.0
    rows = []
    for t in case["_per_turbine"]:
        rows.append(
            {
                "id": ids[t.index],
                "role": roles[t.index],
                "counted": t.counted,
                "live_wake_loss_pct": round(t.wake_loss_pct, decimals),
                "scaled_to_basis_pct": (
                    round(t.wake_loss_pct * scale, decimals) if t.counted else None
                ),
                "sector_wake_loss_pct": [
                    round(v, decimals) for v in t.sector_wake_loss_pct
                ],
                "waked_energy_rose": [round(v, 4) for v in t.sector_energy_share],
            }
        )
    return {
        "label": per_turbine_label(
            [i for i, r in zip(ids, roles, strict=True) if r == "external_waker"], note
        ),
        "work_item": work_item,
        "live_farm_wake_loss_pct": round(live_farm, decimals),
        "basis_wake_loss_pct": basis_pct,
        "scale_to_basis": round(scale, 6),
        "sector_deg": [round(i * 360.0 / n_sectors, 2) for i in range(n_sectors)],
        "turbines": rows,
    }


def _public(case: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in case.items() if not k.startswith("_")}


def _three_cases(
    curve: Mapping[str, List[float]],
    turbine: Mapping[str, Any],
    resource: Mapping[str, Any],
    x_m: Sequence[float],
    y_m: Sequence[float],
    waker: Sequence[bool],
) -> Dict[str, Any]:
    counted = [not w for w in waker]
    keep_x = [x for x, w in zip(x_m, waker, strict=True) if not w]
    keep_y = [y for y, w in zip(y_m, waker, strict=True) if not w]
    everything = _loss(curve, turbine, resource, x_m, y_m, None)
    with_waker = _loss(curve, turbine, resource, x_m, y_m, counted)
    removed = _loss(curve, turbine, resource, keep_x, keep_y, None)
    return {
        "all_turbines": _public(everything),
        "counted_wakers_standing": _public(with_waker),
        "counted_wakers_removed": _public(removed),
        "_standing": with_waker,
        "ratio_wakers_standing": with_waker["wake_loss_pct"]
        / everything["wake_loss_pct"],
        "ratio_wakers_removed": removed["wake_loss_pct"] / everything["wake_loss_pct"],
    }


def synthetic_row(
    row: Mapping[str, Any],
) -> Tuple[List[float], List[float], List[bool]]:
    """A north-south row, north end first: x, y and which turbine only wakes the others."""
    n = int(row["n_turbines"])
    y_m = [float(row["spacing_m"]) * (n - 1 - i) for i in range(n)]
    return [0.0] * n, y_m, [i == int(row["external_waker_index"]) for i in range(n)]


def run(cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """Run the re-baseline and return the derived results.

    Args:
        cfg: The project's study file (``wake_rebaseline`` block).

    Returns:
        A JSON-serialisable mapping: the layout, each case and the re-baselined wake loss.
    """
    block = cfg["wake_rebaseline"]
    turbine = block["turbine"]
    resource = block["resource"]
    frozen = float(block["frozen_wake_pct"])
    decimals = int(block["output_decimals"])

    c = parse_power_curve(
        str(turbine["curve_key"]), air_density_kgm3=IEC_REFERENCE_AIR_DENSITY_KGM3
    )
    curve: Dict[str, List[float]] = {
        key: [float(v) for v in c[key]]
        for key in ("wind_speed_ms", "power_kw", "thrust_coefficient")
    }

    layout = project_layout(block["layout"]["turbines"])
    waker = [r == "external_waker" for r in layout["roles"]]
    real = _three_cases(curve, turbine, resource, layout["x_m"], layout["y_m"], waker)

    rebaselined = round(frozen * real["ratio_wakers_standing"], decimals)
    per_turbine = per_turbine_block(
        layout["ids"],
        layout["roles"],
        real.pop("_standing"),
        rebaselined,
        len(resource["wind_rose_freq"]),
        decimals,
        note=str(block["per_turbine_note"]),
        work_item=str(block["per_turbine_work_item"]),
    )
    sensitivities = {
        "wakers_removed_from_flow_real_layout": round(
            frozen * real["ratio_wakers_removed"], decimals
        )
    }
    cases: Dict[str, Any] = {"real_layout": real}
    if block.get("synthetic_row"):
        row_x, row_y, row_waker = synthetic_row(block["synthetic_row"])
        row = _three_cases(curve, turbine, resource, row_x, row_y, row_waker)
        row.pop("_standing")
        sensitivities["wakers_standing_synthetic_row"] = round(
            frozen * row["ratio_wakers_standing"], decimals
        )
        cases["synthetic_row"] = row
    layout_out: List[Dict[str, Any]] = [
        {"id": i, "role": r, "x_m": round(x, 2), "y_m": round(y, 2)}
        for i, r, x, y in zip(
            layout["ids"], layout["roles"], layout["x_m"], layout["y_m"], strict=True
        )
    ]
    standing = [i for i, w in zip(layout["ids"], waker, strict=True) if w]
    others = f" with {', '.join(standing)} standing and waking" if standing else ""
    return {
        "work_item": str(block["work_item"]),
        "frozen_wake_pct": frozen,
        "rebaselined_wake_pct": rebaselined,
        "method": (
            f"frozen_wake_pct x (live PyWake loss over the {waker.count(False)} counted "
            f"turbines{others} / live loss over all {len(waker)}), real layout"
        ),
        "sensitivities_pct": sensitivities,
        "frame_origin": {
            "lat_deg": layout["origin_lat_deg"],
            "lon_deg": layout["origin_lon_deg"],
        },
        "layout": layout_out,
        "per_turbine_sensitivity": per_turbine,
        **cases,
        "waker_proxy_note": str(block["waker_proxy_note"]),
    }


def run_for_scenario(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Run the study the scenario names, or say why there is none."""
    study, where = scenario_study(raw.get("scenario"), "rebaseline_config")
    if study is None:
        return not_applicable(raw["scenario"], where)
    return {
        "scenario": str(raw["scenario"]),
        "status": "completed",
        "config": where,
        **run(study),
    }


@hydra.main(version_base="1.3", config_path="../conf", config_name="wake_rebaseline")
def main(cfg: DictConfig) -> None:
    """Run the re-baseline and print one JSON object.

    Args:
        cfg: Hydra config composed from ``conf/wake_rebaseline.yaml``.

    Raises:
        TypeError: If the config does not resolve to a mapping.
    """
    logging.disable(logging.INFO)
    raw: Any = OmegaConf.to_container(cfg, resolve=True)
    if not isinstance(raw, dict):
        raise TypeError("expected the Hydra config to resolve to a mapping")
    result = run_for_scenario(raw)
    rose_png = raw.get("per_turbine_rose_png")
    if rose_png and result["status"] == "completed":
        from app.reports.wind_rose_plot import render_turbine_wake_roses_png

        block = result["per_turbine_sensitivity"]
        render_turbine_wake_roses_png(
            block["turbines"],
            block["sector_deg"],
            str(repo_path(str(rose_png))),
            title=block["label"],
        )
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
