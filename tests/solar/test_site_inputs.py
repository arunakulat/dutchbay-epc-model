"""The capex blend and the solar resource summary of a scenario.

TEST-01 oracles that did not originate with the module under test:

* the levy cascade against :func:`finance.import_levies.capex_uplift_lines_usd`;
* the stepped pvlib chain against :func:`solar_resource.pv_producer.compute_solar_aep`;
* the pvlib plane-of-array irradiation against an isotropic-sky closed form written here;
* the landed-cost arithmetic recomputed in closed form from the published components;
* invariants: blend weights sum to one, specific yield = energy / kWp, PR = yield / POA,
  monthly sums equal the annual totals, cases are ordered low <= mode <= high.

The private anchors are never in this repository. Tests that need values use a synthetic set;
the one test that reproduces the committed blend runs only when the private file is supplied
through ``DUTCHBAY_BLUE_WHALE_PRIVATE_ANCHORS`` (a path outside the repository).
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest
import yaml

from finance.import_levies import capex_uplift_lines_usd, resolve_indirect_taxes
from solar_resource import site_inputs as si

REPO_ROOT = Path(__file__).resolve().parents[2]
CONF = REPO_ROOT / "conf" / "blue_whale_capex_solar_resource.yaml"
PRICING = REPO_ROOT / "conf" / "blue_whale_pv_bess_pricing.yaml"
CAPEX_SUMMARY = REPO_ROOT / "docs" / "blue_whale" / "capex_blend_summary.json"
SOLAR_SUMMARY = REPO_ROOT / "docs" / "blue_whale" / "solar_resource_summary.json"
SOLAR_CSV = REPO_ROOT / "docs" / "blue_whale" / "solar_resource_monthly.csv"
CLI = REPO_ROOT / "scripts" / "run_capex_solar_resource_v14.py"
WIND = REPO_ROOT / "scenarios" / "blue_whale_wind_lot5b_2026.yaml"
HYBRID = REPO_ROOT / "scenarios" / "blue_whale_hybrid_lot5b_2026.yaml"
SOLAR_BESS = REPO_ROOT / "scenarios" / "blue_whale_solar_bess_lot5b_2026.yaml"
PRIVATE_ENV = "DUTCHBAY_BLUE_WHALE_PRIVATE_ANCHORS"

#: Synthetic stand-ins for the private anchors (NOT the private values).
SYNTH_VALUES = {"W-DB150-DEV": 600.0, "W-DB150-DEV-BOP": 300.0, "B-OEMH": 90.0}
SYNTH_SHARES = {"B-OEMH": 0.8, "B-ENV10": 0.8, "B-ENV11": 0.8}


def _yaml(path: Path) -> Dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _cli() -> Any:
    spec = importlib.util.spec_from_file_location("capex_solar_cli", CLI)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cfg() -> Dict[str, Any]:
    return _yaml(CONF)


@pytest.fixture(scope="module")
def postures(cfg: Dict[str, Any]) -> Dict[str, si.LevyPosture]:
    return si.parse_levy_postures(cfg["levy_postures"])


# ---------------------------------------------------------------------------
# Configuration and disclosure structure
# ---------------------------------------------------------------------------
def test_blend_weights_sum_to_one(cfg: Dict[str, Any]) -> None:
    wind = cfg["wind"]
    supply = [wind["turbine_supply"]["web"]["weight"]] + [
        a["weight"] for a in wind["turbine_supply"]["anchors"].values()
    ]
    bop = [a["weight"] for a in wind["bop"]["anchors"].values()]
    eq = cfg["bess"]["equipment"]
    bess = [eq["web"]["weight"]] + [a["weight"] for a in eq["anchors"].values()]
    for weights in (supply, bop, bess):
        assert si.blend_weights_ok(weights)
        assert math.fsum(weights) == pytest.approx(1.0, abs=1e-12)
    # Negative control: a weight off by 1% is refused by the blend.
    bad = copy.deepcopy(cfg["wind"])
    bad["turbine_supply"]["web"]["weight"] = 0.51
    with pytest.raises(ValueError, match="sum to 1"):
        si.wind_all_in(
            bad, si.parse_levy_postures(cfg["levy_postures"]), 6.722, SYNTH_VALUES
        )


def test_private_anchors_carry_no_value_in_the_repository(cfg: Dict[str, Any]) -> None:
    anchors = {
        **cfg["wind"]["turbine_supply"]["anchors"],
        **cfg["wind"]["bop"]["anchors"],
        **cfg["bess"]["equipment"]["anchors"],
    }
    private = {k: a for k, a in anchors.items() if a["kind"] == "private"}
    assert sorted(private) == ["B-OEMH", "W-DB150-DEV", "W-DB150-DEV-BOP"]
    for name, anchor in private.items():
        assert not any(k.startswith("usd_per") for k in anchor), name
        assert anchor["handling_note"] in (
            "DUTCHBAY150MW-PACKAGE-HANDLING-2026-09-21",
            "NSO250MW-OFFERS-HANDLING-2026-09-04",
        )
    # Negative control: a value smuggled into a private anchor is refused.
    bad = copy.deepcopy(cfg["wind"])
    bad["turbine_supply"]["anchors"]["W-DB150-DEV"]["usd_per_kw"] = 1.0
    with pytest.raises(ValueError, match="must not carry a value"):
        si.wind_all_in(
            bad, si.parse_levy_postures(cfg["levy_postures"]), 6.722, SYNTH_VALUES
        )
    # And a private anchor that was not supplied is refused, not silently dropped.
    with pytest.raises(ValueError, match="not supplied"):
        si.wind_all_in(
            cfg["wind"], si.parse_levy_postures(cfg["levy_postures"]), 6.722, {}
        )


def test_cli_refuses_a_private_file_inside_the_repository(cfg: Dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="outside the repository"):
        _cli().run_capex(cfg, str(REPO_ROOT / "conf" / "anything.yaml"))
    with pytest.raises(ValueError, match="required"):
        _cli().run_capex(cfg, None)


def test_config_is_strict(
    cfg: Dict[str, Any], postures: Dict[str, si.LevyPosture]
) -> None:
    bad = copy.deepcopy(cfg["bess"])
    bad["extra"] = 1
    with pytest.raises(ValueError, match="unknown"):
        si.bess_all_in(bad, postures, 6.722, SYNTH_VALUES, SYNTH_SHARES)
    bad = copy.deepcopy(cfg["wind"])
    bad["epc_margin_pct"] = {"low": 0.1, "mode": 0.05, "high": 0.08}
    with pytest.raises(ValueError, match="low <= mode <= high"):
        si.wind_all_in(bad, postures, 6.722, SYNTH_VALUES)


# ---------------------------------------------------------------------------
# Landed cost: independent oracles
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("posture", ["bonded", "prudent", "full_stack_paid"])
def test_levies_match_finance_import_levies(
    postures: Dict[str, si.LevyPosture], posture: str
) -> None:
    p = postures[posture]
    cif, domestic = 480.0, 360.0
    duties, vat = si.levy_lines(cif, domestic, p)
    block = {
        "taxes_indirect": {
            "import_share_pct": cif / (cif + domestic),
            "cid_pct": p.cid_pct,
            "pal_pct": p.pal_pct,
            "sscl_import_pct": p.sscl_import_pct,
            "vat_capex_pct": p.vat_pct,
            "vat_on_full_capex": p.vat_on_domestic,
            "vat_on_duties": True,
            "vat_opex_pct": 0.0,
            "relief": {
                "bonded_scheme": False,
                "vat_capex_relieved": p.vat_relieved,
                "vat_opex_relieved": True,
            },
        }
    }
    indirect = resolve_indirect_taxes(block)
    assert indirect is not None
    lines = capex_uplift_lines_usd(cif + domestic, indirect)
    # site_inputs.levy_lines preserves the frozen PR 6 (15.39.0) flat-CIF blend
    # arithmetic behind capex_blend_summary.json, while finance.import_levies (#2960)
    # applies the statutory 1.10 * CIF + CID + PAL parallel SSCL & VAT formula.
    statutory_sscl_delta = cif * (0.10 + p.cid_pct + p.pal_pct) * p.sscl_import_pct
    statutory_vat_delta = (
        0.0 if p.vat_relieved else (0.10 * cif - cif * p.sscl_import_pct) * p.vat_pct
    )
    assert duties + statutory_sscl_delta == pytest.approx(
        lines["cid_usd"] + lines["pal_usd"] + lines["sscl_import_usd"], rel=1e-12
    )
    assert vat + statutory_vat_delta == pytest.approx(
        lines["vat_capex_usd"], rel=1e-12, abs=1e-12
    )


def test_wind_landed_cost_in_closed_form(
    cfg: Dict[str, Any], postures: Dict[str, si.LevyPosture]
) -> None:
    w = cfg["wind"]
    fx = float(cfg["fx"]["cny_per_usd"])
    got = si.wind_all_in(w, postures, fx, SYNTH_VALUES)["mode"]
    # Closed form, written out here with the synthetic private anchors.
    kb = w["turbine_supply"]["anchors"]["W-KB-TENDER"]["usd_per_kw"] * 1.06
    cif = (0.5 * 2700.0 / fx + 0.25 * kb + 0.25 * 600.0) * 1.005
    duties = cif * (0.0 + 0.05 + 0.025)
    k = 0.6 + 0.4 * (50.0 / 9.5) ** 0.3
    bop = (345.99107142857144 + 300.0 + 197.1875) / 3.0 * k
    wrap = (cif + 40.0) * 0.05
    expected = cif + duties + 40.0 + wrap + bop
    assert got["all_in_usd_per_kw"] == pytest.approx(expected, rel=1e-12)
    assert got["single_machine_factor"] == pytest.approx(k, rel=1e-12)
    # The knowledge base's restatements of the public anchors.
    assert kb / 1.06 == pytest.approx(389.80 * 50.0 / 56.0)
    assert w["bop"]["anchors"]["W-MULLIKULAM-WBS-BOP"]["usd_per_kw"] == pytest.approx(
        (3028800 + 2019200 + 2019200 + 1211520 + 807680 + 1009600 + 946500) / 56000.0
    )


def test_bess_landed_cost_in_closed_form(
    cfg: Dict[str, Any], postures: Dict[str, si.LevyPosture]
) -> None:
    b = cfg["bess"]
    fx = float(cfg["fx"]["cny_per_usd"])
    got = si.bess_all_in(b, postures, fx, SYNTH_VALUES, SYNTH_SHARES)["mode"]
    web = 0.53 * 1000.0 / 1.13 / fx * 1.10 * 1.04
    cif = 0.5 * web + 0.125 * 99.50 + 0.125 * 98.68 + 0.25 * 90.0 * 1.04
    landed = cif * 1.075
    expected = ((landed + 14.0) * 1.08 + 8.0) / 0.9
    assert got["all_in_usd_per_kwh"] == pytest.approx(expected, rel=1e-12)
    assert got["dc_block_share"] == pytest.approx(0.5 * 0.9 + 0.5 * 0.8, rel=1e-12)
    parts = (
        got["landed_equipment_usd_per_kwh"]
        + got["bop_usd_per_kwh"]
        + got["epc_margin_usd_per_kwh"]
        + got["augmentation_usd_per_kwh"]
        + got["land_and_auxiliaries_usd_per_kwh"]
    )
    assert parts == pytest.approx(got["all_in_usd_per_kwh"], rel=1e-12)
    build = si.pricing_build_up(got, 0.10)
    assert (
        build["equipment_usd_per_kwh_base"]
        + build["bop_usd_per_kwh_base"]
        + build["augmentation_reserve_usd_per_kwh_base"]
    ) / 0.9 == pytest.approx(got["all_in_usd_per_kwh"], rel=1e-12)


def test_cases_are_ordered_and_respond_to_their_drivers(
    cfg: Dict[str, Any], postures: Dict[str, si.LevyPosture]
) -> None:
    fx = float(cfg["fx"]["cny_per_usd"])
    wind = si.wind_all_in(cfg["wind"], postures, fx, SYNTH_VALUES)
    bess = si.bess_all_in(cfg["bess"], postures, fx, SYNTH_VALUES, SYNTH_SHARES)
    for res, key in ((wind, "all_in_usd_per_kw"), (bess, "all_in_usd_per_kwh")):
        assert res["low"][key] < res["mode"][key] < res["high"][key]
    # Responsiveness (TEST-01): a dearer FOB or a dearer private anchor raises the blend.
    dear = copy.deepcopy(cfg["wind"])
    dear["turbine_supply"]["web"]["cny_per_kw"]["mode"] = 2900.0
    assert (
        si.wind_all_in(dear, postures, fx, SYNTH_VALUES)["mode"]["all_in_usd_per_kw"]
        > wind["mode"]["all_in_usd_per_kw"]
    )
    more = {**SYNTH_VALUES, "B-OEMH": 100.0}
    assert (
        si.bess_all_in(cfg["bess"], postures, fx, more, SYNTH_SHARES)["mode"][
            "all_in_usd_per_kwh"
        ]
        > bess["mode"]["all_in_usd_per_kwh"]
    )
    assert si.single_machine_factor(50.0, 50.0, 0.7, 0.4) == pytest.approx(1.0)
    assert si.single_machine_factor(50.0, 9.5, 0.7, 0.0) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# The committed blend and everything that consumes it
# ---------------------------------------------------------------------------
def test_committed_capex_summary_is_internally_consistent() -> None:
    doc = json.loads(CAPEX_SUMMARY.read_text(encoding="utf-8"))
    assert doc["config_sha256"] == hashlib.sha256(CONF.read_bytes()).hexdigest()
    # W-4 (#1578): the wording #1560 settled, the same as the scenarios and the methods note.
    note = " ".join(str(_yaml(CONF)["disclosure_note"]).split())
    assert doc["disclosure_note"] == note
    assert "those inputs can be recovered exactly from the published figures" in note
    assert "6702419885" in note
    assert "a reader may be able to back out" not in note
    land = _yaml(CONF)["bess"]["land_and_auxiliaries_share"]
    for c in si.CASES:
        w = doc["wind_usd_per_kw"][c]
        assert w["all_in_usd_per_kw"] == pytest.approx(
            w["turbine_cif_usd_per_kw"]
            + w["duties_usd_per_kw"]
            + w["vat_usd_per_kw"]
            + w["inland_transport_usd_per_kw"]
            + w["epc_wrap_usd_per_kw"]
            + w["bop_single_usd_per_kw"],
            rel=1e-12,
        )
        b = doc["bess_usd_per_kwh_contracted"][c]
        vat_on_import = (
            b["landed_equipment_usd_per_kwh"]
            - b["equipment_cif_usd_per_kwh"]
            - b["duties_usd_per_kwh"]
        )
        pre_land = (
            b["landed_equipment_usd_per_kwh"]
            + b["bop_usd_per_kwh"]
            + b["epc_margin_usd_per_kwh"]
            + (b["vat_usd_per_kwh"] - vat_on_import)
            + b["augmentation_usd_per_kwh"]
        )
        assert b["all_in_usd_per_kwh"] == pytest.approx(
            pre_land / (1.0 - land), rel=1e-12
        )
        assert b["land_and_auxiliaries_usd_per_kwh"] == pytest.approx(
            b["all_in_usd_per_kwh"] - pre_land, rel=1e-9
        )
        assert b["dc_block_cif_usd_per_kwh"] + b["pcs_ems_cif_usd_per_kwh"] == (
            pytest.approx(b["equipment_cif_usd_per_kwh"], rel=1e-12)
        )


def test_pricing_config_and_scenarios_carry_the_blend() -> None:
    doc = json.loads(CAPEX_SUMMARY.read_text(encoding="utf-8"))
    assert doc["schema"] == "dutchbay.epc.capex_blend.v1"
    assert doc["model_version"] == "15.39.0"
    assert doc["config"] == "conf/blue_whale_capex_solar_resource.yaml"
    pricing = _yaml(PRICING)
    bess = doc["bess_usd_per_kwh_contracted"]
    for c in si.CASES:
        assert pricing["bess"]["all_in_usd_per_kwh"][c] == round(
            bess[c]["all_in_usd_per_kwh"], 2
        )
    wind = doc["wind_usd_per_kw"]
    assert pricing["wind"]["capex_usd_per_kw"] == round(
        wind["mode"]["all_in_usd_per_kw"], 2
    )
    assert pricing["wind"]["public_range_usd_per_kw"] == [
        round(wind["low"]["all_in_usd_per_kw"], 2),
        round(wind["high"]["all_in_usd_per_kw"], 2),
    ]
    build = doc["pricing_build_up_mode"]
    for key in ("equipment_usd_per_kwh_base", "bop_usd_per_kwh_base"):
        assert pricing["bess"][key] == round(build[key], 2)
    per_kw = pricing["wind"]["capex_usd_per_kw"]
    per_kwh = pricing["bess"]["all_in_usd_per_kwh"]["mode"]
    # HYBRID carries the pre-19-Dec blend; WIND moved to the 19 Dec 2026 Haywind -15% basis
    # plus 7.5% PAL/SSCL, 1/14 of the $7M shared substation, and $40k construction lease.
    hybrid_techs = _yaml(HYBRID)["generation"]["technologies"]
    assert hybrid_techs["wind"]["capex_usd"] == round(
        per_kw * 1000.0 * hybrid_techs["wind"]["capacity_mw"]
    )
    wind_scen = _yaml(WIND)
    wind_bd = wind_scen["capex"]["breakdown"]
    assert wind_bd["wtg_supply_usd"] == round(
        (19_490_000.0 / 56_000.0) * 0.85 * 9_500.0
    )
    assert wind_bd["pal_sscl_usd"] == round(wind_bd["wtg_supply_usd"] * 0.075)
    assert wind_bd["substation_usd"] == round(7_000_000.0 / 14.0)
    assert sum(wind_bd.values()) == wind_scen["capex"]["usd_total"]
    assert (
        wind_scen["generation"]["technologies"]["wind"]["capex_usd"]
        + wind_bd["substation_usd"]
        == wind_scen["capex"]["usd_total"]
    )
    b = _yaml(HYBRID)["generation"]["technologies"]["bess_1"]
    assert b["capex_usd"] == round(per_kwh * 1000.0 * b["energy_mwh"])
    # #1578 L-11 (solar + BESS v0.10): the explicit augmentation replaces the reserve the
    # all-in holds (the reserve before land and auxiliaries, grossed up by their share).
    reserve = pricing["bess"]["augmentation_reserve_usd_per_kwh_base"] / (
        1.0 - pricing["bess"]["land_and_auxiliaries_share_base"]
    )
    b = _yaml(SOLAR_BESS)["generation"]["technologies"]["bess_1"]
    assert b["capex_usd"] == round((per_kwh - reserve) * 1000.0 * b["energy_mwh"])
    assert b["revenue"]["augmentation_schedule"]
    for path in (HYBRID, SOLAR_BESS):
        scen = _yaml(path)
        techs = scen["generation"]["technologies"]
        assert (
            scen["capex"]["usd_total"]
            == sum(t.get("capex_usd", 0) for t in techs.values()) + 2_000_000
        )


@pytest.mark.skipif(
    not os.environ.get(PRIVATE_ENV), reason="private anchors not supplied"
)
def test_rerun_with_the_private_anchors_reproduces_the_committed_blend() -> None:
    cfg = _yaml(CONF)
    got = _cli().run_capex(cfg, os.environ[PRIVATE_ENV])
    doc = json.loads(CAPEX_SUMMARY.read_text(encoding="utf-8"))
    for key in (
        "wind_usd_per_kw",
        "bess_usd_per_kwh_contracted",
        "pricing_build_up_mode",
    ):
        assert got[key] == doc[key]


# ---------------------------------------------------------------------------
# Solar resource
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def solar() -> Dict[str, Any]:
    pytest.importorskip("pvlib")
    return _cli().run_solar(_yaml(CONF))


def test_stepped_chain_reproduces_the_repository_producer(
    solar: Dict[str, Any],
) -> None:
    # run_solar raises if the stepped chain and compute_solar_aep differ by more than 1e-9.
    at_tmy = solar["at_tmy_point"]
    assert at_tmy["relative_difference_to_producer"] < 1e-12
    assert at_tmy["annual"]["net_ac_mwh"] / 1000.0 == pytest.approx(
        at_tmy["producer_annual_energy_gwh"], rel=1e-12
    )


def test_isotropic_poa_matches_an_independent_closed_form(
    solar: Dict[str, Any],
) -> None:
    ann = solar["at_pv_centroid"]["annual"]
    assert ann["poa_isotropic_closed_form_kwh_m2"] == pytest.approx(
        ann["poa_isotropic_pvlib_kwh_m2"], rel=1e-9
    )
    # Hay-Davies adds circumsolar gain over the isotropic sky at an 8 deg tilt, by little.
    assert 0.0 < ann["poa_kwh_m2"] / ann["poa_isotropic_pvlib_kwh_m2"] - 1.0 < 0.01
    # A one-hour hand check of the closed form: sun at zenith 30 deg due south, 8 deg tilt.
    one = si.isotropic_poa_w_m2(
        np.array([800.0]),
        np.array([700.0]),
        np.array([194.0]),
        np.array([30.0]),
        np.array([180.0]),
        8.0,
        180.0,
        0.25,
    )[0]
    b = math.radians(8.0)
    hand = (
        700.0 * math.cos(math.radians(22.0))
        + 194.0 * (1 + math.cos(b)) / 2
        + 800.0 * 0.25 * (1 - math.cos(b)) / 2
    )
    assert one == pytest.approx(hand, rel=1e-12)


def test_yield_identities(solar: Dict[str, Any]) -> None:
    ann = solar["at_pv_centroid"]["annual"]
    dc_kwp = solar["array"]["dc_mwp"] * 1000.0
    assert ann["specific_yield_kwh_per_kwp"] == pytest.approx(
        ann["net_ac_mwh"] * 1000.0 / dc_kwp, rel=1e-12
    )
    assert ann["performance_ratio"] == pytest.approx(
        ann["specific_yield_kwh_per_kwp"] / ann["poa_kwh_m2"], rel=1e-12
    )
    assert ann["capacity_factor_dc"] == pytest.approx(
        ann["net_ac_mwh"] / (solar["array"]["dc_mwp"] * 8760.0), rel=1e-12
    )
    assert ann["capacity_factor_ac"] == pytest.approx(
        ann["capacity_factor_dc"] * solar["array"]["dc_mwp"] / solar["array"]["ac_mw"],
        rel=1e-12,
    )
    loss = solar["at_pv_centroid"]["loss_breakdown_of_reference"]
    assert 1.0 + loss["total"] == pytest.approx(ann["performance_ratio"], rel=1e-12)
    assert loss["system_losses"] + loss["temperature_and_irradiance"] + loss[
        "inverter_efficiency_and_clipping"
    ] == pytest.approx(loss["total"], rel=1e-12)
    months = solar["at_pv_centroid"]["monthly"]
    for key in ("ghi_kwh_m2", "dni_kwh_m2", "dhi_kwh_m2", "poa_kwh_m2"):
        assert math.fsum(m[key] for m in months) == pytest.approx(ann[key], rel=1e-12)
    assert math.fsum(m["net_ac_mwh"] for m in months) == pytest.approx(
        ann["net_ac_mwh"], rel=1e-12
    )
    # The scenario header's PV energy before the warranted year-1 1% (9.2224 GWh).
    assert solar["at_tmy_point"]["annual"]["net_ac_mwh"] == pytest.approx(
        9222.4, abs=0.05
    )


def _assert_nested_approx(
    expected: Any, actual: Any, *, rel: float = 1e-14, abs_tol: float = 1e-14
) -> None:
    if isinstance(expected, dict):
        assert isinstance(actual, dict)
        assert list(expected.keys()) == list(actual.keys())
        for key, value in expected.items():
            _assert_nested_approx(value, actual[key], rel=rel, abs_tol=abs_tol)
    elif isinstance(expected, list):
        assert isinstance(actual, list)
        assert len(expected) == len(actual)
        for exp_item, act_item in zip(expected, actual, strict=True):
            _assert_nested_approx(exp_item, act_item, rel=rel, abs_tol=abs_tol)
    elif isinstance(expected, float) and not isinstance(expected, bool):
        assert isinstance(actual, float) and not isinstance(actual, bool)
        assert actual == pytest.approx(expected, rel=rel, abs=abs_tol)
    else:
        assert type(expected) is type(actual)
        assert actual == expected


def test_committed_solar_outputs_match_a_rerun(solar: Dict[str, Any]) -> None:
    doc = json.loads(SOLAR_SUMMARY.read_text(encoding="utf-8"))
    assert doc["schema"] == "dutchbay.epc.solar_resource.v1"
    assert doc["model_version"] == "15.39.0"
    assert doc["config"] == "conf/blue_whale_capex_solar_resource.yaml"
    assert doc["scenario"] == "scenarios/blue_whale_hybrid_lot5b_2026.yaml"
    assert doc["config_sha256"] == hashlib.sha256(CONF.read_bytes()).hexdigest()
    fresh = json.loads(json.dumps(solar, sort_keys=True, allow_nan=False))
    envelope = {"schema", "model_version", "config", "config_sha256", "scenario"}
    expected = {k: v for k, v in doc.items() if k not in envelope}
    _assert_nested_approx(expected, fresh)
    mutated = copy.deepcopy(fresh)
    mutated["at_pv_centroid"]["annual"]["net_ac_mwh"] += 1e-9
    with pytest.raises(AssertionError):
        _assert_nested_approx(expected, mutated)
    header = SOLAR_CSV.read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith("month,ghi_kwh_m2,dni_kwh_m2,dhi_kwh_m2,poa_kwh_m2")
    assert len(SOLAR_CSV.read_text(encoding="utf-8").splitlines()) == 13
    site = doc["site"]
    # The value itself is pinned by the re-run comparison above and by the closed-form
    # distance test below; a loose upper bound here added nothing (#1686 domain D-2).
    assert site["tmy_database"].startswith("PVGIS-ERA5")


# ---------------------------------------------------------------------------
# #1578 L-16: the turbine point comes from the siting config, not a third copy
# ---------------------------------------------------------------------------
SITING = REPO_ROOT / "conf" / "blue_whale_wind_siting.yaml"


def _haversine_closed_form(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def test_turbine_point_is_where_the_siting_config_places_the_turbine(
    cfg: Dict[str, Any],
) -> None:
    pytest.importorskip("shapely")
    site = cfg["solar_resource"]["site"]
    assert not {"turbine_latitude", "turbine_longitude"} & set(site)
    assert site["turbine_siting_config"] == "conf/blue_whale_wind_siting.yaml"
    siting = _yaml(SITING)["site"]
    assert siting["turbine_placement"] == "reference_point"
    lat, lon = _cli().siting_turbine_point(site)
    # The reference_point rule puts the tower on DutchBay T2's recorded position.
    assert (lat, lon) == pytest.approx(
        (siting["reference_lat_deg"], siting["reference_lon_deg"]), abs=1e-9
    )
    doc = json.loads(SOLAR_SUMMARY.read_text(encoding="utf-8"))
    assert doc["site"]["distance_to_turbine_m"] == pytest.approx(
        _haversine_closed_form(site["latitude"], site["longitude"], lat, lon), rel=1e-6
    )


def test_turbine_point_follows_the_siting_rule(
    cfg: Dict[str, Any], tmp_path: Path
) -> None:
    # Responsiveness (TEST-01): under the coastal_setback rule the siting config places the
    # tower at #1530's setback spot, west of T2, and the point read here moves with it.
    pytest.importorskip("shapely")
    siting = _yaml(SITING)
    siting["site"]["turbine_placement"] = "coastal_setback"
    moved = tmp_path / "siting.yaml"
    moved.write_text(yaml.safe_dump(siting), encoding="utf-8")
    site = {**cfg["solar_resource"]["site"], "turbine_siting_config": str(moved)}
    lat, lon = _cli().siting_turbine_point(site)
    # The local-frame round trip carries about 1e-8 deg (1 mm) of projection noise.
    assert lat == pytest.approx(siting["site"]["reference_lat_deg"], abs=1e-7)
    assert lon < siting["site"]["reference_lon_deg"] - 1e-3
    # #1530's spot is 79.752666 to six places; the placed tower is 3.4e-8 deg (4 mm) from
    # it, so 1e-6 deg (about 0.1 m) refuses a setback even 1 m off (#1686 assurance AS-1).
    assert lon == pytest.approx(79.752666, abs=1e-6)


def test_run_solar_measures_to_the_turbine_the_siting_rule_places(
    cfg: Dict[str, Any], tmp_path: Path
) -> None:
    # End to end (#1686 assurance AS-2): run_solar itself, not only the helper, follows the
    # siting rule, so a runner that read the reference point directly would fail here.
    pytest.importorskip("pvlib")
    pytest.importorskip("shapely")
    siting = _yaml(SITING)
    siting["site"]["turbine_placement"] = "coastal_setback"
    moved = tmp_path / "siting.yaml"
    moved.write_text(yaml.safe_dump(siting), encoding="utf-8")
    conf = copy.deepcopy(cfg)
    conf["solar_resource"]["site"]["turbine_siting_config"] = str(moved)
    site = conf["solar_resource"]["site"]
    lat, lon = _cli().siting_turbine_point(site)
    out = _cli().run_solar(conf)
    want = _haversine_closed_form(site["latitude"], site["longitude"], lat, lon)
    assert out["site"]["distance_to_turbine_m"] == pytest.approx(want, rel=1e-12)
    # About 123 m to the setback spot, against about 197 m to DutchBay T2.
    assert out["site"]["distance_to_turbine_m"] == pytest.approx(123.43, abs=0.01)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"turbine_latitude": 8.2925}, "must not repeat the turbine point"),
        ({"turbine_longitude": 79.752666}, "must not repeat the turbine point"),
        ({"turbine_siting_config": None}, "turbine_siting_config is required"),
    ],
)
def test_a_turbine_point_copy_or_no_siting_config_is_refused(
    cfg: Dict[str, Any], changes: Dict[str, Any], message: str
) -> None:
    pytest.importorskip("shapely")
    site = cfg["solar_resource"]["site"]
    _cli().siting_turbine_point(site)
    with pytest.raises(ValueError, match=message):
        _cli().siting_turbine_point({**site, **changes})


# ---------------------------------------------------------------------------
# Any scenario (#2698)
# ---------------------------------------------------------------------------
def _private_file(tmp_path: Path, anchors: Dict[str, Any], schema: str) -> Path:
    path = tmp_path / "anchors.yaml"
    path.write_text(yaml.safe_dump({"schema_version": schema, "anchors": anchors}))
    return path


#: Synthetic raw figures whose normalised values are SYNTH_VALUES and SYNTH_SHARES.
SYNTH_RAW = {
    "W-DB150-DEV": {
        "turbine_units": 10,
        "unit_rating_kw": 10000,
        "unit_multiplier_usd": 1000000,
        "turbine_equipment": 60.0,
        "wind_plant_total": 90.0,
    },
    "B-OEMH": {"total_usd": 9000.0, "contracted_kwh": 100.0, "dc_block_usd": 7200.0},
    "B-ENV10": {"total_usd": 10.0, "dc_block_usd": 8.0},
    "B-ENV11": {"total_usd": 10.0, "dc_block_usd": 8.0},
}


def test_the_private_file_is_read_by_the_anchors_the_inputs_name(
    cfg: Dict[str, Any], postures: Dict[str, si.LevyPosture], tmp_path: Path
) -> None:
    path = _private_file(tmp_path, SYNTH_RAW, "blue_whale_private_anchors_v1")
    got = _cli().run_capex(cfg, str(path))
    fx = float(cfg["fx"]["cny_per_usd"])
    want = si.wind_all_in(cfg["wind"], postures, fx, SYNTH_VALUES)
    for case in si.CASES:
        assert got["wind_usd_per_kw"][case] == pytest.approx(want[case], rel=1e-12)
    want = si.bess_all_in(cfg["bess"], postures, fx, SYNTH_VALUES, SYNTH_SHARES)
    for case in si.CASES:
        assert got["bess_usd_per_kwh_contracted"][case] == pytest.approx(
            want[case], rel=1e-12
        )
    committed = json.loads(CAPEX_SUMMARY.read_text(encoding="utf-8"))
    assert got["private_anchor_count"] == committed["private_anchor_count"]
    # Every key of the committed summary is still produced.
    envelope = {"schema", "model_version", "config", "config_sha256", "cases"}
    assert set(got) == set(committed) - envelope
    for case in si.CASES:
        assert set(got["wind_usd_per_kw"][case]) == set(
            committed["wind_usd_per_kw"][case]
        )


@pytest.mark.parametrize(
    ("schema", "drop", "message"),
    [
        ("other_v1", None, "schema_version"),
        ("private_anchors_v1", "B-ENV11", "no block for B-ENV11"),
        ("private_anchors_v1", "W-DB150-DEV", "no block for W-DB150-DEV"),
    ],
)
def test_a_private_file_that_does_not_fit_is_refused(
    cfg: Dict[str, Any], tmp_path: Path, schema: str, drop: Any, message: str
) -> None:
    raw = {k: v for k, v in SYNTH_RAW.items() if k != drop}
    with pytest.raises(ValueError, match=message):
        _cli().run_capex(cfg, str(_private_file(tmp_path, raw, schema)))


def test_a_scenario_names_its_inputs_or_is_not_applicable() -> None:
    cli = _cli()
    named = set()
    for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml")):
        scenario = next(d for d in yaml.safe_load_all(path.read_text()) if d)
        if cli.scenario_inputs(scenario) is not None:
            named.add(path.stem)
    assert named == {"blue_whale_hybrid_lot5b_2026"}
    out = cli.run_for_scenario({"scenario": "scenarios/mullikulam_2x50mw_mannar.yaml"})
    assert out["status"] == "not_applicable"
    assert "capex_solar_resource" in out["reason"]
    with pytest.raises(ValueError, match="scenario=<path> is required"):
        cli.run_for_scenario({"scenario": None})


@pytest.mark.parametrize(
    "block",
    [
        "conf/blue_whale_capex_solar_resource.yaml",
        {},
        {"inputs_config": "conf/blue_whale_capex_solar_resource.yaml", "fx": 7.0},
        {"inputs_config": "conf/blue_whale_wind_siting.yaml"},
    ],
)
def test_a_malformed_inputs_block_is_refused(block: Any) -> None:
    with pytest.raises(ValueError, match="inputs_config|schema_version"):
        _cli().scenario_inputs({"capex_solar_resource": block})


@pytest.mark.parametrize("parts", [[], ["capex", "land"]])
def test_an_unknown_or_empty_part_list_is_refused(parts: Any) -> None:
    with pytest.raises(ValueError, match="parts:"):
        _cli().run_for_scenario(
            {"scenario": str(HYBRID.relative_to(REPO_ROOT)), "parts": parts}
        )


def test_another_projects_public_wind_blend_runs_alone(
    cfg: Dict[str, Any], tmp_path: Path
) -> None:
    """A synthetic second project: one wind price, no battery, no solar, nothing private."""
    wind = copy.deepcopy(cfg["wind"])
    wind["rated_kw"] = 6000.0
    wind["turbine_supply"]["web"]["weight"] = 1.0
    wind["turbine_supply"]["anchors"] = {}
    wind["bop"]["anchors"] = {
        "OWN-QUOTE": {"kind": "public", "weight": 1.0, "usd_per_kw": 250.0}
    }
    inputs = {
        "schema_version": "capex_solar_resource_v1",
        "disclosure_note": "Public figures only.",
        "fx": {"cny_per_usd": 7.0},
        "levy_postures": cfg["levy_postures"],
        "wind": wind,
    }
    (tmp_path / "inputs.yaml").write_text(yaml.safe_dump(inputs))
    scenario = tmp_path / "second.yaml"
    scenario.write_text(
        yaml.safe_dump(
            {"capex_solar_resource": {"inputs_config": str(tmp_path / "inputs.yaml")}}
        )
    )
    raw = {
        "scenario": str(scenario),
        "output": {"capex_summary_json": str(tmp_path / "capex.json")},
    }
    out = _cli().run_for_scenario(raw)
    assert "solar" not in out
    assert "bess_usd_per_kwh_contracted" not in out["capex"]
    assert out["capex"]["private_anchor_count"] == 0
    # Closed form for the mode case, written out from this project's own figures.
    cif = 2700.0 / 7.0 * 1.005
    k = 0.6 + 0.4 * (50.0 / 6.0) ** 0.3
    want = cif * 1.075 + 40.0 + (cif + 40.0) * 0.05 + 250.0 * k
    got = out["capex"]["wind_usd_per_kw"]["mode"]["all_in_usd_per_kw"]
    assert got == pytest.approx(want, rel=1e-12)
    text = (tmp_path / "capex.json").read_text()
    assert "blue_whale" not in text and "W-DB150" not in text
    with pytest.raises(ValueError, match="needs the solar part"):
        _cli().run_for_scenario({**raw, "output": {"solar_monthly_csv": "x.csv"}})


def test_another_projects_solar_resource_states_its_own_sources(
    cfg: Dict[str, Any],
) -> None:
    """Another site, array and cross-check period: the labels and figures follow the file."""
    pytest.importorskip("pvlib")
    pytest.importorskip("shapely")
    conf = copy.deepcopy(cfg)
    sr = conf["solar_resource"]
    sr["site"].update(latitude=7.5, tmy_database="Own mast 2024")
    sr["dc_mwp"] = 5.5
    cc = sr["cross_checks"]
    cc["pvgis"].update(years="2010-2020", tilt_deg=12.0)
    nasa = cc["nasa_power"]
    nasa["annual_2018_2020_kwh_m2_day"] = [5.0, 5.5, 6.0]
    del nasa["annual_2015_2025_kwh_m2_day"]
    conf["sources"] = {}
    out = _cli().run_solar(conf)
    sources = [row["source"] for row in out["cross_checks"]]
    assert sources == [
        "pvlib on the frozen Own mast 2024 TMY (this run)",
        "PVGIS 5.3 PVcalc, PVGIS-ERA5 2010-2020, 12 deg, 14% loss",
        "Global Solar Atlas, optimum tilt 9 deg, GSA losses",
        "NASA POWER SYN1DEG climatology 2001-2025",
        "NASA POWER SYN1DEG annual mean 2018-2020",
    ]
    assert out["cross_checks"][4]["ghi_kwh_m2"] == pytest.approx(5.5 * 365.0)
    assert out["site"]["pv_centroid"][0] == 7.5
    assert out["array"]["dc_mwp"] == 5.5
    assert out["site"]["tmy_database"] == "Own mast 2024"


def test_the_command_prints_one_json_object() -> None:
    pytest.importorskip("pvlib")
    pytest.importorskip("shapely")
    proc = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "scenario=scenarios/blue_whale_hybrid_lot5b_2026.yaml",
            "parts=[solar]",
        ],
        cwd=str(REPO_ROOT),
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["status"] == "completed" and "capex" not in payload


def _public_battery(cfg: Dict[str, Any], share: float = 0.7) -> Dict[str, Any]:
    """A synthetic battery project: one public price that states its own DC-block share."""
    bess = copy.deepcopy(cfg["bess"])
    bess["equipment"]["web"]["weight"] = 0.25
    bess["equipment"]["anchors"] = {
        "OWN-TENDER": {
            "kind": "public",
            "weight": 0.75,
            "usd_per_kwh": 100.0,
            "includes_freight": True,
            "dc_block_share": share,
        }
    }
    return {
        "schema_version": "capex_solar_resource_v1",
        "disclosure_note": "Public figures only.",
        "fx": {"cny_per_usd": 7.0},
        "levy_postures": cfg["levy_postures"],
        "bess": bess,
    }


def test_another_projects_public_battery_blend_runs_alone(
    cfg: Dict[str, Any], tmp_path: Path
) -> None:
    """A battery alone, all prices public: no private file is asked for."""
    inputs = _public_battery(cfg)
    (tmp_path / "inputs.yaml").write_text(yaml.safe_dump(inputs))
    scenario = tmp_path / "battery.yaml"
    scenario.write_text(
        yaml.safe_dump(
            {"capex_solar_resource": {"inputs_config": str(tmp_path / "inputs.yaml")}}
        )
    )
    out = _cli().run_for_scenario({"scenario": str(scenario)})["capex"]
    assert "wind_usd_per_kw" not in out
    assert out["private_anchor_count"] == 0
    web = inputs["bess"]["equipment"]["web"]
    web_share = float(web["dc_block_share"])
    for case in si.CASES:
        web_cif = (
            float(web["cny_per_wh"][case])
            * 1000.0
            / (1.0 + float(web["vat_in_price_pct"]))
            / 7.0
            * float(web["dc_per_contracted"])
            * (1.0 + float(web["freight_insurance_pct"]))
        )
        row = out["bess_usd_per_kwh_contracted"][case]
        cif = 0.25 * web_cif + 0.75 * 100.0
        assert row["equipment_cif_usd_per_kwh"] == pytest.approx(cif, rel=1e-12)
        share = 0.25 * web_share + 0.75 * 0.7
        assert row["dc_block_share"] == pytest.approx(share, rel=1e-12)
        assert row["dc_block_cif_usd_per_kwh"] == pytest.approx(cif * share, rel=1e-12)


def test_the_private_file_is_asked_for_only_when_the_inputs_leave_something_out(
    cfg: Dict[str, Any], tmp_path: Path
) -> None:
    cli = _cli()
    inputs = _public_battery(cfg)
    assert not cli.needs_private_anchors(inputs)
    assert cli.needs_private_anchors(cfg)
    anchors = inputs["bess"]["equipment"]["anchors"]
    del anchors["OWN-TENDER"]["dc_block_share"]
    assert cli.needs_private_anchors(inputs)
    with pytest.raises(ValueError, match="value or its DC-block share"):
        cli.run_capex(inputs, None)
    # The missing share, and only that, is then read from the private file.
    path = _private_file(
        tmp_path,
        {"OWN-TENDER": {"total_usd": 10.0, "dc_block_usd": 7.0}},
        "private_anchors_v1",
    )
    got = cli.run_capex(inputs, str(path))
    want = cli.run_capex(_public_battery(cfg), None)
    assert got["private_anchor_count"] == 1
    assert got["bess_usd_per_kwh_contracted"] == want["bess_usd_per_kwh_contracted"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"dc_block_share": 1.2}, r"OWN-TENDER must be in \[0, 1\]"),
        ({"dc_block_share": -0.1}, r"OWN-TENDER must be in \[0, 1\]"),
        ({"kind": "private"}, "must not carry"),
    ],
)
def test_a_wrong_stated_dc_block_share_is_refused(
    cfg: Dict[str, Any],
    postures: Dict[str, si.LevyPosture],
    changes: Dict[str, Any],
    message: str,
) -> None:
    bess = _public_battery(cfg)["bess"]
    anchor = bess["equipment"]["anchors"]["OWN-TENDER"]
    anchor.update(changes)
    private = {}
    if anchor["kind"] == "private":
        del anchor["usd_per_kwh"]
        private = {"OWN-TENDER": 100.0}
    with pytest.raises(ValueError, match=message):
        si.bess_all_in(bess, postures, 7.0, private, {})


@pytest.mark.parametrize("name", ["pvgis", "global_solar_atlas", "nasa_power"])
def test_a_missing_cross_check_is_named(cfg: Dict[str, Any], name: str) -> None:
    conf = copy.deepcopy(cfg)
    del conf["solar_resource"]["cross_checks"][name]
    with pytest.raises(ValueError, match=f"cross_checks needs {name}:"):
        _cli().run_solar(conf)
