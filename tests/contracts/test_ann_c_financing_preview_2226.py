"""Synthetic package 13 tests against the existing debt engine."""

from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.contracts.ann_c_cost import (
    CostStatus,
    EvidenceKind,
    EvidenceRef,
    Ledger,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_financing_preview import (
    FundingScope,
    IdcPeriod,
    reconcile_funding,
)
from finance.debt.layer import apply_debt_layer
from finance.debt_v14 import plan_debt
from tests.contracts.test_ann_c_cost_2226 import RAW, SHA, approvals, line, register
from tests.finance.test_debt_covenant_terms_required_1429 import _synthetic

D = Decimal


def _fixture_line(key, amount, year=2030, *, financing=True):
    row = line()
    owners = (("fixture-SPV", D("1")),)
    day = date(year, 1, 1)
    native = None
    if not financing:
        native = replace(row.native_wbs, amount=D(amount), owner_allocations=owners)
    return replace(
        row,
        line_id=key,
        package=13 if financing else 1,
        ledger=Ledger.FINANCING if financing else Ledger.PHYSICAL_CAPEX,
        component_id=key if financing else row.component_id,
        event_id=key,
        event_year=year,
        event_date=day,
        coverage_ids=(key,),
        quantity=D("1"),
        native_rate=D(amount),
        amount_native=D(amount),
        owner_allocations=owners,
        native_wbs=native,
    )


@pytest.fixture
def case():
    rows = (
        _fixture_line("physical", "980", financing=False),
        _fixture_line("fee", "20"),
        _fixture_line("idc-1", "30"),
        _fixture_line("idc-2", "63", 2031),
    )
    reg = register(*rows)
    sources = {SHA: RAW}
    approved = approvals(*rows)
    digest = validate_ann_c_register(
        reg, source_bytes=sources, approvals=approved
    ).manifest_sha256
    scope = FundingScope(
        digest,
        "fixture-SPV",
        ("physical",),
        ("fee",),
        (IdcPeriod(2030, ("idc-1",)), IdcPeriod(2031, ("idc-2",))),
    )
    config = _synthetic(
        construction_periods=2,
        construction_schedule=[50.0, 50.0],
        debt_drawdown_pct=[0.5, 0.5],
        debt_ratio=0.6,
        rates={"usd_nominal": 0.1},
        dsra_months=0,
    )
    config["capex"] = {
        "derive_from_breakdown": True,
        "usd_total": 1000.0,
        "breakdown": {"equipment_usd": 980.0, "financing_fees_usd": 20.0},
    }
    cfads = [{"year": i + 1, "cfads_usd": 200.0, "fx_rate": 300.0} for i in range(5)]
    core = apply_debt_layer(params=deepcopy(config), annual_rows=cfads)
    plan = plan_debt(annual_rows=cfads, config=deepcopy(config))
    return reg, sources, approved, scope, core, plan


def _run(case, *, scope=None, core=None, plan=None):
    reg, sources, approved, expected, raw, published = case
    return reconcile_funding(
        reg,
        source_bytes=sources,
        approvals=approved,
        scope=expected if scope is None else scope,
        debt_layer=raw if core is None else core,
        debt_result=published if plan is None else plan,
    )


def test_existing_engine_conserves_fees_and_idc(case):
    # Independent oracle: two USD300 draws, 10% annual start-of-period interest.
    # IDC = 30 + (300+30+300)*0.1 = 93, not a second CAPEX fee.
    result = _run(case)
    assert result.nonfee_capex_cents == 98000
    assert result.fee_in_capex_cents == 2000
    assert result.gross_capex_cents == 100000
    assert result.idc_by_year_cents == ((2030, 3000), (2031, 6300))
    assert result.idc_cents == 9300
    assert result.debt_before_idc_cents == 60000
    assert result.senior_debt_cents == 69300
    assert result.equity_cents == 40000
    assert result.uses_cents == 109300
    assert result.funded_dsra_cents == 0
    assert result.finance_eligible is False
    assert dict(result.line_hashes) == {
        r.line_id: line_sha256(r) for r in case[0].lines
    }


@pytest.mark.parametrize(
    "kind",
    [
        "duplicate",
        "missing",
        "extra",
        "manifest",
        "wrong_year",
        "wrong_owner",
        "swapped",
    ],
)
def test_scope_fails_closed(case, kind):
    scope = case[3]
    bad = {
        "duplicate": replace(scope, fee_ids=("fee", "idc-1")),
        "missing": replace(scope, fee_ids=()),
        "extra": replace(scope, fee_ids=("fee", "other")),
        "manifest": replace(scope, register_sha256="0" * 64),
        "wrong_year": replace(
            scope,
            idc_periods=(IdcPeriod(2031, ("idc-1",)), IdcPeriod(2032, ("idc-2",))),
        ),
        "wrong_owner": replace(scope, project_id="other"),
        "swapped": replace(scope, nonfee_capex_ids=("fee",), fee_ids=("physical",)),
    }[kind]
    with pytest.raises(ValueError):
        _run(case, scope=bad)


@pytest.mark.parametrize(
    "kind",
    [
        "period",
        "period_length",
        "total",
        "foreign",
        "foreign_schedule",
        "debt",
        "principal",
        "nonfinite",
        "boolean",
    ],
)
def test_raw_layer_inconsistency_fails(case, kind):
    core = deepcopy(case[4])
    if kind == "period":
        core["idc_schedule"]["USD"] = [31.0, 62.0]
    elif kind == "period_length":
        core["idc_schedule"]["USD"] = [93.0]
    elif kind == "total":
        core["total_idc_capitalized"] = 94.0
    elif kind == "foreign":
        core["principal_after_idc"]["LKR"] = 0.001
    elif kind == "foreign_schedule":
        core["idc_schedule"]["LKR"][0] = 0.001
    elif kind == "debt":
        core["debt_total"] = 601.0
    elif kind == "principal":
        core["principal_after_idc"]["USD"] = 692.0
    elif kind == "nonfinite":
        core["idc_schedule"]["USD"][0] = float("nan")
    else:
        core["construction_periods"] = True
    with pytest.raises(ValueError):
        _run(case, core=core)


@pytest.mark.parametrize(
    "kind",
    [
        "fee_double",
        "idc_double",
        "fee_omitted",
        "unbalanced",
        "levies",
        "equity",
        "uses",
        "reserve",
        "subcent",
    ],
)
def test_published_funding_inconsistency_fails(case, kind):
    plan = deepcopy(case[5])
    funding = plan["funding"]
    balance = funding["sources_and_uses"]
    if kind == "fee_double":
        balance["uses"]["capex_usd"] = 1020.0
    elif kind == "idc_double":
        balance["uses"]["idc_usd"] = 186.0
    elif kind == "fee_omitted":
        funding["financing_fees_in_capex_usd"] = 0.0
    elif kind == "unbalanced":
        balance["balanced"] = False
    elif kind == "levies":
        balance["uses"]["import_levies_usd"] = 1.0
    elif kind == "equity":
        balance["sources"]["equity_usd"] = 399.0
    elif kind == "uses":
        balance["uses_total_usd"] = 1113.0
    elif kind == "reserve":
        balance["uses"]["initial_dsra_usd"] = 1.0
    else:
        funding["financing_fees_in_capex_usd"] = 20.001
    with pytest.raises(ValueError):
        _run(case, plan=plan)


@pytest.mark.parametrize("kind", ["held", "currency", "subcent"])
def test_missing_or_unsupported_register_line_is_not_zero(case, kind):
    original, _, _, scope, core, plan = case
    rows = list(original.lines)
    row = rows[1]
    if kind == "held":
        rows[1] = replace(
            row,
            status=CostStatus.HELD,
            amount_native=None,
            quantity=None,
            native_rate=None,
            owner_allocations=(),
            evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
        )
    elif kind == "currency":
        rows[1] = replace(row, currency="LKR")
    else:
        rows[1] = replace(row, amount_native=D("20.001"), native_rate=D("20.001"))
    reg = register(*rows)
    approved = approvals(*rows)
    sources = {SHA: RAW}
    digest = validate_ann_c_register(
        reg, source_bytes=sources, approvals=approved
    ).manifest_sha256
    with pytest.raises(ValueError):
        reconcile_funding(
            reg,
            source_bytes=sources,
            approvals=approved,
            scope=replace(scope, register_sha256=digest),
            debt_layer=core,
            debt_result=plan,
        )
