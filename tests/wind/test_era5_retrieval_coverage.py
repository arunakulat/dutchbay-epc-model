"""Coverage-completion tests for :mod:`wind_resource.era5_retrieval`.

The sibling ``test_era5_retrieval.py`` exercises the config/processing/coverage-guard
happy paths. This file targets the remaining uncovered branches WITHOUT any network or
live CDS access: the ``cdsapi`` client and NetCDF I/O are fully mocked.

Specifically covered here:
- ``_resolve_reference`` ``mode: fixed`` branch (via ``from_yaml``).
- ``retrieve_era5_timeseries``: the full download/unzip/extract path (mocked
  ``cdsapi.Client``), plus the empty-archive ``RuntimeError``.
- ``build_hub_height_series``: the ``comp()`` ``KeyError`` when a required wind
  component is absent (mocked ``xarray.open_dataset``).
- ``run``: end-to-end orchestration + frozen vintage (sub-functions mocked).
- ``main``: the config-driven entry point honouring ``ERA5_REQUEST_CONFIG``.
"""

from __future__ import annotations

import json
import sys
import types
import zipfile
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pandas as pd
import pytest
import yaml

from wind_resource import era5_retrieval
from wind_resource.era5_retrieval import (
    ERA5_TIMESERIES_DATASET,
    ERA5RequestConfig,
    build_hub_height_series,
    main,
    retrieve_era5_timeseries,
    run,
)


def _cfg(**overrides: Any) -> ERA5RequestConfig:
    base: Dict[str, Any] = dict(
        project_name="Cover Site",
        latitude=8.27,
        longitude=79.75,
        start_year=2023,
        end_year=2023,
        hub_height_m=150.0,
        turbine_model="iea_reference_10mw",
        num_turbines=15,
    )
    base.update(overrides)
    return ERA5RequestConfig(**base)


class _FakeDataset:
    """Minimal stand-in for an ``xarray.Dataset`` used by ``build_hub_height_series``.

    Supports ``in`` membership, ``ds[name]`` lookup (returning an object with a
    ``.values`` attribute), a ``coords`` mapping and a ``data_vars`` list -- just enough
    for the function under test.
    """

    def __init__(self, data: Dict[str, np.ndarray], coords: Dict[str, Any]) -> None:
        self._data = data
        self.coords = coords

    def __contains__(self, name: str) -> bool:
        return name in self._data or name in self.coords

    def __getitem__(self, name: str) -> Any:
        value = self._data[name] if name in self._data else self.coords[name]
        return types.SimpleNamespace(values=value)

    @property
    def data_vars(self) -> Dict[str, np.ndarray]:
        return self._data


def test_resolve_reference_fixed_mode_via_yaml(tmp_path: Path) -> None:
    """``reference: {mode: fixed}`` resolves the explicit span (era5_retrieval.py:92)."""
    yml = tmp_path / "fixed.yaml"
    yml.write_text(
        "project:\n  name: F\n  latitude: 8.27\n  longitude: 79.75\n"
        "download:\n  reference:\n    mode: fixed\n    start: 2008\n    end: 2017\n"
        "turbine:\n  model: iea_reference_10mw\n  num_turbines: 15\n  hub_height_m: 150\n"
        "losses:\n  availability_pct: 97.0\n"
    )
    cfg = ERA5RequestConfig.from_yaml(str(yml))
    assert cfg.reference_mode == "fixed"
    assert (cfg.start_year, cfg.end_year) == (2008, 2017)
    assert cfg.date_range == "2008-01-01/2017-12-31"


def _install_fake_cdsapi(
    monkeypatch: pytest.MonkeyPatch, nc_names: list[str]
) -> Dict[str, Any]:
    """Install a fake ``cdsapi`` module whose ``Client().retrieve`` writes a zip.

    The written zip contains one entry per name in ``nc_names`` (each a tiny byte
    payload). Returns a dict capturing the recorded ``retrieve`` call arguments.
    """
    recorded: Dict[str, Any] = {}

    class _FakeClient:
        def retrieve(self, dataset: str, request: Dict[str, Any], target: str) -> None:
            recorded["dataset"] = dataset
            recorded["request"] = request
            recorded["target"] = target
            with zipfile.ZipFile(target, "w") as zf:
                for name in nc_names:
                    zf.writestr(name, b"\x89netcdf-stub")

    fake_module = types.ModuleType("cdsapi")
    fake_module.Client = _FakeClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cdsapi", fake_module)
    return recorded


