"""Opt-in Sri Lankan statutory computation, with explicit project evidence.

No source authentication, automatic relief, default scenario binding, or
accounting compliance determination. Amounts are exact rational LKR unless
the field explicitly names USD. Assessment years begin on 1 April. Scope:
ordinary resident company, single unrestricted taxable business, no holiday,
no disposals or partial-use asset, no opening losses unless supplied via a
complete preceding population. See #1841/#2053 for primary source research.

GWTF ARCH-01: every statutory rate, window, life, ECA band and valuation
uplift is read from ``config/lk_statutory/terms.yaml`` (with its statute
locator and hashed source); the receipt records that file's SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, fields
from datetime import date
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Sequence, TypeVar

import yaml

TERMS_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "lk_statutory" / "terms.yaml"
)
TERMS_SCHEMA = "dutchbay.lk_statutory_terms.v1"


@dataclass(frozen=True)
class StatutoryTerms:
    """Sri Lankan statutory values read from ``config/lk_statutory/terms.yaml``.

    GWTF ARCH-01: no statutory rate, window, band or threshold is written in
    this module. Each field is a governed config value with its statute
    locator and hashed source (see the YAML file).
    """

    assessment_year_first: int
    assessment_year_last: int
    cit_standard_rate: Fraction
    ordinary_loss_carryforward_years: int
    eca_loss_carryforward_years: int
    financial_cost_carryforward_years: int
    financial_cost_equity_multiple: Fraction
    class_1_3_life_years: int
    class_4_life_years: int
    eca_existing_threshold_usd: Fraction
    eca_large_threshold_usd: Fraction
    eca_special_scope_limit_usd: Fraction
    eca_standard_multiple: Fraction
    eca_large_multiple: Fraction
    eca_northern_multiple: Fraction
    eca_new_undertaking_threshold_usd: Fraction
    eca_new_undertaking_first_year: int
    eca_new_undertaking_multiple: Fraction
    import_valuation_first_day: date
    import_value_uplift: Fraction
    source_sha256: str

    def __post_init__(self) -> None:
        if not 0 < self.cit_standard_rate < 1:
            raise ValueError("statutory CIT rate must lie in (0, 1)")
        if not self.assessment_year_first < self.assessment_year_last:
            raise ValueError("statutory assessment year range is empty")
        if (
            min(
                self.ordinary_loss_carryforward_years,
                self.eca_loss_carryforward_years,
                self.financial_cost_carryforward_years,
                self.class_1_3_life_years,
                self.class_4_life_years,
            )
            < 1
        ):
            raise ValueError("statutory windows and lives must be positive years")
        if not (
            0
            < self.eca_new_undertaking_threshold_usd
            < self.eca_existing_threshold_usd
            < self.eca_large_threshold_usd
            < self.eca_special_scope_limit_usd
        ):
            raise ValueError("ECA investment bands must be strictly increasing")
        if (
            min(
                self.financial_cost_equity_multiple,
                self.eca_standard_multiple,
                self.eca_large_multiple,
                self.eca_northern_multiple,
                self.eca_new_undertaking_multiple,
            )
            <= 0
            or self.import_value_uplift < 1
        ):
            raise ValueError("statutory multiples must be positive")


_INT_TERMS = {
    "assessment_year_first",
    "assessment_year_last",
    "ordinary_loss_carryforward_years",
    "eca_loss_carryforward_years",
    "financial_cost_carryforward_years",
    "class_1_3_life_years",
    "class_4_life_years",
    "eca_new_undertaking_first_year",
}
_DATE_TERMS = {"import_valuation_first_day"}


def load_statutory_terms(path: Path | str = TERMS_PATH) -> StatutoryTerms:
    """Load and validate the governed Sri Lankan statutory terms file.

    Args:
        path: YAML file in the ``dutchbay.lk_statutory_terms.v1`` schema.

    Returns:
        Exact statutory terms, carrying the file's SHA-256.

    Raises:
        ValueError: If the schema, field set, a value or a source is invalid.
    """
    raw = Path(path).read_bytes()
    doc = yaml.safe_load(raw)
    if not isinstance(doc, dict) or doc.get("schema") != TERMS_SCHEMA:
        raise ValueError(f"statutory terms must use schema {TERMS_SCHEMA}")
    terms = doc.get("terms")
    names = {f.name for f in fields(StatutoryTerms)} - {"source_sha256"}
    if not isinstance(terms, dict) or set(terms) != names:
        raise ValueError("exact statutory term fields required")
    values: dict[str, Any] = {}
    for name in sorted(names):
        entry = terms[name]
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("value"), str)
            or not isinstance(entry.get("sources"), list)
        ):
            raise ValueError(f"statutory term {name} needs a string value and sources")
        _source(entry.get("clause", ""))
        text = entry["value"]
        if name in _DATE_TERMS:
            values[name] = date.fromisoformat(text)
        elif name in _INT_TERMS:
            if not re.fullmatch(r"[0-9]+", text):
                raise ValueError(f"statutory term {name} must be a whole number")
            values[name] = int(text)
        else:
            values[name] = _rational(text)
    return StatutoryTerms(**values, source_sha256=hashlib.sha256(raw).hexdigest())


@lru_cache(maxsize=1)
def default_terms() -> StatutoryTerms:
    """Return the governed statutory terms, loaded once per process.

    Returns:
        Terms read from ``config/lk_statutory/terms.yaml``.
    """
    return load_statutory_terms()


def _terms(terms: StatutoryTerms | None) -> StatutoryTerms:
    return default_terms() if terms is None else terms


def _amount(*values: Fraction) -> None:
    if any(not isinstance(v, Fraction) or v < 0 for v in values):
        raise ValueError("nonnegative exact rational amount required")


def _source(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("explicit source reference required")


def _year(value: int, terms: StatutoryTerms | None = None) -> None:
    t = _terms(terms)
    if (
        type(value) is not int
        or not t.assessment_year_first <= value <= t.assessment_year_last
    ):
        raise ValueError("assessment start year outside admitted period")


@dataclass(frozen=True)
class ProjectTaxScope:
    """Explicitly declared Sri Lankan ordinary single-business statutory tax scope."""

    project_id: str
    taxpayer_id: str
    jurisdiction: Literal["LK"]
    source_pack: str
    applicability_reference: str
    complete_population_reference: str
    ordinary_single_business_no_relief: bool

    def __post_init__(self) -> None:
        for value in (
            self.project_id,
            self.taxpayer_id,
            self.source_pack,
            self.applicability_reference,
            self.complete_population_reference,
        ):
            _source(value)
        if self.ordinary_single_business_no_relief is not True:
            raise ValueError(
                "ordinary single-business taxable scope must be explicitly declared"
            )
        if self.jurisdiction != "LK":
            raise ValueError("Sri Lanka statutory scope required")


@dataclass(frozen=True)
class FinancialCostYear:
    """One assessment year's financial cost and thin-capitalization base inputs."""

    year: int
    cost: Fraction
    instrument_value: Fraction
    issued_capital_and_eligible_reserves: Fraction
    evidence: str

    def __post_init__(self) -> None:
        _year(self.year)
        _amount(
            self.cost, self.instrument_value, self.issued_capital_and_eligible_reserves
        )
        _source(self.evidence)
        if self.cost and not self.instrument_value:
            raise ValueError("positive instrument base required for financial costs")


