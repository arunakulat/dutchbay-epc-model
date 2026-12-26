"""Config-driven ERA5 retrieval + site AEP for any RE project location.

Retrieves the Copernicus CDS ERA5 single-levels TIMESERIES product (ARCO/Zarr) for a
single lat/lon point, builds a clean hourly hub-height wind series, and computes net
AEP through the project's canonical power curve via :class:`EnergyCalculator`.

Generalises the wind-resource pipeline beyond DutchBay: any user supplies their own
Copernicus CDS key (in ``~/.cdsapirc``) and a project centre (lat/lon), and the tool
fetches + computes for that site. See issue #177.

Reference period (issue #178 follow-up):
- ``mode: latest`` resolves the most recent ``n_years`` *complete* ERA5 final-data years
  at assessment time (``end_year = current_year - end_year_lag``, lag 2 covers the ~2-3
  month final-data latency), then **freezes** the resolved window into the result's
  ``vintage`` block for reproducibility. ``mode: fixed`` pins an explicit span.
- A **coverage guard** asserts the retrieved series fully covers the requested window
  (leap-aware), so a partial/latency-truncated series never silently passes.

GWTF: config-first (YAML), fully typed, no hardcoded site constants, no ``argparse``
or ``input()``. Credentials live ONLY in ``~/.cdsapirc`` (cdsapi default) and are NEVER
written to the repo.

Typical usage:
    >>> from wind_resource.era5_retrieval import ERA5RequestConfig, run
    >>> cfg = ERA5RequestConfig.from_yaml(
    ...     "wind_resource/config/era5_request_kalpitiya.yaml")
    >>> result = run(cfg)            # downloads + validates coverage + computes
    >>> print(result["net_aep_p50_gwh"], result["vintage"])
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import glob
import json
import logging
import os
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

import numpy as np
import pandas as pd
import yaml

logger = logging.getLogger(__name__)

# CDS ARCO point-timeseries product + the variables needed for hub-height winds.
ERA5_TIMESERIES_DATASET = "reanalysis-era5-single-levels-timeseries"
ERA5_WIND_VARIABLES: Tuple[str, ...] = (
    "10m_u_component_of_wind",
    "10m_v_component_of_wind",
    "100m_u_component_of_wind",
    "100m_v_component_of_wind",
    "surface_pressure",
)


#: The canonical ERA5 analysis config (shared with ``wind_resource.era5_fetcher``). Its
#: ``wind_shear`` block holds the shear-clip bounds and the NaN-hour fallback exponent that
#: apply when a request does not declare its own (GWTF ARCH-01: no module literals).
ERA5_ANALYSIS_CONFIG_PATH = (
    Path(__file__).resolve().parent / "config" / "era5_config.yaml"
)
_SHEAR_KEYS = ("alpha_min", "alpha_max", "alpha_default")


def load_shear_defaults(path: Path = ERA5_ANALYSIS_CONFIG_PATH) -> Dict[str, float]:
    """Load ``wind_shear.alpha_min/alpha_max/alpha_default``, fail-closed.

    Each must be a finite number in (0, 1) and ``alpha_min <= alpha_default <= alpha_max``.
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    shear = raw.get("wind_shear") if isinstance(raw, dict) else None
    if not isinstance(shear, dict):
        raise KeyError(f"{path}: missing wind_shear block")
    values: Dict[str, float] = {}
    for key in _SHEAR_KEYS:
        value = shear.get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not np.isfinite(float(value))
            or not 0.0 < float(value) < 1.0
        ):
            raise ValueError(f"{path}: wind_shear.{key} must be a number in (0, 1)")
        values[key] = float(value)
    if not values["alpha_min"] <= values["alpha_default"] <= values["alpha_max"]:
        raise ValueError(
            f"{path}: wind_shear needs alpha_min <= alpha_default <= alpha_max"
        )
    return values


SHEAR_DEFAULTS = load_shear_defaults()


