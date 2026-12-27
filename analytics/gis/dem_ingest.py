"""DEM ingest + terrain derivatives for the site bbox (issue #829, epic #827).

Load a **Copernicus GLO-30** (30 m) digital elevation model — SRTM 1-arcsec as the
documented fallback — from a LOCAL GeoTIFF, clip it to a config bounding box, and derive
**slope, aspect and hillshade** layers with numpy (Horn's 1981 3x3 kernel — the same
math GDAL's ``gdaldem`` uses). Each of the four layers (elevation, slope, aspect,
hillshade) is written back out as a provenance-stamped GeoTIFF plus a
``DataLake_Manifest_All.json`` entry, reusing the issue-#20 exporter helpers.

This is the terrain foundation the RIX ruggedness diagnostic (#831) and the
slope-threshold siting mask (#833) consume, so the slope layer (degrees, north-up,
same grid as the elevation input) is kept clean and directly reusable.

Slope is physically correct BY DEFAULT — no manual tuning. For a geographic-CRS DEM
(degree spacing, e.g. EPSG:4326 — GLO-30's native grid) the pixel size is auto-converted
to metres with latitude-aware per-axis factors before Horn's slope; a projected (metre)
DEM uses its raw spacing. An explicit ``z_factor`` remains as an override (see
:func:`derive_terrain_layers`).

CASPER: ``rasterio`` is an optional ``[gis]`` dependency, guarded at call time via
:func:`analytics.gis.geotiff_export._require_rasterio` (so the base finance install never
needs GDAL). CCCDIR / config-first (ARCH-01): the DEM path, bbox, sun azimuth/altitude,
z-factor, output dir, manifest path and CRS are all config/arg-supplied — nothing about a
particular site or tile is hardcoded here. KPI-neutral: a pure GIS layer, not wired into
the finance pipeline.
"""

from __future__ import annotations

import logging
import math
import numbers
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import numpy as np

from analytics.gis.geotiff_export import (
    DEFAULT_CRS,
    BBox,
    _require_rasterio,
    append_manifest,
    build_manifest_entry,
    write_geotiff,
)

logger = logging.getLogger(__name__)

#: DEM sources this ingester records in provenance. GLO-30 is the primary; SRTM the
#: documented fallback (issue #829). The value is recorded verbatim in the ``.prov.json``
#: sidecar so a downstream reader (RIX #831, siting mask #833) knows which DEM it is on.
DEM_SOURCES = {
    "glo30": "Copernicus GLO-30 DEM",
    "srtm": "SRTM 1-arcsec",
}
DEFAULT_DEM_SOURCE = "glo30"

#: Default sun geometry for the hillshade (a conventional NW illumination). Overridable
#: from config so a site can request its own azimuth/altitude.
DEFAULT_SUN_AZIMUTH_DEG = 315.0
DEFAULT_SUN_ALTITUDE_DEG = 45.0

#: Terrain layers this module derives, in a stable order.
TERRAIN_VARIABLES: Tuple[str, ...] = ("elevation", "slope", "aspect", "hillshade")

#: Metres per degree of latitude (WGS84 mean; ~constant with latitude). Used to convert a
#: geographic-CRS DEM's north-south pixel spacing to metres before Horn's slope so the
#: slope is physically correct for a degree-spaced tile (GLO-30's native grid) with no
#: manual tuning.
METRES_PER_DEG_LAT = 110540.0

#: Metres per degree of longitude at the equator (WGS84). The east-west pixel spacing is
#: scaled by ``cos(mean_latitude)`` because meridians converge toward the poles.
METRES_PER_DEG_LON_EQUATOR = 111320.0


def _pixel_size_deg(bbox: BBox, nrows: int, ncols: int) -> Tuple[float, float]:
    """Return ``(dx, dy)`` pixel size in bbox units from the north-up affine.

    ``dx`` is the west-east cell width, ``dy`` the north-south cell height; both positive.
    """
    west, south, east, north = bbox
    dx = (east - west) / float(ncols)
    dy = (north - south) / float(nrows)
    return dx, dy


