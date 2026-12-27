"""Fail-closed ANN-C real cost-register producer lane reservation (#2614).

Governed intake can record ``with_registers`` answers, but
:func:`analytics.run_intake.apply_intake_to_plan` still refuses them until admitted
registers replace the synthetic packages. This module holds the lane configuration and
gates producer/consumer wiring. Admission stays off in committed config until later
dolphins enable it with explicit provenance and reconciliation.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.run_manifest import config_sha256

LANE_CONFIG_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "ann_c" / "real_register_lane.yaml"
)
SCHEMA = "dutchbay.ann_c.real_register_lane.v1"
_DOC = "docs/development/ann_c_real_register_lane.md"


class RealRegisterLaneError(ValueError):
    """Raised when real register lane configuration or admission is invalid."""


@dataclass(frozen=True, slots=True)
class RealRegisterLaneConfig:
    """Committed lane reservation; not an admission certificate."""

    schema_version: str
    admission_enabled: bool
    bytes_admission_enabled: bool
    stages: tuple[str, ...]
    config_sha256: str

    def status_dict(self) -> dict[str, Any]:
        """Serializable lane status for intake records and pipeline reporting."""
        return {
            "schema": SCHEMA,
            "admission_enabled": self.admission_enabled,
            "bytes_admission_enabled": self.bytes_admission_enabled,
            "stages": list(self.stages),
            "config_sha256": self.config_sha256,
            "documentation": _DOC,
        }

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _parse_stages(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise RealRegisterLaneError("stages must be a list of stage identifiers")
    out: list[str] = []
    for i, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise RealRegisterLaneError(f"stages[{i}] must be a non-empty string")
        out.append(item.strip())
    if not out:
        raise RealRegisterLaneError("stages must name at least one rollout stage")
    return tuple(out)


def load_real_register_lane(
    path: Path | None = None,
    *,
    allow_admission_enabled: bool = False,
    allow_bytes_admission_enabled: bool = False,
) -> RealRegisterLaneConfig:
    """Load and validate lane config from ``path`` or the committed default."""
    config_path = path or LANE_CONFIG_PATH
    raw_bytes = config_path.read_bytes()
    digest = config_sha256({"ann_c_real_register_lane": raw_bytes.decode("utf-8")})
    try:
        raw = yaml.safe_load(raw_bytes.decode("utf-8"))
    except yaml.YAMLError as exc:
        raise RealRegisterLaneError(f"invalid YAML in {config_path}") from exc
    if not isinstance(raw, Mapping):
        raise RealRegisterLaneError(f"{config_path} must be a mapping")
    schema = raw.get("schema")
    if schema != SCHEMA:
        raise RealRegisterLaneError(f"schema must be {SCHEMA!r}, got {schema!r}")
    enabled = raw.get("admission_enabled")
    bytes_enabled = raw.get("bytes_admission_enabled")
    if type(enabled) is not bool:
        raise RealRegisterLaneError("admission_enabled must be a boolean")
    if type(bytes_enabled) is not bool:
        raise RealRegisterLaneError("bytes_admission_enabled must be a boolean")
    if enabled and not allow_admission_enabled:
        raise RealRegisterLaneError(
            "real register admission is disabled in repository policy; "
            f"see {_DOC} and issue #2614 before enabling"
        )
    if bytes_enabled and not allow_bytes_admission_enabled:
        raise RealRegisterLaneError(
            "register byte admission is disabled in repository policy; "
            f"see {_DOC} and issue #2614 before enabling bytes_admission_enabled"
        )
    stages = _parse_stages(raw.get("stages"))
    return RealRegisterLaneConfig(
        schema_version=SCHEMA,
        admission_enabled=enabled,
        bytes_admission_enabled=bytes_enabled,
        stages=stages,
        config_sha256=digest,
    )


@lru_cache(maxsize=1)
def committed_real_register_lane() -> RealRegisterLaneConfig:
    """Cached committed lane configuration."""
    return load_real_register_lane()


def assert_real_register_admission_permitted(
    *,
    context: str,
    allow_admission_enabled: bool = False,
    allow_bytes_admission_enabled: bool = False,
) -> RealRegisterLaneConfig:
    """Raise unless real register producer admission is explicitly enabled."""
    lane = (
        load_real_register_lane(
            allow_admission_enabled=allow_admission_enabled,
            allow_bytes_admission_enabled=allow_bytes_admission_enabled,
        )
        if (allow_admission_enabled or allow_bytes_admission_enabled)
        else committed_real_register_lane()
    )
    if not lane.admission_enabled:
        raise RealRegisterLaneError(
            f"{context}: real cost-register admission is not enabled "
            f"({LANE_CONFIG_PATH.name}); keep synthetic packages or enable the lane "
            f"under owner workflow — {_DOC}"
        )
    return lane


def assert_register_bytes_admission_permitted(
    *,
    context: str,
    allow_bytes_admission_enabled: bool = False,
    allow_admission_enabled: bool = False,
) -> RealRegisterLaneConfig:
    """Raise unless intake register byte verification is explicitly enabled."""
    lane = (
        load_real_register_lane(
            allow_admission_enabled=allow_admission_enabled,
            allow_bytes_admission_enabled=allow_bytes_admission_enabled,
        )
        if (allow_bytes_admission_enabled or allow_admission_enabled)
        else committed_real_register_lane()
    )
    if not lane.bytes_admission_enabled:
        raise RealRegisterLaneError(
            f"{context}: register byte admission is not enabled ({LANE_CONFIG_PATH.name})"
        )
    return lane


def intake_register_lane_status() -> dict[str, Any]:
    """Lane status safe to attach to run-intake summaries."""
    lane = committed_real_register_lane()
    return {
        "real_register_lane": lane.status_dict(),
        "producer_admission_permitted": lane.admission_enabled,
        "register_bytes_admission_permitted": lane.bytes_admission_enabled,
    }
