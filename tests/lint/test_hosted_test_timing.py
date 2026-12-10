"""Scheduling weights must never remove or duplicate a collected test."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci.hosted_test_timing import (
    build,
    build_median,
    effective_weights,
    load_profile,
    node_key,
    partition_units_least_duration,
)

ROOT = Path(__file__).resolve().parents[2]


def _report(path: Path, body: str) -> Path:
    path.write_text(f"<testsuite>{body}</testsuite>", encoding="utf-8")
    return path


def test_exact_junit_mapping_and_fallback(tmp_path: Path) -> None:
    nodes = ["tests/test_x.py::TestX::test_a[p::q]", "tests/test_x.py::test_b"]
    report = _report(
        tmp_path / "results.xml",
        '<testcase classname="tests.test_x.TestX" name="test_a[p::q]" time="90"/><testcase classname="tests.test_x" name="test_b" time="0.01"/><testcase classname="" name="tests.test_optional" time="0"><skipped/></testcase>',
    )
    profile = build(nodes, [report], 1, "a" * 40, 0.05)
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    floor, weights = load_profile(path)
    assert profile["observed_nodes"] == 2
    assert weights == {node_key(nodes[0]): 90.0}
    assert effective_weights(
        nodes + ["new"], {nodes[0]: 1.0, nodes[1]: 0.1}, floor, weights
    ) == {nodes[0]: 90.0, nodes[1]: 0.1, "new": 0.05}


@pytest.mark.parametrize(
    "body",
    [
        "",
        '<testcase classname="tests.test_x" name="test_a" time="0.1"><failure/></testcase>',
        '<testcase classname="tests.test_x" name="test_a" time="0.1"/><testcase classname="tests.test_x" name="test_a" time="0.1"/>',
        '<testcase classname="tests.test_x" name="test_a" time="NaN"/>',
        '<testcase classname="tests.test_x" name="unexpected" time="1"/>',
    ],
)
def test_incomplete_duplicate_or_failed_reports_refused(
    tmp_path: Path, body: str
) -> None:
    with pytest.raises(ValueError):
        build(
            ["tests/test_x.py::test_a"],
            [_report(tmp_path / "bad.xml", body)],
            1,
            "a" * 40,
            0.05,
        )


def _case(name: str, seconds: float) -> str:
    return f'<testcase classname="tests.test_x" name="{name}" time="{seconds}"/>'


def test_median_profile_takes_the_middle_run_and_ignores_removed_tests(
    tmp_path: Path,
) -> None:
    """#2183: the per-node median over runs, with the source run covering everything."""
    nodes = ["tests/test_x.py::test_a", "tests/test_x.py::test_b"]
    source = _report(tmp_path / "s.xml", _case("test_a", 100) + _case("test_b", 2))
    slow = _report(tmp_path / "slow.xml", _case("test_a", 190) + _case("gone", 5))
    fast = _report(tmp_path / "fast.xml", _case("test_a", 60) + _case("test_b", 4))
    profile = build_median(
        nodes, [source], 3, "a" * 40, 0.05, [(1, [slow]), (2, [fast])]
    )
    assert profile["schema"] == "dutchbay.hosted-test-timing.v2"
    assert profile["source_runs"] == [1, 2, 3]
    assert profile["aggregate"] == "median"
    assert profile["weights"] == {
        node_key(nodes[0]): 100.0,  # median of 100, 190, 60
        node_key(nodes[1]): 3.0,  # median of 2, 4 (the slow run lacks test_b)
    }
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    assert load_profile(path)[1] == profile["weights"]


@pytest.mark.parametrize(
    "case",
    [
        "source_incomplete",
        "source_unmatched",
        "no_extra",
        "duplicate_run",
        "extra_empty",
    ],
)
def test_median_profile_refuses_unsound_inputs(tmp_path: Path, case: str) -> None:
    nodes = ["tests/test_x.py::test_a", "tests/test_x.py::test_b"]
    full = _report(tmp_path / "full.xml", _case("test_a", 1) + _case("test_b", 1))
    other = _report(tmp_path / "other.xml", _case("test_a", 2))
    source = [full]
    extra: list[tuple[int, list[Path]]] = [(1, [other])]
    if case == "source_incomplete":
        source = [other]
    elif case == "source_unmatched":
        source = [
            _report(
                tmp_path / "u.xml",
                _case("test_a", 1) + _case("test_b", 1) + _case("gone", 1),
            )
        ]
    elif case == "no_extra":
        extra = []
    elif case == "duplicate_run":
        extra = [(3, [other])]
    elif case == "extra_empty":
        extra = [(1, [_report(tmp_path / "e.xml", _case("gone", 1))])]
    with pytest.raises(ValueError):
        build_median(nodes, source, 3, "a" * 40, 0.05, extra)


