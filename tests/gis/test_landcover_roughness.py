"""ESA WorldCover land-cover -> z0 reclass + export tests (issue #830).

Builds a SYNTHETIC land-cover raster in-test (a few known ESA WorldCover class codes),
asserts the reclass maps each class to the expected z0, and that the z0 GeoTIFF +
``.prov.json`` sidecar (and manifest entry) are written. No network, no large files.
CASPER-skips when the ``[gis]`` extra (rasterio) is absent.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

rasterio = pytest.importorskip(
    "rasterio"
)  # CASPER: skip when the [gis] extra is absent

from analytics.gis.geotiff_export import DEFAULT_CRS  # noqa: E402
from analytics.gis.landcover_roughness import (  # noqa: E402
    DEFAULT_LANDCOVER_Z0,
    DEFAULT_Z0_FALLBACK,
    DEFAULT_Z0_TABLE_ID,
    LANDCOVER_SOURCE,
    export_roughness_raster,
    reclass_landcover_to_z0,
)

BBOX = (79.375, 7.895, 80.125, 8.645)  # ~0.75 deg box centred on Kalpitiya


def _write_synthetic_landcover(path: Path, classes: np.ndarray) -> Path:
    """Write a synthetic single-band uint8 ESA-WorldCover-style land-cover GeoTIFF."""
    from rasterio.crs import CRS
    from rasterio.transform import from_bounds

    nrows, ncols = classes.shape
    west, south, east, north = BBOX
    transform = from_bounds(west, south, east, north, ncols, nrows)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=nrows,
        width=ncols,
        count=1,
        dtype="uint8",
        crs=CRS.from_string(DEFAULT_CRS),
        transform=transform,
    ) as dst:
        dst.write(classes.astype("uint8"), 1)
    return path


def test_reclass_maps_each_class_to_expected_z0():
    # Tree cover / Grassland / Built-up / Water — four known ESA WorldCover codes.
    codes = np.array([[10, 30], [50, 80]], dtype="uint8")
    z0, unmapped = reclass_landcover_to_z0(codes)
    assert unmapped == []
    expected = np.array(
        [
            [DEFAULT_LANDCOVER_Z0[10], DEFAULT_LANDCOVER_Z0[30]],
            [DEFAULT_LANDCOVER_Z0[50], DEFAULT_LANDCOVER_Z0[80]],
        ],
        dtype="float32",
    )
    assert z0.dtype == np.float32
    assert np.array_equal(z0, expected)


def test_reclass_reports_unmapped_code_with_fallback():
    # 200 is not an ESA WorldCover class → reported as unmapped, assigned fallback z0.
    codes = np.array([[10, 200]], dtype="uint16")
    z0, unmapped = reclass_landcover_to_z0(codes)
    assert unmapped == [200]
    assert z0[0, 0] == pytest.approx(DEFAULT_LANDCOVER_Z0[10])
    assert z0[0, 1] == pytest.approx(DEFAULT_Z0_FALLBACK)


def test_reclass_config_override_replaces_default():
    # A config table (string keys, as from YAML) fully replaces the default table.
    codes = np.array([[10, 30]], dtype="uint8")
    z0, unmapped = reclass_landcover_to_z0(codes, z0_table={"10": 1.5, "30": 0.02})
    assert unmapped == []
    assert z0[0, 0] == pytest.approx(1.5)
    assert z0[0, 1] == pytest.approx(0.02)


def test_reclass_rejects_non_2d():
    with pytest.raises(ValueError):
        reclass_landcover_to_z0(np.zeros((2, 2, 2), dtype="uint8"))


def test_export_writes_z0_geotiff_and_prov_sidecar(tmp_path):
    codes = np.array([[10, 20, 30], [40, 50, 60], [80, 90, 95]], dtype="uint8")
    lc = _write_synthetic_landcover(tmp_path / "worldcover.tif", codes)

    out = tmp_path / "dutchbay_roughness_z0.tif"
    manifest = tmp_path / "DataLake_Manifest_All.json"
    summary = export_roughness_raster(lc, out, manifest_path=manifest)

    assert summary["z0_path"] == str(out)
    assert summary["unmapped_codes"] == []
    assert summary["z0_table_id"] == DEFAULT_Z0_TABLE_ID

    with rasterio.open(out) as src:
        assert src.count == 1
        assert src.dtypes[0] == "float32"
        z0 = src.read(1)
        # spot-check reclass round-trip through the GeoTIFF
        assert z0[0, 0] == pytest.approx(DEFAULT_LANDCOVER_Z0[10])
        assert z0[1, 1] == pytest.approx(DEFAULT_LANDCOVER_Z0[50])
        assert z0[2, 2] == pytest.approx(DEFAULT_LANDCOVER_Z0[95])
        # z0 raster is co-registered with the input land-cover bbox
        assert [round(b, 3) for b in src.bounds] == [round(b, 3) for b in BBOX]

    prov = json.loads(Path(f"{out}.prov.json").read_text())
    assert prov["source"] == LANDCOVER_SOURCE
    assert prov["z0_table_id"] == DEFAULT_Z0_TABLE_ID
    assert prov["z0_units"] == "metres"


def test_export_manifest_entry_written(tmp_path):
    codes = np.array([[10, 30], [50, 80]], dtype="uint8")
    lc = _write_synthetic_landcover(tmp_path / "worldcover.tif", codes)
    out = tmp_path / "z0.tif"
    manifest = tmp_path / "DataLake_Manifest_All.json"
    summary = export_roughness_raster(
        lc, out, manifest_path=manifest, manifest_name="DutchBay/GIS/roughness_z0"
    )
    assert summary["manifest_path"] == str(manifest)

    doc = json.loads(manifest.read_text())
    matching = [d for d in doc["datasets"] if d["name"] == "DutchBay/GIS/roughness_z0"]
    assert len(matching) == 1
    entry = matching[0]
    assert entry["variables"] == ["z0"]
    assert entry["gis"]["crs"] == DEFAULT_CRS
    assert entry["provenance"]["source"] == LANDCOVER_SOURCE


def test_export_config_override_recorded_in_provenance(tmp_path):
    codes = np.array([[10, 30]], dtype="uint8")
    lc = _write_synthetic_landcover(tmp_path / "worldcover.tif", codes)
    out = tmp_path / "z0.tif"
    summary = export_roughness_raster(lc, out, z0_table={"10": 0.9, "30": 0.04})
    assert summary["z0_table_id"] == "config_override"
    prov = json.loads(Path(f"{out}.prov.json").read_text())
    assert prov["z0_table_id"] == "config_override"
    with rasterio.open(out) as src:
        z0 = src.read(1)
        assert z0[0, 0] == pytest.approx(0.9)
        assert z0[0, 1] == pytest.approx(0.04)


def test_export_warps_projected_landcover_with_nearest_preserving_discrete_classes(
    tmp_path: Path,
) -> None:
    """#2911: EPSG:32644 -> EPSG:4326 warps via Resampling.nearest with zero interpolated class IDs."""
    from rasterio.crs import CRS
    from rasterio.transform import from_bounds
    from rasterio.warp import transform_bounds

    utm_crs = CRS.from_epsg(32644)
    utm_bbox = (400_000.0, 900_000.0, 402_000.0, 902_000.0)
    rows, cols = 20, 20
    # Sharp categorical step between class 10 (Tree cover, z0=0.60) and class 80 (Water, z0=0.0002).
    # Bilinear resampling would fabricate intermediate codes ~45 (unmapped -> fallback 0.03)!
    codes = np.full((rows, cols), 10, dtype="uint8")
    codes[:, cols // 2 :] = 80
    lc_utm = tmp_path / "worldcover_utm44n.tif"
    with rasterio.open(
        lc_utm,
        "w",
        driver="GTiff",
        height=rows,
        width=cols,
        count=1,
        dtype="uint8",
        crs=utm_crs,
        transform=from_bounds(*utm_bbox, cols, rows),
    ) as dst:
        dst.write(codes, 1)

    out = tmp_path / "z0_wgs84.tif"
    summary = export_roughness_raster(lc_utm, out, crs="EPSG:4326")
    expected_deg = transform_bounds(utm_crs, CRS.from_string("EPSG:4326"), *utm_bbox)

    assert summary["crs"] == "EPSG:4326"
    assert summary["unmapped_codes"] == []
    assert 79.5 < summary["bbox"][0] < 80.5 and 7.5 < summary["bbox"][1] < 8.8
    assert np.allclose(summary["bbox"], expected_deg, atol=1e-3)

    with rasterio.open(out) as src:
        assert src.crs.to_string() == "EPSG:4326"
        z0 = src.read(1)
    valid_vals = z0[np.isfinite(z0)]
    assert valid_vals.size > 0
    allowed = np.array(
        [DEFAULT_LANDCOVER_Z0[10], DEFAULT_LANDCOVER_Z0[80]], dtype="float32"
    )
    assert all(np.any(np.isclose(v, allowed, atol=1e-6)) for v in np.unique(valid_vals))


def test_clipped_projected_landcover_without_nodata_and_int32_min_edge_2911(
    tmp_path: Path,
) -> None:
    """C1-D-02 / A2926-02 / N-2926-01 / A2926-03: clipped projected warp with src.nodata=None marks out-of-extent corners NaN (never class 0), handles INT32_MIN safely, and rejects NaN/inf/bool bboxes."""
    from rasterio.crs import CRS
    from rasterio.transform import from_bounds
    from rasterio.warp import transform_bounds

    utm_crs = CRS.from_epsg(32644)
    utm_bbox = (400_000.0, 900_000.0, 402_000.0, 902_000.0)
    rows, cols = 20, 20
    codes = np.full((rows, cols), 10, dtype="uint8")
    codes[:, cols // 2 :] = 80
    lc_utm = tmp_path / "lc_nodata_none.tif"
    with rasterio.open(
        lc_utm,
        "w",
        driver="GTiff",
        height=rows,
        width=cols,
        count=1,
        dtype="uint8",
        crs=utm_crs,
        nodata=None,
        transform=from_bounds(*utm_bbox, cols, rows),
    ) as dst:
        dst.write(codes, 1)

    w_deg, s_deg, e_deg, n_deg = transform_bounds(
        utm_crs, CRS.from_string("EPSG:4326"), *utm_bbox
    )
    # Request a bbox extending slightly beyond the west edge so some target pixels fall outside source extent.
    partial_bbox = (w_deg - 0.005, s_deg + 0.002, e_deg - 0.002, n_deg - 0.002)
    out_partial = tmp_path / "z0_partial.tif"
    summary = export_roughness_raster(
        lc_utm, out_partial, bbox=partial_bbox, crs="EPSG:4326"
    )
    # Out-of-extent cells must NOT become class 0 in unmapped_codes or fallback_z0!
    assert summary["unmapped_codes"] == []
    with rasterio.open(out_partial) as src:
        z0 = src.read(1)
    valid_vals = z0[np.isfinite(z0)]
    assert valid_vals.size > 0
    allowed = np.array(
        [DEFAULT_LANDCOVER_Z0[10], DEFAULT_LANDCOVER_Z0[80]], dtype="float32"
    )
    assert all(np.any(np.isclose(v, allowed, atol=1e-6)) for v in np.unique(valid_vals))

    # INT32_MIN raster value does not underflow sentinel selection.
    i32_min = int(np.iinfo(np.int32).min)
    lc_i32 = tmp_path / "lc_i32_min.tif"
    i32_arr = np.full((8, 8), i32_min, dtype="int32")
    i32_arr[:, 4:] = 10
    with rasterio.open(
        lc_i32,
        "w",
        driver="GTiff",
        height=8,
        width=8,
        count=1,
        dtype="int32",
        crs=utm_crs,
        nodata=i32_min,
        transform=from_bounds(*utm_bbox, 8, 8),
    ) as dst:
        dst.write(i32_arr, 1)
    out_i32 = tmp_path / "z0_i32.tif"
    sum_i32 = export_roughness_raster(lc_i32, out_i32, crs="EPSG:4326")
    assert sum_i32["unmapped_codes"] == []

    for bad_bbox in (
        (float("nan"), 7.9, 80.1, 8.2),
        (79.9, float("inf"), 80.1, 8.2),
        (True, 7.9, 80.1, 8.2),
        (np.bool_(True), 7.9, 80.1, 8.2),
    ):
        with pytest.raises(ValueError, match="bbox"):
            export_roughness_raster(lc_utm, tmp_path / "bad.tif", bbox=bad_bbox)  # type: ignore[arg-type]
