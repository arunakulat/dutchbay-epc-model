"""Scenario deletion planning with explicit approval (#2541 intake housekeeping)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

import yaml

from analytics.scenario_yaml_view import bundle_member_paths

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CATALOG_REL = Path("config") / "run_intake" / "catalog.yaml"
_BUNDLE_REL = Path("config") / "run_intake" / "bundles"
_PROTECTED_BRANCHES = frozenset({"main", "master", "origin/main", "origin/master"})
_GOVERNED_VENV_PATHS = (
    Path("/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv"),
    Path("/Volumes/Data backup/MacMini_Downloads/Dutchbay_EPC_Model/.venv"),
)
_SKIP_SCAN_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".venv311",
        ".venv312",
        "venv",
        ".worktrees",
        "__pycache__",
        "outputs",
    }
)
_SHARED_PATH_MARKERS = (
    "config/run_intake/catalog.yaml",
    "config/scenario_form/catalog.yaml",
    "go_with_the_flow_rules",
    "AGENTS.md",
    "tests/conftest",
)


def _committed_stems(root: Path) -> frozenset[str]:
    """Stems of the scenarios that belong to the repository at ``root``.

    Without Git nobody can tell a committed scenario from a draft. The model's own folder
    then counts every scenario as committed; any other folder counts none.
    """
    if (root / ".git").exists():
        names = _run_git(root, "ls-files", "-z", "--", "scenarios").split("\0")
        return frozenset(
            Path(name).stem
            for name in names
            if Path(name).parent == Path("scenarios")
            and Path(name).suffix.lower() in (".yaml", ".yml")
        )
    if root != _REPO_ROOT:
        return frozenset()
    return frozenset(
        path.stem
        for path in (root / "scenarios").iterdir()
        if path.suffix.lower() in (".yaml", ".yml")
    )


def _load_protected_stems(repo_root: Optional[Path] = None) -> frozenset[str]:
    """Every committed scenario, and the extra ones that the intake catalog names (#2698)."""
    root = _REPO_ROOT if repo_root is None else Path(repo_root).resolve()
    return (
        _catalog_protected_stems(root)
        | _committed_stems(root)
        | _committed_stems(_REPO_ROOT)
    )


def protected_scenario_files() -> tuple[str, ...]:
    """The scenario files that the intake page shows as protected."""
    return tuple(f"{stem}.yaml" for stem in sorted(_load_protected_stems()))


def _catalog_protected_stems(repo_root: Path) -> frozenset[str]:
    """Extra protected stems from ``config/run_intake/catalog.yaml``."""
    for cfg_path in (repo_root / _CATALOG_REL, _REPO_ROOT / _CATALOG_REL):
        if not cfg_path.is_file():
            continue
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, Mapping) and "protected_scenario_stems" in raw:
            stems = raw["protected_scenario_stems"]
            if not isinstance(stems, list) or not all(
                isinstance(s, str) and s.strip() for s in stems
            ):
                raise ScenarioLifecycleError(
                    "protected_scenario_stems must be a list of non-empty strings"
                )
            return frozenset(s.strip() for s in stems)
    return frozenset()


class ScenarioLifecycleError(RuntimeError):
    """Refused or incomplete scenario lifecycle operation."""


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

    def payload_without_token(self) -> Dict[str, Any]:
        """Canonical payload signed by ``approval_token``."""
        return {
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
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            **self.payload_without_token(),
            "remote_main_note": self.remote_main_note,
            "approval_token": self.approval_token,
        }


def _compute_plan_token(plan: DeletionPlan) -> str:
    canonical = json.dumps(
        plan.payload_without_token(), sort_keys=True, separators=(",", ":")
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"DELETE-{digest[:12]}"


def _run_git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise ScenarioLifecycleError(
            proc.stderr.strip()
            or proc.stdout.strip()
            or f"git failed: {' '.join(args)}"
        )
    return proc.stdout


def _scenario_stems(files: Sequence[str]) -> List[str]:
    return [Path(f).stem for f in files]


def _matches_stem_boundary(text: str, stem: str) -> bool:
    lowered = text.lower()
    variants = {stem.lower(), stem.replace("_", "-").lower()}
    return any(
        re.search(rf"(?<![a-z0-9_-]){re.escape(variant)}(?![a-z0-9_-])", lowered)
        for variant in variants
        if variant
    )


def _iter_scan_files(repo_root: Path) -> List[Path]:
    root_resolved = repo_root.resolve()
    if (repo_root / ".git").exists():
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "-z"],
            check=False,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise ScenarioLifecycleError(
                proc.stderr.decode("utf-8", errors="replace").strip()
                or "git ls-files failed"
            )
        paths: List[Path] = []
        for raw in proc.stdout.split(b"\x00"):
            if not raw:
                continue
            rel = raw.decode("utf-8", errors="surrogateescape")
            candidate = repo_root / rel
            if candidate.is_symlink():
                continue
            if candidate.is_file() and candidate.resolve().is_relative_to(
                root_resolved
            ):
                paths.append(candidate)
        return paths
    collected: List[Path] = []
    try:
        for path in repo_root.rglob("*"):
            if any(
                part in _SKIP_SCAN_DIRS for part in path.relative_to(repo_root).parts
            ):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            if path.resolve().is_relative_to(root_resolved):
                collected.append(path)
    except OSError as exc:
        raise ScenarioLifecycleError(f"reference scan failed: {exc}") from exc
    return sorted(collected)


