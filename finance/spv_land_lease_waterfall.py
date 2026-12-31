"""Config-first SPV landowner-majority and 22-year lease-back waterfall (#2541).

Every commercial share, threshold, timeline length, lease floor, signing FX anchor,
LTSA rate, intermediary fee mode, discount fallback, and reconciliation tolerance is read
from YAML (``ARCH-01``). Two intermediary-fee modes are supported:
``optimized_residual_sweep`` (default: LKR-fixed base operating lease paid first, then
nominal LKR-fixed 51%/49% equity targets, with remaining positive surplus swept dynamically
to the intermediary fee and flexing to zero in tight years) and ``fixed_pct_of_revenue``
(legacy percentage-of-revenue fee senior to operating lease payments). NPV metrics
delegate to ``finance.irr.npv``, which discounts the first series entry (lease year 1) at
``t=0``.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from analytics.storage_headline import apply_headline_storage_option
from finance.irr import irr, npv

SCHEMA_ID = "dutchbay.spv.land_ownership_lease_waterfall.v1"
_REPO_ROOT = Path(__file__).resolve().parents[1]
logger = logging.getLogger(__name__)

_TOP_KEYS = frozenset(
    {
        "schema",
        "status",
        "authority_note",
        "land_ownership",
        "lease_timeline",
        "intermediary_waterfall",
        "land_covenant",
        "discounting",
    }
)
_LAND_COVENANT_KEYS = frozenset(
    {
        "pad_lease_area_acres",
        "safety_margin_setback_m",
        "non_resale_covenant",
        "no_habitable_building_covenant",
        "agricultural_use_only_in_setback",
        "applies_to_turbine_count",
    }
)
_OWNERSHIP_KEYS = frozenset(
    {
        "majority_holder",
        "minority_holder",
        "majority_threshold_exclusive",
        "landowner_equity_share",
        "intermediary_equity_share",
        "share_sum_target",
        "share_sum_abs_tol",
    }
)
_TIMELINE_KEYS = frozenset(
    {
        "construction_years",
        "operating_years",
        "total_lease_years",
        "cod_date",
        "lease_signing_fx_lkr_per_usd",
        "landowner_payments_fixed_in_lkr",
        "construction_lease_accounting",
        "construction_lease_annual_usd",
        "operating_lease_accounting",
        "operating_lease_base_annual_usd",
        "operating_lease_base_annual_lkr",
    }
)
_WATERFALL_KEYS = frozenset(
    {
        "offtaker_collection_role",
        "deduct_senior_debt_service",
        "deduct_wind_ltsa",
        "deduct_bess_ltsa",
        "deduct_local_om_and_insurance",
        "deduct_direct_tax",
        "deduct_intermediary_fee",
        "intermediary_fee_mode",
        "intermediary_fee_pct_of_revenue",
        "landowner_target_equity_annual_lkr",
        "wind_ltsa_usd_per_kw_yr",
        "bess_ltsa_usd_per_kwh_yr",
        "wind_ltsa_contract_ref",
        "bess_ltsa_contract_ref",
        "variable_lease_share_of_net_surplus",
        "allow_negative_variable_lease",
        "cash_conservation_abs_tol_usd",
        "opex_reconciliation_mode",
    }
)
_DISCOUNTING_KEYS = frozenset(
    {
        "discount_rate_source",
        "fallback_discount_rate",
    }
)
_BLOCK_KEYS = frozenset({"enabled", "config_path", "spv_count"})
_SUPPORTED_RECONCILIATION_MODES = frozenset(
    {
        "scenario_opex_inclusive_no_double_count",
        "additive_ltsa_on_top_of_scenario_opex",
    }
)
_SUPPORTED_INTERMEDIARY_FEE_MODES = frozenset(
    {
        "fixed_pct_of_revenue",
        "optimized_residual_sweep",
    }
)
_ZERO = 0.0
_UNIT = 1.0
_HALF_DIVISOR = 2
_KW_PER_MW = 1000.0
_KWH_PER_MWH = 1000.0
_MIN_SPV_COUNT = 1
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SpvLandOwnershipWaterfallError(ValueError):
    """Raised when SPV ownership/lease waterfall configuration or inputs are invalid."""


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SpvLandOwnershipWaterfallError(f"{label} must be a mapping.")
    return value


def _require_exact_keys(
    mapping: Mapping[str, Any], allowed: frozenset[str], label: str
) -> None:
    keys = set(mapping.keys())
    unknown = sorted(keys - allowed)
    if unknown:
        raise SpvLandOwnershipWaterfallError(
            f"{label} contains unknown key(s): {unknown}."
        )
    missing = sorted(allowed - keys)
    if missing:
        raise SpvLandOwnershipWaterfallError(
            f"{label} is missing required key(s): {missing}."
        )


def _require_non_empty_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SpvLandOwnershipWaterfallError(f"{label} must be a non-empty string.")
    return value.strip()


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise SpvLandOwnershipWaterfallError(f"{label} must be a boolean.")
    return value


def _require_int(value: Any, label: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SpvLandOwnershipWaterfallError(f"{label} must be an integer.")
    if value < minimum:
        raise SpvLandOwnershipWaterfallError(
            f"{label} must be >= {minimum}, got {value}."
        )
    return int(value)


def _require_number(value: Any, label: str, *, allow_negative: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SpvLandOwnershipWaterfallError(f"{label} must be a finite number.")
    num = float(value)
    if not math.isfinite(num):
        raise SpvLandOwnershipWaterfallError(f"{label} must be finite, got {value!r}.")
    if not allow_negative and num < _ZERO:
        raise SpvLandOwnershipWaterfallError(f"{label} must be >= 0, got {num}.")
    return num


def _resolve_repo_config_path(
    config_path: str | Path,
    *,
    repo_root: Path | None = None,
    require_exists: bool = True,
) -> Path:
    root = Path(repo_root or _REPO_ROOT).resolve()
    raw_str = str(config_path).strip()
    if not raw_str:
        raise SpvLandOwnershipWaterfallError("config_path must be non-empty.")
    candidate = Path(raw_str)
    if candidate.is_absolute():
        raise SpvLandOwnershipWaterfallError(
            f"config_path must be repository-relative, got {raw_str!r}."
        )
    if ".." in candidate.parts:
        raise SpvLandOwnershipWaterfallError(
            f"config_path must not traverse parent directories: {raw_str!r}."
        )
    current = root
    for part in candidate.parts:
        current = current / part
        if current.is_symlink():
            raise SpvLandOwnershipWaterfallError(
                f"config_path must not traverse or target a symlink: {raw_str!r}."
            )
    resolved = current.resolve()
    if not resolved.is_relative_to(root):
        raise SpvLandOwnershipWaterfallError(
            f"config_path escapes repository root: {raw_str!r}."
        )
    if require_exists and not resolved.is_file():
        raise SpvLandOwnershipWaterfallError(
            f"SPV waterfall config file not found: {raw_str!r}."
        )
    return resolved


def validate_spv_waterfall_config(raw: Any) -> dict[str, Any]:
    """Strictly validate a parsed SPV land-ownership and lease-waterfall mapping."""
    cfg = _require_mapping(raw, "spv_waterfall")
    _require_exact_keys(cfg, _TOP_KEYS, "spv_waterfall")

    schema = _require_non_empty_str(cfg["schema"], "schema")
    if schema != SCHEMA_ID:
        raise SpvLandOwnershipWaterfallError(
            f"schema must be {SCHEMA_ID!r}, got {schema!r}."
        )
    status = _require_non_empty_str(cfg["status"], "status")
    authority_note = _require_non_empty_str(cfg["authority_note"], "authority_note")

    own = _require_mapping(cfg["land_ownership"], "land_ownership")
    _require_exact_keys(own, _OWNERSHIP_KEYS, "land_ownership")
    majority_holder = _require_non_empty_str(
        own["majority_holder"], "land_ownership.majority_holder"
    )
    minority_holder = _require_non_empty_str(
        own["minority_holder"], "land_ownership.minority_holder"
    )
    if majority_holder != "landowner":
        raise SpvLandOwnershipWaterfallError(
            "land_ownership.majority_holder must be 'landowner'."
        )
    majority_threshold = _require_number(
        own["majority_threshold_exclusive"],
        "land_ownership.majority_threshold_exclusive",
    )
    landowner_share = _require_number(
        own["landowner_equity_share"], "land_ownership.landowner_equity_share"
    )
    intermediary_share = _require_number(
        own["intermediary_equity_share"], "land_ownership.intermediary_equity_share"
    )
    share_sum_target = _require_number(
        own["share_sum_target"], "land_ownership.share_sum_target"
    )
    share_sum_abs_tol = _require_number(
        own["share_sum_abs_tol"], "land_ownership.share_sum_abs_tol"
    )
    if majority_threshold < share_sum_target / _HALF_DIVISOR:
        raise SpvLandOwnershipWaterfallError(
            "land_ownership.majority_threshold_exclusive must be >= half of "
            f"share_sum_target ({share_sum_target / _HALF_DIVISOR}), "
            f"got {majority_threshold}."
        )
    if landowner_share <= majority_threshold or landowner_share <= intermediary_share:
        raise SpvLandOwnershipWaterfallError(
            "land_ownership.landowner_equity_share must be strictly > "
            f"{majority_threshold} and > intermediary_equity_share "
            f"({intermediary_share}) for majority ownership, got {landowner_share}."
        )
    if abs((landowner_share + intermediary_share) - share_sum_target) > (
        share_sum_abs_tol
    ):
        raise SpvLandOwnershipWaterfallError(
            "land_ownership equity shares must sum to "
            f"{share_sum_target} within {share_sum_abs_tol}, got "
            f"{landowner_share + intermediary_share}."
        )

    tl = _require_mapping(cfg["lease_timeline"], "lease_timeline")
    _require_exact_keys(tl, _TIMELINE_KEYS, "lease_timeline")
    construction_years = _require_int(
        tl["construction_years"], "lease_timeline.construction_years", minimum=0
    )
    operating_years = _require_int(
        tl["operating_years"], "lease_timeline.operating_years", minimum=1
    )
    total_lease_years = _require_int(
        tl["total_lease_years"], "lease_timeline.total_lease_years", minimum=1
    )
    if construction_years + operating_years != total_lease_years:
        raise SpvLandOwnershipWaterfallError(
            "lease_timeline.construction_years + operating_years must equal "
            f"total_lease_years ({total_lease_years}), got "
            f"{construction_years + operating_years}."
        )
    cod_date = _require_non_empty_str(tl["cod_date"], "lease_timeline.cod_date")
    if not _ISO_DATE_RE.fullmatch(cod_date):
        raise SpvLandOwnershipWaterfallError(
            f"lease_timeline.cod_date must be ISO YYYY-MM-DD, got {cod_date!r}."
        )
    try:
        date.fromisoformat(cod_date)
    except ValueError as exc:
        raise SpvLandOwnershipWaterfallError(
            f"lease_timeline.cod_date is not a valid calendar date: {cod_date!r}."
        ) from exc
    construction_lease_accounting = _require_non_empty_str(
        tl["construction_lease_accounting"],
        "lease_timeline.construction_lease_accounting",
    )
    construction_lease_annual_usd = _require_number(
        tl["construction_lease_annual_usd"],
        "lease_timeline.construction_lease_annual_usd",
    )
    operating_lease_accounting = _require_non_empty_str(
        tl["operating_lease_accounting"],
        "lease_timeline.operating_lease_accounting",
    )
    operating_lease_base_annual_usd = _require_number(
        tl["operating_lease_base_annual_usd"],
        "lease_timeline.operating_lease_base_annual_usd",
    )
    lease_signing_fx = _require_number(
        tl["lease_signing_fx_lkr_per_usd"],
        "lease_timeline.lease_signing_fx_lkr_per_usd",
    )
    if lease_signing_fx <= _ZERO:
        raise SpvLandOwnershipWaterfallError(
            "lease_timeline.lease_signing_fx_lkr_per_usd must be > 0, "
            f"got {lease_signing_fx}."
        )
    landowner_payments_fixed_in_lkr = _require_bool(
        tl["landowner_payments_fixed_in_lkr"],
        "lease_timeline.landowner_payments_fixed_in_lkr",
    )
    operating_lease_base_annual_lkr = _require_number(
        tl["operating_lease_base_annual_lkr"],
        "lease_timeline.operating_lease_base_annual_lkr",
    )

    wf = _require_mapping(cfg["intermediary_waterfall"], "intermediary_waterfall")
    _require_exact_keys(wf, _WATERFALL_KEYS, "intermediary_waterfall")
    offtaker_role = _require_non_empty_str(
        wf["offtaker_collection_role"],
        "intermediary_waterfall.offtaker_collection_role",
    )
    intermediary_fee_mode = _require_non_empty_str(
        wf["intermediary_fee_mode"],
        "intermediary_waterfall.intermediary_fee_mode",
    )
    if intermediary_fee_mode not in _SUPPORTED_INTERMEDIARY_FEE_MODES:
        raise SpvLandOwnershipWaterfallError(
            "intermediary_waterfall.intermediary_fee_mode must be one of "
            f"{sorted(_SUPPORTED_INTERMEDIARY_FEE_MODES)}, "
            f"got {intermediary_fee_mode!r}."
        )
    fee_pct = _require_number(
        wf["intermediary_fee_pct_of_revenue"],
        "intermediary_waterfall.intermediary_fee_pct_of_revenue",
    )
    if fee_pct >= share_sum_target:
        raise SpvLandOwnershipWaterfallError(
            "intermediary_waterfall.intermediary_fee_pct_of_revenue must be < "
            f"{share_sum_target}, got {fee_pct}."
        )
    landowner_target_equity_annual_lkr = _require_number(
        wf["landowner_target_equity_annual_lkr"],
        "intermediary_waterfall.landowner_target_equity_annual_lkr",
    )
    if (
        intermediary_fee_mode == "optimized_residual_sweep"
        and not landowner_payments_fixed_in_lkr
    ):
        raise SpvLandOwnershipWaterfallError(
            "intermediary_fee_mode='optimized_residual_sweep' requires "
            "lease_timeline.landowner_payments_fixed_in_lkr=True."
        )
    var_share = _require_number(
        wf["variable_lease_share_of_net_surplus"],
        "intermediary_waterfall.variable_lease_share_of_net_surplus",
    )
    if var_share > share_sum_target:
        raise SpvLandOwnershipWaterfallError(
            "intermediary_waterfall.variable_lease_share_of_net_surplus must be <= "
            f"{share_sum_target}, got {var_share}."
        )
    reconciliation_mode = _require_non_empty_str(
        wf["opex_reconciliation_mode"],
        "intermediary_waterfall.opex_reconciliation_mode",
    )
    if reconciliation_mode not in _SUPPORTED_RECONCILIATION_MODES:
        raise SpvLandOwnershipWaterfallError(
            "intermediary_waterfall.opex_reconciliation_mode must be one of "
            f"{sorted(_SUPPORTED_RECONCILIATION_MODES)}, got {reconciliation_mode!r}."
        )

    lc = _require_mapping(cfg["land_covenant"], "land_covenant")
    _require_exact_keys(lc, _LAND_COVENANT_KEYS, "land_covenant")
    pad_lease_area_acres = _require_number(
        lc["pad_lease_area_acres"], "land_covenant.pad_lease_area_acres"
    )
    if pad_lease_area_acres <= _ZERO:
        raise SpvLandOwnershipWaterfallError(
            "land_covenant.pad_lease_area_acres must be > 0, "
            f"got {pad_lease_area_acres}."
        )
    safety_margin_setback_m = _require_number(
        lc["safety_margin_setback_m"], "land_covenant.safety_margin_setback_m"
    )
    if safety_margin_setback_m <= _ZERO:
        raise SpvLandOwnershipWaterfallError(
            "land_covenant.safety_margin_setback_m must be > 0, "
            f"got {safety_margin_setback_m}."
        )
    non_resale_covenant = _require_bool(
        lc["non_resale_covenant"], "land_covenant.non_resale_covenant"
    )
    no_habitable_building_covenant = _require_bool(
        lc["no_habitable_building_covenant"],
        "land_covenant.no_habitable_building_covenant",
    )
    agricultural_use_only_in_setback = _require_bool(
        lc["agricultural_use_only_in_setback"],
        "land_covenant.agricultural_use_only_in_setback",
    )
    applies_to_turbine_count = _require_int(
        lc["applies_to_turbine_count"],
        "land_covenant.applies_to_turbine_count",
        minimum=_MIN_SPV_COUNT,
    )

    disc = _require_mapping(cfg["discounting"], "discounting")
    _require_exact_keys(disc, _DISCOUNTING_KEYS, "discounting")
    discount_rate_source = _require_non_empty_str(
        disc["discount_rate_source"], "discounting.discount_rate_source"
    )
    fallback_discount_rate = _require_number(
        disc["fallback_discount_rate"], "discounting.fallback_discount_rate"
    )

    return {
        "schema": schema,
        "status": status,
        "authority_note": authority_note,
        "land_ownership": {
            "majority_holder": majority_holder,
            "minority_holder": minority_holder,
            "majority_threshold_exclusive": majority_threshold,
            "landowner_equity_share": landowner_share,
            "intermediary_equity_share": intermediary_share,
            "share_sum_target": share_sum_target,
            "share_sum_abs_tol": share_sum_abs_tol,
        },
        "lease_timeline": {
            "construction_years": construction_years,
            "operating_years": operating_years,
            "total_lease_years": total_lease_years,
            "cod_date": cod_date,
            "lease_signing_fx_lkr_per_usd": lease_signing_fx,
            "landowner_payments_fixed_in_lkr": landowner_payments_fixed_in_lkr,
            "construction_lease_accounting": construction_lease_accounting,
            "construction_lease_annual_usd": construction_lease_annual_usd,
            "operating_lease_accounting": operating_lease_accounting,
            "operating_lease_base_annual_usd": operating_lease_base_annual_usd,
            "operating_lease_base_annual_lkr": operating_lease_base_annual_lkr,
        },
        "intermediary_waterfall": {
            "offtaker_collection_role": offtaker_role,
            "deduct_senior_debt_service": _require_bool(
                wf["deduct_senior_debt_service"],
                "intermediary_waterfall.deduct_senior_debt_service",
            ),
            "deduct_wind_ltsa": _require_bool(
                wf["deduct_wind_ltsa"], "intermediary_waterfall.deduct_wind_ltsa"
            ),
            "deduct_bess_ltsa": _require_bool(
                wf["deduct_bess_ltsa"], "intermediary_waterfall.deduct_bess_ltsa"
            ),
            "deduct_local_om_and_insurance": _require_bool(
                wf["deduct_local_om_and_insurance"],
                "intermediary_waterfall.deduct_local_om_and_insurance",
            ),
            "deduct_direct_tax": _require_bool(
                wf["deduct_direct_tax"], "intermediary_waterfall.deduct_direct_tax"
            ),
            "deduct_intermediary_fee": _require_bool(
                wf["deduct_intermediary_fee"],
                "intermediary_waterfall.deduct_intermediary_fee",
            ),
            "intermediary_fee_mode": intermediary_fee_mode,
            "intermediary_fee_pct_of_revenue": fee_pct,
            "landowner_target_equity_annual_lkr": landowner_target_equity_annual_lkr,
            "wind_ltsa_usd_per_kw_yr": _require_number(
                wf["wind_ltsa_usd_per_kw_yr"],
                "intermediary_waterfall.wind_ltsa_usd_per_kw_yr",
            ),
            "bess_ltsa_usd_per_kwh_yr": _require_number(
                wf["bess_ltsa_usd_per_kwh_yr"],
                "intermediary_waterfall.bess_ltsa_usd_per_kwh_yr",
            ),
            "wind_ltsa_contract_ref": _require_non_empty_str(
                wf["wind_ltsa_contract_ref"],
                "intermediary_waterfall.wind_ltsa_contract_ref",
            ),
            "bess_ltsa_contract_ref": _require_non_empty_str(
                wf["bess_ltsa_contract_ref"],
                "intermediary_waterfall.bess_ltsa_contract_ref",
            ),
            "variable_lease_share_of_net_surplus": var_share,
            "allow_negative_variable_lease": _require_bool(
                wf["allow_negative_variable_lease"],
                "intermediary_waterfall.allow_negative_variable_lease",
            ),
            "cash_conservation_abs_tol_usd": _require_number(
                wf["cash_conservation_abs_tol_usd"],
                "intermediary_waterfall.cash_conservation_abs_tol_usd",
            ),
            "opex_reconciliation_mode": reconciliation_mode,
        },
        "land_covenant": {
            "pad_lease_area_acres": pad_lease_area_acres,
            "safety_margin_setback_m": safety_margin_setback_m,
            "non_resale_covenant": non_resale_covenant,
            "no_habitable_building_covenant": no_habitable_building_covenant,
            "agricultural_use_only_in_setback": agricultural_use_only_in_setback,
            "applies_to_turbine_count": applies_to_turbine_count,
        },
        "discounting": {
            "discount_rate_source": discount_rate_source,
            "fallback_discount_rate": fallback_discount_rate,
        },
    }


def load_spv_waterfall_config(
    config_path: str | Path,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Load and strictly validate a repository-contained SPV waterfall YAML file."""
    resolved = _resolve_repo_config_path(config_path, repo_root=repo_root)
    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    validated = validate_spv_waterfall_config(raw)
    validated["config_path"] = str(config_path)
    return validated


