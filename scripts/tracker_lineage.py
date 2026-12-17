"""Tracker lineages and roll-over at a comment threshold (#2541, Role A).

The public trackers (roadmap, landings, messages) are named once, in
``config/trackers.json``, as lineages: each lists its issues oldest first, and the last
issue is the one new comments go to. Every issue ever listed stays a tracker, so STEWARD
keeps ingesting old ones and INTAKE-01 keeps accepting work items recorded on them.

The owner set the roll-over at 500 comments (17 Dec 2026): a reader catching up reads one
short tracker, and the full history stays queryable in the STEWARD journal. ``status``
reports each lineage's current tracker and whether it is due. ``roll --apply`` opens the
successor with pointers to every predecessor, posts a pointer on the predecessor and
appends the successor to ``config/trackers.json``; that file change then goes through a
pull request, like any other.

Standard library only: the INTAKE-01 CI check and the STEWARD LaunchAgents load it.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "config" / "trackers.json"
SCHEMA = "dutchbay.trackers.v1"
POINTER_MARK = "<!-- tracker-lineage -->"

Runner = Callable[[Sequence[str], str | None], Any]


class TrackerRegistryError(ValueError):
    """The tracker registry is malformed."""


@dataclass(frozen=True)
class Lineage:
    """One tracker lineage, issues oldest first."""

    name: str
    purpose: str
    intake: bool
    issues: tuple[int, ...]

    @property
    def current(self) -> int:
        return self.issues[-1]


@dataclass(frozen=True)
class Registry:
    repo: str
    roll_at_comments: int
    github_comment_cap: int
    lineages: tuple[Lineage, ...]

    def all_trackers(self) -> tuple[int, ...]:
        """Every tracker issue, ascending: all are ingested and watched."""
        return tuple(sorted(i for lin in self.lineages for i in lin.issues))

    def originals(self) -> tuple[int, ...]:
        """The first issue of each lineage, ascending."""
        return tuple(sorted(lin.issues[0] for lin in self.lineages))

    def intake_trackers(self) -> tuple[int, ...]:
        """Trackers that accept INTAKE-01 work items, newest first."""
        return tuple(
            i for lin in self.lineages if lin.intake for i in reversed(lin.issues)
        )

    def lineage(self, name: str) -> Lineage:
        for lin in self.lineages:
            if lin.name == name:
                return lin
        raise TrackerRegistryError(f"unknown tracker lineage {name!r}")


def _positive_int(value: Any, where: str) -> int:
    if type(value) is not int or value < 1:
        raise TrackerRegistryError(f"{where} must be a positive integer")
    return value


def parse_registry(raw: Any) -> Registry:
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise TrackerRegistryError(f"tracker registry schema must be {SCHEMA}")
    repo = raw.get("repo")
    if not isinstance(repo, str) or repo.count("/") != 1:
        raise TrackerRegistryError("repo must be owner/name")
    roll_at = _positive_int(raw.get("roll_at_comments"), "roll_at_comments")
    cap = _positive_int(raw.get("github_comment_cap"), "github_comment_cap")
    if roll_at >= cap:
        raise TrackerRegistryError("roll_at_comments must be below github_comment_cap")
    lineages_raw = raw.get("lineages")
    if not isinstance(lineages_raw, dict) or not lineages_raw:
        raise TrackerRegistryError("lineages must be a non-empty mapping")
    lineages = []
    seen: set[int] = set()
    for name, body in lineages_raw.items():
        if not isinstance(body, dict):
            raise TrackerRegistryError(f"lineage {name} must be a mapping")
        issues = body.get("issues")
        if not isinstance(issues, list) or not issues:
            raise TrackerRegistryError(f"lineage {name} needs issues")
        nums = tuple(_positive_int(i, f"{name}.issues") for i in issues)
        if list(nums) != sorted(nums) or len(set(nums)) != len(nums):
            raise TrackerRegistryError(
                f"lineage {name} issues must ascend, oldest first"
            )
        if seen & set(nums):
            raise TrackerRegistryError(
                f"lineage {name} repeats another lineage's issue"
            )
        seen |= set(nums)
        purpose = body.get("purpose")
        intake = body.get("intake")
        if not isinstance(purpose, str) or not purpose or type(intake) is not bool:
            raise TrackerRegistryError(f"lineage {name} needs purpose and intake")
        lineages.append(Lineage(name, purpose, intake, nums))
    if not any(lin.intake for lin in lineages):
        raise TrackerRegistryError("one lineage must accept intake")
    return Registry(repo, roll_at, cap, tuple(lineages))


def load_registry(path: Path | None = None) -> Registry:
    target = path or REGISTRY_PATH
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TrackerRegistryError(f"cannot read tracker registry {target}") from exc
    return parse_registry(raw)


# ---------------------------------------------------------------------------
# GitHub access (gh api, REST only; injectable for tests)
# ---------------------------------------------------------------------------


def gh_runner(args: Sequence[str], stdin: str | None = None) -> Any:
    result = subprocess.run(
        ["gh", "api", *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"gh api {args[0]} failed")
    return json.loads(result.stdout) if result.stdout.strip() else None


def status(registry: Registry, run: Runner = gh_runner) -> list[dict[str, Any]]:
    """Each lineage's current tracker, its comment count and whether it is due."""
    rows = []
    for lin in registry.lineages:
        issue = run([f"repos/{registry.repo}/issues/{lin.current}"], None)
        count = int(issue["comments"])
        rows.append(
            {
                "lineage": lin.name,
                "current": lin.current,
                "predecessors": list(lin.issues[:-1]),
                "comments": count,
                "roll_at": registry.roll_at_comments,
                "due": count >= registry.roll_at_comments,
                "left_before_cap": registry.github_comment_cap - count,
            }
        )
    return rows


