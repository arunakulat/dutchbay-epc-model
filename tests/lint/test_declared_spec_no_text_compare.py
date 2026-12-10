"""Callers must not compare ``declared_spec`` as text (#1435 item 2).

``app.ops.extras.PackageStatus.declared_spec`` carries a pin exactly as the answering
artifact wrote it. The same pin reads ``>=70,<71`` from ``pyproject.toml`` and
``<71,>=70`` once installed metadata has round-tripped it through ``Requirement``
(#1267). ``app/ops/extras.py`` itself compares ``SpecifierSet`` objects, so it is
correct, but a caller that string-compares the field passes or fails depending on
which artifact answered.

This guard walks production code (everything outside ``tests/``) and refuses:

* a comparison (``==``, ``!=``, ``in``, ``not in``, ``is``, ``is not``) with an
  operand that reads ``declared_spec`` as ``x.declared_spec``, ``x["declared_spec"]``
  or ``x.get("declared_spec")``;
* a text-matching method (``startswith``, ``endswith``, ``find``, ``index``,
  ``count``) called on such a read.

Rendering the text, as ``app/reports/dbpl/print_core.py`` and
``scripts/verify_deployment.py`` do, is allowed. Compare
``packaging.specifiers.SpecifierSet(spec)`` values instead of text.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FIELD = "declared_spec"
#: The module that owns the field compares SpecifierSet objects already.
OWNER = Path("app/ops/extras.py")
EXCLUDED_DIRS = frozenset(
    {
        "tests",
        "legacy_tests",
        ".venv",
        ".git",
        "node_modules",
        "__pycache__",
    }
)
TEXT_METHODS = frozenset({"startswith", "endswith", "find", "index", "count"})


def _reads_field(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == FIELD
    if isinstance(node, ast.Subscript):
        key = node.slice
        return isinstance(key, ast.Constant) and key.value == FIELD
    if isinstance(node, ast.Call):
        func = node.func
        return (
            isinstance(func, ast.Attribute)
            and func.attr == "get"
            and bool(node.args)
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == FIELD
        )
    return False


def find_text_comparisons(source: str, filename: str = "<string>") -> list[int]:
    """Return the line numbers of text comparisons on ``declared_spec`` in ``source``."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source, filename=filename)):
        if isinstance(node, ast.Compare):
            if any(_reads_field(op) for op in (node.left, *node.comparators)):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in TEXT_METHODS
                and _reads_field(func.value)
            ):
                lines.append(node.lineno)
    return sorted(lines)


def _production_files() -> list[Path]:
    files: list[Path] = []
    for path in REPO_ROOT.rglob("*.py"):
        rel = path.relative_to(REPO_ROOT)
        if rel == OWNER or EXCLUDED_DIRS.intersection(rel.parts[:-1]):
            continue
        files.append(path)
    return files


def test_no_production_caller_compares_declared_spec_as_text() -> None:
    offenders: list[str] = []
    for path in _production_files():
        source = path.read_text(encoding="utf-8")
        if FIELD not in source:
            continue
        rel = path.relative_to(REPO_ROOT)
        offenders.extend(
            f"{rel}:{line}" for line in find_text_comparisons(source, str(rel))
        )
    assert not offenders, (
        "declared_spec is artifact-dependent text (#1435). Compare SpecifierSet "
        f"values instead: {offenders}"
    )


def test_the_scan_reaches_the_known_renderers() -> None:
    """The two known callers render the field; the scan must see both."""
    scanned = {p.relative_to(REPO_ROOT).as_posix() for p in _production_files()}
    assert "app/reports/dbpl/print_core.py" in scanned
    assert "scripts/verify_deployment.py" in scanned


def test_positive_controls_are_caught() -> None:
    source = "\n".join(
        [
            'a = pkg.declared_spec == ">=70,<71"',
            'b = row["declared_spec"] != expected',
            'c = ">=70" in status.get("declared_spec")',
            'd = pkg.declared_spec.startswith(">=")',
            'e = expected == pkg["declared_spec"]',
        ]
    )
    assert find_text_comparisons(source) == [1, 2, 3, 4, 5]


def test_rendering_and_specifierset_use_are_allowed() -> None:
    source = "\n".join(
        [
            'msg = f"violates {pkg.declared_spec}"',
            "spec = SpecifierSet(pkg.declared_spec)",
            "ok = SpecifierSet(pkg.declared_spec) == SpecifierSet(other)",
            'label = row["declared_spec"] or "unpinned"',
            "other = pkg.name == 'x'",
        ]
    )
    assert find_text_comparisons(source) == []
