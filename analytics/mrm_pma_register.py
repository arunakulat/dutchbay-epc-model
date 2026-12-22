"""2026 MRM alignment: Fed SR 26-2 / PRA SS1/23 tiering and PMA override register (#2654).

Maps repository risk classes (``R1`` / ``R2`` / ``R3``) to supervisory MRM
materiality tiers, validates time-bounded Post-Model Adjustment (PMA) override
entries with independent-challenge enforcement, and emits tamper-evident
``PmaOverrideRegister`` artifacts consumed by ``analytics.bankability_readiness``
and ``analytics.benchmark_qualification``.

Strictly zero ``finance.*`` imports (CCCDIR compliant). Every register locks
``board_release_ready=False``, ``release_authorized=False``, and
``external_certification_granted=False``, and carries ``HOLD_UNION`` and
``F5_NON_RELIANCE_NOTICE``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StrictInt, field_validator, model_validator

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "qualification" / "mrm_pma_defaults.yaml"
DEFAULTS_SCHEMA_ID: Literal["dutchbay.mrm.pma_defaults.v1"] = (
    "dutchbay.mrm.pma_defaults.v1"
)
REGISTER_SCHEMA_ID: Literal["dutchbay.mrm.pma_register.v1"] = (
    "dutchbay.mrm.pma_register.v1"
)
_MAX_YAML_BYTES = 65_536  # arch01: technical 64 KiB YAML bootstrap safety cap
_MAX_TEXT_LENGTH = 1_000
_PMA_ID_RE = re.compile(r"\A[A-Za-z0-9._:-]{1,64}\Z")
_ISO_DATE_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")

RiskClass = Literal["R1", "R2", "R3"]
ChallengeStatus = Literal[
    "pending_challenge",
    "independently_challenged",
    "rejected",
    "waived_r1_only",
]
_VALID_RISK_CLASSES: tuple[RiskClass, ...] = ("R1", "R2", "R3")
_VALID_CHALLENGE_STATUSES: tuple[ChallengeStatus, ...] = (
    "pending_challenge",
    "independently_challenged",
    "rejected",
    "waived_r1_only",
)


class MrmPmaError(ValueError):
    """Raised when MRM tiering config, PMA entries, or register verification fail."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader rejecting duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"duplicate key: {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _check_non_blank(
    value: Any, *, field_name: str, max_length: int = _MAX_TEXT_LENGTH
) -> str:
    if type(value) is not str:
        raise ValueError(f"{field_name} must be a string, got {type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be non-empty")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} exceeds {max_length} characters")
    return cleaned


def _check_strict_bool(value: Any, *, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a strict bool, got {value!r}")
    return value


def _check_locked_false(value: Any, *, field_name: str) -> Literal[False]:
    flag = _check_strict_bool(value, field_name=field_name)
    if flag is not False:
        raise ValueError(f"{field_name} must remain strictly False")
    return False


def _check_strict_date(value: Any, *, field_name: str) -> date:
    if isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a date, not datetime {value!r}")
    if isinstance(value, date):
        return value
    if type(value) is str and _ISO_DATE_RE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                f"{field_name} is not a valid calendar date: {value!r}"
            ) from exc
    raise ValueError(f"{field_name} must be a date (or ISO YYYY-MM-DD), got {value!r}")


