"""Scenario deletion planning with explicit approval (#2541 intake housekeeping)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

from analytics.scenario_yaml_view import bundle_member_paths

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCENARIOS = _REPO_ROOT / "scenarios"
_PROTECTED_STEMS = frozenset(
    {
        "dutchbay_lendercase_2025Q4",
        "dutchbay_basecase_2025Q4",
        "example_a",
        "dutchbay_blue_whale_integrated_wind_bess_2026",
    }
)
PROTECTED_SCENARIO_FILES: tuple[str, ...] = tuple(
    f"{stem}.yaml" for stem in sorted(_PROTECTED_STEMS)
)
_SHARED_PATH_MARKERS = (
    "config/run_intake/catalog.yaml",
    "config/scenario_form/catalog.yaml",
    "go_with_the_flow_rules",
    "AGENTS.md",
    "tests/conftest",
)


@dataclass(frozen=True)
class DeletionPlan:
    """Everything that would be removed or needs manual follow-up."""

    schema: str = "dutchbay.scenario_deletion_plan.v1"
    repo_root: str = ""
    scenario_files: tuple[str, ...] = ()
    scenario_paths: tuple[str, ...] = ()
    protected_skip: tuple[str, ...] = ()
    repository_references: tuple[Dict[str, Any], ...] = ()
    shared_reference_blockers: tuple[str, ...] = ()
    worktrees: tuple[Dict[str, str], ...] = ()
    local_branches: tuple[str, ...] = ()
    remote_branches: tuple[str, ...] = ()
    local_venvs: tuple[str, ...] = ()
    bundle_dependents: tuple[str, ...] = ()
    remote_main_note: str = ""
    approval_token: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "repo_root": self.repo_root,
            "scenario_files": list(self.scenario_files),
            "scenario_paths": list(self.scenario_paths),
            "protected_skip": list(self.protected_skip),
            "repository_references": list(self.repository_references),
            "shared_reference_blockers": list(self.shared_reference_blockers),
            "worktrees": list(self.worktrees),
            "local_branches": list(self.local_branches),
            "remote_branches": list(self.remote_branches),
            "local_venvs": list(self.local_venvs),
            "bundle_dependents": list(self.bundle_dependents),
            "remote_main_note": self.remote_main_note,
            "approval_token": self.approval_token,
        }


class ScenarioLifecycleError(RuntimeError):
    """Refused or incomplete scenario lifecycle operation."""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _run_git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise ScenarioLifecycleError(proc.stderr.strip() or proc.stdout.strip())
    return proc.stdout


def _scenario_stems(files: Sequence[str]) -> List[str]:
    return [Path(f).stem for f in files]


def _rg_references(repo_root: Path, needle: str) -> List[Dict[str, Any]]:
    proc = subprocess.run(
        [
            "rg",
            "-n",
            "--glob",
            "!.git/*",
            "--glob",
            "!.venv/*",
            "--glob",
            "!**/.worktrees/**",
            needle,
            str(repo_root),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode not in (0, 1):
        return []
    rows: List[Dict[str, Any]] = []
    for line in proc.stdout.splitlines()[:200]:
        if ":" not in line:
            continue
        path, rest = line.split(":", 1)
        if path.startswith(str(repo_root)):
            path = str(Path(path).relative_to(repo_root))
        rows.append({"path": path, "match": rest.strip()})
    return rows


def _list_worktrees(repo_root: Path) -> List[Dict[str, str]]:
    try:
        out = _run_git(repo_root, "worktree", "list", "--porcelain")
    except ScenarioLifecycleError:
        return []
    entries: List[Dict[str, str]] = []
    current: Dict[str, str] = {}
    for line in out.splitlines():
        if line.startswith("worktree "):
            if current:
                entries.append(current)
            current = {"path": line.split(" ", 1)[1].strip()}
        elif line.startswith("branch "):
            current["branch"] = line.split(" ", 1)[1].strip()
        elif line == "bare":
            current["bare"] = "true"
    if current:
        entries.append(current)
    return entries


def _branches_matching(
    repo_root: Path, stems: Sequence[str]
) -> tuple[List[str], List[str]]:
    local: List[str] = []
    remote: List[str] = []
    try:
        out = _run_git(repo_root, "branch", "-a", "--format=%(refname:short)")
    except ScenarioLifecycleError:
        return local, remote
    for ref in out.splitlines():
        ref = ref.strip()
        if not ref or ref in ("main", "master", "origin/main", "origin/master"):
            continue
        lowered = ref.lower()
        for stem in stems:
            token = stem.replace("_", "-").lower()
            if token in lowered or stem.lower() in lowered:
                if ref.startswith("origin/"):
                    remote.append(ref)
                else:
                    local.append(ref)
                break
    return sorted(set(local)), sorted(set(remote))


def _find_venvs(worktree_paths: Iterable[str]) -> List[str]:
    found: List[str] = []
    for base in worktree_paths:
        root = Path(base)
        for name in (".venv", ".venv312", "venv"):
            candidate = root / name
            if candidate.is_dir():
                found.append(str(candidate))
    return sorted(found)


def _bundle_dependents(repo_root: Path, targets: Set[str]) -> List[str]:
    import yaml

    dependents: List[str] = []
    for path in sorted((repo_root / "scenarios").glob("*.yaml")):
        if path.name in targets:
            continue
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            continue
        if not isinstance(config, Mapping):
            continue
        for _role, member in bundle_member_paths(
            config, scenario_dir=repo_root / "scenarios"
        ):
            if member.name in targets:
                dependents.append(path.name)
                break
    return sorted(set(dependents))


def plan_scenario_deletion(
    scenario_files: Sequence[str],
    *,
    repo_root: Optional[Path] = None,
) -> DeletionPlan:
    """Build a deletion plan; does not mutate the filesystem."""
    root = Path(repo_root or _REPO_ROOT).resolve()
    names = sorted({Path(f).name for f in scenario_files if f})
    if not names:
        raise ScenarioLifecycleError("no scenario files named")

    protected_skip = sorted(n for n in names if Path(n).stem in _PROTECTED_STEMS)
    deletable = [n for n in names if n not in protected_skip]
    paths = [str(root / "scenarios" / n) for n in deletable]

    refs: List[Dict[str, Any]] = []
    blockers: Set[str] = set()
    target_set = set(deletable)
    for name in deletable:
        for row in _rg_references(root, name):
            rel = row["path"]
            if rel.startswith("scenarios/") and rel.endswith(name):
                continue
            refs.append(row)
            if any(marker in rel for marker in _SHARED_PATH_MARKERS):
                blockers.add(rel)

    stems = _scenario_stems(deletable)
    worktrees = _list_worktrees(root)
    matched_worktrees: List[Dict[str, str]] = []
    for wt in worktrees:
        wt_path = wt.get("path", "")
        branch = wt.get("branch", "")
        if wt_path == str(root):
            continue
        hay = f"{wt_path} {branch}".lower()
        if any(stem.lower() in hay or stem.replace("_", "-") in hay for stem in stems):
            matched_worktrees.append(wt)

    local_br, remote_br = _branches_matching(root, stems)
    venvs = _find_venvs(wt["path"] for wt in matched_worktrees)
    dependents = _bundle_dependents(root, target_set)

    on_main = ""
    try:
        for name in deletable:
            _run_git(root, "cat-file", "-e", f"origin/main:scenarios/{name}")
        on_main = (
            "All listed scenarios exist on origin/main. Removing them from the canonical "
            "tree requires a merged pull request; this tool only performs local deletion "
            "after explicit approval, then you commit and open a PR."
        )
    except ScenarioLifecycleError:
        on_main = (
            "At least one file is absent from origin/main or origin is unreachable; "
            "local-only cleanup may still apply."
        )

    plan_body = json.dumps(
        {
            "scenario_files": deletable,
            "paths": paths,
            "refs_count": len(refs),
            "worktrees": matched_worktrees,
        },
        sort_keys=True,
    )
    token = _sha256_text(plan_body)[:16]

    return DeletionPlan(
        repo_root=str(root),
        scenario_files=tuple(deletable),
        scenario_paths=tuple(paths),
        protected_skip=tuple(protected_skip),
        repository_references=tuple(refs),
        shared_reference_blockers=tuple(sorted(blockers)),
        worktrees=tuple(matched_worktrees),
        local_branches=tuple(local_br),
        remote_branches=tuple(remote_br),
        local_venvs=tuple(venvs),
        bundle_dependents=tuple(dependents),
        remote_main_note=on_main,
        approval_token=f"DELETE-{token}",
    )


def format_deletion_plan_markdown(plan: DeletionPlan) -> str:
    """Human-readable plan for terminal / PR evidence."""
    lines = [
        "# Scenario deletion plan",
        "",
        f"Approval token: `{plan.approval_token}`",
        "",
        "## Scenario YAML files",
    ]
    for name in plan.scenario_files:
        lines.append(f"- `scenarios/{name}`")
    if plan.protected_skip:
        lines.append("")
        lines.append("## Skipped (protected)")
        for name in plan.protected_skip:
            lines.append(f"- `{name}`")
    if plan.bundle_dependents:
        lines.append("")
        lines.append(
            "## Bundle scenarios that reference a member (delete or edit first)"
        )
        for name in plan.bundle_dependents:
            lines.append(f"- `{name}`")
    if plan.shared_reference_blockers:
        lines.append("")
        lines.append("## Shared catalog references (manual disentangle before delete)")
        for path in plan.shared_reference_blockers:
            lines.append(f"- `{path}`")
    if plan.repository_references:
        lines.append("")
        lines.append("## Other repository references (first 40)")
        for row in plan.repository_references[:40]:
            lines.append(f"- `{row['path']}`: `{row['match']}`")
        if len(plan.repository_references) > 40:
            lines.append(f"- … and {len(plan.repository_references) - 40} more")
    if plan.worktrees:
        lines.append("")
        lines.append("## Git worktrees")
        for wt in plan.worktrees:
            lines.append(f"- `{wt.get('path')}` ({wt.get('branch', 'detached')})")
    if plan.local_branches or plan.remote_branches:
        lines.append("")
        lines.append("## Branches")
        for br in plan.local_branches:
            lines.append(f"- local `{br}`")
        for br in plan.remote_branches:
            lines.append(f"- remote `{br}` (not deleted automatically)")
    if plan.local_venvs:
        lines.append("")
        lines.append("## Worktree virtualenvs")
        for v in plan.local_venvs:
            lines.append(f"- `{v}`")
    lines.extend(["", "## origin/main", "", plan.remote_main_note, ""])
    return "\n".join(lines)


def apply_scenario_deletion(
    plan: DeletionPlan,
    *,
    approval_token: str,
    delete_remote_branches: bool = False,
) -> List[str]:
    """Execute a plan after the user supplies the approval token."""
    if approval_token != plan.approval_token:
        raise ScenarioLifecycleError("approval token does not match plan")
    if plan.bundle_dependents:
        raise ScenarioLifecycleError(
            "bundle scenarios still reference a member: "
            + ", ".join(plan.bundle_dependents)
        )
    if plan.shared_reference_blockers:
        raise ScenarioLifecycleError(
            "shared references must be cleared first: "
            + ", ".join(plan.shared_reference_blockers)
        )

    root = Path(plan.repo_root)
    actions: List[str] = []

    for wt in plan.worktrees:
        path = wt.get("path")
        if not path or path == str(root):
            continue
        subprocess.run(["git", "worktree", "remove", "--force", path], check=False)
        actions.append(f"worktree removed: {path}")

    for venv in plan.local_venvs:
        if Path(venv).is_dir() and str(root / ".venv") not in venv:
            subprocess.run(["rm", "-rf", venv], check=False)
            actions.append(f"venv removed: {venv}")

    for br in plan.local_branches:
        if br not in ("main", "master"):
            subprocess.run(["git", "-C", str(root), "branch", "-D", br], check=False)
            actions.append(f"local branch deleted: {br}")

    if delete_remote_branches:
        for br in plan.remote_branches:
            if br.startswith("origin/") and br not in ("origin/main", "origin/master"):
                subprocess.run(
                    ["git", "-C", str(root), "push", "origin", "--delete", br[7:]],
                    check=False,
                )
                actions.append(f"remote branch delete requested: {br}")

    for path in plan.scenario_paths:
        p = Path(path)
        if p.is_file():
            p.unlink()
            actions.append(f"scenario deleted: {p.name}")

    subprocess.run(["git", "-C", str(root), "worktree", "prune"], check=False)
    actions.append(
        "Commit and open a PR to drop scenarios from origin/main; remote branch "
        "deletes are opt-in only."
    )
    return actions
