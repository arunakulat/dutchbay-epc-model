"""Non-vacuous coverage comparison and exact JUnit population controls."""

from __future__ import annotations

import configparser
import copy
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from coverage import CoverageData

from scripts.ci.whale_coverage_qualification import (
    compare,
    read_coverage,
    validate_outcomes,
)
from tests.lint._test_suite_workflow import load_test_suite_workflow_mapping

A = "tests/test_x.py::test_a"
B = "tests/test_x.py::test_b"
PDF_FONT_SCRIPT = "scripts/ci/install_pdf_font_library.sh"
RETIRED_EXPERIMENTAL_WHALE_WORKFLOWS = (
    "whale-regression-preview.yml",
    "whale-experimental-cohort.yml",
    "whale-coverage-comparison.yml",
    "whale-f5-performance.yml",
)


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


def _load_coveragerc_sources(root: Path) -> set[str]:
    """Load the canonical `[run] source` package denominator from `.coveragerc`."""
    parser = configparser.ConfigParser()
    parser.read(root / ".coveragerc", encoding="utf-8")
    raw = parser.get("run", "source")
    sources = {token.strip() for token in re.split(r"[,\s]+", raw) if token.strip()}
    assert sources, ".coveragerc [run] source must not be empty"
    return sources


def _extract_cov_packages(script: str) -> list[str]:
    """Extract ordered `--cov=<package>` arguments from non-comment shell lines."""
    executable = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )
    return re.findall(r"--cov=([A-Za-z0-9_]+)", executable)


def _load_test_suite_bundle(
    root: Path,
) -> tuple[set[str], dict[str, Any], dict[str, Any]]:
    """Load `.coveragerc` sources, `test-suite.yml`, and `whale-policy-qualification.yml`."""
    coveragerc_sources = _load_coveragerc_sources(root)
    workflows_dir = root / ".github" / "workflows"
    for retired in RETIRED_EXPERIMENTAL_WHALE_WORKFLOWS:
        assert not (
            workflows_dir / retired
        ).exists(), f"retired experimental workflow {retired} must remain absent"
    test_suite = load_test_suite_workflow_mapping()
    policy_workflow: dict[str, Any] = yaml.safe_load(
        (workflows_dir / "whale-policy-qualification.yml").read_text(encoding="utf-8")
    )
    return coveragerc_sources, test_suite, policy_workflow


def validate_test_suite_coverage_and_policy_parity(
    coveragerc_sources: set[str],
    test_suite: dict[str, Any],
    policy_workflow: dict[str, Any],
) -> None:
    """Validate `test-suite.yml` denominator/font parity and `whale-policy-qualification.yml`."""
    assert (
        "hydro_resource" in coveragerc_sources
    ), "hydro_resource missing from .coveragerc denominator"
    suite_test_steps = test_suite["jobs"]["test"]["steps"]
    suite_shard_runs = [
        step.get("run", "")
        for step in suite_test_steps
        if str(step.get("name", "")).startswith("Run test shard")
    ]
    assert (
        len(suite_shard_runs) == 1
    ), "expected unique Run test shard step in test-suite.yml"
    suite_cov = _extract_cov_packages(suite_shard_runs[0])
    assert len(suite_cov) == len(
        set(suite_cov)
    ), "duplicate --cov flag in test-suite.yml"
    assert (
        set(suite_cov) == coveragerc_sources
    ), f"test-suite.yml --cov set {set(suite_cov)} != .coveragerc {coveragerc_sources}"

    for suite_job in ("test", "report-qualification"):
        runs = [s.get("run", "") for s in test_suite["jobs"][suite_job]["steps"]]
        installs = [i for i, run in enumerate(runs) if PDF_FONT_SCRIPT in run]
        pytests = [i for i, run in enumerate(runs) if "python -m pytest" in run]
        assert (
            installs and pytests and installs[0] < pytests[0]
        ), f"test-suite.yml ({suite_job}) missing pre-pytest {PDF_FONT_SCRIPT}"

    policy_job = policy_workflow["jobs"]["policy"]
    assert "not merge authority" in str(policy_job.get("name", ""))
    assert not policy_job.get("continue-on-error", False)


def test_test_suite_and_policy_workflow_match_coveragerc_denominator_and_font_guards() -> (
    None
):
    """Verify `test-suite.yml` and `whale-policy-qualification.yml` stay synchronized (#2041)."""
    root = Path(__file__).resolve().parents[2]
    coveragerc_sources, test_suite, policy_workflow = _load_test_suite_bundle(root)
    validate_test_suite_coverage_and_policy_parity(
        coveragerc_sources, test_suite, policy_workflow
    )


def _drop_hydro_from_test_suite(suite: dict[str, Any]) -> None:
    for step in suite["jobs"]["test"]["steps"]:
        if str(step.get("name", "")).startswith("Run test shard"):
            step["run"] = step["run"].replace(" --cov=hydro_resource", "")


def _remove_suite_pdf_font_step(suite: dict[str, Any]) -> None:
    suite["jobs"]["test"]["steps"] = [
        s
        for s in suite["jobs"]["test"]["steps"]
        if PDF_FONT_SCRIPT not in s.get("run", "")
    ]


