"""Tests for CAMP-02 evidence-bound report narrative defaults (#2028)."""

from __future__ import annotations

from typing import Any, Dict

import pytest

from analytics.run_manifest import config_sha256
from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import build_report_context


def _case_result(
    scenario: Dict[str, Any], *, manifest_sha: str | None = None
) -> CaseResult:
    sha = manifest_sha if manifest_sha is not None else config_sha256(scenario)
    return CaseResult(
        scenario_variant="synthetic_wind_bess_50mw",
        status="ok",
        kpis={
            "project_irr": 0.040481,
            "equity_irr": 0.009479,
            "project_npv": -26_989_000.0,
            "equity_npv": -18_500_000.0,
            "min_dscr": 0.82849,
            "avg_dscr": 1.02,
            "llcr": 0.91,
            "plcr": 0.96,
            "equity_moic": 0.84,
            "discount_rate_used": 0.085,
            "balloon_pct": 0.0,
        },
        run_manifest={"config_sha256": sha, "model_version": "15.37.0"},
    )


def _synthetic_annuity_scenario() -> Dict[str, Any]:
    return {
        "project": {"name": "Synthetic 50MW Wind + 10MW BESS", "capacity_mw": 50.0},
        "generation": {
            "technologies": {
                "wind": {"type": "wind", "capacity_mw": 50.0, "capacity_factor": 0.34},
                "bess": {"type": "bess", "power_mw": 10.0, "energy_mwh": 40.0},
            }
        },
        "Financing_Terms": {"amortization_type": "annuity", "tenor_years": 12},
        "fx": {
            "mode": "deterministic",
            "start_lkr_per_usd": 300.0,
            "annual_depr": 0.04,
            "base_currency": "USD",
            "quote_currency": "LKR",
        },
        "tax": {"corporate_tax_rate": 0.30},
    }


def _evidenced_historical_scenario() -> Dict[str, Any]:
    return {
        "project": {"name": "Mannar Historical Evidenced Wind", "capacity_mw": 100.0},
        "wind_resource": {"weibull_a": 8.199, "weibull_k": 2.665},
        "Financing_Terms": {"amortization_type": "sculpted", "target_dscr": 1.30},
        "capex": {"usd_total": 155_000_000.0, "estimate_class": 3},
        "fx": {
            "mode": "deterministic",
            "start_lkr_per_usd": 300.0,
            "annual_depr": 0.04,
            "base_currency": "USD",
            "quote_currency": "LKR",
        },
        "tax": {"corporate_tax_rate": 0.30},
        "evidence_register": {
            "entries": {
                "capacity_factor": {
                    "source": "ERA5 reanalysis Weibull fit (2020-2024)",
                    "as_of": "2025-10-01",
                    "tier": "secondary",
                },
                "tariff": {
                    "source": "CEB standardized PPA deemed-energy curtailment clause",
                    "as_of": "2025-10-01",
                    "tier": "primary",
                },
                "capex": {
                    "source": "SINOHYDRO fixed-price EPC quotation",
                    "as_of": "2025-10-01",
                    "tier": "primary",
                },
                "tax": {
                    "source": "IMF-reformed Sri Lankan Inland Revenue regime",
                    "as_of": "2025-10-01",
                    "tier": "primary",
                },
            }
        },
    }


def test_unseen_synthetic_scenario_omits_unevidenced_historical_claims() -> None:
    """Synthetic declared-CF / annuity scenario renders zero historical project claims."""
    scenario = _synthetic_annuity_scenario()
    case = _case_result(scenario)
    ctx = build_report_context(
        case,
        generated_at="2026-12-03T00:00:00Z",
        scenario_config=scenario,
        debt_result={"amortization_type": "annuity"},
    ).model_copy(
        update={"f5_notice": "F-5 HOLD active — non-reliance screening output."}
    )

    html = render_report_html(ctx)

    for forbidden in (
        "SINOHYDRO",
        "CEB standardized PPA",
        "IMF-reformed Sri Lankan",
        "A=8.199",
        "k=2.665",
        "Blue Whale",
        "DSCR-sculpted",
        "ERA5&rarr;Weibull&rarr;AEP",
        "ERA5->Weibull",
    ):
        assert (
            forbidden not in html
        ), f"unevidenced historical claim leaked into HTML: {forbidden!r}"

    assert "configured annuity / scheduled debt" in html
    assert "F-5 HOLD active" in html
    kpi_map = {row.key: row.value for row in ctx.kpi_rows}
    assert kpi_map["project_irr"] == pytest.approx(0.040481)
    assert kpi_map["min_dscr"] == pytest.approx(0.82849)


def test_historical_evidenced_scenario_retains_legitimate_claims() -> None:
    """An evidenced historical scenario keeps its legitimate ERA5/Weibull, EPC, CEB, and tax provenance."""
    scenario = _evidenced_historical_scenario()
    case = _case_result(scenario)
    ctx = build_report_context(
        case,
        generated_at="2026-12-03T00:00:00Z",
        scenario_config=scenario,
        debt_result={"amortization_type": "sculpted"},
    )
    html = render_report_html(ctx)

    assert "evidenced ERA5/Weibull wind-resource chain" in html
    assert "DSCR-sculpted debt" in html
    assert "A=8.199 / k=2.665" in html
    assert "SINOHYDRO fixed-price EPC quotation" in html
    assert "Class 3" in html
    assert "CEB standardized PPA deemed-energy curtailment clause" in html
    assert "IMF-reformed Sri Lankan Inland Revenue regime" in html


def test_manifest_mismatch_fails_closed_across_all_narrative_surfaces() -> None:
    """Contradictory manifest config_sha256 withholds methodology and risk/limitation claims."""
    scenario = _evidenced_historical_scenario()
    case = _case_result(scenario, manifest_sha="0" * 64)
    ctx = build_report_context(
        case,
        generated_at="2026-12-03T00:00:00Z",
        scenario_config=scenario,
        debt_result={"amortization_type": "sculpted"},
    )
    html = render_report_html(ctx)

    assert "Methodology summary withheld" in html
    assert "Resource methodology withheld" in html
    assert "Curtailment terms withheld" in html
    assert "EPC contract basis withheld" in html
    assert "Tax-regime provenance withheld" in html
    assert "Resource measurement basis withheld" in html
    narrative_text = " ".join(
        [
            ctx.methodology_summary,
            *(r.mitigation for r in ctx.risk_register),
            *(lim.detail for lim in ctx.model_limitations),
        ]
    )
    assert "SINOHYDRO" not in narrative_text
    assert "A=8.199" not in narrative_text
