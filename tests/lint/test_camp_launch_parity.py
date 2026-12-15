"""Pinned, offline launch definition generation; no service calls."""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_launch_parity as p


@pytest.fixture
def fixture(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    root = tmp_path.resolve()
    root.chmod(0o700)
    old = root / "old"
    new = root / "new"
    old.mkdir(mode=0o700)
    new.mkdir(mode=0o700)
    args = [sys.executable, "-E", "-s", "-B"]
    definitions = (
        {
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "ExitTimeOut": 45,
            "ProgramArguments": args
            + [
                "-m",
                "scripts.steward_persist",
                "--state-dir",
                str(root / "journal"),
                "--gh",
                str(root / "gh"),
                "run",
                "--expected-source",
                "a" * 64,
            ],
        },
        {
            "RunAtLoad": True,
            "StartInterval": 900,
            "LowPriorityIO": True,
            "ProgramArguments": args
            + [
                "-m",
                "scripts.steward_recovery",
                "--config",
                str(root / "config"),
                "backup",
            ],
        },
        {
            "RunAtLoad": True,
            "KeepAlive": False,
            "StartInterval": 180,
            "ThrottleInterval": 30,
            "ProgramArguments": args
            + [
                "-m",
                "scripts.steward_recovery",
                "--config",
                str(root / "config"),
                "watchdog",
            ],
        },
        {
            "Disabled": True,
            "KeepAlive": False,
            "RunAtLoad": False,
            "ProcessType": "Background",
            "ProgramArguments": args
            + [
                str(root / "camp_ops_supervisor.py"),
                "health_only=true",
                "loop=false",
                "batch100=false",
            ],
        },
    )
    cfg: dict[str, Any] = {
        "installed": {},
        "proposed": {},
        "destination": str(root / "out"),
    }
    for label, data in zip(p.LABELS, definitions, strict=True):
        candidate = data | {"Label": label, "WorkingDirectory": str(root)}
        predecessor = candidate | {
            "ProgramArguments": ["old-command"],
            "WorkingDirectory": str(old),
            "StandardOutPath": "/dev/null",
            "StandardErrorPath": "/dev/null",
        }
        for key in ("LowPriorityIO", "ThrottleInterval"):
            candidate.pop(key, None)
        for group, folder, value in (
            ("installed", old, predecessor),
            ("proposed", new, candidate),
        ):
            path = folder / (label + ".plist")
            raw = plistlib.dumps(value)
            p.write(path, raw)
            cfg[group][label] = {"path": str(path), "sha256": p.digest(raw)}
    return root, cfg


def test_all_control_keys_preserved(fixture: tuple[Path, dict[str, Any]]) -> None:
    root, cfg = fixture
    rec = p.generate(cfg)
    assert rec["status"] == "CANDIDATE_ONLY"
    assert not rec["activation_authorized"]
    for label in p.LABELS:
        old = plistlib.loads(Path(cfg["installed"][label]["path"]).read_bytes())
        new = plistlib.loads((root / "out" / (label + ".plist")).read_bytes())
        assert p.controls(old) == p.controls(new)
        assert new["ProgramArguments"] != old["ProgramArguments"]
    assert plistlib.loads((root / "out" / (p.LABELS[1] + ".plist")).read_bytes())[
        "LowPriorityIO"
    ]
    assert (
        plistlib.loads((root / "out" / (p.LABELS[2] + ".plist")).read_bytes())[
            "ThrottleInterval"
        ]
        == 30
    )
    assert (
        plistlib.loads((root / "out" / (p.LABELS[3] + ".plist")).read_bytes())[
            "Disabled"
        ]
        is True
    )
    with pytest.raises(FileExistsError):
        p.generate(cfg)


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "label",
        "enabled",
        "loop",
        "program",
        "extra",
        "missing",
        "flags",
        "relative",
        "launchagents",
    ],
)
def test_refuses_invalid_inputs(
    fixture: tuple[Path, dict[str, Any]], fault: str
) -> None:
    root, cfg = fixture
    if fault == "digest":
        cfg["installed"][p.LABELS[0]]["sha256"] = "0" * 64
    elif fault == "extra":
        cfg["installed"]["unrelated"] = {}
    elif fault == "missing":
        cfg["proposed"].pop(p.LABELS[0])
    elif fault == "launchagents":
        folder = root / "LaunchAgents"
        folder.mkdir(mode=0o700)
        cfg["destination"] = str(folder / "out")
    else:
        key = "installed" if fault == "enabled" else "proposed"
        label = p.LABELS[3] if fault in ("enabled", "loop") else p.LABELS[0]
        record = cfg[key][label]
        file = Path(record["path"])
        value = plistlib.loads(file.read_bytes())
        if fault == "label":
            value["Label"] = "other"
        elif fault == "enabled":
            value["Disabled"] = False
        elif fault == "loop":
            value["ProgramArguments"][6] = "loop=true"
        elif fault == "program":
            value["Program"] = "/bin/echo"
        elif fault == "flags":
            value["ProgramArguments"][1] = "-I"
        else:
            value["WorkingDirectory"] = "."
        raw = plistlib.dumps(value)
        file.write_bytes(raw)
        record["sha256"] = p.digest(raw)
    with pytest.raises(ValueError):
        p.generate(cfg)
    assert not Path(cfg["destination"]).exists()


def test_interrupted_receipt_not_success(
    fixture: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, cfg = fixture
    original = p.write

    def interrupt(path: Path, raw: bytes) -> None:
        if path.name == "parity-receipt.json":
            raise OSError("synthetic interruption")
        original(path, raw)

    monkeypatch.setattr(p, "write", interrupt)
    with pytest.raises(OSError):
        p.generate(cfg)
    assert not (root / "out/parity-receipt.json").exists()
