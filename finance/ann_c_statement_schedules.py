"""Exact ledger-derived additional statements for the held ANN-C forecast.

Explicitly scoped to the existing three-year synthetic accounting fixture.
No legal classification or production recognition inferred from model KPIs.
"""

from collections import defaultdict
from typing import Any, Mapping

from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_terms import accounting_terms
from finance.group_financial_statements import PL, replay_statement_ledger

# Each cash journal must match its declared economic event AND opposing account.
# The prior private SYN-08 schedule is the comparison oracle, not an authority.
CASH_RULES = {
    "draw": ("financing", "senior_borrowing", "debt_noncurrent", 1),
    "cost": ("investing", "construction_payments", "cip", -1),
    "servicefee": ("financing", "bank_service_fee", "finance_expense", -1),
    "vatdraw": ("financing", "vat_bridge_draw", "vat_bridge_current", 1),
    "vatpaid": ("operating", "vat_paid", "vat_receivable", -1),
    "vatrecover": ("operating", "vat_recovered", "vat_receivable", 1),
    "vatrepay": ("financing", "vat_bridge_repayment", "vat_bridge_current", -1),
    "vatinterest": ("financing", "interest_paid", "finance_expense", -1),
    "receipt": ("operating", "external_receipts", "revenue", 1),
    "revenue": ("operating", "external_receipts", "revenue", 1),
    "opex": ("operating", "operating_payments", "operating_expense", -1),
    "interest": ("financing", "interest_paid", "finance_expense", -1),
    "principal": ("financing", "senior_principal_paid", "debt_noncurrent", -1),
    "tax": ("operating", "income_tax_paid", "current_tax", -1),
    "taxstress-current-relief": (
        "operating",
        "incremental_current_tax_relief",
        "current_tax",
        1,
    ),
    "bess-augment": ("investing", "bess_augmentation", "ppe_cost", -1),
    "bess-replace": ("investing", "bess_replacement", "ppe_cost", -1),
    "stress-note-issue": (
        "financing",
        "discounted_note_proceeds",
        "other_noncurrent_liabilities",
        1,
    ),
    "stress-note-coupon-paid": (
        "financing",
        "note_coupon_paid",
        "other_noncurrent_liabilities",
        -1,
    ),
    "stress-note-principal-paid": (
        "financing",
        "note_principal_paid",
        "other_noncurrent_liabilities",
        -1,
    ),
    "stress-lease-interest-paid": (
        "financing",
        "lease_interest_paid",
        "lease_noncurrent",
        -1,
    ),
    "stress-lease-principal-paid": (
        "financing",
        "lease_principal_paid",
        "lease_noncurrent",
        -1,
    ),
    "stress-restoration-settle": (
        "operating",
        "restoration_settlement",
        "provision_noncurrent",
        -1,
    ),
}
POLICY = (
    "Synthetic direct method; interest paid financing; VAT working capital operating; "
    "separately rendered bank service provisionally financing, subject to nature review. "
    "Pre-period subscriptions in opening cash; no cash FX, restricted cash or new recognition."
)


