"""Import-safe runtime NumPy/netCDF4 ABI qualification guard (#2086).

Parent #2074. Keeps optional native dependencies (``netCDF4`` and ``py_wake``)
import-safe at module load time and verifies at call time that:
- ``numpy`` and ``netCDF4`` import cleanly with ``RuntimeWarning`` treated as an
  error (catching ``numpy.ndarray size changed`` ABI mismatches);
- an optional synthetic NetCDF4 round-trip succeeds in memory/temp storage;
- ``HOLD_UNION`` non-reliance (``F-5``, ``#1110``, ``v15.6.1``) is preserved and
  ``bankable`` remains ``False``.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import tempfile
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal


class NetcdfAbiGuardError(RuntimeError):
    """Raised when NumPy/netCDF4 native import or ABI round-trip fails."""


@dataclass(frozen=True, slots=True)
class NetcdfAbiReceipt:
    """Immutable receipt from runtime NumPy/netCDF4 ABI qualification."""

    schema_version: str
    numpy_version: str
    netcdf4_version: str
    pywake_checked: bool
    pywake_version: str | None
    roundtrip_verified: bool
    abi_compatible: bool
    bankable: bool
    independent_r3_approved: bool
    hold_union: tuple[str, ...]
    receipt_sha256: str


def _import_strict(
    module_name: str,
    importer: Callable[[str], Any],
) -> Any:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            return importer(module_name)
    except RuntimeWarning as exc:
        raise NetcdfAbiGuardError(
            f"ABI warning while importing {module_name}: {exc}"
        ) from exc
    except Exception as exc:
        raise NetcdfAbiGuardError(
            f"Actionable import failure for optional dependency {module_name}: {exc}"
        ) from exc


def qualify_netcdf_abi(
    *,
    check_pywake: bool = False,
    verify_roundtrip: bool = True,
    non_reliance_notice: str = (
        "Non-reliance: F-5, #1110, v15.6.1 active; dependency ABI receipt only."
    ),
    importer: Callable[[str], Any] | None = None,
) -> NetcdfAbiReceipt:
    """Verify warning-free NumPy/netCDF4 native imports and optional round-trip."""
    check_no_hold_withdrawal(non_reliance_notice, "netcdf_abi_guard")
    import_fn = importlib.import_module if importer is None else importer

    np_mod = _import_strict("numpy", import_fn)
    nc_mod = _import_strict("netCDF4", import_fn)
    np_ver = str(getattr(np_mod, "__version__", "unknown"))
    nc_ver = str(getattr(nc_mod, "__version__", "unknown"))

    pw_ver: str | None = None
    if check_pywake:
        pw_mod = _import_strict("py_wake", import_fn)
        pw_ver = str(getattr(pw_mod, "__version__", "unknown"))

    roundtrip_ok = False
    if verify_roundtrip:
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                nc_path = Path(tmpdir) / "abi_probe.nc"
                with nc_mod.Dataset(str(nc_path), "w") as ds:
                    ds.createDimension("x", 2)
                    var = ds.createVariable("probe", "f8", ("x",))
                    var[:] = [1.5, 2.5]
                with nc_mod.Dataset(str(nc_path), "r") as ds:
                    values = [float(v) for v in ds.variables["probe"][:]]
                if values != [1.5, 2.5]:
                    raise NetcdfAbiGuardError(
                        f"NetCDF4 round-trip mismatch: expected [1.5, 2.5], got {values!r}"
                    )
            roundtrip_ok = True
        except NetcdfAbiGuardError:
            raise
        except Exception as exc:
            raise NetcdfAbiGuardError(
                f"NetCDF4 synthetic round-trip failed: {exc}"
            ) from exc

    payload = {
        "schema_version": "deps.netcdf-abi-guard.v1",
        "numpy_version": np_ver,
        "netcdf4_version": nc_ver,
        "pywake_checked": check_pywake,
        "pywake_version": pw_ver,
        "roundtrip_verified": roundtrip_ok,
        "hold_union": list(HOLD_UNION),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return NetcdfAbiReceipt(
        schema_version="deps.netcdf-abi-guard.v1",
        numpy_version=np_ver,
        netcdf4_version=nc_ver,
        pywake_checked=check_pywake,
        pywake_version=pw_ver,
        roundtrip_verified=roundtrip_ok,
        abi_compatible=True,
        bankable=False,
        independent_r3_approved=False,
        hold_union=HOLD_UNION,
        receipt_sha256=digest,
    )
