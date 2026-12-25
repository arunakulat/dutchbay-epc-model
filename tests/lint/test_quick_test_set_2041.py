"""The quick test set for draft pull requests (#2041): how it is picked, and what it leaves alone."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci.hosted_test_timing import node_key
from scripts.ci.quick_test_set import (
    LIST_PATH,
    SLOW_SECONDS,
    reached_lines,
    read_list,
    smallest_cover,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "quick-tests.yml"
pytest_plugins = ["pytester"]

_TWO_FILES = {
    "test_one": """
        import pytest

        @pytest.mark.parametrize("n", [1, 2])
        def test_listed(n): pass

        def test_not_listed(): pass
    """,
    "test_two": """
        def test_a(): pass

        def test_b(): pass
    """,
}


@pytest.fixture(autouse=True)
def _repository_on_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """The inner pytest is its own process in a temporary folder, so it needs the path."""
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))


def _run(pytester: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    return pytester.runpytest_subprocess(
        "-p",
        "scripts.ci.hosted_test_timing",
        "-p",
        "scripts.ci.quick_test_set",
        "-p",
        "no:cacheprovider",
        *arguments,
    )


def test_only_the_listed_tests_run_with_all_their_cases(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(**_TWO_FILES)
    listed = pytester.maketxtfile(
        listed="# note\n\ntest_one.py::test_listed\ntest_one.py::test_gone"
    )
    result = _run(pytester, "--quick-set", str(listed))
    result.assert_outcomes(passed=2, deselected=1)
    result.stdout.fnmatch_lines(["*2 cases; 1 of 2 listed tests no longer exist*"])


def test_every_test_in_a_changed_file_also_runs(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(**_TWO_FILES)
    listed = pytester.maketxtfile(listed="test_one.py::test_listed")
    changed = pytester.maketxtfile(changed="test_two.py\nhelpers/data.yaml")
    result = _run(
        pytester, "--quick-set", str(listed), "--quick-set-changed", str(changed)
    )
    result.assert_outcomes(passed=4, deselected=1)


def test_nothing_is_left_out_without_the_option(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(**_TWO_FILES)
    _run(pytester).assert_outcomes(passed=5)


def test_the_cover_reaches_every_line_and_drops_what_adds_none() -> None:
    reached = {"a": {1, 2, 3}, "b": {3, 4}, "c": {4}, "d": {1, 2}}
    assert smallest_cover(reached) == ["a", "b"]
    assert smallest_cover({}) == []


def test_a_slow_test_and_an_import_time_line_are_left_out(tmp_path: Path) -> None:
    from coverage import CoverageData

    source = str(tmp_path / "module.py")
    data = CoverageData(basename=str(tmp_path / ".coverage"))
    for context, lines in {
        "": [1],
        "tests/t.py::test_fast[x]|run": [1, 2],
        "tests/t.py::test_fast[y]|run": [3],
        "tests/t.py::test_slow[x]|run": [4],
    }.items():
        data.set_context(context)
        data.add_lines({source: lines})
    data.write()
    weights = {
        node_key("tests/t.py::test_slow[x]"): SLOW_SECONDS + 1,
        node_key("tests/t.py::test_fast[x]"): SLOW_SECONDS,
    }
    reached = reached_lines(tmp_path / ".coverage", weights)
    assert set(reached) == {"tests/t.py::test_fast"}
    assert len(reached["tests/t.py::test_fast"]) == 2


def test_the_committed_list_still_names_real_tests() -> None:
    """A renamed test costs nothing, but a list that has mostly gone stale must be refreshed."""
    listed = read_list(LIST_PATH)
    assert listed
    names: dict[str, set[str]] = {}
    for nodeid in listed:
        path = nodeid.split("::", 1)[0]
        if path not in names and (REPO_ROOT / path).is_file():
            tree = ast.parse((REPO_ROOT / path).read_text(encoding="utf-8"))
            names[path] = {
                node.name
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    gone = [
        nodeid
        for nodeid in listed
        if nodeid.rsplit("::", 1)[1] not in names.get(nodeid.split("::", 1)[0], set())
    ]
    assert len(gone) <= len(listed) * 0.1, (
        f"{len(gone)} of {len(listed)} quick tests no longer exist; "
        "refresh the list as scripts/ci/quick_test_set.py describes"
    )


def _workflow() -> dict[str, Any]:
    # YAML reads the key ``on`` as true.
    loaded: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return loaded


def test_the_check_runs_on_drafts_only_and_cannot_pass_for_a_required_one() -> None:
    """REVIEW-01: only a completed full suite may report the required ``Test Summary``."""
    workflow = _workflow()
    job = workflow["jobs"]["quick"]
    assert job["if"] == "github.event.pull_request.draft"
    assert "Test Summary" not in job["name"]
    assert "Coverage Gate" not in job["name"]
    assert workflow["permissions"] == {"contents": "read"}


def test_the_parts_cover_the_whole_set() -> None:
    job = _workflow()["jobs"]["quick"]
    parts = job["strategy"]["matrix"]["part"]
    command = next(
        s["run"] for s in job["steps"] if s.get("name") == "Run the quick tests"
    )
    assert parts == list(range(1, len(parts) + 1))
    assert f"--splits {len(parts)} " in command
    assert "--group ${{ matrix.part }}" in command
