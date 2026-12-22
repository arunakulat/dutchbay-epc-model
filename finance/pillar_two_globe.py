"""Default-off OECD BEPS Pillar Two (15% GloBE / QDMTT) top-up tax overlay (#2653).

Provides a standalone, default-off overlay computing illustrative OECD BEPS
Pillar Two Global Anti-Base Erosion (GloBE) Effective Tax Rate (ETR),
Substance-Based Income Exclusion (SBIE), Excess Profit, Top-Up Tax, and
Qualified Domestic Minimum Top-Up Tax (QDMTT) vs. IIR/UTPR allocation.

Design guardrails:
- Default-off and non-MNE safe: ``enabled`` and ``mne_threshold_met`` both
  default to ``False`` so domestic single-project SPVs below the EUR 750m
  consolidated group revenue threshold incur zero top-up tax.
- ETR floor disclosure: when ``globe_income > 0`` and ``adjusted_covered_taxes``
  is negative, ``effective_etr_floor = max(0.0, etr_pct)`` caps the simplified
  top-up tax rate at ``minimum_etr_pct`` (it does not model Article 4.1.5
  additional current top-up tax for negative covered taxes).
- Scope limits (screening-level overlay): omits OECD GloBE Art. 4.4.1(e) 15%
  deferred-tax recast (uses ``statutory_cit_rate``), Art. 4.4.4 5-year DTL
  recapture, Art. 3.2.4 QRTC reclassification, and Art. 9.2 transitional SBIE
  phase-down (uses flat post-transition rates). All outputs remain gated behind
  ``tax_advice_verified=False`` and ``HOLD_UNION``.
- Non-authoritative: ``tax_advice_verified``, ``finance_eligible``, and
  ``release_authorized`` remain strictly locked to ``False``, and every result
  carries ``HOLD_UNION`` and ``F5_NON_RELIANCE_NOTICE``.
- KPI-neutral: importing or calling this module never mutates canonical v14
  cashflow, debt sizing, tax, IRR, DSCR, or NPV outputs.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StrictInt, field_validator, model_validator

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.tax_regime_registry import (
    TaxRegimeError,
    TaxScheduleResult,
    verify_tax_schedule_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "finance" / "pillar_two_defaults.yaml"
SCHEMA_ID: Literal["dutchbay.tax.pillar_two_overlay.v1"] = (
    "dutchbay.tax.pillar_two_overlay.v1"
)
DEFAULTS_SCHEMA_ID: Literal["dutchbay.tax.pillar_two_defaults.v1"] = (
    "dutchbay.tax.pillar_two_defaults.v1"
)
_MAX_YAML_BYTES = 65_536  # arch01: technical 64 KiB YAML bootstrap safety cap
_JURISDICTION_RE = re.compile(r"\A[A-Z]{2,6}(?:_[A-Z]{2,6})?\Z")


class PillarTwoOverlayError(ValueError):
    """Raised when Pillar Two overlay configuration, inputs, or closure fail."""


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


def _check_finite_float(
    value: Any,
    *,
    field_name: str,
    allow_negative: bool = False,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{field_name} must be a finite number (bool/string rejected), got {value!r}"
        )
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{field_name} overflows float range: {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    if strictly_positive and number <= 0.0:
        raise ValueError(f"{field_name} must be strictly positive, got {value!r}")
    if not allow_negative and number < 0.0:
        raise ValueError(f"{field_name} must be non-negative, got {value!r}")
    return 0.0 if number == 0.0 else number


def _check_strict_bool(value: Any, *, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a strict bool, got {value!r}")
    return value


def _check_locked_false(value: Any, *, field_name: str) -> Literal[False]:
    flag = _check_strict_bool(value, field_name=field_name)
    if flag is not False:
        raise ValueError(f"{field_name} must remain strictly False")
    return False


def _require_finite(value: float, *, label: str) -> float:
    if not math.isfinite(value):
        raise PillarTwoOverlayError(f"non-finite {label}: {value!r}")
    return value


def _safe_fsum(values: Iterable[float], *, label: str) -> float:
    try:
        total = math.fsum(values)
    except OverflowError as exc:
        raise PillarTwoOverlayError(f"overflow computing {label}") from exc
    return _require_finite(total, label=label)


def _safe_float(value: Any, *, label: str) -> float:
    try:
        number = float(value)
    except OverflowError as exc:
        raise PillarTwoOverlayError(f"overflow converting {label} to float") from exc
    return _require_finite(number, label=label)


def _read_yaml_mapping(path: Path, *, label: str) -> dict[str, Any]:
    target = Path(path)
    if target.is_symlink():
        raise PillarTwoOverlayError(f"{label} must not be a symlink: {target}")
    if not target.is_file():
        raise PillarTwoOverlayError(
            f"{label} must be an existing regular file: {target}"
        )
    size = target.stat().st_size
    if size > _MAX_YAML_BYTES:
        raise PillarTwoOverlayError(
            f"{label} exceeds {_MAX_YAML_BYTES} byte limit ({size} bytes): {target}"
        )
    try:
        raw_text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise PillarTwoOverlayError(f"{label} is not valid UTF-8: {target}") from exc
    try:
        data = yaml.load(raw_text, Loader=_UniqueSafeLoader)  # nosec B506
    except yaml.YAMLError as exc:
        raise PillarTwoOverlayError(f"{label} contains invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise PillarTwoOverlayError(f"{label} must be a YAML mapping: {target}")
    return data


class PillarTwoDefaults(BaseModel):
    """Config-first OECD BEPS Pillar Two defaults and validation bounds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.tax.pillar_two_defaults.v1"] = DEFAULTS_SCHEMA_ID
    default_minimum_etr_pct: float
    default_sbie_payroll_rate_pct: float
    default_sbie_tangible_asset_rate_pct: float
    mne_revenue_threshold_eur_m: float
    min_minimum_etr_pct: float
    max_minimum_etr_pct: float
    min_sbie_rate_pct: float
    max_sbie_rate_pct: float
    percent_divisor: float
    closure_tolerance: float
    max_yaml_bytes: StrictInt

    @field_validator(
        "default_minimum_etr_pct",
        "default_sbie_payroll_rate_pct",
        "default_sbie_tangible_asset_rate_pct",
        "mne_revenue_threshold_eur_m",
        "min_minimum_etr_pct",
        "max_minimum_etr_pct",
        "min_sbie_rate_pct",
        "max_sbie_rate_pct",
        "percent_divisor",
        "closure_tolerance",
        mode="before",
    )
    @classmethod
    def _validate_float_field(cls, value: Any, info: Any) -> float:
        positive = str(info.field_name) in {
            "mne_revenue_threshold_eur_m",
            "percent_divisor",
            "closure_tolerance",
        }
        return _check_finite_float(
            value,
            field_name=str(info.field_name),
            allow_negative=False,
            strictly_positive=positive,
        )

    @model_validator(mode="after")
    def _validate_bounds(self) -> PillarTwoDefaults:
        if self.max_minimum_etr_pct < self.min_minimum_etr_pct:
            raise ValueError("invalid minimum ETR bounds in defaults YAML")
        if not (
            self.min_minimum_etr_pct
            <= self.default_minimum_etr_pct
            <= self.max_minimum_etr_pct
        ):
            raise ValueError("default_minimum_etr_pct outside configured bounds")
        if self.max_sbie_rate_pct < self.min_sbie_rate_pct:
            raise ValueError("invalid SBIE rate bounds in defaults YAML")
        if not (
            self.min_sbie_rate_pct
            <= self.default_sbie_payroll_rate_pct
            <= self.max_sbie_rate_pct
        ):
            raise ValueError("default_sbie_payroll_rate_pct outside configured bounds")
        if not (
            self.min_sbie_rate_pct
            <= self.default_sbie_tangible_asset_rate_pct
            <= self.max_sbie_rate_pct
        ):
            raise ValueError(
                "default_sbie_tangible_asset_rate_pct outside configured bounds"
            )
        if self.max_yaml_bytes < 1 or self.max_yaml_bytes > _MAX_YAML_BYTES:
            raise ValueError("max_yaml_bytes out of supported range")
        return self


