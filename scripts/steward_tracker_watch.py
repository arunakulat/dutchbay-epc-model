"""Bounded supervised tracker URL watch; no writes or command execution from comments.

Exit 0: change detected; 3: window exhausted; 2: query/input error;
130: interrupted. A result is a prompt to reconcile, never authority.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

if not TYPE_CHECKING and __package__:
    from . import tracker_lineage as _lineage
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import tracker_lineage as _lineage

REPO = "arunakulat/dutchbay-epc-model"
#: Every tracker in config/trackers.json, predecessors included (#2541 roll-over).
TRACKERS = _lineage.load_registry().all_trackers()
INTERVAL_SECONDS = 30.0  # arch01: operational tracker poll interval (seconds)
QUERY_TIMEOUT_SECONDS = 20.0  # arch01: operational GitHub API query timeout (seconds)
MAX_CYCLES = 120  # arch01: operational tracker watch max poll cycles

Snapshot = dict[int, str]


def _validate_url(issue: int, url: str) -> str:
    if issue not in TRACKERS or not re.fullmatch(
        rf"https://github\.com/{REPO}/issues/{issue}#issuecomment-[1-9][0-9]*",
        url,
    ):
        raise ValueError(f"invalid or empty latest-comment URL for #{issue}")
    return url


def latest(issue: int) -> str:
    """Read only the current latest-comment URL with a bounded gh invocation."""
    if issue not in TRACKERS:
        raise ValueError("unexpected tracker")
    result = subprocess.run(
        [
            "gh",
            "issue",
            "view",
            str(issue),
            "--repo",
            REPO,
            "--json",
            "comments",
            "--jq",
            '.comments[-1].url // ""',
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=QUERY_TIMEOUT_SECONDS,
    )
    return _validate_url(issue, result.stdout.strip())


def snapshot(read: Callable[[int], str] = latest) -> Snapshot:
    """Read each tracker concurrently; never treat partial reads as unchanged."""
    with ThreadPoolExecutor(max_workers=len(TRACKERS)) as pool:
        return dict(
            zip(
                TRACKERS,
                pool.map(read, TRACKERS),
                strict=True,
            )
        )


def changed(baseline: Snapshot, current: Snapshot) -> list[dict[str, int | str]]:
    """Report all changed anchors from a completed poll, in stable tracker order."""
    if set(baseline) != set(TRACKERS) or set(current) != set(TRACKERS):
        raise ValueError("incomplete tracker snapshot")
    return [
        {"issue": issue, "previous": baseline[issue], "current": current[issue]}
        for issue in TRACKERS
        if baseline[issue] != current[issue]
    ]


def _emit(event: str, payload: object) -> None:
    print(json.dumps({"event": event, "data": payload}, sort_keys=True), flush=True)


def watch(
    cycles: int,
    *,
    read: Callable[[int], str] = latest,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    emit: Callable[[str, object], None] = _emit,
) -> int:
    """Watch one supervised window, without drift from serial query durations."""
    if type(cycles) is not int or not 1 <= cycles <= MAX_CYCLES:
        raise ValueError(f"cycles must be 1..{MAX_CYCLES}")
    baseline = snapshot(read)
    emit("BASELINE", baseline)
    deadline = clock() + INTERVAL_SECONDS
    for _ in range(cycles):
        sleep(max(0.0, deadline - clock()))
        current = snapshot(read)
        delta = changed(baseline, current)
        if delta:
            emit("CHANGE", delta)
            return 0
        emit("UNCHANGED", current)
        # No catch-up burst if the process was paused beyond the next slot.
        deadline += INTERVAL_SECONDS
        now = clock()
        if now >= deadline:
            deadline = now + INTERVAL_SECONDS
    emit("SUPERVISED_WINDOW_COMPLETE", baseline)
    return 3


def _interrupt(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; signal handling belongs here, not in importable code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cycles", type=int, default=1, help="1..120 polls after baseline"
    )
    args = parser.parse_args(argv)
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        return watch(args.cycles)
    except KeyboardInterrupt:
        _emit("INTERRUPTED", "Reconcile last observed anchors before resuming.")
        return 130
    except (ValueError, OSError, subprocess.SubprocessError):
        # Do not print raw gh stderr, which may contain sensitive context.
        _emit("STOP", "Tracker state not established; reconcile before resuming.")
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.exit(main())
