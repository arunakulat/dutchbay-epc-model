#!/usr/bin/env python
"""Tests for the AEP-summary builder — the two-stage power-curve gap closure.

Covers the curve-selection identifier guard (config slug <-> manifest source_id
<-> store), the one-call summary regeneration (reproduces the canonical 402.6),
and the write/reload round-trip into the AEP loader.

Context:
    Sprint 11 follow-up — power-curve sourcing wiring (#181 thread).
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from analytics.loader.aep_loader import load_aep_from_summary
from wind_resource.aep_summary import (
    build_aep_summary_from_config,
    validate_curve_selection,
    write_aep_summary,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_CONFIG = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


@pytest.fixture
def cfg() -> dict:
    return yaml.safe_load(LENDER_CONFIG.read_text())


# ── identifier guard ──────────────────────────────────────────────────────────


def test_lender_curve_selection_valid(cfg: dict) -> None:
    sel = validate_curve_selection(cfg)
    assert sel == {
        "source_id": "ENVISION_EN206_10P5_PMD004447",
        "curve_key": "envision_en206_10p5_rho1148",
        "source_type": "OEM",
    }


def test_curve_key_mismatch_raises(cfg: dict) -> None:
    bad = copy.deepcopy(cfg)
    bad["resource"]["power_curve"]["curve_key"] = "vestas_v150_5p6"  # != manifest
    with pytest.raises(ValueError, match="identifier mismatch"):
        validate_curve_selection(bad)


def test_missing_curve_key_raises(cfg: dict) -> None:
    bad = copy.deepcopy(cfg)
    del bad["resource"]["power_curve"]["curve_key"]
    with pytest.raises(ValueError, match="missing resource.power_curve.curve_key"):
        validate_curve_selection(bad)


def test_unknown_source_raises(cfg: dict) -> None:
    bad = copy.deepcopy(cfg)
    bad["resource"]["power_curve"]["source_id"] = "NOT_A_SOURCE"
    with pytest.raises(KeyError):
        validate_curve_selection(bad)


# ── regeneration ──────────────────────────────────────────────────────────────


def _private_en206_curve() -> None:
    import os

    if not os.environ.get("DUTCHBAY_EN206_CURVE_CSV", "").strip():
        pytest.skip(
            "DUTCHBAY_EN206_CURVE_CSV is unset; EN-206 rows stay outside the repo"
        )


def test_regen_reproduces_canonical(cfg: dict) -> None:
    _private_en206_curve()
    summary = build_aep_summary_from_config(cfg)
    assert summary["net_site_aep_gwh"] == pytest.approx(
        417.1, abs=0.5
    )  # ERA5-fitted Weibull, EN-206/10.5 SSPC, post 2% P50 haircut; 14 turbines
    assert summary["gross_aep_gwh"] == pytest.approx(497.9, abs=1.0)
    assert summary["capacity_factor"] == pytest.approx(0.324, abs=0.002)
    assert summary["power_curve_key"] == "envision_en206_10p5_rho1148"
    assert summary["source_id"] == "ENVISION_EN206_10P5_PMD004447"
    assert summary["provenance"]["aep"]["is_placeholder"] is False
    # WIND-2 (#478): the committed lender supplies no live-wake spec -> the frozen config wake
    # path is used and DISCLOSED, and the headline is byte-identical (~433.2 since #1577).
    assert summary["wake_source"] == "frozen_config_pct"
    # #1577: the 14-turbine frozen wake (docs/wind/dutchbay_14_turbine_wake_summary.json).
    assert summary["losses"]["wake_loss_pct"] == pytest.approx(7.32, abs=1e-9)


# ── WIND-2 (#478): wake-source resolution + fail-loud live path ────────────────


def test_wake_resolves_frozen_when_no_live_spec(cfg: dict) -> None:
    from analytics.power_curves.oem_parser import parse_power_curve
    from wind_resource.aep_summary import _resolve_wake_loss

    curve = parse_power_curve("iea_reference_10mw")
    pct, source = _resolve_wake_loss(
        cfg["resource"], curve, weibull_a=8.199, weibull_k=2.665, hub_height_m=150.0
    )
    assert source == "frozen_config_pct"
    # #1577: the 14-turbine re-baseline (docs/wind/dutchbay_14_turbine_wake_summary.json);
    # 7.28 was the 15-turbine figure.
    assert pct == pytest.approx(7.32, abs=1e-9)


def test_wake_live_with_incomplete_inputs_fails_loud(cfg: dict) -> None:
    from analytics.power_curves.oem_parser import parse_power_curve
    from wind_resource.aep_summary import _resolve_wake_loss

    cfg = copy.deepcopy(cfg)
    # model_live on, but no wind rose / coordinates -> must RAISE, not degrade to uniform rose.
    cfg["resource"]["wake"] = {"model_live": True}
    curve = parse_power_curve("iea_reference_10mw")
    with pytest.raises(ValueError, match="wind_rose_freq"):
        _resolve_wake_loss(
            cfg["resource"], curve, weibull_a=8.199, weibull_k=2.665, hub_height_m=150.0
        )


def test_wake_frozen_path_requires_a_wake_pct(cfg: dict) -> None:
    from analytics.power_curves.oem_parser import parse_power_curve
    from wind_resource.aep_summary import _resolve_wake_loss

    cfg = copy.deepcopy(cfg)
    cfg["resource"]["losses"].pop("wake_loss_pct", None)
    curve = parse_power_curve("iea_reference_10mw")
    with pytest.raises(ValueError, match="wake_loss_pct is required"):
        _resolve_wake_loss(
            cfg["resource"], curve, weibull_a=8.199, weibull_k=2.665, hub_height_m=150.0
        )


def test_wake_live_drives_pywake_when_fully_specified(cfg: dict) -> None:
    pytest.importorskip("py_wake")
    from analytics.power_curves.oem_parser import parse_power_curve
    from wind_resource.aep_summary import _resolve_wake_loss

    cfg = copy.deepcopy(cfg)
    cfg["resource"]["wake"] = {
        "model_live": True,
        "rotor_diameter_m": 198.0,
        "coordinates": {"x_m": [0.0] * 15, "y_m": [i * 650.0 for i in range(15)]},
        "wind_rose_freq": [3, 3, 3, 4, 6, 9, 14, 20, 16, 9, 6, 4],
        "deficit_model": "bastankhah",
    }
    curve = parse_power_curve("iea_reference_10mw")
    pct, source = _resolve_wake_loss(
        cfg["resource"], curve, weibull_a=8.199, weibull_k=2.665, hub_height_m=150.0
    )
    assert source.startswith("pywake_live")
    assert 3.0 < pct < 15.0  # a real modelled wake, not the flat placeholder


# ── #832: coastal-TI parametrization (config-driven, CESSPIT-strict, default-off) ─


def test_resolve_wake_ti_defaults_to_kernel_ti() -> None:
    # DEFAULT-OFF: an unset TI reproduces the engine default 0.10 (today's exact k*).
    from wind_resource.aep_summary import _resolve_wake_ti
    from wind_resource.bankable_aep import DEFAULT_TURBULENCE_INTENSITY

    assert _resolve_wake_ti({}) == DEFAULT_TURBULENCE_INTENSITY
    assert _resolve_wake_ti({"model_live": True}) == DEFAULT_TURBULENCE_INTENSITY


def test_resolve_wake_ti_accepts_a_coastal_value() -> None:
    from wind_resource.aep_summary import _resolve_wake_ti

    assert _resolve_wake_ti({"turbulence_intensity": 0.08}) == pytest.approx(0.08)


@pytest.mark.parametrize("bad", [0.0, -0.05, 1.5, "0.08", True])
def test_resolve_wake_ti_rejects_out_of_range_or_nonnumeric(bad: object) -> None:
    # CESSPIT-strict: no silent clamp/coerce that would quietly move the modelled wake.
    from wind_resource.aep_summary import _resolve_wake_ti

    with pytest.raises(ValueError, match="turbulence_intensity"):
        _resolve_wake_ti({"turbulence_intensity": bad})


def test_wake_live_ti_default_matches_explicit_kernel_ti(cfg: dict) -> None:
    # The wired live path with NO TI must equal an explicit TI=0.10 -> byte-identical wiring.
    pytest.importorskip("py_wake")
    from analytics.power_curves.oem_parser import parse_power_curve
    from wind_resource.aep_summary import _resolve_wake_loss

    live_common = {
        "model_live": True,
        "rotor_diameter_m": 198.0,
        "coordinates": {"x_m": [0.0] * 15, "y_m": [i * 650.0 for i in range(15)]},
        "wind_rose_freq": [3, 3, 3, 4, 6, 9, 14, 20, 16, 9, 6, 4],
        "deficit_model": "bastankhah",
    }
    curve = parse_power_curve("iea_reference_10mw")

    cfg_default = copy.deepcopy(cfg)
    cfg_default["resource"]["wake"] = dict(live_common)
    pct_default, _ = _resolve_wake_loss(
        cfg_default["resource"],
        curve,
        weibull_a=8.199,
        weibull_k=2.665,
        hub_height_m=150.0,
    )

    cfg_explicit = copy.deepcopy(cfg)
    cfg_explicit["resource"]["wake"] = {**live_common, "turbulence_intensity": 0.10}
    pct_explicit, _ = _resolve_wake_loss(
        cfg_explicit["resource"],
        curve,
        weibull_a=8.199,
        weibull_k=2.665,
        hub_height_m=150.0,
    )
    assert pct_default == pytest.approx(pct_explicit, abs=1e-12)


def test_wake_live_lower_coastal_ti_moves_the_modelled_wake(cfg: dict) -> None:
    # Enabling a lower coastal TI DOES change the modelled wake (why it must be gated).
    pytest.importorskip("py_wake")
    from analytics.power_curves.oem_parser import parse_power_curve
    from wind_resource.aep_summary import _resolve_wake_loss

    live_common = {
        "model_live": True,
        "rotor_diameter_m": 198.0,
        "coordinates": {"x_m": [0.0] * 15, "y_m": [i * 650.0 for i in range(15)]},
        "wind_rose_freq": [3, 3, 3, 4, 6, 9, 14, 20, 16, 9, 6, 4],
        "deficit_model": "bastankhah",
    }
    curve = parse_power_curve("iea_reference_10mw")

    cfg_base = copy.deepcopy(cfg)
    cfg_base["resource"]["wake"] = {**live_common, "turbulence_intensity": 0.10}
    pct_base, _ = _resolve_wake_loss(
        cfg_base["resource"],
        curve,
        weibull_a=8.199,
        weibull_k=2.665,
        hub_height_m=150.0,
    )

    cfg_coastal = copy.deepcopy(cfg)
    cfg_coastal["resource"]["wake"] = {**live_common, "turbulence_intensity": 0.06}
    pct_coastal, _ = _resolve_wake_loss(
        cfg_coastal["resource"],
        curve,
        weibull_a=8.199,
        weibull_k=2.665,
        hub_height_m=150.0,
    )
    assert pct_coastal != pytest.approx(pct_base, abs=1e-6)


# ── #853.3: live-PyWake activation from a DERIVED directional rose (default-off) ─


def _live_wake_common() -> dict:
    """A complete live-wake spec minus the rose (each test supplies the rose knob)."""
    return {
        "model_live": True,
        "rotor_diameter_m": 198.0,
        "coordinates": {"x_m": [0.0] * 15, "y_m": [i * 650.0 for i in range(15)]},
        "deficit_model": "bastankhah",
    }


def test_resolve_live_rose_default_off_uses_config_freq() -> None:
    """DEFAULT-OFF: with no use_derived_rose the explicit wind_rose_freq is consumed as-is."""
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    freq = [3, 3, 3, 4, 6, 9, 14, 20, 16, 9, 6, 4]
    wake_cfg = {"model_live": True, "wind_rose_freq": freq}
    resolved, source = _resolve_live_wind_rose_freq(wake_cfg, {"wake": wake_cfg})
    assert resolved == [float(v) for v in freq]
    assert source == "config_freq"


def test_resolve_live_rose_default_off_absent_freq_is_none() -> None:
    """DEFAULT-OFF + no freq -> (None, config_freq): caller fails loud, exactly as before."""
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    resolved, source = _resolve_live_wind_rose_freq({"model_live": True}, {})
    assert resolved is None
    assert source == "config_freq"


def test_resolve_live_rose_derives_from_wake_direction_series() -> None:
    """Opt-in ON: the rose is DERIVED (build_wind_rose) from resource.wake.direction_deg."""
    from analytics.wind.wind_rose import build_wind_rose
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    directions = [225.0] * 80 + [230.0] * 20 + [30.0] * 10  # SW-dominant
    wake_cfg = {
        "model_live": True,
        "use_derived_rose": True,
        "direction_deg": directions,
        "wind_rose_sectors": 12,
    }
    resolved, source = _resolve_live_wind_rose_freq(wake_cfg, {"wake": wake_cfg})
    expected = build_wind_rose(directions, n_sectors=12)["frequency"]
    assert resolved == [float(f) for f in expected]
    assert source == "derived:12sec"


def test_resolve_live_rose_falls_back_to_resource_wind_rose_directions() -> None:
    """Opt-in ON with no wake.direction_deg falls back to resource.wind_rose.direction_deg."""
    from analytics.wind.wind_rose import build_wind_rose
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    directions = [200.0] * 50 + [210.0] * 50
    resource = {
        "wake": {"model_live": True, "use_derived_rose": True},
        "wind_rose": {"direction_deg": directions},
    }
    resolved, source = _resolve_live_wind_rose_freq(resource["wake"], resource)
    expected = build_wind_rose(directions, n_sectors=12)["frequency"]
    assert resolved == [float(f) for f in expected]
    assert source == "derived:12sec"


def test_resolve_live_rose_honours_custom_sector_count() -> None:
    """Opt-in ON: wind_rose_sectors picks the sector count (disclosed in the source tag)."""
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    wake_cfg = {
        "model_live": True,
        "use_derived_rose": True,
        "direction_deg": [225.0] * 60 + [30.0] * 40,
        "wind_rose_sectors": 8,
    }
    resolved, source = _resolve_live_wind_rose_freq(wake_cfg, {"wake": wake_cfg})
    assert len(resolved) == 8
    assert source == "derived:8sec"


def test_resolve_live_rose_opt_in_non_mapping_wind_rose_fails_loud() -> None:
    """Opt-in ON, no wake.direction_deg, and a non-mapping resource.wind_rose -> fail loud."""
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    wake_cfg = {"model_live": True, "use_derived_rose": True}
    with pytest.raises(ValueError, match="no direction series"):
        _resolve_live_wind_rose_freq(
            wake_cfg, {"wake": wake_cfg, "wind_rose": "notamap"}
        )


def test_resolve_live_rose_derived_and_explicit_freq_conflict_fails_loud() -> None:
    """CESSPIT: use_derived_rose + an explicit wind_rose_freq is a contradiction -> raise."""
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    wake_cfg = {
        "model_live": True,
        "use_derived_rose": True,
        "direction_deg": [225.0] * 50,
        "wind_rose_freq": [1] * 12,
    }
    with pytest.raises(ValueError, match="mutually exclusive"):
        _resolve_live_wind_rose_freq(wake_cfg, {"wake": wake_cfg})


def test_resolve_live_rose_opt_in_without_directions_fails_loud() -> None:
    """CESSPIT: opt-in ON with NO direction series fails loud (never omnidirectional fallback)."""
    from wind_resource.aep_summary import _resolve_live_wind_rose_freq

    wake_cfg = {"model_live": True, "use_derived_rose": True}
    with pytest.raises(ValueError, match="no direction series"):
        _resolve_live_wind_rose_freq(wake_cfg, {"wake": wake_cfg})


def test_wake_live_derived_rose_default_off_is_byte_identical(cfg: dict) -> None:
    """The wired live path with the flag OFF equals the pre-#853.3 explicit-freq path exactly."""
    pytest.importorskip("py_wake")
    from analytics.power_curves.oem_parser import parse_power_curve
    from wind_resource.aep_summary import _resolve_wake_loss

    freq = [3, 3, 3, 4, 6, 9, 14, 20, 16, 9, 6, 4]
    curve = parse_power_curve("iea_reference_10mw")

    # Explicit-freq path (unchanged legacy behaviour).
    cfg_legacy = copy.deepcopy(cfg)
    cfg_legacy["resource"]["wake"] = {**_live_wake_common(), "wind_rose_freq": freq}
    pct_legacy, src_legacy = _resolve_wake_loss(
        cfg_legacy["resource"],
        curve,
        weibull_a=8.199,
        weibull_k=2.665,
        hub_height_m=150.0,
    )

    # Same spec but with use_derived_rose EXPLICITLY false -> identical to legacy.
    cfg_off = copy.deepcopy(cfg)
    cfg_off["resource"]["wake"] = {
        **_live_wake_common(),
        "wind_rose_freq": freq,
        "use_derived_rose": False,
    }
    pct_off, src_off = _resolve_wake_loss(
        cfg_off["resource"], curve, weibull_a=8.199, weibull_k=2.665, hub_height_m=150.0
    )
    assert pct_off == pytest.approx(pct_legacy, abs=1e-12)
    assert src_off == src_legacy
    assert src_off.endswith(":config_freq")


