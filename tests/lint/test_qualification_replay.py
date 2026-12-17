"""Synthetic-repository tests for the clean-room qualification replay driver."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import qualification_replay as qr

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE = "def add(a, b):\n    return a + b\n\n\ndef unused():\n    return 0\n"
GOOD_TEST = "from pkg.mod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _manifest(**suite: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "synthetic",
        "tests": ["tests/test_mod.py"],
        "discover": ["tests/test_*.py"],
        "cov_modules": ["pkg.mod"],
        "min_coverage": 50,
    }
    base.update(suite)
    return {"version": 1, "suites": [base]}


def _commit(repo: Path, files: dict[str, str], message: str = "fixture") -> str:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "config", "user.name", "fixture")
    _commit(
        root,
        {
            "pkg/__init__.py": "",
            "pkg/mod.py": MODULE,
            "tests/test_mod.py": GOOD_TEST,
            "config/qualification/replay_manifest.yaml": yaml.safe_dump(_manifest()),
        },
    )
    return root


def _replay(repo: Path, commit: str = "HEAD") -> dict[str, object]:
    return qr.replay(repo, commit, qr.DEFAULT_MANIFEST, sys.executable)


def test_pass_receipt_has_counts_coverage_and_unchanged_bytes(repo: Path) -> None:
    receipt = _replay(repo)
    assert receipt["verdict"] == "PASS"
    assert receipt["commit"] == _git(repo, "rev-parse", "HEAD")
    assert receipt["worktree_unchanged"] is True
    assert receipt["index_sha256_before"] == receipt["index_sha256_after"]
    (suite,) = receipt["suites"]  # type: ignore[misc]
    assert suite["passed"] == suite["tests"] == 1
    assert suite["coverage_percent"] == 75.0
    # The temporary worktree is always removed.
    assert len(_git(repo, "worktree", "list").splitlines()) == 1


def test_failing_test_gives_fail(repo: Path) -> None:
    _commit(repo, {"tests/test_mod.py": GOOD_TEST.replace("== 3", "== 4")})
    receipt = _replay(repo)
    assert receipt["verdict"] == "FAIL"
    assert receipt["suites"][0]["failures"] == 1  # type: ignore[index]


def test_coverage_below_floor_gives_fail(repo: Path) -> None:
    _commit(
        repo,
        {
            "config/qualification/replay_manifest.yaml": yaml.safe_dump(
                _manifest(min_coverage=90)
            )
        },
    )
    receipt = _replay(repo)
    assert receipt["verdict"] == "FAIL"
    assert receipt["suites"][0]["coverage_percent"] == 75.0  # type: ignore[index]


def test_byte_drift_gives_fail(repo: Path) -> None:
    writer = GOOD_TEST + (
        "\n\ndef test_writes():\n" "    open('pkg/mod.py', 'a').write('# drift\\n')\n"
    )
    _commit(repo, {"tests/test_mod.py": writer})
    receipt = _replay(repo)
    assert receipt["worktree_unchanged"] is False
    assert receipt["changed_paths"] == ["pkg/mod.py"]
    assert receipt["suites"][0]["verdict"] == "PASS"  # type: ignore[index]
    assert receipt["verdict"] == "FAIL"


def test_missing_listed_test_refused(repo: Path) -> None:
    _commit(
        repo,
        {
            "config/qualification/replay_manifest.yaml": yaml.safe_dump(
                _manifest(tests=["tests/test_mod.py", "tests/test_gone.py"])
            )
        },
    )
    with pytest.raises(qr.ReplayError, match="listed tests missing"):
        _replay(repo)


def test_unlisted_discovered_test_refused(repo: Path) -> None:
    _commit(repo, {"tests/test_extra.py": "def test_x():\n    pass\n"})
    with pytest.raises(qr.ReplayError, match="not listed"):
        _replay(repo)


def test_unknown_commit_and_suite_refused(repo: Path) -> None:
    with pytest.raises(qr.ReplayError, match="unknown commit"):
        _replay(repo, "0" * 40)
    with pytest.raises(qr.ReplayError, match="unknown suite"):
        qr.replay(repo, "HEAD", qr.DEFAULT_MANIFEST, sys.executable, ("nope",))


def test_replays_the_named_commit_not_the_checkout(repo: Path) -> None:
    good = _git(repo, "rev-parse", "HEAD")
    _commit(repo, {"tests/test_mod.py": GOOD_TEST.replace("== 3", "== 4")})
    (repo / "pkg/mod.py").write_text("raise SystemExit('dirty checkout')\n")
    assert _replay(repo, good)["verdict"] == "PASS"


@pytest.mark.parametrize(
    "raw, reason",
    [
        ([], "exactly 'version'"),
        ({"version": 2, "suites": []}, "unsupported"),
        ({"version": 1, "suites": []}, "at least one"),
        ({"version": 1, "suites": [{"id": "x"}]}, "suite keys"),
        (_manifest(id=""), "unique"),
        (_manifest(tests=[]), "tests must"),
        (_manifest(tests=["a.py", "a.py"]), "tests must"),
        (_manifest(tests=["../escape.py"]), "relative"),
        (_manifest(tests=["/abs.py"]), "relative"),
        (_manifest(min_coverage=101), "min_coverage"),
        (_manifest(min_coverage=True), "min_coverage"),
    ],
)
def test_manifest_validation(raw: object, reason: str) -> None:
    with pytest.raises(qr.ReplayError, match=reason):
        qr.load_manifest(raw)


def test_duplicate_suite_ids_refused() -> None:
    suite = _manifest()["suites"][0]  # type: ignore[index]
    with pytest.raises(qr.ReplayError, match="unique"):
        qr.load_manifest({"version": 1, "suites": [suite, suite]})


def test_cli_receipt_outside_repo_and_exit_codes(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "receipt.json"
    assert qr.main(["--repo", str(repo), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["format"] == qr.FORMAT
    assert qr.main(["--repo", str(repo), "--out", str(repo / "r.json")]) == 2
    assert "outside the repository" in capsys.readouterr().out
    assert not (repo / "r.json").exists()
    assert qr.main(["--repo", str(repo), "--commit", "0" * 40]) == 2
    _commit(repo, {"tests/test_mod.py": GOOD_TEST.replace("== 3", "== 4")})
    assert qr.main(["--repo", str(repo)]) == 1
    assert json.loads(capsys.readouterr().out.split("\n", 1)[1])["verdict"] == "FAIL"


def test_repository_manifest_matches_tracked_tests() -> None:
    raw = yaml.safe_load((REPO_ROOT / qr.DEFAULT_MANIFEST).read_text(encoding="utf-8"))
    tracked = set(_git(REPO_ROOT, "ls-files").splitlines())
    for suite in qr.load_manifest(raw):
        qr.check_test_set(suite, tracked)
