"""Exercise native wind dependencies in fresh, warning-strict interpreters.

NumPy installs size-warning filters at import. Set the error policy afterwards
so an incompatible netCDF4 declaration cannot pass by importing NumPy first.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def _probe_environment() -> dict[str, str]:
    """Return the shared environment for cache initialization and native probes."""
    environment = os.environ.copy()
    environment.pop("PYTHONWARNINGS", None)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _warm_font_cache() -> None:
    """Build Matplotlib's cache separately, preserving native import diagnostics."""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import numpy; import warnings; warnings.simplefilter('error'); "
            "import matplotlib.font_manager",
        ],
        capture_output=True,
        text=True,
        env=_probe_environment(),
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "", result.stdout
    assert result.stderr in (
        "",
        "Matplotlib is building the font cache; this may take a moment.\n",
    ), result.stderr


def _run_probe(source: str, *arguments: str) -> None:
    """Run a native dependency probe without inheriting Python warning filters."""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", source, *arguments],
        capture_output=True,
        text=True,
        env=_probe_environment(),
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == "", result.stderr
    assert result.stdout.strip() == "native probe passed"


def test_probe_rejects_runtime_warnings() -> None:
    """Prove the probe rejects a RuntimeWarning after NumPy installs its filters."""
    with pytest.raises(AssertionError, match="RuntimeWarning: synthetic ABI control"):
        _run_probe(
            "import numpy; import warnings; warnings.simplefilter('error'); "
            "warnings.warn('synthetic ABI control', RuntimeWarning); "
            "print('native probe passed')"
        )


@pytest.mark.parametrize("module", ["netCDF4._netCDF4", "py_wake"])
def test_native_import_after_numpy_with_warnings_as_errors(
    module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Import the actual extension and its PyWake consumer with no suppression."""
    if module == "py_wake":
        monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "cold-font-cache"))
        _warm_font_cache()
    _run_probe(
        "import numpy; import warnings; warnings.simplefilter('error'); "
        f"import {module}; print('native probe passed')"
    )


@pytest.mark.parametrize("first", ["h5py", "netCDF4"])
def test_netcdf_round_trip_across_backends(tmp_path: Path, first: str) -> None:
    """Check compressed masked data through netCDF4, h5py and xarray in both orders."""
    _run_probe(
        """
import importlib
import sys
import numpy as np
import warnings
warnings.simplefilter('error')
importlib.import_module(sys.argv[2])
import h5py
import netCDF4
import xarray as xr

path = sys.argv[1]
values = np.array([[3.25, 8.5, 11.0], [4.0, 9.75, 12.25]], dtype='float64')
mask = np.array([[False, True, False], [False, False, False]])
with netCDF4.Dataset(path, 'w', format='NETCDF4') as dataset:
    dataset.createDimension('sample', None)
    dataset.createDimension('turbine', 3)
    dataset.title = 'source-independent ABI round trip'
    variable = dataset.createVariable(
        'wind_speed_ms', 'f8', ('sample', 'turbine'),
        compression='zlib', fill_value=-9999.0,
    )
    variable.units = 'm s-1'
    variable[:] = np.ma.array(values, mask=mask)
with netCDF4.Dataset(path) as dataset:
    assert dataset.dimensions['sample'].isunlimited()
    assert len(dataset.dimensions['sample']) == 2
    variable = dataset['wind_speed_ms']
    assert variable.filters()['zlib']
    assert variable.units == 'm s-1'
    np.testing.assert_array_equal(np.ma.getmaskarray(variable[:]), mask)
    np.testing.assert_array_equal(variable[:].compressed(), values[~mask])
with h5py.File(path, 'r') as dataset:
    np.testing.assert_array_equal(
        dataset['wind_speed_ms'][:], np.where(mask, -9999.0, values)
    )
with xr.open_dataset(path, engine='netcdf4') as dataset:
    assert dict(dataset.sizes) == {'sample': 2, 'turbine': 3}
    assert dataset.title == 'source-independent ABI round trip'
    assert dataset.wind_speed_ms.attrs['units'] == 'm s-1'
    np.testing.assert_allclose(
        dataset.wind_speed_ms.values, np.where(mask, np.nan, values),
        rtol=0, atol=0, equal_nan=True,
    )
print('native probe passed')
""",
        str(tmp_path / "synthetic.nc"),
        first,
    )
