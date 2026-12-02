"""Explicitly segregated fixed-senior-financing trade-finance assessment.

Canonical valuation is replayed before changing a procurement cash event.
This is an annual-bucket, pre-COD overlay; not a tax or covenant re-underwrite.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any, Mapping

from finance.trade_finance_structures import Structure


@dataclass(frozen=True)
class Assessment:
    """Annual bucket overlay, USD; the senior financing schedule is unchanged."""

    name: str
    project_cashflows_usd: tuple[float, ...]
    equity_cashflows_usd: tuple[float, ...]
    project_irr: float | None
    equity_irr: float | None
    project_npv_usd: float
    min_dscr: float
    gross_procurement_usd: float
    incremental_buyer_cost_usd: float
    peak_incremental_liquidity_usd: float
    peak_transaction_liquidity_usd: float
    peak_refundable_margin_usd: float


def assess(
    result: Mapping[str, Any],
    structure: Structure | None,
    *,
    wbs_key: str,
    existing_fee_overlap_usd: float,
    funding_start_day: int = 0,
) -> Assessment:
    """Replay canonical cashflows and replace already included procurement once.

    Explicit assumptions: no tax/depreciation delta; no senior resizing; trade
    events confined to construction; all trade fees except funding fees and
    interest belong to the project economic cashflow; cash collateral is equity
    liquidity only. The caller declares overlap with existing financing fees.
    """
    from finance.debt.capex import _extract_capex_usd
    from finance.debt.committed_schedule import freeze_model_schedule
    from finance.irr import approx_project_irr, irr, npv, project_npv_from_cfads

    if result.get("status") != "success":
        raise ValueError("canonical evaluation did not succeed")
    config = result["scenario_result"]["config"]
    debt = result["debt_result"]
    rows = result["annual_rows"]
    k = result["kpis"]
    lag = debt["construction_years"]
    if type(lag) is not int or lag < 1:
        raise ValueError("explicit positive construction lag required")
    freeze_model_schedule(
        debt, rows, bridge_treatment=rows[0]["bridge_period_treatment"]
    )
    capex = _extract_capex_usd(config)
    cfads = [float(r["cfads_usd"]) for r in rows]
    rate = float(k["discount_rate_used"])
    baseline_irr = approx_project_irr(cfads, capex, construction_years=lag)
    baseline_npv = project_npv_from_cfads(rate, cfads, capex, construction_years=lag)
    if baseline_irr != k["project_irr"] or not math.isclose(
        baseline_npv, k["project_npv"], abs_tol=1e-6
    ):
        raise ValueError("canonical project valuation cannot be replayed")
    equity = [float(x) for x in result["equity_distribution"]["equity_cashflows_usd"]]
    if len(equity) != len(cfads) + lag + 1:
        raise ValueError("equity timeline does not align")
    calculated_equity_irr = irr(equity)
    if calculated_equity_irr is None or k["equity_irr"] is None:
        if calculated_equity_irr != k["equity_irr"]:
            raise ValueError("canonical equity IRR cannot be replayed")
    elif not math.isclose(
        calculated_equity_irr, k["equity_irr"], rel_tol=1e-8, abs_tol=1e-10
    ):
        raise ValueError("canonical equity IRR cannot be replayed")
    period_ratios = [
        float(d["dscr"])
        for d in debt["dscr_periods"]
        if d["annual_row_index"] is not None and d["dscr"] is not None
    ]
    folded_ratios = [
        float(d["covenant_dscr"])
        for d in debt["dscr_periods"]
        if d["annual_row_index"] is not None and d["covenant_dscr"] is not None
    ]
    replayed_dscr = min(period_ratios + folded_ratios, default=0.0)
    if not math.isclose(replayed_dscr, k["min_dscr"], abs_tol=1e-10):
        raise ValueError("canonical DSCR cannot be reconciled")
    project = [-capex] + [0.0] * lag + cfads
    if structure is None:
        return Assessment(
            "disabled",
            tuple(project),
            tuple(equity),
            baseline_irr,
            k["equity_irr"],
            baseline_npv,
            k["min_dscr"],
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
        )
    if type(funding_start_day) is not int or funding_start_day < 0:
        raise ValueError("invalid funding start")
    wbs = config["capex"]["breakdown"]
    if (
        wbs_key == "financing_fees_usd"
        or wbs_key not in wbs
        or not 0 < structure.principal_usd <= float(wbs[wbs_key])
    ):
        raise ValueError("procurement principal is not covered by named WBS")
    if (
        not math.isfinite(existing_fee_overlap_usd)
        or existing_fee_overlap_usd < 0
        or existing_fee_overlap_usd > float(wbs.get("financing_fees_usd", 0))
    ):
        raise ValueError("invalid existing fee overlap")
    events = structure.buyer_events()
    if any(funding_start_day + day > lag * 365 for day, _, _ in events):
        raise ValueError(
            "post-construction trade service requires covenant/tax integration"
        )
    economic_kinds = {
        "fees",
        "supplier_principal",
        "upstream_principal",
        "upstream_fee",
        "downstream_fee_reimbursement",
    }
    gross_cost = -math.fsum(v for _, kind, v in events if kind in economic_kinds)
    if existing_fee_overlap_usd > gross_cost - structure.principal_usd + 1e-7:
        raise ValueError("existing fee overlap exceeds economic charges")
    # Canonical capex and equity cashflow already include the principal at time zero.
    # Reverse once, then insert dated buyer events; no new senior debt draw.
    reversal = structure.principal_usd + existing_fee_overlap_usd
    project[0] += reversal
    equity[0] += reversal
    by_day: dict[int, float] = {0: reversal}
    for day, kind, value in events:
        when = funding_start_day + day
        bucket = (when + 364) // 365
        equity[bucket] += value
        by_day[when] = by_day.get(when, 0.0) + value
        if kind in economic_kinds:
            project[bucket] += value
    # Gross transaction liquidity does not net the baseline CAPEX reversal.
    # End-of-day funding assumes simultaneous same-day payments/draws.
    transaction_balance = 0.0
    transaction_low = 0.0
    margin_balance = 0.0
    margin_peak = 0.0
    for day in sorted({d for d, _, _ in events}):
        transaction_balance += math.fsum(v for d, _, v in events if d == day)
        transaction_low = min(transaction_low, transaction_balance)
        margin_balance -= math.fsum(
            v for d, kind, v in events if d == day and "margin_" in kind
        )
        margin_peak = max(margin_peak, margin_balance)
    if abs(margin_balance) > 1e-6:
        raise ValueError("unreleased margin")
    balance = 0.0
    low = 0.0
    for day in sorted(by_day):
        balance += by_day[day]
        low = min(low, balance)

    # Multiple sign changes invalidate a unique IRR interpretation.
    def single_irr(values: list[float]) -> float | None:
        signs = [v > 0 for v in values if abs(v) > 1e-7]
        return (
            irr(values)
            if sum(a != b for a, b in zip(signs, signs[1:], strict=False)) == 1
            else None
        )

    return Assessment(
        structure.name,
        tuple(project),
        tuple(equity),
        single_irr(project),
        single_irr(equity),
        npv(rate, project),
        float(k["min_dscr"]),
        gross_cost,
        -structure.buyer_net() - structure.principal_usd - existing_fee_overlap_usd,
        -low,
        -transaction_low,
        margin_peak,
    )


def simulate(
    result: Mapping[str, Any],
    base: Structure,
    *,
    wbs_key: str,
    existing_fee_overlap_usd: float,
    trials: int,
    seed: int,
    fee_multiplier_bounds: tuple[float, float],
) -> tuple[Assessment, ...]:
    """Seeded synthetic uniform fee stress, full ordered population; no calibration."""
    from dataclasses import replace

    if type(trials) is not int or trials <= 0 or type(seed) is not int:
        raise ValueError("positive trials and explicit integer seed required")
    lo, hi = fee_multiplier_bounds
    if not (math.isfinite(lo) and math.isfinite(hi) and 0 <= lo <= hi):
        raise ValueError("invalid fee bounds")
    rng = random.Random(seed)
    out = []
    for _ in range(trials):
        factor = rng.uniform(lo, hi)
        stressed = replace(
            base,
            transfers=tuple(
                replace(t, usd=t.usd * factor) if "fee" in t.kind else t
                for t in base.transfers
            ),
        )
        out.append(
            assess(
                result,
                stressed,
                wbs_key=wbs_key,
                existing_fee_overlap_usd=existing_fee_overlap_usd,
            )
        )
    return tuple(out)