def _require_latest_window(ref: Dict[str, Any], where: str) -> Tuple[int, int]:
    """``(n_years, end_year_lag)`` of a ``mode: latest`` reference; both must be declared."""
    out = []
    for key, minimum in (("n_years", 1), ("end_year_lag", 0)):
        value = ref.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(
                f"{where}.{key} must be declared as an integer >= {minimum} for "
                f"mode: latest (no {key} fill, GWTF ARCH-01), got {value!r}."
            )
        out.append(value)
    return out[0], out[1]


class ERA5CoverageError(RuntimeError):
    """Raised when a retrieved ERA5 series does not fully cover the requested window."""


def _is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def expected_hours_for_years(start_year: int, end_year: int) -> int:
    """Total hours in the calendar-year span ``[start, end]`` (leap-aware)."""
    return sum(
        (366 if _is_leap(y) else 365) * 24 for y in range(start_year, end_year + 1)
    )


def _resolve_reference(download: Dict[str, Any]) -> Tuple[int, int, str]:
    """Resolve ``(start_year, end_year, mode)`` from a ``download`` config block.

    Supports:
      ``reference: {mode: latest, n_years: 20, end_year_lag: 2}`` -- rolling, frozen per run
      ``reference: {mode: fixed, start: 2005, end: 2024}``
      ``years: {start: 2005, end: 2024}`` -- legacy, treated as fixed

    For ``latest``, ``end_year = current_year - end_year_lag`` (both ``n_years`` and
    ``end_year_lag`` must be declared; a lag of 2 covers the ~2-3 month ERA5 final-data
    latency); the resolved
    window is then frozen into the run's vintage for reproducibility.
    """
    ref = download.get("reference")
    if ref and str(ref.get("mode")) == "latest":
        n_years, lag = _require_latest_window(ref, "download.reference")
        end_year = _dt.date.today().year - lag
        return end_year - n_years + 1, end_year, "latest"
    if ref and str(ref.get("mode")) == "fixed":
        return int(ref["start"]), int(ref["end"]), "fixed"
    years = download.get("years", {})
    return int(years["start"]), int(years["end"]), "fixed"


