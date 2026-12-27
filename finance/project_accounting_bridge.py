"""Explicit held-financing bridge to canonical annual operations.

This is a separate internal evaluation surface, not debt optimization or a
replacement of the default tax policy. All operating periods must coincide
with Sri Lankan assessment years unless an explicit synthetic calendar allocation
is supplied. No pooled entities or inferred contracts.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from fractions import Fraction
from typing import Any, Sequence

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from finance.cashflow_v14 import build_annual_rows, build_annual_rows_efficient
from finance.cashflow_v14_production import _apply_risk_haircut
from finance.lk_statutory_ledger import (
    EnhancedClaim,
    FinancialCostYear,
    ImportInvoice,
    ProjectTaxScope,
    TaxAsset,
    TaxYear,
    _default,
    _list,
    _pairs,
    _rational,
    _record,
    assess,
    default_terms,
    import_ledger,
)
from finance.project_accounting_schedules import (
    AssetComponent,
    FixedPayment,
    amortised_cost,
    asset_rollforward,
    lease_schedule,
)
from finance.project_shared_accounting import (
    Allocation,
    InvoiceLine,
    ProjectPolicy,
    TransactionFX,
    allocate_register,
    country_baskets,
)


@dataclass(frozen=True)
class BridgeScope:
    """Declared project, LKR entity, and framework references for the bridge."""

    project_id: str
    reporting_entity: str
    functional_currency: str
    framework_reference: str
    scenario_binding_reference: str
    tax_cash_timing_reference: str
    lease_in_opex_reference: str
    deferred_tax_scope_reference: str

    def __post_init__(self) -> None:
        if self.functional_currency != "LKR" or any(
            not isinstance(v, str) or not v.strip() for v in asdict(self).values()
        ):
            raise ValueError(
                "explicit LKR entity, accounting and reconciliation references required"
            )


@dataclass(frozen=True)
class LeaseTerms:
    """Declared fixed-term lease parameters and confirmation flags."""

    rate: Fraction
    prepaid: Fraction
    incentives: Fraction
    initial_direct_cost: Fraction
    restoration: Fraction
    source: str
    control_confirmed: bool
    term_confirmed: bool


@dataclass(frozen=True)
class YearControl:
    """Annual financial-cost, taxable-income adjustment, and opex-lease bridge."""

    cost: FinancialCostYear
    taxable_income_adjustment: Fraction
    lease_cash_in_opex: Fraction
    income_source: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.taxable_income_adjustment, Fraction)
            or not isinstance(self.lease_cash_in_opex, Fraction)
            or self.lease_cash_in_opex < 0
            or not isinstance(self.income_source, str)
            or not self.income_source.strip()
        ):
            raise ValueError("explicit taxable income and lease cash bridge required")


def _f(v: float) -> Fraction:
    if not math.isfinite(v):
        raise ValueError("nonfinite canonical operating amount")
    return Fraction(str(v))


@dataclass(frozen=True)
class AssessmentCalendar:
    """Explicit synthetic uniform daily allocation; full assessment-year
    financing, lease and tax controls are independently declared."""

    first_assessment_year: int
    allocation_basis: str
    source: str

    def __post_init__(self) -> None:
        if (
            type(self.first_assessment_year) is not int
            or not 2023 <= self.first_assessment_year <= 9998
            or self.allocation_basis != "uniform_daily_synthetic"
            or not isinstance(self.source, str)
            or not self.source.strip()
        ):
            raise ValueError("explicit synthetic assessment allocation required")


def _assessment_year(day: date) -> int:
    return day.year if day.month >= 4 else day.year - 1


def _operating_calendar(
    project: dict[str, Any], calendar: AssessmentCalendar | None
) -> tuple[list[int], list[tuple[date, date]]]:
    year, life = project.get("cod_year"), project.get("life_years")
    month, day = project.get("cod_month"), project.get("cod_day")
    if (
        type(year) is not int
        or type(life) is not int
        or life < 1
        or type(month) is not int
        or type(day) is not int
        or not 2023 <= year < year + life <= 9999
    ):
        raise ValueError("explicit COD date and positive operating horizon required")
    if calendar is None and (month, day) != (4, 1):
        raise ValueError(
            "explicit Sri Lanka April-aligned COD or synthetic calendar required"
        )
    if calendar is not None and not isinstance(calendar, AssessmentCalendar):
        raise ValueError("explicit synthetic assessment calendar required")
    if (month, day) == (2, 29):
        raise ValueError("leap-day COD requires an explicit anniversary convention")
    dates = [date(y, month, day) for y in range(year, year + life + 1)]
    first = _assessment_year(dates[0])
    last = _assessment_year(dates[-1] - timedelta(days=1))
    start = calendar.first_assessment_year if calendar is not None else first
    if not 2023 <= start <= first <= last <= 9998:
        raise ValueError("assessment population must cover complete operating horizon")
    return list(range(start, last + 1)), list(zip(dates[:-1], dates[1:], strict=True))


def _split_operating_rows(
    rows: Sequence[dict[str, float]],
    years: Sequence[int],
    intervals: Sequence[tuple[date, date]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Exact day-weighted synthetic flows; never prorate financial contracts."""
    keys = (
        "revenue_lkr",
        "opex_lkr",
        "pretax_cfads_lkr",
        "tax_lkr",
        "receivables_change_lkr",
        "bess_augmentation_capex_lkr",
    )
    output: dict[int, dict[str, Any]] = {
        y: {**{k: Fraction(0) for k in keys}, "risk_haircut_pct": 0.0} for y in years
    }
    seen_risk: dict[int, float] = {}
    allocations: list[dict[str, Any]] = []
    for i, (row, (lo, hi)) in enumerate(zip(rows, intervals, strict=True), 1):
        total = (hi - lo).days
        covered = 0
        if _f(row["bess_augmentation_capex_lkr"]):
            raise ValueError(
                "canonical augmentation requires statutory replacement integration"
            )
        for y in years:
            a, b = max(lo, date(y, 4, 1)), min(hi, date(y + 1, 4, 1))
            if a >= b:
                continue
            days = (b - a).days
            covered += days
            weight = Fraction(days, total)
            risk = row["risk_haircut_pct"]
            if y in seen_risk and seen_risk[y] != risk:
                raise ValueError(
                    "varying annual risk haircuts need separate assessment controls"
                )
            seen_risk[y] = risk
            output[y]["risk_haircut_pct"] = risk
            for k in keys:
                output[y][k] += _f(row.get(k, 0.0)) * weight
            allocations.append(
                {
                    "operating_year": i,
                    "assessment_year": y,
                    "start_inclusive": a.isoformat(),
                    "end_exclusive": b.isoformat(),
                    "days": days,
                    "weight": weight,
                }
            )
        if covered != total:
            raise AssertionError("operating calendar day conservation failure")
    for k in keys:
        if sum(r[k] for r in output.values()) != sum(_f(r.get(k, 0.0)) for r in rows):
            raise AssertionError("operating calendar cash conservation failure")
    return [output[y] for y in years], allocations


