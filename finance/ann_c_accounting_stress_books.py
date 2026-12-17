"""Consolidate separate restoration, lease and discounted-note scenarios.

Use actual base journals, not an additive KPI balance plug. Separate impairment
sensitivity remains at its assessment date, without subsequent-life assumptions.
"""

from copy import deepcopy
from fractions import Fraction as F
from typing import Any, Mapping

from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_risk import SyntheticAccountingStress, stress_schedules
from finance.ann_c_accounting_terms import accounting_terms
from finance.ann_c_statement_schedules import statement_schedules
from finance.group_financial_statements import replay_statement_ledger

_TERMS = accounting_terms()


def verify_stress_replay(base: Mapping[str, Any], stress: Mapping[str, Any]) -> None:
    """Verify bounded stress schedules match an independent replay of initial base books."""
    if (
        base.get("schema") != "dutchbay.ann_c.lifecycle_books.v1"
        or stress.get("schema") != "dutchbay.ann_c.accounting_stress.v1"
        or base.get("finance_eligible") is not False
        or stress.get("finance_eligible") is not False
        or base.get("synthetic_only") is not True
        or stress.get("synthetic_only") is not True
        or base["source_binding_sha256"] != stress["source_binding_sha256"]
        or base["initial_ledger_sha256"] != stress["source_ledger_sha256"]
        or base["initial_ledger_sha256"]
        != config_sha256({"ledger_inputs": base["ledger_inputs"][:3]})
    ):
        raise ValueError("matching bounded accounting subjects required")
    terms_raw = dict(stress["terms"])
    for k in (
        "restoration_rate",
        "revised_rate",
        "lease_rate",
        "debt_coupon",
        "debt_eir",
        "cgu_viu_fraction",
        "cgu_fvlcd_fraction",
        "tax_rate",
    ):
        terms_raw[k] = F(terms_raw[k])
    initial = {
        **base,
        "schema": "dutchbay.ann_c.accounting_fixture.v1",
        "years": base["years"][:3],
        "ledger_inputs": base["ledger_inputs"][:3],
    }
    if config_sha256(
        stress_schedules(initial, SyntheticAccountingStress(**terms_raw))
    ) != config_sha256(stress):
        raise ValueError("stress schedule replay mismatch")


def consolidated_stress_books(
    base: Mapping[str, Any], stress: Mapping[str, Any]
) -> dict[str, Any]:
    """Project consolidated contractual stress entity books from base lifecycle books."""
    verify_stress_replay(base, stress)
    years = deepcopy(base["years"][:2])
    ledgers = deepcopy(base["ledger_inputs"][:2])
    opening = years[-1]["closing_books"]
    prior_s = years[-1]["group"]["balance_sheet"]
    current_lease = current_provision = current_note = 0
    cash = 0
    yearly = []
    terms = stress["terms"]
    for original, extra in zip(base["ledger_inputs"][2:], stress["rows"], strict=True):
        ledger = deepcopy(original)
        year = ledger["scope"]["year"]
        if year != extra["year"]:
            raise ValueError("stress year mismatch")
        for book in ledger["books"]:
            book["opening"] = deepcopy(opening[book["entity_id"]])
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
            _year: int = year,
        ) -> None:
            if not v:
                return
            if type(v) is not int or v < 0:
                raise ValueError("exact positive journal cents required")
            _j.append(
                {
                    "journal_id": f"{_year}-PlantCo-stress-{key}",
                    "day": f"{_year}-12-31",
                    "source": f'{stress["terms_sha256"]}:synthetic additional contract {key}',
                    "postings": (
                        {"account": dr, "cents": v, "counterparty": ""},
                        {"account": cr, "cents": -v, "counterparty": ""},
                    ),
                }
            )

        for key, a, b, v in (
            ("undo-lease", "lease_current", "lease_noncurrent", current_lease),
            (
                "undo-provision",
                "provision_current",
                "provision_noncurrent",
                current_provision,
            ),
            (
                "undo-note",
                "other_current_liabilities",
                "other_noncurrent_liabilities",
                current_note,
            ),
        ):
            post(key, a, b, v)
        mapping = {
            "restoration_ppe": "ppe_cost",
            "restoration_provision": "provision_noncurrent",
            "rou_asset": "rou_cost",
            "lease_liability": "lease_noncurrent",
            "note_liability": "other_noncurrent_liabilities",
            "finance_expense": "finance_expense",
            "depreciation": "depreciation",
            "cash": "cash",
        }
        for j in extra["journals"]:
            key = j["id"].split("-", 1)[1]
            dr = mapping[j["debit"]]
            cr = mapping[j["credit"]]
            v = j["cents"]
            if key in ("restoration-depreciation", "restoration-rounding"):
                if dr == "depreciation":
                    cr = "accumulated_depreciation"
                else:
                    dr = "accumulated_depreciation"
            if key == "rou-depreciation":
                dr = "rou_depreciation"
                cr = "rou_accumulated_depreciation"
            if key == "lease-payment":
                interest = extra["lease_interest_cents"]
                if not 0 <= interest <= v:
                    raise ValueError("lease cash split mismatch")
                post("lease-interest-paid", dr, cr, interest)
                post("lease-principal-paid", dr, cr, v - interest)
            elif key == "note-payment":
                coupon = round(
                    F(terms["debt_face_lkr"]) * F(terms["debt_coupon"]) * 100
                )
                if coupon > v:
                    raise ValueError("note coupon exceeds payment")
                post("note-coupon-paid", dr, cr, coupon)
                post("note-principal-paid", dr, cr, v - coupon)
            else:
                post(key, dr, cr, v)
        current_lease = extra["lease_current_cents"]
        current_provision = (
            extra["restoration_closing_cents"]
            if year == _TERMS.final_operating_year - 1
            else 0
        )
        current_note = (
            extra["note_closing_cents"] if year == _TERMS.note_maturity_year - 1 else 0
        )
        post("current-lease", "lease_noncurrent", "lease_current", current_lease)
        post(
            "current-provision",
            "provision_noncurrent",
            "provision_current",
            current_provision,
        )
        post(
            "current-note",
            "other_noncurrent_liabilities",
            "other_current_liabilities",
            current_note,
        )
        result = replay_statement_ledger(ledger)
        b = result["group"]["balance_sheet"]
        p = result["group"]["income_statement"]
        if (
            result["opening_group"]["balance_sheet"] != prior_s
            or b["balance_check_cents"]
        ):
            raise ValueError("stress consolidated opening mismatch")
        base_y = next(x for x in base["years"] if x["scope"]["year"] == year)
        bb = base_y["group"]["balance_sheet"]
        if (
            b["current_assets"]["cash"] - bb["current_assets"]["cash"]
            != extra["incremental_cash_cents"]
            or b["current_liabilities"]["lease_current"]
            + b["noncurrent_liabilities"]["lease_noncurrent"]
            != extra["lease_closing_cents"]
            or b["current_liabilities"]["provision_current"]
            + b["noncurrent_liabilities"]["provision_noncurrent"]
            != extra["restoration_closing_cents"]
            or b["current_liabilities"]["other_current_liabilities"]
            + b["noncurrent_liabilities"]["other_noncurrent_liabilities"]
            != extra["note_closing_cents"]
        ):
            raise ValueError("stress and consolidated ledger parity mismatch")
        cash = extra["incremental_cash_cents"]
        prior_s = b
        opening = result["closing_books"]
        years.append(result)
        ledgers.append(ledger)
        yearly.append(
            {
                "year": year,
                "incremental_cash_cents": cash,
                "group_profit_cents": p["profit_cents"],
                "group_equity_cents": b["total_equity_cents"],
                "restoration_provision_cents": extra["restoration_closing_cents"],
                "lease_liability_cents": extra["lease_closing_cents"],
                "note_liability_cents": extra["note_closing_cents"],
            }
        )
    r = {
        **base,
        "schema": "dutchbay.ann_c.stress_books.v1",
        "years": years,
        "ledger_inputs": ledgers,
        "stress_terms_sha256": stress["terms_sha256"],
        "stress_years": yearly,
        "stress_policy": "Additional synthetic contracts: restoration cost model, lease, discounted note; no incremental tax base or tax relief assumed, existing tax journals unchanged. Note shown in other financial liabilities with separate notes; not senior covenant debt. Impairment remains a separate sensitivity.",
    }
    r["statement_schedules"] = statement_schedules(r)
    return r


