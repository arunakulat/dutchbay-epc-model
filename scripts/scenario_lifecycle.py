#!/usr/bin/env python3
"""Plan or apply scenario YAML deletion with explicit owner approval (#2541).

    python scripts/scenario_lifecycle.py plan --scenarios a.yaml,b.yaml --out plan.json
    python scripts/scenario_lifecycle.py plan --request deletion.request.json
    python scripts/scenario_lifecycle.py apply --plan plan.json --approve DELETE-xxxxxxxx

Never deletes protected canonical scenarios or origin/main by itself.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.scenario_lifecycle import (  # noqa: E402
    DeletionPlan,
    ScenarioLifecycleError,
    apply_scenario_deletion,
    format_deletion_plan_markdown,
    plan_scenario_deletion,
)


def _plan_from_args(args: argparse.Namespace) -> DeletionPlan:
    files: List[str] = []
    if args.request:
        payload = json.loads(Path(args.request).read_text(encoding="utf-8"))
        files = list(payload.get("scenario_files") or [])
        if payload.get("scenario_range"):
            start, end = payload["scenario_range"]
            order = list(payload.get("scenario_order") or [])
            if start in order and end in order:
                i, j = order.index(start), order.index(end)
                if i > j:
                    i, j = j, i
                files.extend(order[i : j + 1])
    if args.scenarios:
        files.extend(s.strip() for s in args.scenarios.split(",") if s.strip())
    return plan_scenario_deletion(files, repo_root=args.repo_root)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/scenario_lifecycle.py")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (default: checkout containing this script)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    plan_p = sub.add_parser("plan", help="build a deletion plan")
    plan_p.add_argument("--scenarios", help="comma-separated scenario file names")
    plan_p.add_argument(
        "--request",
        type=Path,
        help="JSON from the intake page (scenario_files and/or scenario_range)",
    )
    plan_p.add_argument("--out", type=Path, help="write plan JSON")
    plan_p.add_argument("--markdown", type=Path, help="write human-readable plan")

    apply_p = sub.add_parser("apply", help="execute an approved plan locally")
    apply_p.add_argument("--plan", type=Path, required=True)
    apply_p.add_argument(
        "--approve", required=True, help="approval token from the plan"
    )
    apply_p.add_argument(
        "--delete-remote-branches",
        action="store_true",
        help="also git push --delete for matched origin/* branches",
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            plan = _plan_from_args(args)
            text = format_deletion_plan_markdown(plan)
            print(text)
            if args.out:
                args.out.write_text(
                    json.dumps(plan.to_dict(), indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                print(args.out, file=sys.stderr)
            if args.markdown:
                args.markdown.write_text(text + "\n", encoding="utf-8")
            return 0
        payload = json.loads(args.plan.read_text(encoding="utf-8"))
        plan = DeletionPlan(
            repo_root=payload.get("repo_root", ""),
            scenario_files=tuple(payload.get("scenario_files") or ()),
            scenario_paths=tuple(payload.get("scenario_paths") or ()),
            protected_skip=tuple(payload.get("protected_skip") or ()),
            repository_references=tuple(payload.get("repository_references") or ()),
            shared_reference_blockers=tuple(
                payload.get("shared_reference_blockers") or ()
            ),
            worktrees=tuple(payload.get("worktrees") or ()),
            local_branches=tuple(payload.get("local_branches") or ()),
            remote_branches=tuple(payload.get("remote_branches") or ()),
            local_venvs=tuple(payload.get("local_venvs") or ()),
            bundle_dependents=tuple(payload.get("bundle_dependents") or ()),
            remote_main_note=str(payload.get("remote_main_note") or ""),
            approval_token=str(payload.get("approval_token") or ""),
        )
        actions = apply_scenario_deletion(
            plan,
            approval_token=args.approve,
            delete_remote_branches=args.delete_remote_branches,
        )
        for line in actions:
            print(line)
        return 0
    except (ScenarioLifecycleError, json.JSONDecodeError, OSError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