@dataclass(frozen=True)
class CostLimitResult:
    """Section 18(2)(b),(3) financial-cost deduction, denial, and vintage result."""

    year: int
    current_limit: Fraction
    current_deduction: Fraction
    prior_deduction: Fraction
    current_denial: Fraction
    expired: Fraction
    closing_vintages: tuple[tuple[int, Fraction], ...]

    @property
    def total_deduction(self) -> Fraction:
        """Return total deductible financial cost for the assessment year.

        Returns:
            Sum of current-year and carried-forward prior-year deductions.
        """
        return self.current_deduction + self.prior_deduction


def financial_cost_ledger(
    periods: Sequence[FinancialCostYear],
    terms: StatutoryTerms | None = None,
) -> tuple[CostLimitResult, ...]:
    """Section 18(2)(b),(3): current cost first, oldest unexpired denied costs next.

    Requires a complete contiguous assessment-year population starting with
    no denied costs. In zero-cost years reuse the last cost-incurring year's
    inputs, as the statutory proviso directs. No inferred equity or interest
    base from gearing; the inputs must be separately evidenced.
    """
    if not periods or any(
        b.year != a.year + 1 for a, b in zip(periods, periods[1:], strict=False)
    ):
        raise ValueError("complete consecutive financial-cost years required")
    t = _terms(terms)
    window = t.financial_cost_carryforward_years
    prior_basis: FinancialCostYear | None = None
    vintages: list[tuple[int, Fraction]] = []
    rows = []
    for p in periods:
        expired = sum((v for y, v in vintages if p.year - y > window), Fraction(0))
        live = [(y, v) for y, v in vintages if p.year - y <= window]
        if p.cost:
            prior_basis = p
        limit = Fraction(0)
        if prior_basis is not None:
            limit = (
                prior_basis.cost
                * t.financial_cost_equity_multiple
                * prior_basis.issued_capital_and_eligible_reserves
                / prior_basis.instrument_value
            )
        current = min(p.cost, limit)
        denied = p.cost - current
        capacity = max(Fraction(0), limit - current)
        used = Fraction(0)
        closing = []
        for y, value in live:
            take = min(value, capacity)
            used += take
            capacity -= take
            if value > take:
                closing.append((y, value - take))
        if denied:
            closing.append((p.year, denied))
        if sum(v for _, v in vintages) + denied != expired + used + sum(
            v for _, v in closing
        ):
            raise AssertionError("financial cost vintage conservation")
        vintages = closing
        rows.append(
            CostLimitResult(
                p.year, limit, current, used, denied, expired, tuple(closing)
            )
        )
    return tuple(rows)


