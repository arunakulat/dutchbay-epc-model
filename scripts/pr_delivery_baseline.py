"""Four-week pull-request delivery baseline from GitHub data (#1419, roadmap P2.2).

Computes, for the PRs merged in a UTC window (by default the last four complete
Monday-to-Monday weeks):

``lead time``
    Hours from PR creation to merge, and from ready-for-review to merge (the last
    ``ready_for_review`` timeline event before the merge; a PR never opened as a draft
    is ready at creation). Elapsed calendar time, waiting included; not active work or
    reviewer-hours.
``review rounds``
    Formal GitHub review submissions (``PENDING`` drafts excluded) and the number of
    distinct head commits those reviews were submitted against. Conversation-comment
    reviews (the independent lanes' public records) are not formal reviews and are
    not counted here; see "Limits".
``rework pushes`` (proxy)
    GitHub stopped reporting push dates on commits in 2023, so an exact push count is
    not available from the API. Two observable proxies are reported instead: force
    pushes (``head_ref_force_pushed`` timeline events) and commits on the PR whose
    committer date is after the first formal review. Both are lower bounds.
``gates that caught a defect`` (proxy)
    A check run that concluded ``failure`` on an earlier head of the PR, while a check
    run of the same name concluded ``success`` on the merged head. That is a gate that
    went red and was fixed before merge. It is a proxy: it also counts flaky checks
    that passed on a re-run against new commits, and it cannot see a defect a human
    reviewer caught. Only collected with ``--with-checks`` (one API call per commit).

Usage::

    python scripts/pr_delivery_baseline.py                       # last four weeks
    python scripts/pr_delivery_baseline.py --start 2026-11-09 --end 2026-12-07
    python scripts/pr_delivery_baseline.py --with-checks --capture-dir /tmp/cap
    python scripts/pr_delivery_baseline.py --replay /tmp/cap      # offline, no network

Re-running with the same ``--capture-dir`` reuses captures already written there, so an
interrupted collection resumes where it stopped.

Data comes from the GitHub REST API through ``gh api`` (search, pulls, reviews, issue
timeline, commits and, optionally, check runs). ``--capture-dir`` writes every raw
per-PR capture so the numbers can be reproduced offline with ``--replay``.

Limits
------
- The cohort is merged PRs only; open and closed-unmerged attempts are outside it.
- Author account (``dependabot[bot]`` versus others) is not a semantic work category.
- Percentiles use linear interpolation at ``(n - 1) * p``, the method of the
  2026-10-27 analyst draft on #1419, so the two can be compared.
- This script changes no gate, workflow or repository state. It only reads.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

DEFAULT_REPO = "arunakulat/dutchbay-epc-model"
BOT_AUTHORS = frozenset({"dependabot[bot]", "dependabot"})

#: ``runner(path)`` returns the decoded JSON of one ``gh api`` GET.
Runner = Callable[[str], Any]


# --------------------------------------------------------------------------- time


def parse_ts(value: str) -> datetime:
    """Parse a GitHub ISO-8601 timestamp (``...Z``) as an aware UTC datetime."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def default_window(now: datetime) -> tuple[datetime, datetime]:
    """The last four complete UTC weeks, Monday 00:00 to Monday 00:00."""
    now = now.astimezone(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = midnight - timedelta(days=midnight.weekday())
    return end - timedelta(weeks=4), end


def _day(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- stats


def percentile(values: Sequence[float], p: float) -> Optional[float]:
    """Linear interpolation at ``(n - 1) * p``; ``None`` for an empty sample."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(ordered[lo])
    return float(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo))


def describe(values: Sequence[float]) -> Dict[str, Optional[float]]:
    """Count, median, mean, P90 and max, rounded to two decimals."""

    def r(x: Optional[float]) -> Optional[float]:
        return None if x is None else round(x, 2)

    return {
        "n": len(values),
        "median": r(percentile(values, 0.5)),
        "mean": r(sum(values) / len(values)) if values else None,
        "p90": r(
            percentile(values, 0.9)  # arch01: 90th percentile quantile definition
        ),
        "max": r(max(values)) if values else None,
    }


# --------------------------------------------------------------------------- per PR


def pr_metrics(capture: Mapping[str, Any]) -> Dict[str, Any]:
    """Metrics for one PR from its raw capture (see :func:`capture_pr`)."""
    pr = capture["pull"]
    created = parse_ts(pr["created_at"])
    merged = parse_ts(pr["merged_at"])
    reviews = [r for r in capture.get("reviews", []) if r.get("state") != "PENDING"]
    review_times = sorted(
        parse_ts(r["submitted_at"]) for r in reviews if r.get("submitted_at")
    )
    first_review = review_times[0] if review_times else None

    timeline = capture.get("timeline", [])
    ready_events = sorted(
        parse_ts(e["created_at"])
        for e in timeline
        if e.get("event") == "ready_for_review"
        and e.get("created_at")
        and parse_ts(e["created_at"]) <= merged
    )
    ready = ready_events[-1] if ready_events else created
    force_pushes = [e for e in timeline if e.get("event") == "head_ref_force_pushed"]
    force_after_review = (
        sum(
            1
            for e in force_pushes
            if e.get("created_at") and parse_ts(e["created_at"]) > first_review
        )
        if first_review
        else 0
    )

    commits = capture.get("commits", [])
    commits_after_review = 0
    if first_review:
        for c in commits:
            when = ((c.get("commit") or {}).get("committer") or {}).get("date")
            if when and parse_ts(when) > first_review:
                commits_after_review += 1

    gate_catches = gate_catches_for(capture) if "check_runs" in capture else None
    return {
        "number": pr["number"],
        "title": pr.get("title", ""),
        "author": (pr.get("user") or {}).get("login", ""),
        "created_at": pr["created_at"],
        "merged_at": pr["merged_at"],
        "lead_time_hours": round((merged - created).total_seconds() / 3600.0, 4),
        "ready_to_merge_hours": round((merged - ready).total_seconds() / 3600.0, 4),
        "opened_as_draft": bool(ready_events),
        "formal_reviews": len(reviews),
        "reviewed_heads": len(
            {r.get("commit_id") for r in reviews if r.get("commit_id")}
        ),
        "commits": len(commits),
        "force_pushes": len(force_pushes),
        "force_pushes_after_first_review": force_after_review,
        "commits_after_first_review": commits_after_review,
        "gate_catches": gate_catches,
    }


def gate_catches_for(capture: Mapping[str, Any]) -> List[str]:
    """Check names that failed on an earlier head and succeeded on the merged head."""
    runs_by_sha: Mapping[str, List[Mapping[str, Any]]] = capture.get("check_runs", {})
    head = capture["pull"]["head"]["sha"]
    passed_on_head = {
        r["name"] for r in runs_by_sha.get(head, []) if r.get("conclusion") == "success"
    }
    failed_earlier = {
        r["name"]
        for sha, runs in runs_by_sha.items()
        if sha != head
        for r in runs
        if r.get("conclusion") == "failure"
    }
    return sorted(failed_earlier & passed_on_head)


# --------------------------------------------------------------------------- cohort


def summarise(
    metrics: Iterable[Mapping[str, Any]], start: datetime, end: datetime
) -> Dict[str, Any]:
    """Aggregate per-PR metrics into the baseline record."""
    rows = sorted(metrics, key=lambda m: m["merged_at"])
    bots = [m for m in rows if m["author"] in BOT_AUTHORS]
    others = [m for m in rows if m["author"] not in BOT_AUTHORS]

    weeks: List[Dict[str, Any]] = []
    cursor = start
    while cursor < end:
        nxt = min(cursor + timedelta(weeks=1), end)
        in_week = [m for m in rows if cursor <= parse_ts(m["merged_at"]) < nxt]
        weeks.append(
            {
                "week_start": cursor.strftime("%Y-%m-%d"),
                "merged": len(in_week),
                "median_lead_time_hours": describe(
                    [m["lead_time_hours"] for m in in_week]
                )["median"],
            }
        )
        cursor = nxt

    with_checks = [m for m in rows if m["gate_catches"] is not None]
    catches: Dict[str, int] = {}
    for m in with_checks:
        for name in m["gate_catches"]:
            catches[name] = catches.get(name, 0) + 1

    def lead(sample: Sequence[Mapping[str, Any]]) -> Dict[str, Optional[float]]:
        return describe([m["lead_time_hours"] for m in sample])

    def ready(sample: Sequence[Mapping[str, Any]]) -> Dict[str, Optional[float]]:
        return describe([m["ready_to_merge_hours"] for m in sample])

    return {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "merged_prs": len(rows),
        "lead_time_hours": {
            "all": lead(rows),
            "dependabot": lead(bots),
            "other": lead(others),
        },
        "ready_to_merge_hours": {
            "all": ready(rows),
            "dependabot": ready(bots),
            "other": ready(others),
        },
        "opened_as_draft": sum(1 for m in rows if m["opened_as_draft"]),
        "weeks": weeks,
        "review": {
            "prs_with_formal_review": sum(1 for m in rows if m["formal_reviews"]),
            "formal_reviews": sum(m["formal_reviews"] for m in rows),
            "prs_with_multiple_reviewed_heads": sum(
                1 for m in rows if m["reviewed_heads"] > 1
            ),
        },
        "rework_proxy": {
            "force_pushes": sum(m["force_pushes"] for m in rows),
            "prs_with_force_push": sum(1 for m in rows if m["force_pushes"]),
            "force_pushes_after_first_review": sum(
                m["force_pushes_after_first_review"] for m in rows
            ),
            "commits_after_first_review": sum(
                m["commits_after_first_review"] for m in rows
            ),
        },
        "gate_catch_proxy": (
            {
                "prs_checked": len(with_checks),
                "prs_with_catch": sum(1 for m in with_checks if m["gate_catches"]),
                "by_check": dict(
                    sorted(catches.items(), key=lambda kv: (-kv[1], kv[0]))
                ),
            }
            if with_checks
            else None
        ),
        "prs": list(rows),
    }


def render_markdown(summary: Mapping[str, Any]) -> str:
    """A short Markdown report suitable for an issue comment."""

    def fmt(x: Any) -> str:
        return "—" if x is None else f"{x:.2f}" if isinstance(x, float) else str(x)

    w = summary["window"]
    lines = [
        f"## PR delivery baseline, {w['start'][:10]} to {w['end'][:10]} (UTC, end exclusive)",
        "",
        f"Merged PRs: **{summary['merged_prs']}**. Generated by `scripts/pr_delivery_baseline.py`.",
        "",
        "| Cohort | PRs | Median lead time (h) | Mean (h) | P90 (h) | Max (h) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, key in (
        ("All", "all"),
        ("`dependabot`", "dependabot"),
        ("Other authors", "other"),
    ):
        d = summary["lead_time_hours"][key]
        lines.append(
            f"| {name} | {d['n']} | {fmt(d['median'])} | {fmt(d['mean'])} | {fmt(d['p90'])} | {fmt(d['max'])} |"
        )
    lines += [
        "",
        f"Ready-for-review to merge ({summary['opened_as_draft']} PRs were opened as "
        "drafts; the rest count from creation):",
        "",
        "| Cohort | PRs | Median (h) | Mean (h) | P90 (h) | Max (h) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, key in (
        ("All", "all"),
        ("`dependabot`", "dependabot"),
        ("Other authors", "other"),
    ):
        d = summary["ready_to_merge_hours"][key]
        lines.append(
            f"| {name} | {d['n']} | {fmt(d['median'])} | {fmt(d['mean'])} | {fmt(d['p90'])} | {fmt(d['max'])} |"
        )
    lines += [
        "",
        "| Week starting | Merged | Median lead time (h) |",
        "|---|---:|---:|",
    ]
    for wk in summary["weeks"]:
        lines.append(
            f"| {wk['week_start']} | {wk['merged']} | {fmt(wk['median_lead_time_hours'])} |"
        )
    rv = summary["review"]
    rw = summary["rework_proxy"]
    lines += [
        "",
        f"**Formal reviews:** {rv['formal_reviews']} across {rv['prs_with_formal_review']} PRs; "
        f"{rv['prs_with_multiple_reviewed_heads']} PRs had formal reviews on more than one head. "
        "Conversation-comment review records are not counted.",
        "",
        f"**Rework (proxy, lower bound):** {rw['force_pushes']} force pushes on "
        f"{rw['prs_with_force_push']} PRs ({rw['force_pushes_after_first_review']} after a first "
        f"formal review); {rw['commits_after_first_review']} commits dated after a first formal review.",
        "",
    ]
    gc = summary["gate_catch_proxy"]
    if gc is None:
        lines.append(
            "**Gates that caught a defect (proxy):** not collected (run with `--with-checks`)."
        )
    else:
        top = (
            ", ".join(f"{k} ({v})" for k, v in list(gc["by_check"].items())[:8])
            or "none"
        )
        lines.append(
            f"**Gates that caught a defect (proxy):** {gc['prs_with_catch']} of {gc['prs_checked']} PRs had a "
            f"check fail on an earlier head and pass on the merged head. Most frequent: {top}."
        )
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- fetch


def gh_runner(path: str) -> Any:
    """GET ``path`` through ``gh api`` and decode the JSON."""
    out = subprocess.run(
        ["gh", "api", "-H", "Accept: application/vnd.github+json", path],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(out.stdout)


def _paged(runner: Runner, path: str, key: Optional[str] = None) -> List[Any]:
    """Collect every page of a list endpoint (``per_page=100``, explicit page numbers)."""
    sep = "&" if "?" in path else "?"
    items: List[Any] = []
    page = 1
    while True:
        data = runner(f"{path}{sep}per_page=100&page={page}")
        batch = data.get(key, []) if key else data
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def merged_pr_numbers(
    runner: Runner, repo: str, start: datetime, end: datetime
) -> List[int]:
    """Numbers of PRs merged in ``[start, end)``, via issue search (one query per week).

    Search returns at most 1,000 results per query, so the window is split by week.
    """
    numbers: set[int] = set()
    cursor = start
    while cursor < end:
        nxt = min(cursor + timedelta(weeks=1), end)
        last = nxt - timedelta(seconds=1)
        q = (
            f"repo:{repo}+is:pr+is:merged+merged:"
            f"{cursor.strftime('%Y-%m-%dT%H:%M:%SZ')}..{last.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        )
        for item in _paged(runner, f"search/issues?q={q}", key="items"):
            numbers.add(int(item["number"]))
        cursor = nxt
    return sorted(numbers)


def capture_pr(
    runner: Runner, repo: str, number: int, with_checks: bool
) -> Dict[str, Any]:
    """Raw REST capture for one PR."""
    base = f"repos/{repo}"
    capture: Dict[str, Any] = {
        "pull": runner(f"{base}/pulls/{number}"),
        "reviews": _paged(runner, f"{base}/pulls/{number}/reviews"),
        "timeline": _paged(runner, f"{base}/issues/{number}/timeline"),
        "commits": _paged(runner, f"{base}/pulls/{number}/commits"),
    }
    if with_checks:
        shas = {c["sha"] for c in capture["commits"]} | {capture["pull"]["head"]["sha"]}
        capture["check_runs"] = {
            sha: _paged(runner, f"{base}/commits/{sha}/check-runs", key="check_runs")
            for sha in sorted(shas)
        }
    return capture


def load_captures(directory: Path) -> List[Dict[str, Any]]:
    return [json.loads(p.read_text()) for p in sorted(directory.glob("pr-*.json"))]


def collect(
    runner: Runner,
    repo: str,
    start: datetime,
    end: datetime,
    *,
    with_checks: bool = False,
    capture_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    captures = []
    for number in merged_pr_numbers(runner, repo, start, end):
        saved = capture_dir / f"pr-{number}.json" if capture_dir is not None else None
        if saved is not None and saved.exists():
            # Resume: reuse a capture an interrupted run already wrote.
            cached = json.loads(saved.read_text())
            if not with_checks or "check_runs" in cached:
                captures.append(cached)
                continue
        cap = capture_pr(runner, repo, number, with_checks)
        merged_at = cap["pull"].get("merged_at")
        if not merged_at or not (start <= parse_ts(merged_at) < end):
            continue
        captures.append(cap)
        if capture_dir is not None:
            capture_dir.mkdir(parents=True, exist_ok=True)
            (capture_dir / f"pr-{number}.json").write_text(
                json.dumps(cap, sort_keys=True)
            )
    return captures


# --------------------------------------------------------------------------- CLI


def main(argv: Optional[Sequence[str]] = None, runner: Runner = gh_runner) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--start", help="UTC date YYYY-MM-DD (inclusive)")
    parser.add_argument("--end", help="UTC date YYYY-MM-DD (exclusive)")
    parser.add_argument(
        "--with-checks", action="store_true", help="collect check runs per commit"
    )
    parser.add_argument(
        "--capture-dir", type=Path, help="write raw per-PR captures here"
    )
    parser.add_argument(
        "--replay", type=Path, help="read captures from here instead of GitHub"
    )
    parser.add_argument("--json", type=Path, help="write the full baseline JSON here")
    args = parser.parse_args(argv)

    if bool(args.start) != bool(args.end):
        parser.error("--start and --end go together")
    if args.start:
        start, end = _day(args.start), _day(args.end)
    else:
        start, end = default_window(datetime.now(timezone.utc))
    if end <= start:
        parser.error("--end must be after --start")

    if args.replay:
        captures = [
            c
            for c in load_captures(args.replay)
            if c["pull"].get("merged_at")
            and start <= parse_ts(c["pull"]["merged_at"]) < end
        ]
    else:
        captures = collect(
            runner,
            args.repo,
            start,
            end,
            with_checks=args.with_checks,
            capture_dir=args.capture_dir,
        )

    summary = summarise((pr_metrics(c) for c in captures), start, end)
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    sys.stdout.write(render_markdown(summary))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())
