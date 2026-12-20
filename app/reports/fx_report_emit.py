"""Standalone read-only post-run FX exposure, curve, and regime emitter (#2632).

Projects already-computed pipeline FX outputs (or derives them read-only via
``analytics.fx.fx_builder`` when absent), calibrates the historical USD/LKR
regime summary strictly from the offline pinned BIS vintage + SHA-256 sidecar
(never touching the network), enforces ``LKR`` as the primary revenue numéraire
(``docs/CURRENCY_NUMERAIRE_DECISION.md``), and writes a paired tamper-evident
JSON report and sibling receipt preserving the active HOLD union, F-5
non-reliance notice, and false tranche-admission / release flags.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import math
import re
from collections.abc import Mapping, Sequence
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

from analytics.fx.fx_builder import (
    _resolve_scenario_spot,
    compute_fx_curve,
    compute_fx_risk_profile,
    compute_fx_structured_block,
)
from analytics.fx.fx_calibration import calibrate_fx, long_run_depreciation_band
from analytics.fx.fx_contracts import FXCurveOutput, FXRiskProfile, FXStructuredBlock
from analytics.fx.fx_fetch import default_fx_lkr_per_usd
from analytics.fx.fx_history import FXHistorySeries, load_pinned_history
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION, run_identity
from analytics.run_manifest import config_sha256
from analytics.yield_consistency import (
    YieldConsistencyError,
    validate_hex64,
    write_regular_file_bytes,
)

DEFAULT_FX_REPORT_NAME = "fx_report.json"
DEFAULT_FX_RECEIPT_NAME = "fx_report.receipt.json"
FX_REPORT_SCHEMA_ID = "dutchbay.fx_report.v1"
FX_RECEIPT_SCHEMA_ID = "dutchbay.fx_report_receipt.v1"
CANONICAL_NUMERAIRE = "LKR"

_ISO4217_RE = re.compile(r"^[A-Z]{3}$")
_PCT_SCALE: float = 100.0  # arch01: decimal fraction to percentage scaling
_SHARE_SUM_TOL: float = 1e-6  # arch01: floating-point share-sum tolerance
_SHARE_FIELDS: tuple[str, ...] = (
    "capex_share_pct",
    "opex_share_pct",
    "revenue_share_pct",
    "debt_share_pct",
)
_VALID_STRATEGIES = frozenset({"natural_hedge", "fixed_ccy", "hedged", "blended"})
_FXStrategy = Literal["natural_hedge", "fixed_ccy", "hedged", "blended"]


class FXReportEmitError(ValueError):
    """Raised when FX report inputs, numéraire checks, or receipts fail validation."""


def _is_finite_real(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _require_finite_float(value: Any, label: str) -> float:
    if not _is_finite_real(value):
        raise FXReportEmitError(f"{label} must be a finite non-boolean number")
    return float(value)


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FXReportEmitError(f"{label} must be a non-empty string")
    return value


def _check_hex64(value: Any, label: str) -> str:
    try:
        return validate_hex64(value, label)
    except YieldConsistencyError as exc:
        raise FXReportEmitError(str(exc)) from exc


def _normalize_mapping_tree(value: Any) -> Any:
    """Recursively convert Mapping/Sequence/dataclass containers to plain dict/list."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _normalize_mapping_tree(dataclasses.asdict(value))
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
        raise FXReportEmitError(
            f"payload cannot be serialized as strict canonical JSON: {exc}"
        ) from exc
    return hashlib.sha256(raw).hexdigest()


def _digest_excluding(payload: Mapping[str, Any], field_name: str) -> str:
    return _canonical_json_sha256({k: v for k, v in payload.items() if k != field_name})


def _validate_iso4217(value: str, label: str = "currency_code") -> str:
    if not _ISO4217_RE.fullmatch(value):
        raise ValueError(f"{label} must be a 3-letter uppercase ISO-4217 code")
    return value


