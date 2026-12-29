"""Explicit synthetic tax and financing feedback, separate from qualified base KPIs.

Use the existing operating-year cash and debt schedules. The tax treatment is
a declared sensitivity, not an opinion on Sri Lankan statutory eligibility.
"""

import json
from copy import deepcopy
from fractions import Fraction as F
from hashlib import sha256
from math import isclose
from typing import Any, Mapping

from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_stress_books import (
    consolidated_stress_books,
    verify_stress_replay,
)
from finance.ann_c_accounting_terms import accounting_terms
from finance.ann_c_statement_schedules import statement_schedules
from finance.group_financial_statements import replay_statement_ledger
from finance.irr import npv


def _load_verified_debt(joint: Mapping[str, Any]) -> Mapping[str, Any]:
    """Load and verify the SHA-256-sealed senior debt payload."""
    if joint.get("finance_eligible") is not False:
        raise ValueError("senior source mismatch")
    if "debt_payload_json" in joint:
        raw = joint["debt_payload_json"]
        if (
            "plant_debt_result" in joint
            or type(raw) is not str
            or sha256(raw.encode("utf-8")).hexdigest()
            != joint["plant_debt_result_sha256"]
        ):
            raise ValueError("senior serialized source mismatch")
        payload = json.loads(raw)
        if set(payload) != {"debt"}:
            raise ValueError("senior source inventory mismatch")
        return dict(payload["debt"])
    debt = joint["plant_debt_result"]
    if joint["plant_debt_result_sha256"] != config_sha256({"debt": debt}):
        raise ValueError("senior source mismatch")
    return dict(debt)


def senior_eir(joint: Mapping[str, Any]) -> dict[str, Any]:
    """Verify the senior COD carrying value against its contractual-period cash.

    Historical bridge/first-operating folding remains an accounting calendar
    convention, not a new contractual payment date. Nonintegral fee assumption
    retained; this is not an integral-fee origination EIR.
    """
    debt = _load_verified_debt(joint)
    schedule = debt["debt_schedules"]["USD"]
    principal = F(joint["funding"]["senior_debt_cents"], 100)
    if (
        abs(
            round(
                F(
                    str(
                        debt["funding"]["sources_and_uses"]["sources"][
                            "senior_debt_usd"
                        ]
                    )
                )
                * 100
            )
            - joint["funding"]["senior_debt_cents"]
        )
        > 1
    ):
        raise ValueError("senior funding principal mismatch")
    rows = [tuple(F(str(v)) for v in x) for x in schedule if any(x)]
    if not rows or any(
        abs(a + b - c) > F(1, 100000) or min(a, b, c) < 0 for a, b, c in rows
    ):
        raise ValueError("contractual cash mismatch")

    # The canonical schedule is numerical, so verify nominal and solve EIR
    # independently; do not manufacture an exact rational rate from floats.
    def pv(rate: float) -> float:
        return sum(float(x[2]) / (1 + rate) ** i for i, x in enumerate(rows, 1))

    lo, hi = 0.0, 1.0
    if not pv(lo) > float(principal) > pv(hi):
        raise ValueError("EIR bracket not admissible")
    for _ in range(100):
        mid = (lo + hi) / 2
        if pv(mid) > float(principal):
            lo = mid
        else:
            hi = mid
    eir = (lo + hi) / 2
    bal = principal
    out = []
    for n, (interest, payment_principal, total) in enumerate(rows, 1):
        if abs(float(bal) * eir - float(interest)) > 0.02:  # arch01: two-cent tolerance
            raise ValueError("senior EIR interest parity mismatch")
        end = bal - payment_principal
        out.append(
            {
                "period": n,
                "opening_usd": float(bal),
                "interest_usd": float(interest),
                "cash_usd": float(total),
                "closing_usd": float(end),
            }
        )
        bal = end
    if abs(bal) > F(2, 100) or not isclose(  # arch01: two-cent tolerance
        pv(eir), float(principal), abs_tol=0.005, rel_tol=0
    ):
        raise ValueError("senior amortised cost closure mismatch")
    return {
        "initial_usd": float(principal),
        "effective_rate": eir,
        "pv_residual_usd": pv(eir) - float(principal),
        "terminal_residual_usd": float(bal),
        "periods": out,
        "policy": "COD amortised-cost EIR of source senior USD loan; no integral origination fee or modified cash schedule inferred.",
    }


def _pct(rate: F) -> str:
    return f"{float(rate * 100):g}%"


