"""Synthetic A04a fixture controls, never actual tax eligibility."""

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
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan
from analytics.contracts.ann_c_import_preview import (
    IMPORT_CONSUMER,
    ImportBinding,
    ImportCostRequest,
    execute_import_cost,
    preview_imports,
)
from finance.lk_statutory_ledger import ImportInvoice, ProjectTaxScope
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

D = Decimal
F = Fraction
DAY = date(2030, 1, 1)
RAW = b"synthetic import fixture"
SHA = hashlib.sha256(RAW).hexdigest()
SHARES = (("A", D("1")),)
SCOPE = ProjectTaxScope(
    "fixture", "taxpayer", "LK", "fixture", "fixture", "fixture", True
)
INVOICE = ImportInvoice(
    "event",
    "fixture",
    DAY,
    "123456",
    "fixture",
    F(1000),
    F(100),
    F(40),
    F(50),
    F(0),
    F(0),
    F("0.18"),
    F("0.025"),
    F("0.5"),
    SHA,
    SHA,
    True,
)
IDS = ("cif", "duty", "cess", "pal", "excise", "surcharge", "vat", "sscl")
BINDING = ImportBinding(INVOICE, *IDS)


def row(key, amount, physical=False):
    native = (
        NativeWbsLine(
            "asset",
            AssetScope.SHARED_INFRASTRUCTURE,
            key,
            CostCategory.CAPEX,
            "LKR",
            DAY.isoformat(),
            "fixture",
            D(amount),
            SHA,
            SHARES,
            "asset",
        )
        if physical
        else None
    )
    return AnnCCostLine(
        key,
        6 if physical else 11,
        CostStatus.SYNTHETIC,
        Ledger.PHYSICAL_CAPEX if physical else Ledger.STATUTORY,
        "asset",
        AssetScope.SHARED_INFRASTRUCTURE,
        key,
        "event",
        2030,
        DAY,
        (key,),
        D(1),
        QuantityUnit.ITEM,
        D(amount),
        QuantityUnit.ITEM,
        "LKR",
        D(amount),
        DAY,
        "fixture",
        EvidenceRef(EvidenceKind.SYNTHETIC, SHA, DAY, key),
        Incoterm.CIF if physical else Incoterm.NOT_APPLICABLE,
        "fixture port" if physical else None,
        "2020" if physical else None,
        (),
        "fixture",
        "fixture",
        SHARES,
        native,
    )


def fixture():
    return tuple(
        row(key, amount, n == 0)
        for n, (key, amount) in enumerate(
            zip(
                IDS,
                ("1000", "100", "40", "50", "0", "0", "232.2", "32.25"),
                strict=True,
            )
        )
    )


def run(lines=None, binding=BINDING, expected=("event",), source=RAW):
    lines = fixture() if lines is None else lines
    register = AnnCCostRegister(
        SCHEMA_VERSION,
        tuple(
            CoverageKey(x.physical_asset_id, x.event_year, key)
            for x in lines
            for key in x.coverage_ids
        ),
        lines,
    )
    approvals = {
        x.line_id: SyntheticApproval("fixture", line_sha256(x), SHA) for x in lines
    }
    return preview_imports(
        register,
        source_bytes={SHA: source},
        approvals=approvals,
        scope=SCOPE,
        asset_id="asset",
        expected_invoice_ids=expected,
        bindings=(binding,),
    )


def test_exact_canonical_gross_net_and_recovery():
    result = run()
    r = result.rows[0].result
    assert (r.tax_value_lkr, r.vat_lkr, r.sscl_lkr) == (F(1290), F("232.2"), F("32.25"))
    assert (r.gross_cash_lkr, r.recoverable_vat_lkr, r.net_acquisition_cost_lkr) == (
        F("1454.45"),
        F("116.1"),
        F("1338.35"),
    )
    assert result.finance_eligible is False
    assert len(result.rows[0].line_hashes) == 8
    assert result.excluded_line_ids == ()
    assert result == run()


@pytest.mark.parametrize(
    "binding, expected",
    [
        (replace(BINDING, duty="cess"), ("event",)),
        (replace(BINDING, duty="missing"), ("event",)),
        (BINDING, ("another",)),
        (BINDING, ("event", "event")),
        (
            replace(BINDING, invoice=replace(INVOICE, customs_evidence="wrong")),
            ("event",),
        ),
        (replace(BINDING, invoice=replace(INVOICE, vat_rate=F(0))), ("event",)),
        (replace(BINDING, invoice=replace(INVOICE, project_id="wrong")), ("event",)),
    ],
)
def test_fail_closed(binding, expected):
    with pytest.raises(ValueError):
        run(binding=binding, expected=expected)


