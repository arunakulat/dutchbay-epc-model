"""GWTF ARCH-01: the BESS revenue fallbacks come from config/bess_revenue/defaults.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from finance import bess_lcos, bess_revenue
from finance.bess_revenue import (
    BESS_REVENUE_DEFAULTS_PATH,
    _ld_availability_derate,
    load_bess_revenue_defaults,
)


def test_committed_defaults_keep_the_former_literals() -> None:
    # Moving the literals to config must not change any result (bit-identical).
    assert load_bess_revenue_defaults() == {
        "cycles_per_year": 365.0,
        "round_trip_efficiency": 0.85,
        "mdsc_floor_soh": 0.70,
        "depth_of_discharge_capacity_charge": 0.80,
        "depth_of_discharge_energy_tariff": 0.40,
        "ld_availability_guarantee": 0.97,
        "ld_derate_per_point": 2.0,
        "standby_hours_per_year": 8760.0,
    }


def test_lcos_shares_the_revenue_defaults() -> None:
    assert bess_lcos._DEFAULT_CYCLES_PER_YEAR is bess_revenue._DEFAULT_CYCLES_PER_YEAR
    assert bess_lcos._DEFAULT_MDSC_FLOOR_SOH is bess_revenue._DEFAULT_MDSC_FLOOR_SOH


@pytest.mark.parametrize(
    ("pct", "expected"), [(97.0, 1.0), (100.0, 1.0), (94.0, 0.94), (40.0, 0.0)]
)
def test_ld_derate_unchanged(pct: float, expected: float) -> None:
    assert _ld_availability_derate(pct, tech="bess") == pytest.approx(expected)


def _write(tmp_path: Path, mutate) -> Path:
    raw = yaml.safe_load(BESS_REVENUE_DEFAULTS_PATH.read_text(encoding="utf-8"))
    mutate(raw)
    out = tmp_path / "defaults.yaml"
    out.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return out


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda r: r.update(schema="other"), "schema"),
        (lambda r: r["defaults"].pop("mdsc_floor_soh"), "exactly"),
        (lambda r: r["defaults"].update(extra={"value": 1, "source": "x"}), "exactly"),
        (lambda r: r["defaults"]["round_trip_efficiency"].update(value=1.2), "value"),
        (lambda r: r["defaults"]["cycles_per_year"].update(value=0), "value"),
        (lambda r: r["defaults"]["mdsc_floor_soh"].update(value=True), "value"),
        (lambda r: r["defaults"]["mdsc_floor_soh"].update(value="0.7"), "value"),
        (lambda r: r["defaults"]["ld_derate_per_point"].update(source=""), "source"),
    ],
)
def test_loader_fails_closed(tmp_path: Path, mutate, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        load_bess_revenue_defaults(_write(tmp_path, mutate))
