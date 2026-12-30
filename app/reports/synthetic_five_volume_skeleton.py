"""Clean-room 5-volume synthetic feasibility study skeleton emitter (V7-INT-SYN).

Loads and validates a jurisdiction-agnostic, config-first five-volume feasibility
study binder fixture stamped ``LABELLED_SYNTHETIC_FIXTURE`` and ``LABELLED_SYNTHETIC_DRAFT``,
and emits a deterministic manifest plus escaped Markdown and HTML binder drafts.
Preserves active ``HOLD_UNION`` non-reliance invariants (``bankable=False``,
``release_authorized=False``, ``ready_for_lender_release=False``) with zero external
solver or report-rendering dependencies.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import math
import os
import re
import secrets
import stat
import sys
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH = (
    _REPO_ROOT / "conf" / "synthetic_five_volume_skeleton.yaml"
)
SYNTHETIC_FIVE_VOLUME_SCHEMA = "dutchbay.synthetic_five_volume_skeleton.v1"
LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION: Literal["LABELLED_SYNTHETIC_FIXTURE"] = (
    "LABELLED_SYNTHETIC_FIXTURE"
)
LABELLED_SYNTHETIC_DRAFT_TIER: Literal["LABELLED_SYNTHETIC_DRAFT"] = (
    "LABELLED_SYNTHETIC_DRAFT"
)
SYNTHETIC_DRAFT_STAMP_BANNER = (
    "LABELLED_SYNTHETIC_DRAFT — NOT BANKABLE — RELEASE NOT AUTHORIZED"
)

# Structural & parser safety bounds (annotated for ARCH-01).
_MAX_FIXTURE_FILE_BYTES: int = (
    10_485_760  # arch01: 10 MiB YAML fixture parser safety ceiling
)
_REQUIRED_VOLUME_COUNT: int = (
    5  # arch01: canonical five-volume institutional feasibility binder count
)
_MAX_VOLUMES: int = 10  # arch01: upper volume cardinality DoS guard
_MAX_SECTIONS_PER_VOLUME: int = 50  # arch01: per-volume section cardinality DoS guard
_MAX_TAGS_PER_SECTION: int = 32  # arch01: per-section evidence tag cardinality bound
_SHA256_HEX_LEN: int = 64  # arch01: SHA-256 hex digest character width
_READ_CHUNK_BYTES: int = 65_536  # arch01: POSIX single-fd os.read buffer chunk size
_ASCII_MIN_PRINTABLE: int = 0x20  # arch01: ASCII printable floor (space 0x20)
_ASCII_DEL_CODEPOINT: int = 0x7F  # arch01: ASCII DEL control codepoint
_C1_CONTROL_MAX: int = 0x9F  # arch01: Unicode C1 control block upper bound
_ATOMIC_TMP_TOKEN_BYTES: int = 8  # arch01: 64-bit random suffix for atomic temp file
_ATOMIC_FILE_MODE: int = 0o644  # arch01: standard POSIX rw-r--r-- file mode

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]{1,79}$")
_ROMAN_NUMERALS: dict[int, str] = {
    1: "I",
    2: "II",
    3: "III",
    4: "IV",
    5: "V",
    6: "VI",
    7: "VII",
    8: "VIII",
    9: "IX",
    10: "X",
}

_PROHIBITED_UPSTREAM_TOKENS: tuple[str, ...] = ("solargis", "grdc")

SectionEvidenceStatus = Literal["synthetic_placeholder", "evidence_gap"]
DataClassificationKind = Literal["LABELLED_SYNTHETIC_FIXTURE", "UNCLASSIFIED"]


class _NoAliasUniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects anchors, aliases, and duplicate mapping keys."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise ValueError(
                "YAML aliases are prohibited in synthetic five-volume fixtures"
            )
        peek_fn: Any = self.peek_event
        event = peek_fn()
        if getattr(event, "anchor", None) is not None:
            raise ValueError(
                "YAML anchors are prohibited in synthetic five-volume fixtures"
            )
        return super().compose_node(parent, index)


def _construct_unique_yaml_mapping(
    loader: _NoAliasUniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise ValueError("YAML mapping keys must be strings")
        if key in mapping:
            raise ValueError(
                f"Duplicate YAML key in synthetic five-volume fixture: {key!r}"
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_NoAliasUniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_yaml_mapping,
)


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string, got {type(value).__name__}")
    stripped = value.strip(" ")
    if not stripped.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return stripped


def _require_single_line_heading(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string, got {type(value).__name__}")
    for ch in value:
        code = ord(ch)
        if (
            ch in ("\r", "\n")
            or code < _ASCII_MIN_PRINTABLE
            or (_ASCII_DEL_CODEPOINT <= code <= _C1_CONTROL_MAX)
        ):
            raise ValueError(
                f"{field_name} must be a single-line string without CR/LF or control characters"
            )
    stripped = value.strip(" ")
    if not stripped:
        raise ValueError(f"{field_name} must be a non-empty string")
    return _enforce_clean_text_hygiene(stripped, field_name)


def _require_identifier(value: Any, field_name: str) -> str:
    cleaned = _require_non_empty_str(value, field_name)
    if not _IDENTIFIER_RE.fullmatch(cleaned):
        raise ValueError(
            f"{field_name} must match {_IDENTIFIER_RE.pattern!r}, got {cleaned!r}"
        )
    return cleaned


def _require_strict_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(
            f"{field_name} must be a strict boolean, got {type(value).__name__}"
        )
    return value


def _require_strict_int(
    value: Any,
    field_name: str,
    *,
    minimum: Optional[int] = None,
    maximum: Optional[int] = None,
) -> int:
    if (
        isinstance(value, bool)
        or type(value).__name__ == "bool_"
        or not isinstance(value, int)
    ):
        raise ValueError(
            f"{field_name} must be a strict integer, got {type(value).__name__}"
        )
    if minimum is not None and value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{field_name} must be <= {maximum}, got {value}")
    return int(value)


def _require_finite_float(
    value: Any,
    field_name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> float:
    if (
        isinstance(value, bool)
        or type(value).__name__ == "bool_"
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise ValueError(f"{field_name} must be a finite real number, got {value!r}")
    val = float(value)
    if strictly_positive and val <= 0.0:
        raise ValueError(f"{field_name} must be > 0, got {val!r}")
    if non_negative and val < 0.0:
        raise ValueError(f"{field_name} must be >= 0, got {val!r}")
    return val


def _require_sha256_hex(value: Any, field_name: str) -> str:
    cleaned = _require_non_empty_str(value, field_name)
    if len(cleaned) != _SHA256_HEX_LEN or not _SHA256_HEX_RE.fullmatch(cleaned):
        raise ValueError(f"{field_name} must be 64 lowercase hexadecimal chars")
    return cleaned


def _enforce_clean_text_hygiene(value: str, field_name: str) -> str:
    check_no_hold_withdrawal(
        value, f"app.reports.synthetic_five_volume_skeleton.{field_name}"
    )
    lowered = value.casefold()
    for banned in _PROHIBITED_UPSTREAM_TOKENS:
        if banned in lowered:
            raise ValueError(
                f"{field_name} contains prohibited non-sovereign upstream token {banned!r}"
            )
    return value


def _compute_canonical_manifest_sha256(
    *,
    fixture_id: str,
    fixture_sha256: str,
    binder_title: str,
    facility_label: str,
    nameplate_ac_mw: float,
    volumes_count: int,
    total_sections_count: int,
    synthetic_placeholders_count: int,
    evidence_gaps_count: int,
    volume_ledger: Sequence[Mapping[str, Any]],
    markdown_sha256: str,
    html_sha256: str,
    data_classification: str,
    document_tier: str,
    stamp_banner: str,
    ready_for_lender_release: bool,
    bankable: bool,
    release_authorized: bool,
    hold_union: Sequence[str],
    non_reliance_notice: str,
) -> str:
    canonical_digest_payload = {
        "fixture_id": fixture_id,
        "fixture_sha256": fixture_sha256,
        "binder_title": binder_title,
        "facility_label": facility_label,
        "nameplate_ac_mw": nameplate_ac_mw,
        "volumes_count": volumes_count,
        "total_sections_count": total_sections_count,
        "synthetic_placeholders_count": synthetic_placeholders_count,
        "evidence_gaps_count": evidence_gaps_count,
        "volume_ledger": [dict(entry) for entry in volume_ledger],
        "markdown_sha256": markdown_sha256,
        "html_sha256": html_sha256,
        "data_classification": data_classification,
        "document_tier": document_tier,
        "stamp_banner": stamp_banner,
        "ready_for_lender_release": ready_for_lender_release,
        "bankable": bankable,
        "release_authorized": release_authorized,
        "hold_union": list(hold_union),
        "non_reliance_notice": non_reliance_notice,
    }
    return hashlib.sha256(
        json.dumps(
            canonical_digest_payload,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


class SyntheticFacilityProfile(BaseModel):
    """Generic synthetic facility profile carried in the binder cover metadata."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    facility_label: str
    nameplate_ac_mw: float
    interconnection_voltage_kv: float
    collector_voltage_kv: float
    indicative_evaluation_horizon_years: int

    @field_validator("facility_label", mode="before")
    @classmethod
    def _validate_label(cls, value: Any) -> str:
        return _require_single_line_heading(value, "facility_label")

    @field_validator(
        "nameplate_ac_mw",
        "interconnection_voltage_kv",
        "collector_voltage_kv",
        mode="before",
    )
    @classmethod
    def _validate_positive_floats(cls, value: Any, info: Any) -> float:
        return _require_finite_float(
            value, str(info.field_name), strictly_positive=True
        )

    @field_validator("indicative_evaluation_horizon_years", mode="before")
    @classmethod
    def _validate_horizon(cls, value: Any) -> int:
        return _require_strict_int(
            value, "indicative_evaluation_horizon_years", minimum=1
        )


