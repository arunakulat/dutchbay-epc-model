"""Explicit balanced-cent presentation for a verified USD funding calculation.

No cashflow or debt solver changes. Validate the unrounded engine identities
and original independently rounded disclosures before allocating presentation
residuals. A residual is reported, never waived or treated as extra funding.
"""

from copy import deepcopy
from decimal import Decimal
from math import fsum, isclose, isfinite
from typing import Any, Mapping

from analytics.contracts.ann_c_financing_preview import _cents, _mapping


def balanced_funding_view(
    core: Mapping[str, Any],
    plan: Mapping[str, Any],
    *,
    gross_cents: int,
    fee_cents: int,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Return explicit cent projections plus the original-vs-projected residuals.

    The existing exact-cent register reconciliation remains mandatory after
    this transformation. No input is mutated. A nonzero residual is possible
    only for a separately rounded quantity derived from the verified raw data.
    """

    def number(v: Any) -> float:
        if type(v) not in (int, float) or not isfinite(v) or v < 0:
            raise ValueError("finite nonnegative raw USD required")
        return float(v)

    def same(a: Any, b: Any, label: str) -> None:
        # Absolute tolerance is solely for binary arithmetic noise, <0.001 cent.
        if not isclose(number(a), number(b), rel_tol=0, abs_tol=0.00001):
            raise ValueError(f"raw {label} mismatch")

    def cent(v: Any) -> int:
        return _cents(number(v), "raw disclosure", engine_raw=True)

    def usd(v: int) -> float:
        return float(Decimal(v) / 100)

    def usd_only(v: Any, keys: tuple[str, str, str]) -> float:
        m = _mapping(v, "tranche")
        if set(m) != set(keys) or any(number(m[k]) != 0 for k in (keys[0], keys[2])):
            raise ValueError("USD-only tranche scope required")
        return number(m[keys[1]])

    if (
        type(gross_cents) is not int
        or type(fee_cents) is not int
        or not 0 <= fee_cents <= gross_cents
    ):
        raise ValueError("exact gross and fee cents required")
    schedule = _mapping(core.get("idc_schedule"), "IDC schedule")
    n = core.get("construction_periods")
    if (
        type(n) is not int
        or n <= 0
        or n != plan.get("construction_periods")
        or set(schedule) != {"LKR", "USD", "DFI"}
        or any(type(v) not in (list, tuple) or len(v) != n for v in schedule.values())
        or any(number(v) != 0 for k in ("LKR", "DFI") for v in schedule[k])
    ):
        raise ValueError("closed USD construction schedule required")
    raw = tuple(number(v) for v in schedule["USD"])
    idc = fsum(raw)
    debt = number(core.get("debt_total"))
    senior = debt + idc
    for payload, key in ((core, "total_idc_capitalized"), (plan, "total_idc")):
        same(payload.get(key), idc, "IDC aggregate")
    same(plan.get("debt_total"), debt, "debt")
    for payload, key, keys, expected in (
        (core, "idc_by_tranche", ("LKR", "USD", "DFI"), idc),
        (plan, "idc_by_tranche", ("lkr", "usd", "dfi"), idc),
        (core, "principal_after_idc", ("LKR", "USD", "DFI"), senior),
        (plan, "principal_by_tranche", ("lkr", "usd", "dfi"), senior),
    ):
        same(usd_only(payload.get(key), keys), expected, key)
    funding = _mapping(plan.get("funding"), "funding")
    bal = _mapping(funding.get("sources_and_uses"), "sources and uses")
    uses = _mapping(bal.get("uses"), "uses")
    sources = _mapping(bal.get("sources"), "sources")
    reserve = _cents(uses.get("initial_dsra_usd"), "DSRA")
    # Joint lane is DSRA-from-operations only. Do not infer unrounded DSRA.
    if (
        reserve != 0
        or funding.get("fund_at_close") is not False
        or _cents(funding.get("initial_dsra_usd"), "DSRA") != 0
    ):
        raise ValueError(
            "cash-funded DSRA requires a separately qualified raw reserve basis"
        )
    gross = usd(gross_cents)
    equity = gross - debt
    total = gross + idc
    if equity < 0:
        raise ValueError("negative equity")
    # First check the actual published cent values, not the projected ones.
    expected_disclosures = {
        "capex": gross_cents,
        "fee": fee_cents,
        "idc": cent(idc),
        "senior": cent(senior),
        "equity": cent(equity),
        "uses": cent(total),
        "sources": cent(senior + equity),
    }
    actual = {
        "capex": _cents(uses.get("capex_usd"), "CAPEX"),
        "fee": _cents(funding.get("financing_fees_in_capex_usd"), "fees"),
        "idc": _cents(uses.get("idc_usd"), "IDC"),
        "senior": _cents(sources.get("senior_debt_usd"), "senior"),
        "equity": _cents(sources.get("equity_usd"), "equity"),
        "uses": _cents(bal.get("uses_total_usd"), "uses total"),
        "sources": _cents(bal.get("sources_total_usd"), "sources total"),
    }
    if (
        actual != expected_disclosures
        or _cents(uses.get("import_levies_usd"), "levies") != 0
        or bal.get("balanced") is not True
    ):
        raise ValueError("original published funding does not match raw source")
    cumulative = [cent(fsum(raw[:i])) for i in range(n + 1)]
    periods = [b - a for a, b in zip(cumulative[:-1], cumulative[1:], strict=True)]
    aggregate = cumulative[-1]
    debt_cents = cent(debt)
    senior_cents = debt_cents + aggregate
    equity_cents = gross_cents - debt_cents
    total_cents = gross_cents + aggregate
    if (
        any(v < 0 for v in periods)
        or sum(periods) != aggregate
        or senior_cents + equity_cents != total_cents
    ):
        raise ValueError("balanced cents projection failed")
    projected = {
        **actual,
        "idc": aggregate,
        "senior": senior_cents,
        "equity": equity_cents,
        "uses": total_cents,
        "sources": total_cents,
    }
    residuals = {k: projected[k] - actual[k] for k in actual}
    period_residuals = [v - cent(x) for v, x in zip(periods, raw, strict=True)]
    if any(abs(x) > 1 for x in [*residuals.values(), *period_residuals]):
        raise ValueError("unexpected non-rounding residual")
    c, p = deepcopy(dict(core)), deepcopy(dict(plan))
    c["idc_schedule"]["USD"] = list(map(usd, periods))
    c["total_idc_capitalized"] = p["total_idc"] = usd(aggregate)
    c["debt_total"] = p["debt_total"] = usd(debt_cents)
    c["idc_by_tranche"]["USD"] = p["idc_by_tranche"]["usd"] = usd(aggregate)
    c["principal_after_idc"]["USD"] = p["principal_by_tranche"]["usd"] = usd(
        senior_cents
    )
    target = p["funding"]["sources_and_uses"]
    target["uses"]["idc_usd"] = usd(aggregate)
    target["sources"].update(
        senior_debt_usd=usd(senior_cents), equity_usd=usd(equity_cents)
    )
    target["uses_total_usd"] = target["sources_total_usd"] = usd(total_cents)
    return (
        c,
        p,
        {
            "policy": "cumulative_idc_rounding_then_balanced_funding_v1",
            "raw_idc_periods_usd": raw,
            "raw_debt_usd": debt,
            "raw_idc_usd": idc,
            "original_published_cents": actual,
            "balanced_cents": projected,
            "period_allocation_cents": periods,
            "period_residuals_cents": period_residuals,
            "presentation_residuals_cents": residuals,
        },
    )