def test_wake_live_derived_rose_moves_the_modelled_wake(cfg: dict) -> None:
    """Opt-in ON: a DERIVED directional rose actually changes the wake vs the omnidirectional one."""
    pytest.importorskip("py_wake")
    from analytics.power_curves.oem_parser import parse_power_curve
    from analytics.wind.wind_rose import build_wind_rose
    from wind_resource.aep_summary import _resolve_wake_loss

    curve = parse_power_curve("iea_reference_10mw")
    # A strongly along-row (northerly, aligned with the 15-turbine y-column) rose so the
    # sectoral frequencies bite differently from a uniform rose.
    directions = [0.0] * 90 + [10.0] * 10

    cfg_derived = copy.deepcopy(cfg)
    cfg_derived["resource"]["wake"] = {
        **_live_wake_common(),
        "use_derived_rose": True,
        "direction_deg": directions,
    }
    pct_derived, src_derived = _resolve_wake_loss(
        cfg_derived["resource"],
        curve,
        weibull_a=8.199,
        weibull_k=2.665,
        hub_height_m=150.0,
    )
    assert src_derived.endswith(":derived:12sec")

    # Omnidirectional reference: the SAME sector count, uniform frequencies.
    uniform = [1.0 / 12] * 12
    cfg_uniform = copy.deepcopy(cfg)
    cfg_uniform["resource"]["wake"] = {**_live_wake_common(), "wind_rose_freq": uniform}
    pct_uniform, _ = _resolve_wake_loss(
        cfg_uniform["resource"],
        curve,
        weibull_a=8.199,
        weibull_k=2.665,
        hub_height_m=150.0,
    )
    # The directional rose must MOVE the modelled wake off the omnidirectional baseline —
    # that movement is exactly why enabling this is oracle-gated.
    assert pct_derived != pytest.approx(pct_uniform, abs=1e-6)
    # Sanity: the derived freq equals what build_wind_rose produces from the series.
    assert build_wind_rose(directions, n_sectors=12)["n_sectors"] == 12


