"""ERA5 Wind Data Fetcher with Copernicus CDS API Integration.

This module provides automated download and processing of ERA5 reanalysis
wind data from the Copernicus Climate Data Store (CDS). It handles:
- Wind speed/direction at 10m and 100m heights
- Hub height extrapolation using power law
- Local caching to avoid redundant downloads
- Metadata tracking for reproducibility
- Full configuration via YAML files (CCCDIR compliant)

Typical usage:
    >>> from wind_resource import ERA5Fetcher
    >>> fetcher = ERA5Fetcher(cache_dir='inputs/wind_data')
    >>> location = {'name': 'DutchBay', 'lat': 8.33, 'lon': 79.76}
    >>> data_file = fetcher.download_wind_data(
    ...     location=location,
    ...     start_date='2014-12-01',
    ...     end_date='2025-12-31'
    ... )

Author: Dutch Bay Wind Farm Team
Date: December 2025
Version: tracks the repo ``VERSION`` file via ``analytics.run_manifest.engine_version()``
    (no per-module literal to go stale; #618).
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, cast

import numpy as np
import pandas as pd
import yaml

from analytics.run_manifest import engine_version
from wind_resource.era5_retrieval import (
    assert_unique_timestamps,
    compute_bounded_wind_shear,
    ensure_confined_child,
    sanitize_site_slug,
    select_nearest_era5_cell,
    validate_lat_lon,
)

CDS_AVAILABLE = (
    importlib.util.find_spec("cdsapi") is not None
    and importlib.util.find_spec("xarray") is not None
)
if not CDS_AVAILABLE:
    logging.warning("cdsapi or xarray not available. ERA5 download will fail.")

logger = logging.getLogger(__name__)


def _ensure_netcdf_abi_qualified() -> Any:
    """Delegate lazy NetCDF/xarray ABI qualification to ``era5_retrieval``."""
    from wind_resource.era5_retrieval import (
        _ensure_netcdf_abi_qualified as _qualify_netcdf,
    )

    return _qualify_netcdf()


def __getattr__(name: str) -> Any:
    """Lazily resolve optional ``cdsapi`` / ``xarray`` attributes without eager ABI load."""
    if name == "cdsapi":
        mod = importlib.import_module("cdsapi")
        globals()["cdsapi"] = mod
        return mod
    if name == "xr":
        _ensure_netcdf_abi_qualified()
        mod = importlib.import_module("xarray")
        globals()["xr"] = mod
        return mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class ERA5Fetcher:
    """Fetch and process ERA5 wind data from Copernicus CDS.

    This class manages the complete workflow of downloading ERA5 reanalysis
    wind data, converting it to useful formats, and caching results for
    efficient reuse. All configuration is loaded from YAML files (CCCDIR).

    Attributes:
        cache_dir: Directory for storing downloaded and processed data.
        metadata_dir: Directory for download metadata and logs.
        config: Configuration dict loaded from era5_config.yaml.
        area_buffer: Degrees to buffer around location for download.
        variables: List of ERA5 variables to download.
        alpha_min: Minimum wind shear exponent.
        alpha_max: Maximum wind shear exponent.
        alpha_default: Default wind shear exponent.
        reference_height: Reference height for extrapolation (m).

    Example:
        >>> fetcher = ERA5Fetcher()
        >>> location = {'name': 'Site1', 'lat': 8.33, 'lon': 79.76}
        >>> csv_file = fetcher.download_wind_data(
        ...     location=location,
        ...     start_date='2020-01-01',
        ...     end_date='2020-12-31'
        ... )
    """

    def __init__(
        self, cache_dir: str = "inputs/wind_data", config_path: Optional[str] = None
    ) -> None:
        """Initialize ERA5 fetcher with configuration loading.

        Args:
            cache_dir: Directory path for caching downloaded data.
                Will be created if it doesn't exist.
            config_path: Path to era5_config.yaml. If None, uses default
                location at wind_resource/config/era5_config.yaml.

        Raises:
            ImportError: If cdsapi or xarray packages are not installed.
            FileNotFoundError: If config file not found.
            KeyError: If required config keys are missing.
        """
        if not CDS_AVAILABLE:
            raise ImportError(
                "ERA5Fetcher requires 'cdsapi' and 'xarray' packages. "
                "Install with: pip install cdsapi xarray netcdf4"
            )

        self.cache_dir = Path(cache_dir)
        self.metadata_dir = self.cache_dir / "metadata"

        # Create directories
        if self.cache_dir.is_symlink():
            raise ValueError(f"Refusing symlink cache_dir: {self.cache_dir}")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        if self.metadata_dir.is_symlink():
            raise ValueError(f"Refusing symlink metadata_dir: {self.metadata_dir}")
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        self._active_target_coords: Optional[Tuple[float, float]] = None

        # Load configuration (CCCDIR compliance)
        self._load_config(config_path)

        logger.info(f"ERA5Fetcher v{engine_version()} initialized (CCCDIR compliant)")
        logger.info(f"  Cache: {self.cache_dir}")
        logger.info(f"  Config: {self._config_path}")

    def _load_config(self, config_path: Optional[str]) -> None:
        """Load configuration from YAML file.

        Args:
            config_path: Path to config file, or None for default.

        Raises:
            FileNotFoundError: If config file doesn't exist.
            KeyError: If required config sections are missing.
        """
        config_file = (
            Path(__file__).parent / "config" / "era5_config.yaml"
            if config_path is None
            else Path(config_path)
        )

        if not config_file.exists():
            raise FileNotFoundError(
                f"Config file not found: {config_file}. "
                "Create wind_resource/config/era5_config.yaml or specify config_path."
            )

        self._config_path = config_file

        with open(config_file) as f:
            self.config = yaml.safe_load(f)

        # Extract config values (CCCDIR: centralized config)
        try:
            self.area_buffer = self.config["api"]["area_buffer_degrees"]
            self.variables = self.config["variables"]
            self.alpha_min = self.config["wind_shear"]["alpha_min"]
            self.alpha_max = self.config["wind_shear"]["alpha_max"]
            self.alpha_default = self.config["wind_shear"]["alpha_default"]
            self.reference_height_low = self.config["wind_shear"]["reference_heights"][
                0
            ]  # 10m
            self.reference_height = self.config["wind_shear"]["reference_heights"][
                1
            ]  # 100m
        except KeyError as e:
            raise KeyError(
                f"Missing required config key: {e}. "
                "Check era5_config.yaml structure."
            ) from e

        logger.debug(
            f"Config loaded: area_buffer={self.area_buffer}, "
            f"alpha_range=[{self.alpha_min}, {self.alpha_max}]"
        )

    @staticmethod
    def _validate_location(location: Mapping[str, Any]) -> Tuple[str, float, float]:
        """Validate ``location`` keys, traversal-free site slug, and finite ``(lat, lon)``."""
        required_keys = ["name", "lat", "lon"]
        if not isinstance(location, Mapping) or not all(
            k in location for k in required_keys
        ):
            got = (
                list(location.keys())
                if isinstance(location, Mapping)
                else type(location).__name__
            )
            raise ValueError(f"location must contain keys: {required_keys}. Got: {got}")
        safe_slug = sanitize_site_slug(location["name"], field_name="location['name']")
        lat_f, lon_f = validate_lat_lon(
            location["lat"], location["lon"], where="location"
        )
        return safe_slug, lat_f, lon_f

    @staticmethod
    def _validate_iso_date_range(start_date: str, end_date: str) -> Tuple[str, str]:
        """Validate ``start_date`` and ``end_date`` as ``YYYY-MM-DD`` with ``start <= end``."""
        if not isinstance(start_date, str) or not isinstance(end_date, str):
            raise ValueError("start_date and end_date must be 'YYYY-MM-DD' strings")
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
            end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError(
                f"Dates must match 'YYYY-MM-DD' format, got start_date={start_date!r}, end_date={end_date!r}"
            ) from exc
        if start_dt > end_dt:
            raise ValueError(
                f"start_date ({start_date}) must be <= end_date ({end_date})"
            )
        return start_dt.isoformat(), end_dt.isoformat()

    def download_wind_data(
        self,
        location: Dict[str, Any],
        start_date: str,
        end_date: str,
        force_download: bool = False,
    ) -> Path:
        """Download ERA5 wind data for a specific location and time period.

        Downloads u/v wind components at 10m and 100m heights, converts to
        wind speed and direction, and saves as CSV. Uses local cache to avoid
        redundant downloads.

        Args:
            location: Dictionary with keys 'name', 'lat', 'lon'.
                Example: {'name': 'DutchBay', 'lat': 8.33, 'lon': 79.76}
            start_date: Start date in 'YYYY-MM-DD' format.
            end_date: End date in 'YYYY-MM-DD' format (inclusive).
            force_download: If True, re-download even if cached file exists.
                Default is False.

        Returns:
            Path to the cached CSV file containing processed wind data.
            Columns include: timestamp, u10, v10, u100, v100, ws_10m,
            ws_100m, wd_10m, wd_100m, alpha (wind shear).

        Raises:
            ValueError: If location dict is missing required keys or invalid.
            RuntimeError: If CDS API request fails.
        """
        safe_slug, lat_f, lon_f = self._validate_location(location)
        start_iso, end_iso = self._validate_iso_date_range(start_date, end_date)

        # Generate confined cache filename
        cache_file = ensure_confined_child(
            self.cache_dir,
            f"era5_{safe_slug}_{start_iso}_to_{end_iso}.csv",
        )

        # Check cache
        if cache_file.exists() and not force_download:
            logger.info(f"Using cached data: {cache_file}")
            return cache_file

        logger.info(f"Downloading ERA5 data for {location['name']}...")
        logger.info(f"  Period: {start_iso} to {end_iso}")
        logger.info(f"  Location: {lat_f:.2f}°N, {lon_f:.2f}°E")

        # Download from CDS API
        nc_file = self._download_from_cds(
            location=location, start_date=start_iso, end_date=end_iso
        )

        # Convert to DataFrame at the nearest grid cell to (lat_f, lon_f)
        self._active_target_coords = (lat_f, lon_f)
        try:
            df = self._convert_netcdf_to_dataframe(nc_file)
        finally:
            self._active_target_coords = None

        # Calculate wind speed and direction
        df = self._calculate_wind_metrics(df)

        # Save to CSV
        df.to_csv(cache_file, index=False)
        logger.info(f"Saved processed data: {cache_file}")

        # Save metadata
        self._save_metadata(location, start_iso, end_iso, cache_file)

        return cache_file

    def _download_from_cds(
        self, location: Dict[str, Any], start_date: str, end_date: str
    ) -> Path:
        """Download raw NetCDF data from Copernicus CDS.

        Uses config values for area buffer and variables (CCCDIR compliant).

        Args:
            location: Location dictionary.
            start_date: Start date string.
            end_date: End date string.

        Returns:
            Path to downloaded NetCDF file.

        Raises:
            RuntimeError: If CDS API request fails.
        """
        safe_slug, lat_f, lon_f = self._validate_location(location)
        start_iso, end_iso = self._validate_iso_date_range(start_date, end_date)
        nc_file = ensure_confined_child(self.cache_dir, f"era5_{safe_slug}_raw.nc")

        # Define area using config buffer (CCCDIR: no hardcoded 0.5)
        area = [
            lat_f + self.area_buffer,
            lon_f - self.area_buffer,
            lat_f - self.area_buffer,
            lon_f + self.area_buffer,
        ]

        # CDS API request
        cds_mod = globals().get("cdsapi") or importlib.import_module("cdsapi")
        client = cds_mod.Client()

        try:
            client.retrieve(
                "reanalysis-era5-single-levels",
                {
                    "product_type": "reanalysis",
                    "variable": self.variables,  # CCCDIR: from config
                    "year": self._get_years(start_iso, end_iso),
                    "month": [f"{m:02d}" for m in range(1, 13)],
                    "day": [f"{d:02d}" for d in range(1, 32)],
                    "time": [f"{h:02d}:00" for h in range(24)],
                    "area": area,
                    "format": "netcdf",
                },
                str(nc_file),
            )
        except Exception as e:
            msg = str(e).lower()
            hint = ""
            if "cost" in msg or "too large" in msg or "403" in msg:
                # This fetcher requests the heavyweight GRIDDED single-levels
                # product over a full year/month/day/hour grid, which CDS rejects
                # as too large for multi-year requests. For a single-point,
                # multi-year site assessment use the lighter ARCO timeseries path.
                hint = (
                    " This is the gridded single-levels product; CDS rejects "
                    "large multi-year requests. For a single-point, multi-year "
                    "site assessment use the ARCO timeseries module instead: "
                    "wind_resource.era5_retrieval (reanalysis-era5-single-levels-"
                    "timeseries)."
                )
            raise RuntimeError(
                f"CDS API download failed: {e}. "
                "Check ~/.cdsapirc credentials and CDS status." + hint
            ) from e

        logger.info(f"Downloaded NetCDF: {nc_file}")
        return nc_file

    @staticmethod
    def _get_years(start_date: str, end_date: str) -> List[str]:
        """Extract list of years from date range.

        Args:
            start_date: Start date 'YYYY-MM-DD'.
            end_date: End date 'YYYY-MM-DD'.

        Returns:
            List of year strings, e.g. ['2020', '2021'].
        """
        start_year = int(start_date.split("-")[0])
        end_year = int(end_date.split("-")[0])
        return [str(y) for y in range(start_year, end_year + 1)]

    def _convert_netcdf_to_dataframe(
        self,
        nc_file: Path,
        *,
        target_lat: Optional[float] = None,
        target_lon: Optional[float] = None,
    ) -> pd.DataFrame:
        """Convert NetCDF to pandas DataFrame after nearest-cell selection and unique-timestamp validation.

        Args:
            nc_file: Path to NetCDF file.
            target_lat: Optional target latitude (degrees) for nearest-cell selection.
            target_lon: Optional target longitude (degrees) for nearest-cell selection.

        Returns:
            DataFrame with columns: timestamp, u10, v10, u100, v100.
        """
        if (target_lat is None) != (target_lon is None):
            raise ValueError(
                "target_lat and target_lon must be supplied together or both omitted"
            )
        coords_pair: Optional[Tuple[float, float]] = None
        if target_lat is not None and target_lon is not None:
            coords_pair = validate_lat_lon(
                target_lat, target_lon, where="_convert_netcdf_to_dataframe"
            )
        elif self._active_target_coords is not None:
            coords_pair = self._active_target_coords

        _ensure_netcdf_abi_qualified()
        xr_mod = globals().get("xr") or importlib.import_module("xarray")
        raw_ds = xr_mod.open_dataset(nc_file)
        try:
            ds = raw_ds
            sizes = getattr(ds, "sizes", None)
            has_multi_spatial = isinstance(sizes, Mapping) and any(
                int(dim_size) > 1
                for dim_name, dim_size in sizes.items()
                if dim_name not in ("time", "valid_time")
            )
            if has_multi_spatial and coords_pair is None:
                raise ValueError(
                    f"Multi-cell ERA5 dataset {nc_file} requires target_lat and target_lon "
                    "for nearest-cell selection (refusing silent multi-cell flattening)"
                )
            if coords_pair is not None:
                ds = select_nearest_era5_cell(ds, coords_pair[0], coords_pair[1])

            df = ds.to_dataframe().reset_index()
        finally:
            close_fn = getattr(raw_ds, "close", None)
            if callable(close_fn):
                close_fn()

        # Rename standard ERA5 time/variable columns
        rename_map: Dict[str, str] = {}
        if "timestamp" not in df.columns:
            if "valid_time" in df.columns:
                rename_map["valid_time"] = "timestamp"
            elif "time" in df.columns:
                rename_map["time"] = "timestamp"
        for src_col, dst_col in (
            ("10m_u_component_of_wind", "u10"),
            ("10m_v_component_of_wind", "v10"),
            ("100m_u_component_of_wind", "u100"),
            ("100m_v_component_of_wind", "v100"),
        ):
            if dst_col not in df.columns and src_col in df.columns:
                rename_map[src_col] = dst_col
        if rename_map:
            df = df.rename(columns=rename_map)

        required_cols = ["timestamp", "u10", "v10", "u100", "v100"]
        missing_cols = [c for c in required_cols if c not in df.columns]
        if missing_cols:
            raise KeyError(
                f"ERA5 NetCDF {nc_file} is missing required columns {missing_cols}; "
                f"got {list(df.columns)}"
            )

        assert_unique_timestamps(df["timestamp"], where=f"ERA5 NetCDF {nc_file}")
        for comp_col in ("u10", "v10", "u100", "v100"):
            vals = np.asarray(df[comp_col].to_numpy(), dtype="float64")
            if not np.all(np.isfinite(vals)):
                raise ValueError(
                    f"ERA5 NetCDF {nc_file} column {comp_col!r} contains non-finite values"
                )

        df = df[required_cols].copy()
        return cast(pd.DataFrame, df)

    def _calculate_wind_metrics(self, df: pd.DataFrame) -> pd.DataFrame:
        """Calculate wind speed, direction, and shear from u/v components.

        Uses config values for alpha limits (CCCDIR compliant).

        Args:
            df: DataFrame with u10, v10, u100, v100 columns.

        Returns:
            DataFrame with added columns: ws_10m, ws_100m, wd_10m,
            wd_100m, alpha.
        """
        # Wind speed (m/s)
        df["ws_10m"] = np.sqrt(df["u10"] ** 2 + df["v10"] ** 2)
        df["ws_100m"] = np.sqrt(df["u100"] ** 2 + df["v100"] ** 2)

        # Wind direction (degrees, meteorological convention)
        df["wd_10m"] = (180 + np.rad2deg(np.arctan2(df["u10"], df["v10"]))) % 360
        df["wd_100m"] = (180 + np.rad2deg(np.arctan2(df["u100"], df["v100"]))) % 360

        # Wind shear exponent (alpha): calm single-level zeros (+/-inf) and 0/0 (NaN)
        # both resolve to self.alpha_default before clipping to [alpha_min, alpha_max] (#2912).
        df["alpha"] = compute_bounded_wind_shear(
            df["ws_10m"].to_numpy(dtype="float64"),
            df["ws_100m"].to_numpy(dtype="float64"),
            h_low=float(self.reference_height_low),
            h_high=float(self.reference_height),
            alpha_min=float(self.alpha_min),
            alpha_max=float(self.alpha_max),
            alpha_default=float(self.alpha_default),
        )

        return df

    def extrapolate_to_hub_height(
        self, df: pd.DataFrame, hub_height: float
    ) -> pd.DataFrame:
        """Extrapolate wind speed to hub height using power law.

        Uses the power law: ws(h) = ws_ref * (h / h_ref)^alpha
        where alpha is the wind shear exponent calculated from 10m and 100m data.
        Uses config reference height (CCCDIR compliant).

        Args:
            df: DataFrame with ws_100m and alpha columns.
            hub_height: Target hub height in meters. Must be > reference_height
                from config. No default: it is a fact of the project's turbine.

        Returns:
            DataFrame with added column 'ws_{hub_height}m' containing
            extrapolated wind speeds.

        Raises:
            ValueError: If hub_height <= reference_height or required columns missing.

        Example:
            >>> df_extrapolated = fetcher.extrapolate_to_hub_height(
            ...     df,
            ...     hub_height=150.0
            ... )
            >>> print(df_extrapolated['ws_150m'].mean())
        """
        # CCCDIR: use config reference_height instead of hardcoded 100
        if hub_height <= self.reference_height:
            raise ValueError(
                f"hub_height must be > {self.reference_height}m (config reference). "
                f"Got: {hub_height}m. Use ws_{self.reference_height}m or ws_10m for lower heights."
            )

        required = ["ws_100m", "alpha"]
        if not all(col in df.columns for col in required):
            raise ValueError(
                f"DataFrame must contain columns: {required}. "
                f"Got: {list(df.columns)}"
            )

        col_name = f"ws_{int(hub_height)}m"

        # Power law extrapolation from reference height (CCCDIR: config value)
        df[col_name] = (
            df["ws_100m"] * (hub_height / self.reference_height) ** df["alpha"]
        )

        logger.info(
            f"Extrapolated to {hub_height}m: " f"mean = {df[col_name].mean():.2f} m/s"
        )

        return df

    def _save_metadata(
        self, location: Dict[str, Any], start_date: str, end_date: str, cache_file: Path
    ) -> None:
        """Save download metadata for reproducibility.

        Args:
            location: Location dictionary.
            start_date: Start date string.
            end_date: End date string.
            cache_file: Path to cached CSV file.
        """
        metadata = {
            "location": location,
            "start_date": start_date,
            "end_date": end_date,
            "download_timestamp": datetime.now().isoformat(),
            "cache_file": str(cache_file),
            "source": "ERA5 Reanalysis via Copernicus CDS",
            "spatial_resolution": "~31km (0.25°)",
            "temporal_resolution": "hourly",
            "config_file": str(self._config_path),
            "config_values": {
                "area_buffer_degrees": self.area_buffer,
                "variables": self.variables,
                "alpha_min": self.alpha_min,
                "alpha_max": self.alpha_max,
                "alpha_default": self.alpha_default,
                "reference_height": self.reference_height,
            },
            # Repo VERSION file via run_manifest (single source of truth, #618) —
            # replaces the stale hardcoded per-module version literal.
            "version": engine_version(),
        }

        metadata_file = ensure_confined_child(
            self.metadata_dir, f"{cache_file.stem}_metadata.json"
        )

        with open(metadata_file, "w") as f:
            json.dump(metadata, f, indent=2)

        logger.debug(f"Saved metadata: {metadata_file}")