def load_pillar_two_defaults(
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> PillarTwoDefaults:
    """Load and validate OECD BEPS Pillar Two defaults from YAML."""
    raw = _read_yaml_mapping(config_path, label="Pillar Two defaults config")
    try:
        return PillarTwoDefaults.model_validate(raw)
    except ValueError as exc:
        raise PillarTwoOverlayError(str(exc)) from exc


_DEFAULT_CONFIG = load_pillar_two_defaults()


class PillarTwoGlobeOverlaySpec(BaseModel):
    """Typed, immutable configuration for the default-off Pillar Two overlay."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    mne_threshold_met: bool = False
    jurisdiction_code: str
    minimum_etr_pct: float = _DEFAULT_CONFIG.default_minimum_etr_pct
    sbie_payroll_rate_pct: float = _DEFAULT_CONFIG.default_sbie_payroll_rate_pct
    sbie_tangible_asset_rate_pct: float = (
        _DEFAULT_CONFIG.default_sbie_tangible_asset_rate_pct
    )
    qdmtt_enabled: bool = True
    tax_advice_verified: Literal[False] = False
    finance_eligible: Literal[False] = False
    release_authorized: Literal[False] = False

    @field_validator("enabled", "mne_threshold_met", "qdmtt_enabled", mode="before")
    @classmethod
    def _validate_bool_fields(cls, value: Any, info: Any) -> bool:
        return _check_strict_bool(value, field_name=str(info.field_name))

    @field_validator(
        "tax_advice_verified", "finance_eligible", "release_authorized", mode="before"
    )
    @classmethod
    def _validate_locked_false(cls, value: Any, info: Any) -> Literal[False]:
        return _check_locked_false(value, field_name=str(info.field_name))

    @field_validator("jurisdiction_code", mode="before")
    @classmethod
    def _validate_jurisdiction(cls, value: Any) -> str:
        if type(value) is not str or not _JURISDICTION_RE.fullmatch(value):
            raise ValueError(
                "jurisdiction_code must match ^[A-Z]{2,6}(?:_[A-Z]{2,6})?$, "
                f"got {value!r}"
            )
        return value

    @field_validator("minimum_etr_pct", mode="before")
    @classmethod
    def _validate_min_etr(cls, value: Any) -> float:
        rate = _check_finite_float(value, field_name="minimum_etr_pct")
        if not (
            _DEFAULT_CONFIG.min_minimum_etr_pct
            <= rate
            <= _DEFAULT_CONFIG.max_minimum_etr_pct
        ):
            raise ValueError(
                f"minimum_etr_pct must be in [{_DEFAULT_CONFIG.min_minimum_etr_pct}, "
                f"{_DEFAULT_CONFIG.max_minimum_etr_pct}], got {value!r}"
            )
        return rate

    @field_validator(
        "sbie_payroll_rate_pct", "sbie_tangible_asset_rate_pct", mode="before"
    )
    @classmethod
    def _validate_sbie_rates(cls, value: Any, info: Any) -> float:
        rate = _check_finite_float(value, field_name=str(info.field_name))
        if not (
            _DEFAULT_CONFIG.min_sbie_rate_pct
            <= rate
            <= _DEFAULT_CONFIG.max_sbie_rate_pct
        ):
            raise ValueError(
                f"{info.field_name} must be in [{_DEFAULT_CONFIG.min_sbie_rate_pct}, "
                f"{_DEFAULT_CONFIG.max_sbie_rate_pct}], got {value!r}"
            )
        return rate


class PillarTwoAnnualInput(BaseModel):
    """Single-year GloBE income, covered taxes, and substance inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    year: StrictInt
    globe_income: float
    adjusted_covered_taxes: float
    eligible_payroll: float = 0.0
    eligible_tangible_assets: float = 0.0
    pre_topup_cfads: float | None = None

    @field_validator("year", mode="after")
    @classmethod
    def _validate_year(cls, value: int) -> int:
        if value < 1:
            raise ValueError(f"year must be >= 1, got {value}")
        return value

    @field_validator("globe_income", "adjusted_covered_taxes", mode="before")
    @classmethod
    def _validate_signed(cls, value: Any, info: Any) -> float:
        return _check_finite_float(
            value, field_name=str(info.field_name), allow_negative=True
        )

    @field_validator("eligible_payroll", "eligible_tangible_assets", mode="before")
    @classmethod
    def _validate_non_negative(cls, value: Any, info: Any) -> float:
        return _check_finite_float(
            value, field_name=str(info.field_name), allow_negative=False
        )

    @field_validator("pre_topup_cfads", mode="before")
    @classmethod
    def _validate_cfads(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _check_finite_float(
            value, field_name="pre_topup_cfads", allow_negative=True
        )


class PillarTwoAnnualRow(BaseModel):
    """Computed annual Pillar Two GloBE/QDMTT top-up tax breakdown row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    year: StrictInt
    globe_income: float
    adjusted_covered_taxes: float
    eligible_payroll: float
    eligible_tangible_assets: float
    sbie_carveout: float
    excess_profit: float
    etr_pct: float | None
    topup_tax_rate_pct: float
    topup_tax: float
    qdmtt_payable: float
    iir_utpr_payable: float
    pre_topup_cfads: float | None
    post_topup_cfads: float | None


class PillarTwoOverlayResult(BaseModel):
    """Aggregated result of :func:`evaluate_pillar_two_overlay`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.tax.pillar_two_overlay.v1"] = SCHEMA_ID
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    jurisdiction_code: str
    active: bool
    qdmtt_enabled: bool
    minimum_etr_pct: float
    tax_advice_verified: Literal[False] = False
    finance_eligible: Literal[False] = False
    release_authorized: Literal[False] = False
    total_globe_income: float
    total_covered_taxes: float
    total_sbie_carveout: float
    total_excess_profit: float
    total_topup_tax: float
    total_qdmtt_payable: float
    total_iir_utpr_payable: float
    weighted_pre_topup_etr_pct: float | None
    weighted_post_topup_etr_pct: float | None
    total_pre_topup_cfads: float | None
    total_post_topup_cfads: float | None
    rows: tuple[PillarTwoAnnualRow, ...]


def evaluate_pillar_two_overlay(
    spec: PillarTwoGlobeOverlaySpec,
    annual_inputs: Sequence[PillarTwoAnnualInput],
    *,
    defaults: PillarTwoDefaults | None = None,
) -> PillarTwoOverlayResult:
    """Evaluate OECD BEPS Pillar Two GloBE/QDMTT top-up tax across annual rows.

    When either ``spec.enabled`` or ``spec.mne_threshold_met`` is ``False``, the
    overlay is inactive: ``topup_tax``, ``qdmtt_payable``, and ``iir_utpr_payable``
    are ``0.0`` and ``post_topup_cfads`` equals ``pre_topup_cfads`` identically.

    When active and ``globe_income > 0``, ``effective_etr_floor = max(0.0, etr_pct)``
    floors negative ETRs at 0% so ``topup_tax_rate_pct`` is capped at
    ``spec.minimum_etr_pct``.
    """
    if not isinstance(spec, PillarTwoGlobeOverlaySpec):
        raise PillarTwoOverlayError(
            f"spec must be a PillarTwoGlobeOverlaySpec, got {type(spec).__name__}"
        )
    if isinstance(annual_inputs, (str, bytes, bytearray, Mapping)) or not isinstance(
        annual_inputs, Sequence
    ):
        raise PillarTwoOverlayError(
            "annual_inputs must be a sequence of PillarTwoAnnualInput"
        )
    if not annual_inputs:
        raise PillarTwoOverlayError("annual_inputs must be non-empty")
    cfg = defaults if defaults is not None else _DEFAULT_CONFIG
    if not isinstance(cfg, PillarTwoDefaults):
        raise PillarTwoOverlayError(
            f"defaults must be PillarTwoDefaults, got {type(cfg).__name__}"
        )

    seen_years: set[int] = set()
    cfads_present_flags: set[bool] = set()
    for idx, item in enumerate(annual_inputs):
        if not isinstance(item, PillarTwoAnnualInput):
            raise PillarTwoOverlayError(
                f"annual_inputs[{idx}] must be a PillarTwoAnnualInput, "
                f"got {type(item).__name__}"
            )
        if item.year in seen_years:
            raise PillarTwoOverlayError(f"duplicate year in annual_inputs: {item.year}")
        seen_years.add(item.year)
        cfads_present_flags.add(item.pre_topup_cfads is not None)
    if len(cfads_present_flags) > 1:
        raise PillarTwoOverlayError(
            "pre_topup_cfads must be either provided for all rows or None for all rows"
        )

    active = spec.enabled and spec.mne_threshold_met
    has_cfads = True in cfads_present_flags
    pct_div = cfg.percent_divisor
    payroll_rate = spec.sbie_payroll_rate_pct / pct_div
    asset_rate = spec.sbie_tangible_asset_rate_pct / pct_div

    rows: list[PillarTwoAnnualRow] = []
    for item in annual_inputs:
        sbie = _safe_fsum(
            (
                item.eligible_payroll * payroll_rate,
                item.eligible_tangible_assets * asset_rate,
            ),
            label=f"row[{item.year}].sbie_carveout",
        )
        if not active or item.globe_income <= 0.0:
            etr_pct: float | None = (
                None
                if item.globe_income <= 0.0
                else _require_finite(
                    (item.adjusted_covered_taxes / item.globe_income) * pct_div,
                    label=f"row[{item.year}].etr_pct",
                )
            )
            excess_profit = 0.0
            topup_rate_pct = 0.0
            topup_tax = 0.0
        else:
            etr_pct = _require_finite(
                (item.adjusted_covered_taxes / item.globe_income) * pct_div,
                label=f"row[{item.year}].etr_pct",
            )
            effective_etr_floor = max(0.0, etr_pct)
            topup_rate_pct = max(0.0, spec.minimum_etr_pct - effective_etr_floor)
            excess_profit = _require_finite(
                max(0.0, item.globe_income - sbie),
                label=f"row[{item.year}].excess_profit",
            )
            topup_tax = _require_finite(
                excess_profit * (topup_rate_pct / pct_div),
                label=f"row[{item.year}].topup_tax",
            )

        qdmtt = topup_tax if (active and spec.qdmtt_enabled) else 0.0
        iir_utpr = topup_tax if (active and not spec.qdmtt_enabled) else 0.0
        post_cfads = (
            None
            if item.pre_topup_cfads is None
            else _require_finite(
                item.pre_topup_cfads - topup_tax,
                label=f"row[{item.year}].post_topup_cfads",
            )
        )
        rows.append(
            PillarTwoAnnualRow(
                year=item.year,
                globe_income=item.globe_income,
                adjusted_covered_taxes=item.adjusted_covered_taxes,
                eligible_payroll=item.eligible_payroll,
                eligible_tangible_assets=item.eligible_tangible_assets,
                sbie_carveout=sbie if active else 0.0,
                excess_profit=excess_profit,
                etr_pct=etr_pct,
                topup_tax_rate_pct=topup_rate_pct,
                topup_tax=topup_tax,
                qdmtt_payable=qdmtt,
                iir_utpr_payable=iir_utpr,
                pre_topup_cfads=item.pre_topup_cfads,
                post_topup_cfads=post_cfads,
            )
        )

    total_globe_income = _safe_fsum(
        (r.globe_income for r in rows), label="total_globe_income"
    )
    total_covered_taxes = _safe_fsum(
        (r.adjusted_covered_taxes for r in rows), label="total_covered_taxes"
    )
    total_sbie = _safe_fsum(
        (r.sbie_carveout for r in rows), label="total_sbie_carveout"
    )
    total_excess = _safe_fsum(
        (r.excess_profit for r in rows), label="total_excess_profit"
    )
    total_topup = _safe_fsum((r.topup_tax for r in rows), label="total_topup_tax")
    total_qdmtt = _safe_fsum(
        (r.qdmtt_payable for r in rows), label="total_qdmtt_payable"
    )
    total_iir_utpr = _safe_fsum(
        (r.iir_utpr_payable for r in rows), label="total_iir_utpr_payable"
    )

    tol = cfg.closure_tolerance * max(1.0, total_topup)
    if abs((total_qdmtt + total_iir_utpr) - total_topup) > tol:
        raise PillarTwoOverlayError(
            "Pillar Two QDMTT + IIR/UTPR allocation closure mismatch"
        )

    pos_rows = [r for r in rows if r.globe_income > 0.0]
    if pos_rows:
        pos_income = _safe_fsum(
            (r.globe_income for r in pos_rows), label="positive_globe_income"
        )
        pos_covered = _safe_fsum(
            (r.adjusted_covered_taxes for r in pos_rows),
            label="positive_covered_taxes",
        )
        pos_topup = _safe_fsum(
            (r.topup_tax for r in pos_rows), label="positive_topup_tax"
        )
        weighted_pre: float | None = _require_finite(
            (pos_covered / pos_income) * pct_div,
            label="weighted_pre_topup_etr_pct",
        )
        weighted_post: float | None = _require_finite(
            (
                _safe_fsum((pos_covered, pos_topup), label="pos_covered_plus_topup")
                / pos_income
            )
            * pct_div,
            label="weighted_post_topup_etr_pct",
        )
    else:
        weighted_pre = None
        weighted_post = None

    total_pre_cfads: float | None = (
        _safe_fsum(
            (r.pre_topup_cfads for r in rows if r.pre_topup_cfads is not None),
            label="total_pre_topup_cfads",
        )
        if has_cfads
        else None
    )
    total_post_cfads: float | None = (
        _safe_fsum(
            (r.post_topup_cfads for r in rows if r.post_topup_cfads is not None),
            label="total_post_topup_cfads",
        )
        if has_cfads
        else None
    )

    return PillarTwoOverlayResult(
        jurisdiction_code=spec.jurisdiction_code,
        active=active,
        qdmtt_enabled=spec.qdmtt_enabled,
        minimum_etr_pct=spec.minimum_etr_pct,
        total_globe_income=total_globe_income,
        total_covered_taxes=total_covered_taxes,
        total_sbie_carveout=total_sbie,
        total_excess_profit=total_excess,
        total_topup_tax=total_topup,
        total_qdmtt_payable=total_qdmtt,
        total_iir_utpr_payable=total_iir_utpr,
        weighted_pre_topup_etr_pct=weighted_pre,
        weighted_post_topup_etr_pct=weighted_post,
        total_pre_topup_cfads=total_pre_cfads,
        total_post_topup_cfads=total_post_cfads,
        rows=tuple(rows),
    )


def _validate_year_mapping(
    mapping: Mapping[int, float] | None,
    *,
    label: str,
    valid_years: set[int],
    require_complete: bool = False,
) -> dict[int, float] | None:
    if mapping is None:
        return None
    if not isinstance(mapping, Mapping):
        raise PillarTwoOverlayError(f"{label} must be a mapping of year -> amount")
    out: dict[int, float] = {}
    for yr, val in mapping.items():
        if type(yr) is not int:
            raise PillarTwoOverlayError(f"{label} keys must be strict ints, got {yr!r}")
        if yr not in valid_years:
            raise PillarTwoOverlayError(
                f"{label} contains unknown year {yr} not present in schedule"
            )
        out[yr] = _check_finite_float(
            val, field_name=f"{label}[{yr}]", allow_negative=require_complete
        )
    if require_complete and set(out) != valid_years:
        missing = sorted(valid_years - set(out))
        raise PillarTwoOverlayError(f"{label} missing schedule years: {missing}")
    return out


def evaluate_tax_schedule_pillar_two(
    schedule: TaxScheduleResult,
    spec: PillarTwoGlobeOverlaySpec,
    *,
    eligible_payroll_by_year: Mapping[int, float] | None = None,
    eligible_tangible_assets_by_year: Mapping[int, float] | None = None,
    pre_topup_cfads_by_year: Mapping[int, float] | None = None,
    defaults: PillarTwoDefaults | None = None,
) -> PillarTwoOverlayResult:
    """Bridge a sealed ``TaxScheduleResult`` into the Pillar Two GloBE overlay."""
    if not isinstance(schedule, TaxScheduleResult):
        raise PillarTwoOverlayError(
            f"schedule must be a TaxScheduleResult, got {type(schedule).__name__}"
        )
    try:
        verified = verify_tax_schedule_result(schedule)
    except TaxRegimeError as exc:
        raise PillarTwoOverlayError(
            f"TaxScheduleResult failed seal/integrity verification: {exc}"
        ) from exc
    if not verified.annual_rows:
        raise PillarTwoOverlayError("schedule.annual_rows must be non-empty")
    valid_years = {row.year for row in verified.annual_rows}
    payroll_map = _validate_year_mapping(
        eligible_payroll_by_year,
        label="eligible_payroll_by_year",
        valid_years=valid_years,
    )
    assets_map = _validate_year_mapping(
        eligible_tangible_assets_by_year,
        label="eligible_tangible_assets_by_year",
        valid_years=valid_years,
    )
    cfads_map = _validate_year_mapping(
        pre_topup_cfads_by_year,
        label="pre_topup_cfads_by_year",
        valid_years=valid_years,
        require_complete=True,
    )

    annual_inputs = [
        PillarTwoAnnualInput(
            year=row.year,
            globe_income=_safe_float(
                row.ebitda - row.book_depreciation - row.interest_expense,
                label=f"schedule[{row.year}].globe_income",
            ),
            adjusted_covered_taxes=_safe_float(
                row.cash_tax_payable + row.deferred_tax_movement,
                label=f"schedule[{row.year}].adjusted_covered_taxes",
            ),
            eligible_payroll=payroll_map.get(row.year, 0.0) if payroll_map else 0.0,
            eligible_tangible_assets=(
                assets_map.get(row.year, 0.0) if assets_map else 0.0
            ),
            pre_topup_cfads=cfads_map[row.year] if cfads_map is not None else None,
        )
        for row in verified.annual_rows
    ]
    return evaluate_pillar_two_overlay(spec, annual_inputs, defaults=defaults)


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULTS_SCHEMA_ID",
    "SCHEMA_ID",
    "PillarTwoAnnualInput",
    "PillarTwoAnnualRow",
    "PillarTwoDefaults",
    "PillarTwoGlobeOverlaySpec",
    "PillarTwoOverlayError",
    "PillarTwoOverlayResult",
    "evaluate_pillar_two_overlay",
    "evaluate_tax_schedule_pillar_two",
    "load_pillar_two_defaults",
]