def statement_schedules(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Recompute from source journals and exact replay, never from valuation cash."""
    if (
        payload.get("synthetic_only") is not True
        or payload.get("finance_eligible") is not False
        or payload.get("schema")
        not in (
            "dutchbay.ann_c.accounting_fixture.v1",
            "dutchbay.ann_c.lifecycle_books.v1",
            "dutchbay.ann_c.stress_books.v1",
            "dutchbay.ann_c.impairment_books.v1",
            "dutchbay.ann_c.tax_stress_books.v1",
        )
    ):
        raise ValueError("bounded ANN synthetic books required")
    years = payload["years"]
    ledgers = payload["ledger_inputs"]
    terms = accounting_terms()
    expected = list(
        range(
            terms.build_year,
            (
                terms.wind_end_year
                if payload["schema"]
                in (
                    "dutchbay.ann_c.lifecycle_books.v1",
                    "dutchbay.ann_c.stress_books.v1",
                    "dutchbay.ann_c.impairment_books.v1",
                    "dutchbay.ann_c.tax_stress_books.v1",
                )
                else terms.fixture_years[-1] + 1
            ),
        )
    )
    if (
        len(years) != len(expected)
        or len(ledgers) != len(expected)
        or [y["scope"]["year"] for y in years] != expected
    ):
        raise ValueError("closed fixture year population required")
    rows: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    equity: list[dict[str, Any]] = []
    prior = None
    for ledger, year in zip(ledgers, years, strict=True):
        if config_sha256(replay_statement_ledger(ledger)) != config_sha256(year):
            raise ValueError("source ledger replay mismatch")
        yr = year["scope"]["year"]
        op = year["opening_group"]["balance_sheet"]
        cl = year["group"]["balance_sheet"]
        pl = year["group"]["income_statement"]
        if prior is not None and prior != op:
            raise ValueError("opening statement mismatch")
        prior = cl
        if any(
            x[cat][k]
            for x in (op, cl)
            for cat, k in (
                ("current_assets", "restricted_cash_current"),
                ("noncurrent_assets", "restricted_cash_noncurrent"),
            )
        ):
            raise ValueError("restricted cash classification not qualified")
        totals = dict.fromkeys(("operating", "investing", "financing"), 0)
        lines: dict[str, int] = defaultdict(int)
        adjustments: dict[str, int] = defaultdict(int)
        profit_sum = 0
        debt_moves: dict[str, int] = defaultdict(int)
        for book in ledger["books"]:
            for journal in book["journals"]:
                ps = journal["postings"]
                key = journal["journal_id"].split("-", 2)[-1]
                if not journal["journal_id"].startswith(f'{yr}-{book["entity_id"]}-'):
                    raise ValueError("unrecognized journal subject")
                profit = -sum(p["cents"] for p in ps if p["account"] in PL)
                profit_sum += profit
                cp = [p for p in ps if p["account"] == "cash"]
                operating_cash = 0
                if cp:
                    if key not in CASH_RULES or len(cp) != 1 or len(ps) != 2:
                        raise ValueError("unclassified cash journal")
                    cat, line, opposing, sign = CASH_RULES[key]
                    amount = cp[0]["cents"]
                    other = next(p for p in ps if p["account"] != "cash")
                    if (
                        amount * sign <= 0
                        or other["account"] != opposing
                        or other["cents"] != -amount
                        or any(p["counterparty"] for p in ps)
                    ):
                        raise ValueError("cash classification subject mismatch")
                    totals[cat] += amount
                    lines[line] += amount
                    operating_cash = amount if cat == "operating" else 0
                    details.append(
                        {
                            "year": yr,
                            "entity": book["entity_id"],
                            "journal_id": journal["journal_id"],
                            "category": cat,
                            "line": line,
                            "cash_cents": amount,
                        }
                    )
                adjustments[key] += operating_cash - profit
                change = -sum(
                    p["cents"]
                    for p in ps
                    if p["account"] in ("debt_current", "debt_noncurrent")
                )
                if change:
                    if key not in ("draw", "principal", "idc", "fx"):
                        raise ValueError("unclassified debt movement")
                    debt_moves[key] += change
        opening = op["current_assets"]["cash"]
        closing = cl["current_assets"]["cash"]
        net = sum(totals.values())
        if (
            opening + net != closing
            or profit_sum != pl["profit_cents"]
            or profit_sum + sum(adjustments.values()) != totals["operating"]
        ):
            raise ValueError("cash/profit reconciliation mismatch")

        def debt(x: Mapping[str, Any]) -> int:
            current = x["current_liabilities"]["debt_current"]
            noncurrent = x["noncurrent_liabilities"]["debt_noncurrent"]
            if type(current) is not int or type(noncurrent) is not int:
                raise ValueError("exact integer debt balances required")
            return current + noncurrent

        if (
            debt(op) + sum(debt_moves.values()) != debt(cl)
            or debt_moves["draw"] != lines["senior_borrowing"]
            or debt_moves["principal"] != lines["senior_principal_paid"]
        ):
            raise ValueError("senior debt cash/noncash reconciliation mismatch")
        if (
            op["current_liabilities"]["vat_bridge_current"]
            + lines["vat_bridge_draw"]
            + lines["vat_bridge_repayment"]
            != cl["current_liabilities"]["vat_bridge_current"]
        ):
            raise ValueError("VAT bridge reconciliation mismatch")
        rows.append(
            {
                "year": yr,
                "opening_cash_cents": opening,
                **{k + "_cents": v for k, v in totals.items()},
                "net_change_cents": net,
                "closing_cash_cents": closing,
                "difference_cents": 0,
                "cash_lines_cents": dict(lines),
                "profit_cents": profit_sum,
                "operating_bridge_cents": {
                    k: v for k, v in sorted(adjustments.items()) if v
                },
                "senior_debt": {
                    "opening_cents": debt(op),
                    "draw_cents": debt_moves["draw"],
                    "repayment_cents": debt_moves["principal"],
                    "capitalized_idc_cents": debt_moves["idc"],
                    "fx_cents": debt_moves["fx"],
                    "closing_cents": debt(cl),
                },
            }
        )
        e = {
            "year": yr,
            "opening_parent_capital_cents": op["share_capital_cents"],
            "opening_retained_cents": op["retained_earnings_cents"],
            "opening_oci_cents": op["oci_reserve_cents"],
            "opening_nci_cents": op["nci_cents"],
            "parent_profit_cents": pl["profit_attributable_to_parent_cents"],
            "parent_oci_cents": pl["comprehensive_income_parent_cents"]
            - pl["profit_attributable_to_parent_cents"],
            "nci_comprehensive_cents": pl["comprehensive_income_nci_cents"],
            "closing_parent_capital_cents": cl["share_capital_cents"],
            "closing_retained_cents": cl["retained_earnings_cents"],
            "closing_oci_cents": cl["oci_reserve_cents"],
            "closing_nci_cents": cl["nci_cents"],
        }
        if (
            e["opening_parent_capital_cents"] != e["closing_parent_capital_cents"]
            or e["opening_retained_cents"] + e["parent_profit_cents"]
            != e["closing_retained_cents"]
            or e["opening_oci_cents"] + e["parent_oci_cents"] != e["closing_oci_cents"]
            or e["opening_nci_cents"] + e["nci_comprehensive_cents"]
            != e["closing_nci_cents"]
        ):
            raise ValueError("equity component reconciliation mismatch")
        equity.append(e)
    return {
        "schema": "dutchbay.ann_c.statement_schedules.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "source_binding_sha256": payload["source_binding_sha256"],
        "source_ledger_sha256": config_sha256({"ledger_inputs": ledgers}),
        "policy": POLICY,
        "cashflow": rows,
        "cash_journal_lines": details,
        "equity": equity,
    }
