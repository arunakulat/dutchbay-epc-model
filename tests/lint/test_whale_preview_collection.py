"""The local preview must exclude exactly the full-history physical receipt."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = "scripts.ci.whale_preview_collection"
RECEIPT = "tests/grid/test_base_candidate_physical_receipt.py"


def test_preview_plugin_ignores_only_the_paired_grid_receipt(tmp_path: Path) -> None:
    for name in (RECEIPT, "tests/grid/test_other.py", "tests/finance/test_ordinary.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_case():\n    assert True\n", encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}

    def collect(extra: list[str]) -> set[str]:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "-p",
                "no:cacheprovider",
                *extra,
                "tests/",
            ],
            cwd=tmp_path,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        return {
            line
            for line in result.stdout.splitlines()
            if line.startswith("tests/") and "::" in line
        }

    reference = collect([])
    assert reference == {
        f"{RECEIPT}::test_case",
        "tests/grid/test_other.py::test_case",
        "tests/finance/test_ordinary.py::test_case",
    }
    assert collect(["-p", PLUGIN]) == reference - {f"{RECEIPT}::test_case"}


def test_make_preview_uses_explicit_plugin_without_touching_default_test() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    for target in (
        "test-whale-core-preview",
        "test-whale-extended-preview",
        "test-web-publication",
    ):
        recipe = makefile.split(f"\n{target}:\n", 1)[1].split("\n\n", 1)[0]
        assert f"-p {PLUGIN} tests/" in recipe
    default = makefile.split("\ntest:\n", 1)[1].split("\n\n", 1)[0]
    assert PLUGIN not in default
