"""EN-206/10.5 private-curve import (#2541)."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from analytics.wind.aep_tornado import _load_curve
from scripts.import_envision_en206_power_curve import import_en206_from_private_csv
from wind_resource.energy_calculator import EnergyCalculator
from wind_resource.power_curve_sourcing import (
    add_curve_to_store,
    envision_en206_10p5_from_oem_csv,
    from_tabular_file,
    resolve_external_entry,
    validate_power_curve,
)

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


SYNTHETIC = """# source,"PMD-004447 Rev A"
# turbine,Envision EN-206/10.5
# air_density_kgm3,1.148
wind_speed_ms,power_kw,thrust_coefficient
3,0,0.8
,,
8,5000,0.75
12,10500,0.45
25,10500,0.05
"""
KEY = "envision_en206_10p5_rho1148"


@pytest.fixture
def synthetic_csv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "synthetic.csv"
    path.write_text(SYNTHETIC)
    monkeypatch.setenv("DUTCHBAY_EN206_CURVE_CSV", str(path))
    monkeypatch.delenv("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", raising=False)
    return path


def test_private_store(
    synthetic_csv: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv)
    entry = resolve_external_entry(yaml.safe_load(STORE.read_text())[KEY])
    assert entry["power_curve"]["power"] == pc.power_kw == [0, 5000, 10500, 10500]
    assert entry["thrust_curve"]["ct"] == pc.thrust_coeffs
    target = tmp_path / "private.yaml"
    target.write_text(STORE.read_text())
    assert (
        import_en206_from_private_csv(store_path=target, overwrite=True)["key"] == KEY
    )
    assert (
        yaml.safe_load(target.read_text())[KEY]["power_curve"] == entry["power_curve"]
    )
    monkeypatch.setenv("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", str(target))
    with pytest.raises(KeyError):
        import_en206_from_private_csv(overwrite=False)


def test_protected_paths(synthetic_csv: Path, tmp_path: Path) -> None:
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv)
    with pytest.raises(ValueError):
        import_en206_from_private_csv()
    link = tmp_path / "alias"
    link.symlink_to(REPO, target_is_directory=True)
    for target in (STORE, REPO / "private.yaml", link / "private.yaml"):
        with pytest.raises(ValueError):
            import_en206_from_private_csv(store_path=target)
        with pytest.raises(ValueError):
            add_curve_to_store(pc, store_path=target)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("wind_speed_ms", "wind_speed_kph"),
        ("wind_speed_ms", "wind_speed_ft/s"),
        ("wind_speed_ms", "wind_speed_km_per_hour"),
        ("wind_speed_ms", "ws"),
        ("power_kw", "power_kWh"),
        ("power_kw", "power_W"),
        ("power_kw", "power_MW"),
        ("power_kw", "power"),
        ("thrust_coefficient", "ct_pct"),
        ("thrust_coefficient", "thrust_kN"),
        ('Rev A"', 'Rev A, revoked"'),
        ('Rev A"', 'Rev A, Draft, 2026-09-07, Table 3-1"'),
        ('Rev A"', 'Rev A, actual certificate PMD-004447 Rev B"'),
        ('Rev A"', 'Rev A, Released, Released"'),
        ('Rev A"', 'Rev A, 2026-02-30"'),
        ('Rev A"', 'Rev A, 2026-09-07, 2026-09-08"'),
        ('Rev A"', 'Rev A, Table 1, Table 2"'),
        ('Rev A"', 'Rev A,"'),
        ("# turbine", "# turbulence_intensity,1.5\n# turbine"),
        ("# turbine", "# turbulence_intensity,abc\n# turbine"),
        ("# turbine", "# handling_id,wrong\n# turbine"),
        ("# turbine", "# extraction,PMD-004447 Rev B\n# turbine"),
        ("# turbine", "# extraction,revoked\n# turbine"),
        ("PMD-004447 Rev A", ""),
        ('Rev A"', 'Rev B"\n# certificate,PMD-004447 Rev A'),
        ('Rev A"', 'Rev B"\n# extraction,mentions PMD-004447 Rev A'),
        ('Rev A"', 'Rev B"\n# note,PMD-004447 Rev A'),
        ('Rev A"', 'Rev B, supersedes PMD-004447 Rev A"'),
        ('Rev A"', 'Rev A, superseded"'),
        ("# turbine", "# model,EN-206/10.5\n# turbine"),
        ("# turbine", "# free text\n# turbine"),
        ("# turbine", "# extraction,a,b\n# turbine"),
        ("# turbine", "# note,unrecognized\n# turbine"),
        ("# air_density_kgm3,1.148\n", ""),
        ("1.148", "1.225"),
        ("1.148", "nan"),
        ("5000", "5000,extra"),
        ("thrust_coefficient\n", "thrust_coefficient\n# extraction,late\n"),
        ("Rev A", "Rev AB"),
        ("EN-206/10.5", ""),
        ("10.5", "10.55"),
        ("5000", "bad"),
        ("5000", ""),
        ("5000", "NaN"),
        ("5000", "-1"),
        ("8,", "2,"),
        ("8,", "inf,"),
        ("10500", "7000"),
        ("10500", "10200"),
        ("3,0,", "-3,0,"),
        ("3,0,", "-30,0,"),
        ("25,", "120,"),
        ("3,0,", "0,100,0.8\n3,0,"),
        ("3,0,", "1,100,0.8\n3,0,"),
        ("3,0,", "0,0,"),
        ("3,0,", "1,0,"),
        ("3,0,", "1.5,100,"),
        ("3,0,", "0,0,0.8\n1.4,0,"),
        ("3,0,", "0,0,0.8\n3,0,0.8\n4,5000,"),
        ("8,5000,", "4.01,9000,"),
        (
            "12,10500,0.45\n25,10500,",
            "12,10500,0.45\n16,5000,0.2\n20,10500,0.1\n25,10500,",
        ),
        ("8,5000,", "6,5000,0.8\n8,2000,"),
        ("3,0,", "3,5000,"),
        ("3,0,", "5,0,"),
        ("25,", "15,"),
        ("0.75", "1.3"),
        ("0.75", "-inf"),
    ],
)
def test_invalid_external_curve(synthetic_csv: Path, old: str, new: str) -> None:
    synthetic_csv.write_text(SYNTHETIC.replace(old, new))
    with pytest.raises(ValueError):
        envision_en206_10p5_from_oem_csv(synthetic_csv)
    with pytest.raises(ValueError):
        resolve_external_entry(yaml.safe_load(STORE.read_text())[KEY])


@pytest.mark.parametrize(
    "field",
    [
        "cut_in_ms",
        "cut_out_ms",
        "rated_ms",
        "hub_heights_m",
        "rated_capacity_kw",
        "wind_speeds_ms",
        "power_kw",
        "thrust_coeffs",
    ],
)
@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_nonfinite_curve(synthetic_csv: Path, field: str, bad: float) -> None:
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv, hub_heights_m=[110])
    if field in {"rated_capacity_kw", "cut_in_ms", "cut_out_ms", "rated_ms"}:
        setattr(pc, field, bad)
    else:
        getattr(pc, field)[0] = bad
    assert any(field in issue for issue in validate_power_curve(pc))


@pytest.mark.parametrize(
    "header",
    [
        "ws,power,ct",
        "ws,power,power,ct",
        "ws,power,ct,ct",
        "ws,power_kw,electrical_kw,ct",
        "ws,power,ct,aux",
        "ws,power,ct,",
        "ws,power,ct,THRUST",
        "ws,power_W,ct",
        "ws,power (W),ct",
        "ws,power_mw,ct",
        "ws,power_kw_w,ct",
        "ws_mph,power_kw,ct",
        "ws_km/h,power_kw,ct",
        "ws,power,ct_pct",
        "ws,power,ct (%)",
        "ws,power,ct_kn",
        "ws_power,aux,ct",
    ],
)
def test_invalid_table_layout(synthetic_csv: Path, header: str) -> None:
    metadata, table = SYNTHETIC.split("wind_speed_ms", 1)
    rows = table.splitlines()[1:]
    if header == "ws,power,ct":
        rows = [f"row{i},{row}" for i, row in enumerate(rows) if row.strip(",")]
    elif header.count(",") == 3:
        rows = [row + ",1" for row in rows if row.strip(",")]
    synthetic_csv.write_text(metadata + "\n".join([header, *rows]))
    with pytest.raises(ValueError):
        envision_en206_10p5_from_oem_csv(synthetic_csv)
    with pytest.raises(ValueError):
        resolve_external_entry(yaml.safe_load(STORE.read_text())[KEY])


@pytest.mark.parametrize("unit", ["W", "watts", "MW"])
def test_invalid_power_unit(synthetic_csv: Path, unit: str) -> None:
    with pytest.raises(ValueError):
        from_tabular_file(
            synthetic_csv,
            key="test",
            manufacturer="test",
            model="test",
            power_unit=unit,
        )


def test_metadata_aliases(synthetic_csv: Path) -> None:
    synthetic_csv.write_text(
        "\ufeff\n"
        + SYNTHETIC.replace(
            '# source,"PMD-004447 Rev A"', "# certificate: PMD-004447 Rev A"
        ).replace("turbine,Envision ", "model: ")
    )
    envision_en206_10p5_from_oem_csv(synthetic_csv)
    resolve_external_entry(yaml.safe_load(STORE.read_text())[KEY])


def test_qualified_source(synthetic_csv: Path) -> None:
    synthetic_csv.write_text(
        SYNTHETIC.replace(
            '# source,"PMD-004447 Rev A"',
            '# source,"PMD-004447 Rev A, Released, 2026-09-07, Table 3-1"\n'
            '# turbulence_intensity,0.09\n# extraction,"synthetic cross-check"',
        )
    )
    envision_en206_10p5_from_oem_csv(synthetic_csv)
    resolve_external_entry(yaml.safe_load(STORE.read_text())[KEY])


@pytest.mark.parametrize(
    ("speed", "power", "reason"),
    [
        (-3, 0, "non-negative"),
        (-30, 0, "non-negative"),
        (0, 100, "zero below"),
        (1, 100, "zero below"),
        (120, 0, "100 m/s"),
    ],
)
def test_speed_domain(
    synthetic_csv: Path, speed: float, power: float, reason: str
) -> None:
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv)
    index = -1 if speed > 100 else 0
    pc.wind_speeds_ms[index] = speed
    pc.power_kw[index] = power
    assert any(reason in issue for issue in validate_power_curve(pc))


def test_operating_bounds(synthetic_csv: Path) -> None:
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv)
    pc.wind_speeds_ms[-1] = 100
    assert not validate_power_curve(pc)
    pc.cut_out_ms = pc.cut_in_ms
    pc.hub_heights_m = [0]
    issues = validate_power_curve(pc)
    assert any("cut_in_ms" in issue for issue in issues)
    assert any("hub_heights_m" in issue for issue in issues)


def test_anchored_calm_air_zeros(synthetic_csv: Path) -> None:
    synthetic_csv.write_text(SYNTHETIC.replace("3,0,", "0,0,0.0\n1,0,0.0\n3,0,"))
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv)
    entry = resolve_external_entry(yaml.safe_load(STORE.read_text())[KEY])
    assert pc.cut_in_ms == 3.0
    assert entry["cut_in"] == 3.0
    df = pd.DataFrame({"ws_150m": [0.0, 0.5, 1.0, 1.5, 2.5, 3.0]})
    calc = EnergyCalculator(df, turbine_model=KEY, num_turbines=1)
    ws, power = _load_curve(KEY)
    for speed in (0.0, 0.5, 1.0, 1.5, 2.5, 3.0):
        assert calc.power_curve_func(speed) == 0.0
        assert np.interp(speed, ws, power, left=0.0) == 0.0


def test_calm_air_consumers(synthetic_csv: Path) -> None:
    df = pd.DataFrame({"ws_150m": [0.0, 0.5, 1.0, 1.5]})
    calc = EnergyCalculator(df, turbine_model=KEY, num_turbines=1)
    ws, power = _load_curve(KEY)
    for speed in (0.0, 0.5, 1.0, 1.5):
        assert calc.power_curve_func(speed) == 0.0
        assert np.interp(speed, ws, power, left=0.0) == 0.0
    synthetic_csv.write_text(SYNTHETIC.replace("3,0,", "-3,0,"))
    with pytest.raises(ValueError, match="wind speeds must be non-negative"):
        EnergyCalculator(df, turbine_model=KEY, num_turbines=1)
    with pytest.raises(ValueError, match="wind speeds must be non-negative"):
        _load_curve(KEY)
    synthetic_csv.write_text(SYNTHETIC.replace("3,0,", "0,0,"))
    with pytest.raises(ValueError, match="zero below"):
        EnergyCalculator(df, turbine_model=KEY, num_turbines=1)
    with pytest.raises(ValueError, match="zero below"):
        _load_curve(KEY)


def test_add_curve_to_store_rejects_non_mapping(
    synthetic_csv: Path, tmp_path: Path
) -> None:
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv)
    bad_store = tmp_path / "bad_store.yaml"
    bad_store.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML mapping"):
        add_curve_to_store(pc, store_path=bad_store)
