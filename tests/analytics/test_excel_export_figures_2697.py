"""The Excel export shows the engine's figures and the scenario's own covenant (#2697)."""

from __future__ import annotations

import copy
import runpy
from pathlib import Path
from typing import Any, Dict

import openpyxl
import pytest
import yaml

from scripts import export_to_excel as export

REPO = Path(__file__).resolve().parents[2]
PROJECTS = ("dutchbay_lendercase_2025Q4", "mullikulam_2x50mw_mannar")
_RESULTS: Dict[str, Dict[str, Any]] = {}


def _results(name: str) -> Dict[str, Any]:
    if name not in _RESULTS:
        _RESULTS[name] = export.run_v14_pipeline(
            str(REPO / "scenarios" / f"{name}.yaml"), validation_mode="strict"
        )
    return copy.deepcopy(_RESULTS[name])


def _workbook(results: Dict[str, Any], out: Path, monkeypatch: Any) -> Any:
    monkeypatch.setattr(export, "run_v14_pipeline", lambda *a, **k: results)
    export.export_to_excel("scenario.yaml", str(out))
    return openpyxl.load_workbook(out)


@pytest.mark.parametrize("name", PROJECTS)
def test_the_sheets_carry_the_engine_figures(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = _results(name)
    book = _workbook(results, tmp_path / "a.xlsx", monkeypatch)
    debt = results["debt_result"]
    cash = list(book["Annual Cashflow"].iter_rows(min_row=2, values_only=True))
    detail = list(book["Debt Service Detail"].iter_rows(min_row=4, values_only=True))
    assert len(cash) == len(detail) == len(results["annual_rows"])
    assert sum(r[4] for r in cash) == pytest.approx(sum(debt["debt_service_total"]))
    assert sum(r[5] for r in cash) == pytest.approx(sum(debt["interest_total"]))
    # What the schedule repays is what the balance loses before the balloon.
    repaid = max(debt["debt_outstanding"]) - debt["balloon_remaining"]
    assert repaid > 0.0
    assert sum(r[6] for r in cash) == pytest.approx(repaid)
    # A workbook keeps 15 digits of a number.
    for row, dscr in zip(cash, debt["dscr_by_year"].values(), strict=True):
        assert row[7] == (None if dscr is None else pytest.approx(dscr, rel=1e-12))
    assert detail[0][7] == "Interest-Only" and detail[1][7] == "Amortizing"
    assert detail[-1][7] == "No scheduled service"
    kpis = {
        r[0]: r[1] for r in book["KPI Summary"].iter_rows(min_row=4, values_only=True)
    }
    assert kpis["Project NPV"] == pytest.approx(results["kpis"]["project_npv"])


@pytest.mark.parametrize("name", PROJECTS)
def test_the_covenant_is_the_scenario_target(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = _results(name)
    sheet = _workbook(results, tmp_path / "a.xlsx", monkeypatch)["Debt Covenants"]
    target = results["scenario_result"]["config"]["Financing_Terms"]["target_dscr"]
    rows = list(sheet.iter_rows(min_row=12, max_col=4, values_only=True))
    assert {r[2] for r in rows} == {target}
    assert sheet["B5"].value == results["debt_result"]["tenor_years"]
    assert {r[3] for r in rows if r[1] is not None} == {"✓ PASS"}
    assert {r[3] for r in rows if r[1] is None} == {"No scheduled service"}

    strict = _results(name)
    strict["scenario_result"]["debt_covenants"]["dscr_threshold"] = 1.45
    sheet = _workbook(strict, tmp_path / "b.xlsx", monkeypatch)["Debt Covenants"]
    rows = list(sheet.iter_rows(min_row=12, max_col=4, values_only=True))
    assert {r[3] for r in rows if r[1] is not None} == {"✗ FAIL"}


@pytest.mark.parametrize(
    ("block", "key"),
    [
        ("row", "debt_service_total"),
        ("row", "interest_usd"),
        ("row", "revenue_lkr"),
        ("debt", "tenor_years"),
        ("debt", "construction_years"),
        ("year", 3.0),
    ],
)
def test_a_missing_figure_stops_the_export(
    block: str, key: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = _results(PROJECTS[1])
    source = {
        "row": results["annual_rows"][2],
        "debt": results["debt_result"],
        "year": results["debt_result"]["dscr_by_year"],
    }[block]
    del source[key]
    out = tmp_path / "a.xlsx"
    with pytest.raises(ValueError, match=str(3 if block == "year" else key)):
        _workbook(results, out, monkeypatch)
    assert not out.exists()


@pytest.mark.parametrize("status", ["undefined", "not_computed"])
def test_an_irr_that_was_not_solved_is_named(
    status: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = _results(PROJECTS[0])
    results["kpis"] |= {"project_irr": 0.0, "project_irr_status": status}
    sheet = _workbook(results, tmp_path / "a.xlsx", monkeypatch)["KPI Summary"]
    assert sheet["B5"].value == status.replace("_", " ")


def test_the_generator_proposes_no_project_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every question is asked again after an empty answer and names no figure."""
    answers = {"Amortization": "sculpted", "Construction schedule": "40,60"}
    answers |= {"Debt drawdown": "0.4,0.6", "Output filename": str(tmp_path / "s.yaml")}
    asked: list[str] = []

    def reply(question: str) -> str:
        asked.append(question)
        if asked.count(question) == 1 and not question.startswith("Output"):
            return ""
        return next((v for k, v in answers.items() if question.startswith(k)), "7")

    monkeypatch.setattr("builtins.input", reply)
    runpy.run_path(
        str(REPO / "scripts/analysis/gen_scenario_yaml.py"), run_name="__main__"
    )
    written = yaml.safe_load((tmp_path / "s.yaml").read_text())
    assert written["capex"] == {"usd_total": 7.0}
    assert written["Financing_Terms"]["construction_schedule"] == [40.0, 60.0]
    assert all("[" not in q for q in asked) and len(asked) == 2 * 18 + 1
