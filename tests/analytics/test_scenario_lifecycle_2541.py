"""Scenario deletion planning and safety guards (#2541)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from analytics import scenario_lifecycle as lifecycle
from analytics.scenario_lifecycle import (
    DeletionPlan,
    ScenarioLifecycleError,
    apply_scenario_deletion,
    format_deletion_plan_markdown,
    plan_scenario_deletion,
    protected_scenario_files,
)

REPO = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
INTEGRATED = "dutchbay_blue_whale_integrated_wind_bess_2026.yaml"


def _init_git_repo(root: Path) -> None:
    subprocess.run(
        ["git", "init", "-b", "main", str(root)], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.name", "Tester"],
        check=True,
        capture_output=True,
    )


def test_plan_skips_protected_scenarios() -> None:
    stale = "a_draft_nobody_committed.yaml"
    assert LENDER in protected_scenario_files()
    plan = plan_scenario_deletion([LENDER, INTEGRATED, "example_a.yaml", stale])
    assert LENDER in plan.protected_skip
    assert INTEGRATED in plan.protected_skip
    assert "example_a.yaml" in plan.protected_skip
    assert plan.scenario_files == (stale,)
    assert plan.approval_token.startswith("DELETE-")
    assert len(plan.approval_token) == len("DELETE-") + 12
    md = format_deletion_plan_markdown(plan)
    assert plan.approval_token in md


def test_every_committed_scenario_is_protected(tmp_path: Path) -> None:
    """No project is protected by name, and none is left out (#2698)."""
    committed = {p.name for p in (REPO / "scenarios").glob("*.yaml")}
    named = {"mullikulam_2x50mw_mannar.yaml", "blue_whale_wind_lot5b_2026.yaml"}
    assert named < committed <= set(protected_scenario_files())
    # The model's scenarios stay protected in another folder too.
    plan = plan_scenario_deletion(sorted(named), repo_root=tmp_path)
    assert set(plan.protected_skip) == named and not plan.scenario_files


def test_a_copy_without_git_protects_everything_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "scenarios" / "any_project.yaml").write_text("project: {}\n", "utf-8")
    monkeypatch.setattr(lifecycle, "_REPO_ROOT", tmp_path)
    assert protected_scenario_files() == ("any_project.yaml",)
    assert plan_scenario_deletion(["any_project.yaml"]).scenario_files == ()


def test_pure_python_plan_and_apply_in_tmp_fixture(tmp_path: Path) -> None:
    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    target = scen_dir / "obsolete_demo.yaml"
    target.write_text("project:\n  name: Obsolete\n", encoding="utf-8")
    ref_file = tmp_path / "notes.md"
    ref_file.write_text("mentions obsolete_demo.yaml\n", encoding="utf-8")
    cfg_dir = tmp_path / "config" / "run_intake"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "catalog.yaml").write_text(
        "protected_scenario_stems:\n  - keep_me\n", encoding="utf-8"
    )
    (scen_dir / "keep_me.yaml").write_text("project:\n  name: Keep\n", encoding="utf-8")

    # Protected stem loaded from config/run_intake/catalog.yaml.
    plan = plan_scenario_deletion(
        ["keep_me.yaml", "obsolete_demo.yaml"], repo_root=tmp_path
    )
    assert plan.protected_skip == ("keep_me.yaml",)
    assert any(r["path"] == "notes.md" for r in plan.repository_references)

    # Tampered payload invalidates full-plan approval token.
    tampered = DeletionPlan(**{**plan.to_dict(), "repository_references": ()})
    with pytest.raises(ScenarioLifecycleError, match="does not match plan payload"):
        apply_scenario_deletion(tampered, approval_token=plan.approval_token)

    with pytest.raises(ScenarioLifecycleError, match="approval token does not match"):
        apply_scenario_deletion(plan, approval_token="DELETE-000000000000")

    actions = apply_scenario_deletion(plan, approval_token=plan.approval_token)
    assert not target.exists()
    assert any("obsolete_demo.yaml" in a for a in actions)


