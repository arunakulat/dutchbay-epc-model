"""Separate synthetic CGU write-down, future depreciation, disposal and tax.

Allocate only to the existing owned-plant PPE at the assessment date. New
components are not impaired; no reversal is assumed. No actual VIU asserted.
"""

from copy import deepcopy
from fractions import Fraction as F
from typing import Any, Mapping

from finance.ann_c_accounting_stress_books import verify_stress_replay
from finance.ann_c_accounting_terms import accounting_terms
from finance.ann_c_statement_schedules import statement_schedules
from finance.group_financial_statements import replay_statement_ledger
from finance.project_shared_accounting import ordinary_deferred_tax, split_minor


def impairment_lifecycle(
    base: Mapping[str, Any], stress: Mapping[str, Any]
) -> dict[str, Any]:
    """Compute bounded prospective impairment lifecycle books from stress terms."""
    verify_stress_replay(base, stress)
    tax_rate = F(stress["terms"]["tax_rate"])
    if tax_rate != F(base["statutory_tax_rate"]):
        raise ValueError(
            "prospective impairment requires the scenario tax rate the books used"
        )
    # Replay the base ledger and validate component carrying against source books.
    statement_schedules(base)
    components = base["component_rows"]
    terms = accounting_terms()
    first, final = terms.plant_available_year, terms.final_operating_year
    if [r["year"] for r in components] != list(range(first, final + 1)):
        raise ValueError("component population mismatch")
    original = components[0]["carrying_cents"]
    total = sum(original.values())
    i = stress["impairment"]
    if (
        total != i["carrying_cents"]
        or any(type(v) is not int or v <= 0 for v in original.values())
        or not 0 <= i["loss_cents"] <= total
    ):
        raise ValueError("assessment carrying mismatch")
    # Explicit synthetic assumption: no individual recoverable-value floors or
    # goodwill; all PPE components of one hypothetical CGU share the loss.
    allocated = split_minor(
        i["loss_cents"], {k: F(v, total) for k, v in original.items()}
    )
    remaining = dict(allocated)
    years = deepcopy(base["years"][:2])
    ledgers = deepcopy(base["ledger_inputs"][:2])
    closing = years[-1]["closing_books"]
    dtl_delta = dta_delta = 0
    prev_carry: dict[str, int] = {}
    details = []
    for original_ledger, comp, base_year in zip(
        base["ledger_inputs"][2:], components, base["years"][2:], strict=True
    ):
        y = comp["year"]
        ledger = deepcopy(original_ledger)
        for book in ledger["books"]:
            book["opening"] = deepcopy(closing[book["entity_id"]])
        plant = next(b for b in ledger["books"] if b["entity_id"] == "PlantCo")
        journals = list(plant["journals"])
        plant["journals"] = journals

        def post(
            key: str,
            dr: str,
            cr: str,
            v: int,
            *,
            _j: list[dict[str, Any]] = journals,
            _y: int = y,
        ) -> None:
            if not v:
                return
            if v < 0:
                dr, cr, v = cr, dr, -v
            _j.append(
                {
                    "journal_id": f"{_y}-PlantCo-cgu-{key}",
                    "day": f"{_y}-12-31",
                    "source": stress["terms_sha256"]
                    + ":synthetic prospective CGU rollforward",
                    "postings": (
                        {"account": dr, "cents": v, "counterparty": ""},
                        {"account": cr, "cents": -v, "counterparty": ""},
                    ),
                }
            )

        carry = comp["carrying_cents"]
        retired = comp["retired_cents"]
        bbs = base_year["entities"]["PlantCo"]["balance_sheet"]
        gross_net = (
            bbs["noncurrent_assets"]["ppe_cost"]
            + bbs["noncurrent_assets"]["accumulated_depreciation"]
        )
        if sum(carry.values()) != gross_net:
            raise ValueError("component/ledger carrying mismatch")
        base_tax = ordinary_deferred_tax(
            F(gross_net, 100),
            F(comp["tax_base_cents"], 100),
            tax_rate,
            exception_review="synthetic unchanged component tax bases; no new initial recognition",
            asset_recovery_probable=False,
            recovery_evidence="no incremental DTA recovery assumed",
        )
        if (
            round(base_tax["deferred_tax_liability"] * 100)
            != bbs["noncurrent_liabilities"]["deferred_tax_liability"]
            or round(base_tax["deferred_tax_asset"] * 100)
            != bbs["noncurrent_assets"]["deferred_tax_asset"]
            or round(base_tax["unrecognized_deferred_tax_asset"] * 100) != 0
        ):
            raise ValueError("component tax base ledger mismatch")
        if carry.get("land") != original.get("land") or (
            y == final and any(v != 0 for k, v in carry.items() if k != "land")
        ):
            raise ValueError("component land/terminal carrying mismatch")
        orig_plant = next(
            b for b in original_ledger["books"] if b["entity_id"] == "PlantCo"
        )
        ledger_retired: dict[str, int] = {}
        ledger_dep: dict[str, int] = {}
        ledger_pre_retire_dep: dict[str, int] = {}
        ledger_replace_add = 0
        for jr in orig_plant["journals"]:
            jid = jr["journal_id"]
            if jid.startswith(f"{y}-PlantCo-retire-"):
                key = jid.removeprefix(f"{y}-PlantCo-retire-")
                ledger_retired[key] = -sum(
                    p["cents"]
                    for p in jr["postings"]
                    if p["account"] in ("ppe_cost", "accumulated_depreciation")
                )
            elif jid.startswith(f"{y}-PlantCo-pre-retire-dep-"):
                key = jid.removeprefix(f"{y}-PlantCo-pre-retire-dep-")
                ledger_pre_retire_dep[key] = sum(
                    p["cents"] for p in jr["postings"] if p["account"] == "depreciation"
                )
            elif jid.startswith(f"{y}-PlantCo-dep-"):
                key = jid.removeprefix(f"{y}-PlantCo-dep-")
                ledger_dep[key] = sum(
                    p["cents"] for p in jr["postings"] if p["account"] == "depreciation"
                )
            elif jid == f"{y}-PlantCo-bess-replace":
                ledger_replace_add = sum(
                    p["cents"] for p in jr["postings"] if p["account"] == "ppe_cost"
                )
        if dict(retired) != ledger_retired:
            raise ValueError("component retired ledger mismatch")
        if y > first:
            for k, ret_cents in retired.items():
                if prev_carry[k] - ledger_pre_retire_dep.get(k, 0) != ret_cents:
                    raise ValueError("component carrying/retirement mismatch")
            if ledger_replace_add:
                if ledger_replace_add - ledger_dep.get("replace", 0) != carry.get(
                    "replace", 0
                ):
                    raise ValueError("component replacement carrying mismatch")
            for k, dep_cents in ledger_dep.items():
                if k in prev_carry and k not in retired:
                    if prev_carry[k] - carry.get(k, 0) != dep_cents:
                        raise ValueError("component carrying/depreciation mismatch")
        prev_carry = dict(carry)
        dep_reduction = disposal_reduction = 0
        if y == first:
            post("recognition", "impairment", "ppe_cost", i["loss_cents"])
        else:
            for k, start in allocated.items():
                prev = remaining[k]
                if k in retired:
                    at_disposal = round(F(start * retired[k], original[k]))
                    if not 0 <= at_disposal <= prev:
                        raise ValueError("retired impairment mismatch")
                    dep_reduction += prev - at_disposal
                    disposal_reduction += at_disposal
                    # Prior write-down directly reduced PPE. Reverse that gross
                    # reduction on disposal and unwind related depreciation
                    # adjustments so only the impaired carrying is derecognized.
                    post("retire-cost-" + k, "ppe_cost", "operating_expense", start)
                    post(
                        "retire-acc-" + k,
                        "operating_expense",
                        "accumulated_depreciation",
                        start - at_disposal,
                    )
                    remaining[k] = 0
                else:
                    cur = round(F(start * carry.get(k, 0), original[k]))
                    if not 0 <= cur <= prev:
                        raise ValueError("unsupported impairment reversal")
                    dep_reduction += prev - cur
                    remaining[k] = cur
            post(
                "depreciation-reduction",
                "accumulated_depreciation",
                "depreciation",
                dep_reduction,
            )
        impairment_remaining = sum(remaining.values())
        adjusted = gross_net - impairment_remaining
        tax = ordinary_deferred_tax(
            F(adjusted, 100),
            F(comp["tax_base_cents"], 100),
            tax_rate,
            exception_review="synthetic unchanged component tax bases; no new initial recognition",
            asset_recovery_probable=False,
            recovery_evidence="no incremental DTA recovery assumed",
        )
        dtl = round(tax["deferred_tax_liability"] * 100)
        dta = round(tax["deferred_tax_asset"] * 100)
        d_delta = dtl - bbs["noncurrent_liabilities"]["deferred_tax_liability"]
        a_delta = dta - bbs["noncurrent_assets"]["deferred_tax_asset"]
        post("dtl", "deferred_tax", "deferred_tax_liability", d_delta - dtl_delta)
        post("dta", "deferred_tax_asset", "deferred_tax", a_delta - dta_delta)
        dtl_delta, dta_delta = d_delta, a_delta
        result = replay_statement_ledger(ledger)
        bs = result["entities"]["PlantCo"]["balance_sheet"]
        if (
            result["opening_group"]["balance_sheet"]
            != years[-1]["group"]["balance_sheet"]
            or bs["noncurrent_assets"]["ppe_cost"]
            + bs["noncurrent_assets"]["accumulated_depreciation"]
            != adjusted
            or bs["noncurrent_liabilities"]["deferred_tax_liability"] != dtl
            or bs["noncurrent_assets"]["deferred_tax_asset"] != dta
            or bs["current_assets"]["cash"] != bbs["current_assets"]["cash"]
        ):
            raise ValueError("impairment lifecycle ledger parity mismatch")
        years.append(result)
        ledgers.append(ledger)
        closing = result["closing_books"]
        details.append(
            {
                "year": y,
                "remaining_by_component_cents": dict(remaining),
                "remaining_loss_cents": impairment_remaining,
                "depreciation_reduction_cents": dep_reduction,
                "disposal_loss_reduction_cents": disposal_reduction,
                "carrying_cents": adjusted,
                "tax_base_cents": comp["tax_base_cents"],
                "dtl_cents": dtl,
                "unrecognized_dta_cents": round(
                    tax["unrecognized_deferred_tax_asset"] * 100
                ),
            }
        )
    out = {
        **base,
        "schema": "dutchbay.ann_c.impairment_books.v1",
        "years": years,
        "ledger_inputs": ledgers,
        "impairment_allocation_cents": allocated,
        "impairment_years": details,
        "impairment_policy": "Synthetic single CGU; pro-rata allocation to original PPE including land, no individual asset floors binding by assumption. No reversal; subsequent depreciation and replaced component derecognition adjusted. Tax bases from base component register, no incremental current tax or DTA recovery. New additions unaffected.",
    }
    out["statement_schedules"] = statement_schedules(out)
    return out
