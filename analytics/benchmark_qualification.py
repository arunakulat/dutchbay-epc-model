"""Commercial benchmark and operational back-test qualification harness (#2635).

Compares externally supplied model KPI outputs against strictly public-domain or
closed-form reference benchmarks declared in YAML configuration and optionally
summarizes a pre-computed operational EYA bridge receipt without mutating any finance,
debt, cashflow, or resource input. All receipts are tamper-evident and fail closed:
``external_certification_granted`` and ``release_authorized`` are always ``False``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StrictInt, field_validator, model_validator

from analytics.mrm_pma_register import (
    MrmPmaError,
    PmaOverrideRegister,
    verify_pma_override_register,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_CATALOG_PATH = (
    _REPO_ROOT / "conf" / "benchmarks" / "public_reference_benchmarks.yaml"
)

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_MAX_YAML_BYTES: int = 2 * 1024 * 1024  # arch01: bounded YAML config read limit
_PCT_SCALE: float = 100.0  # arch01: ratio to percentage conversion
_ZERO: float = 0.0  # arch01: mathematical zero boundary

_KPI_NAMES: tuple[str, ...] = (
    "project_irr_pct",
    "equity_irr_pct",
    "project_npv_usd",
    "min_dscr",
    "net_aep_gwh",
)


class BenchmarkQualificationError(ValueError):
    """Raised when benchmark inputs, catalogs, or receipts fail strict validation."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader rejecting duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in benchmark catalog: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _is_finite_real(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _require_finite_float(value: Any, label: str) -> float:
    if not _is_finite_real(value):
        raise ValueError(f"{label} must be a finite non-boolean number; got {value!r}")
    return float(value)


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _receipt_digest(payload: Mapping[str, Any]) -> str:
    return _canonical_sha256(
        {k: v for k, v in payload.items() if k != "receipt_sha256"}
    )


