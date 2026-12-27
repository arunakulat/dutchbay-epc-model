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

A = "tests/test_x.py::test_a"
B = "tests/test_x.py::test_b"
PDF_FONT_SCRIPT = "scripts/ci/install_pdf_font_library.sh"
WHALE_WORKFLOW_NAMES = (
    "whale-regression-preview.yml",
    "whale-experimental-cohort.yml",
    "whale-coverage-comparison.yml",
    "whale-f5-performance.yml",
)
WHALE_PDF_PYTEST_JOBS: tuple[tuple[str, str], ...] = (
    ("whale-regression-preview.yml", "preview-core"),
    ("whale-regression-preview.yml", "preview-extended"),
    ("whale-regression-preview.yml", "preview-web-publication"),
    ("whale-experimental-cohort.yml", "lanes"),
    ("whale-coverage-comparison.yml", "compare-shards"),
    ("whale-f5-performance.yml", "f5"),
)
WHALE_COVERAGE_STEPS: tuple[tuple[str, str, str], ...] = (
    ("whale-regression-preview.yml", "preview-core", "Run core preview shard"),
    (
        "whale-experimental-cohort.yml",
        "lanes",
        "Execute exact experimental population",
    ),
    (
        "whale-coverage-comparison.yml",
        "compare-shards",
        "Measure test-context coverage",
    ),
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


def _find_step(job: dict[str, Any], step_name: str) -> dict[str, Any]:
    """Return the unique workflow step matching `step_name`."""
    steps: list[dict[str, Any]] = job.get("steps", [])
    matches = [s for s in steps if s.get("name") == step_name]
    assert (
        len(matches) == 1
    ), f"expected unique step {step_name!r}, found {len(matches)}"
    return matches[0]


def _load_workflow_bundle(
    root: Path,
) -> tuple[set[str], dict[str, Any], dict[str, dict[str, Any]]]:
    """Load `.coveragerc` sources, `test-suite.yml`, and all four WHALE workflows."""
    coveragerc_sources = _load_coveragerc_sources(root)
    workflows_dir = root / ".github" / "workflows"
    test_suite: dict[str, Any] = yaml.safe_load(
        (workflows_dir / "test-suite.yml").read_text(encoding="utf-8")
    )
    workflows: dict[str, dict[str, Any]] = {
        name: yaml.safe_load((workflows_dir / name).read_text(encoding="utf-8"))
        for name in WHALE_WORKFLOW_NAMES
    }
    return coveragerc_sources, test_suite, workflows


def validate_whale_workflow_parity(
    coveragerc_sources: set[str],
    test_suite: dict[str, Any],
    workflows: dict[str, dict[str, Any]],
) -> None:
    """Validate WHALE workflow parity against `.coveragerc` and `test-suite.yml`.

    Args:
        coveragerc_sources: Canonical package names from `.coveragerc` `[run] source`.
        test_suite: Parsed `test-suite.yml` workflow mapping.
        workflows: Mapping of WHALE workflow filename to parsed YAML mapping.
    """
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

    for name in WHALE_WORKFLOW_NAMES:
        wf_env = workflows[name].get("env") or {}
        assert (
            wf_env.get("COVERAGE_CORE") == "sysmon"
        ), f"{name} must set workflow-level COVERAGE_CORE: sysmon"

    for wf_name, job_name, step_name in WHALE_COVERAGE_STEPS:
        step = _find_step(workflows[wf_name]["jobs"][job_name], step_name)
        cov_pkgs = _extract_cov_packages(step.get("run", ""))
        assert len(cov_pkgs) == len(
            set(cov_pkgs)
        ), f"duplicate --cov flag in {wf_name} ({job_name})"
        assert set(cov_pkgs) == set(suite_cov), (
            f"{wf_name} ({job_name}) --cov set {set(cov_pkgs)} != "
            f"test-suite.yml {set(suite_cov)}"
        )

    preview_jobs = workflows["whale-regression-preview.yml"]["jobs"]
    preview_core_step = _find_step(
        preview_jobs["preview-core"], "Run core preview shard"
    )
    assert "--cov-context=test" not in preview_core_step.get(
        "run", ""
    ), "preview-core does not collect dynamic test contexts and must stay on sysmon"
    assert (preview_core_step.get("env") or {}).get(
        "COVERAGE_CORE", "sysmon"
    ) == "sysmon", "preview-core must not override workflow COVERAGE_CORE: sysmon"
    preview_cov_job = preview_jobs["preview-coverage"]
    assert preview_cov_job.get("if") == preview_jobs["preview-core"].get(
        "if"
    ), "preview-coverage must carry the same explicit if: guard as preview-core"
    assert "ci-whale-preview" in str(
        preview_cov_job.get("if", "")
    ), "preview-coverage if: guard must require ci-whale-preview or workflow_dispatch"

    compare_step = _find_step(
        workflows["whale-coverage-comparison.yml"]["jobs"]["compare-shards"],
        "Measure test-context coverage",
    )
    assert "--cov-context=test" in compare_step.get(
        "run", ""
    ), "compare-shards must record dynamic per-test contexts"
    assert (compare_step.get("env") or {}).get("COVERAGE_CORE") == "ctrace", (
        "compare-shards --cov-context=test requires step COVERAGE_CORE: ctrace "
        "to avoid no-sysmon-context attribution loss"
    )

    cohort_step = _find_step(
        workflows["whale-experimental-cohort.yml"]["jobs"]["lanes"],
        "Execute exact experimental population",
    )
    cohort_env = cohort_step.get("env") or {}
    assert (
        "TIMING_ONLY" in cohort_env
    ), "whale-experimental-cohort.yml lanes step must bind TIMING_ONLY"
    cohort_exec_lines = [
        line.strip()
        for line in cohort_step.get("run", "").splitlines()
        if not line.lstrip().startswith("#")
    ]
    assert "export COVERAGE_CORE=ctrace" in cohort_exec_lines, (
        "whale-experimental-cohort.yml must export COVERAGE_CORE=ctrace for "
        "non-timing dynamic context runs"
    )
    assert any(
        "--cov-context=test" in line for line in cohort_exec_lines
    ), "whale-experimental-cohort.yml must enable --cov-context=test in reconcile mode"

    for suite_job in ("test", "report-qualification"):
        runs = [s.get("run", "") for s in test_suite["jobs"][suite_job]["steps"]]
        installs = [i for i, run in enumerate(runs) if PDF_FONT_SCRIPT in run]
        pytests = [i for i, run in enumerate(runs) if "python -m pytest" in run]
        assert (
            installs and pytests and installs[0] < pytests[0]
        ), f"test-suite.yml ({suite_job}) missing pre-pytest {PDF_FONT_SCRIPT}"

    for wf_name, job_name in WHALE_PDF_PYTEST_JOBS:
        runs = [
            s.get("run", "")
            for s in workflows[wf_name]["jobs"][job_name].get("steps", [])
        ]
        installs = [i for i, run in enumerate(runs) if PDF_FONT_SCRIPT in run]
        pytests = [i for i, run in enumerate(runs) if "python -m pytest" in run]
        assert (
            installs and pytests and installs[0] < pytests[0]
        ), f"{wf_name} ({job_name}) must run {PDF_FONT_SCRIPT} before python -m pytest"


def test_whale_workflows_match_test_suite_denominator_core_font_and_guards() -> None:
    """Verify all four WHALE workflows stay synchronized with `test-suite.yml`."""
    root = Path(__file__).resolve().parents[2]
    coveragerc_sources, test_suite, workflows = _load_workflow_bundle(root)
    validate_whale_workflow_parity(coveragerc_sources, test_suite, workflows)


def _drop_hydro_from_preview(wfs: dict[str, dict[str, Any]]) -> None:
    step = _find_step(
        wfs["whale-regression-preview.yml"]["jobs"]["preview-core"],
        "Run core preview shard",
    )
    step["run"] = step["run"].replace(" --cov=hydro_resource", "")


def _drop_hydro_from_cohort(wfs: dict[str, dict[str, Any]]) -> None:
    step = _find_step(
        wfs["whale-experimental-cohort.yml"]["jobs"]["lanes"],
        "Execute exact experimental population",
    )
    step["run"] = step["run"].replace(" --cov=hydro_resource", "")


def _drop_hydro_from_comparison(wfs: dict[str, dict[str, Any]]) -> None:
    step = _find_step(
        wfs["whale-coverage-comparison.yml"]["jobs"]["compare-shards"],
        "Measure test-context coverage",
    )
    step["run"] = step["run"].replace(" --cov=hydro_resource", "")


def _drop_workflow_sysmon(wfs: dict[str, dict[str, Any]]) -> None:
    del wfs["whale-f5-performance.yml"]["env"]["COVERAGE_CORE"]


def _force_sysmon_on_comparison_contexts(wfs: dict[str, dict[str, Any]]) -> None:
    step = _find_step(
        wfs["whale-coverage-comparison.yml"]["jobs"]["compare-shards"],
        "Measure test-context coverage",
    )
    step["env"]["COVERAGE_CORE"] = "sysmon"


def _drop_ctrace_export_from_cohort(wfs: dict[str, dict[str, Any]]) -> None:
    step = _find_step(
        wfs["whale-experimental-cohort.yml"]["jobs"]["lanes"],
        "Execute exact experimental population",
    )
    step["run"] = step["run"].replace("export COVERAGE_CORE=ctrace\n", "")


def _remove_pdf_font_step(wfs: dict[str, dict[str, Any]]) -> None:
    steps = wfs["whale-regression-preview.yml"]["jobs"]["preview-extended"]["steps"]
    wfs["whale-regression-preview.yml"]["jobs"]["preview-extended"]["steps"] = [
        s for s in steps if PDF_FONT_SCRIPT not in s.get("run", "")
    ]


def _move_pdf_font_step_after_pytest(wfs: dict[str, dict[str, Any]]) -> None:
    steps = wfs["whale-f5-performance.yml"]["jobs"]["f5"]["steps"]
    font_steps = [s for s in steps if PDF_FONT_SCRIPT in s.get("run", "")]
    other_steps = [s for s in steps if PDF_FONT_SCRIPT not in s.get("run", "")]
    wfs["whale-f5-performance.yml"]["jobs"]["f5"]["steps"] = [
        *other_steps,
        *font_steps,
    ]


def _drop_preview_coverage_if_guard(wfs: dict[str, dict[str, Any]]) -> None:
    del wfs["whale-regression-preview.yml"]["jobs"]["preview-coverage"]["if"]


@pytest.mark.parametrize(
    ("mutate", "expected_match"),
    [
        (_drop_hydro_from_preview, r"whale-regression-preview\.yml.*--cov set"),
        (_drop_hydro_from_cohort, r"whale-experimental-cohort\.yml.*--cov set"),
        (_drop_hydro_from_comparison, r"whale-coverage-comparison\.yml.*--cov set"),
        (_drop_workflow_sysmon, r"whale-f5-performance\.yml.*COVERAGE_CORE: sysmon"),
        (_force_sysmon_on_comparison_contexts, r"COVERAGE_CORE: ctrace"),
        (_drop_ctrace_export_from_cohort, r"export COVERAGE_CORE=ctrace"),
        (
            _remove_pdf_font_step,
            r"install_pdf_font_library\.sh before python -m pytest",
        ),
        (
            _move_pdf_font_step_after_pytest,
            r"install_pdf_font_library\.sh before python -m pytest",
        ),
        (_drop_preview_coverage_if_guard, r"preview-coverage.*explicit if: guard"),
    ],
)
def test_whale_workflow_parity_validator_rejects_drift_mutations(
    mutate: Callable[[dict[str, dict[str, Any]]], None],
    expected_match: str,
) -> None:
    """Negative-control oracle: every drift class fails `validate_whale_workflow_parity`."""
    root = Path(__file__).resolve().parents[2]
    coveragerc_sources, test_suite, workflows = _load_workflow_bundle(root)
    mutated = copy.deepcopy(workflows)
    mutate(mutated)
    with pytest.raises(AssertionError, match=expected_match):
        validate_whale_workflow_parity(coveragerc_sources, test_suite, mutated)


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
