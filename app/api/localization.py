"""Config-first localization metadata and read-only serving envelopes (#2635).

Provides strictly validated display metadata (:class:`LocalizationSpec`) and response
envelopes for serving pre-computed feasibility contract projections and yield-consistency
certificates over the versioned jobs API without mutating canonical units or running any
finance, debt, cashflow, or resource model.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.yield_consistency import YieldConsistencyCertificate
from app.reports.feasibility_contract_projection_emit import (
    FeasibilityContractProjection,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULTS_PATH = _REPO_ROOT / "config" / "serving" / "localization_defaults.yaml"
_MAX_CONFIG_BYTES: int = 1024 * 1024  # arch01: bounded YAML config read limit

ReportingCurrency = Literal["USD", "LKR", "EUR", "GBP"]
AccountingStandardLabel = Literal["IFRS", "SLFRS", "US_GAAP", "LOCAL_GAAP"]
MarketTariffRegime = Literal["FiT", "PPA", "CfD", "MERCHANT", "HYBRID"]


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader rejecting duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in localization defaults: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _read_regular_yaml_mapping(path: Path, *, label: str) -> dict[str, Any]:
    if not isinstance(path, Path):
        raise ValueError(f"{label} path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} must be a regular non-symlink file: {path}")
        if info.st_size > _MAX_CONFIG_BYTES:
            raise ValueError(f"{label} exceeds size limit: {path}")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            raw_bytes = handle.read(_MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"cannot read regular non-symlink {label}: {path}") from exc
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw_bytes) > _MAX_CONFIG_BYTES:
        raise ValueError(f"{label} exceeds size limit: {path}")
    try:
        data = yaml.load(
            raw_bytes.decode("utf-8"), Loader=_UniqueSafeLoader
        )  # nosec B506
    except (UnicodeDecodeError, yaml.YAMLError, ValueError) as exc:
        raise ValueError(f"invalid {label} YAML: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValueError(f"{label} YAML root must be a mapping: {path}")
    return dict(data)


class LocalizationSpec(BaseModel):
    """Display-only localization metadata; never converts canonical numeric units."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    fiscal_year_start_month: int = Field(ge=1, le=12)
    reporting_currency: ReportingCurrency
    accounting_standard_label: AccountingStandardLabel
    market_tariff_regime: MarketTariffRegime
    unit_conversion_applied: Literal[False] = False


def load_default_localization_spec(
    path: Path = _DEFAULTS_PATH,
) -> LocalizationSpec:
    """Load and validate default display localization metadata from YAML config.

    Args:
        path: Regular non-symlink path to the localization defaults YAML file.

    Returns:
        Validated immutable :class:`LocalizationSpec`.

    Raises:
        ValueError: Missing/symlinked file, unsupported ``schema_id``, or invalid fields.
    """
    raw = _read_regular_yaml_mapping(path, label="localization_defaults")
    if raw.pop("schema_id", None) != "dutchbay.serving.localization_defaults.v1":
        raise ValueError(
            "localization defaults YAML must declare "
            "schema_id='dutchbay.serving.localization_defaults.v1'"
        )
    return LocalizationSpec.model_validate(raw)


class ContractProjectionResponse(BaseModel):
    """Read-only API envelope returning a verified feasibility contract projection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.serving.contract_projection_response.v1"] = (
        "dutchbay.serving.contract_projection_response.v1"
    )
    job_id: str
    projection: FeasibilityContractProjection
    localization: LocalizationSpec
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    release_authorized: Literal[False] = False


class YieldCertificateResponse(BaseModel):
    """Read-only API envelope returning a verified yield-consistency certificate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.serving.yield_certificate_response.v1"] = (
        "dutchbay.serving.yield_certificate_response.v1"
    )
    job_id: str
    certificate: YieldConsistencyCertificate
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    release_authorized: Literal[False] = False


__all__ = [
    "AccountingStandardLabel",
    "ContractProjectionResponse",
    "LocalizationSpec",
    "MarketTariffRegime",
    "ReportingCurrency",
    "YieldCertificateResponse",
    "load_default_localization_spec",
]
