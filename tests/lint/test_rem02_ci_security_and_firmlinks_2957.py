"""Regression guards for REM-02 (#2957): CI workflow pinning, docs/*.py gate, macOS firmlinks, and script/test hardening."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
_PINNED_SHA_USES_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def _iter_uses(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "uses" and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_iter_uses(value))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_iter_uses(item))
    return found


def test_all_workflows_pin_uses_to_40_hex_sha_and_declare_top_level_permissions() -> (
    None
):
    """Every workflow action reference must be pinned to a 40-hex commit SHA and declare top-level permissions."""
    workflows = sorted(WORKFLOWS_DIR.glob("*.yml"))
    assert len(workflows) == 15  # 19 minus 4 retired experimental whale-*.yml (#2041)
    for wf_path in workflows:
        doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        assert isinstance(doc, dict), wf_path.name
        assert (
            "permissions" in doc
        ), f"{wf_path.name} missing top-level permissions: block"
        uses_refs = _iter_uses(doc)
        assert uses_refs, f"{wf_path.name} has no uses: entries"
        for ref in uses_refs:
            assert _PINNED_SHA_USES_RE.fullmatch(
                ref
            ), f"{wf_path.name} uses mutable ref {ref!r} instead of 40-hex commit SHA"

    test_suite = yaml.safe_load(
        (WORKFLOWS_DIR / "test-suite.yml").read_text(encoding="utf-8")
    )
    assert test_suite["permissions"] == {"contents": "read"}
    assert test_suite["jobs"]["coverage"]["permissions"] == {
        "contents": "read",
        "checks": "write",
        "pull-requests": "write",
    }


def _run_test_suite_classifier(tmp_path: Path, rel_path: str) -> dict[str, str]:
    """Execute the real test-suite.yml `changes` classifier in an isolated git repo."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def git(*args: str) -> str:
        res = subprocess.run(
            ["git", *args],
            cwd=repo,
            env=git_env,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    git("init", "-q", "-b", "main")
    (repo / "scripts" / "ci").mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "scripts" / "ci" / "classify_grid_study_paths.py",
        repo / "scripts" / "ci" / "classify_grid_study_paths.py",
    )
    (repo / "config").mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "config" / "grid_ci_policy.json",
        repo / "config" / "grid_ci_policy.json",
    )
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    base_sha = git("rev-parse", "HEAD")

    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# change\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", f"add {rel_path}")

    workflow = yaml.safe_load(
        (WORKFLOWS_DIR / "test-suite.yml").read_text(encoding="utf-8")
    )
    step = next(
        s for s in workflow["jobs"]["changes"]["steps"] if s.get("id") == "classify"
    )
    script = (
        step["run"]
        .replace("${{ github.event_name }}", "pull_request")
        .replace("${{ github.event.pull_request.base.sha }}", base_sha)
    )
    assert "${{" not in script

    github_output = tmp_path / "github_output.txt"
    github_output.write_text("", encoding="utf-8")
    github_summary = tmp_path / "github_summary.txt"
    github_summary.write_text("", encoding="utf-8")
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir()

    env = {
        **git_env,
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "GITHUB_OUTPUT": str(github_output),
        "GITHUB_STEP_SUMMARY": str(github_summary),
        "RUNNER_TEMP": str(runner_temp),
        "PR_DRAFT": "false",
    }
    subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed: dict[str, str] = {}
    for line in github_output.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            parsed[k] = v
    return parsed


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_test_suite_classifier_distinguishes_docs_md_from_docs_py(
    tmp_path: Path,
) -> None:
    """docs/foo.md is docs_only=true while docs/research/foo.py triggers full suite."""
    md_out = _run_test_suite_classifier(tmp_path / "md_case", "docs/foo.md")
    assert md_out["suite_disposition"] == "docs_only"
    assert md_out["code_changed"] == "false"

    py_out = _run_test_suite_classifier(tmp_path / "py_case", "docs/research/foo.py")
    assert py_out["suite_disposition"] == "full"
    assert py_out["code_changed"] == "true"


def test_firmlink_guards_accept_os_temp_and_reject_hostile_symlinks(
    tmp_path: Path,
) -> None:
    """OS temp/firmlink paths succeed while hostile leaf/parent symlinks are rejected."""
    from scripts import gwtf_checkpoint_readiness as ready
    from scripts import gwtf_checkpoint_receipt as receipt
    from scripts import list_analyses

    temp_probe = Path(tempfile.gettempdir()) / "rem02_probe_nonexistent_2957.json"
    assert ready.external_path(temp_probe) == temp_probe.resolve()
    assert receipt.safe_external(temp_probe) == temp_probe.resolve()

    if sys.platform == "darwin" and Path("/tmp").is_symlink():
        tmp_probe = Path("/tmp") / "rem02_probe_nonexistent_2957.json"
        assert ready.external_path(tmp_probe) == tmp_probe.resolve()
        assert receipt.safe_external(tmp_probe) == tmp_probe.resolve()

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    real_file = real_dir / "target.yaml"
    real_file.write_text("schema: x\n", encoding="utf-8")

    # Hostile leaf symlink rejected.
    leaf_link = tmp_path / "leaf_link.yaml"
    leaf_link.symlink_to(real_file)
    with pytest.raises(ready.ReadinessError, match="symlink"):
        ready.external_path(leaf_link)
    with pytest.raises(ValueError, match="symlink"):
        receipt.safe_external(leaf_link)
    with pytest.raises(ValueError, match="symlink"):
        list_analyses._check_safe_catalogue_path(leaf_link)

    # Hostile ancestor directory symlink inside tmp_path rejected.
    dir_link = tmp_path / "alias_dir"
    dir_link.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ready.ReadinessError, match="symlink"):
        ready.external_path(dir_link / "target.yaml")
    with pytest.raises(ValueError, match="symlink"):
        receipt.safe_external(dir_link / "target.yaml")
    with pytest.raises(ValueError, match="symlink"):
        list_analyses._check_safe_catalogue_path(dir_link / "target.yaml")


def test_check_magic_constants_skips_untracked_symlinks(tmp_path: Path) -> None:
    """ARCH-01 iter_sources skips untracked files and symlinks in a git repo."""
    from scripts.ci import check_magic_constants as arch01

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    tracked = tmp_path / "tracked.py"
    tracked.write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.py"], cwd=tmp_path, check=True)

    untracked_link = tmp_path / "camp_mqm.py"
    untracked_link.symlink_to(tmp_path / "missing_target.py")

    found = [p.name for p in arch01.iter_sources(tmp_path)]
    assert found == ["tracked.py"]


def test_import_hygiene_and_strict_defaults_for_rem02_scripts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Importing helper scripts produces no sys.exit or stdout noise and validate defaults strict."""
    import importlib

    import dutchbay_bootstrap
    from scripts import export_to_excel
    from scripts.ci import model_guard
    from scripts.ci import validate as ci_validate

    importlib.reload(dutchbay_bootstrap)
    captured = capsys.readouterr()
    assert "dutchbay_bootstrap.py: module imported" not in captured.out
    assert hasattr(model_guard, "main")
    assert hasattr(export_to_excel, "export_to_excel")

    # Strict is the default when mode/VALIDATION_MODE are unset.
    with pytest.raises(ValueError, match="Unknown Financing_Terms keys"):
        ci_validate.validate_params_dict({"Financing_Terms": {"bogus_key": 1}})
