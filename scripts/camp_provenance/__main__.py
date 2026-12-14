"""Generate private source-census and rollback evidence without activating anything."""

import argparse
import os
from pathlib import Path

from . import (
    encode,
    fresh,
    inventory,
    launch_parity,
    obj,
    read,
    rollback_bundle,
    sync_dir,
    verify_rollback,
    write,
)


def main() -> None:
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "command", choices=("inventory", "launch-parity", "rollback", "verify-rollback")
    )
    p.add_argument("--config", required=True, type=Path)
    p.add_argument("--config-sha256", required=True)
    args = p.parse_args()
    cfg = obj(read(args.config, args.config_sha256, private=True))
    if args.command == "inventory":
        result = inventory(cfg)
        dest = Path(cfg["destination"])
        fresh(dest)
        write(dest / "inventory.json", encode(result))
        sync_dir(dest)
    elif args.command == "launch-parity":
        result = launch_parity(
            read(Path(cfg["old"]), cfg["old_sha256"]),
            read(Path(cfg["proposed"]), cfg["proposed_sha256"]),
        )
        dest = Path(cfg["destination"])
        fresh(dest)
        write(dest / "launch-parity.json", encode(result))
        sync_dir(dest)
    elif args.command == "rollback":
        result = rollback_bundle(cfg["inputs"], Path(cfg["destination"]))
    else:
        result = verify_rollback(Path(cfg["destination"]), cfg["receipt_sha256"])
    print(encode({"status": result.get("status", "OBSERVED_ONLY")}).decode().strip())


if __name__ == "__main__":
    main()
