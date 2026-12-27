"""ERA5 gridded (n×n) wind/AEP fields for GIS export (issue #20).

Builds **coarse** (native-ERA5 ≈0.25°) and **fine** (downscaled ≈0.05° wind-farm
scale) n×n grids of ``ws150_mean`` / ``capacity_factor`` / ``aep_per_turbine`` over a
project site, by sampling the existing ERA5 point pipeline at the grid-cell centres
and reusing :class:`~wind_resource.energy_calculator.EnergyCalculator` for net AEP/CF
(via :func:`wind_resource.era5_retrieval.compute_site_aep`).

Two honest resolutions (issue #20 — "coarse first, then narrow to wind-farm scale"):

- **coarse** (``mode="native"``): one real ERA5 point per cell, ``cell_deg`` ≈ 0.25°
  (native reanalysis). Genuine spatial variation across the ~0.75° box.
- **fine** (``mode="interpolated"``): a **bilinear downscale** of the coarse field onto
  a tighter ``cell_deg`` ≈ 0.05° grid centred on the site. This is a smooth
  interpolation of the 0.25° reanalysis — NOT a measured sub-grid observation — and is
  labelled as such in the export provenance (#18 discipline).

GWTF: config-first, fully typed, no hardcoded site constants, no ``argparse``/``input()``.
The live CDS fetch (:func:`fetch_cell_results`) reuses the ``[wind]`` extra + credentials
in ``~/.cdsapirc``; the pure assembly/downscale functions take injected results so they
are unit-testable without any network call.
"""

from __future__ import annotations

import math
import numbers
from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import numpy.typing as npt

#: The three raster variables exported for QGIS (issue #20).
GRID_VARIABLES: Tuple[str, ...] = ("ws150_mean", "capacity_factor", "aep_per_turbine")


