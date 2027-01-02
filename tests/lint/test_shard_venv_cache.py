"""Pin the Test Suite shard environment cache (#2183).

Each shard spent ~111s installing dependencies. The ``test`` job now restores the whole
installed Python (setup-python's ``pythonLocation``) from the Actions cache.

- A stale environment must never be reused: the key covers the runner OS, the exact
  interpreter and every install input, and there are no ``restore-keys``.
- Shards only restore. A cache saved from a PR is readable by that PR alone and the Test
  Suite does not run on main, so ``test-env-cache.yml`` builds and saves the environment
  on main with the same recipe and the same key.
- No separate venv: ``sys.prefix`` must stay under setup-python's ``LD_LIBRARY_PATH`` or
  the GWTF checkpoint loader guard refuses (seen on #2189's first run).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from tests.lint._test_suite_workflow import (
    TEST_SUITE_WORKFLOW_PATH,
    load_test_suite_workflow_mapping,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SUITE_PATH = TEST_SUITE_WORKFLOW_PATH
WARM_PATH = WORKFLOWS / "test-env-cache.yml"
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "ci" / "install_test_env.sh"
CACHE_PATH = "${{ env.pythonLocation }}"
INSTALL_INPUTS = (
    "requirements.txt",
    "pyproject.toml",
    "scripts/ci/install_test_env.sh",
)


def _load(path: Path) -> dict[str, Any]:
    if path.resolve() == SUITE_PATH.resolve():
        return load_test_suite_workflow_mapping()
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def _steps(path: Path, job: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _load(path)["jobs"][job]["steps"]
    return steps


def _step(path: Path, job: str, name: str) -> dict[str, Any]:
    matches = [s for s in _steps(path, job) if s.get("name") == name]
    assert len(matches) == 1, f"expected exactly one {name!r} step in {path.name}:{job}"
    return matches[0]


def _index(path: Path, job: str, name: str) -> int:
    return next(i for i, s in enumerate(_steps(path, job)) if s.get("name") == name)


def _suite_restore() -> dict[str, Any]:
    return _step(SUITE_PATH, "test", "Restore cached test environment")


def _warm_steps() -> dict[str, dict[str, Any]]:
    return {s["name"]: s for s in _steps(WARM_PATH, "warm")}


def test_shards_restore_only_and_never_save() -> None:
    step = _suite_restore()
    assert step["id"] == "venv-cache"
    assert str(step["uses"]).startswith("actions/cache/restore@")
    assert step["with"]["path"] == CACHE_PATH
    assert "restore-keys" not in step["with"]
    for s in _steps(SUITE_PATH, "test"):
        uses = str(s.get("uses", ""))
        assert not uses.startswith(("actions/cache@", "actions/cache/save@"))


def test_key_covers_os_interpreter_and_every_install_input() -> None:
    key = str(_suite_restore()["with"]["key"])
    assert key.startswith("test-env-v")
    assert "${{ runner.os }}" in key
    assert "${{ steps.setup-python.outputs.python-version }}" in key
    assert "hashFiles(" + ", ".join(f"'{p}'" for p in INSTALL_INPUTS) + ")" in key


def test_warm_job_saves_on_main_under_the_same_key() -> None:
    # PyYAML reads the bare ``on:`` key as boolean True.
    raw: dict[Any, Any] = yaml.safe_load(WARM_PATH.read_text(encoding="utf-8"))
    triggers: dict[str, Any] = raw["on"] if "on" in raw else raw[True]
    assert triggers["push"]["branches"] == ["main"]
    assert set(INSTALL_INPUTS) <= set(triggers["push"]["paths"])
    assert "workflow_dispatch" in triggers and "schedule" in triggers
    assert "pull_request" not in triggers
    steps = _warm_steps()
    probe = steps["Check for an existing cached test environment"]
    save = steps["Save cached test environment"]
    suite = _suite_restore()["with"]
    assert probe["with"]["lookup-only"] is True
    assert str(save["uses"]).startswith("actions/cache/save@")
    for s in (probe, save):
        assert s["with"]["key"] == suite["key"]
        assert s["with"]["path"] == suite["path"]
    assert (
        steps["Install dependencies"]["run"].strip()
        == "bash scripts/ci/install_test_env.sh"
    )


def test_warm_job_installs_and_saves_only_on_a_miss() -> None:
    # A disabled or inverted Install step would save a bare interpreter under the real key
    # and every shard would then restore it (#2189 assurance advisory).
    steps = _warm_steps()
    miss = "steps.venv-cache.outputs.cache-hit != 'true'"
    assert steps["Check for an existing cached test environment"]["id"] == "venv-cache"
    for name in ("Install dependencies", "Save cached test environment"):
        assert steps[name].get("if") == miss
    order = list(steps)
    assert order.index("Install dependencies") < order.index(
        "Save cached test environment"
    )


def test_warm_job_matches_the_shard_runner_and_interpreter() -> None:
    suite = _load(SUITE_PATH)["jobs"]["test"]
    warm = _load(WARM_PATH)["jobs"]["warm"]
    assert warm["runs-on"] == suite["runs-on"]
    assert (
        suite["strategy"]["matrix"]["python-version"] == "${{ fromJSON('[\"3.12\"]') }}"
    )
    setup = _warm_steps()["Set up Python 3.12"]
    assert setup["id"] == "setup-python"
    assert setup["with"]["python-version"] == "3.12"


def test_cache_runs_between_python_setup_and_install() -> None:
    restore = _index(SUITE_PATH, "test", "Restore cached test environment")
    steps = _steps(SUITE_PATH, "test")
    setup = [
        i
        for i, s in enumerate(steps)
        if str(s.get("uses", "")).startswith("actions/setup-python@")
    ]
    assert len(setup) == 1 and steps[setup[0]].get("id") == "setup-python"
    assert _index(SUITE_PATH, "test", "Start resource monitor") < setup[0] < restore
    assert restore < _index(SUITE_PATH, "test", "Install dependencies")


def test_install_step_uses_the_shared_recipe_without_a_venv() -> None:
    step = _step(SUITE_PATH, "test", "Install dependencies")
    assert step["env"]["ENV_CACHE_HIT"] == "${{ steps.venv-cache.outputs.cache-hit }}"
    run = str(step["run"])
    assert "bash scripts/ci/install_test_env.sh --refresh" in run
    assert "bash scripts/ci/install_test_env.sh\n" in run
    for forbidden in ("python -m venv", "GITHUB_PATH", "VIRTUAL_ENV", "bin/activate"):
        assert forbidden not in run


def test_install_script_recipe() -> None:
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    # A hit only re-registers the checkout; it never resolves dependencies again.
    assert 'python -m pip install --no-deps -e ".[wind,gis,solar]"' in text
    for line in (
        "python -m pip install -r requirements.txt",
        'python -m pip install -e ".[wind,gis,solar]"',
        "python -m pip install pytest pytest-cov pytest-xdist pytest-split pytest-html",
    ):
        assert line in text
    for forbidden in ("python -m venv", "VIRTUAL_ENV", "bin/activate"):
        assert forbidden not in text


def test_install_script_rejects_unknown_arguments() -> None:
    proc = subprocess.run(
        ["bash", str(INSTALL_SCRIPT), "--bogus"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 2
    assert "usage:" in proc.stderr
