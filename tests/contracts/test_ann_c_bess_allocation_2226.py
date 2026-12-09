"""Synthetic-only independent native allocation checks for ANN-C A03b."""

import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from analytics.contracts.ann_c_bess_allocation import preview_ann_c_bess_allocation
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
    validate_ann_c_register,
)
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

D = Decimal
RAW = b"synthetic shared BESS allocation fixture"
SHA = hashlib.sha256(RAW).hexdigest()
ASSET = "fixture-storage"
OWNERS = ("fixture-a", "fixture-b")
VINTAGE = date(2029, 1, 1)


def _line(
    identity: str,
    package: int,
    ledger: Ledger,
    amount: str,
    *,
    currency: str = "USD",
    year: int = 2030,
    shares: tuple[tuple[str, Decimal], ...] = (
        (OWNERS[0], D("0.4")),
        (OWNERS[1], D("0.6")),
    ),
    asset: str = ASSET,
) -> AnnCCostLine:
    category = {
        Ledger.PHYSICAL_CAPEX: CostCategory.CAPEX,
        Ledger.PHYSICAL_OPEX: CostCategory.OPEX_ANNUAL,
    }.get(ledger)
    native = (
        NativeWbsLine(
            asset,
            AssetScope.SHARED_INFRASTRUCTURE,
            identity,
            category,
            currency,
            VINTAGE.isoformat(),
            "fixture-price",
            D(amount),
            SHA,
            shares,
            asset,
        )
        if category is not None
        else None
    )
    return AnnCCostLine(
        line_id=identity,
        package=package,
        status=CostStatus.SYNTHETIC,
        ledger=ledger,
        physical_asset_id=asset,
        asset_scope=AssetScope.SHARED_INFRASTRUCTURE,
        component_id=identity,
        event_id=f"event-{identity}",
        event_year=year,
        event_date=date(year, 7, 1),
        coverage_ids=(f"coverage-{identity}",),
        quantity=D("1"),
        quantity_unit=QuantityUnit.ITEM,
        native_rate=D(amount),
        rate_unit=QuantityUnit.ITEM,
        currency=currency,
        amount_native=D(amount),
        price_vintage_date=VINTAGE,
        price_basis_id="fixture-price",
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, SHA, VINTAGE, identity),
        incoterm=Incoterm.NOT_APPLICABLE,
        incoterm_named_place=None,
        incoterm_edition=None,
        exclusions=(),
        adjustment_basis_id="fixture",
        uncertainty_basis_id="fixture",
        owner_allocations=shares,
        native_wbs=native,
    )


def _register(*lines: AnnCCostLine) -> AnnCCostRegister:
    keys = tuple(
        CoverageKey(line.physical_asset_id, line.event_year, key)
        for line in lines
        for key in line.coverage_ids
    )
    return AnnCCostRegister(SCHEMA_VERSION, keys, lines)


def _approvals(*lines: AnnCCostLine) -> dict[str, SyntheticApproval]:
    return {
        line.line_id: SyntheticApproval("fixture-approval", line_sha256(line), SHA)
        for line in lines
        if line.status is CostStatus.SYNTHETIC
    }


def _preview(*lines: AnnCCostLine, expected: tuple[str, ...], **overrides):
    args = {
        "source_bytes": {SHA: RAW},
        "approvals": _approvals(*lines),
        "asset_identity": ASSET,
        "owners": OWNERS,
        "expected_line_ids": expected,
        **overrides,
    }
    return preview_ann_c_bess_allocation(_register(*lines), **args)


