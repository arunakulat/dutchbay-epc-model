"""All-package bounded fixture integration with independent monetary oracles."""

from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path
from statistics import NormalDist

import pytest
import yaml

from analytics.contracts.ann_c_bess_boq import prepare_bess_boq
from analytics.contracts.ann_c_cost import line_sha256, validate_ann_c_register
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan
from analytics.contracts.ann_c_escalation_preview import EscalationSpec
from analytics.contracts.ann_c_financing_preview import FundingScope, IdcPeriod
from analytics.contracts.ann_c_import_preview import IMPORT_CONSUMER
from analytics.contracts.ann_c_joint_pipeline import (
    JointFunding,
    JointSpv,
    JointTransmission,
    RegisterSubject,
    SyntheticAnnJointRequest,
    execute_joint_ann,
)
from analytics.contracts.ann_c_risk_preview import RiskSpec
from analytics.contracts.ann_c_spv_preview import InvoiceBinding, SpvScope, TransferLeg
from finance.project_shared_accounting import InvoiceLine
from tests.analytics.test_ann_c_multi_mc_2249 import plan
from tests.contracts import test_ann_c_development_cost_2226 as dev
from tests.contracts import test_ann_c_import_preview_2226 as imp
from tests.contracts.test_ann_c_cost_2226 import RAW, SHA, approvals, register
from tests.contracts.test_ann_c_financing_preview_2226 import _fixture_line
from tests.finance import test_transmission_register_preview_2234 as tx
from tests.finance.test_project_shared_accounting_coverage_2057 import alloc, fx, policy


@pytest.fixture
def cfg():
    return yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )


