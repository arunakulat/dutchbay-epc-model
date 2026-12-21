"""Config-first lender-term help text and evidence-tier metadata for the web wizard.

Supports ``#2295`` slice 5 and ``#788`` without altering any finance calculation or
``WindFarmInputs`` constraint. Web form selections remain strictly non-authoritative
(``authenticated_lender_commitment=False``, ``auto_promoted_to_transaction=False``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CATALOG_PATH = REPO_ROOT / "config" / "serving" / "wizard_lender_fields.yaml"
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "config" / "evidence_register.yaml"
SCHEMA_ID: Literal["dutchbay.wizard_lender_metadata.v1"] = (
    "dutchbay.wizard_lender_metadata.v1"
)
TIER_FIELD_PREFIX = "evidence_tier__"
SOURCE_FIELD_PREFIX = "evidence_source__"
_FIELD_ID_RE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
_MAX_YAML_BYTES = 131_072  # arch01: technical 128 KiB YAML safety cap
_MAX_TEXT_LENGTH = 2_000
_MAX_CITATION_LENGTH = 500


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.nodes.MappingNode, deep: bool = False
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


def _read_yaml_mapping(path: Path, *, label: str) -> dict[str, Any]:
    target = Path(path)
    if target.is_symlink():
        raise ValueError(f"{label} must not be a symlink: {target}")
    if not target.is_file():
        raise ValueError(f"{label} must be an existing regular file: {target}")
    size = target.stat().st_size
    if size > _MAX_YAML_BYTES:
        raise ValueError(
            f"{label} exceeds {_MAX_YAML_BYTES} byte limit ({size} bytes): {target}"
        )
    try:
        raw_text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} is not valid UTF-8: {target}") from exc
    try:
        data = yaml.load(raw_text, Loader=_UniqueSafeLoader)  # nosec B506
    except yaml.YAMLError as exc:
        raise ValueError(f"{label} contains invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be a YAML mapping: {target}")
    return data


def _check_text(value: Any, *, field_name: str, max_length: int) -> str:
    if type(value) is not str:
        raise ValueError(f"{field_name} must be a string, got {type(value).__name__}")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be non-empty")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} exceeds {max_length} characters")
    return cleaned


def _check_locked_false(value: Any, *, field_name: str) -> Literal[False]:
    if type(value) is not bool or value is not False:
        raise ValueError(f"{field_name} must remain strictly False")
    return False


class WizardLenderFieldMeta(BaseModel):
    """Config-first help text, synthetic example, and allowed evidence tiers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field_id: str
    term_ref: str
    label: str
    help_text: str
    synthetic_example: str
    default_evidence_tier: str = "assumption"
    allowed_evidence_tiers: tuple[str, ...]

    @field_validator("field_id", mode="before")
    @classmethod
    def _validate_field_id(cls, value: Any) -> str:
        if type(value) is not str or not _FIELD_ID_RE.fullmatch(value):
            raise ValueError(
                f"field_id must match [a-z][a-z0-9_]{{0,63}}, got {value!r}"
            )
        return value

    @field_validator(
        "term_ref", "label", "help_text", "synthetic_example", mode="before"
    )
    @classmethod
    def _validate_text(cls, value: Any, info: Any) -> str:
        return _check_text(
            value, field_name=str(info.field_name), max_length=_MAX_TEXT_LENGTH
        )

    @field_validator("default_evidence_tier", mode="before")
    @classmethod
    def _validate_default_tier(cls, value: Any) -> str:
        return _check_text(value, field_name="default_evidence_tier", max_length=64)

    @field_validator("allowed_evidence_tiers", mode="before")
    @classmethod
    def _validate_allowed_tiers(cls, value: Any) -> tuple[str, ...]:
        if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
            value, (list, tuple)
        ):
            raise ValueError("allowed_evidence_tiers must be a list or tuple")
        if not value:
            raise ValueError("allowed_evidence_tiers must be non-empty")
        cleaned = tuple(
            _check_text(item, field_name="allowed_evidence_tiers[]", max_length=64)
            for item in value
        )
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("allowed_evidence_tiers must not contain duplicates")
        return cleaned

    @model_validator(mode="after")
    def _validate_invariants(self) -> WizardLenderFieldMeta:
        if self.default_evidence_tier != "assumption":
            raise ValueError(
                f"{self.field_id}: default_evidence_tier must be 'assumption', "
                f"got {self.default_evidence_tier!r}"
            )
        if self.default_evidence_tier not in self.allowed_evidence_tiers:
            raise ValueError(
                f"{self.field_id}: default_evidence_tier must be in "
                "allowed_evidence_tiers"
            )
        lowered = self.synthetic_example.lower()
        if "synthetic" not in lowered or "non-bankable" not in lowered:
            raise ValueError(
                f"{self.field_id}: synthetic_example must be labelled "
                "'synthetic' and 'non-bankable'"
            )
        return self


