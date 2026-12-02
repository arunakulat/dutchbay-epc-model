"""Fail-closed contracts for the opt-in cohort; no production gate substitution."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.ci.hosted_test_timing import node_key
from scripts.ci.whale_cohort import (
    F5,
    MANIFEST,
    SCHEMA,
    allocate_engineering_shards,
    load_manifest,
    partition,
    population_digest,
)

EXTRA = [f"tests/analytics/test_extra.py::test_extra_{i}" for i in range(7)]
NODES = [
    "tests/finance/test_a.py::test_a",
    "tests/lint/test_b.py::test_b",
    F5,
    "tests/lint/test_c.py::test_c",
    "tests/analytics/test_d.py::test_d",
    *EXTRA,
]


def sample() -> dict:
    return {
        "schema": SCHEMA,
        "reference_run": 1,
        "reference_head": "a" * 40,
        "reference_coverage_sha256": "b" * 64,
        "reference_core_coverage_sha256": "d" * 64,
        "reference_population_sha256": "e" * 64,
        "reference_core_population_sha256": "f" * 64,
        "reference_statement_count": 100,
        "index_sha256": "c" * 64,
        "population_sha256": population_digest(NODES),
        "population_count": len(NODES),
        "engineering_shards": [[node_key(n)] for n in [NODES[0], *EXTRA]],
        "engineering_count": 8,
        "policy_count": 2,
        "f5_key": node_key(F5),
        "claim": "experimental coverage qualification only; no deselection authority",
    }


def test_cohort_partition_preserves_all_policy_and_f5() -> None:
    assert partition(NODES, sample()) == {
        "engineering": {NODES[0], *EXTRA},
        "policy": {NODES[1], NODES[3]},
        "f5": {F5},
    }


@pytest.mark.parametrize(
    "nodes", [NODES[:-1], NODES + [NODES[0]], NODES[:-1] + ["tests/test_x.py::test_x"]]
)
def test_population_drift_refused(nodes: list[str]) -> None:
    with pytest.raises(ValueError):
        partition(nodes, sample())


@pytest.mark.parametrize("keys", [[node_key(NODES[1])], [node_key(F5)], ["a" * 64]])
def test_policy_overlap_f5_overlap_or_unknown_key_refused(keys: list[str]) -> None:
    data = sample()
    data["engineering_shards"] = [keys]
    with pytest.raises(ValueError):
        partition(NODES, data)


def test_manifest_refuses_duplicates_and_unsupported_claim(tmp_path: Path) -> None:
    path = tmp_path / MANIFEST
    data = sample()
    path.write_text(json.dumps(data))
    assert load_manifest(path) == data
    data["engineering_shards"][0] *= 2
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_manifest(path)
    data = sample()
    data["claim"] = "approved"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_manifest(path)
    path.write_text('{"schema":"x","schema":"y"}')
    with pytest.raises(ValueError):
        load_manifest(path)


def test_population_digest_order_independent_and_duplicate_refusal() -> None:
    assert population_digest(NODES) == population_digest(reversed(NODES))
    with pytest.raises(ValueError):
        population_digest(NODES + [NODES[0]])


def test_reference_line_loss_and_shared_outcome_mismatch_are_explicit() -> None:
    from scripts.ci.whale_cohort_reconcile import differences, shared_outcome_mismatches

    assert differences({"a.py": {1, 2}, "b.py": {7}}, {"a.py": {1, 3}}) == {
        "a.py": [2],
        "b.py": [7],
    }
    assert shared_outcome_mismatches(
        {"a": "passed", "b": "skipped"}, {"a": "skipped", "c": "passed"}
    ) == ["a"]


def test_f5_profiling_preserves_actual_calls_results_and_exceptions() -> None:
    from scripts.ci.whale_f5_profile import timed_call

    records: list[dict] = []
    token = object()
    calls = []

    def returns(value):
        calls.append(value)
        return value

    wrapped = timed_call("example", returns, records)
    assert wrapped(token) is token
    assert calls == [token]

    def fails():
        raise ValueError("live failure")

    with pytest.raises(ValueError, match="live failure"):
        timed_call("failure", fails, records)()
    assert [r["returned"] for r in records] == [True, False]
    assert all(r["elapsed_seconds"] >= 0 for r in records)


def test_workflows_keep_full_policy_and_f5_separate_without_required_gate_changes() -> (
    None
):
    import yaml

    root = Path(__file__).resolve().parents[2]
    path = root / ".github/workflows/whale-experimental-cohort.yml"
    jobs = yaml.safe_load(path.read_text())["jobs"]
    matrix = jobs["lanes"]["strategy"]["matrix"]["include"]
    assert [(x["lane"], x["shard"]) for x in matrix] == [
        *[("engineering", i) for i in range(1, 9)],
        ("policy", 1),
        ("f5", 1),
    ]
    assert jobs["lanes"]["needs"] == "preflight"
    assert jobs["reconcile"]["needs"] == "lanes"
    assert all(j["name"].startswith("WHALE Cohort") for j in jobs.values())
    assert "coverage report --fail-under=95" in path.read_text()
    assert "continue-on-error" not in path.read_text()
    assert "run-id:" in path.read_text()
    assert "whale_f5_profile" in path.read_text()
    policy = yaml.safe_load(
        (root / ".github/workflows/whale-policy-qualification.yml").read_text()
    )
    assert "schedule" in policy[True]
    assert "paths" in policy[True]["pull_request"]
    assert "draft == false" in policy["jobs"]["policy"]["if"]
    run = next(
        s["run"]
        for s in policy["jobs"]["policy"]["steps"]
        if s.get("name") == "Execute entire policy suite"
    )
    assert "pytest tests/lint/" in run and " -m " not in run.replace(
        "python -m pytest", ""
    )
    required = (root / ".github/workflows/test-suite.yml").read_text()
    assert "whale_cohort" not in required and "whale-cohort-lane" not in required


def test_grouped_sharding_is_exact_deterministic_and_refuses_overlap() -> None:
    nodes = {f"n{i}" for i in range(12)}
    weights = {n: float(i) for i, n in enumerate(sorted(nodes))}
    group = {"n0", "n1", "n2"}
    a = allocate_engineering_shards(nodes, weights, [group], count=3)
    b = allocate_engineering_shards(
        set(reversed(sorted(nodes))), weights, [group], count=3
    )
    assert a == b
    assert sorted(n for shard in a for n in shard) == sorted(nodes)
    assert sum(group <= set(shard) for shard in a) == 1
    with pytest.raises(ValueError):
        allocate_engineering_shards(nodes, weights, [group, {"n2", "n3"}], count=3)
    with pytest.raises(ValueError):
        allocate_engineering_shards(nodes, weights, [{"unknown"}], count=3)


def test_real_collection_plugin_refuses_source_and_population_drift(
    tmp_path: Path,
) -> None:
    import os
    import subprocess
    import sys

    from scripts.ci.whale_cohort import index_digest

    root = Path(__file__).resolve().parents[2]
    for node in NODES:
        file, name = node.split("::")
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"def {name}():\n    assert True\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "pytest.ini", "tests"], cwd=tmp_path, check=True)
    manifest = sample()
    manifest["index_sha256"] = index_digest(tmp_path)
    (tmp_path / MANIFEST).write_text(json.dumps(manifest))
    env = {**os.environ, "PYTHONPATH": str(root), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}

    def collect(lane: str, *options: str):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "-p",
                "no:cacheprovider",
                "-p",
                "scripts.ci.whale_cohort",
                "tests/",
                "--whale-cohort-lane",
                lane,
                *options,
            ],
            cwd=tmp_path,
            env=env,
            text=True,
            capture_output=True,
        )

    r = collect("engineering", "--whale-cohort-shard", "1")
    assert r.returncode == 0, r.stderr
    assert NODES[0] in r.stdout and F5 not in r.stdout
    r = collect("policy")
    assert r.returncode == 0 and NODES[1] in r.stdout and NODES[3] in r.stdout
    assert NODES[0] not in r.stdout
    r = collect("f5")
    assert r.returncode == 0 and F5 in r.stdout and NODES[0] not in r.stdout
    new = tmp_path / "tests/test_unknown.py"
    new.write_text("def test_unknown():\n    assert True\n")
    assert "collection drift" in collect("f5").stderr
    new.unlink()
    (tmp_path / "pytest.ini").write_text("[pytest]\n# drift\n")
    assert "tracked worktree differs" in collect("f5").stderr


def test_timing_manifest_cannot_authorize_historical_reconciliation(
    tmp_path: Path,
) -> None:
    from scripts.ci.whale_cohort import TIMING_CLAIM, require_claim
    from scripts.ci.whale_cohort_reconcile import reconcile

    manifest = sample()
    manifest["claim"] = TIMING_CLAIM
    (tmp_path / MANIFEST).write_text(json.dumps(manifest))
    data = load_manifest(tmp_path / MANIFEST)
    require_claim(data, timing_only=True)
    with pytest.raises(ValueError, match="does not authorize"):
        require_claim(data, timing_only=False)
    with pytest.raises(ValueError, match="does not authorize"):
        reconcile(
            tmp_path, tmp_path / "missing-reference", tmp_path / "missing-candidate"
        )
    with pytest.raises(ValueError, match="does not authorize"):
        require_claim(sample(), timing_only=True)


def test_reconcile_accepts_restored_core_reference_including_f5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci import whale_cohort_reconcile as rec

    ref = tmp_path / "ref"
    cand = tmp_path / "cand"
    ref.mkdir()
    cand.mkdir()
    (ref / ".coverage.full").write_bytes(b"full-db")
    (ref / ".coverage.core").write_bytes(b"core-db")
    (ref / "full-collection.txt").write_text("\n".join(NODES) + "\n")
    (ref / "core-collection.txt").write_text("\n".join(NODES) + "\n")
    for i in range(1, 9):
        (ref / f"comparison-full-{i}.xml").write_text("<testsuite/>")
    (cand / "cohort-coverage.json").write_text(
        json.dumps({"totals": {"num_statements": 100, "percent_covered": 96.0}})
    )
    manifest = sample()
    import hashlib

    manifest["reference_coverage_sha256"] = hashlib.sha256(b"full-db").hexdigest()
    manifest["reference_core_coverage_sha256"] = hashlib.sha256(b"core-db").hexdigest()
    manifest["reference_population_sha256"] = population_digest(NODES)
    manifest["reference_core_population_sha256"] = population_digest(NODES)
    (tmp_path / MANIFEST).write_text(json.dumps(manifest))

    outcomes = {n: "passed" for n in NODES}
    monkeypatch.setattr(rec, "validate_outcomes", lambda _nodes, _reports: outcomes)
    monkeypatch.setattr(
        rec,
        "current_outcomes",
        lambda _m, _c: (
            outcomes,
            {"engineering": {"collected": 8, "passed": 8, "skipped": 0}},
        ),
    )
    monkeypatch.setattr(
        rec,
        "read_coverage",
        lambda _p, _r, _n: (
            {"a.py": {1, 2}},
            {F5: {("a.py", 2)}, NODES[0]: {("a.py", 1)}},
            0,
        ),
    )
    result = rec.reconcile(tmp_path, ref, cand)
    assert result["same_denominator"] is True
    assert result["lost_vs_restored_core"] == {}
    assert result["shared_outcome_mismatches"] == []
