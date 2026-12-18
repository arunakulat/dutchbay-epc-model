"""Produce private launch definition candidates, never install or activate them."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import stat
from pathlib import Path
from typing import Any

LABELS = tuple(
    "org.dutchbay." + name
    for name in (
        "steward-persist",
        "steward-backup",
        "steward-watchdog",
        "camp-ops-supervisor",
    )
)
COMMAND_KEYS = frozenset(("ProgramArguments", "WorkingDirectory"))
Json = dict[str, Any]


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, allow_nan=False, indent=2) + "\n"
    ).encode()


def canonical(path: Path) -> Path:
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("absolute canonical path required")
    return path


def pinned(path: Path, expected: str) -> bytes:
    canonical(path)
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_size > 1024 * 1024:
            raise ValueError("bounded regular input required")
        raw = f.read(1024 * 1024 + 1)
    if digest(raw) != expected or len(raw) != s.st_size:
        raise ValueError("input pin mismatch")
    return raw


def private_dir(path: Path) -> None:
    s = canonical(path).lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("owner-private directory required")


def write(path: Path, raw: bytes) -> None:
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())


def load_plist(raw: bytes, label: str) -> Json:
    data = plistlib.loads(raw)
    if not isinstance(data, dict) or data.get("Label") != label:
        raise ValueError("launch label mismatch")
    if "Program" in data:
        raise ValueError("alternate program override refused")
    return data


def controls(data: Json) -> Json:
    return {k: v for k, v in data.items() if k not in COMMAND_KEYS}


def command(data: Json, label: str) -> None:
    args = data.get("ProgramArguments")
    cwd = data.get("WorkingDirectory")
    if not isinstance(args, list) or not all(
        isinstance(x, str) and x and "\x00" not in x for x in args
    ):
        raise ValueError("invalid command arguments")
    if not isinstance(cwd, str):
        raise ValueError("working directory required")
    canonical(Path(cwd))
    if len(args) < 6 or args[1:4] != ["-E", "-s", "-B"]:
        raise ValueError("governed interpreter flags required")
    python = Path(args[0])
    if not python.is_absolute() or not python.is_file():
        raise ValueError("explicit interpreter required")
    if label == LABELS[0]:
        if (
            len(args) not in (13, 17)
            or args[4:7] != ["-m", "scripts.steward_persist", "--state-dir"]
            or args[8] != "--gh"
            or args[10:12] != ["run", "--expected-source"]
        ):
            raise ValueError("collector command contract mismatch")
        canonical(Path(args[7]))
        canonical(Path(args[9]))
        if len(args[12]) != 64 or any(c not in "0123456789abcdef" for c in args[12]):
            raise ValueError("collector source pin required")
        if len(args) == 17:
            # Optional #2606 semantic projection, steward_persist order.
            if args[13] != "--semantic-history" or args[15] != "--general-registry":
                raise ValueError("collector semantic projection contract mismatch")
            canonical(Path(args[14]))
            canonical(Path(args[16]))
            if Path(args[14]) == Path(args[16]):
                raise ValueError("semantic paths must be distinct")
    elif label in LABELS[1:3]:
        name = label.rsplit("-", 1)[-1]
        if (
            len(args) != 9
            or args[4:7] != ["-m", "scripts.steward_recovery", "--config"]
            or args[8] != name
        ):
            raise ValueError("maintenance command contract mismatch")
        canonical(Path(args[7]))
    else:
        if len(args) != 8 or args[5:] != [
            "health_only=true",
            "loop=false",
            "batch100=false",
        ]:
            raise ValueError("supervisor must be health-only, non-looping")
        canonical(Path(args[4]))
        if Path(args[4]).name != "camp_ops_supervisor.py":
            raise ValueError("supervisor entrypoint required")


def reconcile(label: str, old: Json, proposed: Json) -> tuple[Json, Json]:
    if (
        label not in LABELS
        or old.get("Label") != label
        or proposed.get("Label") != label
    ):
        raise ValueError("unexpected service label")
    if "Program" in old or "Program" in proposed:
        raise ValueError("alternate program override refused")
    if label == LABELS[3] and not (
        old.get("Disabled") is True
        and old.get("RunAtLoad") is False
        and old.get("KeepAlive") is False
    ):
        raise ValueError("disabled supervisor predecessor required")
    command(proposed, label)
    # The independently pinned installed definition is authoritative for *all*
    # non-command fields, including keys not known to this generator.
    candidate = controls(old) | {k: proposed[k] for k in COMMAND_KEYS}
    changed = sorted(
        k
        for k in controls(old).keys() | controls(proposed).keys()
        if old.get(k) != proposed.get(k) or (k in old) != (k in proposed)
    )
    if controls(candidate) != controls(old):
        raise ValueError("non-command parity failure")
    return candidate, {
        "label": label,
        "restored_control_keys": changed,
        "non_command_exact": True,
        "command_equal": all(old.get(k) == candidate[k] for k in COMMAND_KEYS),
        "activation_authorized": False,
    }


def generate(cfg: Json) -> Json:
    old, proposed = cfg["installed"], cfg["proposed"]
    if set(old) != set(LABELS) or set(proposed) != set(LABELS):
        raise ValueError("exact four-label census required")
    candidates: dict[str, bytes] = {}
    rows = []
    for label in LABELS:
        a = pinned(Path(old[label]["path"]), old[label]["sha256"])
        b = pinned(Path(proposed[label]["path"]), proposed[label]["sha256"])
        candidate, result = reconcile(label, load_plist(a, label), load_plist(b, label))
        raw = plistlib.dumps(candidate, sort_keys=True)
        candidates[label] = raw
        rows.append(
            result
            | {
                "predecessor_sha256": digest(a),
                "proposed_sha256": digest(b),
                "candidate_sha256": digest(raw),
            }
        )
    destination = canonical(Path(cfg["destination"]))
    private_dir(destination.parent)
    if any(
        (p / ".git").exists()
        or (p / "camp-ops-active-release.json").exists()
        or p.name == "LaunchAgents"
        for p in (destination, *destination.parents)
    ):
        raise ValueError(
            "output outside Git, LaunchAgents and adopted runtime required"
        )
    destination.mkdir(mode=0o700)
    for label, raw in candidates.items():
        write(destination / (label + ".plist"), raw)
    receipt = {
        "schema": "camp.launch.parity.v1",
        "status": "CANDIDATE_ONLY",
        "services": rows,
        "activation_authorized": False,
        "runtime_equivalence_certified": False,
    }
    write(destination / "parity-receipt.json", encode(receipt))
    fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return receipt


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True)
    args = parser.parse_args()
    private_dir(args.config.parent)
    if args.config.lstat().st_mode & 0o077:
        raise ValueError("private configuration required")
    result = generate(json.loads(pinned(args.config, args.config_sha256)))
    print(
        encode({"status": result["status"], "services": len(result["services"])})
        .decode()
        .strip()
    )


if __name__ == "__main__":
    main()
