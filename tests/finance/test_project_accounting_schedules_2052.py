from copy import deepcopy
from dataclasses import replace
from datetime import date
from fractions import Fraction as F

import pytest

from analytics.scenario_loader import load_scenario_config
from finance.cashflow_v14 import build_annual_rows
from finance.lk_statutory_ledger import FinancialCostYear, ProjectTaxScope, TaxAsset
from finance.project_accounting_bridge import (
    BridgeScope,
    LeaseTerms,
    YearControl,
    evaluate_held_accounting,
)
from finance.project_accounting_schedules import (
    AssetComponent,
    FixedPayment,
    Replacement,
    amortised_cost,
    asset_rollforward,
    lease_schedule,
)


def payments():
    return (FixedPayment(2027, F(60)), FixedPayment(2028, F(55)))


def test_amortised_cost_exact_effective_interest_and_rejection():
    p = payments()
    rows = amortised_cost(p, F(1, 10), F(100), source="synthetic fixed cash contract")
    assert [
        (x.opening, x.effective_interest, x.cash_payment, x.closing) for x in rows
    ] == [(100, 10, 60, 50), (50, 5, 55, 0)]
    with pytest.raises(ValueError, match="do not reconcile"):
        amortised_cost(p, F(1, 10), F(101), source="synthetic")
    with pytest.raises(ValueError, match="consecutive"):
        amortised_cost(
            (p[0], replace(p[1], year=2029)), F(1, 10), F(100), source="synthetic"
        )


def test_lease_rou_and_cash_separate():
    args = dict(
        prepaid=F(20),
        incentives=F(5),
        initial_direct_cost=F(3),
        restoration=F(2),
        source="synthetic",
        control_confirmed=True,
        term_confirmed=True,
    )
    rows = lease_schedule(payments(), F(1, 10), **args)
    assert [(x.rou_opening, x.depreciation, x.rou_closing) for x in rows] == [
        (120, 60, 60),
        (60, 60, 0),
    ]
    assert sum(x.liability.cash_payment for x in rows) == 115
    with pytest.raises(ValueError, match="explicitly confirmed"):
        lease_schedule(payments(), F(1, 10), **{**args, "control_confirmed": False})


def test_physical_replacement_derecognition_and_no_double_count():
    start = date(2027, 4, 1)
    day = date(2028, 4, 1)
    old = AssetComponent(
        "old",
        "battery",
        "BESS",
        start,
        start,
        date(2029, 4, 1),
        F(731),
        F(0),
        "synthetic",
    )
    new = AssetComponent(
        "new",
        "battery",
        "BESS",
        day,
        day,
        date(2030, 4, 1),
        F(730),
        F(0),
        "synthetic replacement",
    )
    e = Replacement(
        "event-1", "old", "new", day, F(20), "dispatch augmentation event", "synthetic"
    )
    rows = asset_rollforward((old, new), (e,), (2027, 2028))
    assert (rows[0].additions, rows[0].depreciation, rows[0].closing) == (731, 366, 365)
    assert (
        rows[1].additions,
        rows[1].depreciation,
        rows[1].derecognized,
        rows[1].disposal_gain_loss,
        rows[1].closing,
    ) == (730, 365, 365, -345, 365)
    with pytest.raises(ValueError, match="duplicate"):
        asset_rollforward((old, new), (e, e), (2027, 2028))
    with pytest.raises(ValueError, match="asset mismatch"):
        asset_rollforward((old, replace(new, asset_id="other")), (e,), (2027, 2028))


