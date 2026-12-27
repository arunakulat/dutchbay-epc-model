"""Opt-in canonical tax replay against fixed senior and supplemental trade service (#2060).

Relative operating years follow the canonical financial-close convention.
Coverage is an advisory annual combined-service ratio, not certified covenant
compliance or intra-year liquidity. No senior sizing or cash-sweep mutation.
Combined senior + trade-credit debt service (``er["debt_service_total"] =
senior_service + trade_service`` with ``dscr`` popped and recomputed) drives
the modeled Year 1 DSRA target (``reserve_required_usd``), DSRA draws, and
senior equity lock-up test (``covenant_locked``), affecting Year 1/Year 2
equity distributions, ``equity_irr``, and ``equity_npv_usd``.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict
from typing import Any, Literal, Mapping

from analytics.run_identity import HOLD_UNION
from analytics.trade_finance_assessment import _present, _return, assess
from finance.cashflow_v14 import build_annual_rows
from finance.debt_v14 import freeze_model_schedule
from finance.trade_finance_procurement import equipment_line
from finance.trade_finance_structures import Structure


def replay(
    result: Mapping[str, Any],
    credit: Structure,
    *,
    wbs_key: str,
    capitalize_security_fees: bool,
    capitalize_funding_fee: bool,
) -> dict[str, Any]:
    """Recompute project/levered tax and annual combined debt service.

    Capitalization is a DECLARED synthetic accounting scenario, not a legal
    conclusion. No additional import levies are inferred on financing fees.
    The current canonical tax basis translates extra capital at close FX;
    the interest paid deduction is translated at the model operating FX.
    """
    if result.get("status") != "success" or credit.name != "funded_credit":
        raise ValueError("successful result and funded credit required")
    if (
        type(capitalize_security_fees) is not bool
        or type(capitalize_funding_fee) is not bool
    ):
        raise ValueError("explicit capitalization policies required")
    cfg = result["scenario_result"]["config"]
    line = equipment_line(cfg, wbs_key)
    debt = result["debt_result"]
    rows = result["annual_rows"]
    if debt.get("balloon_treatment") == "cash_sweep":
        raise ValueError("cash-dependent senior sweep requires joint resettlement")
    if any(r["bridge_period_treatment"] != "historical_fold" for r in rows):
        raise ValueError("unsupported bridge basis for combined service")
    lag = debt["construction_years"]
    cod = lag * 365
    n = len(rows)
    base = assess(result, None, wbs_key=wbs_key, existing_fee_overlap_usd=0)
    if (
        isinstance(credit.principal_usd, bool)
        or not isinstance(credit.principal_usd, (int, float))
        or not (
            math.isfinite(float(credit.principal_usd))
            and 0.0 < float(credit.principal_usd) <= float(line.usd)
        )
    ):
        raise ValueError(
            f"the procurement of USD {credit.principal_usd} must be finite, positive, "
            f"and <= capex.breakdown.{line.key} (USD {line.usd:,.2f})"
        )
    events = credit.buyer_events()
    if any(d > cod + n * 365 for d, _, _ in events):
        raise ValueError("credit exceeds operating horizon")
    if any(
        d > cod and k not in ("credit_principal", "credit_interest")
        for d, k, _ in events
    ):
        raise ValueError("only scheduled post-COD trade principal/interest supported")
    if not any(d > cod and k == "credit_principal" for d, k, _ in events):
        raise ValueError("post-COD credit maturity required")
    if any(d > cod and k == "credit_draw" for d, k, _ in events):
        raise ValueError("operating credit draw unsupported")
    senior = freeze_model_schedule(debt, rows, bridge_treatment="historical_fold")
    if (
        hashlib.sha256(
            json.dumps(asdict(senior), sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        != base.schedule_sha256
    ):
        raise ValueError("senior schedule fingerprint mismatch")
    fx = [float(r["fx_rate"]) for r in rows]
    fees = [float(r["senior_fee_lkr"]) for r in rows]
    tax = cfg["tax"]
    raw_basis = tax.get("balloon_interest_tax_basis", "paid")
    if raw_basis not in ("paid", "accrued", "none"):
        raise ValueError("unsupported balloon interest basis")
    basis: Literal["paid", "accrued", "none"] = raw_basis
    wht_gross_up = tax.get("wht_gross_up", False)
    if type(wht_gross_up) is not bool:
        raise ValueError("wht_gross_up must be a strict bool")
    if wht_gross_up:
        raise ValueError(
            "gross-up allocation requires separate counterparty tax evidence"
        )
    deductible = tax.get("interest_deductibility", True)
    if type(deductible) is not bool:
        raise ValueError("interest_deductibility must be a strict bool")
    capitalize_idc = tax.get("capitalize_idc_in_depreciable_base", False)
    if type(capitalize_idc) is not bool:
        raise ValueError("capitalize_idc_in_depreciable_base must be a strict bool")
    idc = float(debt["total_idc"]) if capitalize_idc else 0.0
    pairs = [
        o.interest_lkr(lkr_per_usd=f, balloon_basis=basis)
        for o, f in zip(senior.operating_rows, fx, strict=True)
    ]
    senior_i = [p[0] if deductible else 0.0 for p in pairs]
    senior_paid = [p[1] if deductible else 0.0 for p in pairs]
    project0 = build_annual_rows(cfg, fx_curve=fx, senior_fee_lkr_series=fees)
    sizing0 = build_annual_rows(
        cfg,
        fx_curve=fx,
        interest_expense_series=senior_i,
        interest_paid_series=senior_paid,
    )
    equity0 = build_annual_rows(
        cfg,
        fx_curve=fx,
        interest_expense_series=senior_i,
        interest_paid_series=senior_paid,
        extra_depreciable_usd=idc,
        senior_fee_lkr_series=fees,
    )
    prior = result["equity_distribution"]["annual_distributions"]
    for i, (p, s, e, r, q) in enumerate(
        zip(project0, sizing0, equity0, rows, prior, strict=True)
    ):
        if not (
            math.isclose(p["cfads_usd"], r["cfads_usd"], rel_tol=0, abs_tol=0.01)
            and math.isclose(
                s["cfads_usd"], r["cfads_coverage_usd"], rel_tol=0, abs_tol=0.01
            )
            and math.isclose(
                e["cfads_usd"], q["cf_pre_debt_usd"], rel_tol=0, abs_tol=0.01
            )
        ):
            raise ValueError(f"canonical three-path replay mismatch in year {i + 1}")
    economic = -math.fsum(v for _, k, v in events if k == "fees")
    funding = -math.fsum(v for _, k, v in events if k == "funding_fee")
    project_extra = economic if capitalize_security_fees else 0.0
    equity_extra = project_extra + (funding if capitalize_funding_fee else 0.0)
    principal = [0.0] * n
    interest = [0.0] * n
    payments = []
    for day, kind, v in events:
        if day > cod:
            idx = (day - cod - 1) // 365
            (principal if kind == "credit_principal" else interest)[idx] += -v
            payments.append(
                {"day": day, "operating_year": idx + 1, "kind": kind, "usd": -v}
            )
    draw = math.fsum(v for _, k, v in events if k == "credit_draw")
    if not math.isclose(sum(principal), draw, abs_tol=1e-6, rel_tol=0):
        raise ValueError("post-COD principal does not match funded draw")
    all_i = [
        x + (a * f if deductible else 0.0)
        for x, a, f in zip(senior_i, interest, fx, strict=True)
    ]
    all_paid = [
        x + (a * f if deductible else 0.0)
        for x, a, f in zip(senior_paid, interest, fx, strict=True)
    ]
    project = build_annual_rows(
        cfg,
        fx_curve=fx,
        senior_fee_lkr_series=fees,
        extra_depreciable_usd=project_extra,
    )
    sizing = build_annual_rows(
        cfg,
        fx_curve=fx,
        interest_expense_series=all_i,
        interest_paid_series=all_paid,
        extra_depreciable_usd=project_extra,
    )
    equity = build_annual_rows(
        cfg,
        fx_curve=fx,
        interest_expense_series=all_i,
        interest_paid_series=all_paid,
        extra_depreciable_usd=idc + equity_extra,
        senior_fee_lkr_series=fees,
    )
    from finance.equity_distribution_v14_hydra import (
        calculate_equity_distribution_from_pipeline,
    )

    annual = []
    overlay = []
    balance = draw
    for i, (o, r, p, s, e, q) in enumerate(
        zip(senior.operating_rows, rows, project, sizing, equity, prior, strict=True)
    ):
        service = principal[i] + interest[i]
        balance -= principal[i]
        senior_service = o.covenant_service_usd
        total = senior_service + service
        combined = s["cfads_usd"] / total if total > 0 else None
        cash_basis = e["cfads_usd"] / (senior_service + service) if total > 0 else None
        er = dict(r)
        er.update(e)
        er.update(
            cf_pre_debt=e["cfads_usd"],
            debt_service_total=total,
            interest_usd=float(r["interest_usd"]) + interest[i],
            cf_after_debt=e["cfads_usd"] - total,
        )
        er.pop("dscr", None)
        annual.append(er)
        overlay.append(
            {
                "operating_year": i + 1,
                "senior_service_usd": senior_service,
                "trade_principal_usd": principal[i],
                "trade_interest_usd": interest[i],
                "trade_balance_usd": balance,
                "combined_service_usd": total,
                "canonical_sizing_cfads_usd": r["cfads_coverage_usd"],
                "combined_sizing_cfads_usd": s["cfads_usd"],
                "annual_combined_coverage": combined,
                "annual_fee_net_cash_coverage": cash_basis,
                "project_tax_lkr": p["tax_lkr"],
                "project_tax_delta_lkr": p["tax_lkr"] - project0[i]["tax_lkr"],
                "levered_tax_lkr": e["tax_lkr"],
                "levered_tax_delta_lkr": e["tax_lkr"] - equity0[i]["tax_lkr"],
                "project_depreciation_lkr": p["total_depreciation_lkr"],
                "project_depreciation_delta_lkr": p["total_depreciation_lkr"]
                - project0[i]["total_depreciation_lkr"],
                "equity_depreciation_delta_lkr": e["total_depreciation_lkr"]
                - equity0[i]["total_depreciation_lkr"],
                "levered_cfads_usd": e["cfads_usd"],
                "canonical_equity_cfads_usd": q["cf_pre_debt_usd"],
            }
        )
    if abs(balance) > 1e-6:
        raise ValueError("unsettled funded principal")
    eq = calculate_equity_distribution_from_pipeline(
        config=cfg, annual_rows=annual, debt_result=debt
    )
    if not eq.get("success") or len(eq["equity_cashflows_usd"]) != len(
        base.dated_equity
    ):
        raise ValueError("canonical equity replay failed")
    dp = dict(base.dated_project)
    de = {365 * i: float(v) for i, v in enumerate(eq["equity_cashflows_usd"])}
    for dct in (dp, de):
        dct[0] += credit.principal_usd
    if de[0] > 0:
        raise ValueError("procurement reversal exceeds committed equity")
    for day, k, v in events:
        if day <= cod:
            de[day] = de.get(day, 0.0) + v
            if k in ("fees", "supplier_principal"):
                dp[day] = dp.get(day, 0.0) + v
    for i, p in enumerate(project):
        day = (lag + 1 + i) * 365
        dp[day] += p["cfads_usd"] - project0[i]["cfads_usd"]
    dated_p = tuple(sorted(dp.items()))
    dated_e = tuple(sorted(de.items()))
    ratios = [
        r["annual_combined_coverage"]
        for r in overlay
        if r["annual_combined_coverage"] is not None
    ]
    if not ratios:
        raise ValueError("no positive combined service years")
    equity_rate = eq["metadata"]["discount_rate"]
    if equity_rate is None:
        raise ValueError(
            "the scenario states no equity rate, so there is no equity NPV: state "
            "returns.equity_discount_rate (#2697)"
        )
    return {
        "authority": "OWNER_AUTHORIZED_SYNTHETIC; annual advisory combined service, not actual covenant or resized senior loan",
        "hold_union": list(HOLD_UNION),
        "senior_schedule_sha256": base.schedule_sha256,
        "cod_day": cod,
        "capitalized_project_fee_usd": project_extra,
        "capitalized_equity_fee_usd": equity_extra,
        "funded_principal_usd": draw,
        "payments": payments,
        "operating_rows": overlay,
        "minimum_annual_combined_coverage": min(ratios),
        "canonical_min_dscr": base.min_dscr,
        "project_npv_usd": _present(
            float(result["kpis"]["discount_rate_used"]), dated_p
        ),
        "project_irr": _return(dated_p),
        "equity_irr": _return(dated_e),
        "equity_npv_usd": _present(float(equity_rate), dated_e),
        "dated_project": dated_p,
        "dated_equity": dated_e,
        "equity_distributions": eq["annual_distributions"],
        "limitations": [
            "Annual coverage and distributions, not intra-year service liquidity.",
            "Combined senior and trade-credit debt service (with DSCR recomputed) drives the modeled Year 1 DSRA target (reserve_required_usd), DSRA draws, and senior equity lock-up test (covenant_locked), affecting Year 1/Year 2 equity distributions, equity_irr, and equity_npv_usd.",
            "Senior sizing, refinance terms and refinance-specific coverage held fixed; no new covenant certification.",
            "Explicit modeled capitalization only; no statutory opinion or new levy assessment.",
            "No post-COD collateral releases, gross-up or operating draws; cash-dependent senior sweep refused.",
        ],
    }
