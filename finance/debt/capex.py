"""CAPEX extraction for debt sizing, with its placeholder guard."""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, Mapping

from finance.cashflow_v14_utils import CAPEX_TOTAL_PATHS, resolve_first
from finance.cost_input_currency import validate_cost_input_currencies
from finance.debt.helpers import (
    _derives_capex_from_breakdown,
    _lookup_case_insensitive,
    _section_case_insensitive,
)
from finance.debt.placeholders import _allow_toy_capex_fallback
from finance.import_levies import compute_capex_uplift_usd, resolve_indirect_taxes

# The engine logged as ``finance.debt_v14`` before the split; keep that name so
# log filters and caplog assertions still see these records.
logger = logging.getLogger("finance.debt_v14")


def _require_positive_capex_scalar(value: Any, path: str) -> float:
    """Require a finite, positive, non-boolean numeric CAPEX amount."""
    if isinstance(value, bool):
        raise ValueError(f"{path} must be a finite positive number, got bool {value!r}")
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"{path} must be a finite positive number, got {value!r}"
        ) from exc
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{path} must be a finite positive number, got {value!r}")
    return numeric


def _extract_capex_base_usd(params: Dict[str, Any]) -> float:
    """Extract the PRE-LEVY CAPEX base from config (v14, legacy and compact schemas).

    When ``capex.derive_from_breakdown`` is true, CAPEX is computed BOTTOM-UP as the
    sum of the numeric line items under ``capex.breakdown`` (single source of truth, no
    flat-total/breakdown divergence). Otherwise the flat ``capex.usd_total`` (etc.) is
    used. If both a derived sum and an explicit ``usd_total`` are present, they are
    cross-checked and a mismatch >0.5% raises (CESSPIT: the two must not silently differ).

    #738: this is the pre-``taxes_indirect`` base — ``capex.usd_total`` stays the
    PRE-LEVY figure (the WBS breakdown-sums-to-usd_total invariant and the 0.5%
    cross-check both keep operating on it, with no tolerance interaction from the
    levies). The financed, levy-inclusive total is the :func:`_extract_capex_usd`
    wrapper below.
    """
    from finance.capex_price_basis import refuse_unapplied_price_basis
    from finance.native_cost_inputs import normalize_native_capex

    params = normalize_native_capex(params)
    validate_cost_input_currencies(params)
    refuse_unapplied_price_basis(params, "the debt capex resolver")
    # The readers of the total take these names in different orders, so two different
    # amounts could size the debt on one and the returns on the other.
    resolve_first(params, *CAPEX_TOTAL_PATHS)
    capex_section = _section_case_insensitive(params, "capex")
    if capex_section and _derives_capex_from_breakdown(capex_section):
        breakdown = _lookup_case_insensitive(capex_section, "breakdown")
        if not isinstance(breakdown, Mapping):
            raise ValueError(
                "capex.derive_from_breakdown is set but capex.breakdown is missing or "
                "not a mapping of line items"
            )
        # A monetary line must not disappear from the derived total because it
        # happens to be a string, boolean or nested object. Preserve signed
        # adjustments and zero lines; require a finite positive aggregate.
        amounts: list[float] = []
        for key, value in breakdown.items():
            # Existing price-basis and debt contracts carry descriptive text
            # and the Boolean inclusion annotation alongside monetary lines.
            # Only these named, correctly typed metadata fields are excluded;
            # never silently drop an invalid monetary amount.
            if (key in ("note", "label") and isinstance(value, str)) or (
                key == "included" and isinstance(value, bool)
            ):
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"capex.breakdown.{key} must be a finite number")
            try:
                amount = float(value)
            except OverflowError as exc:
                raise ValueError(
                    f"capex.breakdown.{key} must be a finite number"
                ) from exc
            if not math.isfinite(amount):
                raise ValueError(f"capex.breakdown.{key} must be a finite number")
            amounts.append(amount)
        line_total = sum(amounts)
        if not math.isfinite(line_total) or line_total <= 0:
            raise ValueError(
                "capex.breakdown sums to <= 0; provide positive line items"
            )

        # AACE QRA contingency: when capex.contingency.method == 'qra', the contingency
        # is RECOMPUTED from the base cost (breakdown minus its contingency line) + the
        # risk inputs, instead of the fixed line item. Otherwise the fixed breakdown sum
        # stands and is cross-asserted against usd_total.
        from analytics.cost.contingency import contingency_is_qra, resolve_contingency

        if contingency_is_qra(capex_section):
            # QRA intentionally OVERRIDES any stated capex.usd_total (the contingency is
            # recomputed from the risk inputs), so there is no usd_total cross-check here.
            # The NPV/IRR capex base is kept consistent by routing metrics._derive_capex_usd
            # through this same resolver when derive_from_breakdown is set (no divergence).
            contingency_line = float(
                _lookup_case_insensitive(breakdown, "contingency_usd") or 0.0
            )
            base_cost = line_total - contingency_line
            derived = (
                base_cost
                + resolve_contingency(base_cost, capex_section).contingency_usd
            )
            if not math.isfinite(derived) or derived <= 0:
                raise ValueError(
                    "QRA-derived CAPEX is <= 0; check the breakdown / risk inputs"
                )
            return derived

        derived = line_total
        stated = _lookup_case_insensitive(capex_section, "usd_total")
        if stated is not None:
            if isinstance(stated, bool) or not isinstance(stated, (int, float)):
                raise ValueError(
                    "capex.usd_total must be a finite positive number when supplied"
                )
            try:
                flat = float(stated)
            except OverflowError as exc:
                raise ValueError(
                    "capex.usd_total must be a finite positive number when supplied"
                ) from exc
            if not math.isfinite(flat) or flat <= 0:
                raise ValueError(
                    "capex.usd_total must be a finite positive number when supplied"
                )
            if abs(flat - derived) / derived > 0.005:
                raise ValueError(
                    f"capex.breakdown sums to {derived:,.0f} but capex.usd_total is "
                    f"{float(stated):,.0f} (>0.5% mismatch) — reconcile the two"
                )
        return derived

    for section_name, keys in (
        ("finance", ("capex_total_usd", "capex_usd")),
        ("capex", ("usd_total", "capex_total_usd", "total_capex_usd", "total_capex")),
        ("costs", ("capex_total_usd", "capex_usd", "total_capex_usd", "total_capex")),
    ):
        section = _section_case_insensitive(params, section_name)
        if not section:
            continue
        for key in keys:
            value = _lookup_case_insensitive(section, key)
            if value is not None:
                return _require_positive_capex_scalar(value, f"{section_name}.{key}")

    for key in ("capex_usd_total", "capex_total_usd", "total_capex_usd"):
        value = _lookup_case_insensitive(params, key)
        if value is not None:
            return _require_positive_capex_scalar(value, key)

    if _allow_toy_capex_fallback(params):
        logger.warning(
            "CAPEX extractor: no recognized key found. "
            "Using explicit toy fallback CAPEX=100.0"
        )
        return 100.0

    raise ValueError(
        "CAPEX extractor: no recognized CAPEX key found in finance/capex/costs "
        "sections or top-level CAPEX aliases. Set allow_toy_fallback=true only "
        "for explicit toy/test scenarios."
    )


