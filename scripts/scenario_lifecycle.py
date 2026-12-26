#!/usr/bin/env python3
"""Plan or apply scenario YAML deletion with explicit owner approval (#2541).

Supports both OmegaConf ``key=value`` overrides and flag syntax without ``argparse``,
emitting JSON-first stdout::

    python scripts/scenario_lifecycle.py plan --scenarios a.yaml,b.yaml --out plan.json
    python scripts/scenario_lifecycle.py command=plan scenarios=a.yaml,b.yaml
    python scripts/scenario_lifecycle.py apply --plan plan.json --approve DELETE-xxxxxxxxxxxx

Never deletes protected canonical scenarios or origin/main by itself.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from omegaconf import OmegaConf
from omegaconf.errors import OmegaConfBaseException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.scenario_lifecycle import (  # noqa: E402
    DeletionPlan,
    ScenarioLifecycleError,
    apply_scenario_deletion,
    format_deletion_plan_markdown,
    plan_scenario_deletion,
)


@dataclass
class LifecycleCliConfig:
    """Structured OmegaConf schema for ``scripts/scenario_lifecycle.py``."""

    command: str = ""
    repo_root: str = str(Path(__file__).resolve().parents[1])
    scenarios: Optional[str] = None
    request: Optional[str] = None
    out: Optional[str] = None
    markdown: Optional[str] = None
    plan: Optional[str] = None
    approve: Optional[str] = None
    delete_remote_branches: bool = False


_VALUE_FLAGS: Dict[str, str] = {
    "--repo-root": "repo_root",
    "--scenarios": "scenarios",
    "--request": "request",
    "--out": "out",
    "--markdown": "markdown",
    "--plan": "plan",
    "--approve": "approve",
}
_BOOL_FLAGS: Dict[str, str] = {
    "--delete-remote-branches": "delete_remote_branches",
}


def _normalize_argv(raw_args: Sequence[str]) -> List[str]:
    dotlist: List[str] = []
    positionals: List[str] = []
    idx = 0
    while idx < len(raw_args):
        token = raw_args[idx]
        if token in _BOOL_FLAGS:
            dotlist.append(f"{_BOOL_FLAGS[token]}=true")
            idx += 1
        elif token in _VALUE_FLAGS:
            if idx + 1 >= len(raw_args):
                raise ScenarioLifecycleError(f"missing value for {token}")
            dotlist.append(f"{_VALUE_FLAGS[token]}={raw_args[idx + 1]}")
            idx += 2
        elif "=" in token and not token.startswith("--"):
            dotlist.append(token)
            idx += 1
        elif token.startswith("--") and "=" in token:
            key_part, val_part = token.split("=", 1)
            if key_part in _VALUE_FLAGS:
                dotlist.append(f"{_VALUE_FLAGS[key_part]}={val_part}")
            elif key_part in _BOOL_FLAGS:
                dotlist.append(f"{_BOOL_FLAGS[key_part]}={val_part}")
            else:
                raise ScenarioLifecycleError(f"unknown option: {key_part}")
            idx += 1
        elif token.startswith("--"):
            raise ScenarioLifecycleError(f"unknown option: {token}")
        else:
            positionals.append(token)
            idx += 1

    if positionals:
        dotlist.insert(0, f"command={positionals[0]}")
        if len(positionals) > 1:
            raise ScenarioLifecycleError(
                f"unexpected positional arguments: {positionals[1:]}"
            )
    return dotlist


def _plan_from_cfg(cfg: LifecycleCliConfig) -> DeletionPlan:
    files: List[str] = []
    if cfg.request:
        payload = json.loads(Path(cfg.request).read_text(encoding="utf-8"))
        files = list(payload.get("scenario_files") or [])
        if payload.get("scenario_range"):
            start, end = payload["scenario_range"]
            order = list(payload.get("scenario_order") or [])
            if start in order and end in order:
                i, j = order.index(start), order.index(end)
                if i > j:
                    i, j = j, i
                files.extend(order[i : j + 1])
    if cfg.scenarios:
        files.extend(s.strip() for s in cfg.scenarios.split(",") if s.strip())
    return plan_scenario_deletion(files, repo_root=Path(cfg.repo_root))


def _reject_interpolation_values(value: Any) -> None:
    """Refuse OmegaConf ``${...}`` interpolation tokens across raw/unmerged containers (#2909)."""
    if isinstance(value, str):
        if "${" in value:
            raise ScenarioLifecycleError(
                "interpolation syntax is not allowed in CLI arguments"
            )
    elif isinstance(value, Mapping):
        for k, v in value.items():
            _reject_interpolation_values(k)
            _reject_interpolation_values(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_interpolation_values(item)


def _parse_cli_config(raw_args: Sequence[str]) -> LifecycleCliConfig:
    """Parse CLI args into :class:`LifecycleCliConfig` with ``resolve=False`` (#2909)."""
    for token in raw_args:
        if "${" in token:
            raise ScenarioLifecycleError(
                "interpolation syntax is not allowed in CLI arguments"
            )
    overrides = _normalize_argv(raw_args)
    for override in overrides:
        if "${" in override:
            raise ScenarioLifecycleError(
                "interpolation syntax is not allowed in CLI arguments"
            )
    cli_conf = OmegaConf.from_dotlist(overrides)
    _reject_interpolation_values(OmegaConf.to_container(cli_conf, resolve=False))
    merged = OmegaConf.merge(OmegaConf.structured(LifecycleCliConfig), cli_conf)
    raw_container = OmegaConf.to_container(merged, resolve=False)
    if not isinstance(raw_container, dict):
        raise ScenarioLifecycleError("CLI arguments must form a configuration mapping")
    _reject_interpolation_values(raw_container)
    return LifecycleCliConfig(**{str(k): v for k, v in raw_container.items()})


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Execute ``plan`` or ``apply`` using OmegaConf with JSON-first stdout."""
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        cfg = _parse_cli_config(raw)

        if cfg.command == "plan":
            plan = _plan_from_cfg(cfg)
            plan_json = json.dumps(plan.to_dict(), indent=2, sort_keys=True) + "\n"
            if cfg.out:
                Path(cfg.out).write_text(plan_json, encoding="utf-8")
            if cfg.markdown:
                Path(cfg.markdown).write_text(
                    format_deletion_plan_markdown(plan) + "\n", encoding="utf-8"
                )
            print(plan_json, end="")
            return 0

        if cfg.command == "apply":
            if not cfg.plan or not cfg.approve:
                raise ScenarioLifecycleError(
                    "apply requires --plan / plan=<path> and --approve / approve=<token>"
                )
            payload = json.loads(Path(cfg.plan).read_text(encoding="utf-8"))
            plan = DeletionPlan(
                repo_root=str(payload.get("repo_root") or ""),
                scenario_files=tuple(payload.get("scenario_files") or ()),
                scenario_paths=tuple(payload.get("scenario_paths") or ()),
                protected_skip=tuple(payload.get("protected_skip") or ()),
                repository_references=tuple(payload.get("repository_references") or ()),
                shared_reference_blockers=tuple(
                    payload.get("shared_reference_blockers") or ()
                ),
                worktrees=tuple(payload.get("worktrees") or ()),
                local_branches=tuple(payload.get("local_branches") or ()),
                remote_branches=tuple(payload.get("remote_branches") or ()),
                local_venvs=tuple(payload.get("local_venvs") or ()),
                bundle_dependents=tuple(payload.get("bundle_dependents") or ()),
                remote_main_note=str(payload.get("remote_main_note") or ""),
                approval_token=str(payload.get("approval_token") or ""),
            )
            actions = apply_scenario_deletion(
                plan,
                approval_token=cfg.approve,
                delete_remote_branches=bool(cfg.delete_remote_branches),
            )
            print(
                json.dumps({"ok": True, "actions": actions}, indent=2, sort_keys=True)
            )
            return 0

        raise ScenarioLifecycleError(
            f"command must be plan or apply (got {cfg.command!r})"
        )
    except OmegaConfBaseException as exc:
        print(
            f"error: invalid CLI arguments ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 2
    except (
        ScenarioLifecycleError,
        json.JSONDecodeError,
        OSError,
        ValueError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