def _degrees_to_metres_pixel_size(
    dx_deg: float, dy_deg: float, mean_lat_deg: float
) -> Tuple[float, float]:
    """Convert degree pixel spacing to metres using latitude-aware per-axis factors.

    ``dx_m = dx_deg * 111320 * cos(mean_lat)`` (longitude spacing shrinks toward the poles);
    ``dy_m = dy_deg * 110540`` (latitude spacing is ~constant). This makes Horn's slope
    physically correct for a geographic-CRS (degree-spaced) DEM such as native GLO-30.
    """
    mean_lat_rad = math.radians(mean_lat_deg)
    dx_m = dx_deg * METRES_PER_DEG_LON_EQUATOR * math.cos(mean_lat_rad)
    dy_m = dy_deg * METRES_PER_DEG_LAT
    return dx_m, dy_m


def _horn_gradients(
    z: np.ndarray, dx: float, dy: float
) -> Tuple[np.ndarray, np.ndarray]:
    """Horn's 1981 3x3 finite-difference gradients of a north-up elevation grid.

    ``z`` is row-0 == north (top). Returns ``(dz_dx, dz_dy)`` where ``dz_dx`` increases
    to the east and ``dz_dy`` increases to the north — matching ``gdaldem``'s convention.
    Edges use replicated padding (``np.pad(mode="edge")``) so the output keeps the input
    shape without introducing spurious boundary slopes.
    """
    p = np.pad(z.astype("float64"), 1, mode="edge")
    # 3x3 neighbourhood (a b c / d e f / g h i); row index increases southward.
    a = p[:-2, :-2]
    b = p[:-2, 1:-1]
    c = p[:-2, 2:]
    d = p[1:-1, :-2]
    f = p[1:-1, 2:]
    g = p[2:, :-2]
    h = p[2:, 1:-1]
    i = p[2:, 2:]

    dz_dx = ((c + 2.0 * f + i) - (a + 2.0 * d + g)) / (8.0 * dx)
    # Row index increases southward, so a positive northward gradient is (top - bottom).
    dz_dy = ((a + 2.0 * b + c) - (g + 2.0 * h + i)) / (8.0 * dy)
    return dz_dx, dz_dy


