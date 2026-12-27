"""Run the quick test set: a small set of tests for draft pull requests (#2041).

The full suite takes about half an hour on eight runners, so ``REVIEW-01`` runs it once,
after review. ``.github/workflows/quick-tests.yml`` runs this set on every push to a draft.
The set never decides what a merge needs: ``test-suite.yml`` still runs every test.

``quick_test_set.txt`` lists one test function per line, without parameters. Together the
listed tests reach every line of the measured packages that any test under the time limit
reaches. A test missing from the list is only left for the full suite. Two rules keep the
set useful between refreshes: every test in a file that the pull request changes also runs,
and a listed test that no longer exists is reported and does not fail the run.

Refresh the list from one coverage run that records which test reached which line::

    pytest tests --cov=finance --cov=analytics --cov=wind_resource --cov=api --cov=app \
        --cov=solar_resource --cov-context=test --cov-report=
    python -m scripts.ci.quick_test_set --coverage .coverage
"""

from __future__ import annotations

import argparse
import heapq
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

import pytest

if TYPE_CHECKING:
    from hosted_test_timing import load_profile, node_key
else:
    from scripts.ci.hosted_test_timing import load_profile, node_key

LIST_PATH = Path(__file__).with_name("quick_test_set.txt")
#: A test function with a case slower than this on a hosted runner is left to the full suite.
SLOW_SECONDS = 10.0  # arch01: CI runner threshold for splitting slow tests from quick set (seconds)


def test_function(nodeid: str) -> str:
    """The test function of a collected case: its node id without the parameters."""
    return nodeid.split("[", 1)[0]


def read_list(path: Path) -> set[str]:
    """The test functions named in ``path``; blank lines and ``#`` comments are skipped."""
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def smallest_cover(reached: Mapping[str, set[int]]) -> list[str]:
    """Tests that together reach every line in ``reached``, picked greedily.

    Each step takes the test that reaches the most lines not reached yet, and the first name
    in alphabetical order when two are equal, so the same input always gives the same list.
    """
    left: set[int] = set().union(*reached.values()) if reached else set()
    heap = [(-len(lines), name) for name, lines in reached.items()]
    heapq.heapify(heap)
    chosen: list[str] = []
    while left:
        _, name = heapq.heappop(heap)
        gain = len(reached[name] & left)
        if gain == 0:
            continue
        # The stored count may be out of date: put the test back unless it still leads.
        if heap and (-gain, name) > heap[0]:
            heapq.heappush(heap, (-gain, name))
            continue
        chosen.append(name)
        left -= reached[name]
    return sorted(chosen)


def reached_lines(
    coverage_file: Path, weights: Mapping[str, float]
) -> dict[str, set[int]]:
    """Lines each quick test function reached, from a ``--cov-context=test`` data file.

    A function with a case above ``SLOW_SECONDS`` is left out. So are lines that run when a
    module is imported, because every test reaches those.
    """
    from coverage import CoverageData

    data = CoverageData(basename=str(coverage_file))
    data.read()
    slow = {
        test_function(nodeid)
        for nodeid in (_nodeid(context) for context in data.measured_contexts())
        if weights.get(node_key(nodeid), 0.0) > SLOW_SECONDS
    }
    reached: dict[str, set[int]] = {}
    number = 0
    for source in sorted(data.measured_files()):
        for _, contexts in sorted(data.contexts_by_lineno(source).items()):
            if "" in contexts:
                continue
            number += 1
            for name in {test_function(_nodeid(context)) for context in contexts}:
                if name not in slow:
                    reached.setdefault(name, set()).add(number)
    return reached


def _nodeid(context: str) -> str:
    """The node id in a pytest-cov context such as ``tests/test_a.py::test_b|run``."""
    return context.rsplit("|", 1)[0]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--quick-set",
        type=Path,
        default=None,
        help="Run only the test functions that this file lists",
    )
    parser.addoption(
        "--quick-set-changed",
        type=Path,
        default=None,
        help="A file with one changed path per line; every test in those files also runs",
    )


class _QuickSet:
    """Deselects every test that is neither listed nor in a changed test file."""

    def __init__(self, listed: set[str], changed: set[str]) -> None:
        self.listed = listed
        self.changed = changed
        self.files = {name.split("::", 1)[0] for name in listed} | changed

    def pytest_ignore_collect(
        self, collection_path: Path, config: pytest.Config
    ) -> bool | None:
        """Skip a test file with nothing to run, so that it is not imported either."""
        if collection_path.suffix != ".py" or collection_path.name == "__init__.py":
            return None
        relative = collection_path.relative_to(config.rootpath).as_posix()
        return None if relative in self.files else True

    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        def wanted(item: pytest.Item) -> bool:
            return (
                test_function(item.nodeid) in self.listed
                or item.nodeid.split("::", 1)[0] in self.changed
            )

        missing = self.listed - {test_function(item.nodeid) for item in items}
        selected = [item for item in items if wanted(item)]
        config.hook.pytest_deselected(
            items=[item for item in items if not wanted(item)]
        )
        items[:] = selected
        reporter = config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(
                f"Quick set: {len(selected)} cases; {len(missing)} of {len(self.listed)} "
                "listed tests no longer exist"
            )


def pytest_configure(config: pytest.Config) -> None:
    path = config.getoption("--quick-set")
    if path is None:
        return
    changed_path = config.getoption("--quick-set-changed")
    config.pluginmanager.register(
        _QuickSet(read_list(path), read_list(changed_path) if changed_path else set()),
        "quicktestset",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--coverage", type=Path, required=True)
    parser.add_argument(
        "--hosted-timing-profile", type=Path, default=Path(".hosted_test_timing.json")
    )
    parser.add_argument("--output", type=Path, default=LIST_PATH)
    args = parser.parse_args()
    _, weights = load_profile(args.hosted_timing_profile)
    chosen = smallest_cover(reached_lines(args.coverage, weights))
    if not chosen:
        parser.error("the coverage file records no test contexts")
    header = (
        "# Written by scripts/ci/quick_test_set.py, which says how to refresh it.\n"
    )
    args.output.write_text(header + "\n".join(chosen) + "\n", encoding="utf-8")
    print(f"Quick set: {len(chosen)} test functions")


if __name__ == "__main__":
    main()
