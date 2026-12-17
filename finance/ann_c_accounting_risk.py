"""Held incremental accounting stress schedules, not actual contractual facts.

Reuse exact existing accounting oracles. The 20-year incremental ledger is
separate from the canonical plant funding and existing three-year books.
"""

from dataclasses import asdict, dataclass, replace
from fractions import Fraction as F
from typing import Any, Mapping

from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_terms import accounting_terms
from finance.ann_c_statement_schedules import statement_schedules
from finance.project_accounting_schedules import (
    FixedPayment,
    amortised_cost,
    lease_schedule,
    present_value,
)
from finance.project_shared_accounting import (
    impairment_loss,
    ordinary_deferred_tax,
    restoration_initial,
)

_TERMS = accounting_terms()
_WORDS = {20: "twenty"}  # arch01: presentation word for the default horizon
_D = _TERMS.stress_defaults


@dataclass(frozen=True)
class SyntheticAccountingStress:
    """Bounded synthetic contractual accounting stress assumptions for ANN-C trials.

    Defaults come from ``config/ann_c/accounting_terms.yaml`` (GWTF ARCH-01).
    """

    restoration_terminal_lkr: int = _D["restoration_terminal_lkr"]
    restoration_rate: F = _D["restoration_rate"]
    revised_terminal_lkr: int = _D["revised_terminal_lkr"]
    revised_rate: F = _D["revised_rate"]
    revision_year: int = _D["revision_year"]
    annual_additional_lease_lkr: int = _D["annual_additional_lease_lkr"]
    lease_rate: F = _D["lease_rate"]
    debt_face_lkr: int = _D["debt_face_lkr"]
    debt_coupon: F = _D["debt_coupon"]
    debt_eir: F = _D["debt_eir"]
    cgu_viu_fraction: F = _D["cgu_viu_fraction"]
    cgu_fvlcd_fraction: F = _D["cgu_fvlcd_fraction"]
    #: ``None`` takes the scenario's ``tax.corporate_tax_rate``, the rate the books'
    #: deferred tax uses. A stated rate must equal it.
    tax_rate: F | None = None


def check_stress_terms(terms: SyntheticAccountingStress) -> None:
    """Refuse stress terms the incremental schedules cannot book."""
    if type(terms) is not SyntheticAccountingStress:
        raise ValueError("exact synthetic stress terms required")
    for v in (
        terms.restoration_terminal_lkr,
        terms.revised_terminal_lkr,
        terms.annual_additional_lease_lkr,
        terms.debt_face_lkr,
    ):
        if type(v) is not int or v <= 0:
            raise ValueError("positive integer LKR required")
    for ratio in (
        terms.restoration_rate,
        terms.revised_rate,
        terms.lease_rate,
        terms.debt_coupon,
        terms.debt_eir,
        terms.cgu_viu_fraction,
        terms.cgu_fvlcd_fraction,
        *(() if terms.tax_rate is None else (terms.tax_rate,)),
    ):
        if type(ratio) is not F or not 0 < ratio < 1:
            raise ValueError("explicit positive rational rate below one required")
    if (
        type(terms.revision_year) is not int
        or not _TERMS.plant_available_year
        <= terms.revision_year
        < _TERMS.final_operating_year
        or terms.debt_eir <= terms.debt_coupon
    ):
        raise ValueError("revision and discounted note terms required")


