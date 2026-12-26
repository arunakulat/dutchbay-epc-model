"""Orchestrate the issue-#20 GIS export: coarse + fine ws150/CF/AEP GeoTIFFs + manifest.

Driven entirely by a scenario ``gis:`` block. The native (coarse) grids are sampled
from ERA5 (one real point per cell); each interpolated (fine) grid is a bilinear
downscale of its named native source. The cell-result *source* is injectable so the
pipeline is unit-testable with no network call; the default source does the live ERA5
fetch (slow, ``[wind]`` extra + ``~/.cdsapirc``).

GWTF: config-first, fully typed, Hydra/OmegaConf CLI (no ``argparse``/``input()``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import unicodedata
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional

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

if TYPE_CHECKING:
    from wind_resource.era5_retrieval import ERA5RequestConfig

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
        if "n" not in grid or grid["n"] is None or isinstance(grid["n"], bool):
            raise ValueError(
                f"gis.grids[] entry {grid.get('name', '<unnamed>')!r} requires integer 'n'"
            )
        specs.append(
            GridSpec(
                name=str(grid["name"]),
                center_lat=lat,
                center_lon=lon,
                n=int(grid["n"]),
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


def _era5_request(era5_cfg: Mapping[str, Any]) -> ERA5RequestConfig:
    """Construct the normalized request used by the default acquisition route."""
    from wind_resource.era5_retrieval import ERA5RequestConfig
    from wind_resource.project_terms import WindProjectTerms

    return ERA5RequestConfig(
        project_name=str(era5_cfg.get("project_name", "site")),
        latitude=0.0,  # replaced per cell
        longitude=0.0,
        start_year=int(era5_cfg["start_year"]),
        end_year=int(era5_cfg["end_year"]),
        hub_height_m=float(era5_cfg["hub_height_m"]),
        output_dir=str(era5_cfg.get("output_dir", "outputs/era5_grid_cache")),
        turbine_model=str(era5_cfg["turbine_model"]),
        num_turbines=int(era5_cfg["num_turbines"]),
        losses=WindProjectTerms(losses=era5_cfg["losses"]).losses,
    )


def default_era5_source(era5_cfg: Mapping[str, Any]) -> CellSource:
    """Build the default ERA5 request route; turbine/site fields are required.

    A request is not authentication of the returned raw source bytes.
    """
    base = _era5_request(era5_cfg)

    def _source(spec: GridSpec) -> List[CellResult]:
        return fetch_cell_results(spec, base)

    return _source


def _json_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _output_identity(path: Path) -> str:
    """Conservative identity across case-insensitive/Unicode-normalising filesystems."""
    return unicodedata.normalize("NFC", str(path.resolve())).casefold()


def _check_output_leaf(path: Path) -> None:
    """Do not follow an existing output link or overwrite an aliased inode."""
    if path.is_symlink() or (
        path.exists() and (not path.is_file() or path.stat().st_nlink != 1)
    ):
        raise ValueError(f"GIS output is not an unaliased regular file: {path}")


def _validate_output_population(
    specs: List[GridSpec], out_dir: Path, manifest_path: Path
) -> None:
    """Reject aliasing before acquisition or writes, including retained datasets."""
    expected_names = {f"DutchBay/GIS/{s.name}" for s in specs}
    folded_names = {
        unicodedata.normalize("NFC", name).casefold() for name in expected_names
    }
    paths = [manifest_path]
    for spec in specs:
        if not spec.name or any(c in spec.name for c in ("/", "\\", "\x00")):
            raise ValueError(f"invalid GIS grid name: {spec.name!r}")
        for variable in GRID_VARIABLES:
            tif = out_dir / f"dutchbay_{spec.name}_{variable}.tif"
            paths.extend((tif, Path(f"{tif}.prov.json")))
    identities: set[str] = set()
    for path in paths:
        _check_output_leaf(path)
        key = _output_identity(path)
        if key in identities:
            raise ValueError(f"GIS output path collision: {path}")
        identities.add(key)
    if manifest_path.exists():
        old = json.loads(manifest_path.read_text())
        for entry in old.get("datasets", []):
            name = entry.get("name")
            if name in expected_names:
                continue  # deliberate same-name replacement
            if (
                isinstance(name, str)
                and unicodedata.normalize("NFC", name).casefold() in folded_names
            ):
                raise ValueError(f"GIS retained dataset name collision: {name}")
            files = entry.get("files")
            if isinstance(files, dict):
                for value in files.values():
                    if isinstance(value, str):
                        path = Path(value)
                        if any(
                            _output_identity(candidate) in identities
                            for candidate in (path, Path(f"{path}.prov.json"))
                        ):
                            raise ValueError(
                                f"GIS retained dataset path collision: {path}"
                            )


def _verify_manifest_population(entries: List[Dict[str, Any]]) -> None:
    """Recheck all new artifact bytes together immediately before manifest upsert."""
    for entry in entries:
        for variable, value in entry["files"].items():
            path = Path(value)
            sidecar = Path(f"{path}.prov.json")
            _check_output_leaf(path)
            _check_output_leaf(sidecar)
            expected = entry["artifacts"][variable]
            if (
                _file_sha256(path) != expected["sha256"]
                or _file_sha256(sidecar) != expected["provenance_sha256"]
            ):
                raise ValueError(
                    f"GIS raster changed before manifest publication: {path}"
                )


def _bind_written_rasters(
    spec: GridSpec,
    grids: Mapping[str, np.ndarray],
    paths: Mapping[str, str],
    out_dir: Path,
    crs: str,
    provenance: Mapping[str, Any],
) -> Dict[str, Dict[str, str]]:
    """Check the actual output population and read back bytes before publication.

    This binds produced artifacts, not the authenticity of upstream observations.
    """
    import rasterio
    from rasterio.transform import from_bounds

    expected = set(GRID_VARIABLES)
    if set(paths) != expected or set(grids) != expected:
        raise ValueError("GIS raster variable population does not match the request")
    bound: Dict[str, Dict[str, str]] = {}
    bbox = spec.bbox()
    for variable in GRID_VARIABLES:
        path = Path(paths[variable])
        expected_path = out_dir / f"dutchbay_{spec.name}_{variable}.tif"
        if path != expected_path or not path.is_file() or path.is_symlink():
            raise ValueError(f"GIS raster path mismatch for {spec.name}/{variable}")
        sidecar = Path(f"{path}.prov.json")
        expected_prov = {**provenance, "variable": variable}
        if (
            not sidecar.is_file()
            or sidecar.is_symlink()
            or json.loads(sidecar.read_text()) != expected_prov
        ):
            raise ValueError(f"GIS raster sidecar mismatch for {spec.name}/{variable}")
        with rasterio.open(path) as raster:
            if (
                raster.count != 1
                or raster.shape != (spec.n, spec.n)
                or raster.dtypes != ("float32",)
                or raster.crs is None
                or raster.crs.to_string() != crs
                or raster.transform != from_bounds(*bbox, spec.n, spec.n)
                or raster.nodata is None
                or not np.isnan(raster.nodata)
                or any(raster.tags().get(k) != str(v) for k, v in expected_prov.items())
                or not np.array_equal(
                    raster.read(1),
                    np.asarray(grids[variable], dtype="float32"),
                    equal_nan=True,
                )
            ):
                raise ValueError(
                    f"GIS raster readback mismatch for {spec.name}/{variable}"
                )
        bound[variable] = {
            "sha256": _file_sha256(path),
            "provenance_sha256": _file_sha256(sidecar),
        }
    return bound


def run_gis_export(
    gis_cfg: Mapping[str, Any],
    source: Optional[CellSource] = None,
) -> Dict[str, Any]:
    """Build + write the coarse and fine GeoTIFFs and a manifest from a ``gis:`` block.

    Output aliases are refused before acquisition. The final population is rehashed
    before manifest publication, but raster writes are not transactional: a failed
    rerun can leave files inconsistent with the prior manifest. Consumers must
    verify the recorded digests before reliance. Concurrent writers are unsupported.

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

    _validate_output_population(specs, out_dir, Path(manifest_path))

    declared_request: Dict[str, Any] | None = None
    provider_route = "injected"
    if source is None:
        declared_request = asdict(_era5_request(gis_cfg["era5"]))
        # Cache/output locations are not scientific request identity.
        declared_request.pop("output_dir")
        provider_route = "default_era5_request"
        source = default_era5_source(gis_cfg["era5"])
    origin_status = "not_authenticated"

    # 1) Native grids — sample ERA5 at each cell centre. Retain the raw per-cell results
    #    (not just the assembled rasters) so the spatial-representativeness diagnostic can
    #    inspect the neighbourhood (WIND-10, #484). Every native result set is checked
    #    against its requested cell centres and put in row-major order before it is
    #    assembled, assessed or written (#2248 increment C), so a provider that returns
    #    wrong, duplicate, missing, extra or non-finite cells fails before any artifact.
    native_grids: Dict[str, Dict[str, np.ndarray]] = {}
    native_identity: Dict[str, Dict[str, str]] = {}
    native_representativeness: Dict[str, Dict[str, Any]] = {}
    for spec in specs:
        if spec.mode == "native":
            cells = order_cell_results(source(spec), spec)
            native_identity[spec.name] = {
                "source_request_sha256": _json_sha256(
                    {
                        "route": provider_route,
                        "grid": asdict(spec),
                        "declared_era5_request": declared_request,
                    }
                ),
                "source_population_sha256": _json_sha256(
                    [
                        {key: float(value) for key, value in asdict(cell).items()}
                        for cell in cells
                    ]
                ),
            }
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
                "method": (
                    "era5_request_native_point_sample"
                    if declared_request is not None
                    else "injected_native_point_sample"
                ),
                "source_grid": spec.name,
                "cell_deg": spec.cell_deg,
                "note": "one result per requested cell; raw source origin not authenticated",
            }
            representativeness = native_representativeness[spec.name]
        else:
            src_name = native_sources[spec.name]
            grids = downscale_bilinear(native_grids[src_name], by_name[src_name], spec)
            provenance = {
                "method": (
                    "bilinear_downscale_of_era5_request"
                    if declared_request is not None
                    else "bilinear_downscale_of_injected"
                ),
                "edge_policy": "clamp_to_cell_center_hull_within_source_footprint",
                "source_grid": src_name,
                "cell_deg": spec.cell_deg,
                "note": "interpolated from native source; NOT a measured sub-grid field",
            }
            # A fine grid is a smooth downscale of one native source, so the honest
            # neighbourhood verdict is the native source's — carried through, not recomputed
            # on the interpolated field (which would understate the real ERA5 spread).
            representativeness = native_representativeness.get(src_name, {})

        provenance.update(
            {
                "provider_route": provider_route,
                "origin_status": origin_status,
                "grid_spec_sha256": _json_sha256(asdict(spec)),
                **native_identity[
                    spec.name if spec.mode == "native" else native_sources[spec.name]
                ],
            }
        )
        bbox = spec.bbox()
        paths = export_grid_rasters(
            grids,
            bbox,
            out_dir,
            prefix=f"dutchbay_{spec.name}",
            crs=crs,
            provenance=provenance,
        )
        artifacts = _bind_written_rasters(spec, grids, paths, out_dir, crs, provenance)
        entry = build_manifest_entry(
            name=f"DutchBay/GIS/{spec.name}",
            bbox=bbox,
            resolution_deg=spec.cell_deg,
            variables=GRID_VARIABLES,
            paths=paths,
            provenance=provenance,
            crs=crs,
            representativeness=representativeness or None,
        )
        entry["artifacts"] = artifacts
        entries.append(entry)
        summary["grids"][spec.name] = {
            "bbox": list(bbox),
            "resolution_deg": spec.cell_deg,
            "mode": spec.mode,
            "files": paths,
            "provenance": provenance,
            "artifacts": artifacts,
            "spatial_representativeness": representativeness,
        }

    _verify_manifest_population(entries)
    manifest = append_manifest(manifest_path, entries)
    summary["manifest_path"] = str(manifest)
    logger.info(
        "GIS export: wrote %d grids to %s (manifest %s)", len(specs), out_dir, manifest
    )
    return summary


def main() -> None:  # pragma: no cover - config-driven CLI (no argparse)
    """Config-driven entry point. Reads a scenario YAML and runs the live ERA5 export."""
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