def slope_aspect_hillshade(
    elevation: np.ndarray,
    dx: float,
    dy: float,
    *,
    z_factor: float = 1.0,
    sun_azimuth_deg: float = DEFAULT_SUN_AZIMUTH_DEG,
    sun_altitude_deg: float = DEFAULT_SUN_ALTITUDE_DEG,
) -> Dict[str, np.ndarray]:
    """Derive slope (deg), aspect (deg) and hillshade (0-255) from an elevation grid.

    Args:
        elevation: 2-D north-up elevation grid (row 0 == north).
        dx: West-east pixel size in the SAME units as ``elevation`` values (so slope is
            dimensionless before ``atan``; e.g. for a projected DEM both are metres).
        dy: North-south pixel size, same units.
        z_factor: Vertical exaggeration / unit-conversion factor applied to elevation
            before the gradient (GDAL's ``-z`` — e.g. to reconcile degree-spaced pixels
            with metre elevations). Defaults to 1.0 (no scaling).
        sun_azimuth_deg: Illumination azimuth, degrees clockwise from north.
        sun_altitude_deg: Illumination altitude above the horizon, degrees.

    Returns:
        ``{"slope": deg, "aspect": deg, "hillshade": 0-255}`` — each the same shape as
        ``elevation``. Slope is ``atan(sqrt((dz/dx)^2 + (dz/dy)^2))`` in degrees; a flat
        cell has slope 0 and (by GDAL convention) aspect ``-1``. Aspect is degrees
        clockwise from north (the downslope-facing direction). Hillshade is the standard
        Lambertian shaded relief.
    """
    for param_name, param_val, must_be_pos in (
        ("dx", dx, True),
        ("dy", dy, True),
        ("z_factor", z_factor, True),
        ("sun_azimuth_deg", sun_azimuth_deg, False),
        ("sun_altitude_deg", sun_altitude_deg, False),
    ):
        if (
            _is_bool_scalar(param_val)
            or not isinstance(param_val, numbers.Real)
            or not math.isfinite(float(param_val))
            or (must_be_pos and float(param_val) <= 0.0)
        ):
            raise ValueError(
                f"{param_name} must be a {'positive ' if must_be_pos else ''}finite real "
                f"number (not bool), got {param_val!r}"
            )
    z = np.asarray(elevation, dtype="float64") * float(z_factor)
    if z.ndim != 2:
        raise ValueError(f"expected a 2-D elevation grid, got shape {z.shape}")

    dz_dx, dz_dy = _horn_gradients(z, float(dx), float(dy))

    grad = np.hypot(dz_dx, dz_dy)
    slope_rad = np.arctan(grad)
    slope_deg = np.degrees(slope_rad)

    # Aspect: compass bearing (deg clockwise from north) the slope faces. _horn_gradients
    # defines dz_dy positive northward, whereas GDAL's atan2(dz_dy_south, -dz_dx) convention
    # defines dz_dy positive southward (-dz_dy): aspect = 90 - atan2(-dz_dy, -dz_dx) mod 360.
    aspect = np.mod(90.0 - np.degrees(np.arctan2(-dz_dy, -dz_dx)), 360.0)
    aspect = np.where(grad == 0.0, -1.0, aspect)

    # Standard Lambertian hillshade (GDAL formula), clamped to 0-255.
    zenith_rad = math.radians(90.0 - float(sun_altitude_deg))
    azimuth_rad = math.radians(360.0 - float(sun_azimuth_deg) + 90.0)
    aspect_rad = np.arctan2(-dz_dy, -dz_dx)
    shaded = math.cos(zenith_rad) * np.cos(slope_rad) + math.sin(zenith_rad) * np.sin(
        slope_rad
    ) * np.cos(azimuth_rad - aspect_rad)
    hillshade = np.clip(255.0 * shaded, 0.0, 255.0)

    return {
        "slope": slope_deg.astype("float32"),
        "aspect": aspect.astype("float32"),
        "hillshade": hillshade.astype("float32"),
    }


def _is_bool_scalar(value: Any) -> bool:
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _validate_finite_bbox(raw_bbox: Any, *, field: str = "bbox") -> BBox:
    """Validate ``(west, south, east, north)`` as 4 finite real non-boolean numbers."""
    if not isinstance(raw_bbox, (tuple, list)) or len(raw_bbox) != 4:
        raise ValueError(
            f"{field} must be a 4-element (west, south, east, north) sequence; "
            f"got {raw_bbox!r}"
        )
    coords: list[float] = []
    for idx, item in enumerate(raw_bbox):
        if _is_bool_scalar(item) or not isinstance(item, numbers.Real):
            raise ValueError(
                f"{field}[{idx}] must be a finite real number (not bool); got {item!r}"
            )
        val = float(item)
        if not math.isfinite(val):
            raise ValueError(f"{field}[{idx}] must be finite; got {item!r}")
        coords.append(val)
    west, south, east, north = coords[0], coords[1], coords[2], coords[3]
    if west >= east or south >= north:
        raise ValueError(
            f"{field} must be (west, south, east, north) with west<east and south<north, "
            f"got {raw_bbox!r}"
        )
    return (west, south, east, north)