@dataclass(frozen=True)
class ERA5RequestConfig:
    """Immutable ERA5 retrieval request for one RE project site.

    Every field is config-supplied (CCCDIR); no hardcoded site constants. The year span
    may be resolved from a ``latest`` reference at load time, then frozen here.
    """

    # Site + turbine identity: REQUIRED, no defaults (ARCH-01). A general-purpose
    # tool must never bake a DutchBay/Kalpitiya hub height or an Envision/IEA turbine
    # as a default that a different project could silently inherit via direct
    # construction. (from_yaml / from_scenario / gis already pass these from config.)
    project_name: str
    latitude: float
    longitude: float
    start_year: int
    end_year: int
    hub_height_m: float
    turbine_model: str
    num_turbines: int
    # The project's losses, shaped as the scenario's resource.losses. Needed for net energy
    # only: a request that just fetches the wind series has no use for them.
    losses: Optional[Mapping[str, Any]] = None
    # Universal ERA5-product / analysis constants (the dataset ships 10 m & 100 m
    # winds; shear-clip bounds are physical) — genuine defaults, project-independent.
    reference_height_low_m: float = 10.0
    reference_height_high_m: float = 100.0
    alpha_min: float = SHEAR_DEFAULTS["alpha_min"]
    alpha_max: float = SHEAR_DEFAULTS["alpha_max"]
    # Fallback shear exponent when alpha cannot be computed (NaN ws ratio). 0.143 is the
    # 1/7-power-law coastal/neutral-stability default, read from the same era5_config.yaml
    # wind_shear block as ERA5Fetcher.alpha_default, reconciling the two ERA5 paths (audit
    # D13, #580) — the old fill used alpha_min, a clip floor, which understated shear on
    # gap-filled hours.
    alpha_default: float = SHEAR_DEFAULTS["alpha_default"]
    # Optional constant shear OVERRIDE (#994). ``alpha_default`` only fills NaN hours;
    # a caller who supplies a shear exponent (e.g. the async location-assessment
    # request) wants it to actually move the hub-height wind. When set, this REPLACES
    # the ERA5-derived per-hour alpha with this constant (still clipped to
    # [alpha_min, alpha_max]) for every hour of the 100m->hub extrapolation. ``None``
    # keeps the data-derived per-hour alpha (today's behaviour, byte-identical).
    shear_exponent_override: Optional[float] = None
    output_dir: str = "outputs/era5_cache"
    reference_mode: str = "fixed"
    resolved_at: str = ""
    strict_coverage: bool = True
    # Opt-in (#178 → #656): when true, ``run()`` also computes the long-term Mann-Kendall /
    # Sen's-slope resource trend + net-AEP-by-reference-period table on the SAME already-retrieved
    # hub-height series (no second CDS fetch) and attaches it under ``result["long_term_trend"]``.
    # DEFAULT OFF and report/VALIDATE-only: it never changes the retrieved series, the coverage
    # guard, or the frozen ``net_aep_p50_gwh`` — it is a disclosed forward-P50 basis, not a driver.
    analyze_trend: bool = False
    # Number of equal-width sectors for the directional wind rose ``run()`` derives from the
    # real production series (#853.1). Mirrors ``build_wind_rose``'s default of 12 (30 deg each);
    # an explicit config override (``download.wind_rose_sectors``) is honoured. Display /
    # derivation only — the derived rose is surfaced under ``result["wind_rose"]`` for the report
    # provenance block and NEVER feeds the wake-loss / AEP path (that is the KPI-moving #853.3).
    wind_rose_sectors: int = 12

    @classmethod
    def from_yaml(cls, path: str) -> "ERA5RequestConfig":
        """Load a request config from YAML (``project:``, ``download:``, ``turbine:``, ``losses:``)."""
        with open(path) as f:
            raw = yaml.safe_load(f)
        proj = raw.get("project", {})
        dl = raw.get("download", {})
        turb = raw.get("turbine", {})
        start_year, end_year, mode = _resolve_reference(dl)
        return cls(
            project_name=str(proj["name"]),
            latitude=float(proj["latitude"]),
            longitude=float(proj["longitude"]),
            start_year=start_year,
            end_year=end_year,
            # Turbine identity is config-required (ARCH-01) — no EN-171/23/150 m
            # fallbacks that would silently compute AEP for the wrong machine.
            hub_height_m=float(turb["hub_height_m"]),
            alpha_min=float(dl.get("alpha_min", SHEAR_DEFAULTS["alpha_min"])),
            alpha_max=float(dl.get("alpha_max", SHEAR_DEFAULTS["alpha_max"])),
            alpha_default=float(
                dl.get("alpha_default", SHEAR_DEFAULTS["alpha_default"])
            ),
            output_dir=str(dl.get("output_dir", "outputs/era5_cache")),
            turbine_model=str(turb["model"]),
            num_turbines=int(turb["num_turbines"]),
            losses=raw.get("losses"),
            reference_mode=mode,
            resolved_at=_dt.datetime.now().isoformat(timespec="seconds"),
            strict_coverage=bool(dl.get("strict_coverage", True)),
            analyze_trend=bool(dl.get("analyze_trend", False)),
            wind_rose_sectors=int(dl.get("wind_rose_sectors", 12)),
        )

    @property
    def date_range(self) -> str:
        """CDS ``date`` range string, e.g. ``2005-01-01/2024-12-31``."""
        return f"{self.start_year}-01-01/{self.end_year}-12-31"

    @property
    def expected_hours(self) -> int:
        """Leap-aware hour count for the full requested year span."""
        return expected_hours_for_years(self.start_year, self.end_year)


