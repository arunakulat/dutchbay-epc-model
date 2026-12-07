"""Synthetic A01 controls; no private cost or actual project evidence."""

import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal, localcontext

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
    validate_ann_c_register,
)
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

RAW = b"synthetic fixture only"
SHA = hashlib.sha256(RAW).hexdigest()
D = Decimal
DAY = date(2030, 1, 1)


def line() -> AnnCCostLine:
    shares = (("A", D("0.4")), ("B", D("0.6")))
    native = NativeWbsLine(
        "fixture-asset",
        AssetScope.SHARED_INFRASTRUCTURE,
        "fixture-component",
        CostCategory.CAPEX,
        "USD",
        DAY.isoformat(),
        "fixture-basis",
        D("2.5"),
        SHA,
        shares,
        "fixture-asset",
    )
    return AnnCCostLine(
        line_id="fixture-line",
        package=1,
        status=CostStatus.SYNTHETIC,
        ledger=Ledger.PHYSICAL_CAPEX,
        physical_asset_id="fixture-asset",
        asset_scope=AssetScope.SHARED_INFRASTRUCTURE,
        component_id="fixture-component",
        event_id="fixture-event",
        event_year=2030,
        event_date=DAY,
        coverage_ids=("fixture-coverage",),
        quantity=D("2"),
        quantity_unit=QuantityUnit.ITEM,
        native_rate=D("1.25"),
        rate_unit=QuantityUnit.ITEM,
        currency="USD",
        amount_native=D("2.5"),
        price_vintage_date=DAY,
        price_basis_id="fixture-basis",
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, SHA, DAY, "fixture-row"),
        incoterm=Incoterm.NOT_APPLICABLE,
        incoterm_named_place=None,
        incoterm_edition=None,
        exclusions=("synthetic-exclusion",),
        adjustment_basis_id="none-declared",
        uncertainty_basis_id="fixture-only",
        owner_allocations=shares,
        native_wbs=native,
    )


def register(*lines: AnnCCostLine) -> AnnCCostRegister:
    keys = tuple(
        CoverageKey(row.physical_asset_id, row.event_year, key)
        for row in lines
        for key in row.coverage_ids
    )
    return AnnCCostRegister(SCHEMA_VERSION, keys, lines)


def approvals(*lines: AnnCCostLine) -> dict[str, SyntheticApproval]:
    return {
        row.line_id: SyntheticApproval("fixture-approval", line_sha256(row), SHA)
        for row in lines
        if row.status is CostStatus.SYNTHETIC
    }


def verify(*lines: AnnCCostLine):
    return validate_ann_c_register(
        register(*lines), source_bytes={SHA: RAW}, approvals=approvals(*lines)
    )


def test_fixture_projection_is_canonical_and_never_finance_eligible():
    row = line()
    result = verify(row)
    assert len(result.synthetic_native_wbs) == 1
    projection = result.synthetic_native_wbs[0]
    assert projection.native_wbs == row.native_wbs
    assert (
        projection.line_id,
        projection.event_id,
        projection.event_year,
        projection.event_date,
        projection.line_sha256,
    ) == (row.line_id, row.event_id, row.event_year, row.event_date, line_sha256(row))
    assert result.synthetic_count == 1 and result.held_count == 0
    assert result.finance_eligible is False
    assert result.manifest_sha256 == verify(row).manifest_sha256
    # Exact rational validation must not depend on ambient Decimal precision.
    with localcontext() as ctx:
        ctx.prec = 1
        assert verify(row) == result


