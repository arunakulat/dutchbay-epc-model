"""Lint guard for LESSON-01 (`give-scripts-unique-names.yaml`): unique script module names.

`scripts/` has no `__init__.py`, so `mypy scripts/` resolves every Python file in a
non-package directory under `scripts/` (including subdirectories such as `scripts/ci/`
or `scripts/analysis/`) by its bare module basename. Two scripts with the same basename
in different non-package folders, or a non-package script sharing a basename with a
top-level repository package/module, breaks `mypy scripts/` basename resolution.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _top_level_python_names(repo_root: Path) -> set[str]:
    """Return top-level Python package and module basenames at ``repo_root``."""
    names: set[str] = set()
    for entry in repo_root.iterdir():
        if entry.is_file() and entry.suffix == ".py":
            names.add(entry.stem)
        elif entry.is_dir() and (entry / "__init__.py").is_file():
            names.add(entry.name)
    return names


def _resolve_script_module_name(py_file: Path, scripts_root: Path) -> str:
    """Resolve the module name that ``mypy scripts/`` assigns to ``py_file``."""
    package_parts: list[str] = []
    cur = py_file.parent
    while cur != scripts_root and (cur / "__init__.py").is_file():
        package_parts.append(cur.name)
        cur = cur.parent
    package_parts.reverse()
    if py_file.name == "__init__.py":
        return ".".join(package_parts) if package_parts else py_file.stem
    return ".".join([*package_parts, py_file.stem])


def find_script_module_conflicts(
    repo_root: Path,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Find duplicate script module names and root-package collisions under ``scripts/``.

    Returns:
        ``(duplicates, root_collisions)`` where each maps a conflicting module name to
        the sorted relative paths under ``repo_root`` that produce it.
    """
    scripts_root = repo_root / "scripts"
    if not scripts_root.is_dir():
        return {}, {}

    by_module: dict[str, list[str]] = defaultdict(list)
    for py_file in sorted(scripts_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        mod_name = _resolve_script_module_name(py_file, scripts_root)
        by_module[mod_name].append(py_file.relative_to(repo_root).as_posix())

    duplicates = {
        mod: paths for mod, paths in sorted(by_module.items()) if len(paths) > 1
    }
    top_level = _top_level_python_names(repo_root)
    root_collisions = {
        mod: paths for mod, paths in sorted(by_module.items()) if mod in top_level
    }
    return duplicates, root_collisions


def test_scripts_have_unique_module_basenames_and_no_root_collisions() -> None:
    """All live files under ``scripts/`` have unique mypy module names."""
    duplicates, root_collisions = find_script_module_conflicts(REPO_ROOT)
    assert not duplicates, f"Duplicate script module names under scripts/: {duplicates}"
    assert not root_collisions, (
        "Script basenames collide with top-level packages/modules: "
        f"{root_collisions}"
    )


def test_synthetic_duplicate_script_basename_is_rejected(tmp_path: Path) -> None:
    """A duplicate basename across two non-package script folders is caught."""
    (tmp_path / "scripts" / "ci").mkdir(parents=True)
    (tmp_path / "scripts" / "dup_tool.py").write_text(
        "def run() -> None:\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "scripts" / "ci" / "dup_tool.py").write_text(
        "def run() -> None:\n    pass\n", encoding="utf-8"
    )

    duplicates, root_collisions = find_script_module_conflicts(tmp_path)
    assert duplicates == {"dup_tool": ["scripts/ci/dup_tool.py", "scripts/dup_tool.py"]}
    assert root_collisions == {}


def test_synthetic_root_package_collision_is_rejected(tmp_path: Path) -> None:
    """A non-package script sharing a top-level package basename is caught."""
    (tmp_path / "hydro_resource").mkdir()
    (tmp_path / "hydro_resource" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "scripts" / "analysis").mkdir(parents=True)
    (tmp_path / "scripts" / "analysis" / "hydro_resource.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )

    duplicates, root_collisions = find_script_module_conflicts(tmp_path)
    assert duplicates == {}
    assert root_collisions == {"hydro_resource": ["scripts/analysis/hydro_resource.py"]}


def test_package_qualified_scripts_do_not_false_positive(tmp_path: Path) -> None:
    """Scripts inside packages with ``__init__.py`` resolve with package prefixes."""
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "scripts" / "pkg_a").mkdir(parents=True)
    (tmp_path / "scripts" / "pkg_a" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "scripts" / "pkg_a" / "config.py").write_text(
        "X = 1\n", encoding="utf-8"
    )
    (tmp_path / "scripts" / "pkg_a" / "__main__.py").write_text("", encoding="utf-8")
    (tmp_path / "scripts" / "pkg_b").mkdir(parents=True)
    (tmp_path / "scripts" / "pkg_b" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "scripts" / "pkg_b" / "__main__.py").write_text("", encoding="utf-8")

    duplicates, root_collisions = find_script_module_conflicts(tmp_path)
    assert duplicates == {}
    assert root_collisions == {}


@pytest.mark.parametrize(
    ("rel_path", "expected"),
    [
        ("scripts/foo.py", "foo"),
        ("scripts/ci/bar.py", "bar"),
        ("scripts/pkg/__init__.py", "pkg"),
        ("scripts/pkg/config.py", "pkg.config"),
    ],
)
def test_resolve_script_module_name_mapping(
    tmp_path: Path, rel_path: str, expected: str
) -> None:
    """Unit check on module-name resolution for package and non-package scripts."""
    scripts_root = tmp_path / "scripts"
    (scripts_root / "ci").mkdir(parents=True)
    (scripts_root / "pkg").mkdir(parents=True)
    (scripts_root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    target = tmp_path / rel_path
    target.write_text("", encoding="utf-8")
    assert _resolve_script_module_name(target, scripts_root) == expected
