"""#2541 rollout: STEWARD recovery config/launch carry the #2606 projection."""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_launch_parity as parity
from scripts import steward_persist
from scripts.steward_recovery import launch
from scripts.steward_recovery.config import Config


def raw_config(p: Path) -> dict[str, Any]:
    for name in ("journal", "camp", "local", "mount", "mount/external", "watch"):
        (p / name).mkdir(mode=0o700, parents=True)
    (p / "inputs").mkdir(mode=0o700)
    (p / "semantic").mkdir(mode=0o700)
    return {
        "journal_dir": str(p / "journal"),
        "camp_dir": str(p / "camp"),
        "dispatch_db": str(p / "inputs/dispatch.sqlite3"),
        "general_inbox": str(p / "inputs/general.sqlite3"),
        "restricted_inbox": str(p / "inputs/restricted.sqlite3"),
        "local_backup": str(p / "local"),
        "external_mount": str(p / "mount"),
        "external_backup": str(p / "mount/external"),
        "watchdog_dir": str(p / "watch"),
        "volume_uuid": "12345678-1234-1234-1234-123456789abc",
        "tracker_ids": [11, 12, 13],
        "roles": ["role-a"],
        "monitor_after": 0,
        "collector_plist": str(p / "agents/org.dutchbay.steward-persist.plist"),
        "python": str(
            Path(sys.executable).parent.resolve() / Path(sys.executable).name
        ),
        "checkout": str(p),
        "collector_checkout": str(p),
        "collector_sha256": "a" * 64,
        "gh": str(p / "fake-gh"),
    }


@pytest.fixture
def root(tmp_path: Path) -> Path:
    p = tmp_path.resolve()
    p.chmod(0o700)
    return p


def with_semantic(p: Path) -> dict[str, Any]:
    raw = raw_config(p)
    raw["semantic_history"] = str(p / "camp/historical-work.sqlite3")
    raw["semantic_registry"] = str(p / "semantic/registry.sqlite3")
    return raw


def collector_args(cfg: Config) -> list[str]:
    plist = launch.definitions(cfg, cfg.checkout / "config.json")
    args: list[str] = plist[launch.PREFIX + "persist"]["ProgramArguments"]
    return args


def test_existing_config_unchanged(root: Path) -> None:
    cfg = Config.from_dict(raw_config(root))
    assert cfg.semantic() is None
    args = collector_args(cfg)
    assert len(args) == 13
    parity.command(
        {"ProgramArguments": args, "WorkingDirectory": str(root)}, parity.LABELS[0]
    )


def test_semantic_fields_reach_collector_in_persist_order(root: Path) -> None:
    cfg = Config.from_dict(with_semantic(root))
    history, registry = (
        root / "camp/historical-work.sqlite3",
        root / "semantic/registry.sqlite3",
    )
    assert cfg.semantic() == (history, registry)
    args = collector_args(cfg)
    assert args[13:] == [
        "--semantic-history",
        str(history),
        "--general-registry",
        str(registry),
    ]
    parity.command(
        {"ProgramArguments": args, "WorkingDirectory": str(root)}, parity.LABELS[0]
    )
    # Same argv as steward_persist's own launch-agent generator.
    own = plistlib.loads(
        steward_persist.launch_agent(
            cfg.journal_dir,
            cfg.python,
            cfg.gh,
            cfg.collector_checkout,
            cfg.collector_sha256,
            semantic=(history, registry),
        )
    )["ProgramArguments"]
    assert own == args


@pytest.mark.parametrize(
    "fault",
    [
        "one-only",
        "history-outside-camp",
        "registry-in-state",
        "registry-is-inbox",
        "registry-is-history",
        "relative",
        "unknown-field",
    ],
)
def test_semantic_config_refusals(root: Path, fault: str) -> None:
    raw = with_semantic(root)
    if fault == "one-only":
        raw.pop("semantic_registry")
    elif fault == "history-outside-camp":
        raw["semantic_history"] = str(root / "semantic/historical-work.sqlite3")
    elif fault == "registry-in-state":
        raw["semantic_registry"] = str(root / "journal/registry.sqlite3")
    elif fault == "registry-is-inbox":
        raw["semantic_registry"] = raw["general_inbox"]
    elif fault == "registry-is-history":
        raw["semantic_registry"] = raw["semantic_history"]
    elif fault == "relative":
        raw["semantic_registry"] = "semantic/registry.sqlite3"
    else:
        raw["semantic_extra"] = "x"
    with pytest.raises(ValueError):
        Config.from_dict(raw)


@pytest.mark.parametrize("fault", ["flag", "relative", "same", "fifteen"])
def test_parity_refuses_bad_semantic_tail(root: Path, fault: str) -> None:
    args = collector_args(Config.from_dict(with_semantic(root)))
    if fault == "flag":
        args[13] = "--history"
    elif fault == "relative":
        args[16] = "registry.sqlite3"
    elif fault == "same":
        args[16] = args[14]
    else:
        args = args[:15]
    with pytest.raises(ValueError):
        parity.command(
            {"ProgramArguments": args, "WorkingDirectory": str(root)}, parity.LABELS[0]
        )