@pytest.mark.parametrize(
    "change",
    [
        {"aggregate": "mean"},
        {"source_runs": [3]},
        {"source_runs": [1, 2]},
        {"source_runs": [1, 1, 3]},
        {"schema": "dutchbay.hosted-test-timing.v1"},
    ],
)
def test_invalid_median_profile_rejected(
    tmp_path: Path, change: dict[str, object]
) -> None:
    base: dict[str, object] = {
        "schema": "dutchbay.hosted-test-timing.v2",
        "source_run": 3,
        "source_tree": "a" * 40,
        "source_runs": [1, 2, 3],
        "aggregate": "median",
        "observed_nodes": 1,
        "floor_seconds": 0.05,
        "weights": {"a" * 64: 1.0},
    }
    path = tmp_path / "p.json"
    path.write_text(json.dumps({**base, **change}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_profile(path)


def test_invalid_profile_rejected(tmp_path: Path) -> None:
    p = tmp_path / "profile.json"
    p.write_text('{"schema":1,"schema":2}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_profile(p)
    with pytest.raises(ValueError, match="duplicate"):
        effective_weights(["x", "x"], {}, 0.05, {})


def test_committed_profile_has_exact_source_and_positive_weights() -> None:
    path = ROOT / ".hosted_test_timing.json"
    floor, weights = load_profile(path)
    assert floor > 0
    assert max(weights.values()) > 60
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["observed_nodes"] >= len(weights)


def test_pinned_splitter_partitions_real_collection(tmp_path: Path) -> None:
    (tmp_path / "test_small.py").write_text(
        "\n".join(f"def test_{i}(): pass" for i in range(6)) + "\n", encoding="utf-8"
    )
    nodes = [f"test_small.py::test_{i}" for i in range(6)]
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "schema": "dutchbay.hosted-test-timing.v1",
                "source_run": 1,
                "source_tree": "a" * 40,
                "observed_nodes": 6,
                "floor_seconds": 0.05,
                "weights": {
                    node_key(node): weight
                    for node, weight in zip(
                        nodes, [100, 10, 10, 10, 10, 10], strict=True
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    history = tmp_path / "historical.json"
    history.write_text("{}", encoding="utf-8")
    parts = []
    for group in (1, 2):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                "/dev/null",
                "--rootdir",
                str(tmp_path),
                "-p",
                "scripts.ci.hosted_test_timing",
                "-p",
                "no:cacheprovider",
                "--collect-only",
                "-q",
                "--splits",
                "2",
                "--group",
                str(group),
                "--splitting-algorithm",
                "least_duration",
                "--durations-path",
                str(history),
                "--hosted-timing-profile",
                str(profile),
            ],
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
            capture_output=True,
            text=True,
            check=True,
        )
        parts.append(
            {
                line
                for line in result.stdout.splitlines()
                if line.startswith("test_small.py::")
            }
        )
    assert parts[0].isdisjoint(parts[1])
    assert parts[0] | parts[1] == set(nodes)
    assert {len(part) for part in parts} == {1, 5}


def test_workflow_uses_overlay_without_deselecting_required_suite() -> None:
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/test-suite.yml").read_text(encoding="utf-8")
    )
    run = next(
        step["run"]
        for step in workflow["jobs"]["test"]["steps"]
        if step.get("name", "").startswith("Run test shard")
    )
    assert "-p scripts.ci.hosted_test_timing" in run
    assert "--hosted-timing-profile .hosted_test_timing.json" in run
    assert "--hosted-scope-grouping" in run
    assert "--dist loadscope" in run
    assert "-m " not in run.replace("python -m pytest", "")
    assert "--cov=finance" in run and "--cov=analytics" in run


def test_partition_units_least_duration_keeps_scoped_units_atomic() -> None:
    nodes = [
        "tests/mod_a.py::test_1",
        "tests/mod_a.py::test_2",
        "tests/mod_b.py::TestC::test_1",
        "tests/mod_b.py::TestC::test_2",
        "tests/stateless.py::test_x",
        "tests/stateless.py::test_y",
    ]
    unit_keys = [
        "module:tests/mod_a.py",
        "module:tests/mod_a.py",
        "class:tests/mod_b.py::TestC",
        "class:tests/mod_b.py::TestC",
        "item:tests/stateless.py::test_x",
        "item:tests/stateless.py::test_y",
    ]
    weights = {
        nodes[0]: 40.0,
        nodes[1]: 40.0,
        nodes[2]: 30.0,
        nodes[3]: 30.0,
        nodes[4]: 20.0,
        nodes[5]: 20.0,
    }
    groups, totals = partition_units_least_duration(2, nodes, nodes, unit_keys, weights)
    assert set(groups[0]).isdisjoint(set(groups[1]))
    assert set(groups[0]) | set(groups[1]) == set(nodes)
    # Module unit stays together and class unit stays together.
    mod_a_group = 0 if nodes[0] in groups[0] else 1
    assert nodes[1] in groups[mod_a_group]
    cls_group = 0 if nodes[2] in groups[0] else 1
    assert nodes[3] in groups[cls_group]
    # LPT balances 80s vs 60s+20s+20s or 80s+20s vs 60s+20s => 100s vs 80s.
    assert sorted(totals) == [80.0, 100.0]


def test_partition_units_least_duration_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="splits"):
        partition_units_least_duration(0, ["a"], ["a"], ["item:a"], {"a": 1.0})
    with pytest.raises(ValueError, match="duplicate"):
        partition_units_least_duration(
            2, ["a", "a"], ["a", "a"], ["item:a", "item:a"], {"a": 1.0}
        )
    with pytest.raises(ValueError, match="non-positive"):
        partition_units_least_duration(2, ["a"], ["a"], ["item:a"], {"a": 0.0})


def test_scope_grouping_partitions_real_collection_and_preserves_fixtures(
    tmp_path: Path,
) -> None:
    (tmp_path / "test_mod_fixture.py").write_text(
        "\n".join(
            [
                "import pytest",
                "@pytest.fixture(scope='module')",
                "def shared(): return 1",
                "def test_m1(shared): assert shared == 1",
                "def test_m2(shared): assert shared == 1",
                "def test_independent(): assert True",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "test_cls_fixture.py").write_text(
        "\n".join(
            [
                "import pytest",
                "class TestScoped:",
                "    @pytest.fixture(scope='class')",
                "    def cls_val(self): return 2",
                "    def test_c1(self, cls_val): assert cls_val == 2",
                "    def test_c2(self, cls_val): assert cls_val == 2",
                "def test_plain_a(): assert True",
                "def test_plain_b(): assert True",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    all_nodes = [
        "test_mod_fixture.py::test_m1",
        "test_mod_fixture.py::test_m2",
        "test_mod_fixture.py::test_independent",
        "test_cls_fixture.py::TestScoped::test_c1",
        "test_cls_fixture.py::TestScoped::test_c2",
        "test_cls_fixture.py::test_plain_a",
        "test_cls_fixture.py::test_plain_b",
    ]
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "schema": "dutchbay.hosted-test-timing.v1",
                "source_run": 1,
                "source_tree": "a" * 40,
                "observed_nodes": len(all_nodes),
                "floor_seconds": 0.05,
                "weights": {
                    node_key(node): weight
                    for node, weight in zip(
                        all_nodes, [50, 50, 10, 40, 40, 20, 20], strict=True
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    history = tmp_path / "historical.json"
    history.write_text("{}", encoding="utf-8")

    parts: list[set[str]] = []
    for group in (1, 2):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                "/dev/null",
                "--rootdir",
                str(tmp_path),
                "-p",
                "scripts.ci.hosted_test_timing",
                "-p",
                "no:cacheprovider",
                "--collect-only",
                "-q",
                "--splits",
                "2",
                "--group",
                str(group),
                "--splitting-algorithm",
                "least_duration",
                "--durations-path",
                str(history),
                "--hosted-timing-profile",
                str(profile),
                "--hosted-scope-grouping",
            ],
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
            capture_output=True,
            text=True,
            check=True,
        )
        parts.append(
            {
                line
                for line in result.stdout.splitlines()
                if line.startswith(("test_mod_fixture.py::", "test_cls_fixture.py::"))
            }
        )

    assert parts[0].isdisjoint(parts[1])
    assert parts[0] | parts[1] == set(all_nodes)
    # Module fixture consumers must land in the same shard; class fixture consumers too.
    mod_group = 0 if "test_mod_fixture.py::test_m1" in parts[0] else 1
    assert "test_mod_fixture.py::test_m2" in parts[mod_group]
    cls_group = 0 if "test_cls_fixture.py::TestScoped::test_c1" in parts[0] else 1
    assert "test_cls_fixture.py::TestScoped::test_c2" in parts[cls_group]
    # Negative control: --hosted-scope-grouping without --splits/--group fails closed.
    bad = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            "/dev/null",
            "--rootdir",
            str(tmp_path),
            "-p",
            "scripts.ci.hosted_test_timing",
            "-p",
            "no:cacheprovider",
            "--collect-only",
            "-q",
            "--hosted-scope-grouping",
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0


def test_shadow_workflow_keeps_required_gate_and_all_extended_cases_separate() -> None:
    import yaml

    path = ROOT / ".github/workflows/whale-regression-preview.yml"
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    assert jobs["preview-core"]["strategy"]["matrix"]["shard"] == list(range(1, 9))
    assert "ci-whale-preview" in jobs["preview-core"]["if"]
    assert jobs["preview-core"]["if"] == jobs["preview-extended"]["if"]
    core = next(
        s["run"]
        for s in jobs["preview-core"]["steps"]
        if s.get("name") == "Run core preview shard"
    )
    extended = next(
        s["run"]
        for s in jobs["preview-extended"]["steps"]
        if s.get("name", "").startswith("Execute every")
    )
    floor = next(
        s["run"]
        for s in jobs["preview-coverage"]["steps"]
        if s.get("name", "").startswith("Require all")
    )
    assert "-m 'not extended_regression and not web_publication'" in core
    assert "-m 'extended_regression and not web_publication'" in extended
    assert "coverage report --fail-under=95" in floor
    assert jobs["preview-summary"]["needs"] == [
        "preview-core",
        "preview-extended",
        "preview-coverage",
    ]
    assert all(job["name"].startswith("WHALE Preview") for job in jobs.values())
    assert "continue-on-error" not in path.read_text(encoding="utf-8")


def test_web_publication_is_explicitly_reactivated_without_weakening_full_gate() -> (
    None
):
    import ast

    import yaml

    expected = {
        "tests/app/test_web_routes.py",
        "tests/app/test_web_wizard.py",
        "tests/integration/test_dashboard_smoke.py",
        "tests/app/test_verify_deployment.py",
        "tests/app/test_jobs_redis_store.py",
        "tests/app/test_jobs_sse.py",
        "tests/app/test_jobs_worker.py",
        "tests/app/test_readiness_extras.py",
        "tests/app/test_jobs_config.py",
        "tests/app/test_jobs_audit_ledger.py",
    }
    actual = set()
    for path in (ROOT / "tests").rglob("test_*.py"):
        src = path.read_text(encoding="utf-8")
        if "pytest.mark.web_publication" not in src:
            continue
        tree = ast.parse(src)
        if any(
            isinstance(node, ast.Attribute)
            and ast.unparse(node) == "pytest.mark.web_publication"
            for node in ast.walk(tree)
        ):
            actual.add(path.relative_to(ROOT).as_posix())
    assert actual == expected
    preview = yaml.safe_load(
        (ROOT / ".github/workflows/whale-regression-preview.yml").read_text(
            encoding="utf-8"
        )
    )
    assert (
        preview[True]["workflow_dispatch"]["inputs"]["include_web_publication"][
            "default"
        ]
        is False
    )
    web = preview["jobs"]["preview-web-publication"]
    assert (
        web["if"]
        == "github.event_name == 'workflow_dispatch' && inputs.include_web_publication"
    )
    assert any("-m web_publication " in step.get("run", "") for step in web["steps"])
    assert "preview-web-publication" not in preview["jobs"]["preview-summary"]["needs"]
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "test-web-publication:" in makefile
    assert "-m web_publication --tb=short" in makefile
    assert " -m " not in makefile.split("\ntest:\n", 1)[1].split("\n\n", 1)[0]