def joint_request(
    cfg, development_capex=15000, development_opex=2300, balanced=False, broad=False
):
    plant = plan(cfg).request
    original = imp.execution_request()
    invoice = original.bindings[0].invoice
    factor = 300
    fields = (
        "cif_lkr",
        "duty_lkr",
        "cess_lkr",
        "pal_lkr",
        "excise_lkr",
        "surcharge_lkr",
    )
    invoice = replace(invoice, **{k: getattr(invoice, k) * factor for k in fields})
    amounts = ("300000", "30000", "12000", "15000", "0", "0", "69660", "9675")
    lines = tuple(
        imp.row(k, v, n == 0)
        for n, (k, v) in enumerate(zip(imp.IDS, amounts, strict=True))
    )
    reg = register(*lines)
    ap = {
        x.line_id: replace(original.approvals[x.line_id], line_sha256=line_sha256(x))
        for x in lines
    }
    digest = validate_ann_c_register(
        reg, source_bytes=original.source_bytes, approvals=ap
    ).manifest_sha256
    imports = replace(
        original,
        register=reg,
        approvals=ap,
        bindings=(replace(original.bindings[0], invoice=invoice),),
        coverage=CoveragePlan(
            digest,
            tuple(
                CoverageAssignment(x.line_id, line_sha256(x), IMPORT_CONSUMER)
                for x in lines
            ),
        ),
    )
    t = tx.case.__wrapped__()
    transmission = JointTransmission(
        RegisterSubject(t["register"], t["source_bytes"], t["approvals"]),
        t["scope"],
        t["terms"],
        t["years"],
    )
    p = prepare_bess_boq(plant.bess.equipment.inputs)
    selected = tuple(x for x in p.register.lines if x.currency == "USD")
    assert len(selected) == 2
    sr = register(*selected)
    sa = {x.line_id: plant.bess.equipment.approvals[x.line_id] for x in selected}
    digest = validate_ann_c_register(
        sr, source_bytes=p.source_bytes, approvals=sa
    ).manifest_sha256
    owners = plant.bess.equipment.inputs.plan.owners
    policies = tuple(policy(x, functional_currency="USD") for x in owners)
    bindings = []
    legs = []
    sources = {}
    for x in selected:
        shares = dict(x.owner_allocations)
        amount = int(x.amount_native * 100)
        assert shares[owners[1]] == D(".6")
        invoice = InvoiceLine(
            x.event_id,
            x.physical_asset_id,
            x.component_id,
            x.event_date,
            "USD",
            2,
            amount,
            0,
            0,
            "acquisition",
            x.evidence.source_sha256,
        )
        a, b = (
            alloc(
                k,
                F(shares[k]),
                funding_weight=F(int(i == 0)),
                vat_recovery_fraction=F(0),
            )
            for i, k in enumerate(owners)
        )
        quotes = tuple(
            fx(k, F(1), day=x.event_date, functional_currency="USD") for k in owners
        )
        bindings.append(InvoiceBinding(x.line_id, invoice, (a, b), quotes))
        raw = f"synthetic reimbursement for {x.line_id}".encode()
        digest_leg = sha256(raw).hexdigest()
        sources[digest_leg] = raw
        out = TransferLeg(
            "pay-" + x.line_id,
            x.event_id,
            owners[1],
            owners[0],
            "out",
            x.event_date,
            "USD",
            amount * 3 // 5,
            digest_leg,
        )
        legs.extend(
            (
                out,
                replace(out, project=owners[0], counterparty=owners[1], direction="in"),
            )
        )
    spv = JointSpv(
        RegisterSubject(sr, p.source_bytes, sa),
        SpvScope(
            digest,
            owners,
            "USD",
            selected[0].event_year,
            tuple(x.line_id for x in selected),
            tuple(x.transfer_id for x in legs[::2]),
        ),
        policies,
        tuple(bindings),
        tuple(legs),
        sources,
    )
    # Independent fixture oracle: original tower cost, 4 annual escalation periods,
    # QRA at z=1 and 10% sigma, invoice net levy and declared fee once.
    nonfee = (
        D(121960000 + 15000 - development_capex)
        + D("338.35")
        + (D(150000) * (D("1.02") ** 4 - 1)).quantize(D(".01"))
        + D(15000)
    )
    broad_scope = None
    if broad:
        from analytics.contracts import ann_c_civil_boq as ci
        from analytics.contracts import ann_c_development_cost as dc
        from analytics.contracts import ann_c_electrical_boq as el
        from analytics.contracts import ann_c_erection_boq as er
        from analytics.contracts import ann_c_logistics_boq as lo
        from analytics.contracts.ann_c_broad_risk import BroadRiskScope

        regs = (
            lo.prepare_logistics(plant.logistics.inputs).register,
            ci.prepare_civil(plant.civil.inputs).register,
            er.prepare_erection(plant.erection.inputs).register,
            el.prepare_electrical(plant.electrical.inputs).register,
            p.register,
            dc.prepare_development_cost(dev.fixture()).register,
        )
        from analytics.contracts.ann_c_cost import Ledger

        physical = tuple(
            x for reg in regs for x in reg.lines if x.ledger is Ledger.PHYSICAL_CAPEX
        )
        broad_scope = BroadRiskScope(
            tuple(x.line_id for x in physical),
            2.0,
            3.0,
            RiskSpec(
                "qra",
                uncertainty_pct=10,
                confidence=NormalDist().cdf(1),
                estimate_class="3",
            ),
            "explicit native rate fixture",
        )
        for x in physical:
            usd = x.amount_native / (D(1) if x.currency == "USD" else D(300))
            rate = D("1.02") if x.currency == "USD" else D("1.03")
            nonfee += (
                usd * (rate ** (x.event_year - x.price_vintage_date.year) - 1)
            ).quantize(D(".01")) + (usd * D(".1")).quantize(D(".01"))
    fee = D(20000)
    gross = nonfee + fee
    debt = gross * D(".75")
    idc1 = debt * D(".6") * D(".07")
    idc2 = (debt + idc1) * D(".07")
    fr = (
        _fixture_line("physical", str(nonfee), financing=False),
        _fixture_line("fee", str(fee)),
        _fixture_line("idc-1", str(idc1.quantize(D(".01")))),
        _fixture_line(
            "idc-2",
            str(
                (idc1 + idc2).quantize(D(".01")) - idc1.quantize(D(".01"))
                if balanced
                else idc2.quantize(D(".01"))
            ),
            2031,
        ),
    )
    freg = register(*fr)
    fa = approvals(*fr)
    fd = validate_ann_c_register(
        freg, source_bytes={SHA: RAW}, approvals=fa
    ).manifest_sha256
    funding = JointFunding(
        RegisterSubject(freg, {SHA: RAW}, fa),
        FundingScope(
            fd,
            "fixture-SPV",
            ("physical",),
            ("fee",),
            (IdcPeriod(2030, ("idc-1",)), IdcPeriod(2031, ("idc-2",))),
        ),
    )
    esc = EscalationSpec(
        "USD",
        date(2026, 1, 1),
        "fixture-basis",
        "synthetic_tower_boq.v1",
        2.0,
        "synthetic fixture 2%",
    )
    # Use the original tower line's declared adjustment basis, not a copied label.
    from analytics.contracts.ann_c_tower_boq import prepare_tower_boq

    tl = prepare_tower_boq(plant.tower.inputs).register.lines[0]
    esc = replace(esc, adjustment_basis_id=tl.adjustment_basis_id)
    return SyntheticAnnJointRequest(
        plant,
        dev.request(dev.fixture()),
        imports,
        transmission,
        funding,
        esc,
        RiskSpec(
            "qra",
            uncertainty_pct=10,
            confidence=NormalDist().cdf(1),
            estimate_class="3",
        ),
        spv,
        development_capex,
        development_opex,
        1000,
        True,
        balanced,
        broad_risk_scope=broad_scope,
    )