def load_dem(
    path: str | Path,
    bbox: BBox | None = None,
    *,
    dst_crs: str | None = None,
) -> Tuple[np.ndarray, BBox, bool]:
    """Load a local DEM GeoTIFF, optionally warping to ``dst_crs`` and clipping to ``bbox``.

    NEVER fetches from the network — the DEM tile is a LOCAL config/arg path (mosaicing of
    remote tiles happens out of band; this ingester consumes an already-local file). When
    ``bbox`` is ``None`` the full raster extent is returned. When ``dst_crs`` is provided
    and differs from the source raster CRS, continuous elevation pixels are genuinely
    warped with ``Resampling.bilinear`` (#2911) rather than re-tagged in place.

    Args:
        path: Local ``.tif`` DEM path.
        bbox: Optional ``(west, south, east, north)`` clip window (in ``dst_crs`` when
            ``dst_crs`` is supplied, otherwise in the DEM's native CRS).
        dst_crs: Optional target CRS string (e.g. ``"EPSG:4326"``).

    Returns:
        ``(elevation, bbox, is_geographic)`` — the north-up elevation grid, its achieved
        bbox in the output CRS, and whether the output CRS is geographic.
    """
    rasterio = _require_rasterio()
    from rasterio.crs import CRS
    from rasterio.errors import WindowError
    from rasterio.transform import from_bounds as transform_from_bounds
    from rasterio.warp import (
        Resampling,
        calculate_default_transform,
        reproject,
        transform_bounds,
    )
    from rasterio.windows import Window
    from rasterio.windows import from_bounds as window_from_bounds

    validated_bbox = _validate_finite_bbox(bbox) if bbox is not None else None

    with rasterio.open(path) as src:
        src_crs = src.crs
        target_crs = CRS.from_string(dst_crs) if dst_crs is not None else src_crs
        if dst_crs is not None and src_crs is None:
            raise ValueError(
                f"DEM GeoTIFF {path} has no CRS; cannot verify or warp to {dst_crs!r}"
            )

        reprojecting = (
            src_crs is not None and target_crs is not None and src_crs != target_crs
        )
        if not reprojecting:
            eff_crs = target_crs if target_crs is not None else src_crs
            is_geographic = bool(eff_crs is not None and eff_crs.is_geographic)
            if validated_bbox is None:
                raw_arr = src.read(1)
                b = src.bounds
                out_bbox = _validate_finite_bbox(
                    (b.left, b.bottom, b.right, b.top), field="DEM bounds"
                )
            else:
                west, south, east, north = validated_bbox
                window = (
                    window_from_bounds(
                        west, south, east, north, transform=src.transform
                    )
                    .round_offsets()
                    .round_lengths()
                )
                try:
                    window = window.intersection(Window(0, 0, src.width, src.height))
                except WindowError as exc:
                    raise ValueError(
                        f"requested bbox {validated_bbox!r} does not overlap DEM extent"
                    ) from exc
                raw_arr = src.read(1, window=window)
                if raw_arr.size == 0:
                    raise ValueError(
                        f"requested bbox {validated_bbox!r} produced an empty DEM window"
                    )
                win_transform = src.window_transform(window)
                nrows, ncols = raw_arr.shape
                w, n = win_transform @ (0, 0)
                e, s = win_transform @ (ncols, nrows)
                out_bbox = _validate_finite_bbox(
                    (w, s, e, n), field="clipped DEM bounds"
                )
            arr_f32 = np.asarray(raw_arr, dtype="float32")
            if src.nodata is not None and not math.isnan(float(src.nodata)):
                arr_f32 = np.where(raw_arr == src.nodata, np.float32("nan"), arr_f32)
            return arr_f32, out_bbox, is_geographic

        if src_crs is None or target_crs is None:  # pragma: no cover - guarded above
            raise ValueError("missing CRS for DEM warp")
        is_geographic = bool(target_crs.is_geographic)
        full_dst_transform, full_cols, full_rows = calculate_default_transform(
            src_crs, target_crs, src.width, src.height, *src.bounds
        )
        if validated_bbox is None:
            dst_cols_i = max(1, int(full_cols))
            dst_rows_i = max(1, int(full_rows))
            dst_arr = np.full((dst_rows_i, dst_cols_i), float("nan"), dtype="float32")
            reproject(
                source=rasterio.band(src, 1),
                destination=dst_arr,
                src_transform=src.transform,
                src_crs=src_crs,
                dst_transform=full_dst_transform,
                dst_crs=target_crs,
                src_nodata=src.nodata,
                dst_nodata=float("nan"),
                resampling=Resampling.bilinear,
            )
            w, n = full_dst_transform @ (0, 0)
            e, s = full_dst_transform @ (dst_cols_i, dst_rows_i)
            return (
                dst_arr,
                _validate_finite_bbox((w, s, e, n), field="warped DEM bounds"),
                is_geographic,
            )

        west, south, east, north = validated_bbox
        full_tgt_bounds = transform_bounds(src_crs, target_crs, *src.bounds)
        t_w = max(west, full_tgt_bounds[0])
        t_s = max(south, full_tgt_bounds[1])
        t_e = min(east, full_tgt_bounds[2])
        t_n = min(north, full_tgt_bounds[3])
        if t_w >= t_e or t_s >= t_n:
            raise ValueError(
                f"requested bbox {validated_bbox!r} in {dst_crs} does not overlap "
                f"warped DEM extent {full_tgt_bounds!r}"
            )
        px_w = abs(float(full_dst_transform.a))
        px_h = abs(float(full_dst_transform.e))
        dst_cols_i = max(1, int(round((t_e - t_w) / px_w))) if px_w > 0.0 else 1
        dst_rows_i = max(1, int(round((t_n - t_s) / px_h))) if px_h > 0.0 else 1
        dst_transform = transform_from_bounds(
            t_w, t_s, t_e, t_n, dst_cols_i, dst_rows_i
        )
        dst_arr = np.full((dst_rows_i, dst_cols_i), float("nan"), dtype="float32")
        reproject(
            source=rasterio.band(src, 1),
            destination=dst_arr,
            src_transform=src.transform,
            src_crs=src_crs,
            dst_transform=dst_transform,
            dst_crs=target_crs,
            src_nodata=src.nodata,
            dst_nodata=float("nan"),
            resampling=Resampling.bilinear,
        )
        return (
            dst_arr,
            _validate_finite_bbox((t_w, t_s, t_e, t_n), field="warped DEM bounds"),
            is_geographic,
        )