class WizardEvidenceTierSelection(BaseModel):
    """Non-authoritative evidence-tier declaration submitted with a wizard run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field_id: str
    evidence_tier: str
    source_citation: str | None = None
    authenticated_lender_commitment: Literal[False] = False
    auto_promoted_to_transaction: Literal[False] = False

    @field_validator("field_id", mode="before")
    @classmethod
    def _validate_field_id(cls, value: Any) -> str:
        if type(value) is not str or not _FIELD_ID_RE.fullmatch(value):
            raise ValueError(f"invalid field_id: {value!r}")
        return value

    @field_validator("evidence_tier", mode="before")
    @classmethod
    def _validate_tier(cls, value: Any) -> str:
        return _check_text(value, field_name="evidence_tier", max_length=64)

    @field_validator("source_citation", mode="before")
    @classmethod
    def _validate_citation(cls, value: Any) -> str | None:
        if value is None:
            return None
        return _check_text(
            value, field_name="source_citation", max_length=_MAX_CITATION_LENGTH
        )

    @field_validator(
        "authenticated_lender_commitment",
        "auto_promoted_to_transaction",
        mode="before",
    )
    @classmethod
    def _validate_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        return _check_locked_false(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _validate_citation_rule(self) -> WizardEvidenceTierSelection:
        if self.evidence_tier != "assumption" and not self.source_citation:
            raise ValueError(
                f"{self.field_id}: evidence_tier={self.evidence_tier!r} requires a "
                f"non-empty {SOURCE_FIELD_PREFIX}{self.field_id} citation"
            )
        return self


class WizardLenderMetadataCatalog(BaseModel):
    """Validated catalog of wizard lender-term help entries and taxonomy tiers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.wizard_lender_metadata.v1"] = SCHEMA_ID
    non_reliance_notice: str
    fields: tuple[WizardLenderFieldMeta, ...]
    taxonomy_tiers: tuple[str, ...]
    authenticated_lender_commitment: Literal[False] = False
    auto_promoted_to_transaction: Literal[False] = False

    @field_validator("non_reliance_notice", mode="before")
    @classmethod
    def _validate_notice(cls, value: Any) -> str:
        return _check_text(
            value, field_name="non_reliance_notice", max_length=_MAX_TEXT_LENGTH
        )

    @field_validator(
        "authenticated_lender_commitment",
        "auto_promoted_to_transaction",
        mode="before",
    )
    @classmethod
    def _validate_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        return _check_locked_false(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _validate_catalog(self) -> WizardLenderMetadataCatalog:
        if not self.fields:
            raise ValueError("wizard lender metadata catalog must define fields")
        if not self.taxonomy_tiers:
            raise ValueError("evidence_register taxonomy_tiers must be non-empty")
        seen: set[str] = set()
        taxonomy = set(self.taxonomy_tiers)
        for field in self.fields:
            if field.field_id in seen:
                raise ValueError(f"duplicate wizard field_id: {field.field_id!r}")
            seen.add(field.field_id)
            unknown = sorted(set(field.allowed_evidence_tiers) - taxonomy)
            if unknown:
                raise ValueError(
                    f"{field.field_id}: allowed_evidence_tiers contains values "
                    f"absent from config/evidence_register.yaml: {unknown}"
                )
        return self

    def field_map(self) -> dict[str, WizardLenderFieldMeta]:
        """Return fields keyed by ``field_id`` in catalog order."""
        return {field.field_id: field for field in self.fields}


def load_evidence_register_tiers(
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
) -> tuple[str, ...]:
    """Load canonical ``evidence_tiers`` from ``config/evidence_register.yaml``."""
    raw = _read_yaml_mapping(taxonomy_path, label="evidence_register taxonomy")
    tiers = raw.get("evidence_tiers")
    if not isinstance(tiers, list) or not tiers:
        raise ValueError("evidence_register.yaml must declare non-empty evidence_tiers")
    cleaned = tuple(
        _check_text(item, field_name="evidence_tiers[]", max_length=64)
        for item in tiers
    )
    if len(cleaned) != len(set(cleaned)):
        raise ValueError("evidence_register.yaml contains duplicate evidence_tiers")
    return cleaned


def load_wizard_lender_metadata(
    catalog_path: Path = DEFAULT_CATALOG_PATH,
    *,
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
) -> WizardLenderMetadataCatalog:
    """Load and cross-validate the wizard lender-term metadata YAML catalog."""
    taxonomy_tiers = load_evidence_register_tiers(taxonomy_path)
    raw = _read_yaml_mapping(catalog_path, label="wizard lender metadata catalog")
    payload = dict(raw)
    payload["taxonomy_tiers"] = list(taxonomy_tiers)
    return WizardLenderMetadataCatalog.model_validate(payload)


def split_wizard_evidence_form(
    form: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Split optional ``evidence_tier__*`` / ``evidence_source__*`` form fields."""
    model_fields: dict[str, str] = {}
    evidence_fields: dict[str, str] = {}
    for key, value in form.items():
        if key.startswith(TIER_FIELD_PREFIX) or key.startswith(SOURCE_FIELD_PREFIX):
            evidence_fields[key] = value
        else:
            model_fields[key] = value
    return model_fields, evidence_fields


def parse_wizard_evidence_tiers(
    form_pairs: Mapping[str, str],
    catalog: WizardLenderMetadataCatalog,
) -> dict[str, WizardEvidenceTierSelection]:
    """Parse and validate optional wizard evidence-tier declarations.

    Omitted fields default cleanly to ``evidence_tier="assumption"``. Unknown field
    IDs, invalid tier names, and non-``"assumption"`` selections lacking a non-empty
    source citation raise :class:`ValueError`.
    """
    if not isinstance(form_pairs, Mapping):
        raise ValueError("form_pairs must be a mapping")
    if not isinstance(catalog, WizardLenderMetadataCatalog):
        raise ValueError("catalog must be a WizardLenderMetadataCatalog")

    fields_by_id = catalog.field_map()
    submitted_tiers: dict[str, str] = {}
    submitted_sources: dict[str, str] = {}

    for raw_key, raw_value in form_pairs.items():
        if raw_key.startswith(TIER_FIELD_PREFIX):
            field_id = raw_key[len(TIER_FIELD_PREFIX) :]
            if field_id not in fields_by_id:
                raise ValueError(f"Unknown evidence tier field: {raw_key}")
            submitted_tiers[field_id] = raw_value
        elif raw_key.startswith(SOURCE_FIELD_PREFIX):
            field_id = raw_key[len(SOURCE_FIELD_PREFIX) :]
            if field_id not in fields_by_id:
                raise ValueError(f"Unknown evidence source field: {raw_key}")
            submitted_sources[field_id] = raw_value

    selections: dict[str, WizardEvidenceTierSelection] = {}
    for field in catalog.fields:
        tier_raw = submitted_tiers.get(field.field_id)
        if tier_raw is None or tier_raw == "":
            tier = field.default_evidence_tier
        else:
            tier = _check_text(
                tier_raw,
                field_name=f"{TIER_FIELD_PREFIX}{field.field_id}",
                max_length=64,
            )
        if tier not in field.allowed_evidence_tiers:
            raise ValueError(
                f"{TIER_FIELD_PREFIX}{field.field_id}: invalid evidence tier {tier!r}; "
                f"allowed: {', '.join(field.allowed_evidence_tiers)}"
            )
        source_raw = submitted_sources.get(field.field_id)
        source: str | None = None
        if source_raw is not None and source_raw != "":
            source = _check_text(
                source_raw,
                field_name=f"{SOURCE_FIELD_PREFIX}{field.field_id}",
                max_length=_MAX_CITATION_LENGTH,
            )
        selections[field.field_id] = WizardEvidenceTierSelection(
            field_id=field.field_id,
            evidence_tier=tier,
            source_citation=source,
        )
    return selections


__all__ = [
    "DEFAULT_CATALOG_PATH",
    "DEFAULT_TAXONOMY_PATH",
    "SCHEMA_ID",
    "SOURCE_FIELD_PREFIX",
    "TIER_FIELD_PREFIX",
    "WizardEvidenceTierSelection",
    "WizardLenderFieldMeta",
    "WizardLenderMetadataCatalog",
    "load_evidence_register_tiers",
    "load_wizard_lender_metadata",
    "parse_wizard_evidence_tiers",
    "split_wizard_evidence_form",
]