def validate_spv_commercial_structure_block(
    raw_config: Mapping[str, Any],
    errors: list[str],
    *,
    repo_root: Path | None = None,
) -> None:
    """Preflight validator for an optional ``spv_commercial_structure`` scenario block."""
    if "spv_commercial_structure" not in raw_config:
        return
    block = raw_config["spv_commercial_structure"]
    if not isinstance(block, Mapping):
        errors.append("spv_commercial_structure must be a mapping.")
        return
    keys = set(block.keys())
    unknown = sorted(keys - _BLOCK_KEYS)
    if unknown:
        errors.append(f"spv_commercial_structure contains unknown key(s): {unknown}.")
    if "enabled" not in block or not isinstance(block["enabled"], bool):
        errors.append("spv_commercial_structure.enabled must be a boolean.")
        return
    if "config_path" not in block or not isinstance(block["config_path"], str):
        errors.append("spv_commercial_structure.config_path must be a string.")
        return
    if "spv_count" in block:
        try:
            _require_int(
                block["spv_count"],
                "spv_commercial_structure.spv_count",
                minimum=_MIN_SPV_COUNT,
            )
        except SpvLandOwnershipWaterfallError as exc:
            errors.append(str(exc))
    if not block["enabled"]:
        try:
            _resolve_repo_config_path(
                block["config_path"], repo_root=repo_root, require_exists=False
            )
        except SpvLandOwnershipWaterfallError as exc:
            errors.append(f"spv_commercial_structure: {exc}")
        return
    try:
        load_spv_waterfall_config(block["config_path"], repo_root=repo_root)
    except SpvLandOwnershipWaterfallError as exc:
        errors.append(f"spv_commercial_structure: {exc}")
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        logger.warning("spv_commercial_structure.config_path", exc_info=True)
        errors.append("spv_commercial_structure: config_path is not a readable YAML.")


