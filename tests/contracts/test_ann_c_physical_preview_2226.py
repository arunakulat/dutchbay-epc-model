"""A02b integration with actual A01/A02a producers; synthetic fixture only."""

import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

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
from analytics.contracts.ann_c_physical_preview import preview_ann_c_physical_year
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

RAW = b"synthetic A02b fixture"
SHA = hashlib.sha256(RAW).hexdigest()
DAY = date(2030, 1, 1)
D = Decimal


def _row(
    label: str,
    package: int,
    ledger: Ledger,
    currency: str,
    value: str,
    year: int = 2030,
) -> AnnCCostLine:
    shares = (("fixture-owner", D("1")),)
    category = {
        Ledger.PHYSICAL_CAPEX: CostCategory.CAPEX,
        Ledger.PHYSICAL_OPEX: CostCategory.OPEX_ANNUAL,
    }.get(ledger)
    native = (
        None
        if category is None
        else NativeWbsLine(
            "fixture",
            AssetScope.TURBINE,
            label,
            category,
            currency,
            DAY.isoformat(),
            "fixture-basis",
            D(value),
            SHA,
            shares,
        )
    )
    return AnnCCostLine(
        line_id=label,
        package=package,
        status=CostStatus.SYNTHETIC,
        ledger=ledger,
        physical_asset_id="fixture",
        asset_scope=AssetScope.TURBINE,
        component_id=label,
        event_id=label,
        event_year=year,
        event_date=date(year, 1, 1),
        coverage_ids=(label,),
        quantity=D("1"),
        quantity_unit=QuantityUnit.ITEM,
        native_rate=D(value),
        rate_unit=QuantityUnit.ITEM,
        currency=currency,
        amount_native=D(value),
        price_vintage_date=DAY,
        price_basis_id="fixture-basis",
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, SHA, DAY, "fixture"),
        incoterm=Incoterm.NOT_APPLICABLE,
        incoterm_named_place=None,
        incoterm_edition=None,
        exclusions=(),
        adjustment_basis_id="none",
        uncertainty_basis_id="fixture",
        owner_allocations=shares,
        native_wbs=native,
    )


ROWS = (
    _row("supply", 1, Ledger.PHYSICAL_CAPEX, "USD", "100"),
    _row("civil", 3, Ledger.PHYSICAL_CAPEX, "LKR", "6000"),
    _row("service", 8, Ledger.PHYSICAL_OPEX, "LKR", "3000"),
    _row("tax", 11, Ledger.STATUTORY, "USD", "900"),
    _row("future", 8, Ledger.PHYSICAL_OPEX, "USD", "500", 2031),
)
SCOPE = (
    ("fixture", "supply", CostCategory.CAPEX),
    ("fixture", "civil", CostCategory.CAPEX),
    ("fixture", "service", CostCategory.OPEX_ANNUAL),
)


def _inputs(
    rows: tuple[AnnCCostLine, ...],
) -> tuple[AnnCCostRegister, dict[str, SyntheticApproval]]:
    register = AnnCCostRegister(
        SCHEMA_VERSION,
        tuple(
            CoverageKey(r.physical_asset_id, r.event_year, key)
            for r in rows
            for key in r.coverage_ids
        ),
        rows,
    )
    approvals = {
        r.line_id: SyntheticApproval("fixture", line_sha256(r), SHA)
        for r in rows
        if r.status is CostStatus.SYNTHETIC
    }
    return register, approvals


def _preview(rows: tuple[AnnCCostLine, ...] = ROWS, **overrides: Any) -> Any:
    register, approvals = _inputs(rows)
    kwargs = dict(
        source_bytes={SHA: RAW},
        approvals=approvals,
        event_year=2030,
        expected_scope=SCOPE,
        price_basis_id="fixture-basis",
        price_vintage_date=DAY.isoformat(),
        fx_lkr_per_usd=D("300"),
        fx_date=DAY.isoformat(),
        fx_source="fixture",
        mode="synthetic_only",
    )
    return preview_ann_c_physical_year(register, **(kwargs | overrides))


def test_real_predecessors_reconcile_and_bind_scope():
    p = _preview()
    register, approvals = _inputs(ROWS)
    a01 = validate_ann_c_register(
        register, source_bytes={SHA: RAW}, approvals=approvals
    )
    assert p.register_manifest_sha256 == a01.manifest_sha256
    assert (p.pre_levy_capex_usd, p.annual_opex_usd) == (120, 10)
    assert p.excluded_line_ids == ("future", "tax")
    assert [r.line_id for r in p.projections] == ["civil", "service", "supply"]
    assert p.native.line_count == 3
    assert p.finance_eligible is False
    assert p.fx_lkr_per_usd == D("300")
    assert p.fx_source == "fixture"


def test_fx_shock_not_native_cost_shock():
    old = _preview()
    new = _preview(fx_lkr_per_usd=D("600"))
    assert (new.pre_levy_capex_usd, new.annual_opex_usd) == (110, 5)
    assert old.native == new.native
    assert old.register_manifest_sha256 == new.register_manifest_sha256


def test_held_in_scope_is_not_zero():
    held = replace(ROWS[2], status=CostStatus.HELD, amount_native=None, native_wbs=None)
    with pytest.raises(ValueError, match="held in-scope"):
        _preview((*ROWS[:2], held, *ROWS[3:]))


def test_other_year_held_is_explicitly_excluded():
    held = replace(
        ROWS[-1], status=CostStatus.HELD, amount_native=None, native_wbs=None
    )
    assert _preview((*ROWS[:-1], held)).excluded_line_ids == ("future", "tax")


def test_out_of_scope_source_still_verified():
    native = ROWS[-1].native_wbs
    assert native is not None
    other = replace(
        ROWS[-1],
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, "a" * 64, DAY, "other"),
        native_wbs=replace(native, evidence_id="a" * 64),
    )
    with pytest.raises(ValueError, match="source bytes/hash mismatch"):
        _preview((*ROWS[:-1], other))


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "actual"},
        {"event_year": True},
        {"event_year": 2031},
        {"expected_scope": ()},
        {"expected_scope": SCOPE[:-1]},
        {"fx_source": ""},
        {"fx_date": "2030-01-02"},
        {"source_bytes": {SHA: b"changed"}},
        {"approvals": {}},
    ],
)
def test_invalid_inputs_refused(changes: dict[str, Any]):
    with pytest.raises(ValueError):
        _preview(**changes)


def test_wrong_package_ledger_refused():
    with pytest.raises(ValueError, match="package/ledger"):
        _preview((replace(ROWS[0], package=8), *ROWS[1:]))


def test_duplicate_component_event_year_not_netted():
    extra = replace(
        ROWS[0], line_id="duplicate", event_id="new-event", coverage_ids=("extra",)
    )
    with pytest.raises(ValueError, match="duplicate physical"):
        _preview((*ROWS, extra))
