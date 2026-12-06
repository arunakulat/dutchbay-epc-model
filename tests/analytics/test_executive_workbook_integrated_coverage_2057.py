"""Integrated-portfolio workbook sheets from a declared receipt (#2057 coverage)."""

import openpyxl
import pytest

from analytics.executive_workbook import (
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
    emit_integrated_portfolio_workbook,
)

LEVIES = {
    "cid_usd": 40000,
    "pal_usd": 20000,
    "sscl_import_usd": 10000,
    "vat_capex_usd": 84600,
    "total_usd": 154600,
}


def receipt(*, components=True, native=True, capital=True):
    r = {
        "receipt_sha256": "r" * 64,
        "population_identity": "pop-1",
        "limitations": "synthetic",
        "paired": {"counts": {"trials": 7, "paired": 5}},
        "operating_adjustments": {
            "A": [
                {
                    "operating_year": 1,
                    "revenue_lkr": 100.0,
                    "cost_lkr": 40.0,
                    "source_receipt_sha256": "a" * 64,
                }
            ],
            "B": [
                {
                    "operating_year": 1,
                    "revenue_lkr": 200.0,
                    "cost_lkr": 80.0,
                    "source_receipt_sha256": "b" * 64,
                }
            ],
        },
        "debt_search": {
            "candidates": [
                {
                    "key": "gear-60",
                    "debt_usd_cents": 6000,
                    "observations": [
                        {"trial_identity": "t0", "minimum_dscr": 1.4},
                        {"trial_identity": "t1", "minimum_dscr": 1.2},
                    ],
                }
            ]
        },
    }
    if capital:
        cap = {
            "allocation": {
                "events": [
                    {
                        "settlement_identity": "inv-1",
                        "currency": "USD",
                        "settlement_date": "2025-01-01",
                        "minor_units": 1000,
                        "a_native_minor": 400,
                        "b_native_minor": 600,
                        "a_lkr_minor": "120000",
                        "b_lkr_minor": "180000",
                    }
                ],
                "entities": {
                    "A": {
                        "components": [
                            {
                                "settlement_identity": "inv-1",
                                "wbs_key": "shared_bess_battery_usd",
                                "tax_class": "plant",
                                "imported_fraction": "1",
                                "pre_levy_usd": "400000",
                                "levies_usd": LEVIES,
                                "gross_usd": 554600.0,
                                "depreciable_lkr": 166380000.0,
                                "depreciation_years": 5,
                            }
                        ]
                    }
                },
            },
            "funding": {
                "A": {
                    "uses_delta_usd": {"capex_usd": 554600.0},
                    "sources_delta_usd": {"debt_usd": 332760.0, "equity_usd": 221840.0},
                    "import_levies_in_capex_delta_usd": 154600.0,
                    "funding_rounding_residual_usd": 0.0,
                    "depreciation_delta_lkr": [33276000.0, 33276000.0],
                }
            },
        }
        if components:
            cap["component_funding"] = {
                "basis": "pro rata by gross financed cost",
                "entities": {
                    "A": [
                        {
                            "settlement_identity": "inv-1",
                            "wbs_key": "shared_bess_battery_usd",
                            "gross_weight": "1",
                            "uses_delta_usd": {"capex_usd": "554600"},
                            "sources_delta_usd": {"debt_usd": "332760"},
                        }
                    ]
                },
            }
        r["capital"] = cap
    if native:
        period = {
            "operating_year": 1,
            "annual_fx_lkr_per_usd": 300.0,
            "service_lkr": 90.0,
            "dscr": 1.5,
        }
        r["native_pair"] = {
            "counts": {"trials": 7},
            "receipt_sha256": "n" * 64,
            "basis": "declared native",
            "authority": "declared",
            "source_controls": {
                "A": {
                    "extract_sha256": "e" * 64,
                    "receipt_sha256": "c" * 64,
                    "rows": [
                        {
                            "period": 1,
                            "tranche_id": "tr-1",
                            "currency": "USD",
                            "opening_principal_minor": 1000,
                            "closing_principal_minor": 900,
                            "interest_minor": 10,
                            "principal_minor": 100,
                            "fee_minor": 1,
                            "event_dates": ["2027-01-01", "2027-07-01"],
                            "zero_service_reason": "",
                            "source_reference": "facility letter",
                        }
                    ],
                }
            },
            "entities": {
                "A": {
                    "observations": [
                        {
                            "trial_identity": "t0",
                            "replay": {
                                "minimum_dscr": 1.5,
                                "schedule_digest": "s" * 8,
                                "fx_digest": "f" * 8,
                                "periods": [period],
                            },
                        }
                    ]
                }
            },
        }
    return r


def sheet_rows(path, name):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        return [list(r) for r in wb[name].iter_rows(values_only=True)]
    finally:
        wb.close()


