"""Positive and negative Morris report-qualification oracles (#2135)."""

from __future__ import annotations

import copy
from typing import Any, Mapping

import pytest

from analytics.sensitivity.global_sa import run_morris
from app.reports.renderer import render_report_html, render_report_pdf
from app.reports.report_orchestration import (
    PRODUCTION_REPORT_SENSITIVITY_PROFILE,
    build_report_context_from_case,
    compute_report_sensitivity,
    run_report_case,
)
from app.services.pipeline_service import run_finance_case
from app.services.report_global_sa import compute_report_global_sa
from tests.integration.test_lender_report_e2e import GENERATED_AT, _inputs


def _analytical_scenario() -> dict[str, Any]:
    return {
        "monte_carlo": {
            "parameters": [
                {"name": "tariff.lkr_per_kwh", "low": 10.0, "high": 20.0},
                {"name": "opex.usd_per_year", "low": 1.0, "high": 2.0},
            ]
        }
    }


def test_compute_report_global_sa_positive_analytical_oracle() -> None:
    """Finite analytical model ranks the dominant driver first with exact run count."""

    def _linear_eval(params: Mapping[str, float]) -> dict[str, float]:
        irr = 3.0 * float(params["tariff.lkr_per_kwh"]) + float(
            params["opex.usd_per_year"]
        )
        return {"project_irr": irr}

    def _runner(config_path: str, **kwargs: Any) -> dict[str, Any]:
        return run_morris(config_path, evaluate_fn=_linear_eval, **kwargs)

    block = compute_report_global_sa(
        _analytical_scenario(), n_trajectories=8, runner=_runner
    )
    assert block is not None
    assert block.method == "morris"
    assert block.n_runs == 24
    assert [d.name for d in block.drivers] == [
        "tariff.lkr_per_kwh",
        "opex.usd_per_year",
    ]
    assert (block.drivers[0].mu_star or 0.0) > (block.drivers[1].mu_star or 0.0)


def test_compute_report_global_sa_negative_poisoned_irr_oracle() -> None:
    """Majority-nonfinite trajectories trigger nan_poisoned omission (no zero table)."""

    def _poisoned_eval(params: Mapping[str, float]) -> dict[str, Any]:
        if float(params["tariff.lkr_per_kwh"]) > 13.0:
            return {"project_irr": None}
        return {"project_irr": 0.12}

    def _runner(config_path: str, **kwargs: Any) -> dict[str, Any]:
        return run_morris(config_path, evaluate_fn=_poisoned_eval, **kwargs)

    block = compute_report_global_sa(
        _analytical_scenario(), n_trajectories=8, runner=_runner
    )
    assert block is None


@pytest.mark.slow
@pytest.mark.report_qualification
def test_complete_production_report_matrix_completes_morris_on_finite_irr_case() -> (
    None
):
    """Positive qualification oracle: Morris completes (128/128) when IRR stays finite."""
    report_case = run_report_case(
        _inputs(), generated_at=GENERATED_AT, finance_runner=run_finance_case
    )
    finite_scenario = copy.deepcopy(report_case.scenario_config)
    for param in finite_scenario["monte_carlo"]["parameters"]:
        if param.get("name") == "fx.annual_depr":
            param["low"] = 0.007
            param["high"] = 0.04

    bundle = compute_report_sensitivity(
        finite_scenario,
        profile=PRODUCTION_REPORT_SENSITIVITY_PROFILE,
    )
    ctx = build_report_context_from_case(report_case, bundle)
    html = render_report_html(ctx)
    pdf = render_report_pdf(ctx)

    metadata = {row.method: row for row in bundle.methods}
    assert bundle.profile == "production_full"
    assert bundle.tornado is not None
    assert bundle.morris is not None
    assert bundle.pawn is not None
    assert metadata["tornado"].requested_evaluations == 15
    assert metadata["tornado"].effective_evaluations == 15
    assert metadata["tornado"].outcome == "completed"
    assert metadata["morris"].requested_evaluations == 128
    assert metadata["morris"].effective_evaluations == 128
    assert metadata["morris"].outcome == "completed"
    assert metadata["pawn"].requested_evaluations == 256
    assert metadata["pawn"].effective_evaluations == 256
    assert metadata["pawn"].outcome == "completed"
    assert bundle.requested_evaluations == 399
    assert bundle.effective_evaluations == 399
    assert ctx.tornado is bundle.tornado
    assert ctx.global_sa is bundle.morris
    assert ctx.global_sa_pawn is bundle.pawn
    for section in (
        "Sensitivity Tornado",
        "Morris Screening",
        "PAWN (Distribution-Based)",
    ):
        assert section in html
    assert pdf[:5] == b"%PDF-"
