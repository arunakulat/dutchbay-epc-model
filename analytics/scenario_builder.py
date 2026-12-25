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
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Literal, Mapping, Optional, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from analytics.evidence_register import (
    EvidenceRegisterError,
    load_taxonomy,
    validate_evidence_register,
)
from analytics.schema_guard import validate_config_for_v14

FieldStatus = Literal["measured_evidenced", "assumption", "unknown", "rejected"]

#: Historical project tokens that must not leak into an unrelated new-project namespace.
_HISTORICAL_PROJECT_TOKENS: tuple[str, ...] = (
    "mannar",
    "dutchbay",
    "dutch bay",
    "dutch_bay",
    "sinohydro",
    "blue whale",
    "kalpitiya",
    "mullikulam",
)

#: Paths where the v14 engine expects a decimal ratio in [0, 1] (not 0..100 percentage).
_DECIMAL_RATIO_PATHS_LOWER = frozenset(
    {
        "fx.annual_depr",
        "fx.hedge_ratio",
        "tax.corporate_tax_rate",
        "tax.wht_on_interest_to_nonresidents",
        "tax.wht_on_dividends",
        "tax.plant_capex_share",
        "financing_terms.debt_ratio",
        "financing_terms.mix.lkr_max",
        "financing_terms.mix.lkr_min",
        "financing_terms.mix.dfi_max",
        "financing_terms.mix.dfi_min",
        "financing_terms.mix.usd_commercial_min",
        "financing_terms.rates.usd_nominal",
        "financing_terms.rates.lkr_nominal",
        "financing_terms.rates.dfi_nominal",
        "debt.debt_ratio",
        "debt.interest_rate_nominal",
        "constraints.max_balloon_pct",
        "constraints.warn_balloon_pct",
        "constraints.refinancing.max_refinance_pct",
        "financing_terms.dsra.lc_fee_pct",
        "financing_terms.guarantee_revenue_pct",
        "taxes_indirect.import_share_pct",
        "taxes_indirect.cid_pct",
        "taxes_indirect.pal_pct",
        "taxes_indirect.sscl_import_pct",
        "taxes_indirect.vat_capex_pct",
        "taxes_indirect.vat_opex_pct",
        "returns.project_discount_rate",
    }
)

#: Percentage paths backed by ``pct_to_decimal`` where (0, 1] is treated as decimal (100x risk).
_PCT_TO_DECIMAL_AMBIGUOUS_PATHS_LOWER = frozenset(
    {
        "project.capacity_factor_pct",
        "project.grid_loss_pct",
        "project.curtailment_pct",
        "project.grid_outage_pct",
        "opex.escalation_pct",
        "fx.annual_depr_pct",
        "risk.haircut_pct",
        "risk_adjustment.cfads_haircut_pct",
        "statutory.success_fee_pct",
        "statutory.env_surcharge_pct",
        "statutory.social_levy_pct",
        "statutory.social_services_levy_pct",
    }
)

#: Paths where the v14 engine expects a list of decimal ratios in [0, 1].
_DECIMAL_RATIO_LIST_PATHS_LOWER = frozenset({"financing_terms.debt_drawdown_pct"})

#: Suffix-based canonical unit allowlists to catch contradictory unit declarations.
_UNIT_RULES: tuple[tuple[str, frozenset[str]], ...] = (
    ("_mw", frozenset({"mw"})),
    ("_mwh", frozenset({"mwh"})),
    ("lkr_per_usd", frozenset({"lkr/usd", "lkr_per_usd"})),
    ("lkr_per_kwh", frozenset({"lkr/kwh", "lkr_per_kwh"})),
    ("_per_kwh", frozenset({"lkr/kwh", "usd/kwh", "lkr_per_kwh", "usd_per_kwh"})),
    ("_years", frozenset({"years", "yr"})),
    ("_months", frozenset({"months", "mo"})),
    ("usd_per_year", frozenset({"usd/year", "usd/yr"})),
    ("usd_total", frozenset({"usd"})),
    ("_usd", frozenset({"usd"})),
    ("_lkr", frozenset({"lkr"})),
)


