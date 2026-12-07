"""Synthetic A05b oracles and refusal controls; no project execution."""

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
from analytics.contracts.ann_c_escalation_preview import (
    EscalationSpec,
    preview_escalation,
)
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

D = Decimal
VINTAGE = date(2030, 1, 1)
RAW = b"synthetic escalation fixture only"
SHA = hashlib.sha256(RAW).hexdigest()
SHARES = (("A", D(1)),)
SPEC = EscalationSpec(
    "LKR", VINTAGE, "basis", "fixture-rate", 10.0, "synthetic assumption"
)


def line(key="first", year=2031, amount="100", currency="LKR", vintage=VINTAGE):
    native = NativeWbsLine(
        "asset",
        AssetScope.SHARED_INFRASTRUCTURE,
        key,
        CostCategory.CAPEX,
        currency,
        vintage.isoformat(),
        "basis",
        D(amount),
        SHA,
        SHARES,
        "asset",
    )
    return AnnCCostLine(
        key,
        6,
        CostStatus.SYNTHETIC,
        Ledger.PHYSICAL_CAPEX,
        "asset",
        AssetScope.SHARED_INFRASTRUCTURE,
        key,
        "event",
        year,
        date(year, 1, 1),
        (key,),
        D(1),
        QuantityUnit.ITEM,
        D(amount),
        QuantityUnit.ITEM,
        currency,
        D(amount),
        vintage,
        "basis",
        EvidenceRef(EvidenceKind.SYNTHETIC, SHA, VINTAGE, key),
        Incoterm.NOT_APPLICABLE,
        None,
        None,
        (),
        "fixture-rate",
        "none",
        SHARES,
        native,
    )


def run(lines=None, spec=SPEC, expected=("first",), raw=RAW, invalid_approval=False):
    if lines is None:
        lines = (line(),)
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
    if invalid_approval:
        approvals = {}
    return preview_escalation(
        reg,
        source_bytes={SHA: raw},
        approvals=approvals,
        asset_id="asset",
        expected_line_ids=expected,
        spec=spec,
    )


def test_independent_dated_oracle_native_and_no_effective_state():
    rows = (line(), line("second", 2032, "200.25"))
    result = run(rows, expected=("first", "second"))
    a, b = result.rows
    assert a.original_native == Fraction(100)
    assert b.original_native == Fraction("200.25")
    assert a.canonical_factor == pytest.approx(1.1)
    assert b.canonical_factor == pytest.approx(1.21)
    assert a.preview_native == pytest.approx(110)
    assert b.preview_native == pytest.approx(242.3025)
    assert a.currency == b.currency == "LKR"
    assert a.line_sha256 == line_sha256(rows[0])
    assert result.finance_eligible is False
    assert result == run(rows, expected=("first", "second"))
    assert not hasattr(result, "price_basis_applied")


@pytest.mark.parametrize(
    "pct,year,expected", [(0, 2032, 100), (-10, 2032, 81), (10, 2030, 100)]
)
def test_zero_negative_same_year(pct, year, expected):
    assert run((line(year=year),), replace(SPEC, escalation_pct=pct)).rows[
        0
    ].preview_native == pytest.approx(expected)


@pytest.mark.parametrize("pct", [True, float("nan"), float("inf"), -100, 100])
def test_reject_invalid_rate(pct):
    with pytest.raises(ValueError):
        run(spec=replace(SPEC, escalation_pct=pct))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"expected": ()},
        {"expected": ("first", "first")},
        {"expected": ("missing",)},
        {"raw": b"changed"},
        {"invalid_approval": True},
        {"spec": replace(SPEC, fixture_source="")},
        {"spec": replace(SPEC, adjustment_basis_id="other")},
        {"spec": replace(SPEC, price_basis_id="other")},
        {"lines": (line(currency="USD"),)},
        {"lines": (line(year=2029),)},
        {
            "lines": (line(vintage=date(2030, 2, 1), year=2030),),
            "spec": replace(SPEC, price_vintage=date(2030, 2, 1)),
        },
        {"lines": (line(year=9999),), "spec": replace(SPEC, escalation_pct=99)},
        {"lines": (replace(line(), package=14),)},
        {
            "lines": (
                replace(
                    line(), status=CostStatus.HELD, native_wbs=None, amount_native=None
                ),
            )
        },
    ],
)
def test_fail_closed(kwargs):
    with pytest.raises(ValueError):
        run(**kwargs)


def test_excludes_separate_ledgers_and_requires_complete_physical_scope():
    other = replace(
        line("risk"), package=14, ledger=Ledger.RISK_ADJUSTMENT, native_wbs=None
    )
    assert run((line(), other)).excluded_line_ids == ("risk",)
    with pytest.raises(ValueError):
        run((line(), line("second")))
