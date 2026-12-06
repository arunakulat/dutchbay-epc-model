from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from analytics.capital_risk_layer_v14 import (
    CapitalRiskReport,
    _risk_config_from_scenario,
    build_capital_risk_report_from_mc_result,
)
from analytics.contracts_v14 import MonteCarloResult
from analytics.core.risk_metrics import RiskConfig
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.mc.engine import _stable_config_hash
from analytics.mc.report_population import cohort_content_id
from analytics.run_manifest import build_run_manifest, config_sha256
from analytics.scenario_loader import load_scenario_config
from scripts.emit_validated_mc_workbook import (
    emit_validated_mc_workbook,
    validate_copied_statistics,
)

SCENARIO = Path("scenarios/dutchbay_lendercase_2025Q4.yaml")


@pytest.fixture
def sample(tmp_path: Path) -> tuple[MonteCarloResult, CapitalRiskReport, RiskConfig]:
    risk = RiskConfig(
        confidence_level=0.95,
        target_return=0.14,
        min_dscr=1.3,
        min_llcr=1.3,
        min_plcr=1.3,
    )
    mc = MonteCarloResult(
        iterations=40,
        trials={
            "project_irr": [None] * 10 + [0.08 + i / 1000 for i in range(30)],
            "equity_irr": [0.12 + i / 1000 for i in range(40)],
            "project_npv": [100.0 + i for i in range(40)],
            "equity_npv": [40.0 + i for i in range(40)],
            "dscr_min": cast(list[float | None], [1.1] * 10 + [1.5] * 30),
            "llcr": cast(list[float | None], [1.2] * 10 + [1.8] * 30),
            "plcr": cast(list[float | None], [1.25] * 5 + [1.9] * 35),
        },
    )
    report = build_capital_risk_report_from_mc_result(mc, tmp_path, risk_config=risk)
    return mc, report, risk


def test_canonical_manual_oracles(
    sample: tuple[MonteCarloResult, CapitalRiskReport, RiskConfig],
) -> None:
    mc, r, cfg = sample
    canonical, digest = validate_copied_statistics(
        mc, r, cfg, expected_cohort=cohort_content_id(mc)
    )
    b = canonical.tail_report.covenant_breaches
    assert b.dscr_breach_probability == 0.25
    assert b.llcr_breach_probability == 0.25
    assert b.plcr_breach_probability == 0.125
    assert canonical.irr_coverage["project_irr"]["defined_count"] == 30
    assert canonical.tail_report.project_irr.var_cvar.population_count == 30
    assert len(digest) == 64


@pytest.mark.parametrize(
    "field",
    [
        "llcr",
        "plcr",
        "dscr",
        "coverage",
        "bool_count",
        "var",
        "cvar",
        "mean",
        "percentile",
        "hurdle",
        "floor",
        "cohort",
        "nan",
    ],
)
def test_rejects_derived_stat_mutations(
    sample: tuple[MonteCarloResult, CapitalRiskReport, RiskConfig], field: str
) -> None:
    mc, r, cfg = sample
    t = r.tail_report
    b = t.covenant_breaches
    if field in {"llcr", "plcr", "dscr"}:
        r = replace(
            r,
            tail_report=t.model_copy(
                update={
                    "covenant_breaches": b.model_copy(
                        update={field + "_breach_probability": 0.0}
                    )
                }
            ),
        )
    elif field in {"coverage", "bool_count"}:
        coverage = copy.deepcopy(r.irr_coverage)
        coverage["project_irr"]["defined_count"] = 40 if field == "coverage" else True
        r = replace(r, irr_coverage=coverage)
    elif field in {"var", "cvar", "mean", "percentile", "nan"}:
        m = t.project_irr
        if field in {"var", "cvar"}:
            m = m.model_copy(
                update={"var_cvar": m.var_cvar.model_copy(update={field: 99.0})}
            )
        elif field == "percentile":
            m = m.model_copy(
                update={"percentiles": m.percentiles.model_copy(update={"p10": 99.0})}
            )
        else:
            m = m.model_copy(update={"mean": float("nan") if field == "nan" else 99.0})
        r = replace(r, tail_report=t.model_copy(update={"project_irr": m}))
    elif field == "hurdle":
        r = replace(r, tail_report=t.model_copy(update={"target_equity_irr": 0.99}))
    elif field == "floor":
        r = replace(
            r,
            tail_report=t.model_copy(
                update={
                    "covenant_breaches": b.model_copy(
                        update={"thresholds": {**b.thresholds, "min_llcr": 1.1}}
                    )
                }
            ),
        )
    elif field == "cohort":
        r = replace(
            r, cohort_content_id="dutchbay.mc.cohort-content.v1:sha256:" + "0" * 64
        )
    with pytest.raises(ValueError):
        validate_copied_statistics(mc, r, cfg, expected_cohort=cohort_content_id(mc))


