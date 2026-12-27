"""Manifest-driven clean-room qualification replay (P0-04).

For one named commit this builds a fresh detached worktree, runs each suite
named in a versioned manifest, checks that the run left the worktree's bytes
unchanged, removes the worktree and writes a JSON receipt outside the
repository. The manifest is the independent expectation: each suite lists its
test files explicitly, and a discovery glob must find exactly that list, so a
missing or unlisted test is refused rather than silently run or skipped.

The receipt is evidence of a replay, not acceptance, release or reliance.
Nothing it writes is committed.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FORMAT = "qualification-replay-receipt-v1"
MANIFEST_VERSION = 1  # arch01: replay manifest schema version
DEFAULT_MANIFEST = Path("config/qualification/replay_manifest.yaml")


class ReplayError(ValueError):
    """The replay was refused before any verdict could be given."""


@dataclass(frozen=True)
class Suite:
    id: str
    tests: tuple[str, ...]
    discover: tuple[str, ...]
    cov_modules: tuple[str, ...]
    min_coverage: float


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise ReplayError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_manifest(raw: Any) -> tuple[Suite, ...]:
    """Validate a parsed manifest strictly; unknown keys are refused."""
    if not isinstance(raw, dict) or set(raw) != {"version", "suites"}:
        raise ReplayError("manifest needs exactly 'version' and 'suites'")
    if raw["version"] != MANIFEST_VERSION:
        raise ReplayError(f"unsupported manifest version {raw['version']!r}")
    suites = raw["suites"]
    if not isinstance(suites, list) or not suites:
        raise ReplayError("manifest needs at least one suite")
    keys = {"id", "tests", "discover", "cov_modules", "min_coverage"}
    out: list[Suite] = []
    for item in suites:
        if not isinstance(item, dict) or set(item) != keys:
            raise ReplayError(f"suite keys must be exactly {sorted(keys)}")
        ident = item["id"]
        if not isinstance(ident, str) or not ident or ident in {s.id for s in out}:
            raise ReplayError("suite ids must be unique non-empty strings")
        lists = {}
        for key in ("tests", "discover", "cov_modules"):
            value = item[key]
            if (
                not isinstance(value, list)
                or not value
                or not all(isinstance(v, str) and v for v in value)
                or len(set(value)) != len(value)
            ):
                raise ReplayError(f"suite {ident}: {key} must be distinct strings")
            lists[key] = tuple(value)
        for test in lists["tests"]:
            if test.startswith("/") or ".." in Path(test).parts:
                raise ReplayError(f"suite {ident}: test path must be relative")
        floor = item["min_coverage"]
        if type(floor) not in (int, float) or not 0 <= floor <= 100:
            raise ReplayError(f"suite {ident}: min_coverage must be 0..100")
        out.append(
            Suite(
                ident,
                lists["tests"],
                lists["discover"],
                lists["cov_modules"],
                float(floor),
            )
        )
    return tuple(out)


def check_test_set(suite: Suite, tracked: set[str]) -> None:
    """Refuse a listed test that is absent or a discovered test that is unlisted."""
    missing = sorted(t for t in suite.tests if t not in tracked)
    if missing:
        raise ReplayError(f"suite {suite.id}: listed tests missing: {missing}")
    found = {p for p in tracked if any(fnmatch.fnmatch(p, g) for g in suite.discover)}
    unlisted = sorted(found - set(suite.tests))
    if unlisted:
        raise ReplayError(f"suite {suite.id}: discovered tests not listed: {unlisted}")


def _index_digest(tree: Path) -> str:
    return _sha256(_git(tree, "ls-files", "-s", "-z").encode())


def _run_suite(suite: Suite, tree: Path, python: str, scratch: Path) -> dict[str, Any]:
    junit = scratch / f"{suite.id}.xml"
    cov = scratch / f"{suite.id}.json"
    cmd = [
        python,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-q",
        f"--junitxml={junit}",
        *(f"--cov={m}" for m in suite.cov_modules),
        f"--cov-report=json:{cov}",
        *suite.tests,
    ]
    # Keep bytecode and coverage data out of the tree so that any byte change
    # the receipt reports was made by the code under test.
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "COVERAGE_FILE": str(scratch / f"{suite.id}.coverage"),
    }
    proc = subprocess.run(
        cmd,
        cwd=tree,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=3600,
    )
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    if junit.is_file():
        root = ET.parse(junit).getroot()
        for node in root.iter("testsuite"):
            for key in counts:
                counts[key] += int(node.get(key, "0"))
    coverage = None
    if cov.is_file():
        coverage = round(
            float(json.loads(cov.read_text())["totals"]["percent_covered"]), 2
        )
    passed = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
    ok = (
        proc.returncode == 0
        and counts["tests"] > 0
        and counts["failures"] == counts["errors"] == 0
        and coverage is not None
        and coverage >= suite.min_coverage
    )
    return {
        "id": suite.id,
        "test_files": list(suite.tests),
        "exit_code": proc.returncode,
        **counts,
        "passed": passed,
        "coverage_percent": coverage,
        "min_coverage": suite.min_coverage,
        "verdict": "PASS" if ok else "FAIL",
    }


def replay(
    repo: Path,
    commit: str,
    manifest_path: Path,
    python: str = sys.executable,
    only: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Replay the manifest suites on a fresh worktree of ``commit``."""
    repo = repo.resolve()
    try:
        sha = _git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    except ReplayError:
        sha = ""
    sha = sha.strip()
    if not sha:
        raise ReplayError(f"unknown commit {commit!r}")
    manifest_bytes = _git(repo, "show", f"{sha}:{manifest_path.as_posix()}").encode()
    suites = load_manifest(yaml.safe_load(manifest_bytes))
    if only:
        unknown = sorted(set(only) - {s.id for s in suites})
        if unknown:
            raise ReplayError(f"unknown suite ids: {unknown}")
        suites = tuple(s for s in suites if s.id in only)
    tracked = set(_git(repo, "ls-tree", "-r", "--name-only", sha).splitlines())
    for suite in suites:
        check_test_set(suite, tracked)
    with tempfile.TemporaryDirectory(prefix="qualification-replay-") as tmp:
        tree = Path(tmp) / "tree"
        scratch = Path(tmp) / "scratch"
        scratch.mkdir()
        _git(repo, "worktree", "add", "--quiet", "--detach", str(tree), sha)
        try:
            before = _index_digest(tree)
            results = [_run_suite(s, tree, python, scratch) for s in suites]
            after = _index_digest(tree)
            dirty = _git(tree, "status", "--porcelain", "--untracked-files=all")
        finally:
            _git(repo, "worktree", "remove", "--force", str(tree))
    unchanged = before == after and not dirty.strip()
    verdict = (
        "PASS" if unchanged and all(r["verdict"] == "PASS" for r in results) else "FAIL"
    )
    return {
        "format": FORMAT,
        "commit": sha,
        "tree": _git(repo, "rev-parse", f"{sha}^{{tree}}").strip(),
        "manifest_path": manifest_path.as_posix(),
        "manifest_sha256": _sha256(manifest_bytes),
        "python": python,
        "index_sha256_before": before,
        "index_sha256_after": after,
        "worktree_unchanged": unchanged,
        "changed_paths": sorted(line[3:] for line in dirty.splitlines()),
        "suites": results,
        "verdict": verdict,
        "reliance": "replay evidence only; not acceptance, release or reliance",
    }


def _refuse_inside(repo: Path, out: Path) -> None:
    target = out.resolve()
    if target == repo.resolve() or repo.resolve() in target.parents:
        raise ReplayError("receipt path must be outside the repository")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--suite", action="append", default=[])
    parser.add_argument("--out", type=Path, help="receipt path outside the repo")
    args = parser.parse_args(argv)
    try:
        if args.out is not None:
            _refuse_inside(args.repo, args.out)
        receipt = replay(
            args.repo, args.commit, args.manifest, args.python, tuple(args.suite)
        )
    except ReplayError as exc:
        print(json.dumps({"status": "REFUSED", "reason": str(exc)}))
        return 2
    text = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.write_text(text)
    else:
        sys.stdout.write(text)
    return 0 if receipt["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
