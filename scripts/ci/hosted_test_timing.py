"""Hosted timing weights for pytest-split; never decide which tests are required."""

from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import math
import re
import statistics
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence, TypedDict, TypeVar

import pytest
from _pytest.junitxml import mangle_test_address

SCHEMA = "dutchbay.hosted-test-timing.v1"
#: Median of several hosted runs (#2183). Same weights format; adds the run list.
SCHEMA_MEDIAN = "dutchbay.hosted-test-timing.v2"
_T = TypeVar("_T")
_ROOT_BASEIDS = frozenset({"", "tests"})
_SCOPE_GROUP_PREFIX = "hx_"
_SCOPE_GROUP_SUFFIX_RE = re.compile(r"hx_[0-9a-f]{12}")


def node_key(nodeid: str) -> str:
    return hashlib.sha256(nodeid.encode("utf-8")).hexdigest()


def scope_group_tag(unit_key: str) -> str:
    """Return a deterministic ``xdist_group`` tag for a multi-item scoped unit."""
    return f"{_SCOPE_GROUP_PREFIX}{node_key(unit_key)[:12]}"


def strip_scope_group_suffix(name: str) -> str:
    """Strip a trailing ``@hx_<12hex>`` ``loadgroup`` suffix outside ``[...]``."""
    if name.rfind("@") > name.rfind("]"):
        base, suffix = name.rsplit("@", 1)
        if _SCOPE_GROUP_SUFFIX_RE.fullmatch(suffix):
            return base
    return name


def _explicit_xdist_groups(item: pytest.Item) -> list[str]:
    names: set[str] = set()
    for mark in item.iter_markers("xdist_group"):
        raw = mark.args[0] if len(mark.args) > 0 else mark.kwargs.get("name", "default")
        text = str(raw)
        if not _SCOPE_GROUP_SUFFIX_RE.fullmatch(text):
            names.add(text)
    return sorted(names)


def _canonical_nodeid(item: pytest.Item) -> str:
    raw = item.nodeid
    if any(True for _ in item.iter_markers("xdist_group")) and raw.rfind(
        "@"
    ) > raw.rfind("]"):
        return raw.rsplit("@", 1)[0]
    return strip_scope_group_suffix(raw)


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
    median_keys = expected | {"source_runs", "aggregate"}
    if not isinstance(raw, dict):
        raise ValueError("invalid hosted timing profile schema")
    if raw.get("schema") == SCHEMA_MEDIAN:
        runs = raw.get("source_runs") if set(raw) == median_keys else None
        if (
            raw.get("aggregate") != "median"
            or not isinstance(runs, list)
            or len(runs) < 2
            or any(type(r) is not int or r <= 0 for r in runs)
            or len(set(runs)) != len(runs)
            or raw.get("source_run") not in runs
        ):
            raise ValueError("invalid hosted timing profile schema")
    elif set(raw) != expected or raw["schema"] != SCHEMA:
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


def item_scope_unit(item: pytest.Item, *, canonical_id: str | None = None) -> str:
    """Return the atomic scheduling unit key for one collected test item.

    Tests that depend on a non-root ``module``, ``package``, or ``class`` fixture
    share a single scheduling unit so ``--hosted-scope-grouping`` keeps that
    fixture's consumers together on one shard and worker instead of re-executing
    the fixture across workers. Stateless tests stay individual items for
    fine-grained LPT balancing across both shards and intra-shard xdist workers.
    """
    cid = canonical_id if canonical_id is not None else _canonical_nodeid(item)
    fixtureinfo = getattr(item, "_fixtureinfo", None)
    name2fixturedefs = getattr(fixtureinfo, "name2fixturedefs", None) or {}
    file_path = cid.split("::", 1)[0]
    has_module_scope = False
    package_baseid: str | None = None
    has_class_scope = False

    for defs in name2fixturedefs.values():
        for fdef in defs:
            baseid = str(getattr(fdef, "baseid", "") or "")
            if baseid in _ROOT_BASEIDS:
                continue
            scope = str(getattr(fdef, "scope", "function"))
            if scope == "package":
                if package_baseid is None or len(baseid) < len(package_baseid):
                    package_baseid = baseid
            elif scope == "module":
                has_module_scope = True
            elif scope == "class":
                has_class_scope = True

    if package_baseid is not None:
        return f"package:{package_baseid}"
    if has_module_scope:
        return f"module:{file_path}"
    if has_class_scope:
        parts = cid.split("::")
        if len(parts) >= 3:
            return f"class:{parts[0]}::{parts[1]}"
        return f"module:{file_path}"
    explicit = _explicit_xdist_groups(item)
    if explicit:
        return f"xdist_group:{'_'.join(explicit)}"
    return f"item:{cid}"