class CurrencyExposureRow(BaseModel):
    """Per-currency share, principal/revenue USD-equivalent, and mismatch row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    currency_code: StrictStr
    capex_share_pct: float
    opex_share_pct: float
    revenue_share_pct: float
    debt_share_pct: float
    debt_principal_usd_equiv: float
    year1_revenue_usd_equiv: float
    net_mismatch_usd: float

    @field_validator("currency_code")
    @classmethod
    def _check_ccy(cls, value: str) -> str:
        return _validate_iso4217(value)

    @field_validator(
        "capex_share_pct",
        "opex_share_pct",
        "revenue_share_pct",
        "debt_share_pct",
        "debt_principal_usd_equiv",
        "year1_revenue_usd_equiv",
        "net_mismatch_usd",
        mode="before",
    )
    @classmethod
    def _check_finite(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("exposure numeric field must be finite and non-boolean")
        return float(value)

    @model_validator(mode="after")
    def _check_bounds(self) -> CurrencyExposureRow:
        for field_name in _SHARE_FIELDS:
            val = getattr(self, field_name)
            if not 0.0 <= val <= _PCT_SCALE:
                raise ValueError(f"{field_name} must be in [0, 100]")
        if self.debt_principal_usd_equiv < 0.0:
            raise ValueError("debt_principal_usd_equiv must be non-negative")
        if self.year1_revenue_usd_equiv < 0.0:
            raise ValueError("year1_revenue_usd_equiv must be non-negative")
        return self


class CalibratedRegimeSummary(BaseModel):
    """Offline pinned-vintage historical USD/LKR drift, volatility, and crisis summary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pinned_spot_lkr_per_usd: float
    provider: StrictStr
    frequency: StrictStr
    n_observations: StrictInt
    date_range: tuple[StrictStr, StrictStr]
    long_run_drift_annual: float
    annual_depr: float
    crisis_prob: float
    crisis_log_shift: float
    sigma_normal_1y: float
    sigma_crisis_1y: float
    depreciation_band_95_low: float
    depreciation_band_95_high: float

    @field_validator(
        "pinned_spot_lkr_per_usd",
        "long_run_drift_annual",
        "annual_depr",
        "crisis_prob",
        "crisis_log_shift",
        "sigma_normal_1y",
        "sigma_crisis_1y",
        "depreciation_band_95_low",
        "depreciation_band_95_high",
        mode="before",
    )
    @classmethod
    def _check_finite(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("regime numeric field must be finite and non-boolean")
        return float(value)

    @field_validator("provider", "frequency")
    @classmethod
    def _check_non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("regime metadata field must be non-empty")
        return value

    @model_validator(mode="after")
    def _check_bounds(self) -> CalibratedRegimeSummary:
        if self.pinned_spot_lkr_per_usd <= 0.0:
            raise ValueError("pinned_spot_lkr_per_usd must be positive")
        if self.n_observations < 2:
            raise ValueError("n_observations must be >= 2")
        if not 0.0 <= self.crisis_prob <= 1.0:
            raise ValueError("crisis_prob must be in [0, 1]")
        if self.sigma_normal_1y < 0.0 or self.sigma_crisis_1y < 0.0:
            raise ValueError("sigma values must be non-negative")
        return self


class FXReportPayload(BaseModel):
    """Tamper-evident standalone FX exposure, curve, and calibrated regime report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.fx_report.v1"] = "dutchbay.fx_report.v1"
    config_sha256: StrictStr
    run_manifest_sha256: StrictStr
    engine_version: StrictStr
    git_sha: StrictStr
    numeraire_currency: StrictStr
    reporting_currency: StrictStr
    start_spot_lkr_per_usd: float
    fx_strategy: _FXStrategy
    hedging_coverage_pct: float
    fx_match_ratio_pct: float
    fx_block_digest_sha256: StrictStr
    fx_curve_years: tuple[StrictInt, ...]
    fx_curve_lkr_per_usd: tuple[float, ...]
    var_95_usd_million: float
    cvar_95_usd_million: float
    debt_concentration_hhi: float
    currency_exposures: tuple[CurrencyExposureRow, ...]
    calibrated_regime_summary: CalibratedRegimeSummary
    report_sha256: StrictStr
    hold_union: tuple[StrictStr, ...] = HOLD_UNION
    non_reliance_notice: StrictStr = F5_NON_RELIANCE_NOTICE
    f5_02_native_tranche_terms_admitted: Literal[False] = False
    release_authorized: Literal[False] = False

    @field_validator(
        "config_sha256",
        "run_manifest_sha256",
        "fx_block_digest_sha256",
        "report_sha256",
    )
    @classmethod
    def _check_digest(cls, value: str) -> str:
        return _check_hex64(value, "digest")

    @field_validator("engine_version", "git_sha")
    @classmethod
    def _check_identity_str(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("identity string must be non-empty")
        return value

    @field_validator("numeraire_currency", "reporting_currency")
    @classmethod
    def _check_iso(cls, value: str) -> str:
        return _validate_iso4217(value)

    @field_validator(
        "start_spot_lkr_per_usd",
        "hedging_coverage_pct",
        "fx_match_ratio_pct",
        "var_95_usd_million",
        "cvar_95_usd_million",
        "debt_concentration_hhi",
        mode="before",
    )
    @classmethod
    def _check_finite_scalars(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("report numeric field must be finite and non-boolean")
        return float(value)

    @field_validator("fx_curve_lkr_per_usd", mode="before")
    @classmethod
    def _check_curve_values(cls, value: Any) -> tuple[float, ...]:
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise ValueError("fx_curve_lkr_per_usd must be a sequence")
        out: list[float] = []
        for item in value:
            if not _is_finite_real(item):
                raise ValueError("fx_curve_lkr_per_usd entries must be finite floats")
            val = float(item)
            if val <= 0.0:
                raise ValueError("fx_curve_lkr_per_usd entries must be positive")
            out.append(val)
        return tuple(out)

    @model_validator(mode="after")
    def _check_report_invariants(self) -> FXReportPayload:
        if self.numeraire_currency != CANONICAL_NUMERAIRE:
            raise ValueError(f"numeraire_currency must equal {CANONICAL_NUMERAIRE!r}")
        if self.start_spot_lkr_per_usd <= 0.0:
            raise ValueError("start_spot_lkr_per_usd must be positive")
        if not 0.0 <= self.hedging_coverage_pct <= _PCT_SCALE:
            raise ValueError("hedging_coverage_pct must be in [0, 100]")
        if not 0.0 <= self.fx_match_ratio_pct <= _PCT_SCALE:
            raise ValueError("fx_match_ratio_pct must be in [0, 100]")
        if len(self.fx_curve_years) != len(self.fx_curve_lkr_per_usd):
            raise ValueError(
                "fx_curve_years and fx_curve_lkr_per_usd must have equal length"
            )
        if self.var_95_usd_million < 0.0:
            raise ValueError("var_95_usd_million must be non-negative")
        if self.cvar_95_usd_million < self.var_95_usd_million:
            raise ValueError("cvar_95_usd_million must be >= var_95_usd_million")
        if not 0.0 <= self.debt_concentration_hhi <= 1.0:
            raise ValueError("debt_concentration_hhi must be in [0, 1]")
        if not self.currency_exposures:
            raise ValueError("currency_exposures must be non-empty")
        codes = [row.currency_code for row in self.currency_exposures]
        if len(codes) != len(set(codes)):
            raise ValueError("currency_exposures must have unique currency codes")
        if codes != sorted(codes):
            raise ValueError("currency_exposures must be sorted by currency_code")
        for field_name in _SHARE_FIELDS:
            total = sum(getattr(row, field_name) for row in self.currency_exposures)
            if not (
                math.isclose(total, 0.0, abs_tol=_SHARE_SUM_TOL)
                or math.isclose(total, _PCT_SCALE, abs_tol=_SHARE_SUM_TOL)
            ):
                raise ValueError(
                    f"{field_name} sum must be 0 or 100 (within {_SHARE_SUM_TOL}); "
                    f"got {total}"
                )
        return self


class FXReportReceipt(BaseModel):
    """Detached tamper-evident receipt paired to ``fx_report.json``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.fx_report_receipt.v1"] = (
        "dutchbay.fx_report_receipt.v1"
    )
    config_sha256: StrictStr
    run_manifest_sha256: StrictStr
    fx_block_digest_sha256: StrictStr
    report_sha256: StrictStr
    numeraire_currency: StrictStr
    reporting_currency: StrictStr
    receipt_sha256: StrictStr
    hold_union: tuple[StrictStr, ...] = HOLD_UNION
    non_reliance_notice: StrictStr = F5_NON_RELIANCE_NOTICE
    f5_02_native_tranche_terms_admitted: Literal[False] = False
    release_authorized: Literal[False] = False

    @field_validator(
        "config_sha256",
        "run_manifest_sha256",
        "fx_block_digest_sha256",
        "report_sha256",
        "receipt_sha256",
    )
    @classmethod
    def _check_digest(cls, value: str) -> str:
        return _check_hex64(value, "digest")

    @field_validator("numeraire_currency", "reporting_currency")
    @classmethod
    def _check_iso(cls, value: str) -> str:
        return _validate_iso4217(value)