@dataclass(frozen=True)
class TaxAsset:
    """Depreciable statutory tax asset in Inland Revenue Act class 1–4."""

    asset_id: str
    statutory_class: Literal[1, 2, 3, 4]
    cost_lkr: Fraction
    first_owned_used_year: int
    classification_evidence: str
    ownership_use_evidence: str

    def __post_init__(self) -> None:
        for v in (
            self.asset_id,
            self.classification_evidence,
            self.ownership_use_evidence,
        ):
            _source(v)
        _amount(self.cost_lkr)
        _year(self.first_owned_used_year)
        if type(self.statutory_class) is not int or self.statutory_class not in (
            1,
            2,
            3,
            4,
        ):
            raise ValueError("explicit statutory class 1–4 required")

    @property
    def life(self) -> int:
        """Return statutory straight-line tax depreciation life from governed terms.

        Returns:
            The class 4 life for buildings/structures, else the classes 1–3 life.
        """
        return self.life_years()

    def life_years(self, terms: StatutoryTerms | None = None) -> int:
        """Return the statutory life in years under ``terms``.

        Args:
            terms: Statutory terms; the governed config file when omitted.

        Returns:
            Class 4 life for buildings/structures, else the classes 1–3 life.
        """
        t = _terms(terms)
        return (
            t.class_4_life_years
            if self.statutory_class == 4
            else t.class_1_3_life_years
        )

    def ordinary_allowance(
        self, year: int, terms: StatutoryTerms | None = None
    ) -> Fraction:
        """Compute ordinary statutory capital allowance for ``year``.

        Args:
            year: Assessment start year.
            terms: Statutory terms; the governed config file when omitted.

        Returns:
            Exact rational LKR allowance for ``year``, or ``Fraction(0)`` outside life.

        Raises:
            ValueError: If ``year`` is outside the admitted assessment period.
        """
        _year(year, terms)
        life = self.life_years(terms)
        return (
            self.cost_lkr / life
            if self.first_owned_used_year <= year < self.first_owned_used_year + life
            else Fraction(0)
        )

    def remaining_basis(
        self, year: int, terms: StatutoryTerms | None = None
    ) -> Fraction:
        """Compute closing ordinary statutory tax basis at the end of ``year``.

        Args:
            year: Assessment start year.
            terms: Statutory terms; the governed config file when omitted.

        Returns:
            Remaining undepreciated statutory basis in exact rational LKR.

        Raises:
            ValueError: If ``year`` is outside the admitted assessment period.
        """
        _year(year, terms)
        if year < self.first_owned_used_year:
            return Fraction(0)
        life = self.life_years(terms)
        return self.cost_lkr * (
            1 - Fraction(min(year - self.first_owned_used_year + 1, life), life)
        )