def ensure_cdsapirc(
    url: str | None = None,
    key: str | None = None,
    path: str | None = None,
) -> Path:
    """Ensure a ``~/.cdsapirc`` exists; optionally write it from explicit credentials.

    Credentials are resolved in order: explicit ``url``/``key`` args, then the
    ``CDSAPI_URL`` / ``CDSAPI_KEY`` environment variables. If neither is supplied and
    the file is absent, raises with setup instructions. The key is NEVER committed --
    it is written only to the user's ``~/.cdsapirc`` with ``0600`` perms.
    """
    rc = Path(path or os.path.expanduser("~/.cdsapirc"))
    env_url = os.environ.get("CDSAPI_URL")
    env_key = os.environ.get("CDSAPI_KEY")
    url = url or env_url
    key = key or env_key
    if url and key:
        try:
            rc.write_text(f"url: {url}\nkey: {key}\n")
            rc.chmod(0o600)
            logger.info("Wrote CDS credentials to %s (0600)", rc)
        except OSError as exc:
            # cdsapi.Client() also reads CDSAPI_URL / CDSAPI_KEY from the environment
            # directly, so an unwritable ~/.cdsapirc (e.g. the non-root container user has
            # no writable home dir, #965) is NON-FATAL when the env creds are set. Only
            # fail loudly if there is no environment fallback to fall back on.
            if not (env_url and env_key):
                raise
            logger.warning(
                "Could not write %s (%s); relying on CDSAPI_URL/CDSAPI_KEY env instead",
                rc,
                exc,
            )
    elif not rc.exists():
        raise FileNotFoundError(
            f"No CDS credentials at {rc}. Get an API token at "
            "https://cds.climate.copernicus.eu (profile -> API token), then create "
            "~/.cdsapirc (lines 'url:' and 'key:') or set CDSAPI_URL and CDSAPI_KEY."
        )
    return rc


