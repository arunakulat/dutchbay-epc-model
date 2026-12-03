"""Exercise legacy bootstrap selection through the canonical environment contract."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

import pytest

import dutchbay_bootstrap as bootstrap
import dutchbay_environment as environment

ROOT = Path(__file__).resolve().parents[2]


def _inert_environment(path: Path) -> None:
    """Create an inert layout fixture; the probe is mocked, never executed."""
    executable = path / "bin" / "python"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    executable.chmod(0o755)


@dataclass
class Probe:
    """Record selected interpreters and perturb observed health independently."""

    checkout: Path
    shared: Path
    overrides: dict[str, object] = field(default_factory=dict)
    interpreters: list[Path] = field(default_factory=list)

    def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        """Return observations for the actual canonical validator to judge."""
        interpreter = Path(command[0])
        self.interpreters.append(interpreter)
        assert cwd == self.checkout
        assert env["PYTHONPATH"].split(":")[0] == str(self.checkout)
        installed = {
            pin.canonical_name: pin.version
            for pin in environment.load_dependency_lock(ROOT / "requirements.txt")
        }
        payload: dict[str, object] = {
            "python_version_info": [3, 12, 16],
            "python_version": "3.12.16",
            "python_executable": str(interpreter),
            "python_prefix": str(interpreter.parent.parent.resolve()),
            "installed_distributions": installed,
            "import_path": str(self.checkout / "analytics" / "__init__.py"),
            "project_install_url": None,
            "editable_project_install": False,
            "foreign_checkout_paths": [],
        }
        payload.update(self.overrides)
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Probe:
    """Isolate layout fixtures while retaining real resolution and validation."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    for name in (
        "pyproject.toml",
        "go_with_the_flow_rules_v3_0_clean.csv",
        "requirements.txt",
    ):
        (checkout / name).write_bytes((ROOT / name).read_bytes())
    shared = tmp_path / "persistent" / ".venv"
    _inert_environment(shared)
    observed = Probe(checkout.resolve(), shared.resolve())
    monkeypatch.setattr(bootstrap, "REPO_ROOT", observed.checkout)
    monkeypatch.setenv("DUTCHBAY_VENV", str(observed.shared))
    monkeypatch.setattr(environment.subprocess, "run", observed.run)
    return observed


def _result() -> bootstrap.CheckResult:
    """Read the existing environment result without writing a bootstrap report."""
    return next(
        item
        for item in bootstrap.validate_repo_structure()
        if item.name == "venv:virtualenv"
    )


def test_configured_shared_environment_wins_over_nearby_layouts(probe: Probe) -> None:
    _inert_environment(probe.checkout / ".venv")
    _inert_environment(probe.checkout.parent / ".venv")

    result = _result()

    assert result.ok is True
    assert str(probe.shared) in (result.details or "")
    assert "selection_source=DUTCHBAY_VENV" in (result.details or "")
    assert probe.interpreters == [probe.shared / "bin" / "python"]


def test_unset_selection_uses_canonical_checkout_fallback(
    probe: Probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DUTCHBAY_VENV")
    _inert_environment(probe.checkout / ".venv")

    result = _result()

    assert result.ok is True
    assert "selection_source=portable_fallback" in (result.details or "")
    assert probe.interpreters == [probe.checkout / ".venv" / "bin" / "python"]


@pytest.mark.parametrize("configured", ["", "relative/.venv", "missing"])
def test_invalid_explicit_selection_never_uses_nearby_layouts(
    probe: Probe, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    _inert_environment(probe.checkout / ".venv")
    _inert_environment(probe.checkout.parent / ".venv")
    selected = (
        str(probe.checkout.parent / "absent") if configured == "missing" else configured
    )
    monkeypatch.setenv("DUTCHBAY_VENV", selected)

    result = _result()

    assert result.ok is False
    assert result.details
    assert not probe.interpreters


def test_parent_environment_is_not_a_portable_fallback(
    probe: Probe, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DUTCHBAY_VENV")
    _inert_environment(probe.checkout.parent / ".venv")

    result = _result()

    assert result.ok is False
    assert str(probe.checkout / ".venv") in (result.details or "")
    assert not probe.interpreters


def test_incomplete_selected_layout_is_not_reported_healthy(probe: Probe) -> None:
    (probe.shared / "bin" / "python").unlink()

    result = _result()

    assert result.ok is False
    assert "executable missing" in (result.details or "")
    assert not probe.interpreters


def test_locked_dependency_drift_is_not_reported_healthy(probe: Probe) -> None:
    installed = {
        pin.canonical_name: pin.version
        for pin in environment.load_dependency_lock(ROOT / "requirements.txt")
    }
    required = environment.load_environment_policy().required_distributions[0]
    installed[environment.canonical_distribution_name(required)] = "0.invalid"
    probe.overrides["installed_distributions"] = installed

    result = _result()

    assert result.ok is False
    assert "drifted" in (result.details or "")


@pytest.mark.parametrize(
    ("overrides", "diagnostic"),
    [
        (
            {"python_version_info": [3, 13, 0], "python_version": "3.13.0"},
            "Python 3.12",
        ),
        ({"python_prefix": "/another-runtime"}, "prefix mismatch"),
        ({"installed_distributions": {}}, "missing governed distributions"),
        ({"import_path": "/another-checkout/analytics/__init__.py"}, "Active import"),
        ({"editable_project_install": True}, "editable DutchBay installation"),
        ({"foreign_checkout_paths": ["/another-checkout"]}, "path-contaminated"),
    ],
)
def test_canonical_health_refusals_remain_failed_bootstrap_results(
    probe: Probe, overrides: dict[str, object], diagnostic: str
) -> None:
    probe.overrides.update(overrides)

    result = _result()

    assert result.ok is False
    assert diagnostic in (result.details or "")
    assert probe.interpreters == [probe.shared / "bin" / "python"]