class SyntheticVolumeSectionSpec(BaseModel):
    """Structured chapter/section entry within one volume of the synthetic 5-volume skeleton."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    section_id: str
    title: str
    evidence_status: SectionEvidenceStatus
    required_evidence_tags: tuple[str, ...]
    placeholder_metric_label: str
    placeholder_metric_value: float
    placeholder_metric_unit: str
    summary_note: str

    @field_validator("section_id", mode="before")
    @classmethod
    def _validate_section_id(cls, value: Any) -> str:
        cleaned = _require_identifier(value, "section_id")
        return _enforce_clean_text_hygiene(cleaned, "section_id")

    @field_validator(
        "title",
        "placeholder_metric_label",
        "placeholder_metric_unit",
        mode="before",
    )
    @classmethod
    def _validate_single_line_headings(cls, value: Any, info: Any) -> str:
        return _require_single_line_heading(value, str(info.field_name))

    @field_validator("summary_note", mode="before")
    @classmethod
    def _validate_summary_note(cls, value: Any) -> str:
        cleaned = _require_non_empty_str(value, "summary_note")
        return _enforce_clean_text_hygiene(cleaned, "summary_note")

    @field_validator("placeholder_metric_value", mode="before")
    @classmethod
    def _validate_metric_val(cls, value: Any) -> float:
        return _require_finite_float(
            value, "placeholder_metric_value", non_negative=True
        )

    @field_validator("required_evidence_tags", mode="before")
    @classmethod
    def _validate_tags(cls, value: Any) -> tuple[str, ...]:
        if (
            not isinstance(value, Sequence)
            or isinstance(value, (str, bytes))
            or not value
        ):
            raise ValueError(
                "required_evidence_tags must be a non-empty sequence of tag identifiers"
            )
        if len(value) > _MAX_TAGS_PER_SECTION:
            raise ValueError(
                f"required_evidence_tags count ({len(value)}) exceeds maximum ({_MAX_TAGS_PER_SECTION})"
            )
        cleaned_tags: list[str] = []
        seen: set[str] = set()
        for raw_tag in value:
            tag = _require_identifier(raw_tag, "required_evidence_tags[]")
            _enforce_clean_text_hygiene(tag, "required_evidence_tags[]")
            if tag in seen:
                raise ValueError(f"Duplicate evidence tag {tag!r} in section")
            seen.add(tag)
            cleaned_tags.append(tag)
        return tuple(cleaned_tags)


class SyntheticVolumeSpec(BaseModel):
    """Single volume specification within the five-volume synthetic feasibility skeleton."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    volume_id: str
    volume_number: int
    roman_numeral: str
    title: str
    scope_summary: str
    sections: tuple[SyntheticVolumeSectionSpec, ...]

    @field_validator("volume_id", mode="before")
    @classmethod
    def _validate_volume_id(cls, value: Any) -> str:
        cleaned = _require_identifier(value, "volume_id")
        return _enforce_clean_text_hygiene(cleaned, "volume_id")

    @field_validator("volume_number", mode="before")
    @classmethod
    def _validate_volume_num(cls, value: Any) -> int:
        return _require_strict_int(
            value, "volume_number", minimum=1, maximum=_MAX_VOLUMES
        )

    @field_validator("roman_numeral", "title", mode="before")
    @classmethod
    def _validate_single_line(cls, value: Any, info: Any) -> str:
        return _require_single_line_heading(value, str(info.field_name))

    @field_validator("scope_summary", mode="before")
    @classmethod
    def _validate_scope_summary(cls, value: Any) -> str:
        cleaned = _require_non_empty_str(value, "scope_summary")
        return _enforce_clean_text_hygiene(cleaned, "scope_summary")

    @field_validator("sections", mode="before")
    @classmethod
    def _validate_sections_seq(
        cls, value: Any
    ) -> tuple[SyntheticVolumeSectionSpec, ...]:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise ValueError("sections must be a sequence of section mappings")
        if not value:
            raise ValueError("Volume must declare at least one section")
        if len(value) > _MAX_SECTIONS_PER_VOLUME:
            raise ValueError(
                f"Volume section count ({len(value)}) exceeds maximum ({_MAX_SECTIONS_PER_VOLUME})"
            )
        return tuple(
            (
                item
                if isinstance(item, SyntheticVolumeSectionSpec)
                else SyntheticVolumeSectionSpec.model_validate(item)
            )
            for item in value
        )

    @model_validator(mode="after")
    def _validate_sections_and_numeral(self) -> SyntheticVolumeSpec:
        expected_roman = _ROMAN_NUMERALS.get(self.volume_number)
        if self.roman_numeral != expected_roman:
            raise ValueError(
                f"volume_number {self.volume_number} requires roman_numeral {expected_roman!r}, "
                f"got {self.roman_numeral!r}"
            )
        seen_sids: set[str] = set()
        for sec in self.sections:
            if sec.section_id in seen_sids:
                raise ValueError(
                    f"Duplicate section_id {sec.section_id!r} in volume {self.volume_id!r}"
                )
            seen_sids.add(sec.section_id)
        return self