def test_refuses_bundle_dependent_shared_blocker_traversal_and_protected_venv(
    tmp_path: Path,
) -> None:
    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    member = scen_dir / "member_demo.yaml"
    member.write_text("project:\n  name: Member\n", encoding="utf-8")
    bundle_dir = tmp_path / "config" / "run_intake" / "bundles"
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "bundle.yaml").write_text(
        "run_intake:\n  bundle:\n    members:\n      - file: member_demo.yaml\n",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text("member_demo.yaml\n", encoding="utf-8")
    plan = plan_scenario_deletion(["member_demo.yaml"], repo_root=tmp_path)
    assert plan.bundle_dependents == ("bundle.yaml",)
    assert "AGENTS.md" in plan.shared_reference_blockers
    with pytest.raises(ScenarioLifecycleError, match="bundle scenarios"):
        apply_scenario_deletion(plan, approval_token=plan.approval_token)

    with pytest.raises(ScenarioLifecycleError, match="plain filename"):
        plan_scenario_deletion(["../escape.yaml"], repo_root=tmp_path)
    with pytest.raises(ScenarioLifecycleError, match=".yaml or .yml"):
        plan_scenario_deletion(["notes.txt"], repo_root=tmp_path)

    # Clear bundle, test shared blocker refusal.
    (bundle_dir / "bundle.yaml").unlink()
    plan2 = plan_scenario_deletion(["member_demo.yaml"], repo_root=tmp_path)
    with pytest.raises(ScenarioLifecycleError, match="shared references"):
        apply_scenario_deletion(plan2, approval_token=plan2.approval_token)

    # Governed/root .venv is never eligible for removal.
    from analytics.scenario_lifecycle import (
        _compute_plan_token,
        _is_safe_worktree_venv,
        _protected_venv_paths,
    )

    root_venv = tmp_path / ".venv"
    root_venv.mkdir()
    prot = _protected_venv_paths(tmp_path)
    assert _is_safe_worktree_venv(root_venv, tmp_path, prot) is False
    safe_venv = tmp_path / "wt" / ".venv"
    safe_venv.mkdir(parents=True)
    assert _is_safe_worktree_venv(safe_venv, tmp_path, prot) is True

    unsigned = DeletionPlan(
        repo_root=str(tmp_path.resolve()),
        scenario_files=("member_demo.yaml",),
        scenario_paths=(str(member.resolve()),),
        local_venvs=(str(root_venv),),
    )
    bad_venv_plan = DeletionPlan(
        **{**unsigned.to_dict(), "approval_token": _compute_plan_token(unsigned)}
    )
    with pytest.raises(ScenarioLifecycleError, match="protected or unsafe venv"):
        apply_scenario_deletion(
            bad_venv_plan, approval_token=bad_venv_plan.approval_token
        )


def test_git_worktree_branch_and_cli_json_first(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    scen_dir = repo / "scenarios"
    scen_dir.mkdir()
    target = scen_dir / "temp_case.yaml"
    target.write_text("project:\n  name: Temp\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "--", ".", ":!scenarios/temp_case.yaml"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "--allow-empty", "-m", "init"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "branch", "feat/temp-case"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "branch", "feat/temp-case-v2"],
        check=True,
        capture_output=True,
    )
    plan_file = tmp_path / "plan.json"
    cmd = [sys.executable, str(REPO / "scripts" / "scenario_lifecycle.py")]
    res = subprocess.run(
        [
            *cmd,
            "command=plan",
            f"repo_root={repo}",
            "scenarios=temp_case.yaml",
            f"out={plan_file}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(res.stdout)
    assert payload["local_branches"] == ["feat/temp-case"]
    apply_res = subprocess.run(
        [
            *cmd,
            "apply",
            "--plan",
            str(plan_file),
            "--approve",
            payload["approval_token"],
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    applied = json.loads(apply_res.stdout)
    assert applied["ok"] is True
    assert not target.exists()

    # Worktree matching, clean removal (no --force), and dirty refusal.
    wt_dir = tmp_path / "temp-case"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            str(wt_dir),
            "-b",
            "feat/temp-case-wt",
        ],
        check=True,
        capture_output=True,
    )
    target.write_text("project:\n  name: Temp2\n", encoding="utf-8")
    plan_wt = plan_scenario_deletion(["temp_case.yaml"], repo_root=repo)
    assert any(Path(w["path"]).resolve() == wt_dir.resolve() for w in plan_wt.worktrees)
    (wt_dir / "dirty.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(ScenarioLifecycleError):
        apply_scenario_deletion(plan_wt, approval_token=plan_wt.approval_token)
    (wt_dir / "dirty.txt").unlink()
    apply_scenario_deletion(plan_wt, approval_token=plan_wt.approval_token)
    assert not wt_dir.exists()

    # Branches & _find_venvs & non-YAML path refusal in apply.
    from analytics.scenario_lifecycle import _compute_plan_token, _load_protected_stems

    bad_cfg = tmp_path / "badcfg"
    (bad_cfg / "config" / "run_intake").mkdir(parents=True)
    (bad_cfg / "config" / "run_intake" / "catalog.yaml").write_text(
        "protected_scenario_stems: not-a-list\n", encoding="utf-8"
    )
    with pytest.raises(ScenarioLifecycleError, match="protected_scenario_stems"):
        _load_protected_stems(bad_cfg)

    u_badext = DeletionPlan(
        repo_root=str(repo.resolve()),
        scenario_files=("x.txt",),
        scenario_paths=(str((repo / "scenarios" / "x.txt").resolve()),),
    )
    p_badext = DeletionPlan(
        **{**u_badext.to_dict(), "approval_token": _compute_plan_token(u_badext)}
    )
    with pytest.raises(ScenarioLifecycleError, match="non-YAML"):
        apply_scenario_deletion(p_badext, approval_token=p_badext.approval_token)

    u_esc = DeletionPlan(
        repo_root=str(repo.resolve()),
        scenario_files=("esc.yaml",),
        scenario_paths=(str((tmp_path / "esc.yaml").resolve()),),
    )
    p_esc = DeletionPlan(
        **{**u_esc.to_dict(), "approval_token": _compute_plan_token(u_esc)}
    )
    with pytest.raises(ScenarioLifecycleError, match="escapes"):
        apply_scenario_deletion(p_esc, approval_token=p_esc.approval_token)

    u_br = DeletionPlan(
        repo_root=str(repo.resolve()),
        scenario_files=("x.yaml",),
        scenario_paths=(str((repo / "scenarios" / "x.yaml").resolve()),),
        local_branches=("main",),
    )
    p_br = DeletionPlan(
        **{**u_br.to_dict(), "approval_token": _compute_plan_token(u_br)}
    )
    with pytest.raises(ScenarioLifecycleError, match="protected branch"):
        apply_scenario_deletion(p_br, approval_token=p_br.approval_token)


def test_lifecycle_markdown_binary_skip_symlink_and_remote_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from analytics import scenario_lifecycle as mod

    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    (scen_dir / "x.yaml").write_text("project:\n  name: X\n", encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"x.yaml\x00binary")
    (tmp_path / "badutf8.txt").write_bytes(b"\xff\xfe x.yaml")
    plan = plan_scenario_deletion(["x.yaml"], repo_root=tmp_path)
    assert not any(r["path"] == "bin.dat" for r in plan.repository_references)
    assert not any(r["path"] == "badutf8.txt" for r in plan.repository_references)

    # Full markdown rendering across >40 references, worktrees, branches, venvs.
    rich = DeletionPlan(
        repo_root=str(tmp_path),
        scenario_files=("x.yaml",),
        scenario_paths=(str(scen_dir / "x.yaml"),),
        protected_skip=("keep.yaml",),
        bundle_dependents=("b.yaml",),
        shared_reference_blockers=("AGENTS.md",),
        repository_references=tuple(
            {"path": f"f{i}.py", "match": f"{i}:x.yaml"} for i in range(45)
        ),
        worktrees=({"path": str(tmp_path / "wt"), "branch": "refs/heads/feat/x"},),
        local_branches=("feat/x",),
        remote_branches=("origin/feat/x",),
        local_venvs=(str(tmp_path / "wt" / ".venv"),),
        remote_main_note="note",
        approval_token="DELETE-000000000000",
    )
    md = format_deletion_plan_markdown(rich)
    assert "… and 5 more" in md
    assert "remote `origin/feat/x`" in md
    assert "Worktree virtualenvs" in md
    assert "Bundle scenarios" in md

    # Symlink and protected stem refused in apply_scenario_deletion.
    outside = tmp_path / "outside.yaml"
    outside.write_text("a: 1\n", encoding="utf-8")
    link = scen_dir / "link.yaml"
    link.symlink_to(outside)
    u_link = DeletionPlan(
        repo_root=str(tmp_path.resolve()),
        scenario_files=("link.yaml",),
        scenario_paths=(str(link),),
    )
    p_link = DeletionPlan(
        **{
            **u_link.to_dict(),
            "approval_token": mod._compute_plan_token(u_link),
        }
    )
    with pytest.raises(ScenarioLifecycleError, match="symlink"):
        apply_scenario_deletion(p_link, approval_token=p_link.approval_token)

    u_prot = DeletionPlan(
        repo_root=str(tmp_path.resolve()),
        scenario_files=("example_a.yaml",),
        scenario_paths=(str(scen_dir / "example_a.yaml"),),
    )
    p_prot = DeletionPlan(
        **{
            **u_prot.to_dict(),
            "approval_token": mod._compute_plan_token(u_prot),
        }
    )
    with pytest.raises(ScenarioLifecycleError, match="protected scenario"):
        apply_scenario_deletion(p_prot, approval_token=p_prot.approval_token)

    # Direct remote branch deletion fails closed without calling git.
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(mod, "_run_git", lambda _r, *a: calls.append(a) or "")
    for remote_ref in ("origin/feat/x", "origin/main"):
        u_rem = DeletionPlan(
            repo_root=str(tmp_path.resolve()),
            scenario_files=("x.yaml",),
            scenario_paths=(str(scen_dir / "x.yaml"),),
            remote_branches=(remote_ref,),
        )
        p_rem = DeletionPlan(
            **{**u_rem.to_dict(), "approval_token": mod._compute_plan_token(u_rem)}
        )
        with pytest.raises(ScenarioLifecycleError, match="CLEANUP-01"):
            apply_scenario_deletion(
                p_rem,
                approval_token=p_rem.approval_token,
                delete_remote_branches=True,
            )
    assert calls == []


def test_scenario_lifecycle_cli_refuses_omegaconf_interpolation_without_leaking_env_secret(
    tmp_path: Path,
) -> None:
    """#2909: scripts/scenario_lifecycle.py blocks ${...} interpolation and never leaks env secrets."""
    import os

    sentinel = "SENTINEL_LIFECYCLE_JWT_SECRET_DO_NOT_LEAK_2909"
    env = {**os.environ, "DUTCHBAY_JWT_SECRET": sentinel}
    cmd = [sys.executable, str(REPO / "scripts" / "scenario_lifecycle.py")]

    payloads = [
        [
            "plan",
            "--scenarios",
            "a.yaml",
            "--out",
            str(tmp_path / "${oc.env:DUTCHBAY_JWT_SECRET}.json"),
        ],
        [
            "command=plan",
            "scenarios=a.yaml",
            f"out={tmp_path}/${{oc.env:DUTCHBAY_JWT_SECRET}}.json",
        ],
        ["apply", "--plan", "p.json", "--approve", "${oc.env:DUTCHBAY_JWT_SECRET}"],
        ["command=${oc.env:DUTCHBAY_JWT_SECRET}"],
    ]
    for cli_args in payloads:
        res = subprocess.run(
            [*cmd, *cli_args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode != 0
        assert sentinel not in res.stdout
        assert sentinel not in res.stderr
        assert "interpolation syntax" in res.stderr
    for created in tmp_path.rglob("*"):
        assert sentinel not in str(created)
