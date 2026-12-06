"""Engine/JSON/XLSX/PDF value parity, synthetic labels and rendering checks."""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest

from analytics.bess_synthetic_assessment import assess_synthetic_bess
from app.reports.bess_synthetic_annexure import write_synthetic_outputs
from tests.finance.test_bess_synthetic_integration import ROOT, inputs


def test_all_outputs_reconcile_and_carry_synthetic_boundary(tmp_path: Path) -> None:
    pdfplumber = pytest.importorskip("pdfplumber")
    for dependency in ("weasyprint", "reportlab", "geopandas", "contextily"):
        pytest.importorskip(dependency)
    _, spec = inputs()
    payload, pipeline = assess_synthetic_bess(
        spec.model_copy(update={"trials": 1}), ROOT
    )
    paths = write_synthetic_outputs(payload, pipeline, tmp_path)
    saved = json.loads(Path(paths["json"]).read_text())
    assert saved["evidence_kind"] == "SYNTHETIC_NOT_CONTRACTUAL"
    workbook = openpyxl.load_workbook(paths["workbook"], read_only=True, data_only=True)
    all_text = " ".join(
        str(cell) for row in workbook["ScenarioSummary"].values for cell in row
    )
    assert "SYNTHETIC_NOT_CONTRACTUAL" in all_text
    cashflow = list(workbook["Cashflow"].values)
    headers = cashflow[0]
    revenue = headers.index("bess_revenue_lkr")
    assert [row[revenue] for row in cashflow[1:]] == pytest.approx(
        [row["net_payment_lkr"] for row in saved["settlement"]["annual"]]
    )
    with pdfplumber.open(paths["pdf"]) as document:
        text = "\n".join(page.extract_text() or "" for page in document.pages)
    assert "SYNTHETIC" in text
    assert "210,300,000.00" in text
    assert "Not approved" in text and "for reliance" in text
    assert "\ufffd" not in text and "\u25a0" not in text
    assert "SYNTHETIC_NOT_CONTRACTUAL" in Path(paths["manifest"]).read_text()
    workbook.close()