def test_retrieve_era5_timeseries_downloads_and_extracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The full retrieve/unzip/extract path returns the extracted .nc (lines 202-242)."""
    recorded = _install_fake_cdsapi(monkeypatch, ["era5_point.nc"])
    # Neutralise credential check -- no real ~/.cdsapirc in this env.
    monkeypatch.setattr(era5_retrieval, "ensure_cdsapirc", lambda: Path("/dev/null"))

    cfg = _cfg(project_name="My Cover Site", output_dir=str(tmp_path / "cache"))
    nc_path = retrieve_era5_timeseries(cfg)

    assert nc_path.suffix == ".nc"
    assert nc_path.exists()
    # Request payload is wired from the config.
    assert recorded["dataset"] == ERA5_TIMESERIES_DATASET
    assert recorded["request"]["location"] == {"longitude": 79.75, "latitude": 8.27}
    assert recorded["request"]["date"] == ["2023-01-01/2023-12-31"]
    assert recorded["request"]["data_format"] == "netcdf"
    # Project name is slugified into the zip path.
    assert "my_cover_site" in Path(recorded["target"]).name


def test_retrieve_era5_timeseries_empty_archive_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archive with no .nc triggers the RuntimeError guard (lines 239-240)."""
    _install_fake_cdsapi(monkeypatch, ["readme.txt"])
    monkeypatch.setattr(era5_retrieval, "ensure_cdsapirc", lambda: Path("/dev/null"))

    cfg = _cfg(output_dir=str(tmp_path / "cache"))
    with pytest.raises(RuntimeError, match="No NetCDF found"):
        retrieve_era5_timeseries(cfg)


def test_build_hub_height_series_missing_component_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dataset missing a wind component hits the comp() KeyError (line 262)."""
    times = pd.date_range("2023-01-01", periods=4, freq="h")
    # u10 present but v10 absent -> comp("v10") exhausts its names and raises.
    fake = _FakeDataset(
        data={"u10": np.ones(4)},
        coords={"valid_time": times},
    )
    fake_xr = types.ModuleType("xarray")
    fake_xr.__version__ = "0.0.0-synthetic"  # type: ignore[attr-defined]
    fake_xr.open_dataset = lambda _path: fake  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xarray", fake_xr)

    with pytest.raises(KeyError, match="v10"):
        build_hub_height_series(Path("ignored.nc"), _cfg())


def test_build_hub_height_series_falls_back_to_time_coord(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``valid_time`` is absent the ``time`` coord is used (line 255 false branch)."""
    times = pd.date_range("2023-01-01", periods=6, freq="h")
    n = len(times)
    fake = _FakeDataset(
        data={
            "u10": np.full(n, 4.0),
            "v10": np.full(n, 3.0),
            "u100": np.full(n, 8.0),
            "v100": np.full(n, 6.0),
        },
        coords={"time": times},  # note: NOT valid_time
    )
    fake_xr = types.ModuleType("xarray")
    fake_xr.__version__ = "0.0.0-synthetic"  # type: ignore[attr-defined]
    fake_xr.open_dataset = lambda _path: fake  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xarray", fake_xr)

    df = build_hub_height_series(Path("ignored.nc"), _cfg())
    assert len(df) == n
    assert "ws_150m" in df.columns
    abi_meta = df.attrs["netcdf_abi_receipt"]
    assert abi_meta["status"] == "qualified"
    assert abi_meta["roundtrip_verified"] is True
    assert abi_meta["abi_compatible"] is True
    assert abi_meta["bankable"] is False
    for k in ("numpy_version", "netcdf4_version", "xarray_version"):
        assert isinstance(abi_meta[k], str) and abi_meta[k]
    # ws10 = hypot(4,3)=5, ws100 = hypot(8,6)=10 -> alpha = log(2)/log(10) ~ 0.301.
    assert df["wind_shear_alpha"].between(0.05, 0.40).all()
    assert np.isclose(df["wind_shear_alpha"].iloc[0], np.log(2.0) / np.log(10.0))


