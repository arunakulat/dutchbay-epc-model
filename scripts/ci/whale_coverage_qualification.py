"""Compare executed coverage and exact test populations; never authorize deselection.

A line-union comparison is not proof of oracle equivalence. Unattributed tests,
negative controls, mutations and independent financial oracles need separate review.
"""

from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from _pytest.junitxml import mangle_test_address
from coverage import CoverageData


def read_nodes(path: Path) -> list[str]:
    nodes = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("tests/") and "::" in line
    ]
    if not nodes or len(set(nodes)) != len(nodes):
        raise ValueError("empty or duplicate collection")
    return nodes


def validate_outcomes(nodes: list[str], reports: list[Path]) -> dict[str, str]:
    if (
        not nodes
        or len(nodes) != len(set(nodes))
        or not reports
        or len(set(reports)) != len(reports)
    ):
        raise ValueError("empty or duplicate collection/reports")
    index: dict[tuple[str, str], str] = {}
    for node in nodes:
        parts = mangle_test_address(node)
        key = (".".join(parts[:-1]), parts[-1])
        if key in index:
            raise ValueError("ambiguous JUnit identity")
        index[key] = node
    result: dict[str, str] = {}
    for report in reports:
        for item in ET.parse(report).iter("testcase"):
            key = (item.get("classname", ""), item.get("name", ""))
            if item.find("failure") is not None or item.find("error") is not None:
                raise ValueError(f"unsuccessful outcome {key}")
            if key not in index:
                if not key[0] and item.find("skipped") is not None:
                    continue  # repeated collection-only optional-import skip
                raise ValueError(f"unmatched JUnit identity {key}")
            node = index[key]
            if node in result:
                raise ValueError(f"duplicate outcome {node}")
            result[node] = "skipped" if item.find("skipped") is not None else "passed"
    if set(result) != set(nodes):
        raise ValueError(f"incomplete population {len(result)}/{len(nodes)}")
    return result


def read_coverage(
    path: Path, root: Path, nodes: set[str]
) -> tuple[dict[str, set[int]], dict[str, set[tuple[str, int]]], int]:
    if not path.is_file():
        raise ValueError(f"coverage input absent: {path}")
    data = CoverageData(basename=str(path.resolve()))
    data.read()
    # The existing governed coverage floor is line based. Do not silently
    # substitute line equality for branch equality if the configuration changes.
    if data.has_arcs():
        raise ValueError("branch-mode data requires a branch-aware comparator")
    lines: dict[str, set[int]] = {}
    attributed: dict[str, set[tuple[str, int]]] = {}
    blank = 0
    for file in sorted(data.measured_files()):
        name = Path(file).resolve().relative_to(root.resolve()).as_posix()
        if name in lines:
            raise ValueError(f"duplicate measured file {name}")
        lines[name] = set(data.lines(file) or [])
        for line, contexts in data.contexts_by_lineno(file).items():
            if "" in contexts:
                blank += 1
            for context in contexts:
                if not context:
                    continue
                node, sep, phase = context.rpartition("|")
                if (
                    not sep
                    or phase not in {"setup", "run", "teardown"}
                    or node not in nodes
                ):
                    raise ValueError(f"unbound coverage context {context}")
                attributed.setdefault(node, set()).add((name, line))
    if not lines or not attributed:
        raise ValueError("empty coverage or no attributable contexts")
    return lines, attributed, blank


def compare(
    root: Path,
    full_path: Path,
    core_path: Path,
    full: dict[str, str],
    core: dict[str, str],
) -> dict[str, Any]:
    if not core or not set(core) <= set(full):
        raise ValueError("core population not a nonempty reference subset")
    mismatches = [node for node in core if core[node] != full[node]]
    if mismatches:
        raise ValueError(f"shared node outcome mismatch: {len(mismatches)}")
    full_lines, full_attr, full_blank = read_coverage(full_path, root, set(full))
    core_lines, core_attr, core_blank = read_coverage(core_path, root, set(core))
    lost = {
        name: sorted(lines - core_lines.get(name, set()))
        for name, lines in full_lines.items()
        if lines - core_lines.get(name, set())
    }
    new = {
        name: sorted(lines - full_lines.get(name, set()))
        for name, lines in core_lines.items()
        if lines - full_lines.get(name, set())
    }
    ownership: Counter[tuple[str, int]] = Counter(
        line for lines in full_attr.values() for line in lines
    )
    unique = {
        node: sum(ownership[line] == 1 for line in lines)
        for node, lines in full_attr.items()
    }
    deferred = set(full) - set(core)
    return {
        "schema": "dutchbay.whale.coverage-comparison.v1",
        "claim_boundary": "executed line union only; no oracle, branch, numerical, bankability or release qualification",
        "full_nodes": len(full),
        "core_nodes": len(core),
        "deferred_nodes": len(deferred),
        "full_passed": sum(v == "passed" for v in full.values()),
        "core_passed": sum(v == "passed" for v in core.values()),
        "full_files": len(full_lines),
        "core_files": len(core_lines),
        "full_executed_lines": sum(map(len, full_lines.values())),
        "core_executed_lines": sum(map(len, core_lines.values())),
        "full_unattributed_context_lines": full_blank,
        "core_unattributed_context_lines": core_blank,
        "full_nodes_without_attribution": len(set(full) - set(full_attr)),
        "deferred_nodes_without_attribution": len(deferred - set(full_attr)),
        "deferred_nodes_with_unique_attributed_lines": {
            node: unique[node]
            for node in sorted(deferred & set(unique))
            if unique[node]
        },
        "lost_lines": lost,
        "new_lines": new,
        "equal_measured_file_set": set(full_lines) == set(core_lines),
        "equal_executed_line_union": not lost
        and not new
        and set(full_lines) == set(core_lines),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--full-coverage", type=Path, required=True)
    parser.add_argument("--core-coverage", type=Path, required=True)
    parser.add_argument("--full-collection", type=Path, required=True)
    parser.add_argument("--core-collection", type=Path, required=True)
    parser.add_argument("--full-junit", type=Path, nargs="+", required=True)
    parser.add_argument("--core-junit", type=Path, nargs="+", required=True)
    parser.add_argument("--comparison-report", type=Path, required=True)
    args = parser.parse_args()
    full = validate_outcomes(read_nodes(args.full_collection), args.full_junit)
    core = validate_outcomes(read_nodes(args.core_collection), args.core_junit)
    report = compare(args.root, args.full_coverage, args.core_coverage, full, core)
    args.comparison_report.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"Full {len(full)}, core {len(core)}; executed line union equal: {report['equal_executed_line_union']}"
    )


if __name__ == "__main__":
    main()
