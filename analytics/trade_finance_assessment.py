"""Explicitly segregated fixed-senior-financing trade-finance assessment.

Canonical valuation is replayed before changing a procurement cash event.
This is an ACT/365, pre-COD overlay; not a tax or covenant re-underwrite.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any, Mapping


@dataclass(frozen=True)
class Assessment:
    """Dated overlay in USD; annual buckets are reconciliation only."""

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
    schedule_sha256: str
    dated_project: tuple[tuple[int, float], ...]
    dated_equity: tuple[tuple[int, float], ...]
    project_npv_delta_vs_shipment_usd: float | None = None
    project_irr_delta_vs_shipment: float | None = None
    equity_irr_delta_vs_shipment: float | None = None
    economic_fees_usd: float = 0.0
    financing_cost_usd: float = 0.0
    existing_fee_overlap_usd: float = 0.0
    fee_multiplier: float = 1.0
    interest_multiplier: float = 1.0
    gross_contingent_faces_usd: float = 0.0


def _dated(values: dict[int, float]) -> tuple[tuple[int, float], ...]:
    return tuple(sorted(values.items()))


def _dates(values: tuple[tuple[int, float], ...]) -> list[datetime]:
    # Relative model time, not fabricated calendar commitments.
    return [datetime(2000, 1, 1) + timedelta(days=d) for d, _ in values]


def _present(rate: float, values: tuple[tuple[int, float], ...]) -> float:
    from finance.irr import xnpv

    # Canonical xnpv uses ACT/365.25. Rate conversion yields exact ACT/365
    # without introducing a second valuation solver.
    return xnpv(
        math.expm1(math.log1p(rate) * 365.25 / 365),
        [v for _, v in values],
        _dates(values),
    )


def _return(values: tuple[tuple[int, float], ...]) -> float | None:
    from finance.irr import xirr

    signs = [v > 0 for _, v in values if abs(v) > 1e-7]
    if sum(a != b for a, b in zip(signs, signs[1:], strict=False)) != 1:
        return None
    value = xirr([v for _, v in values], _dates(values))
    return None if value is None else math.expm1(math.log1p(value) * 365 / 365.25)


def _delta(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def assess(
    result: Mapping[str, Any],
    structure: Any,
    *,
    wbs_key: str,
    existing_fee_overlap_usd: float,
    funding_start_day: int = 0,
    shipment_reference_day: int | None = None,
) -> Assessment:
    """Strict deterministic construction-only assessment."""
    return _assess(
        result,
        structure,
        wbs_key=wbs_key,
        existing_fee_overlap_usd=existing_fee_overlap_usd,
        funding_start_day=funding_start_day,
        shipment_reference_day=shipment_reference_day,
    )


def _assess(
    result: Mapping[str, Any],
    structure: Any,
    *,
    wbs_key: str,
    existing_fee_overlap_usd: float,
    funding_start_day: int = 0,
    shipment_reference_day: int | None = None,
    _stressed: bool = False,
) -> Assessment:
    """Replay canonical cashflows and replace already included procurement once.

    Explicit assumptions: no tax/depreciation delta; no senior resizing; trade
    events confined to construction; all trade fees except funding fees and
    interest belong to the project economic cashflow; cash collateral is equity
    liquidity only. The caller declares overlap with existing financing fees.
    """
    from finance.capex_price_basis import refuse_unapplied_price_basis
    from finance.debt_v14 import freeze_model_schedule
    from finance.irr import approx_project_irr, irr, project_npv_from_cfads
    from finance.trade_finance_procurement import FINANCING_FEES_LINE, equipment_line

    if result.get("status") != "success":
        raise ValueError("canonical evaluation did not succeed")
    config = result["scenario_result"]["config"]
    # The cost-line ceiling below reads capex.breakdown; refuse a stated price-year
    # amount that was never escalated to the construction draws (#1899).
    refuse_unapplied_price_basis(config, "analytics.trade_finance_assessment")
    debt = result["debt_result"]
    rows = result["annual_rows"]
    k = result["kpis"]
    lag = debt["construction_years"]
    if type(lag) is not int or lag < 1:
        raise ValueError("explicit positive construction lag required")
    frozen = freeze_model_schedule(
        debt, rows, bridge_treatment=rows[0]["bridge_period_treatment"]
    )
    if not frozen.periods or len(frozen.operating_rows) != len(rows):
        raise ValueError("incomplete frozen financing schedule")
    schedule_hash = hashlib.sha256(
        json.dumps(asdict(frozen), sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    # Canonical gateway sources-and-uses publishes financed CAPEX to cents.
    capex = float(debt["funding"]["sources_and_uses"]["uses"]["capex_usd"])
    cfads = [float(r["cfads_usd"]) for r in rows]
    rate = float(k["discount_rate_used"])
    if not math.isfinite(rate) or rate <= -1:
        raise ValueError("invalid canonical discount rate")
    baseline_irr = approx_project_irr(cfads, capex, construction_years=lag)
    baseline_npv = project_npv_from_cfads(rate, cfads, capex, construction_years=lag)
    canonical_irr = k["project_irr"]
    irr_matches = (
        baseline_irr is canonical_irr
        if baseline_irr is None or canonical_irr is None
        else math.isclose(baseline_irr, canonical_irr, abs_tol=1e-8)
    )
    if not irr_matches or not math.isclose(
        baseline_npv, k["project_npv"], rel_tol=0, abs_tol=0.011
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
    # Sources-and-uses rounds to cents; reconcile only the verified subcent residual.
    # This is not an independent CAPEX estimate.
    capex += baseline_npv - float(k["project_npv"])
    project = [-capex] + [0.0] * lag + cfads
    project_days = {365 * i: v for i, v in enumerate(project)}
    equity_days = {365 * i: v for i, v in enumerate(equity)}
    if structure is None:
        return Assessment(
            "disabled",
            tuple(project),
            tuple(equity),
            k["project_irr"],
            k["equity_irr"],
            k["project_npv"],
            k["min_dscr"],
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            schedule_hash,
            _dated(project_days),
            _dated(equity_days),
        )
    if type(funding_start_day) is not int or funding_start_day < 0:
        raise ValueError("invalid funding start")
    # Refuses, with the reason, a scenario that has no such cost line (#2698).
    line = equipment_line(config, wbs_key)
    if not 0 < structure.principal_usd <= line.usd:
        raise ValueError(
            f"the procurement of USD {structure.principal_usd:,.2f} is not covered by "
            f"capex.breakdown.{line.key}, which is USD {line.usd:,.2f}"
        )
    wbs = config["capex"]["breakdown"]
    if (
        not math.isfinite(existing_fee_overlap_usd)
        or existing_fee_overlap_usd < 0
        or existing_fee_overlap_usd > float(wbs.get(FINANCING_FEES_LINE, 0))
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
    if (
        not _stressed
        and existing_fee_overlap_usd > gross_cost - structure.principal_usd + 1e-7
    ):
        raise ValueError("existing fee overlap exceeds economic charges")
    # Canonical capex and equity cashflow already include the principal at time zero.
    # Reverse once, then insert dated buyer events; no new senior debt draw.
    reversal = structure.principal_usd + existing_fee_overlap_usd
    project[0] += reversal
    equity[0] += reversal
    project_days[0] += reversal
    equity_days[0] += reversal
    if equity_days[0] > 1e-7:
        raise ValueError("procurement reversal exceeds initial equity")
    settlement = funding_start_day + next(
        t.day for t in structure.transfers if t.payee == "supplier"
    )
    reference_day = (
        settlement if shipment_reference_day is None else shipment_reference_day
    )
    if type(reference_day) is not int or not 0 <= reference_day <= lag * 365:
        raise ValueError("invalid shipment reference day")
    reference_project = dict(project_days)
    reference_equity = dict(equity_days)
    for ref in (reference_project, reference_equity):
        ref[reference_day] = ref.get(reference_day, 0.0) - structure.principal_usd
    by_day: dict[int, float] = {0: reversal}
    for day, kind, value in events:
        when = funding_start_day + day
        bucket = (when + 364) // 365
        equity[bucket] += value
        equity_days[when] = equity_days.get(when, 0.0) + value
        by_day[when] = by_day.get(when, 0.0) + value
        if kind in economic_kinds:
            project[bucket] += value
            project_days[when] = project_days.get(when, 0.0) + value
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

    dp, de = _dated(project_days), _dated(equity_days)
    rp, re = _dated(reference_project), _dated(reference_equity)
    # Canonical time-zero valuation is retained as a separate reference;
    # shipment-date ordinary procurement is the economic comparator.
    if equity_days[0] > 1e-7:
        raise ValueError("positive day-zero equity")
    pi, ei = _return(dp), _return(de)
    pv = _present(rate, dp)
    return Assessment(
        structure.name,
        tuple(project),
        tuple(equity),
        pi,
        ei,
        pv,
        float(k["min_dscr"]),
        gross_cost,
        -structure.buyer_net() - structure.principal_usd - existing_fee_overlap_usd,
        -low,
        -transaction_low,
        margin_peak,
        schedule_hash,
        dp,
        de,
        pv - _present(rate, rp),
        _delta(pi, _return(rp)),
        _delta(ei, _return(re)),
        gross_cost - structure.principal_usd,
        -math.fsum(
            v for _, kind, v in events if kind in {"credit_interest", "funding_fee"}
        ),
        existing_fee_overlap_usd,
        gross_contingent_faces_usd=math.fsum(structure.contingent_faces_usd),
    )


def shipment_reference(
    result: Mapping[str, Any],
    base: Any,
    *,
    wbs_key: str,
    existing_fee_overlap_usd: float,
    shipment_reference_day: int | None = None,
) -> Assessment:
    """Ordinary shipment-date payment without fees, margin or debt."""
    from dataclasses import replace

    from finance.trade_finance_structures import Transfer

    day = (
        next(t.day for t in base.transfers if t.payee == "supplier")
        if shipment_reference_day is None
        else shipment_reference_day
    )
    ordinary = replace(
        base,
        transfers=(
            Transfer(
                day, "buyer", "supplier", "supplier_principal", base.principal_usd
            ),
        ),
        contingent_faces_usd=(0.0,),
    )
    # The displaced baseline fee is fixed expenditure removed in both cases.
    a = _assess(
        result,
        ordinary,
        wbs_key=wbs_key,
        existing_fee_overlap_usd=existing_fee_overlap_usd,
        _stressed=True,
    )
    return replace(a, name="shipment_reference")


def simulate(
    result: Mapping[str, Any],
    base: Any,
    *,
    wbs_key: str,
    existing_fee_overlap_usd: float,
    trials: int,
    seed: int,
    fee_multiplier_bounds: tuple[float, float],
    interest_multiplier_bounds: tuple[float, float] = (1.0, 1.0),
    shipment_reference_day: int | None = None,
) -> tuple[Assessment, ...]:
    """Seeded synthetic uniform fee stress, full ordered population; no calibration."""
    from dataclasses import replace

    if type(trials) is not int or trials <= 0 or type(seed) is not int:
        raise ValueError("positive trials and explicit integer seed required")
    lo, hi = fee_multiplier_bounds
    if not (math.isfinite(lo) and math.isfinite(hi) and 0 <= lo <= hi):
        raise ValueError("invalid fee bounds")
    ilo, ihi = interest_multiplier_bounds
    if not (math.isfinite(ilo) and math.isfinite(ihi) and 0 <= ilo <= ihi):
        raise ValueError("invalid interest bounds")
    # Validate the unperturbed contract once. Retain fixed baseline overlap;
    # a cheaper stochastic replacement may yield a legitimate net saving.
    assess(
        result, base, wbs_key=wbs_key, existing_fee_overlap_usd=existing_fee_overlap_usd
    )
    rng = random.Random(seed)
    interest_rng = random.Random(seed + 1)
    out = []
    for _ in range(trials):
        factor = rng.uniform(lo, hi)
        interest_factor = interest_rng.uniform(ilo, ihi)
        stressed = replace(
            base,
            transfers=tuple(
                (
                    replace(t, usd=t.usd * factor)
                    if "fee" in t.kind
                    else (
                        replace(t, usd=t.usd * interest_factor)
                        if t.kind == "credit_interest"
                        else t
                    )
                )
                for t in base.transfers
            ),
        )
        out.append(
            replace(
                _assess(
                    result,
                    stressed,
                    wbs_key=wbs_key,
                    existing_fee_overlap_usd=existing_fee_overlap_usd,
                    _stressed=True,
                    shipment_reference_day=shipment_reference_day,
                ),
                fee_multiplier=factor,
                interest_multiplier=interest_factor,
            )
        )
    return tuple(out)
