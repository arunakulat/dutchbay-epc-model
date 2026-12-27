"""REM-09 (#2964) first-principles GIS physics oracles and strict validation guards.

Covers FIND-B03B-01, FIND-B03B-09, FIND-B03B-14, FIND-B03B-15, FIND-B03B-18, and
FIND-B03B-20 with closed-form geometric oracles and fail-closed negative controls.
"""

from __future__ import annotations

import json
import math
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from analytics.gis.boundary_clip import _check_coordinate_tree, clip_to_polygon
from analytics.gis.dem_ingest import run_dem_ingest, slope_aspect_hillshade
from analytics.gis.exclusion_mask import (
    build_buildable_mask,
    build_exclusion_geometry,
    build_setback_zone,
)
from analytics.gis.geotiff_export import build_manifest_entry, write_geotiff
from analytics.gis.gwa_ingest import _clip_reproject, run_gwa_ingest
from analytics.gis.landcover_roughness import export_roughness_raster
from analytics.gis.mcdm_suitability import ahp_priority_vector, normalise_criterion
from analytics.gis.pv_array_layout import _non_negative, _positive, _whole
from analytics.gis.rix import (
    assess_delta_rix,
    critical_slope_ratio_to_degrees,
    delta_rix,
    rix_at_point,
)
from analytics.gis.shadow_flicker import (
    CoastalSetbackConfig,
    ShadowFlickerConfig,
    SunPath,
    TipSetbackConfig,
    TurbineGeometry,
    flicker_grid,
    sunny_steps,
)


def _tilted_plane_dem(
    *,
    nrows: int = 9,
    ncols: int = 9,
    dx: float = 10.0,
    dy: float = 10.0,
    dz_dx_true: float,
    dz_dy_north_true: float,
    z0: float = 500.0,
) -> np.ndarray:
    """Construct an exact north-up planar DEM z(x_east, y_north).

    Row 0 is the northernmost row, so y_north = (nrows - 1 - r) * dy and x_east = c * dx.
    """
    rows = np.arange(nrows, dtype="float64")[:, None]
    cols = np.arange(ncols, dtype="float64")[None, :]
    x_east = cols * dx
    y_north = (nrows - 1 - rows) * dy
    return z0 + dz_dx_true * x_east + dz_dy_north_true * y_north


def _analytic_lambertian_hillshade(
    *,
    slope_deg: float,
    downslope_aspect_deg: float,
    sun_azimuth_deg: float,
    sun_altitude_deg: float,
) -> float:
    """Independent surface-normal dot sun-vector Lambertian hillshade oracle in [0, 255].

    Surface unit normal in (East, North, Up):
      n = (sin(slope)*sin(aspect), sin(slope)*cos(aspect), cos(slope))
    Solar unit vector in (East, North, Up):
      s = (cos(alt)*sin(az), cos(alt)*cos(az), sin(alt))
    """
    s_rad = math.radians(slope_deg)
    a_rad = math.radians(downslope_aspect_deg)
    az_rad = math.radians(sun_azimuth_deg)
    alt_rad = math.radians(sun_altitude_deg)
    nx = math.sin(s_rad) * math.sin(a_rad)
    ny = math.sin(s_rad) * math.cos(a_rad)
    nz = math.cos(s_rad)
    sx = math.cos(alt_rad) * math.sin(az_rad)
    sy = math.cos(alt_rad) * math.cos(az_rad)
    sz = math.sin(alt_rad)
    cos_theta = max(0.0, min(1.0, nx * sx + ny * sy + nz * sz))
    return 255.0 * cos_theta


