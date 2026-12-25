"""The module coverage map must agree with the import scan (#1751).

``docs/MODULE_COVERAGE_MAP.md`` says, for each module in the mapped packages, where its
results end up. ``scripts/module_coverage_map.py`` writes it from a LibCST import scan
and :func:`check_map` compares it with a fresh scan. A new module, a removed module or a
status the import graph no longer supports fails here; ``python
scripts/module_coverage_map.py`` regenerates the map and keeps the hand-written notes.

The negative controls build a small import graph, render its map, change one row and
check that :func:`check_map` names the change.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Dict, Set

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "module_coverage_map", ROOT / "scripts" / "module_coverage_map.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mcm = _load()


@pytest.fixture(scope="module")
def found() -> object:
    """Run the static LibCST import scan without ``coverage.py`` parser-frame tracing."""
    trace = sys.gettrace()
    if trace is not None:
        sys.settrace(None)
    try:
        return mcm.scan(ROOT, read_tests=False)
    finally:
        if trace is not None:
            sys.settrace(trace)


def test_the_committed_map_agrees_with_the_scan(found: object) -> None:
    text = mcm.MAP_PATH.read_text(encoding="utf-8")
    assert mcm.check_map(text, found) == []


def test_the_committed_map_catches_a_dropped_row(found: object) -> None:
    lines = mcm.MAP_PATH.read_text(encoding="utf-8").splitlines()
    dropped = next(line for line in lines if line.startswith("| `finance."))
    module = dropped.split("`")[1]
    text = "\n".join(line for line in lines if line != dropped)
    assert f"`{module}` is not in the map; regenerate it" in mcm.check_map(text, found)


def test_check_map_does_not_read_the_test_importers() -> None:
    """The fixture leaves them out, so a check that used them would pass without looking."""
    toy = _toy_scan()
    text = mcm.render_map(toy, {}).replace("| script | `finance.cli`", "| web | `x`", 1)
    without = replace(toy, test_importers={})
    assert mcm.check_map(text, without) == mcm.check_map(text, toy) != []


# --- Negative controls on a small graph ----------------------------------------------


def _toy_scan() -> object:
    files: Dict[str, str] = {
        "analytics.pipeline_v14_enhanced": "analytics/pipeline_v14_enhanced.py",
        "finance.engine": "finance/engine.py",
        "analytics.executive_workbook": "analytics/executive_workbook.py",
        "analytics.workbook_helper": "analytics/workbook_helper.py",
        "finance.orphan": "finance/orphan.py",
        "scripts.tool": "scripts/tool.py",
        "finance.tool_only": "finance/tool_only.py",
        "finance.cli": "finance/cli.py",
        "finance.cli_helper": "finance/cli_helper.py",
    }
    edges: Dict[str, Set[str]] = {name: set() for name in files}
    edges["analytics.pipeline_v14_enhanced"] = {"finance.engine"}
    edges["analytics.executive_workbook"] = {"analytics.workbook_helper"}
    edges["scripts.tool"] = {"finance.tool_only"}
    edges["finance.cli"] = {"finance.cli_helper"}
    return mcm.Scan(
        files=files,
        edges=edges,
        edges_outside_emitters=edges,
        dynamic={},
        test_importers={"finance.orphan": {"tests/test_orphan.py"}},
        run_as_script={"finance.cli"},
    )


def test_a_rendered_map_passes_its_own_check() -> None:
    toy = _toy_scan()
    text = mcm.render_map(toy, {})
    assert mcm.check_map(text, toy) == []
    statuses = {row.module: row.status for row in mcm.parse_map(text)}
    assert statuses == {
        "analytics.executive_workbook": "emitter",
        "analytics.pipeline_v14_enhanced": "pipeline",
        "analytics.workbook_helper": "emitter",
        "finance.engine": "pipeline",
        "finance.orphan": "unreached",
        "finance.tool_only": "script",
        # A module with a __main__ block is a script root, and so reaches what it imports.
        "finance.cli": "script",
        "finance.cli_helper": "script",
    }


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (
            "| `finance.engine` | pipeline |",
            "| `finance.engine` | script |",
            "`finance.engine` is mapped script, but the scan finds pipeline",
        ),
        (
            "| `finance.orphan` | unreached |",
            "| `finance.orphan` | pipeline |",
            "`finance.orphan` is mapped pipeline, but the scan finds unreached",
        ),
        (
            "| `finance.tool_only` | script |",
            "| `finance.tool_only` | unreached |",
            "`finance.tool_only` is mapped unreached, but the scan finds script",
        ),
        (
            "| `finance.engine` | pipeline | `analytics.pipeline_v14_enhanced` |",
            "| `finance.engine` | pipeline | `run_full_pipeline_v14` |",
            "`finance.engine` is not reached from `run_full_pipeline_v14`",
        ),
        (
            "| `finance.engine` | pipeline | `analytics.pipeline_v14_enhanced` |",
            "| `finance.engine` | pipeline | `scripts.tool` |",
            "`finance.engine` names 'scripts.tool', which is not a pipeline root",
        ),
        (
            "| `finance.orphan` | unreached |",
            "| `finance.orphan` | dormant |",
            "`finance.orphan` has unknown status 'dormant'",
        ),
    ],
    ids=[
        "weaker-status",
        "unreached-claimed-live",
        "live-claimed-unreached",
        "entry-root-does-not-reach",
        "entry-root-of-another-class",
        "unknown-status",
    ],
)
def test_a_contradicted_row_is_named(old: str, new: str, problem: str) -> None:
    toy = _toy_scan()
    text = mcm.render_map(toy, {})
    assert old in text
    assert problem in mcm.check_map(text.replace(old, new), toy)


def test_a_new_module_and_a_stale_row_are_named() -> None:
    toy = _toy_scan()
    text = mcm.render_map(toy, {})
    row = next(line for line in text.splitlines() if "`finance.orphan`" in line)
    text = text.replace(row, row.replace("finance.orphan", "finance.removed"))
    problems = mcm.check_map(text, toy)
    assert "`finance.orphan` is not in the map; regenerate it" in problems
    assert "`finance.removed` is in the map but is not a mapped module" in problems


def test_a_duplicate_row_is_named() -> None:
    toy = _toy_scan()
    text = mcm.render_map(toy, {})
    row = next(line for line in text.splitlines() if "`finance.engine`" in line)
    assert "`finance.engine` is listed twice" in mcm.check_map(
        text.replace(row, row + "\n" + row), toy
    )


def test_a_retired_declaration_is_kept_only_while_nothing_reaches_it() -> None:
    toy = _toy_scan()
    text = mcm.render_map(toy, {"finance.orphan": ("retired", "superseded")})
    assert "| `finance.orphan` | retired |" in text
    assert mcm.check_map(text, toy) == []
    live = mcm.render_map(toy, {"finance.engine": ("retired", "")})
    assert "| `finance.engine` | pipeline |" in live


def test_a_new_importer_changes_no_other_row() -> None:
    """The entry point a row names stays while it still reaches the module."""
    toy = _toy_scan()
    before = mcm.render_map(toy, {})
    kept = {row.module: mcm.entry_root(row.entry) for row in mcm.parse_map(before)}
    files = {**toy.files, "scripts.another": "scripts/another.py"}
    edges = {
        **toy.edges,
        "scripts.another": {"finance.tool_only", "finance.cli_helper"},
    }
    more = replace(toy, files=files, edges=edges, edges_outside_emitters=edges)
    assert "`scripts.another`" in mcm.render_map(more, {})
    assert mcm.render_map(more, {}, kept) == before
    # The kept entry goes as soon as it stops reaching the module.
    edges = {**edges, "scripts.tool": set()}
    gone = replace(more, edges=edges, edges_outside_emitters=edges)
    after = mcm.render_map(gone, {}, kept)
    assert "| `finance.tool_only` | script | `scripts.another` |" in after
    assert mcm.check_map(after, gone) == []


def test_a_root_of_another_class_is_not_kept() -> None:
    toy = _toy_scan()
    text = mcm.render_map(toy, {}, {"finance.engine": "scripts.tool"})
    assert text == mcm.render_map(toy, {})


def test_the_counts_are_printed_not_written() -> None:
    """A test file or a module more leaves every other line of the map as it was."""
    toy = _toy_scan()
    text = mcm.render_map(toy, {})
    assert "Counts:" not in text
    more = replace(toy, test_importers={"finance.orphan": {"tests/a.py", "tests/b.py"}})
    assert mcm.render_map(more, {}) == text
    assert mcm.summary_lines(more, mcm.map_statuses(more, {})) == [
        "Counts: pipeline 2, emitter 2, report 0, web 0, script 3, unreached 1, retired 0 "
        "(total 8).",
        "finance.orphan: unreached, 2 test files",
    ]


def test_an_import_table_is_read_as_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1615: string literals in a declared module-level table count as imports."""
    src = tmp_path / "guard.py"
    src.write_text(
        "import importlib\n"
        "TABLE: dict[str, tuple[str, ...]] = {'w': ('pkg.schema_a',), 'e': ('pkg.schema_b',)}\n"
        "OTHER = {'x': 'pkg.not_an_import'}\n"
        "def f(name):\n"
        "    TABLE = {'y': 'pkg.inner_ignored'}\n"
        "    return importlib.import_module(name)\n",
        encoding="utf-8",
    )
    plain = mcm._collect(src, "pkg.guard", False)
    assert [t for t, _ in plain.targets] == ["importlib"]
    assert plain.dynamic == 1

    monkeypatch.setitem(mcm.IMPORT_TABLES, "pkg.guard", ("TABLE",))
    tabled = mcm._collect(src, "pkg.guard", False)
    assert sorted(t for t, _ in tabled.targets) == [
        "importlib",
        "pkg.schema_a",
        "pkg.schema_b",
    ]


def test_schema_guard_reaches_the_interface_schemas(found: object) -> None:
    """Live validation imports the wind and ERA5 schemas through its import table."""
    edges = found.edges["analytics.schema_guard"]  # type: ignore[attr-defined]
    assert {
        "analytics.wind.wind_interface_schema",
        "analytics.wind.era5_interface_schema",
        "analytics.wind.crossval_interface_schema",
    } <= edges
