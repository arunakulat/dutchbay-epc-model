"""Power-curve catalog and external-store write guards for run intake (#2541)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from analytics.run_intake_power_curves import (
    DEFAULT_CURVES,
    REPO_ROOT,
    add_library_curve,
    add_manual_curve,
    import_en206_from_rag,
    list_power_curve_catalog,
)
from wind_resource.power_curve_sourcing import PowerCurve


def test_catalog_includes_external_only_en206_without_rows(tmp_path: Path) -> None:
    rows = list_power_curve_catalog()
    en206 = next(r for r in rows if r["key"] == "envision_en206_10p5_rho1148")
    assert en206["external_only"] is True
    assert en206["points"] == 0
    assert en206["air_density_kgm3"] == 1.148
    assert en206["certificate"] == "PMD-004447 Rev A"
    assert "power_curve" not in en206
    assert "thrust_curve" not in en206

    extra = tmp_path / "extra.yaml"
    extra.write_text(
        "extra_5mw:\n"
        "  manufacturer: Test\n"
        "  model: T-5\n"
        "  rated_capacity_kw: 5000\n"
        "  power_curve:\n"
        "    ws: [3, 12, 25]\n"
        "    power: [0, 5000, 0]\n",
        encoding="utf-8",
    )
    merged = list_power_curve_catalog(extra_store_path=extra)
    extra_row = next(r for r in merged if r["key"] == "extra_5mw")
    assert extra_row["external_only"] is False
    assert extra_row["points"] == 3

    bad = tmp_path / "bad.yaml"
    bad.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML mapping"):
        list_power_curve_catalog(store_path=bad)


def test_manual_and_library_curves_require_external_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload: dict[str, Any] = {
        "key": "demo_5mw",
        "manufacturer": "Demo",
        "model": "D-5",
        "rated_capacity_kw": 5000,
        "wind_speeds_ms": [0, 3, 6, 12, 25],
        "power_kw": [0, 0, 1500, 5000, 0],
        "thrust_coeffs": [0.0, 0.8, 0.8, 0.4, 0.0],
        "cut_in_ms": 3.0,
        "cut_out_ms": 25.0,
        "certificate": "DEMO-CERT-1",
    }
    with pytest.raises(ValueError, match="explicit store_path"):
        add_manual_curve(payload)
    with pytest.raises(ValueError, match="outside this repository"):
        add_manual_curve(payload, store_path=REPO_ROOT / "outputs" / "curves.yaml")

    store = tmp_path / "curves_user.yaml"
    added = add_manual_curve(payload, store_path=store)
    assert added["key"] == "demo_5mw"
    assert store.is_file()

    bad_ct = {**payload, "key": "bad_ct", "thrust_coeffs": [0.5]}
    with pytest.raises(ValueError, match="thrust_coeffs length"):
        add_manual_curve(bad_ct, store_path=store)

    # Library mode requires explicit hub_height_m and external store.
    with pytest.raises(ValueError, match="explicit store_path"):
        add_library_curve({"turbine_type": "E-126/7500", "hub_height_m": 135})
    with pytest.raises(ValueError, match="turbine_type"):
        add_library_curve({"hub_height_m": 135}, store_path=store)
    with pytest.raises(ValueError, match="hub_height_m"):
        add_library_curve({"turbine_type": "E-126/7500"}, store_path=store)

    fake_pc = PowerCurve(
        key="lib_5mw",
        manufacturer="Demo",
        model="L-5",
        rated_capacity_kw=5000.0,
        wind_speeds_ms=[3.0, 12.0, 25.0],
        power_kw=[0.0, 5000.0, 0.0],
        cut_in_ms=3.0,
        cut_out_ms=25.0,
        hub_heights_m=[120.0],
    )
    monkeypatch.setattr(
        "analytics.run_intake_power_curves.fetch_oedb_power_curve",
        lambda *_a, **_k: fake_pc,
    )
    lib_added = add_library_curve(
        {"turbine_type": "L-5", "hub_height_m": 120.0}, store_path=store
    )
    assert lib_added["key"] == "lib_5mw"
    assert DEFAULT_CURVES.is_file()


def test_import_en206_requires_external_store_and_redacts_host_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", raising=False)
    monkeypatch.delenv("DUTCHBAY_EN206_CURVE_CSV", raising=False)
    with pytest.raises(ValueError, match="explicit store_path"):
        import_en206_from_rag()

    store = tmp_path / "en206_store.yaml"
    with pytest.raises(FileNotFoundError, match="EN-206 CSV not found"):
        import_en206_from_rag(store_path=store)

    fake_csv = tmp_path / "synthetic_en206.csv"
    fake_csv.write_text("placeholder", encoding="utf-8")
    fake_pc = PowerCurve(
        key="envision_en206_10p5_rho1148",
        manufacturer="Envision",
        model="EN-206/10.5",
        rated_capacity_kw=10500.0,
        wind_speeds_ms=[3.0, 8.0, 12.0, 25.0],
        power_kw=[0.0, 5000.0, 10500.0, 10500.0],
        cut_in_ms=3.0,
        cut_out_ms=25.0,
        source="envision_oem_csv",
        provenance={"handling_id": "TEST-HANDLING"},
    )
    monkeypatch.setattr(
        "wind_resource.power_curve_sourcing.envision_en206_10p5_from_oem_csv",
        lambda _src: fake_pc,
    )
    monkeypatch.setenv("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", str(store))
    result = import_en206_from_rag(csv_path=fake_csv, overwrite=True)
    assert result["source_csv_name"] == "synthetic_en206.csv"
    assert "source_csv" not in result

    # Missing file and empty YAML store return cleanly.
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    assert list_power_curve_catalog(store_path=empty) == []
    assert list_power_curve_catalog(store_path=tmp_path / "absent.yaml") == []
    non_map_entry = tmp_path / "entries.yaml"
    non_map_entry.write_text("bad: scalar\nno_curve: {}\n", encoding="utf-8")
    assert list_power_curve_catalog(store_path=non_map_entry) == []
    with pytest.raises(ValueError, match="finite number"):
        add_manual_curve(
            {
                "key": "bad_ci",
                "manufacturer": "M",
                "model": "m",
                "rated_capacity_kw": 5000,
                "wind_speeds_ms": [0, 3, 12, 25],
                "power_kw": [0, 0, 5000, 0],
                "cut_in_ms": True,
            },
            store_path=store,
        )