def test_held_line_explicitly_unpriced():
    row = replace(
        line(),
        status=CostStatus.HELD,
        quantity=None,
        native_rate=None,
        amount_native=None,
        native_wbs=None,
        owner_allocations=(),
        evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
        price_vintage_date=None,
        price_basis_id=None,
        event_date=None,
        adjustment_basis_id=None,
        uncertainty_basis_id=None,
        incoterm=Incoterm.UNDECLARED,
    )
    result = validate_ann_c_register(register(row), source_bytes={}, approvals={})
    assert result.held_count == 1 and not result.synthetic_native_wbs
    assert result.finance_eligible is False
    with pytest.raises(ValueError, match="held line"):
        validate_ann_c_register(
            register(replace(row, amount_native=D("1"))), source_bytes={}, approvals={}
        )


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"quantity": None}, "missing"),
        ({"quantity": D("NaN")}, "finite Decimal"),
        ({"native_rate": D("Infinity")}, "finite Decimal"),
        ({"native_rate": D("-1")}, "invalid exact Decimal"),
        ({"rate_unit": QuantityUnit.MW}, "units differ"),
        ({"currency": "usd"}, "currency"),
        ({"amount_native": D("2.51")}, "exact quantity"),
        ({"event_year": 2031}, "date/year mismatch"),
        ({"incoterm": Incoterm.FOB}, "Incoterm named place"),
        (
            {"owner_allocations": (("A", D("0.9999999999999999999999999999999999")),)},
            "conserve",
        ),
        ({"coverage_ids": ("x", "x")}, "duplicate coverage"),
        ({"package": True}, "package"),
        ({"status": "synthetic"}, "invalid cost status"),
        (
            {"evidence": EvidenceRef(EvidenceKind.UNADMITTED, SHA, DAY, "fixture-row")},
            "actual/unadmitted",
        ),
    ],
)
def test_invalid_declarations_fail_closed(changes, match):
    row = replace(line(), **changes)
    # Expected coverage is declared independently of the mutated row.
    with pytest.raises(ValueError, match=match):
        validate_ann_c_register(
            replace(register(line()), lines=(row,)),
            source_bytes={SHA: RAW},
            approvals=approvals(row),
        )


def test_native_wbs_metadata_and_separate_ledger():
    row = line()
    assert row.native_wbs is not None
    with pytest.raises(ValueError, match="native WBS metadata mismatch"):
        verify(replace(row, native_wbs=replace(row.native_wbs, evidence_id="other")))
    with pytest.raises(ValueError, match="separate ledger"):
        verify(replace(row, ledger=Ledger.STATUTORY))
    separate = verify(replace(row, ledger=Ledger.STATUTORY, native_wbs=None))
    assert not separate.synthetic_native_wbs


def test_independent_coverage_and_physical_duplicate_controls():
    row = line()
    reg = register(row)
    with pytest.raises(ValueError, match="incomplete or unexpected"):
        validate_ann_c_register(
            replace(
                reg,
                expected_coverage=reg.expected_coverage
                + (CoverageKey("other", 2030, "missing"),),
            ),
            source_bytes={SHA: RAW},
            approvals=approvals(row),
        )
    duplicate = replace(row, line_id="other-line", coverage_ids=("other",))
    with pytest.raises(ValueError, match="physical component event/year"):
        verify(row, duplicate)
    overlap = replace(row, line_id="other-line", event_id="other-event")
    with pytest.raises(ValueError, match="overlapping package/component"):
        validate_ann_c_register(
            replace(reg, lines=(row, overlap)),
            source_bytes={SHA: RAW},
            approvals=approvals(row, overlap),
        )


def test_source_hash_approval_and_mode_refusals():
    row = line()
    reg = register(row)
    ok = approvals(row)
    with pytest.raises(ValueError, match="source bytes/hash mismatch"):
        validate_ann_c_register(reg, source_bytes={SHA: b"mutated"}, approvals=ok)
    with pytest.raises(ValueError, match="approval subject/source mismatch"):
        validate_ann_c_register(
            register(replace(row, exclusions=())), source_bytes={SHA: RAW}, approvals=ok
        )
    with pytest.raises(ValueError, match="approval subject/source mismatch"):
        validate_ann_c_register(
            reg,
            source_bytes={SHA: RAW},
            approvals={row.line_id: replace(ok[row.line_id], source_sha256="0" * 64)},
        )
    with pytest.raises(ValueError, match="synthetic-only approval"):
        validate_ann_c_register(
            reg,
            source_bytes={SHA: RAW},
            approvals={row.line_id: replace(ok[row.line_id], purpose="effective")},
        )
    with pytest.raises(ValueError, match="actual/effective"):
        validate_ann_c_register(
            reg, source_bytes={SHA: RAW}, approvals=ok, mode="actual"
        )
    with pytest.raises(ValueError, match="unexpected or missing"):
        validate_ann_c_register(
            reg, source_bytes={SHA: RAW, "0" * 64: b"unused"}, approvals=ok
        )
    with pytest.raises(ValueError, match="schema"):
        validate_ann_c_register(
            replace(reg, schema_version="v0"), source_bytes={SHA: RAW}, approvals=ok
        )


def test_dated_projection_retains_distinct_years_without_pooling():
    first = line()
    second = replace(
        first, line_id="next-year", event_date=date(2031, 1, 1), event_year=2031
    )
    result = verify(first, second)
    assert tuple(p.event_year for p in result.synthetic_native_wbs) == (2030, 2031)
    assert tuple(p.line_sha256 for p in result.synthetic_native_wbs) == (
        line_sha256(first),
        line_sha256(second),
    )
    assert result.finance_eligible is False