def successor_title(title: str, predecessor: int) -> str:
    base = title.split(" (continued from #", 1)[0].rstrip()
    return f"{base} (continued from #{predecessor})"


def successor_body(lineage: Lineage, body: str) -> str:
    """Pointer header to every predecessor, then the predecessor's body."""
    if body.startswith(POINTER_MARK):
        body = body.split(f"{POINTER_MARK}\n\n", 1)[-1]
    chain = ", ".join(f"#{i}" for i in reversed(lineage.issues))
    header = (
        f"{POINTER_MARK}\n"
        f"Continues #{lineage.current}. Predecessors, newest first: {chain}. "
        "They stay open as history and are still ingested by STEWARD; ask STEWARD's "
        "journal what is done and what remains. New comments go here. Keep comments "
        "to short pointers.\n"
        f"{POINTER_MARK}\n\n"
    )
    return header + body


def predecessor_note(new: int) -> str:
    return (
        f"Continued at #{new}: post new comments there. This tracker stays open as "
        "history and STEWARD keeps ingesting it (roll-over at the configured comment "
        "threshold, config/trackers.json)."
    )


def roll(
    registry: Registry,
    name: str,
    *,
    apply: bool,
    force: bool = False,
    run: Runner = gh_runner,
    path: Path | None = None,
) -> dict[str, Any]:
    """Open the successor of lineage ``name`` (dry run unless ``apply``)."""
    lin = registry.lineage(name)
    repo = registry.repo
    prev = run([f"repos/{repo}/issues/{lin.current}"], None)
    count = int(prev["comments"])
    plan: dict[str, Any] = {
        "lineage": name,
        "predecessor": lin.current,
        "comments": count,
        "roll_at": registry.roll_at_comments,
        "due": count >= registry.roll_at_comments,
        "title": successor_title(str(prev["title"]), lin.current),
        "labels": [lbl["name"] for lbl in prev.get("labels", [])],
        "applied": False,
    }
    if not plan["due"] and not force:
        plan["skipped"] = "not due"
        return plan
    if not apply:
        return plan
    payload = {
        "title": plan["title"],
        "body": successor_body(lin, str(prev.get("body") or "")),
        "labels": plan["labels"],
    }
    created = run(
        ["-X", "POST", f"repos/{repo}/issues", "--input", "-"], json.dumps(payload)
    )
    new = int(created["number"])
    note = predecessor_note(new)
    run(
        ["-X", "POST", f"repos/{repo}/issues/{lin.current}/comments", "--input", "-"],
        json.dumps({"body": note}),
    )
    old_body = str(prev.get("body") or "")
    if not old_body.startswith(f"> {note}"):
        run(
            ["-X", "PATCH", f"repos/{repo}/issues/{lin.current}", "--input", "-"],
            json.dumps({"body": f"> {note}\n\n{old_body}"}),
        )
    append_successor(name, new, path)
    plan.update({"applied": True, "successor": new})
    return plan


def append_successor(name: str, new: int, path: Path | None = None) -> None:
    """Append ``new`` to lineage ``name`` in the registry file and re-validate it."""
    target = path or REGISTRY_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    raw["lineages"][name]["issues"].append(new)
    parse_registry(raw)
    target.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None, run: Runner = gh_runner) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--registry", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="print every tracker and each lineage's current one")
    sub.add_parser("status", help="comment counts and which lineages are due")
    roll_p = sub.add_parser("roll", help="open a lineage's successor tracker")
    roll_p.add_argument("lineage")
    roll_p.add_argument("--apply", action="store_true")
    roll_p.add_argument(
        "--force", action="store_true", help="roll before the threshold"
    )
    args = parser.parse_args(argv)
    try:
        registry = load_registry(args.registry)
        if args.command == "list":
            out: Any = {
                "all": list(registry.all_trackers()),
                "intake": list(registry.intake_trackers()),
                "current": {lin.name: lin.current for lin in registry.lineages},
            }
        elif args.command == "status":
            out = status(registry, run)
        else:
            out = roll(
                registry,
                args.lineage,
                apply=args.apply,
                force=args.force,
                run=run,
                path=args.registry,
            )
    except (TrackerRegistryError, RuntimeError, KeyError, ValueError) as exc:
        print(f"tracker_lineage: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2))
    if args.command == "status" and any(row["due"] for row in out):
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
