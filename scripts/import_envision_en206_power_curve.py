#!/usr/bin/env python3
"""Import Envision EN-206/10.5 from a private CSV into a caller-chosen store.

The CSV path comes from ``DUTCHBAY_EN206_CURVE_CSV`` or the ``csv_path`` argument.
This module does not name a host path and does not commit the curve table.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from wind_resource.power_curve_sourcing import (  # noqa: E402
    DEFAULT_STORE,
    add_curve_to_store,
    envision_en206_10p5_from_oem_csv,
)

ENV_CSV = "DUTCHBAY_EN206_CURVE_CSV"


def import_en206_from_private_csv(
    *,
    csv_path: Path | None = None,
    store_path: Path | None = None,
    overwrite: bool = False,
) -> dict[str, object]:
    """Append the private EN-206 curve to a power-curve store."""
    raw = str(csv_path) if csv_path is not None else os.environ.get(ENV_CSV, "")
    src = Path(raw)
    if not src.is_file():
        raise FileNotFoundError(
            f"EN-206 CSV not found. Pass csv_path or set {ENV_CSV} "
            "to the extract outside this repository."
        )
    target = (
        store_path
        if store_path is not None
        else os.getenv("DUTCHBAY_PRIVATE_POWER_CURVE_STORE")
    )
    if not target or not str(target).strip():
        raise ValueError("Pass store_path or set DUTCHBAY_PRIVATE_POWER_CURVE_STORE")
    store = Path(target).resolve()
    if store == DEFAULT_STORE.resolve() or store.is_relative_to(REPO_ROOT.resolve()):
        raise ValueError("Choose a private store outside the repository")
    pc = envision_en206_10p5_from_oem_csv(src)
    add_curve_to_store(pc, store_path=store, overwrite=overwrite)
    return {
        "key": pc.key,
        "label": f"{pc.manufacturer} {pc.model} ({pc.rated_capacity_kw} kW) [{pc.key}]",
        "source_csv_name": src.name,
    }


def main() -> int:
    """Write one curve when ``DUTCHBAY_EN206_CURVE_CSV`` is set."""
    result = import_en206_from_private_csv()
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
