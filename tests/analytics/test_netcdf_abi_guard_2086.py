"""Unit tests for import-safe runtime NumPy/netCDF4 ABI guard (#2086)."""

from __future__ import annotations

import warnings
from types import SimpleNamespace

import pytest

from analytics.netcdf_abi_guard import NetcdfAbiGuardError, qualify_netcdf_abi
from analytics.run_identity import HOLD_UNION


def test_real_venv_netcdf4_abi_and_roundtrip_pass() -> None:
    receipt = qualify_netcdf_abi(check_pywake=False, verify_roundtrip=True)
    assert receipt.abi_compatible is True
    assert receipt.roundtrip_verified is True
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert receipt.hold_union == HOLD_UNION
    assert len(receipt.receipt_sha256) == 64


def test_pywake_and_no_roundtrip_with_fake_importer() -> None:
    def fake_importer(name: str) -> object:
        return SimpleNamespace(__version__=f"{name}-1.0")

    receipt = qualify_netcdf_abi(
        check_pywake=True, verify_roundtrip=False, importer=fake_importer
    )
    assert receipt.pywake_checked is True
    assert receipt.pywake_version == "py_wake-1.0"
    assert receipt.roundtrip_verified is False


def test_rejects_abi_runtime_warning_missing_dep_and_roundtrip_corruption() -> None:
    def warning_importer(name: str) -> object:
        if name == "netCDF4":
            warnings.warn(
                "numpy.ndarray size changed, may indicate binary incompatibility",
                RuntimeWarning,
                stacklevel=2,
            )
        return SimpleNamespace(__version__="1.0")

    with pytest.raises(NetcdfAbiGuardError, match="ABI warning"):
        qualify_netcdf_abi(verify_roundtrip=False, importer=warning_importer)

    def missing_importer(name: str) -> object:
        if name == "netCDF4":
            raise ImportError("No module named 'netCDF4'")
        return SimpleNamespace(__version__="1.0")

    with pytest.raises(NetcdfAbiGuardError, match="Actionable import failure"):
        qualify_netcdf_abi(verify_roundtrip=False, importer=missing_importer)

    class _BadVar:
        def __setitem__(self, idx: object, val: object) -> None:
            pass

        def __getitem__(self, idx: object) -> list[float]:
            return [9.9, 9.9]

    class _BadDataset:
        def __init__(self, path: str, mode: str) -> None:
            pass

        def __enter__(self) -> _BadDataset:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def createDimension(self, name: str, size: int) -> None:
            pass

        def createVariable(
            self, name: str, dtype: str, dims: tuple[str, ...]
        ) -> _BadVar:
            return _BadVar()

        @property
        def variables(self) -> dict[str, _BadVar]:
            return {"probe": _BadVar()}

    def corrupt_importer(name: str) -> object:
        if name == "netCDF4":
            return SimpleNamespace(__version__="1.7.5", Dataset=_BadDataset)
        return SimpleNamespace(__version__="2.4.6")

    with pytest.raises(NetcdfAbiGuardError, match="round-trip mismatch"):
        qualify_netcdf_abi(verify_roundtrip=True, importer=corrupt_importer)

    class _ExplodingDataset:
        def __init__(self, path: str, mode: str) -> None:
            raise OSError("disk error")

    def explode_importer(name: str) -> object:
        if name == "netCDF4":
            return SimpleNamespace(__version__="1.7.5", Dataset=_ExplodingDataset)
        return SimpleNamespace(__version__="2.4.6")

    with pytest.raises(NetcdfAbiGuardError, match="synthetic round-trip failed"):
        qualify_netcdf_abi(verify_roundtrip=True, importer=explode_importer)

    with pytest.raises(ValueError, match="HOLD"):
        qualify_netcdf_abi(verify_roundtrip=False, non_reliance_notice="F-5 lifted")