@dataclass(frozen=True)
class EnhancedClaim:
    """One separately admitted, same-assessment-year new undertaking claim.

    Excludes expansion, multi-year completion, >USD1bn special loss window,
    state-owned-company cases, intangibles and mixed-region allocations.
    Eligible LKR expenditure and USD investment test are independently declared.
    """

    year: int
    eligible_asset_ids: tuple[str, ...]
    investment_usd: Fraction
    eligible_expenditure_lkr: Fraction
    northern: bool
    eligibility_reference: str
    investment_completion_reference: str
    investment_lkr_per_usd: Fraction
    investment_conversion_reference: str
    loss_attribution_reference: str

    def __post_init__(self) -> None:
        _year(self.year)
        _amount(self.investment_usd, self.eligible_expenditure_lkr)
        _source(self.eligibility_reference)
        _source(self.investment_completion_reference)
        _source(self.investment_conversion_reference)
        _source(self.loss_attribution_reference)
        _amount(self.investment_lkr_per_usd)
        if (
            not self.investment_lkr_per_usd
            or self.investment_usd * self.investment_lkr_per_usd
            != self.eligible_expenditure_lkr
        ):
            raise ValueError(
                "declared investment USD and LKR expenditure must reconcile"
            )
        if (
            type(self.northern) is not bool
            or not self.eligible_asset_ids
            or len(set(self.eligible_asset_ids)) != len(self.eligible_asset_ids)
        ):
            raise ValueError(
                "explicit nonoverlapping ECA asset cohort and region required"
            )
        self.check_scope()

    def check_scope(self, terms: StatutoryTerms | None = None) -> None:
        """Refuse a claim above the special ECA loss-window scope limit.

        Args:
            terms: Statutory terms; the governed config file when omitted.

        Raises:
            ValueError: If the investment exceeds the admitted scope limit.
        """
        if self.investment_usd > _terms(terms).eca_special_scope_limit_usd:
            raise ValueError("special 25-year ECA loss scope not admitted")

    def rate(self, terms: StatutoryTerms | None = None) -> Fraction:
        """Return statutory enhanced capital allowance multiplier for the claim.

        Args:
            terms: Statutory terms; the governed config file when omitted.

        Returns:
            Exact rational multiplier from the governed ECA bands.

        Raises:
            ValueError: If the investment falls outside admitted statutory bands.
        """
        t = _terms(terms)
        self.check_scope(t)
        if self.investment_usd > t.eca_existing_threshold_usd:
            if self.northern:
                return t.eca_northern_multiple
            if self.investment_usd > t.eca_large_threshold_usd:
                return t.eca_large_multiple
            return t.eca_standard_multiple
        if (
            self.year >= t.eca_new_undertaking_first_year
            and self.investment_usd > t.eca_new_undertaking_threshold_usd
        ):
            return t.eca_new_undertaking_multiple
        raise ValueError("claim outside admitted new-undertaking band")


@dataclass(frozen=True)
class TaxYear:
    """One assessment year's financial-cost and operating-income inputs."""

    financial_cost: FinancialCostYear
    taxable_operating_income_before_allowances_and_finance: Fraction
    income_evidence: str

    def __post_init__(self) -> None:
        if not isinstance(
            self.taxable_operating_income_before_allowances_and_finance, Fraction
        ):
            raise ValueError("exact signed taxable operating income required")
        _source(self.income_evidence)


@dataclass(frozen=True)
class AssessmentResult:
    """Computed statutory tax assessment outputs and loss-pool balances for one year."""

    year: int
    financial_cost: CostLimitResult
    ordinary_allowance: Fraction
    enhanced_allowance: Fraction
    ordinary_tax_basis_remaining: Fraction
    loss_offset: Fraction
    taxable_income: Fraction
    current_tax: Fraction
    loss_expired: Fraction
    closing_losses: tuple[tuple[int, int, Fraction], ...]