class SyntheticFiveVolumeFixture(BaseModel):
    """Validated config-first synthetic 5-volume feasibility binder fixture."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    schema_id: str
    fixture_id: str
    fixture_sha256: str
    data_classification: DataClassificationKind
    synthetic_fixture: bool
    document_tier: Literal["LABELLED_SYNTHETIC_DRAFT"]
    bankable: Literal[False]
    release_authorized: Literal[False]
    binder_title: str
    description: str
    facility_profile: SyntheticFacilityProfile
    volumes: tuple[SyntheticVolumeSpec, ...]

    @field_validator("schema_id", mode="before")
    @classmethod
    def _validate_schema(cls, value: Any) -> str:
        return _require_non_empty_str(value, "schema_id")

    @field_validator("fixture_id", mode="before")
    @classmethod
    def _validate_fixture_id(cls, value: Any) -> str:
        cleaned = _require_identifier(value, "fixture_id")
        return _enforce_clean_text_hygiene(cleaned, "fixture_id")

    @field_validator("fixture_sha256", mode="before")
    @classmethod
    def _validate_sha(cls, value: Any) -> str:
        return _require_sha256_hex(value, "fixture_sha256")

    @field_validator("binder_title", mode="before")
    @classmethod
    def _validate_binder_title(cls, value: Any) -> str:
        return _require_single_line_heading(value, "binder_title")

    @field_validator("description", mode="before")
    @classmethod
    def _validate_description(cls, value: Any) -> str:
        cleaned = _require_non_empty_str(value, "description")
        return _enforce_clean_text_hygiene(cleaned, "description")

    @field_validator(
        "synthetic_fixture", "bankable", "release_authorized", mode="before"
    )
    @classmethod
    def _validate_bools(cls, value: Any, info: Any) -> bool:
        return _require_strict_bool(value, str(info.field_name))

    @field_validator("facility_profile", mode="before")
    @classmethod
    def _validate_profile(cls, value: Any) -> SyntheticFacilityProfile:
        if isinstance(value, SyntheticFacilityProfile):
            return value
        return SyntheticFacilityProfile.model_validate(value)

    @field_validator("volumes", mode="before")
    @classmethod
    def _validate_volumes_seq(cls, value: Any) -> tuple[SyntheticVolumeSpec, ...]:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise ValueError("volumes must be a sequence of volume mappings")
        if len(value) > _MAX_VOLUMES:
            raise ValueError(
                f"volumes count ({len(value)}) exceeds maximum ({_MAX_VOLUMES})"
            )
        return tuple(
            (
                item
                if isinstance(item, SyntheticVolumeSpec)
                else SyntheticVolumeSpec.model_validate(item)
            )
            for item in value
        )

    @model_validator(mode="after")
    def _enforce_five_volume_synthetic_contract(self) -> SyntheticFiveVolumeFixture:
        if self.schema_id != SYNTHETIC_FIVE_VOLUME_SCHEMA:
            raise ValueError(
                f"schema must equal {SYNTHETIC_FIVE_VOLUME_SCHEMA!r}, got {self.schema_id!r}"
            )
        expected_synth = (
            self.data_classification == LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION
        )
        if self.synthetic_fixture != expected_synth or not self.synthetic_fixture:
            raise ValueError(
                "synthetic_fixture must be True and match data_classification == 'LABELLED_SYNTHETIC_FIXTURE'"
            )
        if len(self.volumes) != _REQUIRED_VOLUME_COUNT:
            raise ValueError(
                f"Five-volume skeleton requires exactly {_REQUIRED_VOLUME_COUNT} volumes, "
                f"got {len(self.volumes)}"
            )
        seen_vids: set[str] = set()
        seen_sids: set[str] = set()
        expected_numbers = tuple(range(1, _REQUIRED_VOLUME_COUNT + 1))
        actual_numbers = tuple(v.volume_number for v in self.volumes)
        if actual_numbers != expected_numbers:
            raise ValueError(
                f"volumes must be ordered consecutively {list(expected_numbers)}, "
                f"got {list(actual_numbers)}"
            )
        for vol in self.volumes:
            if vol.volume_id in seen_vids:
                raise ValueError(f"Duplicate volume_id {vol.volume_id!r}")
            seen_vids.add(vol.volume_id)
            for sec in vol.sections:
                if sec.section_id in seen_sids:
                    raise ValueError(
                        f"Duplicate section_id {sec.section_id!r} across binder volumes"
                    )
                seen_sids.add(sec.section_id)
        return self


class VolumeCompletenessEntry(BaseModel):
    """Per-volume section count and evidence-gap summary in the emitted skeleton manifest."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    volume_id: str
    volume_number: int
    roman_numeral: str
    title: str
    sections_count: int
    synthetic_placeholders_count: int
    evidence_gaps_count: int

    @field_validator("volume_id", mode="before")
    @classmethod
    def _validate_vid(cls, value: Any) -> str:
        cleaned = _require_identifier(value, "volume_id")
        return _enforce_clean_text_hygiene(cleaned, "volume_id")

    @field_validator("volume_number", mode="before")
    @classmethod
    def _validate_vnum(cls, value: Any) -> int:
        return _require_strict_int(
            value, "volume_number", minimum=1, maximum=_MAX_VOLUMES
        )

    @field_validator("roman_numeral", "title", mode="before")
    @classmethod
    def _validate_headings(cls, value: Any, info: Any) -> str:
        return _require_single_line_heading(value, str(info.field_name))

    @field_validator("sections_count", mode="before")
    @classmethod
    def _validate_sections_count(cls, value: Any) -> int:
        return _require_strict_int(
            value, "sections_count", minimum=1, maximum=_MAX_SECTIONS_PER_VOLUME
        )

    @field_validator(
        "synthetic_placeholders_count", "evidence_gaps_count", mode="before"
    )
    @classmethod
    def _validate_non_neg_counts(cls, value: Any, info: Any) -> int:
        return _require_strict_int(
            value, str(info.field_name), minimum=0, maximum=_MAX_SECTIONS_PER_VOLUME
        )

    @model_validator(mode="after")
    def _validate_entry_coherence(self) -> VolumeCompletenessEntry:
        expected_roman = _ROMAN_NUMERALS.get(self.volume_number)
        if self.roman_numeral != expected_roman:
            raise ValueError(
                f"volume_number {self.volume_number} requires roman_numeral {expected_roman!r}, "
                f"got {self.roman_numeral!r}"
            )
        if (
            self.synthetic_placeholders_count + self.evidence_gaps_count
            != self.sections_count
        ):
            raise ValueError(
                f"Volume {self.volume_id!r} synthetic_placeholders_count + evidence_gaps_count "
                f"must equal sections_count ({self.sections_count})"
            )
        return self