def bridge_case():
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    cfg["project"].update(cod_year=2027, cod_month=4, cod_day=1, life_years=5)
    cfg["tax"].update(tax_holiday_years=0, enhanced_allowance_applies=False)
    scope = BridgeScope(
        "synthetic",
        "entity",
        "LKR",
        "declared synthetic framework",
        "synthetic scenario binding",
        "same year payment assumption",
        "rent in canonical opex",
        "ordinary PPE-only",
    )
    tax_scope = ProjectTaxScope(
        "synthetic",
        "entity",
        "LK",
        "synthetic tax scope",
        "synthetic",
        "opening zero",
        True,
    )
    p = tuple(FixedPayment(2027 + i, F(30 - 2 * i)) for i in range(5))
    controls = tuple(
        YearControl(
            FinancialCostYear(y, F(c), F(800), F(100), "synthetic"),
            F(0),
            cash,
            "synthetic operating income",
        )
        for y, c, cash in ((2027 + i, 10 - 2 * i, F(30 - 2 * i)) for i in range(5))
    )
    component = AssetComponent(
        "plant",
        "plant",
        "substation",
        date(2027, 4, 1),
        date(2027, 4, 1),
        date(2029, 4, 1),
        F(731),
        F(0),
        "synthetic",
    )
    asset = TaxAsset(
        "plant", 3, F(1000), 2027, "synthetic class", "synthetic owned and used"
    )
    terms = LeaseTerms(F(1, 10), F(20), F(5), F(3), F(2), "synthetic lease", True, True)
    return (
        cfg,
        scope,
        tax_scope,
        controls,
        (component,),
        (asset,),
        (),
        p,
        F(1, 10),
        F(100),
        "synthetic debt",
        p,
        terms,
    )


def test_actual_canonical_operating_bridge_and_unchanged_default():
    args = bridge_case()
    cfg = args[0]
    snapshot = deepcopy(cfg)
    before = build_annual_rows(cfg)
    result = evaluate_held_accounting(*args)
    assert cfg == snapshot
    assert before == build_annual_rows(cfg)
    for i, r in enumerate(result["rows"]):
        pre = F(str(before[i]["pretax_cfads_lkr"]))
        deduction = F(5 - i)
        assert r["current_tax_lkr"] == max(F(0), pre - 200 - deduction) * F(3, 10)
        assert r["deferred_tax_cash_effect_lkr"] == 0
        assert (
            r["held_loan_dscr"]
            == r["cfads_after_current_tax_and_risk_lkr"] / args[7][i].cash
        )
        assert (
            r["cash_after_held_loan_payment_lkr"]
            == r["cfads_after_current_tax_and_risk_lkr"] - args[7][i].cash
        )
        assert r["book_profit_before_tax_lkr"] == pre + args[7][i].cash - F(
            (366, 365, 0, 0, 0)[i]
        ) - 24 - F(20 - 4 * i)
    bad = (
        *args[:3],
        (replace(args[3][0], lease_cash_in_opex=F(1)), *args[3][1:]),
        *args[4:],
    )
    with pytest.raises(ValueError, match="reconcile"):
        evaluate_held_accounting(*bad)
    bad = (*args[:-1], replace(args[-1], control_confirmed=False))
    with pytest.raises(ValueError, match="explicitly confirmed"):
        evaluate_held_accounting(*bad)