def derive_terrain_layers(
    elevation: np.ndarray,
    bbox: BBox,
    *,
    is_geographic: bool = False,
    z_factor: float | None = None,
    sun_azimuth_deg: float = DEFAULT_SUN_AZIMUTH_DEG,
    sun_altitude_deg: float = DEFAULT_SUN_ALTITUDE_DEG,
) -> Dict[str, np.ndarray]:
    """Return ``{elevation, slope, aspect, hillshade}`` grids for an elevation array.

    Pixel size is derived from ``bbox`` and the array shape (north-up). The returned
    ``elevation`` is the input unchanged (float32); the three derivatives come from
    :func:`slope_aspect_hillshade`.

    Making slope physically correct BY DEFAULT — precedence:

    1. **Explicit** ``z_factor`` (not ``None``): honoured verbatim as GDAL's ``-z``
       elevation scaling, and the RAW pixel spacing is used (no auto-conversion). This is
       the escape hatch for a caller who wants full manual control.
    2. **Geographic CRS** (``is_geographic=True``, e.g. EPSG:4326 — GLO-30's native grid)
       and no explicit ``z_factor``: the degree pixel spacing is auto-converted to metres
       with latitude-aware per-axis factors (``dx_m = dx_deg·111320·cos(mean_lat)``,
       ``dy_m = dy_deg·110540``) at the tile's mean latitude, so slope is physically
       correct with no manual tuning.
    3. **Projected CRS** (``is_geographic=False``) and no explicit ``z_factor``: the raw
       spacing is already in metres, so it is used unchanged with ``z_factor=1.0``.
    """
    elev = np.asarray(elevation, dtype="float32")
    nrows, ncols = elev.shape
    dx, dy = _pixel_size_deg(bbox, nrows, ncols)

    if z_factor is None and is_geographic:
        # Auto-convert degree spacing to metres at the tile's mean latitude.
        _west, south, _east, north = bbox
        mean_lat = 0.5 * (south + north)
        dx, dy = _degrees_to_metres_pixel_size(dx, dy, mean_lat)
        effective_z_factor = 1.0
    else:
        # Explicit override, or a projected (metre) grid: keep the raw spacing.
        effective_z_factor = 1.0 if z_factor is None else z_factor

    derived = slope_aspect_hillshade(
        elev,
        dx,
        dy,
        z_factor=effective_z_factor,
        sun_azimuth_deg=sun_azimuth_deg,
        sun_altitude_deg=sun_altitude_deg,
    )
    return {"elevation": elev, **derived}


