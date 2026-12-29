"""Strict Pydantic v2 domain models for the multi-tenant workspace store (#3048)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

_SLUG_RE = re.compile(r"^[a-z0-9-]+$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_LAT_MIN = -90.0  # arch01: WGS-84 south pole latitude bound
_LAT_MAX = 90.0  # arch01: WGS-84 north pole latitude bound
_LON_MIN = -180.0  # arch01: WGS-84 antimeridian west bound
_LON_MAX = 180.0  # arch01: WGS-84 antimeridian east bound


class WorkspaceRole(str, Enum):
    """Hierarchical workspace RBAC roles."""

    OWNER = "owner"
    ADMIN = "admin"
    ANALYST = "analyst"
    VIEWER = "viewer"


_ROLE_RANK: dict[WorkspaceRole, int] = {
    WorkspaceRole.VIEWER: 0,  # arch01: ordinal RBAC rank
    WorkspaceRole.ANALYST: 1,  # arch01: ordinal RBAC rank
    WorkspaceRole.ADMIN: 2,  # arch01: ordinal RBAC rank
    WorkspaceRole.OWNER: 3,  # arch01: ordinal RBAC rank
}


def role_allows(role: WorkspaceRole, minimum: WorkspaceRole) -> bool:
    """Return True when ``role`` satisfies or exceeds ``minimum``."""
    return _ROLE_RANK[role] >= _ROLE_RANK[minimum]


def _require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be a non-empty string")
    return stripped


def _require_iso_timestamp(value: str, field_name: str) -> str:
    stripped = _require_non_empty(value, field_name)
    datetime.fromisoformat(stripped)
    return stripped


def _reject_bool_number(value: Any, field_name: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric, not bool")
    return value


def _reject_nan_constant(token: str) -> Any:
    raise ValueError(f"JSON must not contain non-finite constant {token!r}")


def canonical_config_digest(config: Mapping[str, Any]) -> tuple[str, str]:
    """Serialize ``config`` deterministically and return ``(canonical_json, sha256_hex)``."""
    if not isinstance(config, Mapping):
        raise TypeError("config must be a mapping")
    canonical_json = json.dumps(
        config,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    sha256_hex = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    return canonical_json, sha256_hex


class Organization(BaseModel):
    """Multi-tenant organization entity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    org_id: str
    slug: str
    name: str
    created_at: str

    @field_validator("org_id", "name")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if not _SLUG_RE.fullmatch(value):
            raise ValueError("slug must match lowercase [a-z0-9-]+")
        return value

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")


