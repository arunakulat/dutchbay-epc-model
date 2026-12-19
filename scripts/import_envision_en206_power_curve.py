#!/usr/bin/env python3
"""Import Envision EN-206/10.5 SSPC from DutchBay_RAG into power_curves.yaml."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_EN206_RAG_CSV = (
    Path("/Volumes/Data backup/github copilot repos/DutchBay_RAG")
    / "corpus/kalpitiya_60mw_2026_envision_wind/extracted/power_curve_en206_10.5_rho1.148.csv"
)

from wind_resource.power_curve_sourcing import (  # noqa: E402
    add_curve_to_store,
    envision_en206_10p5_from_oem_csv,
)


def import_en206_from_rag(
    *,
    csv_path: Path | None = None,
    store_path: Path | None = None,
    overwrite: bool = False,
) -> dict[str, object]:
    """Append Kalpitiya EN-206/10.5 OEM curve to ``power_curves.yaml``."""
    if csv_path is None and os.environ.get("DUTCHBAY_RAG_ROOT"):
        csv_path = (
            Path(os.environ["DUTCHBAY_RAG_ROOT"])
            / "corpus/kalpitiya_60mw_2026_envision_wind/extracted/power_curve_en206_10.5_rho1.148.csv"
        )
    src = Path(csv_path or DEFAULT_EN206_RAG_CSV)
    if not src.is_file():
        raise FileNotFoundError(
            f"Envision EN-206 CSV not found at {src}. "
            "Set --csv or place DutchBay_RAG at the default volume path."
        )
    pc = envision_en206_10p5_from_oem_csv(src)
    store = Path(
        store_path or REPO_ROOT / "wind_resource" / "config" / "power_curves.yaml"
    )
    add_curve_to_store(pc, store_path=store, overwrite=overwrite)
    return {
        "key": pc.key,
        "label": f"{pc.manufacturer} {pc.model} ({pc.rated_capacity_kw} kW) [{pc.key}]",
        "source_csv": str(src),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--csv",
        type=Path,
        default=None,
        help=f"OEM CSV (default: {DEFAULT_EN206_RAG_CSV})",
    )
    parser.add_argument(
        "--store",
        type=Path,
        default=REPO_ROOT / "wind_resource" / "config" / "power_curves.yaml",
        help="Target power_curves.yaml",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing envision_en206_10p5_rho1148 entry",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON result on stdout",
    )
    args = parser.parse_args()
    result = import_en206_from_rag(
        csv_path=args.csv, store_path=args.store, overwrite=args.overwrite
    )
    if args.json:
        print(json.dumps(result))
    else:
        print(result["label"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
