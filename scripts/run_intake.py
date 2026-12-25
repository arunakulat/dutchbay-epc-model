#!/usr/bin/env python3
"""Render the run intake page, serve it, build a record or propose a scenario (#2541).

Supports both OmegaConf ``key=value`` overrides and flag syntax without ``argparse``::

    python scripts/run_intake.py render --out intake.html [--scenario-dir scenarios]
    python scripts/run_intake.py command=render out=intake.html
    python scripts/run_intake.py serve --port 8765 [--open]
    python scripts/run_intake.py build submission.json --out record.json
    python scripts/run_intake.py propose record.json --out-dir /private/folder
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml
from omegaconf import OmegaConf
from omegaconf.errors import OmegaConfBaseException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.run_intake import (  # noqa: E402
    BUNDLE_DIR,
    SCENARIO_DIR,
    RunIntakeError,
    build_intake_record,
    list_scenarios,
    render_intake_html,
)
from analytics.scenario_proposal import (  # noqa: E402
    compare_results,
    propose_scenario,
    render_changes,
)

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class RunIntakeCliConfig:
    """Structured OmegaConf schema for ``scripts/run_intake.py``."""

    command: str = ""
    out: Optional[str] = None
    submission: Optional[str] = None
    record: Optional[str] = None
    out_dir: Optional[str] = None
    scenario_dir: str = str(SCENARIO_DIR)
    selected: Optional[str] = None
    host: str = "127.0.0.1"
    port: int = 8765
    open: bool = False
    allow_non_loopback: bool = False
    runtime_dir: Optional[str] = None


_VALUE_FLAGS: Dict[str, str] = {
    "--out": "out",
    "--out-dir": "out_dir",
    "--record": "record",
    "--scenario-dir": "scenario_dir",
    "--selected": "selected",
    "--host": "host",
    "--port": "port",
    "--submission": "submission",
    "--runtime-dir": "runtime_dir",
}
_BOOL_FLAGS: Dict[str, str] = {
    "--open": "open",
    "--allow-non-loopback": "allow_non_loopback",
}


def _normalize_argv(raw_args: Sequence[str]) -> List[str]:
    """Convert flag/positional CLI args into OmegaConf dotlist overrides."""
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
                raise RunIntakeError(f"missing value for {token}")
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
                raise RunIntakeError(f"unknown option: {key_part}")
            idx += 1
        elif token.startswith("--"):
            raise RunIntakeError(f"unknown option: {token}")
        else:
            positionals.append(token)
            idx += 1

    if positionals:
        dotlist.insert(0, f"command={positionals[0]}")
        if len(positionals) == 2 and positionals[0] == "build":
            dotlist.append(f"submission={positionals[1]}")
        elif len(positionals) == 2 and positionals[0] == "propose":
            dotlist.append(f"record={positionals[1]}")
        elif len(positionals) > 1:
            raise RunIntakeError(f"unexpected positional arguments: {positionals[1:]}")
    return dotlist


def _scenario_path(raw_file: str, scenario_dir: Path) -> Path:
    name = str(raw_file or "").strip()
    if not name or Path(name).name != name or name in (".", ".."):
        raise RunIntakeError(f"invalid scenario file name: {raw_file!r}")
    for base in (scenario_dir, BUNDLE_DIR):
        candidate = base / name
        if candidate.is_symlink():
            raise RunIntakeError(f"scenario symlink refused: {name}")
        if candidate.is_file() and candidate.resolve().is_relative_to(base.resolve()):
            return candidate
    raise RunIntakeError(f"scenario file not found: {name}")


def _load_scenario_for_build(raw_file: str, scenario_dir: Path) -> Dict[str, Any]:
    text = _scenario_path(raw_file, scenario_dir).read_text(encoding="utf-8")
    loaded = yaml.safe_load(text)
    return loaded if isinstance(loaded, dict) else {}


def _propose(record_path: Path, out_dir: Path, scenario_dir: Path) -> List[Path]:
    """Write a proposed copy of each scenario file the record changes, and its changes."""
    if out_dir.resolve().is_relative_to(ROOT):
        raise RunIntakeError(
            "the proposal can hold private terms; name a folder outside this repository"
        )
    record = json.loads(record_path.read_text(encoding="utf-8"))
    scenario = record.get("scenario") if isinstance(record, dict) else None
    if not isinstance(scenario, dict) or scenario.get("mode") != "existing":
        raise RunIntakeError("the record must name an existing scenario")
    own = str(scenario.get("file") or "")
    rows = record.get("yaml_field_values") or {}
    files = [own, *sorted({row.partition("|")[0] for row in rows} - {own})]
    ready: List[Tuple[Path, str]] = []
    for name in files:
        text = _scenario_path(name, scenario_dir).read_text(encoding="utf-8")
        proposal = propose_scenario(text, name, record)
        if not proposal.changes:
            print(f"{name}: no change")
            continue
        results = compare_results(yaml.safe_load(text), proposal.scenario)
        listing = render_changes(
            proposal,
            results,
            record_sha256=record["record_sha256"],
            base_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )
        stem = Path(name).stem
        ready += [
            (out_dir / f"{stem}.proposed.yaml", proposal.text),
            (out_dir / f"{stem}.changes.md", listing),
        ]
    taken = [str(path) for path, _ in ready if path.exists()]
    if taken:
        raise RunIntakeError(f"already there, not replaced: {', '.join(taken)}")
    out_dir.mkdir(parents=True, exist_ok=True)
    for path, text in ready:
        path.write_text(text, encoding="utf-8")
    return [path for path, _ in ready]


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Execute ``render``, ``serve``, ``build`` or ``propose`` using OmegaConf configuration."""
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        overrides = _normalize_argv(raw)
        base = OmegaConf.structured(RunIntakeCliConfig)
        cfg = OmegaConf.to_object(
            OmegaConf.merge(base, OmegaConf.from_dotlist(overrides))
        )
        assert isinstance(cfg, RunIntakeCliConfig)
        scenario_dir = Path(cfg.scenario_dir)

        if cfg.command == "render":
            if not cfg.out:
                raise RunIntakeError("render requires --out / out=<path>")
            out_path = Path(cfg.out)
            page = render_intake_html(
                scenarios=list_scenarios(scenario_dir),
                selected=cfg.selected,
                scenario_dir=scenario_dir,
            )
            out_path.write_text(page, encoding="utf-8")
            print(out_path)
            return 0

        if cfg.command == "serve":
            from analytics.run_intake_server import serve_intake

            serve_intake(
                host=cfg.host,
                port=int(cfg.port),
                selected=cfg.selected,
                scenario_dir=scenario_dir,
                runtime_dir=Path(cfg.runtime_dir) if cfg.runtime_dir else None,
                open_browser=bool(cfg.open),
                allow_non_loopback=bool(cfg.allow_non_loopback),
            )
            return 0

        if cfg.command == "build":
            if not cfg.submission or not cfg.out:
                raise RunIntakeError("build requires submission and --out / out=<path>")
            sub_path = Path(cfg.submission)
            out_path = Path(cfg.out)
            submission = json.loads(sub_path.read_text(encoding="utf-8"))
            scenario = (
                submission.get("scenario") if isinstance(submission, dict) else None
            )
            config = None
            if isinstance(scenario, dict) and scenario.get("mode") == "existing":
                config = _load_scenario_for_build(
                    str(scenario.get("file", "")), scenario_dir
                )
            record = build_intake_record(submission, scenario_config=config)
            out_path.write_text(
                json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            print(out_path)
            print(json.dumps(record["summary"], sort_keys=True))
            return 0

        if cfg.command == "propose":
            if not cfg.record or not cfg.out_dir:
                raise RunIntakeError("propose requires a record and --out-dir")
            for path in _propose(Path(cfg.record), Path(cfg.out_dir), scenario_dir):
                print(path)
            return 0

        raise RunIntakeError(
            f"command must be one of render, serve, build, propose (got {cfg.command!r})"
        )
    except (
        RunIntakeError,
        OmegaConfBaseException,
        json.JSONDecodeError,
        OSError,
        ValueError,
        yaml.YAMLError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
