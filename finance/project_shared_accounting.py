"""Opt-in computations for project-specific shared infrastructure.

No automatic project source admission, jurisdiction default or statement
of accounting compliance. Amounts are exact rational major currency units after
explicit transaction-date FX; native invoice minor units conserve exactly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Literal, Mapping, Sequence


def _label(s: str) -> None:
    if not isinstance(s, str) or not s.strip():
        raise ValueError("explicit nonempty source/identity required")


def _nonnegative(*v: Fraction) -> None:
    if any(not isinstance(x, Fraction) or x < 0 for x in v):
        raise ValueError("nonnegative rational amounts required")


def _day(d: date) -> None:
    if type(d) is not date:
        raise ValueError("explicit calendar date required")


@dataclass(frozen=True)
class ProjectPolicy:
    """Declared project entity, jurisdiction, framework, and currency policy."""

    project: str
    reporting_entity: str
    jurisdiction: str
    framework: str
    edition_reference: str
    functional_currency: str
    tax_pack_reference: str
    project_evidence: str

    def __post_init__(self) -> None:
        for value in (
            self.project,
            self.reporting_entity,
            self.framework,
            self.edition_reference,
            self.tax_pack_reference,
            self.project_evidence,
        ):
            _label(value)
        if (
            not isinstance(self.jurisdiction, str)
            or len(self.jurisdiction) != 2
            or not self.jurisdiction.isascii()
            or not self.jurisdiction.isalpha()
            or not self.jurisdiction.isupper()
        ):
            raise ValueError("explicit uppercase jurisdiction code required")
        _currency(self.functional_currency)


def _currency(code: str) -> None:
    if (
        not isinstance(code, str)
        or len(code) != 3
        or not code.isascii()
        or not code.isalpha()
        or not code.isupper()
    ):
        raise ValueError("explicit uppercase currency code required")


@dataclass(frozen=True)
class InvoiceLine:
    """Shared infrastructure invoice line in exact integer minor units."""

    event_id: str
    asset_id: str
    category: str
    day: date
    currency: str
    minor_digits: int
    acquisition_minor: int
    other_levies_minor: int
    vat_minor: int
    kind: Literal[
        "acquisition",
        "direct_construction",
        "routine_service",
        "general_admin",
        "unresolved",
    ]
    source: str

    def __post_init__(self) -> None:
        for x in (self.event_id, self.asset_id, self.category, self.source):
            _label(x)
        _day(self.day)
        _currency(self.currency)
        if type(self.minor_digits) is not int or not 0 <= self.minor_digits <= 4:
            raise ValueError("explicit invoice currency minor-unit scale required")
        if any(
            type(x) is not int or x < 0
            for x in (self.acquisition_minor, self.other_levies_minor, self.vat_minor)
        ):
            raise ValueError("invoice requires nonnegative integer minor units")
        if self.kind not in (
            "acquisition",
            "direct_construction",
            "routine_service",
            "general_admin",
            "unresolved",
        ):
            raise ValueError("unsupported invoice classification")

    @property
    def gross_minor(self) -> int:
        """Return total invoice amount in minor units including levies and VAT."""
        return self.acquisition_minor + self.other_levies_minor + self.vat_minor


@dataclass(frozen=True)
class Allocation:
    """Project-specific weight, accounting treatment, and VAT recovery share."""

    project: str
    beneficiary_weight: Fraction
    funding_weight: Fraction
    accounting_weight: Fraction
    rights_weight: Fraction
    treatment: Literal["ppe", "expense", "unresolved"]
    rights_reference: str | None
    classification_reference: str
    vat_recovery_fraction: Fraction
    vat_evidence: str


@dataclass(frozen=True)
class TransactionFX:
    """Dated functional-per-invoice FX rate for a project allocation."""

    project: str
    day: date
    invoice_currency: str
    functional_currency: str
    functional_per_invoice: Fraction
    source: str


@dataclass(frozen=True)
class AllocatedLine:
    """Allocated shared invoice line in native minor units and functional currency."""

    event_id: str
    asset_id: str
    category: str
    invoice_minor_digits: int
    project: str
    jurisdiction: str
    reporting_entity: str
    functional_currency: str
    benefit_gross_native_minor: int
    funded_gross_native_minor: int
    book_gross_native_minor: int
    vat_receivable_native_minor: int
    accounting_ppe: Fraction
    accounting_expense: Fraction
    unresolved_cost: Fraction
    vat_receivable: Fraction
    funding_cash: Fraction
    beneficiary_cost: Fraction
    unsettled_funding_difference: Fraction
    rights_weight: Fraction
    classification_reference: str
    rights_reference: str | None
    vat_evidence: str
    fx_source: str
    transaction_day: date
    invoice_currency: str
    invoice_source: str
    functional_per_invoice: Fraction
    project_evidence: str
    tax_pack_reference: str
    edition_reference: str


def split_minor(total: int, weights: Mapping[str, Fraction]) -> dict[str, int]:
    """Largest remainder, deterministic project-key tie break, exact integer total."""
    if type(total) is not int or total < 0 or not weights:
        raise ValueError("nonnegative integer total and allocation population required")
    for k, v in weights.items():
        _label(k)
        _nonnegative(v)
    if sum(weights.values()) != 1:
        raise ValueError("allocation weights must sum exactly to one")
    quotas = {k: total * v for k, v in weights.items()}
    result = {k: q.numerator // q.denominator for k, q in quotas.items()}
    remainder = total - sum(result.values())
    for k in sorted(quotas, key=lambda k: (-(quotas[k] - result[k]), k))[:remainder]:
        result[k] += 1
    if sum(result.values()) != total:
        raise AssertionError("allocation conservation")
    return result


def allocate_invoice(
    line: InvoiceLine,
    policies: Sequence[ProjectPolicy],
    allocations: Sequence[Allocation],
    quotes: Sequence[TransactionFX],
) -> tuple[AllocatedLine, ...]:
    """One invoice line; independent usage, funding and explicit book/rights bases.

    Book allocation is not proof of control. Direct PPE scope requires declared
    proportionate rights for the cost component; other arrangements unresolved.
    An imbalance between funding and recognition is a diagnostic, not an
    automatically recognized intercompany receivable/payable or expense.
    """
    contexts = {p.project: p for p in policies}
    a = {x.project: x for x in allocations}
    fx = {q.project: q for q in quotes}
    if (
        not a
        or len(contexts) != len(policies)
        or len(a) != len(allocations)
        or len(fx) != len(quotes)
        or set(a) != set(fx)
        or not set(a) <= set(contexts)
    ):
        raise ValueError("unique exact allocation and FX project population required")
    for x in a.values():
        _nonnegative(
            x.beneficiary_weight,
            x.funding_weight,
            x.accounting_weight,
            x.rights_weight,
            x.vat_recovery_fraction,
        )
        _label(x.classification_reference)
        _label(x.vat_evidence)
        if x.vat_recovery_fraction > 1 or x.rights_weight > 1:
            raise ValueError("invalid VAT recovery or rights fraction")
        if x.treatment == "ppe":
            if (
                line.kind not in ("acquisition", "direct_construction")
                or x.accounting_weight != x.rights_weight
                or not x.rights_reference
                or not x.rights_reference.strip()
            ):
                raise ValueError(
                    "PPE requires qualifying acquisition/construction and separately declared matching rights"
                )
        elif x.treatment in ("expense", "unresolved"):
            if x.rights_weight != 0:
                raise ValueError(
                    "non-PPE treatment cannot claim recognized asset rights"
                )
            if x.treatment == "expense" and line.kind not in (
                "routine_service",
                "general_admin",
            ):
                raise ValueError(
                    "acquisition/service classification unresolved; do not infer expense"
                )
        else:
            raise ValueError("unsupported recognition treatment")
    if sum(x.rights_weight for x in a.values()) > 1:
        raise ValueError("duplicate asset rights")
    benefit = split_minor(
        line.gross_minor, {k: x.beneficiary_weight for k, x in a.items()}
    )
    funding = split_minor(line.gross_minor, {k: x.funding_weight for k, x in a.items()})
    cost = split_minor(
        line.acquisition_minor + line.other_levies_minor,
        {k: x.accounting_weight for k, x in a.items()},
    )
    vat = split_minor(line.vat_minor, {k: x.accounting_weight for k, x in a.items()})
    output = []
    entity_quotes: dict[tuple[str, str, str], Fraction] = {}
    for k in sorted(a):
        p = contexts[k]
        x = a[k]
        q = fx[k]
        if (
            type(q.day) is not date
            or q.day != line.day
            or q.invoice_currency != line.currency
            or q.functional_currency != p.functional_currency
            or not isinstance(q.functional_per_invoice, Fraction)
            or q.functional_per_invoice <= 0
            or (
                q.invoice_currency == q.functional_currency
                and q.functional_per_invoice != 1
            )
        ):
            raise ValueError("exact transaction-date FX and entity currency required")
        _label(q.source)
        entity_key = (p.jurisdiction, p.reporting_entity, p.functional_currency)
        if (
            entity_key in entity_quotes
            and entity_quotes[entity_key] != q.functional_per_invoice
        ):
            raise ValueError("inconsistent same-invoice FX for reporting entity")
        entity_quotes[entity_key] = q.functional_per_invoice
        # Invoice currency rounding policy explicitly half-even per tax allocation.
        rec = round(vat[k] * x.vat_recovery_fraction)
        book = cost[k] + vat[k]
        factor = q.functional_per_invoice / Fraction(10**line.minor_digits)
        net = (book - rec) * factor
        output.append(
            AllocatedLine(
                line.event_id,
                line.asset_id,
                line.category,
                line.minor_digits,
                k,
                p.jurisdiction,
                p.reporting_entity,
                p.functional_currency,
                benefit[k],
                funding[k],
                book,
                rec,
                net if x.treatment == "ppe" else Fraction(0),
                net if x.treatment == "expense" else Fraction(0),
                net if x.treatment == "unresolved" else Fraction(0),
                rec * factor,
                funding[k] * factor,
                benefit[k] * factor,
                (book - funding[k]) * factor,
                x.rights_weight,
                x.classification_reference,
                x.rights_reference,
                x.vat_evidence,
                q.source,
                line.day,
                line.currency,
                line.source,
                q.functional_per_invoice,
                p.project_evidence,
                p.tax_pack_reference,
                p.edition_reference,
            )
        )
    if any(
        sum(getattr(row, name) for row in output) != line.gross_minor
        for name in (
            "benefit_gross_native_minor",
            "funded_gross_native_minor",
            "book_gross_native_minor",
        )
    ):
        raise AssertionError("invoice conservation")
    return tuple(output)


def country_baskets(
    policies: Sequence[ProjectPolicy], rows: Sequence[AllocatedLine]
) -> dict[tuple[str, str, str], dict[str, dict[str, Fraction]]]:
    """Country -> separate entity/currency -> projects; not legal consolidation."""
    contexts = {p.project: p for p in policies}
    if len(contexts) != len(policies):
        raise ValueError("duplicate project policy")
    entity_currency: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    for p in policies:
        key = (p.jurisdiction, p.reporting_entity)
        basis = (
            p.framework,
            p.edition_reference,
            p.functional_currency,
            p.tax_pack_reference,
        )
        if key in entity_currency and entity_currency[key] != basis:
            raise ValueError("inconsistent entity policy within country")
        entity_currency[key] = basis
    seen = set()
    out: dict[tuple[str, str, str], dict[str, dict[str, Fraction]]] = {}
    fields = (
        "accounting_ppe",
        "accounting_expense",
        "unresolved_cost",
        "vat_receivable",
        "funding_cash",
        "beneficiary_cost",
        "unsettled_funding_difference",
    )
    for r in rows:
        if (r.event_id, r.project) in seen:
            raise ValueError("duplicate invoice event/project in basket")
        seen.add((r.event_id, r.project))
        policy = contexts.get(r.project)
        if policy is None or (
            r.jurisdiction,
            r.reporting_entity,
            r.functional_currency,
        ) != (
            policy.jurisdiction,
            policy.reporting_entity,
            policy.functional_currency,
        ):
            raise ValueError("project policy/basket mismatch")
        bucket = out.setdefault(
            (policy.jurisdiction, policy.reporting_entity, policy.functional_currency),
            {},
        )
        totals = bucket.setdefault(policy.project, {k: Fraction(0) for k in fields})
        for field in fields:
            totals[field] += getattr(r, field)
    return out


def allocate_register(
    policies: Sequence[ProjectPolicy],
    entries: Sequence[
        tuple[InvoiceLine, Sequence[Allocation], Sequence[TransactionFX]]
    ],
) -> tuple[AllocatedLine, ...]:
    """Global event identity within this explicitly supplied register."""
    if len({line.event_id for line, _, _ in entries}) != len(entries):
        raise ValueError("duplicate invoice event across register")
    # Within this fixed-rights register, acquisition/construction invoices
    # for the same asset cannot introduce a second incompatible ownership map.
    rights: dict[str, dict[str, Fraction]] = {}
    result: list[AllocatedLine] = []
    for line, shares, fx in entries:
        rows = allocate_invoice(line, policies, shares, fx)
        current = {r.project: r.rights_weight for r in rows if r.rights_weight}
        if current:
            if line.asset_id in rights and rights[line.asset_id] != current:
                raise ValueError(
                    "inconsistent asset rights across acquisition invoices"
                )
            rights[line.asset_id] = current
        result.extend(rows)
    return tuple(result)


@dataclass(frozen=True)
class Component:
    """Depreciable component schedule for standalone shared-accounting controls."""

    component_id: str
    cost: Fraction
    residual: Fraction
    recognized_on: date
    available_on: date
    useful_end: date
    evidence: str

    def __post_init__(self) -> None:
        _label(self.component_id)
        _label(self.evidence)
        _nonnegative(self.cost, self.residual)
        _day(self.recognized_on)
        _day(self.available_on)
        _day(self.useful_end)
        if (
            self.residual > self.cost
            or self.useful_end <= self.available_on
            or self.recognized_on > self.available_on
        ):
            raise ValueError("invalid component residual or useful life")

    def accumulated_depreciation(self, end_exclusive: date) -> Fraction:
        """Compute cumulative depreciation up to ``end_exclusive``."""
        _day(end_exclusive)
        elapsed = max(0, (min(end_exclusive, self.useful_end) - self.available_on).days)
        return (self.cost - self.residual) * Fraction(
            elapsed, (self.useful_end - self.available_on).days
        )

    def carrying_amount(self, end_exclusive: date) -> Fraction:
        """Return carrying amount at ``end_exclusive`` after recognition."""
        return (
            Fraction(0)
            if end_exclusive < self.recognized_on
            else self.cost - self.accumulated_depreciation(end_exclusive)
        )


def prospective_estimate_change(
    component: Component,
    change_on: date,
    residual: Fraction,
    revised_end: date,
    evidence: str,
) -> Component:
    """Prospective basis from the current carrying amount; no historical restatement."""
    _day(change_on)
    if change_on < component.available_on or change_on >= component.useful_end:
        raise ValueError("estimate change outside depreciating period")
    return Component(
        component.component_id,
        component.carrying_amount(change_on),
        residual,
        change_on,
        change_on,
        revised_end,
        evidence,
    )


def ordinary_deferred_tax(
    carrying: Fraction,
    tax_base: Fraction,
    reversal_rate: Fraction,
    *,
    exception_review: str,
    asset_recovery_probable: bool,
    recovery_evidence: str,
) -> dict[str, Fraction]:
    """Ordinary admitted asset difference only; no exception or rate inference."""
    _nonnegative(carrying, tax_base, reversal_rate)
    _label(exception_review)
    _label(recovery_evidence)
    if reversal_rate > 1 or type(asset_recovery_probable) is not bool:
        raise ValueError(
            "explicit enacted reversal rate and recovery judgment required"
        )
    diff = carrying - tax_base
    return {
        "temporary_difference": diff,
        "deferred_tax_liability": max(Fraction(0), diff) * reversal_rate,
        "deferred_tax_asset": (
            max(Fraction(0), -diff) * reversal_rate
            if asset_recovery_probable
            else Fraction(0)
        ),
        "unrecognized_deferred_tax_asset": (
            max(Fraction(0), -diff) * reversal_rate
            if not asset_recovery_probable
            else Fraction(0)
        ),
        "deferred_tax_cash_effect": Fraction(0),
    }


def specific_borrowing_cost(
    cost: Fraction,
    investment_income: Fraction,
    *,
    qualifying: bool,
    expenditures_incurred: bool,
    active_preparation: bool,
    before_available: bool,
    evidence: str,
) -> dict[str, Fraction]:
    """One declared homogeneous period of specific borrowing; no generic debt sizing."""
    _nonnegative(cost, investment_income)
    _label(evidence)
    flags = (qualifying, expenditures_incurred, active_preparation, before_available)
    if any(type(x) is not bool for x in flags):
        raise ValueError("explicit capitalization conditions required")
    capitalized = (
        max(Fraction(0), cost - investment_income) if all(flags) else Fraction(0)
    )
    return {
        "financing_cost": cost,
        "investment_income": investment_income,
        "capitalized_borrowing_cost": capitalized,
        "noncapitalized_net_cost": cost - investment_income - capitalized,
    }


def derecognize(
    component: Component, disposal_on: date, proceeds: Fraction, *, evidence: str
) -> dict[str, Fraction]:
    """Derecognize a component on ``disposal_on`` and return disposal gain/loss."""
    _day(disposal_on)
    _nonnegative(proceeds)
    _label(evidence)
    if disposal_on < component.available_on:
        raise ValueError("pre-use disposal not admitted")
    carrying = component.carrying_amount(disposal_on)
    return {
        "removed_carrying_amount": carrying,
        "proceeds": proceeds,
        "disposal_gain_loss": proceeds - carrying,
    }


def restoration_initial(
    cash: Fraction,
    rate: Fraction,
    years: int,
    *,
    obligation_confirmed: bool,
    probable: bool,
    evidence: str,
) -> Fraction:
    """Simple single declared terminal cash flow; no legal obligation inference."""
    _nonnegative(cash, rate)
    _label(evidence)
    if (
        type(years) is not int
        or years < 1
        or obligation_confirmed is not True
        or probable is not True
    ):
        raise ValueError("present obligation, probable outflow and timing required")
    return cash / (1 + rate) ** years


def impairment_loss(
    carrying: Fraction,
    value_in_use: Fraction,
    fair_value_less_costs: Fraction,
    *,
    cgu_evidence: str,
) -> Fraction:
    """Compute impairment loss as excess of carrying over recoverable amount."""
    _nonnegative(carrying, value_in_use, fair_value_less_costs)
    _label(cgu_evidence)
    return max(Fraction(0), carrying - max(value_in_use, fair_value_less_costs))


def pre_use_sales(
    revenue: Fraction, associated_cost: Fraction, *, amended_edition_reference: str
) -> dict[str, Fraction]:
    """Record pre-use test proceeds and costs in profit or loss (zero PPE offset)."""
    _nonnegative(revenue, associated_cost)
    _label(amended_edition_reference)
    return {
        "revenue": revenue,
        "associated_cost": associated_cost,
        "profit_loss": revenue - associated_cost,
        "ppe_offset": Fraction(0),
    }
