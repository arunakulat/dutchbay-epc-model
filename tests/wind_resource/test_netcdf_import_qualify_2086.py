"""Positive and hostile negative controls for NumPy/netCDF4 import qualification (#2086)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from wind_resource.netcdf_import_qualify import (
    NativeImportQualificationError,
    qualify_numpy_netcdf4_imports,
)


def _healthy_importer(name: str) -> Any:
    if name == "numpy":
        return SimpleNamespace(__version__="2.1.3")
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


def test_qualify_healthy_numpy_netcdf4_and_xarray() -> None:
    receipt = qualify_numpy_netcdf4_imports(
        require_xarray=True, strict=True, importer=_healthy_importer
    )
    assert receipt.qualified is True
    assert receipt.numpy_version == "2.1.3"
    assert receipt.numpy_major == 2
    assert receipt.netcdf4_version == "1.7.2"
    assert receipt.netcdf4_lib_version == "4.9.2"
    assert receipt.hdf5_version == "1.14.3"
    assert receipt.xarray_version == "2025.1.1"
    assert receipt.failure_category is None
    assert receipt.failure_reason is None


def test_qualify_detects_numpy_abi_mismatch_in_strict_and_diagnostic_modes() -> None:
    def abi_broken(name: str) -> Any:
        if name == "numpy":
            return SimpleNamespace(__version__="2.2.0")
        raise ValueError(
            "numpy.dtype size changed, may indicate binary incompatibility. "
            "Expected 96 from C header, got 88 from PyObject"
        )

    with pytest.raises(NativeImportQualificationError, match=r"\[abi_mismatch\]"):
        qualify_numpy_netcdf4_imports(strict=True, importer=abi_broken)

    diag = qualify_numpy_netcdf4_imports(strict=False, importer=abi_broken)
    assert diag.qualified is False
    assert diag.numpy_version == "2.2.0"
    assert diag.numpy_major == 2
    assert diag.failure_category == "abi_mismatch"
    assert (
        diag.failure_reason is not None
        and "binary incompatibility" in diag.failure_reason
    )


def test_qualify_detects_missing_netcdf4_and_native_dlopen_error() -> None:
    def missing_nc(name: str) -> Any:
        if name == "numpy":
            return SimpleNamespace(__version__="1.26.4")
        raise ModuleNotFoundError("No module named 'netCDF4'")

    diag_missing = qualify_numpy_netcdf4_imports(strict=False, importer=missing_nc)
    assert diag_missing.qualified is False
    assert diag_missing.failure_category == "missing_dependency"

    def dlopen_broken(name: str) -> Any:
        if name == "numpy":
            return SimpleNamespace(__version__="1.26.4")
        raise OSError("dlopen(libnetcdf.dylib): Library not loaded")

    with pytest.raises(NativeImportQualificationError, match=r"\[native_load_error\]"):
        qualify_numpy_netcdf4_imports(strict=True, importer=dlopen_broken)


def test_qualify_rejects_blank_metadata_or_missing_dataset_symbol() -> None:
    def blank_version(name: str) -> Any:
        if name == "numpy":
            return SimpleNamespace(__version__="   ")
        return _healthy_importer(name)

    with pytest.raises(NativeImportQualificationError, match=r"\[invalid_metadata\]"):
        qualify_numpy_netcdf4_imports(strict=True, importer=blank_version)

    def no_dataset(name: str) -> Any:
        if name == "netCDF4":
            return SimpleNamespace(__version__="1.7.2")
        return _healthy_importer(name)

    with pytest.raises(NativeImportQualificationError, match=r"\[native_load_error\]"):
        qualify_numpy_netcdf4_imports(strict=True, importer=no_dataset)


def test_live_environment_diagnostic_probe_returns_structured_receipt() -> None:
    # Non-strict live probe must always return a structured receipt without crashing.
    receipt = qualify_numpy_netcdf4_imports(strict=False)
    assert receipt.numpy_version is not None
    assert isinstance(receipt.qualified, bool)