# ── #742: wind-rose + siting metadata surfacing (display-only, AEP-neutral) ────


def test_lendercase_omits_optional_rose_and_siting(cfg: dict) -> None:
    """The committed lender declares no wind_rose/siting -> provenance has only aep."""
    _private_en206_curve()
    summary = build_aep_summary_from_config(cfg)
    assert sorted(summary["provenance"].keys()) == ["aep"]


def test_wind_rose_surfaces_into_provenance_aep_neutral(cfg: dict) -> None:
    """An optional wind rose is surfaced into provenance WITHOUT moving the AEP."""
    _private_en206_curve()
    base = build_aep_summary_from_config(cfg)
    with_rose = copy.deepcopy(cfg)
    with_rose["resource"]["wind_rose"] = {
        "direction_deg": [225.0] * 100 + [230.0] * 20,  # SW-dominant
        "n_sectors": 12,
    }
    summary = build_aep_summary_from_config(with_rose)
    # display block present ...
    assert "wind_rose" in summary["provenance"]
    assert summary["provenance"]["wind_rose"]["prevailing_sector_deg"] == 240.0
    assert "single grid-cell" in summary["provenance"]["wind_rose"]["provenance_note"]
    # ... and the billed quantities are byte-identical to the no-rose run.
    assert summary["net_site_aep_gwh"] == base["net_site_aep_gwh"]
    assert summary["capacity_factor"] == base["capacity_factor"]
    assert summary["gross_aep_gwh"] == base["gross_aep_gwh"]
    assert summary["losses"] == base["losses"]


