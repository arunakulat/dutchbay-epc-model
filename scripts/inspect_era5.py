"""Import-safe ERA5 NetCDF structure inspector with strict ABI qualification (#2912).

Qualifies NumPy / netCDF4 / xarray native imports and C-ABI health before opening a
NetCDF file, prints a human-readable dataset structure summary, and returns a
JSON-safe metadata dictionary for programmatic callers.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence


def _ensure_netcdf_abi_qualified() -> Any:
    """Delegate lazy NetCDF/xarray ABI qualification to ``wind_resource.era5_retrieval``."""
    from wind_resource.era5_retrieval import (
        _ensure_netcdf_abi_qualified as _qualify_netcdf,
    )

    return _qualify_netcdf()


def inspect_era5_dataset(nc_path: str | Path) -> Dict[str, Any]:
    """Qualify NetCDF ABI, inspect ``nc_path``, print structure, and return summary dict.

    Args:
        nc_path: Path to the ERA5 NetCDF file to inspect.

    Returns:
        Dictionary with ``path``, ``dimensions``, ``coordinates``, and ``data_variables``.

    Raises:
        ValueError: If ``nc_path`` is blank, contains null/interpolation tokens, or is not a file.
        NetcdfAbiGuardError: If NumPy/netCDF4 runtime ABI qualification fails.
        NativeImportQualificationError: If native module import qualification fails.
    """
    if isinstance(nc_path, bool) or not isinstance(nc_path, (str, Path)):
        raise ValueError(f"nc_path must be a filesystem path, got {nc_path!r}")
    raw_str = str(nc_path).strip()
    if not raw_str or "\x00" in raw_str or "${" in raw_str:
        raise ValueError("nc_path must be a non-empty literal filesystem path")

    path = Path(raw_str)
    _ensure_netcdf_abi_qualified()
    if not path.is_file():
        raise FileNotFoundError(f"ERA5 NetCDF file not found: {path}")

    import xarray as xr

    raw_ds = xr.open_dataset(path)
    try:
        print("=" * 70)
        print("ERA5 DATASET STRUCTURE")
        print("=" * 70)

        dimensions: Dict[str, int] = {}
        print("\nDimensions:")
        for dim, size in raw_ds.sizes.items():
            size_i = int(size)
            dimensions[str(dim)] = size_i
            print(f"  {dim}: {size_i}")

        coordinates: Dict[str, Any] = {}
        print("\nCoordinates:")
        for coord in raw_ds.coords:
            coord_data = raw_ds.coords[coord]
            coord_key = str(coord)
            if coord_data.size > 0:
                if coord_data.ndim == 0:
                    scalar_repr = str(coord_data.values)
                    coordinates[coord_key] = {"ndim": 0, "value": scalar_repr}
                    print(f"  {coord}: {scalar_repr} (scalar)")
                else:
                    first_repr = str(coord_data.values.flat[0])
                    last_repr = str(coord_data.values.flat[-1])
                    shape_list = [int(s) for s in coord_data.shape]
                    coordinates[coord_key] = {
                        "ndim": int(coord_data.ndim),
                        "shape": shape_list,
                        "first": first_repr,
                        "last": last_repr,
                    }
                    print(
                        f"  {coord}: shape={tuple(shape_list)}, "
                        f"first={first_repr}, last={last_repr}"
                    )
            else:
                coordinates[coord_key] = {"ndim": int(coord_data.ndim), "shape": [0]}

        data_variables: Dict[str, Any] = {}
        print("\nData Variables:")
        for var in raw_ds.data_vars:
            var_da = raw_ds[var]
            dims_list = [str(d) for d in var_da.dims]
            shape_list = [int(s) for s in var_da.shape]
            data_variables[str(var)] = {"dims": dims_list, "shape": shape_list}
            print(f"  {var}: dims={tuple(dims_list)}, shape={tuple(shape_list)}")

        print("\n" + "=" * 70)
        print("FULL DATASET INFO:")
        print("=" * 70)
        print(raw_ds)

        return {
            "path": str(path),
            "dimensions": dimensions,
            "coordinates": coordinates,
            "data_variables": data_variables,
        }
    finally:
        close_fn = getattr(raw_ds, "close", None)
        if callable(close_fn):
            close_fn()


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point (no ``argparse``; accepts ``<era5.nc>`` or ``ERA5_INSPECT_NETCDF``)."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) > 1 or (len(args) == 1 and args[0] in ("-h", "--help")):
        sys.stderr.write("Usage: python scripts/inspect_era5.py <era5.nc>\n")
        return 2

    target = args[0] if len(args) == 1 else os.environ.get("ERA5_INSPECT_NETCDF", "")
    if not target or "${" in target:
        sys.stderr.write(
            "Error: supply a single literal <era5.nc> path or set ERA5_INSPECT_NETCDF.\n"
        )
        return 2

    try:
        inspect_era5_dataset(target)
    except Exception as exc:
        sys.stderr.write(f"Error inspecting ERA5 NetCDF: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
