"""Non-vacuous coverage comparison and exact JUnit population controls."""

from __future__ import annotations

from pathlib import Path

import pytest
from coverage import CoverageData

from scripts.ci.whale_coverage_qualification import compare, validate_outcomes

A = "tests/test_x.py::test_a"
B = "tests/test_x.py::test_b"


def _coverage(path: Path, root: Path, rows: dict[str, list[int]]) -> Path:
    data = CoverageData(basename=str(path))
    for node, lines in rows.items():
        data.set_context(node + "|run")
        data.add_lines({str(root / "finance" / "module.py"): lines})
    data.write()
    return path


def test_equal_executed_line_union_does_not_claim_oracle_equivalence(
    tmp_path: Path,
) -> None:
    full = _coverage(tmp_path / "full", tmp_path, {A: [1, 2], B: [1]})
    core = _coverage(tmp_path / "core", tmp_path, {A: [1, 2]})
    result = compare(tmp_path, full, core, {A: "passed", B: "passed"}, {A: "passed"})
    assert result["equal_executed_line_union"]
    assert result["deferred_nodes"] == 1
    assert "no oracle" in result["claim_boundary"]


def test_unique_line_loss_is_not_hidden_by_aggregate_count(tmp_path: Path) -> None:
    full = _coverage(tmp_path / "full", tmp_path, {A: [1], B: [2]})
    core = _coverage(tmp_path / "core", tmp_path, {A: [1, 3]})
    result = compare(tmp_path, full, core, {A: "passed", B: "passed"}, {A: "passed"})
    assert result["full_executed_lines"] == result["core_executed_lines"] == 2
    assert not result["equal_executed_line_union"]
    assert result["lost_lines"] == {"finance/module.py": [2]}
    assert result["new_lines"] == {"finance/module.py": [3]}
    assert result["deferred_nodes_with_unique_attributed_lines"] == {B: 1}


@pytest.mark.parametrize(
    "body",
    [
        '<testcase classname="tests.test_x" name="test_a"/>',
        '<testcase classname="tests.test_x" name="test_a"/><testcase classname="tests.test_x" name="test_a"/>',
        '<testcase classname="tests.test_x" name="test_a"><failure/></testcase>',
        '<testcase classname="tests.test_x" name="wrong"/>',
    ],
)
def test_incomplete_duplicate_failed_or_unknown_outcomes_refused(
    tmp_path: Path, body: str
) -> None:
    p = tmp_path / "junit.xml"
    p.write_text(f"<testsuite>{body}</testsuite>", encoding="utf-8")
    with pytest.raises(ValueError):
        validate_outcomes([A, B], [p])


def test_exact_populations_with_collection_only_skip(tmp_path: Path) -> None:
    p = tmp_path / "junit.xml"
    p.write_text(
        '<testsuite><testcase classname="tests.test_x" name="test_a"/><testcase classname="tests.test_x" name="test_b"><skipped/></testcase><testcase classname="" name="optional"><skipped/></testcase></testsuite>',
        encoding="utf-8",
    )
    assert validate_outcomes([A, B], [p]) == {A: "passed", B: "skipped"}


def test_unbound_coverage_context_refused(tmp_path: Path) -> None:
    full = _coverage(tmp_path / "full", tmp_path, {A: [1], B: [2]})
    core = _coverage(tmp_path / "core", tmp_path, {B: [2]})
    with pytest.raises(ValueError, match="unbound coverage context"):
        compare(tmp_path, full, core, {A: "passed", B: "passed"}, {A: "passed"})


def test_comparison_workflow_runs_exact_head_full_and_core_without_merge_authority() -> (
    None
):
    import yaml

    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load(
        (root / ".github/workflows/whale-coverage-comparison.yml").read_text(
            encoding="utf-8"
        )
    )
    shards = workflow["jobs"]["compare-shards"]
    assert shards["strategy"]["matrix"] == {
        "profile": ["full", "core"],
        "shard": list(range(1, 9)),
    }
    assert shards["needs"] == "preflight"
    preflight = workflow["jobs"]["preflight"]
    assert "ci-whale-compare" in preflight["if"]
    command = next(
        s["run"]
        for s in preflight["steps"]
        if s.get("name") == "Verify CI integration before spending shard capacity"
    )
    assert "tests/lint/test_pip_audit_allowlist.py" in command
    assert "tests/lint/test_entrypoints_hydra_only.py" in command
    assert "tests/lint/test_whale_preview_collection.py" in command
    command = next(
        s["run"]
        for s in shards["steps"]
        if s.get("name") == "Measure test-context coverage"
    )
    assert "--cov-context=test" in command
    assert "selection=(-m 'not extended_regression and not web_publication')" in command
    assert "selection=()" in command
    assert "exit 1" in command
    compare_job = workflow["jobs"]["compare"]
    assert compare_job["needs"] == "compare-shards"
    assert "not merge authority" in compare_job["name"]
    verify = next(
        s["run"]
        for s in compare_job["steps"]
        if s.get("name") == "Reconcile all sixteen shards"
    )
    assert verify.count("coverage report --fail-under=95") == 2
    assert "scripts.ci.whale_coverage_qualification" in verify
    assert "--comparison-report whale-coverage-comparison.json" in verify
    for job in (preflight, shards, compare_job):
        assert any(
            s.get("name") == "Verify exact head"
            and s["run"] == 'test "$(git rev-parse HEAD)" = "$EXPECTED_SHA"'
            for s in job["steps"]
        )
    assert "continue-on-error" not in (
        root / ".github/workflows/whale-coverage-comparison.yml"
    ).read_text(encoding="utf-8")
