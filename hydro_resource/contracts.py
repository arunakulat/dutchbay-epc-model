"""Strict Pydantic v2 contracts and config-first loader for mini-hydro modeling (#2634)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlparse

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

HYDRO_DEFAULTS_SCHEMA_ID: Literal["dutchbay.hydro_physical_defaults.v1"] = (
    "dutchbay.hydro_physical_defaults.v1"
)
HYDRO_EXPORT_SCHEMA_ID: Literal["dutchbay.hydro_assessment_export.v1"] = (
    "dutchbay.hydro_assessment_export.v1"
)
DEFAULT_HYDRO_DEFAULTS_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "hydro" / "physical_defaults.yaml"
)

_MAX_IO_BYTES: int = 16 * 1024 * 1024  # arch01: bounded regular-file read cap
_MONTH_COUNT: int = 12  # arch01: calendar months per year
_DAYS_COMMON: int = 365  # arch01: days in a standard calendar year
_DAYS_LEAP: int = 366  # arch01: days in a leap calendar year
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_FDC_KEY_RE = re.compile(r"^Q([1-9]|[1-9][0-9])$")


def is_placeholder_digest(digest: str) -> bool:
    """Return True when ``digest`` is a repeated-character or empty-bytes SHA-256."""
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


def resolve_gauge_source_path(source_locator: str) -> Path:
    """Resolve a local path or ``file://`` URI for authenticated gauge verification."""
    raw = source_locator.strip()
    if not raw:
        raise HydroError("authenticated_gauge source_locator must be non-empty")
    lower = raw.lower()
    if lower.startswith("synthetic://") or "synthetic" in lower:
        raise HydroError(
            "data_mode='authenticated_gauge' refuses synthetic source_locator: "
            f"{source_locator!r}"
        )
    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise HydroError(
                "authenticated_gauge source_locator must be a local filesystem path "
                f"or file:// URI; got {source_locator!r}"
            )
        resolved_str = unquote(parsed.path)
        if not resolved_str:
            raise HydroError(
                f"authenticated_gauge file:// URI lacks a path: {source_locator!r}"
            )
        candidate = Path(resolved_str)
    else:
        candidate = Path(raw)
    if candidate.is_symlink():
        raise HydroError(
            f"authenticated_gauge source_locator must not be a symlink: {candidate}"
        )
    return candidate


_REQUIRED_DEFAULT_KEYS = frozenset(
    {
        "schema_id",
        "water_density_kg_m3",
        "gravity_m_s2",
        "seconds_per_hour",
        "hours_per_day",
        "hours_per_year",
        "watts_per_mw",
        "mwh_per_gwh",
        "pct_scale",
        "days_per_month",
        "default_tolerance_pct",
        "capacity_identity_tol",
        "mass_balance_tol_m3",
        "p75_default_multiplier",
        "p90_default_multiplier",
    }
)

SchemeType = Literal["run_of_river", "pondage"]
SeriesMode = Literal["monthly_flow_m3s", "daily_flow_m3s", "fdc_quantiles_m3s"]
DataMode = Literal["synthetic_screening", "authenticated_gauge"]


