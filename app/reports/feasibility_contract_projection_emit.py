"""Read-only post-run emitter for the feasibility contract projection (#2631).

Projects already-computed pipeline outputs, the optional cross-technology
yield-consistency certificate, and the held schema-v2 five-volume editorial
inventory into a single tamper-evident JSON receipt without re-running any
finance, debt, cashflow, or Monte Carlo engine. Preserves the active HOLD union,
the F-5 non-reliance notice, and all four false authority flags.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.emit_selection import EMIT_FLAGS
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION, run_identity
from analytics.run_manifest import config_sha256
from analytics.yield_consistency import (
    YieldConsistencyCertificate,
    YieldConsistencyError,
    load_strict_json_object,
    validate_hex64,
    verify_yield_consistency_certificate,
    write_regular_file_bytes,
)
from app.reports.feasibility_volume_plan import (
    HeldVolumeInventory,
    VolumePlanError,
    project_volume_inventory,
)
from finance.tax_regime_registry import (
    AnnualBookAndTaxPeriodInput,
    TaxRegimeError,
    TaxRegimeInput,
    get_tax_regime,
    parse_exact_rational,
    tax_regime_input_from_dict,
    verify_tax_schedule_result,
)

DEFAULT_FEASIBILITY_PROJECTION_NAME = "feasibility_contract_projection.json"
PROJECTION_SCHEMA_ID = "dutchbay.feasibility_contract_projection.v1"

_EXPECTED_VOLUME_COUNT: int = 5  # arch01: schema-v2 five-volume plan contract
_EXPECTED_ANNEX_COUNT: int = 4  # arch01: schema-v2 four-annex plan contract
_EXPECTED_REGISTER_COUNT: int = 2  # arch01: schema-v2 two-register plan contract
_DECLARATION_STATES: tuple[str, ...] = (
    "missing",
    "invalid",
    "draft",
    "declared_complete",
    "declared_not_applicable",
)
_DECLARATION_STATE_SET = frozenset(_DECLARATION_STATES)
_EMIT_FLAG_SET = frozenset(EMIT_FLAGS)
_REQUIRED_MANIFEST_STR_FIELDS: tuple[str, ...] = (
    "engine_version",
    "git_sha",
    "generated_at",
    "manifest_schema_version",
)
_TAX_PROJ_DERIVED_ONLY_KEYS = frozenset(
    {
        "source",
        "start_year",
        "project_id",
        "taxpayer_entity",
        "credit_election",
        "credit_monetization_override",
        "holiday_enabled",
        "holiday_clawback_breach_year",
        "initial_capex_addition",
    }
)
_TAX_PROJ_ALLOWED_KEYS = (
    frozenset({"enabled", "regime_id", "tax_input"}) | _TAX_PROJ_DERIVED_ONLY_KEYS
)
_ZERO = Fraction(0)

YieldStatus = Literal["VERIFIED", "SKIPPED_NO_REFERENCE", "FAILED"]


class FeasibilityContractProjectionError(ValueError):
    """Raised when contract projection inputs, bindings, or receipts fail validation."""


def _is_finite_real(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _normalize_mapping_tree(value: Any) -> Any:
    """Recursively convert general Mapping/Sequence containers to plain dict/list."""
    if isinstance(value, Mapping):
        return {k: _normalize_mapping_tree(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_normalize_mapping_tree(item) for item in value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_normalize_mapping_tree(item) for item in value]
    return value


def _canonical_json_sha256(payload: Mapping[str, Any]) -> str:
    try:
        raw = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise FeasibilityContractProjectionError(
            f"payload cannot be serialized as strict canonical JSON: {exc}"
        ) from exc
    return hashlib.sha256(raw).hexdigest()


def _projection_digest(payload: Mapping[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "projection_sha256"}
    return _canonical_json_sha256(body)


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FeasibilityContractProjectionError(f"{label} must be a non-empty string")
    return value


def _check_hex64(value: Any, label: str) -> str:
    try:
        return validate_hex64(value, label)
    except YieldConsistencyError as exc:
        raise FeasibilityContractProjectionError(str(exc)) from exc


class KpiHeadlineSnapshot(BaseModel):
    """Read-only snapshot of headline finite KPI values copied from a pipeline run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_irr: float | None = None
    equity_irr: float | None = None
    project_npv_usd: float | None = None
    equity_npv_usd: float | None = None
    min_dscr: float | None = None
    avg_dscr: float | None = None
    llcr: float | None = None
    plcr: float | None = None

    @field_validator(
        "project_irr",
        "equity_irr",
        "project_npv_usd",
        "equity_npv_usd",
        "min_dscr",
        "avg_dscr",
        "llcr",
        "plcr",
        mode="before",
    )
    @classmethod
    def _validate_finite_kpi(cls, value: Any) -> float | None:
        if value is None:
            return None
        if not _is_finite_real(value):
            raise ValueError("KPI value must be a finite non-boolean number or null")
        return float(value)


