"""No outside route, service or export script may run a scenario unvalidated (#2680)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

import run_full_pipeline_v14 as cli
from analytics.casper.casper_v14 import evaluate_with_casper_tail_risk_and_payload
from analytics.evaluate_scenario import evaluate_with_overrides
from analytics.pipeline_analytics_v14 import run_v14_pipeline_with_analytics
from analytics.pipeline_v14_enhanced import PipelineValidationError, run_v14_pipeline
from analytics.scenario_analytics import ScenarioAnalytics
from app.reports.tech_comparison_emit import build_tech_comparison_for_scenarios
from scripts.export_to_excel import export_to_excel

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
#: Different projects, because the rule must hold for every scenario.
PROJECTS = ("dutchbay_lendercase_2025Q4.yaml", "blue_whale_wind_lot5b_2026.yaml")


def _weaker_modes(source: str) -> list[int]:
    """Lines that pass or default ``validation_mode`` to a constant but ``strict``."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        pairs: list[tuple[str | None, ast.expr | None]] = []
        if isinstance(node, ast.Call):
            pairs = [(kw.arg, kw.value) for kw in node.keywords]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            positional = [*node.args.posonlyargs, *node.args.args]
            defaults = node.args.defaults
            pairs = [
                (arg.arg, default)
                for arg, default in zip(
                    positional[len(positional) - len(defaults) :], defaults, strict=True
                )
            ]
            pairs += [
                (arg.arg, default)
                for arg, default in zip(
                    node.args.kwonlyargs, node.args.kw_defaults, strict=True
                )
            ]
        for name, value in pairs:
            if (
                name == "validation_mode"
                and isinstance(value, ast.Constant)
                and value.value != "strict"
            ):
                lines.append(value.lineno)
    return lines


@pytest.mark.parametrize("package", ["api", "app", "scripts"])
def test_no_module_asks_for_a_weaker_mode(package: str) -> None:
    found = {
        str(path.relative_to(REPO_ROOT)): lines
        for path in sorted((REPO_ROOT / package).rglob("*.py"))
        if (lines := _weaker_modes(path.read_text(encoding="utf-8")))
    }
    assert found == {}


def test_the_scan_finds_a_weaker_mode() -> None:
    assert _weaker_modes('run(cfg, validation_mode="off")') == [1]
    assert _weaker_modes('def run(cfg, validation_mode="off"): ...') == [1]
    assert _weaker_modes('def run(cfg, *, validation_mode="off"): ...') == [1]
    assert _weaker_modes('run(cfg, validation_mode="strict")') == []


@pytest.fixture(params=PROJECTS)
def broken(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    """A project without its currency depreciation, which only a weaker mode runs."""
    scenario = REPO_ROOT / "scenarios" / request.param
    config = yaml.safe_load(scenario.read_text(encoding="utf-8"))
    del config["fx"]["annual_depr"]
    path = tmp_path / "no_fx_depreciation.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def test_excel_export_refuses_an_invalid_scenario(broken: Path) -> None:
    output = broken.parent / "out.xlsx"
    with pytest.raises(PipelineValidationError, match="annual_depr"):
        export_to_excel(str(broken), str(output))
    assert not output.exists()


def test_uses_whose_output_cannot_say_so_have_no_weaker_mode(broken: Path) -> None:
    with pytest.raises(ValueError, match="validation_mode must be 'strict'"):
        evaluate_with_overrides(broken, validation_mode="off")
    with pytest.raises(PipelineValidationError, match="annual_depr"):
        evaluate_with_overrides(broken)
    with pytest.raises(PipelineValidationError, match="annual_depr"):
        build_tech_comparison_for_scenarios([("broken", str(broken))])


def _is_marked(result: dict[str, Any]) -> bool:
    return (
        result["validation_mode"] == "off"
        and result["run_manifest"]["validation_mode"] == "off"
    )


def test_every_remaining_weaker_use_is_marked_in_its_output(
    broken: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The uses that docs/ARCHITECTURE.md lists, each run on a scenario strict refuses."""
    assert _is_marked(run_v14_pipeline(str(broken), validation_mode="off"))
    assert _is_marked(
        run_v14_pipeline_with_analytics(str(broken), validation_mode="off")
    )
    casper, payload = evaluate_with_casper_tail_risk_and_payload(
        config_path=str(broken), validation_mode="off"
    )
    assert casper.scenario is not None and casper.scenario.validation_mode == "off"
    assert payload["scenario"]["validation_mode"] == "off"

    capsys.readouterr()
    cli.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(broken),
                "validation_mode": "off",
                "validation_modules": None,
                "export_dir": str(broken.parent / "run"),
                "write_artifacts": False,
                "emit_all": False,
                "wind_assessment_json": None,
                "wind_auto_orchestrate": False,
                "solar_assessment_json": None,
            }
        )
    )
    assert _is_marked(json.loads(capsys.readouterr().out))


def test_batch_run_marks_its_manifest_but_still_validates(tmp_path: Path) -> None:
    manifest = (
        ScenarioAnalytics(tmp_path, strict=False, global_default_discount_rate=0.10)
        ._run_single(LENDER)
        .run_manifest
    )
    assert manifest is not None and manifest["validation_mode"] == "off"