class HydroError(ValueError):
    """Raised when hydro configuration, inputs, mass balance, or export seals fail."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML loader rejecting duplicate or unhashable mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            exists = key in out
        except TypeError as exc:
            raise HydroError(f"unhashable YAML key in hydro config: {key!r}") from exc
        if exists:
            raise HydroError(f"duplicate YAML key in hydro config: {key!r}")
        out[key] = loader.construct_object(value_node, deep=deep)
    return out


_UniqueSafeLoader.add_constructor("tag:yaml.org,2002:map", _construct_unique_mapping)


def _is_finite_real(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _as_strict_float(value: Any, label: str) -> float:
    if not _is_finite_real(value):
        raise ValueError(f"{label} must be a finite non-boolean number")
    return float(value)


def _check_hex64(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise ValueError(f"{label} must be a 64-character lowercase hex SHA-256")
    return value


def read_regular_file_bytes(
    path: Path, *, max_bytes: int = _MAX_IO_BYTES, label: str = "file"
) -> bytes:
    """Read a regular non-symlink file safely via a single bounded file descriptor."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise HydroError(f"cannot open {label} {path}: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise HydroError(f"{label} must be a regular file: {path}")
        if info.st_size > max_bytes:
            raise HydroError(
                f"{label} exceeds size limit ({info.st_size} > {max_bytes}): {path}"
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes - total + 1))  # arch01: IO chunk
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HydroError(
                    f"{label} grew beyond size limit ({max_bytes}): {path}"
                )
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def write_regular_file_bytes(path: Path, payload: bytes) -> None:
    """Atomically write bytes to ``path``, refusing symlink targets."""
    if path.is_symlink():
        raise HydroError(f"refusing to overwrite symlink output path: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".hydro_tmp_")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    """Encode a mapping to canonical sorted UTF-8 JSON bytes without NaN/Inf."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def compute_hydro_export_sha256(payload: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 digest excluding ``export_sha256``."""
    body = {k: v for k, v in payload.items() if k != "export_sha256"}
    return hashlib.sha256(canonical_json_bytes(body)).hexdigest()


def parse_strict_json_object(raw: bytes, *, label: str = "JSON") -> dict[str, Any]:
    """Decode UTF-8 bytes into a JSON object, rejecting duplicates and non-finite tokens."""

    def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise HydroError(f"duplicate JSON key in {label}: {key!r}")
            out[key] = value
        return out

    def _reject_const(token: str) -> Any:
        raise HydroError(f"non-finite JSON constant in {label}: {token!r}")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HydroError(f"{label} is not valid UTF-8") from exc
    try:
        parsed = json.loads(
            text, object_pairs_hook=_unique_pairs, parse_constant=_reject_const
        )
    except json.JSONDecodeError as exc:
        raise HydroError(f"malformed {label}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise HydroError(f"{label} root must be a JSON object")
    return parsed


class HydroPhysicalDefaults(BaseModel):
    """Config-first physical constants, conversion factors and default tolerances."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.hydro_physical_defaults.v1"]
    water_density_kg_m3: float
    gravity_m_s2: float
    seconds_per_hour: StrictInt
    hours_per_day: StrictInt
    hours_per_year: StrictInt
    watts_per_mw: float
    mwh_per_gwh: float
    pct_scale: float
    days_per_month: tuple[StrictInt, ...]
    default_tolerance_pct: float
    capacity_identity_tol: float
    mass_balance_tol_m3: float
    p75_default_multiplier: float
    p90_default_multiplier: float

    @field_validator(
        "water_density_kg_m3",
        "gravity_m_s2",
        "watts_per_mw",
        "mwh_per_gwh",
        "pct_scale",
        "default_tolerance_pct",
        "capacity_identity_tol",
        "mass_balance_tol_m3",
        "p75_default_multiplier",
        "p90_default_multiplier",
        mode="before",
    )
    @classmethod
    def _validate_float(cls, value: Any) -> float:
        return _as_strict_float(value, "physical default")

    @model_validator(mode="after")
    def _check_bounds(self) -> HydroPhysicalDefaults:
        for name in (
            "water_density_kg_m3",
            "gravity_m_s2",
            "seconds_per_hour",
            "hours_per_day",
            "hours_per_year",
            "watts_per_mw",
            "mwh_per_gwh",
            "pct_scale",
            "capacity_identity_tol",
            "mass_balance_tol_m3",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.default_tolerance_pct < 0:
            raise ValueError("default_tolerance_pct must be non-negative")
        if len(self.days_per_month) != _MONTH_COUNT or any(
            d <= 0 for d in self.days_per_month
        ):
            raise ValueError("days_per_month must contain 12 positive integers")
        if sum(self.days_per_month) * self.hours_per_day != self.hours_per_year:
            raise ValueError(
                "sum(days_per_month) * hours_per_day must equal hours_per_year"
            )
        if not 0 < self.p90_default_multiplier <= self.p75_default_multiplier <= 1:
            raise ValueError("p90/p75 multipliers must satisfy 0 < p90 <= p75 <= 1")
        return self


@lru_cache(maxsize=1)
def load_hydro_physical_defaults(
    path: Path = DEFAULT_HYDRO_DEFAULTS_PATH,
) -> HydroPhysicalDefaults:
    """Load and validate ``config/hydro/physical_defaults.yaml`` with duplicate-key refusal."""
    raw = read_regular_file_bytes(path, label="hydro physical defaults")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HydroError(f"hydro defaults not valid UTF-8: {path}") from exc
    loader = _UniqueSafeLoader(text)
    try:
        doc = loader.get_single_data()
    except yaml.YAMLError as exc:
        raise HydroError(f"malformed YAML in hydro defaults: {exc}") from exc
    finally:
        loader.dispose()
    if not isinstance(doc, Mapping) or set(doc) != _REQUIRED_DEFAULT_KEYS:
        raise HydroError(
            f"hydro defaults must define exact keys: {sorted(_REQUIRED_DEFAULT_KEYS)}"
        )
    try:
        return HydroPhysicalDefaults.model_validate(dict(doc))
    except Exception as exc:
        raise HydroError(f"invalid hydro physical defaults: {exc}") from exc


class HydroPlantSpec(BaseModel):
    """Physical specification for a run-of-river or pondage mini-hydro facility."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gross_head_m: float
    penstock_head_loss_pct: float
    design_flow_m3s: float
    min_turbine_flow_m3s: float
    ecological_residual_flow_m3s: float
    rated_capacity_mw: float
    turbine_efficiency_pct: float
    generator_efficiency_pct: float
    transformer_availability_pct: float
    scheme_type: SchemeType
    pondage_active_storage_m3: float | None = None
    initial_pondage_storage_m3: float = 0.0

    @field_validator(
        "gross_head_m",
        "penstock_head_loss_pct",
        "design_flow_m3s",
        "min_turbine_flow_m3s",
        "ecological_residual_flow_m3s",
        "rated_capacity_mw",
        "turbine_efficiency_pct",
        "generator_efficiency_pct",
        "transformer_availability_pct",
        "initial_pondage_storage_m3",
        mode="before",
    )
    @classmethod
    def _validate_real(cls, value: Any) -> float:
        return _as_strict_float(value, "plant parameter")

    @field_validator("pondage_active_storage_m3", mode="before")
    @classmethod
    def _validate_opt_real(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _as_strict_float(value, "pondage_active_storage_m3")

    @model_validator(mode="after")
    def _check_physics_bounds(self) -> HydroPlantSpec:
        pct = load_hydro_physical_defaults().pct_scale
        if self.gross_head_m <= 0:
            raise ValueError("gross_head_m must be > 0")
        if not 0 <= self.penstock_head_loss_pct < pct:
            raise ValueError(f"penstock_head_loss_pct must lie in [0, {pct})")
        if self.design_flow_m3s <= 0:
            raise ValueError("design_flow_m3s must be > 0")
        if not 0 <= self.min_turbine_flow_m3s <= self.design_flow_m3s:
            raise ValueError("min_turbine_flow_m3s must lie in [0, design_flow_m3s]")
        if self.ecological_residual_flow_m3s < 0:
            raise ValueError("ecological_residual_flow_m3s must be >= 0")
        if self.rated_capacity_mw <= 0:
            raise ValueError("rated_capacity_mw must be > 0")
        for eff_name in (
            "turbine_efficiency_pct",
            "generator_efficiency_pct",
            "transformer_availability_pct",
        ):
            eff_val = getattr(self, eff_name)
            if not 0 < eff_val <= pct:
                raise ValueError(f"{eff_name} must lie in (0, {pct}]")
        if self.scheme_type == "run_of_river":
            if self.pondage_active_storage_m3 is not None:
                raise ValueError(
                    "pondage_active_storage_m3 must be null for run_of_river"
                )
            if self.initial_pondage_storage_m3 != 0.0:
                raise ValueError(
                    "initial_pondage_storage_m3 must be 0.0 for run_of_river"
                )
        else:
            if (
                self.pondage_active_storage_m3 is None
                or self.pondage_active_storage_m3 <= 0
            ):
                raise ValueError(
                    "pondage_active_storage_m3 must be > 0 for pondage scheme"
                )
            if (
                not 0
                <= self.initial_pondage_storage_m3
                <= self.pondage_active_storage_m3
            ):
                raise ValueError(
                    "initial_pondage_storage_m3 must lie in [0, pondage_active_storage_m3]"
                )
        return self


class HydrologySeriesInput(BaseModel):
    """Hydrological inflow series (monthly, daily, or flow-duration curve)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    series_mode: SeriesMode
    monthly_inflow_m3s: tuple[float, ...] | None = None
    daily_inflow_m3s: tuple[float, ...] | None = None
    fdc_quantiles_m3s: dict[StrictStr, float] | None = None
    p75_multiplier: float | None = None
    p90_multiplier: float | None = None
    source_locator: StrictStr
    hydrology_sha256: StrictStr
    data_mode: DataMode

    @field_validator("monthly_inflow_m3s", "daily_inflow_m3s", mode="before")
    @classmethod
    def _validate_flow_seq(cls, value: Any) -> tuple[float, ...] | None:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("flow series must be a list or tuple")
        return tuple(_as_strict_float(v, "flow value") for v in value)

    @field_validator("fdc_quantiles_m3s", mode="before")
    @classmethod
    def _validate_fdc_map(cls, value: Any) -> dict[str, float] | None:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError("fdc_quantiles_m3s must be a mapping")
        out: dict[str, float] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not _FDC_KEY_RE.fullmatch(k):
                raise ValueError(f"fdc_quantiles_m3s key must match Q1..Q99; got {k!r}")
            num = _as_strict_float(v, f"fdc_quantiles_m3s[{k!r}]")
            if num < 0:
                raise ValueError(f"fdc_quantiles_m3s[{k!r}] must be non-negative")
            out[k] = num
        return out

    @field_validator("p75_multiplier", "p90_multiplier", mode="before")
    @classmethod
    def _validate_opt_mult(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _as_strict_float(value, "exceedance multiplier")

    @field_validator("source_locator")
    @classmethod
    def _validate_locator(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source_locator must be non-empty")
        return value

    @field_validator("hydrology_sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        return _check_hex64(value, "hydrology_sha256")

    @model_validator(mode="after")
    def _check_mode_consistency(self) -> HydrologySeriesInput:
        defaults = load_hydro_physical_defaults()
        populated = [
            name
            for name in ("monthly_inflow_m3s", "daily_inflow_m3s", "fdc_quantiles_m3s")
            if getattr(self, name) is not None
        ]
        if len(populated) != 1:
            raise ValueError(
                "exactly one of monthly_inflow_m3s, daily_inflow_m3s, or "
                "fdc_quantiles_m3s must be provided"
            )
        if self.series_mode == "monthly_flow_m3s":
            if (
                self.monthly_inflow_m3s is None
                or len(self.monthly_inflow_m3s) != _MONTH_COUNT
            ):
                raise ValueError("monthly_flow_m3s requires exactly 12 values")
            if any(v < 0 for v in self.monthly_inflow_m3s):
                raise ValueError("monthly_inflow_m3s values must be non-negative")
        elif self.series_mode == "daily_flow_m3s":
            if self.daily_inflow_m3s is None or len(self.daily_inflow_m3s) not in (
                _DAYS_COMMON,
                _DAYS_LEAP,
            ):
                raise ValueError("daily_flow_m3s requires 365 or 366 values")
            if any(v < 0 for v in self.daily_inflow_m3s):
                raise ValueError("daily_inflow_m3s values must be non-negative")
        else:
            if (
                self.fdc_quantiles_m3s is None or len(self.fdc_quantiles_m3s) < 2
            ):  # arch01: >=2 points for trapezoid
                raise ValueError(
                    "fdc_quantiles_m3s requires at least 2 exceedance points"
                )
            pairs = sorted((int(k[1:]), v) for k, v in self.fdc_quantiles_m3s.items())
            for (p_prev, q_prev), (p_curr, q_curr) in zip(
                pairs, pairs[1:], strict=False
            ):
                if q_curr > q_prev:
                    raise ValueError(
                        f"FDC must be monotonically non-increasing: Q{p_curr}={q_curr} > Q{p_prev}={q_prev}"
                    )

        p75 = (
            defaults.p75_default_multiplier
            if self.p75_multiplier is None
            else self.p75_multiplier
        )
        p90 = (
            defaults.p90_default_multiplier
            if self.p90_multiplier is None
            else self.p90_multiplier
        )
        if not 0 < p75 <= 1:
            raise ValueError("p75_multiplier must lie in (0, 1]")
        if not 0 < p90 <= p75:
            raise ValueError("p90_multiplier must lie in (0, p75_multiplier]")
        return self


class HydroMonthlyResult(BaseModel):
    """Aggregated monthly hydraulic dispatch, energy and mass-balance residual."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    month: StrictInt
    mean_inflow_m3s: float
    mean_turbined_flow_m3s: float
    mean_eco_flow_m3s: float
    mean_spill_flow_m3s: float
    net_energy_gwh: float
    eco_spill_energy_gwh: (
        float  # unclamped bypassed (Q_eco + Q_spill) hydraulic potential
    )
    end_storage_m3: float
    mass_balance_residual_m3: float

    @field_validator(
        "mean_inflow_m3s",
        "mean_turbined_flow_m3s",
        "mean_eco_flow_m3s",
        "mean_spill_flow_m3s",
        "net_energy_gwh",
        "eco_spill_energy_gwh",
        "end_storage_m3",
        "mass_balance_residual_m3",
        mode="before",
    )
    @classmethod
    def _validate_nonneg_real(cls, value: Any) -> float:
        num = _as_strict_float(value, "monthly result field")
        if num < 0:
            raise ValueError("monthly result field must be non-negative")
        return num

    @model_validator(mode="after")
    def _check_month(self) -> HydroMonthlyResult:
        if not 1 <= self.month <= _MONTH_COUNT:
            raise ValueError(f"month must lie in [1, {_MONTH_COUNT}]")
        return self


class HydroAssessmentExport(BaseModel):
    """Tamper-evident frozen mini-hydro assessment export."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.hydro_assessment_export.v1"] = (
        "dutchbay.hydro_assessment_export.v1"
    )
    rated_capacity_mw: float
    scheme_type: SchemeType
    net_head_m: float
    pondage_active_storage_m3: float | None = None
    initial_pondage_storage_m3: float = 0.0
    monthly_results: tuple[HydroMonthlyResult, ...]
    net_aep_p50_gwh: float
    net_aep_p75_gwh: float
    net_aep_p90_gwh: float
    capacity_factor_p50_pct: float
    capacity_factor_p75_pct: float
    capacity_factor_p90_pct: float
    capacity_factor_p50_decimal: float
    capacity_factor_p75_decimal: float
    capacity_factor_p90_decimal: float
    annual_hours: StrictInt
    ecological_flow_spill_gwh: (
        float  # unclamped bypassed (Q_eco + Q_spill) hydraulic potential
    )
    penstock_loss_pct: float
    transformer_availability_pct: float
    max_mass_balance_residual_m3: float
    data_mode: DataMode
    source_locator: StrictStr = ""
    hydrology_sha256: StrictStr
    config_sha256: StrictStr
    export_sha256: StrictStr
    hold_union: tuple[StrictStr, ...] = HOLD_UNION
    non_reliance_notice: StrictStr = F5_NON_RELIANCE_NOTICE
    bankable: StrictBool
    release_authorized: Literal[False] = False

    @field_validator("pondage_active_storage_m3", mode="before")
    @classmethod
    def _validate_opt_export_storage(cls, value: Any) -> float | None:
        if value is None:
            return None
        num = _as_strict_float(value, "pondage_active_storage_m3")
        if num <= 0:
            raise ValueError("pondage_active_storage_m3 must be > 0")
        return num

    @field_validator(
        "rated_capacity_mw",
        "net_head_m",
        "initial_pondage_storage_m3",
        "net_aep_p50_gwh",
        "net_aep_p75_gwh",
        "net_aep_p90_gwh",
        "capacity_factor_p50_pct",
        "capacity_factor_p75_pct",
        "capacity_factor_p90_pct",
        "capacity_factor_p50_decimal",
        "capacity_factor_p75_decimal",
        "capacity_factor_p90_decimal",
        "ecological_flow_spill_gwh",
        "penstock_loss_pct",
        "transformer_availability_pct",
        "max_mass_balance_residual_m3",
        mode="before",
    )
    @classmethod
    def _validate_nonneg_export_real(cls, value: Any) -> float:
        num = _as_strict_float(value, "export field")
        if num < 0:
            raise ValueError("export numeric field must be non-negative")
        return num

    @field_validator("hydrology_sha256", "config_sha256", "export_sha256")
    @classmethod
    def _validate_export_hex(cls, value: str) -> str:
        return _check_hex64(value, "export digest")

    @model_validator(mode="after")
    def _check_export_invariants(self) -> HydroAssessmentExport:
        defaults = load_hydro_physical_defaults()
        pct = defaults.pct_scale
        if self.rated_capacity_mw <= 0:
            raise ValueError("rated_capacity_mw must be > 0")
        if self.net_head_m <= 0:
            raise ValueError("net_head_m must be > 0")
        if (
            not 0
            <= self.net_aep_p90_gwh
            <= self.net_aep_p75_gwh
            <= self.net_aep_p50_gwh
        ):
            raise ValueError("AEP must satisfy 0 <= P90 <= P75 <= P50")
        for cf_dec, cf_pct in (
            (self.capacity_factor_p50_decimal, self.capacity_factor_p50_pct),
            (self.capacity_factor_p75_decimal, self.capacity_factor_p75_pct),
            (self.capacity_factor_p90_decimal, self.capacity_factor_p90_pct),
        ):
            if not 0 <= cf_dec <= 1:
                raise ValueError("capacity_factor_*_decimal must lie in [0, 1]")
            if not 0 <= cf_pct <= pct:
                raise ValueError(f"capacity_factor_*_pct must lie in [0, {pct}]")
        if not 0 <= self.penstock_loss_pct < pct:
            raise ValueError(f"penstock_loss_pct must lie in [0, {pct})")
        if not 0 < self.transformer_availability_pct <= pct:
            raise ValueError(f"transformer_availability_pct must lie in (0, {pct}]")
        if self.max_mass_balance_residual_m3 > defaults.mass_balance_tol_m3:
            raise ValueError(
                f"max_mass_balance_residual_m3 ({self.max_mass_balance_residual_m3}) "
                f"exceeds tolerance ({defaults.mass_balance_tol_m3})"
            )
        if self.monthly_results:
            months = tuple(r.month for r in self.monthly_results)
            if months != tuple(range(1, _MONTH_COUNT + 1)):
                raise ValueError("monthly_results must cover consecutive months 1..12")
        if self.scheme_type == "run_of_river":
            if self.pondage_active_storage_m3 is not None:
                raise ValueError(
                    "pondage_active_storage_m3 must be null for run_of_river export"
                )
            if self.initial_pondage_storage_m3 != 0.0:
                raise ValueError(
                    "initial_pondage_storage_m3 must be 0.0 for run_of_river export"
                )
        else:
            if len(self.monthly_results) != _MONTH_COUNT:
                raise ValueError(
                    "pondage export requires a complete 12-month chronological schedule"
                )
            if (
                self.pondage_active_storage_m3 is not None
                and self.initial_pondage_storage_m3 > self.pondage_active_storage_m3
            ):
                raise ValueError(
                    "initial_pondage_storage_m3 exceeds pondage_active_storage_m3"
                )
        common_hours = int(defaults.hours_per_year)
        leap_hours = int(defaults.hours_per_year + defaults.hours_per_day)
        if self.annual_hours not in (common_hours, leap_hours):
            raise ValueError(
                f"annual_hours must be {common_hours} or {leap_hours}; "
                f"got {self.annual_hours}"
            )
        if tuple(self.hold_union) != HOLD_UNION:
            raise ValueError(
                f"hold_union tampered: expected {HOLD_UNION!r}, got {self.hold_union!r}"
            )
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice disagrees with F5_NON_RELIANCE_NOTICE"
            )
        if self.hold_union and self.bankable:
            raise ValueError("bankable must remain False while HOLD_UNION is active")
        if self.data_mode != "authenticated_gauge" and self.bankable:
            raise ValueError(
                "bankable must be False when data_mode != 'authenticated_gauge'"
            )
        return self


__all__ = [
    "DEFAULT_HYDRO_DEFAULTS_PATH",
    "HYDRO_DEFAULTS_SCHEMA_ID",
    "HYDRO_EXPORT_SCHEMA_ID",
    "DataMode",
    "HydroAssessmentExport",
    "HydroError",
    "HydroMonthlyResult",
    "HydroPhysicalDefaults",
    "HydroPlantSpec",
    "HydrologySeriesInput",
    "SchemeType",
    "SeriesMode",
    "canonical_json_bytes",
    "compute_hydro_export_sha256",
    "is_placeholder_digest",
    "load_hydro_physical_defaults",
    "parse_strict_json_object",
    "read_regular_file_bytes",
    "resolve_gauge_source_path",
    "write_regular_file_bytes",
]