def _read_yaml_mapping(path: Path, *, label: str) -> dict[str, Any]:
    if not isinstance(path, Path):
        raise MrmPmaError(f"{label} path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise MrmPmaError(f"{label} must be a regular non-symlink file: {path}")
        if info.st_size > _MAX_YAML_BYTES:
            raise MrmPmaError(
                f"{label} exceeds {_MAX_YAML_BYTES} byte limit ({info.st_size}): {path}"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = None
            raw_bytes = handle.read(_MAX_YAML_BYTES + 1)
    except OSError as exc:
        raise MrmPmaError(f"cannot read regular non-symlink {label}: {path}") from exc
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw_bytes) > _MAX_YAML_BYTES:
        raise MrmPmaError(f"{label} exceeds {_MAX_YAML_BYTES} byte limit: {path}")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MrmPmaError(f"{label} is not valid UTF-8: {path}") from exc
    try:
        parsed = yaml.load(text, Loader=_UniqueSafeLoader)  # nosec B506
    except yaml.YAMLError as exc:
        raise MrmPmaError(f"{label} contains invalid YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise MrmPmaError(f"{label} YAML root must be a mapping: {path}")
    return parsed


class MrmTierMapping(BaseModel):
    """Supervisory MRM tier mapping for one DutchBay risk class."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sr_26_2_tier: str
    ss1_23_tier: str
    independent_challenge_required: bool
    max_pma_validity_days: StrictInt

    @field_validator("sr_26_2_tier", "ss1_23_tier", mode="before")
    @classmethod
    def _validate_tier_label(cls, value: Any, info: Any) -> str:
        return _check_non_blank(value, field_name=str(info.field_name), max_length=64)

    @field_validator("independent_challenge_required", mode="before")
    @classmethod
    def _validate_bool(cls, value: Any) -> bool:
        return _check_strict_bool(value, field_name="independent_challenge_required")

    @field_validator("max_pma_validity_days", mode="after")
    @classmethod
    def _validate_days(cls, value: int) -> int:
        if value < 1:
            raise ValueError(f"max_pma_validity_days must be >= 1, got {value}")
        return value


class MrmPmaDefaults(BaseModel):
    """Config-first 2026 MRM tiering and PMA register bounds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.mrm.pma_defaults.v1"] = DEFAULTS_SCHEMA_ID
    tier_mapping: dict[RiskClass, MrmTierMapping]
    allowed_challenge_statuses: tuple[ChallengeStatus, ...]
    max_yaml_bytes: StrictInt
    max_entries: StrictInt

    @model_validator(mode="after")
    def _validate_defaults(self) -> MrmPmaDefaults:
        if set(self.tier_mapping) != set(_VALID_RISK_CLASSES):
            raise ValueError("tier_mapping must define R1, R2, and R3")
        if set(self.allowed_challenge_statuses) != set(_VALID_CHALLENGE_STATUSES):
            raise ValueError("allowed_challenge_statuses mismatch")
        if self.max_yaml_bytes < 1 or self.max_yaml_bytes > _MAX_YAML_BYTES:
            raise ValueError("max_yaml_bytes out of supported range")
        if self.max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        return self


def load_mrm_pma_defaults(config_path: Path = DEFAULT_CONFIG_PATH) -> MrmPmaDefaults:
    """Load and validate config-first 2026 MRM tiering defaults from YAML."""
    raw = _read_yaml_mapping(config_path, label="MRM PMA defaults config")
    try:
        return MrmPmaDefaults.model_validate(raw)
    except ValueError as exc:
        raise MrmPmaError(str(exc)) from exc


_DEFAULT_CONFIG = load_mrm_pma_defaults()


def resolve_mrm_tier(
    risk_class: RiskClass, *, defaults: MrmPmaDefaults | None = None
) -> MrmTierMapping:
    """Resolve the supervisory MRM tier mapping for ``R1``, ``R2``, or ``R3``."""
    cfg = defaults if defaults is not None else _DEFAULT_CONFIG
    if not isinstance(cfg, MrmPmaDefaults):
        raise MrmPmaError(f"defaults must be MrmPmaDefaults, got {type(cfg).__name__}")
    if type(risk_class) is not str or risk_class not in cfg.tier_mapping:
        raise MrmPmaError(
            f"unknown risk_class {risk_class!r}; expected one of {list(_VALID_RISK_CLASSES)}"
        )
    return cfg.tier_mapping[risk_class]


class PmaOverrideEntry(BaseModel):
    """One time-bounded Post-Model Adjustment (PMA) override register entry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pma_id: str
    model_component: str
    risk_class: RiskClass
    sr_26_2_tier: str
    ss1_23_tier: str
    rationale: str
    owner: str
    effective_date: date
    expiry_date: date
    challenge_status: ChallengeStatus
    challenger_id: str | None = None
    quantitative_impact_note: str

    @field_validator("pma_id", mode="before")
    @classmethod
    def _validate_pma_id(cls, value: Any) -> str:
        if type(value) is not str or not _PMA_ID_RE.fullmatch(value):
            raise ValueError(
                f"pma_id must match [A-Za-z0-9._:-]{{1,64}}, got {value!r}"
            )
        return value

    @field_validator(
        "model_component",
        "sr_26_2_tier",
        "ss1_23_tier",
        "rationale",
        "owner",
        "quantitative_impact_note",
        mode="before",
    )
    @classmethod
    def _validate_text_fields(cls, value: Any, info: Any) -> str:
        return _check_non_blank(value, field_name=str(info.field_name))

    @field_validator("challenger_id", mode="before")
    @classmethod
    def _validate_challenger_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        return _check_non_blank(value, field_name="challenger_id", max_length=128)

    @field_validator("effective_date", "expiry_date", mode="before")
    @classmethod
    def _validate_dates(cls, value: Any, info: Any) -> date:
        return _check_strict_date(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _validate_entry_invariants(self) -> PmaOverrideEntry:
        tier = resolve_mrm_tier(self.risk_class)
        if self.sr_26_2_tier != tier.sr_26_2_tier:
            raise ValueError(
                f"{self.pma_id}: sr_26_2_tier must be {tier.sr_26_2_tier!r} "
                f"for {self.risk_class}, got {self.sr_26_2_tier!r}"
            )
        if self.ss1_23_tier != tier.ss1_23_tier:
            raise ValueError(
                f"{self.pma_id}: ss1_23_tier must be {tier.ss1_23_tier!r} "
                f"for {self.risk_class}, got {self.ss1_23_tier!r}"
            )
        if self.expiry_date < self.effective_date:
            raise ValueError(
                f"{self.pma_id}: expiry_date ({self.expiry_date}) must be >= "
                f"effective_date ({self.effective_date})"
            )
        validity_days = (self.expiry_date - self.effective_date).days
        if validity_days > tier.max_pma_validity_days:
            raise ValueError(
                f"{self.pma_id}: validity window ({validity_days} days) exceeds "
                f"max_pma_validity_days ({tier.max_pma_validity_days}) for {self.risk_class}"
            )
        if self.challenge_status == "waived_r1_only" and self.risk_class != "R1":
            raise ValueError(
                f"{self.pma_id}: challenge_status='waived_r1_only' is forbidden for "
                f"{self.risk_class}"
            )
        if self.challenge_status == "independently_challenged":
            if not self.challenger_id:
                raise ValueError(
                    f"{self.pma_id}: challenger_id is required when "
                    "challenge_status='independently_challenged'"
                )
            if self.challenger_id.strip().casefold() == self.owner.strip().casefold():
                raise ValueError(
                    f"{self.pma_id}: challenger_id must be independent of owner"
                )
        return self


class PmaOverrideRegister(BaseModel):
    """Sealed, tamper-evident PMA override register snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.mrm.pma_register.v1"] = REGISTER_SCHEMA_ID
    as_of_date: date
    entries: tuple[PmaOverrideEntry, ...]
    active_count: StrictInt
    expired_count: StrictInt
    unchallenged_blocking_count: StrictInt
    rejected_count: StrictInt
    blocking_pma_ids: tuple[str, ...]
    has_blocking_pma: bool
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    board_release_ready: Literal[False] = False
    release_authorized: Literal[False] = False
    external_certification_granted: Literal[False] = False
    register_sha256: str

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_as_of_date(cls, value: Any) -> date:
        return _check_strict_date(value, field_name="as_of_date")

    @field_validator("has_blocking_pma", mode="before")
    @classmethod
    def _validate_has_blocking(cls, value: Any) -> bool:
        return _check_strict_bool(value, field_name="has_blocking_pma")

    @field_validator(
        "board_release_ready",
        "release_authorized",
        "external_certification_granted",
        mode="before",
    )
    @classmethod
    def _validate_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        return _check_locked_false(value, field_name=str(info.field_name))

    @field_validator("register_sha256")
    @classmethod
    def _validate_hex64(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError("register_sha256 must be 64-char lowercase hex")
        return value


def _compute_register_counts(
    entries: tuple[PmaOverrideEntry, ...],
    *,
    as_of_date: date,
    defaults: MrmPmaDefaults,
) -> tuple[int, int, int, int, tuple[str, ...], bool]:
    active_count = 0
    expired_count = 0
    unchallenged_blocking_count = 0
    rejected_count = 0
    blocking_ids: list[str] = []
    seen_ids: set[str] = set()
    for entry in entries:
        if not isinstance(entry, PmaOverrideEntry):
            raise MrmPmaError(
                f"entries items must be PmaOverrideEntry, got {type(entry).__name__}"
            )
        if entry.pma_id in seen_ids:
            raise MrmPmaError(f"duplicate pma_id: {entry.pma_id!r}")
        seen_ids.add(entry.pma_id)
        tier = resolve_mrm_tier(entry.risk_class, defaults=defaults)
        if (
            entry.sr_26_2_tier != tier.sr_26_2_tier
            or entry.ss1_23_tier != tier.ss1_23_tier
        ):
            raise MrmPmaError(
                f"{entry.pma_id}: tier mapping disagrees with configured defaults"
            )
        if entry.expiry_date < entry.effective_date:
            raise MrmPmaError(
                f"{entry.pma_id}: expiry_date ({entry.expiry_date}) must be >= "
                f"effective_date ({entry.effective_date})"
            )
        validity_days = (entry.expiry_date - entry.effective_date).days
        if validity_days > tier.max_pma_validity_days:
            raise MrmPmaError(
                f"{entry.pma_id}: validity window exceeds configured tier max"
            )
        if entry.challenge_status == "waived_r1_only" and entry.risk_class != "R1":
            raise MrmPmaError(
                f"{entry.pma_id}: challenge_status='waived_r1_only' is forbidden for "
                f"{entry.risk_class}"
            )
        if entry.challenge_status == "independently_challenged":
            if type(entry.challenger_id) is not str or not entry.challenger_id.strip():
                raise MrmPmaError(
                    f"{entry.pma_id}: challenger_id is required when "
                    "challenge_status='independently_challenged'"
                )
            if entry.challenger_id.strip().casefold() == entry.owner.strip().casefold():
                raise MrmPmaError(
                    f"{entry.pma_id}: challenger_id must be independent of owner"
                )
        is_expired = as_of_date > entry.expiry_date
        if is_expired:
            expired_count += 1
        else:
            active_count += 1
        is_rejected = entry.challenge_status == "rejected"
        is_unchallenged = (
            tier.independent_challenge_required
            and entry.challenge_status != "independently_challenged"
        )
        if is_rejected:
            rejected_count += 1
        elif is_unchallenged:
            unchallenged_blocking_count += 1
        if is_expired or is_rejected or is_unchallenged:
            blocking_ids.append(entry.pma_id)
    blocking_tuple = tuple(sorted(blocking_ids))
    return (
        active_count,
        expired_count,
        unchallenged_blocking_count,
        rejected_count,
        blocking_tuple,
        bool(blocking_tuple),
    )


def _register_unsigned_payload(
    *,
    as_of_date: date,
    entries: tuple[PmaOverrideEntry, ...],
    active_count: int,
    expired_count: int,
    unchallenged_blocking_count: int,
    rejected_count: int,
    blocking_pma_ids: tuple[str, ...],
    has_blocking_pma: bool,
    hold_union: tuple[str, ...],
    non_reliance_notice: str,
) -> dict[str, Any]:
    return {
        "schema_id": REGISTER_SCHEMA_ID,
        "as_of_date": as_of_date.isoformat(),
        "entries": [entry.model_dump(mode="json") for entry in entries],
        "active_count": active_count,
        "expired_count": expired_count,
        "unchallenged_blocking_count": unchallenged_blocking_count,
        "rejected_count": rejected_count,
        "blocking_pma_ids": list(blocking_pma_ids),
        "has_blocking_pma": has_blocking_pma,
        "hold_union": list(hold_union),
        "non_reliance_notice": non_reliance_notice,
        "board_release_ready": False,
        "release_authorized": False,
        "external_certification_granted": False,
    }


def build_pma_override_register(
    entries: Sequence[PmaOverrideEntry],
    *,
    as_of_date: date,
    defaults: MrmPmaDefaults | None = None,
) -> PmaOverrideRegister:
    """Build and SHA-256 seal a ``PmaOverrideRegister`` for ``as_of_date``."""
    cfg = defaults if defaults is not None else _DEFAULT_CONFIG
    if not isinstance(cfg, MrmPmaDefaults):
        raise MrmPmaError(f"defaults must be MrmPmaDefaults, got {type(cfg).__name__}")
    try:
        clean_as_of = _check_strict_date(as_of_date, field_name="as_of_date")
    except ValueError as exc:
        raise MrmPmaError(str(exc)) from exc
    if isinstance(entries, (str, bytes, bytearray, Mapping)) or not isinstance(
        entries, Sequence
    ):
        raise MrmPmaError("entries must be a sequence of PmaOverrideEntry")
    if len(entries) > cfg.max_entries:
        raise MrmPmaError(
            f"entries count ({len(entries)}) exceeds max_entries ({cfg.max_entries})"
        )
    entries_tuple = tuple(entries)
    (
        active_count,
        expired_count,
        unchallenged_blocking_count,
        rejected_count,
        blocking_ids,
        has_blocking,
    ) = _compute_register_counts(entries_tuple, as_of_date=clean_as_of, defaults=cfg)
    unsigned = _register_unsigned_payload(
        as_of_date=clean_as_of,
        entries=entries_tuple,
        active_count=active_count,
        expired_count=expired_count,
        unchallenged_blocking_count=unchallenged_blocking_count,
        rejected_count=rejected_count,
        blocking_pma_ids=blocking_ids,
        has_blocking_pma=has_blocking,
        hold_union=HOLD_UNION,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
    )
    return PmaOverrideRegister(
        as_of_date=clean_as_of,
        entries=entries_tuple,
        active_count=active_count,
        expired_count=expired_count,
        unchallenged_blocking_count=unchallenged_blocking_count,
        rejected_count=rejected_count,
        blocking_pma_ids=blocking_ids,
        has_blocking_pma=has_blocking,
        register_sha256=_canonical_sha256(unsigned),
    )


def verify_pma_override_register(
    register: PmaOverrideRegister,
    *,
    defaults: MrmPmaDefaults | None = None,
) -> PmaOverrideRegister:
    """Fail-closed verification of counts, HOLD union, locked flags, and SHA-256 seal."""
    if not isinstance(register, PmaOverrideRegister):
        raise MrmPmaError(
            f"register must be a PmaOverrideRegister, got {type(register).__name__}"
        )
    cfg = defaults if defaults is not None else _DEFAULT_CONFIG
    if not isinstance(cfg, MrmPmaDefaults):
        raise MrmPmaError(f"defaults must be MrmPmaDefaults, got {type(cfg).__name__}")
    if type(register.entries) is not tuple:
        raise MrmPmaError("register.entries must be a tuple")
    for count_field in (
        "active_count",
        "expired_count",
        "unchallenged_blocking_count",
        "rejected_count",
    ):
        if type(getattr(register, count_field)) is not int:
            raise MrmPmaError(f"register.{count_field} must be a strict int")
    if len(register.entries) > cfg.max_entries:
        raise MrmPmaError("register entries exceed max_entries")
    if register.hold_union != HOLD_UNION:
        raise MrmPmaError("register hold_union does not match canonical HOLD_UNION")
    if register.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise MrmPmaError(
            "register non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
        )
    if any(
        (
            register.board_release_ready,
            register.release_authorized,
            register.external_certification_granted,
        )
    ):
        raise MrmPmaError("all release/authority flags must remain False")
    (
        active_count,
        expired_count,
        unchallenged_blocking_count,
        rejected_count,
        blocking_ids,
        has_blocking,
    ) = _compute_register_counts(
        register.entries, as_of_date=register.as_of_date, defaults=cfg
    )
    if (
        register.active_count != active_count
        or register.expired_count != expired_count
        or register.unchallenged_blocking_count != unchallenged_blocking_count
        or register.rejected_count != rejected_count
        or register.blocking_pma_ids != blocking_ids
        or register.has_blocking_pma is not has_blocking
    ):
        raise MrmPmaError("register counts or blocking_pma_ids mismatch")
    unsigned = _register_unsigned_payload(
        as_of_date=register.as_of_date,
        entries=register.entries,
        active_count=active_count,
        expired_count=expired_count,
        unchallenged_blocking_count=unchallenged_blocking_count,
        rejected_count=rejected_count,
        blocking_pma_ids=blocking_ids,
        has_blocking_pma=has_blocking,
        hold_union=register.hold_union,
        non_reliance_notice=register.non_reliance_notice,
    )
    expected_digest = _canonical_sha256(unsigned)
    if not hmac.compare_digest(register.register_sha256, expected_digest):
        raise MrmPmaError("register_sha256 mismatch")
    return register


def summarize_pma_register_for_readiness(
    register: PmaOverrideRegister,
) -> dict[str, Any]:
    """Return a verified read-only summary dictionary for readiness aggregation."""
    verified = verify_pma_override_register(register)
    return {
        "schema_id": verified.schema_id,
        "as_of_date": verified.as_of_date.isoformat(),
        "total_entries": len(verified.entries),
        "active_count": verified.active_count,
        "expired_count": verified.expired_count,
        "unchallenged_blocking_count": verified.unchallenged_blocking_count,
        "rejected_count": verified.rejected_count,
        "blocking_pma_ids": list(verified.blocking_pma_ids),
        "has_blocking_pma": verified.has_blocking_pma,
        "register_sha256": verified.register_sha256,
        "board_release_ready": False,
        "release_authorized": False,
        "external_certification_granted": False,
    }


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULTS_SCHEMA_ID",
    "REGISTER_SCHEMA_ID",
    "ChallengeStatus",
    "MrmPmaDefaults",
    "MrmPmaError",
    "MrmTierMapping",
    "PmaOverrideEntry",
    "PmaOverrideRegister",
    "RiskClass",
    "build_pma_override_register",
    "load_mrm_pma_defaults",
    "resolve_mrm_tier",
    "summarize_pma_register_for_readiness",
    "verify_pma_override_register",
]
