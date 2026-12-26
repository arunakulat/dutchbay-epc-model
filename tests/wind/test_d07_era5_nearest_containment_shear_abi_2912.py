"""Independent TEST-01 verification suite for D-07 (#2912).

Covers:
1. Closed-form spherical Haversine nearest-(lat, lon) grid-cell selection & unique-timestamp
   enforcement across wind_resource.era5_fetcher, wind_resource.era5_retrieval, and
   scripts/process_era5_wind_data.py (including [0, 360) longitude wrap & high-latitude
   meridian convergence).
2. Site slug & ZipSlip / symlink containment + unambiguous single-.nc extraction in
   wind_resource.era5_retrieval and wind_resource.era5_fetcher.
3. Calm-hour wind-shear singularity (+/-inf and NaN -> alpha_default, never clipped to
   alpha_max/alpha_min) across all 3 ERA5 shear calculators (LESSON-01).
4. RuntimeWarning ABI promotion in wind_resource.netcdf_import_qualify and import-safe
   fail-closed ABI guard on scripts/inspect_era5.py.
5. Hostile bool / numpy.bool_ / NaN / +/-inf / out-of-range coordinate & input refusals.
"""

from __future__ import annotations

import importlib.util
import stat
import sys
import types
import warnings
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
import xarray as xr
import yaml

