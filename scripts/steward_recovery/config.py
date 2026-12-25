"""Explicit private configuration and path custody for STEWARD maintenance."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BACKUP_SOURCE_SHA256 = (
    "ead620ae3a2afb939664d2bd4c27918d6e3a5fa98e4c0f1a4ff7dd3446c7cbd5"
)
WATCHDOG_SOURCE_SHA256 = (
    "c9c0a9525de387c294f5e3b6e387514a95124b443ba06579a751bdf7dc37406a"
)


def path(value: Any) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("explicit absolute path required")
    p = Path(value)
    if not p.is_absolute() or p != p.resolve():
        raise ValueError("canonical absolute non-symlink path required")
    return p


def program(value: Any) -> Path:
    """A program that may itself be a link, in a folder that is not reached by one.

    A package manager removes a tool's versioned folder at an upgrade. Its link stays.
    """
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("explicit absolute path required")
    p = Path(value)
    # A relative folder never equals its resolved form, so it is refused here too.
    if p.name in ("", ".", "..") or p.parent != p.parent.resolve():
        raise ValueError("canonical absolute program folder required")
    return p


def private_dir(p: Path) -> None:
    if p.is_symlink() or not p.is_dir() or p != p.resolve():
        raise ValueError("existing canonical directory required")
    if p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077:
        raise ValueError("owner-only directory required")


def outside_git(p: Path) -> None:
    if any((a / ".git").exists() for a in (p, *p.parents)):
        raise ValueError("generated material must remain outside Git")


def fresh_dir(p: Path) -> None:
    path(str(p))
    outside_git(p)
    private_dir(p.parent)
    p.mkdir(mode=0o700)


OPTIONAL = ("semantic_history", "semantic_registry")


def semantic_targets(
    raw: dict[str, Any], p: dict[str, Path], state: list[Path], dbs: list[Path]
) -> dict[str, Path]:
    """Validate the optional collector projection targets (both or neither).

    The history database is CAMP's own ``historical-work.sqlite3`` directly in
    ``camp_dir``; the general registry is a separate private file outside Git,
    every state root and every inbox/dispatch database.
    """
    given = [k for k in OPTIONAL if raw.get(k) is not None]
    if not given:
        return {}
    if len(given) != len(OPTIONAL):
        raise ValueError("semantic projection needs both history and registry")
    history = path(raw["semantic_history"])
    registry = path(raw["semantic_registry"])
    if history.parent != p["camp_dir"] or history.suffix != ".sqlite3":
        raise ValueError("semantic history must be a CAMP database in camp_dir")
    if registry.suffix != ".sqlite3" or registry in (history, *dbs):
        raise ValueError("independent semantic registry path required")
    if any(registry == a or a in registry.parents for a in state):
        raise ValueError("semantic registry must stay outside state roots")
    outside_git(registry)
    return {"semantic_history": history, "semantic_registry": registry}


@dataclass(frozen=True)
class Config:
    journal_dir: Path
    camp_dir: Path
    dispatch_db: Path
    general_inbox: Path
    restricted_inbox: Path
    local_backup: Path
    external_mount: Path
    external_backup: Path
    watchdog_dir: Path
    volume_uuid: str
    tracker_ids: tuple[int, ...]
    roles: tuple[str, ...]
    monitor_after: int
    collector_plist: Path
    python: Path
    checkout: Path
    collector_checkout: Path
    collector_sha256: str
    gh: Path
    # Optional #2606 post-commit semantic projection: both or neither.
    semantic_history: Path | None = None
    semantic_registry: Path | None = None
    # Permanent ID of the journal's own volume; absent keeps device numbers strict.
    journal_volume_uuid: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Config:
        fields = set(cls.__dataclass_fields__)
        if not fields - {*OPTIONAL, "journal_volume_uuid"} <= set(raw) <= fields:
            raise ValueError("missing or unknown configuration fields")
        paths = (
            "journal_dir",
            "camp_dir",
            "dispatch_db",
            "general_inbox",
            "restricted_inbox",
            "local_backup",
            "external_mount",
            "external_backup",
            "watchdog_dir",
            "collector_plist",
            "checkout",
            "collector_checkout",
        )
        p = {k: path(raw[k]) for k in paths}
        p["gh"] = program(raw["gh"])
        launcher = Path(raw["python"])
        if (
            not launcher.is_absolute()
            or launcher.parent != launcher.parent.resolve()
            or launcher.name in ("", ".", "..")
            or not launcher.is_file()
        ):
            raise ValueError("explicit venv Python launcher required")
        p["python"] = launcher
        ids = raw["tracker_ids"]
        roles = raw["roles"]
        if (
            not isinstance(ids, list)
            or len(ids) < 3
            or any(type(x) is not int or x <= 0 for x in ids)
            or len(set(ids)) != len(ids)
        ):
            # Three or more: #1353 hit GitHub's comment cap and #2541 continues it.
            raise ValueError("three or more distinct public tracker IDs required")
        if (
            not isinstance(roles, list)
            or not roles
            or any(
                not isinstance(x, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", x)
                for x in roles
            )
            or len(set(roles)) != len(roles)
        ):
            raise ValueError("invalid recipient roles")
        if type(raw["monitor_after"]) is not int or raw["monitor_after"] < 0:
            raise ValueError("invalid monitor watermark")
        for key, pattern in (
            ("volume_uuid", r"[0-9A-Fa-f-]{36}"),
            ("collector_sha256", r"[0-9a-f]{64}"),
        ):
            if not isinstance(raw[key], str) or not re.fullmatch(pattern, raw[key]):
                raise ValueError("invalid " + key)
        journal_volume = raw.get("journal_volume_uuid")
        if journal_volume is not None and (
            not isinstance(journal_volume, str)
            or not re.fullmatch(r"[0-9A-Fa-f-]{36}", journal_volume)
        ):
            raise ValueError("invalid journal_volume_uuid")
        if p["external_backup"].parent != p["external_mount"]:
            raise ValueError("external backup must be directly on designated mount")
        # No overlapping writable roots or sources beneath a backup/watchdog root.
        state = [
            p[k]
            for k in (
                "journal_dir",
                "camp_dir",
                "local_backup",
                "external_backup",
                "watchdog_dir",
            )
        ]
        if any(
            a == b or a in b.parents or b in a.parents
            for i, a in enumerate(state)
            for b in state[i + 1 :]
        ):
            raise ValueError("state roots must be disjoint")
        dbs = [p[k] for k in ("dispatch_db", "general_inbox", "restricted_inbox")]
        if len(set(dbs)) != 3 or any(
            x == a or a in x.parents for x in dbs for a in state
        ):
            raise ValueError("independent database paths required")
        for k in (
            "local_backup",
            "external_backup",
            "watchdog_dir",
            "journal_dir",
            "camp_dir",
        ):
            outside_git(p[k])
        semantic = semantic_targets(raw, p, state, dbs)
        return cls(
            **p,
            **semantic,
            volume_uuid=raw["volume_uuid"].upper(),
            journal_volume_uuid=journal_volume and journal_volume.upper(),
            tracker_ids=tuple(ids),
            roles=tuple(roles),
            monitor_after=raw["monitor_after"],
            collector_sha256=raw["collector_sha256"],
        )

    def semantic(self) -> tuple[Path, Path] | None:
        if self.semantic_history is None or self.semantic_registry is None:
            return None
        return self.semantic_history, self.semantic_registry

    @classmethod
    def load(cls, config: Path) -> Config:
        path(str(config))
        if config.stat().st_uid != os.getuid() or config.stat().st_mode & 0o077:
            raise ValueError("private config required")
        outside_git(config)
        return cls.from_dict(json.loads(config.read_bytes()))
