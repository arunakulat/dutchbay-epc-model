"""Qualify only the executed experimental cohort against retained hosted reference.

Reference artifacts are historical evidence, not a substitute for new test execution.
No result from this utility grants merge, oracle-equivalence, or release authority.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hosted_test_timing import node_key
    from whale_cohort import (
        F5,
        LANES,
        MANIFEST,
        load_manifest,
        partition,
        population_digest,
        require_claim,
    )
    from whale_coverage_qualification import (
        read_coverage,
        read_nodes,
        validate_outcomes,
    )
else:
    from scripts.ci.hosted_test_timing import node_key
    from scripts.ci.whale_cohort import (
        F5,
        LANES,
        MANIFEST,
        load_manifest,
        partition,
        population_digest,
        require_claim,
    )
    from scripts.ci.whale_coverage_qualification import (
        read_coverage,
        read_nodes,
        validate_outcomes,
    )


def differences(
    reference: dict[str, set[int]], actual: dict[str, set[int]]
) -> dict[str, list[int]]:
    return {
        name: sorted(lines - actual.get(name, set()))
        for name, lines in reference.items()
        if lines - actual.get(name, set())
    }


def shared_outcome_mismatches(
    reference: dict[str, str], actual: dict[str, str]
) -> list[str]:
    return sorted(n for n in actual if n in reference and actual[n] != reference[n])


def current_outcomes(
    manifest: dict[str, Any], candidate: Path
) -> tuple[dict[str, str], dict[str, dict[str, int]]]:
    """Reconcile every fresh JUnit identity against its exact shard assignment."""
    current_nodes = read_nodes(candidate / "current-collection.txt")
    lanes = partition(current_nodes, manifest)
    current: dict[str, str] = {}
    lane_counts: dict[str, dict[str, int]] = {}
    outcomes: dict[str, str]
    for lane in LANES:
        reports = sorted(candidate.glob(f"cohort-{lane}-*.xml"))
        if len(reports) != (8 if lane == "engineering" else 1):
            raise ValueError(f"incomplete {lane} artifacts")
        if lane == "engineering":
            outcomes = {}
            for i, keys in enumerate(manifest["engineering_shards"], start=1):
                key_set = set(keys)
                selected = sorted(n for n in lanes[lane] if node_key(n) in key_set)
                shard_outcomes = validate_outcomes(
                    selected, [candidate / f"cohort-engineering-{i}.xml"]
                )
                if outcomes.keys() & shard_outcomes.keys():
                    raise ValueError("duplicate outcome across engineering shards")
                outcomes.update(shard_outcomes)
            if set(outcomes) != lanes[lane]:
                raise ValueError("incomplete engineering population")
        else:
            outcomes = validate_outcomes(sorted(lanes[lane]), reports)
        if current.keys() & outcomes.keys():
            raise ValueError("duplicate outcome across lanes")
        current.update(outcomes)
        lane_counts[lane] = {
            "collected": len(outcomes),
            "passed": sum(x == "passed" for x in outcomes.values()),
            "skipped": sum(x == "skipped" for x in outcomes.values()),
        }
    if current[F5] != "passed":
        raise ValueError("candidate F5 not passed")
    return current, lane_counts


def timing_summary(root: Path, candidate: Path) -> dict[str, Any]:
    """Fresh measurements only: do not compare stale historical line coordinates."""
    manifest = load_manifest(root / MANIFEST)
    require_claim(manifest, timing_only=True)
    current, lane_counts = current_outcomes(manifest, candidate)
    coverage = json.loads((candidate / "cohort-coverage.json").read_text())
    total = coverage["totals"]
    return {
        "schema": "dutchbay.whale.timing-observed.v1",
        "claim": "timing calibration only; no historical coverage comparison or merge authority",
        "lanes": lane_counts,
        "current_population": len(current),
        "actual_statement_count": total["num_statements"],
        "actual_coverage_pct": total["percent_covered"],
    }


def reconcile(root: Path, reference: Path, candidate: Path) -> dict[str, Any]:
    manifest = load_manifest(root / MANIFEST)
    require_claim(manifest, timing_only=False)
    full_cov, core_cov = reference / ".coverage.full", reference / ".coverage.core"
    for path, key in (
        (full_cov, "reference_coverage_sha256"),
        (core_cov, "reference_core_coverage_sha256"),
    ):
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest[key]:
            raise ValueError(f"reference artifact digest mismatch: {path.name}")
    full_nodes = read_nodes(reference / "full-collection.txt")
    core_nodes = read_nodes(reference / "core-collection.txt")
    if (
        population_digest(full_nodes) != manifest["reference_population_sha256"]
        or population_digest(core_nodes) != manifest["reference_core_population_sha256"]
        or not set(core_nodes) <= set(full_nodes)
        or F5 not in full_nodes
        or F5 in core_nodes
    ):
        raise ValueError("reference population mismatch")
    full_reports = sorted(reference.glob("comparison-full-*.xml"))
    if len(full_reports) != 8:
        raise ValueError("eight reference JUnit artifacts required")
    reference_outcomes = validate_outcomes(full_nodes, full_reports)
    if reference_outcomes[F5] != "passed":
        raise ValueError("reference F5 was not passed")
    current, lane_counts = current_outcomes(manifest, candidate)
    mismatches = shared_outcome_mismatches(reference_outcomes, current)
    if mismatches:
        raise ValueError(f"shared outcome mismatch: {len(mismatches)} nodes")
    if current[F5] != "passed":
        raise ValueError("candidate F5 not passed")
    full_lines, full_attr, _ = read_coverage(full_cov, root, set(full_nodes))
    target, _, _ = read_coverage(core_cov, root, set(core_nodes))
    for filename, line in full_attr[F5]:
        target.setdefault(filename, set()).add(line)
    actual, attr, blank = read_coverage(
        candidate / ".coverage.cohort", root, set(current)
    )
    coverage = json.loads((candidate / "cohort-coverage.json").read_text())
    total = coverage["totals"]
    statement_count = total["num_statements"]
    result: dict[str, Any] = {
        "schema": "dutchbay.whale.cohort-observed.v1",
        "claim": "experimental line coverage and shared outcomes only; not merge or oracle authority",
        "reference_head": manifest["reference_head"],
        "reference_run": manifest["reference_run"],
        "lanes": lane_counts,
        "current_population": len(current),
        "shared_reference_nodes": len(set(current) & set(reference_outcomes)),
        "new_nodes": len(set(current) - set(reference_outcomes)),
        "shared_outcome_mismatches": mismatches,
        "actual_statement_count": statement_count,
        "reference_statement_count": manifest["reference_statement_count"],
        "same_denominator": statement_count == manifest["reference_statement_count"],
        "actual_coverage_pct": total["percent_covered"],
        "lost_vs_restored_core": differences(target, actual),
        "new_vs_restored_core": differences(actual, target),
        "lost_vs_full_reference": differences(full_lines, actual),
        "unattributed_context_lines": blank,
        "nodes_without_attribution": len(set(current) - set(attr)),
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--reference-artifacts", type=Path)
    parser.add_argument("--timing-only", action="store_true")
    parser.add_argument("--candidate-artifacts", type=Path, required=True)
    parser.add_argument("--comparison-report", type=Path, required=True)
    args = parser.parse_args()
    if args.timing_only:
        if args.reference_artifacts is not None:
            parser.error(
                "timing-only mode cannot accept historical reference artifacts"
            )
        report = timing_summary(args.root, args.candidate_artifacts)
    else:
        if args.reference_artifacts is None:
            parser.error("reference artifacts required for historical reconciliation")
        report = reconcile(
            args.root, args.reference_artifacts, args.candidate_artifacts
        )
    args.comparison_report.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )
    if args.timing_only:
        print(
            f"Timing-only cohort {report['current_population']} nodes: "
            f"{report['actual_coverage_pct']:.2f}% measured coverage; no historical comparison"
        )
        return
    print(
        f"Experimental cohort {report['current_population']} nodes: "
        f"{report['actual_coverage_pct']:.2f}% coverage; "
        f"same denominator: {report['same_denominator']}"
    )
    if not report["same_denominator"]:
        raise SystemExit("coverage denominator drift; qualification refused")
    if report["lost_vs_restored_core"]:
        raise SystemExit("restored core line loss; qualification refused")


if __name__ == "__main__":
    main()