def _extract_capex_usd(
    params: Dict[str, Any],
    *,
    include_import_levies: bool = True,
    include_bess_fold: bool = True,
) -> float:
    """Financed CAPEX in USD: the pre-levy base plus capitalized import levies (#738).

    THE single capex resolution seam (debt sizing, dual-DSCR detail, sources &
    uses / equity, and — by delegation — ``analytics.core.metrics`` NPV base and
    ``finance.equity_distribution_v14_hydra``). When the config declares a
    ``taxes_indirect:`` block, the import duties + unrecoverable capex VAT
    capitalize on top of the base (single uplift source:
    ``finance.import_levies``), so debt sizing, IDC (financed duties attract IDC),
    gearing, equity and the depreciable base all gross the identical uplift.
    When ``bess_economics.fold_into_spv_cfads`` is ``True`` (with
    ``include_landed_capex_in_spv_capex=True``), incremental landed CIF+duty+freight
    BESS CAPEX is added without double-levying ``taxes_indirect``.
    ABSENT blocks => the base, byte-identical.

    ``include_import_levies=False`` returns the PRE-LEVY base — used by the capex
    Monte Carlo (``analytics.cost.mc_capex``) so a trial perturbs the base and the
    pipeline re-applies levies on the perturbed base, instead of levying an
    already-grossed total twice. ``include_bess_fold=False`` returns the pre-fold
    plant base so MC perturbation does not double-add folded BESS CAPEX.
    """
    from finance.bess_project_economics import (
        bess_folded_landed_capex_usd,
        has_folded_bess_capex,
    )
    from finance.native_cost_inputs import normalize_native_capex

    params = normalize_native_capex(params)
    base = _extract_capex_base_usd(params)
    bess_fold_usd = (
        bess_folded_landed_capex_usd(params)
        if include_bess_fold and has_folded_bess_capex(params)
        else 0.0
    )
    if not include_import_levies:
        return base + bess_fold_usd if bess_fold_usd else base
    indirect = resolve_indirect_taxes(params)
    if indirect is None or not indirect.has_capex_lines:
        return base + bess_fold_usd if bess_fold_usd else base
    total = base + compute_capex_uplift_usd(base, indirect)
    return total + bess_fold_usd if bess_fold_usd else total
