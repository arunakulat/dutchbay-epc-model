"""Hosted timing weights for pytest-split; never decide which tests are required."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping, Sequence, TypedDict

import pytest
from _pytest.junitxml import mangle_test_address

SCHEMA = "dutchbay.hosted-test-timing.v1"


def node_key(nodeid: str) -> str:
    return hashlib.sha256(nodeid.encode("utf-8")).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate timing key: {key}")
        result[key] = value
    return result


def _positive(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def load_profile(path: Path) -> tuple[float, dict[str, float]]:
    raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    expected = {
        "schema",
        "source_run",
        "source_tree",
        "observed_nodes",
        "floor_seconds",
        "weights",
    }
    if not isinstance(raw, dict) or set(raw) != expected or raw["schema"] != SCHEMA:
        raise ValueError("invalid hosted timing profile schema")
    if type(raw["source_run"]) is not int or raw["source_run"] <= 0:
        raise ValueError("invalid hosted timing run")
    if not isinstance(raw["source_tree"], str) or not re.fullmatch(
        r"[0-9a-f]{40}", raw["source_tree"]
    ):
        raise ValueError("invalid hosted timing tree")
    floor = raw["floor_seconds"]
    weights = raw["weights"]
    if not _positive(floor) or not isinstance(weights, dict) or not weights:
        raise ValueError("invalid hosted timing floor or weights")
    if type(raw["observed_nodes"]) is not int or raw["observed_nodes"] < len(weights):
        raise ValueError("invalid observed node count")
    for key, seconds in weights.items():
        if (
            not re.fullmatch(r"[0-9a-f]{64}", key)
            or not _positive(seconds)
            or seconds < floor
        ):
            raise ValueError(f"invalid hosted timing weight: {key}")
    return float(floor), {key: float(value) for key, value in weights.items()}


def effective_weights(
    nodeids: Sequence[str],
    historical: Mapping[str, float],
    floor: float,
    hosted: Mapping[str, float],
) -> dict[str, float]:
    """Observed expensive timings take priority. Unprofiled nodes use conservative historical/floor fallback."""
    if len(set(nodeids)) != len(nodeids):
        raise ValueError("duplicate collected node IDs")
    result: dict[str, float] = {}
    for nodeid in nodeids:
        old = historical.get(nodeid, floor)
        if not _positive(old):
            old = floor
        result[nodeid] = hosted.get(node_key(nodeid), max(float(old), floor))
    return result


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--hosted-timing-profile",
        type=Path,
        default=None,
        help="Overlay measured hosted scheduling weights without changing selection",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    profile = config.getoption("--hosted-timing-profile")
    if profile is None:
        return
    split = config.pluginmanager.get_plugin("pytestsplitplugin")
    if split is None or not isinstance(getattr(split, "cached_durations", None), dict):
        raise pytest.UsageError(
            "hosted timing requires the pinned pytest-split scheduler"
        )
    try:
        floor, weights = load_profile(profile)
        nodeids = [item.nodeid for item in items]
        split.cached_durations = effective_weights(
            nodeids, split.cached_durations, floor, weights
        )
    except (OSError, ValueError) as exc:
        raise pytest.UsageError(f"hosted timing profile rejected: {exc}") from exc
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        hits = sum(node_key(nodeid) in weights for nodeid in nodeids)
        reporter.write_line(
            f"Hosted timing overlay: {hits}/{len(nodeids)} explicit weights; remaining use historical/floor fallback"
        )


class TimingProfile(TypedDict):
    schema: str
    source_run: int
    source_tree: str
    observed_nodes: int
    floor_seconds: float
    weights: dict[str, float]


def build(
    nodeids: list[str], reports: list[Path], run: int, tree: str, floor: float
) -> TimingProfile:
    if (
        not nodeids
        or len(nodeids) != len(set(nodeids))
        or not reports
        or len(reports) != len(set(reports))
    ):
        raise ValueError("empty or duplicate collection/reports")
    if (
        run <= 0
        or not re.fullmatch(r"[0-9a-f]{40}", tree)
        or not math.isfinite(floor)
        or floor <= 0
    ):
        raise ValueError("invalid source metadata")
    identities: dict[tuple[str, str], str] = {}
    for node in nodeids:
        parts = mangle_test_address(node)
        identity = (".".join(parts[:-1]), parts[-1])
        if identity in identities:
            raise ValueError("ambiguous JUnit identity")
        identities[identity] = node
    observed: dict[str, float] = {}
    for report in reports:
        for item in ET.parse(report).iter("testcase"):
            identity = (item.get("classname", ""), item.get("name", ""))
            if identity not in identities:
                # Pytest's collection-only import skip is repeated in every shard.
                if (
                    not identity[0]
                    and item.find("skipped") is not None
                    and item.find("failure") is None
                    and item.find("error") is None
                ):
                    continue
                raise ValueError(f"unmatched JUnit identity: {identity!r}")
            node = identities[identity]
            if (
                node in observed
                or item.find("failure") is not None
                or item.find("error") is not None
            ):
                raise ValueError("duplicate or unsuccessful hosted outcome")
            seconds = float(item.get("time", "nan"))
            if not math.isfinite(seconds) or seconds < 0:
                raise ValueError("invalid JUnit duration")
            observed[node] = seconds
    if set(observed) != set(nodeids):
        raise ValueError(
            f"incomplete timing population: {len(observed)}/{len(nodeids)}"
        )
    weights = {
        node_key(node): seconds
        for node, seconds in observed.items()
        if seconds >= floor
    }
    if not weights:
        raise ValueError("no qualifying measured timings")
    return {
        "schema": SCHEMA,
        "source_run": run,
        "source_tree": tree,
        "observed_nodes": len(observed),
        "floor_seconds": floor,
        "weights": weights,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection", type=Path, required=True)
    parser.add_argument("--junit", type=Path, nargs="+", required=True)
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--floor", type=float, default=0.05)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    nodes = [
        line
        for line in args.collection.read_text(encoding="utf-8").splitlines()
        if line.startswith("tests/") and "::" in line
    ]
    profile = build(nodes, args.junit, args.run, args.tree, args.floor)
    args.output.write_text(
        json.dumps(profile, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(
        f"Profile: {profile['observed_nodes']} exact observed nodes; {len(profile['weights'])} explicit weights"
    )


if __name__ == "__main__":
    main()