def accounting_request(cfg, args):
    import json
    from dataclasses import asdict

    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.run_manifest import config_sha256
    from finance.lk_statutory_ledger import ImportInvoice, import_ledger
    from finance.project_shared_accounting import (
        Allocation,
        InvoiceLine,
        ProjectPolicy,
        TransactionFX,
    )

    scope = args[1]
    tax_scope = args[2]
    day = date(2027, 4, 1)
    p = ProjectPolicy(
        scope.project_id,
        scope.reporting_entity,
        "LK",
        "full synthetic",
        scope.framework_reference,
        "LKR",
        tax_scope.source_pack,
        "synthetic",
    )
    other = ProjectPolicy(
        "other",
        "other-entity",
        "LK",
        "full synthetic",
        "synthetic",
        "LKR",
        "synthetic",
        "synthetic",
    )
    line = InvoiceLine(
        "substation",
        "plant",
        "substation",
        day,
        "LKR",
        2,
        146200,
        0,
        0,
        "acquisition",
        "synthetic gross",
    )
    shares = [
        Allocation(
            x.project,
            F(1, 2),
            F(1, 2),
            F(1, 2),
            F(1, 2),
            "ppe",
            "synthetic rights",
            "acquisition",
            F(0),
            "synthetic",
        )
        for x in (p, other)
    ]
    fx = [
        TransactionFX(x.project, day, "LKR", "LKR", F(1), "same currency")
        for x in (p, other)
    ]
    # A separate privately imported asset, no double-counting with shared cost.
    i = ImportInvoice(
        "private-invoice",
        scope.project_id,
        day,
        "85076090",
        "declared",
        F(100),
        F(10),
        F(0),
        F(0),
        F(0),
        F(0),
        F(18, 100),
        F(25, 1000),
        F(1, 2),
        "synthetic duty",
        "synthetic recovery",
        True,
    )
    imported = import_ledger(tax_scope, [i])[0]
    c = AssetComponent(
        "private",
        "private",
        "battery",
        day,
        day,
        date(2032, 4, 1),
        imported.net_acquisition_cost_lkr,
        F(0),
        "synthetic",
    )
    ta = TaxAsset(
        "private",
        3,
        imported.net_acquisition_cost_lkr,
        2027,
        "synthetic class",
        "synthetic",
    )
    r = {
        "scenario_sha256": config_sha256(evaluated_scenario_config(cfg)),
        "scope": asdict(scope),
        "tax_scope": asdict(tax_scope),
        "controls": [asdict(x) for x in args[3]],
        "components": [asdict(args[4][0]), asdict(c)],
        "tax_assets": [asdict(args[5][0]), asdict(ta)],
        "claims": [],
        "loan": {
            "payments": [asdict(x) for x in args[7]],
            "rate": str(args[8]),
            "initial_carrying": str(args[9]),
            "source": args[10],
        },
        "lease": {"payments": [asdict(x) for x in args[11]], "terms": asdict(args[12])},
        "shared_policies": [asdict(x) for x in (p, other)],
        "shared_invoices": [
            {
                "line": asdict(line),
                "allocations": [asdict(x) for x in shares],
                "fx": [asdict(x) for x in fx],
            }
        ],
        "import_invoices": [asdict(i)],
        "import_component_bindings": {"private-invoice": "private"},
    }
    return json.loads(json.dumps(r, default=str))


