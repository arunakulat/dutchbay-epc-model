"""Synthetic A05a controls; no project execution."""

import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    AnnCCostLine,
    AnnCCostRegister,
    CostStatus,
    CoverageKey,
    EvidenceKind,
    EvidenceRef,
    Incoterm,
    Ledger,
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
)
from analytics.contracts.ann_c_risk_preview import RiskSpec, preview_risk
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

D = Decimal
DAY = date(2029, 1, 1)
RAW = b"synthetic risk fixture"
SHA = hashlib.sha256(RAW).hexdigest()
SHARES = (("A", D("1")),)


def line(key, amount, risk=False):
    native = (
        None
        if risk
        else NativeWbsLine(
            "asset",
            AssetScope.SHARED_INFRASTRUCTURE,
            key,
            CostCategory.CAPEX,
            "USD",
            DAY.isoformat(),
            "basis",
            D(amount),
            SHA,
            SHARES,
            "asset",
        )
    )
    return AnnCCostLine(
        key,
        14 if risk else 6,
        CostStatus.SYNTHETIC,
        Ledger.RISK_ADJUSTMENT if risk else Ledger.PHYSICAL_CAPEX,
        "asset",
        AssetScope.SHARED_INFRASTRUCTURE,
        key,
        "event",
        2029,
        DAY,
        (key,),
        D(1),
        QuantityUnit.ITEM,
        D(amount),
        QuantityUnit.ITEM,
        "USD",
        D(amount),
        DAY,
        "basis",
        EvidenceRef(EvidenceKind.SYNTHETIC, SHA, DAY, key),
        Incoterm.NOT_APPLICABLE,
        None,
        None,
        (),
        "fixture",
        "fixture",
        SHARES,
        native,
    )


BASE = line("base", "1000.25")
FIXED = line("risk", "100", True)
QRA = RiskSpec(
    "qra", uncertainty_pct=10, confidence=0.8413447460685429, estimate_class="3"
)


def run(spec=QRA, lines=(BASE,), expected=("base",), raw=RAW, basis="basis"):
    reg = AnnCCostRegister(
        SCHEMA_VERSION,
        tuple(
            CoverageKey(x.physical_asset_id, x.event_year, c)
            for x in lines
            for c in x.coverage_ids
        ),
        lines,
    )
    approvals = {
        x.line_id: SyntheticApproval("fixture", line_sha256(x), SHA)
        for x in lines
        if x.status is CostStatus.SYNTHETIC
    }
    return preview_risk(
        reg,
        source_bytes={SHA: raw},
        approvals=approvals,
        asset_id="asset",
        event_year=2029,
        price_vintage=DAY,
        price_basis_id=basis,
        expected_base_ids=expected,
        spec=spec,
    )


def test_qra_canonical_and_exact_base():
    result = run()
    assert result.base_usd == Fraction("1000.25")
    assert result.cost_basis_year == 2029
    assert result.canonical_contingency.contingency_usd == pytest.approx(100.025)
    assert result.fixed_provision_usd is None and result.finance_eligible is False
    assert result == run()


def test_fixed_distinct_from_base():
    result = run(RiskSpec("fixed", fixed_line_id="risk"), (BASE, FIXED))
    assert result.fixed_provision_usd == 100
    assert result.canonical_contingency.contingency_usd == 0
    assert result.base_usd == Fraction("1000.25")


@pytest.mark.parametrize(
    "spec,lines",
    [
        (QRA, (BASE, FIXED)),
        (RiskSpec("fixed", fixed_line_id="risk"), (BASE,)),
        (RiskSpec("fixed", fixed_line_id="risk", confidence=0.8), (BASE, FIXED)),
        (replace(QRA, uncertainty_pct=float("nan")), (BASE,)),
        (replace(QRA, confidence=None), (BASE,)),
        (replace(QRA, estimate_class=None), (BASE,)),
        (replace(QRA, uncertainty_pct=True), (BASE,)),
    ],
)
def test_no_double_provision_or_implicit_inputs(spec, lines):
    with pytest.raises(ValueError):
        run(spec, lines)


def test_scope_and_source_fail_closed():
    for kwargs in (
        {"expected": ("missing",)},
        {"expected": ("base", "base")},
        {"raw": b"changed"},
        {"basis": "another"},
    ):
        with pytest.raises(ValueError):
            run(**kwargs)


def test_other_ledger_excluded():
    extra = replace(FIXED, ledger=Ledger.ACCOUNTING, package=15)
    assert run(lines=(BASE, extra)).excluded_line_ids == ("risk",)


@pytest.mark.parametrize(
    "spec",
    [
        replace(QRA, uncertainty_pct=-1.0),
        replace(QRA, uncertainty_pct=float("inf")),
        replace(QRA, confidence=True),
        replace(QRA, confidence=0.49),
        replace(QRA, confidence=1.0),
        replace(QRA, confidence=float("nan")),
        replace(QRA, estimate_class="6"),
        replace(QRA, fixed_line_id="risk"),
        RiskSpec("fixed", fixed_line_id="wrong"),
        RiskSpec("fixed", fixed_line_id="risk", uncertainty_pct=0.0),
    ],
)
def test_explicit_qra_and_fixed_boundaries(spec):
    lines = (BASE, FIXED) if spec.method == "fixed" else (BASE,)
    with pytest.raises(ValueError):
        run(spec, lines)


def test_held_physical_base_cannot_be_priced():
    held = replace(BASE, status=CostStatus.HELD, native_wbs=None, amount_native=None)
    with pytest.raises(ValueError, match="held or mixed price basis"):
        run(lines=(held,))


@pytest.mark.parametrize(
    "risk",
    [
        replace(FIXED, currency="LKR"),
        replace(FIXED, price_vintage_date=date(2028, 1, 1)),
        replace(FIXED, price_basis_id="other"),
        replace(FIXED, package=13),
        replace(FIXED, ledger=Ledger.ACCOUNTING),
    ],
)
def test_fixed_provision_cannot_cross_ledger_or_basis(risk):
    with pytest.raises(ValueError):
        run(RiskSpec("fixed", fixed_line_id="risk"), (BASE, risk))


def test_zero_base_and_missing_fixed_line_are_refused():
    with pytest.raises(ValueError, match="positive physical base"):
        run(lines=(line("base", "0"),))
    with pytest.raises(ValueError):
        run(RiskSpec("fixed", fixed_line_id="risk"), (BASE, FIXED), expected=())
