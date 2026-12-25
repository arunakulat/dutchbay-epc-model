"""Two-tier scenario governance profile loader per SR 26-2 / SS1/23 (#2662).

Separates project-specific programme holds from generic global platform
scenario screening gates without altering ``analytics.run_identity`` or
``config/qualification/external_bankability_gates.yaml``.

The default profile ID is read strictly from
``config/qualification/governance_default.yaml`` (config-first, zero site
literals in model code). A scenario that omits ``governance_profile`` gets the profile
that claims its ``project.name``, else the one for other projects. Both pointers of that file
must keep every active hold (#2698 item 1).
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POINTER_PATH = (
    REPO_ROOT / "config" / "qualification" / "governance_default.yaml"
)
DEFAULT_PROFILES_DIR = REPO_ROOT / "config" / "qualification" / "project_gates"
PROFILE_SCHEMA_ID: Literal["dutchbay.governance_profile.v1"] = (
    "dutchbay.governance_profile.v1"
)
DEFAULT_POINTER_SCHEMA_ID: Literal["dutchbay.governance_default_profile.v1"] = (
    "dutchbay.governance_default_profile.v1"
)

_MAX_YAML_BYTES = 65_536  # arch01: technical 64 KiB YAML bootstrap safety cap
_PROFILE_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9_]{0,63}\Z")

GovernanceScope = Literal["project_specific", "global_platform_scenario"]
EvidenceTierDefault = Literal[
    "screening",
    "pre_feasibility",
    "feasibility",
    "lender_grade_pending_lta",
]


class GovernanceProfileError(ValueError):
    """Raised when governance profiles or scenario profile selectors fail validation."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader rejecting duplicate and unhashable mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"duplicate key: {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = loader.construct_object(value_node, deep=deep)
        except TypeError as exc:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"unhashable mapping key: {key!r}",
                key_node.start_mark,
            ) from exc
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _read_yaml_mapping(path: Path, *, label: str) -> dict[str, Any]:
    if not isinstance(path, Path):
        raise GovernanceProfileError(f"{label} path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise GovernanceProfileError(
                f"{label} must be a regular non-symlink file: {path}"
            )
        if info.st_size > _MAX_YAML_BYTES:
            raise GovernanceProfileError(
                f"{label} exceeds {_MAX_YAML_BYTES} byte limit ({info.st_size}): {path}"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = None
            raw_bytes = handle.read(_MAX_YAML_BYTES + 1)
    except OSError as exc:
        raise GovernanceProfileError(
            f"cannot read regular non-symlink {label}: {path}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw_bytes) > _MAX_YAML_BYTES:
        raise GovernanceProfileError(
            f"{label} exceeds {_MAX_YAML_BYTES} byte limit: {path}"
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GovernanceProfileError(f"{label} is not valid UTF-8: {path}") from exc
    try:
        parsed = yaml.load(text, Loader=_UniqueSafeLoader)  # nosec B506
    except (yaml.YAMLError, TypeError) as exc:
        raise GovernanceProfileError(f"{label} contains invalid YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise GovernanceProfileError(f"{label} YAML root must be a mapping: {path}")
    return parsed


def _check_profile_id_str(value: Any, *, field_name: str) -> str:
    if type(value) is not str or not _PROFILE_ID_RE.fullmatch(value):
        raise ValueError(
            f"{field_name} must match [a-z0-9][a-z0-9_]{{0,63}}, got {value!r}"
        )
    return value


def _check_non_blank_unique_tuple(value: Any, *, field_name: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
        value, (list, tuple)
    ):
        raise ValueError(f"{field_name} must be a list or tuple of strings")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if type(item) is not str or not item.strip():
            raise ValueError(
                f"{field_name} entries must be non-empty strings; got {item!r}"
            )
        token = item.strip()
        if token in seen:
            raise ValueError(f"{field_name} contains duplicate entry: {token!r}")
        seen.add(token)
        cleaned.append(token)
    if not cleaned:
        raise ValueError(f"{field_name} must be non-empty")
    return tuple(cleaned)


def _load_default_profile_id(
    pointer_path: Path = DEFAULT_POINTER_PATH, *, field: str = "default_profile_id"
) -> str:
    raw = _read_yaml_mapping(pointer_path, label="governance default pointer")
    if raw.get("schema_id") != DEFAULT_POINTER_SCHEMA_ID:
        raise GovernanceProfileError(
            f"unsupported governance default schema_id: {raw.get('schema_id')!r}"
        )
    try:
        return _check_profile_id_str(raw.get(field), field_name=field)
    except ValueError as exc:
        raise GovernanceProfileError(str(exc)) from exc


DEFAULT_GOVERNANCE_PROFILE_ID: str = _load_default_profile_id()
OTHER_PROJECTS_PROFILE_ID: str = _load_default_profile_id(
    field="other_projects_profile_id"
)


def _validate_gates_manifest_path(
    raw_path: str, *, repo_root: Path = REPO_ROOT
) -> Path:
    if type(raw_path) is not str or not raw_path.strip():
        raise GovernanceProfileError("gates_manifest_path must be a non-empty string")
    rel = Path(raw_path)
    if rel.is_absolute() or ".." in rel.parts or raw_path.startswith("/"):
        raise GovernanceProfileError(
            f"gates_manifest_path must be a relative path without '..': {raw_path!r}"
        )
    root_resolved = repo_root.resolve(strict=True)
    current = root_resolved
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise GovernanceProfileError(
                f"gates_manifest_path must not traverse symlinks: {raw_path!r}"
            )
    resolved = current.resolve(strict=False)
    if not resolved.is_relative_to(root_resolved):
        raise GovernanceProfileError(
            f"gates_manifest_path escapes repository root: {raw_path!r}"
        )
    if not resolved.is_file():
        raise GovernanceProfileError(
            f"gates_manifest_path does not point to an existing regular file: {raw_path!r}"
        )
    return resolved


class ScenarioGovernanceProfile(BaseModel):
    """Validated immutable governance profile binding holds, notice, and gate manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.governance_profile.v1"] = PROFILE_SCHEMA_ID
    profile_id: str
    scope: GovernanceScope
    project_name_prefixes: tuple[str, ...] | None = None
    evidence_tier_default: EvidenceTierDefault
    hold_union: tuple[str, ...]
    non_reliance_notice: str
    gates_manifest_path: str
    mandatory_hold_gates: tuple[str, ...]
    platform_gate_ids: tuple[str, ...]
    site_specific_gate_ids: tuple[str, ...]
    report_go: Literal[False] = False
    board_release_ready: Literal[False] = False
    release_authorized: Literal[False] = False
    external_certification_granted: Literal[False] = False
    bankable: Literal[False] = False

    @field_validator("profile_id", mode="before")
    @classmethod
    def _validate_profile_id(cls, value: Any) -> str:
        return _check_profile_id_str(value, field_name="profile_id")

    @field_validator(
        "hold_union",
        "mandatory_hold_gates",
        "platform_gate_ids",
        "site_specific_gate_ids",
        mode="before",
    )
    @classmethod
    def _validate_token_tuples(cls, value: Any, info: Any) -> tuple[str, ...]:
        return _check_non_blank_unique_tuple(value, field_name=str(info.field_name))

    @field_validator("project_name_prefixes", mode="before")
    @classmethod
    def _validate_prefixes(cls, value: Any) -> tuple[str, ...] | None:
        if value is None:
            return None
        return _check_non_blank_unique_tuple(value, field_name="project_name_prefixes")

    @field_validator("non_reliance_notice", mode="before")
    @classmethod
    def _validate_notice_text(cls, value: Any) -> str:
        if type(value) is not str or not value.strip():
            raise ValueError("non_reliance_notice must be a non-empty string")
        return value.strip()

    @field_validator("gates_manifest_path", mode="before")
    @classmethod
    def _validate_manifest_rel(cls, value: Any) -> str:
        if type(value) is not str or not value.strip():
            raise ValueError("gates_manifest_path must be a non-empty string")
        if (
            value.startswith("/")
            or Path(value).is_absolute()
            or ".." in Path(value).parts
        ):
            raise ValueError(
                f"gates_manifest_path must be relative without '..': {value!r}"
            )
        return value

    @field_validator(
        "report_go",
        "board_release_ready",
        "release_authorized",
        "external_certification_granted",
        "bankable",
        mode="before",
    )
    @classmethod
    def _validate_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        if type(value) is not bool or value is not False:
            raise ValueError(f"{info.field_name} must remain strictly False")
        return False

    @model_validator(mode="after")
    def _validate_profile_invariants(self) -> ScenarioGovernanceProfile:
        check_no_hold_withdrawal(
            self.non_reliance_notice, f"governance_profile[{self.profile_id}]"
        )
        missing_in_notice = [
            tok for tok in self.hold_union if tok not in self.non_reliance_notice
        ]
        if missing_in_notice:
            raise ValueError(
                f"{self.profile_id}: non_reliance_notice missing hold_union token(s): "
                f"{', '.join(missing_in_notice)}"
            )
        if "report_go=False" not in self.mandatory_hold_gates:
            raise ValueError(
                f"{self.profile_id}: mandatory_hold_gates must include 'report_go=False'"
            )
        overlap = sorted(set(self.platform_gate_ids) & set(self.site_specific_gate_ids))
        if overlap:
            raise ValueError(
                f"{self.profile_id}: platform_gate_ids and site_specific_gate_ids "
                f"must be disjoint; overlap: {overlap}"
            )
        if self.profile_id in (
            DEFAULT_GOVERNANCE_PROFILE_ID,
            OTHER_PROJECTS_PROFILE_ID,
        ):
            missing_canon = [tok for tok in HOLD_UNION if tok not in self.hold_union]
            if missing_canon:
                raise ValueError(
                    f"{self.profile_id}: default profile missing canonical "
                    f"HOLD_UNION token(s): {', '.join(missing_canon)}"
                )
            if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
                raise ValueError(
                    f"{self.profile_id}: non_reliance_notice must match canonical "
                    "F5_NON_RELIANCE_NOTICE"
                )
        return self


def _validate_profiles_dir(profiles_dir: Path) -> Path:
    if not isinstance(profiles_dir, Path):
        raise GovernanceProfileError("profiles_dir must be a Path")
    if profiles_dir.is_symlink() or not profiles_dir.is_dir():
        raise GovernanceProfileError(
            f"profiles_dir must be a regular non-symlink directory: {profiles_dir}"
        )
    return profiles_dir


def list_available_governance_profiles(
    profiles_dir: Path = DEFAULT_PROFILES_DIR,
) -> tuple[str, ...]:
    """Return sorted IDs of valid governance profile YAML files in ``profiles_dir``."""
    base_dir = _validate_profiles_dir(profiles_dir)
    profile_ids: list[str] = []
    for candidate in sorted(base_dir.glob("*.yaml")):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        raw = _read_yaml_mapping(candidate, label=f"governance YAML {candidate.name}")
        if raw.get("schema_id") == PROFILE_SCHEMA_ID:
            profile_ids.append(candidate.stem)
    return tuple(profile_ids)


def load_governance_profile(
    profile_id: str | None = None,
    *,
    profiles_dir: Path = DEFAULT_PROFILES_DIR,
) -> ScenarioGovernanceProfile:
    """Load and validate a governance profile; ``None`` fails closed to default."""
    selected = DEFAULT_GOVERNANCE_PROFILE_ID if profile_id is None else profile_id
    try:
        clean_id = _check_profile_id_str(selected, field_name="profile_id")
    except ValueError as exc:
        raise GovernanceProfileError(str(exc)) from exc
    base_dir = _validate_profiles_dir(profiles_dir)
    target = base_dir / f"{clean_id}.yaml"
    if not target.exists() and not target.is_symlink():
        raise GovernanceProfileError(
            f"unknown governance profile {clean_id!r} in {base_dir}"
        )
    raw = _read_yaml_mapping(target, label=f"governance profile {clean_id!r}")
    try:
        profile = ScenarioGovernanceProfile.model_validate(raw)
    except (ValidationError, ValueError) as exc:
        raise GovernanceProfileError(
            f"invalid governance profile {clean_id!r}: {exc}"
        ) from exc
    if profile.profile_id != clean_id:
        raise GovernanceProfileError(
            f"governance profile filename stem {clean_id!r} does not match "
            f"profile_id {profile.profile_id!r}"
        )
    _validate_gates_manifest_path(profile.gates_manifest_path)
    return profile


def _claimed_profile_id(scenario: Mapping[str, Any], profiles_dir: Path) -> str | None:
    """The profile whose project the scenario's ``project.name`` states, if any."""
    project = scenario.get("project")
    name = project.get("name") if isinstance(project, Mapping) else None
    if not isinstance(name, str):
        return None
    stated = name.strip().casefold()
    claims = [
        profile_id
        for profile_id in list_available_governance_profiles(profiles_dir)
        for prefix in load_governance_profile(
            profile_id, profiles_dir=profiles_dir
        ).project_name_prefixes
        or ()
        if stated.startswith(prefix.casefold())
    ]
    if len(set(claims)) > 1:
        raise GovernanceProfileError(
            f"project.name {name!r} is claimed by more than one governance profile: "
            f"{', '.join(sorted(set(claims)))}"
        )
    return claims[0] if claims else None


def resolve_scenario_governance_profile(
    scenario: Mapping[str, Any] | None = None,
    *,
    profiles_dir: Path = DEFAULT_PROFILES_DIR,
) -> ScenarioGovernanceProfile:
    """Resolve the governance profile of a scenario.

    The scenario's own ``governance_profile`` comes first, then the profile that claims its
    ``project.name``, then the one for other projects. No scenario at all gives the default.
    """
    if scenario is None:
        return load_governance_profile(None, profiles_dir=profiles_dir)
    if not isinstance(scenario, Mapping):
        raise GovernanceProfileError(
            f"scenario must be a mapping or None; got {type(scenario).__name__}"
        )
    raw_id = scenario.get("governance_profile")
    if raw_id is None:
        raw_id = (
            _claimed_profile_id(scenario, profiles_dir) or OTHER_PROJECTS_PROFILE_ID
        )
    if type(raw_id) is not str:
        raise GovernanceProfileError(
            f"scenario.governance_profile must be a string or null; got {raw_id!r}"
        )
    return load_governance_profile(raw_id, profiles_dir=profiles_dir)


__all__ = [
    "DEFAULT_GOVERNANCE_PROFILE_ID",
    "DEFAULT_POINTER_PATH",
    "DEFAULT_POINTER_SCHEMA_ID",
    "DEFAULT_PROFILES_DIR",
    "PROFILE_SCHEMA_ID",
    "EvidenceTierDefault",
    "GovernanceProfileError",
    "GovernanceScope",
    "OTHER_PROJECTS_PROFILE_ID",
    "ScenarioGovernanceProfile",
    "list_available_governance_profiles",
    "load_governance_profile",
    "resolve_scenario_governance_profile",
]