def _terrain_provenance(
    source: str,
    bbox: BBox,
    *,
    sun_azimuth_deg: float,
    sun_altitude_deg: float,
    z_factor: float | None,
    is_geographic: bool,
) -> Dict[str, Any]:
    """Build the shared provenance block for the four terrain layers."""
    src_label = DEM_SOURCES.get(source, source)
    west, south, east, north = bbox
    auto_converted = z_factor is None and is_geographic
    if auto_converted:
        slope_units_note = (
            "geographic CRS: degree pixel spacing auto-converted to metres "
            "(latitude-aware: dx=dx_deg*111320*cos(mean_lat), dy=dy_deg*110540) "
            "so slope(deg) is physically correct with no manual z_factor."
        )
    elif z_factor is not None:
        slope_units_note = f"explicit z_factor={z_factor} honoured (raw pixel spacing, no auto-conversion)."
    else:
        slope_units_note = "projected CRS: raw metre pixel spacing used for slope."
    return {
        "source": src_label,
        "method": "horn_1981_3x3_slope_aspect_hillshade",
        "note": (
            "elevation clipped from a local DEM tile; slope(deg)/aspect(deg)/hillshade "
            "derived with Horn's 3x3 kernel (same math as gdaldem). Terrain input for "
            "the RIX diagnostic (#831) and slope-threshold siting mask (#833)."
        ),
        "slope_units": slope_units_note,
        "pixel_spacing_auto_converted_to_metres": auto_converted,
        "clip_bbox": {"west": west, "south": south, "east": east, "north": north},
        "sun_azimuth_deg": sun_azimuth_deg,
        "sun_altitude_deg": sun_altitude_deg,
        "z_factor": z_factor,
    }


