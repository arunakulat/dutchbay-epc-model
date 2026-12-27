"""Synthetic extension of existing ANN books to all twenty operating years.

Preserve the exact initial three-year books. Subsequent years use admitted
annual finance rows and explicit component/tax assumptions, not actual books.
"""

from dataclasses import asdict
from datetime import date
from fractions import Fraction as F
from typing import Any, Mapping

from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_fixture import POLICY, _fx, _minor, project_ann_c_books
from finance.ann_c_accounting_terms import accounting_terms
from finance.group_financial_statements import (
    ConsolidationScope,
    EntityBook,
    Journal,
    Posting,
    Subsidiary,
    consolidate,
)
from finance.project_accounting_schedules import AssetComponent
from finance.project_shared_accounting import ordinary_deferred_tax


def lifecycle_books(joint: Mapping[str, Any]) -> dict[str, Any]:
    """Build bounded synthetic full-lifecycle ANN-C consolidated entity books."""
    initial = project_ann_c_books(joint)
    terms = accounting_terms()
    cfx = terms.construction_fx
    life = terms.wind_life_years
    build = terms.construction_years
    first = terms.plant_available_year
    tax_rate = F(initial["statutory_tax_rate"])
    source = initial["source_binding_sha256"]
    rows = joint["plant_annual_rows"]
    debt = joint["plant_debt_result"]
    if (
        len(rows) != life
        or [r["year"] for r in rows] != list(range(1, life + 1))
        or [x["debt_period"] for x in debt["annual_row_debt_period_map"]]
        != list(range(build + 1, build + life + 1))
    ):
        raise ValueError("closed twenty-year operating timeline required")
    sched = debt["debt_schedules"]["USD"]
    periods = build + life + 1
    if len(sched) < build + 3 or len(sched) > periods:
        raise ValueError("unexpected debt maturity")
    # Exact cents of contractual debt, not a new financing solution.
    pmt = [(_minor(x[0]), _minor(x[1])) for x in sched] + [(0, 0)] * (
        periods - len(sched)
    )
    gross_debt = joint["funding"]["senior_debt_cents"]
    raw_principal = [F(str(x[1])) * 100 for x in sched]
    # Raw contractual principal must reconcile before the known independent
    # cent-presentation residual is allocated to the terminal payment.
    raw_delta = sum(raw_principal) - gross_debt
    if abs(raw_delta) > F(101, 100):  # arch01: one-cent presentation tolerance
        raise ValueError("unrounded contractual principal mismatch")
    native = gross_debt - sum(x[1] for x in pmt[:4])
    terminal_residual = native - sum(x[1] for x in pmt[4:])
    expected_residual = -raw_delta + sum(v - round(v) for v in raw_principal)
    if (
        native < 0
        or terminal_residual != expected_residual
        or abs(terminal_residual) > 1 + F(len(raw_principal), 2)
    ):
        raise ValueError("source remaining debt mismatch")
    binding = joint["input_binding"]
    risk = binding["broad_risk"]["rows"]
    land = terms.land_purchase_lkr * 100 + sum(
        _fx(_minor(x["escalation_usd"]), cfx)
        for x in risk
        if x["line_id"] == "purchase"
    )
    bess = _fx(_minor(binding["plant_capex_breakdown_usd"]["bess_usd"]), cfx) + sum(
        _fx(_minor(x["escalation_usd"]), cfx) for x in risk if x["package"] == 6
    )
    cells = [x for x in risk if x["line_id"] == "bess06-battery_container_supply"]
    if len(cells) != 1:
        raise ValueError("explicit battery container cost required")
    cell = _fx(_minor(cells[0]["original_base_usd"]), cfx) + _fx(
        _minor(cells[0]["escalation_usd"]), cfx
    )
    last = initial["years"][-1]
    plant = last["entities"]["PlantCo"]["balance_sheet"]
    gross = plant["noncurrent_assets"]["ppe_cost"]
    wind = gross - land - bess
    if not 0 < cell < bess or wind <= 0:
        raise ValueError("component partition mismatch")

    def component(key: str, cost: int, start: date, end: date) -> AssetComponent:
        return AssetComponent(
            key,
            "plant",
            key,
            start,
            start,
            end,
            F(cost, 100),
            F(0),
            "explicit synthetic component cost and useful life",
        )

    start = date(first, 1, 1)
    comps = {
        k: component(k, v, start, date(end, 1, 1))
        for k, v, end in (
            ("wind", wind, terms.wind_end_year),
            ("cells", cell, terms.bess_end_year),
            ("bess_other", bess - cell, terms.bess_end_year),
        )
    }

    def dep_to(c: AssetComponent, d: date) -> int:
        return _minor(c.depreciation_to(d))

    # Maintain the initial combined BESS rounding as actually posted.
    acc = {k: dep_to(c, date(first + 1, 1, 1)) for k, c in comps.items()}
    acc["bess_other"] += -plant["noncurrent_assets"]["accumulated_depreciation"] - sum(
        acc.values()
    )
    if abs(acc["bess_other"] - dep_to(comps["bess_other"], date(first + 1, 1, 1))) > 1:
        raise ValueError("initial component depreciation mismatch")

    def component_register() -> dict[str, int]:
        return {"land": land, **{k: _minor(c.cost) - acc[k] for k, c in comps.items()}}

    component_rows = [
        {
            "year": first,
            "carrying_cents": component_register(),
            "tax_base_cents": land
            + round(F(gross - land) * (1 - terms.tax_depreciation_rate)),
            "retired_cents": {},
        }
    ]
    expected_events = {3: "augment", 5: "replace"}
    lifecycle = binding["plant"]["lifecycle_rows"]
    if len(lifecycle) != life or any(
        _minor(x["capex_lkr"]) != _minor(r["bess_augmentation_capex_lkr"])
        or _minor(x["revenue_lkr"]) != _minor(r["bess_revenue_lkr"])
        for x, r in zip(lifecycle, rows, strict=True)
    ):
        raise ValueError("BESS source lifecycle mismatch")
    claims = [r for r in binding["plant"]["producer_receipts"] if r["package"] == 7]
    if (
        len(claims) != 1
        or {x["line_id"] for x in claims[0]["claims"]} != {"augment", "replace"}
        or {
            i + 1
            for i, r in enumerate(rows)
            if _minor(r["bess_augmentation_capex_lkr"])
        }
        != set(expected_events)
    ):
        raise ValueError("unexpected BESS event population")
    subs = (
        Subsidiary(
            "PlantCo",
            F(1),
            "synthetic direct control from formation",
            "at-cost initial subscription",
        ),
        Subsidiary(
            "TransmissionCo",
            terms.transmission_parent_share,
            "synthetic direct control from formation; "
            f"{float((1 - terms.transmission_parent_share) * 100):g}% NCI",
            "at-cost initial subscription",
        ),
    )
    years = list(initial["years"])
    ledgers = list(initial["ledger_inputs"])
    opening = {
        e: tuple(Posting(**p) for p in vals)
        for e, vals in last["closing_books"].items()
    }
    dtl = plant["noncurrent_liabilities"]["deferred_tax_liability"]
    dta = plant["noncurrent_assets"]["deferred_tax_asset"]
    events = []
    debt_rounding = 0
    for idx in range(1, life):
        y = first + idx
        row = rows[idx]
        fx = F(str(row["fx_rate"]))
        prior = years[-1]["entities"]["PlantCo"]["balance_sheet"]
        journals: list[Journal] = []

        def post(
            key: str,
            dr: str,
            cr: str,
            v: int,
            *,
            _journals: list[Journal] = journals,
            _y: int = y,
        ) -> None:
            if not v:
                return
            if v < 0:
                dr, cr, v = cr, dr, -v
            _journals.append(
                Journal(
                    f"{_y}-PlantCo-{key}",
                    date(_y, 12, 31),
                    f"{source}:synthetic lifecycle {key}",
                    (Posting(dr, v), Posting(cr, -v)),
                )
            )

        prev_current = prior["current_liabilities"]["debt_current"]
        prev_debt = prev_current + prior["noncurrent_liabilities"]["debt_noncurrent"]
        post("undo-current", "debt_current", "debt_noncurrent", prev_current)
        period = idx + 3
        interest, principal = pmt[period]
        if principal and not any(x[1] for x in pmt[period + 1 :]):
            debt_rounding = native - principal
            if debt_rounding != terminal_residual:
                raise ValueError("unexpected terminal debt rounding")
            principal = native
        if principal > native:
            raise ValueError("debt overpayment")
        native -= principal
        payment = _fx(principal, fx)
        post("interest", "finance_expense", "cash", _fx(interest, fx))
        post("principal", "debt_noncurrent", "cash", payment)
        target = _fx(native, fx)
        post("fx", "fx_financing", "debt_noncurrent", target - (prev_debt - payment))
        next_principal = min(native, pmt[period + 1][1]) if period + 1 < len(pmt) else 0
        post("current", "debt_noncurrent", "debt_current", _fx(next_principal, fx))
        post("revenue", "cash", "revenue", _minor(row["revenue_lkr"]))
        post(
            "opex",
            "operating_expense",
            "cash",
            _minor(row["opex_lkr"]) + _minor(row["total_statutory_deductions_lkr"]),
        )
        post("tax", "current_tax", "cash", _minor(row["tax_lkr"]))
        retired_components: dict[str, int] = {}
        if idx + 1 in expected_events:
            kind = expected_events[idx + 1]
            day = date(y, 7, 1)
            retired = 0
            if kind == "replace":
                for k in ("cells", "augment"):
                    c = comps.pop(k)
                    newacc = dep_to(c, day)
                    post(
                        "pre-retire-dep-" + k,
                        "depreciation",
                        "accumulated_depreciation",
                        newacc - acc.pop(k),
                    )
                    cost = _minor(c.cost)
                    loss = cost - newacc
                    retired += loss
                    retired_components[k] = loss
                    postings = tuple(
                        p
                        for p in (
                            Posting("accumulated_depreciation", newacc),
                            Posting("operating_expense", loss),
                            Posting("ppe_cost", -cost),
                        )
                        if p.cents
                    )
                    journals.append(
                        Journal(
                            f"{y}-PlantCo-retire-{k}",
                            day,
                            f"{source}:synthetic zero-proceeds battery component derecognition",
                            postings,
                        )
                    )
            capex = _minor(row["bess_augmentation_capex_lkr"])
            # Fixture relative operating year mapped to July in accounting year.
            post("bess-" + kind, "ppe_cost", "cash", capex)
            comps[kind] = component(kind, capex, day, date(y + 10, 7, 1))
            acc[kind] = 0
            events.append(
                {
                    "year": y,
                    "kind": kind,
                    "cash_capex_cents": capex,
                    "retired_net_cents": retired,
                }
            )
        for k, c in comps.items():
            newacc = dep_to(c, date(y + 1, 1, 1))
            post(
                "dep-" + k, "depreciation", "accumulated_depreciation", newacc - acc[k]
            )
            acc[k] = newacc
        carrying = land + sum(_minor(c.cost) - acc[k] for k, c in comps.items())
        # Hypothetical tax depreciation: 10% per full calendar year and 5%
        # acquisition half-year, zero floor; no actual tax entitlement inferred.
        tax_base = land + sum(
            round(
                F(_minor(c.cost))
                * max(
                    F(0),
                    1
                    - (y - c.available_on.year) * terms.tax_depreciation_rate
                    - (
                        terms.tax_depreciation_rate
                        if c.available_on.month == 1
                        else terms.tax_depreciation_rate / 2
                    ),
                )
            )
            for c in comps.values()
        )
        component_rows.append(
            {
                "year": y,
                "carrying_cents": component_register(),
                "tax_base_cents": tax_base,
                "retired_cents": retired_components,
            }
        )
        tax = ordinary_deferred_tax(
            F(carrying, 100),
            F(tax_base, 100),
            tax_rate,
            exception_review="synthetic same tax jurisdiction and ordinary asset differences",
            asset_recovery_probable=False,
            recovery_evidence="no incremental DTA recovery assumed",
        )
        new_dtl = _minor(tax["deferred_tax_liability"])
        new_dta = _minor(tax["deferred_tax_asset"])
        post("dtl", "deferred_tax", "deferred_tax_liability", new_dtl - dtl)
        post("dta", "deferred_tax_asset", "deferred_tax", new_dta - dta)
        dtl, dta = new_dtl, new_dta
        books = tuple(
            EntityBook(
                e,
                "LKR",
                POLICY,
                opening[e],
                tuple(journals) if e == "PlantCo" else (),
                f"{source}:prior exact close",
            )
            for e in sorted(opening)
        )
        scope = ConsolidationScope("HoldCo", subs, y, POLICY, source)
        current = consolidate(scope, books)
        if (
            current["opening_group"]["balance_sheet"]
            != years[-1]["group"]["balance_sheet"]
        ):
            raise ValueError("lifecycle opening mismatch")
        pbs = current["entities"]["PlantCo"]["balance_sheet"]
        if (
            pbs["noncurrent_assets"]["ppe_cost"]
            + pbs["noncurrent_assets"]["accumulated_depreciation"]
            != carrying
            or pbs["current_liabilities"]["debt_current"]
            + pbs["noncurrent_liabilities"]["debt_noncurrent"]
            != target
        ):
            raise ValueError("component or debt ledger mismatch")
        years.append(current)
        ledgers.append({"scope": asdict(scope), "books": [asdict(x) for x in books]})
        opening = {
            e: tuple(Posting(**p) for p in vals)
            for e, vals in current["closing_books"].items()
        }
    if native or len(years) != build + life:
        raise ValueError("terminal source debt or year population mismatch")
    return {
        **initial,
        "schema": "dutchbay.ann_c.lifecycle_books.v1",
        "years": years,
        "ledger_inputs": ledgers,
        "initial_ledger_sha256": config_sha256(
            {"ledger_inputs": initial["ledger_inputs"]}
        ),
        "events": events,
        "component_rows": component_rows,
        "debt_rounding_cents": debt_rounding,
        "lifecycle_policy": f"{terms.build_year}–{terms.final_operating_year} calendar projection; original three-year statements unchanged. Source relative BESS operating-year events mapped to July in accounting calendar; cells and augmentation retired together in full replacement at zero proceeds; PCS/installation retained. "
        f"Declared {terms.bess_life_years}-year component lives, {terms.wind_life_years}-year wind life; no further capex or salvage inferred. "
        f"Hypothetical {float(terms.tax_depreciation_rate * 100):g}% annual/{float(terms.tax_depreciation_rate * 50):g}% half-year tax basis, current tax from finance scenario; no incremental DTA recovery. "
        f"Transmission held after its {terms.fixture_years[-1]} fixture maturity, no further service; internal receivable/payable remains eliminated. Stress schedules separate, not posted to this baseline.",
    }