def tax_finance_feedback(
    joint: Mapping[str, Any],
    base: Mapping[str, Any],
    scenario: Mapping[str, Any],
    stress: Mapping[str, Any],
) -> dict[str, Any]:
    """Compute bounded synthetic tax-finance feedback and paired debt/NPV metrics."""
    verify_stress_replay(base, stress)
    if (
        base["source_binding_sha256"] != joint["input_binding_sha256"]
        or scenario["source_binding_sha256"] != base["source_binding_sha256"]
        or scenario["stress_terms_sha256"] != stress["terms_sha256"]
        or scenario.get("schema") != "dutchbay.ann_c.stress_books.v1"
        or scenario.get("finance_eligible") is not False
        or scenario.get("synthetic_only") is not True
        or config_sha256(consolidated_stress_books(base, stress))
        != config_sha256(scenario)
    ):
        raise ValueError("matched accounting feedback required")
    statement_schedules(base)
    statement_schedules(scenario)
    src_group = joint["group_cash_projection"]
    if (
        joint.get("finance_eligible") is not False
        or joint["plant_annual_rows_sha256"]
        != config_sha256({"rows": joint["plant_annual_rows"]})
        or src_group.get("schema") != "dutchbay.ann_c.group_cash_projection.v1"
        or src_group.get("finance_eligible") is not False
        or src_group.get("synthetic_only") is not True
    ):
        raise ValueError("feedback annual source mismatch")
    acct = accounting_terms()
    op_life = acct.wind_life_years
    group_horizon = len(acct.fixture_years) + op_life
    holiday_len = acct.bess_life_years
    taxable_tail = op_life - holiday_len
    annual = joint["plant_annual_rows"]
    terms = stress["terms"]
    tax_rate = F(base["statutory_tax_rate"])
    if (
        len(annual) != op_life
        or len(src_group["rows"]) != group_horizon
        or F(terms["tax_rate"]) != tax_rate
    ):
        raise ValueError("bounded fiscal and valuation timeline required")
    # Explicit synthetic tax regime: source holiday indicator, then the scenario's
    # tax.corporate_tax_rate. Additional lease and restoration deducted when paid,
    # note EIR when accrued; no tax relief in holiday; no loss carryforwards or
    # unverified refunds.
    rates = [F(0) if r["tax_holiday_applied"] else tax_rate for r in annual]
    if rates != [F(0)] * holiday_len + [tax_rate] * taxable_tail:
        raise ValueError("unsupported tax holiday timeline")
    debt = _load_verified_debt(joint)
    usd_sched = debt["debt_schedules"]["USD"]
    row_to_debt_period = {
        int(m["annual_row_index"]): int(m["debt_period"])
        for m in (debt.get("annual_row_debt_period_map") or [])
    }
    senior_fee_rate = float(debt.get("senior_fee_rate", 0.0))
    if not (0.0 <= senior_fee_rate < 1.0):
        raise ValueError("feedback annual senior fee parity mismatch")
    senior_fee_usd_sched = [float(v or 0.0) for v in (debt.get("senior_fee_usd") or [])]
    debt_outstanding = [float(v or 0.0) for v in (debt.get("debt_outstanding") or [])]
    has_fee_deferral = any(bool(v) for v in (debt.get("senior_fee_deferred_usd") or []))
    sr = stress["rows"]
    years = deepcopy(scenario["years"][:2])
    ledgers = deepcopy(scenario["ledger_inputs"][:2])
    closing = years[-1]["closing_books"]
    prior_dta = prior_dtl = 0
    tax_rows = []
    # For the liability attributable to lease principal after the holiday use
    # the amortised carrying amount at its boundary. At earlier dates future
    # interest has not been accrued and is not part of the tax temporary difference.
    lease_at_boundary = sr[holiday_len - 1]["lease_closing_cents"]
    for idx, (orig, extra, source_y, raw) in enumerate(
        zip(
            scenario["ledger_inputs"][2:],
            sr,
            scenario["years"][2:],
            annual,
            strict=True,
        )
    ):
        y = extra["year"]
        ledger = deepcopy(orig)
        for book in ledger["books"]:
            book["opening"] = deepcopy(closing[book["entity_id"]])
        plant = next(b for b in ledger["books"] if b["entity_id"] == "PlantCo")
        js = list(plant["journals"])
        plant["journals"] = js

        def post(
            key: str,
            dr: str,
            cr: str,
            v: int,
            *,
            _js: list[dict[str, Any]] = js,
            _y: int = y,
        ) -> None:
            if not v:
                return
            if v < 0:
                dr, cr, v = cr, dr, -v
            _js.append(
                {
                    "journal_id": f"{_y}-PlantCo-taxstress-{key}",
                    "day": f"{_y}-12-31",
                    "source": stress["terms_sha256"]
                    + ":declared incremental synthetic tax basis",
                    "postings": (
                        {"account": dr, "cents": v, "counterparty": ""},
                        {"account": cr, "cents": -v, "counterparty": ""},
                    ),
                }
            )

        # Assets have nil tax base; expected recovery over remaining useful life
        # includes tax holiday. No future unrecognized remeasurement assumed.
        left = (op_life - 1) - idx
        taxable_left = sum(r > 0 for r in rates[idx + 1 :])
        taxable_asset = (
            F(extra["restoration_asset_cents"] + extra["rou_closing_cents"])
            * F(taxable_left, left)
            if left
            else F(0)
        )
        dtl = round(taxable_asset * tax_rate)
        # Zero tax base on restoration liability (settles in taxable 2051).
        # Lease deductible on payment: only the principal part of future
        # taxable-period settlement qualifies for this bounded DTA scenario.
        deductible_lease = min(extra["lease_closing_cents"], lease_at_boundary)
        dta = round(F(extra["restoration_closing_cents"] + deductible_lease) * tax_rate)
        # Assume recovery probable based on the separate scenario taxable profit;
        # no offsetting in the emitted ledger. Note carrying equals tax base.
        post("dta", "deferred_tax_asset", "deferred_tax", dta - prior_dta)
        post("dtl", "deferred_tax", "deferred_tax_liability", dtl - prior_dtl)
        prior_dta, prior_dtl = dta, dtl
        cash_by_key = {
            j["id"].split("-", 1)[1]: j["cents"]
            for j in extra["journals"]
            if j["credit"] == "cash"
        }
        lease_cash = cash_by_key.get("lease-payment", 0)
        restore_cash = cash_by_key.get("restoration-settle", 0)
        note_interest = extra["note_interest_cents"]
        tax_saving = round(rates[idx] * (lease_cash + restore_cash + note_interest))
        base_tax = round(F(str(raw["tax_lkr"])) * 100)
        if (
            base["years"][2 + idx]["entities"]["PlantCo"]["income_statement"]["tax"][
                "current_tax"
            ]
            != -base_tax
        ):
            raise ValueError("feedback annual base tax mismatch")
        if not isclose(
            float(src_group["rows"][3 + idx]["plant_project_cash_usd"]),
            float(raw["cfads_usd"]),
            rel_tol=1e-12,
            abs_tol=1e-6,
        ):
            raise ValueError("feedback annual group cash projection mismatch")
        base_plant = next(
            bk
            for bk in base["ledger_inputs"][2 + idx]["books"]
            if bk["entity_id"] == "PlantCo"
        )
        opex_jr = next(
            jr
            for jr in base_plant["journals"]
            if jr["journal_id"] == f"{y}-PlantCo-opex"
        )
        opex_cents = max(p["cents"] for p in opex_jr["postings"])
        if (
            not (float(raw["opex_usd"]) >= 0.0)
            or not (float(raw["opex_lkr"]) >= 0.0)
            or not (float(raw["total_statutory_deductions_lkr"]) >= 0.0)
            or not isclose(
                float(raw["opex_lkr"]),
                float(raw["opex_usd"]) * float(raw["fx_rate"]),
                rel_tol=1e-9,
                abs_tol=1e-2,
            )
            or abs(
                opex_cents
                - (
                    round(F(str(raw["opex_lkr"])) * 100)
                    + round(F(str(raw["total_statutory_deductions_lkr"])) * 100)
                )
            )
            > 2
        ):
            raise ValueError("feedback annual opex/statutory parity mismatch")
        journals_by_id = {jr["journal_id"]: jr for jr in base_plant["journals"]}
        rev_cents = (
            max(p["cents"] for p in journals_by_id[f"{y}-PlantCo-revenue"]["postings"])
            if f"{y}-PlantCo-revenue" in journals_by_id
            else 0
        )
        if abs(rev_cents - round(F(str(raw["revenue_lkr"])) * 100)) > 1:
            raise ValueError("feedback annual revenue parity mismatch")
        if idx >= 1 and not isclose(
            float(raw["fx_rate"]) / float(annual[idx - 1]["fx_rate"]),
            float(annual[1]["fx_rate"]) / float(annual[0]["fx_rate"]),
            rel_tol=1e-9,
            abs_tol=1e-9,
        ):
            raise ValueError("feedback annual fx_rate schedule continuity mismatch")
        if f"{y}-PlantCo-interest" in journals_by_id:
            int_jr = journals_by_id[f"{y}-PlantCo-interest"]
            int_cents = max(p["cents"] for p in int_jr["postings"])
            expected_usd_int = (
                F(str(usd_sched[3 + idx][0])) if 3 + idx < len(usd_sched) else F(0)
            ) + (F(str(usd_sched[2][0])) if idx == 0 and len(usd_sched) > 2 else F(0))
            if not isclose(
                float(int_cents),
                float(expected_usd_int) * float(raw["fx_rate"]) * 100.0,
                rel_tol=1e-7,
                abs_tol=500.0,
            ):
                raise ValueError("feedback annual interest fx_rate parity mismatch")
        if f"{y}-PlantCo-principal" in journals_by_id:
            prin_jr = journals_by_id[f"{y}-PlantCo-principal"]
            prin_cents = max(p["cents"] for p in prin_jr["postings"])
            expected_usd_prin = (
                F(str(usd_sched[3 + idx][1])) if 3 + idx < len(usd_sched) else F(0)
            ) + (F(str(usd_sched[2][1])) if idx == 0 and len(usd_sched) > 2 else F(0))
            if not isclose(
                float(prin_cents),
                float(expected_usd_prin) * float(raw["fx_rate"]) * 100.0,
                rel_tol=1e-7,
                abs_tol=500.0,
            ):
                raise ValueError("feedback annual principal parity mismatch")
        debt_period = row_to_debt_period.get(idx, 3 + idx)
        expected_fee_usd = (
            senior_fee_usd_sched[debt_period]
            if 0 <= debt_period < len(senior_fee_usd_sched)
            else 0.0
        )
        open_debt_usd = (
            debt_outstanding[debt_period]
            if 0 <= debt_period < len(debt_outstanding)
            else 0.0
        )
        if (
            not (expected_fee_usd >= 0.0)
            or not (float(raw["senior_fee_lkr"]) >= 0.0)
            or (
                not has_fee_deferral
                and expected_fee_usd
                > senior_fee_rate * max(0.0, open_debt_usd) + 1e-2  # arch01: tolerance
            )
            or not isclose(
                float(raw["senior_fee_lkr"]),
                expected_fee_usd * float(raw["fx_rate"]),
                rel_tol=1e-9,
                abs_tol=1e-2,
            )
        ):
            raise ValueError("feedback annual senior fee parity mismatch")
        ev_capex_cents = sum(
            int(ev["cash_capex_cents"])
            for ev in base.get("events", [])
            if ev.get("year") == y
        )
        bess_journal_cents = sum(
            max(p["cents"] for p in jr["postings"])
            for jr in base_plant["journals"]
            if jr["journal_id"]
            in (f"{y}-PlantCo-bess-augment", f"{y}-PlantCo-bess-replace")
        )
        if (
            ev_capex_cents < 0
            or ev_capex_cents != bess_journal_cents
            or not (float(raw["bess_augmentation_capex_lkr"]) >= 0.0)
            or abs(
                round(F(str(raw["bess_augmentation_capex_lkr"])) * 100) - ev_capex_cents
            )
            > 1
        ):
            raise ValueError("feedback annual BESS event capex parity mismatch")
        expected_posttax_lkr = (
            float(raw["revenue_lkr"])
            - float(raw["total_statutory_deductions_lkr"])
            - float(raw["opex_lkr"])
            - float(raw.get("bess_standby_cost_lkr", 0.0))
            - float(raw.get("bess_charging_cost_lkr", 0.0))
            - float(raw.get("bess_warranty_draw_lkr", 0.0))
            - float(raw["senior_fee_lkr"])
            - float(raw["tax_lkr"])
        )
        if not isclose(
            float(raw["posttax_cfads_lkr"]),
            expected_posttax_lkr,
            rel_tol=1e-9,
            abs_tol=1e-2,
        ):
            raise ValueError("feedback annual cfads P&L parity mismatch")
        rh_pct = float(raw["risk_haircut_pct"])
        if (
            not (0.0 <= rh_pct <= 1.0)
            or not isclose(
                rh_pct,
                float(annual[0]["risk_haircut_pct"]),
                rel_tol=1e-12,
                abs_tol=1e-12,
            )
            or not (float(raw["risk_haircut_amount_lkr"]) >= 0.0)
            or not isclose(
                float(raw["risk_haircut_amount_lkr"]),
                rh_pct * abs(float(raw["posttax_cfads_lkr"])),
                rel_tol=1e-9,
                abs_tol=1e-2,
            )
        ):
            raise ValueError("feedback annual risk haircut parity mismatch")
        expected_cfads_lkr = (
            float(raw["posttax_cfads_lkr"])
            - float(raw["risk_haircut_amount_lkr"])
            - float(raw["bess_augmentation_capex_lkr"])
        )
        if not isclose(
            float(raw["cfads_final_lkr"]),
            expected_cfads_lkr,
            rel_tol=1e-9,
            abs_tol=1e-2,
        ):
            raise ValueError("feedback annual cfads P&L parity mismatch")
        if not isclose(
            float(raw["cfads_final_lkr"]) / float(raw["cfads_usd"]),
            float(raw["fx_rate"]),
            rel_tol=1e-9,
            abs_tol=1e-6,
        ):
            raise ValueError("feedback annual cfads fx_rate parity mismatch")
        expected_ds = (
            float(usd_sched[3 + idx][2]) if 3 + idx < len(usd_sched) else 0.0
        ) + (float(usd_sched[2][2]) if idx == 0 and len(usd_sched) > 2 else 0.0)
        if not isclose(
            float(raw["debt_service_total"]), expected_ds, rel_tol=1e-9, abs_tol=1e-4
        ):
            raise ValueError("feedback annual debt_service_total parity mismatch")
        if tax_saving > base_tax:
            raise ValueError("incremental tax saving exceeds admitted paid tax")
        # Reversal of part of the exact source tax payment; no new refund.
        post("current-relief", "cash", "current_tax", tax_saving)
        result = replay_statement_ledger(ledger)
        b = result["group"]["balance_sheet"]
        orig_bs = source_y["group"]["balance_sheet"]
        if (
            result["opening_group"]["balance_sheet"]
            != years[-1]["group"]["balance_sheet"]
            or b["noncurrent_assets"]["deferred_tax_asset"]
            != orig_bs["noncurrent_assets"]["deferred_tax_asset"] + dta
            or b["noncurrent_liabilities"]["deferred_tax_liability"]
            != orig_bs["noncurrent_liabilities"]["deferred_tax_liability"] + dtl
        ):
            raise ValueError("incremental tax ledger parity mismatch")
        tax_rows.append(
            {
                "year": y,
                "rate": str(rates[idx]),
                "asset_tax_base_cents": 0,
                "restoration_liability_tax_base_cents": 0,
                "lease_liability_tax_base_cents": extra["lease_closing_cents"]
                - deductible_lease,
                "note_tax_base_cents": extra["note_closing_cents"],
                "taxable_asset_reversal_cents": round(taxable_asset),
                "deductible_lease_cents": deductible_lease,
                "deductible_restoration_cents": extra["restoration_closing_cents"],
                "incremental_dta_cents": dta,
                "incremental_dtl_cents": dtl,
                "current_tax_saving_cents": tax_saving,
            }
        )
        years.append(result)
        ledgers.append(ledger)
        closing = result["closing_books"]
    holiday_end_yy = (acct.bess_end_year - 1) % 100
    books = {
        **scenario,
        "schema": "dutchbay.ann_c.tax_stress_books.v1",
        "years": years,
        "ledger_inputs": ledgers,
        "incremental_tax_rows": tax_rows,
        "tax_policy": f"Hypothetical holiday {acct.plant_available_year}–{holiday_end_yy:02d} and {_pct(tax_rate)} (scenario tax.corporate_tax_rate) thereafter; lease and restoration deducted when paid, note EIR deductible when accrued. Nil asset and restoration-liability tax bases; lease liability tax base excludes only future deductible principal, note amortised-cost tax base; probable taxable profit assumed, separately presented DTA/DTL, no losses/refunds. Deferred-tax asset recovery and tax-base/legal assumptions require actual evidence.",
    }
    books["statement_schedules"] = statement_schedules(books)
    # Reprice the *same* canonical valuation-period vectors with explicitly
    # sourced incremental cash. Accounting depreciation/impairment are noncash.
    dscr_by_year = {
        float(k): float(v) for k, v in debt["dscr_by_year"].items() if v is not None
    }
    su = debt["funding"]["sources_and_uses"]
    uses = su["uses"]
    sources = su["sources"]
    if (
        su.get("balanced") is not True
        or not (0.0 <= float(uses["import_levies_usd"]) <= float(uses["capex_usd"]))
        or not isclose(
            float(su["uses_total_usd"]),
            float(uses["capex_usd"])
            + float(uses["idc_usd"])
            + float(uses["initial_dsra_usd"]),
            rel_tol=1e-12,
            abs_tol=0.02,
        )
        or not isclose(
            float(su["sources_total_usd"]),
            float(sources["senior_debt_usd"]) + float(sources["equity_usd"]),
            rel_tol=1e-12,
            abs_tol=0.02,
        )
        or not isclose(
            float(su["uses_total_usd"]),
            float(su["sources_total_usd"]),
            rel_tol=1e-12,
            abs_tol=0.02,
        )
    ):
        raise ValueError("feedback sources and uses conservation mismatch")
    fx_step = F(str(annual[1]["fx_rate"])) / F(str(annual[0]["fx_rate"]))
    draw_fx = F(str(annual[0]["fx_rate"])) / fx_step
    fx0 = draw_fx / fx_step
    vat_bridge = joint["vat_bridge"]
    if (
        vat_bridge.get("schema") != "dutchbay.ann_c.vat_bridge.v1"
        or vat_bridge.get("finance_eligible") is not False
        or vat_bridge.get("synthetic_only") is not True
    ):
        raise ValueError("feedback VAT bridge provenance mismatch")
    base_vat_plant = next(
        bk for bk in base["ledger_inputs"][1]["books"] if bk["entity_id"] == "PlantCo"
    )
    vat_int_journal_id = f"{acct.transmission_available_year}-PlantCo-vatinterest"
    vat_int_jr = next(
        (
            jr
            for jr in base_vat_plant["journals"]
            if jr["journal_id"] == vat_int_journal_id
        ),
        None,
    )
    expected_vat_cents = round(F(str(vat_bridge["total_interest_lkr"])) * 100)
    if (
        vat_int_jr is None
        or max(p["cents"] for p in vat_int_jr["postings"]) != expected_vat_cents
        or not isclose(
            float(src_group["rows"][1]["vat_bridge_interest_cash_usd"]),
            -float(F(str(vat_bridge["total_interest_lkr"])) / draw_fx),
            rel_tol=1e-9,
            abs_tol=1e-6,
        )
    ):
        raise ValueError("feedback VAT bridge interest parity mismatch")
    if (
        not isclose(
            float(joint["plant_capex_usd"]),
            float(debt["funding"]["sources_and_uses"]["uses"]["capex_usd"]),
            rel_tol=1e-12,
            abs_tol=1e-4,
        )
        or abs(
            round(
                F(str(debt["funding"]["sources_and_uses"]["sources"]["equity_usd"]))
                * 100
            )
            - joint["funding"]["equity_cents"]
        )
        > 1
        or base["years"][1]["entities"]["PlantCo"]["balance_sheet"][
            "share_capital_cents"
        ]
        != joint["funding"]["equity_cents"] * round(fx0)
    ):
        raise ValueError("feedback capex/equity funding parity mismatch")
    if (
        not isclose(
            float(src_group["rows"][0]["plant_project_cash_usd"]),
            -float(debt["funding"]["sources_and_uses"]["uses"]["capex_usd"]),
            rel_tol=1e-12,
            abs_tol=1e-4,
        )
        or src_group["rows"][1]["plant_project_cash_usd"] != 0.0
        or src_group["rows"][2]["plant_project_cash_usd"] != 0.0
        or not isclose(
            float(src_group["rows"][0]["plant_equity_cash_usd"]),
            -joint["funding"]["equity_cents"] / 100,
            rel_tol=0,
            abs_tol=0.005001,
        )
        or src_group["rows"][1]["plant_equity_cash_usd"] != 0.0
        or src_group["rows"][2]["plant_equity_cash_usd"] != 0.0
        or any(
            r["transmission_project_cash_usd"] != 0.0
            or r["transmission_equity_cash_usd"] != 0.0
            for r in src_group["rows"][4:]
        )
        or any(
            r["vat_bridge_interest_cash_usd"] != 0.0
            for i, r in enumerate(src_group["rows"])
            if i != 1
        )
    ):
        raise ValueError("feedback group cash projection source boundary mismatch")
    ped = joint["plant_equity_distribution"]
    eq_vec = ped["equity_cashflows_usd"]
    if len(eq_vec) != len(src_group["rows"]) or any(
        not isclose(
            float(r["plant_equity_cash_usd"]),
            float(v),
            rel_tol=1e-12,
            abs_tol=1e-6,
        )
        for r, v in zip(src_group["rows"], eq_vec, strict=True)
    ):
        raise ValueError("feedback plant equity vector parity mismatch")
    dsra_months = float(debt["funding"]["dsra_target_months"])
    prev_reserve = 0.0
    for ad, raw, eq_cash in zip(
        ped["annual_distributions"], annual, eq_vec[3:], strict=True
    ):
        expected_req = float(ad["debt_service_usd"]) * dsra_months / 12.0
        expected_bal = min(
            expected_req, max(0.0, prev_reserve + float(ad["cf_after_debt_usd"]))
        )
        if (
            not isclose(
                float(ad["cf_pre_debt_usd"]),
                float(raw["cfads_coverage_usd"]),
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
            or not isclose(
                float(ad["debt_service_usd"]),
                float(raw["debt_service_total"]),
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
            or not isclose(
                float(ad["cf_after_debt_usd"]),
                float(ad["cf_pre_debt_usd"]) - float(ad["debt_service_usd"]),
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
            or not isclose(
                float(ad["reserve_required_usd"]),
                expected_req,
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
            or not isclose(
                float(ad["reserve_balance_usd"]),
                expected_bal,
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
            or not isclose(
                float(ad["equity_distribution_usd"]),
                float(ad["cf_after_debt_usd"])
                - (float(ad["reserve_balance_usd"]) - prev_reserve),
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
            or not isclose(
                float(ad["equity_distribution_usd"]),
                float(eq_cash),
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
        ):
            raise ValueError("feedback plant equity distribution parity mismatch")
        prev_reserve = float(ad["reserve_balance_usd"])
    if float(ped["annual_distributions"][-1]["reserve_balance_usd"]) != 0.0:
        raise ValueError("feedback terminal DSRA release mismatch")
    tx_fin = joint["transmission_finance"]
    tx_2030 = next(
        bk
        for bk in base["ledger_inputs"][0]["books"]
        if bk["entity_id"] == "TransmissionCo"
    )
    tx_cost_journal_id = f"{acct.build_year}-TransmissionCo-cost"
    tx_draw_journal_id = f"{acct.build_year}-TransmissionCo-draw"
    tx_cost_cents = max(
        p["cents"]
        for jr in tx_2030["journals"]
        if jr["journal_id"] == tx_cost_journal_id
        for p in jr["postings"]
    )
    tx_draw_cents = max(
        p["cents"]
        for jr in tx_2030["journals"]
        if jr["journal_id"] == tx_draw_journal_id
        for p in jr["postings"]
    )
    if (
        not isclose(
            float(tx_fin["project_cashflows_usd"][0]),
            -float(F(tx_cost_cents, 100) / fx0),
            rel_tol=1e-9,
            abs_tol=1e-4,
        )
        or not isclose(
            float(tx_fin["equity_cashflows_usd"][0]),
            -float(F(tx_cost_cents - tx_draw_cents, 100) / fx0),
            rel_tol=1e-9,
            abs_tol=1e-4,
        )
        or tx_fin["project_cashflows_usd"][1] != 0.0
        or tx_fin["equity_cashflows_usd"][1] != 0.0
    ):
        raise ValueError("feedback transmission construction parity mismatch")
    tx_ops = tx_fin.get("operating") or ()
    if len(tx_ops) != 2:
        raise ValueError("feedback transmission operating parity mismatch")
    for tx_op, (yi, fx_y) in zip(
        tx_ops, ((1, draw_fx), (2, F(str(annual[0]["fx_rate"])))), strict=True
    ):
        tx_bk = next(
            bk
            for bk in base["ledger_inputs"][yi]["books"]
            if bk["entity_id"] == "TransmissionCo"
        )
        tx_cash = sum(
            p["cents"]
            for jr in tx_bk["journals"]
            for p in jr["postings"]
            if p["account"] == "cash"
        )
        tx_receipt_opex_lkr = sum(
            p["cents"]
            for jr in tx_bk["journals"]
            if any(k in jr["journal_id"] for k in ("receipt", "opex"))
            for p in jr["postings"]
            if p["account"] == "cash"
        )
        tx_lev_tax_lkr = sum(
            p["cents"]
            for jr in tx_bk["journals"]
            if "tax" in jr["journal_id"]
            for p in jr["postings"]
            if p["account"] == "cash"
        )
        unlev_tax_usd = F(str(tx_op["unlevered_cash_tax_usd"]))
        lev_tax_usd = F(str(tx_op["levered_cash_tax_usd"]))
        if (
            not (float(unlev_tax_usd) >= float(lev_tax_usd) >= 0.0)
            or abs(tx_lev_tax_lkr + round(lev_tax_usd * fx_y * 100)) > 5
            or not isclose(
                float(tx_op["receipt_usd"])
                - float(tx_op["opex_usd"])
                - float(unlev_tax_usd),
                float(tx_fin["project_cashflows_usd"][yi + 1]),
                rel_tol=1e-9,
                abs_tol=1e-4,
            )
            or abs(
                tx_cash
                - round(F(str(tx_fin["equity_cashflows_usd"][yi + 1])) * fx_y * 100)
            )
            > 500
            or abs(
                (tx_receipt_opex_lkr - round(unlev_tax_usd * fx_y * 100))
                - round(F(str(tx_fin["project_cashflows_usd"][yi + 1])) * fx_y * 100)
            )
            > 500
        ):
            raise ValueError("feedback transmission operating parity mismatch")
    for i in range(4):
        if not isclose(
            float(src_group["rows"][i]["transmission_project_cash_usd"]),
            float(tx_fin["project_cashflows_usd"][i]),
            rel_tol=1e-12,
            abs_tol=1e-6,
        ) or not isclose(
            float(src_group["rows"][i]["transmission_equity_cash_usd"]),
            float(tx_fin["equity_cashflows_usd"][i]),
            rel_tol=1e-12,
            abs_tol=1e-6,
        ):
            raise ValueError("feedback transmission vector parity mismatch")
    scope = src_group["scope"]
    pr = float(scope["common_project_rate"])
    er = float(scope["common_equity_rate"])
    project = [float(r["group_project_cash_usd"]) for r in src_group["rows"]]
    equity = [float(r["group_equity_cash_usd"]) for r in src_group["rows"]]
    if (
        any(
            not isclose(
                float(r["group_project_cash_usd"]),
                float(r["plant_project_cash_usd"])
                + float(r["transmission_project_cash_usd"]),
                rel_tol=1e-12,
                abs_tol=1e-6,
            )
            or not isclose(
                float(r["group_equity_cash_usd"]),
                float(r["plant_equity_cash_usd"])
                + float(r["transmission_equity_cash_usd"])
                + float(r["vat_bridge_interest_cash_usd"]),
                rel_tol=1e-12,
                abs_tol=1e-6,
            )
            for r in src_group["rows"]
        )
        or not isclose(
            npv(pr, project),
            float(src_group["common_rate_project_npv_usd"]),
            rel_tol=1e-12,
            abs_tol=1e-4,
        )
        or not isclose(
            npv(er, equity),
            float(src_group["common_rate_equity_npv_usd"]),
            rel_tol=1e-12,
            abs_tol=1e-4,
        )
    ):
        raise ValueError("feedback group cash projection consistency mismatch")
    baseline_project = list(project)
    baseline_equity = list(equity)
    coverage = []
    deltas = []
    for idx, (extra, tr, raw) in enumerate(zip(sr, tax_rows, annual, strict=True)):
        period = idx + 3
        fx = F(str(raw["fx_rate"]))
        j = {x["id"].split("-", 1)[1]: x["cents"] for x in extra["journals"]}
        lease = j.get("lease-payment", 0)
        restoration = j.get("restoration-settle", 0)
        note_pay = j.get("note-payment", 0)
        note_draw = j.get("note-issue", 0)
        # Tax relief from interest is financing-specific; here it occurs only
        # outside the note term, so project and equity tax savings coincide.
        if tr["current_tax_saving_cents"] and extra["note_interest_cents"]:
            raise ValueError("unallocated financing tax shield")
        p = F(-lease - restoration + tr["current_tax_saving_cents"], 100) / fx
        e = p - F(note_pay, 100) / fx
        if note_draw:
            draw_fx = fx / fx_step if idx == 0 else F(str(annual[idx - 1]["fx_rate"]))
            draw_usd = float(F(note_draw, 100) / draw_fx)
            equity[period - 1] += draw_usd
            deltas.append(
                {
                    "period": period - 1,
                    "project_cash_delta_usd": 0.0,
                    "equity_cash_delta_usd": draw_usd,
                }
            )
        project[period] += float(p)
        equity[period] += float(e)
        ds = float(raw["debt_service_total"])
        cfads_cov_usd = float(raw["cfads_coverage_usd"])
        if ds > 0:
            yr_key = float(raw["year"])
            if yr_key not in dscr_by_year or not isclose(
                cfads_cov_usd / ds,
                dscr_by_year[yr_key],
                rel_tol=1e-9,
                abs_tol=1e-6,
            ):
                raise ValueError("feedback annual cfads_coverage_usd DSCR mismatch")
        elif ds == 0 and not isclose(
            cfads_cov_usd, float(raw["cfads_usd"]), rel_tol=1e-9, abs_tol=1e-4
        ):
            raise ValueError("feedback annual cfads_coverage_usd post-debt mismatch")
        if (
            idx >= 17
            and ds == 0
            and not isclose(
                float(src_group["rows"][period]["plant_equity_cash_usd"]),
                float(raw["cf_after_debt"]),
                rel_tol=1e-12,
                abs_tol=1e-4,
            )
        ):
            raise ValueError("feedback post-debt plant equity parity mismatch")
        extra_service = float(F(lease + note_pay, 100) / fx)
        cfads = cfads_cov_usd + float(
            F(-restoration + tr["current_tax_saving_cents"], 100) / fx
        )
        # Lease treated as financing for this diagnostic ratio; don't also
        # deduct it from CFADS. Not the contractual senior-only DSCR.
        ratio = cfads / (ds + extra_service) if ds + extra_service > 0 else None
        coverage.append(
            {
                "year": extra["year"],
                "cfads_usd": cfads,
                "senior_service_usd": ds,
                "additional_service_usd": extra_service,
                "combined_cash_service_coverage": ratio,
            }
        )
        deltas.append(
            {
                "period": period,
                "project_cash_delta_usd": float(p),
                "equity_cash_delta_usd": float(e),
            }
        )
    metrics = {
        "project_npv_usd": npv(pr, project),
        "equity_npv_usd": npv(er, equity),
        "project_npv_delta_usd": npv(pr, project) - npv(pr, baseline_project),
        "equity_npv_delta_usd": npv(er, equity) - npv(er, baseline_equity),
        "min_combined_cash_service_coverage": min(
            r["combined_cash_service_coverage"]
            for r in coverage
            if r["combined_cash_service_coverage"] is not None
        ),
        "coverage": coverage,
        "valuation_deltas": deltas,
        "project_cashflows_usd": project,
        "equity_cashflows_usd": equity,
        "policy": "Supplemental scenario NPV and combined-service coverage from canonical cash vectors, not replacement of native senior DSCR, actual contractual covenant or finance eligibility.",
    }
    return {
        "schema": "dutchbay.ann_c.tax_finance_feedback.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "source_binding_sha256": base["source_binding_sha256"],
        "senior_eir": senior_eir(joint),
        "books": books,
        "metrics": metrics,
    }
