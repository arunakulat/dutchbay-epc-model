#!/usr/bin/env python3
"""Report a scenario YAML's cross-field coherence checks (#2541, Role A).

    python scripts/scenario_coherence.py scenarios/dutchbay_lendercase_2025Q4.yaml [--out r.json]

Read-only. Exit 0 when every check passes or does not apply, 1 when any check holds,
2 when the file cannot be read. See :mod:`analytics.scenario_coherence`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.aep_reconciliation import with_study_figures  # noqa: E402
from analytics.loader.unique_keys import load_unique_yaml  # noqa: E402
from analytics.scenario_coherence import (  # noqa: E402
    CoherenceRulesError,
    coherence_report,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/scenario_coherence.py")
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        data = args.scenario.read_bytes()
        config = load_unique_yaml(data, args.scenario)
        if not isinstance(config, dict):
            raise ValueError("scenario must be a YAML mapping")
        report = coherence_report(with_study_figures(config))
    except (OSError, ValueError, yaml.YAMLError, CoherenceRulesError) as exc:
        print(f"scenario_coherence: {exc}", file=sys.stderr)
        return 2
    report["scenario"] = {
        "path": str(args.scenario),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 1 if report["status"] == "HOLD" else 0


if __name__ == "__main__":
    sys.exit(main())
