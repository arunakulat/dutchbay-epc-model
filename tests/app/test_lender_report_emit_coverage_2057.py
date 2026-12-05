"""Internal DBPL annexures rendered from declared receipts (#2057 coverage)."""

import pytest

from app.reports.lender_report_emit import (
    emit_integrated_portfolio_dbpl,
    emit_internal_shared_bess_dbpl,
)
from tests.analytics.test_executive_workbook_integrated_coverage_2057 import receipt

pytest.importorskip("weasyprint")


def integrated_receipt():
    r = receipt()
    r["receipt_sha256"] = "1" * 64
    r["paired"]["counts"] = {"n": 5, "a": 1, "b": 2, "union": 2, "intersection": 1}
    r["debt_search"]["candidates"][0].update(breaches=1, denominator=5, feasible=True)
    r["capital"]["allocation"]["receipt_sha256"] = "2" * 64
    r["native_pair"]["counts"] = {
        "n": 5,
        "a": 0,
        "b": 1,
        "union": 1,
        "intersection": 0,
    }
    r["native_pair"]["source_controls"]["A"].update(control_count=3, event_count=4)
    return r


def test_integrated_annexure_reports_every_declared_section(tmp_path):
    html_path, pdf_path = emit_integrated_portfolio_dbpl(
        integrated_receipt(), scenario="synthetic", output_dir=tmp_path / "out"
    )
    html = html_path.read_text(encoding="utf-8")
    assert html_path.name == "integrated-portfolio.html"
    assert pdf_path.read_bytes().startswith(b"%PDF")
    for expected in (
        "Integrated R03-R06 portfolio engineering",
        "Operating settlement",
        # Exact two-decimal formatting of the declared LKR amounts.
        "<td>100.00</td>",
        "<td>40.00</td>",
        "Component WBS and capitalised indirect levies",
        "shared_bess_battery_usd",
        "plant / 5",
        "400,000.00",
        "154,600.00",
        "166,380,000.00",
        "Capital receipt: " + "2" * 64,
        "Complete paired denominator: 5. A breaches: 1; B breaches: 2; either: 2; both: 1.",
        "<td>gear-60</td><td>60.00</td><td>1/5</td><td>True</td>",
        "Declared native contractual replay",
        "SPV A: 3 controls, 4 payment events; source control receipt " + "c" * 64,
        "Qualification and release gates",
    ):
        assert expected in html


def test_integrated_annexure_without_capital_or_native_omits_those_sections(tmp_path):
    r = receipt(capital=False, native=False)
    r["receipt_sha256"] = "3" * 64
    r["paired"]["counts"] = {"n": 2, "a": 0, "b": 0, "union": 0, "intersection": 0}
    r["debt_search"]["candidates"][0].update(breaches=0, denominator=2, feasible=False)
    html_path, _ = emit_integrated_portfolio_dbpl(
        r, scenario="synthetic", output_dir=tmp_path
    )
    html = html_path.read_text(encoding="utf-8")
    assert "Allocated capital and canonical financing changes" not in html
    assert "Declared native contractual replay" not in html
    assert "<td>0/2</td><td>False</td>" in html


def shared_receipt(lcos=None):
    r = {
        "receipt_sha256": "4" * 64,
        "input_sha256": "5" * 64,
        "asset_identity": "shared",
        "revenue_basis": "actual_simulated_discharge_at_declared_export_tariff",
        "hours": 8760,
        "feasible": True,
        "energy": {"grid_charge_mwh": "10", "discharge_ac_mwh": "8.5"},
        "currency_totals": {
            "LKR": {"external_net_minor": 100, "a_net_minor": 40, "b_net_minor": 60}
        },
    }
    if lcos is not False:
        r["canonical_lcos_benchmark"] = {"result": {"lcos_usd_per_mwh": lcos}}
    return r


@pytest.mark.parametrize(
    "lcos,expected",
    [
        (123.456789, "<p>USD/MWh: 123.45679</p>"),
        (None, "<p>Undefined: zero discounted discharge.</p>"),
    ],
)
def test_shared_bess_annexure_lcos_benchmark_branches(tmp_path, lcos, expected):
    html_path, pdf_path = emit_internal_shared_bess_dbpl(
        shared_receipt(lcos), scenario="synthetic", output_dir=tmp_path
    )
    html = html_path.read_text(encoding="utf-8")
    assert expected in html
    assert "Canonical modelled lifetime LCOS benchmark" in html
    assert "<td>grid_charge_mwh</td><td>10</td>" in html
    assert "<td>discharge_ac_mwh</td><td>8.5</td>" in html
    assert "<td>LKR</td><td>100</td><td>40</td><td>60</td>" in html
    assert pdf_path.read_bytes().startswith(b"%PDF")


def test_shared_bess_annexure_without_benchmark_omits_lcos_section(tmp_path):
    html_path, _ = emit_internal_shared_bess_dbpl(
        shared_receipt(False), scenario="synthetic", output_dir=tmp_path
    )
    assert "LCOS benchmark" not in html_path.read_text(encoding="utf-8")