def _scan_references(repo_root: Path, needle: str) -> List[Dict[str, Any]]:
    """Fail-closed pure-Python reference scan (no external ``rg`` dependency)."""
    root_resolved = repo_root.resolve()
    rows: List[Dict[str, Any]] = []
    for path in _iter_scan_files(repo_root):
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ScenarioLifecycleError(f"cannot read {path}: {exc}") from exc
        if b"\x00" in raw[:8192]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if needle not in text:
            continue
        rel = path.resolve().relative_to(root_resolved).as_posix()
        for line_no, line in enumerate(text.splitlines(), 1):
            if needle in line:
                rows.append({"path": rel, "match": f"{line_no}:{line.strip()}"})
    return rows


def _list_worktrees(repo_root: Path) -> List[Dict[str, str]]:
    if not (repo_root / ".git").exists():
        return []
    out = _run_git(repo_root, "worktree", "list", "--porcelain")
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
    if not (repo_root / ".git").exists() or not stems:
        return local, remote
    out = _run_git(repo_root, "branch", "-a", "--format=%(refname:short)")
    for ref in out.splitlines():
        ref = ref.strip()
        if not ref or ref in _PROTECTED_BRANCHES:
            continue
        if any(_matches_stem_boundary(ref, stem) for stem in stems):
            if ref.startswith("origin/"):
                remote.append(ref)
            else:
                local.append(ref)
    return sorted(set(local)), sorted(set(remote))


def _protected_venv_paths(repo_root: Path) -> Set[Path]:
    protected: Set[Path] = {path.resolve() for path in _GOVERNED_VENV_PATHS}
    env_venv = os.environ.get("DUTCHBAY_VENV", "").strip()
    if env_venv:
        protected.add(Path(env_venv).resolve())
    protected.add((repo_root / ".venv").resolve())
    return protected


def _is_safe_worktree_venv(
    candidate: Path, repo_root: Path, protected: Set[Path]
) -> bool:
    if candidate.is_symlink() or not candidate.is_dir():
        return False
    resolved = candidate.resolve()
    root_resolved = repo_root.resolve()
    if resolved == root_resolved or not resolved.is_relative_to(root_resolved):
        return False
    for prot in protected:
        if (
            resolved == prot
            or resolved.is_relative_to(prot)
            or prot.is_relative_to(resolved)
        ):
            return False
    return True


def _find_venvs(worktree_paths: Iterable[str], *, repo_root: Path) -> List[str]:
    protected = _protected_venv_paths(repo_root)
    found: List[str] = []
    for base in worktree_paths:
        wt_root = Path(base)
        for name in (".venv", ".venv312", "venv"):
            candidate = wt_root / name
            if _is_safe_worktree_venv(candidate, repo_root, protected):
                found.append(str(candidate))
    return sorted(set(found))


def _bundle_dependents(repo_root: Path, targets: Set[str]) -> List[str]:
    dependents: List[str] = []
    scenario_dir = repo_root / "scenarios"
    bundle_dir = repo_root / _BUNDLE_REL
    search_files: List[Path] = []
    if scenario_dir.is_dir():
        search_files.extend(sorted(scenario_dir.glob("*.yaml")))
    if bundle_dir.is_dir():
        search_files.extend(sorted(bundle_dir.glob("*.yaml")))
    for path in search_files:
        if path.parent == scenario_dir and path.name in targets:
            continue
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            continue
        if not isinstance(config, Mapping):
            continue
        try:
            members = bundle_member_paths(config, scenario_dir=scenario_dir)
        except ValueError as exc:
            raise ScenarioLifecycleError(
                f"invalid bundle pointer in {path.name}: {exc}"
            ) from exc
        for _role, member in members:
            if member.name in targets:
                dependents.append(path.name)
                break
    return sorted(set(dependents))


def _validate_scenario_target_name(raw_name: str) -> str:
    cleaned = raw_name.strip()
    if not cleaned:
        raise ScenarioLifecycleError("empty scenario file name")
    if Path(cleaned).name != cleaned or cleaned in (".", ".."):
        raise ScenarioLifecycleError(
            f"scenario file must be a plain filename, got {raw_name!r}"
        )
    if Path(cleaned).suffix.lower() not in (".yaml", ".yml"):
        raise ScenarioLifecycleError(
            f"scenario file must end with .yaml or .yml, got {raw_name!r}"
        )
    return cleaned