def _validate_series(
    values: Sequence[float], length: int, label: str, *, allow_negative: bool = False
) -> list[float]:
    if len(values) != length:
        raise SpvLandOwnershipWaterfallError(
            f"{label} must have length {length} (operating_years), got {len(values)}."
        )
    return [
        _require_number(v, f"{label}[{idx}]", allow_negative=allow_negative)
        for idx, v in enumerate(values)
    ]


def compute_spv_land_lease_waterfall(
    config: Mapping[str, Any],
    *,
    revenues_usd: Sequence[float],
    debt_service_usd: Sequence[float],
    wind_ltsa_usd: Sequence[float],
    bess_ltsa_usd: Sequence[float],
    local_om_and_insurance_usd: Sequence[float],
    direct_tax_usd: Sequence[float],
    other_contractual_outflows_usd: Sequence[float] | None = None,
    fx_rates: Sequence[float] | None = None,
    discount_rate: float | None = None,
    spv_count: int = _MIN_SPV_COUNT,
) -> dict[str, Any]:
    """Compute the 22-year landowner-majority SPV lease and equity waterfall."""
    core_cfg = {k: v for k, v in config.items() if k != "config_path"}
    cfg = validate_spv_waterfall_config(core_cfg)
    count = _require_int(spv_count, "spv_count", minimum=_MIN_SPV_COUNT)

    own = cfg["land_ownership"]
    tl = cfg["lease_timeline"]
    wf = cfg["intermediary_waterfall"]
    disc = cfg["discounting"]

    c_yrs: int = tl["construction_years"]
    o_yrs: int = tl["operating_years"]
    tol: float = wf["cash_conservation_abs_tol_usd"]

    rev = _validate_series(revenues_usd, o_yrs, "revenues_usd")
    debt = _validate_series(debt_service_usd, o_yrs, "debt_service_usd")
    w_ltsa = _validate_series(wind_ltsa_usd, o_yrs, "wind_ltsa_usd")
    b_ltsa = _validate_series(bess_ltsa_usd, o_yrs, "bess_ltsa_usd")
    local_om = _validate_series(
        local_om_and_insurance_usd, o_yrs, "local_om_and_insurance_usd"
    )
    tax = _validate_series(direct_tax_usd, o_yrs, "direct_tax_usd")
    other = (
        [_ZERO] * o_yrs
        if other_contractual_outflows_usd is None
        else _validate_series(
            other_contractual_outflows_usd, o_yrs, "other_contractual_outflows_usd"
        )
    )
    signing_fx: float = tl["lease_signing_fx_lkr_per_usd"]
    if fx_rates is None:
        fx_series = [signing_fx] * o_yrs
    else:
        fx_series = _validate_series(fx_rates, o_yrs, "fx_rates")
        for idx, yr_fx_val in enumerate(fx_series):
            if yr_fx_val <= _ZERO:
                raise SpvLandOwnershipWaterfallError(
                    f"fx_rates[{idx}] must be > 0, got {yr_fx_val}."
                )

    rate = (
        disc["fallback_discount_rate"]
        if discount_rate is None
        else _require_number(discount_rate, "discount_rate")
    )

    constr_lease_yr = tl["construction_lease_annual_usd"] * count
    land_share = own["landowner_equity_share"]
    interm_share = own["intermediary_equity_share"]
    fee_mode: str = wf["intermediary_fee_mode"]
    fee_pct = wf["intermediary_fee_pct_of_revenue"]
    land_eq_lkr_yr = wf["landowner_target_equity_annual_lkr"] * count
    var_share = wf["variable_lease_share_of_net_surplus"]
    allow_neg_var: bool = wf["allow_negative_variable_lease"]
    fixed_in_lkr: bool = tl["landowner_payments_fixed_in_lkr"]
    base_op_lease_lkr_yr = tl["operating_lease_base_annual_lkr"] * count
    base_op_lease_usd_yr = tl["operating_lease_base_annual_usd"] * count

    annual_rows: list[dict[str, Any]] = []
    max_abs_conservation_err = _ZERO
    total_construction_lease = _ZERO

    for idx in range(c_yrs):
        total_construction_lease += constr_lease_yr
        annual_rows.append(
            {
                "lease_year": idx + 1,
                "phase": "construction",
                "accounting_basis": tl["construction_lease_accounting"],
                "revenue_usd": _ZERO,
                "debt_service_usd": _ZERO,
                "wind_ltsa_usd": _ZERO,
                "bess_ltsa_usd": _ZERO,
                "local_om_and_insurance_usd": _ZERO,
                "direct_tax_usd": _ZERO,
                "other_contractual_outflows_usd": _ZERO,
                "intermediary_fee_usd": _ZERO,
                "base_lease_paid_usd": constr_lease_yr,
                "base_lease_shortfall_usd": _ZERO,
                "variable_lease_usd": _ZERO,
                "total_lease_paid_usd": constr_lease_yr,
                "net_equity_cf_usd": _ZERO,
                "landowner_equity_cf_usd": _ZERO,
                "intermediary_equity_cf_usd": _ZERO,
                "landowner_total_cf_usd": constr_lease_yr,
                "intermediary_total_cf_usd": _ZERO,
                "conservation_err_usd": _ZERO,
            }
        )

    op_totals = {
        "revenue_usd": _ZERO,
        "debt_service_usd": _ZERO,
        "wind_ltsa_usd": _ZERO,
        "bess_ltsa_usd": _ZERO,
        "local_om_and_insurance_usd": _ZERO,
        "direct_tax_usd": _ZERO,
        "other_contractual_outflows_usd": _ZERO,
        "intermediary_fee_usd": _ZERO,
        "base_lease_paid_usd": _ZERO,
        "base_lease_shortfall_usd": _ZERO,
        "variable_lease_usd": _ZERO,
        "total_lease_paid_usd": _ZERO,
        "net_equity_cf_usd": _ZERO,
        "landowner_equity_cf_usd": _ZERO,
        "intermediary_equity_cf_usd": _ZERO,
        "landowner_total_cf_usd": _ZERO,
        "intermediary_total_cf_usd": _ZERO,
    }

    for idx in range(o_yrs):
        r = rev[idx]
        d = debt[idx] if wf["deduct_senior_debt_service"] else _ZERO
        wl = w_ltsa[idx] if wf["deduct_wind_ltsa"] else _ZERO
        bl = b_ltsa[idx] if wf["deduct_bess_ltsa"] else _ZERO
        lom = local_om[idx] if wf["deduct_local_om_and_insurance"] else _ZERO
        tx = tax[idx] if wf["deduct_direct_tax"] else _ZERO
        oth = other[idx]
        yr_fx = fx_series[idx]
        base_target = (
            base_op_lease_lkr_yr / yr_fx if fixed_in_lkr else base_op_lease_usd_yr
        )

        if fee_mode == "optimized_residual_sweep":
            pre_fee_net = r - (d + wl + bl + lom + tx + oth)
            if allow_neg_var:
                base_paid = base_target
                shortfall = _ZERO
                var_lease = (pre_fee_net - base_paid) * var_share
            else:
                avail_for_base = max(_ZERO, pre_fee_net)
                base_paid = min(base_target, avail_for_base)
                shortfall = base_target - base_paid
                var_lease = max(_ZERO, pre_fee_net - base_paid) * var_share
            lease_paid = base_paid + var_lease
            after_lease = pre_fee_net - lease_paid
            land_eq_target = land_eq_lkr_yr / yr_fx
            eq_pool_target = land_eq_target / land_share
            if wf["deduct_intermediary_fee"] and after_lease >= eq_pool_target:
                net_eq = eq_pool_target
                fee = after_lease - eq_pool_target
            else:
                fee = _ZERO
                net_eq = after_lease
        else:
            fee = r * fee_pct if wf["deduct_intermediary_fee"] else _ZERO
            pre_lease_net = r - (d + wl + bl + lom + tx + oth + fee)
            if allow_neg_var:
                base_paid = base_target
                shortfall = _ZERO
                var_lease = (pre_lease_net - base_paid) * var_share
            else:
                avail_for_base = max(_ZERO, pre_lease_net)
                base_paid = min(base_target, avail_for_base)
                shortfall = base_target - base_paid
                surplus_after_base = pre_lease_net - base_paid
                var_lease = max(_ZERO, surplus_after_base) * var_share
            lease_paid = base_paid + var_lease
            net_eq = pre_lease_net - lease_paid

        land_eq = net_eq * land_share
        interm_eq = net_eq * interm_share
        land_total = lease_paid + land_eq
        interm_total = fee + interm_eq

        outflows = d + wl + bl + lom + tx + oth + fee + lease_paid + land_eq + interm_eq
        err = r - outflows
        max_abs_conservation_err = max(max_abs_conservation_err, abs(err))
        if abs(err) > tol:
            raise SpvLandOwnershipWaterfallError(
                f"Cash conservation failed in operating year {idx + 1}: "
                f"err={err} exceeds tol={tol}."
            )

        row = {
            "lease_year": c_yrs + idx + 1,
            "phase": "operating",
            "accounting_basis": tl["operating_lease_accounting"],
            "fx_rate_lkr_per_usd": yr_fx,
            "base_lease_target_usd": base_target,
            "revenue_usd": r,
            "debt_service_usd": d,
            "wind_ltsa_usd": wl,
            "bess_ltsa_usd": bl,
            "local_om_and_insurance_usd": lom,
            "direct_tax_usd": tx,
            "other_contractual_outflows_usd": oth,
            "intermediary_fee_usd": fee,
            "base_lease_paid_usd": base_paid,
            "base_lease_shortfall_usd": shortfall,
            "variable_lease_usd": var_lease,
            "total_lease_paid_usd": lease_paid,
            "net_equity_cf_usd": net_eq,
            "landowner_equity_cf_usd": land_eq,
            "intermediary_equity_cf_usd": interm_eq,
            "landowner_total_cf_usd": land_total,
            "intermediary_total_cf_usd": interm_total,
            "conservation_err_usd": err,
        }
        annual_rows.append(row)
        for key in op_totals:
            op_totals[key] += row[key]

    lease_cf_series = [row["total_lease_paid_usd"] for row in annual_rows]
    landowner_cf_series = [row["landowner_total_cf_usd"] for row in annual_rows]
    intermediary_cf_series = [row["intermediary_total_cf_usd"] for row in annual_rows]
    landowner_equity_series = [row["landowner_equity_cf_usd"] for row in annual_rows]
    intermediary_equity_series = [
        row["intermediary_equity_cf_usd"] for row in annual_rows
    ]

    total_22yr_conservation_err = op_totals["revenue_usd"] - (
        op_totals["debt_service_usd"]
        + op_totals["wind_ltsa_usd"]
        + op_totals["bess_ltsa_usd"]
        + op_totals["local_om_and_insurance_usd"]
        + op_totals["direct_tax_usd"]
        + op_totals["other_contractual_outflows_usd"]
        + op_totals["intermediary_fee_usd"]
        + op_totals["total_lease_paid_usd"]
        + op_totals["landowner_equity_cf_usd"]
        + op_totals["intermediary_equity_cf_usd"]
    )
    if abs(total_22yr_conservation_err) > tol:
        raise SpvLandOwnershipWaterfallError(
            "Operating-life cash conservation failed: "
            f"err={total_22yr_conservation_err} exceeds tol={tol}."
        )

    eff_fee_pct = (
        op_totals["intermediary_fee_usd"] / op_totals["revenue_usd"]
        if op_totals["revenue_usd"] > _ZERO
        else _ZERO
    )

    return {
        "schema": cfg["schema"],
        "status": cfg["status"],
        "spv_count": count,
        "intermediary_fee_mode": fee_mode,
        "discount_rate_used": rate,
        "land_ownership": own,
        "lease_timeline": tl,
        "land_covenant": cfg["land_covenant"],
        "annual_rows": annual_rows,
        "totals": {
            **op_totals,
            "effective_intermediary_fee_pct_of_revenue": eff_fee_pct,
            "landowner_operating_lease_fixed_lkr_yr": (
                base_op_lease_lkr_yr if fixed_in_lkr else None
            ),
            "landowner_target_equity_fixed_lkr_yr": (
                land_eq_lkr_yr if fee_mode == "optimized_residual_sweep" else None
            ),
            "construction_lease_capitalized_usd": total_construction_lease,
            "total_22yr_lease_paid_usd": (
                total_construction_lease + op_totals["total_lease_paid_usd"]
            ),
            "landowner_22yr_total_cf_usd": (
                total_construction_lease + op_totals["landowner_total_cf_usd"]
            ),
            "max_annual_conservation_err_usd": max_abs_conservation_err,
            "operating_life_conservation_err_usd": total_22yr_conservation_err,
        },
        "metrics": {
            "landowner_lease_npv_usd": float(npv(rate, lease_cf_series)),
            "landowner_total_npv_usd": float(npv(rate, landowner_cf_series)),
            "intermediary_total_npv_usd": float(npv(rate, intermediary_cf_series)),
            "landowner_equity_irr": irr(landowner_equity_series),
            "intermediary_equity_irr": irr(intermediary_equity_series),
        },
    }