def _real_finite(value: Any) -> bool:
    return (
        isinstance(value, numbers.Real)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


@dataclass(frozen=True)
class GridSpec:
    """An n×n sampling grid centred on a project site.

    Attributes:
        name: Grid label (e.g. ``"coarse"`` / ``"fine"``); used in filenames + manifest.
        center_lat: Site centre latitude (degrees, WGS84).
        center_lon: Site centre longitude (degrees, WGS84).
        n: Grid size per side (3 → a 3×3 grid).
        cell_deg: Cell size in degrees (≈0.25 native ERA5; ≈0.05 wind-farm scale).
        mode: ``"native"`` (sample ERA5 at each cell centre) or ``"interpolated"``
            (bilinear downscale of a coarse grid — see :func:`downscale_bilinear`).
    """

    name: str
    center_lat: float
    center_lon: float
    n: int = 3
    cell_deg: float = (
        0.25  # arch01: fixed ECMWF ERA5 native regular lat/lon grid spacing (deg)
    )
    mode: str = "native"

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError(f"grid name must be a non-empty string, got {self.name!r}")
        if type(self.n) is not int or self.n < 2:
            raise ValueError(f"grid n must be an int >= 2, got {self.n!r}")
        if not _real_finite(self.cell_deg) or float(self.cell_deg) <= 0.0:
            raise ValueError(
                f"cell_deg must be a finite number > 0, got {self.cell_deg!r}"
            )
        if self.mode not in ("native", "interpolated"):
            raise ValueError(
                f"mode must be 'native' or 'interpolated', got {self.mode}"
            )

    @property
    def span_deg(self) -> float:
        """Total grid extent per side in degrees."""
        return float(self.cell_deg) * self.n

    def bbox(self) -> Tuple[float, float, float, float]:
        """Bounding box ``(west, south, east, north)`` in degrees."""
        half = self.span_deg / 2.0
        return (
            float(self.center_lon) - half,
            float(self.center_lat) - half,
            float(self.center_lon) + half,
            float(self.center_lat) + half,
        )

    def cell_centers(self) -> List[Tuple[float, float]]:
        """Row-major ``(lat, lon)`` cell centres, north→south then west→east.

        Row 0 is the northernmost row, matching a north-up GeoTIFF where raster row 0
        is the top (north) edge.
        """
        half = self.span_deg / 2.0
        step = float(self.cell_deg)
        c_lat = float(self.center_lat)
        c_lon = float(self.center_lon)
        lats = [c_lat + half - (i + 0.5) * step for i in range(self.n)]
        lons = [c_lon - half + (j + 0.5) * step for j in range(self.n)]
        return [(la, lo) for la in lats for lo in lons]


@dataclass(frozen=True)
class CellResult:
    """Per-cell ERA5-derived wind/AEP result."""

    lat: float
    lon: float
    ws150_mean: float
    capacity_factor: float
    aep_per_turbine_gwh: float


#: Largest coordinate mismatch accepted when matching a returned cell result to an
#: expected cell centre, as a fraction of ``cell_deg`` (#2248 increment C). It absorbs
#: floating-point round-off in a provider that recomputes the centres; it is not a
#: geographic snapping radius. A result further away than this is refused, not moved.
CELL_COORDINATE_TOLERANCE_FRACTION = 1e-6


def validate_wgs84_bounds(spec: GridSpec) -> None:
    """Require a grid's bounding box to be finite, positive, and inside WGS84 bounds."""
    if not _real_finite(spec.center_lat) or not _real_finite(spec.center_lon):
        raise ValueError(f"grid '{spec.name}' must have a finite positive footprint")
    west, south, east, north = spec.bbox()
    if not all(math.isfinite(value) for value in (west, south, east, north)) or not (
        west < east and south < north
    ):
        raise ValueError(f"grid '{spec.name}' must have a finite positive footprint")
    if not (-90.0 <= south < north <= 90.0 and -180.0 <= west < east <= 180.0):
        raise ValueError(
            f"grid '{spec.name}' footprint ({west}, {south}, {east}, {north}) "
            f"exceeds WGS84 bounds [-180, 180] x [-90, 90]"
        )


def _validate_physical_cell_bounds(cell: CellResult, *, label: str) -> None:
    """Refuse negative wind/AEP or out-of-[0, 1] capacity factors (#2911)."""
    if float(cell.ws150_mean) < 0.0:
        raise ValueError(
            f"{label} has negative ws150_mean {cell.ws150_mean!r}; wind speed must be >= 0"
        )
    cf = float(cell.capacity_factor)
    if cf < 0.0 or cf > 1.0:
        raise ValueError(
            f"{label} has capacity_factor {cell.capacity_factor!r} outside [0.0, 1.0]"
        )
    if float(cell.aep_per_turbine_gwh) < 0.0:
        raise ValueError(
            f"{label} has negative aep_per_turbine_gwh {cell.aep_per_turbine_gwh!r}"
        )


def assemble_grids(
    cells: List[CellResult], n: int
) -> Dict[str, npt.NDArray[np.float32]]:
    """Reshape row-major per-cell results into ``n×n`` float32 arrays per variable."""
    if type(n) is not int or n < 2:
        raise ValueError(f"grid n must be an int >= 2, got {n!r}")
    if len(cells) != n * n:
        raise ValueError(f"expected {n * n} cells for a {n}x{n} grid, got {len(cells)}")
    for idx, cell in enumerate(cells):
        if not isinstance(cell, CellResult):
            raise ValueError(f"cell {idx} is not a CellResult")
        for field in ("ws150_mean", "capacity_factor", "aep_per_turbine_gwh"):
            if not _real_finite(getattr(cell, field)):
                raise ValueError(f"cell {idx} has a non-finite or non-numeric {field}")
        _validate_physical_cell_bounds(cell, label=f"cell {idx}")
    with np.errstate(over="ignore"):
        ws = np.array([c.ws150_mean for c in cells], dtype=np.float32).reshape(n, n)
        cf = np.array([c.capacity_factor for c in cells], dtype=np.float32).reshape(
            n, n
        )
        aep = np.array(
            [c.aep_per_turbine_gwh for c in cells], dtype=np.float32
        ).reshape(n, n)
    grids: Dict[str, npt.NDArray[np.float32]] = {
        "ws150_mean": ws,
        "capacity_factor": cf,
        "aep_per_turbine": aep,
    }
    for field_name, grid in grids.items():
        if not np.all(np.isfinite(grid)):
            raise ValueError(
                f"assembled field '{field_name}' overflowed float32 to non-finite values"
            )
    return grids


def order_cell_results(cells: Iterable[CellResult], spec: GridSpec) -> List[CellResult]:
    """Validate native cell results against ``spec`` and return them row-major.

    :func:`assemble_grids` reshapes by list position only, so a provider that returns
    the right number of results for the wrong places, or the right places in another
    order, would otherwise produce a spatially wrong raster. This check sits at the
    acquisition boundary (#2248 increment C) and requires that:

    - ``spec`` is a ``native`` grid with valid WGS84 bounds and every item is a
      :class:`CellResult`;
    - there are exactly ``n*n`` results (no missing or extra cells);
    - every coordinate and every variable value is a finite real number;
    - every result lies within :data:`CELL_COORDINATE_TOLERANCE_FRACTION` × ``cell_deg``
      of one expected :meth:`GridSpec.cell_centers` coordinate, and no two results
      claim the same centre.

    Results that pass — including physical domain bounds (``ws150_mean >= 0.0``,
    ``capacity_factor`` in ``[0.0, 1.0]``, and ``aep_per_turbine_gwh >= 0.0``) —
    are returned unchanged in the documented row-major order (north→south, then
    west→east). A same-length input in another order is therefore mapped by its
    coordinates, deterministically; anything else raises :class:`ValueError`.
    """
    if spec.mode != "native":
        raise ValueError(
            f"grid '{spec.name}': cell results are validated for native grids only"
        )
    validate_wgs84_bounds(spec)
    items = list(cells)
    expected = spec.n * spec.n
    if len(items) != expected:
        raise ValueError(
            f"grid '{spec.name}': expected {expected} cell results for a "
            f"{spec.n}x{spec.n} grid, got {len(items)}"
        )

    half = spec.span_deg / 2.0
    north_lat = spec.center_lat + half - 0.5 * spec.cell_deg
    west_lon = spec.center_lon - half + 0.5 * spec.cell_deg
    tolerance = CELL_COORDINATE_TOLERANCE_FRACTION * spec.cell_deg
    centers = spec.cell_centers()
    slots: List[Optional[CellResult]] = [None] * expected

    for position, cell in enumerate(items):
        if not isinstance(cell, CellResult):
            raise ValueError(
                f"grid '{spec.name}': result {position} is not a CellResult"
            )
        for field in (
            "lat",
            "lon",
            "ws150_mean",
            "capacity_factor",
            "aep_per_turbine_gwh",
        ):
            if not _real_finite(getattr(cell, field)):
                raise ValueError(
                    f"grid '{spec.name}': result {position} has a non-finite "
                    f"or non-numeric {field}"
                )
        _validate_physical_cell_bounds(
            cell, label=f"grid '{spec.name}': result {position}"
        )
        row = round((north_lat - float(cell.lat)) / spec.cell_deg)
        col = round((float(cell.lon) - west_lon) / spec.cell_deg)
        if not (0 <= row < spec.n and 0 <= col < spec.n):
            raise ValueError(
                f"grid '{spec.name}': result {position} at "
                f"({cell.lat}, {cell.lon}) is not a requested cell centre"
            )
        index = row * spec.n + col
        exp_lat, exp_lon = centers[index]
        if (
            abs(float(cell.lat) - exp_lat) > tolerance
            or abs(float(cell.lon) - exp_lon) > tolerance
        ):
            raise ValueError(
                f"grid '{spec.name}': result {position} at "
                f"({cell.lat}, {cell.lon}) is not a requested cell centre"
            )
        if slots[index] is not None:
            raise ValueError(
                f"grid '{spec.name}': more than one result for cell centre "
                f"({exp_lat}, {exp_lon})"
            )
        slots[index] = cell

    # len(items) == len(slots) and no slot is filled twice, so every slot is filled.
    return [cell for cell in slots if cell is not None]


def spatial_representativeness(
    cells: List[CellResult],
    n: int,
    *,
    spread_tol_pct: float = 15.0,
    deviation_tol_pct: float = 8.0,
) -> Dict[str, Any]:
    """Is the site's ERA5 cell REPRESENTATIVE of its neighbourhood? (WIND-10, #484).

    A single-cell assessment silently assumes the site cell typifies the surrounding
    resource. On a steep wind gradient (coastline, ridge) that can bias the AEP. Given an
    ``n×n`` (odd ``n``) neighbourhood of ``CellResult`` cells, this computes the hub-height
    wind-speed SPREAD across the neighbourhood ``100*(max-min)/mean`` and the centre cell's
    DEVIATION from the neighbourhood mean ``100*(centre-mean)/mean``, and flags
    ``representative`` when both are within tolerance. It is a read-only diagnostic — it does
    NOT alter the AEP; a fired flag is a prompt to review siting/measurement, not an automatic
    adjustment.
    """
    if type(n) is not int or n < 1:
        raise ValueError(f"grid n must be a positive int, got {n!r}")
    if len(cells) != n * n:
        raise ValueError(f"expected {n * n} cells for a {n}x{n} grid, got {len(cells)}")
    if n % 2 == 0:
        raise ValueError(
            f"need an odd grid size for a well-defined centre cell, got n={n}"
        )
    if not _real_finite(spread_tol_pct) or float(spread_tol_pct) < 0.0:
        raise ValueError(
            f"spread_tol_pct must be a finite number >= 0, got {spread_tol_pct!r}"
        )
    if not _real_finite(deviation_tol_pct) or float(deviation_tol_pct) < 0.0:
        raise ValueError(
            f"deviation_tol_pct must be a finite number >= 0, got {deviation_tol_pct!r}"
        )
    for idx, cell in enumerate(cells):
        if not isinstance(cell, CellResult) or not _real_finite(cell.ws150_mean):
            raise ValueError(
                f"cell {idx} must be a CellResult with finite numeric ws150_mean"
            )
    arr = np.asarray([float(c.ws150_mean) for c in cells], dtype=float)
    center_ws = float(arr[(n // 2) * n + (n // 2)])
    with np.errstate(over="ignore", invalid="ignore"):
        nbhd_mean = float(arr.mean())
        arr_min = float(arr.min())
        arr_max = float(arr.max())
    if not all(math.isfinite(v) for v in (center_ws, nbhd_mean, arr_min, arr_max)):
        raise ValueError(
            "neighbourhood wind-speed statistics overflowed to non-finite values"
        )
    if nbhd_mean <= 0.0:
        raise ValueError(
            "neighbourhood mean wind speed must be > 0 to assess representativeness"
        )
    with np.errstate(over="ignore", invalid="ignore"):
        spread_pct = 100.0 * (arr_max - arr_min) / nbhd_mean
        deviation_pct = 100.0 * (center_ws - nbhd_mean) / nbhd_mean
    if not math.isfinite(spread_pct) or not math.isfinite(deviation_pct):
        raise ValueError(
            "neighbourhood representativeness metrics overflowed to non-finite values"
        )
    return {
        "assessed": True,
        "n_cells": n * n,
        "center_ws150_ms": round(center_ws, 4),
        "neighbourhood_mean_ws150_ms": round(nbhd_mean, 4),
        "spread_pct": round(spread_pct, 4),
        "center_deviation_pct": round(deviation_pct, 4),
        "spread_tol_pct": float(spread_tol_pct),
        "deviation_tol_pct": float(deviation_tol_pct),
        "representative": bool(
            spread_pct <= float(spread_tol_pct)
            and abs(deviation_pct) <= float(deviation_tol_pct)
        ),
    }


def validate_downscale_footprint(coarse_spec: GridSpec, fine_spec: GridSpec) -> None:
    """Require the whole target cell footprint to lie inside its native source.

    The outer cell edges, not the convex hull of the source cell centres, define
    the footprint. A four-ULP boundary tolerance permits arithmetic round-off
    only; it is not a geographic buffer. This check does not certify a measured
    sub-grid field or any physical limits on interpolated values.
    """
    validate_wgs84_bounds(coarse_spec)
    validate_wgs84_bounds(fine_spec)
    coarse = coarse_spec.bbox()
    fine = fine_spec.bbox()

    def outside(inner: float, outer: float, lower: bool) -> bool:
        tolerance = 4 * math.ulp(max(1.0, abs(inner), abs(outer)))
        excess = outer - inner if lower else inner - outer
        return excess > tolerance

    if any(
        outside(target, source, index < 2)
        for index, (target, source) in enumerate(zip(fine, coarse, strict=True))
    ):
        raise ValueError(
            f"fine grid '{fine_spec.name}' footprint lies outside "
            f"native source '{coarse_spec.name}' footprint"
        )


def downscale_bilinear(
    coarse: Dict[str, npt.NDArray[np.float32]],
    coarse_spec: GridSpec,
    fine_spec: GridSpec,
) -> Dict[str, npt.NDArray[np.float32]]:
    """Bilinearly interpolate each coarse field onto the fine grid's cell centres.

    The fine grid's complete footprint must lie within the coarse footprint.
    Query coordinates outside the convex hull of the coarse cell centres (i.e. in
    the outer half-cell rim of the coarse footprint) are clamped to the coarse
    cell-centre hull rather than linearly extrapolated (#2911), preserving the
    bilinear maximum principle and preventing unphysical overshoot (such as
    ``capacity_factor > 1.0`` or negative wind speeds). Known physical variables
    additionally enforce domain bounds (``capacity_factor`` in ``[0.0, 1.0]``,
    ``ws150_mean >= 0.0``, ``aep_per_turbine >= 0.0``). The result is a smooth
    ERA5 *downscale* (gradient inherited from the 0.25° field), NOT a measured sub-grid
    observation — the GIS export stamps this in provenance.

    Args:
        coarse: ``{variable: n×n array}`` from :func:`assemble_grids` (north-up rows).
        coarse_spec: The coarse grid's spec (provides cell-centre coordinates).
        fine_spec: The (tighter, centred) fine grid to interpolate onto.

    Returns:
        ``{variable: m×m array}`` on the fine grid (north-up rows), float32.
    """
    validate_downscale_footprint(coarse_spec, fine_spec)
    if not coarse:
        raise ValueError("coarse grid mapping must not be empty")

    expected_shape = (coarse_spec.n, coarse_spec.n)
    for var, grid in coarse.items():
        if isinstance(grid, np.ma.MaskedArray):
            raise ValueError(f"coarse field '{var}' must not be a MaskedArray")
        arr = np.asarray(grid)
        if arr.dtype.kind not in ("i", "u", "f"):
            raise ValueError(
                f"coarse field '{var}' must have a real numeric dtype, got {arr.dtype}"
            )
        if arr.ndim != 2 or arr.shape != expected_shape:
            raise ValueError(
                f"coarse field '{var}' must have shape {expected_shape}, got {arr.shape}"
            )
        if not np.all(np.isfinite(arr)):
            raise ValueError(f"coarse field '{var}' contains non-finite values")
        if var == "ws150_mean" and bool(np.any(arr < 0.0)):
            raise ValueError(
                "coarse field 'ws150_mean' contains negative wind speeds (< 0.0)"
            )
        if var == "capacity_factor" and bool(np.any((arr < 0.0) | (arr > 1.0))):
            raise ValueError(
                "coarse field 'capacity_factor' must lie within physical bounds [0.0, 1.0]"
            )
        if var in ("aep_per_turbine", "aep_per_turbine_gwh") and bool(
            np.any(arr < 0.0)
        ):
            raise ValueError(f"coarse field '{var}' must be >= 0.0")

    from scipy.interpolate import RegularGridInterpolator

    half = coarse_spec.span_deg / 2.0
    # Coarse cell-centre coordinates. Rows run north→south, so latitudes descend.
    clats_desc = np.array(
        [
            coarse_spec.center_lat + half - (i + 0.5) * coarse_spec.cell_deg
            for i in range(coarse_spec.n)
        ]
    )
    clons = np.array(
        [
            coarse_spec.center_lon - half + (j + 0.5) * coarse_spec.cell_deg
            for j in range(coarse_spec.n)
        ]
    )
    lat_asc = clats_desc[::-1]  # RegularGridInterpolator needs strictly ascending axes
    fine_pts = np.array(fine_spec.cell_centers(), dtype=float)  # (m*m, 2) as (lat, lon)
    clamped_pts = np.column_stack(
        (
            np.clip(fine_pts[:, 0], float(lat_asc[0]), float(lat_asc[-1])),
            np.clip(fine_pts[:, 1], float(clons[0]), float(clons[-1])),
        )
    )

    out: Dict[str, npt.NDArray[np.float32]] = {}
    for var, grid in coarse.items():
        grid_asc = np.asarray(grid, dtype=float)[::-1, :]  # ascending-lat order
        interp = RegularGridInterpolator(
            (lat_asc, clons),
            grid_asc,
            method="linear",
            bounds_error=True,
        )
        with np.errstate(over="ignore"):
            vals = np.asarray(interp(clamped_pts), dtype=np.float32).reshape(
                fine_spec.n, fine_spec.n
            )
        if not np.all(np.isfinite(vals)):
            raise ValueError(f"interpolated field '{var}' produced non-finite values")
        if var == "capacity_factor":
            vals = np.clip(vals, np.float32(0.0), np.float32(1.0))
        elif var in ("ws150_mean", "aep_per_turbine", "aep_per_turbine_gwh"):
            vals = np.maximum(vals, np.float32(0.0))
        out[var] = vals
    return out


def fetch_cell_results(
    spec: GridSpec,
    base_request: Any,
) -> List[CellResult]:  # pragma: no cover - exercised only via a live CDS fetch
    """Sample the ERA5 point pipeline at each grid-cell centre (LIVE CDS).

    Reuses ``retrieve_era5_timeseries`` → ``build_hub_height_series`` →
    ``compute_site_aep`` per cell (so the Weibull/power-curve/loss physics is the same
    as the canonical site AEP). One ERA5 download per cell — slow; NOT run in CI.

    Args:
        spec: The grid to sample (``mode="native"``).
        base_request: A ``wind_resource.era5_retrieval.ERA5RequestConfig`` providing the
            turbine model, hub height, period and output dir; its lat/lon are replaced
            per cell.

    Returns:
        Row-major list of :class:`CellResult`, one per cell centre.
    """
    from wind_resource.era5_retrieval import (
        build_hub_height_series,
        compute_site_aep,
        retrieve_era5_timeseries,
    )

    if spec.mode != "native":
        raise ValueError(
            "fetch_cell_results requires a 'native' grid; downscale the fine grid"
        )
    validate_wgs84_bounds(spec)

    results: List[CellResult] = []
    raw_num_turbines = getattr(base_request, "num_turbines", None)
    if (
        raw_num_turbines is None
        or isinstance(raw_num_turbines, bool)
        or int(raw_num_turbines) <= 0
    ):
        raise ValueError(
            "fetch_cell_results requires base_request.num_turbines to be a positive integer"
        )
    n_turb = int(raw_num_turbines)
    for lat, lon in spec.cell_centers():
        cfg = replace(
            base_request,
            latitude=lat,
            longitude=lon,
            project_name=f"{base_request.project_name}_{spec.name}_{lat:.3f}_{lon:.3f}",
        )
        nc_path = retrieve_era5_timeseries(cfg)
        series = build_hub_height_series(nc_path, cfg)
        aep = compute_site_aep(series, cfg)
        results.append(
            CellResult(
                lat=lat,
                lon=lon,
                ws150_mean=float(aep["mean_ws_hub_ms"]),
                capacity_factor=float(aep["capacity_factor_p50"]),
                aep_per_turbine_gwh=round(float(aep["net_aep_p50_gwh"]) / n_turb, 3),
            )
        )
    return results
