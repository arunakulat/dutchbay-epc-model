"""Bounded group valuation-period cash projection, not statutory statements."""

from dataclasses import asdict, dataclass
from datetime import date
from fractions import Fraction
from math import isclose, isfinite
from typing import Any, Mapping

from analytics.core.strict_validation import validate_dataclass_scalars


@dataclass(frozen=True)
class GroupCashScope:
    """Explicit valuation-period origin and common discount rates for group cash."""

    valuation_year: int
    plant_start_year: int
    transmission_start_year: int
    common_project_rate: float
    common_equity_rate: float
    vat_recovery_fx: tuple[tuple[str, Fraction], ...] = ()

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def group_cash_projection(
    result: Mapping[str, Any], scope: GroupCashScope
) -> dict[str, Any]:
    """Use actual distinct canonical valuation vectors and explicit period origin.

    End-of-period operating cash is indexed by valuation periods, not relabelled
    as fiscal-year accounting. The already-consumed SPV reimbursements are not
    added again. VAT debt is supplemental and its interest affects equity only.
    """
    from analytics.contracts.ann_c_group_cash_bounds import calendar_year_in_range
    from finance.irr import npv

    if (
        type(scope) is not GroupCashScope
        or result.get("finance_eligible") is not False
        or any(
            not calendar_year_in_range(y)
            for y in (
                scope.valuation_year,
                scope.plant_start_year,
                scope.transmission_start_year,
            )
        )
        or scope.valuation_year
        != min(scope.plant_start_year, scope.transmission_start_year)
        or any(
            type(r) not in (int, float) or not isfinite(r) or not 0 <= r < 1
            for r in (scope.common_project_rate, scope.common_equity_rate)
        )
    ):
        raise ValueError("explicit synthetic group valuation scope required")
    funding = result["funding"]
    kpi = result["plant_kpis"]
    debt = result["plant_debt_result"]
    tx = result["transmission_finance"]
    spv = result["spv"]
    bridge = result.get("vat_bridge")
    if (
        funding["idc_by_year_cents"][0][0] != scope.plant_start_year
        or tx["terms"]["build_year"] != scope.transmission_start_year
        or funding["uses_cents"]
        != funding["senior_debt_cents"] + funding["equity_cents"]
        or spv["external_cash_minor"] != spv["group_net_cash_minor"]
        or spv["eliminated_internal_paid_minor"]
        != spv["eliminated_internal_received_minor"]
    ):
        raise ValueError("group source alignment or cash conservation mismatch")
    plant = (
        [-float(result["plant_capex_usd"])]
        + [0.0] * debt["construction_periods"]
        + [float(r["cfads_usd"]) for r in result["plant_annual_rows"]]
    )
    waterfall = result["plant_equity_distribution"]
    equity = waterfall["equity_cashflows_usd"]
    tproject = tx["project_cashflows_usd"]
    tequity = tx["equity_cashflows_usd"]
    if (
        waterfall["success"] is not True
        or len(plant) != len(equity)
        or len(tproject) != len(tequity)
        or not isclose(
            npv(kpi["discount_rate_used"], plant),
            kpi["project_npv"],
            rel_tol=1e-12,
            abs_tol=0.0001,
        )
        or not isclose(
            npv(tx["terms"]["project_discount_bps"] / 10000, tproject),
            tx["project_npv_usd"],
            rel_tol=1e-12,
            abs_tol=0.0001,
        )
    ):
        raise ValueError("group input valuation vectors fail canonical NPV parity")
    if not isclose(
        equity[0], -funding["equity_cents"] / 100, rel_tol=0, abs_tol=0.005001
    ) or not isclose(
        tequity[0], -tx["equity_investment_usd"], rel_tol=0, abs_tol=0.0001
    ):
        raise ValueError("group equity call mismatch")
    vectors = (plant, equity, tproject, tequity)
    if any(
        not all(type(x) in (int, float) and isfinite(x) for x in vec) for vec in vectors
    ):
        raise ValueError("finite valuation cash required")
    offsets = (
        scope.plant_start_year - scope.valuation_year,
        scope.transmission_start_year - scope.valuation_year,
    )
    n = max(offsets[0] + len(plant), offsets[1] + len(tproject))
    vat: dict[int, Fraction] = {}
    fx = dict(scope.vat_recovery_fx)
    if (
        type(scope.vat_recovery_fx) is not tuple
        or len(fx) != len(scope.vat_recovery_fx)
        or any(type(v) is not Fraction or v <= 0 for v in fx.values())
    ):
        raise ValueError("exact unique VAT recovery FX required")
    if bridge:
        events = bridge["events"]
        ids = {r["terms"]["invoice_event_id"] for r in events}
        if ids != set(fx):
            raise ValueError("complete VAT recovery FX population required")
        for r in events:
            event = r["cash_events"][-1]
            day = event["day"]
            key = r["terms"]["invoice_event_id"]
            i = day.year - scope.valuation_year
            if (
                type(day) is not date
                or (day.month, day.day) != (1, 1)
                or not 0 <= i < n
            ):
                raise ValueError("VAT recovery outside annual valuation boundary")
            vat[i] = (
                vat.get(i, Fraction())
                + event["net_incremental_equity_cash_lkr"] / fx[key]
            )
    elif fx:
        raise ValueError("unused VAT recovery FX")

    def at(vec: Any, i: int, offset: int) -> float:
        return float(vec[i - offset]) if offset <= i < offset + len(vec) else 0.0

    rows = []
    for i in range(n):
        pp = at(plant, i, offsets[0])
        pe = at(equity, i, offsets[0])
        tp = at(tproject, i, offsets[1])
        te = at(tequity, i, offsets[1])
        v = float(vat.get(i, 0))
        rows.append(
            {
                "valuation_period": i,
                "plant_project_cash_usd": pp,
                "transmission_project_cash_usd": tp,
                "group_project_cash_usd": pp + tp,
                "plant_equity_cash_usd": pe,
                "transmission_equity_cash_usd": te,
                "vat_bridge_interest_cash_usd": v,
                "group_equity_cash_usd": pe + te + v,
            }
        )
    project = [r["group_project_cash_usd"] for r in rows]
    eq = [r["group_equity_cash_usd"] for r in rows]
    return {
        "schema": "dutchbay.ann_c.group_cash_projection.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "scope": asdict(scope),
        "rows": rows,
        "common_rate_project_npv_usd": npv(scope.common_project_rate, project),
        "common_rate_equity_npv_usd": npv(scope.common_equity_rate, eq),
        "eliminated_reimbursements_usd": spv["eliminated_internal_paid_minor"] / 100,
        "limitations": "Canonical risk-adjusted plant CFADS valuation basis and standalone transmission project cash basis; no statutory P&L, balance sheet, consolidated debt covenant or accounting-control assertion. End-of-period valuation convention, not cash disbursement timing.",
    }
