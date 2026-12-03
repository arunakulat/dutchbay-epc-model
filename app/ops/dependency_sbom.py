"""Dependency minimisation audit, lock verification, and CycloneDX SBOM builder (#2036).

Read-only supply-chain assurance utilities that inspect ``pyproject.toml`` and
``requirements.txt`` without mutating any Python environment or requiring network access.

Key invariants:
- ``pyproject.toml`` is the single abstract source of truth; ``requirements.txt`` is the
  reproducibility lock.
- Scientific and KPI numerical core packages (:data:`SCIENTIFIC_KPI_CORE`) must remain
  strictly pinned and satisfied so dependency minimisation never degrades numerical paths.
- Generated CycloneDX 1.5 SBOM payloads are deterministic and cryptographically bound to
  the exact SHA-256 digests of ``pyproject.toml`` and ``requirements.txt``.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Tuple

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

__all__ = [
    "SCIENTIFIC_KPI_CORE",
    "PyprojectDependencies",
    "LockInventory",
    "DependencyAuditReport",
    "parse_pyproject_dependencies",
    "parse_requirements_lock",
    "audit_dependency_lock",
    "build_cyclonedx_sbom",
]

#: Direct scientific, finance, and KPI numerical packages that must never be dropped
#: during dependency minimisation (#2036).
SCIENTIFIC_KPI_CORE: Tuple[str, ...] = (
    "hydra-core",
    "jinja2",
    "numpy",
    "numpy-financial",
    "omegaconf",
    "openpyxl",
    "packaging",
    "pandas",
    "pydantic",
    "pyyaml",
    "scipy",
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canon(name: str) -> str:
    return str(canonicalize_name(name))


@dataclass(frozen=True)
class PyprojectDependencies:
    """Parsed project metadata and abstract dependencies from ``pyproject.toml``."""

    project_name: str
    project_version: str
    project_license: str
    pyproject_sha256: str
    direct_requirements: Mapping[str, str]
    optional_requirements: Mapping[str, Mapping[str, str]]

    @property
    def all_declared_names(self) -> frozenset[str]:
        names = set(self.direct_requirements.keys())
        for group in self.optional_requirements.values():
            names.update(group.keys())
        return frozenset(names)


@dataclass(frozen=True)
class LockInventory:
    """Parsed reproducibility lock inventory from ``requirements.txt``."""

    requirements_sha256: str
    pinned_versions: Mapping[str, str]
    unpinned_entries: Tuple[str, ...]
    duplicate_entries: Tuple[str, ...]
    invalid_entries: Tuple[str, ...]


@dataclass(frozen=True)
class DependencyAuditReport:
    """Structured audit report binding ``pyproject.toml`` to ``requirements.txt`` (#2036)."""

    pyproject_sha256: str
    requirements_sha256: str
    n_direct_dependencies: int
    n_optional_groups: int
    n_locked_packages: int
    missing_direct_pins: Tuple[str, ...]
    specifier_violations: Tuple[str, ...]
    scientific_core_gaps: Tuple[str, ...]
    unpinned_entries: Tuple[str, ...]
    duplicate_entries: Tuple[str, ...]
    invalid_entries: Tuple[str, ...]
    transitive_or_orphan_candidates: Tuple[str, ...]

    @property
    def lock_clean(self) -> bool:
        """True iff lock is strictly pinned, duplicate-free, valid, and satisfies all direct/core bounds."""
        return not (
            self.missing_direct_pins
            or self.specifier_violations
            or self.scientific_core_gaps
            or self.unpinned_entries
            or self.duplicate_entries
            or self.invalid_entries
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "pyproject_sha256": self.pyproject_sha256,
            "requirements_sha256": self.requirements_sha256,
            "lock_clean": self.lock_clean,
            "n_direct_dependencies": self.n_direct_dependencies,
            "n_optional_groups": self.n_optional_groups,
            "n_locked_packages": self.n_locked_packages,
            "missing_direct_pins": list(self.missing_direct_pins),
            "specifier_violations": list(self.specifier_violations),
            "scientific_core_gaps": list(self.scientific_core_gaps),
            "unpinned_entries": list(self.unpinned_entries),
            "duplicate_entries": list(self.duplicate_entries),
            "invalid_entries": list(self.invalid_entries),
            "n_transitive_or_orphan_candidates": len(
                self.transitive_or_orphan_candidates
            ),
            "transitive_or_orphan_candidates": list(
                self.transitive_or_orphan_candidates
            ),
        }


def parse_pyproject_dependencies(pyproject_path: Path) -> PyprojectDependencies:
    """Parse ``[project]`` abstract dependency declarations from ``pyproject.toml``."""
    raw = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = raw.get("project")
    if not isinstance(project, Mapping):
        raise ValueError("pyproject.toml is missing a [project] table")

    project_name = str(project.get("name", "")).strip()
    project_version = str(project.get("version", "")).strip()
    raw_license = project.get("license", "")
    project_license = (
        str(raw_license.get("text", "")).strip()
        if isinstance(raw_license, Mapping)
        else str(raw_license).strip()
    )

    direct: Dict[str, str] = {}
    for req_str in project.get("dependencies", ()):
        req = Requirement(str(req_str))
        direct[_canon(req.name)] = str(req.specifier)

    optional: Dict[str, Dict[str, str]] = {}
    opt_table = project.get("optional-dependencies", {})
    if isinstance(opt_table, Mapping):
        for group_name, req_list in opt_table.items():
            group_map: Dict[str, str] = {}
            for req_str in req_list:
                req = Requirement(str(req_str))
                # Skip self-referential extras (e.g. dutchbay-epc-model[wind,...])
                if _canon(req.name) == _canon(project_name):
                    continue
                group_map[_canon(req.name)] = str(req.specifier)
            optional[str(group_name)] = group_map

    return PyprojectDependencies(
        project_name=project_name,
        project_version=project_version,
        project_license=project_license,
        pyproject_sha256=_sha256_file(pyproject_path),
        direct_requirements=direct,
        optional_requirements=optional,
    )


def parse_requirements_lock(requirements_path: Path) -> LockInventory:
    """Parse ``requirements.txt`` and verify strict exact-version pinning."""
    pinned: Dict[str, str] = {}
    unpinned: list[str] = []
    duplicates: list[str] = []
    invalid: list[str] = []

    for raw_line in requirements_path.read_text(encoding="utf-8").splitlines():
        # Strip inline comments and whitespace
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        # Flag recursive/index pip directives as invalid so lock_clean fails closed
        if line.startswith(
            (
                "-r ",
                "--requirement",
                "-c ",
                "--constraint",
                "--index-url",
                "--extra-index-url",
            )
        ) or line in {"-r", "-c"}:
            invalid.append(line)
            continue
        if line.startswith("--hash="):
            continue
        if line.startswith(("-e ", "--editable ")) or " @ " in line or "git+" in line:
            unpinned.append(line)
            continue

        # Strip trailing --hash=... tokens for requirement parsing
        req_part = line.split("--hash=", 1)[0].strip().rstrip("\\").strip()
        try:
            req = Requirement(req_part)
        except InvalidRequirement:
            invalid.append(line)
            continue

        if req.marker is not None:
            invalid.append(line)
            continue

        cname = _canon(req.name)
        specs = list(req.specifier)
        if (
            len(specs) == 1
            and specs[0].operator == "=="
            and "*" not in specs[0].version
        ):
            version_str = specs[0].version
            if cname in pinned:
                duplicates.append(cname)
            else:
                pinned[cname] = version_str
        else:
            unpinned.append(line)

    return LockInventory(
        requirements_sha256=_sha256_file(requirements_path),
        pinned_versions=pinned,
        unpinned_entries=tuple(sorted(unpinned)),
        duplicate_entries=tuple(sorted(set(duplicates))),
        invalid_entries=tuple(sorted(invalid)),
    )


def audit_dependency_lock(
    pyproject_path: Path,
    requirements_path: Path,
    *,
    required_scientific_packages: Iterable[str] = SCIENTIFIC_KPI_CORE,
) -> DependencyAuditReport:
    """Audit ``requirements.txt`` against ``pyproject.toml`` and scientific KPI core pins."""
    pyproj = parse_pyproject_dependencies(pyproject_path)
    lock = parse_requirements_lock(requirements_path)

    missing_direct: list[str] = []
    spec_violations: list[str] = []
    for pkg, spec_str in sorted(pyproj.direct_requirements.items()):
        if pkg not in lock.pinned_versions:
            missing_direct.append(pkg)
            continue
        pinned_ver = lock.pinned_versions[pkg]
        if spec_str:
            try:
                if Version(pinned_ver) not in SpecifierSet(spec_str):
                    spec_violations.append(
                        f"{pkg}=={pinned_ver} violates declared {spec_str}"
                    )
            except InvalidVersion:
                spec_violations.append(f"{pkg}=={pinned_ver} has invalid version")

    for group_name, group_reqs in sorted(pyproj.optional_requirements.items()):
        for pkg, spec_str in sorted(group_reqs.items()):
            if pkg not in lock.pinned_versions or not spec_str:
                continue
            pinned_ver = lock.pinned_versions[pkg]
            try:
                if Version(pinned_ver) not in SpecifierSet(spec_str):
                    spec_violations.append(
                        f"{pkg}=={pinned_ver} violates optional[{group_name}] {spec_str}"
                    )
            except InvalidVersion:
                spec_violations.append(f"{pkg}=={pinned_ver} has invalid version")

    scientific_gaps: list[str] = []
    for core_pkg in sorted({_canon(p) for p in required_scientific_packages}):
        if core_pkg not in lock.pinned_versions:
            scientific_gaps.append(core_pkg)

    declared_all = pyproj.all_declared_names
    transitive_or_orphan = tuple(
        sorted(pkg for pkg in lock.pinned_versions if pkg not in declared_all)
    )

    return DependencyAuditReport(
        pyproject_sha256=pyproj.pyproject_sha256,
        requirements_sha256=lock.requirements_sha256,
        n_direct_dependencies=len(pyproj.direct_requirements),
        n_optional_groups=len(pyproj.optional_requirements),
        n_locked_packages=len(lock.pinned_versions),
        missing_direct_pins=tuple(sorted(missing_direct)),
        specifier_violations=tuple(sorted(spec_violations)),
        scientific_core_gaps=tuple(sorted(scientific_gaps)),
        unpinned_entries=lock.unpinned_entries,
        duplicate_entries=lock.duplicate_entries,
        invalid_entries=lock.invalid_entries,
        transitive_or_orphan_candidates=transitive_or_orphan,
    )


def build_cyclonedx_sbom(
    pyproject_path: Path,
    requirements_path: Path,
) -> Dict[str, Any]:
    """Generate a deterministic, hash-bound CycloneDX 1.5 JSON SBOM payload (#2036)."""
    report = audit_dependency_lock(pyproject_path, requirements_path)
    if not report.lock_clean:
        raise ValueError(
            "Cannot build CycloneDX SBOM from non-clean dependency lock: "
            f"missing_direct={list(report.missing_direct_pins)}, "
            f"specifier_violations={list(report.specifier_violations)}, "
            f"scientific_core_gaps={list(report.scientific_core_gaps)}, "
            f"unpinned={list(report.unpinned_entries)}, "
            f"duplicates={list(report.duplicate_entries)}, "
            f"invalid={list(report.invalid_entries)}"
        )

    pyproj = parse_pyproject_dependencies(pyproject_path)
    lock = parse_requirements_lock(requirements_path)
    direct_set = set(pyproj.direct_requirements.keys())
    optional_only_set = pyproj.all_declared_names - direct_set

    components = [
        {
            "type": "library",
            "name": pkg,
            "version": ver,
            "purl": f"pkg:pypi/{pkg}@{ver}",
            "scope": "optional" if pkg in optional_only_set else "required",
        }
        for pkg, ver in sorted(lock.pinned_versions.items())
    ]

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": pyproj.project_name,
                "version": pyproj.project_version,
                "licenses": (
                    [{"expression": pyproj.project_license}]
                    if pyproj.project_license
                    else []
                ),
            },
            "properties": [
                {"name": "dutchbay:pyproject_sha256", "value": pyproj.pyproject_sha256},
                {
                    "name": "dutchbay:requirements_sha256",
                    "value": lock.requirements_sha256,
                },
            ],
        },
        "components": components,
    }