def assess(
    scope: ProjectTaxScope,
    years: Sequence[TaxYear],
    assets: Sequence[TaxAsset],
    claims: Sequence[EnhancedClaim] = (),
    terms: StatutoryTerms | None = None,
) -> tuple[AssessmentResult, ...]:
    """Full scoped assessment population at the governed standard rate, no other income.

    Rates, loss windows, lives and ECA bands come from ``terms`` (the governed
    ``config/lk_statutory/terms.yaml`` when omitted). Ordinary losses use the
    ordinary carryforward window; the explicitly declared incremental ECA-loss
    attribution policy uses the ECA window for the ECA portion. Earliest
    expiry first is the declared utilization policy.
    Does not determine entitlement, calculate disposal balancing charges,
    cross-business offsets, pre-operating costs or an actual tax return.
    """
    if not isinstance(scope, ProjectTaxScope):
        raise ValueError("explicit project and taxpayer scope required")
    t = _terms(terms)
    costs = financial_cost_ledger([y.financial_cost for y in years], t)
    for cost_row in costs:
        _year(cost_row.year, t)
    by_asset = {a.asset_id: a for a in assets}
    if not assets or len(by_asset) != len(assets):
        raise ValueError("unique asset population required")
    first, last = costs[0].year, costs[-1].year
    if any(not first <= a.first_owned_used_year <= last for a in assets):
        raise ValueError("asset cohort outside complete assessment population")
    by_year: dict[int, Fraction] = {}
    claimed: set[str] = set()
    for c in claims:
        if (
            c.year in by_year
            or not first <= c.year <= last
            or claimed.intersection(c.eligible_asset_ids)
        ):
            raise ValueError("duplicate, stacked or out-of-population ECA claim")
        if any(
            k not in by_asset or by_asset[k].first_owned_used_year != c.year
            for k in c.eligible_asset_ids
        ):
            raise ValueError(
                "ECA asset identity/year mismatch; only same-year assets admitted"
            )
        if c.eligible_expenditure_lkr != sum(
            by_asset[k].cost_lkr for k in c.eligible_asset_ids
        ):
            raise ValueError("eligible ECA expenditure must reconcile to asset cohort")
        claimed.update(c.eligible_asset_ids)
        by_year[c.year] = c.eligible_expenditure_lkr * c.rate(t)
    losses: list[tuple[int, int, Fraction]] = []
    results = []
    for row, cost in zip(years, costs, strict=True):
        y = cost.year
        ordinary = sum((a.ordinary_allowance(y, t) for a in assets), Fraction(0))
        enhanced = by_year.get(y, Fraction(0))
        pre = (
            row.taxable_operating_income_before_allowances_and_finance
            - cost.total_deduction
            - ordinary
        )
        taxable = max(Fraction(0), pre - enhanced)
        expired = sum((v for origin, expiry, v in losses if expiry < y), Fraction(0))
        live = sorted(
            (origin, expiry, v) for origin, expiry, v in losses if expiry >= y
        )
        closing = []
        offset = Fraction(0)
        for origin, expiry, v in sorted(live, key=lambda r: (r[1], r[0])):
            used = min(v, taxable)
            taxable -= used
            offset += used
            if v > used:
                closing.append((origin, expiry, v - used))
        ordinary_loss = max(Fraction(0), -pre)
        enhanced_loss = max(Fraction(0), enhanced - pre) - ordinary_loss
        if ordinary_loss:
            closing.append((y, y + t.ordinary_loss_carryforward_years, ordinary_loss))
        if enhanced_loss:
            closing.append((y, y + t.eca_loss_carryforward_years, enhanced_loss))
        if sum(
            v for _, _, v in losses
        ) + ordinary_loss + enhanced_loss != expired + offset + sum(
            v for _, _, v in closing
        ):
            raise AssertionError("income loss conservation")
        losses = closing
        results.append(
            AssessmentResult(
                y,
                cost,
                ordinary,
                enhanced,
                sum((a.remaining_basis(y, t) for a in assets), Fraction(0)),
                offset,
                taxable,
                taxable * t.cit_standard_rate,
                expired,
                tuple(closing),
            )
        )
    return tuple(results)