from analytics.netcdf_abi_guard import NetcdfAbiGuardError
from wind_resource import era5_retrieval
from wind_resource.era5_fetcher import ERA5Fetcher
from wind_resource.era5_retrieval import (
    ERA5RequestConfig,
    _extract_single_netcdf_from_zip,
    assert_unique_timestamps,
    build_hub_height_series,
    compute_bounded_wind_shear,
    ensure_confined_child,
    retrieve_era5_timeseries,
    sanitize_site_slug,
    select_nearest_era5_cell,
    validate_lat_lon,
)
from wind_resource.netcdf_import_qualify import (
    NativeImportQualificationError,
    qualify_numpy_netcdf4_imports,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PROCESS_SCRIPT = REPO_ROOT / "scripts" / "process_era5_wind_data.py"
INSPECT_SCRIPT = REPO_ROOT / "scripts" / "inspect_era5.py"


def _load_script(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_gridded_era5_nc(
    path: Path,
    *,
    lats: list[float],
    lons: list[float],
    u100_grid: np.ndarray,
    u10_grid: np.ndarray | None = None,
    times: Any | None = None,
) -> Path:
    """Write a synthetic (time, latitude, longitude) multi-cell ERA5 NetCDF."""
    n_t = u100_grid.shape[0]
    t_coord = (
        pd.date_range("2023-06-01", periods=n_t, freq="h") if times is None else times
    )
    u10_arr = u100_grid * 0.5 if u10_grid is None else u10_grid
    zeros = np.zeros_like(u100_grid, dtype="float64")
    ds = xr.Dataset(
        {
            "u10": (("time", "latitude", "longitude"), u10_arr),
            "v10": (("time", "latitude", "longitude"), zeros),
            "u100": (("time", "latitude", "longitude"), u100_grid),
            "v100": (("time", "latitude", "longitude"), zeros),
        },
        coords={
            "time": t_coord,
            "latitude": np.asarray(lats, dtype="float64"),
            "longitude": np.asarray(lons, dtype="float64"),
        },
    )
    ds.to_netcdf(path)
    return path


# ── 1. Nearest-(lat, lon) spherical cell selection & unique-timestamp enforcement ──


def test_nearest_cell_selection_across_fetcher_retrieval_and_process_script(
    tmp_path: Path,
) -> None:
    """Multi-cell 2x2 NetCDF selects the exact nearest cell with unique timestamps."""
    lats = [8.00, 8.50]
    lons = [79.50, 80.00]
    # Distinct cell signatures at (i_lat, i_lon): (0,0)=6, (0,1)=8, (1,0)=10, (1,1)=12 m/s
    base_grid = np.array([[6.0, 8.0], [10.0, 12.0]], dtype="float64")
    u100 = np.stack([base_grid, base_grid + 1.0], axis=0)  # shape (2, 2, 2)
    nc_path = _write_gridded_era5_nc(
        tmp_path / "gridded_2x2.nc", lats=lats, lons=lons, u100_grid=u100
    )

    # 1A. ERA5Fetcher._convert_netcdf_to_dataframe selects cell (1, 0) for (8.42, 79.58)
    fetcher = ERA5Fetcher(cache_dir=str(tmp_path / "fetcher_cache"))
    df_fetch = fetcher._convert_netcdf_to_dataframe(
        nc_path, target_lat=8.42, target_lon=79.58
    )
    assert len(df_fetch) == 2
    assert not pd.Index(df_fetch["timestamp"]).has_duplicates
    np.testing.assert_allclose(df_fetch["u100"].to_numpy(), [10.0, 11.0])

    # Responsiveness guard: moving target to (8.05, 79.95) selects cell (0, 1) -> [8.0, 9.0]
    df_fetch_se = fetcher._convert_netcdf_to_dataframe(
        nc_path, target_lat=8.05, target_lon=79.95
    )
    np.testing.assert_allclose(df_fetch_se["u100"].to_numpy(), [8.0, 9.0])

    # Multi-cell NetCDF without target coordinates fails closed rather than flattening 4x rows.
    with pytest.raises(ValueError, match="requires target_lat and target_lon"):
        fetcher._convert_netcdf_to_dataframe(nc_path)
    with pytest.raises(ValueError, match="supplied together"):
        fetcher._convert_netcdf_to_dataframe(nc_path, target_lat=8.42)

    # 1B. era5_retrieval.build_hub_height_series selects nearest cell on gridded NetCDF.
    cfg_nw = ERA5RequestConfig(
        project_name="GridNW",
        latitude=8.42,
        longitude=79.58,
        start_year=2023,
        end_year=2023,
        hub_height_m=100.0,
        turbine_model="iea_reference_10mw",
        num_turbines=1,
    )
    series_nw = build_hub_height_series(nc_path, cfg_nw)
    assert len(series_nw) == 2
    assert not series_nw.index.has_duplicates
    np.testing.assert_allclose(series_nw["ws_100m"].to_numpy(), [10.0, 11.0])

    # 1C. scripts/process_era5_wind_data.py selects each turbine's own nearest cell.
    proc_mod = _load_script("process_era5_d07", PROCESS_SCRIPT)
    layout_path = tmp_path / "two_turbines.yaml"
    layout_path.write_text(
        yaml.safe_dump(
            {
                "turbine": {"hub_height_m": 100.0},
                "layout": {
                    "turbines": [
                        {"id": "T_SW", "lat_deg": 8.04, "lon_deg": 79.52},
                        {"id": "T_NE", "lat_deg": 8.48, "lon_deg": 79.96},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    df_proc, stats_proc = proc_mod.main(
        str(nc_path), str(layout_path), str(tmp_path / "proc_out")
    )
    sw_rows = df_proc[df_proc["turbine_id"] == "T_SW"]
    ne_rows = df_proc[df_proc["turbine_id"] == "T_NE"]
    assert len(sw_rows) == 2 and len(ne_rows) == 2
    np.testing.assert_allclose(sw_rows["ws_100m"].to_numpy(), [6.0, 7.0])
    np.testing.assert_allclose(ne_rows["ws_100m"].to_numpy(), [12.0, 13.0])
    assert stats_proc.loc[
        stats_proc["turbine_id"] == "T_SW", "mean_ws_hub"
    ].item() == pytest.approx(6.5)
    assert stats_proc.loc[
        stats_proc["turbine_id"] == "T_NE", "mean_ws_hub"
    ].item() == pytest.approx(12.5)


def test_nearest_cell_handles_0_360_longitude_wrap_and_meridian_convergence() -> None:
    """Spherical Haversine handles ECMWF [0, 360) longitudes and high-lat cos(lat) scaling."""
    # [0, 360) wrap: target_lon = -0.20 deg is 0.05 deg from 359.75 deg, vs 0.45 deg from 0.25 deg.
    ds_wrap = xr.Dataset(
        {"u100": (("time", "latitude", "longitude"), np.array([[[5.0, 15.0]]]))},
        coords={
            "time": pd.date_range("2023-01-01", periods=1, freq="h"),
            "latitude": [10.0],
            "longitude": [359.75, 0.25],
        },
    )
    sel_wrap = select_nearest_era5_cell(ds_wrap, 10.0, -0.20)
    assert float(sel_wrap["u100"].values.item()) == pytest.approx(5.0)

    # High-latitude meridian convergence at 60N (cos(60 deg) = 0.5):
    # Target = (60.0, 10.0).
    # Cell A = (60.0, 10.30): dlat = 0, dlon = 0.30 -> spherical arc ~= 0.30 * cos(60) = 0.15 deg!
    # Cell B = (60.22, 10.0): dlat = 0.22, dlon = 0 -> spherical arc = 0.22 deg.
    # Naive Euclidean degree distance picks B (0.22 < 0.30), whereas true geodesic picks A (0.15 < 0.22)!
    ds_high_lat = xr.Dataset(
        {
            "u100": (
                ("time", "latitude", "longitude"),
                np.array([[[99.0, 42.0], [77.0, 88.0]]]),
            )
        },
        coords={
            "time": pd.date_range("2023-01-01", periods=1, freq="h"),
            "latitude": [60.0, 60.22],
            "longitude": [10.0, 10.30],
        },
    )
    # Mask out (60.0, 10.0) by placing target at (60.0, 10.0) against lats=[60.0, 60.22]? Wait:
    # Let's test a 1-D station dimension with exact 2 candidate cells A=(60.0, 10.30) and B=(60.22, 10.0)!
    ds_stations = xr.Dataset(
        {"u100": (("time", "station"), np.array([[42.0, 77.0]]))},
        coords={
            "time": pd.date_range("2023-01-01", periods=1, freq="h"),
            "latitude": ("station", [60.0, 60.22]),
            "longitude": ("station", [10.30, 10.0]),
        },
    )
    sel_geodesic = select_nearest_era5_cell(ds_stations, 60.0, 10.0)
    assert float(sel_geodesic["u100"].values.item()) == pytest.approx(42.0)
    _ = ds_high_lat

    # Unresolved extra non-time dimension (e.g. expver=2) must fail closed.
    ds_expver = xr.Dataset(
        {"u100": (("time", "expver"), np.ones((3, 2)))},
        coords={
            "time": pd.date_range("2023-01-01", periods=3, freq="h"),
            "expver": [1, 5],
        },
    )
    with pytest.raises(ValueError, match="unresolved non-time dimensions"):
        select_nearest_era5_cell(ds_expver, 8.0, 80.0)


def test_duplicate_and_nat_timestamps_are_refused(tmp_path: Path) -> None:
    """Duplicate, NaT, or empty timestamps fail closed across all 3 ERA5 readers."""
    with pytest.raises(ValueError, match="empty"):
        assert_unique_timestamps([])
    with pytest.raises(ValueError, match="NaT"):
        assert_unique_timestamps(["2023-01-01T00:00:00", None])
    with pytest.raises(ValueError, match="duplicate"):
        assert_unique_timestamps(["2023-01-01T00:00:00", "2023-01-01T00:00:00"])

    dup_times = pd.to_datetime(["2023-01-01T00:00:00", "2023-01-01T00:00:00"])
    nc_dup = _write_gridded_era5_nc(
        tmp_path / "dup_time.nc",
        lats=[8.25],
        lons=[79.75],
        u100_grid=np.ones((2, 1, 1)) * 7.0,
        times=dup_times,
    )

    fetcher = ERA5Fetcher(cache_dir=str(tmp_path / "cache"))
    with pytest.raises(ValueError, match="duplicate timestamp"):
        fetcher._convert_netcdf_to_dataframe(nc_dup, target_lat=8.25, target_lon=79.75)

    cfg = ERA5RequestConfig(
        project_name="DupCheck",
        latitude=8.25,
        longitude=79.75,
        start_year=2023,
        end_year=2023,
        hub_height_m=100.0,
        turbine_model="iea_reference_10mw",
        num_turbines=1,
    )
    with pytest.raises(ValueError, match="duplicate timestamp"):
        build_hub_height_series(nc_dup, cfg)

    proc_mod = _load_script("process_era5_dup", PROCESS_SCRIPT)
    with pytest.raises(ValueError, match="duplicate timestamp"):
        proc_mod.load_era5_netcdf(str(nc_dup))


# ── 2. Path traversal, ZipSlip, symlink & multi-.nc archive containment ──


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        ".",
        "..",
        "../escape",
        "site/../../outside",
        "site/sub",
        "site\\sub",
        "C:evil",
        "site\x00null",
        "site\nnewline",
        True,
        np.bool_(False),
        None,
        123,
    ],
)
def test_site_slug_and_era5_request_refuse_path_traversal_and_non_strings(
    tmp_path: Path, bad_name: Any
) -> None:
    """Both ERA5RequestConfig and ERA5Fetcher reject traversal/non-string site names."""
    with pytest.raises(ValueError):
        sanitize_site_slug(bad_name)

    with pytest.raises(ValueError):
        ERA5RequestConfig(
            project_name=bad_name,
            latitude=8.27,
            longitude=79.75,
            start_year=2023,
            end_year=2023,
            hub_height_m=100.0,
            turbine_model="iea_reference_10mw",
            num_turbines=1,
        )

    fetcher = ERA5Fetcher(cache_dir=str(tmp_path / "fcache"))
    with pytest.raises(ValueError):
        fetcher.download_wind_data(
            location={"name": bad_name, "lat": 8.27, "lon": 79.75},
            start_date="2023-01-01",
            end_date="2023-12-31",
        )


def test_fetcher_date_validation_and_symlink_confinement(tmp_path: Path) -> None:
    """ERA5Fetcher rejects malformed/inverted dates and symlink cache directories."""
    fetcher = ERA5Fetcher(cache_dir=str(tmp_path / "fcache"))
    for s_date, e_date in [
        ("2023/01/01", "2023-12-31"),
        ("2023-01-01", "../2023-12-31"),
        ("2024-01-01", "2023-12-31"),
    ]:
        with pytest.raises(ValueError):
            fetcher.download_wind_data(
                location={"name": "SafeSite", "lat": 8.27, "lon": 79.75},
                start_date=s_date,
                end_date=e_date,
            )

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        ensure_confined_child(sym_dir, "child.nc")
    with pytest.raises(ValueError, match="symlink"):
        ERA5Fetcher(cache_dir=str(sym_dir))


def test_zip_extraction_blocks_zipslip_symlinks_devices_and_multi_nc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Archive pre-validation blocks ZipSlip, absolute paths, symlinks, FIFOs, and >1 .nc files."""
    outside_sentinel = tmp_path / "evil.nc"

    # 2A. ZipSlip traversal member
    zip_slip = tmp_path / "slip.zip"
    with zipfile.ZipFile(zip_slip, "w") as zf:
        zf.writestr("../evil.nc", b"malicious")
    with pytest.raises(ValueError, match="Unsafe"):
        _extract_single_netcdf_from_zip(zip_slip, tmp_path / "ext_slip")
    assert not outside_sentinel.exists()

    # 2B. Absolute path, backslash, drive letter, null-byte members
    for idx, bad_member in enumerate(
        ["/tmp/evil.nc", "sub\\evil.nc", "C:evil.nc", "./dot.nc"]
    ):
        zpath = tmp_path / f"bad_{idx}.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr(bad_member, b"payload")
        with pytest.raises(ValueError, match="Unsafe"):
            _extract_single_netcdf_from_zip(zpath, tmp_path / f"ext_{idx}")

    # 2C. Unix symlink entry inside zip external_attr
    zip_sym = tmp_path / "symlink_member.zip"
    with zipfile.ZipFile(zip_sym, "w") as zf:
        info = zipfile.ZipInfo("link.nc")
        info.create_system = 3  # Unix
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError, match="symlink"):
        _extract_single_netcdf_from_zip(zip_sym, tmp_path / "ext_sym")

    # 2D. Unix FIFO / special file entry inside zip external_attr
    zip_fifo = tmp_path / "fifo_member.zip"
    with zipfile.ZipFile(zip_fifo, "w") as zf:
        info = zipfile.ZipInfo("pipe.nc")
        info.create_system = 3
        info.external_attr = (stat.S_IFIFO | 0o644) << 16
        zf.writestr(info, b"")
    with pytest.raises(ValueError, match="non-regular"):
        _extract_single_netcdf_from_zip(zip_fifo, tmp_path / "ext_fifo")

    # 2E. Pre-planted symlink inside extract_dir blocked before write
    ext_planted = tmp_path / "ext_planted"
    ext_planted.mkdir()
    (ext_planted / "sub").symlink_to(tmp_path)
    zip_sub = tmp_path / "sub_ok.zip"
    with zipfile.ZipFile(zip_sub, "w") as zf:
        zf.writestr("sub/data.nc", b"netcdf-bytes")
    with pytest.raises(ValueError, match="symlink"):
        _extract_single_netcdf_from_zip(zip_sub, ext_planted)
    assert not (tmp_path / "data.nc").exists()

    # 2F. Ambiguous multi-.nc archive rejected via retrieve_era5_timeseries
    class _MultiNcClient:
        def retrieve(self, _ds: str, _req: dict[str, Any], target: str) -> None:
            with zipfile.ZipFile(target, "w") as zf:
                zf.writestr("first.nc", b"nc1")
                zf.writestr("second.nc", b"nc2")

    fake_cds = types.ModuleType("cdsapi")
    fake_cds.Client = _MultiNcClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cdsapi", fake_cds)
    monkeypatch.setattr(era5_retrieval, "ensure_cdsapirc", lambda: Path("/dev/null"))

    cfg = ERA5RequestConfig(
        project_name="MultiNcSite",
        latitude=8.27,
        longitude=79.75,
        start_year=2023,
        end_year=2023,
        hub_height_m=100.0,
        turbine_model="iea_reference_10mw",
        num_turbines=1,
        output_dir=str(tmp_path / "out_multi"),
    )
    with pytest.raises(ValueError, match="Ambiguous CDS response"):
        retrieve_era5_timeseries(cfg)


# ── 3. Calm-hour shear +/-inf & NaN -> alpha_default oracle (LESSON-01) ──


def test_calm_hour_shear_inf_and_nan_resolve_to_alpha_default_across_all_calculators(
    tmp_path: Path,
) -> None:
    """Closed-form shear oracle: ws10=0 or ws100=0 maps +/-inf to alpha_default, never alpha_max/min."""
    alpha_min = 0.05
    alpha_max = 0.40
    alpha_default = 0.143
    # 5 canonical cases:
    # [0] ws10=0, ws100=8 -> +inf -> alpha_default (0.143, NOT 0.40!)
    # [1] ws10=5, ws100=0 -> -inf -> alpha_default (0.143, NOT 0.05!)
    # [2] ws10=0, ws100=0 -> NaN  -> alpha_default (0.143)
    # [3] ws10=5, ws100=5*(10**0.22) -> exact finite interior shear 0.22
    # [4] ws10=2, ws100=20 -> exact shear 1.0 -> clipped to alpha_max (0.40)
    ws10 = np.array([0.0, 5.0, 0.0, 5.0, 2.0], dtype="float64")
    ws100 = np.array([8.0, 0.0, 0.0, 5.0 * (10.0**0.22), 20.0], dtype="float64")
    expected_alpha = np.array(
        [alpha_default, alpha_default, alpha_default, 0.22, alpha_max],
        dtype="float64",
    )

    # Direct helper oracle
    got_direct = compute_bounded_wind_shear(
        ws10,
        ws100,
        h_low=10.0,
        h_high=100.0,
        alpha_min=alpha_min,
        alpha_max=alpha_max,
        alpha_default=alpha_default,
    )
    np.testing.assert_allclose(got_direct, expected_alpha, rtol=0.0, atol=1e-12)

    # Calculator 1: era5_retrieval.build_hub_height_series
    t_idx = pd.date_range("2023-01-01", periods=5, freq="h")
    nc_calm = tmp_path / "calm_shear.nc"
    xr.Dataset(
        {
            "u10": ("valid_time", ws10),
            "v10": ("valid_time", np.zeros(5)),
            "u100": ("valid_time", ws100),
            "v100": ("valid_time", np.zeros(5)),
        },
        coords={"valid_time": t_idx, "latitude": 8.27, "longitude": 79.75},
    ).to_netcdf(nc_calm)
    cfg = ERA5RequestConfig(
        project_name="CalmOracle",
        latitude=8.27,
        longitude=79.75,
        start_year=2023,
        end_year=2023,
        hub_height_m=120.0,
        turbine_model="iea_reference_10mw",
        num_turbines=1,
    )
    df_ret = build_hub_height_series(nc_calm, cfg)
    np.testing.assert_allclose(
        df_ret["wind_shear_alpha"].to_numpy(), expected_alpha, rtol=0.0, atol=1e-12
    )
    expected_ws_hub = ws100 * (120.0 / 100.0) ** expected_alpha
    np.testing.assert_allclose(
        df_ret["ws_120m"].to_numpy(), expected_ws_hub, rtol=0.0, atol=1e-12
    )

    # Calculator 2: ERA5Fetcher._calculate_wind_metrics
    fetcher = ERA5Fetcher(cache_dir=str(tmp_path / "f_calm"))
    df_in = pd.DataFrame(
        {
            "timestamp": t_idx,
            "u10": ws10,
            "v10": np.zeros(5),
            "u100": ws100,
            "v100": np.zeros(5),
        }
    )
    df_fetch = fetcher._calculate_wind_metrics(df_in)
    np.testing.assert_allclose(
        df_fetch["alpha"].to_numpy(), expected_alpha, rtol=0.0, atol=1e-12
    )

    # Calculator 3: scripts/process_era5_wind_data.py::extrapolate_to_hub_height
    proc_mod = _load_script("process_era5_calm", PROCESS_SCRIPT)
    ws_proc, alpha_proc = proc_mod.extrapolate_to_hub_height(
        ws10, ws100, 10.0, 100.0, 120.0
    )
    np.testing.assert_allclose(alpha_proc, expected_alpha, rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(ws_proc, expected_ws_hub, rtol=0.0, atol=1e-12)

    # Negative or NaN wind speed magnitudes fail closed
    with pytest.raises(ValueError, match="non-negative"):
        compute_bounded_wind_shear(
            np.array([-1.0]),
            np.array([5.0]),
            h_low=10.0,
            h_high=100.0,
            alpha_min=0.05,
            alpha_max=0.40,
            alpha_default=0.143,
        )
    with pytest.raises(ValueError, match="non-finite"):
        compute_bounded_wind_shear(
            np.array([np.nan]),
            np.array([5.0]),
            h_low=10.0,
            h_high=100.0,
            alpha_min=0.05,
            alpha_max=0.40,
            alpha_default=0.143,
        )


# ── 4. RuntimeWarning ABI promotion & scripts/inspect_era5.py guard ──


@pytest.mark.parametrize("warn_target", ["numpy", "netCDF4", "xarray"])
def test_netcdf_import_qualify_promotes_runtime_warning_to_abi_mismatch(
    warn_target: str,
) -> None:
    """qualify_numpy_netcdf4_imports fails closed on RuntimeWarning across numpy/netCDF4/xarray."""

    def _warning_importer(name: str) -> Any:
        if name == warn_target:
            warnings.warn(
                f"{warn_target}: numpy.ndarray size changed, binary incompatibility",
                RuntimeWarning,
                stacklevel=1,
            )
        if name == "numpy":
            return SimpleNamespace(__version__="2.2.0")
        if name == "netCDF4":
            return SimpleNamespace(
                __version__="1.7.2",
                __netcdf4libversion__="4.9.2",
                __hdf5libversion__="1.14.3",
                Dataset=object,
            )
        if name == "xarray":
            return SimpleNamespace(__version__="2025.1.1")
        raise ModuleNotFoundError(name)

    with pytest.raises(NativeImportQualificationError, match=r"\[abi_mismatch\]"):
        qualify_numpy_netcdf4_imports(
            require_xarray=True, strict=True, importer=_warning_importer
        )

    diag = qualify_numpy_netcdf4_imports(
        require_xarray=True, strict=False, importer=_warning_importer
    )
    assert diag.qualified is False
    assert diag.failure_category == "abi_mismatch"
    assert diag.failure_reason is not None and "size changed" in diag.failure_reason


def test_inspect_era5_is_import_safe_abi_guarded_and_cli_hardened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """scripts/inspect_era5.py imports without side effects, enforces ABI guard, and inspects NetCDFs."""
    inspect_mod = _load_script("inspect_era5_d07", INSPECT_SCRIPT)

    # 4A. ABI failure aborts BEFORE xr.open_dataset is ever called.
    opened = {"called": False}
    fake_xr = types.ModuleType("xarray")

    def _forbidden_open(_path: Any) -> Any:
        opened["called"] = True
        raise AssertionError("xr.open_dataset must not execute on ABI failure")

    fake_xr.open_dataset = _forbidden_open  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xarray", fake_xr)
    monkeypatch.setattr(
        inspect_mod,
        "_ensure_netcdf_abi_qualified",
        lambda: (_ for _ in ()).throw(
            NetcdfAbiGuardError("simulated inspect ABI error")
        ),
    )
    with pytest.raises(NetcdfAbiGuardError, match="simulated inspect ABI error"):
        inspect_mod.inspect_era5_dataset(tmp_path / "any.nc")
    assert opened["called"] is False
    assert inspect_mod.main([str(tmp_path / "any.nc")]) == 1
    assert "simulated inspect ABI error" in capsys.readouterr().err

    # 4B. Restore real xarray and inspect a real synthetic NetCDF dataset.
    monkeypatch.undo()
    inspect_mod_live = _load_script("inspect_era5_live", INSPECT_SCRIPT)
    nc_file = tmp_path / "sample_era5.nc"
    xr.Dataset(
        {"u100": ("valid_time", np.array([6.5, 7.5]))},
        coords={
            "valid_time": pd.date_range("2023-01-01", periods=2, freq="h"),
            "latitude": 8.27,
            "longitude": 79.75,
        },
    ).to_netcdf(nc_file)

    summary = inspect_mod_live.inspect_era5_dataset(nc_file)
    assert summary["dimensions"] == {"valid_time": 2}
    assert summary["coordinates"]["latitude"]["ndim"] == 0
    assert summary["data_variables"]["u100"]["shape"] == [2]
    assert "ERA5 DATASET STRUCTURE" in capsys.readouterr().out

    assert inspect_mod_live.main([str(nc_file)]) == 0
    capsys.readouterr()

    # 4C. Hostile CLI arguments (missing, --help, extra args, ${oc.env:...}) exit 2.
    monkeypatch.delenv("ERA5_INSPECT_NETCDF", raising=False)
    assert inspect_mod_live.main([]) == 2
    assert inspect_mod_live.main(["--help"]) == 2
    assert inspect_mod_live.main(["a.nc", "b.nc"]) == 2
    assert inspect_mod_live.main(["${oc.env:DUTCHBAY_JWT_SECRET}"]) == 2
    bad_bool: Any = True
    with pytest.raises(ValueError):
        inspect_mod_live.inspect_era5_dataset(bad_bool)
    with pytest.raises(FileNotFoundError):
        inspect_mod_live.inspect_era5_dataset(tmp_path / "missing.nc")


# ── 5. Hostile bool / np.bool_ / NaN / +/-inf / out-of-range coordinate tests ──


@pytest.mark.parametrize(
    ("bad_lat", "bad_lon"),
    [
        (True, 79.75),
        (8.27, False),
        (np.bool_(True), 79.75),
        (8.27, np.bool_(False)),
        (float("nan"), 79.75),
        (8.27, float("nan")),
        (float("inf"), 79.75),
        (8.27, float("-inf")),
        (-90.1, 79.75),
        (90.1, 79.75),
        (8.27, -180.1),
        (8.27, 180.1),
        ("8.27", 79.75),
    ],
)
def test_coordinate_validators_reject_booleans_non_finite_and_out_of_bounds(
    tmp_path: Path, bad_lat: Any, bad_lon: Any
) -> None:
    """validate_lat_lon and layout/YAML loaders reject bool, np.bool_, NaN, inf, and domain escapes."""
    with pytest.raises(ValueError):
        validate_lat_lon(bad_lat, bad_lon)

    proc_mod = _load_script("process_era5_coords", PROCESS_SCRIPT)
    bad_layout = tmp_path / "bad_coords.yaml"
    bad_layout.write_text(
        yaml.safe_dump(
            {
                "turbine": {"hub_height_m": 100.0},
                "layout": {
                    "turbines": [
                        {
                            "id": "T1",
                            "lat_deg": (
                                bool(bad_lat)
                                if isinstance(bad_lat, np.generic)
                                else bad_lat
                            ),
                            "lon_deg": (
                                bool(bad_lon)
                                if isinstance(bad_lon, np.generic)
                                else bad_lon
                            ),
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        proc_mod.load_turbine_layout(str(bad_layout))

    # Also verify from_yaml rejects boolean/out-of-range coordinates before float() coercion.
    req_yaml = tmp_path / "bad_req.yaml"
    req_yaml.write_text(
        yaml.safe_dump(
            {
                "project": {
                    "name": "BadCoordSite",
                    "latitude": (
                        bool(bad_lat) if isinstance(bad_lat, np.generic) else bad_lat
                    ),
                    "longitude": (
                        bool(bad_lon) if isinstance(bad_lon, np.generic) else bad_lon
                    ),
                },
                "download": {"years": {"start": 2023, "end": 2023}},
                "turbine": {
                    "model": "iea_reference_10mw",
                    "num_turbines": 1,
                    "hub_height_m": 100.0,
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        ERA5RequestConfig.from_yaml(str(req_yaml))


def test_defensive_validation_branches_across_era5_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise remaining defensive fail-closed guards in era5_retrieval helpers."""
    # Object without .coords passes through select_nearest_era5_cell unchanged
    plain_obj = SimpleNamespace()
    assert select_nearest_era5_cell(plain_obj, 8.27, 79.75) is plain_obj

    # Empty, non-finite, out-of-range, and mismatched spatial dims in select_nearest_era5_cell
    t1 = pd.date_range("2023-01-01", periods=1, freq="h")
    with pytest.raises(ValueError, match="non-empty"):
        select_nearest_era5_cell(
            xr.Dataset(coords={"time": t1, "latitude": [], "longitude": [80.0]}),
            8.0,
            80.0,
        )
    with pytest.raises(ValueError, match="non-finite"):
        select_nearest_era5_cell(
            xr.Dataset(coords={"time": t1, "latitude": [np.nan], "longitude": [80.0]}),
            8.0,
            80.0,
        )
    with pytest.raises(ValueError, match="outside"):
        select_nearest_era5_cell(
            xr.Dataset(coords={"time": t1, "latitude": [95.0], "longitude": [80.0]}),
            8.0,
            80.0,
        )
    with pytest.raises(ValueError, match="Unsupported"):
        select_nearest_era5_cell(
            xr.Dataset(
                coords={
                    "time": t1,
                    "latitude": (("y", "x"), [[8.0]]),
                    "longitude": ("x", [80.0]),
                }
            ),
            8.0,
            80.0,
        )
    # Singleton non-time dimension is squeezed cleanly
    ds_single_extra = xr.Dataset(
        {"u100": (("time", "number"), [[7.5]])},
        coords={"time": t1, "number": [0]},
    )
    squeezed = select_nearest_era5_cell(ds_single_extra, 8.0, 80.0)
    assert squeezed["u100"].ndim == 1

    # compute_bounded_wind_shear defensive parameter guards
    w1 = np.array([5.0])
    with pytest.raises(ValueError, match="Reference heights"):
        compute_bounded_wind_shear(
            w1, w1, h_low=True, h_high=100.0, alpha_min=0.05, alpha_max=0.4, alpha_default=0.143  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="0 < h_low < h_high"):
        compute_bounded_wind_shear(
            w1,
            w1,
            h_low=100.0,
            h_high=10.0,
            alpha_min=0.05,
            alpha_max=0.4,
            alpha_default=0.143,
        )
    with pytest.raises(ValueError, match="alpha_min must be a finite"):
        compute_bounded_wind_shear(
            w1,
            w1,
            h_low=10.0,
            h_high=100.0,
            alpha_min=float("nan"),
            alpha_max=0.4,
            alpha_default=0.143,
        )
    with pytest.raises(ValueError, match="alpha_min <= alpha_default <= alpha_max"):
        compute_bounded_wind_shear(
            w1,
            w1,
            h_low=10.0,
            h_high=100.0,
            alpha_min=0.3,
            alpha_max=0.4,
            alpha_default=0.143,
        )
    with pytest.raises(ValueError, match="identical shape"):
        compute_bounded_wind_shear(
            w1,
            np.array([5.0, 6.0]),
            h_low=10.0,
            h_high=100.0,
            alpha_min=0.05,
            alpha_max=0.4,
            alpha_default=0.143,
        )

    # ensure_confined_child & zip symlink / directory entry / stale extra .nc guards
    base = tmp_path / "base"
    base.mkdir()
    with pytest.raises(ValueError, match="Unsafe child"):
        ensure_confined_child(base, "a/b.nc")
    real_f = tmp_path / "real.txt"
    real_f.write_text("x", encoding="utf-8")
    (base / "sym.nc").symlink_to(real_f)
    with pytest.raises(ValueError, match="symlink target"):
        ensure_confined_child(base, "sym.nc")

    valid_zip = tmp_path / "valid_with_dir.zip"
    with zipfile.ZipFile(valid_zip, "w") as zf:
        zf.writestr("nested/", b"")
        zf.writestr("nested/point.nc", b"nc-bytes")
    sym_zip = tmp_path / "sym.zip"
    sym_zip.symlink_to(valid_zip)
    with pytest.raises(ValueError, match="symlink archive"):
        _extract_single_netcdf_from_zip(sym_zip, tmp_path / "ext_ok")
    sym_ext = tmp_path / "sym_ext"
    sym_ext.symlink_to(base)
    with pytest.raises(ValueError, match="symlink extraction"):
        _extract_single_netcdf_from_zip(valid_zip, sym_ext)

    stale_ext = tmp_path / "stale_ext"
    stale_ext.mkdir()
    (stale_ext / "leftover.nc").write_bytes(b"old")
    with pytest.raises(ValueError, match="Ambiguous NetCDF state"):
        _extract_single_netcdf_from_zip(valid_zip, stale_ext)

    # build_hub_height_series missing time coord and non-finite component guards
    cfg = ERA5RequestConfig(
        project_name="GuardSite",
        latitude=8.27,
        longitude=79.75,
        start_year=2023,
        end_year=2023,
        hub_height_m=100.0,
        turbine_model="iea_reference_10mw",
        num_turbines=1,
    )
    no_time_nc = tmp_path / "no_time.nc"
    xr.Dataset({"u10": ("idx", [1.0])}, coords={"idx": [0]}).to_netcdf(no_time_nc)
    with pytest.raises(KeyError, match="valid_time"):
        build_hub_height_series(no_time_nc, cfg)

    nan_comp_nc = tmp_path / "nan_comp.nc"
    xr.Dataset(
        {
            "u10": ("valid_time", [np.nan]),
            "v10": ("valid_time", [1.0]),
            "u100": ("valid_time", [2.0]),
            "v100": ("valid_time", [1.0]),
        },
        coords={"valid_time": t1},
    ).to_netcdf(nan_comp_nc)
    with pytest.raises(ValueError, match="non-finite"):
        build_hub_height_series(nan_comp_nc, cfg)
    _ = monkeypatch
