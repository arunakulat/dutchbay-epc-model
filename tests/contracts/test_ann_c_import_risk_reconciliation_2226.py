from dataclasses import replace
from fractions import Fraction

import pytest

from analytics.contracts import ann_c_import_risk_reconciliation as m
from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    AnnCCostRegister,
    CoverageKey,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_risk_preview import RiskSpec
from tests.contracts import test_ann_c_import_preview_2226 as imp
from tests.contracts import test_ann_c_risk_preview_2226 as risk


@pytest.fixture
def case():
    lines = imp.fixture() + (
        replace(risk.BASE, event_id="risk-event"),
        replace(risk.FIXED, event_id="risk-event"),
    )
    reg = AnnCCostRegister(
        SCHEMA_VERSION,
        tuple(
            CoverageKey(x.physical_asset_id, x.event_year, k)
            for x in lines
            for k in x.coverage_ids
        ),
        lines,
    )
    sources = {imp.SHA: imp.RAW, risk.SHA: risk.RAW}
    approvals = {
        x.line_id: SyntheticApproval(
            "fixture", line_sha256(x), x.evidence.source_sha256
        )
        for x in lines
    }
    digest = validate_ann_c_register(
        reg, source_bytes=sources, approvals=approvals
    ).manifest_sha256
    plan = m.ImportRiskPlan(
        digest,
        "asset",
        imp.SCOPE,
        ("event",),
        imp.IDS,
        "asset",
        2029,
        risk.DAY,
        "basis",
        ("base",),
        RiskSpec("fixed", fixed_line_id="risk"),
        (),
    )
    return reg, sources, approvals, plan


def run(case, plan=None):
    reg, sources, approvals, default = case
    return m.reconcile_import_risk(
        reg,
        source_bytes=sources,
        approvals=approvals,
        plan=default if plan is None else plan,
        bindings=(imp.BINDING,),
    )


def test_actual_producer_calls(case):
    r = run(case)
    assert r.imports.manifest_sha256 == r.risk.manifest_sha256 == r.plan.register_sha256
    assert r.imports.rows[0].result.gross_cash_lkr == Fraction("1454.45")
    assert r.imports.rows[0].result.net_acquisition_cost_lkr == Fraction("1338.35")
    assert r.risk.base_usd == Fraction("1000.25")
    assert r.risk.fixed_provision_usd == 100
    assert r.finance_eligible is False
    assert {
        (ledger, currency): amount for ledger, currency, amount in r.native_costs
    } == {
        (Ledger.PHYSICAL_CAPEX, "LKR"): Fraction(1000),
        (Ledger.STATUTORY, "LKR"): Fraction("454.45"),
        (Ledger.PHYSICAL_CAPEX, "USD"): Fraction("1000.25"),
        (Ledger.RISK_ADJUSTMENT, "USD"): Fraction(100),
    }


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "overlap", "held", "manifest", "risk_missing"]
)
def test_bad_plan(case, change):
    p = case[3]
    bad = {
        "missing": replace(p, import_ids=p.import_ids[:-1]),
        "duplicate": replace(p, import_ids=p.import_ids + ("cif",)),
        "overlap": replace(p, risk_base_ids=("base", "cif")),
        "held": replace(p, held_ids=("risk",)),
        "manifest": replace(p, register_sha256="0" * 64),
        "risk_missing": replace(p, risk_spec=risk.QRA),
    }[change]
    with pytest.raises(ValueError):
        run(case, bad)


@pytest.mark.parametrize(
    "change", ["manifest", "excluded", "hash", "gross", "net", "event", "vat"]
)
def test_bad_import_result(case, monkeypatch, change):
    original = m.preview_imports

    def bad(*a, **kw):
        r = original(*a, **kw)
        if change == "manifest":
            return replace(r, manifest_sha256="0" * 64)
        if change == "excluded":
            return replace(r, excluded_line_ids=())
        row = r.rows[0]
        if change == "hash":
            row = replace(row, line_hashes=(("cif", "0" * 64), *row.line_hashes[1:]))
        else:
            row = replace(
                row,
                result=replace(
                    row.result,
                    **{
                        "gross": {"gross_cash_lkr": Fraction(0)},
                        "net": {"net_acquisition_cost_lkr": Fraction(0)},
                        "event": {"event_id": "wrong"},
                        "vat": {"vat_lkr": Fraction(0)},
                    }[change],
                ),
            )
        return replace(r, rows=(row,))

    monkeypatch.setattr(m, "preview_imports", bad)
    with pytest.raises(ValueError):
        run(case)


@pytest.mark.parametrize(
    "change", ["manifest", "base", "fixed", "hash", "excluded", "year"]
)
def test_bad_risk_result(case, monkeypatch, change):
    original = m.preview_risk

    def bad(*a, **kw):
        r = original(*a, **kw)
        return replace(
            r,
            **{
                "manifest": {"manifest_sha256": "0" * 64},
                "base": {"base_usd": Fraction(1)},
                "fixed": {"fixed_provision_usd": Fraction(0)},
                "hash": {"line_hashes": (("base", "0" * 64), r.line_hashes[1])},
                "excluded": {"excluded_line_ids": ()},
                "year": {"event_year": 2031},
            }[change],
        )

    monkeypatch.setattr(m, "preview_risk", bad)
    with pytest.raises(ValueError):
        run(case)
