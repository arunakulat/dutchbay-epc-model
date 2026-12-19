#!/usr/bin/env python3
"""Render the run intake page, or build an intake record from its submission (#2541).

    python scripts/run_intake.py render --out intake.html [--scenario-dir scenarios]
    python scripts/run_intake.py build submission.json --out record.json

A thin wrapper over :mod:`analytics.run_intake`. ``build`` reads the scenario the
submission names (from ``--scenario-dir``) so ``from_scenario`` answers are checked
against it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.run_intake import (  # noqa: E402
    SCENARIO_DIR,
    RunIntakeError,
    build_intake_record,
    list_scenarios,
    render_intake_html,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/run_intake.py")
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render", help="write the intake page")
    render.add_argument("--out", type=Path, required=True)
    render.add_argument("--scenario-dir", type=Path, default=SCENARIO_DIR)
    render.add_argument("--selected", default=None, help="scenario file to preselect")
    serve = sub.add_parser(
        "serve",
        help="run the guided intake assistant (wizard UI + scenario cleanup buttons)",
    )
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--scenario-dir", type=Path, default=SCENARIO_DIR)
    serve.add_argument("--selected", default=None)
    serve.add_argument("--open", action="store_true", help="open the default browser")
    build = sub.add_parser("build", help="build an intake record from a submission")
    build.add_argument("submission", type=Path)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--scenario-dir", type=Path, default=SCENARIO_DIR)
    args = parser.parse_args(argv)
    try:
        if args.command == "render":
            page = render_intake_html(
                scenarios=list_scenarios(args.scenario_dir), selected=args.selected
            )
            args.out.write_text(page, encoding="utf-8")
            print(args.out)
            return 0
        if args.command == "serve":
            from analytics.run_intake_server import serve_intake

            serve_intake(
                host=args.host,
                port=args.port,
                selected=args.selected,
                scenario_dir=args.scenario_dir,
                open_browser=args.open,
            )
            return 0
        submission = json.loads(args.submission.read_text(encoding="utf-8"))
        scenario = submission.get("scenario") if isinstance(submission, dict) else None
        config = None
        if isinstance(scenario, dict) and scenario.get("mode") == "existing":
            name = Path(str(scenario.get("file", ""))).name
            config = yaml.safe_load(
                (args.scenario_dir / name).read_text(encoding="utf-8")
            )
        record = build_intake_record(submission, scenario_config=config)
    except (RunIntakeError, json.JSONDecodeError, OSError, yaml.YAMLError) as exc:
        parser.exit(2, f"error: {exc}\n")
    args.out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(args.out)
    print(json.dumps(record["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