def test_joint_execution(cfg):
    original = deepcopy(cfg)
    r = execute_joint_ann(cfg, joint_request(cfg))
    assert cfg == original
    assert r["package_ids"] == tuple(range(1, 16)) and r["finance_eligible"] is False
    assert r["plant_capex_usd"] == pytest.approx(122007703.17, abs=0.001, rel=0)
    assert r["plant_annual_opex_usd"] == 10132000
    assert (
        r["funding"]["uses_cents"]
        == r["funding"]["senior_debt_cents"] + r["funding"]["equity_cents"]
    )
    assert (
        r["funding"]["fee_in_capex_cents"] == 2000000
        and r["funding"]["gross_capex_cents"] == 12200770317
    )
    assert (
        r["input_binding"]["imports"]["gross_lkr"] == "436335"
        and r["input_binding"]["imports"]["recovery_lkr"] == "34830"
    )
    assert r["input_binding"]["imports"]["net_statutory_usd"] == "338.35"
    assert r["transmission_finance"]["project_cashflows_usd"] == (-960, 0, 530, 530)
    assert (
        r["spv"]["external_cash_minor"] == r["spv"]["group_net_cash_minor"] == 190000000
    )
    assert r["spv"]["eliminated_internal_paid_minor"] == 114000000
    assert r["group_npv"] is None
    assert r["plant_annual_rows"][0]["bess_revenue_lkr"] == 120000000


@pytest.mark.parametrize(
    "kind", ["vat_timing", "cif", "budget", "funding", "spv", "risk", "transmission"]
)
def test_joint_refusal(cfg, kind):
    r = joint_request(cfg)
    if kind == "vat_timing":
        r = replace(r, contemporaneous_vat_recovery=False)
    elif kind == "cif":
        r = replace(r, replaced_invoice_cif_usd=1001)
    elif kind == "budget":
        r = replace(r, replaced_development_capex_usd=120000000)
    elif kind == "funding":
        r = replace(
            r,
            funding=replace(
                r.funding, scope=replace(r.funding.scope, register_sha256="0" * 64)
            ),
        )
    elif kind == "spv":
        r = replace(r, spv=replace(r.spv, legs=()))
    elif kind == "risk":
        r = replace(r, risk=RiskSpec("fixed"))
    else:
        r = replace(
            r,
            transmission=replace(
                r.transmission,
                terms=replace(r.transmission.terms, investment_cents=96001),
            ),
        )
    with pytest.raises(ValueError):
        execute_joint_ann(cfg, r)


def test_development_replacement_moves_same_run(cfg):
    base = execute_joint_ann(cfg, joint_request(cfg))
    variant = execute_joint_ann(cfg, joint_request(cfg, 13000, 2000))
    assert variant["plant_capex_usd"] - base["plant_capex_usd"] == pytest.approx(
        2000, abs=0.001
    )
    assert variant["plant_annual_opex_usd"] - base["plant_annual_opex_usd"] == 300
    assert variant["plant_debt_result"]["debt_total"] - base["plant_debt_result"][
        "debt_total"
    ] == pytest.approx(1500, abs=0.001)
    assert variant["plant_kpis"]["project_npv"] < base["plant_kpis"]["project_npv"]
    assert variant["transmission_finance"] == base["transmission_finance"]
    assert variant["spv"] == base["spv"]
    assert variant["input_binding_sha256"] != base["input_binding_sha256"]
    assert (
        variant["plant_run_manifest"]["config_sha256"]
        != base["plant_run_manifest"]["config_sha256"]
    )


def test_existing_exact_cent_idc_refusal(cfg):
    # This independent USD1,000 perturbation introduces a half-cent IDC period.
    # Do not silently allocate the discrepancy or relax the existing contract.
    with pytest.raises(
        ValueError,
        match="IDC aggregate or tranche mismatch|capitalized debt principal mismatch",
    ):
        execute_joint_ann(cfg, joint_request(cfg, 14000, 2000))