def run_dem_ingest(dem_cfg: Mapping[str, Any]) -> Dict[str, Any]:
    """Ingest a local DEM and write elevation/slope/aspect/hillshade GeoTIFFs + manifest.

    Config-first (ARCH-01 / CESSPIT — no silent defaults for the load-bearing fields):

    Required config keys:
        ``dem_path``: local DEM GeoTIFF.
        ``out_dir``: directory for the four output GeoTIFFs.
        ``manifest_path``: ``DataLake_Manifest_All.json`` path.

    Optional config keys (documented defaults):
        ``bbox``: ``[west, south, east, north]`` clip window (default: full DEM extent).
        ``source``: ``"glo30"`` (default) or ``"srtm"`` — provenance label only.
        ``sun_azimuth_deg`` / ``sun_altitude_deg``: hillshade sun geometry.
        ``z_factor``: OPTIONAL explicit elevation-scaling override (GDAL's ``-z``). When
            OMITTED (the default), slope is made physically correct automatically: a
            geographic-CRS DEM (degree spacing — GLO-30's native grid) has its pixel size
            auto-converted to metres (latitude-aware), while a projected DEM keeps its raw
            metre spacing. Set ``z_factor`` only to override this — it then uses the raw
            spacing and skips the auto-conversion.
        ``crs``: output CRS (default EPSG:4326).
        ``prefix``: output filename prefix (default ``"dutchbay_dem"``).
        ``dataset_name``: manifest dataset name (default ``"DutchBay/GIS/terrain"``).

    Returns:
        Summary: ``{bbox, resolution_deg, source, variables, files, manifest_path}``.
        Add-only + not wired into the finance pipeline, so KPI-neutral.
    """
    dem_path = dem_cfg["dem_path"]
    out_dir = Path(dem_cfg["out_dir"])
    manifest_path = dem_cfg["manifest_path"]

    source = str(dem_cfg.get("source", DEFAULT_DEM_SOURCE))
    crs = str(dem_cfg.get("crs", DEFAULT_CRS))
    prefix = str(dem_cfg.get("prefix", "dutchbay_dem"))
    dataset_name = str(dem_cfg.get("dataset_name", "DutchBay/GIS/terrain"))
    sun_azimuth_deg = float(dem_cfg.get("sun_azimuth_deg", DEFAULT_SUN_AZIMUTH_DEG))
    sun_altitude_deg = float(dem_cfg.get("sun_altitude_deg", DEFAULT_SUN_ALTITUDE_DEG))
    raw_z = dem_cfg.get("z_factor")
    z_factor: float | None = None if raw_z is None else float(raw_z)

    raw_bbox = dem_cfg.get("bbox")
    clip_bbox: BBox | None = (
        _validate_finite_bbox(raw_bbox) if raw_bbox is not None else None
    )

    elevation, bbox, is_geographic = load_dem(dem_path, clip_bbox, dst_crs=crs)
    grids = derive_terrain_layers(
        elevation,
        bbox,
        is_geographic=is_geographic,
        z_factor=z_factor,
        sun_azimuth_deg=sun_azimuth_deg,
        sun_altitude_deg=sun_altitude_deg,
    )

    provenance = _terrain_provenance(
        source,
        bbox,
        sun_azimuth_deg=sun_azimuth_deg,
        sun_altitude_deg=sun_altitude_deg,
        z_factor=z_factor,
        is_geographic=is_geographic,
    )

    nrows, ncols = elevation.shape
    dx, _dy = _pixel_size_deg(bbox, nrows, ncols)

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, str] = {}
    for var in TERRAIN_VARIABLES:
        tif = out_dir / f"{prefix}_{var}.tif"
        var_prov = {**provenance, "variable": var}
        write_geotiff(grids[var], bbox, tif, crs=crs, provenance=var_prov)
        paths[var] = str(tif)

    entry = build_manifest_entry(
        name=dataset_name,
        bbox=bbox,
        resolution_deg=dx,
        variables=TERRAIN_VARIABLES,
        paths=paths,
        provenance=provenance,
        crs=crs,
    )
    manifest = append_manifest(manifest_path, [entry])

    logger.info(
        "DEM ingest: wrote %d terrain layers to %s (source=%s, manifest %s)",
        len(TERRAIN_VARIABLES),
        out_dir,
        provenance["source"],
        manifest,
    )
    return {
        "bbox": list(bbox),
        "resolution_deg": dx,
        "source": provenance["source"],
        "variables": list(TERRAIN_VARIABLES),
        "files": paths,
        "manifest_path": str(manifest),
    }


def main() -> None:  # pragma: no cover - config-driven CLI (no argparse)
    """Config-driven entry point. Reads a DEM ingest YAML and runs the local ingest."""
    import json
    import os

    from omegaconf import OmegaConf

    cfg_path = os.environ.get(
        "DEM_INGEST_CONFIG", "wind_resource/config/dem_ingest.yaml"
    )
    full = OmegaConf.to_container(OmegaConf.load(cfg_path), resolve=True)
    if not isinstance(full, dict):
        raise ValueError("DEM ingest config must form a mapping")
    dem_cfg = full.get("dem", full)
    summary = run_dem_ingest(dem_cfg)
    print(json.dumps(summary, indent=2, default=str))


__all__: List[str] = [
    "DEM_SOURCES",
    "TERRAIN_VARIABLES",
    "derive_terrain_layers",
    "load_dem",
    "run_dem_ingest",
    "slope_aspect_hillshade",
]


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    main()
