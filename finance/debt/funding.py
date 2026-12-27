"""Sources and uses of funds for the financed project cost."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple

from finance.debt.capex import _extract_capex_base_usd, _extract_capex_usd
from finance.debt.dsra_terms import (
    _financing_section,
    resolve_dsra_funding_form,
    resolve_dsra_lc_fee_rate,
    resolve_dsra_terms_basis,
)
from finance.debt.helpers import (
    _as_float,
    _required_number,
    _revenue_guarantee_enabled,
)
from finance.debt.upfront_fee import upfront_fee_cash
from finance.import_levies import compute_capex_uplift_usd, resolve_indirect_taxes


def _resolve_dsra_target_months(
    dsra_cfg: Mapping[str, Any],
    fin: Mapping[str, Any],
    reserves: Mapping[str, Any],
    prefix: str = "Financing_Terms.",
) -> Tuple[float, str]:
    """Return the DSRA target months and the key that set them, in one walk (#920, #1429).

    Precedence, within the financing section ``prefix`` names: ``dsra.target_months``, then
    ``dsra_months``, then ``reserves.dsra_months``. A key that is present shadows the rungs
    below it, as the nested ``dict.get`` read always did, so a present key whose value is
    null or not a number is refused naming that key.

    There is no code default (#1429, inventory group D08): the engine used to fill absent
    months with 6, a Dutch Bay figure, labelled ``code_default``. The owner's #920 ruling
    keeps 6 months as a labelled assumption until a term sheet sets it; the figure now comes
    from the scenario YAML, and ``dsra_target_basis`` still labels it an assumption.

    The months may not be negative (#1862).

    Raises:
        ValueError: If no key declares the months, or the winning key is not a number or
            is negative.
    """
    for mapping, key, path in (
        (dsra_cfg, "target_months", f"{prefix}dsra.target_months"),
        (fin, "dsra_months", f"{prefix}dsra_months"),
        (reserves, "dsra_months", f"{prefix}reserves.dsra_months"),
    ):
        if key in mapping:
            return _required_number(mapping[key], path, minimum=0.0), path
    # Name the path scenarios author: nested under ``reserves`` in the canonical
    # ``Financing_Terms`` schema, flat in the simple ``financing``/``debt`` schemas.
    leaf = "reserves.dsra_months" if prefix == "Financing_Terms." else "dsra_months"
    path = f"{prefix}{leaf}"
    return _required_number(None, path, minimum=0.0), path


def _mapping_at(section: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = section.get(key)
    return value if isinstance(value, Mapping) else {}


def resolve_dsra_target_months(config: Mapping[str, Any]) -> Tuple[float, str]:
    """The DSRA target months and their key, read as :func:`_build_funding` reads them.

    The months are read from the section the debt layer reads its terms from
    (``Financing_Terms``, else ``financing``, else ``debt``, else the top level), as the
    #1429 sizing terms are, so a scenario on the simple ``debt:`` schema declares them
    without switching schema. Under ``Financing_Terms`` the keys and their precedence are
    unchanged.
    Strict pre-flight calls this so it refuses exactly what the debt engine refuses.
    """
    section, prefix = _financing_section(config)
    return _resolve_dsra_target_months(
        _mapping_at(section, "dsra"),
        section,
        _mapping_at(section, "reserves"),
        prefix,
    )


def _build_funding(config: Dict[str, Any], core: Dict[str, Any]) -> Dict[str, Any]:
    """Sources-and-Uses for the project, plus (opt-in) a DSRA funded at financial close.

    Wires the previously-decorative ``Financing_Terms.dsra_months`` / capex financing_fees
    into an explicit funding structure. When ``Financing_Terms.dsra.fund_at_close`` is true,
    the Debt Service Reserve (``target_months`` of year-1 debt service) is funded UP FRONT
    by additional equity — a prudent-lender structure — rather than built from operating
    cash; this raises the equity drawn at close and modestly lowers equity IRR. Default-off:
    ``initial_dsra`` is 0 and the equity investment is unchanged (CAPEX - debt).

    Balanced by construction: senior debt funds CAPEX-gearing + its own IDC; equity funds the
    CAPEX equity portion + the initial DSRA; so uses (CAPEX + IDC + DSRA) == sources. An
    upfront fee declared as paid from equity (#1629) is one more use, met by equity.
    """
    # The funding form (``dsra.funding_form``, or the older ``dsra.fund_at_close`` flag) is
    # read from the same section as the DSRA months, so on the simple ``financing:`` or
    # ``debt:`` schema it is honoured as the months are, not ignored without a message
    # (#1862, findings A-1 and DOM-3 on #1860; #1399 Part B slice 1).
    funding_form, funding_form_source = resolve_dsra_funding_form(config)
    fund_at_close = funding_form == "cash_at_close"
    lc_fee_rate, lc_fee_source = resolve_dsra_lc_fee_rate(config)
    terms_basis, terms_basis_source = resolve_dsra_terms_basis(config)
    # DSRA months precedence: dsra.target_months -> Financing_Terms.dsra_months ->
    # Financing_Terms.reserves.dsra_months, with no code default (#1429). The canonical
    # nests it under `reserves` (the path scenarios actually author).
    target_months, target_source = resolve_dsra_target_months(config)

    construction_periods = int(_as_float(core.get("construction_periods"), 0))
    ds = core.get("debt_service_total", []) or []
    # Size the DSRA off OPERATING YEAR 1's debt service, not the synthetic half-year
    # "bridge" lead-in period. `debt_service_total` is on the debt timeline built by
    # `_build_cfads_timeline`: when a bridge period is present it sits at index
    # `construction_periods` and operating year 1 is at `construction_periods + 1`, so
    # indexing `construction_periods` directly grabbed the bridge -- which carries only a
    # half-year of interest when `interest_only_years < 2` -- and under-reserved the DSRA
    # (~50% low in the io=0 case), understating equity-at-close and overstating equity IRR.
    # Reuse the engine's own operating-year-1 debt period (row 0 of
    # `annual_row_debt_period_map`, the same period the year-1 DSCR is computed against) so
    # this stays correct whether or not a bridge period exists (audit round-2 DSRA fix).
    period_map = core.get("annual_row_debt_period_map") or []
    op_year1_period = (
        int(period_map[0]["debt_period"])
        if period_map and "debt_period" in period_map[0]
        else construction_periods
    )
    yr1_ds = float(ds[op_year1_period]) if len(ds) > op_year1_period else 0.0
    initial_dsra = (target_months / 12.0) * yr1_ds if fund_at_close else 0.0

    capex = _extract_capex_usd(config)
    debt_total = _as_float(core.get("debt_total"), 0.0)
    total_idc = _as_float(core.get("total_idc_capitalized"), 0.0)
    senior_debt = debt_total + total_idc
    # #1629: an upfront fee the shareholders pay in cash at close (off unless declared).
    fee_from_equity, upfront_fee = upfront_fee_cash(config, senior_debt)
    equity_total = max(0.0, capex - debt_total) + initial_dsra + fee_from_equity

    # #738 disclosure: the import-levy share INSIDE the gross capex_usd above
    # (duties + unrecoverable VAT, from the same pure cascade the resolver
    # applies). A breakdown line, NOT a new addend — uses_total is unchanged.
    indirect = resolve_indirect_taxes(config)
    import_levies = (
        compute_capex_uplift_usd(_extract_capex_base_usd(config), indirect)
        if indirect is not None and indirect.has_capex_lines
        else 0.0
    )

    financing_fees = 0.0
    cap = config.get("capex")
    if isinstance(cap, Mapping) and isinstance(cap.get("breakdown"), Mapping):
        financing_fees = _as_float(cap["breakdown"].get("financing_fees_usd"), 0.0)

    uses_total = capex + total_idc + initial_dsra + fee_from_equity
    sources_total = senior_debt + equity_total
    if abs(uses_total - sources_total) >= 1.0:
        raise ValueError(
            "Unbalanced Sources & Uses in debt funding table: "
            f"uses_total_usd={uses_total:.2f} vs sources_total_usd={sources_total:.2f} "
            f"(debt_total={debt_total:.2f}, capex={capex:.2f})."
        )
    # P3-COV-05 (#1399 part A): state the reserve and payment-support basis outright. With
    # fund_at_close off (the committed scenarios) the DSRA at close is ZERO and the
    # target_months reserve is built from operating cash in the equity waterfall.
    # use_revenue_guarantee only loads a guarantee fee into the cost of debt
    # (analytics.pipeline_v14_enhanced._debt_fee_rate); no payment-support cash flow
    # exists anywhere in the engine, whichever way the flag is set.
    payment_support = {
        # The same reading _debt_fee_rate applies, so the disclosure cannot disagree with
        # whether the fee was charged.
        "use_revenue_guarantee": _revenue_guarantee_enabled(config),
        "treatment": "fee_in_cost_of_debt_only",
        "payment_support_cash_flow_modelled": False,
    }
    funding: Dict[str, Any] = {
        "fund_at_close": fund_at_close,
        "dsra_funding_form": funding_form,
        "dsra_funding_form_source": funding_form_source,
        "dsra_target_months": round(target_months, 2),
        "dsra_target_source": target_source,
        "dsra_target_basis": terms_basis,
        "dsra_target_basis_source": terms_basis_source,
        # #920 DOM-1: what these months size. With fund_at_close off they size nothing;
        # the reserve built from operating cash is sized by the equity waterfall's own
        # ``min_reserve_months``, labelled in ``equity_distribution.equity_summary``.
        "dsra_target_governs": (
            "initial_dsra_at_close"
            if fund_at_close
            else "nothing_reserve_sized_by_equity_min_reserve_months"
        ),
        "initial_dsra_usd": round(initial_dsra, 2),
        "dsra_at_close_basis": (
            "funded_at_close"
            if fund_at_close
            else (
                "none_letter_of_credit"
                if funding_form == "letter_of_credit"
                else "none_built_from_operating_cash"
            )
        ),
        # Slice 1b: the LC fee is charged in the equity waterfall on the LC amount, which
        # is the waterfall's min_reserve_months of each year's debt service.
        "dsra_lc_fee_rate": lc_fee_rate,
        "dsra_lc_fee_rate_source": lc_fee_source,
        "payment_support": payment_support,
        "financing_fees_in_capex_usd": round(financing_fees, 2),
        "sources_and_uses": {
            "uses": {
                "capex_usd": round(capex, 2),
                # of-which disclosure (#738): import duties + unrecoverable VAT
                # already inside capex_usd; NOT added to uses_total again.
                "import_levies_usd": round(import_levies, 2),
                "idc_usd": round(total_idc, 2),
                "initial_dsra_usd": round(initial_dsra, 2),
            },
            "sources": {
                "senior_debt_usd": round(senior_debt, 2),
                "equity_usd": round(equity_total, 2),
            },
            "uses_total_usd": round(uses_total, 2),
            "sources_total_usd": round(sources_total, 2),
            "balanced": abs(uses_total - sources_total) < 1.0,
        },
    }
    # Published only when the scenario declares who pays the fee, so that every other
    # scenario's funding table keeps the lines it had.
    if upfront_fee is not None:
        funding["upfront_fee"] = upfront_fee
        if fee_from_equity > 0.0:
            uses = funding["sources_and_uses"]["uses"]
            uses["upfront_fee_usd"] = round(fee_from_equity, 2)
    return funding
