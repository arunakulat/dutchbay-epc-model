# Runtime NumPy/netCDF4 ABI qualification guard (#2086)

Parent #2074. The opt-in guard (`analytics/netcdf_abi_guard.py`) keeps
optional native dependencies (`netCDF4`, `py_wake`) import-safe at module load
time and checks at call time that:

- `numpy` and `netCDF4` (and optionally `py_wake`) import without
  `RuntimeWarning` (catching `numpy.ndarray size changed` ABI drift);
- a synthetic temp-file NetCDF4 Dataset write/read round-trip preserves exact
  values;
- `HOLD_UNION` (`F-5`, `#1110`, `v15.6.1`) is preserved and `bankable=False`.
