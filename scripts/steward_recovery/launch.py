"""Generate existing launchd definitions and explicitly guard staged core files."""

from __future__ import annotations

import os
import plistlib
import pwd
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import backup, recovery
from .config import Config, fresh_dir, outside_git, path, private_dir

PREFIX = "org.dutchbay.steward-"


def semantic_args(cfg: Config) -> list[str]:
    """Collector projection arguments, in steward_persist.launch_agent order."""
    targets = cfg.semantic()
    if targets is None:
        return []
    return [
        "--semantic-history",
        str(targets[0]),
        "--general-registry",
        str(targets[1]),
    ]


def definitions(cfg: Config, config_file: Path) -> dict[str, dict[str, Any]]:
    python = [str(cfg.python), "-E", "-s", "-B"]
    base = {
        "RunAtLoad": True,
        "StandardErrorPath": "/dev/null",
        "StandardOutPath": "/dev/null",
    }
    collector = base | {
        "Label": PREFIX + "persist",
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "ExitTimeOut": 45,
        "WorkingDirectory": str(cfg.collector_checkout),
        "EnvironmentVariables": {
            "GH_PROMPT_DISABLED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        },
        "ProgramArguments": python
        + [
            "-m",
            "scripts.steward_persist",
            "--state-dir",
            str(cfg.journal_dir),
            "--gh",
            str(cfg.gh),
            "run",
            "--expected-source",
            cfg.collector_sha256,
        ]
        + semantic_args(cfg),
    }
    result: dict[str, dict[str, Any]] = {PREFIX + "persist": collector}
    for name, interval in (("backup", 900), ("watchdog", 180)):
        label = PREFIX + name
        result[label] = base | {
            "Label": label,
            "KeepAlive": False,
            "ProcessType": "Background",
            "StartInterval": interval,
            "WorkingDirectory": str(cfg.checkout),
            "ProgramArguments": python
            + ["-m", "scripts.steward_recovery", "--config", str(config_file), name],
        }
    return result


def generate(cfg: Config, config_file: Path, destination: Path) -> None:
    fresh_dir(destination)
    for label, data in definitions(cfg, config_file).items():
        p = destination / (label + ".plist")
        with p.open("xb") as stream:
            plistlib.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        p.chmod(0o600)
    backup.syncdir(destination)


def guard_present(p: Path, user: str) -> bool:
    if not p.exists() or p.is_symlink():
        return False
    result = subprocess.run(
        ["/bin/ls", "-lde", str(p)],
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    return any(
        line.strip().split(": ", 1)[-1] == f"user:{user} deny delete"
        for line in result.stdout.splitlines()
    )


def guard_candidate(cfg: Config, destination: Path, plist_dir: Path) -> dict[str, bool]:
    """Apply only to a verified staging candidate, not the live installation."""
    if sys.platform != "darwin":
        raise ValueError("macOS ACL required")
    path(str(destination))
    path(str(plist_dir))
    outside_git(destination)
    for root in (
        cfg.journal_dir,
        cfg.camp_dir,
        cfg.local_backup,
        cfg.external_backup,
        cfg.watchdog_dir,
        cfg.collector_plist.parent,
    ):
        if (
            destination == root
            or root in destination.parents
            or destination in root.parents
        ):
            raise ValueError("guard candidate overlaps operational state")
    private_dir(destination)
    private_dir(plist_dir)
    if plist_dir != destination / "launch":
        raise ValueError("launch templates must be within recovery candidate")
    record = recovery.verify_stage(destination)
    if record["status"] != "STAGED_NOT_ACTIVATED":
        raise ValueError("staging candidate required")
    journal = destination / "journal"
    private_dir(journal)
    plist = plist_dir / (PREFIX + "persist.plist")
    paths = (journal, journal / "events.sqlite3", journal / "epoch-bridge.json", plist)
    for p in paths:
        if p.is_symlink() or not p.exists() or p.stat().st_uid != os.getuid():
            raise ValueError("guard target custody mismatch")
    if (
        backup.identity(paths[1]) != record["new_identity"]
        or backup.digest(paths[1]) != record["journal_sha256"]
        or backup.digest(paths[2]) != record["bridge_sha256"]
    ):
        raise ValueError("candidate drift")
    if plistlib.loads(plist.read_bytes()).get("Label") != PREFIX + "persist":
        raise ValueError("collector label mismatch")
    user = pwd.getpwuid(os.getuid()).pw_name
    result = {}
    for p in paths:
        if not guard_present(p, user):
            subprocess.run(
                ["/bin/chmod", "+a", f"{user} deny delete", str(p)],
                check=True,
                timeout=5,
            )
        result[p.name] = guard_present(p, user)
        if not result[p.name]:
            raise ValueError("ACL readback failed")
    return result
