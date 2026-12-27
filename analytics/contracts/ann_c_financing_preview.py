"""Bounded synthetic ANN-C package 13 reconciliation.

Consumes the existing debt-layer and funding disclosures; does not calculate
debt, price costs, invoke an engine or establish actual source eligibility.
The deliberately narrow contract covers one USD-only project and exact cents.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Any, Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.core.strict_validation import validate_dataclass_scalars


@dataclass(frozen=True)
class IdcPeriod:
    """Independently declared construction year and its IDC line population."""

    year: int
    line_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class FundingScope:
    """Closed single-project construction scope, bound to the A01 manifest."""

    register_sha256: str
    project_id: str
    nonfee_capex_ids: tuple[str, ...]
    fee_ids: tuple[str, ...]
    idc_periods: tuple[IdcPeriod, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class FundingPreview:
    """Exact USD cents; fees are a disclosure within gross CAPEX, not an addend."""

    register_sha256: str
    project_id: str
    line_hashes: tuple[tuple[str, str], ...]
    nonfee_capex_cents: int
    fee_in_capex_cents: int
    gross_capex_cents: int
    idc_by_year_cents: tuple[tuple[int, int], ...]
    idc_cents: int
    debt_before_idc_cents: int
    funded_dsra_cents: int
    senior_debt_cents: int
    equity_cents: int
    uses_cents: int
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _label(value: object) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} mapping required")
    return value


def _cents(value: object, label: str, *, engine_raw: bool = False) -> int:
    # The funding producer publishes round(value, 2). Compare raw engine
    # amounts at that same boundary; native authored lines must already be
    # exact cents. Refuse any rounding allocation drift across periods.
    if type(value) not in (int, float, Decimal):
        raise ValueError(f"{label} requires numeric USD amount")
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{label} requires finite nonnegative USD amount")
    if engine_raw:
        amount = Decimal(str(round(float(amount), 2)))
    cents = Fraction(amount) * 100
    if cents.denominator != 1:
        raise ValueError(f"{label} requires exact USD cents")
    return cents.numerator


def _tranche_value(values: object, label: str, *, upper: bool) -> int:
    data = _mapping(values, label)
    keys = ("LKR", "USD", "DFI") if upper else ("lkr", "usd", "dfi")
    if set(data) != set(keys):
        raise ValueError(f"{label} tranche identity mismatch")
    for key in (keys[0], keys[2]):
        # No implicit conversion or waiver of a small non-USD tranche.
        if type(data[key]) not in (int, float) or data[key] != 0:
            raise ValueError("USD-only funding scope required")
    return _cents(data[keys[1]], label, engine_raw=True)


def reconcile_funding(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    scope: FundingScope,
    debt_layer: Mapping[str, Any],
    debt_result: Mapping[str, Any],
) -> FundingPreview:
    """Reconcile a closed USD-only, single-owner, exact-cent construction fixture.

    Caller supplies the same synthetic run's raw debt layer and published plan.
    Matching values do not authenticate their origin or prove accounting policy.
    Other ledgers, FX, shared ownership, and rounding allocations need separate
    qualified contracts. No effective model configuration is returned.
    """
    validated = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals
    )
    if (
        type(scope) is not FundingScope
        or scope.register_sha256 != validated.manifest_sha256
        or not _label(scope.project_id)
        or type(scope.nonfee_capex_ids) is not tuple
        or not scope.nonfee_capex_ids
        or type(scope.fee_ids) is not tuple
        or type(scope.idc_periods) is not tuple
        or not scope.idc_periods
    ):
        raise ValueError("closed funding scope/register identity required")
    for period in scope.idc_periods:
        if (
            type(period) is not IdcPeriod
            or type(period.year) is not int
            or not 1 <= period.year <= 9999
            or type(period.line_ids) is not tuple
        ):
            raise ValueError("explicit IDC period scope required")
    years = tuple(p.year for p in scope.idc_periods)
    if years != tuple(range(years[0], years[0] + len(years))):
        raise ValueError("IDC construction years must be consecutive")
    ids = (
        scope.nonfee_capex_ids
        + scope.fee_ids
        + tuple(x for p in scope.idc_periods for x in p.line_ids)
    )
    lines = {row.line_id: row for row in register.lines}
    if (
        any(not _label(x) for x in ids)
        or len(set(ids)) != len(ids)
        or set(ids) != set(lines)
    ):
        raise ValueError("exact unique funding line coverage required")

    def total(
        group: tuple[str, ...], *, financing: bool, year: int | None = None
    ) -> int:
        cents = 0
        for key in group:
            row = lines[key]
            if (
                row.status is not CostStatus.SYNTHETIC
                or row.currency != "USD"
                or row.owner_allocations != ((scope.project_id, Decimal("1")),)
                or row.amount_native is None
            ):
                raise ValueError("synthetic USD-only single-owner line required")
            if financing:
                if row.package != 13 or row.ledger is not Ledger.FINANCING:
                    raise ValueError("fee/IDC requires package 13 financing ledger")
            elif row.package == 13 or row.ledger is not Ledger.PHYSICAL_CAPEX:
                raise ValueError("nonfee CAPEX requires separate physical ledger")
            if year is not None and row.event_year != year:
                raise ValueError("IDC event year mismatch")
            cents += _cents(row.amount_native, key)
        return cents

    capex = total(scope.nonfee_capex_ids, financing=False)
    fees = total(scope.fee_ids, financing=True)
    by_year = tuple(
        (period.year, total(period.line_ids, financing=True, year=period.year))
        for period in scope.idc_periods
    )
    idc = sum(value for _, value in by_year)

    core = _mapping(debt_layer, "debt layer")
    plan = _mapping(debt_result, "debt plan")
    for payload in (core, plan):
        n = payload.get("construction_periods")
        if type(n) is not int or n != len(years):
            raise ValueError("construction period count mismatch")
    schedule = _mapping(core.get("idc_schedule"), "IDC schedule")
    if set(schedule) != {"LKR", "USD", "DFI"}:
        raise ValueError("IDC schedule tranche identity mismatch")
    for key in ("LKR", "USD", "DFI"):
        values = schedule[key]
        if type(values) not in (list, tuple) or len(values) != len(years):
            raise ValueError("IDC schedule length mismatch")
        if key != "USD" and any(type(v) not in (int, float) or v != 0 for v in values):
            raise ValueError("USD-only IDC schedule required")
    if tuple(
        _cents(v, "IDC period", engine_raw=True) for v in schedule["USD"]
    ) != tuple(amount for _, amount in by_year):
        raise ValueError("IDC period amount mismatch")
    if any(
        value != idc
        for value in (
            _cents(core.get("total_idc_capitalized"), "core IDC", engine_raw=True),
            _cents(plan.get("total_idc"), "plan IDC", engine_raw=True),
            _tranche_value(core.get("idc_by_tranche"), "core IDC", upper=True),
            _tranche_value(plan.get("idc_by_tranche"), "plan IDC", upper=False),
        )
    ):
        raise ValueError("IDC aggregate or tranche mismatch")
    debt = _cents(core.get("debt_total"), "core debt", engine_raw=True)
    if debt != _cents(plan.get("debt_total"), "plan debt", engine_raw=True):
        raise ValueError("debt principal mismatch")
    senior = debt + idc
    if any(
        value != senior
        for value in (
            _tranche_value(
                core.get("principal_after_idc"), "core principal", upper=True
            ),
            _tranche_value(
                plan.get("principal_by_tranche"), "plan principal", upper=False
            ),
        )
    ):
        raise ValueError("capitalized debt principal mismatch")

    funding = _mapping(plan.get("funding"), "funding")
    balance = _mapping(funding.get("sources_and_uses"), "sources and uses")
    uses = _mapping(balance.get("uses"), "uses")
    sources = _mapping(balance.get("sources"), "sources")
    gross = capex + fees
    reserve = _cents(uses.get("initial_dsra_usd"), "DSRA")
    equity = _cents(sources.get("equity_usd"), "equity")
    total_uses = gross + idc + reserve
    if (
        _cents(funding.get("financing_fees_in_capex_usd"), "fee disclosure") != fees
        or _cents(uses.get("capex_usd"), "gross CAPEX") != gross
        or _cents(uses.get("import_levies_usd"), "import levies") != 0
        or _cents(uses.get("idc_usd"), "funded IDC") != idc
        or _cents(funding.get("initial_dsra_usd"), "funding DSRA") != reserve
        or type(funding.get("fund_at_close")) is not bool
        or (reserve != 0 and funding["fund_at_close"] is not True)
        or _cents(sources.get("senior_debt_usd"), "senior debt") != senior
        or debt > gross
        or equity != gross - debt + reserve
        or senior + equity != total_uses
        or _cents(balance.get("uses_total_usd"), "total uses") != total_uses
        or _cents(balance.get("sources_total_usd"), "total sources") != total_uses
        or balance.get("balanced") is not True
    ):
        raise ValueError("funding sources/uses mismatch or duplicated fee/IDC")
    return FundingPreview(
        validated.manifest_sha256,
        scope.project_id,
        tuple((key, line_sha256(lines[key])) for key in sorted(ids)),
        capex,
        fees,
        gross,
        by_year,
        idc,
        debt,
        reserve,
        senior,
        equity,
        total_uses,
    )