def test_missing_zero_or_additional_levy_fails():
    with pytest.raises(ValueError, match="coverage"):
        run(lines=fixture()[:-1])
    with pytest.raises(ValueError, match="coverage"):
        run(lines=fixture() + (row("extra", "0"),))


def test_raw_source_revalidated():
    with pytest.raises(ValueError):
        run(source=b"changed")


def test_other_asset_and_ledger_explicitly_excluded():
    extra = replace(row("accounting", "1"), ledger=Ledger.ACCOUNTING, package=15)
    result = run(lines=fixture() + (extra,))
    assert result.excluded_line_ids == ("accounting",)


def execution_request():
    lines = fixture()
    register = AnnCCostRegister(
        SCHEMA_VERSION,
        tuple(
            CoverageKey(x.physical_asset_id, x.event_year, key)
            for x in lines
            for key in x.coverage_ids
        ),
        lines,
    )
    approvals = {
        x.line_id: SyntheticApproval("fixture", line_sha256(x), SHA) for x in lines
    }
    preview = run()
    plan = CoveragePlan(
        preview.manifest_sha256,
        tuple(
            CoverageAssignment(x.line_id, line_sha256(x), IMPORT_CONSUMER)
            for x in lines
        ),
    )
    return ImportCostRequest(
        register, {SHA: RAW}, approvals, SCOPE, "asset", ("event",), (BINDING,), plan
    )


def test_execution_default_off_and_exact_a06_consumption():
    assert execute_import_cost() is None
    receipt = execute_import_cost(execution_request())
    assert receipt is not None
    assert receipt.finance_eligible is False
    assert receipt.coverage.finance_eligible is False
    assert receipt.preview.finance_eligible is False
    assert receipt.preview == run()
    assert len(receipt.coverage.claims) == 8
    assert {x.line_id for x in receipt.coverage.claims} == set(IDS)
    assert sum(F(x.amount_native) for x in receipt.coverage.claims) == F("1454.45")
    assert receipt.preview.rows[0].result.recoverable_vat_lkr == F("116.1")


@pytest.mark.parametrize("kind", ["missing", "duplicate", "cif-other", "bad-hash"])
def test_execution_refuses_incomplete_or_double_consumption(kind):
    request = execution_request()
    assignments = request.coverage.assignments
    if kind == "missing":
        assignments = assignments[:-1]
    elif kind == "duplicate":
        assignments += (assignments[0],)
    elif kind == "cif-other":
        assignments = (
            replace(assignments[0], consumer_id="physical-capex"),
            *assignments[1:],
        )
    else:
        assignments = (replace(assignments[0], line_sha256="bad"), *assignments[1:])
    with pytest.raises(ValueError):
        execute_import_cost(
            replace(
                request, coverage=replace(request.coverage, assignments=assignments)
            )
        )


def test_execution_rejects_effective_mode_and_forged_cash(monkeypatch):
    import analytics.contracts.ann_c_import_preview as adapter

    with pytest.raises(ValueError, match="synthetic-only"):
        execute_import_cost(execution_request(), mode="effective")
    request = execution_request()
    preview = run()
    row = preview.rows[0]
    forged = replace(
        preview,
        rows=(replace(row, result=replace(row.result, gross_cash_lkr=F(0))),),
    )
    monkeypatch.setattr(adapter, "preview_imports", lambda *a, **k: forged)
    with pytest.raises(ValueError, match="cash"):
        execute_import_cost(request)


def test_execution_rejects_unexpected_exclusions(monkeypatch):
    import analytics.contracts.ann_c_import_preview as adapter

    request = execution_request()
    preview = run()
    monkeypatch.setattr(
        adapter,
        "preview_imports",
        lambda *a, **k: replace(preview, excluded_line_ids=("fake",)),
    )
    with pytest.raises(ValueError, match="excluded"):
        execute_import_cost(request)


@pytest.mark.parametrize(
    "field", ["tax_value_lkr", "recoverable_vat_lkr", "net_acquisition_cost_lkr"]
)
def test_execution_refuses_inconsistent_invoice_result(monkeypatch, field):
    import analytics.contracts.ann_c_import_preview as adapter

    request = execution_request()
    preview = run()
    row = preview.rows[0]
    bad = replace(row.result, **{field: F(0)})
    monkeypatch.setattr(
        adapter,
        "preview_imports",
        lambda *a, **k: replace(preview, rows=(replace(row, result=bad),)),
    )
    with pytest.raises(ValueError, match="cash"):
        execute_import_cost(request)