def test_baseline_dependency_fails_closed(
    sample: tuple[MonteCarloResult, CapitalRiskReport, RiskConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import emit_validated_mc_workbook as module

    mc, _, _ = sample
    sc = load_scenario_config(str(SCENARIO))
    mc.metadata.update(
        {
            "config_hash": _stable_config_hash(
                {
                    **sc,
                    "monte_carlo": {**sc["monte_carlo"], "allow_toy_fallback": False},
                }
            ),
            "allow_toy_fallback": False,
            "seed": 42,
            "n_trials_requested": 40,
            "n_trials_effective": 40,
        }
    )
    manifest = build_run_manifest(
        evaluated_scenario_config(sc), validation_mode="strict"
    ).as_dict()
    report = build_capital_risk_report_from_mc_result(
        mc, tmp_path, risk_config=_risk_config_from_scenario(str(SCENARIO))
    )

    def old_writer(result: Any, output_path: Path) -> Path:
        pytest.fail("unqualified baseline writer invoked")

    monkeypatch.setattr(module, "emit_executive_workbook_from_pipeline", old_writer)
    out = tmp_path.resolve() / "out.xlsx"
    side = tmp_path.resolve() / "out.json"
    with pytest.raises(ValueError, match="dependency #2129"):
        emit_validated_mc_workbook(
            {"run_manifest": manifest},
            SCENARIO,
            out,
            side,
            mc_result=mc,
            capital_risk=report,
            expected_run_identity=manifest,
            expected_cohort=cohort_content_id(mc),
            expected_mc_metadata_sha256=config_sha256(mc.metadata),
        )
    assert not out.exists() and not side.exists()


@pytest.fixture(params=["explicit_false", "omitted"])
def native_producer_inputs(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, dict[str, Any], MonteCarloResult, CapitalRiskReport, RiskConfig]:
    """Exercise the real lender config normalization with synthetic trials only."""
    from app.reports import capital_risk_emit

    scenario = tmp_path / "scenario.yaml"
    raw = SCENARIO.read_text()
    if request.param == "omitted":
        assert raw.count("  allow_toy_fallback: false\n") == 1
        raw = raw.replace("  allow_toy_fallback: false\n", "", 1)
    scenario.write_text(raw)
    sc = load_scenario_config(str(scenario))
    n = 1000
    mc = MonteCarloResult(
        iterations=n,
        trials={
            "project_irr": [None] * 250 + [0.08 + i / 100000 for i in range(750)],
            "equity_irr": [0.12 + i / 100000 for i in range(n)],
            "project_npv": [100.0 + i for i in range(n)],
            "equity_npv": [40.0 + i for i in range(n)],
            "dscr_min": cast(list[float | None], [1.1] * 250 + [1.5] * 750),
            "llcr": cast(list[float | None], [1.2] * 250 + [1.8] * 750),
            "plcr": cast(list[float | None], [1.25] * 125 + [1.9] * 875),
        },
    )

    def synthetic_engine(
        *, base_config: dict[str, Any], n_trials: int, seed: int
    ) -> MonteCarloResult:
        assert n_trials == n and seed == 42
        assert base_config["monte_carlo"]["allow_toy_fallback"] is False
        mc.metadata.update(
            {
                "config_hash": _stable_config_hash(base_config),
                "allow_toy_fallback": False,
                "seed": seed,
                "n_trials_requested": n_trials,
                "n_trials_effective": mc.iterations,
            }
        )
        return mc

    monkeypatch.setattr(capital_risk_emit, "run_monte_carlo_analysis", synthetic_engine)
    actual = capital_risk_emit.run_lender_grade_monte_carlo(
        scenario, n_trials=n, seed=42
    )
    assert actual is mc
    manifest = build_run_manifest(
        evaluated_scenario_config(sc), validation_mode="strict"
    ).as_dict()
    risk = _risk_config_from_scenario(str(scenario))
    report = build_capital_risk_report_from_mc_result(mc, tmp_path, risk_config=risk)
    return scenario, manifest, mc, report, risk


def test_real_native_workbook_and_receipt(
    native_producer_inputs: tuple[
        Path, dict[str, Any], MonteCarloResult, CapitalRiskReport, RiskConfig
    ],
    tmp_path: Path,
) -> None:
    from openpyxl import load_workbook

    from analytics.executive_workbook import (
        EXECUTIVE_WORKBOOK_F5_CAVEAT,
        read_workbook_run_manifest,
    )

    scenario, manifest, mc, report, risk = native_producer_inputs
    out, side = tmp_path.resolve() / "native.xlsx", tmp_path.resolve() / "native.json"
    record = emit_validated_mc_workbook(
        {"run_manifest": manifest},
        scenario,
        out,
        side,
        mc_result=mc,
        capital_risk=report,
        expected_run_identity=manifest,
        expected_cohort=cohort_content_id(mc),
        expected_mc_metadata_sha256=config_sha256(mc.metadata),
    )
    assert record.workbook_path == out and record.receipt_path == side
    assert record.workbook_sha256 == hashlib.sha256(out.read_bytes()).hexdigest()
    assert record.receipt_sha256 == hashlib.sha256(side.read_bytes()).hexdigest()
    payload = json.loads(side.read_bytes())
    assert payload["risk_config"] == risk.model_dump()
    assert payload["mc_engine_config_hash"] == mc.metadata["config_hash"]
    assert payload["cohort_content_id"] == cohort_content_id(mc)
    assert payload["effective_trials"] == 1000
    assert payload["artifact"] == {
        "path": out.name,
        "size": out.stat().st_size,
        "sha256": record.workbook_sha256,
    }
    assert payload["derived_statistics_sha256"] == record.derived_statistics_sha256
    assert read_workbook_run_manifest(out) is not None
    wb = load_workbook(out, read_only=True, data_only=False)
    try:
        assert wb["MC_Population"]["A1"].value == EXECUTIVE_WORKBOOK_F5_CAVEAT
        rows = {
            (row[0], row[1]): row[2]
            for row in wb["MC_Population"].iter_rows(min_row=5, values_only=True)
            if row[0]
            in {
                "Capital-risk report tail (defined-only)",
                "Capital-risk report IRR coverage",
            }
        }
        assert (
            rows["Capital-risk report IRR coverage", "project_irr.defined_count"] == 750
        )
        assert rows[
            "Capital-risk report tail (defined-only)",
            "covenant_breaches.dscr_breach_probability",
        ] == pytest.approx(0.25)
    finally:
        wb.close()


def test_native_workbook_refuses_untrusted_metadata(
    native_producer_inputs: tuple[
        Path, dict[str, Any], MonteCarloResult, CapitalRiskReport, RiskConfig
    ],
    tmp_path: Path,
) -> None:
    scenario, manifest, mc, report, _ = native_producer_inputs
    out, side = tmp_path.resolve() / "native.xlsx", tmp_path.resolve() / "native.json"
    trusted = config_sha256(mc.metadata)
    mc.metadata["seed"] = 43
    with pytest.raises(ValueError, match="MC metadata disagrees"):
        emit_validated_mc_workbook(
            {"run_manifest": manifest},
            scenario,
            out,
            side,
            mc_result=mc,
            capital_risk=report,
            expected_run_identity=manifest,
            expected_cohort=cohort_content_id(mc),
            expected_mc_metadata_sha256=trusted,
        )
    assert not out.exists() and not side.exists()


def test_native_workbook_publication_rolls_back_on_receipt_link_failure(
    native_producer_inputs: tuple[
        Path, dict[str, Any], MonteCarloResult, CapitalRiskReport, RiskConfig
    ],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, manifest, mc, report, _ = native_producer_inputs
    out, side = tmp_path.resolve() / "native.xlsx", tmp_path.resolve() / "native.json"
    link = os.link

    def fail_receipt(src: Path, dst: Path) -> None:
        if dst == side:
            raise OSError("synthetic receipt publication failure")
        link(src, dst)

    monkeypatch.setattr(os, "link", fail_receipt)
    with pytest.raises(OSError, match="synthetic receipt publication failure"):
        emit_validated_mc_workbook(
            {"run_manifest": manifest},
            scenario,
            out,
            side,
            mc_result=mc,
            capital_risk=report,
            expected_run_identity=manifest,
            expected_cohort=cohort_content_id(mc),
            expected_mc_metadata_sha256=config_sha256(mc.metadata),
        )
    assert not out.exists() and not side.exists()