@dataclass(frozen=True)
class ImportInvoice:
    """One ordinary unsuspended Sri Lankan customs/VAT/SSCL import invoice."""

    event_id: str
    project_id: str
    day: date
    hs_code: str
    origin: str
    cif_lkr: Fraction
    duty_lkr: Fraction
    cess_lkr: Fraction
    pal_lkr: Fraction
    excise_lkr: Fraction
    surcharge_lkr: Fraction
    vat_rate: Fraction
    sscl_rate: Fraction
    recoverable_vat_fraction: Fraction
    customs_evidence: str
    vat_evidence: str
    ordinary_valuation_no_suspension: bool

    def __post_init__(self) -> None:
        for v in (
            self.event_id,
            self.project_id,
            self.origin,
            self.customs_evidence,
            self.vat_evidence,
        ):
            _source(v)
        if self.ordinary_valuation_no_suspension is not True:
            raise ValueError("ordinary unsuspended import valuation required")
        if (
            type(self.day) is not date
            or self.day < default_terms().import_valuation_first_day
        ):
            raise ValueError("import date outside admitted valuation formula")
        if (
            not isinstance(self.hs_code, str)
            or len(self.hs_code) not in (6, 8, 10)
            or not self.hs_code.isascii()
            or not self.hs_code.isdigit()
        ):
            raise ValueError("explicit numeric HS code required")
        _amount(
            self.cif_lkr,
            self.duty_lkr,
            self.cess_lkr,
            self.pal_lkr,
            self.excise_lkr,
            self.surcharge_lkr,
            self.vat_rate,
            self.sscl_rate,
            self.recoverable_vat_fraction,
        )
        if any(
            v > 1
            for v in (self.vat_rate, self.sscl_rate, self.recoverable_vat_fraction)
        ):
            raise ValueError("invalid tax or recovery fraction")


@dataclass(frozen=True)
class ImportResult:
    """Computed customs tax base, VAT, SSCL, and net acquisition cost for an invoice."""

    event_id: str
    hs_code: str
    tax_value_lkr: Fraction
    vat_lkr: Fraction
    sscl_lkr: Fraction
    recoverable_vat_lkr: Fraction
    gross_cash_lkr: Fraction
    net_acquisition_cost_lkr: Fraction


def import_ledger(
    scope: ProjectTaxScope,
    invoices: Sequence[ImportInvoice],
    terms: StatutoryTerms | None = None,
) -> tuple[ImportResult, ...]:
    """Declared payable HS-specific levy inputs, no rate lookup or inferred relief.

    VAT Act s6, Customs guide pp11–12. Ordinary imports only; no suspended
    amounts, special commodity levy or statutory valuation exception.
    Net acquisition cost is not itself an accounting recognition decision.
    """
    if len({x.event_id for x in invoices}) != len(invoices):
        raise ValueError("duplicate import event identity")
    t = _terms(terms)
    output = []
    for i in invoices:
        if i.project_id != scope.project_id:
            raise ValueError("invoice project mismatch")
        if i.day < t.import_valuation_first_day:
            raise ValueError("import date outside admitted valuation formula")
        levies = i.duty_lkr + i.cess_lkr + i.pal_lkr + i.excise_lkr + i.surcharge_lkr
        base = i.cif_lkr * t.import_value_uplift + levies
        vat = base * i.vat_rate
        sscl = base * i.sscl_rate
        recoverable = vat * i.recoverable_vat_fraction
        gross = i.cif_lkr + levies + vat + sscl
        output.append(
            ImportResult(
                i.event_id,
                i.hs_code,
                base,
                vat,
                sscl,
                recoverable,
                gross,
                gross - recoverable,
            )
        )
    return tuple(output)


_T = TypeVar("_T")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"duplicate JSON field: {k}")
        result[k] = v
    return result


def _rational(x: Any) -> Fraction:
    if (
        not isinstance(x, str)
        or len(x) > 100
        or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+|/[1-9][0-9]*)?", x)
    ):
        raise ValueError("exact rational string required")
    return Fraction(x)


def _record(
    cls: type[_T], value: Any, amounts: tuple[str, ...] = (), **extra: Any
) -> _T:
    if (
        not isinstance(value, dict)
        or set(value) | set(extra) != {f.name for f in fields(cls)}  # type: ignore[arg-type]
        or set(value) & set(extra)
    ):
        raise ValueError(f"exact {cls.__name__} fields required")
    data = dict(value)
    for name in amounts:
        data[name] = _rational(data[name])
    return cls(**data, **extra)