@pytest.mark.parametrize(
    ("direction", "dz_dx", "dz_dy_north", "expected_aspect_deg"),
    [
        # Downslope toward North (elevation decreases northward -> dz_dy_north = -1.0)
        ("north_facing", 0.0, -1.0, 0.0),
        # Downslope toward East (elevation decreases eastward -> dz_dx = -1.0)
        ("east_facing", -1.0, 0.0, 90.0),
        # Downslope toward South (elevation increases northward -> dz_dy_north = +1.0)
        ("south_facing", 0.0, 1.0, 180.0),
        # Downslope toward West (elevation increases eastward -> dz_dx = +1.0)
        ("west_facing", 1.0, 0.0, 270.0),
        # Downslope toward North-East (45 deg bearing)
        ("northeast_facing", -1.0 / math.sqrt(2.0), -1.0 / math.sqrt(2.0), 45.0),
        # Downslope toward South-East (135 deg bearing)
        ("southeast_facing", -1.0 / math.sqrt(2.0), 1.0 / math.sqrt(2.0), 135.0),
    ],
)
def test_find_b03b_01_dem_cardinal_and_intercardinal_aspect_and_hillshade_oracles(
    direction: str,
    dz_dx: float,
    dz_dy_north: float,
    expected_aspect_deg: float,
) -> None:
    """FIND-B03B-01: North/South/East/West tilted planes match exact surface-normal oracle."""
    dem = _tilted_plane_dem(dz_dx_true=dz_dx, dz_dy_north_true=dz_dy_north)
    expected_slope_deg = math.degrees(math.atan(math.hypot(dz_dx, dz_dy_north)))

    for sun_az, sun_alt in ((0.0, 45.0), (180.0, 45.0), (315.0, 45.0), (90.0, 30.0)):
        out = slope_aspect_hillshade(
            dem,
            10.0,
            10.0,
            sun_azimuth_deg=sun_az,
            sun_altitude_deg=sun_alt,
        )
        interior_slope = float(out["slope"][4, 4])
        interior_aspect = float(out["aspect"][4, 4]) % 360.0
        interior_hs = float(out["hillshade"][4, 4])
        expected_hs = _analytic_lambertian_hillshade(
            slope_deg=expected_slope_deg,
            downslope_aspect_deg=expected_aspect_deg,
            sun_azimuth_deg=sun_az,
            sun_altitude_deg=sun_alt,
        )
        assert interior_slope == pytest.approx(expected_slope_deg, abs=1e-4), direction
        # Wraparound-safe angular comparison for 0 vs 360 deg.
        ang_err = abs(((interior_aspect - expected_aspect_deg + 180.0) % 360.0) - 180.0)
        assert ang_err < 1e-4, f"{direction}: got aspect={interior_aspect}"
        assert interior_hs == pytest.approx(
            expected_hs, abs=1e-3
        ), f"{direction} @ sun=({sun_az},{sun_alt}): got {interior_hs}, expected {expected_hs}"


def test_find_b03b_01_north_vs_south_45deg_ramp_exact_counterexample() -> None:
    """Exact FIND-B03B-01 reproduction: 45-deg N-facing ramp under North sun gives HS=255."""
    dem_north = _tilted_plane_dem(dz_dx_true=0.0, dz_dy_north_true=-1.0)
    dem_south = _tilted_plane_dem(dz_dx_true=0.0, dz_dy_north_true=1.0)

    res_n = slope_aspect_hillshade(
        dem_north, 10.0, 10.0, sun_azimuth_deg=0.0, sun_altitude_deg=45.0
    )
    res_s = slope_aspect_hillshade(
        dem_south, 10.0, 10.0, sun_azimuth_deg=0.0, sun_altitude_deg=45.0
    )
    assert float(res_n["aspect"][4, 4]) % 360.0 == pytest.approx(0.0, abs=1e-4)
    assert float(res_n["hillshade"][4, 4]) == pytest.approx(255.0, abs=1e-3)
    assert float(res_s["aspect"][4, 4]) == pytest.approx(180.0, abs=1e-4)
    assert float(res_s["hillshade"][4, 4]) == pytest.approx(0.0, abs=1e-3)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"dx": True, "dy": 10.0},
        {"dx": 10.0, "dy": -1.0},
        {"dx": float("nan"), "dy": 10.0},
        {"dx": 10.0, "dy": 10.0, "z_factor": 0.0},
        {"dx": 10.0, "dy": 10.0, "sun_azimuth_deg": float("inf")},
        {"dx": 10.0, "dy": 10.0, "sun_altitude_deg": True},
    ],
)
def test_dem_parameters_reject_bool_nan_inf_nonpositive(
    kwargs: dict[str, Any],
) -> None:
    dem = np.ones((4, 4), dtype="float32")
    dx = kwargs.pop("dx")
    dy = kwargs.pop("dy")
    with pytest.raises(ValueError):
        slope_aspect_hillshade(dem, dx, dy, **kwargs)