def test_integrated_request_binding_and_no_double_count():
    import hashlib
    import json

    from finance.project_accounting_bridge import run_request

    args = bridge_case()
    cfg = args[0]
    request = accounting_request(cfg, args)
    raw = json.dumps(request).encode()
    r = run_request(raw, cfg, expected_config_sha256=request["scenario_sha256"])
    assert len(r["accounting"]["rows"]) == 5
    assert len(r["shared_rows"]) == 2
    assert len(r["country_baskets"]) == 2
    assert F(r["shared_rows"][0]["accounting_ppe"]) == 731
    assert (
        F(r["private_imports"][0]["net_acquisition_cost_lkr"])
        == F(r["accounting"]["rows"][0]["asset_rollforward"]["additions"]) - 731
    )
    assert r["request_sha256"] == hashlib.sha256(raw).hexdigest()
    digest = r.pop("receipt_sha256")
    assert (
        digest
        == hashlib.sha256(
            json.dumps(r, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    with pytest.raises(ValueError, match="identity"):
        run_request(raw, cfg, expected_config_sha256="a" * 64)
    bad = deepcopy(request)
    bad["components"][0]["cost"] = "732"
    with pytest.raises(ValueError, match="shared acquisition"):
        run_request(json.dumps(bad).encode(), cfg)
    bad = deepcopy(request)
    bad["import_component_bindings"]["private-invoice"] = "plant"
    with pytest.raises(ValueError, match="overlaps"):
        run_request(json.dumps(bad).encode(), cfg)


def test_finite_financing_selection_replays_tax_per_candidate():
    from finance.project_accounting_bridge import (
        FinancingAlternative,
        select_declared_financing,
    )

    a = bridge_case()

    def alt(key, scale):
        pp = tuple(replace(p, cash=p.cash * scale) for p in a[7])
        cc = tuple(
            replace(
                c,
                cost=replace(
                    c.cost,
                    cost=c.cost.cost * scale,
                    instrument_value=c.cost.instrument_value * scale,
                    issued_capital_and_eligible_reserves=c.cost.issued_capital_and_eligible_reserves
                    * scale,
                ),
            )
            for c in a[3]
        )
        return FinancingAlternative(
            key, F(100) * scale, F(0), F(1, 10), pp, cc, "synthetic distinct financing"
        )

    low = alt("low", F(1000000))
    high = alt("high", F(100000000))
    r = select_declared_financing(
        a[0], a[1], a[2], a[4], a[5], a[6], a[11], a[12], (high, low), F(2)
    )
    assert r["selected"] == "low"
    d = {x["key"]: x for x in r["alternatives"]}
    assert d["low"]["feasible"] and not d["high"]["feasible"]
    assert (
        d["low"]["evaluation"]["rows"][0]["current_tax_lkr"]
        != d["high"]["evaluation"]["rows"][0]["current_tax_lkr"]
    )
    assert (
        d["low"]["evaluation"]["rows"][0]["tax_assessment"]["financial_cost"][
            "current_denial"
        ]
        == 5000000
    )
    assert (
        d["high"]["evaluation"]["rows"][0]["tax_assessment"]["financial_cost"][
            "current_denial"
        ]
        == 500000000
    )


def test_cip_tax_base_before_first_owned_used_year_and_predating_refusal():
    args = list(bridge_case())
    # Asset recognized in 2027 (CIP), placed into owned/used in 2028:
    # must carry statutory cost_lkr (1000) in 2027 instead of 0 (no phantom DTL).
    args[5] = (replace(args[5][0], first_owned_used_year=2028),)
    res = evaluate_held_accounting(*args)
    row_2027 = res["rows"][0]
    row_2028 = res["rows"][1]
    assert row_2027["assessment_year"] == 2027
    assert row_2027["statutory_ppe_tax_base_lkr"] == F(1000)
    assert row_2027["component_temporary_differences"][0]["tax_base_lkr"] == F(1000)
    assert row_2027["ppe_only_dtl_lkr"] == F(0)
    assert row_2028["assessment_year"] == 2028
    assert row_2028["statutory_ppe_tax_base_lkr"] < F(1000)

    # first_owned_used_year predating component recognition must fail closed.
    args[5] = (replace(args[5][0], first_owned_used_year=2026),)
    with pytest.raises(ValueError, match="cannot predate component recognition"):
        evaluate_held_accounting(*args)


def test_emit_project_accounting_from_pipeline_real_artifacts(tmp_path):
    import hashlib
    import json
    import sys

    import openpyxl
    import yaml

    # Other tests in the same process may import the CLI runners directly;
    # drop them so the assertion below checks only the emitter/bridge path.
    for name in ("scripts.run_project_accounting", "scripts.run_lk_statutory_ledger"):
        sys.modules.pop(name, None)

    from analytics.run_identity import F5_NON_RELIANCE_NOTICE
    from app.reports.project_accounting_emit import (
        emit_project_accounting_from_pipeline,
    )

    args = bridge_case()
    cfg = args[0]
    request = accounting_request(cfg, args)

    cfg_path = tmp_path / "scenario.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=True), encoding="utf-8")
    req_path = tmp_path / "request.json"
    req_path.write_text(json.dumps(request, sort_keys=True), encoding="utf-8")

    pipeline_result = {"run_manifest": {"config_sha256": request["scenario_sha256"]}}
    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"

    summary_a = emit_project_accounting_from_pipeline(
        pipeline_result, cfg_path, req_path, out_a
    )
    summary_b = emit_project_accounting_from_pipeline(
        pipeline_result, cfg_path, req_path, out_b
    )

    # Zero scripts/ or argparse imports on the emitter/bridge path.
    assert "scripts.run_project_accounting" not in sys.modules
    assert "scripts.run_lk_statutory_ledger" not in sys.modules

    expected_files = {
        "accounting.json",
        "accounting.xlsx",
        "accounting.html",
        "accounting.pdf",
        "accounting-casper.json",
        "manifest.json",
    }
    assert {p.name for p in out_a.iterdir() if p.is_file()} == expected_files
    assert summary_b == summary_a
    assert summary_a["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert (out_a / "accounting.pdf").read_bytes().startswith(b"%PDF-")

    # Deterministic artifacts across independent output directories.
    for fname in ("accounting.json", "accounting.html", "accounting-casper.json"):
        assert (out_a / fname).read_bytes() == (out_b / fname).read_bytes()

    # Workbook readback verifies F-5 notice and expected sheets.
    wb = openpyxl.load_workbook(out_a / "accounting.xlsx", read_only=True)
    try:
        assert "Control" in wb.sheetnames
        assert "AssessmentBridge" in wb.sheetnames
        assert wb["Control"].cell(row=1, column=1).value == F5_NON_RELIANCE_NOTICE
    finally:
        wb.close()

    # Manifest SHA-256 parity.
    manifest = json.loads((out_a / "manifest.json").read_text(encoding="utf-8"))
    for fname, digest in manifest["files"].items():
        assert hashlib.sha256((out_a / fname).read_bytes()).hexdigest() == digest

    # Non-overwrite guard.
    with pytest.raises(FileExistsError):
        emit_project_accounting_from_pipeline(
            pipeline_result, cfg_path, req_path, out_a
        )


def test_the_annexure_lists_the_determinations_only_when_the_run_does(tmp_path):
    import json

    import openpyxl
    import yaml

    from analytics.accounting_determinations import accounting_determinations_result
    from app.reports.project_accounting_emit import (
        emit_project_accounting_from_pipeline,
    )
    from app.reports.project_accounting_verify import (
        verify_project_accounting_annexure,
    )

    args = bridge_case()
    cfg = args[0]
    request = accounting_request(cfg, args)
    cfg_path = tmp_path / "scenario.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=True), encoding="utf-8")
    req_path = tmp_path / "request.json"
    req_path.write_text(json.dumps(request, sort_keys=True), encoding="utf-8")
    plain = {"run_manifest": {"config_sha256": request["scenario_sha256"]}}
    entity = {"entity": "Company <A>", "jurisdiction": "Sri Lanka"}
    block = {"enabled": True, "entities": [entity]}
    listed = accounting_determinations_result(
        dict(cfg) | {"accounting_determinations": block}, answers={}, signed=[]
    )
    without, with_rows = tmp_path / "without", tmp_path / "with"
    emit_project_accounting_from_pipeline(plain, cfg_path, req_path, without)
    emit_project_accounting_from_pipeline(
        plain | {"accounting_determinations": listed}, cfg_path, req_path, with_rows
    )
    for folder in (without, with_rows):
        verify_project_accounting_annexure(folder)
    same = "accounting.json"
    assert (without / same).read_bytes() == (with_rows / same).read_bytes()
    assert "Accounting and tax decisions" not in (
        without / "accounting.html"
    ).read_text(encoding="utf-8")
    html = (with_rows / "accounting.html").read_text(encoding="utf-8")
    assert "Accounting and tax decisions" in html
    assert "Company &lt;A&gt;" in html
    assert "schedules in this document follow the accounting request" in html
    assert html.count("PLACEHOLDER: question still open") == 12
    wb = openpyxl.load_workbook(with_rows / "accounting.xlsx", read_only=True)
    try:
        rows = list(wb["Determinations"].iter_rows(values_only=True))
    finally:
        wb.close()
    assert [row[0] for row in rows[1:]] == [f"ACC-{n:02d}" for n in range(1, 13)]
    wb = openpyxl.load_workbook(without / "accounting.xlsx", read_only=True)
    try:
        assert "Determinations" not in wb.sheetnames
    finally:
        wb.close()


def test_synthetic_january_calendar_exact_operating_conservation_and_cip():
    from finance.project_accounting_bridge import AssessmentCalendar
    from finance.project_accounting_schedules import present_value

    args = list(bridge_case())
    cfg = args[0]
    cfg["project"].update(cod_month=1, cod_day=1)
    p = tuple(FixedPayment(y, F(0 if y == 2025 else 10)) for y in range(2025, 2032))
    args[3] = tuple(
        YearControl(
            FinancialCostYear(y, F(0), F(0), F(0), "synthetic full assessment"),
            F(0),
            payment.cash,
            "synthetic daily allocation",
        )
        for y, payment in zip(range(2025, 2032), p, strict=True)
    )
    args[4] = (
        replace(
            args[4][0],
            recognized_on=date(2025, 8, 1),
            available_on=date(2027, 1, 1),
            useful_end=date(2029, 1, 1),
        ),
    )
    args[5] = (replace(args[5][0], first_owned_used_year=2026),)
    args[7] = p
    args[9] = present_value(p, args[8])
    args[11] = p
    calendar = AssessmentCalendar(
        2025, "uniform_daily_synthetic", "test-only allocation"
    )
    original = deepcopy(cfg)
    annual = build_annual_rows(cfg)
    r = evaluate_held_accounting(*args, calendar=calendar)
    assert cfg == original
    rows = r["rows"]
    assert [x["assessment_year"] for x in rows] == list(range(2025, 2032))
    pre = [F(str(x["pretax_cfads_lkr"])) for x in annual]
    assert rows[0]["canonical_pre_tax_operating_cash_lkr"] == 0
    assert rows[0]["book_ppe_closing_lkr"] == 731
    assert rows[0]["tax_assessment"]["ordinary_allowance"] == 0
    assert rows[1]["canonical_pre_tax_operating_cash_lkr"] == pre[0] * F(90, 365)
    assert rows[2]["canonical_pre_tax_operating_cash_lkr"] == (
        pre[0] * F(275, 365) + pre[1] * F(91, 366)
    )
    assert rows[-1]["canonical_pre_tax_operating_cash_lkr"] == pre[-1] * F(275, 365)
    assert sum(x["canonical_pre_tax_operating_cash_lkr"] for x in rows) == sum(pre)
    assert all(x["deferred_tax_cash_effect_lkr"] == 0 for x in rows)
    weights = r["assessment_calendar"]["allocations"]
    assert all(
        sum(x["weight"] for x in weights if x["operating_year"] == i) == 1
        for i in range(1, 6)
    )
    assert rows[1]["tax_assessment"]["ordinary_allowance"] == 200
    with pytest.raises(ValueError, match="April-aligned"):
        evaluate_held_accounting(*args)
    with pytest.raises(ValueError, match="complete common"):
        evaluate_held_accounting(
            *args, calendar=replace(calendar, first_assessment_year=2026)
        )
    with pytest.raises(ValueError, match="synthetic assessment"):
        replace(calendar, allocation_basis="actual_daily")


def test_synthetic_calendar_rejects_ambiguous_leap_anniversary():
    from finance.project_accounting_bridge import AssessmentCalendar

    args = list(bridge_case())
    args[0]["project"].update(cod_year=2028, cod_month=2, cod_day=29)
    with pytest.raises(ValueError, match="leap-day"):
        evaluate_held_accounting(
            *args,
            calendar=AssessmentCalendar(
                2027, "uniform_daily_synthetic", "synthetic test"
            ),
        )