class ScenarioBuilderError(ValueError):
    """Raised when scenario builder inputs violate provenance, unit, or isolation rules."""


def _validate_safe_namespace(ns: str) -> str:
    cleaned = ns.strip()
    if not cleaned:
        raise ScenarioBuilderError("project_namespace must be a non-empty string")
    if (
        "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", cleaned)
    ):
        raise ScenarioBuilderError(
            f"invalid project_namespace {ns!r}: must be a single path-safe identifier"
        )
    return cleaned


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

        safe_ns = _validate_safe_namespace(self.project_namespace)
        output_dir.mkdir(parents=True, exist_ok=True)
        resolved_out = output_dir.resolve()
        yaml_path = output_dir / f"{safe_ns}.draft.yaml"
        manifest_path = output_dir / f"{safe_ns}.evidence_manifest.json"
        if (
            yaml_path.resolve().parent != resolved_out
            or manifest_path.resolve().parent != resolved_out
        ):
            raise ScenarioBuilderError(
                f"project_namespace {self.project_namespace!r} escapes output_dir"
            )
        yaml_path.write_text(self.draft_yaml, encoding="utf-8")
        manifest_path.write_text(
            json.dumps(self.evidence_manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return yaml_path, manifest_path


def _iter_strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            yield from _iter_strings(k)
            yield from _iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _iter_strings(item)


def _namespace_matches_token(project_namespace: str, token: str) -> bool:
    ns_segments = [s for s in re.split(r"[^a-z0-9]+", project_namespace.lower()) if s]
    token_words = token.lower().split()
    if not token_words or len(ns_segments) < len(token_words):
        return False
    return ns_segments[: len(token_words)] == token_words


def _check_strings_for_historical_tokens(
    project_namespace: str,
    label: str,
    strings: Sequence[str],
) -> None:
    combined = " ".join(strings).lower()
    for token in _HISTORICAL_PROJECT_TOKENS:
        if token in combined and not _namespace_matches_token(project_namespace, token):
            raise ScenarioBuilderError(
                f"{label} inherits historical project marker {token!r} "
                f"outside project namespace {project_namespace!r}"
            )


def _check_no_inherited_historical_data(
    project_namespace: str, field: ScenarioFieldSpec, *, norm_path: str | None = None
) -> None:
    haystacks = [
        norm_path if norm_path is not None else field.path,
        field.source_span or "",
        field.as_of or "",
        field.note,
    ]
    haystacks.extend(_iter_strings(field.value))
    _check_strings_for_historical_tokens(
        project_namespace, f"field {field.path!r}", haystacks
    )


def _validate_numeric_list(
    field_path: str, value: Any, *, low: float, high: float, kind: str
) -> None:
    if not isinstance(value, (list, tuple)) or not value:
        raise ScenarioBuilderError(
            f"{kind} field {field_path!r} must supply a non-empty list of numbers"
        )
    for idx, elem in enumerate(value):
        if not _is_finite_number(elem):
            raise ScenarioBuilderError(
                f"{kind} field {field_path!r} element [{idx}]={elem!r} must be a finite number"
            )
        if not (low <= float(elem) <= high):
            raise ScenarioBuilderError(
                f"{kind} field {field_path!r} element [{idx}]={elem!r} outside [{low}, {high}]"
            )


def _check_unit_consistency(field: ScenarioFieldSpec) -> None:
    unit_norm = field.unit.strip().lower()
    path_lower = field.path.strip().lower()
    leaf = path_lower.split(".")[-1]

    for suffix, allowed in _UNIT_RULES:
        if leaf.endswith(suffix) or leaf == suffix:
            if unit_norm not in allowed:
                raise ScenarioBuilderError(
                    f"contradictory unit for {field.path!r}: got {field.unit!r}, "
                    f"expected one of {sorted(allowed)}"
                )
            if isinstance(field.value, bool) or (
                field.value is not None and not _is_finite_number(field.value)
            ):
                raise ScenarioBuilderError(
                    f"numeric unit field {field.path!r} must supply a finite number, "
                    f"got {type(field.value).__name__}"
                )
            break

    if path_lower in _DECIMAL_RATIO_PATHS_LOWER:
        if unit_norm not in {"ratio", "decimal"}:
            raise ScenarioBuilderError(
                f"contradictory unit for decimal-ratio field {field.path!r}: "
                f"got {field.unit!r}, expected 'ratio' or 'decimal'"
            )
        if not _is_finite_number(field.value):
            raise ScenarioBuilderError(
                f"decimal-ratio field {field.path!r} must supply a finite number, "
                f"got {type(field.value).__name__}"
            )
        if not (0.0 <= float(field.value) <= 1.0):
            raise ScenarioBuilderError(
                f"decimal-ratio field {field.path!r} value {field.value!r} outside [0, 1] "
                "(do not pass percentage-point values as ratios)"
            )
    elif path_lower in _DECIMAL_RATIO_LIST_PATHS_LOWER:
        if unit_norm not in {"ratio_list", "decimal_list"}:
            raise ScenarioBuilderError(
                f"contradictory unit for decimal-ratio list field {field.path!r}: "
                f"got {field.unit!r}, expected 'ratio_list' or 'decimal_list'"
            )
        _validate_numeric_list(
            field.path, field.value, low=0.0, high=1.0, kind="ratio_list"
        )
    elif leaf.endswith("_pct"):
        if unit_norm not in {"pct", "percent", "%"}:
            raise ScenarioBuilderError(
                f"contradictory unit for percentage field {field.path!r}: "
                f"got {field.unit!r}, expected 'pct', 'percent', or '%'"
            )
        if not _is_finite_number(field.value):
            raise ScenarioBuilderError(
                f"percentage field {field.path!r} must supply a finite number, "
                f"got {type(field.value).__name__}"
            )
        if path_lower in _PCT_TO_DECIMAL_AMBIGUOUS_PATHS_LOWER and (
            0.0 < float(field.value) <= 1.0
        ):
            raise ScenarioBuilderError(
                f"ambiguous percentage value {field.value!r} for {field.path!r}: "
                "pct_to_decimal treats values in (0, 1] as decimal ratios (100x scale corruption); "
                "use the non-_pct decimal path or supply a value > 1.0 (or 0.0)"
            )
    elif unit_norm in {"ratio_list", "decimal_list"}:
        _validate_numeric_list(
            field.path, field.value, low=0.0, high=1.0, kind="ratio_list"
        )
    elif unit_norm in {"pct_list", "percent_list"}:
        _validate_numeric_list(
            field.path, field.value, low=0.0, high=100.0, kind="pct_list"
        )
    elif unit_norm in {"ratio", "decimal", "pct", "percent", "%", "count", "multiple"}:
        if not _is_finite_number(field.value):
            raise ScenarioBuilderError(
                f"numeric field {field.path!r} ({field.unit!r}) must supply a finite number, "
                f"got {type(field.value).__name__}"
            )


def _normalize_dotted_path(dotted_path: str) -> tuple[str, list[str]]:
    raw = dotted_path.strip()
    parts = raw.split(".")
    if not raw or any(not p or p.strip() != p for p in parts):
        raise ScenarioBuilderError(f"invalid dotted path: {dotted_path!r}")
    return ".".join(parts), parts


def _set_nested(root: Dict[str, Any], dotted_path: str, value: Any) -> None:
    _, parts = _normalize_dotted_path(dotted_path)
    cursor: Dict[str, Any] = root
    for segment in parts[:-1]:
        for existing_key in cursor:
            if existing_key.lower() == segment.lower() and existing_key != segment:
                raise ScenarioBuilderError(
                    f"conflicting case spelling at {dotted_path!r}: "
                    f"{segment!r} conflicts with existing {existing_key!r}"
                )
        nxt = cursor.get(segment)
        if nxt is None:
            nxt = {}
            cursor[segment] = nxt
        elif not isinstance(nxt, dict):
            raise ScenarioBuilderError(
                f"path collision at {dotted_path!r}: {segment!r} is not a mapping"
            )
        cursor = nxt
    leaf = parts[-1]
    for existing_key in cursor:
        if existing_key.lower() == leaf.lower() and existing_key != leaf:
            raise ScenarioBuilderError(
                f"conflicting case spelling at {dotted_path!r}: "
                f"{leaf!r} conflicts with existing {existing_key!r}"
            )
    if leaf in cursor and isinstance(cursor[leaf], dict):
        raise ScenarioBuilderError(
            f"path collision at {dotted_path!r}: {leaf!r} is already a mapping"
        )
    cursor[leaf] = value


def build_evidence_bound_scenario(
    *,
    project_namespace: str,
    input_schema_version: str,
    fields: Sequence[ScenarioFieldSpec],
    validate_modules: Sequence[str] = ("cashflow", "debt"),
    extra_evidence_entries: Optional[Mapping[str, Mapping[str, Any]]] = None,
    reader_notes: Sequence[str] = (),
) -> BuiltScenarioArtifact:
    """Build and strictly validate an evidence-bound new-project scenario.

    Args:
        project_namespace: Isolated project identifier (e.g. ``"synth_north_50mw"``).
        input_schema_version: Explicit input schema version tag (e.g. ``"v14-camp03-1"``).
        fields: Sequence of :class:`ScenarioFieldSpec` entries.
        validate_modules: Canonical ``schema_guard`` module list (default ``("cashflow", "debt")``).
        extra_evidence_entries: Optional structured entries appended to ``evidence_register.entries``
            for canonical ``material_assumptions`` in ``config/evidence_register.yaml``
            (scoped to the same ``project_namespace`` and validated via ``validate_evidence_register``).
        reader_notes: What a reader of the results must know. Each is written as a comment at the
            top of the draft YAML and listed under ``reader_notes`` in the manifest.

    Returns:
        :class:`BuiltScenarioArtifact` with validated scenario dict, draft YAML, SHA-256,
        and companion evidence manifest.

    Raises:
        ScenarioBuilderError: On mixed namespace, historical contamination, missing
            ``source_span`` on evidenced fields, contradictory units, or duplicate paths.
        ConfigValidationError: Propagated verbatim from :func:`validate_config_for_v14`
            when required v14 fields are missing or invalid.
    """
    ns = _validate_safe_namespace(project_namespace)
    schema_ver = input_schema_version.strip()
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
        norm_path, parts = _normalize_dotted_path(field.path)
        if parts[0].lower() == "evidence_register":
            raise ScenarioBuilderError(
                f"field {norm_path!r} cannot target 'evidence_register' directly; "
                "use extra_evidence_entries instead"
            )
        norm_path_key = norm_path.lower()
        if norm_path_key in seen_paths:
            raise ScenarioBuilderError(f"duplicate field path: {norm_path!r}")
        seen_paths.add(norm_path_key)

        if field.project_namespace != ns:
            raise ScenarioBuilderError(
                f"mixed project namespace on {norm_path!r}: got {field.project_namespace!r}, "
                f"expected {ns!r}"
            )

        _check_no_inherited_historical_data(ns, field, norm_path=norm_path)
        status_counts[field.status] += 1

        if field.status == "measured_evidenced":
            if not field.source_span or not field.source_span.strip():
                raise ScenarioBuilderError(
                    f"measured_evidenced field {norm_path!r} requires a non-empty source_span"
                )
            if field.value is None:
                raise ScenarioBuilderError(
                    f"measured_evidenced field {norm_path!r} must supply a non-None value"
                )
            _check_unit_consistency(field)
            _set_nested(scenario, norm_path, field.value)
        elif field.status == "assumption":
            if field.value is None:
                raise ScenarioBuilderError(
                    f"assumption field {norm_path!r} must supply a non-None value"
                )
            _check_unit_consistency(field)
            _set_nested(scenario, norm_path, field.value)
        elif field.status == "unknown":
            unknown_paths.append(norm_path)
        elif field.status == "rejected":
            rejected_paths.append(norm_path)

        manifest_fields.append(
            {
                "path": norm_path,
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

    audited_extra_entries: Dict[str, Dict[str, Any]] = {}
    if extra_evidence_entries is not None:
        if not isinstance(extra_evidence_entries, Mapping):
            raise ScenarioBuilderError("extra_evidence_entries must be a mapping")
        if extra_evidence_entries:
            canonical_assumptions = set(load_taxonomy().assumptions)
            ev_reg = scenario.setdefault("evidence_register", {})
            if not isinstance(ev_reg, dict):
                raise ScenarioBuilderError("evidence_register must be a mapping")
            entries = ev_reg.setdefault("entries", {})
            if not isinstance(entries, dict):
                raise ScenarioBuilderError(
                    "evidence_register.entries must be a mapping"
                )
            for raw_key, rec in extra_evidence_entries.items():
                if not isinstance(raw_key, str) or not raw_key.strip():
                    raise ScenarioBuilderError(
                        "extra_evidence_entries keys must be non-empty strings"
                    )
                key = raw_key.strip()
                if not isinstance(rec, Mapping):
                    raise ScenarioBuilderError(
                        f"extra_evidence_entries[{key!r}] must be a mapping, "
                        f"got {type(rec).__name__}"
                    )
                rec_ns = rec.get("project_namespace")
                if rec_ns is not None and str(rec_ns).strip() != ns:
                    raise ScenarioBuilderError(
                        f"mixed project namespace on extra_evidence_entries[{key!r}]: "
                        f"got {rec_ns!r}, expected {ns!r}"
                    )
                if key not in canonical_assumptions:
                    raise ScenarioBuilderError(
                        f"extra_evidence_entries[{key!r}] is not a canonical "
                        "material assumption in config/evidence_register.yaml"
                    )
                _check_strings_for_historical_tokens(
                    ns,
                    f"extra_evidence_entries[{key!r}]",
                    [key, *list(_iter_strings(rec))],
                )
                rec_copy = dict(rec)
                entries[key] = rec_copy
                audited_extra_entries[key] = rec_copy

    # Canonical strict v14 schema validation — no competing schema, no strict=False.
    validate_config_for_v14(
        scenario,
        config_path=f"{ns}.draft.yaml",
        modules=list(validate_modules),
    )

    if "evidence_register" in scenario:
        try:
            ev_report = validate_evidence_register(
                scenario, config_path=f"{ns}.draft.yaml"
            )
        except EvidenceRegisterError as exc:
            raise ScenarioBuilderError(str(exc)) from exc
        if audited_extra_entries and not ev_report.is_clean:
            summary = "; ".join(
                f"[{f.kind}] {f.assumption}: {f.detail}" for f in ev_report.findings
            )
            raise ScenarioBuilderError(
                f"invalid extra_evidence_entries in '{ns}.draft.yaml': {summary}"
            )

    notes = [" ".join(note.split()) for note in reader_notes]
    draft_yaml = "".join(f"# NOTE: {note}\n" for note in notes) + yaml.safe_dump(
        scenario, sort_keys=False, allow_unicode=True
    )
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
        "extra_evidence_entries": audited_extra_entries,
    }
    if notes:
        evidence_manifest["reader_notes"] = notes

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
