"""Pin the Test Suite shard environment cache (#2183).

Each shard spent ~111s installing dependencies. The ``test`` job now restores the whole
installed Python (setup-python's ``pythonLocation``) from ``actions/cache``. A stale
environment must never be reused, so the key covers the runner OS, the exact interpreter
and every install input (both dependency files and the workflow holding the install
recipe), and there are no ``restore-keys`` (a partial match would restore an environment
built for other requirements).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-suite.yml"
CACHE_PATH = "${{ env.pythonLocation }}"


def _steps() -> list[dict[str, Any]]:
    loaded: dict[str, Any] = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = loaded["jobs"]["test"]["steps"]
    return steps


def _step(name: str) -> dict[str, Any]:
    matches = [s for s in _steps() if s.get("name") == name]
    assert len(matches) == 1, f"expected exactly one {name!r} step"
    return matches[0]


def _index(name: str) -> int:
    return next(i for i, s in enumerate(_steps()) if s.get("name") == name)


def test_cache_step_restores_the_test_venv() -> None:
    step = _step("Restore cached test environment")
    assert step["id"] == "venv-cache"
    assert str(step["uses"]).startswith("actions/cache@")
    assert step["with"]["path"] == CACHE_PATH


def test_cache_key_covers_os_interpreter_and_dependency_inputs() -> None:
    key = str(_step("Restore cached test environment")["with"]["key"])
    assert "${{ runner.os }}" in key
    assert "${{ steps.setup-python.outputs.python-version }}" in key
    assert (
        "hashFiles('requirements.txt', 'pyproject.toml', '.github/workflows/test-suite.yml')"
        in key
    )


def test_cache_never_restores_a_partial_match() -> None:
    assert "restore-keys" not in _step("Restore cached test environment")["with"]


def test_setup_python_exposes_the_exact_version_for_the_key() -> None:
    setup = [
        s
        for s in _steps()
        if str(s.get("uses", "")).startswith("actions/setup-python@")
    ]
    assert len(setup) == 1
    assert setup[0].get("id") == "setup-python"


def test_cache_runs_between_python_setup_and_install() -> None:
    restore = _index("Restore cached test environment")
    assert _index("Start resource monitor") < restore
    assert restore < _index("Install dependencies")
    setup = next(
        i
        for i, s in enumerate(_steps())
        if str(s.get("uses", "")).startswith("actions/setup-python@")
    )
    assert setup < restore


def test_install_keeps_setup_pythons_interpreter() -> None:
    step = _step("Install dependencies")
    assert step["env"]["ENV_CACHE_HIT"] == "${{ steps.venv-cache.outputs.cache-hit }}"
    run = str(step["run"])
    # No separate venv: sys.prefix must stay under setup-python's LD_LIBRARY_PATH, or the
    # GWTF checkpoint loader guard refuses (seen on #2189's first run).
    for forbidden in ("python -m venv", "GITHUB_PATH", "VIRTUAL_ENV", "bin/activate"):
        assert forbidden not in run
    # A cache hit only re-registers the checkout; it never resolves dependencies again.
    assert 'python -m pip install --no-deps -e ".[wind,gis,solar]"' in run
    # A miss rebuilds the full environment exactly as before.
    for line in (
        "python -m pip install -r requirements.txt",
        'python -m pip install -e ".[wind,gis,solar]"',
        "python -m pip install pytest pytest-cov pytest-xdist pytest-split pytest-html",
    ):
        assert line in run
