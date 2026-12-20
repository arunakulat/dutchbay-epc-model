"""Grid POI catalog and intake dropdown (#2541)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from analytics.run_intake_grid_poi import add_grid_poi_entry, list_grid_poi_catalog

REPO = Path(__file__).resolve().parents[2]


def test_catalog_includes_puttalam_and_nso_gss() -> None:
    rows = list_grid_poi_catalog()
    labels = {r["label"] for r in rows}
    assert "Wariyapola South 220 kV Grid Substation (CEB)" in labels
    assert "New Anuradhapura 220 kV Grid Substation (CEB)" in labels
    assert "Puttalam 220 kV Substation" in labels
    wariyapola = next(r for r in rows if r["key"] == "wariyapola_south_220kv")
    assert "non-CEB-authenticated" in str(wariyapola["technical_note"])
    horana = next(r for r in rows if "Horana" in r["label"])
    assert horana.get("fault_current_ka") == 14.4
    assert horana.get("fault_ka_33kv") == 14.4
    assert (
        horana.get("bess_capacity")
        == "10 MW / 40 MWh (HEPZ land option per clarification 76)"
    )
    assert len(labels) >= 21
    # 220 kV rows come first, sorted A -> Z.
    top_220 = [r["label"] for r in rows if r.get("voltage_kv") == 220]
    assert top_220 == sorted(top_220, key=str.lower)


def test_user_add_persists_and_guards(tmp_path: Path) -> None:
    user = tmp_path / "grid_poi_user.yaml"
    with pytest.raises(ValueError, match="user_catalog_path"):
        add_grid_poi_entry({"label": "Missing Path"})
    with pytest.raises(ValueError, match="label is required"):
        add_grid_poi_entry({"label": "   "}, user_path=user)
    for bad_kv in (True, -5, 0, float("nan"), float("inf"), "abc", []):
        with pytest.raises(ValueError, match="voltage_kv"):
            add_grid_poi_entry(
                {"label": "Bad KV GSS", "voltage_kv": bad_kv}, user_path=user
            )

    out = add_grid_poi_entry(
        {"label": "Test 33 kV GSS", "voltage_kv": 33}, user_path=user
    )
    assert out["key"] == "test_33_kv_gss"
    raw = yaml.safe_load(user.read_text()) or {}
    assert raw["substations"][-1]["label"] == "Test 33 kV GSS"
    merged = list_grid_poi_catalog(user_path=user)
    assert any(r["label"] == "Test 33 kV GSS" for r in merged)

    # Duplicate label or key rejected (against user and base catalogs).
    with pytest.raises(KeyError, match="label"):
        add_grid_poi_entry({"label": "Test 33 kV GSS"}, user_path=user)
    with pytest.raises(KeyError, match="key"):
        add_grid_poi_entry(
            {"key": "test_33_kv_gss", "label": "Different Label"}, user_path=user
        )
    with pytest.raises(KeyError, match="key"):
        add_grid_poi_entry(
            {"key": "puttalam_220kv", "label": "Shadow Puttalam"}, user_path=user
        )

    # Non-mapping YAML rejected.
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("- list-not-map\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML mapping"):
        list_grid_poi_catalog(user_path=bad_yaml)