def impairment_snapshot(
    base: Mapping[str, Any], stress: Mapping[str, Any]
) -> dict[str, Any]:
    """Exact separate impairment case at the plant's first operating year end."""
    year = _TERMS.plant_available_year
    if (
        base["source_binding_sha256"] != stress["source_binding_sha256"]
        or base["initial_ledger_sha256"] != stress["source_ledger_sha256"]
    ):
        raise ValueError("impairment source mismatch")
    i = stress["impairment"]
    ledger = deepcopy(base["ledger_inputs"][2])
    plant = next(b for b in ledger["books"] if b["entity_id"] == "PlantCo")
    # Direct cost-model write-down is an explicit presentation assumption.
    # It is not an alteration of the baseline component ledger.
    additions = []
    for key, dr, cr, v in (
        ("impairment", "impairment", "ppe_cost", i["loss_cents"]),
        (
            "tax-release",
            "deferred_tax_liability",
            "deferred_tax",
            i["tax_credit_cents"],
        ),
    ):
        if v:
            if type(v) is not int or v < 0:
                raise ValueError("invalid impairment adjustment")
            additions.append(
                {
                    "journal_id": f"{year}-PlantCo-" + key,
                    "day": f"{year}-12-31",
                    "source": stress["terms_sha256"]
                    + ":separate impairment sensitivity",
                    "postings": (
                        {"account": dr, "cents": v, "counterparty": ""},
                        {"account": cr, "cents": -v, "counterparty": ""},
                    ),
                }
            )
    plant["journals"] = list(plant["journals"]) + additions
    result = replay_statement_ledger(ledger)
    old = base["years"][2]["group"]
    new = result["group"]
    if (
        old["income_statement"]["profit_cents"]
        - new["income_statement"]["profit_cents"]
        != i["after_tax_loss_cents"]
        or old["balance_sheet"]["total_equity_cents"]
        - new["balance_sheet"]["total_equity_cents"]
        != i["after_tax_loss_cents"]
        or new["balance_sheet"]["balance_check_cents"]
    ):
        raise ValueError("impairment statement parity mismatch")
    return {
        "year": year,
        "ledger": ledger,
        "statements": result,
        "after_tax_loss_cents": i["after_tax_loss_cents"],
        "limitations": "Separate assessment-date scenario, no subsequent depreciation forecast or inferred actual CGU valuation.",
    }