def _enforce_lkr_numeraire(scenario_config: Mapping[str, Any]) -> None:
    ppa = scenario_config.get("ppa")
    if isinstance(ppa, Mapping) and ppa.get("primary_currency") is not None:
        primary = ppa["primary_currency"]
        if not isinstance(primary, str) or primary != CANONICAL_NUMERAIRE:
            raise FXReportEmitError(
                f"ppa.primary_currency must be {CANONICAL_NUMERAIRE!r} per "
                f"docs/CURRENCY_NUMERAIRE_DECISION.md; got {primary!r}"
            )


def _resolve_fx_components(
    result: Mapping[str, Any], scenario_config: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    scen_res = result.get("scenario_result")
    scen_map: Mapping[str, Any] = scen_res if isinstance(scen_res, Mapping) else {}
    raw_block = scen_map.get("fx_block")
    raw_curve = scen_map.get("fx_curve")
    raw_risk = scen_map.get("fx_risk_profile")

    debt_res = result.get("debt_result")
    debt_map: Mapping[str, Any] = debt_res if isinstance(debt_res, Mapping) else {}
    raw_rows = result.get("annual_rows")
    rows_seq: Sequence[Mapping[str, Any]] = (
        raw_rows
        if isinstance(raw_rows, Sequence) and not isinstance(raw_rows, (str, bytes))
        else ()
    )

    fx_block_obj: FXStructuredBlock | None = None
    fx_curve_obj: FXCurveOutput | None = None
    try:
        if raw_block is None:
            fx_block_obj = compute_fx_structured_block(
                config=scenario_config,
                debt_result=debt_map,
                annual_rows=rows_seq,
            )
            block_dict = _normalize_mapping_tree(fx_block_obj)
        else:
            block_dict = _normalize_mapping_tree(raw_block)
        if raw_curve is None:
            fx_curve_obj = compute_fx_curve(
                config=scenario_config,
                annual_rows=rows_seq,
            )
            curve_dict = _normalize_mapping_tree(fx_curve_obj)
        else:
            curve_dict = _normalize_mapping_tree(raw_curve)
        if raw_risk is None:
            if fx_block_obj is None:
                fx_block_obj = compute_fx_structured_block(
                    config=scenario_config,
                    debt_result=debt_map,
                    annual_rows=rows_seq,
                )
            if fx_curve_obj is None:
                fx_curve_obj = compute_fx_curve(
                    config=scenario_config,
                    annual_rows=rows_seq,
                )
            fx_cfg = scenario_config.get("FX") or scenario_config.get("fx") or {}
            raw_shock = (
                fx_cfg.get("uncertainty_pct") if isinstance(fx_cfg, Mapping) else None
            )
            if raw_shock is not None:
                shock = _require_finite_float(raw_shock, "fx.uncertainty_pct")
                fx_risk_obj: FXRiskProfile = compute_fx_risk_profile(
                    fx_block=fx_block_obj,
                    fx_curve=fx_curve_obj,
                    var_shock_pct=shock,
                )
            else:
                fx_risk_obj = compute_fx_risk_profile(
                    fx_block=fx_block_obj,
                    fx_curve=fx_curve_obj,
                )
            risk_dict = _normalize_mapping_tree(fx_risk_obj)
        else:
            risk_dict = _normalize_mapping_tree(raw_risk)
    except (ValueError, TypeError) as exc:
        raise FXReportEmitError(f"failed to resolve FX components: {exc}") from exc

    if not (
        isinstance(block_dict, dict)
        and isinstance(curve_dict, dict)
        and isinstance(risk_dict, dict)
    ):
        raise FXReportEmitError("FX block, curve, and risk profile must be mappings")
    return block_dict, curve_dict, risk_dict


def _pct_share(part: float, total: float) -> float:
    if total <= 0.0:
        return 0.0
    val = _PCT_SCALE * part / total
    if _PCT_SCALE < val <= _PCT_SCALE + _SHARE_SUM_TOL:
        return _PCT_SCALE
    return val


def _extract_capex_shares(scenario_config: Mapping[str, Any]) -> dict[str, float]:
    """Read optional declared capex currency splits without touching price-basis amounts."""
    capex = scenario_config.get("capex")
    if not isinstance(capex, Mapping):
        return {}
    shares_map = capex.get("currency_shares")
    if isinstance(shares_map, Mapping) and shares_map:
        weights: dict[str, float] = {}
        for raw_ccy, raw_w in shares_map.items():
            ccy = _validate_iso4217(str(raw_ccy).upper(), "capex.currency_shares key")
            w = _require_finite_float(raw_w, f"capex.currency_shares[{ccy}]")
            if w < 0.0:
                raise FXReportEmitError(
                    f"capex.currency_shares[{ccy}] must be non-negative"
                )
            weights[ccy] = w
        total_w = sum(weights.values())
        if total_w > 0.0:
            return {ccy: _pct_share(w, total_w) for ccy, w in weights.items()}
        return {}
    split = capex.get("currency_split")
    if isinstance(split, Mapping) and split.get("usd_share") is not None:
        usd_share = _require_finite_float(
            split["usd_share"], "capex.currency_split.usd_share"
        )
        if not 0.0 <= usd_share <= 1.0:
            raise FXReportEmitError("capex.currency_split.usd_share must be in [0, 1]")
        return {
            "USD": _PCT_SCALE * usd_share,
            "LKR": _PCT_SCALE * (1.0 - usd_share),
        }
    return {}


def _extract_opex_shares(scenario_config: Mapping[str, Any]) -> dict[str, float]:
    opex = scenario_config.get("opex")
    if not isinstance(opex, Mapping):
        return {}
    split = opex.get("currency_split")
    if not isinstance(split, Mapping):
        return {}
    components = split.get("components")
    if isinstance(components, Sequence) and not isinstance(components, (str, bytes)):
        usd_opex_sum = 0.0
        lkr_opex_sum = 0.0
        for idx, comp in enumerate(components):
            if not isinstance(comp, Mapping):
                continue
            amt_raw = comp.get("usd_per_year")
            share_raw = comp.get("usd_share")
            if amt_raw is None or share_raw is None:
                continue
            amt = _require_finite_float(
                amt_raw, f"opex.currency_split.components[{idx}].usd_per_year"
            )
            share = _require_finite_float(
                share_raw, f"opex.currency_split.components[{idx}].usd_share"
            )
            if amt < 0.0 or not 0.0 <= share <= 1.0:
                raise FXReportEmitError(
                    f"invalid opex.currency_split.components[{idx}] values"
                )
            usd_opex_sum += amt * share
            lkr_opex_sum += amt * (1.0 - share)
        total = usd_opex_sum + lkr_opex_sum
        if total > 0.0:
            return {
                "USD": _pct_share(usd_opex_sum, total),
                "LKR": _pct_share(lkr_opex_sum, total),
            }
    if split.get("usd_share") is not None:
        usd_share = _require_finite_float(
            split["usd_share"], "opex.currency_split.usd_share"
        )
        if not 0.0 <= usd_share <= 1.0:
            raise FXReportEmitError("opex.currency_split.usd_share must be in [0, 1]")
        return {
            "USD": _PCT_SCALE * usd_share,
            "LKR": _PCT_SCALE * (1.0 - usd_share),
        }
    return {}


def _build_exposure_rows(
    block_dict: Mapping[str, Any],
    scenario_config: Mapping[str, Any],
    *,
    start_spot_lkr_per_usd: float,
) -> tuple[CurrencyExposureRow, ...]:
    raw_vol = block_dict.get("volumetry")
    vol_list = (
        raw_vol
        if isinstance(raw_vol, Sequence) and not isinstance(raw_vol, (str, bytes))
        else ()
    )
    debt_by_ccy: dict[str, float] = {"LKR": 0.0, "USD": 0.0, "CNY": 0.0}
    rev_usd_equiv: dict[str, float] = {"LKR": 0.0, "USD": 0.0}
    if vol_list:
        peak_vol = max(
            vol_list,
            key=lambda v: (
                float(v.get("total_debt_lkr", 0.0))
                + float(v.get("total_debt_usd", 0.0))
                + float(v.get("total_debt_cny", 0.0))
                if isinstance(v, Mapping)
                else 0.0
            ),
        )
        if isinstance(peak_vol, Mapping):
            debt_by_ccy["LKR"] = _require_finite_float(
                peak_vol.get("total_debt_lkr", 0.0), "volumetry.total_debt_lkr"
            )
            debt_by_ccy["USD"] = _require_finite_float(
                peak_vol.get("total_debt_usd", 0.0), "volumetry.total_debt_usd"
            )
            debt_by_ccy["CNY"] = _require_finite_float(
                peak_vol.get("total_debt_cny", 0.0), "volumetry.total_debt_cny"
            )
        first_vol = vol_list[0]
        if isinstance(first_vol, Mapping):
            rev_lkr = _require_finite_float(
                first_vol.get("revenue_lkr", 0.0), "volumetry[0].revenue_lkr"
            )
            rev_usd = _require_finite_float(
                first_vol.get("revenue_usd", 0.0), "volumetry[0].revenue_usd"
            )
            rev_usd_equiv["LKR"] = rev_lkr / start_spot_lkr_per_usd
            rev_usd_equiv["USD"] = rev_usd

    debt_total = sum(debt_by_ccy.values())
    rev_total = sum(rev_usd_equiv.values())
    capex_shares = _extract_capex_shares(scenario_config)
    opex_shares = _extract_opex_shares(scenario_config)

    codes: set[str] = {"LKR", "USD"}
    codes.update(k for k, v in debt_by_ccy.items() if v > 0.0)
    codes.update(k for k, v in rev_usd_equiv.items() if v > 0.0)
    codes.update(capex_shares)
    codes.update(opex_shares)

    rows: list[CurrencyExposureRow] = []
    for ccy in sorted(codes):
        debt_amt = debt_by_ccy.get(ccy, 0.0)
        rev_amt = rev_usd_equiv.get(ccy, 0.0)
        rows.append(
            CurrencyExposureRow(
                currency_code=ccy,
                capex_share_pct=capex_shares.get(ccy, 0.0),
                opex_share_pct=opex_shares.get(ccy, 0.0),
                revenue_share_pct=_pct_share(rev_amt, rev_total),
                debt_share_pct=_pct_share(debt_amt, debt_total),
                debt_principal_usd_equiv=debt_amt,
                year1_revenue_usd_equiv=rev_amt,
                net_mismatch_usd=rev_amt - debt_amt,
            )
        )
    return tuple(rows)


def _build_regime_summary(
    *,
    start_spot_lkr_per_usd: float,
    history_series: FXHistorySeries | None,
) -> CalibratedRegimeSummary:
    try:
        series = history_series if history_series is not None else load_pinned_history()
        cal = calibrate_fx(
            series,
            pinned_spot=start_spot_lkr_per_usd,
            horizon_years=1.0,
            frequency="weekly",
        )
        band = long_run_depreciation_band(series, frequency="weekly")
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise FXReportEmitError(
            f"failed to calibrate offline FX regime summary: {exc}"
        ) from exc
    return CalibratedRegimeSummary(
        pinned_spot_lkr_per_usd=cal.pinned_spot,
        provider=cal.provider,
        frequency=cal.frequency,
        n_observations=cal.n_observations,
        date_range=cal.date_range,
        long_run_drift_annual=cal.long_run_drift_annual,
        annual_depr=cal.annual_depr,
        crisis_prob=cal.crisis_prob,
        crisis_log_shift=cal.crisis_log_shift,
        sigma_normal_1y=cal.sigma_normal_1y,
        sigma_crisis_1y=cal.sigma_crisis_1y,
        depreciation_band_95_low=band["low"],
        depreciation_band_95_high=band["high"],
    )


def build_fx_report(
    result: Mapping[str, Any],
    scenario_config: Mapping[str, Any],
    *,
    history_series: FXHistorySeries | None = None,
) -> tuple[FXReportPayload, FXReportReceipt]:
    """Build a paired tamper-evident FX report and receipt without network access."""
    if not isinstance(result, Mapping):
        raise FXReportEmitError("result must be a mapping")
    if not isinstance(scenario_config, Mapping):
        raise FXReportEmitError("scenario_config must be a mapping")

    cfg_dict = _normalize_mapping_tree(scenario_config)
    _enforce_lkr_numeraire(cfg_dict)

    raw_manifest = result.get("run_manifest")
    if not isinstance(raw_manifest, Mapping):
        raise FXReportEmitError("result['run_manifest'] must be a mapping")
    manifest_dict = _normalize_mapping_tree(raw_manifest)
    try:
        ident = run_identity(manifest_dict, "fx_report")
    except ValueError as exc:
        raise FXReportEmitError(str(exc)) from exc
    manifest_cfg_sha = _check_hex64(
        ident["config_sha256"], "run_manifest.config_sha256"
    )
    eng_ver = _require_non_empty_str(
        ident["engine_version"], "run_manifest.engine_version"
    )
    git_sha = _require_non_empty_str(ident["git_sha"], "run_manifest.git_sha")
    manifest_sha = _canonical_json_sha256(manifest_dict)

    scen_cfg_sha = config_sha256(cfg_dict)
    if not hmac.compare_digest(scen_cfg_sha, manifest_cfg_sha):
        raise FXReportEmitError(
            f"scenario_config SHA-256 ({scen_cfg_sha}) does not match "
            f"run_manifest.config_sha256 ({manifest_cfg_sha})"
        )

    block_dict, curve_dict, risk_dict = _resolve_fx_components(result, cfg_dict)
    fx_block_digest = _canonical_json_sha256(block_dict)

    curve_years_raw = curve_dict.get("years") or ()
    curve_rates_raw = curve_dict.get("lkr_usd") or ()
    curve_years = tuple(int(y) for y in curve_years_raw)
    curve_rates = tuple(
        _require_finite_float(r, "fx_curve.lkr_usd") for r in curve_rates_raw
    )
    if len(curve_years) != len(curve_rates):
        raise FXReportEmitError("fx_curve years and lkr_usd lengths disagree")

    fx_cfg_raw = cfg_dict.get("FX") or cfg_dict.get("fx") or {}
    fx_cfg: Mapping[str, Any] = fx_cfg_raw if isinstance(fx_cfg_raw, Mapping) else {}
    if curve_rates:
        start_spot = curve_rates[0]
    else:
        resolved_spot = _resolve_scenario_spot(fx_cfg)
        start_spot = (
            resolved_spot
            if resolved_spot is not None
            else float(default_fx_lkr_per_usd())
        )
    if not math.isfinite(start_spot) or start_spot <= 0.0:
        raise FXReportEmitError(
            f"start_spot_lkr_per_usd must be > 0; got {start_spot!r}"
        )

    strategy_raw = str(block_dict.get("strategy", "blended")).lower()
    if strategy_raw not in _VALID_STRATEGIES:
        raise FXReportEmitError(f"unsupported fx strategy: {strategy_raw!r}")
    reporting_currency = _require_non_empty_str(
        block_dict.get("reporting_currency", "USD"), "fx_block.reporting_currency"
    )
    hedging_pct = _require_finite_float(
        block_dict.get("hedging_coverage_pct", 0.0), "fx_block.hedging_coverage_pct"
    )
    match_ratio_pct = _require_finite_float(
        block_dict.get("fx_match_ratio", 0.0), "fx_block.fx_match_ratio"
    )
    var_95 = _require_finite_float(
        risk_dict.get("var_95_usd_million", 0.0), "fx_risk_profile.var_95_usd_million"
    )
    cvar_95 = _require_finite_float(
        risk_dict.get("cvar_95_usd_million", 0.0),
        "fx_risk_profile.cvar_95_usd_million",
    )
    hhi = _require_finite_float(
        risk_dict.get("debt_concentration_hhi", 0.0),
        "fx_risk_profile.debt_concentration_hhi",
    )

    exposures = _build_exposure_rows(
        block_dict, cfg_dict, start_spot_lkr_per_usd=start_spot
    )
    regime_summary = _build_regime_summary(
        start_spot_lkr_per_usd=start_spot, history_series=history_series
    )

    unsigned_report: dict[str, Any] = {
        "schema_id": FX_REPORT_SCHEMA_ID,
        "config_sha256": manifest_cfg_sha,
        "run_manifest_sha256": manifest_sha,
        "engine_version": eng_ver,
        "git_sha": git_sha,
        "numeraire_currency": CANONICAL_NUMERAIRE,
        "reporting_currency": reporting_currency,
        "start_spot_lkr_per_usd": start_spot,
        "fx_strategy": strategy_raw,
        "hedging_coverage_pct": hedging_pct,
        "fx_match_ratio_pct": match_ratio_pct,
        "fx_block_digest_sha256": fx_block_digest,
        "fx_curve_years": list(curve_years),
        "fx_curve_lkr_per_usd": list(curve_rates),
        "var_95_usd_million": var_95,
        "cvar_95_usd_million": cvar_95,
        "debt_concentration_hhi": hhi,
        "currency_exposures": [row.model_dump(mode="json") for row in exposures],
        "calibrated_regime_summary": regime_summary.model_dump(mode="json"),
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "f5_02_native_tranche_terms_admitted": False,
        "release_authorized": False,
    }
    report_sha = _digest_excluding(unsigned_report, "report_sha256")
    try:
        report = FXReportPayload(**unsigned_report, report_sha256=report_sha)
    except ValidationError as exc:
        raise FXReportEmitError(f"invalid FXReportPayload: {exc}") from exc

    unsigned_receipt: dict[str, Any] = {
        "schema_id": FX_RECEIPT_SCHEMA_ID,
        "config_sha256": manifest_cfg_sha,
        "run_manifest_sha256": manifest_sha,
        "fx_block_digest_sha256": fx_block_digest,
        "report_sha256": report.report_sha256,
        "numeraire_currency": CANONICAL_NUMERAIRE,
        "reporting_currency": reporting_currency,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "f5_02_native_tranche_terms_admitted": False,
        "release_authorized": False,
    }
    receipt_sha = _digest_excluding(unsigned_receipt, "receipt_sha256")
    try:
        receipt = FXReportReceipt(**unsigned_receipt, receipt_sha256=receipt_sha)
    except ValidationError as exc:
        raise FXReportEmitError(f"invalid FXReportReceipt: {exc}") from exc
    return report, receipt


def verify_fx_report(
    report_or_mapping: FXReportPayload | Mapping[str, Any],
    receipt_or_mapping: FXReportReceipt | Mapping[str, Any] | None = None,
) -> FXReportPayload:
    """Validate FX report schema, numéraire, HOLD union, authority flags, and optional receipt."""
    raw_report = (
        report_or_mapping.model_dump(mode="json")
        if isinstance(report_or_mapping, FXReportPayload)
        else report_or_mapping
    )
    if not isinstance(raw_report, Mapping):
        raise FXReportEmitError("report must be a mapping or FXReportPayload")
    try:
        report = FXReportPayload.model_validate(_normalize_mapping_tree(raw_report))
    except ValidationError as exc:
        raise FXReportEmitError(f"invalid FX report: {exc}") from exc
    if report.numeraire_currency != CANONICAL_NUMERAIRE:
        raise FXReportEmitError(
            f"report numeraire_currency must equal {CANONICAL_NUMERAIRE!r}"
        )
    if report.hold_union != HOLD_UNION:
        raise FXReportEmitError("report hold_union does not match canonical HOLD_UNION")
    if report.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise FXReportEmitError(
            "report non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
        )
    if report.f5_02_native_tranche_terms_admitted is not False:
        raise FXReportEmitError("f5_02_native_tranche_terms_admitted must be False")
    if report.release_authorized is not False:
        raise FXReportEmitError("release_authorized must be False")
    expected_report_sha = _digest_excluding(
        report.model_dump(mode="json"), "report_sha256"
    )
    if not hmac.compare_digest(report.report_sha256, expected_report_sha):
        raise FXReportEmitError("report_sha256 mismatch")

    if receipt_or_mapping is not None:
        raw_receipt = (
            receipt_or_mapping.model_dump(mode="json")
            if isinstance(receipt_or_mapping, FXReportReceipt)
            else receipt_or_mapping
        )
        if not isinstance(raw_receipt, Mapping):
            raise FXReportEmitError("receipt must be a mapping or FXReportReceipt")
        try:
            receipt = FXReportReceipt.model_validate(
                _normalize_mapping_tree(raw_receipt)
            )
        except ValidationError as exc:
            raise FXReportEmitError(f"invalid FX report receipt: {exc}") from exc
        if receipt.hold_union != HOLD_UNION:
            raise FXReportEmitError(
                "receipt hold_union does not match canonical HOLD_UNION"
            )
        if receipt.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise FXReportEmitError(
                "receipt non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
            )
        if receipt.f5_02_native_tranche_terms_admitted is not False:
            raise FXReportEmitError(
                "receipt f5_02_native_tranche_terms_admitted must be False"
            )
        if receipt.release_authorized is not False:
            raise FXReportEmitError("receipt release_authorized must be False")
        expected_receipt_sha = _digest_excluding(
            receipt.model_dump(mode="json"), "receipt_sha256"
        )
        if not hmac.compare_digest(receipt.receipt_sha256, expected_receipt_sha):
            raise FXReportEmitError("receipt_sha256 mismatch")
        for field_name in (
            "report_sha256",
            "config_sha256",
            "run_manifest_sha256",
            "fx_block_digest_sha256",
            "numeraire_currency",
            "reporting_currency",
        ):
            if not hmac.compare_digest(
                str(getattr(receipt, field_name)), str(getattr(report, field_name))
            ):
                raise FXReportEmitError(
                    f"receipt.{field_name} disagrees with report.{field_name}"
                )
    return report


def emit_fx_report_from_pipeline(
    result: Mapping[str, Any],
    effective_config: str | Path | Mapping[str, Any],
    output_path: Path,
    *,
    history_series: FXHistorySeries | None = None,
) -> tuple[Path, Path, FXReportPayload, FXReportReceipt]:
    """Emit ``fx_report.json`` and sibling ``fx_report.receipt.json`` atomically."""
    if not isinstance(result, Mapping):
        raise FXReportEmitError("pipeline result must be a mapping")
    scen_res = result.get("scenario_result")
    scenario_config: Mapping[str, Any]
    if isinstance(scen_res, Mapping) and isinstance(scen_res.get("config"), Mapping):
        scenario_config = scen_res["config"]
    elif isinstance(effective_config, Mapping):
        scenario_config = effective_config
    else:
        from analytics.scenario_loader import load_scenario_config

        scenario_config = load_scenario_config(str(effective_config))

    report, receipt = build_fx_report(
        result, scenario_config, history_series=history_series
    )
    verify_fx_report(report, receipt)

    report_path = Path(output_path)
    receipt_path = (
        report_path.with_suffix(".receipt.json")
        if report_path.suffix == ".json"
        else Path(f"{report_path}.receipt.json")
    )
    report_bytes = (
        json.dumps(
            report.model_dump(mode="json"), sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    ).encode("utf-8")
    receipt_bytes = (
        json.dumps(
            receipt.model_dump(mode="json"), sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    ).encode("utf-8")
    report_written = False
    try:
        write_regular_file_bytes(report_path, report_bytes, label="fx_report")
        report_written = True
        write_regular_file_bytes(receipt_path, receipt_bytes, label="fx_report_receipt")
    except YieldConsistencyError as exc:
        if report_written:
            report_path.unlink(missing_ok=True)
        raise FXReportEmitError(str(exc)) from exc
    return report_path, receipt_path, report, receipt


__all__ = [
    "CANONICAL_NUMERAIRE",
    "DEFAULT_FX_RECEIPT_NAME",
    "DEFAULT_FX_REPORT_NAME",
    "FX_RECEIPT_SCHEMA_ID",
    "FX_REPORT_SCHEMA_ID",
    "CalibratedRegimeSummary",
    "CurrencyExposureRow",
    "FXReportEmitError",
    "FXReportPayload",
    "FXReportReceipt",
    "build_fx_report",
    "emit_fx_report_from_pipeline",
    "verify_fx_report",
]