def test_prebinned_wind_rose_passthrough(cfg: dict) -> None:
    """A pre-binned rose (sector_deg + frequency) is renormalised and surfaced."""
    _private_en206_curve()
    with_rose = copy.deepcopy(cfg)
    with_rose["resource"]["wind_rose"] = {
        "sector_deg": [0.0, 90.0, 180.0, 270.0],
        "frequency": [1.0, 1.0, 4.0, 2.0],  # unnormalised
    }
    summary = build_aep_summary_from_config(with_rose)
    rose = summary["provenance"]["wind_rose"]
    assert rose["source"] == "config_prebinned"
    assert rose["frequency"] == [0.125, 0.125, 0.5, 0.25]  # renormalised to sum 1


def test_siting_metadata_surfaces_and_applies_no_correction(cfg: dict) -> None:
    """A declared terrain class is surfaced but never scales the AEP."""
    _private_en206_curve()
    base = build_aep_summary_from_config(cfg)
    with_siting = copy.deepcopy(cfg)
    with_siting["resource"]["siting"] = {"terrain_class": "coastal"}
    summary = build_aep_summary_from_config(with_siting)
    assert summary["provenance"]["siting"]["terrain_class"] == "coastal"
    assert summary["provenance"]["siting"]["applies_aep_correction"] is False
    assert summary["net_site_aep_gwh"] == base["net_site_aep_gwh"]
    assert summary["capacity_factor"] == base["capacity_factor"]