def test_find_b03b_09_18_20_gwa_geotiff_crs_overlap_units_and_no_affine_warnings(
    tmp_path: Path,
) -> None:
    """FIND-B03B-09, 18, 20: CRS-less refusal, overlap check, metre manifest, 0 Affine warnings."""
    rasterio = pytest.importorskip("rasterio")
    from rasterio.crs import CRS
    from rasterio.transform import from_bounds

    # 1. Invalid bbox rejected by write_geotiff and build_manifest_entry (FIND-B03B-18).
    arr = np.ones((6, 6), dtype="float32") * 7.5
    for bad_bbox in (
        (80.5, 8.0, 80.0, 8.5),  # west >= east
        (80.0, 8.5, 80.5, 8.0),  # south >= north
        (True, 8.0, 80.5, 8.5),  # bool
        (float("nan"), 8.0, 80.5, 8.5),  # NaN
    ):
        with pytest.raises(ValueError):
            write_geotiff(arr, bad_bbox, tmp_path / "bad.tif")
        with pytest.raises(ValueError):
            build_manifest_entry("g", bad_bbox, 0.01, ("ws",), {})

    # 2. Projected CRS manifest records resolution_m and resolution_units="m" (FIND-B03B-18).
    utm_bbox = (360000.0, 880000.0, 361500.0, 881500.0)
    manifest_utm = build_manifest_entry(
        "gwa_utm",
        utm_bbox,
        250.0,
        ("wind_speed_ms",),
        {"wind_speed_ms": "x.tif"},
        crs="EPSG:32644",
    )
    assert manifest_utm["gis"]["resolution_units"] == "m"
    assert manifest_utm["gis"]["resolution_m"] == pytest.approx(250.0)
    assert "resolution_deg" not in manifest_utm["gis"]

    manifest_geo = build_manifest_entry(
        "gwa_geo",
        (79.7, 8.0, 79.9, 8.2),
        0.00225,
        ("wind_speed_ms",),
        {"wind_speed_ms": "y.tif"},
        crs="EPSG:4326",
    )
    assert manifest_geo["gis"]["resolution_units"] == "deg"
    assert manifest_geo["gis"]["resolution_deg"] == pytest.approx(0.00225)
    assert "resolution_m" not in manifest_geo["gis"]

    # 3. CRS-less GeoTIFF refused by GWA and boundary_clip (FIND-B03B-09, FIND-B03B-15).
    crsless_tif = tmp_path / "crsless.tif"
    with rasterio.open(
        crsless_tif,
        "w",
        driver="GTiff",
        height=6,
        width=6,
        count=1,
        dtype="float32",
        crs=None,
        transform=from_bounds(79.7, 8.0, 79.9, 8.2, 6, 6),
    ) as dst:
        dst.write(arr, 1)

    with pytest.raises(ValueError, match="no CRS"):
        _clip_reproject(crsless_tif, (79.75, 8.05, 79.85, 8.15), "EPSG:4326")

    poly = {
        "type": "Polygon",
        "coordinates": [
            [[79.75, 8.05], [79.85, 8.05], [79.85, 8.15], [79.75, 8.15], [79.75, 8.05]]
        ],
    }
    with pytest.raises(ValueError, match="no CRS"):
        clip_to_polygon(crsless_tif, poly, tmp_path / "clipped_crsless.tif")

    # 4. Non-overlapping GWA reprojection refused cleanly (FIND-B03B-09).
    utm_src = tmp_path / "gwa_utm_src.tif"
    with rasterio.open(
        utm_src,
        "w",
        driver="GTiff",
        height=8,
        width=8,
        count=1,
        dtype="float32",
        crs=CRS.from_string("EPSG:32644"),
        transform=from_bounds(*utm_bbox, 8, 8),
    ) as dst:
        dst.write(np.ones((8, 8), dtype="float32") * 8.2, 1)

    # Disjoint EPSG:4326 bbox far in another hemisphere -> must fail closed!
    with pytest.raises(ValueError, match="does not overlap"):
        _clip_reproject(utm_src, (10.0, 50.0, 10.2, 50.2), "EPSG:4326")

    # 5. Valid ingest across DEM, GWA (projected), and landcover emits ZERO Affine warnings (FIND-B03B-20).
    geo_src = tmp_path / "dem_geo.tif"
    write_geotiff(
        _tilted_plane_dem(
            nrows=10, ncols=10, dz_dx_true=0.1, dz_dy_north_true=-0.2
        ).astype("float32"),
        (79.70, 8.00, 79.80, 8.10),
        geo_src,
        crs="EPSG:4326",
    )
    lc_src = tmp_path / "lc_geo.tif"
    with rasterio.open(
        lc_src,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        dtype="uint8",
        crs=CRS.from_string("EPSG:4326"),
        transform=from_bounds(79.70, 8.00, 79.80, 8.10, 10, 10),
    ) as dst:
        dst.write(np.full((10, 10), 30, dtype="uint8"), 1)

    gwa_manifest = tmp_path / "gwa_manifest.json"
    with warnings.catch_warnings():
        warnings.simplefilter("error", PendingDeprecationWarning)
        run_dem_ingest(
            {
                "dem_path": str(geo_src),
                "out_dir": str(tmp_path / "dem_out"),
                "manifest_path": str(tmp_path / "dem_manifest.json"),
                "bbox": [79.72, 8.02, 79.78, 8.08],
            }
        )
        run_gwa_ingest(
            {
                "bbox": [360200.0, 880200.0, 361200.0, 881200.0],
                "out_dir": str(tmp_path / "gwa_utm_out"),
                "manifest_path": str(gwa_manifest),
                "crs": "EPSG:32644",
                "layers": [
                    {
                        "name": "ws",
                        "source_path": str(utm_src),
                        "variable": "wind_speed_ms",
                    }
                ],
            }
        )
        export_roughness_raster(
            lc_src,
            tmp_path / "lc_out" / "z0.tif",
            bbox=(79.72, 8.02, 79.78, 8.08),
        )
    entries = json.loads(gwa_manifest.read_text(encoding="utf-8"))["datasets"]
    assert entries[0]["gis"]["resolution_units"] == "m"
    assert entries[0]["gis"]["resolution_m"] == pytest.approx(250.0)


