"""Report wiring for the capital-risk (Monte-Carlo) block (#776, surfacing #657).

Pins that build_report_context surfaces a pre-computed CapitalRiskReport as a
CapitalRiskBlock and that the existing renderer renders the section (render-when-present),
and that a caller supplying none omits it (byte-identical to the pre-#776 report). The MC
runs out-of-band; this is pure presentation of its result.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict

import numpy as np
import pytest
from numpy.typing import NDArray

from analytics.capital_risk_layer_v14 import (
    CapitalRiskReport,
    _risk_config_from_scenario,
    build_capital_risk_report_from_trials,
)
from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import build_report_context

GENERATED_AT = "2026-07-03T12:00:00+00:00"
REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_CONFIG = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")

_KPIS: Dict[str, float | None] = {
    "project_irr": 0.0268,
    "equity_irr": -0.0486,
    "equity_npv": -65_460_000.0,
    "min_dscr": 1.30,
    "discount_rate_used": 0.0983,
    "balloon_pct": 0.10,
}


def _case() -> CaseResult:
    return CaseResult(
        status="success", scenario_variant="lendercase", kpis=_KPIS, run_manifest=None
    )


def _synthetic_trials(n: int = 60) -> dict[str, NDArray[np.float64]]:
    rng = np.random.default_rng(0)
    return {
        "equity_irr": rng.normal(-0.048, 0.01, n),
        "project_irr": rng.normal(0.027, 0.01, n),
        "equity_npv": rng.normal(-65e6, 5e6, n),
        "project_npv": rng.normal(-48e6, 5e6, n),
        "dscr_min": np.full(n, 1.30),
        "llcr": rng.normal(1.30, 0.002, n),
        "plcr": rng.normal(1.35, 0.002, n),
    }


def _capital_risk_report(tmp_path: Path) -> CapitalRiskReport:
    return build_capital_risk_report_from_trials(
        _synthetic_trials(60),
        tmp_path,
        risk_config=_risk_config_from_scenario(LENDER_CONFIG),
        scenario="lendercase",
    )


def test_capital_risk_block_renders_when_supplied(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    report = _capital_risk_report(tmp_path)
    ctx = build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)
    assert ctx.capital_risk is not None
    block = ctx.capital_risk
    assert block.scenario == "lendercase" and block.n_trials == 60
    # the breach probabilities + the four VaR/CVaR metric rows are projected
    assert block.dscr_breach_probability == pytest.approx(0.0)
    assert {m.metric for m in block.metrics} == {
        "equity_irr",
        "project_irr",
        "equity_npv",
        "project_npv",
    }
    assert block.dscr_floor > 0.0
    # per-metric units: IRR rows are ratios, NPV rows are dollars (no mixed-unit column)
    units = {m.metric: m.unit for m in block.metrics}
    assert units["equity_irr"] == "pct" and units["equity_npv"] == "usd"
    html = render_report_html(ctx)
    assert "Capital Risk — Monte-Carlo Distribution" in html
    assert "Covenant-breach probability" in html
    assert "Value at Risk" in html
    # the NPV chart is embedded as a self-contained data URI (no absolute path leak)
    assert 'src="data:image/png;base64,' in html
    assert str(tmp_path) not in html  # the server filesystem path is NOT leaked
    # the methodology string is the report's actual method, not a hardcoded claim
    assert block.method in html


def test_capital_risk_method_is_the_actual_mc_provenance(tmp_path: Path) -> None:
    # #776 Fable: the method must reflect the REAL MC source, not a hardcoded
    # "LHS + rank correlation". A synthetic (non-canonical) report carries the generic
    # default and must NOT claim rank correlation it never applied.
    report = _capital_risk_report(tmp_path)
    assert report.method == "monte_carlo"
    ctx = build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)
    html = render_report_html(ctx)
    assert (
        "rank correlation" not in html
    )  # not claimed for a source without correlation


def test_canonical_mc_result_method_label_is_derived(tmp_path: Path) -> None:
    # from a canonical MonteCarloResult, the method is derived from its metadata
    # (sampler + correlation_enabled) — a faithful provenance, not a hardcoded string.
    pytest.importorskip("matplotlib")
    from analytics.capital_risk_layer_v14 import (
        build_capital_risk_report_from_mc_result,
    )
    from analytics.contracts_v14 import MonteCarloResult

    result = MonteCarloResult(
        trials={k: list(v) for k, v in _synthetic_trials(50).items()},
        metadata={"sampler": "lhs", "correlation_enabled": True},
    )
    rep = build_capital_risk_report_from_mc_result(
        result, tmp_path, risk_config=_risk_config_from_scenario(LENDER_CONFIG)
    )
    assert rep.method == "lhs sampling, rank correlation"


def test_capital_risk_preserves_distinct_engine_and_report_populations(
    tmp_path: Path,
) -> None:
    from analytics.capital_risk_layer_v14 import (
        build_capital_risk_report_from_mc_result,
    )
    from analytics.contracts_v14 import MonteCarloResult
    from app.api.surface import _project_capital_risk

    trials: dict[str, list[float | None]] = {
        k: [float(x) for x in v] for k, v in _synthetic_trials(60).items()
    }
    trials["equity_irr"][:20] = [None] * 20
    trials["equity_irr"][20:] = [1.0, 2.0, 2.0, 2.0] + [9.0] * 36
    cfg = _risk_config_from_scenario(LENDER_CONFIG).model_copy(
        update={"confidence_level": 0.95}
    )
    result = MonteCarloResult(
        iterations=60,
        trials=trials,
        metadata={
            "toy_fallback_count": 0,
            "trial_population": {
                "requested_count": 59,
                "effective_count": 60,
                "toy_count": 0,
            },
            "var_cvar_coverage": {
                "metrics": {"equity_irr": {"finite_count": 40, "tail_count": 4}}
            },
            "fixed_debt_stress": {
                "status": "unavailable",
                "reason": "incomplete coverage",
                "breach_probability": 0.0,
            },
        },
    )
    report = build_capital_risk_report_from_mc_result(result, tmp_path, risk_config=cfg)
    ctx = build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)
    block = ctx.capital_risk
    assert block is not None
    row = next(r for r in block.metrics if r.metric == "equity_irr")
    assert row.var == 2.0 and row.cvar == 1.5
    assert row.var_population_count == 40 and row.cvar_tail_count == 2
    assert row.cvar_tail_rule == "sorted_lowest_n"
    assert (
        block.engine_population_disclosure["var_cvar_coverage"]["metrics"][
            "equity_irr"
        ]["tail_count"]
        == 4
    )
    assert (
        block.engine_population_disclosure["fixed_debt_stress"]["breach_probability"]
        is None
    )
    surface = _project_capital_risk(block)
    assert surface is not None
    assert surface.metrics[0].var_population_count == 40
    assert surface.metrics[0].cvar_tail_count == 2
    assert surface.metrics[0].cvar_tail_rule == "sorted_lowest_n"
    assert surface.engine_population_disclosure == block.engine_population_disclosure
    html = render_report_html(ctx)
    assert "Requested trials: 59" in html and "effective trials: 60" in html
    assert "CVaR tail n=2" in html and "Fixed-debt stress unavailable:" in html
    assert "denominators are not interchangeable" in html


def test_capital_risk_from_mc_result_negative_controls(tmp_path: Path) -> None:
    """Negative controls for effective_count, toy_count, and missing canonical keys."""
    from analytics.capital_risk_layer_v14 import (
        build_capital_risk_report_from_mc_result,
    )
    from analytics.contracts_v14 import MonteCarloResult

    cfg = _risk_config_from_scenario(LENDER_CONFIG)
    trials = {k: v.tolist() for k, v in _synthetic_trials(60).items()}

    bad_count = MonteCarloResult(
        trials=trials,
        metadata={
            "toy_fallback_count": 0,
            "trial_population": {
                "requested_count": 60,
                "effective_count": 59,
                "toy_count": 0,
            },
        },
    )
    with pytest.raises(ValueError, match="population disagrees"):
        build_capital_risk_report_from_mc_result(bad_count, tmp_path, risk_config=cfg)

    bad_toy = MonteCarloResult(
        trials=trials,
        metadata={
            "toy_fallback_count": 0,
            "trial_population": {
                "requested_count": 60,
                "effective_count": 60,
                "toy_count": False,
            },
        },
    )
    with pytest.raises(ValueError, match="toy count disagrees"):
        build_capital_risk_report_from_mc_result(bad_toy, tmp_path, risk_config=cfg)

    missing_key_trials = {k: v for k, v in trials.items() if k != "equity_npv"}
    missing_npv = MonteCarloResult(
        trials=missing_key_trials,
        metadata={
            "toy_fallback_count": 0,
            "trial_population": {
                "requested_count": 60,
                "effective_count": 60,
                "toy_count": 0,
            },
        },
    )
    with pytest.raises(
        KeyError, match="capital-risk report needs the canonical per-trial keys"
    ):
        build_capital_risk_report_from_mc_result(missing_npv, tmp_path, risk_config=cfg)


def test_report_html_partial_trial_population_renders_unknown_not_none(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    report = replace(
        _capital_risk_report(tmp_path),
        engine_population_disclosure={
            "trial_population": {"requested_count": 59},
            "fixed_debt_stress": None,
        },
    )
    ctx = build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)
    html = render_report_html(ctx)
    assert "Requested trials: 59;" in html
    assert "effective trials: unknown;" in html
    assert "toy trials: unknown." in html
    assert "effective trials: None" not in html
    assert "Fixed-debt stress unavailable:" not in html

    null_reason = replace(
        _capital_risk_report(tmp_path),
        engine_population_disclosure={
            "fixed_debt_stress": {"status": "unavailable", "reason": None}
        },
    )
    html_reason = render_report_html(
        build_report_context(
            _case(), generated_at=GENERATED_AT, capital_risk=null_reason
        )
    )
    assert "Fixed-debt stress unavailable:</strong> reason not supplied." in html_reason
    assert "Fixed-debt stress unavailable:</strong> None." not in html_reason


def test_capital_risk_refuses_misaligned_arrays(tmp_path: Path) -> None:
    trials = _synthetic_trials(60)
    trials["llcr"] = trials["llcr"][:-1]
    with pytest.raises(ValueError, match="aligned trial arrays"):
        build_capital_risk_report_from_trials(
            trials,
            tmp_path,
            risk_config=_risk_config_from_scenario(LENDER_CONFIG),
            scenario="synthetic",
        )


def test_capital_risk_block_omitted_when_absent() -> None:
    ctx = build_report_context(_case(), generated_at=GENERATED_AT)
    assert ctx.capital_risk is None
    assert "Capital Risk — Monte-Carlo Distribution" not in render_report_html(ctx)


def test_capital_risk_projection_is_read_only(tmp_path: Path) -> None:
    # the block reflects the report's own numbers (no recomputation): breach probs and the
    # target hurdle come straight from the tail_report / covenant thresholds.
    pytest.importorskip("matplotlib")
    report = _capital_risk_report(tmp_path)
    ctx = build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)
    assert ctx.capital_risk is not None
    cb = report.tail_report.covenant_breaches
    assert ctx.capital_risk.llcr_breach_probability == cb.llcr_breach_probability
    assert (
        ctx.capital_risk.probability_below_hurdle
        == report.tail_report.probability_below_hurdle
    )
    # only the basename is carried (no absolute-path leak); the img is a data URI
    assert (
        ctx.capital_risk.npv_distribution_filename == report.npv_distribution_png.name
    )
    assert ctx.capital_risk.npv_distribution_img is not None
    assert ctx.capital_risk.npv_distribution_img.startswith("data:image/png;base64,")


def test_native_cohort_identity_round_trip(tmp_path: Path) -> None:
    from analytics.capital_risk_layer_v14 import (
        build_capital_risk_report_from_mc_result,
    )
    from analytics.contracts_v14 import MonteCarloResult
    from analytics.mc.report_population import cohort_content_id
    from app.api.surface import _project_capital_risk
    from app.reports.renderer import render_report_pdf

    result = MonteCarloResult(
        iterations=60, trials={k: v.tolist() for k, v in _synthetic_trials().items()}
    )
    report = build_capital_risk_report_from_mc_result(
        result, tmp_path, risk_config=_risk_config_from_scenario(LENDER_CONFIG)
    )
    expected = cohort_content_id(result)
    assert report.cohort_content_id == expected
    ctx = build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)
    assert ctx.capital_risk is not None
    assert ctx.capital_risk.cohort_content_id == expected
    surface = _project_capital_risk(ctx.capital_risk)
    assert surface is not None
    assert surface.model_dump(mode="json")["cohort_content_id"] == expected
    html = render_report_html(ctx)
    assert expected in html
    assert "MC cohort content identity:" in html
    pytest.importorskip("weasyprint")
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=render_report_pdf(ctx), filetype="pdf") as doc:
        text = " ".join(page.get_text() for page in doc)
    assert "MC cohort content identity:" in " ".join(text.split())
    assert expected in "".join(text.split())


def test_direct_report_explicitly_unbound(tmp_path: Path) -> None:
    from app.api.surface import _project_capital_risk

    ctx = build_report_context(
        _case(), generated_at=GENERATED_AT, capital_risk=_capital_risk_report(tmp_path)
    )
    assert ctx.capital_risk is not None
    surface = _project_capital_risk(ctx.capital_risk)
    assert surface is not None
    assert surface.model_dump(mode="json")["cohort_content_id"] is None
    assert "unavailable (unbound trial report)" in render_report_html(ctx)


def test_invalid_projected_cohort_identity_refused(tmp_path: Path) -> None:
    from dataclasses import replace

    from pydantic import ValidationError

    report = replace(_capital_risk_report(tmp_path), cohort_content_id="not-a-cohort")
    with pytest.raises(ValidationError, match="cohort_content_id"):
        build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)


@pytest.mark.parametrize("bound", [True, False])
def test_native_dbpl_cohort_identity_print_round_trip(
    tmp_path: Path, bound: bool
) -> None:
    from analytics.capital_risk_layer_v14 import (
        build_capital_risk_report_from_mc_result,
    )
    from analytics.contracts_v14 import MonteCarloResult
    from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
    from analytics.mc.report_population import cohort_content_id
    from app.reports.dbpl import DbplDependencyError, render_dbpl_pdf
    from app.reports.lender_report_emit import DbplFurniture, to_dbpl_print_html

    expected = "unavailable (unbound trial report)"
    caveat = "Normalized trial observations only; not source authentication or file provenance."
    if bound:
        mc = MonteCarloResult(
            iterations=60,
            trials={k: v.tolist() for k, v in _synthetic_trials().items()},
        )
        report = build_capital_risk_report_from_mc_result(
            mc, tmp_path, risk_config=_risk_config_from_scenario(LENDER_CONFIG)
        )
        expected = cohort_content_id(mc)
    else:
        report = _capital_risk_report(tmp_path)
    ctx = build_report_context(_case(), generated_at=GENERATED_AT, capital_risk=report)
    furniture = DbplFurniture(
        document_id="DBAY-COHORT-TEST",
        version="v1",
        issue_date="2026-12-07",
        status="Draft",
        banner="Synthetic test",
        title="Lender report",
        caveat=EXECUTIVE_WORKBOOK_F5_CAVEAT,
        control=(("Document ID", "DBAY-COHORT-TEST"),),
        revisions=({"rev": "P01", "date": "2026-12-07", "status": "Draft"},),
    )
    printed = to_dbpl_print_html(render_report_html(ctx), furniture)
    assert expected in printed
    assert (caveat in printed) is bound
    try:
        pdf = render_dbpl_pdf(printed).pdf
    except DbplDependencyError as exc:
        pytest.skip(f"DBPL report extra unavailable: {exc}")
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        text = " ".join(page.get_text() for page in doc)
    assert "MC cohort content identity:" in " ".join(text.split())
    assert "".join(expected.split()) in "".join(text.split())
    assert ("".join(caveat.split()) in "".join(text.split())) is bound
