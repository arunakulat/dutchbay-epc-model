"""Internal, explicitly opted-in project accounting request and receipt CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from analytics.scenario_loader import load_scenario_config
from finance.project_accounting_bridge import run_request


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scenario", type=Path)
    p.add_argument("request", type=Path)
    p.add_argument("receipt", type=Path)
    args = p.parse_args()
    result = run_request(args.request.read_bytes(), load_scenario_config(args.scenario))
    with args.receipt.open("x", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
