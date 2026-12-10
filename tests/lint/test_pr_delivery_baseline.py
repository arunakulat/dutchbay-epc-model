"""Tests for the four-week PR delivery baseline script (#1419). No network."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

from scripts import pr_delivery_baseline as b

START = datetime(2026, 11, 9, tzinfo=timezone.utc)
END = datetime(2026, 12, 7, tzinfo=timezone.utc)


def _capture(
    number: int = 1,
    author: str = "arunakulat",
    created: str = "2026-11-10T00:00:00Z",
    merged: str = "2026-11-10T10:00:00Z",
    **extra: Any,
) -> Dict[str, Any]:
    cap: Dict[str, Any] = {
        "pull": {
            "number": number,
            "title": f"PR {number}",
            "user": {"login": author},
            "created_at": created,
            "merged_at": merged,
            "head": {"sha": "h2"},
        },
        "reviews": [],
        "timeline": [],
        "commits": [],
    }
    cap.update(extra)
    return cap


def test_percentile_matches_linear_interpolation() -> None:
    assert b.percentile([], 0.5) is None
    assert b.percentile([5.0], 0.9) == 5.0
    assert b.percentile([1, 2, 3, 4], 0.5) == 2.5
    assert b.percentile(list(range(1, 11)), 0.9) == pytest.approx(9.1)


def test_default_window_is_four_complete_weeks() -> None:
    start, end = b.default_window(datetime(2026, 12, 10, 15, 30, tzinfo=timezone.utc))
    assert (start, end) == (START, END)
    assert end.weekday() == 0
    # On a Monday the current week has not started, so it ends at that midnight.
    _, end2 = b.default_window(datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc))
    assert end2 == END


def test_lead_time_and_reviews() -> None:
    cap = _capture(
        reviews=[
            {
                "state": "COMMENTED",
                "commit_id": "h1",
                "submitted_at": "2026-11-10T02:00:00Z",
            },
            {
                "state": "APPROVED",
                "commit_id": "h2",
                "submitted_at": "2026-11-10T08:00:00Z",
            },
            {"state": "PENDING", "commit_id": "h2"},
        ]
    )
    m = b.pr_metrics(cap)
    assert m["lead_time_hours"] == 10.0
    assert m["ready_to_merge_hours"] == 10.0  # never a draft: ready at creation
    assert m["opened_as_draft"] is False
    assert m["formal_reviews"] == 2
    assert m["reviewed_heads"] == 2
    assert m["gate_catches"] is None


def test_ready_to_merge_uses_last_ready_event_before_merge() -> None:
    cap = _capture(
        timeline=[
            {"event": "ready_for_review", "created_at": "2026-11-10T02:00:00Z"},
            {"event": "convert_to_draft", "created_at": "2026-11-10T03:00:00Z"},
            {"event": "ready_for_review", "created_at": "2026-11-10T06:00:00Z"},
        ]
    )
    m = b.pr_metrics(cap)
    assert m["lead_time_hours"] == 10.0
    assert m["ready_to_merge_hours"] == 4.0
    assert m["opened_as_draft"] is True


def test_rework_proxies_count_only_after_first_review() -> None:
    cap = _capture(
        reviews=[
            {
                "state": "COMMENTED",
                "commit_id": "h1",
                "submitted_at": "2026-11-10T03:00:00Z",
            }
        ],
        timeline=[
            {"event": "head_ref_force_pushed", "created_at": "2026-11-10T01:00:00Z"},
            {"event": "head_ref_force_pushed", "created_at": "2026-11-10T04:00:00Z"},
            {"event": "commented", "created_at": "2026-11-10T05:00:00Z"},
        ],
        commits=[
            {"sha": "h1", "commit": {"committer": {"date": "2026-11-10T00:30:00Z"}}},
            {"sha": "h2", "commit": {"committer": {"date": "2026-11-10T04:30:00Z"}}},
        ],
    )
    m = b.pr_metrics(cap)
    assert m["force_pushes"] == 2
    assert m["force_pushes_after_first_review"] == 1
    assert m["commits_after_first_review"] == 1


def test_no_review_means_no_post_review_rework() -> None:
    cap = _capture(
        timeline=[
            {"event": "head_ref_force_pushed", "created_at": "2026-11-10T04:00:00Z"}
        ]
    )
    m = b.pr_metrics(cap)
    assert m["force_pushes"] == 1
    assert m["force_pushes_after_first_review"] == 0


def test_gate_catch_needs_earlier_failure_and_head_success() -> None:
    cap = _capture(
        check_runs={
            "h1": [
                {"name": "Code Quality", "conclusion": "failure"},
                {"name": "Grid Study", "conclusion": "failure"},
                {"name": "Docs", "conclusion": "failure"},
            ],
            "h2": [
                {"name": "Code Quality", "conclusion": "success"},
                {"name": "Grid Study", "conclusion": "failure"},
            ],
        }
    )
    # Grid Study is still red on the head, Docs never ran there: neither counts.
    assert b.pr_metrics(cap)["gate_catches"] == ["Code Quality"]


def test_summarise_splits_cohorts_and_weeks() -> None:
    caps = [
        _capture(1, merged="2026-11-10T10:00:00Z"),
        _capture(2, author="dependabot[bot]", merged="2026-11-12T00:00:00Z"),
        _capture(
            3,
            merged="2026-11-20T04:00:00Z",
            created="2026-11-20T00:00:00Z",
            check_runs={},
        ),
    ]
    s = b.summarise((b.pr_metrics(c) for c in caps), START, END)
    assert s["merged_prs"] == 3
    assert s["lead_time_hours"]["dependabot"]["n"] == 1
    assert s["lead_time_hours"]["other"]["n"] == 2
    assert s["ready_to_merge_hours"]["all"]["n"] == 3
    assert s["opened_as_draft"] == 0
    assert [w["merged"] for w in s["weeks"]] == [2, 1, 0, 0]
    assert s["weeks"][3]["median_lead_time_hours"] is None
    assert s["gate_catch_proxy"] == {
        "prs_checked": 1,
        "prs_with_catch": 0,
        "by_check": {},
    }
    md = b.render_markdown(s)
    assert "Merged PRs: **3**" in md
    assert "Ready-for-review to merge (0 PRs were opened as drafts" in md
    assert "| 2026-11-16 | 1 | 4.00 |" in md


def test_markdown_says_when_checks_were_not_collected() -> None:
    s = b.summarise([b.pr_metrics(_capture())], START, END)
    assert s["gate_catch_proxy"] is None
    assert "not collected" in b.render_markdown(s)


class _FakeGitHub:
    """Serves canned REST responses keyed by path prefix; records every call."""

    def __init__(self, routes: Dict[str, Any]) -> None:
        self.routes = routes
        self.calls: List[str] = []

    def __call__(self, path: str) -> Any:
        self.calls.append(path)
        for prefix, value in self.routes.items():
            if path.startswith(prefix):
                return value(path) if callable(value) else value
        raise AssertionError(f"unexpected path {path}")


def _routes() -> Dict[str, Any]:
    repo = "repos/o/r"

    def search(path: str) -> Dict[str, Any]:
        # One merged PR in the first week only; PR 9 merged outside the window.
        return (
            {"items": [{"number": 7}, {"number": 9}]}
            if "2026-11-09T00:00:00Z" in path
            else {"items": []}
        )

    pull7 = _capture(7)["pull"]
    pull9 = _capture(9, merged="2026-12-08T00:00:00Z")["pull"]
    return {
        "search/issues": search,
        f"{repo}/pulls/7/reviews": [],
        f"{repo}/pulls/7/commits": [
            {"sha": "h2", "commit": {"committer": {"date": "2026-11-10T01:00:00Z"}}}
        ],
        f"{repo}/pulls/7": pull7,
        f"{repo}/issues/7/timeline": [],
        f"{repo}/pulls/9/reviews": [],
        f"{repo}/pulls/9/commits": [],
        f"{repo}/pulls/9": pull9,
        f"{repo}/issues/9/timeline": [],
        f"{repo}/commits/h2/check-runs": {
            "check_runs": [{"name": "Tests", "conclusion": "success"}]
        },
    }


def test_collect_captures_and_replays(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakeGitHub(_routes())
    out = tmp_path / "baseline.json"
    cap_dir = tmp_path / "cap"
    rc = b.main(
        [
            "--repo",
            "o/r",
            "--start",
            "2026-11-09",
            "--end",
            "2026-12-07",
            "--with-checks",
            "--capture-dir",
            str(cap_dir),
            "--json",
            str(out),
        ],
        runner=fake,
    )
    assert rc == 0
    live = json.loads(out.read_text())
    assert live["merged_prs"] == 1  # PR 9 is dropped: merged after the window
    assert [p.name for p in cap_dir.iterdir()] == ["pr-7.json"]
    assert all(
        "per_page=100&page=" in c
        for c in fake.calls
        if "/pulls/7/" in c or "search" in c
    )
    assert (
        sum(1 for c in fake.calls if c.startswith("search/issues")) == 4
    )  # one per week
    first = capsys.readouterr().out

    # Offline replay reproduces the same numbers without touching the runner.
    def _no_network(path: str) -> Any:
        raise AssertionError("replay must not call GitHub")

    rc = b.main(
        [
            "--start",
            "2026-11-09",
            "--end",
            "2026-12-07",
            "--replay",
            str(cap_dir),
            "--json",
            str(out),
        ],
        runner=_no_network,
    )
    assert rc == 0
    assert json.loads(out.read_text()) == live
    assert capsys.readouterr().out == first


def test_cli_rejects_half_window() -> None:
    with pytest.raises(SystemExit):
        b.main(["--start", "2026-11-09"], runner=lambda p: None)


def test_collect_resumes_from_existing_captures(tmp_path: Path) -> None:
    cap_dir = tmp_path / "cap"
    cap_dir.mkdir()
    saved = _capture(7, check_runs={})
    (cap_dir / "pr-7.json").write_text(json.dumps(saved))
    fake = _FakeGitHub(_routes())
    caps = b.collect(fake, "o/r", START, END, with_checks=True, capture_dir=cap_dir)
    assert [c["pull"]["number"] for c in caps] == [7]
    assert not any("/pulls/7" in c for c in fake.calls)  # PR 7 was not refetched