def partition_units_least_duration(
    splits: int,
    items: Sequence[_T],
    nodeids: Sequence[str],
    unit_keys: Sequence[str],
    weights: Mapping[str, float],
) -> tuple[list[list[_T]], list[float]]:
    """Pack atomic scheduling units across ``splits`` shards using greedy LPT.

    Guarantees a deterministic, pairwise-disjoint complete partition of ``items``.
    Units within each shard are emitted in descending unit-weight (LPT) order so
    intra-shard ``xdist`` workers start heavy units first rather than stranding
    them at the shard tail, while preserving original collection order among
    members within each scoped unit.
    """
    if type(splits) is not int or splits < 1:
        raise ValueError("splits must be a positive integer")
    n = len(items)
    if len(nodeids) != n or len(unit_keys) != n:
        raise ValueError("items, nodeids, and unit_keys must have identical length")
    if len(set(nodeids)) != n:
        raise ValueError("duplicate collected node IDs")

    units: dict[str, list[tuple[int, _T, float]]] = defaultdict(list)
    for idx, (item, nodeid, ukey) in enumerate(
        zip(items, nodeids, unit_keys, strict=True)
    ):
        weight = weights.get(nodeid)
        if not _positive(weight):
            raise ValueError(f"missing or non-positive weight for {nodeid}")
        units[ukey].append((idx, item, float(weight)))  # type: ignore[arg-type]

    ordered_units = sorted(
        (
            (sum(entry[2] for entry in members), ukey, members)
            for ukey, members in units.items()
        ),
        key=lambda entry: (-entry[0], entry[1]),
    )

    heap: list[tuple[float, int]] = [(0.0, group_idx) for group_idx in range(splits)]
    heapq.heapify(heap)
    groups: list[list[_T]] = [[] for _ in range(splits)]
    totals: list[float] = [0.0 for _ in range(splits)]

    for unit_weight, _ukey, members in ordered_units:
        current_weight, group_idx = heapq.heappop(heap)
        new_weight = current_weight + unit_weight
        totals[group_idx] = new_weight
        groups[group_idx].extend(item for _idx, item, _w in members)
        heapq.heappush(heap, (new_weight, group_idx))

    if sum(len(group) for group in groups) != n:
        raise ValueError("partition item count mismatch")
    return groups, totals


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--hosted-timing-profile",
        type=Path,
        default=None,
        help="Overlay measured hosted scheduling weights without changing selection",
    )
    parser.addoption(
        "--hosted-scope-grouping",
        action="store_true",
        default=False,
        help=(
            "Pack module-, package-, and class-scoped fixture tests as atomic shard "
            "units without changing the overall test population"
        ),
    )


