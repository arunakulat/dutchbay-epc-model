"""Fail closed if a resolved project extra reintroduces vulnerable PyTables.

This complements (never replaces) the canonical advisory audit of the lock.
The report covers the lock plus all project extras on the executing platform.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = {
    "dutchbay-epc-model",
    "py-wake",
    "topfarm",
    "pandas",
    "h5py",
    "h5netcdf",
    "netcdf4",
    "xarray",
    "rasterio",
    "shapely",
    "pyproj",
}


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def validate_report(report: Any) -> dict[str, str]:
    """Reject malformed or incomplete evidence, duplicate names and PyTables."""
    if not isinstance(report, dict) or report.get("version") != "1":
        raise ValueError("unsupported pip installation report")
    items = report.get("install")
    if not isinstance(items, list) or not items:
        raise ValueError("empty or missing resolved install population")
    versions: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("metadata"), dict):
            raise ValueError("missing resolved package metadata")
        metadata = item["metadata"]
        name, version = metadata.get("name"), metadata.get("version")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(version, str)
            or not version.strip()
        ):
            raise ValueError("invalid resolved package identity")
        key = canonical(name)
        if key in versions:
            raise ValueError(f"duplicate resolved package: {key}")
        versions[key] = version
    if "tables" in versions:
        raise ValueError("CVE-2026-134019: resolved dependency closure contains tables")
    missing = REQUIRED - versions.keys()
    if missing:
        raise ValueError(f"missing required resolved packages: {sorted(missing)}")
    if versions["py-wake"] != "2.6.19":
        raise ValueError("unqualified resolved PyWake version")
    return versions


def resolve() -> dict[str, str]:
    """Resolve from scratch without installing project dependencies."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]
    extras = project["optional-dependencies"]
    if not isinstance(extras, dict) or not extras:
        raise ValueError("missing project extras")
    # Disallow inherited pip options that could narrow or bypass the resolver.
    # The governed CI job uses the default public package index.
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
    env["PIP_CONFIG_FILE"] = os.devnull
    with tempfile.TemporaryDirectory(prefix="dependency-closure-") as directory:
        report = Path(directory) / "report.json"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--dry-run",
                "--ignore-installed",
                "--report",
                str(report),
                "-c",
                "constraints.txt",
                "-r",
                "requirements.txt",
                ".[" + ",".join(sorted(extras)) + "]",
            ],
            cwd=ROOT,
            env=env,
            check=True,
            timeout=900,
        )
        return validate_report(json.loads(report.read_text(encoding="utf-8")))


def main() -> None:
    versions = resolve()
    print(f"Resolved {len(versions)} packages across all extras; PyTables absent.")


if __name__ == "__main__":
    main()
