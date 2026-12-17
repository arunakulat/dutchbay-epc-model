"""Explicit synthetic ANN-C book projection, never an actual statutory ledger.

Use the bounded joint receipt for model amounts; declare the extra accounting
facts separately. Wind/BESS project owners in the source are analytical cost
centres of a single synthetic plant entity. Transmission is a separately
controlled synthetic subsidiary; neither mapping establishes legal control.
Calendar, construction settlement FX, closing FX, ownership shares, land,
component lives and tax-base fraction come from
``config/ann_c/accounting_terms.yaml`` (GWTF ARCH-01; defaults: calendar
2030–32, settlement 300, closing 300/309/318.27). Same LKR functional
currency. Ordinary owned PPE, not a concession.
"""

from dataclasses import asdict
from datetime import date
from fractions import Fraction as F
from typing import Any, Mapping

from analytics.run_manifest import config_sha256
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
from finance.project_shared_accounting import (
    ordinary_deferred_tax,
    specific_borrowing_cost,
)

POLICY = "SYNTHETIC-SLFRS18-2030-32-v1"


_YEARS_WORD = {2: "two"}  # arch01: presentation word for the default life


def _r(x: Any) -> F:
    return F(str(x))


def _minor(x: Any) -> int:
    return round(_r(x) * 100)


def _fx(cents: int, rate: F) -> int:
    return round(cents * rate)


def scenario_tax_rate(r: Mapping[str, Any]) -> F:
    """The corporate tax rate the joint run's plant finance used.

    It is the scenario YAML's ``tax.corporate_tax_rate`` as executed (#2541, owner
    17 Dec 2026: the rate comes from the scenario, never a constant in the books).
    """
    try:
        raw = r["plant_scenario_result"]["config"]["tax"]["corporate_tax_rate"]
    except (KeyError, TypeError) as exc:
        raise ValueError("scenario tax.corporate_tax_rate required") from exc
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError("scenario tax.corporate_tax_rate must be a number")
    try:
        rate = F(str(raw))
    except ValueError as exc:
        raise ValueError("scenario tax.corporate_tax_rate must be a number") from exc
    if not 0 < rate < 1:
        raise ValueError("scenario tax.corporate_tax_rate must be between 0 and 1")
    # The plant rows must have been taxed at that rate outside the holiday.
    for row in r.get("plant_annual_rows", ()):
        if not row.get("tax_holiday_applied") and row.get("taxable_income_lkr", 0) > 0:
            if abs(float(row["effective_tax_rate"]) - float(rate)) > 1e-9:
                raise ValueError(
                    "scenario tax.corporate_tax_rate disagrees with the plant run's "
                    "taxed rows"
                )
    return rate