def test_find_b03b_14_exclusion_rix_and_ahp_strict_guards() -> None:
    """FIND-B03B-14: Negative setbacks, NaN slope/RIX thresholds, and non-reciprocal AHP fail closed."""
    pytest.importorskip("shapely")
    from shapely.geometry import Point

    for bad_dist in (-1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            build_setback_zone([Point(0.0, 0.0)], bad_dist)
        with pytest.raises(ValueError):
            build_exclusion_geometry(
                {"dwellings": {"features": [Point(0.0, 0.0)], "distance": bad_dist}}
            )

    slope = np.array([[2.0, 8.0], [12.0, 20.0]], dtype="float32")
    for bad_slope_max in (-0.1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            build_buildable_mask(slope, (79.7, 8.0, 79.8, 8.1), slope_max=bad_slope_max)

    # RIX NaN / Inf / bool rejections.
    with pytest.raises(ValueError):
        critical_slope_ratio_to_degrees(float("nan"))
    with pytest.raises(ValueError):
        rix_at_point(slope, (1, 1), radius=float("nan"))
    with pytest.raises(ValueError):
        delta_rix(float("nan"), 0.0)
    with pytest.raises(ValueError):
        assess_delta_rix(float("nan"), 0.0)
    with pytest.raises(ValueError):
        assess_delta_rix(0.1, 0.2, threshold=float("nan"))

    # AHP non-reciprocal, non-unit diagonal, boolean, and infinite matrix rejections.
    with pytest.raises(ValueError, match="reciprocal"):
        ahp_priority_vector(np.array([[1.0, 9.0], [9.0, 1.0]]))
    with pytest.raises(ValueError, match="diagonal"):
        ahp_priority_vector(np.array([[2.0, 1.0], [1.0, 1.0]]))
    with pytest.raises(ValueError, match="finite"):
        ahp_priority_vector(np.array([[1.0, float("inf")], [0.0, 1.0]]))
    with pytest.raises(ValueError, match="boolean"):
        ahp_priority_vector(np.array([[True, True], [True, True]], dtype=bool))
    with pytest.raises(ValueError):
        normalise_criterion(slope, "benefit", True, 10.0)

    # Valid reciprocal 3x3 AHP oracle: consistent matrix a_ij = w_i / w_j recovers exact weights & CR=0.
    w_true = np.array([0.6, 0.3, 0.1])
    consistent = w_true[:, None] / w_true[None, :]
    w_est, cr, ci, lam = ahp_priority_vector(consistent)
    assert np.allclose(w_est, w_true, atol=1e-12)
    assert cr == pytest.approx(0.0, abs=1e-12)
    assert ci == pytest.approx(0.0, abs=1e-12)
    assert lam == pytest.approx(3.0, abs=1e-12)


def test_find_b03b_15_pv_layout_shadow_flicker_and_coordinate_guards(
    tmp_path: Path,
) -> None:
    """FIND-B03B-15: Reject bool/NaN scalars, duplicate UTC keys, and fractional-grid collisions."""
    for fn in (_positive, _non_negative, _whole):
        with pytest.raises(ValueError):
            fn(True, "field")
        with pytest.raises(ValueError):
            fn(np.bool_(True), "field")
        with pytest.raises(ValueError):
            fn(float("nan"), "field")

    for hub, diam in (
        (float("nan"), 120.0),
        (100.0, float("nan")),
        (float("inf"), 120.0),
        (True, 120.0),
    ):
        with pytest.raises(ValueError):
            TurbineGeometry(hub, diam)

    with pytest.raises(ValueError):
        CoastalSetbackConfig.from_mapping(
            {
                "reservation_m": float("nan"),
                "restricted_m": 100.0,
                "seaward_reference_offset_m": 0.0,
                "foundation_clearance_m": 0.0,
                "source": "test",
            }
        )
    with pytest.raises(ValueError):
        TipSetbackConfig.from_mapping({"tip_height_multiple": True, "source": "test"})

    # Duplicate UTC (month, day, hour) key in sunshine CSV fails closed.
    dup_csv = tmp_path / "tmy_dup.csv"
    dup_csv.write_text(
        "time,dni\n2021-01-01T08:00:00Z,500.0\n2022-01-01T08:00:00Z,10.0\n",
        encoding="utf-8",
    )
    sun = SunPath(
        azimuth_deg=np.array([95.0]),
        elevation_deg=np.array([25.0]),
        day_index=np.array([0], dtype=np.int64),
        n_days=1,
        utc_hour_key=np.array([10108], dtype=np.int64),
        step_minutes=60,
    )
    with pytest.raises(ValueError, match="duplicate UTC"):
        sunny_steps(sun, str(dup_csv), 120.0)

    # Sub-metre fractional grid_spacing_m produces distinct receptor node names without collision.
    cfg = ShadowFlickerConfig(
        year=2025,
        timezone="Asia/Colombo",
        time_step_minutes=60,
        min_sun_elevation_deg=3.0,
        max_shadow_distance_rotor_diameters=10.0,
        receptor_height_m=1.5,
        grid_half_width_m=0.8,
        grid_spacing_m=0.4,
        worst_case_hours_per_year_limit=30.0,
        worst_case_minutes_per_day_limit=30.0,
        expected_hours_per_year_limit=8.0,
        sunshine_dni_threshold_wm2=120.0,
        sunshine_tmy_csv=None,
        threshold_sources={
            "worst_case_hours_per_year_limit": "test",
            "worst_case_minutes_per_day_limit": "test",
            "expected_hours_per_year_limit": "test",
            "sunshine_dni_threshold_wm2": "test",
            "min_sun_elevation_deg": "test",
            "max_shadow_distance_rotor_diameters": "test",
        },
    )
    grid_nodes = flicker_grid(
        tower_en=(0.0, 0.0),
        turbine=TurbineGeometry(110.0, 150.0),
        cfg=cfg,
        sun=sun,
        sunny=None,
        operating_probability=None,
    )
    names = [r.name for r in grid_nodes]
    assert len(names) == 25
    assert len(set(names)) == 25

    # Coordinate tree rejects np.bool_ and NaN ordinates.
    with pytest.raises(ValueError):
        _check_coordinate_tree([[[np.bool_(True), 8.0], [80.0, 8.0], [80.0, 8.1]]])
    with pytest.raises(ValueError):
        _check_coordinate_tree([[[79.8, float("nan")], [80.0, 8.0], [80.0, 8.1]]])
