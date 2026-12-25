#!/usr/bin/env python3
"""Render the original values review page, record a review, or try its changes (#2541).

    python scripts/value_review.py render --out values.html
    python scripts/value_review.py build review.json --out review_record.json
    python scripts/value_review.py apply review_record.json --out trial.json

``apply`` tries the requested changes on a copy of the example plan and reports which ones
it accepts. A project's own values are changed with ``scripts/run_intake.py propose``.

The values come from a joint plan builder, ``module:function`` returning
``(config, plan)``. The default is the committed synthetic ANN-C fixture; ``build``
rebuilds the same inventory so a review of different values is refused.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import Any, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.value_review import (  # noqa: E402
    ValueReviewError,
    build_inventory,
    build_review_record,
    render_review_html,
)
from analytics.value_review_apply import PROJECT_NOTE, try_review  # noqa: E402

DEFAULT_PLAN = "tests.analytics.test_ann_c_joint_mc_2249:case"


def _plan(spec: str) -> Tuple[Any, Any]:
    module, _, name = spec.partition(":")
    if not module or not name:
        raise ValueReviewError("--plan must be module:function")
    config, plan = getattr(importlib.import_module(module), name)()
    return config, plan


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/value_review.py")
    parser.add_argument("--plan", default=DEFAULT_PLAN, help="module:function")
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render", help="write the review page")
    render.add_argument("--out", type=Path, required=True)
    build = sub.add_parser("build", help="record a filled-in review")
    build.add_argument("submission", type=Path)
    build.add_argument("--out", type=Path, required=True)
    trial = sub.add_parser(
        "apply", help="try the requested changes on a copy of the example plan"
    )
    trial.add_argument("record", type=Path)
    trial.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        config, plan = _plan(args.plan)
        inventory = build_inventory(plan, config)
        if args.command == "render":
            args.out.write_text(render_review_html(inventory), encoding="utf-8")
            print(args.out)
            return 0
        if args.command == "apply":
            reviewed = json.loads(args.record.read_text(encoding="utf-8"))
            result = try_review(plan, config, reviewed, inventory)
            text = json.dumps(result, indent=2, sort_keys=True) + "\n"
            args.out.write_text(text, encoding="utf-8")
            print(args.out)
            print(json.dumps(result["counts"], sort_keys=True))
            print(PROJECT_NOTE)
            return 0
        submission = json.loads(args.submission.read_text(encoding="utf-8"))
        record = build_review_record(submission, inventory)
    except (ValueReviewError, json.JSONDecodeError, OSError, ImportError) as exc:
        parser.exit(2, f"error: {exc}\n")
    args.out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(args.out)
    summary = {
        k: v
        for k, v in record["summary"].items()
        if k not in {"groups", "needs_change"}
    }
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