def evaluate_held_accounting(
    config: dict[str, Any],
    scope: BridgeScope,
    tax_scope: ProjectTaxScope,
    controls: Sequence[YearControl],
    components: Sequence[AssetComponent],
    tax_assets: Sequence[TaxAsset],
    claims: Sequence[EnhancedClaim],
    loan_payments: Sequence[FixedPayment],
    loan_rate: Fraction,
    loan_initial: Fraction,
    loan_source: str,
    lease_payments: Sequence[FixedPayment],
    lease_terms: LeaseTerms,
    *,
    calendar: AssessmentCalendar | None = None,
) -> dict[str, Any]:
    """Recompute current cash tax using canonical operations and declared tax bases.

    Scope: fixed held loan and one fixed lease over full operating horizon,
    with all lease cash already included in canonical opex. No tax disposal,
    loss-DTA, lease temporary differences or initial-recognition exceptions:
    deferred-tax result below is *PPE-only*, not total deferred tax. Explicit
    taxable-income adjustments cover admitted book/tax distinctions. No actual
    legal source assurance, debt sizing or lender-reliance implication.
    """
    p = config.get("project")
    if not isinstance(p, dict) or p.get("jurisdiction") not in ("LK", "Sri Lanka"):
        raise ValueError("explicit Sri Lanka project required")
    if (scope.project_id, scope.reporting_entity) != (
        tax_scope.project_id,
        tax_scope.taxpayer_id,
    ):
        raise ValueError("accounting/tax entity identity mismatch")
    years, intervals = _operating_calendar(p, calendar)
    if (
        not years
        or [x.cost.year for x in controls] != years
        or [x.year for x in loan_payments] != years
        or [x.year for x in lease_payments] != years
    ):
        raise ValueError("complete common operating and assessment population required")
    if {c.component_id for c in components} != {a.asset_id for a in tax_assets}:
        raise ValueError("book and statutory component population mismatch")
    if any(c.recognized_on < date(years[0], 4, 1) for c in components):
        raise ValueError(
            "opening construction-in-progress requires separate admitted population"
        )
    tax_by_id = {a.asset_id: a for a in tax_assets}
    for c in components:
        rec_year = (
            c.recognized_on.year
            if c.recognized_on.month >= 4
            else c.recognized_on.year - 1
        )
        if tax_by_id[c.component_id].first_owned_used_year < rec_year:
            raise ValueError(
                "statutory first_owned_used_year cannot predate component recognition"
            )
    # No disposal in tax ledger yet. Replacement events remain a separate accounting schedule.
    assets = asset_rollforward(components, (), years)
    loan = amortised_cost(loan_payments, loan_rate, loan_initial, source=loan_source)
    lease = lease_schedule(
        lease_payments,
        lease_terms.rate,
        prepaid=lease_terms.prepaid,
        incentives=lease_terms.incentives,
        initial_direct_cost=lease_terms.initial_direct_cost,
        restoration=lease_terms.restoration,
        source=lease_terms.source,
        control_confirmed=lease_terms.control_confirmed,
        term_confirmed=lease_terms.term_confirmed,
    )
    # Pre-tax canonical operating flows must agree across both paths. Do not
    # pass book interest to legacy tax rules or reuse their resulting tax.
    standard = build_annual_rows(config)
    efficient = build_annual_rows_efficient(config)
    if len(standard) != len(intervals) or len(efficient) != len(intervals):
        raise ValueError("canonical operating horizon mismatch")
    keys = (
        "year",
        "revenue_lkr",
        "opex_lkr",
        "pretax_cfads_lkr",
        "risk_haircut_pct",
        "bess_augmentation_capex_lkr",
        "receivables_change_lkr",
        "tax_lkr",
    )
    for i, (a, b) in enumerate(zip(standard, efficient, strict=True), 1):
        if (
            a["year"] != i
            or b["year"] != i
            or any(
                not math.isclose(
                    float(a.get(k, 0.0)),
                    float(b.get(k, 0.0)),
                    rel_tol=1e-12,
                    abs_tol=1e-6,
                )
                for k in keys
            )
        ):
            raise ValueError("canonical row-builder pre-tax parity failure")
    allocations: list[dict[str, Any]] = []
    assessment_rows: Sequence[dict[str, Any]] = standard
    if calendar is not None:
        assessment_rows, allocations = _split_operating_rows(standard, years, intervals)
        efficient_rows, _ = _split_operating_rows(efficient, years, intervals)
        for a, b in zip(assessment_rows, efficient_rows, strict=True):
            if any(
                not math.isclose(a[k], b[k], rel_tol=1e-12, abs_tol=1e-6)
                for k in (
                    "revenue_lkr",
                    "opex_lkr",
                    "pretax_cfads_lkr",
                    "risk_haircut_pct",
                    "bess_augmentation_capex_lkr",
                )
            ):
                raise ValueError("assessment row-builder pre-tax parity failure")
    tax_years = []
    for row, control, lease_row in zip(assessment_rows, controls, lease, strict=True):
        if (
            control.lease_cash_in_opex != lease_row.liability.cash_payment
            or control.lease_cash_in_opex > _f(row["opex_lkr"])
        ):
            raise ValueError(
                "declared lease cash must reconcile to canonical opex and lease contract"
            )
        if _f(row["bess_augmentation_capex_lkr"]) != 0:
            raise ValueError(
                "canonical augmentation requires statutory replacement integration"
            )
        tax_years.append(
            TaxYear(
                control.cost,
                _f(row["pretax_cfads_lkr"]) + control.taxable_income_adjustment,
                control.income_source,
            )
        )
    cit_rate = default_terms().cit_standard_rate
    taxes = assess(tax_scope, tax_years, tax_assets, claims)
    rows = []
    for row, t, asset_row, lease_row, d in zip(
        assessment_rows, taxes, assets, lease, loan, strict=True
    ):
        pre = _f(row["pretax_cfads_lkr"])
        # Canonical operating cash already includes lease cash. Add it back
        # for accounting P&L only; recognize ROU depreciation and interest.
        book_profit = (
            pre
            + lease_row.liability.cash_payment
            - asset_row.depreciation
            - lease_row.depreciation
            - lease_row.liability.effective_interest
            - d.effective_interest
        )
        current = t.current_tax
        cash_after_tax = pre - current
        haircut = _f(
            _apply_risk_haircut(float(cash_after_tax), row["risk_haircut_pct"])
        )
        wc = _f(row.get("receivables_change_lkr", 0.0))
        cfads = haircut - wc
        # Individual asset differences: never offset a deductible difference
        # against a taxable one merely because both belong to the same project.
        period_end = date(t.year + 1, 4, 1)
        component_tax: list[dict[str, Any]] = []
        for c in components:
            carrying = (
                c.cost - c.depreciation_to(period_end)
                if c.recognized_on < period_end
                else Fraction(0)
            )
            tax_asset = tax_by_id[c.component_id]
            # Acquired/CIP asset prior to first_owned_used_year carries its
            # statutory cost as tax base rather than 0, avoiding phantom DTLs.
            tax_base = (
                tax_asset.cost_lkr
                if c.recognized_on < period_end
                and t.year < tax_asset.first_owned_used_year
                else tax_asset.remaining_basis(t.year)
            )
            difference = carrying - tax_base
            component_tax.append(
                {
                    "component_id": c.component_id,
                    "carrying_lkr": carrying,
                    "tax_base_lkr": tax_base,
                    "temporary_difference_lkr": difference,
                    "dtl_diagnostic_lkr": max(Fraction(0), difference) * cit_rate,
                    "unrecognized_dta_lkr": max(Fraction(0), -difference) * cit_rate,
                }
            )
        cip_tax_base = sum(
            (
                tax_by_id[c.component_id].cost_lkr
                for c in components
                if c.recognized_on < period_end
                and t.year < tax_by_id[c.component_id].first_owned_used_year
            ),
            Fraction(0),
        )
        tax_base_total = sum((x["tax_base_lkr"] for x in component_tax), Fraction(0))
        if (
            sum(x["carrying_lkr"] for x in component_tax) != asset_row.closing
            or tax_base_total != t.ordinary_tax_basis_remaining + cip_tax_base
        ):
            raise AssertionError("component book/tax rollforward mismatch")
        temporary = asset_row.closing - tax_base_total
        ppe_dtl = sum(x["dtl_diagnostic_lkr"] for x in component_tax)
        rows.append(
            {
                "assessment_year": t.year,
                "canonical_pre_tax_operating_cash_lkr": pre,
                "legacy_tax_comparison_lkr": _f(row["tax_lkr"]),
                "current_tax_lkr": current,
                "book_profit_before_tax_lkr": book_profit,
                "book_ppe_closing_lkr": asset_row.closing,
                "statutory_ppe_tax_base_lkr": tax_base_total,
                "ppe_temporary_difference_lkr": temporary,
                "ppe_only_dtl_lkr": ppe_dtl,
                "ppe_unrecognized_dta_lkr": sum(
                    x["unrecognized_dta_lkr"] for x in component_tax
                ),
                "component_temporary_differences": component_tax,
                "deferred_tax_cash_effect_lkr": Fraction(0),
                "lease_cash_already_in_opex_lkr": lease_row.liability.cash_payment,
                "lease_rou_closing_lkr": lease_row.rou_closing,
                "lease_liability_closing_lkr": lease_row.liability.closing,
                "loan_liability_closing_lkr": d.closing,
                "held_loan_payment_lkr": d.cash_payment,
                "cfads_after_current_tax_and_risk_lkr": cfads,
                "cash_after_held_loan_payment_lkr": cfads - d.cash_payment,
                "held_loan_dscr": cfads / d.cash_payment if d.cash_payment else None,
                "tax_assessment": asdict(t),
                "asset_rollforward": asdict(asset_row),
                "lease": asdict(lease_row),
                "loan": asdict(d),
            }
        )
    result: dict[str, Any] = {
        "authority": "internal_declared_held_financing_screening_not_authenticated",
        "scope": asdict(scope),
        "tax_scope": asdict(tax_scope),
        "rows": rows,
        "limitations": "PPE-only temporary differences; no full financial statements, deferred tax netting, tax balancing charges, debt resizing, actual tax payment timing or lender reliance. Cash tax assumed paid in assessment period under declared reference.",
    }
    if calendar is not None:
        result["assessment_calendar"] = {
            **asdict(calendar),
            "allocations": allocations,
            "tax_cash_timing": "same assessment period assumption, not dated payments",
        }
        result["limitations"] += (
            " Synthetic uniform-daily annual cash allocation only; no seasonal"
            " cash forecast or automatic prorating of statutory allowances or contracts."
        )
    return result