def test_build_hub_height_series_fails_closed_before_open_on_abi_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """qualify_netcdf_abi failure prevents xr.open_dataset from running (#2903)."""
    from analytics import netcdf_abi_guard

    opened = {"called": False}
    fake_xr = types.ModuleType("xarray")
    fake_xr.__version__ = "0.0.0-synthetic"  # type: ignore[attr-defined]

    def _forbidden_open(_path: Any) -> Any:
        opened["called"] = True
        raise AssertionError("xr.open_dataset must not be called on ABI failure")

    fake_xr.open_dataset = _forbidden_open  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xarray", fake_xr)

    def _fail_abi(**_kwargs: Any) -> Any:
        raise netcdf_abi_guard.NetcdfAbiGuardError("simulated ABI mismatch")

    monkeypatch.setattr(netcdf_abi_guard, "qualify_netcdf_abi", _fail_abi)
    with pytest.raises(
        netcdf_abi_guard.NetcdfAbiGuardError, match="simulated ABI mismatch"
    ):
        build_hub_height_series(Path("ignored.nc"), _cfg())
    assert opened["called"] is False


def test_run_propagates_netcdf_abi_receipt_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run() forwards series.attrs['netcdf_abi_receipt'] into its JSON result (#2903)."""
    expected_rcpt = {"status": "qualified", "roundtrip_verified": True}

    def _fake_build(_nc: Path, _cfg: ERA5RequestConfig) -> pd.DataFrame:
        frame = pd.DataFrame(
            {"ws_150m": [7.0], "wd_100m": [180.0]},
            index=pd.date_range("2023-01-01", periods=1, freq="h"),
        )
        frame.attrs["netcdf_abi_receipt"] = expected_rcpt
        return frame

    monkeypatch.setattr(
        era5_retrieval, "retrieve_era5_timeseries", lambda _c: Path("x.nc")
    )
    monkeypatch.setattr(era5_retrieval, "build_hub_height_series", _fake_build)
    monkeypatch.setattr(
        era5_retrieval,
        "validate_coverage",
        lambda _s, _c: {
            "actual_hours": 1,
            "expected_hours": 1,
            "coverage_complete": True,
            "missing_hours": 0,
        },
    )
    monkeypatch.setattr(
        era5_retrieval,
        "compute_site_aep",
        lambda _s, c: {
            "project": c.project_name,
            "net_aep_p50_gwh": 1.0,
            "capacity_factor_p50": 0.3,
        },
    )
    out = era5_retrieval.run(_cfg())
    assert out["netcdf_abi_receipt"] == expected_rcpt


def test_build_hub_height_series_fills_nan_alpha_with_default_not_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A NaN shear alpha is filled with alpha_default (0.143), not the clip floor.

    Audit D13 (#580): this path filled an uncomputable alpha (0/0 winds -> NaN) with
    alpha_min (0.05, a clip floor), diverging from ERA5Fetcher, which uses alpha_default.
    Both now use the coastal/neutral 0.143 default.
    """
    times = pd.date_range("2023-01-01", periods=3, freq="h")
    zero = np.zeros(len(times))  # ws10 = ws100 = 0 -> 0/0 -> NaN alpha
    fake = _FakeDataset(
        data={"u10": zero, "v10": zero, "u100": zero, "v100": zero},
        coords={"valid_time": times},
    )
    fake_xr = types.ModuleType("xarray")
    fake_xr.__version__ = "0.0.0-synthetic"  # type: ignore[attr-defined]
    fake_xr.open_dataset = lambda _path: fake  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xarray", fake_xr)

    cfg = _cfg()
    assert cfg.alpha_default == pytest.approx(0.143)
    df = build_hub_height_series(Path("ignored.nc"), cfg)
    alphas = df["wind_shear_alpha"].to_numpy()
    assert np.allclose(alphas, cfg.alpha_default)
    assert not np.allclose(alphas, cfg.alpha_min)  # NOT the old clip-floor fill


def test_request_config_reads_alpha_default_from_yaml(tmp_path: Path) -> None:
    """``download.alpha_default`` overrides the 0.143 default (audit D13, #580)."""
    yml = tmp_path / "cfg.yaml"
    yml.write_text(
        "project:\n  name: A\n  latitude: 8.27\n  longitude: 79.75\n"
        "download:\n  alpha_default: 0.12\n"
        "  reference:\n    mode: fixed\n    start: 2020\n    end: 2023\n"
        "turbine:\n  model: iea_reference_10mw\n  num_turbines: 15\n  hub_height_m: 150\n"
        "losses:\n  availability_pct: 97.0\n"
    )
    cfg = ERA5RequestConfig.from_yaml(str(yml))
    assert cfg.alpha_default == pytest.approx(0.12)


def test_run_orchestrates_and_freezes_vintage(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run`` wires retrieve -> build -> coverage -> AEP and freezes vintage (345-373)."""
    cfg = _cfg(reference_mode="latest")
    sentinel_nc = Path("/tmp/sentinel.nc")
    # The real build_hub_height_series now emits met-convention wd_100m alongside the speed
    # (issue #853.1), which run() re-projects into result["wind_rose"]; the sentinel series
    # mirrors that shape so the display rose derives on the happy path.
    sentinel_series = pd.DataFrame({"ws_150m": [7.0, 7.5], "wd_100m": [45.0, 200.0]})
    coverage = {
        "actual_hours": 8760,
        "expected_hours": 8760,
        "coverage_complete": True,
        "missing_hours": 0,
    }
    aep = {
        "project": cfg.project_name,
        "net_aep_p50_gwh": 480.5,
        "capacity_factor_p50": 0.34,
    }

    calls: Dict[str, Any] = {}

    def _fake_retrieve(c: ERA5RequestConfig) -> Path:
        calls["retrieve"] = c
        return sentinel_nc

    def _fake_build(nc: Path, c: ERA5RequestConfig) -> pd.DataFrame:
        calls["build"] = (nc, c)
        return sentinel_series

    def _fake_validate(s: pd.DataFrame, c: ERA5RequestConfig) -> Dict[str, Any]:
        calls["validate"] = s
        return coverage

    def _fake_compute(s: pd.DataFrame, c: ERA5RequestConfig) -> Dict[str, Any]:
        calls["compute"] = s
        return dict(aep)

    monkeypatch.setattr(era5_retrieval, "retrieve_era5_timeseries", _fake_retrieve)
    monkeypatch.setattr(era5_retrieval, "build_hub_height_series", _fake_build)
    monkeypatch.setattr(era5_retrieval, "validate_coverage", _fake_validate)
    monkeypatch.setattr(era5_retrieval, "compute_site_aep", _fake_compute)

    result = run(cfg)

    # Pipeline threaded the right objects through in order.
    assert calls["retrieve"] is cfg
    assert calls["build"][0] is sentinel_nc
    assert calls["validate"] is sentinel_series
    assert calls["compute"] is sentinel_series
    # Coverage + frozen vintage attached.
    assert result["coverage"] is coverage
    vintage = result["vintage"]
    assert vintage["reference_mode"] == "latest"
    assert vintage["start_year"] == 2023
    assert vintage["end_year"] == 2023
    assert vintage["dataset"] == ERA5_TIMESERIES_DATASET
    assert vintage["expected_hours"] == cfg.expected_hours
    assert vintage["actual_hours"] == 8760
    assert vintage["coverage_complete"] is True
    # #853.1: run() re-projects the production series' wd_100m into a display wind rose that
    # round-trips through this JSON manifest (default 12 sectors); display-only, no KPI touched.
    rose = result["wind_rose"]
    assert rose["n_sectors"] == 12
    assert len(rose["frequency"]) == 12
    assert rose["n_samples"] == 2  # both sentinel directions binned


def test_run_logs_incomplete_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run`` also handles the INCOMPLETE coverage log branch (line 371 ternary)."""
    cfg = _cfg(strict_coverage=False)
    coverage = {
        "actual_hours": 8640,
        "expected_hours": 8760,
        "coverage_complete": False,
        "missing_hours": 120,
    }
    monkeypatch.setattr(
        era5_retrieval, "retrieve_era5_timeseries", lambda c: Path("x.nc")
    )
    monkeypatch.setattr(
        era5_retrieval, "build_hub_height_series", lambda nc, c: pd.DataFrame()
    )
    monkeypatch.setattr(era5_retrieval, "validate_coverage", lambda s, c: coverage)
    monkeypatch.setattr(
        era5_retrieval,
        "compute_site_aep",
        lambda s, c: {"net_aep_p50_gwh": 470.0, "capacity_factor_p50": 0.33},
    )

    result = run(cfg)
    assert result["vintage"]["coverage_complete"] is False
    assert result["coverage"]["missing_hours"] == 120
    # The mocked series has no wd_100m column, so the display wind rose fails SOFT (an explicit
    # reason) rather than crashing the retrieval — a rose is display-only, the AEP is unaffected.
    assert result["wind_rose"]["derived"] is False
    assert "wind rose not derived" in result["wind_rose"]["reason"]


def test_main_prints_run_result_for_env_config(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``main`` loads ERA5_REQUEST_CONFIG, runs, and prints JSON (lines 378-382)."""
    cfg = _cfg(project_name="Env Site")
    captured_path: Dict[str, str] = {}

    def _fake_from_yaml(path: str) -> ERA5RequestConfig:
        captured_path["path"] = path
        return cfg

    monkeypatch.setattr(
        ERA5RequestConfig,
        "from_yaml",
        classmethod(lambda _cls, path: _fake_from_yaml(path)),
    )
    monkeypatch.setattr(
        era5_retrieval, "run", lambda c: {"project": c.project_name, "ok": True}
    )
    monkeypatch.setenv("ERA5_REQUEST_CONFIG", "config/custom_request.yaml")

    main()

    assert captured_path["path"] == "config/custom_request.yaml"
    out = json.loads(capsys.readouterr().out)
    assert out == {"project": "Env Site", "ok": True}


def test_main_refuses_to_run_without_a_config_when_env_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no env var, ``main`` stops: there is no default site config (#1759)."""
    calls: Dict[str, int] = {"run": 0}

    def _fake_run(_c: Any) -> Dict[str, bool]:
        calls["run"] += 1
        return {"ok": True}

    monkeypatch.setattr(era5_retrieval, "run", _fake_run)
    monkeypatch.delenv("ERA5_REQUEST_CONFIG", raising=False)

    with pytest.raises(SystemExit, match="ERA5_REQUEST_CONFIG"):
        main()
    assert calls["run"] == 0


# ── GWTF ARCH-01: shear fallbacks come from era5_config.yaml; latest needs a window ──


def test_shear_defaults_come_from_the_shared_analysis_config() -> None:
    from wind_resource import era5_retrieval as r

    assert r.load_shear_defaults() == r.SHEAR_DEFAULTS
    # The committed values are unchanged by the move (bit-identical results).
    assert r.SHEAR_DEFAULTS == {
        "alpha_min": 0.05,
        "alpha_max": 0.40,
        "alpha_default": 0.143,
    }


@pytest.mark.parametrize(
    ("shear", "match"),
    [
        (None, "missing wind_shear"),
        ({"alpha_min": 0.05, "alpha_max": 0.4}, "alpha_default"),
        ({"alpha_min": 0.0, "alpha_max": 0.4, "alpha_default": 0.143}, "alpha_min"),
        ({"alpha_min": 0.05, "alpha_max": 1.2, "alpha_default": 0.143}, "alpha_max"),
        ({"alpha_min": 0.05, "alpha_max": 0.4, "alpha_default": True}, "alpha_default"),
        ({"alpha_min": 0.2, "alpha_max": 0.4, "alpha_default": 0.143}, "alpha_min <="),
    ],
)
def test_shear_defaults_fail_closed(tmp_path, shear, match: str) -> None:
    from wind_resource.era5_retrieval import load_shear_defaults

    path = tmp_path / "era5_config.yaml"
    path.write_text(yaml.safe_dump({} if shear is None else {"wind_shear": shear}))
    with pytest.raises((KeyError, ValueError), match=match):
        load_shear_defaults(path)


@pytest.mark.parametrize(
    "reference",
    [
        {"mode": "latest"},
        {"mode": "latest", "n_years": 20},
        {"mode": "latest", "end_year_lag": 2},
    ],
)
def test_from_yaml_latest_requires_declared_window(tmp_path, reference) -> None:
    from wind_resource.era5_retrieval import ERA5RequestConfig

    path = tmp_path / "req.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "project": {"name": "L", "latitude": 8.27, "longitude": 79.75},
                "download": {"reference": reference},
                "turbine": {
                    "model": "iea_reference_10mw",
                    "num_turbines": 15,
                    "hub_height_m": 150,
                },
            }
        )
    )
    with pytest.raises(ValueError, match="download.reference"):
        ERA5RequestConfig.from_yaml(str(path))
