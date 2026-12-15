"""Exact predecessor classification and non-activating rollback tests."""

from __future__ import annotations

import plistlib
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_provenance as p


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    root = tmp_path.resolve()
    root.chmod(0o700)
    active = root / "active"
    archive = root / "archive"
    canonical = root / "canonical"
    for d in (active, archive, canonical):
        d.mkdir(mode=0o700)
    old = b"from pathlib import Path\nimport sqlite3\nROOT=Path.home()/'state'\n"
    successor = b"from pathlib import Path\ndef root(value): return Path(value)\n"
    unknown = b"import mystery_package\n"
    p.write(active / "same.py", old)
    p.write(active / "updated.py", unknown)
    p.write(archive / "older.py", old)
    p.write(archive / "unmapped.py", b"print('old experiment')")
    p.write(canonical / "same.py", old)
    p.write(canonical / "new.py", successor)
    config = {
        "roots": [
            {"name": "active", "path": str(active), "scope": "ACTIVE"},
            {"name": "archive", "path": str(archive), "scope": "ARCHIVE"},
        ],
        "targets": {
            "same": {"path": str(canonical / "same.py"), "sha256": p.digest(old)},
            "new": {"path": str(canonical / "new.py"), "sha256": p.digest(successor)},
        },
        "rules": {
            p.digest(old): {
                "disposition": "EXACT_SOURCE",
                "targets": ["same"],
                "reason": "Identical canonical source bytes.",
            },
            p.digest(unknown): {
                "disposition": "MAPPED_SUCCESSOR",
                "targets": ["new"],
                "reason": "Explicit successor mapping, not byte equivalence.",
            },
        },
        "required_sha256": [p.digest(old), p.digest(unknown)],
    }
    return root, config


def test_inventory_exact_distinct_and_unknown(
    corpus: tuple[Path, dict[str, Any]],
) -> None:
    root, config = corpus
    result = p.inventory(config)
    assert result["occurrences"] == 4 and result["unique_sha256"] == 3
    assert result["counts"] == {
        "ARCHIVE_ONLY": 0,
        "EXACT_SOURCE": 2,
        "MAPPED_SUCCESSOR": 1,
        "UNRESOLVED": 1,
    }
    assert result["unresolved_active"] == 0 and result["unresolved_archive"] == 1
    assert not result["retirement_authorized"] and not result["deployment_authorized"]
    same = next(x for x in result["entries"] if x["path"] == "same.py")
    assert "home" in same["dependencies"]["dynamic"]
    assert same["dependencies"]["external_or_local_imports"] == []
    assert any(
        x["dependencies"].get("external_or_local_imports") == ["mystery_package"]
        for x in result["entries"]
    )
    (root / "active" / "same.py").write_text("changed")
    # The duplicate archive still has old bytes; the active drift is explicit.
    result = p.inventory(config)
    assert result["unresolved_active"] == 1


@pytest.mark.parametrize("fault", ["target", "exact", "required", "overlap", "rule"])
def test_inventory_rejects_false_claim(
    corpus: tuple[Path, dict[str, Any]], fault: str
) -> None:
    root, config = corpus
    if fault == "target":
        (root / "canonical" / "same.py").write_text("drift")
    elif fault == "exact":
        config["rules"][p.digest((root / "active" / "updated.py").read_bytes())][
            "disposition"
        ] = "EXACT_SOURCE"
    elif fault == "required":
        config["required_sha256"].append("0" * 64)
    elif fault == "overlap":
        config["roots"].append(
            {"name": "duplicate", "path": str(root / "active"), "scope": "ARCHIVE"}
        )
    else:
        config["rules"]["0" * 64] = {
            "disposition": "MAPPED_SUCCESSOR",
            "targets": [],
            "reason": "No pinned canonical target supplied.",
        }
    with pytest.raises(ValueError):
        p.inventory(config)


