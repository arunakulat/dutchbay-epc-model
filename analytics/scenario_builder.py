"""Evidence-bound new-project scenario builder using canonical strict validation (#2030, CAMP-03).

Builds a draft v14 scenario YAML and companion evidence manifest from explicitly
classified field inputs (``measured_evidenced``, ``assumption``, ``unknown``,
``rejected``), enforces project-namespace isolation, explicit unit consistency,
and no inherited real-project contamination, and validates the resulting config
strictly through :func:`analytics.schema_guard.validate_config_for_v14` (never
a competing schema and never weakening ``strict`` validation).
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from analytics.schema_guard import validate_config_for_v14

FieldStatus = Literal["measured_evidenced", "assumption", "unknown", "rejected"]

#: Historical project tokens that must not leak into an unrelated new-project namespace.
_HISTORICAL_PROJECT_TOKENS: tuple[str, ...] = (
    "mannar",
    "dutchbay",
    "sinohydro",
    "blue whale",
    "kalpitiya",
    "mullikulam",
)

#: Paths where the v14 engine expects a decimal ratio in [0, 1] (not 0..100 percentage).
_DECIMAL_RATIO_PATHS = frozenset(
    {
        "fx.annual_depr",
        "tax.corporate_tax_rate",
        "tax.wht_on_interest_to_nonresidents",
        "Financing_Terms.debt_ratio",
        "Financing_Terms.mix.lkr_max",
        "Financing_Terms.mix.dfi_max",
        "Financing_Terms.mix.usd_commercial_min",
        "Financing_Terms.rates.usd_nominal",
        "constraints.max_balloon_pct",
        "returns.project_discount_rate",
    }
)

#: Suffix-based canonical unit allowlists to catch contradictory unit declarations.
_UNIT_RULES: tuple[tuple[str, frozenset[str]], ...] = (
    ("_mw", frozenset({"mw"})),
    ("_mwh", frozenset({"mwh"})),
    ("_lkr_per_usd", frozenset({"lkr/usd", "lkr_per_usd"})),
    ("_lkr_per_kwh", frozenset({"lkr/kwh", "lkr_per_kwh"})),
    ("_per_kwh", frozenset({"lkr/kwh", "usd/kwh", "lkr_per_kwh", "usd_per_kwh"})),
    ("_years", frozenset({"years", "yr"})),
    ("_months", frozenset({"months", "mo"})),
    ("_usd", frozenset({"usd", "usd/year", "usd/yr"})),
    ("usd_total", frozenset({"usd"})),
    ("usd_per_year", frozenset({"usd/year", "usd/yr", "usd"})),
)


class ScenarioBuilderError(ValueError):
    """Raised when scenario builder inputs violate provenance, unit, or isolation rules."""


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


class ScenarioFieldSpec(BaseModel):
    """One explicitly classified, unit-tagged, namespace-scoped scenario input."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    value: Any = None
    unit: str
    status: FieldStatus
    project_namespace: str
    source_span: Optional[str] = None
    as_of: Optional[str] = None
    note: str = ""

    @field_validator("path", "unit", "project_namespace")
    @classmethod
    def _require_non_empty(cls, value: str, info: Any) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ScenarioBuilderError(f"{info.field_name} must be a non-empty string")
        return cleaned