def stress_schedules(
    books: Mapping[str, Any], terms: SyntheticAccountingStress
) -> dict[str, Any]:
    """Full operating-life incremental recognition schedule with exact-cent journals.

    The horizon runs from the plant's first operating year to its final one,
    both from ``config/ann_c/accounting_terms.yaml``.
    """
    base = statement_schedules(books)
    check_stress_terms(terms)
    if "statutory_tax_rate" not in books:
        raise ValueError("books must record the scenario tax rate")
    scenario_rate = F(books["statutory_tax_rate"])
    if terms.tax_rate is not None and terms.tax_rate != scenario_rate:
        raise ValueError(
            "stress tax rate must equal the scenario's tax.corporate_tax_rate "
            f"({scenario_rate}) that the books' deferred tax uses"
        )
    terms = replace(terms, tax_rate=scenario_rate)
    tax_rate = scenario_rate

    def cents(v: F) -> int:
        return round(v * 100)

    def pv(amount: int, rate: F, n: int) -> F:
        return restoration_initial(
            F(amount),
            rate,
            n,
            obligation_confirmed=True,
            probable=True,
            evidence="declared synthetic site obligation, not actual EIA cost",
        )

    first, final = _TERMS.plant_available_year, _TERMS.final_operating_year
    end = _TERMS.wind_end_year
    horizon = range(first, end)
    initial = pv(terms.restoration_terminal_lkr, terms.restoration_rate, len(horizon))
    liability = initial
    asset = initial
    rate = terms.restoration_rate
    lease_p = tuple(
        FixedPayment(y, F(terms.annual_additional_lease_lkr)) for y in horizon
    )
    lease = lease_schedule(
        lease_p,
        terms.lease_rate,
        prepaid=F(0),
        incentives=F(0),
        initial_direct_cost=F(0),
        restoration=F(0),
        source="additional independently identified synthetic site; not substitution for existing rent",
        control_confirmed=True,
        term_confirmed=True,
    )
    debt_p = tuple(
        FixedPayment(
            y,
            F(terms.debt_face_lkr) * terms.debt_coupon
            + (terms.debt_face_lkr if y == _TERMS.note_maturity_year else 0),
        )
        for y in range(first, _TERMS.note_maturity_year + 1)
    )
    debt_initial = present_value(debt_p, terms.debt_eir)
    debt = amortised_cost(
        debt_p,
        terms.debt_eir,
        debt_initial,
        source="separate synthetic discounted five-year note; no change to senior financing",
    )
    # Exact-cent cumulative presentation. Final cash settles the rounded liability;
    # presentation residuals are disclosed against independently rounded interest.
    rows = []
    balance: dict[str, int] = {}
    journal_count = 0
    for i, y in enumerate(horizon):
        journals: list[dict[str, Any]] = []

        def post(
            key: str,
            dr: str,
            cr: str,
            v: int,
            *,
            _journals: list[dict[str, Any]] = journals,
            _year: int = y,
        ) -> None:
            if v < 0:
                raise ValueError("negative journal amount")
            if not v:
                return
            balance[dr] = balance.get(dr, 0) + v
            balance[cr] = balance.get(cr, 0) - v
            _journals.append(
                {"id": f"{_year}-{key}", "debit": dr, "credit": cr, "cents": v}
            )

        if i == 0:
            post(
                "restoration-recognition",
                "restoration_ppe",
                "restoration_provision",
                cents(initial),
            )
            post(
                "lease-recognition",
                "rou_asset",
                "lease_liability",
                cents(lease[0].rou_opening),
            )
            post("note-issue", "cash", "note_liability", cents(debt_initial))
        opening = liability
        old_asset = asset
        interest = opening * rate
        liability += interest
        unwind = cents(liability) - cents(opening)
        post("restoration-unwind", "finance_expense", "restoration_provision", unwind)
        dep = asset / F(end - y)
        asset -= dep
        dep_c = cents(old_asset) - cents(asset)
        post("restoration-depreciation", "depreciation", "restoration_ppe", dep_c)
        remeasure = 0
        if y == terms.revision_year:
            new = pv(terms.revised_terminal_lkr, terms.revised_rate, final - y)
            diff = new - liability
            if asset + diff < 0:
                raise ValueError(
                    "downward adjustment beyond carrying amount not supported"
                )
            remeasure = cents(new) - cents(liability)
            asset += diff
            # Rounding of asset and liability is tracked through actual journal amounts.
            if remeasure >= 0:
                post(
                    "restoration-remeasure",
                    "restoration_ppe",
                    "restoration_provision",
                    remeasure,
                )
            else:
                post(
                    "restoration-remeasure",
                    "restoration_provision",
                    "restoration_ppe",
                    -remeasure,
                )
            liability = new
            rate = terms.revised_rate
            # Exact cents of asset are tracked independently after rounding remeasurement.
        if y == final:
            post(
                "restoration-settle", "restoration_provision", "cash", cents(liability)
            )
            liability = F(0)
        lease_row = lease[i]
        li = lease_row.liability
        li_interest = cents(li.closing) + cents(li.cash_payment) - cents(li.opening)
        post("lease-interest", "finance_expense", "lease_liability", li_interest)
        post("lease-payment", "lease_liability", "cash", cents(li.cash_payment))
        post(
            "rou-depreciation",
            "depreciation",
            "rou_asset",
            cents(lease_row.rou_opening) - cents(lease_row.rou_closing),
        )
        di = 0
        debt_residual = 0
        if i < len(debt):
            d = debt[i]
            di = cents(d.closing) + cents(d.cash_payment) - cents(d.opening)
            debt_residual = di - cents(d.effective_interest)
            post("note-interest", "finance_expense", "note_liability", di)
            post("note-payment", "note_liability", "cash", cents(d.cash_payment))
        if y == final and balance.get("restoration_ppe", 0):
            residual = balance["restoration_ppe"]
            if abs(residual) > 1:
                raise ValueError("unexpected restoration presentation residual")
            if residual > 0:
                post(
                    "restoration-rounding", "depreciation", "restoration_ppe", residual
                )
            else:
                post(
                    "restoration-rounding", "restoration_ppe", "depreciation", -residual
                )
        if (
            sum(balance.values())
            or -balance.get("restoration_provision", 0) != cents(liability)
            or -balance.get("lease_liability", 0) != cents(li.closing)
        ):
            raise ValueError("incremental ledger reconciliation failed")
        journal_count += len(journals)
        rows.append(
            {
                "year": y,
                "restoration_opening_cents": cents(opening),
                "restoration_unwind_cents": unwind,
                "restoration_unwind_rounding_cents": unwind - cents(interest),
                "restoration_remeasurement_cents": remeasure,
                "restoration_depreciation_cents": dep_c,
                "restoration_closing_cents": cents(liability),
                "restoration_asset_cents": balance.get("restoration_ppe", 0),
                "lease_closing_cents": cents(li.closing),
                "lease_current_cents": (
                    cents(li.closing) - cents(lease[i + 1].liability.closing)
                    if i + 1 < len(lease)
                    else 0
                ),
                "rou_closing_cents": cents(lease_row.rou_closing),
                "lease_interest_cents": li_interest,
                "note_interest_cents": di,
                "note_interest_rounding_cents": debt_residual,
                "note_closing_cents": -balance.get("note_liability", 0),
                "incremental_cash_cents": balance.get("cash", 0),
                "cumulative_depreciation_cents": balance.get("depreciation", 0),
                "cumulative_finance_expense_cents": balance.get("finance_expense", 0),
                "trial_balance_cents": sum(balance.values()),
                "journals": journals,
            }
        )
    if any(
        balance.get(k, 0)
        for k in (
            "restoration_ppe",
            "restoration_provision",
            "lease_liability",
            "rou_asset",
            "note_liability",
        )
    ):
        raise ValueError("terminal liability or asset remains")
    # Separate impairment scenario on the actual source PlantCo carrying amount.
    # No assumption that the underlying project is an independently evidenced CGU.
    y = books["years"][-1]
    bs = y["entities"]["PlantCo"]["balance_sheet"]
    carrying = (
        bs["noncurrent_assets"]["ppe_cost"]
        + bs["noncurrent_assets"]["accumulated_depreciation"]
    )
    if carrying <= 0:
        raise ValueError("positive source PPE carrying amount required")
    viu = F(carrying, 100) * terms.cgu_viu_fraction
    fvlcd = F(carrying, 100) * terms.cgu_fvlcd_fraction
    loss = cents(
        impairment_loss(
            F(carrying, 100),
            viu,
            fvlcd,
            cgu_evidence="hypothetical single owned-plant PPE CGU; declared recoverable amounts, no actual valuation",
        )
    )
    # Hold tax base fixed, infer it only from the source fixture's declared DTL
    # at the SAME rate; rounding makes the inferred base an illustrative oracle.
    # tax_rate is the scenario rate the source DTL was booked at.
    old_dtl = bs["noncurrent_liabilities"]["deferred_tax_liability"]
    if bs["noncurrent_assets"]["deferred_tax_asset"] or old_dtl <= 0:
        raise ValueError("source tax basis unsupported")
    tax_base = F(carrying, 100) - F(old_dtl, 100) / tax_rate
    tax = ordinary_deferred_tax(
        F(carrying - loss, 100),
        tax_base,
        tax_rate,
        exception_review="synthetic ordinary impairment difference; unchanged tax base",
        asset_recovery_probable=False,
        recovery_evidence="no incremental probable taxable profit assumed",
    )
    new_dtl = cents(tax["deferred_tax_liability"])
    impairment = {
        "carrying_cents": carrying,
        "viu_cents": cents(viu),
        "fvlcd_cents": cents(fvlcd),
        "loss_cents": loss,
        "closing_carrying_cents": carrying - loss,
        "old_dtl_cents": old_dtl,
        "new_dtl_cents": new_dtl,
        "tax_credit_cents": old_dtl - new_dtl,
        "unrecognized_dta_cents": cents(tax["unrecognized_deferred_tax_asset"]),
        "after_tax_loss_cents": loss - (old_dtl - new_dtl),
        "journals": [
            {"debit": "impairment", "credit": "accumulated_impairment", "cents": loss},
            {
                "debit": "deferred_tax_liability",
                "credit": "deferred_tax",
                "cents": old_dtl - new_dtl,
            },
        ],
        "scope": f"standalone source-PPE stress at end {first}; no actual VIU cash forecast or CGU evidence; no posting to baseline or future base PPE",
    }
    return {
        "schema": "dutchbay.ann_c.accounting_stress.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "source_binding_sha256": base["source_binding_sha256"],
        "source_ledger_sha256": base["source_ledger_sha256"],
        "terms": asdict(terms),
        "terms_sha256": config_sha256(asdict(terms)),
        "restoration_initial_cents": cents(initial),
        "lease_initial_cents": cents(lease[0].rou_opening),
        "note_initial_cents": cents(debt_initial),
        "note_face_cents": terms.debt_face_lkr * 100,
        "note_discount_cents": terms.debt_face_lkr * 100 - cents(debt_initial),
        "rows": rows,
        "journal_count": journal_count,
        "impairment": impairment,
        "terminal_balances": balance,
        "limitations": f"Incremental {_WORDS.get(len(horizon), len(horizon))}-year schedules only, separate assumed new lease and note. Impairment is a separate end-{first} sensitivity."
        " No baseline journal mutation, full lifecycle consolidated accounts, actual recognition authority, or canonical MC accounting linkage.",
    }