def test_symlink_not_followed(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, config = corpus
    (root / "active" / "link.py").symlink_to(root / "canonical" / "same.py")
    result = p.inventory(config)
    assert result["occurrences"] == 4
    assert result["excluded_paths"]["active"] == ["link.py"]


def test_static_hints_do_not_execute() -> None:
    result = p.python_dependencies(
        b"from . import sibling\nimport importlib\nimportlib.import_module('x')\nX='/Users/private/hidden'\nraise RuntimeError()"
    )
    assert result["relative_imports"] == ["."]
    assert result["absolute_literals"] == ["Users"]
    assert "import_module" in result["dynamic"]
    assert "private" not in str(result)
    assert p.python_dependencies(b"invalid ???")["parse"] == "FAILED"


def test_launch_parity_distinguishes_controls_and_command() -> None:
    a = {
        "Label": "fixture",
        "RunAtLoad": True,
        "KeepAlive": False,
        "StartInterval": 900,
        "ProgramArguments": ["old"],
    }
    b = a | {"ProgramArguments": ["new"]}
    result = p.launch_parity(plistlib.dumps(a), plistlib.dumps(b))
    assert result["control_parity"] and not result["arguments_equal"]
    assert not result["runtime_equivalence_certified"]
    changed = p.launch_parity(
        plistlib.dumps(a), plistlib.dumps(b | {"StartInterval": 180})
    )
    assert changed["changed_controls"] == ["StartInterval"]
    with pytest.raises(ValueError):
        p.launch_parity(plistlib.dumps(a), plistlib.dumps(b | {"Label": "other"}))


def test_rollback_bundle_exact_bytes_no_active_pointer(
    corpus: tuple[Path, dict[str, Any]],
) -> None:
    root, _ = corpus
    source = root / "active" / "same.py"
    raw = source.read_bytes()
    inputs = [
        {"name": n, "path": str(source), "sha256": p.digest(raw)}
        for n in ("old-source", "duplicate-copy")
    ]
    dest = root / "rollback"
    result = p.rollback_bundle(inputs, dest)
    pin = p.digest((dest / "rollback-receipt.json").read_bytes())
    assert result["object_count"] == 1
    assert p.verify_rollback(dest, pin) == result
    assert not (dest / "camp-ops-active-release.json").exists()
    assert not (dest / "objects" / p.digest(raw)).stat().st_mode & 0o111
    assert source.read_bytes() == raw
    with pytest.raises(FileExistsError):
        p.rollback_bundle(inputs, dest)
    (dest / "objects" / p.digest(raw)).write_bytes(b"changed")
    with pytest.raises(ValueError):
        p.verify_rollback(dest, pin)


@pytest.mark.parametrize("fault", ["extra", "receipt", "executable", "missing"])
def test_rollback_refuses_drift(
    corpus: tuple[Path, dict[str, Any]], fault: str
) -> None:
    root, _ = corpus
    src = root / "active" / "same.py"
    sha = p.digest(src.read_bytes())
    dest = root / "bundle"
    p.rollback_bundle([{"name": "source", "path": str(src), "sha256": sha}], dest)
    pin = p.digest((dest / "rollback-receipt.json").read_bytes())
    obj = dest / "objects" / sha
    if fault == "extra":
        (dest / "objects" / "extra").touch()
    elif fault == "receipt":
        pin = "0" * 64
    elif fault == "executable":
        obj.chmod(0o700)
    else:
        obj.unlink()
    with pytest.raises((ValueError, OSError)):
        p.verify_rollback(dest, pin)


def test_interruption_leaves_no_completion(
    corpus: tuple[Path, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = corpus
    src = root / "active" / "same.py"
    dest = root / "interrupted"
    original = p.write

    def interrupted(path: Path, raw: bytes) -> None:
        if path.name == "rollback-receipt.json":
            raise OSError("interrupted")
        original(path, raw)

    monkeypatch.setattr(p, "write", interrupted)
    with pytest.raises(OSError):
        p.rollback_bundle(
            [
                {
                    "name": "source",
                    "path": str(src),
                    "sha256": p.digest(src.read_bytes()),
                }
            ],
            dest,
        )
    assert not (dest / "rollback-receipt.json").exists()


def test_no_git_output(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, _ = corpus
    (root / ".git").mkdir()
    with pytest.raises(ValueError):
        p.fresh(root / "inside")


def test_occurrence_pin_and_explicit_selection(
    corpus: tuple[Path, dict[str, Any]],
) -> None:
    root, cfg = corpus
    active = cfg["roots"][0]
    active["include"] = ["same.py"]
    active["scope"] = "ARCHIVE"
    active["active_paths"] = ["same.py"]
    active["required_paths"] = {
        "same.py": p.digest((root / "active" / "same.py").read_bytes())
    }
    # Retain only the selected required hash in this specific census.
    cfg["required_sha256"] = list(active["required_paths"].values())
    result = p.inventory(cfg)
    assert result["occurrences"] == 3
    assert result["root_selection"]["active"] == ["same.py"]
    assert (
        next(e for e in result["entries"] if e["root"] == "active")["scope"] == "ACTIVE"
    )
    (root / "active" / "same.py").unlink()
    with pytest.raises((ValueError, OSError)):
        p.inventory(cfg)


def test_measured_provenance_cli(
    corpus: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    import os
    import runpy
    import sys

    root, cfg = corpus
    serial = 0

    def invoke(
        command: str, config: dict[str, Any], expected: str, *, bad_pin: bool = False
    ) -> None:
        nonlocal serial
        serial += 1
        path = root / f"cli-{serial}.json"
        raw = p.encode(config)
        p.write(path, raw)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "camp_provenance",
                command,
                "--config",
                str(path),
                "--config-sha256",
                "0" * 64 if bad_pin else p.digest(raw),
            ],
        )
        old = os.umask(0o077)
        try:
            runpy.run_module("scripts.camp_provenance.__main__", run_name="__main__")
        finally:
            os.umask(old)
        assert json.loads(capsys.readouterr().out) == {"status": expected}

    inventory = cfg | {"destination": str(root / "cli-inventory")}
    with pytest.raises(ValueError, match="pin mismatch"):
        invoke("inventory", inventory, "", bad_pin=True)
    invoke("inventory", inventory, "INVENTORY_ONLY")
    assert (
        p.obj((root / "cli-inventory/inventory.json").read_bytes())["occurrences"] == 4
    )
    old, new = root / "old.plist", root / "new.plist"
    value = {"Label": "fixture", "RunAtLoad": False, "ProgramArguments": ["old"]}
    p.write(old, plistlib.dumps(value))
    p.write(new, plistlib.dumps(value | {"ProgramArguments": ["new"]}))
    invoke(
        "launch-parity",
        {
            "old": str(old),
            "old_sha256": p.digest(old.read_bytes()),
            "proposed": str(new),
            "proposed_sha256": p.digest(new.read_bytes()),
            "destination": str(root / "cli-parity"),
        },
        "OBSERVED_ONLY",
    )
    parity = p.obj((root / "cli-parity/launch-parity.json").read_bytes())
    assert parity["control_parity"] and not parity["activation_authorized"]
    source = root / "active/same.py"
    dest = root / "cli-rollback"
    invoke(
        "rollback",
        {
            "inputs": [
                {
                    "name": "source",
                    "path": str(source),
                    "sha256": p.digest(source.read_bytes()),
                }
            ],
            "destination": str(dest),
        },
        "DETACHED_ROLLBACK_BYTES_VERIFIED",
    )
    invoke(
        "verify-rollback",
        {
            "destination": str(dest),
            "receipt_sha256": p.digest((dest / "rollback-receipt.json").read_bytes()),
        },
        "DETACHED_ROLLBACK_BYTES_VERIFIED",
    )
    assert not (dest / "camp-ops-active-release.json").exists()
