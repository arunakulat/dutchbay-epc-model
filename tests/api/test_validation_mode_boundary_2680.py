"""No outside route, service or export script may run a scenario unvalidated (#2680)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from analytics.pipeline_v14_enhanced import PipelineValidationError
from scripts.export_to_excel import export_to_excel

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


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


def test_excel_export_refuses_an_invalid_scenario(tmp_path: Path) -> None:
    config = yaml.safe_load(LENDER.read_text(encoding="utf-8"))
    del config["fx"]["annual_depr"]
    scenario = tmp_path / "no_fx_depreciation.yaml"
    scenario.write_text(yaml.safe_dump(config), encoding="utf-8")
    output = tmp_path / "out.xlsx"
    with pytest.raises(PipelineValidationError, match="annual_depr"):
        export_to_excel(str(scenario), str(output))
    assert not output.exists()
