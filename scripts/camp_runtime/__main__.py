"""Explicit checkout CLI for candidate generation (never adoption)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import materialize, verify_candidate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        parser.error("scenario configuration must be an object")
    operation = verify_candidate if args.verify else materialize
    manifest = operation(config, args.destination)
    print(json.dumps({"status": manifest["status"], "files": len(manifest["files"])}))


if __name__ == "__main__":
    main()