class FeasibilityContractProjection(BaseModel):
    """Tamper-evident read-only projection binding run identity, yield check, and volume plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.feasibility_contract_projection.v1"] = (
        "dutchbay.feasibility_contract_projection.v1"
    )
    config_sha256: StrictStr
    run_manifest_sha256: StrictStr
    engine_version: StrictStr
    git_sha: StrictStr
    generated_at: StrictStr
    manifest_schema_version: StrictStr
    yield_certificate_sha256: StrictStr | None = None
    yield_overall_status: YieldStatus | None = None
    volume_plan_sha256: StrictStr
    taxonomy_sha256: StrictStr
    volume_inventory_sha256: StrictStr
    volume_count: StrictInt
    annex_count: StrictInt
    register_count: StrictInt
    section_declaration_counts: dict[StrictStr, StrictInt]
    emitter_plan_summary: dict[StrictStr, StrictStr]
    kpi_headline: KpiHeadlineSnapshot
    tax_regime_schedule: dict[str, Any] | None = None
    projection_sha256: StrictStr
    hold_union: tuple[StrictStr, ...] = HOLD_UNION
    non_reliance_notice: StrictStr = F5_NON_RELIANCE_NOTICE
    allocation_authorized: Literal[False] = False
    report_go: Literal[False] = False
    evidence_admitted: Literal[False] = False
    release_authorized: Literal[False] = False

    @field_validator(
        "config_sha256",
        "run_manifest_sha256",
        "volume_plan_sha256",
        "taxonomy_sha256",
        "volume_inventory_sha256",
        "projection_sha256",
    )
    @classmethod
    def _validate_required_hex64(cls, value: str) -> str:
        return _check_hex64(value, "digest")

    @field_validator("yield_certificate_sha256")
    @classmethod
    def _validate_optional_hex64(cls, value: str | None) -> str | None:
        if value is not None:
            return _check_hex64(value, "yield_certificate_sha256")
        return None

    @field_validator(
        "engine_version",
        "git_sha",
        "generated_at",
        "manifest_schema_version",
    )
    @classmethod
    def _validate_non_empty_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("run identity field must be non-empty")
        return value

    @model_validator(mode="after")
    def _validate_contract_invariants(self) -> FeasibilityContractProjection:
        if (self.yield_certificate_sha256 is None) != (
            self.yield_overall_status is None
        ):
            raise ValueError(
                "yield_certificate_sha256 and yield_overall_status must both be set or both be null"
            )
        if self.volume_count != _EXPECTED_VOLUME_COUNT:
            raise ValueError(f"volume_count must equal {_EXPECTED_VOLUME_COUNT}")
        if self.annex_count != _EXPECTED_ANNEX_COUNT:
            raise ValueError(f"annex_count must equal {_EXPECTED_ANNEX_COUNT}")
        if self.register_count != _EXPECTED_REGISTER_COUNT:
            raise ValueError(f"register_count must equal {_EXPECTED_REGISTER_COUNT}")
        unknown_states = sorted(
            set(self.section_declaration_counts) - _DECLARATION_STATE_SET
        )
        if unknown_states:
            raise ValueError(
                f"unknown section_declaration_counts state(s): {', '.join(unknown_states)}"
            )
        if any(count < 0 for count in self.section_declaration_counts.values()):
            raise ValueError("section_declaration_counts values must be non-negative")
        for flag, status in self.emitter_plan_summary.items():
            if flag not in _EMIT_FLAG_SET:
                raise ValueError(f"unknown emitter flag in summary: {flag!r}")
            if not status.strip():
                raise ValueError(f"blank emitter status for {flag!r}")
        if self.tax_regime_schedule is not None:
            try:
                verify_tax_schedule_result(self.tax_regime_schedule)
            except TaxRegimeError as exc:
                raise ValueError(f"invalid tax_regime_schedule: {exc}") from exc
        return self


def _extract_kpi_headline(raw_kpis: Any) -> KpiHeadlineSnapshot:
    if raw_kpis is None:
        return KpiHeadlineSnapshot()
    if not isinstance(raw_kpis, Mapping):
        raise FeasibilityContractProjectionError("result['kpis'] must be a mapping")

    def _pick_usd(canonical_key: str, alias_key: str) -> Any:
        has_canon = canonical_key in raw_kpis and raw_kpis[canonical_key] is not None
        has_alias = alias_key in raw_kpis and raw_kpis[alias_key] is not None
        if has_canon and has_alias:
            canon_val = raw_kpis[canonical_key]
            alias_val = raw_kpis[alias_key]
            if not (_is_finite_real(canon_val) and _is_finite_real(alias_val)):
                raise FeasibilityContractProjectionError(
                    f"KPI {canonical_key!r}/{alias_key!r} must be finite non-boolean numbers"
                )
            if not math.isclose(
                float(canon_val), float(alias_val), rel_tol=1e-12, abs_tol=1e-9
            ):
                raise FeasibilityContractProjectionError(
                    f"KPI {canonical_key!r} conflicts with {alias_key!r}"
                )
            return canon_val
        return raw_kpis[canonical_key] if has_canon else raw_kpis.get(alias_key)

    payload: dict[str, Any] = {
        "project_irr": raw_kpis.get("project_irr"),
        "equity_irr": raw_kpis.get("equity_irr"),
        "project_npv_usd": _pick_usd("project_npv_usd", "project_npv"),
        "equity_npv_usd": _pick_usd("equity_npv_usd", "equity_npv"),
        "min_dscr": raw_kpis.get("min_dscr"),
        "avg_dscr": raw_kpis.get("avg_dscr"),
        "llcr": raw_kpis.get("llcr"),
        "plcr": raw_kpis.get("plcr"),
    }
    try:
        return KpiHeadlineSnapshot.model_validate(payload)
    except ValidationError as exc:
        raise FeasibilityContractProjectionError(
            f"invalid KPI headline snapshot: {exc}"
        ) from exc


def _extract_emitter_plan_summary(raw_emitters: Any) -> dict[str, str]:
    if raw_emitters is None:
        return {}
    if not isinstance(raw_emitters, Mapping):
        raise FeasibilityContractProjectionError("result['emitters'] must be a mapping")
    summary: dict[str, str] = {}
    for raw_flag in sorted(raw_emitters):
        if not isinstance(raw_flag, str) or raw_flag not in _EMIT_FLAG_SET:
            raise FeasibilityContractProjectionError(
                f"unknown emitter flag in result['emitters']: {raw_flag!r}"
            )
        entry = raw_emitters[raw_flag]
        if isinstance(entry, str):
            status = _require_non_empty_str(entry, f"emitters[{raw_flag!r}]")
        elif isinstance(entry, Mapping):
            raw_status = (
                entry.get("planned_status")
                if entry.get("planned_status") is not None
                else entry.get("status")
            )
            status = _require_non_empty_str(
                raw_status, f"emitters[{raw_flag!r}].status"
            )
        else:
            raise FeasibilityContractProjectionError(
                f"emitters[{raw_flag!r}] must be a mapping or status string"
            )
        summary[raw_flag] = status
    return summary


def _resolve_yield_certificate(
    result: Mapping[str, Any],
    *,
    yield_certificate: YieldConsistencyCertificate | Mapping[str, Any] | None,
    expected_config_sha256: str,
) -> tuple[str | None, YieldStatus | None]:
    cert: YieldConsistencyCertificate | None = None
    if yield_certificate is not None:
        try:
            cert = verify_yield_consistency_certificate(yield_certificate)
        except YieldConsistencyError as exc:
            raise FeasibilityContractProjectionError(
                f"invalid yield_certificate: {exc}"
            ) from exc
    elif result.get("yield_consistency") is not None:
        yc_meta = result["yield_consistency"]
        if not isinstance(yc_meta, Mapping):
            raise FeasibilityContractProjectionError(
                "result['yield_consistency'] must be a mapping"
            )
        raw_cert_path = yc_meta.get("certificate_path")
        if raw_cert_path is not None:
            cert_path_str = _require_non_empty_str(
                raw_cert_path, "result['yield_consistency']['certificate_path']"
            )
            try:
                cert_payload, _ = load_strict_json_object(
                    Path(cert_path_str), label="yield_consistency.certificate_path"
                )
                cert = verify_yield_consistency_certificate(cert_payload)
            except YieldConsistencyError as exc:
                raise FeasibilityContractProjectionError(
                    f"failed to verify yield certificate at {cert_path_str}: {exc}"
                ) from exc
            recorded_sha = yc_meta.get("certificate_sha256")
            if recorded_sha is not None:
                checked_sha = _check_hex64(
                    recorded_sha, "result['yield_consistency']['certificate_sha256']"
                )
                if not hmac.compare_digest(cert.certificate_sha256, checked_sha):
                    raise FeasibilityContractProjectionError(
                        "yield_consistency.certificate_sha256 disagrees with verified certificate file"
                    )
        elif yc_meta.get("certificate_sha256") is not None:
            raise FeasibilityContractProjectionError(
                "result['yield_consistency'] records certificate_sha256 without certificate_path"
            )

    if cert is None:
        return None, None
    if not hmac.compare_digest(cert.config_sha256, expected_config_sha256):
        raise FeasibilityContractProjectionError(
            "yield_certificate config_sha256 does not match run_manifest.config_sha256"
        )
    return cert.certificate_sha256, cert.overall_status


def _validate_inventory_and_counts(
    inventory: HeldVolumeInventory,
    *,
    expected_config_sha256: str,
) -> tuple[str, int, int, int, dict[str, int]]:
    if not hmac.compare_digest(inventory.config_sha256, expected_config_sha256):
        raise FeasibilityContractProjectionError(
            "volume inventory config_sha256 does not match run_manifest.config_sha256"
        )
    if any(
        (
            inventory.allocation_authorized,
            inventory.report_go,
            inventory.evidence_admitted,
            inventory.release_authorized,
        )
    ):
        raise FeasibilityContractProjectionError(
            "volume inventory authority flags must all be False"
        )
    kind_counts = Counter(part.kind for part in inventory.parts)
    vol_count = kind_counts["volume"]
    annex_count = kind_counts["annex"]
    reg_count = kind_counts["register"]
    if (
        vol_count != _EXPECTED_VOLUME_COUNT
        or annex_count != _EXPECTED_ANNEX_COUNT
        or reg_count != _EXPECTED_REGISTER_COUNT
    ):
        raise FeasibilityContractProjectionError(
            f"expected {_EXPECTED_VOLUME_COUNT} volumes, {_EXPECTED_ANNEX_COUNT} annexes, "
            f"{_EXPECTED_REGISTER_COUNT} registers; got {vol_count}, {annex_count}, {reg_count}"
        )
    declaration_counts: dict[str, int] = {state: 0 for state in _DECLARATION_STATES}
    for part in inventory.parts:
        for sec in part.sections:
            declaration_counts[sec.declaration] = (
                declaration_counts.get(sec.declaration, 0) + 1
            )
    inventory_sha = _canonical_json_sha256(inventory.model_dump(mode="json"))
    return (
        inventory_sha,
        vol_count,
        annex_count,
        reg_count,
        dict(sorted(declaration_counts.items())),
    )


def _to_exact_fraction(value: Any, label: str) -> Fraction:
    if isinstance(value, Fraction):
        return value
    if type(value) is int:
        return Fraction(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise FeasibilityContractProjectionError(
                f"{label} must be finite (got {value!r})"
            )
        try:
            return Fraction(Decimal(str(value)))
        except (InvalidOperation, ValueError) as exc:
            raise FeasibilityContractProjectionError(
                f"{label} cannot be converted to exact rational: {value!r}"
            ) from exc
    if isinstance(value, str):
        try:
            return parse_exact_rational(value, label)
        except TaxRegimeError as exc:
            raise FeasibilityContractProjectionError(str(exc)) from exc
    raise FeasibilityContractProjectionError(
        f"{label} must be a finite non-boolean number or rational string; got {value!r}"
    )


def _pick_row_value(
    row: Mapping[str, Any], keys: tuple[str, ...], *, default: Any = None
) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return default


def _require_currency_matched_optional(
    row: Mapping[str, Any],
    *,
    base_name: str,
    ccy: str,
    row_idx: int,
) -> Any:
    target_key = f"{base_name}_{ccy}"
    if target_key in row and row[target_key] is not None:
        return row[target_key]
    conflicts = sorted(
        k
        for k, v in row.items()
        if v is not None
        and (k == base_name or k.startswith(f"{base_name}_"))
        and k != target_key
    )
    if conflicts:
        raise FeasibilityContractProjectionError(
            f"annual_rows[{row_idx}] carries {conflicts} without currency-matched "
            f"{target_key!r}; supply explicit tax_input"
        )
    return 0


def _resolve_tax_regime_schedule(
    result: Mapping[str, Any],
    cfg_dict: Mapping[str, Any],
) -> dict[str, Any] | None:
    block = cfg_dict.get("tax_regime_projection")
    if block is None:
        return None
    if not isinstance(block, Mapping):
        raise FeasibilityContractProjectionError(
            "tax_regime_projection must be a mapping"
        )
    unknown = sorted(str(k) for k in block if str(k) not in _TAX_PROJ_ALLOWED_KEYS)
    if unknown:
        raise FeasibilityContractProjectionError(
            f"unknown tax_regime_projection key(s): {', '.join(unknown)}"
        )
    enabled = block.get("enabled", False)
    if type(enabled) is not bool:
        raise FeasibilityContractProjectionError(
            "tax_regime_projection.enabled must be a strict bool"
        )
    if not enabled:
        return None
    regime_id = _require_non_empty_str(
        block.get("regime_id"), "tax_regime_projection.regime_id"
    )
    try:
        regime = get_tax_regime(regime_id)
    except TaxRegimeError as exc:
        raise FeasibilityContractProjectionError(
            f"failed to load tax regime {regime_id!r}: {exc}"
        ) from exc

    raw_tax_input = block.get("tax_input")
    source = block.get("source")
    if raw_tax_input is not None:
        conflicting = sorted(
            str(k) for k in block if str(k) in _TAX_PROJ_DERIVED_ONLY_KEYS
        )
        if conflicting:
            raise FeasibilityContractProjectionError(
                "tax_regime_projection cannot combine tax_input with derived-mode "
                f"key(s): {', '.join(conflicting)}"
            )
        if not isinstance(raw_tax_input, Mapping):
            raise FeasibilityContractProjectionError(
                "tax_regime_projection.tax_input must be a mapping"
            )
        try:
            tax_input = tax_regime_input_from_dict(
                _normalize_mapping_tree(raw_tax_input)
            )
        except TaxRegimeError as exc:
            raise FeasibilityContractProjectionError(
                f"invalid tax_regime_projection.tax_input: {exc}"
            ) from exc
    else:
        if source not in (None, "pipeline_annual_rows"):
            raise FeasibilityContractProjectionError(
                f"unsupported tax_regime_projection.source: {source!r}"
            )
        raw_rows = result.get("annual_rows")
        if (
            not isinstance(raw_rows, Sequence)
            or isinstance(raw_rows, (str, bytes, bytearray))
            or not raw_rows
            or not all(isinstance(r, Mapping) for r in raw_rows)
        ):
            raise FeasibilityContractProjectionError(
                "result['annual_rows'] must be a non-empty list of mappings for tax_regime_projection"
            )
        raw_project = cfg_dict.get("project")
        project_cfg: Mapping[str, Any] = (
            raw_project if isinstance(raw_project, Mapping) else {}
        )
        has_year = ["year" in r and r["year"] is not None for r in raw_rows]
        if any(has_year) and not all(has_year):
            raise FeasibilityContractProjectionError(
                "annual_rows must either include integer year on every row or on none"
            )
        row_start_year: int | None = None
        if all(has_year):
            for idx, r in enumerate(raw_rows):
                if type(r["year"]) is not int:
                    raise FeasibilityContractProjectionError(
                        f"annual_rows[{idx}].year must be a strict int"
                    )
                if idx > 0 and r["year"] != raw_rows[idx - 1]["year"] + 1:
                    raise FeasibilityContractProjectionError(
                        f"annual_rows years must be strictly consecutive "
                        f"({raw_rows[idx - 1]['year']} -> {r['year']})"
                    )
            row_start_year = raw_rows[0]["year"]

        raw_start = block.get("start_year")
        if raw_start is not None:
            if type(raw_start) is not int:
                raise FeasibilityContractProjectionError(
                    "tax_regime_projection.start_year must be a strict int"
                )
            if row_start_year is not None and raw_start != row_start_year:
                raise FeasibilityContractProjectionError(
                    f"tax_regime_projection.start_year ({raw_start}) disagrees with "
                    f"annual_rows[0].year ({row_start_year})"
                )
            start_year = raw_start
        elif row_start_year is not None:
            start_year = row_start_year
        elif type(project_cfg.get("cod_year")) is int:
            start_year = project_cfg["cod_year"]
        else:
            raise FeasibilityContractProjectionError(
                "tax_regime_projection requires start_year, project.cod_year, or row year"
            )

        if "project_id" in block:
            project_id = _require_non_empty_str(
                block["project_id"], "tax_regime_projection.project_id"
            )
        elif "name" in project_cfg and project_cfg["name"] is not None:
            project_id = _require_non_empty_str(project_cfg["name"], "project.name")
        else:
            project_id = "pipeline_run"

        if "taxpayer_entity" in block:
            taxpayer_entity = _require_non_empty_str(
                block["taxpayer_entity"], "tax_regime_projection.taxpayer_entity"
            )
        else:
            taxpayer_entity = "project_spv"

        ccy = regime.metadata.functional_currency.lower()
        ebitda_key = f"ebitda_{ccy}"
        initial_capex = (
            _to_exact_fraction(
                block["initial_capex_addition"],
                "tax_regime_projection.initial_capex_addition",
            )
            if block.get("initial_capex_addition") is not None
            else _ZERO
        )
        periods: list[AnnualBookAndTaxPeriodInput] = []
        for idx, row in enumerate(raw_rows):
            raw_ebitda = row.get(ebitda_key)
            if raw_ebitda is None:
                raise FeasibilityContractProjectionError(
                    f"annual_rows[{idx}] lacks {ebitda_key!r} matching regime "
                    f"functional_currency ({regime.metadata.functional_currency!r}); "
                    "supply explicit tax_input"
                )
            raw_int = _require_currency_matched_optional(
                row, base_name="interest_expense", ccy=ccy, row_idx=idx
            )
            raw_dep = _require_currency_matched_optional(
                row, base_name="depreciation", ccy=ccy, row_idx=idx
            )
            raw_gen = _pick_row_value(
                row, ("net_energy_mwh", "generation_mwh"), default=0
            )
            try:
                periods.append(
                    AnnualBookAndTaxPeriodInput(
                        year=start_year + idx,
                        ebitda=_to_exact_fraction(
                            raw_ebitda, f"annual_rows[{idx}].{ebitda_key}"
                        ),
                        interest_expense=_to_exact_fraction(
                            raw_int, f"annual_rows[{idx}].interest_expense_{ccy}"
                        ),
                        debt_instrument_value=_ZERO,
                        issued_capital_and_reserves=_ZERO,
                        book_depreciation=_to_exact_fraction(
                            raw_dep, f"annual_rows[{idx}].depreciation_{ccy}"
                        ),
                        capex_addition=initial_capex if idx == 0 else _ZERO,
                        generation_mwh=_to_exact_fraction(
                            raw_gen, f"annual_rows[{idx}].generation_mwh"
                        ),
                        evidence_ref=f"pipeline_annual_rows[{idx}]",
                    )
                )
            except TaxRegimeError as exc:
                raise FeasibilityContractProjectionError(str(exc)) from exc
        try:
            tax_input = TaxRegimeInput(
                project_id=project_id,
                taxpayer_entity=taxpayer_entity,
                currency=regime.metadata.functional_currency,
                periods=tuple(periods),
                credit_election=block.get("credit_election", "none"),
                credit_monetization_override=block.get("credit_monetization_override"),
                holiday_enabled=block.get("holiday_enabled", False),
                holiday_clawback_breach_year=block.get("holiday_clawback_breach_year"),
            )
        except TaxRegimeError as exc:
            raise FeasibilityContractProjectionError(
                f"invalid derived TaxRegimeInput: {exc}"
            ) from exc

    try:
        verified = verify_tax_schedule_result(regime.assess_tax_schedule(tax_input))
    except TaxRegimeError as exc:
        raise FeasibilityContractProjectionError(
            f"tax regime assessment failed for {regime_id!r}: {exc}"
        ) from exc
    return verified.to_canonical_dict()


def build_feasibility_contract_projection(
    result: Mapping[str, Any],
    scenario_config: Mapping[str, Any],
    *,
    yield_certificate: YieldConsistencyCertificate | Mapping[str, Any] | None = None,
    plan_bytes: bytes | None = None,
) -> FeasibilityContractProjection:
    """Build a tamper-evident read-only projection from already-computed run outputs.

    Args:
        result: Pipeline output mapping carrying ``run_manifest`` and optional
            ``kpis``, ``emitters``, and ``yield_consistency`` metadata.
        scenario_config: Resolved scenario configuration mapping matching
            ``run_manifest.config_sha256``.
        yield_certificate: Optional pre-loaded ``YieldConsistencyCertificate`` or
            mapping to verify and bind directly.
        plan_bytes: Optional raw YAML bytes overriding the repository volume plan.

    Returns:
        Verified ``FeasibilityContractProjection`` with canonical SHA-256 digest.

    Raises:
        FeasibilityContractProjectionError: On missing/invalid manifest, digest
            mismatch, authority-flag violation, invalid volume plan, tampered
            yield certificate, or non-finite KPI values.
    """
    if not isinstance(result, Mapping):
        raise FeasibilityContractProjectionError("result must be a mapping")
    if not isinstance(scenario_config, Mapping):
        raise FeasibilityContractProjectionError("scenario_config must be a mapping")

    raw_manifest = result.get("run_manifest")
    if not isinstance(raw_manifest, Mapping):
        raise FeasibilityContractProjectionError(
            "result['run_manifest'] must be a mapping"
        )
    manifest_dict = _normalize_mapping_tree(raw_manifest)
    try:
        ident = run_identity(manifest_dict, "feasibility_contract_projection")
    except ValueError as exc:
        raise FeasibilityContractProjectionError(str(exc)) from exc

    manifest_cfg_sha = _check_hex64(
        ident["config_sha256"], "run_manifest.config_sha256"
    )
    identity_strs: dict[str, str] = {
        field: _require_non_empty_str(ident[field], f"run_manifest.{field}")
        for field in _REQUIRED_MANIFEST_STR_FIELDS
    }
    manifest_sha = _canonical_json_sha256(manifest_dict)

    cfg_dict = _normalize_mapping_tree(scenario_config)
    scen_cfg_sha = config_sha256(cfg_dict)
    if not hmac.compare_digest(scen_cfg_sha, manifest_cfg_sha):
        raise FeasibilityContractProjectionError(
            f"scenario_config SHA-256 ({scen_cfg_sha}) does not match "
            f"run_manifest.config_sha256 ({manifest_cfg_sha})"
        )

    try:
        inventory = project_volume_inventory(cfg_dict, plan_bytes=plan_bytes)
    except (VolumePlanError, ValueError) as exc:
        raise FeasibilityContractProjectionError(
            f"failed to project volume inventory: {exc}"
        ) from exc

    (
        inventory_sha,
        vol_count,
        annex_count,
        reg_count,
        decl_counts,
    ) = _validate_inventory_and_counts(
        inventory, expected_config_sha256=manifest_cfg_sha
    )
    yield_sha, yield_status = _resolve_yield_certificate(
        result,
        yield_certificate=yield_certificate,
        expected_config_sha256=manifest_cfg_sha,
    )
    emitter_summary = _extract_emitter_plan_summary(result.get("emitters"))
    kpi_headline = _extract_kpi_headline(result.get("kpis"))
    tax_regime_schedule = _resolve_tax_regime_schedule(result, cfg_dict)

    unsigned_payload: dict[str, Any] = {
        "schema_id": PROJECTION_SCHEMA_ID,
        "config_sha256": manifest_cfg_sha,
        "run_manifest_sha256": manifest_sha,
        "engine_version": identity_strs["engine_version"],
        "git_sha": identity_strs["git_sha"],
        "generated_at": identity_strs["generated_at"],
        "manifest_schema_version": identity_strs["manifest_schema_version"],
        "yield_certificate_sha256": yield_sha,
        "yield_overall_status": yield_status,
        "volume_plan_sha256": inventory.plan_sha256,
        "taxonomy_sha256": inventory.taxonomy_sha256,
        "volume_inventory_sha256": inventory_sha,
        "volume_count": vol_count,
        "annex_count": annex_count,
        "register_count": reg_count,
        "section_declaration_counts": decl_counts,
        "emitter_plan_summary": emitter_summary,
        "kpi_headline": kpi_headline.model_dump(mode="json"),
        "tax_regime_schedule": tax_regime_schedule,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "allocation_authorized": False,
        "report_go": False,
        "evidence_admitted": False,
        "release_authorized": False,
    }
    digest = _projection_digest(unsigned_payload)
    try:
        return FeasibilityContractProjection(
            **unsigned_payload, projection_sha256=digest
        )
    except ValidationError as exc:
        raise FeasibilityContractProjectionError(
            f"failed to construct FeasibilityContractProjection: {exc}"
        ) from exc


def verify_feasibility_contract_projection(
    proj_or_mapping: FeasibilityContractProjection | Mapping[str, Any],
) -> FeasibilityContractProjection:
    """Validate schema, HOLD union, non-reliance notice, authority flags, and canonical SHA-256."""
    raw = (
        proj_or_mapping.model_dump(mode="json")
        if isinstance(proj_or_mapping, FeasibilityContractProjection)
        else proj_or_mapping
    )
    if not isinstance(raw, Mapping):
        raise FeasibilityContractProjectionError(
            "projection must be a mapping or FeasibilityContractProjection instance"
        )
    try:
        proj = FeasibilityContractProjection.model_validate(
            _normalize_mapping_tree(raw)
        )
    except ValidationError as exc:
        raise FeasibilityContractProjectionError(
            f"invalid feasibility contract projection: {exc}"
        ) from exc
    if proj.hold_union != HOLD_UNION:
        raise FeasibilityContractProjectionError(
            "projection hold_union does not match canonical HOLD_UNION"
        )
    if proj.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise FeasibilityContractProjectionError(
            "projection non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
        )
    if any(
        (
            proj.allocation_authorized,
            proj.report_go,
            proj.evidence_admitted,
            proj.release_authorized,
        )
    ):
        raise FeasibilityContractProjectionError(
            "projection authority flags must all be False"
        )
    expected_digest = _projection_digest(proj.model_dump(mode="json"))
    if not hmac.compare_digest(proj.projection_sha256, expected_digest):
        raise FeasibilityContractProjectionError("projection_sha256 mismatch")
    return proj


def emit_feasibility_contract_projection_from_pipeline(
    result: Mapping[str, Any],
    effective_config: str | Path | Mapping[str, Any],
    output_path: Path,
) -> tuple[Path, FeasibilityContractProjection]:
    """Emit ``feasibility_contract_projection.json`` without re-running finance engines."""
    if not isinstance(result, Mapping):
        raise FeasibilityContractProjectionError("pipeline result must be a mapping")
    scen_res = result.get("scenario_result")
    scenario_config: Mapping[str, Any]
    if isinstance(scen_res, Mapping) and isinstance(scen_res.get("config"), Mapping):
        scenario_config = scen_res["config"]
    elif isinstance(effective_config, Mapping):
        scenario_config = effective_config
    else:
        from analytics.scenario_loader import load_scenario_config

        scenario_config = load_scenario_config(str(effective_config))

    proj = verify_feasibility_contract_projection(
        build_feasibility_contract_projection(result, scenario_config)
    )
    payload = (
        json.dumps(
            proj.model_dump(mode="json"), sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    ).encode("utf-8")
    try:
        written = write_regular_file_bytes(
            Path(output_path), payload, label="feasibility_contract_projection"
        )
    except YieldConsistencyError as exc:
        raise FeasibilityContractProjectionError(str(exc)) from exc
    return written, proj


__all__ = [
    "DEFAULT_FEASIBILITY_PROJECTION_NAME",
    "PROJECTION_SCHEMA_ID",
    "FeasibilityContractProjection",
    "FeasibilityContractProjectionError",
    "KpiHeadlineSnapshot",
    "build_feasibility_contract_projection",
    "emit_feasibility_contract_projection_from_pipeline",
    "verify_feasibility_contract_projection",
]