def _list(x: Any) -> list[Any]:
    if not isinstance(x, list):
        raise ValueError("explicit list required")
    return x


def _default(x: Any) -> str:
    if isinstance(x, Fraction):
        return str(x)
    if type(x) is date:
        return x.isoformat()
    raise TypeError(type(x).__name__)


def run_request(raw: bytes) -> dict[str, Any]:
    """Parse and evaluate a strict Sri Lanka statutory ledger JSON request.

    Statutory values come from the governed ``config/lk_statutory/terms.yaml``;
    the receipt records that file's SHA-256.

    Args:
        raw: UTF-8 JSON request bytes with exact top-level schema keys.

    Returns:
        Canonical JSON-safe receipt dictionary including ``receipt_sha256``.

    Raises:
        ValueError: On malformed JSON, duplicate keys, invalid types, or domain failures.
    """
    r = json.loads(raw, object_pairs_hook=_pairs)
    if not isinstance(r, dict) or set(r) != {
        "scope",
        "years",
        "assets",
        "claims",
        "invoices",
    }:
        raise ValueError("exact statutory ledger request fields required")
    scope = _record(ProjectTaxScope, r["scope"])
    years = []
    for row in _list(r["years"]):
        if not isinstance(row, dict) or set(row) != {
            "financial_cost",
            "taxable_operating_income_before_allowances_and_finance",
            "income_evidence",
        }:
            raise ValueError("exact tax year fields required")
        cost = _record(
            FinancialCostYear,
            row["financial_cost"],
            ("cost", "instrument_value", "issued_capital_and_eligible_reserves"),
        )
        years.append(
            _record(
                TaxYear,
                {k: v for k, v in row.items() if k != "financial_cost"},
                ("taxable_operating_income_before_allowances_and_finance",),
                financial_cost=cost,
            )
        )
    assets = [_record(TaxAsset, x, ("cost_lkr",)) for x in _list(r["assets"])]
    claims = []
    for row in _list(r["claims"]):
        if not isinstance(row, dict) or not all(
            isinstance(x, str) for x in _list(row.get("eligible_asset_ids"))
        ):
            raise ValueError("explicit ECA asset list required")
        claims.append(
            _record(
                EnhancedClaim,
                {k: v for k, v in row.items() if k != "eligible_asset_ids"},
                (
                    "investment_usd",
                    "eligible_expenditure_lkr",
                    "investment_lkr_per_usd",
                ),
                eligible_asset_ids=tuple(row["eligible_asset_ids"]),
            )
        )
    invoices = []
    for row in _list(r["invoices"]):
        if not isinstance(row, dict) or not isinstance(row.get("day"), str):
            raise ValueError("explicit invoice ISO date required")
        day = date.fromisoformat(row["day"])
        if day.isoformat() != row["day"]:
            raise ValueError("canonical invoice ISO date required")
        invoices.append(
            _record(
                ImportInvoice,
                {k: v for k, v in row.items() if k != "day"},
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
                day=day,
            )
        )
    terms = default_terms()
    results = assess(scope, years, assets, claims, terms)
    receipt = {
        "schema": "lk-statutory-ledger-v1",
        "authority": "declared_scope_internal_screening_not_authenticated",
        "source_request_sha256": hashlib.sha256(raw).hexdigest(),
        "scope": asdict(scope),
        "assessment_rows": [asdict(x) for x in results],
        "import_rows": [asdict(x) for x in import_ledger(scope, invoices, terms)],
        "statutory_terms": {
            "path": "config/lk_statutory/terms.yaml",
            "sha256": terms.source_sha256,
        },
        "limitations": (
            "No active tax pack migration, canonical CFADS substitution, "
            "legal opinion or release authority."
        ),
    }
    canonical = json.dumps(
        receipt,
        sort_keys=True,
        separators=(",", ":"),
        default=_default,
        allow_nan=False,
    )
    decoded: dict[str, Any] = json.loads(canonical)
    return decoded | {"receipt_sha256": hashlib.sha256(canonical.encode()).hexdigest()}