def test_incomplete_wind_rose_fails_loud(cfg: dict) -> None:
    from wind_resource.aep_summary import _resolve_wind_rose

    with pytest.raises(ValueError, match="incomplete"):
        _resolve_wind_rose({"wind_rose": {"n_sectors": 12}})


def test_regen_summary_is_loader_compatible(cfg: dict, tmp_path: Path) -> None:
    """The regenerated summary round-trips through the AEP loader."""
    _private_en206_curve()
    out = write_aep_summary(cfg, str(tmp_path / "regen_summary.json"))
    assert out.exists()
    loaded = load_aep_from_summary(str(out), validate_manifest=True)
    assert loaded["net_site_aep_gwh"] == pytest.approx(
        417.1, abs=0.5
    )  # EN-206 SSPC, 14 turbines (#2541 regen)
    assert loaded["power_curve_key"] == "envision_en206_10p5_rho1148"
    assert "aep" in loaded["provenance"]


# ── #1275: the IEC 61400-12-1 density pair is all-or-nothing ──────────────────
#
# The correction applied only when BOTH air_density_site_kgm3 and air_density_ref_kgm3
# resolved; a half-declared pair fell through to factor 1.0 in silence. Dropping the ref
# from the committed lender scenario moved net P50 464.4 -> 484.5 GWh (+4.33%) with no
# error and no log line — the last silent KPI-moving default in this builder.


