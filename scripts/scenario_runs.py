"""Run the scenarios that ``config/scenario_runs.yaml`` lists for the build workflows (#2698).

    python scripts/scenario_runs.py names <list>       # the scenarios, comma separated
    python scripts/scenario_runs.py fx-smoke           # evaluate the fx_smoke list
    python scripts/scenario_runs.py release <folder>   # write the release_outputs results

The first failing scenario stops the command.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "scenario_runs.yaml"
LISTS = ("release_outputs", "fx_smoke")


def scenarios(name: str, config: Path = CONFIG) -> list[str]:
    """One list of the config: committed scenario files, at least one, none twice."""
    raw = yaml.safe_load(config.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or set(raw) != set(LISTS):
        raise SystemExit(f"{config.name} must hold exactly: {', '.join(LISTS)}")
    if name not in LISTS:
        raise SystemExit(f"unknown list {name!r}; expected one of: {', '.join(LISTS)}")
    listed = raw[name]
    if not isinstance(listed, list) or not listed:
        raise SystemExit(f"{name} must name at least one scenario")
    if len({Path(str(item)).stem for item in listed}) != len(listed):
        raise SystemExit(f"{name} names a scenario twice")
    for item in listed:
        if Path(str(item)).parent != Path("scenarios") or not (ROOT / item).is_file():
            raise SystemExit(f"{name}: {item} is not a file in scenarios/")
    return listed


def release(folder: Path) -> None:
    """Write each listed scenario's results to its own folder."""
    for scenario in scenarios("release_outputs"):
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "run_full_pipeline_v14.py"),
                f"config={scenario}",
                "validation_mode=strict",
                "validation_modules=[cashflow,debt]",
                f"export_dir={folder / Path(scenario).stem}",
                "write_artifacts=true",
            ],
            cwd=ROOT,
            check=True,
        )


def fx_smoke() -> None:
    """Evaluate each listed scenario and require its results and its debt schedule."""
    from analytics.pipeline_v14_enhanced import run_v14_pipeline

    for scenario in scenarios("fx_smoke"):
        result = run_v14_pipeline(config=str(ROOT / scenario), validation_mode="strict")
        if (
            "project_irr" not in (result.get("kpis") or {})
            or "debt_result" not in result
        ):
            raise SystemExit(f"{scenario}: no project IRR or no debt result")
        print(f"{scenario}: evaluated")


def main(argv: list[str]) -> int:
    """Command line; see the module text."""
    if len(argv) == 2 and argv[0] == "names":
        print(", ".join(scenarios(argv[1])))
    elif argv == ["fx-smoke"]:
        fx_smoke()
    elif len(argv) == 2 and argv[0] == "release":
        release(Path(argv[1]))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
