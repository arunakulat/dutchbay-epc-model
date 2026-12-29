"""Sovereign open-data screening source registry & coverage-badge contract (#3050)."""

from __future__ import annotations

import json
import math
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OPEN_DATA_CONFIG_PATH = REPO_ROOT / "conf" / "open_data_screening.yaml"

_PROHIBITED_UPSTREAM: tuple[str, ...] = ("solargis", "grdc")
_LAT_MIN = -90.0  # arch01: WGS-84 south pole bound
_LAT_MAX = 90.0  # arch01: WGS-84 north pole bound
_LON_MIN = -180.0  # arch01: WGS-84 west antimeridian bound
_LON_MAX = 180.0  # arch01: WGS-84 east antimeridian bound

TechnologyKind = Literal["wind", "solar", "bess", "mini_hydro", "hybrid"]


class CoverageStatus(str, Enum):
    """Explicit site resource coverage classification."""

    KNOWN = "known"
    MODELLED = "modelled"
    MISSING = "missing"


def _reject_bool_number(value: Any, field_name: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric, not bool")
    return value


def _check_prohibited_upstream(text: str, field_name: str) -> None:
    lowered = text.casefold()
    for banned in _PROHIBITED_UPSTREAM:
        if banned in lowered:
            raise ValueError(
                f"{field_name} references prohibited upstream source {banned!r}"
            )


def _validate_lat_lon(latitude: float, longitude: float) -> None:
    if not math.isfinite(latitude) or latitude < _LAT_MIN or latitude > _LAT_MAX:
        raise ValueError("latitude must be finite within [-90, 90]")
    if not math.isfinite(longitude) or longitude < _LON_MIN or longitude > _LON_MAX:
        raise ValueError("longitude must be finite within [-180, 180]")


def _enforce_non_reliance_flags(
    *,
    hold_union: tuple[str, ...],
    non_reliance_notice: str,
    bankable: bool,
    release_authorized: bool,
    surface: str,
) -> None:
    if hold_union != HOLD_UNION:
        raise ValueError(f"{surface}: hold_union must match {HOLD_UNION!r}")
    check_no_hold_withdrawal(non_reliance_notice, surface)
    if non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise ValueError(
            f"{surface}: non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
        )
    if HOLD_UNION:
        if bankable:
            raise ValueError(
                f"{surface}: bankable=True forbidden while HOLD_UNION {HOLD_UNION!r} is active"
            )
        if release_authorized:
            raise ValueError(
                f"{surface}: release_authorized=True forbidden while HOLD_UNION {HOLD_UNION!r} is active"
            )


class OpenDataSourceSpec(BaseModel):
    """Metadata and coverage mask for one commercial-safe open-data screening source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str
    display_name: str
    provider: str
    license_id: str
    commercial_safe: bool
    technologies: tuple[TechnologyKind, ...]
    spatial_resolution_desc: str
    temporal_resolution_desc: str
    period_desc: str
    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float
    uncertainty_band_pct: float
    limitations: str
    prohibited_upstream_sources: tuple[str, ...] = _PROHIBITED_UPSTREAM

    @field_validator(
        "source_id",
        "display_name",
        "provider",
        "license_id",
        "spatial_resolution_desc",
        "temporal_resolution_desc",
        "period_desc",
        "limitations",
    )
    @classmethod
    def _validate_non_empty_and_sovereign(cls, value: str, info: Any) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{info.field_name} must be non-empty")
        if info.field_name in ("source_id", "display_name", "provider", "license_id"):
            _check_prohibited_upstream(stripped, str(info.field_name))
        return stripped

    @field_validator("commercial_safe", mode="before")
    @classmethod
    def _require_commercial_safe(cls, value: Any) -> bool:
        if value is not True:
            raise ValueError(
                "Only commercial_safe=True open-data sources are permitted"
            )
        return True

    @field_validator(
        "lat_min",
        "lat_max",
        "lon_min",
        "lon_max",
        "uncertainty_band_pct",
        mode="before",
    )
    @classmethod
    def _reject_bool_floats(cls, value: Any, info: Any) -> Any:
        return _reject_bool_number(value, str(info.field_name))

    @model_validator(mode="after")
    def _validate_bounds(self) -> "OpenDataSourceSpec":
        _validate_lat_lon(self.lat_min, self.lon_min)
        _validate_lat_lon(self.lat_max, self.lon_max)
        if self.lat_min > self.lat_max or self.lon_min > self.lon_max:
            raise ValueError("Source bounding box min must not exceed max")
        if (
            not math.isfinite(self.uncertainty_band_pct)
            or self.uncertainty_band_pct < 0
        ):
            raise ValueError("uncertainty_band_pct must be finite and >= 0")
        if not self.technologies:
            raise ValueError("technologies must be non-empty")
        return self

    def covers(self, latitude: float, longitude: float) -> bool:
        """Return True if ``(latitude, longitude)`` lies within this source's mask."""
        return (
            self.lat_min <= latitude <= self.lat_max
            and self.lon_min <= longitude <= self.lon_max
        )


class SiteScreeningBadge(BaseModel):
    """Explicit coverage and uncertainty badge for one source at a candidate site."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    latitude: float
    longitude: float
    technology: TechnologyKind
    source_id: str
    provider: str
    license_id: str
    coverage_status: CoverageStatus
    spatial_resolution_desc: str
    temporal_resolution_desc: str
    period_desc: str
    uncertainty_band_pct: float
    caveats: tuple[str, ...]
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    bankable: bool = False
    release_authorized: bool = False

    @field_validator("latitude", "longitude", "uncertainty_band_pct", mode="before")
    @classmethod
    def _reject_bools(cls, value: Any, info: Any) -> Any:
        return _reject_bool_number(value, str(info.field_name))

    @field_validator("bankable", "release_authorized", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any, info: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"{info.field_name} must be a strict bool")
        return value

    @model_validator(mode="after")
    def _validate_badge(self) -> "SiteScreeningBadge":
        _validate_lat_lon(self.latitude, self.longitude)
        _check_prohibited_upstream(self.source_id, "source_id")
        _check_prohibited_upstream(self.provider, "provider")
        _enforce_non_reliance_flags(
            hold_union=self.hold_union,
            non_reliance_notice=self.non_reliance_notice,
            bankable=self.bankable,
            release_authorized=self.release_authorized,
            surface="SiteScreeningBadge",
        )
        return self


class SiteScreeningPortfolio(BaseModel):
    """Aggregated screening coverage badges for one site and technology."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    latitude: float
    longitude: float
    technology: TechnologyKind
    badges: tuple[SiteScreeningBadge, ...]
    known_count: int
    modelled_count: int
    missing_count: int
    bankable: bool = False
    release_authorized: bool = False
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE

    @field_validator("bankable", "release_authorized", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any, info: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"{info.field_name} must be a strict bool")
        return value

    @model_validator(mode="after")
    def _validate_portfolio(self) -> "SiteScreeningPortfolio":
        _validate_lat_lon(self.latitude, self.longitude)
        _enforce_non_reliance_flags(
            hold_union=self.hold_union,
            non_reliance_notice=self.non_reliance_notice,
            bankable=self.bankable,
            release_authorized=self.release_authorized,
            surface="SiteScreeningPortfolio",
        )
        return self


def load_open_data_registry(
    path: Optional[Path] = None,
) -> dict[str, OpenDataSourceSpec]:
    """Load and strictly validate the open-data screening source registry YAML."""
    config_path = path if path is not None else DEFAULT_OPEN_DATA_CONFIG_PATH
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("Open-data screening config root must be a mapping")
    prohibited = raw.get("prohibited_upstream_sources", ())
    prohibited_tuple = tuple(str(x).strip().lower() for x in prohibited)
    for required_banned in _PROHIBITED_UPSTREAM:
        if required_banned not in prohibited_tuple:
            raise ValueError(
                f"Config must explicitly prohibit {required_banned!r} in prohibited_upstream_sources"
            )
    sources_raw = raw.get("sources")
    if not isinstance(sources_raw, Mapping) or not sources_raw:
        raise ValueError(
            "Open-data screening config must declare a non-empty 'sources' map"
        )

    registry: dict[str, OpenDataSourceSpec] = {}
    for source_id, entry in sources_raw.items():
        if not isinstance(entry, Mapping):
            raise ValueError(f"Source entry {source_id!r} must be a mapping")
        spec = OpenDataSourceSpec(
            source_id=str(source_id),
            prohibited_upstream_sources=prohibited_tuple,
            **dict(entry),
        )
        registry[spec.source_id] = spec
    return registry


def evaluate_site_screening_badges(
    *,
    latitude: float,
    longitude: float,
    technology: TechnologyKind,
    known_byo_sources: Sequence[str] = (),
    registry: Optional[Mapping[str, OpenDataSourceSpec]] = None,
) -> SiteScreeningPortfolio:
    """Evaluate open-data screening badges and BYO known sources for a candidate site."""
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        raise ValueError("latitude and longitude must be numeric, not bool")
    _validate_lat_lon(float(latitude), float(longitude))
    active_registry = registry if registry is not None else load_open_data_registry()

    badges: list[SiteScreeningBadge] = []
    for byo_source in known_byo_sources:
        name = str(byo_source).strip()
        if not name:
            raise ValueError("known_byo_sources entries must be non-empty")
        _check_prohibited_upstream(name, "known_byo_sources")
        badges.append(
            SiteScreeningBadge(
                latitude=float(latitude),
                longitude=float(longitude),
                technology=technology,
                source_id=name,
                provider="Customer BYO Measurement",
                license_id="Customer-Provided",
                coverage_status=CoverageStatus.KNOWN,
                spatial_resolution_desc="site-specific",
                temporal_resolution_desc="uploaded time-series",
                period_desc="uploaded period",
                uncertainty_band_pct=0.0,
                caveats=(
                    "Customer BYO measurement registered; QA/QC and independent MCP verification remain required before bankability.",
                ),
            )
        )

    for spec in active_registry.values():
        if technology not in spec.technologies:
            continue
        status = (
            CoverageStatus.MODELLED
            if spec.covers(float(latitude), float(longitude))
            else CoverageStatus.MISSING
        )
        caveat = (
            spec.limitations
            if status == CoverageStatus.MODELLED
            else f"Coordinates outside {spec.display_name} coverage mask."
        )
        badges.append(
            SiteScreeningBadge(
                latitude=float(latitude),
                longitude=float(longitude),
                technology=technology,
                source_id=spec.source_id,
                provider=spec.provider,
                license_id=spec.license_id,
                coverage_status=status,
                spatial_resolution_desc=spec.spatial_resolution_desc,
                temporal_resolution_desc=spec.temporal_resolution_desc,
                period_desc=spec.period_desc,
                uncertainty_band_pct=spec.uncertainty_band_pct,
                caveats=(caveat,),
            )
        )

    known_count = sum(1 for b in badges if b.coverage_status == CoverageStatus.KNOWN)
    modelled_count = sum(
        1 for b in badges if b.coverage_status == CoverageStatus.MODELLED
    )
    missing_count = sum(
        1 for b in badges if b.coverage_status == CoverageStatus.MISSING
    )
    return SiteScreeningPortfolio(
        latitude=float(latitude),
        longitude=float(longitude),
        technology=technology,
        badges=tuple(badges),
        known_count=known_count,
        modelled_count=modelled_count,
        missing_count=missing_count,
    )


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(sorted(load_open_data_registry()), indent=2))
