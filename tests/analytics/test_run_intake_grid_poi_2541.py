"""Grid POI catalog and intake dropdown (#2541)."""

from __future__ import annotations

from pathlib import Path

import yaml

from analytics.run_intake_grid_poi import add_grid_poi_entry, list_grid_poi_catalog

REPO = Path(__file__).resolve().parents[2]


def test_catalog_includes_puttalam_and_nso_gss() -> None:
    labels = {r["label"] for r in list_grid_poi_catalog()}
    assert "Wariyapola South 220 kV Grid Substation (CEB)" in labels
    assert "Puttalam 220 kV Substation" in labels
    horana = next(r for r in list_grid_poi_catalog() if "Horana" in r["label"])
    assert horana.get("fault_ka_33kv") == 14.4
    assert len(labels) >= 20


def test_user_add_persists(tmp_path: Path) -> None:
    user = tmp_path / "grid_poi_user.yaml"
    out = add_grid_poi_entry(
        {"label": "Test 33 kV GSS", "voltage_kv": 33}, user_path=user
    )
    assert out["key"] == "test_33_kv_gss"
    raw = yaml.safe_load(user.read_text()) or {}
    assert raw["substations"][-1]["label"] == "Test 33 kV GSS"
    merged = list_grid_poi_catalog(user_path=user)
    assert any(r["label"] == "Test 33 kV GSS" for r in merged)
