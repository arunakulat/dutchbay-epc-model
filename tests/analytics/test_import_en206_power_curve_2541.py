"""EN-206/10.5 RAG import for power_curves.yaml (#2541)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts.import_envision_en206_power_curve import (
    DEFAULT_EN206_RAG_CSV,
    import_en206_from_rag,
)
from wind_resource.power_curve_sourcing import envision_en206_10p5_from_oem_csv


@pytest.fixture
def rag_csv() -> Path:
    if not DEFAULT_EN206_RAG_CSV.is_file():
        pytest.skip(f"RAG CSV not on disk: {DEFAULT_EN206_RAG_CSV}")
    return DEFAULT_EN206_RAG_CSV


def test_en206_oem_csv_parses_with_thrust(rag_csv: Path) -> None:
    pc = envision_en206_10p5_from_oem_csv(rag_csv)
    assert pc.key == "envision_en206_10p5_rho1148"
    assert pc.rated_capacity_kw == 10_500.0
    assert len(pc.wind_speeds_ms) == len(pc.power_kw) == 45
    assert pc.thrust_coeffs is not None
    assert len(pc.thrust_coeffs) == 45
    assert max(pc.power_kw) == pytest.approx(10_500.0, rel=1e-4)
    assert pc.provenance.get("certificate") == "PMD-004447 Rev A"


def test_import_appends_to_store(rag_csv: Path, tmp_path: Path) -> None:
    store = tmp_path / "power_curves.yaml"
    store.write_text("envision_en171_6p5:\n  manufacturer: Envision\n")
    result = import_en206_from_rag(csv_path=rag_csv, store_path=store, overwrite=False)
    assert result["key"] == "envision_en206_10p5_rho1148"
    raw = yaml.safe_load(store.read_text()) or {}
    block = raw["envision_en206_10p5_rho1148"]
    assert block["manufacturer"] == "Envision"
    assert block["model"] == "EN-206/10.5"
    assert "thrust_curve" in block
    assert len(block["thrust_curve"]["ct"]) == 45