@dataclass(frozen=True)
class FinancingAlternative:
    """Candidate finite declared financing alternative for tax/DSCR replay."""

    key: str
    gross_principal: Fraction
    eligible_transaction_cost: Fraction
    rate: Fraction
    payments: tuple[FixedPayment, ...]
    controls: tuple[YearControl, ...]
    source: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.key, str)
            or not self.key.strip()
            or not isinstance(self.source, str)
            or not self.source.strip()
        ):
            raise ValueError("explicit alternative identity and evidence required")
        if (
            any(
                not isinstance(x, Fraction) or x < 0
                for x in (
                    self.gross_principal,
                    self.eligible_transaction_cost,
                    self.rate,
                )
            )
            or self.gross_principal <= self.eligible_transaction_cost
        ):
            raise ValueError("invalid declared principal, eligible costs or rate")


def select_declared_financing(
    config: dict[str, Any],
    scope: BridgeScope,
    tax_scope: ProjectTaxScope,
    components: Sequence[AssetComponent],
    tax_assets: Sequence[TaxAsset],
    claims: Sequence[EnhancedClaim],
    lease_payments: Sequence[FixedPayment],
    lease_terms: LeaseTerms,
    alternatives: Sequence[FinancingAlternative],
    floor: Fraction,
    *,
    calendar: AssessmentCalendar | None = None,
) -> dict[str, Any]:
    """Exhaustive finite alternatives, each with its own s18 inputs and full tax replay.

    Objective is largest declared gross principal among qualifying candidates;
    tie-break by key. All candidates must be complete, never interpolate or
    assume monotone debt feasibility. This is not continuous canonical sizing.
    """
    if (
        not alternatives
        or len({a.key for a in alternatives}) != len(alternatives)
        or not isinstance(floor, Fraction)
        or floor <= 0
    ):
        raise ValueError(
            "unique complete financing alternatives and positive DSCR floor required"
        )
    evaluated = []
    for a in alternatives:
        result = evaluate_held_accounting(
            config,
            scope,
            tax_scope,
            a.controls,
            components,
            tax_assets,
            claims,
            a.payments,
            a.rate,
            a.gross_principal - a.eligible_transaction_cost,
            a.source,
            lease_payments,
            lease_terms,
            calendar=calendar,
        )
        values = [
            r["held_loan_dscr"]
            for r in result["rows"]
            if r["held_loan_dscr"] is not None
        ]
        if not values:
            raise ValueError("no positive service periods in alternative")
        minimum = min(values)
        evaluated.append(
            {
                "key": a.key,
                "gross_principal_lkr": a.gross_principal,
                "eligible_transaction_cost_lkr": a.eligible_transaction_cost,
                "minimum_dscr": minimum,
                "feasible": minimum >= floor,
                "evaluation": result,
            }
        )
    qualifying = [x for x in evaluated if x["feasible"]]
    selected = (
        min(qualifying, key=lambda x: (-x["gross_principal_lkr"], x["key"]))["key"]
        if qualifying
        else None
    )
    return {
        "basis": "finite_declared_financing_not_continuous_debt_sizing",
        "floor": floor,
        "selected": selected,
        "alternatives": evaluated,
    }