def retrieve_era5_timeseries(config: ERA5RequestConfig) -> Path:
    """Download the ERA5 point timeseries for the configured site; return the .nc path.

    Uses the ARCO ``reanalysis-era5-single-levels-timeseries`` product, which returns a
    zipped NetCDF; this unpacks it and returns the extracted NetCDF path. Requires the
    optional ``[wind]`` extra (cdsapi) and valid ``~/.cdsapirc`` credentials.
    """
    try:
        import cdsapi
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "ERA5 retrieval requires the [wind] extra: pip install cdsapi xarray netcdf4"
        ) from exc

    ensure_cdsapirc()
    out_dir = Path(config.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = config.project_name.lower().replace(" ", "_")
    zip_path = out_dir / f"era5_{safe}_{config.start_year}_{config.end_year}.zip"

    logger.info(
        "Retrieving ERA5 timeseries for %s (%.4f, %.4f) %s",
        config.project_name,
        config.latitude,
        config.longitude,
        config.date_range,
    )
    client = cdsapi.Client()
    client.retrieve(
        ERA5_TIMESERIES_DATASET,
        {
            "variable": list(ERA5_WIND_VARIABLES),
            "location": {"longitude": config.longitude, "latitude": config.latitude},
            "date": [config.date_range],
            "data_format": "netcdf",
        },
        str(zip_path),
    )

    extract_dir = out_dir / f"{safe}_{config.start_year}_{config.end_year}"
    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(extract_dir)
    ncs = sorted(glob.glob(str(extract_dir / "*.nc")))
    if not ncs:
        raise RuntimeError(f"No NetCDF found in CDS response {zip_path}")
    logger.info("Extracted %s", ncs[0])
    return Path(ncs[0])


def _met_direction_deg(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Wind DIRECTION (deg, met convention) from u/v components.

    Met convention: 0 deg = wind FROM North, increasing clockwise. This mirrors the
    proven formula in :meth:`wind_resource.era5_fetcher.ERA5DataFetcher._calculate_wind_metrics`
    (``wd = (180 + degrees(arctan2(u, v))) % 360``) EXACTLY, so the ARCO/production path
    and the legacy gridded fetcher speak the identical directional convention — the
    :func:`analytics.wind.wind_rose.build_wind_rose` consumer bins the same 0 = North
    bearings from either source (issue #853.1). Derivation/display only.
    """
    return np.asarray((180.0 + np.rad2deg(np.arctan2(u, v))) % 360.0, dtype="float64")


def _abi_receipt_metadata(import_receipt: Any, abi_receipt: Any) -> Dict[str, Any]:
    """Build a JSON-safe metadata receipt binding NetCDF ABI and import qualification."""
    return {
        "schema_version": abi_receipt.schema_version,
        "status": (
            "qualified"
            if (abi_receipt.abi_compatible and import_receipt.qualified)
            else "unqualified"
        ),
        "numpy_version": abi_receipt.numpy_version,
        "netcdf4_version": abi_receipt.netcdf4_version,
        "xarray_version": import_receipt.xarray_version,
        "roundtrip_verified": bool(abi_receipt.roundtrip_verified),
        "abi_compatible": bool(abi_receipt.abi_compatible),
        "receipt_sha256": abi_receipt.receipt_sha256,
        "bankable": False,
        "hold_union": list(abi_receipt.hold_union),
    }


def _ensure_netcdf_abi_qualified(
    *,
    importer: Optional[Callable[[str], Any]] = None,
    verify_roundtrip: bool = True,
) -> Tuple[Any, Any]:
    """Lazily verify NumPy/netCDF4/xarray import & ABI health before NetCDF reads (#2882)."""
    from analytics.netcdf_abi_guard import qualify_netcdf_abi
    from wind_resource.netcdf_import_qualify import qualify_numpy_netcdf4_imports

    # Run the strict ABI RuntimeWarning guard FIRST on cold import before netCDF4
    # can be cached in sys.modules by qualify_numpy_netcdf4_imports.
    abi_receipt = qualify_netcdf_abi(
        verify_roundtrip=verify_roundtrip,
        importer=importer,
    )
    kwargs: Dict[str, Any] = {"require_xarray": True, "strict": True}
    if importer is not None:
        kwargs["importer"] = importer
    import_receipt = qualify_numpy_netcdf4_imports(**kwargs)
    return import_receipt, abi_receipt


def build_hub_height_series(nc_path: Path, config: ERA5RequestConfig) -> pd.DataFrame:
    """Convert an ERA5 point NetCDF to an hourly hub-height wind series.

    Computes ws10/ws100 from u/v components, derives per-hour wind shear ``alpha``
    (clipped to the config bounds), and extrapolates to ``hub_height_m`` via the power
    law. Also derives met-convention wind DIRECTION at 10 m and 100 m (``wd_10m`` /
    ``wd_100m``) from the same u/v components, mirroring the legacy gridded fetcher
    (issue #853.1) so a directional wind rose can be built from the real production run
    — derivation only; the direction never enters the AEP / wake path. Returns a
    DataFrame indexed by timestamp with ``ws_<hub>m``, ``wind_shear_alpha``, ``wd_10m``
    and ``wd_100m`` columns.
    """
    imp_rcpt, abi_rcpt = _ensure_netcdf_abi_qualified()
    import xarray as xr

    ds = xr.open_dataset(nc_path)
    tname = "valid_time" if "valid_time" in ds.coords else "time"
    times = pd.to_datetime(ds[tname].values)

    def comp(*names: str) -> np.ndarray:
        for n in names:
            if n in ds:
                return np.asarray(ds[n].values, dtype="float64").ravel()
        raise KeyError(f"None of {names} in ERA5 dataset {list(ds.data_vars)}")

    u10, v10 = comp("u10"), comp("v10")
    u100, v100 = comp("u100"), comp("v100")
    ws10 = np.hypot(u10, v10)
    ws100 = np.hypot(u100, v100)
    # Met-convention direction (0 = North, clockwise) at both reference heights — the
    # SAME formula the legacy gridded fetcher uses, so both ERA5 paths agree (#853.1).
    wd10 = _met_direction_deg(u10, v10)
    wd100 = _met_direction_deg(u100, v100)
    h_lo = config.reference_height_low_m
    h_hi = config.reference_height_high_m
    h_t = config.hub_height_m
    with np.errstate(divide="ignore", invalid="ignore"):
        alpha = np.log(ws100 / ws10) / np.log(h_hi / h_lo)
    # Fill an uncomputable alpha with the coastal/neutral default (not the clip floor),
    # then bound to the physical shear range (audit D13, #580).
    alpha = np.clip(
        np.nan_to_num(alpha, nan=config.alpha_default),
        config.alpha_min,
        config.alpha_max,
    )
    # #994: a caller-supplied constant shear REPLACES the data-derived per-hour alpha
    # for every hour (still physically clipped), so the requested shear actually moves
    # the hub-height wind — unlike alpha_default, which only fills NaN hours.
    if config.shear_exponent_override is not None:
        alpha = np.full_like(
            ws100,
            float(
                np.clip(
                    config.shear_exponent_override, config.alpha_min, config.alpha_max
                )
            ),
        )
    ws_hub = ws100 * (h_t / h_hi) ** alpha

    col = f"ws_{int(h_t)}m"
    df = pd.DataFrame(
        {
            col: ws_hub,
            "wind_shear_alpha": alpha,
            "wd_10m": wd10,
            "wd_100m": wd100,
        },
        index=times,
    )
    df.index.name = "timestamp"
    df.attrs["netcdf_abi_receipt"] = _abi_receipt_metadata(imp_rcpt, abi_rcpt)
    logger.info(
        "Built %d-h hub series for %s: mean %.2f m/s (%.2f yr)",
        len(df),
        config.project_name,
        float(df[col].mean()),
        len(df) / 8760.0,
    )
    return df


def validate_coverage(
    series: pd.DataFrame, config: ERA5RequestConfig
) -> Dict[str, Any]:
    """Assert the retrieved series fully covers the requested window (no silent partials).

    Compares the row count against the leap-aware expected hours for the year span. On a
    shortfall, raises :class:`ERA5CoverageError` (if ``strict_coverage``) or warns -- the
    common cause is ERA5 publication latency at the recent edge (the 8760-vs-8640 case).
    """
    got = int(len(series))
    expected = config.expected_hours
    complete = got == expected
    if not complete:
        span = f"{series.index.min()} .. {series.index.max()}" if got else "(empty)"
        msg = (
            f"ERA5 coverage incomplete for {config.project_name} "
            f"{config.start_year}-{config.end_year}: got {got} h, expected {expected} h "
            f"(missing {expected - got}). Retrieved span {span}. Likely ERA5 publication "
            "latency at the recent edge -- pin an earlier end year (or raise end_year_lag)."
        )
        if config.strict_coverage:
            raise ERA5CoverageError(msg)
        logger.warning(msg)
    return {
        "actual_hours": got,
        "expected_hours": expected,
        "coverage_complete": complete,
        "missing_hours": max(0, expected - got),
    }


def compute_site_aep(series: pd.DataFrame, config: ERA5RequestConfig) -> Dict[str, Any]:
    """Compute net AEP from a hub-height series via :class:`EnergyCalculator`."""
    from wind_resource.energy_calculator import EnergyCalculator
    from wind_resource.project_terms import WindProjectTerms

    if not config.losses:
        raise ValueError(
            f"net energy for {config.project_name} needs its losses; the request has none"
        )

    col = f"ws_{int(config.hub_height_m)}m"
    calc = EnergyCalculator(
        df=series,
        ws_column=col,
        turbine_model=config.turbine_model,
        num_turbines=config.num_turbines,
        project_terms=WindProjectTerms(losses=config.losses),
    )
    net = calc.calculate_net_aep()
    return {
        "project": config.project_name,
        "latitude": config.latitude,
        "longitude": config.longitude,
        "hours": int(len(series)),
        "years": round(len(series) / 8760.0, 2),
        "mean_ws_hub_ms": round(float(series[col].mean()), 3),
        "net_aep_p50_gwh": round(net["net_aep_p50_mwh"] / 1000.0, 1),
        "net_aep_p90_gwh": round(net["net_aep_p90_mwh"] / 1000.0, 1),
        "capacity_factor_p50": round(net["capacity_factor_net_p50"] / 100.0, 4),
    }


def _json_safe_trend(analysis: Dict[str, Any]) -> Dict[str, Any]:
    """Project ``analyze_long_term_resource``'s rich output into a JSON-safe dict.

    ``analyze_long_term_resource`` returns the live ``TrendResult`` dataclass under ``trend``
    and a pandas ``DataFrame`` under ``summary_df`` (both intended for the report_model /
    executive_workbook consumers, which want the objects). Neither is JSON-serializable, so
    the ``run()`` result — which ``main()`` emits via ``json.dumps`` — must carry a JSON-safe
    projection instead: the dataclass as ``dataclasses.asdict``, the DataFrame as records. The
    ``period_aep`` list, ``recommendation`` dict and ``markdown`` string are already JSON-safe
    and pass through verbatim (CCCDIR — same source of truth, no re-derivation). Downstream
    JSON consumers (report_model, executive_workbook) thus get clean data.
    """
    return {
        "trend": dataclasses.asdict(analysis["trend"]),
        "period_aep": analysis["period_aep"],
        "recommendation": analysis["recommendation"],
        "markdown": analysis["markdown"],
        "summary_df": analysis["summary_df"].to_dict(orient="records"),
    }


def build_production_wind_rose(
    series: pd.DataFrame, config: ERA5RequestConfig
) -> Dict[str, Any]:
    """Derive the directional wind rose from the REAL production series (#853.1).

    Feeds the ``wd_100m`` (hub-representative) directions and the co-indexed
    ``ws_<hub>m`` speeds from the already-built hub-height ``series`` into the canonical
    :func:`analytics.wind.wind_rose.build_wind_rose` — reusing its calm-exclusion +
    energy-rose + sectorwise-Weibull enrichment (#826) verbatim, NOT a re-derivation.
    This is what lets a rose be built from the actual run rather than only from a
    config-supplied ``resource.wind_rose.direction_deg``.

    Display / derivation only (CCCDIR — same rose builder the AEP-summary provenance
    uses): the returned block is surfaced under ``run()``'s ``result["wind_rose"]`` for
    the report provenance section and NEVER enters the wake-loss / AEP path (the
    KPI-moving live-PyWake activation is the separate, oracle-gated #853.3).
    """
    from analytics.wind.wind_rose import build_wind_rose

    ws_col = f"ws_{int(config.hub_height_m)}m"
    return build_wind_rose(
        wd_series=[float(v) for v in series["wd_100m"].to_numpy()],
        n_sectors=int(config.wind_rose_sectors),
        ws_series=[float(v) for v in series[ws_col].to_numpy()],
    )


def run(config: ERA5RequestConfig) -> Dict[str, Any]:
    """End-to-end: retrieve -> hub series -> coverage guard -> net AEP (+ frozen vintage)."""
    nc_path = retrieve_era5_timeseries(config)
    series = build_hub_height_series(nc_path, config)
    coverage = validate_coverage(series, config)  # raises on a silent partial (strict)
    result = compute_site_aep(series, config)
    abi_meta = series.attrs.get("netcdf_abi_receipt")
    if isinstance(abi_meta, Mapping):
        result["netcdf_abi_receipt"] = dict(abi_meta)
    result["coverage"] = coverage
    result["vintage"] = {
        "reference_mode": config.reference_mode,
        "start_year": config.start_year,
        "end_year": config.end_year,
        "resolved_at": config.resolved_at,
        "dataset": ERA5_TIMESERIES_DATASET,
        "latitude": config.latitude,
        "longitude": config.longitude,
        "expected_hours": config.expected_hours,
        "actual_hours": coverage["actual_hours"],
        "coverage_complete": coverage["coverage_complete"],
    }
    # Directional wind rose derived from the REAL production series (#853.1): now that the
    # hub series carries met-convention ``wd_100m``, a rose can be built from the actual run
    # (not only a config-supplied ``resource.wind_rose.direction_deg``). It round-trips through
    # this JSON manifest for the report provenance block. Display/derivation ONLY — the derived
    # rose feeds NO wake-loss / AEP path (the KPI-moving live-PyWake activation is #853.3).
    # Fail-soft: a rose is a pure display artifact, so a degenerate series (e.g. a direction
    # column absent or all-NaN) records an EXPLICIT reason rather than taking down the AEP
    # retrieval — the committed ``net_aep_p50_gwh`` never depends on the rose.
    try:
        result["wind_rose"] = build_production_wind_rose(series, config)
    except (KeyError, ValueError) as exc:
        result["wind_rose"] = {
            "derived": False,
            "reason": (
                f"directional wind rose not derived from the production series: {exc}. "
                "Display-only; the retrieved series and net AEP are unaffected."
            ),
        }
    # WIND-10 (#484): this is a SINGLE-CELL ERA5 timeseries retrieval — the assessment uses
    # one grid cell and implicitly assumes it typifies the site neighbourhood. Surface that
    # limitation honestly rather than leaving it unstated; a representativeness verdict
    # requires a neighbourhood, which the single-point timeseries product does not fetch and
    # so this result stays assessed=False. To get the real verdict, run the wired GIS export
    # (``analytics.gis.gis_export.run_gis_export``) — it now samples an n×n native grid and
    # emits a spatial_representativeness verdict per grid into its summary + DataLake manifest.
    result["spatial_representativeness"] = {
        "assessed": False,
        "n_cells": 1,
        "site_cell": {"latitude": config.latitude, "longitude": config.longitude},
        "reason": (
            "single-cell ERA5 timeseries retrieval; neighbourhood not fetched. Run the GIS "
            "export (analytics.gis.gis_export.run_gis_export), which samples an n×n native "
            "grid and emits a spatial_representativeness verdict per grid, to assess whether "
            "the site cell is representative of its surroundings (e.g. coastal/ridge gradient)."
        ),
    }
    # Opt-in long-term resource & trend (#178 → #656): reuse the SAME hub-height series just
    # built above — no second CDS fetch — to compute the Mann-Kendall / Sen's-slope trend and the
    # net-AEP-by-reference-period table. Attached under ``long_term_trend`` for the lender report /
    # workbook; report/VALIDATE-only, so it changes no committed AEP or KPI. A trend test needs a
    # minimum span of annual means; a short series degrades EXPLICITLY (a recorded reason), never
    # silently — the trend is simply not attempted rather than emitting a spurious tau on 2-3 years.
    if config.analyze_trend:
        from wind_resource.long_term_trend import (
            MIN_TREND_YEARS,
            analyze_long_term_resource,
        )

        # Gate on the ACTUAL number of distinct calendar years in the retrieved series (the
        # honest signal), not the requested config window — a coverage shortfall (only reachable
        # when strict_coverage is off; the strict path already raised above) must not slip a
        # 3-year series past a 20-year config span into a spurious trend statistic.
        n_years = int(pd.DatetimeIndex(series.index).year.nunique())
        if n_years < MIN_TREND_YEARS:
            result["long_term_trend"] = {
                "analyzed": False,
                "reason": (
                    f"long-term trend not computed: the retrieved series spans {n_years} "
                    f"calendar year(s), shorter than the {MIN_TREND_YEARS}-yr minimum for a "
                    "Mann-Kendall / Sen's-slope trend test. Pin a longer reference window "
                    "(and full coverage) to enable the trend section."
                ),
            }
        else:
            # Attach a JSON-safe projection (not the raw TrendResult dataclass / DataFrame) so
            # main()'s json.dumps(result) round-trips and downstream JSON consumers get clean
            # data. The rich objects remain available to report_model via a direct
            # analyze_long_term_resource call (that consumer wants the dataclass + DataFrame).
            result["long_term_trend"] = {
                "analyzed": True,
                **_json_safe_trend(analyze_long_term_resource(config, series=series)),
            }
    logger.info(
        "%s: %.1f GWh P50 (CF %.1f%%) from %s vintage %d-%d (%d h, %s)",
        config.project_name,
        result["net_aep_p50_gwh"],
        result["capacity_factor_p50"] * 100,
        config.reference_mode,
        config.start_year,
        config.end_year,
        coverage["actual_hours"],
        "complete" if coverage["coverage_complete"] else "INCOMPLETE",
    )
    return result


def main() -> None:
    """Config-driven entry point (no argparse; honours ``ERA5_REQUEST_CONFIG``)."""
    # #1759: no site default; the run names its ERA5 request config.
    cfg_path = os.environ.get("ERA5_REQUEST_CONFIG")
    if not cfg_path:
        raise SystemExit(
            "ERA5_REQUEST_CONFIG must name the ERA5 request config; there is no default site"
        )
    result = run(ERA5RequestConfig.from_yaml(cfg_path))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    main()
