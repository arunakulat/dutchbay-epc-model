"""Fail-closed NumPy / netCDF4 native import and ABI qualification probe (#2086).

Qualifies native C-extension importability and ABI compatibility between ``numpy``
and ``netCDF4`` (and optionally ``xarray``) before ERA5/WHALE NetCDF pipelines run.
Detects missing wheels, ``numpy.dtype size changed`` ABI mismatches, and dynamic
library load errors cleanly with structured receipts or fail-closed exceptions.
"""

from __future__ import annotations

import importlib
import re
import warnings
from dataclasses import dataclass
from typing import Any, Callable, Final

_MAJOR_RE: Final[re.Pattern[str]] = re.compile(r"^(\d+)(?:\.|$)")


class NativeImportQualificationError(RuntimeError):
    """Raised in strict mode when NumPy/netCDF4 native import qualification fails."""


@dataclass(frozen=True, slots=True)
class NativeImportQualificationReceipt:
    """Immutable diagnostic receipt for NumPy/netCDF4 native import qualification."""

    qualified: bool
    numpy_version: str | None
    numpy_major: int | None
    netcdf4_version: str | None
    netcdf4_lib_version: str | None
    hdf5_version: str | None
    xarray_version: str | None
    failure_category: str | None = None
    failure_reason: str | None = None


def _clean_version(module: Any, attr: str = "__version__") -> str | None:
    raw = getattr(module, attr, None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _parse_major(version: str) -> int | None:
    match = _MAJOR_RE.match(version)
    if match is None:
        return None
    return int(match.group(1))


def _classify_import_exception(exc: BaseException) -> str:
    if isinstance(exc, RuntimeWarning):
        return "abi_mismatch"
    msg = str(exc).lower()
    if isinstance(exc, ValueError) and (
        "dtype size changed" in msg
        or "binary incompatibility" in msg
        or "abi" in msg
        or "numpy" in msg
    ):
        return "abi_mismatch"
    if isinstance(exc, ModuleNotFoundError):
        return "missing_dependency"
    if isinstance(exc, (ImportError, OSError)):
        if "binary incompatibility" in msg or "dtype size changed" in msg:
            return "abi_mismatch"
        return "native_load_error"
    return "native_load_error"


def _import_with_warning_guard(
    module_name: str,
    importer: Callable[[str], Any],
) -> Any:
    """Import ``module_name`` with ``RuntimeWarning`` promoted to failure (#2912)."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        return importer(module_name)


def _fail(
    *,
    strict: bool,
    category: str,
    reason: str,
    numpy_version: str | None = None,
    numpy_major: int | None = None,
    netcdf4_version: str | None = None,
    netcdf4_lib_version: str | None = None,
    hdf5_version: str | None = None,
    xarray_version: str | None = None,
) -> NativeImportQualificationReceipt:
    if strict:
        raise NativeImportQualificationError(f"[{category}] {reason}")
    return NativeImportQualificationReceipt(
        qualified=False,
        numpy_version=numpy_version,
        numpy_major=numpy_major,
        netcdf4_version=netcdf4_version,
        netcdf4_lib_version=netcdf4_lib_version,
        hdf5_version=hdf5_version,
        xarray_version=xarray_version,
        failure_category=category,
        failure_reason=reason,
    )


def qualify_numpy_netcdf4_imports(
    *,
    require_xarray: bool = False,
    strict: bool = True,
    importer: Callable[[str], Any] = importlib.import_module,
) -> NativeImportQualificationReceipt:
    """Qualify ``numpy`` and ``netCDF4`` (and optionally ``xarray``) native imports."""
    try:
        np_mod = _import_with_warning_guard("numpy", importer)
    except (ImportError, OSError, ValueError, RuntimeWarning) as exc:
        return _fail(
            strict=strict,
            category=_classify_import_exception(exc),
            reason=f"Failed to import numpy: {exc}",
        )

    np_version = _clean_version(np_mod)
    if np_version is None:
        return _fail(
            strict=strict,
            category="invalid_metadata",
            reason="Imported numpy module has missing or blank __version__",
        )
    np_major = _parse_major(np_version)
    if np_major is None:
        return _fail(
            strict=strict,
            category="invalid_metadata",
            reason=f"Unable to parse numpy major version from {np_version!r}",
            numpy_version=np_version,
        )

    try:
        nc_mod = _import_with_warning_guard("netCDF4", importer)
    except (ImportError, OSError, ValueError, RuntimeWarning) as exc:
        return _fail(
            strict=strict,
            category=_classify_import_exception(exc),
            reason=f"Failed to import netCDF4 against numpy {np_version}: {exc}",
            numpy_version=np_version,
            numpy_major=np_major,
        )

    nc_version = _clean_version(nc_mod)
    if nc_version is None:
        return _fail(
            strict=strict,
            category="invalid_metadata",
            reason="Imported netCDF4 module has missing or blank __version__",
            numpy_version=np_version,
            numpy_major=np_major,
        )
    if getattr(nc_mod, "Dataset", None) is None:
        return _fail(
            strict=strict,
            category="native_load_error",
            reason="Imported netCDF4 module does not expose Dataset",
            numpy_version=np_version,
            numpy_major=np_major,
            netcdf4_version=nc_version,
        )

    nc_lib_version = _clean_version(nc_mod, "__netcdf4libversion__")
    hdf5_version = _clean_version(nc_mod, "__hdf5libversion__")

    xr_version: str | None = None
    if require_xarray:
        try:
            xr_mod = _import_with_warning_guard("xarray", importer)
        except (ImportError, OSError, ValueError, RuntimeWarning) as exc:
            return _fail(
                strict=strict,
                category=_classify_import_exception(exc),
                reason=f"Failed to import xarray against numpy {np_version}: {exc}",
                numpy_version=np_version,
                numpy_major=np_major,
                netcdf4_version=nc_version,
                netcdf4_lib_version=nc_lib_version,
                hdf5_version=hdf5_version,
            )
        xr_version = _clean_version(xr_mod)
        if xr_version is None:
            return _fail(
                strict=strict,
                category="invalid_metadata",
                reason="Imported xarray module has missing or blank __version__",
                numpy_version=np_version,
                numpy_major=np_major,
                netcdf4_version=nc_version,
                netcdf4_lib_version=nc_lib_version,
                hdf5_version=hdf5_version,
            )

    return NativeImportQualificationReceipt(
        qualified=True,
        numpy_version=np_version,
        numpy_major=np_major,
        netcdf4_version=nc_version,
        netcdf4_lib_version=nc_lib_version,
        hdf5_version=hdf5_version,
        xarray_version=xr_version,
        failure_category=None,
        failure_reason=None,
    )


__all__ = [
    "NativeImportQualificationError",
    "NativeImportQualificationReceipt",
    "qualify_numpy_netcdf4_imports",
]
