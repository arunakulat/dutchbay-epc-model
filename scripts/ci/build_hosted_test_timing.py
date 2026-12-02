"""Build a sparse hashed scheduling profile from a complete hosted JUnit population."""

from __future__ import annotations

import argparse
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TypedDict

from _pytest.junitxml import mangle_test_address

from scripts.ci.hosted_test_timing import SCHEMA, node_key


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