def test_full_receipt_writes_every_declared_sheet(tmp_path):
    out = emit_integrated_portfolio_workbook(receipt(), tmp_path / "sub" / "w.xlsx")
    wb = openpyxl.load_workbook(out, read_only=True)
    names = wb.sheetnames
    wb.close()
    assert names == [
        "Integrated",
        "OperatingSettlement",
        "ModelDebtObservations",
        "CapitalAllocation",
        "CapitalWBS",
        "ComponentFunding",
        "FundingDelta",
        "DepreciationDelta",
        "NativeSourceControls",
        "NativeDebtObservations",
        "NativeDebtPeriods",
    ]
    overview = sheet_rows(out, "Integrated")
    assert overview[0][0] == EXECUTIVE_WORKBOOK_F5_CAVEAT
    assert ["model count trials", 7] in [r[:2] for r in overview]
    assert ["declared native count trials", 7] in [r[:2] for r in overview]
    assert ["A source extract SHA-256", "e" * 64] in [r[:2] for r in overview]
    assert ["native basis", "declared native"] in [r[:2] for r in overview]

    assert sheet_rows(out, "OperatingSettlement")[1:] == [
        ["A", 1, 100.0, 40.0, "a" * 64],
        ["B", 1, 200.0, 80.0, "b" * 64],
    ]
    assert sheet_rows(out, "ModelDebtObservations")[1:] == [
        ["gear-60", 6000, "t0", 1.4],
        ["gear-60", 6000, "t1", 1.2],
    ]
    assert sheet_rows(out, "CapitalAllocation")[1] == [
        "inv-1",
        "USD",
        "2025-01-01",
        1000,
        400,
        600,
        "120000",
        "180000",
    ]
    assert sheet_rows(out, "CapitalWBS")[1] == [
        "A",
        "inv-1",
        "shared_bess_battery_usd",
        "plant",
        "1",
        "400000",
        40000,
        20000,
        10000,
        84600,
        554600.0,
        166380000.0,
        5,
    ]
    comp = sheet_rows(out, "ComponentFunding")
    assert comp[0][0] == "pro rata by gross financed cost"
    assert comp[2] == [
        "A",
        "inv-1",
        "shared_bess_battery_usd",
        "1",
        "uses_delta_usd",
        "capex_usd",
        "554600",
    ]
    assert comp[3][4:] == ["sources_delta_usd", "debt_usd", "332760"]
    funds = sheet_rows(out, "FundingDelta")
    assert funds[1] == ["A", "uses_delta_usd", "capex_usd", 554600.0]
    assert ["A", "sources_delta_usd", "equity_usd", 221840.0] in funds
    assert funds[-2] == [
        "A",
        "of_which_not_additive",
        "import_levies_in_capex_delta_usd",
        154600.0,
    ]
    assert funds[-1] == [
        "A",
        "rounding_residual_not_additive",
        "funding_rounding_residual_usd",
        0.0,
    ]
    assert sheet_rows(out, "DepreciationDelta")[1:] == [
        ["A", 1, 33276000.0],
        ["A", 2, 33276000.0],
    ]
    controls = sheet_rows(out, "NativeSourceControls")
    assert controls[1] == [
        "A",
        1,
        "tr-1",
        "USD",
        "1000",
        "900",
        "10",
        "100",
        "1",
        "2027-01-01; 2027-07-01",
        None,
        "facility letter",
    ]
    assert sheet_rows(out, "NativeDebtObservations")[1] == [
        "A",
        "t0",
        1.5,
        "s" * 8,
        "f" * 8,
    ]
    periods = sheet_rows(out, "NativeDebtPeriods")
    assert periods[0] == [
        "SPV",
        "Trial identity",
        "operating_year",
        "annual_fx_lkr_per_usd",
        "service_lkr",
        "dscr",
    ]
    assert periods[1] == ["A", "t0", 1, 300.0, 90.0, 1.5]


def test_receipt_without_component_funding_omits_wbs_sheets(tmp_path):
    out = emit_integrated_portfolio_workbook(
        receipt(components=False, native=False), tmp_path / "w.xlsx"
    )
    wb = openpyxl.load_workbook(out, read_only=True)
    names = wb.sheetnames
    wb.close()
    assert "CapitalWBS" not in names and "ComponentFunding" not in names
    assert {"CapitalAllocation", "FundingDelta", "DepreciationDelta"} <= set(names)
    assert not any(n.startswith("Native") for n in names)


def test_receipt_without_capital_or_native_has_only_model_sheets(tmp_path):
    out = emit_integrated_portfolio_workbook(
        receipt(capital=False, native=False), tmp_path / "w.xlsx"
    )
    wb = openpyxl.load_workbook(out, read_only=True)
    names = wb.sheetnames
    wb.close()
    assert names == ["Integrated", "OperatingSettlement", "ModelDebtObservations"]


def test_missing_required_receipt_section_fails_closed(tmp_path):
    bad = receipt(capital=False, native=False)
    del bad["paired"]
    with pytest.raises(KeyError):
        emit_integrated_portfolio_workbook(bad, tmp_path / "w.xlsx")
