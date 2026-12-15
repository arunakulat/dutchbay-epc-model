"""Bounded static import guard for retired and legacy AEP analytics (#1615).

Complements ``tests/lint/test_aep_analytics_cluster_boundary.py`` with checks
on the enumerated production paths:
1. The three retired AEP modules (``aep_summary_builder``, ``pipeline_aep_v14``,
   ``monte_carlo_aep``) remain absent at their module paths; direct AST imports
   are checked across ``finance/``, ``wind_resource/``, ``app/`` and ``analytics/``.
2. Direct AST imports of the legacy AEP cluster are checked in ``finance/``
   and ``wind_resource/``, supporting the canonical ``wind_resource/``
   frozen-export route to finance.
3. Direct AST imports of the interface schemas (``wind_interface_schema``,
   ``era5_interface_schema``) are checked in finance, wind_resource, app,
   ``analytics/evaluation_v14.py`` and ``analytics/pipeline_v14_enhanced.py``.
   Schema-guard registration via ``analytics.schema_guard._MODULE_IMPORTS``
   (#2281) remains outside this scan.
4. The legacy injector guard also checks wildcard imports from its package
   and qualified attribute references resolved to static import bindings via
   LibCST, on the production paths enumerated by its test. The compatibility
   package initializer is excluded from that scan. Live losses-model imports
   are permitted.

These checks are not a whole-program dependency proof: indirect assignment
and alias data flow, dynamic imports or reflective lookup, and paths outside
the enumerated scan roots are not exhaustively covered.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final, Iterable

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider, QualifiedNameProvider
from libcst.metadata.scope_provider import QualifiedNameSource

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

RETIRED_AEP_MODULES: Final[frozenset[str]] = frozenset(
    {
        "analytics.wind.aep_summary_builder",
        "analytics.wind.pipeline_aep_v14",
        "analytics.simulation.monte_carlo_aep",
    }
)

SCHEMA_GUARD_ONLY_INTERFACE_MODULES: Final[frozenset[str]] = frozenset(
    {
        "analytics.wind.wind_interface_schema",
        "analytics.wind.era5_interface_schema",
    }
)

FULL_LEGACY_AEP_CLUSTER: Final[frozenset[str]] = (
    RETIRED_AEP_MODULES
    | SCHEMA_GUARD_ONLY_INTERFACE_MODULES
    | frozenset(
        {
            "analytics.wind.mc_aep_weibull",
            "analytics.wind.aep_tornado",
            "analytics.capital_risk_layer_v14",
        }
    )
)


def _resolve_import_from_module(
    node: ast.ImportFrom,
    filename: str,
) -> str:
    """Resolve absolute and relative ``from ... import ...`` base module paths."""
    return _resolve_module(node.module or "", node.level, filename)


def _resolve_module(mod: str, level: int, filename: str) -> str:
    """Resolve a dotted import name against its repo-relative package."""
    if level == 0:
        return mod
    parts = list(Path(filename).parts[:-1])
    drop = level - 1
    if drop > len(parts):
        return mod
    anchor = parts[: len(parts) - drop] if drop else parts
    return ".".join([*anchor, mod] if mod else anchor)


def _find_forbidden_imports_in_source(
    source: str,
    *,
    filename: str,
    forbidden_modules: frozenset[str],
) -> list[tuple[str, int, str]]:
    """Return ``(filename, lineno, imported_target)`` for any forbidden AST import."""
    tree = ast.parse(source, filename=filename)
    hits: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for target in forbidden_modules:
                    if alias.name == target or alias.name.startswith(target + "."):
                        hits.append((filename, node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            mod = _resolve_import_from_module(node, filename)
            if not mod:
                continue
            for target in forbidden_modules:
                if mod == target or mod.startswith(target + "."):
                    hits.append((filename, node.lineno, mod))
                else:
                    parent, _, leaf = target.rpartition(".")
                    if mod == parent and any(
                        a.name == leaf
                        or (
                            a.name == "*"
                            and target == "analytics.wind.integrate_aep_into_config"
                        )
                        for a in node.names
                    ):
                        hits.append((filename, node.lineno, f"{mod}.{leaf}"))
    if forbidden_modules == LEGACY_INJECTOR_IMPORTS:
        hits.extend(_find_qualified_injector_uses(source, filename=filename))
    return hits


class _QualifiedInjectorCollector(cst.CSTVisitor):
    """Resolve imported package aliases without treating shadowed locals as imports."""

    METADATA_DEPENDENCIES = (QualifiedNameProvider, PositionProvider)

    def __init__(self, filename: str) -> None:
        self.filename = filename
        self.hits: list[tuple[str, int, str]] = []

    def visit_Import(self, node: cst.Import) -> bool:
        return False  # Direct imports are already covered by the AST pass.

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        return False

    def visit_Attribute(self, node: cst.Attribute) -> bool:
        for name in self.get_metadata(QualifiedNameProvider, node, set()):
            if name.source != QualifiedNameSource.IMPORT:
                continue
            bare = name.name.lstrip(".")
            target = _resolve_module(bare, len(name.name) - len(bare), self.filename)
            if any(
                target == forbidden or target.startswith(forbidden + ".")
                for forbidden in LEGACY_INJECTOR_IMPORTS
            ):
                line = self.get_metadata(PositionProvider, node).start.line
                self.hits.append((self.filename, line, target))
        return True


def _find_qualified_injector_uses(
    source: str, *, filename: str
) -> list[tuple[str, int, str]]:
    """Detect qualified references to the legacy injector via static import bindings."""
    if not any(
        target.rsplit(".", 1)[-1] in source for target in LEGACY_INJECTOR_IMPORTS
    ):
        return []
    collector = _QualifiedInjectorCollector(filename)
    MetadataWrapper(cst.parse_module(source)).visit(collector)
    return collector.hits


def _scan_paths(
    roots: Iterable[Path],
    *,
    forbidden_modules: frozenset[str],
) -> list[tuple[str, int, str]]:
    violations: list[tuple[str, int, str]] = []
    for root in roots:
        if not root.exists():
            continue
        files = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for file_path in files:
            rel = str(file_path.relative_to(REPO_ROOT))
            source = file_path.read_text(encoding="utf-8")
            violations.extend(
                _find_forbidden_imports_in_source(
                    source, filename=rel, forbidden_modules=forbidden_modules
                )
            )
    return violations


def test_retired_aep_modules_stay_absent_and_unimported() -> None:
    for mod in sorted(RETIRED_AEP_MODULES):
        mod_path = REPO_ROOT / (mod.replace(".", "/") + ".py")
        assert (
            not mod_path.exists()
        ), f"Retired AEP module reappeared on disk: {mod_path}"

    violations = _scan_paths(
        [
            REPO_ROOT / "finance",
            REPO_ROOT / "wind_resource",
            REPO_ROOT / "app",
            REPO_ROOT / "analytics",
        ],
        forbidden_modules=RETIRED_AEP_MODULES,
    )
    assert violations == [], f"Unexpected imports of retired AEP modules: {violations}"


def test_finance_and_wind_resource_never_import_legacy_aep_cluster() -> None:
    violations = _scan_paths(
        [REPO_ROOT / "finance", REPO_ROOT / "wind_resource"],
        forbidden_modules=FULL_LEGACY_AEP_CLUSTER,
    )
    assert violations == [], (
        "finance/ and wind_resource/ must not import retired AEP cluster modules "
        f"(frozen-export contract #1615): {violations}"
    )


def test_production_entrypoints_never_directly_import_schema_guarded_aep_schemas() -> (
    None
):
    violations = _scan_paths(
        [
            REPO_ROOT / "finance",
            REPO_ROOT / "wind_resource",
            REPO_ROOT / "app",
            REPO_ROOT / "analytics" / "evaluation_v14.py",
            REPO_ROOT / "analytics" / "pipeline_v14_enhanced.py",
        ],
        forbidden_modules=SCHEMA_GUARD_ONLY_INTERFACE_MODULES,
    )
    assert violations == [], (
        "Live entrypoints outside analytics.schema_guard must not directly import "
        f"AEP interface schemas: {violations}"
    )


def test_hostile_ast_negative_controls_and_live_losses_model_exemption() -> None:
    hostile_samples = [
        ("synthetic_hostile.py", "import analytics.wind.pipeline_aep_v14\n"),
        ("synthetic_hostile.py", "import analytics.wind.aep_summary_builder as sb\n"),
        ("synthetic_hostile.py", "from analytics.wind import mc_aep_weibull\n"),
        (
            "synthetic_hostile.py",
            "from analytics.wind.era5_interface_schema import ERA5Schema\n",
        ),
        (
            "synthetic_hostile.py",
            "from analytics.simulation.monte_carlo_aep import run_mc\n",
        ),
        ("analytics/wind/caller.py", "from . import aep_summary_builder\n"),
        ("analytics/sub/caller.py", "from ..wind import pipeline_aep_v14\n"),
    ]
    for fname, sample in hostile_samples:
        hits = _find_forbidden_imports_in_source(
            sample,
            filename=fname,
            forbidden_modules=FULL_LEGACY_AEP_CLUSTER,
        )
        assert len(hits) == 1, f"Expected hostile import to be caught: {sample!r}"

    live_losses_sample = "from analytics.wind.losses_model import apply_losses\n"
    assert (
        _find_forbidden_imports_in_source(
            live_losses_sample,
            filename="live_caller.py",
            forbidden_modules=FULL_LEGACY_AEP_CLUSTER,
        )
        == []
    )


LEGACY_INJECTOR_IMPORTS: Final[frozenset[str]] = frozenset(
    {"analytics.wind.wind_integration", "analytics.wind.integrate_aep_into_config"}
)


def test_production_paths_do_not_import_legacy_injector() -> None:
    roots = [
        REPO_ROOT / name
        for name in ("finance", "wind_resource", "app", "api", "scripts")
    ]
    roots.extend(REPO_ROOT.glob("*.py"))
    roots.extend(
        path
        for path in (REPO_ROOT / "analytics").rglob("*.py")
        if path != REPO_ROOT / "analytics/wind/__init__.py"
    )
    assert _scan_paths(roots, forbidden_modules=LEGACY_INJECTOR_IMPORTS) == []


def test_legacy_injector_import_controls() -> None:
    for source in (
        "import analytics.wind.wind_integration as wi",
        "from analytics.wind.wind_integration import integrate_aep_into_config",
        "from analytics.wind import integrate_aep_into_config as inject",
        "from analytics.wind import wind_integration",
        "from . import integrate_aep_into_config",
    ):
        assert _find_forbidden_imports_in_source(
            source,
            filename="analytics/wind/caller.py",
            forbidden_modules=LEGACY_INJECTOR_IMPORTS,
        ), source
    assert not _find_forbidden_imports_in_source(
        "from wind_resource.cashflow_adapter import adapter",
        filename="finance/caller.py",
        forbidden_modules=LEGACY_INJECTOR_IMPORTS,
    )


def test_legacy_injector_qualified_and_wildcard_controls() -> None:
    """Catch ordinary qualified access without banning unrelated wind-package users."""
    hostile = (
        (
            "finance/caller.py",
            "import analytics.wind as w\nw.integrate_aep_into_config(config={})",
        ),
        (
            "finance/caller.py",
            "from analytics import wind as w\nw.wind_integration.integrate_aep_into_config(config={})",
        ),
        (
            "finance/caller.py",
            "import analytics.wind\nanalytics.wind.integrate_aep_into_config(config={})",
        ),
        (
            "finance/caller.py",
            "from analytics.wind import *\nintegrate_aep_into_config(config={})",
        ),
        (
            "analytics/sub/caller.py",
            "from .. import wind as w\nw.integrate_aep_into_config(config={})",
        ),
        ("analytics/wind/caller.py", "from . import *"),
        (
            "finance/caller.py",
            "import analytics as a\na.wind.integrate_aep_into_config(config={})",
        ),
    )
    for filename, source in hostile:
        assert _find_forbidden_imports_in_source(
            source, filename=filename, forbidden_modules=LEGACY_INJECTOR_IMPORTS
        ), source
    allowed = (
        "import analytics.wind as w\nw.derive_capacity_factor_from_aep(aep_gwh=1)",
        "from analytics.wind import losses_model as lm\nlm.DEFAULT_WIND_LOSSES",
        "import unrelated as w\nw.integrate_aep_into_config(config={})",
        "import analytics.wind as w\ndef f(w):\n    return w.integrate_aep_into_config()",
        "from wind_resource import cashflow_adapter as w\nw.integrate_aep_into_config()",
        "import analytics.wind as w\n# w.integrate_aep_into_config()",
    )
    for source in allowed:
        assert not _find_forbidden_imports_in_source(
            source,
            filename="finance/caller.py",
            forbidden_modules=LEGACY_INJECTOR_IMPORTS,
        ), source