def _move_suite_pdf_font_step_after_pytest(suite: dict[str, Any]) -> None:
    steps = suite["jobs"]["report-qualification"]["steps"]
    font_steps = [s for s in steps if PDF_FONT_SCRIPT in s.get("run", "")]
    other_steps = [s for s in steps if PDF_FONT_SCRIPT not in s.get("run", "")]
    suite["jobs"]["report-qualification"]["steps"] = [*other_steps, *font_steps]


@pytest.mark.parametrize(
    ("mutate", "expected_match"),
    [
        (_drop_hydro_from_test_suite, r"test-suite\.yml --cov set"),
        (
            _remove_suite_pdf_font_step,
            r"missing pre-pytest scripts/ci/install_pdf_font_library\.sh",
        ),
        (
            _move_suite_pdf_font_step_after_pytest,
            r"missing pre-pytest scripts/ci/install_pdf_font_library\.sh",
        ),
    ],
)
def test_test_suite_parity_validator_rejects_drift_mutations(
    mutate: Callable[[dict[str, Any]], None],
    expected_match: str,
) -> None:
    """Negative-control oracle: drift in `test-suite.yml` denominator or font setup fails loudly."""
    root = Path(__file__).resolve().parents[2]
    coveragerc_sources, test_suite, policy_workflow = _load_test_suite_bundle(root)
    mutated = copy.deepcopy(test_suite)
    mutate(mutated)
    with pytest.raises(AssertionError, match=expected_match):
        validate_test_suite_coverage_and_policy_parity(
            coveragerc_sources, mutated, policy_workflow
        )


def test_ctrace_preserves_multi_test_context_attribution_for_read_coverage(
    tmp_path: Path,
) -> None:
    """Empirical oracle: `COVERAGE_CORE=ctrace` preserves shared-line dynamic contexts."""
    pkg = tmp_path / "hydro_resource"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "shared.py").write_text(
        "def compute(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_shared.py").write_text(
        "from hydro_resource.shared import compute\n\n"
        "def test_first() -> None:\n    assert compute(1) == 2\n\n"
        "def test_second() -> None:\n    assert compute(2) == 3\n",
        encoding="utf-8",
    )
    (tmp_path / ".coveragerc").write_text(
        "[run]\ncore = sysmon\nsource = hydro_resource\n",
        encoding="utf-8",
    )
    node_first = "tests/test_shared.py::test_first"
    node_second = "tests/test_shared.py::test_second"
    nodes = {node_first, node_second}

    def _run_with_core(core_name: str, select: str | None = None) -> tuple[Path, str]:
        suffix = f"{core_name}.{select or 'all'}"
        cov_path = tmp_path / f".coverage.{suffix}"
        env = {
            **os.environ,
            "PYTHONPATH": str(tmp_path),
            "COVERAGE_CORE": core_name,
            "COVERAGE_FILE": str(cov_path),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            "pytest_cov",
            "-q",
            "tests/test_shared.py",
            "--cov=hydro_resource",
            "--cov-context=test",
            "--cov-report=",
        ]
        if select is not None:
            cmd.extend(["-k", select])
        proc = subprocess.run(
            cmd,
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        return cov_path, proc.stdout + proc.stderr

    ctrace_cov, ctrace_out = _run_with_core("ctrace")
    assert "no-sysmon-context" not in ctrace_out
    lines_ctrace, by_node_ctrace, empty_ctrace = read_coverage(
        ctrace_cov, tmp_path, nodes
    )
    assert empty_ctrace == 2  # module-import lines (__init__.py:0, shared.py:1)
    assert lines_ctrace["hydro_resource/shared.py"] == {1, 2}
    assert by_node_ctrace[node_first] == {("hydro_resource/shared.py", 2)}
    assert by_node_ctrace[node_second] == {("hydro_resource/shared.py", 2)}

    # When test_first is deferred in core (core runs only test_second), ctrace proves
    # zero unique line loss because test_second also received line-2 attribution.
    core_second, _ = _run_with_core("ctrace", select="test_second")
    comparison_ctrace = compare(
        tmp_path,
        ctrace_cov,
        core_second,
        {node_first: "passed", node_second: "passed"},
        {node_second: "passed"},
    )
    assert comparison_ctrace["equal_executed_line_union"] is True
    assert comparison_ctrace["deferred_nodes_with_unique_attributed_lines"] == {}

    # Contrast: under sysmon, coverage.py emits no-sysmon-context and drops test_second's
    # attribution on line 2, falsely attributing line 2 uniquely to test_first.
    sysmon_cov, sysmon_out = _run_with_core("sysmon")
    assert "no-sysmon-context" in sysmon_out
    _, by_node_sysmon, _ = read_coverage(sysmon_cov, tmp_path, nodes)
    assert by_node_sysmon.get(node_second, set()) == set()
    comparison_sysmon = compare(
        tmp_path,
        sysmon_cov,
        core_second,
        {node_first: "passed", node_second: "passed"},
        {node_second: "passed"},
    )
    assert comparison_sysmon["deferred_nodes_with_unique_attributed_lines"] == {
        node_first: 1
    }