def _allocate_opex_lines(
    *,
    opex_total: float,
    base_lease_target: float,
    wind_ltsa_target: float,
    bess_ltsa_target: float,
    reconciliation_mode: str,
    deduct_wind_ltsa: bool = True,
    deduct_bess_ltsa: bool = True,
) -> tuple[float, float, float, float]:
    """Split scenario OPEX without double-counting the base operating lease or dropping disabled LTSAs."""
    eff_wind_target = wind_ltsa_target if deduct_wind_ltsa else _ZERO
    eff_bess_target = bess_ltsa_target if deduct_bess_ltsa else _ZERO
    if reconciliation_mode == "additive_ltsa_on_top_of_scenario_opex":
        return eff_wind_target, eff_bess_target, opex_total, _ZERO

    carved_lease = min(opex_total, base_lease_target)
    remaining = opex_total - carved_lease
    wind_alloc = min(remaining, eff_wind_target)
    remaining -= wind_alloc
    bess_alloc = min(remaining, eff_bess_target)
    remaining -= bess_alloc
    return wind_alloc, bess_alloc, remaining, carved_lease


def _resolve_scenario_capacities(
    scen_cfg: Mapping[str, Any],
) -> tuple[float, float]:
    """Resolve wind kW and BESS kWh after applying any declared headline battery."""
    effective = apply_headline_storage_option(dict(scen_cfg))
    gen_block = effective.get("generation")
    raw_techs = (
        gen_block.get("technologies") if isinstance(gen_block, Mapping) else None
    )
    techs: Mapping[str, Any] = raw_techs if isinstance(raw_techs, Mapping) else {}
    wind_entry = techs.get("wind") if isinstance(techs.get("wind"), Mapping) else None
    wind_mw = _ZERO
    if wind_entry is not None and wind_entry.get("capacity_mw") is not None:
        wind_mw = _require_number(
            wind_entry["capacity_mw"], "generation.technologies.wind.capacity_mw"
        )
    else:
        turb = effective.get("turbine")
        res = effective.get("resource")
        res_turb = res.get("turbines") if isinstance(res, Mapping) else None
        proj = effective.get("project")
        if isinstance(turb, Mapping) and turb.get("total_capacity_mw") is not None:
            wind_mw = _require_number(
                turb["total_capacity_mw"], "turbine.total_capacity_mw"
            )
        elif (
            isinstance(res_turb, Mapping)
            and res_turb.get("total_capacity_mw") is not None
        ):
            wind_mw = _require_number(
                res_turb["total_capacity_mw"], "resource.turbines.total_capacity_mw"
            )
        elif (
            isinstance(proj, Mapping)
            and proj.get("capacity_mw") is not None
            and not any(k != "wind" for k in techs)
        ):
            wind_mw = _require_number(proj["capacity_mw"], "project.capacity_mw")

    bess_mwh = _ZERO
    for name, entry in techs.items():
        if not isinstance(entry, Mapping):
            continue
        if (str(name).startswith("bess") or entry.get("type") == "bess") and entry.get(
            "energy_mwh"
        ) is not None:
            bess_mwh += _require_number(
                entry["energy_mwh"], f"generation.technologies.{name}.energy_mwh"
            )
    return wind_mw * _KW_PER_MW, bess_mwh * _KWH_PER_MWH


