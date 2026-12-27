"""The lender report states the run's own operating reserve (#1399).

The equity waterfall builds its reserve from operating cash, and its months can come
from an equity-section ``min_reserve_months`` override rather than the financing-side
``Financing_Terms.reserves.dsra_months``. Before #1399 the report always quoted the
financing input. It now quotes the run's equity summary, names the key that set it, and
keeps a zero target and a legacy report without an equity summary distinguishable.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
import yaml

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import build_report_context

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _lender() -> Dict[str, Any]:
    with LENDER.open(encoding="utf-8") as handle:
        return copy.deepcopy(yaml.safe_load(handle))


def _with_equity_reserve(config: Dict[str, Any], months: float) -> Dict[str, Any]:
    """Add an equity-section reserve override; the committed case declares none."""
    from finance.equity_distribution_v14_hydra import _named_equity_section

    name, _section = _named_equity_section(config)
    section = config.setdefault(name or "equity_distribution", {})
    section["min_reserve_months"] = months
    section["allow_distinct_reserve_months"] = True
    return config


def _render(config: Dict[str, Any], run_result: Optional[Dict[str, Any]]) -> str:
    debt = (run_result or {}).get("debt_result") or {
        "debt_total": 60_000_000.0,
        "funding": {
            "fund_at_close": False,
            "dsra_target_months": 6.0,
            "initial_dsra_usd": 0.0,
            "sources_and_uses": {
                "uses": {"capex_usd": 150_000_000.0, "idc_usd": 5_000_000.0},
                "sources": {
                    "senior_debt_usd": 65_000_000.0,
                    "equity_usd": 90_000_000.0,
                },
                "uses_total_usd": 155_000_000.0,
                "sources_total_usd": 155_000_000.0,
                "balanced": True,
            },
        },
    }
    case = CaseResult(
        status="success",
        scenario_variant="lendercase",
        kpis={"project_irr": 0.01, "equity_irr": 0.01, "min_dscr": 1.3},
        run_manifest=None,
    )
    html = render_report_html(
        build_report_context(
            case,
            generated_at="2026-12-10T00:00:00+00:00",
            scenario_config=config,
            debt_result=debt,
            run_result=run_result,
        )
    )
    return " ".join(html.split())


@pytest.fixture(scope="module")
def overlay_run() -> Dict[str, Any]:
    """Strict lender case with a three-month equity override over the six-month input."""
    config = _with_equity_reserve(_lender(), 3)
    result = run_v14_pipeline(config=copy.deepcopy(config), validation_mode="strict")
    return {"config": config, "result": result}


def test_the_overlay_run_is_what_the_test_claims(overlay_run: Dict[str, Any]) -> None:
    result = overlay_run["result"]
    funding = result["debt_result"]["funding"]
    summary = result["equity_distribution"]["equity_summary"]
    assert funding["initial_dsra_usd"] == 0.0
    assert funding["dsra_target_months"] == 6.0
    assert summary["min_reserve_months"] == 3.0
    assert summary["min_reserve_months_source"].endswith(".min_reserve_months")


def test_report_states_the_runs_reserve_not_the_financing_input(
    overlay_run: Dict[str, Any],
) -> None:
    text = _render(overlay_run["config"], overlay_run["result"])
    source = overlay_run["result"]["equity_distribution"]["equity_summary"][
        "min_reserve_months_source"
    ]
    assert "No debt service reserve is funded at financial close." in text
    assert (
        "This run builds a 3.0-month operating reserve from operating cash in the "
        f"equity waterfall, set by <code>{source}</code>"
    ) in text
    assert "6.0-month" not in text.split("No debt service reserve")[1].split("</p>")[0]


def test_committed_lender_case_names_the_dsra_key_and_assumption_basis() -> None:
    config = _lender()
    result = run_v14_pipeline(config=copy.deepcopy(config), validation_mode="strict")
    text = _render(config, result)
    assert (
        "This run builds a 6.0-month operating reserve from operating cash in the "
        "equity waterfall, set by <code>Financing_Terms.reserves.dsra_months</code> "
        "(an assumption; no term sheet)."
    ) in text


def test_zero_target_reads_differently_from_a_legacy_report() -> None:
    config = _with_equity_reserve(_lender(), 0)
    result = run_v14_pipeline(config=copy.deepcopy(config), validation_mode="strict")
    zero = _render(config, result)
    legacy = _render(config, None)
    assert "This run sets no operating reserve target" in zero
    assert "the reserve the run actually built is not shown" not in zero
    assert "the reserve the run actually built is not shown" in legacy
    assert "This run" not in legacy.split("No debt service reserve")[1].split("</p>")[0]
