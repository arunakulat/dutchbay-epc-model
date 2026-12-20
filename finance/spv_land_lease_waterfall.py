"""Config-first SPV landowner-majority and 22-year lease-back waterfall (#2541).

Every commercial share, threshold, timeline length, lease floor, LTSA rate, intermediary
fee, discount fallback, and reconciliation tolerance is read from YAML (``ARCH-01``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from finance.irr import irr, npv

SCHEMA_ID = "dutchbay.spv.land_ownership_lease_waterfall.v1"
DEFAULT_CONFIG_REL = Path("config/spv/land_ownership_lease_waterfall.yaml")
_REPO_ROOT = Path(__file__).resolve().parents[1]

_TOP_KEYS = frozenset(
    {
        "schema",
        "status",
        "authority_note",
        "land_ownership",
        "lease_timeline",
        "intermediary_waterfall",
        "discounting",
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
        "construction_lease_accounting",
        "construction_lease_annual_usd",
        "operating_lease_accounting",
        "operating_lease_base_annual_usd",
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
        "intermediary_fee_pct_of_revenue",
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
_ZERO = 0.0
_KW_PER_MW = 1000.0
_KWH_PER_MWH = 1000.0
_MIN_SPV_COUNT = 1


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
    config_path: str | Path, *, repo_root: Path | None = None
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
    joined = root / candidate
    if joined.is_symlink():
        raise SpvLandOwnershipWaterfallError(
            f"config_path must not be a symlink: {raw_str!r}."
        )
    resolved = joined.resolve()
    if not resolved.is_relative_to(root):
        raise SpvLandOwnershipWaterfallError(
            f"config_path escapes repository root: {raw_str!r}."
        )
    if not resolved.is_file():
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
    if landowner_share <= majority_threshold:
        raise SpvLandOwnershipWaterfallError(
            "land_ownership.landowner_equity_share must be strictly > "
            f"{majority_threshold} (majority ownership required), got {landowner_share}."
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

    wf = _require_mapping(cfg["intermediary_waterfall"], "intermediary_waterfall")
    _require_exact_keys(wf, _WATERFALL_KEYS, "intermediary_waterfall")
    offtaker_role = _require_non_empty_str(
        wf["offtaker_collection_role"],
        "intermediary_waterfall.offtaker_collection_role",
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
            "construction_lease_accounting": construction_lease_accounting,
            "construction_lease_annual_usd": construction_lease_annual_usd,
            "operating_lease_accounting": operating_lease_accounting,
            "operating_lease_base_annual_usd": operating_lease_base_annual_usd,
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
            "intermediary_fee_pct_of_revenue": fee_pct,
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
        "discounting": {
            "discount_rate_source": discount_rate_source,
            "fallback_discount_rate": fallback_discount_rate,
        },
    }


def load_spv_waterfall_config(
    config_path: str | Path = DEFAULT_CONFIG_REL,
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
        return
    try:
        load_spv_waterfall_config(block["config_path"], repo_root=repo_root)
    except (SpvLandOwnershipWaterfallError, OSError, yaml.YAMLError) as exc:
        errors.append(f"spv_commercial_structure: {exc}")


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

    rate = (
        disc["fallback_discount_rate"]
        if discount_rate is None
        else _require_number(discount_rate, "discount_rate")
    )

    constr_lease_yr = tl["construction_lease_annual_usd"] * count
    base_op_lease_yr = tl["operating_lease_base_annual_usd"] * count
    land_share = own["landowner_equity_share"]
    interm_share = own["intermediary_equity_share"]
    fee_pct = wf["intermediary_fee_pct_of_revenue"]
    var_share = wf["variable_lease_share_of_net_surplus"]
    allow_neg_var: bool = wf["allow_negative_variable_lease"]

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
        fee = r * fee_pct if wf["deduct_intermediary_fee"] else _ZERO

        pre_lease_net = r - (d + wl + bl + lom + tx + oth + fee)
        if allow_neg_var:
            base_paid = base_op_lease_yr
            shortfall = _ZERO
            var_lease = (pre_lease_net - base_paid) * var_share
        else:
            avail_for_base = max(_ZERO, pre_lease_net)
            base_paid = min(base_op_lease_yr, avail_for_base)
            shortfall = base_op_lease_yr - base_paid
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

    return {
        "schema": cfg["schema"],
        "status": cfg["status"],
        "spv_count": count,
        "discount_rate_used": rate,
        "land_ownership": own,
        "lease_timeline": tl,
        "annual_rows": annual_rows,
        "totals": {
            **op_totals,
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
) -> tuple[float, float, float, float]:
    """Split scenario OPEX without double-counting the base operating lease."""
    if reconciliation_mode == "additive_ltsa_on_top_of_scenario_opex":
        return wind_ltsa_target, bess_ltsa_target, opex_total, _ZERO

    carved_lease = min(opex_total, base_lease_target)
    remaining = opex_total - carved_lease
    wind_alloc = min(remaining, wind_ltsa_target)
    remaining -= wind_alloc
    bess_alloc = min(remaining, bess_ltsa_target)
    remaining -= bess_alloc
    return wind_alloc, bess_alloc, remaining, carved_lease


def evaluate_spv_land_lease_waterfall_for_scenario(
    scenario_path_or_cfg: str | Path | Mapping[str, Any],
    *,
    config_path: str | Path | None = None,
    spv_count: int | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Evaluate a scenario via ``evaluate_with_overrides`` and apply the SPV waterfall."""
    from analytics.evaluation_v14 import evaluate_with_overrides

    if isinstance(scenario_path_or_cfg, (str, Path)):
        raw_path = Path(scenario_path_or_cfg)
        resolved_scen = (
            raw_path
            if raw_path.is_absolute()
            else Path(repo_root or _REPO_ROOT) / raw_path
        )
        scen_cfg = yaml.safe_load(resolved_scen.read_text(encoding="utf-8"))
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
    chosen_cfg_path: str | Path = DEFAULT_CONFIG_REL
    chosen_count = _MIN_SPV_COUNT
    if isinstance(spv_block, Mapping):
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

    techs = (scen_cfg.get("generation") or {}).get("technologies") or {}
    wind_kw = float((techs.get("wind") or {}).get("capacity_mw", _ZERO)) * _KW_PER_MW
    bess_kwh = (
        float((techs.get("bess_1") or {}).get("energy_mwh", _ZERO)) * _KWH_PER_MWH
    )
    wind_ltsa_target = wf["wind_ltsa_usd_per_kw_yr"] * wind_kw
    bess_ltsa_target = wf["bess_ltsa_usd_per_kwh_yr"] * bess_kwh
    base_lease_target = tl["operating_lease_base_annual_usd"] * chosen_count

    revenues: list[float] = []
    debt_svc: list[float] = []
    wind_ltsa: list[float] = []
    bess_ltsa: list[float] = []
    local_om: list[float] = []
    taxes: list[float] = []
    others: list[float] = []
    carved_total = _ZERO
    scenario_opex_total = _ZERO

    for row in annual_rows:
        fx = float(row["fx_rate"])
        if fx <= _ZERO or not math.isfinite(fx):
            raise SpvLandOwnershipWaterfallError(
                f"Invalid fx_rate in annual_rows: {fx!r}."
            )
        opex_usd = float(row["opex_usd"])
        scenario_opex_total += opex_usd
        wl, bl, lom, carved = _allocate_opex_lines(
            opex_total=opex_usd,
            base_lease_target=base_lease_target,
            wind_ltsa_target=wind_ltsa_target,
            bess_ltsa_target=bess_ltsa_target,
            reconciliation_mode=wf["opex_reconciliation_mode"],
        )
        carved_total += carved
        revenues.append(float(row["revenue_usd"]))
        debt_svc.append(float(row["debt_service_total"]))
        wind_ltsa.append(wl)
        bess_ltsa.append(bl)
        local_om.append(lom)
        taxes.append(float(row["tax_lkr"]) / fx)
        others.append(
            (
                float(row.get("total_statutory_deductions_lkr", _ZERO))
                + float(row.get("senior_fee_lkr", _ZERO))
                + float(row.get("bess_augmentation_capex_lkr", _ZERO))
            )
            / fx
            + float(row.get("wht_on_interest", _ZERO))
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
        revenues_usd=revenues,
        debt_service_usd=debt_svc,
        wind_ltsa_usd=wind_ltsa,
        bess_ltsa_usd=bess_ltsa,
        local_om_and_insurance_usd=local_om,
        direct_tax_usd=taxes,
        other_contractual_outflows_usd=others,
        discount_rate=disc_rate,
        spv_count=chosen_count,
    )
    result["config_path"] = str(chosen_cfg_path)
    result["reconciliation"] = {
        "opex_reconciliation_mode": wf["opex_reconciliation_mode"],
        "scenario_opex_total_usd": scenario_opex_total,
        "base_lease_carved_from_opex_usd": carved_total,
    }
    return result


__all__ = [
    "DEFAULT_CONFIG_REL",
    "SCHEMA_ID",
    "SpvLandOwnershipWaterfallError",
    "compute_spv_land_lease_waterfall",
    "evaluate_spv_land_lease_waterfall_for_scenario",
    "load_spv_waterfall_config",
    "validate_spv_commercial_structure_block",
    "validate_spv_waterfall_config",
]