class FiveVolumeSkeletonManifest(BaseModel):
    """Deterministic completeness and provenance manifest for the 5-volume synthetic draft."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    fixture_id: str
    fixture_sha256: str
    binder_title: str
    facility_label: str
    nameplate_ac_mw: float
    volumes_count: int
    total_sections_count: int
    synthetic_placeholders_count: int
    evidence_gaps_count: int
    volume_ledger: tuple[VolumeCompletenessEntry, ...]
    markdown_sha256: str
    html_sha256: str
    manifest_sha256: str
    data_classification: Literal["LABELLED_SYNTHETIC_FIXTURE"] = (
        LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION
    )
    document_tier: Literal["LABELLED_SYNTHETIC_DRAFT"] = LABELLED_SYNTHETIC_DRAFT_TIER
    stamp_banner: str = SYNTHETIC_DRAFT_STAMP_BANNER
    ready_for_lender_release: Literal[False] = False
    bankable: Literal[False] = False
    release_authorized: Literal[False] = False
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE

    @field_validator("fixture_id", mode="before")
    @classmethod
    def _validate_fixture_id(cls, value: Any) -> str:
        cleaned = _require_identifier(value, "fixture_id")
        return _enforce_clean_text_hygiene(cleaned, "fixture_id")

    @field_validator("binder_title", "facility_label", mode="before")
    @classmethod
    def _validate_headings(cls, value: Any, info: Any) -> str:
        return _require_single_line_heading(value, str(info.field_name))

    @field_validator("nameplate_ac_mw", mode="before")
    @classmethod
    def _validate_nameplate(cls, value: Any) -> float:
        return _require_finite_float(value, "nameplate_ac_mw", strictly_positive=True)

    @field_validator(
        "volumes_count",
        "total_sections_count",
        "synthetic_placeholders_count",
        "evidence_gaps_count",
        mode="before",
    )
    @classmethod
    def _validate_counts(cls, value: Any, info: Any) -> int:
        return _require_strict_int(value, str(info.field_name), minimum=0)

    @field_validator(
        "fixture_sha256",
        "markdown_sha256",
        "html_sha256",
        "manifest_sha256",
        mode="before",
    )
    @classmethod
    def _validate_shas(cls, value: Any, info: Any) -> str:
        return _require_sha256_hex(value, str(info.field_name))

    @field_validator(
        "ready_for_lender_release",
        "bankable",
        "release_authorized",
        mode="before",
    )
    @classmethod
    def _validate_false_flags(cls, value: Any, info: Any) -> bool:
        return _require_strict_bool(value, str(info.field_name))

    @field_validator("volume_ledger", mode="before")
    @classmethod
    def _validate_ledger_seq(cls, value: Any) -> tuple[VolumeCompletenessEntry, ...]:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise ValueError("volume_ledger must be a sequence of completeness entries")
        if len(value) > _MAX_VOLUMES:
            raise ValueError(
                f"volume_ledger count ({len(value)}) exceeds maximum ({_MAX_VOLUMES})"
            )
        return tuple(
            (
                item
                if isinstance(item, VolumeCompletenessEntry)
                else VolumeCompletenessEntry.model_validate(item)
            )
            for item in value
        )

    @field_validator("hold_union", mode="before")
    @classmethod
    def _validate_hold_union_seq(cls, value: Any) -> tuple[str, ...]:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise ValueError("hold_union must be a sequence of strings")
        return tuple(_require_non_empty_str(item, "hold_union[]") for item in value)

    @model_validator(mode="after")
    def _enforce_manifest_invariants(self) -> FiveVolumeSkeletonManifest:
        if (
            self.volumes_count != _REQUIRED_VOLUME_COUNT
            or len(self.volume_ledger) != _REQUIRED_VOLUME_COUNT
        ):
            raise ValueError(
                f"FiveVolumeSkeletonManifest requires volumes_count == {_REQUIRED_VOLUME_COUNT}"
            )
        expected_numbers = tuple(range(1, _REQUIRED_VOLUME_COUNT + 1))
        actual_numbers = tuple(v.volume_number for v in self.volume_ledger)
        if actual_numbers != expected_numbers:
            raise ValueError(
                f"volume_ledger must be ordered consecutively {list(expected_numbers)}, "
                f"got {list(actual_numbers)}"
            )
        seen_vids: set[str] = set()
        for v in self.volume_ledger:
            if v.volume_id in seen_vids:
                raise ValueError(
                    f"Duplicate volume_id {v.volume_id!r} in volume_ledger"
                )
            seen_vids.add(v.volume_id)

        sum_sections = sum(v.sections_count for v in self.volume_ledger)
        sum_placeholders = sum(
            v.synthetic_placeholders_count for v in self.volume_ledger
        )
        sum_gaps = sum(v.evidence_gaps_count for v in self.volume_ledger)
        if self.total_sections_count != sum_sections:
            raise ValueError("total_sections_count does not match volume_ledger sum")
        if self.synthetic_placeholders_count != sum_placeholders:
            raise ValueError(
                "synthetic_placeholders_count does not match volume_ledger sum"
            )
        if self.evidence_gaps_count != sum_gaps:
            raise ValueError("evidence_gaps_count does not match volume_ledger sum")
        if (
            self.synthetic_placeholders_count + self.evidence_gaps_count
            != self.total_sections_count
        ):
            raise ValueError(
                "synthetic_placeholders_count + evidence_gaps_count must equal total_sections_count"
            )
        if self.stamp_banner != SYNTHETIC_DRAFT_STAMP_BANNER:
            raise ValueError(
                f"stamp_banner must match canonical {SYNTHETIC_DRAFT_STAMP_BANNER!r}"
            )
        if self.hold_union != HOLD_UNION:
            raise ValueError(f"hold_union must match active HOLD_UNION {HOLD_UNION!r}")
        check_no_hold_withdrawal(
            self.non_reliance_notice,
            "app.reports.synthetic_five_volume_skeleton.FiveVolumeSkeletonManifest",
        )
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
            )
        expected_manifest_sha = _compute_canonical_manifest_sha256(
            fixture_id=self.fixture_id,
            fixture_sha256=self.fixture_sha256,
            binder_title=self.binder_title,
            facility_label=self.facility_label,
            nameplate_ac_mw=self.nameplate_ac_mw,
            volumes_count=self.volumes_count,
            total_sections_count=self.total_sections_count,
            synthetic_placeholders_count=self.synthetic_placeholders_count,
            evidence_gaps_count=self.evidence_gaps_count,
            volume_ledger=[e.model_dump() for e in self.volume_ledger],
            markdown_sha256=self.markdown_sha256,
            html_sha256=self.html_sha256,
            data_classification=self.data_classification,
            document_tier=self.document_tier,
            stamp_banner=self.stamp_banner,
            ready_for_lender_release=self.ready_for_lender_release,
            bankable=self.bankable,
            release_authorized=self.release_authorized,
            hold_union=self.hold_union,
            non_reliance_notice=self.non_reliance_notice,
        )
        if not hmac.compare_digest(
            self.manifest_sha256.encode("ascii"),
            expected_manifest_sha.encode("ascii"),
        ):
            raise ValueError(
                f"manifest_sha256 integrity mismatch: got {self.manifest_sha256!r}, "
                f"expected {expected_manifest_sha!r}"
            )
        return self


class EmittedFiveVolumeSkeletonBundle(BaseModel):
    """Complete deterministic output bundle carrying manifest, Markdown draft, and HTML draft."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    manifest: FiveVolumeSkeletonManifest
    markdown_text: str
    html_text: str