def _strip_density(cfg: dict, *keys: str) -> dict:
    """Remove density keys from BOTH places the builder resolves them from."""
    out = copy.deepcopy(cfg)
    for key in keys:
        out["resource"]["power_curve"].pop(key, None)
        out.get("wind_resource", {}).pop(key, None)
    # the site density has a second fallback name under wind_resource
    if "air_density_site_kgm3" in keys:
        out.get("wind_resource", {}).pop("air_density_kgm3", None)
    return out


def test_half_declared_density_pair_fails_loud(cfg: dict) -> None:
    _private_en206_curve()
    missing_ref = _strip_density(cfg, "air_density_ref_kgm3")
    with pytest.raises(ValueError, match="air_density_ref_kgm3"):
        build_aep_summary_from_config(missing_ref)

    missing_site = _strip_density(cfg, "air_density_site_kgm3")
    with pytest.raises(ValueError, match="air_density_site_kgm3"):
        build_aep_summary_from_config(missing_site)


def test_no_density_pair_still_regenerates_uncorrected(cfg: dict) -> None:
    """Neither declared stays legal — the documented pre-10MW back-compat path."""
    _private_en206_curve()
    neither = _strip_density(cfg, "air_density_site_kgm3", "air_density_ref_kgm3")
    summary = build_aep_summary_from_config(neither)
    corrected = build_aep_summary_from_config(cfg)
    # No correction must differ from the declared OEM density pair (EN-206 ref 1.148 / site 1.15).
    assert summary["gross_aep_gwh"] != corrected["gross_aep_gwh"]