class BuiltScenarioArtifact(BaseModel):
    """Validated draft scenario YAML + companion evidence manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_namespace: str
    input_schema_version: str
    scenario: Dict[str, Any]
    draft_yaml: str
    draft_yaml_sha256: str
    evidence_manifest: Dict[str, Any]
    unknown_paths: List[str] = Field(default_factory=list)
    rejected_paths: List[str] = Field(default_factory=list)

    def write_bundle(self, output_dir: Path) -> tuple[Path, Path]:
        """Write ``<namespace>.draft.yaml`` and ``<namespace>.evidence_manifest.json``."""
        import json

        output_dir.mkdir(parents=True, exist_ok=True)
        yaml_path = output_dir / f"{self.project_namespace}.draft.yaml"
        manifest_path = output_dir / f"{self.project_namespace}.evidence_manifest.json"
        yaml_path.write_text(self.draft_yaml, encoding="utf-8")
        manifest_path.write_text(
            json.dumps(self.evidence_manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return yaml_path, manifest_path


def _check_no_inherited_historical_data(
    project_namespace: str, field: ScenarioFieldSpec
) -> None:
    ns_lower = project_namespace.lower()
    haystacks = [field.source_span or "", field.note]
    if isinstance(field.value, str):
        haystacks.append(field.value)
    combined = " ".join(haystacks).lower()
    for token in _HISTORICAL_PROJECT_TOKENS:
        if token in combined and token not in ns_lower:
            raise ScenarioBuilderError(
                f"field {field.path!r} inherits historical project marker {token!r} "
                f"outside project namespace {project_namespace!r}"
            )


def _check_unit_consistency(field: ScenarioFieldSpec) -> None:
    unit_norm = field.unit.strip().lower()
    leaf = field.path.split(".")[-1].lower()

    for suffix, allowed in _UNIT_RULES:
        if leaf.endswith(suffix) or leaf == suffix:
            if unit_norm not in allowed:
                raise ScenarioBuilderError(
                    f"contradictory unit for {field.path!r}: got {field.unit!r}, "
                    f"expected one of {sorted(allowed)}"
                )
            break

    if field.path in _DECIMAL_RATIO_PATHS:
        if unit_norm not in {"ratio", "decimal"}:
            raise ScenarioBuilderError(
                f"contradictory unit for decimal-ratio field {field.path!r}: "
                f"got {field.unit!r}, expected 'ratio' or 'decimal'"
            )
        if _is_finite_number(field.value) and not (0.0 <= float(field.value) <= 1.0):
            raise ScenarioBuilderError(
                f"decimal-ratio field {field.path!r} value {field.value!r} outside [0, 1] "
                "(do not pass percentage-point values as ratios)"
            )


def _set_nested(root: Dict[str, Any], dotted_path: str, value: Any) -> None:
    parts = [p for p in dotted_path.split(".") if p]
    if not parts:
        raise ScenarioBuilderError(f"invalid dotted path: {dotted_path!r}")
    cursor: Dict[str, Any] = root
    for segment in parts[:-1]:
        nxt = cursor.get(segment)
        if nxt is None:
            nxt = {}
            cursor[segment] = nxt
        elif not isinstance(nxt, dict):
            raise ScenarioBuilderError(
                f"path collision at {dotted_path!r}: {segment!r} is not a mapping"
            )
        cursor = nxt
    cursor[parts[-1]] = value


def build_evidence_bound_scenario(
    *,
    project_namespace: str,
    input_schema_version: str,
    fields: Sequence[ScenarioFieldSpec],
    validate_modules: Sequence[str] = ("cashflow", "debt"),
    extra_evidence_entries: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> BuiltScenarioArtifact:
    """Build and strictly validate an evidence-bound new-project scenario.

    Args:
        project_namespace: Isolated project identifier (e.g. ``"synth_north_50mw"``).
        input_schema_version: Explicit input schema version tag (e.g. ``"v14-camp03-1"``).
        fields: Sequence of :class:`ScenarioFieldSpec` entries.
        validate_modules: Canonical ``schema_guard`` module list (default ``("cashflow", "debt")``).
        extra_evidence_entries: Optional structured entries appended to ``evidence_register.entries``
            (only for evidenced fields in the same namespace).

    Returns:
        :class:`BuiltScenarioArtifact` with validated scenario dict, draft YAML, SHA-256,
        and companion evidence manifest.

    Raises:
        ScenarioBuilderError: On mixed namespace, historical contamination, missing
            ``source_span`` on evidenced fields, contradictory units, or duplicate paths.
        ConfigValidationError: Propagated verbatim from :func:`validate_config_for_v14`
            when required v14 fields are missing or invalid.
    """
    ns = project_namespace.strip()
    schema_ver = input_schema_version.strip()
    if not ns:
        raise ScenarioBuilderError("project_namespace must be a non-empty string")
    if not schema_ver:
        raise ScenarioBuilderError("input_schema_version must be a non-empty string")
    if not fields:
        raise ScenarioBuilderError("fields must contain at least one ScenarioFieldSpec")

    scenario: Dict[str, Any] = {}
    seen_paths: set[str] = set()
    unknown_paths: List[str] = []
    rejected_paths: List[str] = []
    manifest_fields: List[Dict[str, Any]] = []
    status_counts: Dict[str, int] = {
        "measured_evidenced": 0,
        "assumption": 0,
        "unknown": 0,
        "rejected": 0,
    }

    for field in fields:
        if field.path in seen_paths:
            raise ScenarioBuilderError(f"duplicate field path: {field.path!r}")
        seen_paths.add(field.path)

        if field.project_namespace != ns:
            raise ScenarioBuilderError(
                f"mixed project namespace on {field.path!r}: got {field.project_namespace!r}, "
                f"expected {ns!r}"
            )

        _check_no_inherited_historical_data(ns, field)
        status_counts[field.status] += 1

        if field.status == "measured_evidenced":
            if not field.source_span or not field.source_span.strip():
                raise ScenarioBuilderError(
                    f"measured_evidenced field {field.path!r} requires a non-empty source_span"
                )
            if field.value is None:
                raise ScenarioBuilderError(
                    f"measured_evidenced field {field.path!r} must supply a non-None value"
                )
            _check_unit_consistency(field)
            _set_nested(scenario, field.path, field.value)
        elif field.status == "assumption":
            if field.value is None:
                raise ScenarioBuilderError(
                    f"assumption field {field.path!r} must supply a non-None value"
                )
            _check_unit_consistency(field)
            _set_nested(scenario, field.path, field.value)
        elif field.status == "unknown":
            unknown_paths.append(field.path)
        elif field.status == "rejected":
            rejected_paths.append(field.path)

        manifest_fields.append(
            {
                "path": field.path,
                "status": field.status,
                "unit": field.unit,
                "project_namespace": field.project_namespace,
                "source_span": field.source_span,
                "as_of": field.as_of,
                "note": field.note,
                "included_in_yaml": field.status
                in ("measured_evidenced", "assumption"),
            }
        )

    if extra_evidence_entries:
        ev_reg = scenario.setdefault("evidence_register", {})
        if not isinstance(ev_reg, dict):
            raise ScenarioBuilderError("evidence_register must be a mapping")
        entries = ev_reg.setdefault("entries", {})
        if not isinstance(entries, dict):
            raise ScenarioBuilderError("evidence_register.entries must be a mapping")
        for key, rec in extra_evidence_entries.items():
            entries[str(key)] = dict(rec)

    # Canonical strict v14 schema validation — no competing schema, no strict=False.
    validate_config_for_v14(
        scenario,
        config_path=f"{ns}.draft.yaml",
        modules=list(validate_modules),
    )

    draft_yaml = yaml.safe_dump(scenario, sort_keys=False, allow_unicode=True)
    draft_sha = hashlib.sha256(draft_yaml.encode("utf-8")).hexdigest()

    evidence_manifest: Dict[str, Any] = {
        "project_namespace": ns,
        "input_schema_version": schema_ver,
        "draft_yaml_sha256": draft_sha,
        "validated_modules": list(validate_modules),
        "schema_guard_passed": True,
        "status_counts": status_counts,
        "unknown_paths": unknown_paths,
        "rejected_paths": rejected_paths,
        "fields": manifest_fields,
    }

    return BuiltScenarioArtifact(
        project_namespace=ns,
        input_schema_version=schema_ver,
        scenario=scenario,
        draft_yaml=draft_yaml,
        draft_yaml_sha256=draft_sha,
        evidence_manifest=evidence_manifest,
        unknown_paths=unknown_paths,
        rejected_paths=rejected_paths,
    )