def load_benchmark_catalog(path: Path = _DEFAULT_CATALOG_PATH) -> dict[str, Any]:
    """Load the public-domain benchmark catalog from a regular non-symlink YAML file.

    Args:
        path: Path to the benchmark catalog YAML file.

    Returns:
        Validated catalog dictionary.

    Raises:
        BenchmarkQualificationError: Unreadable, symlinked, oversized, or invalid YAML.
    """
    if not isinstance(path, Path):
        raise BenchmarkQualificationError("benchmark catalog path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise BenchmarkQualificationError(
                f"benchmark catalog must be a regular non-symlink file: {path}"
            )
        if info.st_size > _MAX_YAML_BYTES:
            raise BenchmarkQualificationError(
                f"benchmark catalog exceeds byte limit: {path}"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = None
            raw_bytes = handle.read(_MAX_YAML_BYTES + 1)
    except OSError as exc:
        raise BenchmarkQualificationError(
            f"cannot read regular non-symlink benchmark catalog: {path}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw_bytes) > _MAX_YAML_BYTES:
        raise BenchmarkQualificationError(
            f"benchmark catalog exceeds byte limit: {path}"
        )
    try:
        parsed = yaml.load(
            raw_bytes.decode("utf-8"), Loader=_UniqueSafeLoader
        )  # nosec B506
    except (UnicodeDecodeError, yaml.YAMLError, ValueError) as exc:
        raise BenchmarkQualificationError(
            f"invalid benchmark catalog YAML: {exc}"
        ) from exc
    if not isinstance(parsed, Mapping):
        raise BenchmarkQualificationError("benchmark catalog root must be a mapping")
    if parsed.get("schema_id") != "dutchbay.public_benchmark_catalog.v1":
        raise BenchmarkQualificationError(
            f"unsupported benchmark catalog schema_id: {parsed.get('schema_id')!r}"
        )
    benchmarks = parsed.get("benchmarks")
    if not isinstance(benchmarks, Mapping) or not benchmarks:
        raise BenchmarkQualificationError("benchmark catalog must define benchmarks")
    return dict(parsed)


class BenchmarkKpiInputs(BaseModel):
    """Typed headline KPI inputs for public-reference benchmark comparison."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_irr_pct: float
    equity_irr_pct: float
    project_npv_usd: float
    min_dscr: float
    net_aep_gwh: float

    @field_validator(*_KPI_NAMES, mode="before")
    @classmethod
    def _check_finite_kpi(cls, value: Any, info: Any) -> float:
        return _require_finite_float(value, info.field_name)


class KpiMetricDelta(BaseModel):
    """Absolute and relative deviation of one model KPI against a reference benchmark."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: Literal[
        "project_irr_pct",
        "equity_irr_pct",
        "project_npv_usd",
        "min_dscr",
        "net_aep_gwh",
    ]
    model_value: float
    reference_value: float
    abs_delta: float
    rel_delta_pct: float | None
    abs_tolerance: float
    rel_tolerance_pct: float
    passed: bool

    @field_validator(
        "model_value",
        "reference_value",
        "abs_delta",
        "abs_tolerance",
        "rel_tolerance_pct",
        mode="before",
    )
    @classmethod
    def _check_finite(cls, value: Any, info: Any) -> float:
        return _require_finite_float(value, info.field_name)

    @field_validator("rel_delta_pct", mode="before")
    @classmethod
    def _check_opt_finite(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _require_finite_float(value, "rel_delta_pct")

    @field_validator("passed", mode="before")
    @classmethod
    def _check_strict_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("passed must be a strict bool")
        return value

    @model_validator(mode="after")
    def _check_non_negative_tolerances(self) -> KpiMetricDelta:
        if self.abs_tolerance < _ZERO or self.rel_tolerance_pct < _ZERO:
            raise ValueError("tolerances must be non-negative")
        return self


class EyaBacktestSummary(BaseModel):
    """Read-only operational EYA predicted-versus-actual summary without finance mutation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bridge_id: str
    predicted_energy_gwh: float
    actual_energy_gwh: float
    residual_kwh: float
    abs_delta_gwh: float
    rel_delta_pct: float | None
    tolerance_pct: float
    within_tolerance: bool
    issue_1110_state: Literal["OPEN_HOLD"] = "OPEN_HOLD"

    @field_validator(
        "predicted_energy_gwh",
        "actual_energy_gwh",
        "residual_kwh",
        "abs_delta_gwh",
        "tolerance_pct",
        mode="before",
    )
    @classmethod
    def _check_finite(cls, value: Any, info: Any) -> float:
        return _require_finite_float(value, info.field_name)

    @field_validator("rel_delta_pct", mode="before")
    @classmethod
    def _check_opt_finite(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _require_finite_float(value, "rel_delta_pct")

    @field_validator("within_tolerance", mode="before")
    @classmethod
    def _check_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("within_tolerance must be a strict bool")
        return value

    @field_validator("bridge_id")
    @classmethod
    def _check_bridge_id(cls, value: str) -> str:
        return _require_non_empty_str(value, "bridge_id")


def _extract_exact_residual_kwh(residual_raw: Any) -> float:
    """Validate and extract residual kWh from an ``OperationalEnergyQuantity`` or scalar.

    Accepts:
    - An object carrying ``numerator``, ``denominator``, and ``unit`` attributes
      (such as ``OperationalEnergyQuantity``).
    - A canonical mapping ``{"numerator": int, "denominator": int > 0, "unit": "kWh"}``.
    - An explicit finite non-bool scalar ``int | float``.

    Rejects missing/empty/unknown-key mappings, non-``"kWh"`` units, ``bool`` values,
    non-positive denominators, and non-finite scalars with
    :class:`BenchmarkQualificationError`.
    """
    if (
        hasattr(residual_raw, "numerator")
        and hasattr(residual_raw, "denominator")
        and hasattr(residual_raw, "unit")
    ):
        num, den, unit = (
            residual_raw.numerator,
            residual_raw.denominator,
            residual_raw.unit,
        )
    elif isinstance(residual_raw, Mapping):
        if set(residual_raw.keys()) != {"numerator", "denominator", "unit"}:
            raise BenchmarkQualificationError(
                "full_reconciliation_residual_kwh mapping must have exact keys "
                "{'numerator', 'denominator', 'unit'}"
            )
        num = residual_raw["numerator"]
        den = residual_raw["denominator"]
        unit = residual_raw["unit"]
    elif isinstance(residual_raw, (int, float)) and not isinstance(residual_raw, bool):
        if not math.isfinite(float(residual_raw)):
            raise BenchmarkQualificationError(
                "full_reconciliation_residual_kwh must be finite"
            )
        return float(residual_raw)
    else:
        raise BenchmarkQualificationError(
            "full_reconciliation_residual_kwh must be an OperationalEnergyQuantity, "
            "canonical rational mapping, or finite non-bool number"
        )

    if type(num) is not int or type(den) is not int:
        raise BenchmarkQualificationError(
            "full_reconciliation_residual_kwh numerator and denominator must be strict ints"
        )
    if den <= 0:
        raise BenchmarkQualificationError(
            "full_reconciliation_residual_kwh denominator must be positive"
        )
    if unit != "kWh":
        raise BenchmarkQualificationError(
            f"full_reconciliation_residual_kwh unit must be 'kWh'; got {unit!r}"
        )
    return float(num) / float(den)


def summarize_eya_bridge_receipt(
    receipt_or_mapping: Any,
    *,
    predicted_energy_gwh: float,
    actual_energy_gwh: float,
    tolerance_pct: float | None = None,
    catalog_path: Path = _DEFAULT_CATALOG_PATH,
) -> EyaBacktestSummary:
    """Validate and summarize a pre-computed ``eya_bridge`` receipt for back-testing.

    Accepts either an :class:`analytics.operational.eya_bridge.EYAActualBridgeReceipt`
    instance or a compatible mapping with exact reconciliation residual zero and
    non-authority flags preserved.
    """
    _extra_false_flags = (
        "canonical_mutation_performed",
        "canonical_finance_eligible",
        "lender_eligible",
        "board_eligible",
    )
    if all(
        hasattr(receipt_or_mapping, attr)
        for attr in (
            "bridge_id",
            "issue_1110_state",
            "full_reconciliation_residual_kwh",
            "bankable",
            "release_eligible",
        )
    ):
        raw: dict[str, Any] = {
            "bridge_id": receipt_or_mapping.bridge_id,
            "issue_1110_state": receipt_or_mapping.issue_1110_state,
            "full_reconciliation_residual_kwh": receipt_or_mapping.full_reconciliation_residual_kwh,
            "bankable": receipt_or_mapping.bankable,
            "release_eligible": receipt_or_mapping.release_eligible,
        }
        for flag_name in _extra_false_flags:
            if hasattr(receipt_or_mapping, flag_name):
                raw[flag_name] = getattr(receipt_or_mapping, flag_name)
    elif isinstance(receipt_or_mapping, Mapping):
        raw = dict(receipt_or_mapping)
    else:
        raise BenchmarkQualificationError(
            "eya_bridge_receipt must be an EYAActualBridgeReceipt or mapping"
        )

    try:
        bridge_id = _require_non_empty_str(raw.get("bridge_id"), "bridge_id")
    except ValueError as exc:
        raise BenchmarkQualificationError(str(exc)) from exc
    if raw.get("issue_1110_state") != "OPEN_HOLD":
        raise BenchmarkQualificationError(
            "eya_bridge receipt must preserve issue_1110_state='OPEN_HOLD'"
        )
    if raw.get("bankable") is not False or raw.get("release_eligible") is not False:
        raise BenchmarkQualificationError(
            "eya_bridge receipt must keep bankable=False and release_eligible=False"
        )
    for flag_name in _extra_false_flags:
        if flag_name in raw and raw[flag_name] is not False:
            raise BenchmarkQualificationError(
                f"eya_bridge receipt must keep {flag_name}=False"
            )

    if "full_reconciliation_residual_kwh" not in raw:
        raise BenchmarkQualificationError(
            "eya_bridge receipt missing required full_reconciliation_residual_kwh"
        )
    residual_kwh = _extract_exact_residual_kwh(raw["full_reconciliation_residual_kwh"])
    if residual_kwh != _ZERO:
        raise BenchmarkQualificationError(
            "eya_bridge full_reconciliation_residual_kwh must be exactly zero"
        )

    try:
        pred = _require_finite_float(predicted_energy_gwh, "predicted_energy_gwh")
        actual = _require_finite_float(actual_energy_gwh, "actual_energy_gwh")
    except ValueError as exc:
        raise BenchmarkQualificationError(str(exc)) from exc
    if pred < _ZERO or actual < _ZERO:
        raise BenchmarkQualificationError(
            "predicted_energy_gwh and actual_energy_gwh must be non-negative"
        )
    if tolerance_pct is None:
        catalog = load_benchmark_catalog(catalog_path)
        if "eya_delta_tolerance_pct" not in catalog:
            raise BenchmarkQualificationError(
                "benchmark catalog missing eya_delta_tolerance_pct"
            )
        try:
            tol = _require_finite_float(
                catalog["eya_delta_tolerance_pct"], "eya_delta_tolerance_pct"
            )
        except ValueError as exc:
            raise BenchmarkQualificationError(str(exc)) from exc
    else:
        try:
            tol = _require_finite_float(tolerance_pct, "tolerance_pct")
        except ValueError as exc:
            raise BenchmarkQualificationError(str(exc)) from exc
    if tol < _ZERO:
        raise BenchmarkQualificationError("tolerance_pct must be non-negative")

    abs_delta = actual - pred
    rel_delta_pct = (abs(abs_delta) / pred) * _PCT_SCALE if pred != _ZERO else None
    within = (rel_delta_pct <= tol) if rel_delta_pct is not None else (actual == _ZERO)

    return EyaBacktestSummary(
        bridge_id=bridge_id,
        predicted_energy_gwh=pred,
        actual_energy_gwh=actual,
        residual_kwh=residual_kwh,
        abs_delta_gwh=abs_delta,
        rel_delta_pct=rel_delta_pct,
        tolerance_pct=tol,
        within_tolerance=within,
    )


class BenchmarkQualificationReceipt(BaseModel):
    """Tamper-evident qualification receipt comparing model KPIs to public references."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.benchmark_qualification.v1"] = (
        "dutchbay.benchmark_qualification.v1"
    )
    benchmark_id: str
    benchmark_source_basis: str
    config_sha256: str
    engine_version: str
    deltas: tuple[KpiMetricDelta, ...]
    all_within_tolerance: bool
    eya_backtest: EyaBacktestSummary | None = None
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    external_certification_granted: Literal[False] = False
    release_authorized: Literal[False] = False
    receipt_sha256: str

    @field_validator("config_sha256", "receipt_sha256")
    @classmethod
    def _check_hex64(cls, value: str, info: Any) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError(
                f"{info.field_name} must be a 64-character lowercase hex digest"
            )
        return value

    @field_validator("benchmark_id", "benchmark_source_basis", "engine_version")
    @classmethod
    def _check_non_empty(cls, value: str, info: Any) -> str:
        return _require_non_empty_str(value, info.field_name)

    @field_validator("all_within_tolerance", mode="before")
    @classmethod
    def _check_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("all_within_tolerance must be a strict bool")
        return value


def evaluate_benchmark_qualification(
    model_kpis: BenchmarkKpiInputs | Mapping[str, Any],
    *,
    benchmark_id: str = "closed_form_annuity_project_10y",
    config_sha256: str,
    engine_version: str,
    catalog_path: Path = _DEFAULT_CATALOG_PATH,
    eya_backtest: EyaBacktestSummary | None = None,
) -> BenchmarkQualificationReceipt:
    """Compare model KPIs deterministically against a public-domain YAML benchmark.

    Args:
        model_kpis: Validated :class:`BenchmarkKpiInputs` or equivalent mapping.
        benchmark_id: Identifier inside the benchmark catalog YAML.
        config_sha256: 64-character lowercase SHA-256 of the effective model config.
        engine_version: Non-empty engine version string.
        catalog_path: Regular non-symlink path to the benchmark catalog YAML.
        eya_backtest: Optional pre-computed :class:`EyaBacktestSummary`.

    Returns:
        Sealed :class:`BenchmarkQualificationReceipt` with ``release_authorized=False``
        and ``external_certification_granted=False``.

    Raises:
        BenchmarkQualificationError: Invalid inputs, missing benchmark, or bad digest.
    """
    if not isinstance(config_sha256, str) or not _HEX64_RE.fullmatch(config_sha256):
        raise BenchmarkQualificationError(
            "config_sha256 must be a 64-character lowercase hex digest"
        )
    clean_version = _require_non_empty_str(engine_version, "engine_version")
    kpis = (
        model_kpis
        if isinstance(model_kpis, BenchmarkKpiInputs)
        else BenchmarkKpiInputs.model_validate(model_kpis)
    )
    catalog = load_benchmark_catalog(catalog_path)
    benchmarks = catalog["benchmarks"]
    if benchmark_id not in benchmarks:
        raise BenchmarkQualificationError(
            f"unknown benchmark_id {benchmark_id!r}; available: {sorted(benchmarks)}"
        )
    entry = benchmarks[benchmark_id]
    if entry.get("proprietary_data_included") is not False:
        raise BenchmarkQualificationError(
            f"benchmark {benchmark_id!r} must declare proprietary_data_included=false"
        )
    source_basis = _require_non_empty_str(entry.get("source_basis"), "source_basis")
    ref_kpis = entry.get("reference_kpis")
    if not isinstance(ref_kpis, Mapping):
        raise BenchmarkQualificationError("benchmark entry missing reference_kpis")
    default_tols = catalog.get("default_tolerances", {})
    override_tols = entry.get("tolerances", {})

    deltas: list[KpiMetricDelta] = []
    for metric in _KPI_NAMES:
        if metric not in ref_kpis:
            raise BenchmarkQualificationError(
                f"benchmark reference_kpis missing metric {metric!r}"
            )
        model_val = float(getattr(kpis, metric))
        try:
            ref_val = _require_finite_float(
                ref_kpis[metric], f"reference_kpis.{metric}"
            )
        except ValueError as exc:
            raise BenchmarkQualificationError(str(exc)) from exc
        tol_cfg = override_tols.get(metric) or default_tols.get(metric)
        if not isinstance(tol_cfg, Mapping):
            raise BenchmarkQualificationError(f"missing tolerance config for {metric}")
        if "abs_tolerance" not in tol_cfg or "rel_tolerance_pct" not in tol_cfg:
            raise BenchmarkQualificationError(
                f"tolerance config for {metric} must define abs_tolerance and rel_tolerance_pct"
            )
        try:
            abs_tol = _require_finite_float(
                tol_cfg["abs_tolerance"], f"{metric}.abs_tolerance"
            )
            rel_tol = _require_finite_float(
                tol_cfg["rel_tolerance_pct"], f"{metric}.rel_tolerance_pct"
            )
        except ValueError as exc:
            raise BenchmarkQualificationError(str(exc)) from exc
        if abs_tol < _ZERO or rel_tol < _ZERO:
            raise BenchmarkQualificationError(
                f"tolerances must be non-negative for {metric}"
            )
        abs_delta = model_val - ref_val
        rel_delta_pct = (
            (abs(abs_delta) / abs(ref_val)) * _PCT_SCALE if ref_val != _ZERO else None
        )
        passed = abs(abs_delta) <= abs_tol or (
            rel_delta_pct is not None and rel_delta_pct <= rel_tol
        )
        deltas.append(
            KpiMetricDelta(
                metric=metric,  # type: ignore[arg-type]
                model_value=model_val,
                reference_value=ref_val,
                abs_delta=abs_delta,
                rel_delta_pct=rel_delta_pct,
                abs_tolerance=abs_tol,
                rel_tolerance_pct=rel_tol,
                passed=passed,
            )
        )

    eya_ok = eya_backtest.within_tolerance if eya_backtest is not None else True
    all_ok = all(d.passed for d in deltas) and eya_ok
    unsigned = {
        "schema_id": "dutchbay.benchmark_qualification.v1",
        "benchmark_id": benchmark_id,
        "benchmark_source_basis": source_basis,
        "config_sha256": config_sha256,
        "engine_version": clean_version,
        "deltas": [d.model_dump(mode="json") for d in deltas],
        "all_within_tolerance": all_ok,
        "eya_backtest": (
            eya_backtest.model_dump(mode="json") if eya_backtest is not None else None
        ),
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "external_certification_granted": False,
        "release_authorized": False,
    }
    digest = _canonical_sha256(unsigned)
    return BenchmarkQualificationReceipt(
        benchmark_id=benchmark_id,
        benchmark_source_basis=source_basis,
        config_sha256=config_sha256,
        engine_version=clean_version,
        deltas=tuple(deltas),
        all_within_tolerance=all_ok,
        eya_backtest=eya_backtest,
        receipt_sha256=digest,
    )


def verify_benchmark_qualification_receipt(
    receipt_or_mapping: BenchmarkQualificationReceipt | Mapping[str, Any],
) -> BenchmarkQualificationReceipt:
    """Verify schema, authority fences, delta roll-ups, and canonical SHA-256 digest."""
    raw = (
        receipt_or_mapping.model_dump(mode="json")
        if isinstance(receipt_or_mapping, BenchmarkQualificationReceipt)
        else receipt_or_mapping
    )
    if not isinstance(raw, Mapping):
        raise BenchmarkQualificationError(
            "receipt must be a BenchmarkQualificationReceipt or mapping"
        )
    receipt = BenchmarkQualificationReceipt.model_validate(dict(raw))
    if receipt.hold_union != HOLD_UNION:
        raise BenchmarkQualificationError(
            "receipt hold_union does not match canonical HOLD_UNION"
        )
    if receipt.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise BenchmarkQualificationError(
            "receipt non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
        )
    if receipt.external_certification_granted is not False:
        raise BenchmarkQualificationError(
            "external_certification_granted must remain False"
        )
    if receipt.release_authorized is not False:
        raise BenchmarkQualificationError("release_authorized must remain False")
    seen_metrics = [d.metric for d in receipt.deltas]
    if len(seen_metrics) != len(set(seen_metrics)) or set(seen_metrics) != set(
        _KPI_NAMES
    ):
        raise BenchmarkQualificationError(
            "receipt deltas must cover all 5 canonical KPI metrics exactly once"
        )
    for delta in receipt.deltas:
        expected_abs = delta.model_value - delta.reference_value
        if not math.isclose(
            delta.abs_delta, expected_abs, rel_tol=1e-9, abs_tol=1e-9
        ):  # arch01: float rounding tolerance
            raise BenchmarkQualificationError(f"abs_delta mismatch for {delta.metric}")
        expected_rel = (
            (abs(expected_abs) / abs(delta.reference_value)) * _PCT_SCALE
            if delta.reference_value != _ZERO
            else None
        )
        if expected_rel is None:
            if delta.rel_delta_pct is not None:
                raise BenchmarkQualificationError(
                    f"rel_delta_pct must be None when reference_value=0 for {delta.metric}"
                )
        elif delta.rel_delta_pct is None or not math.isclose(
            delta.rel_delta_pct,
            expected_rel,
            rel_tol=1e-9,
            abs_tol=1e-9,  # arch01: float rounding tolerance
        ):
            raise BenchmarkQualificationError(
                f"rel_delta_pct mismatch for {delta.metric}"
            )
        expected_pass = abs(expected_abs) <= delta.abs_tolerance or (
            expected_rel is not None and expected_rel <= delta.rel_tolerance_pct
        )
        if delta.passed is not expected_pass:
            raise BenchmarkQualificationError(f"passed mismatch for {delta.metric}")
    if receipt.eya_backtest is not None:
        eya = receipt.eya_backtest
        if eya.residual_kwh != _ZERO:
            raise BenchmarkQualificationError(
                "eya_backtest residual_kwh must be exactly zero"
            )
        if eya.predicted_energy_gwh < _ZERO or eya.actual_energy_gwh < _ZERO:
            raise BenchmarkQualificationError(
                "eya_backtest energy values must be non-negative"
            )
        if eya.tolerance_pct < _ZERO:
            raise BenchmarkQualificationError(
                "eya_backtest tolerance_pct must be non-negative"
            )
        exp_eya_abs = eya.actual_energy_gwh - eya.predicted_energy_gwh
        if not math.isclose(
            eya.abs_delta_gwh, exp_eya_abs, rel_tol=1e-9, abs_tol=1e-9
        ):  # arch01: float rounding tolerance
            raise BenchmarkQualificationError("eya_backtest abs_delta_gwh mismatch")
        exp_eya_rel = (
            (abs(exp_eya_abs) / eya.predicted_energy_gwh) * _PCT_SCALE
            if eya.predicted_energy_gwh != _ZERO
            else None
        )
        if exp_eya_rel is None:
            if eya.rel_delta_pct is not None:
                raise BenchmarkQualificationError(
                    "eya_backtest rel_delta_pct must be None when predicted_energy_gwh=0"
                )
        elif eya.rel_delta_pct is None or not math.isclose(
            eya.rel_delta_pct,
            exp_eya_rel,
            rel_tol=1e-9,
            abs_tol=1e-9,  # arch01: float rounding tolerance
        ):
            raise BenchmarkQualificationError("eya_backtest rel_delta_pct mismatch")
        exp_eya_within = (
            (exp_eya_rel <= eya.tolerance_pct)
            if exp_eya_rel is not None
            else (eya.actual_energy_gwh == _ZERO)
        )
        if eya.within_tolerance is not exp_eya_within:
            raise BenchmarkQualificationError("eya_backtest within_tolerance mismatch")
        expected_eya_ok = exp_eya_within
    else:
        expected_eya_ok = True
    expected_all = all(d.passed for d in receipt.deltas) and expected_eya_ok
    if receipt.all_within_tolerance is not expected_all:
        raise BenchmarkQualificationError("all_within_tolerance roll-up mismatch")
    expected_digest = _receipt_digest(receipt.model_dump(mode="json"))
    if not hmac.compare_digest(receipt.receipt_sha256, expected_digest):
        raise BenchmarkQualificationError("receipt_sha256 mismatch")
    return receipt


class ChallengerGateReceipt(BaseModel):
    """Sealed automated challenger-model and PMA gate receipt (#2654)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.mrm.challenger_gate.v1"] = (
        "dutchbay.mrm.challenger_gate.v1"
    )
    benchmark_receipts: tuple[BenchmarkQualificationReceipt, ...]
    pma_register_sha256: str | None = None
    pma_blocking_count: StrictInt = 0
    all_benchmarks_within_tolerance: bool
    passed: bool
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    external_certification_granted: Literal[False] = False
    release_authorized: Literal[False] = False
    receipt_sha256: str

    @field_validator("pma_register_sha256")
    @classmethod
    def _check_opt_hex64(cls, value: str | None) -> str | None:
        if value is not None and not _HEX64_RE.fullmatch(value):
            raise ValueError(
                "pma_register_sha256 must be a 64-character lowercase hex digest"
            )
        return value

    @field_validator("receipt_sha256")
    @classmethod
    def _check_gate_hex64(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError(
                "receipt_sha256 must be a 64-character lowercase hex digest"
            )
        return value

    @field_validator("pma_blocking_count", mode="after")
    @classmethod
    def _check_nonneg_blocking(cls, value: int) -> int:
        if value < 0:
            raise ValueError("pma_blocking_count must be >= 0")
        return value

    @field_validator("all_benchmarks_within_tolerance", "passed", mode="before")
    @classmethod
    def _check_gate_bool(cls, value: Any, info: Any) -> bool:
        if type(value) is not bool:
            raise ValueError(f"{info.field_name} must be a strict bool")
        return value


def evaluate_challenger_gate(
    model_kpis: BenchmarkKpiInputs | Mapping[str, Any],
    *,
    benchmark_ids: Sequence[str] = ("closed_form_annuity_project_10y",),
    config_sha256: str,
    engine_version: str,
    catalog_path: Path = _DEFAULT_CATALOG_PATH,
    eya_backtest: EyaBacktestSummary | None = None,
    pma_register: PmaOverrideRegister | None = None,
) -> ChallengerGateReceipt:
    """Evaluate one or more challenger benchmarks plus optional PMA register."""
    if isinstance(benchmark_ids, (str, bytes, bytearray, Mapping)) or not isinstance(
        benchmark_ids, Sequence
    ):
        raise BenchmarkQualificationError(
            "benchmark_ids must be a non-empty sequence of strings"
        )
    if not benchmark_ids:
        raise BenchmarkQualificationError("benchmark_ids must be non-empty")
    cleaned_ids: list[str] = []
    seen: set[str] = set()
    for bid in benchmark_ids:
        if type(bid) is not str or not bid.strip():
            raise BenchmarkQualificationError(
                f"benchmark_ids entries must be non-empty strings; got {bid!r}"
            )
        clean_bid = bid.strip()
        if clean_bid in seen:
            raise BenchmarkQualificationError(f"duplicate benchmark_id: {clean_bid!r}")
        seen.add(clean_bid)
        cleaned_ids.append(clean_bid)

    receipts = tuple(
        verify_benchmark_qualification_receipt(
            evaluate_benchmark_qualification(
                model_kpis,
                benchmark_id=bid,
                config_sha256=config_sha256,
                engine_version=engine_version,
                catalog_path=catalog_path,
                eya_backtest=eya_backtest,
            )
        )
        for bid in cleaned_ids
    )
    pma_sha: str | None = None
    pma_blocking = 0
    if pma_register is not None:
        try:
            verified_pma = verify_pma_override_register(pma_register)
        except MrmPmaError as exc:
            raise BenchmarkQualificationError(
                f"pma_register failed verification: {exc}"
            ) from exc
        pma_sha = verified_pma.register_sha256
        pma_blocking = len(verified_pma.blocking_pma_ids)

    all_within = all(r.all_within_tolerance for r in receipts)
    passed = all_within and (pma_blocking == 0)
    unsigned = {
        "schema_id": "dutchbay.mrm.challenger_gate.v1",
        "benchmark_receipts": [r.model_dump(mode="json") for r in receipts],
        "pma_register_sha256": pma_sha,
        "pma_blocking_count": pma_blocking,
        "all_benchmarks_within_tolerance": all_within,
        "passed": passed,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "external_certification_granted": False,
        "release_authorized": False,
    }
    return ChallengerGateReceipt(
        benchmark_receipts=receipts,
        pma_register_sha256=pma_sha,
        pma_blocking_count=pma_blocking,
        all_benchmarks_within_tolerance=all_within,
        passed=passed,
        receipt_sha256=_canonical_sha256(unsigned),
    )


def verify_challenger_gate_receipt(
    receipt: ChallengerGateReceipt,
) -> ChallengerGateReceipt:
    """Verify nested benchmark receipts, PMA invariant, HOLD union, and SHA-256."""
    if not isinstance(receipt, ChallengerGateReceipt):
        raise BenchmarkQualificationError(
            "receipt must be a ChallengerGateReceipt instance"
        )
    if not receipt.benchmark_receipts:
        raise BenchmarkQualificationError(
            "challenger gate receipt must contain at least one benchmark receipt"
        )
    if receipt.hold_union != HOLD_UNION:
        raise BenchmarkQualificationError(
            "challenger gate hold_union does not match canonical HOLD_UNION"
        )
    if receipt.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise BenchmarkQualificationError(
            "challenger gate non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
        )
    if (
        receipt.external_certification_granted is not False
        or receipt.release_authorized is not False
    ):
        raise BenchmarkQualificationError(
            "challenger gate authority flags must remain False"
        )
    verified_nested = [
        verify_benchmark_qualification_receipt(br) for br in receipt.benchmark_receipts
    ]
    nested_ids = [br.benchmark_id for br in verified_nested]
    if len(nested_ids) != len(set(nested_ids)):
        raise BenchmarkQualificationError(
            "challenger gate receipt contains duplicate benchmark_id entries"
        )
    if receipt.pma_register_sha256 is None and receipt.pma_blocking_count != 0:
        raise BenchmarkQualificationError(
            "pma_blocking_count must be 0 when pma_register_sha256 is None"
        )
    expected_all = all(br.all_within_tolerance for br in verified_nested)
    if receipt.all_benchmarks_within_tolerance is not expected_all:
        raise BenchmarkQualificationError(
            "all_benchmarks_within_tolerance roll-up mismatch"
        )
    expected_passed = expected_all and (receipt.pma_blocking_count == 0)
    if receipt.passed is not expected_passed:
        raise BenchmarkQualificationError("challenger gate passed roll-up mismatch")
    expected_digest = _receipt_digest(receipt.model_dump(mode="json"))
    if not hmac.compare_digest(receipt.receipt_sha256, expected_digest):
        raise BenchmarkQualificationError("challenger gate receipt_sha256 mismatch")
    return receipt


__all__ = [
    "BenchmarkKpiInputs",
    "BenchmarkQualificationError",
    "BenchmarkQualificationReceipt",
    "ChallengerGateReceipt",
    "EyaBacktestSummary",
    "KpiMetricDelta",
    "evaluate_benchmark_qualification",
    "evaluate_challenger_gate",
    "load_benchmark_catalog",
    "summarize_eya_bridge_receipt",
    "verify_benchmark_qualification_receipt",
    "verify_challenger_gate_receipt",
]
