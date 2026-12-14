"""Explicit STEWARD maintenance CLI. Never loads launchd or replaces live state."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from . import backup, launch, recovery, watchdog
from .config import Config


def main() -> int:
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("backup")
    w = sub.add_parser("watchdog")
    w.add_argument("--no-notify", action="store_true")
    s = sub.add_parser("stage")
    s.add_argument("--snapshot", required=True)
    s.add_argument("--manifest-sha256", required=True)
    s.add_argument("--checkpoint", required=True, type=Path)
    s.add_argument("--checkpoint-sha256", required=True)
    s.add_argument("--destination", required=True, type=Path)
    s.add_argument("--reserve-through", type=int)
    v = sub.add_parser("verify-stage")
    v.add_argument("--destination", required=True, type=Path)
    g = sub.add_parser("launch-templates")
    g.add_argument("--destination", required=True, type=Path)
    a = sub.add_parser("guard-candidate")
    a.add_argument("--destination", required=True, type=Path)
    a.add_argument("--plist-dir", required=True, type=Path)
    args = p.parse_args()
    cfg = Config.load(args.config)
    if args.command == "backup":
        return int(backup.run(cfg))
    if args.command == "watchdog":
        return watchdog.run(cfg, args.no_notify)
    if args.command == "stage":
        result = recovery.stage(
            cfg,
            args.snapshot,
            args.manifest_sha256,
            args.checkpoint,
            args.checkpoint_sha256,
            args.destination,
            args.reserve_through,
        )
        print(json.dumps(result))
    elif args.command == "verify-stage":
        print(json.dumps(recovery.verify_stage(args.destination)))
    elif args.command == "launch-templates":
        launch.generate(cfg, args.config, args.destination)
    elif args.command == "guard-candidate":
        print(json.dumps(launch.guard_candidate(cfg, args.destination, args.plist_dir)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
