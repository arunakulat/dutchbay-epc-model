"""Actual isolated Git graph verification, with hostile pinned-input checks."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_git_lineage as g


@pytest.fixture
def case(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    root = tmp_path.resolve()
    root.chmod(0o700)
    repo = root / "repo"
    repo.mkdir()
    executable = Path(shutil.which("git") or "/usr/bin/git").resolve()

    def git(*args: str) -> str:
        return subprocess.check_output(
            [str(executable), "-C", str(repo), *args],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    (repo / "a.py").write_text("historic main\n")
    git("add", "a.py")
    git("commit", "-m", "initial")
    first = git("rev-parse", "HEAD")
    (repo / "a.py").write_text("current main\n")
    git("commit", "-am", "main change")
    main = git("rev-parse", "HEAD")
    git("checkout", "-b", "other", first)
    (repo / "other.py").write_text("side only\n")
    git("add", "other.py")
    git("commit", "-m", "side")
    other = git("rev-parse", "HEAD")
    source = root / "archive"
    source.mkdir(mode=0o700)
    entries = []
    for name, raw in (
        ("old.py", b"historic main\n"),
        ("duplicate.py", b"historic main\n"),
        ("side.py", b"side only\n"),
        ("unknown.py", b"uncommitted\n"),
    ):
        g.write(source / name, raw)
        entries.append(
            {
                "root": "archive",
                "path": name,
                "sha256": g.digest(raw),
                "bytes": len(raw),
                "disposition": "UNRESOLVED",
            }
        )
    inv = root / "inventory.json"
    g.write(
        inv,
        g.encode(
            {
                "schema": "camp.provenance.inventory.v1",
                "status": "INVENTORY_ONLY",
                "occurrences": len(entries),
                "entries": entries,
            }
        ),
    )
    return root, {
        "git": str(executable),
        "repository": str(repo),
        "main_commit": main,
        "other_commits": [other],
        "inventory": str(inv),
        "inventory_sha256": g.digest(inv.read_bytes()),
        "roots": {"archive": str(source)},
        "destination": str(root / "out"),
    }


def test_actual_reachability_and_exact_bytes(case: tuple[Path, dict[str, Any]]) -> None:
    root, cfg = case
    result = g.reconcile(cfg)
    assert (
        result["unique_examined"],
        result["main_matches"],
        result["other_matches"],
    ) == (3, 1, 1)
    assert result["unresolved"] == [g.digest(b"uncommitted\n")]
    assert not result["retirement_authorized"] and not result["deployment_authorized"]
    assert {x["reachable_from"]: x["occurrences"] for x in result["evidence"]} == {
        "PINNED_MAIN": 2,
        "PINNED_OTHER": 1,
    }
    for v in result["targets"].values():
        path = Path(v["path"])
        assert g.digest(path.read_bytes()) == v["sha256"]
        assert not path.stat().st_mode & 0o111
    assert g.obj((root / "out/lineage.json").read_bytes()) == result
    with pytest.raises(FileExistsError):
        g.reconcile(cfg)


@pytest.mark.parametrize(
    "fault",
    [
        "inventory",
        "source",
        "main",
        "other",
        "duplicate",
        "traversal",
        "symlink",
        "blob",
    ],
)
def test_refuses_bad_inputs(case: tuple[Path, dict[str, Any]], fault: str) -> None:
    root, cfg = case
    inv = Path(cfg["inventory"])
    if fault == "inventory":
        cfg["inventory_sha256"] = "0" * 64
    elif fault == "source":
        (root / "archive/old.py").write_text("changed")
    elif fault == "main":
        cfg["main_commit"] = "--all"
    elif fault == "other":
        cfg["other_commits"] = [cfg["main_commit"]]
    elif fault == "blob":
        repo = g.Git(Path(cfg["git"]), Path(cfg["repository"]))
        cfg["main_commit"] = repo.blob_id(b"historic main\n")
    elif fault == "symlink":
        src = root / "archive/old.py"
        src.unlink()
        src.symlink_to(root / "archive/duplicate.py")
    else:
        data = g.obj(inv.read_bytes())
        if fault == "duplicate":
            data["entries"].append(data["entries"][0])
            data["occurrences"] += 1
        else:
            data["entries"][0]["path"] = "../inventory.json"
        inv.write_bytes(g.encode(data))
        cfg["inventory_sha256"] = g.digest(inv.read_bytes())
    with pytest.raises((ValueError, OSError)):
        g.reconcile(cfg)
    assert not (root / "out").exists()


def test_secondary_scope_is_explicit(case: tuple[Path, dict[str, Any]]) -> None:
    _, cfg = case
    cfg["other_commits"] = []
    result = g.reconcile(cfg)
    assert result["main_matches"] == 1 and result["other_matches"] == 0
    assert len(result["unresolved"]) == 2


def test_no_git_output(case: tuple[Path, dict[str, Any]]) -> None:
    root, cfg = case
    (root / "repo").chmod(0o700)
    cfg["destination"] = str(root / "repo/out")
    with pytest.raises(ValueError, match="outside Git"):
        g.reconcile(cfg)