def plan_scenario_deletion(
    scenario_files: Sequence[str],
    *,
    repo_root: Optional[Path] = None,
) -> DeletionPlan:
    """Build a deletion plan; does not mutate the filesystem."""
    root = Path(repo_root or _REPO_ROOT).resolve()
    names = sorted({_validate_scenario_target_name(f) for f in scenario_files if f})
    if not names:
        raise ScenarioLifecycleError("no scenario files named")

    protected_stems = _load_protected_stems(root)
    protected_skip = sorted(n for n in names if Path(n).stem in protected_stems)
    deletable = [n for n in names if n not in protected_skip]
    scenario_dir = (root / "scenarios").resolve()
    paths = [str(scenario_dir / n) for n in deletable]

    refs: List[Dict[str, Any]] = []
    blockers: Set[str] = set()
    target_set = set(deletable)
    for name in deletable:
        for row in _scan_references(root, name):
            rel = row["path"]
            if rel.startswith("scenarios/") and Path(rel).name == name:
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
        if not wt_path or Path(wt_path).resolve() == root:
            continue
        hay = f"{wt_path} {branch}"
        if any(_matches_stem_boundary(hay, stem) for stem in stems):
            matched_worktrees.append(wt)

    local_br, remote_br = _branches_matching(root, stems)
    venvs = _find_venvs((wt["path"] for wt in matched_worktrees), repo_root=root)
    dependents = _bundle_dependents(root, target_set)

    on_main = ""
    if (root / ".git").exists() and deletable:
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
    else:
        on_main = "No git origin/main check performed."

    unsigned = DeletionPlan(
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
    )
    return DeletionPlan(
        schema=unsigned.schema,
        repo_root=unsigned.repo_root,
        scenario_files=unsigned.scenario_files,
        scenario_paths=unsigned.scenario_paths,
        protected_skip=unsigned.protected_skip,
        repository_references=unsigned.repository_references,
        shared_reference_blockers=unsigned.shared_reference_blockers,
        worktrees=unsigned.worktrees,
        local_branches=unsigned.local_branches,
        remote_branches=unsigned.remote_branches,
        local_venvs=unsigned.local_venvs,
        bundle_dependents=unsigned.bundle_dependents,
        remote_main_note=unsigned.remote_main_note,
        approval_token=_compute_plan_token(unsigned),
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
    """Execute a plan after verifying full-plan digest, containment, and protections."""
    if delete_remote_branches:
        raise ScenarioLifecycleError(
            "Direct remote branch deletion is disabled in scenario_lifecycle; "
            "use the governed CLEANUP-01 workflow after verifying GitHub merged_at "
            "and open-PR base guards."
        )
    expected = _compute_plan_token(plan)
    if not secrets.compare_digest(plan.approval_token, expected):
        raise ScenarioLifecycleError("plan approval token does not match plan payload")
    if not secrets.compare_digest(approval_token, expected):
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

    root = Path(plan.repo_root).resolve()
    scenario_dir = (root / "scenarios").resolve()
    protected_stems = _load_protected_stems(root)
    protected_venvs = _protected_venv_paths(root)

    for name in plan.scenario_files:
        if Path(name).stem in protected_stems:
            raise ScenarioLifecycleError(
                f"refusing to delete protected scenario: {name}"
            )

    validated_paths: List[Path] = []
    for raw_path in plan.scenario_paths:
        p = Path(raw_path)
        if p.is_symlink():
            raise ScenarioLifecycleError(f"refusing to delete symlink: {raw_path}")
        if p.suffix.lower() not in (".yaml", ".yml"):
            raise ScenarioLifecycleError(f"refusing non-YAML path: {raw_path}")
        if not p.resolve().is_relative_to(scenario_dir):
            raise ScenarioLifecycleError(
                f"scenario path escapes scenarios directory: {raw_path}"
            )
        if p.stem in protected_stems:
            raise ScenarioLifecycleError(
                f"refusing to delete protected scenario: {p.name}"
            )
        validated_paths.append(p)

    validated_venvs: List[Path] = []
    for raw_venv in plan.local_venvs:
        vp = Path(raw_venv)
        if not _is_safe_worktree_venv(vp, root, protected_venvs):
            raise ScenarioLifecycleError(
                f"refusing to remove protected or unsafe venv: {raw_venv}"
            )
        validated_venvs.append(vp)

    actions: List[str] = []

    for wt in plan.worktrees:
        path = wt.get("path")
        if not path or Path(path).resolve() == root:
            continue
        _run_git(root, "worktree", "remove", path)
        actions.append(f"worktree removed: {path}")

    for vp in validated_venvs:
        shutil.rmtree(vp)
        actions.append(f"venv removed: {vp}")

    for br in plan.local_branches:
        if br in ("main", "master"):
            raise ScenarioLifecycleError(f"refusing to delete protected branch: {br}")
        _run_git(root, "branch", "-D", br)
        actions.append(f"local branch deleted: {br}")

    for p in validated_paths:
        if p.is_file():
            p.unlink()
            actions.append(f"scenario deleted: {p.name}")

    if (root / ".git").exists():
        _run_git(root, "worktree", "prune")
    actions.append(
        "Commit and open a PR to drop scenarios from origin/main; remote branch "
        "deletes require the governed CLEANUP-01 workflow."
    )
    return actions
