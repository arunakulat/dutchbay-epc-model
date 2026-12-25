#!/usr/bin/env python3
"""Render the scenario input form, or build a draft scenario from its submission (#2295).

    python scripts/scenario_form.py render --out form.html
    python scripts/scenario_form.py build submission.json --out-dir drafts/

A thin wrapper over :mod:`analytics.scenario_form`; the build step runs the scenario
builder's strict v14 validation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.scenario_builder import ScenarioBuilderError  # noqa: E402
from analytics.scenario_form import (  # noqa: E402
    ScenarioFormError,
    build_from_submission,
    render_form_html,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/scenario_form.py")
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render", help="write the HTML form")
    render.add_argument("--out", type=Path, required=True)
    build = sub.add_parser("build", help="build a draft scenario from a submission")
    build.add_argument("submission", type=Path)
    build.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "render":
        args.out.write_text(render_form_html(), encoding="utf-8")
        print(args.out)
        return 0
    try:
        submission = json.loads(args.submission.read_text(encoding="utf-8"))
        artifact = build_from_submission(submission)
    except (ScenarioFormError, ScenarioBuilderError, json.JSONDecodeError) as exc:
        parser.exit(2, f"error: {exc}\n")
    yaml_path, manifest_path = artifact.write_bundle(args.out_dir)
    print(yaml_path)
    print(manifest_path)
    for note in artifact.evidence_manifest.get("reader_notes", ()):
        print(f"NOTE: {note}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
