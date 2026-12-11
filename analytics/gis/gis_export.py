"""Orchestrate the issue-#20 GIS export: coarse + fine ws150/CF/AEP GeoTIFFs + manifest.

Driven entirely by a scenario ``gis:`` block. The native (coarse) grids are sampled
from ERA5 (one real point per cell); each interpolated (fine) grid is a bilinear
downscale of its named native source. The cell-result *source* is injectable so the
pipeline is unit-testable with no network call; the default source does the live ERA5
fetch (slow, ``[wind]`` extra + ``~/.cdsapirc``).

GWTF: config-first, fully typed, Hydra/OmegaConf CLI (no ``argparse``/``input()``).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

import numpy as np

from analytics.gis.geotiff_export import (
    DEFAULT_CRS,
    append_manifest,
    build_manifest_entry,
    export_grid_rasters,
)
from wind_resource.era5_grid import (
    GRID_VARIABLES,
    CellResult,
    GridSpec,
    assemble_grids,
    downscale_bilinear,
    fetch_cell_results,
    order_cell_results,
    spatial_representativeness,
    validate_downscale_footprint,
)

logger = logging.getLogger(__name__)


def _assess_representativeness(
    cells: List[CellResult], spec: GridSpec
) -> Dict[str, Any]:
    """Return the WIND-10 (#484) spatial-representativeness verdict for a native grid.

    Wraps :func:`wind_resource.era5_grid.spatial_representativeness`, which needs an ODD
    grid size for a well-defined centre cell. An even-``n`` native grid has no unambiguous
    centre, so rather than silently skipping the diagnostic (CESSPIT — no silent skip) this
    records an explicit ``assessed: False`` verdict with the reason. This is a read-only
    disclosure: it never alters any raster, AEP or KPI.
    """
    if spec.n % 2 == 0:
        return {
            "assessed": False,
            "n_cells": spec.n * spec.n,
            "grid": spec.name,
            "reason": (
                f"native grid '{spec.name}' has even n={spec.n}; a well-defined centre "
                "cell needs an odd n. Configure an odd grid size to assess whether the "
                "site cell is representative of its neighbourhood."
            ),
        }
    verdict = spatial_representativeness(cells, spec.n)
    verdict["grid"] = spec.name
    return verdict


#: CRS identifiers this orchestration can write without reprojection (#2248 increment A).
#: Every grid here is built in geographic degrees: ``GridSpec.bbox()`` and ``cell_deg``
#: are lon/lat degrees. Labelling those numbers with a projected CRS would write a raster
#: whose bounds are in the wrong units, so any other CRS is refused before a provider is
#: built, a cell is fetched or a file is written. The standalone writer
#: (:func:`analytics.gis.geotiff_export.write_geotiff`) still accepts projected bounds.
GEOGRAPHIC_DEGREE_CRS = frozenset({"EPSG:4326"})


def geographic_crs(gis_cfg: Mapping[str, Any]) -> str:
    """Return the export CRS, refusing any CRS whose units are not lon/lat degrees.

    Absent ``crs`` means :data:`~analytics.gis.geotiff_export.DEFAULT_CRS`. A present
    value is normalised for case and surrounding spaces only.

    Raises:
        ValueError: if the CRS is not in :data:`GEOGRAPHIC_DEGREE_CRS`.
    """
    raw = gis_cfg.get("crs", DEFAULT_CRS)
    crs = str(raw).strip().upper() if isinstance(raw, str) else None
    if crs not in GEOGRAPHIC_DEGREE_CRS:
        raise ValueError(
            f"gis.crs {raw!r} is not supported by the GIS export: grids, bounds and "
            "resolution are built in geographic degrees, so only "
            f"{sorted(GEOGRAPHIC_DEGREE_CRS)} can be written without reprojection, "
            "which this export does not implement"
        )
    return crs


#: A provider mapping a grid spec to its per-cell ERA5 results.
CellSource = Callable[[GridSpec], List[CellResult]]


def grid_specs(gis_cfg: Mapping[str, Any]) -> List[GridSpec]:
    """Build the ordered list of :class:`GridSpec` from the ``gis.grids`` config."""
    lat = float(gis_cfg["center_lat"])
    lon = float(gis_cfg["center_lon"])
    specs: List[GridSpec] = []
    for grid in gis_cfg["grids"]:
        specs.append(
            GridSpec(
                name=str(grid["name"]),
                center_lat=lat,
                center_lon=lon,
                n=int(grid.get("n", 3)),
                cell_deg=float(grid["cell_deg"]),
                mode=str(grid.get("mode", "native")),
            )
        )
    names: set[str] = set()
    for spec in specs:
        if spec.name in names:
            raise ValueError(f"duplicate grid name '{spec.name}'")
        names.add(spec.name)
    return specs


def default_era5_source(era5_cfg: Mapping[str, Any]) -> CellSource:
    """Build a live-ERA5 :data:`CellSource` from a ``gis.era5`` config block.

    Turbine/site identity (hub height, turbine model, turbine count) is
    config-REQUIRED — no silent fallback to a specific machine/hub (ARCH-01 /
    CESSPIT), matching :func:`wind_resource.arco_assessment.era5_config_from_scenario`
    and ``ERA5RequestConfig.from_yaml``. A misconfigured ``gis.era5`` block must fail
    loud, not compute a wind grid for the wrong turbine/hub.

    Raises:
        KeyError: if any required ``gis.era5`` identity field is absent.
    """
    from wind_resource.era5_retrieval import ERA5RequestConfig

    base = ERA5RequestConfig(
        project_name=str(era5_cfg.get("project_name", "site")),
        latitude=0.0,  # replaced per cell
        longitude=0.0,
        start_year=int(era5_cfg["start_year"]),
        end_year=int(era5_cfg["end_year"]),
        hub_height_m=float(era5_cfg["hub_height_m"]),
        output_dir=str(era5_cfg.get("output_dir", "outputs/era5_grid_cache")),
        turbine_model=str(era5_cfg["turbine_model"]),
        num_turbines=int(era5_cfg["num_turbines"]),
    )

    def _source(spec: GridSpec) -> List[CellResult]:
        return fetch_cell_results(spec, base)

    return _source


def run_gis_export(
    gis_cfg: Mapping[str, Any],
    source: Optional[CellSource] = None,
) -> Dict[str, Any]:
    """Build + write the coarse and fine GeoTIFFs and a manifest from a ``gis:`` block.

    Args:
        gis_cfg: The scenario ``gis:`` block — ``center_lat``/``center_lon``, ``grids``
            (each ``name``/``cell_deg``/``mode`` and, for ``interpolated``, ``source``),
            ``out_dir``, ``manifest_path``, optional ``crs`` and ``era5``. ``crs`` must
            be a geographic degree CRS (:data:`GEOGRAPHIC_DEGREE_CRS`).
        source: Optional ``GridSpec -> [CellResult]`` provider. Defaults to a live ERA5
            fetch built from ``gis_cfg['era5']``; tests/demos inject a synthetic one.

    Returns:
        Summary: per-grid bbox / resolution / written file paths, a read-only
        ``spatial_representativeness`` verdict (WIND-10, #484 — whether the site cell
        typifies its ERA5 neighbourhood; see
        :func:`wind_resource.era5_grid.spatial_representativeness`), and the manifest path.
        The same verdict is attached to each grid's DataLake manifest entry. It NEVER
        alters any exported raster or KPI. A native grid with an even ``n`` (no
        well-defined centre cell) yields an explicit ``assessed: False`` verdict with a
        reason rather than a silent skip (CESSPIT); each interpolated grid carries its
        native source grid's verdict.
    """
    # Refuse a CRS whose units are not degrees before anything else runs (#2248).
    crs = geographic_crs(gis_cfg)
    out_dir = Path(gis_cfg["out_dir"])
    manifest_path = gis_cfg["manifest_path"]
    specs = grid_specs(gis_cfg)
    by_name = {s.name: s for s in specs}
    grid_cfg_by_name = {str(g["name"]): g for g in gis_cfg["grids"]}

    # Resolve the entire dependency graph before constructing a live provider,
    # fetching cells or writing any artifacts. Forward references are valid.
    native_sources: Dict[str, str] = {}
    for spec in specs:
        if spec.mode == "interpolated":
            src_name = str(grid_cfg_by_name[spec.name].get("source", "coarse"))
            if src_name not in by_name or by_name[src_name].mode != "native":
                raise KeyError(
                    f"fine grid '{spec.name}' references unknown native source '{src_name}'"
                )
            validate_downscale_footprint(by_name[src_name], spec)
            native_sources[spec.name] = src_name

    if source is None:
        source = default_era5_source(gis_cfg["era5"])

    # 1) Native grids — sample ERA5 at each cell centre. Retain the raw per-cell results
    #    (not just the assembled rasters) so the spatial-representativeness diagnostic can
    #    inspect the neighbourhood (WIND-10, #484). Every native result set is checked
    #    against its requested cell centres and put in row-major order before it is
    #    assembled, assessed or written (#2248 increment C), so a provider that returns
    #    wrong, duplicate, missing, extra or non-finite cells fails before any artifact.
    native_grids: Dict[str, Dict[str, np.ndarray]] = {}
    native_representativeness: Dict[str, Dict[str, Any]] = {}
    for spec in specs:
        if spec.mode == "native":
            cells = order_cell_results(source(spec), spec)
            native_grids[spec.name] = assemble_grids(cells, spec.n)
            native_representativeness[spec.name] = _assess_representativeness(
                cells, spec
            )

    # 2) Write every grid (native directly; interpolated as a downscale of its source).
    entries: List[Dict[str, Any]] = []
    summary: Dict[str, Any] = {"grids": {}, "manifest_path": str(manifest_path)}

    for spec in specs:
        if spec.mode == "native":
            grids = native_grids[spec.name]
            provenance = {
                "method": "era5_native_point_sample",
                "source_grid": spec.name,
                "cell_deg": spec.cell_deg,
                "note": "one ERA5 point per cell (native ~0.25 deg reanalysis)",
            }
            representativeness = native_representativeness[spec.name]
        else:
            src_name = native_sources[spec.name]
            grids = downscale_bilinear(native_grids[src_name], by_name[src_name], spec)
            provenance = {
                "method": "bilinear_downscale_of_era5",
                "edge_policy": "linear_extension_within_source_footprint",
                "source_grid": src_name,
                "cell_deg": spec.cell_deg,
                "note": "interpolated from native ERA5 ~0.25 deg; NOT a measured sub-grid field",
            }
            # A fine grid is a smooth downscale of one native source, so the honest
            # neighbourhood verdict is the native source's — carried through, not recomputed
            # on the interpolated field (which would understate the real ERA5 spread).
            representativeness = native_representativeness.get(src_name, {})

        bbox = spec.bbox()
        paths = export_grid_rasters(
            grids,
            bbox,
            out_dir,
            prefix=f"dutchbay_{spec.name}",
            crs=crs,
            provenance=provenance,
        )
        entries.append(
            build_manifest_entry(
                name=f"DutchBay/GIS/{spec.name}",
                bbox=bbox,
                resolution_deg=spec.cell_deg,
                variables=GRID_VARIABLES,
                paths=paths,
                provenance=provenance,
                crs=crs,
                representativeness=representativeness or None,
            )
        )
        summary["grids"][spec.name] = {
            "bbox": list(bbox),
            "resolution_deg": spec.cell_deg,
            "mode": spec.mode,
            "files": paths,
            "spatial_representativeness": representativeness,
        }

    manifest = append_manifest(manifest_path, entries)
    summary["manifest_path"] = str(manifest)
    logger.info(
        "GIS export: wrote %d grids to %s (manifest %s)", len(specs), out_dir, manifest
    )
    return summary


def main() -> None:  # pragma: no cover - config-driven CLI (no argparse)
    """Config-driven entry point. Reads a scenario YAML and runs the live ERA5 export."""
    import json
    import os

    from omegaconf import OmegaConf

    # #1759: no site default; the run names its GIS config.
    cfg_path = os.environ.get("GIS_EXPORT_CONFIG")
    if not cfg_path:
        raise SystemExit(
            "GIS_EXPORT_CONFIG must name the GIS export config (a dedicated file or a "
            "scenario with a gis: block); there is no default site"
        )
    full = OmegaConf.to_container(OmegaConf.load(cfg_path), resolve=True)
    assert isinstance(full, dict)
    gis_cfg = full.get("gis", full)  # dedicated file OR a scenario `gis:` block
    summary = run_gis_export(gis_cfg)
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    main()
