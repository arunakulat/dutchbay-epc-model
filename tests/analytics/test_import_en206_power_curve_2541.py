"""EN-206/10.5 private-curve import (#2541)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from scripts.import_envision_en206_power_curve import import_en206_from_private_csv
from wind_resource.power_curve_sourcing import (
    add_curve_to_store,
    envision_en206_10p5_from_oem_csv,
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
ws,power,ct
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
        ("PMD-004447 Rev A", ""),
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
    "field", ["rated_capacity_kw", "wind_speeds_ms", "power_kw", "thrust_coeffs"]
)
@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_nonfinite_curve(synthetic_csv: Path, field: str, bad: float) -> None:
    pc = envision_en206_10p5_from_oem_csv(synthetic_csv)
    if field == "rated_capacity_kw":
        pc.rated_capacity_kw = bad
    else:
        getattr(pc, field)[1] = bad
    assert any(field in issue for issue in validate_power_curve(pc))