def _extract_spv_cashflow_series(
    *,
    annual_rows: Sequence[Mapping[str, Any]],
    equity_distributions: Sequence[Mapping[str, Any]],
    tax_cfg: Mapping[str, Any],
    wf: Mapping[str, Any],
    tl: Mapping[str, Any],
    wind_ltsa_target: float,
    bess_ltsa_target: float,
    base_lease_target: float,
    base_lease_targets: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Extract levered SPV cashflow series reconciled with the pipeline output."""
    tol = float(wf["cash_conservation_abs_tol_usd"])
    wht_gross_up = bool(tax_cfg.get("wht_gross_up", False))
    use_ed = len(equity_distributions) == len(annual_rows)
    if equity_distributions and not use_ed:
        raise SpvLandOwnershipWaterfallError(
            "equity_distribution.annual_distributions length "
            f"({len(equity_distributions)}) does not match annual_rows "
            f"({len(annual_rows)})."
        )

    revenues: list[float] = []
    debt_svc: list[float] = []
    wind_ltsa: list[float] = []
    bess_ltsa: list[float] = []
    local_om: list[float] = []
    taxes: list[float] = []
    others: list[float] = []
    balloon_series: list[float] = []
    wht_cash_series: list[float] = []
    opex_vat_total = _ZERO
    opex_pre_vat_total = _ZERO
    carved_total = _ZERO
    max_pipeline_recon_err = _ZERO
    levered_tax_rows = 0
    fx_rates: list[float] = []

    for idx, row in enumerate(annual_rows):
        fx = float(row["fx_rate"])
        if fx <= _ZERO or not math.isfinite(fx):
            raise SpvLandOwnershipWaterfallError(
                f"Invalid fx_rate in annual_rows[{idx}]: {fx!r}."
            )
        fx_rates.append(fx)
        if "opex_lkr" not in row:
            raise SpvLandOwnershipWaterfallError(
                f"annual_rows[{idx}] is missing VAT-inclusive 'opex_lkr'."
            )
        opex_vat_usd = float(row["opex_lkr"]) / fx
        if row.get("opex_usd") is not None:
            pre_vat_usd = float(row["opex_usd"])
            if opex_vat_usd + tol < pre_vat_usd:
                raise SpvLandOwnershipWaterfallError(
                    f"annual_rows[{idx}] VAT-inclusive opex_lkr/fx ({opex_vat_usd}) "
                    f"is below pre-VAT opex_usd ({pre_vat_usd})."
                )
            opex_pre_vat_total += pre_vat_usd
        else:
            opex_pre_vat_total += opex_vat_usd
        opex_vat_total += opex_vat_usd

        ed_row = equity_distributions[idx] if use_ed else None
        rev_usd = float(row["revenue_usd"])
        stat_usd = float(row.get("total_statutory_deductions_lkr", _ZERO)) / fx
        sfee_usd = float(row.get("senior_fee_lkr", _ZERO)) / fx
        standby_usd = float(row.get("bess_standby_cost_lkr", _ZERO)) / fx
        bess_fold_cost_usd = (
            float(row.get("bess_charging_cost_lkr", _ZERO))
            + float(row.get("bess_warranty_draw_lkr", _ZERO))
        ) / fx
        baug_usd = float(row.get("bess_augmentation_capex_lkr", _ZERO)) / fx

        ds_usd = (
            float(ed_row["debt_service_usd"])
            if ed_row is not None and ed_row.get("debt_service_usd") is not None
            else float(row["debt_service_total"])
        )
        balloon_usd = (
            float(ed_row["balloon_resolution_usd"])
            if ed_row is not None and ed_row.get("balloon_resolution_usd") is not None
            else float(row.get("balloon_resolution", _ZERO))
        )
        if wht_gross_up:
            if ed_row is not None and ed_row.get("wht_on_interest_usd") is not None:
                wht_usd = float(ed_row["wht_on_interest_usd"])
            else:
                wht_usd = float(row.get("wht_on_interest", _ZERO)) / fx
        else:
            wht_usd = _ZERO

        if ed_row is not None and ed_row.get("cf_pre_debt_usd") is not None:
            h = float(row.get("risk_haircut_pct", _ZERO))
            if not (_ZERO <= h < _UNIT):
                raise SpvLandOwnershipWaterfallError(
                    f"Invalid risk_haircut_pct in annual_rows[{idx}]: {h!r}."
                )
            haircut_adj = float(ed_row["cf_pre_debt_usd"]) + baug_usd
            posttax_lev = (
                haircut_adj / (_UNIT - h)
                if haircut_adj >= _ZERO
                else haircut_adj / (_UNIT + h)
            )
            lev_tax_raw = (
                rev_usd
                - opex_vat_usd
                - stat_usd
                - standby_usd
                - bess_fold_cost_usd
                - sfee_usd
            ) - posttax_lev
            if lev_tax_raw < -tol:
                raise SpvLandOwnershipWaterfallError(
                    f"Recovered negative levered tax in year {idx + 1}: {lev_tax_raw}."
                )
            tax_usd = _ZERO if lev_tax_raw < _ZERO else lev_tax_raw
            levered_tax_rows += 1
            if ed_row.get("cf_after_debt_usd") is not None:
                raw_posttax_lev = (
                    rev_usd
                    - opex_vat_usd
                    - stat_usd
                    - standby_usd
                    - bess_fold_cost_usd
                    - sfee_usd
                    - tax_usd
                )
                haircut_lev = (
                    raw_posttax_lev * (_UNIT - h)
                    if raw_posttax_lev >= _ZERO
                    else raw_posttax_lev * (_UNIT + h)
                )
                recon_cf = haircut_lev - baug_usd - ds_usd - wht_usd
                expected_cf = float(ed_row["cf_after_debt_usd"])
                err = abs(recon_cf - expected_cf)
                max_pipeline_recon_err = max(max_pipeline_recon_err, err)
                if err > tol:
                    raise SpvLandOwnershipWaterfallError(
                        f"Levered cashflow reconciliation failed in year {idx + 1}: "
                        f"err={err} exceeds tol={tol}."
                    )
        else:
            tax_usd = float(row["tax_lkr"]) / fx

        row_base_target = (
            base_lease_targets[idx]
            if base_lease_targets is not None
            else base_lease_target
        )
        wl, bl, lom, carved = _allocate_opex_lines(
            opex_total=opex_vat_usd,
            base_lease_target=row_base_target,
            wind_ltsa_target=wind_ltsa_target,
            bess_ltsa_target=bess_ltsa_target,
            reconciliation_mode=wf["opex_reconciliation_mode"],
            deduct_wind_ltsa=bool(wf.get("deduct_wind_ltsa", True)),
            deduct_bess_ltsa=bool(wf.get("deduct_bess_ltsa", True)),
        )
        carved_total += carved
        revenues.append(rev_usd)
        debt_svc.append(ds_usd)
        wind_ltsa.append(wl)
        bess_ltsa.append(bl)
        local_om.append(lom)
        taxes.append(tax_usd)
        balloon_series.append(balloon_usd)
        wht_cash_series.append(wht_usd)
        others.append(
            stat_usd
            + sfee_usd
            + standby_usd
            + bess_fold_cost_usd
            + baug_usd
            + wht_usd
            + balloon_usd
        )

    if levered_tax_rows == len(annual_rows):
        tax_basis = "levered_equity_rows"
    elif levered_tax_rows == 0:
        tax_basis = "unlevered_annual_rows"
    else:
        tax_basis = "mixed"

    return {
        "revenues": revenues,
        "debt_svc": debt_svc,
        "wind_ltsa": wind_ltsa,
        "bess_ltsa": bess_ltsa,
        "local_om": local_om,
        "taxes": taxes,
        "others": others,
        "fx_rates": fx_rates,
        "tax_basis": tax_basis,
        "wht_gross_up": wht_gross_up,
        "opex_vat_inclusive_total_usd": opex_vat_total,
        "opex_pre_vat_total_usd": opex_pre_vat_total,
        "opex_unrecoverable_vat_total_usd": opex_vat_total - opex_pre_vat_total,
        "base_lease_carved_from_opex_usd": carved_total,
        "balloon_resolution_total_usd": sum(balloon_series),
        "wht_on_interest_cash_total_usd": sum(wht_cash_series),
        "max_pipeline_levered_cf_recon_err_usd": max_pipeline_recon_err,
    }


def evaluate_spv_land_lease_waterfall_for_scenario(
    scenario_path_or_cfg: str | Path | Mapping[str, Any],
    *,
    config_path: str | Path | None = None,
    spv_count: int | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Evaluate a scenario via ``evaluate_with_overrides`` and apply the SPV waterfall."""
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.loader.unique_keys import load_unique_yaml

    if isinstance(scenario_path_or_cfg, (str, Path)):
        raw_path = Path(scenario_path_or_cfg)
        resolved_scen = (
            raw_path
            if raw_path.is_absolute()
            else Path(repo_root or _REPO_ROOT) / raw_path
        )
        scen_cfg = load_unique_yaml(
            resolved_scen.read_text(encoding="utf-8"), resolved_scen
        )
        if not isinstance(scen_cfg, Mapping):
            raise SpvLandOwnershipWaterfallError(
                f"Scenario {scenario_path_or_cfg} must parse to a YAML mapping."
            )
        full = evaluate_with_overrides(
            str(resolved_scen), overrides={}, return_full_result=True
        )
    else:
        scen_cfg = scenario_path_or_cfg
        full = evaluate_with_overrides(
            raw_config=dict(scen_cfg), overrides={}, return_full_result=True
        )

    spv_block = scen_cfg.get("spv_commercial_structure")
    chosen_cfg_path: str | Path | None = None
    chosen_count = _MIN_SPV_COUNT
    if isinstance(spv_block, Mapping):
        if spv_block.get("enabled") is False and config_path is None:
            raise SpvLandOwnershipWaterfallError(
                "spv_commercial_structure.enabled is false; pass explicit config_path "
                "to override."
            )
        if spv_block.get("config_path"):
            chosen_cfg_path = str(spv_block["config_path"])
        if spv_block.get("spv_count") is not None:
            chosen_count = _require_int(
                spv_block["spv_count"],
                "spv_commercial_structure.spv_count",
                minimum=_MIN_SPV_COUNT,
            )
    if config_path is not None:
        chosen_cfg_path = config_path
    if chosen_cfg_path is None:
        raise SpvLandOwnershipWaterfallError(
            "The scenario does not name its land-lease file: give "
            "spv_commercial_structure.config_path. Another project's lease terms are "
            "never used in its place."
        )
    if spv_count is not None:
        chosen_count = _require_int(spv_count, "spv_count", minimum=_MIN_SPV_COUNT)

    wf_cfg = load_spv_waterfall_config(chosen_cfg_path, repo_root=repo_root)
    wf = wf_cfg["intermediary_waterfall"]
    tl = wf_cfg["lease_timeline"]

    raw_annual_rows = full["annual_rows"]
    if not isinstance(raw_annual_rows, Sequence) or isinstance(
        raw_annual_rows, (str, bytes)
    ):
        raise SpvLandOwnershipWaterfallError(
            "Evaluation result 'annual_rows' must be a sequence of row mappings."
        )
    annual_rows: Sequence[Mapping[str, Any]] = raw_annual_rows
    o_yrs = tl["operating_years"]
    if len(annual_rows) != o_yrs:
        raise SpvLandOwnershipWaterfallError(
            f"Scenario annual_rows length ({len(annual_rows)}) does not match "
            f"lease_timeline.operating_years ({o_yrs})."
        )

    wind_kw, bess_kwh = _resolve_scenario_capacities(scen_cfg)
    if wf["deduct_wind_ltsa"] and wf["wind_ltsa_usd_per_kw_yr"] > _ZERO:
        if wind_kw <= _ZERO:
            raise SpvLandOwnershipWaterfallError(
                "wind_ltsa_usd_per_kw_yr > 0 requires positive resolved wind capacity."
            )
    if wf["deduct_bess_ltsa"] and wf["bess_ltsa_usd_per_kwh_yr"] > _ZERO:
        if bess_kwh <= _ZERO:
            raise SpvLandOwnershipWaterfallError(
                "bess_ltsa_usd_per_kwh_yr > 0 requires positive resolved BESS energy."
            )
    wind_ltsa_target = wf["wind_ltsa_usd_per_kw_yr"] * wind_kw
    bess_ltsa_target = wf["bess_ltsa_usd_per_kwh_yr"] * bess_kwh
    base_lease_target = tl["operating_lease_base_annual_usd"] * chosen_count
    row_base_targets: list[float] | None = None
    if tl["landowner_payments_fixed_in_lkr"]:
        row_base_targets = []
        for idx, row in enumerate(annual_rows):
            row_fx = float(row["fx_rate"])
            if row_fx <= _ZERO or not math.isfinite(row_fx):
                raise SpvLandOwnershipWaterfallError(
                    f"Invalid fx_rate in annual_rows[{idx}]: {row_fx!r}."
                )
            row_base_targets.append(
                (tl["operating_lease_base_annual_lkr"] / row_fx) * chosen_count
            )

    ed_block = full.get("equity_distribution")
    raw_ads = (
        ed_block.get("annual_distributions") if isinstance(ed_block, Mapping) else None
    )
    eq_dists: Sequence[Mapping[str, Any]] = (
        raw_ads
        if isinstance(raw_ads, Sequence) and not isinstance(raw_ads, (str, bytes))
        else ()
    )
    tax_block = scen_cfg.get("tax")
    tax_cfg = tax_block if isinstance(tax_block, Mapping) else {}

    extracted = _extract_spv_cashflow_series(
        annual_rows=annual_rows,
        equity_distributions=eq_dists,
        tax_cfg=tax_cfg,
        wf=wf,
        tl=tl,
        wind_ltsa_target=wind_ltsa_target,
        bess_ltsa_target=bess_ltsa_target,
        base_lease_target=base_lease_target,
        base_lease_targets=row_base_targets,
    )

    returns_cfg = scen_cfg.get("returns") or {}
    raw_disc = returns_cfg.get("equity_discount_rate")
    disc_rate = (
        wf_cfg["discounting"]["fallback_discount_rate"]
        if raw_disc is None
        else _require_number(raw_disc, "returns.equity_discount_rate")
    )

    result = compute_spv_land_lease_waterfall(
        wf_cfg,
        revenues_usd=extracted["revenues"],
        debt_service_usd=extracted["debt_svc"],
        wind_ltsa_usd=extracted["wind_ltsa"],
        bess_ltsa_usd=extracted["bess_ltsa"],
        local_om_and_insurance_usd=extracted["local_om"],
        direct_tax_usd=extracted["taxes"],
        other_contractual_outflows_usd=extracted["others"],
        fx_rates=extracted["fx_rates"],
        discount_rate=disc_rate,
        spv_count=chosen_count,
    )
    result["config_path"] = str(chosen_cfg_path)
    result["reconciliation"] = {
        "opex_reconciliation_mode": wf["opex_reconciliation_mode"],
        "tax_basis": extracted["tax_basis"],
        "wht_gross_up": extracted["wht_gross_up"],
        "resolved_wind_kw": wind_kw,
        "resolved_bess_kwh": bess_kwh,
        "scenario_opex_total_usd": extracted["opex_vat_inclusive_total_usd"],
        "scenario_opex_pre_vat_total_usd": extracted["opex_pre_vat_total_usd"],
        "scenario_opex_unrecoverable_vat_total_usd": extracted[
            "opex_unrecoverable_vat_total_usd"
        ],
        "base_lease_carved_from_opex_usd": extracted["base_lease_carved_from_opex_usd"],
        "balloon_resolution_total_usd": extracted["balloon_resolution_total_usd"],
        "wht_on_interest_cash_total_usd": extracted["wht_on_interest_cash_total_usd"],
        "max_pipeline_levered_cf_recon_err_usd": extracted[
            "max_pipeline_levered_cf_recon_err_usd"
        ],
    }
    return result


__all__ = [
    "SCHEMA_ID",
    "SpvLandOwnershipWaterfallError",
    "compute_spv_land_lease_waterfall",
    "evaluate_spv_land_lease_waterfall_for_scenario",
    "load_spv_waterfall_config",
    "validate_spv_commercial_structure_block",
    "validate_spv_waterfall_config",
]
