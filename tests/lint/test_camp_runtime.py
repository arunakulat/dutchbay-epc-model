"""Exercise generated source on synthetic scenarios only, without live tools."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.camp_runtime import PREDECESSOR, UTILITIES, materialize, verify_candidate


def config(tmp: Path, offset: int = 0) -> dict[str, Any]:
    return {
        "master_tracker": 9011 + offset,
        "role_c_tracker": 9012 + offset,
        "coordination_tracker": 9013 + offset,
        "restricted_tracker": 9014 + offset,
        "heartbeat_publisher": 9015 + offset,
        "intake_comment": 9016 + offset,
        "plan_comment": 9017 + offset,
        "wave_comment": 9018 + offset,
        "scoped_authority_comment": 9019 + offset,
        "owner": "fixture-owner",
        "public_repo": "fixture-public",
        "restricted_repo": "fixture-restricted",
        "journal": str(tmp / "fixture-journal.sqlite3"),
        "dispatch": str(tmp / "fixture-dispatch.sqlite3"),
    }


def run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # No real gh, external commands or inherited checkout/module path.
    env = {**os.environ, "PATH": str(root / "no-executables"), "PYTHONPATH": str(root)}
    return subprocess.run(
        [sys.executable, "-s", "-B", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )


@pytest.mark.parametrize("offset", [0, 100])
def test_clean_room_predecessor_suite(tmp_path: Path, offset: int) -> None:
    tmp_path = tmp_path.resolve()
    tmp_path.chmod(0o700)
    root = tmp_path / "runtime"
    manifest = materialize(config(tmp_path, offset), root)
    assert set(manifest["files"]) == set(PREDECESSOR)
    assert manifest["status"] == "CANDIDATE_NOT_ADOPTED"
    assert verify_candidate(config(tmp_path, offset), root) == manifest
    assert not (root / "camp-ops-active-release.json").exists()
    assert not (root / "historical-work.sqlite3").exists()
    for name, sha in manifest["files"].items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == sha
    for name in UTILITIES:
        assert manifest["files"][name] in (root / "camp_cycle.py").read_text()
    result = run(root, "-m", "unittest", "discover", "-p", "test_*.py", "-v")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Ran 49 tests" in result.stderr
    for name in UTILITIES:
        result = run(root, name, "selftest")
        assert result.returncode == 0, name + result.stdout + result.stderr
    result = run(root, "camp_ops_entry.py", "status")
    assert result.returncode == 78
    assert "NOT_ADOPTED" in result.stdout
    assert not (root / "camp-ops-active-release.json").exists()
    assert not (root / "historical-work.sqlite3").exists()


def test_reject_existing_and_invalid_scenarios(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    tmp_path.chmod(0o700)
    root = tmp_path / "runtime"
    for bad in (
        {"master_tracker": True},
        {"restricted_tracker": 9011},
        {"owner": "fixture; injected"},
        {"public_repo": "fixture-restricted"},
        {"journal": "relative.sqlite3"},
        {"unexpected": "no"},
    ):
        with pytest.raises(ValueError):
            materialize(config(tmp_path) | bad, root)
        assert not root.exists()
    materialize(config(tmp_path), root)
    before = (root / "candidate-manifest.json").read_bytes()
    with pytest.raises(ValueError):
        materialize(config(tmp_path, 100), root)
    assert (root / "candidate-manifest.json").read_bytes() == before


def test_refuse_git_and_symlink_destination(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    tmp_path.chmod(0o700)
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="outside Git"):
        materialize(config(tmp_path), tmp_path / "runtime")
    (tmp_path / ".git").rmdir()
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError):
        materialize(config(tmp_path), link / "runtime")
    assert not (real / "runtime").exists()


def test_candidate_verification_refuses_drift(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    tmp_path.chmod(0o700)
    root = tmp_path / "runtime"
    cfg = config(tmp_path)
    materialize(cfg, root)
    with pytest.raises(ValueError):
        verify_candidate(config(tmp_path, 100), root)
    p = root / "camp_scan.py"
    p.write_bytes(p.read_bytes() + b"\n# drift")
    with pytest.raises(ValueError, match="byte or custody"):
        verify_candidate(cfg, root)


def test_checkout_cli(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    tmp_path.chmod(0o700)
    cfg = tmp_path / "scenario.json"
    cfg.write_text(json.dumps(config(tmp_path)))
    cfg.chmod(0o600)
    root = tmp_path / "runtime"
    command = [
        sys.executable,
        "-B",
        "-m",
        "scripts.camp_runtime",
        "--config",
        str(cfg),
        "--destination",
        str(root),
    ]
    for args in (command, [*command, "--verify"]):
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=30, check=False
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(result.stdout) == {
            "status": "CANDIDATE_NOT_ADOPTED",
            "files": 11,
        }


def test_generated_utilities_on_synthetic_sqlite(tmp_path: Path) -> None:
    """Actual offline utilities, not mocked controller stages."""
    import sqlite3
    import time

    from scripts.steward_persist import SCHEMA

    tmp_path = tmp_path.resolve()
    tmp_path.chmod(0o700)
    cfg = config(tmp_path)
    root = tmp_path / "runtime"
    materialize(cfg, root)

    def output(*args: str) -> Any:
        result = run(root, *args)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    public = {
        "id": 1,
        "body": "Synthetic public WB-01 observation.",
        "created": "2026-01-01T00:00:00Z",
        "updated": "2026-01-01T00:00:00Z",
    }
    private = public | {"id": 2, "body": "Synthetic restricted GEO-002 observation."}
    now = time.time()
    with sqlite3.connect(cfg["journal"]) as db:
        db.executescript(SCHEMA)
        db.execute("pragma user_version=1")
        db.execute(
            "insert into events(kind,observed,payload) values('STARTED',?,'{}')", (now,)
        )
        db.execute(
            "insert into events(kind,issue,observed,payload) values('CREATED',?,?,?)",
            (cfg["master_tracker"], now, json.dumps(public)),
        )
        db.execute(
            "insert into comments values(?,?,?)",
            (cfg["master_tracker"], 1, json.dumps(public)),
        )
        db.execute(
            "insert into anchors values(?,?,?,?)",
            (cfg["master_tracker"], 1, 1, public["updated"]),
        )
        db.execute("update health set last_success=?,stopped=0", (now,))
    with sqlite3.connect(cfg["dispatch"]) as db:
        db.executescript(
            "pragma user_version=1; create table routes(role text,cursor int); "
            "create table attempts(role text,status text);"
        )
    acceptance = output(
        "-c", "import json, camp_acceptance as a; print(json.dumps(a.seed()))"
    )
    (root / "acceptance.json").write_text(json.dumps(acceptance))
    keys = [
        str(cfg[k])
        for k in (
            "master_tracker",
            "role_c_tracker",
            "coordination_tracker",
            "restricted_tracker",
        )
    ]
    snapshot = {
        "trackers": {
            k: {"stable": True, "count": len(rows), "comments": rows}
            for k, rows in zip(keys, ([public], [], [], [private]), strict=True)
        }
    }
    raw = json.dumps(snapshot).encode()
    (root / "fixture-baseline.json").write_bytes(raw)
    (root / "history-index.json").write_text(
        json.dumps(
            {
                "snapshot": "fixture-baseline.json",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "records": {"1": {"flags": []}, "2": {"flags": []}},
            }
        )
    )
    (root / "ledger.json").write_text(
        json.dumps(
            {
                "trackers": {k: {"pending": {}, "resolved": {}} for k in keys},
                "receipts": {},
            }
        )
    )
    sync = output("camp_history_work.py", "sync")
    assert sync["source_versions"] == 2
    assert sync["version_states"] == {"REVIEW_REQUIRED": 2}
    assert [row["tracker"] for row in output("camp_history_work.py", "next")] == [
        keys[0]
    ]
    assert [
        row["tracker"] for row in output("camp_history_work.py", "next", "--restricted")
    ] == [keys[3]]
    delta = output("steward_delta.py", "scan")
    assert delta["caught_up"] and delta["collector_fresh"]
    assert delta["version_discrepancies"] == 0
    assert not delta["production_delivery_inferred"]
    output("camp_matrix.py", "build")
    matrix = json.loads((root / "matrix.json").read_bytes())
    assert len(matrix["columns"]) == 58
    assert sum(len(col["cells"]) for col in matrix["columns"]) == 696
    assert not matrix["original_ten_certified"]
    assert matrix["programme_release_authority"] == "NONE_MATRIX_ONLY"
    assert not (root / "camp-ops-active-release.json").exists()


def test_generated_runtime_static_checks(tmp_path: Path) -> None:
    """The template suffix must not become a lint/type-check blind spot."""
    tmp_path = tmp_path.resolve()
    tmp_path.chmod(0o700)
    root = tmp_path / "runtime"
    materialize(config(tmp_path), root)
    repo = Path(__file__).resolve().parents[2]
    runtime = [str(root / name) for name in PREDECESSOR if not name.startswith("test_")]
    commands = (
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--config",
            str(repo / "ruff.toml"),
            str(root),
        ],
        [
            sys.executable,
            "-m",
            "mypy",
            "--config-file",
            str(repo / "mypy.ini"),
            "--cache-dir",
            str(tmp_path / "mypy-cache"),
            "--ignore-missing-imports",
            "--allow-untyped-defs",
            "--allow-untyped-calls",
            "--allow-any-generics",
            *runtime,
        ],
    )
    for command in commands:
        result = subprocess.run(
            command, cwd=repo, capture_output=True, text=True, timeout=120, check=False
        )
        assert result.returncode == 0, result.stdout + result.stderr


def test_measured_runtime_cli_and_invalid_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import runpy

    root = tmp_path.resolve()
    root.chmod(0o700)
    cfg = root / "config.json"
    dest = root / "runtime"
    cfg.write_text(json.dumps(config(root)))
    cfg.chmod(0o600)

    def invoke(*extra: str) -> None:
        monkeypatch.setattr(
            sys,
            "argv",
            ["camp_runtime", "--config", str(cfg), "--destination", str(dest), *extra],
        )
        runpy.run_module("scripts.camp_runtime.__main__", run_name="__main__")

    invoke()
    assert json.loads(capsys.readouterr().out) == {
        "status": "CANDIDATE_NOT_ADOPTED",
        "files": 11,
    }
    invoke("--verify")
    assert json.loads(capsys.readouterr().out)["files"] == 11
    (dest / "camp_scan.py").write_text("drift")
    with pytest.raises(ValueError, match="byte or custody"):
        invoke("--verify")
    cfg.write_text("[]")
    with pytest.raises(SystemExit) as exc:
        invoke()
    assert exc.value.code == 2
    assert "scenario configuration must be an object" in capsys.readouterr().err
    assert not (dest / "camp-ops-active-release.json").exists()