def test_dated_native_allocation_conserves_each_ledger_and_excludes_noncash():
    initial = _line("initial", 6, Ledger.PHYSICAL_CAPEX, "100.01")
    augmentation = _line("augmentation", 7, Ledger.LIFECYCLE_CAPEX, "20.03", year=2034)
    opex = _line("opex", 9, Ledger.PHYSICAL_OPEX, "200.00", currency="LKR")
    allocation = _line("disclosure", 15, Ledger.ALLOCATION, "100.01")
    unrelated = _line("other", 6, Ledger.PHYSICAL_CAPEX, "900", asset="other-storage")
    lines = (initial, augmentation, opex, allocation, unrelated)
    result = _preview(*lines, expected=("initial", "augmentation", "opex"))
    assert result.finance_eligible is False
    assert result.owners == OWNERS
    assert result.excluded_line_ids == ("disclosure", "other")
    assert (
        result.register_manifest_sha256
        == validate_ann_c_register(
            _register(*lines), source_bytes={SHA: RAW}, approvals=_approvals(*lines)
        ).manifest_sha256
    )
    expected = [
        ("initial", Ledger.PHYSICAL_CAPEX, "USD", 10001, Fraction(20002, 5)),
        ("augmentation", Ledger.LIFECYCLE_CAPEX, "USD", 2003, Fraction(4006, 5)),
        ("opex", Ledger.PHYSICAL_OPEX, "LKR", 20000, Fraction(8000)),
    ]
    for row, line, (identity, ledger, currency, minor, share_a) in zip(
        result.rows, lines[:3], expected, strict=True
    ):
        assert (row.line_id, row.ledger) == (identity, ledger)
        assert row.line_sha256 == line_sha256(line)
        assert row.event_id == line.event_id and row.coverage_ids == line.coverage_ids
        event = row.allocation.event
        assert (event.currency, event.minor_units, event.settlement_date) == (
            currency,
            minor,
            line.event_date,
        )
        assert event.settlement_identity == line.line_id and event.source == SHA
        assert row.allocation.a_minor_units == share_a
        assert row.allocation.b_minor_units == minor - share_a


def test_held_selected_line_blocks_even_with_other_valid_lines():
    good = _line("initial", 6, Ledger.PHYSICAL_CAPEX, "10")
    held = replace(
        _line("augmentation", 7, Ledger.LIFECYCLE_CAPEX, "20"),
        status=CostStatus.HELD,
        amount_native=None,
        native_wbs=None,
        evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
        owner_allocations=(),
    )
    with pytest.raises(ValueError, match="held in-scope"):
        _preview(good, held, expected=("initial", "augmentation"))


@pytest.mark.parametrize("expected", [(), ("missing",), ("initial", "initial")])
def test_independent_scope_is_required(expected):
    with pytest.raises(ValueError, match="scope"):
        _preview(_line("initial", 6, Ledger.PHYSICAL_CAPEX, "10"), expected=expected)


def test_wrong_package_ledger_and_duplicate_physical_event_refused():
    wrong = _line("wrong", 7, Ledger.STATUTORY, "10")
    with pytest.raises(ValueError, match="package/ledger"):
        _preview(wrong, expected=("wrong",))
    a = _line("initial", 6, Ledger.PHYSICAL_CAPEX, "10")
    b = replace(_line("second", 6, Ledger.PHYSICAL_CAPEX, "20"), event_id=a.event_id)
    with pytest.raises(ValueError, match="duplicate shared BESS event/year"):
        _preview(a, b, expected=("initial", "second"))


@pytest.mark.parametrize(
    ("amount", "currency", "shares", "match"),
    [
        (
            "1.001",
            "USD",
            ((OWNERS[0], D("0.4")), (OWNERS[1], D("0.6"))),
            "exact native cents",
        ),
        (
            "1",
            "USD",
            ((OWNERS[0], D("0.33333")), (OWNERS[1], D("0.66667"))),
            "basis points",
        ),
        ("1", "EUR", ((OWNERS[0], D("0.4")), (OWNERS[1], D("0.6"))), "USD/LKR"),
        ("1", "USD", (("wrong", D("0.4")), (OWNERS[1], D("0.6"))), "owner scope"),
    ],
)
def test_nonrepresentable_or_unbound_inputs_refused(amount, currency, shares, match):
    row = _line(
        "augmentation",
        7,
        Ledger.LIFECYCLE_CAPEX,
        amount,
        currency=currency,
        shares=shares,
    )
    with pytest.raises(ValueError, match=match):
        _preview(row, expected=("augmentation",))


def test_raw_source_approval_and_mode_revalidated():
    row = _line("initial", 6, Ledger.PHYSICAL_CAPEX, "10")
    with pytest.raises(ValueError, match="source bytes/hash"):
        _preview(row, expected=("initial",), source_bytes={SHA: b"changed"})
    with pytest.raises(ValueError, match="approval"):
        _preview(row, expected=("initial",), approvals={})
    with pytest.raises(ValueError, match="actual/effective"):
        _preview(row, expected=("initial",), mode="actual")