def project_ann_c_books(r: Mapping[str, Any]) -> dict[str, Any]:
    """Execute a three-year illustrative group journal forecast.

    Explicit fixture conditions: owned transmission, formed-at-cost direct
    subsidiaries, no legal control inferred, land contract short-term elected
    exemption, all non-provision/non-fee fixture costs qualify as actual
    incurred construction costs solely for this example. The finance fee is
    assumed a separately rendered non-integral service (otherwise SLFRS 9
    EIR treatment is required); no general borrowing, no impairment trigger,
    no trade receivable remaining at year end, taxes supplied as assumptions.
    """
    if (
        r.get("schema") != "dutchbay.ann_c.joint_execution.v1"
        or r.get("finance_eligible") is not False
        or r.get("synthetic_only") is not True
        or tuple(r["package_ids"]) != tuple(range(1, 16))
        or r["input_binding_sha256"] != config_sha256(r["input_binding"])
        or r["plant_annual_rows_sha256"]
        != config_sha256({"rows": r["plant_annual_rows"]})
        or r["plant_debt_result_sha256"]
        != config_sha256({"debt": r["plant_debt_result"]})
    ):
        raise ValueError("actual bounded joint receipt required")
    tax_rate = scenario_tax_rate(r)
    terms = accounting_terms()
    cfx = terms.construction_fx
    y0, y1, y2 = terms.fixture_years
    binding = r["input_binding"]
    fund = r["funding"]
    tx = r["transmission_finance"]
    debt = r["plant_debt_result"]
    row = r["plant_annual_rows"][0]
    vat = r.get("vat_bridge")
    if (
        tx != binding.get("transmission", {}).get("finance")
        or r["spv"] != binding.get("spv")
        or vat != binding.get("vat_bridge")
        or _minor(r["plant_capex_usd"])
        != sum(_minor(v) for v in binding["plant_capex_breakdown_usd"].values())
        or _minor(row["opex_usd"]) != _minor(binding["plant_annual_opex_usd"])
        or not binding.get("funding_projection_sha256")
        or type(fund.get("register_sha256")) is not str
        or len(fund["register_sha256"]) != 64
        or fund["register_sha256"] == "0" * 64
        or any(c not in "0123456789abcdef" for c in fund["register_sha256"])
        or (
            "trial_funding_derivation" not in binding
            and fund["register_sha256"] != binding["funding_projection_sha256"]
        )
        or (
            "trial_funding_derivation" in binding
            and (
                not isinstance(binding["trial_funding_derivation"], Mapping)
                or binding["trial_funding_derivation"].get("template_sha256")
                != binding["funding_projection_sha256"]
            )
        )
        or fund["uses_cents"] != fund["senior_debt_cents"] + fund["equity_cents"]
        or fund["debt_before_idc_cents"] + fund["idc_cents"]
        != fund["senior_debt_cents"]
        or fund["gross_capex_cents"] + fund["idc_cents"] + fund["funded_dsra_cents"]
        != fund["uses_cents"]
        or fund["nonfee_capex_cents"]
        != fund["gross_capex_cents"] - fund["fee_in_capex_cents"]
        or fund["idc_cents"] != sum(cents for _, cents in fund["idc_by_year_cents"])
        or abs(fund["debt_before_idc_cents"] - _minor(debt["debt_total"])) > 1
        or abs(fund["idc_cents"] - _minor(debt["total_idc"])) > 1
        or abs(
            fund["senior_debt_cents"]
            - _minor(debt["funding"]["sources_and_uses"]["sources"]["senior_debt_usd"])
        )
        > 1
        or abs(
            fund["equity_cents"]
            - _minor(debt["funding"]["sources_and_uses"]["sources"]["equity_usd"])
        )
        > 1
    ):
        raise ValueError("source binding parity or funding conservation failed")
    if (
        debt["construction_periods"] != 2
        or [y for y, _ in fund["idc_by_year_cents"]] != [y0, y1]
        or tx["terms"]["build_year"] != y0
        or [x["year"] for x in tx["operating"]] != [y1, y2]
        or fund["funded_dsra_cents"]
        or not vat
        or vat["total_draw_lkr"] != terms.source_vat_total_draw_lkr
        or vat["total_interest_lkr"] != terms.source_vat_total_interest_lkr
        or row["bess_augmentation_capex_lkr"] != 0
        or F(str(row["fx_rate"])) != terms.fx_for(y2)
    ):
        raise ValueError("fixture-specific source scope mismatch")
    if (
        r["spv"]["external_cash_minor"] != r["spv"]["group_net_cash_minor"]
        or r["spv"]["eliminated_internal_paid_minor"]
        != r["spv"]["eliminated_internal_received_minor"]
    ):
        raise ValueError("source SPV cash conservation required")
    source = r["input_binding_sha256"]
    manifest = r["plant_run_manifest"]
    breakdown = binding["plant_capex_breakdown_usd"]
    gross = fund["gross_capex_cents"]
    qra = sum(
        _minor(breakdown[k])
        for k in ("tower_qra_provision_usd", "additional_native_qra_usd")
    )
    fee = fund["fee_in_capex_cents"]
    spent = gross - qra - fee
    if (
        spent <= 0
        or gross != _minor(r["plant_capex_usd"])
        or fee != _minor(breakdown["financing_fees_usd"])
    ):
        raise ValueError("source capital budget reconciliation failed")
    tx_equity = _fx(_minor(tx["equity_investment_usd"]), cfx)
    plant_equity = _fx(fund["equity_cents"], cfx)
    tx_parent = round(F(tx_equity) * terms.transmission_parent_share)
    parent_equity = plant_equity + tx_parent
    openings = {
        "HoldCo": (
            Posting("investment_subsidiary", plant_equity, "PlantCo"),
            Posting("investment_subsidiary", tx_parent, "TransmissionCo"),
            Posting("share_capital", -parent_equity),
        ),
        "PlantCo": (
            Posting("cash", plant_equity),
            Posting("share_capital", -plant_equity),
        ),
        "TransmissionCo": (
            Posting("cash", tx_equity),
            Posting("share_capital", -tx_equity),
        ),
    }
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
    result: list[dict[str, Any]] = []
    ledger_inputs = []
    p_native = t_native = 0
    p_debt_book = t_debt_book = 0
    p_current = t_current = 0
    plant_cip = tx_cip = 0
    p_draw = fund["debt_before_idc_cents"]
    share = terms.first_construction_year_share
    p_draws = (round(F(p_draw) * share), p_draw - round(F(p_draw) * share))
    p_spends = (round(F(spent) * share), spent - round(F(spent) * share))
    fxs = {y: terms.fx_for(y) for y in terms.fixture_years}
    sched = debt["debt_schedules"]["USD"]
    if any(any(x) for k in ("LKR", "DFI") for x in debt["debt_schedules"][k]):
        raise ValueError("USD-only debt projection required")

    def pmt(row_index: int) -> tuple[int, int]:
        return _minor(sched[row_index][0]), _minor(sched[row_index][1])

    tx_operating = tx["operating"]
    tp = [
        (
            _minor(a["scheduled_interest_usd"]),
            _minor(a["scheduled_debt_service_usd"] - a["scheduled_interest_usd"]),
        )
        for a in tx_operating
    ]
    # Convert a single source amount once, in exact minor units, using a declared
    # transaction rate. Account-specific source reference carried in each journal.
    for y in terms.fixture_years:
        j: dict[str, list[Journal]] = {e: [] for e in openings}
        rate = fxs[y]
        day = date(y, 12, 31)

        def post(
            e: str,
            key: str,
            label: str,
            *entries: tuple[str, int, str],
            _journals: dict[str, list[Journal]] = j,
            _day: date = day,
        ) -> None:
            ps = tuple(Posting(a, v, cp) for a, v, cp in entries if v)
            if not ps:
                return
            if sum(p.cents for p in ps):
                raise ValueError("unbalanced forecast journal")
            _journals[e].append(
                Journal(f"{_day.year}-{e}-{key}", _day, f"{source}:{label}", ps)
            )

        def two(e: str, key: str, label: str, dr: str, cr: str, v: int) -> None:
            if v < 0:
                raise ValueError("unexpected negative forecast posting")
            post(e, key, label, (dr, v, ""), (cr, -v, ""))

        def signed(e: str, key: str, label: str, dr: str, cr: str, v: int) -> None:
            two(e, key, label, dr if v >= 0 else cr, cr if v >= 0 else dr, abs(v))

        # Reclass all opening current debt to noncurrent internally before
        # exact closing split, so repayments and FX use one tracked balance.
        for e, v in (("PlantCo", p_current), ("TransmissionCo", t_current)):
            two(
                e,
                "undo-current",
                "opening current debt reclassification",
                "debt_current",
                "debt_noncurrent",
                v,
            )
        if y <= y1:
            i = y - y0
            draw = p_draws[i]
            cost = p_spends[i]
            idc = fund["idc_by_year_cents"][i][1]
            # Declared fixed construction settlement FX, LKR funds retained.
            two(
                "PlantCo",
                "draw",
                "forecast debt draw",
                "cash",
                "debt_noncurrent",
                _fx(draw, cfx),
            )
            p_native += draw
            p_debt_book += _fx(draw, cfx)
            two(
                "PlantCo",
                "cost",
                "incurred qualifying construction costs excluding unused QRA and bank service fee",
                "cip",
                "cash",
                _fx(cost, cfx),
            )
            plant_cip += _fx(cost, cfx)
            cap = specific_borrowing_cost(
                F(idc, 100),
                F(0),
                qualifying=True,
                expenditures_incurred=True,
                active_preparation=True,
                before_available=True,
                evidence="declared synthetic qualifying asset and active construction",
            )["capitalized_borrowing_cost"]
            idc_book = _fx(_minor(cap), rate)
            two(
                "PlantCo",
                "idc",
                "LKAS 23 qualifying specific borrowing",
                "cip",
                "debt_noncurrent",
                idc_book,
            )
            plant_cip += idc_book
            p_native += idc
            p_debt_book += idc_book
            if y == y0:
                two(
                    "PlantCo",
                    "servicefee",
                    "declared non-integral bank service, not assumed SLFRS 9 transaction cost",
                    "finance_expense",
                    "cash",
                    _fx(fee, cfx),
                )
                v = _minor(vat["total_draw_lkr"])
                two(
                    "PlantCo",
                    "vatdraw",
                    "separate LKR VAT facility",
                    "cash",
                    "vat_bridge_current",
                    v,
                )
                two(
                    "PlantCo",
                    "vatpaid",
                    "recoverable VAT is receivable not PPE",
                    "vat_receivable",
                    "cash",
                    v,
                )
            else:
                v = _minor(vat["total_draw_lkr"])
                two(
                    "PlantCo",
                    "vatrecover",
                    "declared refund received",
                    "cash",
                    "vat_receivable",
                    v,
                )
                two(
                    "PlantCo",
                    "vatrepay",
                    "VAT bridge repayment",
                    "vat_bridge_current",
                    "cash",
                    v,
                )
                two(
                    "PlantCo",
                    "vatinterest",
                    "VAT bridge nonqualifying finance cost",
                    "finance_expense",
                    "cash",
                    _minor(vat["total_interest_lkr"]),
                )
        if y == y0:
            draw = _minor(tx["debt_draw_usd"])
            idc = _minor(tx["capitalized_idc_usd"])
            cost = tx["terms"]["investment_cents"]
            two(
                "TransmissionCo",
                "draw",
                "transmission external borrowing",
                "cash",
                "debt_noncurrent",
                _fx(draw, cfx),
            )
            two(
                "TransmissionCo",
                "cost",
                "declared owned non-concession infrastructure",
                "cip",
                "cash",
                _fx(cost, cfx),
            )
            two(
                "TransmissionCo",
                "idc",
                "qualifying specific borrowing",
                "cip",
                "debt_noncurrent",
                _fx(idc, cfx),
            )
            t_native = draw + idc
            t_debt_book = _fx(t_native, cfx)
            tx_cip = _fx((cost + idc), cfx)
        if y == terms.transmission_available_year:
            two(
                "TransmissionCo",
                "available",
                f"asset available {terms.transmission_available_year}-01-01",
                "ppe_cost",
                "cip",
                tx_cip,
            )
        if y in (y1, y2):
            t = tx_operating[y - y1]
            interest, principal = tp[y - y1]
            if principal > t_native:
                raise ValueError("transmission principal exceeds outstanding debt")
            t_native -= principal
            payment = _fx(principal, rate)
            t_debt_book -= payment
            two(
                "TransmissionCo",
                "receipt",
                "declared external service performance satisfied",
                "cash",
                "revenue",
                _fx(_minor(t["receipt_usd"]), rate),
            )
            two(
                "TransmissionCo",
                "opex",
                "external consumed service",
                "operating_expense",
                "cash",
                _fx(_minor(t["opex_usd"]), rate),
            )
            two(
                "TransmissionCo",
                "interest",
                "source contractual interest",
                "finance_expense",
                "cash",
                _fx(interest, rate),
            )
            two(
                "TransmissionCo",
                "principal",
                "source contractual principal",
                "debt_noncurrent",
                "cash",
                payment,
            )
            two(
                "TransmissionCo",
                "tax",
                "declared current tax paid; not statutory assessment",
                "current_tax",
                "cash",
                _fx(_minor(t["levered_cash_tax_usd"]), rate),
            )
            # Synthetic straight-line useful life (config), no residual, explicit
            # tax basis equal to carrying amount here, not inferred from the annuity.
            c = AssetComponent(
                "tx",
                "tx",
                "owned infrastructure",
                date(y0, 1, 1),
                date(terms.transmission_available_year, 1, 1),
                date(terms.transmission_end_year, 1, 1),
                F(tx_cip, 100),
                F(0),
                f"synthetic {_YEARS_WORD.get(terms.transmission_life_years, terms.transmission_life_years)}-year useful life",
            )
            dep = _minor(
                c.depreciation_to(date(y + 1, 1, 1)) - c.depreciation_to(date(y, 1, 1))
            )
            two(
                "TransmissionCo",
                "dep",
                "LKAS 16 component depreciation",
                "depreciation",
                "accumulated_depreciation",
                dep,
            )
        if y == terms.plant_available_year:
            # Explicit synthetic components and commissioning. Land is not depreciated;
            # BESS and wind use different lives. Construction budget is not book cost.
            two(
                "PlantCo",
                "available",
                f"plant available {terms.plant_available_year}-01-01",
                "ppe_cost",
                "cip",
                plant_cip,
            )
            land = terms.land_purchase_lkr * 100 + sum(
                _fx(_minor(z["escalation_usd"]), cfx)
                for z in binding["broad_risk"]["rows"]
                if z["line_id"] == "purchase"
            )
            bess_cost = _fx(_minor(breakdown["bess_usd"]), cfx) + sum(
                _fx(_minor(z[k]), cfx)
                for z in binding["broad_risk"]["rows"]
                if z["package"] == 6
                for k in ("escalation_usd", "qra_usd")
                if k == "escalation_usd"
            )
            wind = plant_cip - land - bess_cost
            if wind <= 0:
                raise ValueError("component partition mismatch")
            components = (
                AssetComponent(
                    "wind",
                    "plant",
                    "wind",
                    date(y0, 1, 1),
                    date(terms.plant_available_year, 1, 1),
                    date(terms.wind_end_year, 1, 1),
                    F(wind, 100),
                    F(0),
                    f"synthetic {terms.wind_life_years}-year useful life",
                ),
                AssetComponent(
                    "bess",
                    "plant",
                    "bess",
                    date(y0, 1, 1),
                    date(terms.plant_available_year, 1, 1),
                    date(terms.bess_end_year, 1, 1),
                    F(bess_cost, 100),
                    F(0),
                    f"synthetic {terms.bess_life_years}-year useful life",
                ),
            )
            dep = sum(
                _minor(c.depreciation_to(date(terms.plant_available_year + 1, 1, 1)))
                for c in components
            )
            two(
                "PlantCo",
                "dep",
                "component depreciation, land excluded",
                "depreciation",
                "accumulated_depreciation",
                dep,
            )
            # Explicit fixture temporary difference: tax bases are synthetic
            # cost less 10% depreciation on depreciable components, no initial
            # recognition exception asserted for actual project.
            carrying = plant_cip - dep
            tax_base = land + round(
                F(plant_cip - land) * (1 - terms.tax_depreciation_rate)
            )
            dt = ordinary_deferred_tax(
                F(carrying, 100),
                F(tax_base, 100),
                tax_rate,
                exception_review="synthetic ordinary asset difference, no initial exception",
                asset_recovery_probable=True,
                recovery_evidence="synthetic taxable profit assumption",
            )
            p_dtl = _minor(dt["deferred_tax_liability"])
            dta = _minor(dt["deferred_tax_asset"])
            two(
                "PlantCo",
                "dtl",
                "LKAS 12 declared temporary difference",
                "deferred_tax",
                "deferred_tax_liability",
                p_dtl,
            )
            two(
                "PlantCo",
                "dta",
                "LKAS 12 declared probable recovery",
                "deferred_tax_asset",
                "deferred_tax",
                dta,
            )
            revenue = _minor(row["revenue_lkr"])
            opex = _minor(row["opex_lkr"])
            ded = _minor(row["total_statutory_deductions_lkr"])
            tax = _minor(row["tax_lkr"])
            two(
                "PlantCo",
                "revenue",
                "canonical year 1 external revenue; fixture collection and performance coincide",
                "cash",
                "revenue",
                revenue,
            )
            two(
                "PlantCo",
                "opex",
                "canonical year 1 consumed OPEX; declared short-term lease exemption",
                "operating_expense",
                "cash",
                opex + ded,
            )
            two(
                "PlantCo",
                "tax",
                "declared model current tax paid; no actual eligibility",
                "current_tax",
                "cash",
                tax,
            )
            interest = sum(pmt(i)[0] for i in (2, 3))
            principal = sum(pmt(i)[1] for i in (2, 3))
            p_native -= principal
            payment = _fx(principal, rate)
            p_debt_book -= payment
            two(
                "PlantCo",
                "interest",
                f"source bridge and first operating interest, paid {y2}",
                "finance_expense",
                "cash",
                _fx(interest, rate),
            )
            two(
                "PlantCo",
                "principal",
                "source bridge and first operating principal",
                "debt_noncurrent",
                "cash",
                payment,
            )
            # Synthetic intercompany consumed service at cost, unpaid at period end.
            # It exercises SLFRS10 B86 reciprocal receivable/payable and P&L elimination.
            charge = terms.intercompany_service_cents
            post(
                "PlantCo",
                "service",
                "declared separate internal service consumed",
                ("interco_service_expense", charge, "TransmissionCo"),
                ("interco_payable_current", -charge, "TransmissionCo"),
            )
            post(
                "TransmissionCo",
                "service",
                "same declared internal service",
                ("interco_receivable_current", charge, "PlantCo"),
                ("interco_service_revenue", -charge, "PlantCo"),
            )
        # LKAS 21 closing retranslation of USD loan, FX in financing P&L;
        # no automatic capitalisation of FX differences.
        for e, native, book in (
            ("PlantCo", p_native, p_debt_book),
            ("TransmissionCo", t_native, t_debt_book),
        ):
            target = _fx(native, rate)
            signed(
                e,
                "fx",
                "closing monetary liability retranslation",
                "fx_financing",
                "debt_noncurrent",
                target - book,
            )
        p_debt_book = _fx(p_native, rate)
        t_debt_book = _fx(t_native, rate)
        p_next = (
            0 if y == y0 else sum(pmt(i)[1] for i in (2, 3)) if y == y1 else pmt(4)[1]
        )
        t_next = tp[0][1] if y == y0 else tp[1][1] if y == y1 else t_native
        p_current = _fx(min(p_next, p_native), rate)
        t_current = _fx(min(t_next, t_native), rate)
        for e, v in (("PlantCo", p_current), ("TransmissionCo", t_current)):
            two(
                e,
                "current",
                "declared contractual principal due within 12 months",
                "debt_noncurrent",
                "debt_current",
                v,
            )
        books = tuple(
            EntityBook(
                e,
                "LKR",
                POLICY,
                tuple(openings[e]),
                tuple(j[e]),
                f"{source}:formed opening or prior exact closing",
            )
            for e in sorted(openings)
        )
        scope = ConsolidationScope("HoldCo", subs, y, POLICY, source)
        current = consolidate(scope, books)
        if (
            result
            and current["opening_group"]["balance_sheet"]
            != result[-1]["group"]["balance_sheet"]
        ):
            raise ValueError("comparative opening does not equal prior close")
        result.append(current)
        ledger_inputs.append(
            {"scope": asdict(scope), "books": [asdict(x) for x in books]}
        )
        openings = {
            e: tuple(Posting(**v) for v in values)
            for e, values in current["closing_books"].items()
        }
    return {
        "schema": "dutchbay.ann_c.accounting_fixture.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "source_binding_sha256": source,
        "source_run_manifest": manifest,
        "source_run_receipt_sha256": config_sha256(dict(r)),
        "statutory_tax_rate": str(tax_rate),
        "years": result,
        "ledger_inputs": ledger_inputs,
        "book_policy": {
            "entity_structure": "synthetic HoldCo controls PlantCo 100% and TransmissionCo 80%; analytical BESS owners are not separate legal entities in this example",
            "forecast_cost": "non-fee/non-QRA modeled budget explicitly assumed incurred qualifying construction; unused QRA not recognized; no actual book evidence",
            "capex_budget_usd_cents": gross,
            "unspent_contingency_usd_cents": qra,
            "nonintegral_service_fee_usd_cents": fee,
            "assumed_incurred_construction_usd_cents": spent,
            "construction_settlement_fx_lkr_per_usd": str(cfx),
            "closing_fx": "; ".join(
                f"{k}: {float(v):.2f} LKR/USD" for k, v in fxs.items()
            ),
            "debt": "source USD schedule, exact LKR retranslation and contractual current split; synthetic fee assumed non-integral; other cases need SLFRS9 EIR",
            "leases": "synthetic annual short-term contract and exemption elected; longer term requires existing ROU and liability schedule",
            "tax": "model current tax treated only as declared forecast expense/payment, ordinary hypothetical tax base and "
            f"{float(tax_rate * 100):g}% (scenario tax.corporate_tax_rate) reversal rate; no statutory eligibility",
            "transmission": "hypothetical owned PPE; concession, grantor rights and financial asset recognition not assessed",
            "cash": "all external operating revenue and costs settle within the period; no residual trade receivables or assumed ECL on settled balances",
            "oci": "no OCI event in fixture; separate ledger supports explicit recognized OCI",
            "consolidation": "direct formed-at-cost control assumed throughout; internal consumed-service example eliminated; no inferred intercompany asset sale, dividend or goodwill",
        },
        "limitations": "Synthetic forecast only, not statutory accounts of any project entity. Actual entity control and complete recognized opening books, contractual rights, tax bases, EIR, lease, ECL, impairment, decommissioning and disclosure evidence are prerequisites. No model KPI mutation or legal/tax compliance assertion.",
    }