class _HostedScopeSplitPlugin:
    """Drop-in replacement for ``PytestSplitPlugin`` with scope-aware LPT packing.

    Registered in ``pytest_configure(trylast=True)`` only when
    ``--hosted-scope-grouping`` is enabled, replacing ``pytestsplitplugin`` at the
    exact ``pytest_collection_modifyitems(trylast=True)`` slot so marker-based
    deselections (e.g. ``tests/conftest.py`` qualification guards) run first and
    ``pytest-split`` never double-splits the shard.
    """

    def __init__(self, historical_durations: Mapping[str, float]) -> None:
        self.historical_durations = dict(historical_durations)

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        profile = config.getoption("--hosted-timing-profile")
        splits = config.getoption("splits")
        group = config.getoption("group")
        if (
            type(splits) is not int
            or type(group) is not int
            or splits < 1
            or group < 1
            or group > splits
        ):
            raise pytest.UsageError(
                "--hosted-scope-grouping requires valid --splits and --group options"
            )

        canonical_by_item = {id(item): _canonical_nodeid(item) for item in items}
        nodeids = [canonical_by_item[id(item)] for item in items]
        hits = 0
        if profile is not None:
            try:
                floor, hosted_weights = load_profile(profile)
                weights = effective_weights(
                    nodeids, self.historical_durations, floor, hosted_weights
                )
            except (OSError, ValueError) as exc:
                raise pytest.UsageError(
                    f"hosted timing profile rejected: {exc}"
                ) from exc
            hits = sum(node_key(nodeid) in hosted_weights for nodeid in nodeids)
        else:
            weights = effective_weights(nodeids, self.historical_durations, 0.05, {})

        reporter = config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None and profile is not None:
            reporter.write_line(
                f"Hosted timing overlay: {hits}/{len(nodeids)} explicit weights; remaining use historical/floor fallback"
            )

        unit_keys = [
            item_scope_unit(item, canonical_id=cid)
            for item, cid in zip(items, nodeids, strict=True)
        ]
        ukey_by_item = {
            id(item): ukey for item, ukey in zip(items, unit_keys, strict=True)
        }
        try:
            groups, totals = partition_units_least_duration(
                splits, items, nodeids, unit_keys, weights
            )
        except ValueError as exc:
            raise pytest.UsageError(f"hosted scope grouping rejected: {exc}") from exc

        selected = groups[group - 1]
        selected_item_ids = {id(item) for item in selected}
        deselected = [item for item in items if id(item) not in selected_item_ids]
        if len(selected) + len(deselected) != len(items):
            raise pytest.UsageError(
                "hosted scope grouping partition invariant violated"
            )

        selected_unit_counts = Counter(ukey_by_item[id(item)] for item in selected)
        is_loadgroup_worker = hasattr(config, "workerinput") and (
            config.getvalue("dist") == "loadgroup"
            or bool(getattr(config.option, "loadgroup", False))
        )
        for item in selected:
            ukey = ukey_by_item[id(item)]
            cid = canonical_by_item[id(item)]
            if not ukey.startswith("item:") and selected_unit_counts[ukey] > 1:
                tag = scope_group_tag(ukey)
                item.add_marker(pytest.mark.xdist_group(tag))
                if is_loadgroup_worker:
                    item._nodeid = f"{cid}@{tag}"
            elif is_loadgroup_worker and item.nodeid != cid:
                item._nodeid = cid

        items[:] = selected
        if deselected:
            config.hook.pytest_deselected(items=deselected)

        if reporter is not None:
            grouped_units = sum(
                1 for ukey in set(unit_keys) if not ukey.startswith("item:")
            )
            reporter.write_line(
                f"Hosted scope-aware split: group {group}/{splits}, "
                f"{len(selected)}/{len(nodeids)} items, "
                f"{grouped_units} scoped fixture unit(s), "
                f"estimated duration {totals[group - 1]:.2f}s"
            )


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    if not config.getoption("--hosted-scope-grouping"):
        return
    split = config.pluginmanager.get_plugin("pytestsplitplugin")
    if split is None or not isinstance(getattr(split, "cached_durations", None), dict):
        raise pytest.UsageError(
            "--hosted-scope-grouping requires the pinned pytest-split scheduler with valid --splits and --group options"
        )
    historical = dict(split.cached_durations)
    config.pluginmanager.unregister(name="pytestsplitplugin")
    config.pluginmanager.register(
        _HostedScopeSplitPlugin(historical), "hostedscopesplitplugin"
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if config.getoption("--hosted-scope-grouping"):
        return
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


class MedianTimingProfile(TimingProfile):
    source_runs: list[int]
    aggregate: str


def _identities(nodeids: list[str]) -> dict[tuple[str, str], str]:
    identities: dict[tuple[str, str], str] = {}
    for node in nodeids:
        parts = mangle_test_address(node)
        identity = (".".join(parts[:-1]), parts[-1])
        if identity in identities:
            raise ValueError("ambiguous JUnit identity")
        identities[identity] = node
    return identities


def _observe(
    identities: Mapping[tuple[str, str], str], reports: list[Path], *, exact: bool
) -> tuple[dict[str, float], int]:
    """Map JUnit testcases onto collected nodes.

    ``exact`` (the source run, whose tree is the profile's tree) refuses any unmatched
    identity. An older run in a median may name tests that were renamed or removed
    since; those are counted and ignored, never mapped to a different node.
    """
    observed: dict[str, float] = {}
    ignored = 0
    for report in reports:
        for item in ET.parse(report).iter("testcase"):
            classname = item.get("classname", "")
            raw_name = item.get("name", "")
            identity = (classname, raw_name)
            if identity not in identities:
                stripped = strip_scope_group_suffix(raw_name)
                if stripped != raw_name and (classname, stripped) in identities:
                    identity = (classname, stripped)
            if identity not in identities:
                # Pytest's collection-only import skip is repeated in every shard.
                if (
                    not identity[0]
                    and item.find("skipped") is not None
                    and item.find("failure") is None
                    and item.find("error") is None
                ):
                    continue
                if exact:
                    raise ValueError(f"unmatched JUnit identity: {identity!r}")
                ignored += 1
                continue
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
    return observed, ignored


def _check_inputs(
    nodeids: list[str], reports: list[Path], run: int, tree: str, floor: float
) -> None:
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


def build(
    nodeids: list[str], reports: list[Path], run: int, tree: str, floor: float
) -> TimingProfile:
    _check_inputs(nodeids, reports, run, tree, floor)
    observed, _ = _observe(_identities(nodeids), reports, exact=True)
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


def build_median(
    nodeids: list[str],
    reports: list[Path],
    run: int,
    tree: str,
    floor: float,
    extra_runs: list[tuple[int, list[Path]]],
) -> MedianTimingProfile:
    """Per-node median over the source run and older hosted runs (#2183).

    Hosted runners differ in speed by up to ~3x and a shard's tests share one runner,
    so a single run's timings carry that runner's speed. The source run (``run`` at
    ``tree``) must cover the whole collection exactly, as for :func:`build`; each
    older run contributes the nodes it observed, and the weight is the median over
    every run that observed the node.
    """
    _check_inputs(nodeids, reports, run, tree, floor)
    run_ids = [run] + [extra for extra, _ in extra_runs]
    if not extra_runs or len(set(run_ids)) != len(run_ids):
        raise ValueError("median needs distinct extra runs")
    identities = _identities(nodeids)
    source, _ = _observe(identities, reports, exact=True)
    if set(source) != set(nodeids):
        raise ValueError(f"incomplete timing population: {len(source)}/{len(nodeids)}")
    samples: dict[str, list[float]] = {
        node: [seconds] for node, seconds in source.items()
    }
    for extra, extra_reports in extra_runs:
        if (
            extra <= 0
            or not extra_reports
            or len(extra_reports) != len(set(extra_reports))
        ):
            raise ValueError("invalid extra run")
        observed, _ = _observe(identities, extra_reports, exact=False)
        if not observed:
            raise ValueError(f"extra run {extra} observed no collected node")
        for node, seconds in observed.items():
            samples[node].append(seconds)
    medians = {node: statistics.median(values) for node, values in samples.items()}
    weights = {
        node_key(node): round(seconds, 3)
        for node, seconds in medians.items()
        if seconds >= floor
    }
    if not weights:
        raise ValueError("no qualifying measured timings")
    return {
        "schema": SCHEMA_MEDIAN,
        "source_run": run,
        "source_tree": tree,
        "source_runs": sorted(run_ids),
        "aggregate": "median",
        "observed_nodes": len(source),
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
    parser.add_argument(
        "--median-run",
        nargs="+",
        action="append",
        default=[],
        metavar="RUN JUNIT",
        help="An older hosted run id followed by its JUnit reports; repeat per run. "
        "With any given, weights are the per-node median over all runs.",
    )
    args = parser.parse_args()
    nodes = [
        line
        for line in args.collection.read_text(encoding="utf-8").splitlines()
        if line.startswith("tests/") and "::" in line
    ]
    profile: TimingProfile
    if args.median_run:
        extra: list[tuple[int, list[Path]]] = []
        for group in args.median_run:
            if len(group) < 2 or not group[0].isdigit():
                parser.error("--median-run takes a run id and at least one JUnit file")
            extra.append((int(group[0]), [Path(p) for p in group[1:]]))
        profile = build_median(
            nodes, args.junit, args.run, args.tree, args.floor, extra
        )
    else:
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
