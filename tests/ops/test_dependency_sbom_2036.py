"""Tests for dependency minimisation audit, lock verification, and CycloneDX SBOM (#2036)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.ops.dependency_sbom import (
    SCIENTIFIC_KPI_CORE,
    audit_dependency_lock,
    build_cyclonedx_sbom,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_live_repo_lock_audit_clean_and_preserves_scientific_core() -> None:
    """Live pyproject.toml and requirements.txt pass strict lock and scientific-core gates."""
    report = audit_dependency_lock(
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "requirements.txt",
    )
    assert report.lock_clean is True
    assert report.missing_direct_pins == ()
    assert report.specifier_violations == ()
    assert report.scientific_core_gaps == ()
    assert report.unpinned_entries == ()
    assert report.duplicate_entries == ()
    assert report.invalid_entries == ()
    assert report.n_direct_dependencies >= len(SCIENTIFIC_KPI_CORE)
    assert report.n_locked_packages >= report.n_direct_dependencies


def test_live_cyclonedx_sbom_is_deterministic_and_digest_bound() -> None:
    """CycloneDX 1.5 SBOM is byte-deterministic and bound to pyproject/requirements SHA-256."""
    sbom_a = build_cyclonedx_sbom(
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "requirements.txt",
    )
    sbom_b = build_cyclonedx_sbom(
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "requirements.txt",
    )
    assert json.dumps(sbom_a, sort_keys=True) == json.dumps(sbom_b, sort_keys=True)
    assert sbom_a["bomFormat"] == "CycloneDX"
    assert sbom_a["specVersion"] == "1.5"
    props = {p["name"]: p["value"] for p in sbom_a["metadata"]["properties"]}
    assert len(props["dutchbay:pyproject_sha256"]) == 64
    assert len(props["dutchbay:requirements_sha256"]) == 64

    by_name = {c["name"]: c for c in sbom_a["components"]}
    assert "numpy" in by_name
    assert by_name["numpy"]["scope"] == "required"
    assert by_name["numpy"]["purl"].startswith("pkg:pypi/numpy@")


def test_audit_detects_missing_scientific_core_and_specifier_violation(
    tmp_path: Path,
) -> None:
    """Missing scientific pins, specifier violations, unpinned entries, and duplicates fail closed."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[project]\n"
        'name = "demo-epc"\n'
        'version = "1.0.0"\n'
        'dependencies = ["numpy>=2.0", "pandas>=2.0,<3.0"]\n',
        encoding="utf-8",
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "numpy==2.4.6\n"
        "numpy==2.4.6\n"
        "pandas==3.0.1\n"
        "scipy>=1.10\n"
        "orphaned-pkg==0.1.0\n",
        encoding="utf-8",
    )

    report = audit_dependency_lock(
        pyproject,
        requirements,
        required_scientific_packages=("numpy", "pandas", "scipy"),
    )
    assert report.lock_clean is False
    assert "numpy" in report.duplicate_entries
    assert any("pandas==3.0.1" in v for v in report.specifier_violations)
    assert "scipy" in report.scientific_core_gaps
    assert "scipy>=1.10" in report.unpinned_entries
    assert "orphaned-pkg" in report.transitive_or_orphan_candidates
    assert report.as_dict()["lock_clean"] is False


def test_optional_specifier_violation_directives_wildcards_markers_and_sbom_refusal(
    tmp_path: Path,
) -> None:
    """Enforce optional-dep specifiers, reject -r/-c/wildcards/markers, and refuse non-clean SBOMs."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[project]\n"
        'name = "demo-epc"\n'
        'version = "1.0.0"\n'
        'dependencies = ["numpy>=2.0"]\n'
        "[project.optional-dependencies]\n"
        'wind = ["py-wake<2.6.20"]\n',
        encoding="utf-8",
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "numpy==2.4.6\n"
        "py-wake==2.6.20\n"
        "scipy==1.2.*\n"
        "packaging==26.3; python_version >= '3.12'\n"
        "-r extra-reqs.txt\n"
        "-c constraints.txt\n",
        encoding="utf-8",
    )

    report = audit_dependency_lock(
        pyproject,
        requirements,
        required_scientific_packages=("numpy",),
    )
    assert report.lock_clean is False
    assert any(
        "py-wake==2.6.20 violates optional[wind] <2.6.20" in v
        for v in report.specifier_violations
    )
    assert "scipy==1.2.*" in report.unpinned_entries
    assert "-r extra-reqs.txt" in report.invalid_entries
    assert "-c constraints.txt" in report.invalid_entries
    assert any("packaging==26.3" in inv for inv in report.invalid_entries)

    with pytest.raises(ValueError, match="non-clean dependency lock"):
        build_cyclonedx_sbom(pyproject, requirements)


def test_transitive_required_not_mislabeled_optional_in_sbom(tmp_path: Path) -> None:
    """Transitive locked dependencies are not mislabeled scope='optional'."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[project]\n"
        'name = "demo-epc"\n'
        'version = "1.0.0"\n'
        'dependencies = ["numpy>=2.0", "pandas>=2.0", "scipy>=1.10", '
        '"pyyaml>=6.0", "pydantic>=2.0", "jinja2>=3.0", "openpyxl>=3.1", '
        '"packaging>=24.0", "hydra-core>=1.3", "omegaconf>=2.3", "numpy-financial>=1.0"]\n'
        "[project.optional-dependencies]\n"
        'wind = ["py-wake<2.6.20"]\n',
        encoding="utf-8",
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "hydra-core==1.3.8\n"
        "jinja2==3.1.6\n"
        "numpy==2.4.6\n"
        "numpy-financial==1.0.0\n"
        "omegaconf==2.3.1\n"
        "openpyxl==3.1.5\n"
        "packaging==26.3\n"
        "pandas==2.3.3\n"
        "py-wake==2.6.19\n"
        "pydantic==2.13.4\n"
        "pyyaml==6.0.3\n"
        "scipy==1.18.1\n"
        "six==1.17.0\n",
        encoding="utf-8",
    )
    sbom = build_cyclonedx_sbom(pyproject, requirements)
    by_name = {c["name"]: c for c in sbom["components"]}
    assert by_name["numpy"]["scope"] == "required"
    assert by_name["six"]["scope"] == "required"
    assert by_name["py-wake"]["scope"] == "optional"