def _is_trusted_os_symlink_ancestor(ancestor: Path) -> bool:
    if sys.platform != "darwin":
        return False
    resolved = ancestor.resolve()
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    home = Path.home()
    if ancestor.parent in (home, home.resolve()) and resolved.is_relative_to(
        Path("/Volumes")
    ):
        return True
    return False


def _verify_no_untrusted_symlink_ancestors(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to traverse symlinked path: {path}")
    ancestor = path.parent
    while ancestor != ancestor.parent:
        if ancestor.is_symlink() and not _is_trusted_os_symlink_ancestor(ancestor):
            raise ValueError(
                f"Refusing to traverse symlinked directory component: {ancestor}"
            )
        ancestor = ancestor.parent


def _read_regular_non_symlink_bytes(path: Path, *, max_bytes: int) -> bytes:
    _verify_no_untrusted_symlink_ancestors(path)

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{path}: fixture must be a regular file")
        if info.st_size > max_bytes:
            raise ValueError(
                f"{path}: fixture file size ({info.st_size} bytes) exceeds maximum ({max_bytes} bytes)"
            )
        buf = bytearray()
        while len(buf) <= max_bytes:
            chunk = os.read(fd, min(_READ_CHUNK_BYTES, max_bytes + 1 - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) > max_bytes:
            raise ValueError(
                f"{path}: fixture payload ({len(buf)} bytes) exceeds maximum ({max_bytes} bytes)"
            )
        return bytes(buf)
    except OSError as exc:
        raise ValueError(
            f"{path}: cannot read regular non-symlink fixture: {exc}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


def _prepare_safe_output_dir(output_dir: Path) -> Path:
    out_path = Path(output_dir)
    _verify_no_untrusted_symlink_ancestors(out_path)
    if out_path.exists() and not out_path.is_dir():
        raise ValueError(f"{out_path}: output_dir must be a directory")
    out_path.mkdir(parents=True, exist_ok=True)
    if out_path.is_symlink():
        raise ValueError(f"Refusing to write into symlinked output_dir: {out_path}")
    return out_path


def _atomic_write_non_symlink_text(target: Path, content: str) -> None:
    _verify_no_untrusted_symlink_ancestors(target)
    if target.is_symlink():
        raise ValueError(f"Refusing to overwrite symlinked output file: {target}")
    if target.exists() and not target.is_file():
        raise ValueError(f"{target}: existing output target is not a regular file")

    tmp_name = f".{target.name}.{secrets.token_hex(_ATOMIC_TMP_TOKEN_BYTES)}.tmp"
    tmp_path = target.parent / tmp_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    committed = False
    try:
        fd = os.open(tmp_path, flags, _ATOMIC_FILE_MODE)
        data = content.encode("utf-8")
        view = memoryview(data)
        written = 0
        while written < len(data):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        os.close(fd)
        fd = None
        if target.is_symlink():
            raise ValueError(f"Refusing to overwrite symlinked output file: {target}")
        os.replace(tmp_path, target)
        committed = True
    except OSError as exc:
        raise ValueError(f"{target}: atomic output write failed: {exc}") from exc
    finally:
        if fd is not None:
            os.close(fd)
        if not committed and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def load_synthetic_five_volume_fixture(
    path: Path = DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH,
) -> SyntheticFiveVolumeFixture:
    """Load, size-bound, alias-guard, hash, and strictly validate a 5-volume synthetic fixture."""
    target = Path(path)
    raw_bytes = _read_regular_non_symlink_bytes(
        target, max_bytes=_MAX_FIXTURE_FILE_BYTES
    )
    fixture_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        parsed = yaml.load(  # nosec B506 - _NoAliasUniqueSafeLoader subclasses yaml.SafeLoader
            raw_bytes.decode("utf-8"), Loader=_NoAliasUniqueSafeLoader
        )
    except yaml.YAMLError as exc:
        raise ValueError(f"{target}: malformed YAML fixture: {exc}") from exc

    if not isinstance(parsed, Mapping):
        raise ValueError(f"{target}: fixture root must be a YAML mapping")

    expected_keys = {
        "schema",
        "fixture_id",
        "data_classification",
        "synthetic_fixture",
        "document_tier",
        "bankable",
        "release_authorized",
        "binder_title",
        "description",
        "facility_profile",
        "volumes",
    }
    unknown = sorted(set(parsed.keys()) - expected_keys)
    if unknown:
        raise ValueError(f"{target}: unexpected top-level keys {unknown}")
    missing = sorted(expected_keys - set(parsed.keys()))
    if missing:
        raise ValueError(f"{target}: missing required top-level keys {missing}")

    volumes_raw = parsed["volumes"]
    if not isinstance(volumes_raw, Sequence) or isinstance(volumes_raw, (str, bytes)):
        raise ValueError(f"{target}: volumes must be a sequence of mappings")
    if len(volumes_raw) > _MAX_VOLUMES:
        raise ValueError(
            f"{target}: volumes count ({len(volumes_raw)}) exceeds maximum ({_MAX_VOLUMES})"
        )

    return SyntheticFiveVolumeFixture(
        schema_id=parsed["schema"],
        fixture_id=parsed["fixture_id"],
        fixture_sha256=fixture_sha256,
        data_classification=parsed["data_classification"],
        synthetic_fixture=parsed["synthetic_fixture"],
        document_tier=parsed["document_tier"],
        bankable=parsed["bankable"],
        release_authorized=parsed["release_authorized"],
        binder_title=parsed["binder_title"],
        description=parsed["description"],
        facility_profile=parsed["facility_profile"],
        volumes=volumes_raw,  # type: ignore[arg-type]
    )


def render_five_volume_markdown(fixture: SyntheticFiveVolumeFixture) -> str:
    """Render deterministic Markdown binder skeleton with cover and per-volume HOLD stamps."""
    holds_str = ", ".join(HOLD_UNION)
    fp = fixture.facility_profile
    lines: list[str] = [
        f"# {fixture.binder_title}",
        "",
        f"> **{SYNTHETIC_DRAFT_STAMP_BANNER}**",
        f"> **Data Classification:** `{fixture.data_classification}` | **Document Tier:** `{fixture.document_tier}`",
        f"> **Active HOLD Union:** `{holds_str}`",
        f"> {F5_NON_RELIANCE_NOTICE}",
        "",
        "## Synthetic Facility Control Profile",
        f"- **Facility Label:** {fp.facility_label}",
        f"- **Fixture ID:** `{fixture.fixture_id}` (`sha256:{fixture.fixture_sha256}`)",
        f"- **Indicative Nameplate AC Capacity:** {fp.nameplate_ac_mw:.2f} MW",
        f"- **Interconnection / Collector Voltage:** {fp.interconnection_voltage_kv:.1f} kV / {fp.collector_voltage_kv:.1f} kV",
        f"- **Indicative Evaluation Horizon:** {fp.indicative_evaluation_horizon_years} years",
        "",
    ]
    for vol in fixture.volumes:
        lines.extend(
            [
                "---",
                "",
                f"## Volume {vol.roman_numeral}: {vol.title}",
                "",
                f"> **{SYNTHETIC_DRAFT_STAMP_BANNER}** | Active HOLDs: `{holds_str}`",
                "",
                vol.scope_summary,
                "",
            ]
        )
        for sec in vol.sections:
            tags_csv = ", ".join(f"`{t}`" for t in sec.required_evidence_tags)
            lines.extend(
                [
                    f"### {sec.section_id} — {sec.title}",
                    f"- **Evidence Status:** `{sec.evidence_status}`",
                    f"- **Required Upstream Evidence Tags:** {tags_csv}",
                    f"- **Synthetic Placeholder Metric:** {sec.placeholder_metric_label} = `{sec.placeholder_metric_value}` `{sec.placeholder_metric_unit}`",
                    f"- **Screening Note:** {sec.summary_note}",
                    "",
                ]
            )
    return "\n".join(lines).rstrip() + "\n"


def render_five_volume_html(fixture: SyntheticFiveVolumeFixture) -> str:
    """Render deterministic HTML-escaped binder skeleton with cover and per-volume HOLD banners."""
    esc = html.escape
    holds_str = esc(", ".join(HOLD_UNION))
    banner = esc(SYNTHETIC_DRAFT_STAMP_BANNER)
    notice = esc(F5_NON_RELIANCE_NOTICE)
    fp = fixture.facility_profile

    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>{esc(fixture.binder_title)}</title>",
        "</head>",
        "<body>",
        '<header class="synthetic-cover-stamp" data-document-tier="LABELLED_SYNTHETIC_DRAFT" data-bankable="false">',
        f"<p><strong>{banner}</strong></p>",
        f"<p>Data Classification: <code>{esc(fixture.data_classification)}</code> | Active HOLDs: <code>{holds_str}</code></p>",
        f"<p>{notice}</p>",
        f"<h1>{esc(fixture.binder_title)}</h1>",
        f"<p>{esc(fixture.description)}</p>",
        "<ul>",
        f"<li>Facility: {esc(fp.facility_label)} ({fp.nameplate_ac_mw:.2f} MW, {fp.interconnection_voltage_kv:.1f} kV / {fp.collector_voltage_kv:.1f} kV, {fp.indicative_evaluation_horizon_years} years)</li>",
        f"<li>Fixture SHA-256: <code>{esc(fixture.fixture_sha256)}</code></li>",
        "</ul>",
        "</header>",
    ]

    for vol in fixture.volumes:
        parts.extend(
            [
                f'<section class="synthetic-volume" id="{esc(vol.volume_id)}" data-volume-number="{vol.volume_number}">',
                f'<div class="volume-non-reliance-banner"><strong>{banner}</strong> | Active HOLDs: <code>{holds_str}</code></div>',
                f"<h2>Volume {esc(vol.roman_numeral)}: {esc(vol.title)}</h2>",
                f"<p>{esc(vol.scope_summary)}</p>",
            ]
        )
        for sec in vol.sections:
            tags_html = ", ".join(
                f"<code>{esc(t)}</code>" for t in sec.required_evidence_tags
            )
            parts.extend(
                [
                    f'<article class="synthetic-section" id="{esc(sec.section_id)}" data-evidence-status="{esc(sec.evidence_status)}">',
                    f"<h3>{esc(sec.section_id)} — {esc(sec.title)}</h3>",
                    "<ul>",
                    f"<li>Evidence Status: <code>{esc(sec.evidence_status)}</code></li>",
                    f"<li>Required Evidence Tags: {tags_html}</li>",
                    f"<li>Placeholder Metric: {esc(sec.placeholder_metric_label)} = <code>{sec.placeholder_metric_value}</code> <code>{esc(sec.placeholder_metric_unit)}</code></li>",
                    f"<li>Summary Note: {esc(sec.summary_note)}</li>",
                    "</ul>",
                    "</article>",
                ]
            )
        parts.append("</section>")

    parts.extend(["</body>", "</html>", ""])
    return "\n".join(parts)


def emit_five_volume_skeleton(
    fixture: Optional[SyntheticFiveVolumeFixture] = None,
    *,
    fixture_path: Path = DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH,
    output_dir: Optional[Path] = None,
) -> EmittedFiveVolumeSkeletonBundle:
    """Emit deterministic 5-volume synthetic feasibility skeleton manifest, Markdown, and HTML."""
    fx = (
        fixture
        if fixture is not None
        else load_synthetic_five_volume_fixture(fixture_path)
    )
    markdown_text = render_five_volume_markdown(fx)
    html_text = render_five_volume_html(fx)
    markdown_sha = hashlib.sha256(markdown_text.encode("utf-8")).hexdigest()
    html_sha = hashlib.sha256(html_text.encode("utf-8")).hexdigest()

    volume_entries: list[VolumeCompletenessEntry] = []
    for vol in fx.volumes:
        placeholders = sum(
            1 for s in vol.sections if s.evidence_status == "synthetic_placeholder"
        )
        gaps = sum(1 for s in vol.sections if s.evidence_status == "evidence_gap")
        volume_entries.append(
            VolumeCompletenessEntry(
                volume_id=vol.volume_id,
                volume_number=vol.volume_number,
                roman_numeral=vol.roman_numeral,
                title=vol.title,
                sections_count=len(vol.sections),
                synthetic_placeholders_count=placeholders,
                evidence_gaps_count=gaps,
            )
        )

    total_sections = sum(e.sections_count for e in volume_entries)
    total_placeholders = sum(e.synthetic_placeholders_count for e in volume_entries)
    total_gaps = sum(e.evidence_gaps_count for e in volume_entries)

    manifest_sha = _compute_canonical_manifest_sha256(
        fixture_id=fx.fixture_id,
        fixture_sha256=fx.fixture_sha256,
        binder_title=fx.binder_title,
        facility_label=fx.facility_profile.facility_label,
        nameplate_ac_mw=fx.facility_profile.nameplate_ac_mw,
        volumes_count=len(volume_entries),
        total_sections_count=total_sections,
        synthetic_placeholders_count=total_placeholders,
        evidence_gaps_count=total_gaps,
        volume_ledger=[e.model_dump() for e in volume_entries],
        markdown_sha256=markdown_sha,
        html_sha256=html_sha,
        data_classification=LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION,
        document_tier=LABELLED_SYNTHETIC_DRAFT_TIER,
        stamp_banner=SYNTHETIC_DRAFT_STAMP_BANNER,
        ready_for_lender_release=False,
        bankable=False,
        release_authorized=False,
        hold_union=HOLD_UNION,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
    )

    manifest = FiveVolumeSkeletonManifest(
        fixture_id=fx.fixture_id,
        fixture_sha256=fx.fixture_sha256,
        binder_title=fx.binder_title,
        facility_label=fx.facility_profile.facility_label,
        nameplate_ac_mw=fx.facility_profile.nameplate_ac_mw,
        volumes_count=len(volume_entries),
        total_sections_count=total_sections,
        synthetic_placeholders_count=total_placeholders,
        evidence_gaps_count=total_gaps,
        volume_ledger=tuple(volume_entries),
        markdown_sha256=markdown_sha,
        html_sha256=html_sha,
        manifest_sha256=manifest_sha,
    )

    if output_dir is not None:
        out_path = _prepare_safe_output_dir(Path(output_dir))
        _atomic_write_non_symlink_text(
            out_path / "five_volume_skeleton.manifest.json",
            manifest.model_dump_json(indent=2) + "\n",
        )
        _atomic_write_non_symlink_text(
            out_path / "five_volume_skeleton.md",
            markdown_text,
        )
        _atomic_write_non_symlink_text(
            out_path / "five_volume_skeleton.html",
            html_text,
        )

    return EmittedFiveVolumeSkeletonBundle(
        manifest=manifest,
        markdown_text=markdown_text,
        html_text=html_text,
    )


__all__ = [
    "DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH",
    "DataClassificationKind",
    "EmittedFiveVolumeSkeletonBundle",
    "FiveVolumeSkeletonManifest",
    "LABELLED_SYNTHETIC_DRAFT_TIER",
    "LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION",
    "SYNTHETIC_DRAFT_STAMP_BANNER",
    "SYNTHETIC_FIVE_VOLUME_SCHEMA",
    "SectionEvidenceStatus",
    "SyntheticFacilityProfile",
    "SyntheticFiveVolumeFixture",
    "SyntheticVolumeSectionSpec",
    "SyntheticVolumeSpec",
    "VolumeCompletenessEntry",
    "emit_five_volume_skeleton",
    "load_synthetic_five_volume_fixture",
    "render_five_volume_html",
    "render_five_volume_markdown",
]

if __name__ == "__main__":  # pragma: no cover
    print(emit_five_volume_skeleton().manifest.model_dump_json(indent=2))