class WorkspaceUser(BaseModel):
    """Authenticated workspace principal keyed by external OIDC/JWT ``subject``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: str
    subject: str
    display_name: str
    email: Optional[str] = None
    created_at: str

    @field_validator("user_id", "subject", "display_name")
    @classmethod
    def _validate_required_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("email")
    @classmethod
    def _validate_optional_email(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_non_empty(value, "email")

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")


class WorkspaceMembership(BaseModel):
    """Binding between a user and an organization with an RBAC role."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    org_id: str
    user_id: str
    role: WorkspaceRole
    created_at: str

    @field_validator("org_id", "user_id")
    @classmethod
    def _validate_ids(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")


class Project(BaseModel):
    """Tenant-scoped renewable project container."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str
    org_id: str
    name: str
    country_code: str
    technology: Literal["wind", "solar", "bess", "mini_hydro", "hybrid"]
    created_by: str
    created_at: str

    @field_validator("project_id", "org_id", "name", "created_by")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("country_code")
    @classmethod
    def _validate_country_code(cls, value: str) -> str:
        if not _COUNTRY_RE.fullmatch(value):
            raise ValueError("country_code must be a 2-letter uppercase ISO code")
        return value

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")


class Site(BaseModel):
    """Tenant-scoped physical site belonging to a project."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    site_id: str
    org_id: str
    project_id: str
    name: str
    latitude: float
    longitude: float
    elevation_m: Optional[float] = None
    created_at: str

    @field_validator("site_id", "org_id", "project_id", "name")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("latitude", "longitude", "elevation_m", mode="before")
    @classmethod
    def _reject_bool_coords(cls, value: Any, info: Any) -> Any:
        if value is None:
            return None
        return _reject_bool_number(value, str(info.field_name))

    @field_validator("latitude")
    @classmethod
    def _validate_latitude(cls, value: float) -> float:
        if not math.isfinite(value) or value < _LAT_MIN or value > _LAT_MAX:
            raise ValueError("latitude must be finite within [-90, 90]")
        return float(value)

    @field_validator("longitude")
    @classmethod
    def _validate_longitude(cls, value: float) -> float:
        if not math.isfinite(value) or value < _LON_MIN or value > _LON_MAX:
            raise ValueError("longitude must be finite within [-180, 180]")
        return float(value)

    @field_validator("elevation_m")
    @classmethod
    def _validate_elevation(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        if not math.isfinite(value):
            raise ValueError("elevation_m must be finite")
        return float(value)

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")


class CaseRevision(BaseModel):
    """Immutable scenario configuration revision keyed by ``config_sha256``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision_id: str
    org_id: str
    project_id: str
    site_id: Optional[str] = None
    config_sha256: str
    engine_version: str
    canonical_config_json: str
    kpi_summary_json: Optional[str] = None
    created_by: str
    created_at: str
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    bankable: bool = False
    release_authorized: bool = False

    @field_validator(
        "revision_id", "org_id", "project_id", "engine_version", "created_by"
    )
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("site_id")
    @classmethod
    def _validate_site_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_non_empty(value, "site_id")

    @field_validator("config_sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        if not _SHA256_RE.fullmatch(value):
            raise ValueError("config_sha256 must be 64 lowercase hexadecimal chars")
        return value

    @field_validator("canonical_config_json")
    @classmethod
    def _validate_canonical_json(cls, value: str) -> str:
        stripped = _require_non_empty(value, "canonical_config_json")
        json.loads(stripped, parse_constant=_reject_nan_constant)
        return stripped

    @field_validator("kpi_summary_json")
    @classmethod
    def _validate_kpi_json(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        stripped = _require_non_empty(value, "kpi_summary_json")
        json.loads(stripped, parse_constant=_reject_nan_constant)
        return stripped

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")

    @field_validator("bankable", "release_authorized", mode="before")
    @classmethod
    def _require_strict_bool(cls, value: Any, info: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"{info.field_name} must be a strict bool")
        return value

    @model_validator(mode="after")
    def _enforce_immutability_and_holds(self) -> "CaseRevision":
        expected_sha = hashlib.sha256(
            self.canonical_config_json.encode("utf-8")
        ).hexdigest()
        if self.config_sha256 != expected_sha:
            raise ValueError(
                "config_sha256 does not match SHA-256 of canonical_config_json"
            )
        if self.hold_union != HOLD_UNION:
            raise ValueError(f"hold_union must match active HOLD_UNION {HOLD_UNION!r}")
        check_no_hold_withdrawal(
            self.non_reliance_notice, "CaseRevision.non_reliance_notice"
        )
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
            )
        if HOLD_UNION:
            if self.bankable:
                raise ValueError(
                    f"bankable=True is forbidden while HOLD_UNION {HOLD_UNION!r} is active"
                )
            if self.release_authorized:
                raise ValueError(
                    f"release_authorized=True is forbidden while HOLD_UNION {HOLD_UNION!r} is active"
                )
        return self


class UploadedEvidenceArtifact(BaseModel):
    """Metadata record for an uploaded site measurement or diligence artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_id: str
    org_id: str
    project_id: str
    site_id: Optional[str] = None
    artifact_kind: Literal[
        "met_mast_csv",
        "lidar_csv",
        "pyranometer_csv",
        "river_gauge_csv",
        "grid_study",
        "lender_term_sheet",
        "other",
    ]
    filename: str
    sha256: str
    size_bytes: int
    media_type: str
    uploaded_by: str
    uploaded_at: str
    metadata_json: str = "{}"

    @field_validator("artifact_id", "org_id", "project_id", "media_type", "uploaded_by")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("site_id")
    @classmethod
    def _validate_site_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_non_empty(value, "site_id")

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        if (
            not value
            or value != value.strip()
            or "/" in value
            or "\\" in value
            or ".." in value
            or "\x00" in value
            or value in (".", "..")
            or Path(value).name != value
        ):
            raise ValueError(
                "filename must be a clean basename without path separators or '..'"
            )
        return value

    @field_validator("sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        if not _SHA256_RE.fullmatch(value):
            raise ValueError("sha256 must be 64 lowercase hexadecimal chars")
        return value

    @field_validator("size_bytes", mode="before")
    @classmethod
    def _reject_bool_size(cls, value: Any) -> Any:
        return _reject_bool_number(value, "size_bytes")

    @field_validator("size_bytes")
    @classmethod
    def _validate_size(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("size_bytes must be > 0")
        return int(value)

    @field_validator("uploaded_at")
    @classmethod
    def _validate_uploaded_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "uploaded_at")

    @field_validator("metadata_json")
    @classmethod
    def _validate_metadata_json(cls, value: str) -> str:
        stripped = _require_non_empty(value, "metadata_json")
        parsed = json.loads(stripped, parse_constant=_reject_nan_constant)
        if not isinstance(parsed, dict):
            raise ValueError("metadata_json must serialize a JSON object")
        return stripped


class RevokedToken(BaseModel):
    """JWT/OIDC ``jti`` revocation entry with expiry timestamp for cleanup."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    jti: str
    subject: str
    revoked_at: str
    expires_at: float
    reason: Optional[str] = None

    @field_validator("jti", "subject")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("revoked_at")
    @classmethod
    def _validate_revoked_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "revoked_at")

    @field_validator("expires_at", mode="before")
    @classmethod
    def _reject_bool_expiry(cls, value: Any) -> Any:
        return _reject_bool_number(value, "expires_at")

    @field_validator("expires_at")
    @classmethod
    def _validate_expiry(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("expires_at must be a finite UTC epoch timestamp")
        return float(value)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_non_empty(value, "reason")