def _exact(value: Any, keys: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("exact accounting request fields required")


def _date(value: Any) -> date:
    if not isinstance(value, str):
        raise ValueError("explicit ISO date required")
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("canonical ISO date required")
    return result


def _dated(
    cls: Any, value: Any, dates: tuple[str, ...], amounts: tuple[str, ...] = ()
) -> Any:
    if not isinstance(value, dict) or any(k not in value for k in dates):
        raise ValueError("explicit dated record required")
    return _record(
        cls,
        {k: v for k, v in value.items() if k not in dates},
        amounts,
        **{k: _date(value[k]) for k in dates},
    )


def run_request(
    raw: bytes, config: dict[str, Any], *, expected_config_sha256: str | None = None
) -> dict[str, Any]:
    """Parse and evaluate a strict manifest-bound project accounting JSON request."""
    request = json.loads(raw, object_pairs_hook=_pairs)
    _exact(
        (
            {
                k: v
                for k, v in request.items()
                if k not in {"financing_search", "assessment_calendar"}
            }
            if isinstance(request, dict)
            else request
        ),
        {
            "scenario_sha256",
            "scope",
            "tax_scope",
            "controls",
            "components",
            "tax_assets",
            "claims",
            "loan",
            "lease",
            "shared_policies",
            "shared_invoices",
            "import_invoices",
            "import_component_bindings",
        },
    )
    config = evaluated_scenario_config(config)
    identity = config_sha256(config)
    if request["scenario_sha256"] != identity or (
        expected_config_sha256 is not None and expected_config_sha256 != identity
    ):
        raise ValueError("accounting request and canonical scenario identity differ")
    scope = _record(BridgeScope, request["scope"])
    tax_scope = _record(ProjectTaxScope, request["tax_scope"])
    calendar = (
        _record(AssessmentCalendar, request["assessment_calendar"])
        if "assessment_calendar" in request
        else None
    )
    policies = [_record(ProjectPolicy, x) for x in _list(request["shared_policies"])]
    target = [p for p in policies if p.project == scope.project_id]
    if len(target) != 1 or (
        target[0].reporting_entity,
        target[0].jurisdiction,
        target[0].functional_currency,
        target[0].tax_pack_reference,
        target[0].edition_reference,
    ) != (
        scope.reporting_entity,
        "LK",
        scope.functional_currency,
        tax_scope.source_pack,
        scope.framework_reference,
    ):
        raise ValueError(
            "shared project, country, reporting entity and accounting/tax policy must agree"
        )
    entries = []
    for x in _list(request["shared_invoices"]):
        _exact(x, {"line", "allocations", "fx"})
        line = _dated(InvoiceLine, x["line"], ("day",))
        shares = [
            _record(
                Allocation,
                a,
                (
                    "beneficiary_weight",
                    "funding_weight",
                    "accounting_weight",
                    "rights_weight",
                    "vat_recovery_fraction",
                ),
            )
            for a in _list(x["allocations"])
        ]
        fx = [
            _dated(TransactionFX, q, ("day",), ("functional_per_invoice",))
            for q in _list(x["fx"])
        ]
        entries.append((line, shares, fx))
    allocated = allocate_register(policies, entries)
    baskets = country_baskets(policies, allocated)
    components = [
        _dated(
            AssetComponent,
            x,
            ("recognized_on", "available_on", "useful_end"),
            ("cost", "residual"),
        )
        for x in _list(request["components"])
    ]
    # The selected entity's acquisition costs enter the book register exactly
    # once, with no inferred tax basis or shared operating-cost deduction.
    target_rows = [x for x in allocated if x.project == scope.project_id]
    if any(x.unresolved_cost or x.accounting_expense for x in target_rows):
        raise ValueError(
            "unresolved or operating shared costs require a separate admitted operating bridge"
        )
    for aid in {r.asset_id for r in target_rows}:
        if sum(c.cost for c in components if c.asset_id == aid) != sum(
            r.accounting_ppe for r in target_rows if r.asset_id == aid
        ):
            raise ValueError(
                "shared acquisition cost does not reconcile to selected book components"
            )
    invoices = [
        _dated(
            ImportInvoice,
            x,
            ("day",),
            (
                "cif_lkr",
                "duty_lkr",
                "cess_lkr",
                "pal_lkr",
                "excise_lkr",
                "surcharge_lkr",
                "vat_rate",
                "sscl_rate",
                "recoverable_vat_fraction",
            ),
        )
        for x in _list(request["import_invoices"])
    ]
    imports = import_ledger(tax_scope, invoices)
    if {i.event_id for i in invoices} & {r.event_id for r in allocated}:
        raise ValueError("duplicate event across shared and private import registers")

    bindings = request["import_component_bindings"]
    if (
        not isinstance(bindings, dict)
        or set(bindings) != {i.event_id for i in imports}
        or len(set(bindings.values())) != len(bindings)
    ):
        raise ValueError(
            "one exact book component binding per private import invoice required"
        )
    by_component = {c.component_id: c for c in components}
    import_dates = {i.event_id: i.day for i in invoices}
    for i in imports:
        cid = bindings[i.event_id]
        component = by_component.get(cid)
        if (
            component is None
            or component.asset_id in {r.asset_id for r in target_rows}
            or component.cost != i.net_acquisition_cost_lkr
            or component.recognized_on != import_dates[i.event_id]
        ):
            raise ValueError(
                "private import cost not reconciled or overlaps shared acquisition"
            )

    def parse_controls(value: Any) -> list[YearControl]:
        controls = []
        for x in _list(value):
            _exact(
                x,
                {
                    "cost",
                    "taxable_income_adjustment",
                    "lease_cash_in_opex",
                    "income_source",
                },
            )
            cost = _record(
                FinancialCostYear,
                x["cost"],
                ("cost", "instrument_value", "issued_capital_and_eligible_reserves"),
            )
            controls.append(
                _record(
                    YearControl,
                    {k: v for k, v in x.items() if k != "cost"},
                    ("taxable_income_adjustment", "lease_cash_in_opex"),
                    cost=cost,
                )
            )
        return controls

    controls = parse_controls(request["controls"])
    tax_assets = [
        _record(TaxAsset, x, ("cost_lkr",)) for x in _list(request["tax_assets"])
    ]
    claims = []
    for x in _list(request["claims"]):
        if not isinstance(x, dict) or not all(
            isinstance(k, str) for k in _list(x.get("eligible_asset_ids"))
        ):
            raise ValueError("explicit ECA asset list required")
        claims.append(
            _record(
                EnhancedClaim,
                {k: v for k, v in x.items() if k != "eligible_asset_ids"},
                (
                    "investment_usd",
                    "eligible_expenditure_lkr",
                    "investment_lkr_per_usd",
                ),
                eligible_asset_ids=tuple(x["eligible_asset_ids"]),
            )
        )
    loan = request["loan"]
    _exact(loan, {"payments", "rate", "initial_carrying", "source"})
    lease = request["lease"]
    _exact(lease, {"payments", "terms"})
    lp = [_record(FixedPayment, x, ("cash",)) for x in _list(loan["payments"])]
    rp = [_record(FixedPayment, x, ("cash",)) for x in _list(lease["payments"])]
    terms = _record(
        LeaseTerms,
        lease["terms"],
        ("rate", "prepaid", "incentives", "initial_direct_cost", "restoration"),
    )
    result = evaluate_held_accounting(
        config,
        scope,
        tax_scope,
        controls,
        components,
        tax_assets,
        claims,
        lp,
        _rational(loan["rate"]),
        _rational(loan["initial_carrying"]),
        loan["source"],
        rp,
        terms,
        calendar=calendar,
    )
    receipt = {
        "schema": "internal-project-accounting-v1",
        "scenario_sha256": identity,
        "request_sha256": hashlib.sha256(raw).hexdigest(),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "accounting": result,
        "shared_rows": [asdict(x) for x in allocated],
        "country_baskets": [
            {
                "jurisdiction": k[0],
                "reporting_entity": k[1],
                "currency": k[2],
                "projects": v,
            }
            for k, v in sorted(baskets.items())
        ],
        "private_imports": [asdict(x) for x in imports],
        "private_import_component_bindings": bindings,
    }
    if "financing_search" in request:
        search = request["financing_search"]
        _exact(search, {"floor", "alternatives"})
        alternatives = []
        for a in _list(search["alternatives"]):
            _exact(
                a,
                {
                    "key",
                    "gross_principal",
                    "eligible_transaction_cost",
                    "rate",
                    "payments",
                    "controls",
                    "source",
                },
            )
            payments = tuple(
                _record(FixedPayment, x, ("cash",)) for x in _list(a["payments"])
            )
            alternatives.append(
                FinancingAlternative(
                    a["key"],
                    _rational(a["gross_principal"]),
                    _rational(a["eligible_transaction_cost"]),
                    _rational(a["rate"]),
                    payments,
                    tuple(parse_controls(a["controls"])),
                    a["source"],
                )
            )
        receipt["financing_search"] = select_declared_financing(
            config,
            scope,
            tax_scope,
            components,
            tax_assets,
            claims,
            rp,
            terms,
            alternatives,
            _rational(search["floor"]),
            calendar=calendar,
        )
    text = json.dumps(
        receipt,
        sort_keys=True,
        separators=(",", ":"),
        default=_default,
        allow_nan=False,
    )
    decoded: dict[str, Any] = json.loads(text)
    return decoded | {"receipt_sha256": hashlib.sha256(text.encode()).hexdigest()}
