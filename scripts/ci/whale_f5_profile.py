"""Opt-in wall-time profiling of the actual F5 test, with no reused results."""

from __future__ import annotations

import functools
import json
import time
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator
from unittest.mock import patch

import pytest

if TYPE_CHECKING:
    from whale_cohort import F5
else:
    from scripts.ci.whale_cohort import F5


def timed_call(
    name: str, function: Callable[..., Any], records: list[dict[str, Any]]
) -> Callable[..., Any]:
    @functools.wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        passed = False
        try:
            result = function(*args, **kwargs)
            passed = True
            return result
        finally:
            records.append(
                {
                    "phase": name,
                    "elapsed_seconds": time.perf_counter() - start,
                    "returned": passed,
                }
            )

    return wrapped


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    if item.nodeid != F5:
        yield
        return
    from analytics.finance import f5_exit_evidence

    names = (
        "_gate_1_baseline_canon_invariance",
        "_gate_2_monthly_cascade_and_lag",
        "_gate_3_quarterly_sculpting_and_bridge",
        "_gate_4_cross_feature_parity",
        "_gate_5_negative_controls",
        "_gate_6_f5_authority_and_open_gates",
        "_evaluate_full",
        "_audit_sculpted_variant",
        "recomputed_p90_downside",
    )
    records: list[dict[str, Any]] = []
    started = time.perf_counter()
    with ExitStack() as stack:
        for name in names:
            original = getattr(f5_exit_evidence, name)
            stack.enter_context(
                patch.object(
                    f5_exit_evidence, name, timed_call(name, original, records)
                )
            )
        try:
            yield
        finally:
            Path("whale-f5-timing.json").write_text(
                json.dumps(
                    {
                        "nodeid": item.nodeid,
                        "elapsed_seconds": time.perf_counter() - started,
                        "calls": records,
                        "claim": "inclusive timings; nested calls overlap; all live evaluations unchanged",
                    },
                    indent=2,
                )
                + "\n"
            )