def test_held_import_line_refused(cfg):
    from analytics.contracts.ann_c_cost import (
        CostStatus,
        CoverageKey,
        line_sha256,
        validate_ann_c_register,
    )
    from analytics.contracts.ann_c_coverage import CoverageAssignment

    r = joint_request(cfg)
    held_line = replace(
        r.import_cost.register.lines[-1],
        line_id="held-excise-same-asset",
        component_id="held-excise-same-asset",
        event_id="evt-held",
        coverage_ids=("held-excise-same-asset",),
        status=CostStatus.HELD,
        amount_native=None,
        quantity=None,
        native_rate=None,
        quantity_unit=None,
        rate_unit=None,
        currency=None,
        native_wbs=None,
    )
    reg = replace(
        r.import_cost.register,
        expected_coverage=r.import_cost.register.expected_coverage
        + (
            CoverageKey(
                held_line.physical_asset_id,
                held_line.event_year,
                "held-excise-same-asset",
            ),
        ),
        lines=r.import_cost.register.lines + (held_line,),
    )
    approvals = r.import_cost.approvals
    digest = validate_ann_c_register(
        reg, source_bytes=r.import_cost.source_bytes, approvals=approvals
    ).manifest_sha256
    cov = replace(
        r.import_cost.coverage,
        register_sha256=digest,
        assignments=r.import_cost.coverage.assignments
        + (
            CoverageAssignment(
                line_id=held_line.line_id,
                line_sha256=line_sha256(held_line),
                consumer_id=None,
                held_reason="held statutory item",
            ),
        ),
    )
    held_imp = replace(r.import_cost, register=reg, approvals=approvals, coverage=cov)
    with pytest.raises(ValueError, match="excluded or held import lines"):
        execute_joint_ann(cfg, replace(r, import_cost=held_imp))


def test_hostile_decimal_context_isolated(cfg):
    from decimal import ROUND_DOWN, localcontext

    req = joint_request(cfg)
    baseline = execute_joint_ann(cfg, req)
    with localcontext() as ctx:
        ctx.prec = 6
        ctx.rounding = ROUND_DOWN
        under_hostile = execute_joint_ann(cfg, req)
    assert under_hostile["plant_capex_usd"] == baseline["plant_capex_usd"]
    assert under_hostile["funding"] == baseline["funding"]
    assert under_hostile["input_binding_sha256"] == baseline["input_binding_sha256"]


def test_balanced_rounding_resolves_original_cent_defect(cfg):
    r = execute_joint_ann(cfg, joint_request(cfg, 14000, 2000, balanced=True))
    f = r["funding"]
    p = r["funding_rounding_receipt"]
    assert f["gross_capex_cents"] == 12200870317
    assert f["uses_cents"] == f["senior_debt_cents"] + f["equity_cents"]
    assert sum(v for _, v in f["idc_by_year_cents"]) == f["idc_cents"]
    assert any(p["presentation_residuals_cents"].values()) or any(
        p["period_residuals_cents"]
    )
    assert max(map(abs, p["presentation_residuals_cents"].values())) <= 1
    assert p["balanced_cents"]["senior"] == f["senior_debt_cents"]
    assert p["original_published_cents"]["senior"] == round(
        r["plant_debt_result"]["funding"]["sources_and_uses"]["sources"][
            "senior_debt_usd"
        ]
        * 100
    )


