"""Explicit evidence-only WHALE cohort selection; never change the required gate.

Exact tracked index and population binding intentionally fail closed on drift.
Full policy and dedicated F5 lanes complement the experimental engineering lane.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

import pytest

if TYPE_CHECKING:
    from hosted_test_timing import _unique_object, node_key
else:
    from scripts.ci.hosted_test_timing import _unique_object, node_key

SCHEMA = "dutchbay.whale.experimental-cohort.v1"
MANIFEST = ".whale-experimental-cohort.json"
F5 = (
    "tests/finance/test_f5_exit_evidence_1893.py::"
    "test_live_build_f5_exit_evidence_pack_reproduces_committed_json_exactly"
)
LANES = ("engineering", "policy", "f5")
REFERENCE_CLAIM = "experimental coverage qualification only; no deselection authority"
TIMING_CLAIM = "timing calibration only; historical coverage comparison prohibited"


def require_claim(data: dict[str, Any], *, timing_only: bool) -> None:
    expected = TIMING_CLAIM if timing_only else REFERENCE_CLAIM
    if data["claim"] != expected:
        raise ValueError("cohort manifest claim does not authorize this execution mode")


def population_digest(nodes: Iterable[str]) -> str:
    keys = [node_key(node) for node in nodes]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate population identity")
    return hashlib.sha256(("\n".join(sorted(keys)) + "\n").encode()).hexdigest()


def index_digest(root: Path) -> str:
    """Bind all tracked paths/modes/blob IDs, excluding only this manifest."""
    raw = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root)
    records = []
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        if meta.split()[-1] != b"0":
            raise ValueError("unmerged index")
        if path != MANIFEST.encode():
            records.append(record)
    if not records:
        raise ValueError("empty tracked index")
    return hashlib.sha256(b"\0".join(records) + b"\0").hexdigest()


def _hex(
    value: Any,
    length: int = 64,  # arch01: SHA-256 hex digest character length
) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None
    )


def load_manifest(path: Path) -> dict[str, Any]:
    data = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
    )
    fields = {
        "schema",
        "reference_run",
        "reference_head",
        "reference_coverage_sha256",
        "reference_core_coverage_sha256",
        "reference_population_sha256",
        "reference_core_population_sha256",
        "reference_statement_count",
        "index_sha256",
        "population_sha256",
        "population_count",
        "engineering_shards",
        "engineering_count",
        "policy_count",
        "f5_key",
        "claim",
    }
    if not isinstance(data, dict) or set(data) != fields or data["schema"] != SCHEMA:
        raise ValueError("invalid cohort manifest schema")
    if (
        type(data["reference_run"]) is not int
        or data["reference_run"] <= 0
        or not _hex(data["reference_head"], 40)
        or not all(
            _hex(data[k])
            for k in (
                "reference_coverage_sha256",
                "reference_core_coverage_sha256",
                "reference_population_sha256",
                "reference_core_population_sha256",
                "index_sha256",
                "population_sha256",
                "f5_key",
            )
        )
        or data["f5_key"] != node_key(F5)
        or data["claim"] not in (REFERENCE_CLAIM, TIMING_CLAIM)
    ):
        raise ValueError("invalid reference or claim metadata")
    for k in (
        "population_count",
        "engineering_count",
        "policy_count",
        "reference_statement_count",
    ):
        if type(data[k]) is not int or data[k] <= 0:
            raise ValueError(f"invalid cohort count: {k}")
    shards = data["engineering_shards"]
    if (
        not isinstance(shards, list)
        or len(shards) != 8
        or any(
            not isinstance(shard, list)
            or not shard
            or not all(_hex(k) for k in shard)
            or shard != sorted(set(shard))
            for shard in shards
        )
    ):
        raise ValueError("invalid engineering shards")
    keys = [k for shard in shards for k in shard]
    if (
        len(keys) != len(set(keys))
        or len(keys) != data["engineering_count"]
        or data["f5_key"] in keys
        or data["engineering_count"] + data["policy_count"] + 1
        > data["population_count"]
    ):
        raise ValueError("invalid or overlapping engineering selection")
    return data


def allocate_engineering_shards(
    nodes: set[str],
    weights: dict[str, float],
    groups: list[set[str]],
    count: int = 8,  # arch01: default CI shard count
) -> list[list[str]]:
    """LPT on explicit fixture-sharing units, otherwise individual nodes.

    Weights are historical testcase seconds (including duplicated setup), not
    predicted wall times. Every group stays together in one hosted shard.
    """
    if type(count) is not int or count < 1 or len(nodes) < count:
        raise ValueError("invalid shard count")
    if set(weights) != nodes or any(
        not math.isfinite(w) or w < 0 for w in weights.values()
    ):
        raise ValueError("invalid or incomplete weights")
    used: set[str] = set()
    for group in groups:
        if not group or not group <= nodes or used & group:
            raise ValueError("unknown or overlapping fixture group")
        used |= group
    units = [*groups, *[{n} for n in nodes - used]]
    if len(units) < count:
        raise ValueError("fewer fixture units than shards")
    ranked = sorted(
        units, key=lambda unit: (-sum(weights[n] for n in unit), sorted(unit))
    )
    shards: list[list[str]] = [[] for _ in range(count)]
    totals = [0.0] * count
    for unit in ranked:
        i = min(range(count), key=lambda j: (totals[j], len(shards[j]), j))
        shards[i].extend(sorted(unit))
        totals[i] += sum(weights[n] for n in unit)
    return [sorted(shard) for shard in shards]


def partition(nodes: list[str], data: dict[str, Any]) -> dict[str, set[str]]:
    if (
        len(nodes) != data["population_count"]
        or population_digest(nodes) != data["population_sha256"]
    ):
        raise ValueError("collection drift: regenerate reviewed cohort")
    by_key = {node_key(n): n for n in nodes}
    keys = {k for shard in data["engineering_shards"] for k in shard}
    if not keys <= by_key.keys():
        raise ValueError("unmatched engineering keys")
    engineering = {by_key[k] for k in keys}
    policy = {n for n in nodes if n.startswith("tests/lint/")}
    f5 = {F5} if F5 in nodes else set()
    if (
        len(policy) != data["policy_count"]
        or len(f5) != 1
        or engineering & policy
        or engineering & f5
        or policy & f5
    ):
        raise ValueError("lane overlap or incomplete policy/F5 population")
    return {"engineering": engineering, "policy": policy, "f5": f5}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--whale-cohort-lane", choices=LANES, default=None)
    parser.addoption(
        "--whale-cohort-shard", type=int, choices=range(1, 9), default=None
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    lane = config.getoption("--whale-cohort-lane")
    if lane is None:
        return
    try:
        root = config.rootpath
        data = load_manifest(root / MANIFEST)
        if index_digest(root) != data["index_sha256"]:
            raise ValueError("tracked source/index drift: regenerate reviewed cohort")
        if subprocess.run(["git", "diff", "--quiet"], cwd=root, check=False).returncode:
            raise ValueError("tracked worktree differs from index")
        selected = partition([item.nodeid for item in items], data)[lane]
        shard = config.getoption("--whale-cohort-shard")
        if shard is not None:
            if lane != "engineering":
                raise ValueError("only engineering lane may be sharded")
            keys = set(data["engineering_shards"][shard - 1])
            selected = {node for node in selected if node_key(node) in keys}
            if len(selected) != len(keys):
                raise ValueError("engineering shard identity mismatch")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise pytest.UsageError(f"WHALE cohort refused: {exc}") from exc
    kept = [item for item in items if item.nodeid in selected]
    dropped = [item for item in items if item.nodeid not in selected]
    items[:] = kept
    config.hook.pytest_deselected(items=dropped)
