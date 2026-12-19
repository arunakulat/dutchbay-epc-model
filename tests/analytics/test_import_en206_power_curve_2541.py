"""EN-206/10.5 private-curve import (#2541)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from scripts.import_envision_en206_power_curve import import_en206_from_private_csv
from wind_resource.power_curve_sourcing import envision_en206_10p5_from_oem_csv

REPO = Path(__file__).resolve().parents[2]
STORE = REPO / "wind_resource" / "config" / "power_curves.yaml"


def _private_csv() -> Path:
    raw = os.environ.get("DUTCHBAY_EN206_CURVE_CSV", "").strip()
    path = Path(raw)
    if not path.is_file():
        pytest.skip("DUTCHBAY_EN206_CURVE_CSV is not set to a private extract")
    return path


def test_committed_store_keeps_en206_external() -> None:
    """The public store registers the machine and does not carry OEM rows."""
    raw = yaml.safe_load(STORE.read_text(encoding="utf-8"))
    entry = raw["envision_en206_10p5_rho1148"]
    assert entry["external_only"] is True
    assert entry["handling_id"] == "KALPITIYA60MW-WIND-HANDLING-2026-09-21"
    assert "power_curve" not in entry
    assert "thrust_curve" not in entry
    text = STORE.read_text(encoding="utf-8")
    assert "10499.0" not in text


def test_en206_oem_csv_parses_with_thrust() -> None:
    csv_path = _private_csv()
    pc = envision_en206_10p5_from_oem_csv(csv_path)
    assert pc.key == "envision_en206_10p5_rho1148"
    assert pc.rated_capacity_kw == 10500.0
    assert pc.wind_speeds_ms
    assert pc.thrust_coeffs is not None
    assert len(pc.thrust_coeffs) == len(pc.wind_speeds_ms) == len(pc.power_kw)
    assert pc.provenance.get("certificate") == "PMD-004447 Rev A"


def test_import_appends_to_store(tmp_path: Path) -> None:
    csv_path = _private_csv()
    store = tmp_path / "power_curves.yaml"
    store.write_text(STORE.read_text(encoding="utf-8"), encoding="utf-8")
    result = import_en206_from_private_csv(
        csv_path=csv_path, store_path=store, overwrite=True
    )
    assert result["key"] == "envision_en206_10p5_rho1148"
    assert result["source_csv_name"] == csv_path.name
    raw = yaml.safe_load(store.read_text(encoding="utf-8")) or {}
    block = raw["envision_en206_10p5_rho1148"]
    assert block["power_curve"]["power"]