def test_delayed_vat_bridge_is_separate_and_conserves_cash(cfg):
    from analytics.contracts.ann_c_vat_bridge import VatBridgeTerms

    r = joint_request(cfg, balanced=True)
    baseline = execute_joint_ann(cfg, r)
    terms = VatBridgeTerms(
        "event", date(2030, 1, 1), date(2031, 1, 1), F(1, 10), "fixture bridge terms"
    )
    delayed = execute_joint_ann(
        cfg, replace(r, contemporaneous_vat_recovery=False, vat_bridge_terms=(terms,))
    )
    v = delayed["vat_bridge"]
    assert v["total_draw_lkr"] == 34830 and v["total_interest_lkr"] == 3483
    a, b = v["events"][0]["cash_events"]
    assert a["closing_receivable_lkr"] == a["closing_bridge_lkr"] == 34830
    assert (
        b["closing_receivable_lkr"] == b["closing_bridge_lkr"] == 0
        and b["net_incremental_equity_cash_lkr"] == -3483
    )
    assert (
        delayed["plant_capex_usd"] == baseline["plant_capex_usd"]
        and delayed["funding"] == baseline["funding"]
    )
    assert delayed["plant_kpis"] == baseline["plant_kpis"]
    assert delayed["input_binding_sha256"] != baseline["input_binding_sha256"]
    for wrong in (
        replace(terms, recovery_date=date(2032, 1, 1)),
        replace(terms, invoice_event_id="wrong"),
        replace(terms, annual_rate=F(-1, 10)),
    ):
        with pytest.raises(ValueError):
            execute_joint_ann(
                cfg,
                replace(
                    r, contemporaneous_vat_recovery=False, vat_bridge_terms=(wrong,)
                ),
            )
    with pytest.raises(ValueError):
        execute_joint_ann(cfg, replace(r, vat_bridge_terms=(terms,)))


def test_group_cash_and_vat_bridge_same_run(cfg):
    from analytics.contracts.ann_c_group_cash import GroupCashScope
    from analytics.contracts.ann_c_vat_bridge import VatBridgeTerms

    r = joint_request(cfg, balanced=True)
    scope = GroupCashScope(2030, 2030, 2030, 0.1, 0.12)
    base = execute_joint_ann(cfg, replace(r, group_cash_scope=scope))
    terms = VatBridgeTerms(
        "event", date(2030, 1, 1), date(2031, 1, 1), F(1, 10), "fixture bridge terms"
    )
    delayed = execute_joint_ann(
        cfg,
        replace(
            r,
            contemporaneous_vat_recovery=False,
            vat_bridge_terms=(terms,),
            group_cash_scope=replace(scope, vat_recovery_fx=(("event", F(309)),)),
        ),
    )
    g = base["group_cash_projection"]
    d = delayed["group_cash_projection"]
    assert len(g["rows"]) == 23 and g["rows"][0][
        "group_project_cash_usd"
    ] == pytest.approx(-122007703.17 - 960)
    assert (
        g["rows"][2]["transmission_project_cash_usd"] == 530
        and g["rows"][2]["plant_project_cash_usd"] == 0
    )
    assert (
        g["rows"][3]["plant_project_cash_usd"]
        == base["plant_annual_rows"][0]["cfads_usd"]
    )
    assert g["eliminated_reimbursements_usd"] == 1140000
    assert d["rows"][1]["vat_bridge_interest_cash_usd"] == pytest.approx(-3483 / 309)
    assert d["common_rate_project_npv_usd"] == g["common_rate_project_npv_usd"]
    assert d["common_rate_equity_npv_usd"] - g[
        "common_rate_equity_npv_usd"
    ] == pytest.approx(-3483 / 309 / 1.12, abs=0.00001)
    with pytest.raises(ValueError):
        execute_joint_ann(
            cfg, replace(r, group_cash_scope=replace(scope, plant_start_year=2031))
        )


def test_broad_risk_prices_every_additional_native_physical_line(cfg):
    r = joint_request(cfg, balanced=True, broad=True)
    actual = execute_joint_ann(cfg, r)
    broad = actual["input_binding"]["broad_risk"]
    assert len(broad["rows"]) == 21 and {x["package"] for x in broad["rows"]} == {
        2,
        3,
        4,
        5,
        6,
        10,
    }
    assert {x["currency"] for x in broad["rows"]} == {"USD", "LKR"}
    assert {x["line_id"] for x in broad["rows"]} == set(
        r.broad_risk_scope.expected_line_ids
    )
    base = execute_joint_ann(cfg, joint_request(cfg, balanced=True))
    inc = sum(D(broad[k]) for k in ("escalation_usd", "qra_usd"))
    assert actual["plant_capex_usd"] - base["plant_capex_usd"] == pytest.approx(
        float(inc), abs=0.001
    )
    assert (
        actual["funding"]["uses_cents"]
        == actual["funding"]["senior_debt_cents"] + actual["funding"]["equity_cents"]
    )
    assert actual["plant_kpis"]["project_npv"] < base["plant_kpis"]["project_npv"]
    with pytest.raises(ValueError):
        execute_joint_ann(
            cfg,
            replace(
                r,
                broad_risk_scope=replace(
                    r.broad_risk_scope,
                    expected_line_ids=r.broad_risk_scope.expected_line_ids[:-1],
                ),
            ),
        )
