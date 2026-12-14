"""Offline, explicit reconstruction CLI. No service activation."""

import argparse
import os
import subprocess
from pathlib import Path

from . import (
    build_baseline,
    capture_export,
    encode,
    hydrate,
    obj,
    read,
    stage,
    suffix,
    sync_dir,
    verify_hydrated,
    verify_stage,
    write,
)


def main() -> None:
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "command",
        choices=(
            "capture",
            "baseline",
            "stage",
            "verify",
            "suffix",
            "hydrate",
            "verify-hydrated",
        ),
    )
    p.add_argument("--config", required=True, type=Path)
    p.add_argument("--config-sha256", required=True)
    a = p.parse_args()
    c = obj(read(a.config, a.config_sha256))
    if a.command == "capture":
        gh = Path(c["gh"])
        if not gh.is_absolute() or not gh.is_file():
            raise ValueError("explicit GitHub executable required")

        def api(path: str) -> object:
            import json

            q = subprocess.run(
                [str(gh), "api", "--method", "GET", path],
                capture_output=True,
                check=True,
                timeout=30,
            )
            return json.loads(q.stdout)

        result = capture_export(c["repo"], c["trackers"], api, Path(c["destination"]))
    elif a.command == "baseline":
        result = build_baseline(
            Path(c["public_export"]),
            c["public_sha"],
            Path(c["restricted_export"]),
            c["restricted_sha"],
            c["public"],
            c["restricted"],
            Path(c["destination"]),
        )
    elif a.command == "stage":
        result = stage(
            Path(c["local"]),
            Path(c["external"]),
            c["manifest_sha"],
            Path(c["baseline"]),
            c["baseline_sha"],
            Path(c["index"]),
            c["index_sha"],
            c["public"],
            c["restricted"],
            Path(c["destination"]),
        )
    elif a.command == "hydrate":
        result = hydrate(
            Path(c["reconstruction"]),
            c["reconstruction_sha"],
            Path(c["runtime"]),
            c["runtime_sha"],
        )
    elif a.command == "verify-hydrated":
        result = verify_hydrated(Path(c["runtime"]), c["receipt_sha"])
    elif a.command == "verify":
        result = verify_stage(Path(c["destination"]), c["receipt_sha"])
    else:
        result = suffix(
            obj(read(Path(c["prior"]), c["prior_sha"])),
            c["verified_tip"],
            obj(read(Path(c["observed"]), c["observed_sha"])),
            c["public"],
        )
        from . import fresh

        dest = Path(c["destination"])
        fresh(dest)
        write(dest / "suffix-evidence.json", encode(result))
        sync_dir(dest)
    # No source text or private identifiers on stdout.
    print(encode({"status": result["status"]}).decode().strip())


if __name__ == "__main__":
    main()
