"""Tests for scripts/run_wind_siting_v14.py (a scenario's single-turbine yield).

The OEM power curve is confidential and never enters the repository, so every test here
uses a SYNTHETIC curve. The oracles do not come from the code under test:

* a closed-form Weibull integral for a flat-topped curve,
  ``AEP = P * 8760 * (exp(-(a/A)^k) - exp(-(b/A)^k))``;
* the independently written integrator ``wind_resource.bankable_aep.gross_aep_weibull``,
  which predates this change and is kept off the production path to serve as an oracle;
* the closed-form loss product ``1 - 0.97 * 0.98 * 0.98 * 0.99``;
* the power-law shear ratio ``(130/150)^0.14``.

The one test that touches the real curve runs only where ``BLUE_WHALE_POWER_CURVE_CSV``
points at it, and checks that the committed scenario still equals what the curve yields.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Tuple

import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "run_wind_siting_v14.py"
CONF = REPO_ROOT / "conf" / "blue_whale_wind_siting.yaml"
SCENARIO = REPO_ROOT / "scenarios" / "blue_whale_hybrid_lot5b_2026.yaml"


def _load_cli() -> ModuleType:
    spec = importlib.util.spec_from_file_location("wind_siting_cli", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cli = _load_cli()

WS = np.arange(3.0, 25.01, 0.5)


def _synthetic_curve() -> np.ndarray:
    """A smooth, generic 10 MW-class shape. Not derived from any OEM document."""
    rated, v_in, v_r = 10000.0, 3.0, 11.0
    p = rated * np.clip((WS**3 - v_in**3) / (v_r**3 - v_in**3), 0.0, 1.0)
    p[WS < v_in] = 0.0
    return np.asarray(p, dtype=np.float64)


def _write_curve(path: Path, ws: np.ndarray, pw: np.ndarray) -> Path:
    lines = ["# synthetic test curve", "wind_speed_ms,power_kw,thrust_coefficient"]
    lines += [f"{w},{p},0.5" for w, p in zip(ws, pw, strict=True)]
    path.write_text("\n".join(lines) + "\n")
    return path


def _yield(pw: np.ndarray, **kw: Any) -> Dict[str, Any]:
    args: Dict[str, Any] = dict(
        derated_power_kw=9500.0,
        weibull_a_hub=8.0,
        weibull_k=2.665,
        rho_site_kgm3=1.15,
        rho_curve_kgm3=1.15,
        losses={"availability_pct": 100.0},
        integrator_tolerance_pct=0.1,
    )
    args.update(kw)
    return dict(cli.single_turbine_yield(WS, pw, **args))


# ---------------------------------------------------------------------------
# Closed forms and the independent integrator
# ---------------------------------------------------------------------------
def test_flat_topped_curve_matches_the_closed_form_weibull_integral() -> None:
    a_lo, b_hi, power = 5.0, 20.0, 4000.0
    ws = np.array([a_lo - 0.001, a_lo, b_hi])
    pw = np.array([0.0, power, power])
    A, k = 8.0, 2.0
    got = cli.single_turbine_yield(
        ws,
        pw,
        derated_power_kw=9500.0,
        weibull_a_hub=A,
        weibull_k=k,
        rho_site_kgm3=1.2,
        rho_curve_kgm3=1.2,
        losses={},
        integrator_tolerance_pct=1.0,
    )
    expected = (
        power
        * 8760.0
        * (math.exp(-((a_lo / A) ** k)) - math.exp(-((b_hi / A) ** k)))
        / 1e6
    )
    assert got["gross_aep_gwh"] == pytest.approx(expected, rel=5e-3)


def test_production_and_independent_integrators_agree() -> None:
    from wind_resource.bankable_aep import gross_aep_weibull

    pw = cli.derate_by_clipping(_synthetic_curve(), 9500.0)
    got = _yield(_synthetic_curve(), rho_site_kgm3=1.15, rho_curve_kgm3=1.148)
    oracle = gross_aep_weibull(
        wind_speed_ms=WS,
        power_kw=pw,
        weibull_a=8.0,
        weibull_k=2.665,
        rated_power_kw=9500.0,
        n_turbines=1,
        cut_in_ms=0.0,
        cut_out_ms=float(WS.max()) / got["density_velocity_factor"],
        rho_site_kgm3=1.15,
        rho_ref_kgm3=1.148,
    ).aep_gwh_farm
    assert got["gross_aep_gwh"] == pytest.approx(oracle, rel=1e-3)
    assert got["integrator_gap_pct"] < 0.1


def test_integrator_disagreement_fails_loud() -> None:
    with pytest.raises(ValueError, match="disagree"):
        _yield(_synthetic_curve(), integrator_tolerance_pct=0.0)


def test_loss_stack_matches_the_closed_form_product() -> None:
    losses = {
        "wake_loss_pct": 0.0,
        "availability_pct": 97.0,
        "electrical_loss_pct": 2.0,
        "curtailment_pct": 2.0,
        "other_pct": 1.0,
    }
    got = _yield(_synthetic_curve(), losses=losses)
    retention = 0.97 * 0.98 * 0.98 * 0.99
    assert got["net_aep_gwh"] == pytest.approx(
        got["gross_aep_gwh"] * retention, rel=1e-12
    )
    assert got["total_loss_pct"] == pytest.approx(100.0 * (1.0 - retention), rel=1e-12)
    assert got["net_capacity_factor"] == pytest.approx(
        got["net_aep_gwh"] * 1000.0 / (9.5 * 8760.0)
    )


def test_shear_and_operating_probability_closed_forms() -> None:
    a = cli.weibull_scale_at_height(8.199, 150.0, 130.0, 0.14)
    assert a == pytest.approx(8.199 * (130.0 / 150.0) ** 0.14, rel=1e-15)
    pw = _synthetic_curve()
    p = cli.operating_probability(WS, pw, 8.0, 2.0, 1.0)
    first = float(WS[pw > 0].min())
    assert p == pytest.approx(
        math.exp(-((first / 8.0) ** 2)) - math.exp(-((25.0 / 8.0) ** 2))
    )


# ---------------------------------------------------------------------------
# De-rate and responsiveness
# ---------------------------------------------------------------------------
def test_derate_invariants() -> None:
    pw = _synthetic_curve()
    full = _yield(pw, derated_power_kw=10000.0)["gross_aep_gwh"]
    above = _yield(pw, derated_power_kw=12000.0)["gross_aep_gwh"]
    clipped = _yield(pw, derated_power_kw=9500.0)["gross_aep_gwh"]
    lower = _yield(pw, derated_power_kw=8000.0)["gross_aep_gwh"]
    assert above == pytest.approx(
        full, rel=1e-12
    )  # a ceiling above the curve changes nothing
    assert lower < clipped < full
    assert float(cli.derate_by_clipping(pw, 9500.0).max()) == 9500.0
    with pytest.raises(ValueError):
        cli.derate_by_clipping(pw, 0.0)


def test_yield_responds_to_each_driver() -> None:
    pw = _synthetic_curve()
    base = _yield(pw)["gross_aep_gwh"]
    assert _yield(pw, weibull_a_hub=8.5)["gross_aep_gwh"] > base
    assert _yield(pw, rho_site_kgm3=1.10)["gross_aep_gwh"] < base  # thinner air
    lossy = _yield(pw, losses={"availability_pct": 90.0})
    assert lossy["net_aep_gwh"] == pytest.approx(0.9 * lossy["gross_aep_gwh"])


# ---------------------------------------------------------------------------
# Confidentiality guards on the curve loader
# ---------------------------------------------------------------------------
def test_loader_refuses_missing_and_in_repository_paths(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="No power curve"):
        cli.load_private_power_curve(None)
    inside = REPO_ROOT / "conf" / "blue_whale_wind_siting.yaml"
    with pytest.raises(ValueError, match="outside the repository"):
        cli.load_private_power_curve(str(inside))
    path = _write_curve(tmp_path / "c.csv", WS, _synthetic_curve())
    ws, pw = cli.load_private_power_curve(str(path))
    np.testing.assert_allclose(ws, WS)
    bad = _write_curve(tmp_path / "bad.csv", WS[::-1], _synthetic_curve())
    with pytest.raises(ValueError, match="increasing"):
        cli.load_private_power_curve(str(bad))


# ---------------------------------------------------------------------------
# The whole screen on a synthetic curve
# ---------------------------------------------------------------------------
def _config(curve: Path) -> Dict[str, Any]:
    raw = yaml.safe_load(CONF.read_text())
    raw["turbine"]["power_curve_csv"] = str(curve)
    fl = raw["shadow_flicker"]
    fl.update(time_step_minutes=60, grid_half_width_m=200.0, grid_spacing_m=200.0)
    return dict(raw)


def _run(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = cli.run(cfg, project_name="Test project", config_label="siting.yaml")
    return dict(out)


def test_json_matches_tolerates_ulps_and_rejects_drift() -> None:
    base = {
        "type": "FeatureCollection",
        "features": [
            {
                "properties": {
                    "west_edge_bearing_deg": 28.119886551949254,
                    "area_m2": 93077.0,
                    "placeholder": True,
                },
                "geometry": {"coordinates": [[[79.751395711, 8.291283529]]]},
            }
        ],
    }
    ulps = {
        "type": "FeatureCollection",
        "features": [
            {
                "properties": {
                    "west_edge_bearing_deg": 28.11988655194687,
                    "area_m2": 93077,
                    "placeholder": True,
                },
                "geometry": {"coordinates": [[[79.751395711, 8.291283529]]]},
            }
        ],
    }
    assert cli._json_matches(base, ulps) is True
    drifted = json.loads(json.dumps(base))
    drifted["features"][0]["properties"]["west_edge_bearing_deg"] += 1e-6
    assert cli._json_matches(base, drifted) is False
    assert cli._json_matches({"a": 1.0}, {"a": True}) is False
    assert cli._json_matches({"a": [1.0, 2.0]}, {"a": [1.0]}) is False
    assert cli._json_matches({"a": 1.0}, {"b": 1.0}) is False


def test_run_on_a_synthetic_curve(tmp_path: Path) -> None:
    pytest.importorskip("pvlib")
    pytest.importorskip("shapely")
    curve = _write_curve(tmp_path / "curve.csv", WS, _synthetic_curve())
    out = _run(_config(curve))
    assert out["placeholder_site"] is True
    assert out["lot"]["site_geojson_matches_committed"] is True
    assert out["turbine"]["derated_power_mw"] == 9.5
    # The turbine stands on DutchBay T2 (owner, 2026-11-07), clear of the 60 m setback.
    assert out["turbine"]["placement_rule"] == "reference_point"
    assert (out["turbine"]["lat_deg"], out["turbine"]["lon_deg"]) == pytest.approx(
        (8.2925, 79.7547), abs=1e-9
    )
    assert out["coastal_placement"]["tower_distance_to_coastline_m"] == pytest.approx(
        108.25, abs=0.05
    )
    assert out["coastal_placement"]["tower_distance_to_setback_line_m"] > 0.0
    assert out["coastal_placement"]["rotor_reach_seaward_of_coastline_m"] == 0.0
    assert out["tip_setback"]["setback_m"] == 233.0
    assert len(out["shadow_flicker"]["receptors"]) == 8
    text = json.dumps(out)
    for value in _synthetic_curve()[1:-1]:
        assert f"{value:.6f}" not in text  # no curve value leaks into the output


def test_an_east_facing_coast_runs_end_to_end(tmp_path: Path) -> None:
    """The whole screen on the committed coast mirrored about T2's meridian (#1530 D-2).

    The local frame is a transverse Mercator centred on T2's meridian, which is symmetric
    about that meridian, so the mirrored coast is an exact mirror in the frame.
    """
    pytest.importorskip("pvlib")
    pytest.importorskip("shapely")
    curve = _write_curve(tmp_path / "curve.csv", WS, _synthetic_curve())
    cfg = _config(curve)
    lon0 = float(cfg["site"]["reference_lon_deg"])
    coast = json.loads((REPO_ROOT / cfg["site"]["coastline_geojson"]).read_text())
    for feature in coast["features"]:
        feature["geometry"]["coordinates"] = [
            [2.0 * lon0 - lon, lat] for lon, lat in feature["geometry"]["coordinates"]
        ]
    mirrored = tmp_path / "coast_east.geojson"
    mirrored.write_text(json.dumps(coast))
    cfg["site"]["coastline_geojson"] = str(mirrored)
    cfg["site"]["sea_side_bearing_deg"] = 90.0
    cfg["output"]["site_geojson"] = str(tmp_path / "site.geojson")
    west = _run(_config(curve))
    east = _run(cfg)
    assert east["coastal_placement"]["tower_distance_to_coastline_m"] == pytest.approx(
        west["coastal_placement"]["tower_distance_to_coastline_m"], abs=1e-6
    )
    assert east["lot"]["east_edge_bearing_deg"] == pytest.approx(
        (180.0 - west["lot"]["west_edge_bearing_deg"]) % 360.0, abs=1e-6
    )
    assert "west_edge_bearing_deg" not in east["lot"]
    assert east["lot"]["site_geojson_matches_committed"] is False
    for w, e in zip(
        west["shadow_flicker"]["receptors"],
        east["shadow_flicker"]["receptors"],
        strict=True,
    ):
        assert e["name"] == w["name"]
    site = json.loads((tmp_path / "site.geojson").read_text())
    props = site["features"][0]["properties"]
    assert "Its east edge is" in props["derivation"]
    assert props["east_edge_bearing_deg"] == east["lot"]["east_edge_bearing_deg"]


def _label_inputs() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    raw = yaml.safe_load(CONF.read_text())
    return dict(raw["site"]), dict(raw["labels"])


def test_labels_are_built_from_the_config_values() -> None:
    """The GeoJSON's words carry no number of their own (#1530 domain D-2)."""
    site, labels = _label_inputs()
    committed = json.loads((REPO_ROOT / site["site_geojson"]).read_text())
    lot_props, turbine_props = (f["properties"] for f in committed["features"])
    fields_ = cli.label_fields(site, labels, setback_m=60.0, distance_m=108.25)
    assert fields_["area_ha"] == "9.3077" and fields_["reference_lat"] == "8.292500 N"
    assert fields_["sea_side"] == "west" and fields_["setback_m"] == "60"
    assert labels["lot_derivation"].format(**fields_) == lot_props["derivation"]
    assert lot_props["name"] == labels["lot_name"]
    assert turbine_props["name"] == labels["turbine_name"]
    # Change the config and the words follow.
    site.update(lot_area_m2=90000.0, reference_lat_deg=-8.5, sea_side_bearing_deg=123.0)
    moved = cli.label_fields(site, labels, setback_m=45.5, distance_m=70.04)
    assert moved["area_ha"] == "9.0000"
    assert moved["reference_lat"] == "8.500000 S"
    assert moved["sea_side"] == "seaward"
    assert (moved["setback_m"], moved["distance_m"]) == ("45.5", "70.0")
    text = labels["lot_derivation"].format(**moved)
    assert "9.0000 ha" in text and "8.500000 S" in text and "seaward edge" in text
    turbine = cli.turbine_derivation(labels, "reference_point", moved)
    assert "70.0 m" in turbine and "45.5 m" in turbine


def test_label_block_is_strict() -> None:
    site, labels = _label_inputs()
    with pytest.raises(ValueError, match="missing keys \\['lot_name'\\]"):
        cli.label_fields(
            site,
            {k: v for k, v in labels.items() if k != "lot_name"},
            setback_m=60.0,
            distance_m=1.0,
        )
    with pytest.raises(ValueError, match="unknown keys \\['extra'\\]"):
        cli.label_fields(site, {**labels, "extra": "x"}, setback_m=60.0, distance_m=1.0)
    fields_ = cli.label_fields(site, labels, setback_m=60.0, distance_m=1.0)
    one_rule = {**labels, "turbine_derivation": {"reference_point": "x"}}
    with pytest.raises(ValueError, match="one text per placement rule"):
        cli.turbine_derivation(one_rule, "reference_point", fields_)


def test_hydra_entrypoint_prints_one_json_object(tmp_path: Path) -> None:
    pytest.importorskip("pvlib")
    pytest.importorskip("shapely")
    curve = _write_curve(tmp_path / "curve.csv", WS, _synthetic_curve())
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "BLUE_WHALE_POWER_CURVE_CSV": str(curve),
    }
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "scenario=scenarios/blue_whale_hybrid_lot5b_2026.yaml",
            "siting_overrides={shadow_flicker.time_step_minutes: 60, "
            "shadow_flicker.grid_half_width_m: 0}",
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["status"] == "completed"
    assert payload["config"] == "conf/blue_whale_wind_siting.yaml"
    assert not (tmp_path / "outputs").exists() and not (tmp_path / ".hydra").exists()


# ---------------------------------------------------------------------------
# Any scenario (#2698)
# ---------------------------------------------------------------------------
def test_a_scenario_names_its_siting_or_is_not_applicable() -> None:
    """Every committed scenario either has a siting file or says why not."""
    with_siting = set()
    for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml")):
        scenario = next(d for d in yaml.safe_load_all(path.read_text()) if d)
        siting = cli.scenario_siting(scenario)
        if siting is not None:
            with_siting.add(path.stem)
            assert (REPO_ROOT / siting[0]).is_file()
    assert with_siting == {"blue_whale_hybrid_lot5b_2026"}
    out = cli.run_for_scenario({"scenario": "scenarios/mullikulam_2x50mw_mannar.yaml"})
    assert out["status"] == "not_applicable"
    assert "wind_siting" in out["reason"]


@pytest.mark.parametrize(
    "block",
    [
        "conf/blue_whale_wind_siting.yaml",
        {},
        {"siting_config": "conf/blue_whale_wind_siting.yaml", "hub_height_m": 130},
        {
            "siting_config": "conf/blue_whale_wind_siting.yaml",
            "siting_overrides": {"turbine.no_such_key": 1},
        },
        {
            "siting_config": "conf/blue_whale_wind_siting.yaml",
            "siting_overrides": ["turbine.hub_height_m"],
        },
    ],
)
def test_a_malformed_siting_block_is_refused(block: Any) -> None:
    with pytest.raises(ValueError, match="wind_siting|siting_overrides"):
        cli.scenario_siting({"wind_siting": block})


def test_the_tool_refuses_a_run_without_a_scenario() -> None:
    """There is no default project."""
    with pytest.raises(ValueError, match="scenario=<path> is required"):
        cli.run_for_scenario({"scenario": None})


def test_overrides_reach_the_siting_and_leave_the_file_alone() -> None:
    _, siting = cli.scenario_siting(
        {
            "wind_siting": {
                "siting_config": "conf/blue_whale_wind_siting.yaml",
                "siting_overrides": {"turbine.hub_height_m": 140.0},
            }
        }
    )
    assert siting["turbine"]["hub_height_m"] == 140.0
    assert yaml.safe_load(CONF.read_text())["turbine"]["hub_height_m"] == 130.0


def test_another_site_runs_from_its_own_files(tmp_path: Path) -> None:
    """A synthetic second project elsewhere uses only its own facts and names."""
    pytest.importorskip("pvlib")
    pytest.importorskip("shapely")
    curve = _write_curve(tmp_path / "curve.csv", WS, _synthetic_curve())
    shift = 0.5
    siting = _config(curve)
    siting["turbine"]["power_curve_csv"] = None
    coast = json.loads((REPO_ROOT / siting["site"]["coastline_geojson"]).read_text())
    for feature in coast["features"]:
        feature["geometry"]["coordinates"] = [
            [lon, lat - shift] for lon, lat in feature["geometry"]["coordinates"]
        ]
    (tmp_path / "coast.geojson").write_text(json.dumps(coast))
    siting["site"].update(
        reference_point_name="Mast A",
        reference_lat_deg=siting["site"]["reference_lat_deg"] - shift,
        coastline_geojson=str(tmp_path / "coast.geojson"),
        site_geojson=str(tmp_path / "none.geojson"),
        lot_area_m2=40000.0,
    )
    siting["labels"].update(
        lot_name="Second site lot",
        lot_input_owed="a survey",
        turbine_name="Second site turbine",
        reference_label="Mast A",
        coastline_source="Survey sheet 1",
        setback_name="local plan",
        lot_derivation="Square of {area_ha} ha at {reference_label}.",
        turbine_derivation={
            "reference_point": "On {reference_name}.",
            "coastal_setback": "At {setback_m} m.",
        },
    )
    siting["turbine"].update(
        model="Test turbine", hub_height_m=100.0, rotor_diameter_m=160.0
    )
    siting["output"].update(
        site_geojson=str(tmp_path / "site.geojson"),
        flicker_grid_csv=str(tmp_path / "grid.csv"),
    )
    (tmp_path / "siting.yaml").write_text(yaml.safe_dump(siting))
    scenario = tmp_path / "second.yaml"
    scenario.write_text(
        yaml.safe_dump(
            {
                "project": {"name": "Second project"},
                "wind_siting": {"siting_config": str(tmp_path / "siting.yaml")},
            }
        )
    )
    with pytest.raises(ValueError, match="No power curve"):
        cli.run_for_scenario({"scenario": str(scenario)})
    out = cli.run_for_scenario(
        {"scenario": str(scenario), "power_curve_csv": str(curve)}
    )
    assert out["status"] == "completed" and out["project"] == "Second project"
    assert out["turbine"]["lat_deg"] == pytest.approx(7.7925, abs=1e-9)
    assert out["turbine"]["tip_height_m"] == pytest.approx(180.0)
    assert out["lot"]["side_m"] == pytest.approx(200.0)
    # The closed-form shear ratio, from the file's own hub height.
    res = out["resource"]
    assert res["weibull_a_hub_ms"] == pytest.approx(
        res["weibull_a_ref_ms"]
        * (100.0 / res["reference_height_m"]) ** res["shear_exponent"]
    )
    grid = (tmp_path / "grid.csv").read_text()
    assert grid.startswith("# Second project: shadow-flicker grid.")
    words = json.dumps(out["caveat"]) + grid + (tmp_path / "site.geojson").read_text()
    for foreign in ("Blue Whale", "Lot 5B", "DutchBay", "OpenStreetMap", "T2"):
        assert foreign not in words


def test_a_site_without_a_coastline_is_refused(tmp_path: Path) -> None:
    """The screen is a coastal one: an inland project gets a refusal, not a result."""
    curve = _write_curve(tmp_path / "curve.csv", WS, _synthetic_curve())
    cfg = _config(curve)
    cfg["site"]["coastline_geojson"] = None
    with pytest.raises(ValueError, match="site.coastline_geojson"):
        _run(cfg)


# ---------------------------------------------------------------------------
# The committed scenario against the curve it was derived from (private input)
# ---------------------------------------------------------------------------
def test_scenario_wind_block_is_internally_consistent() -> None:
    scen = yaml.safe_load(SCENARIO.read_text())
    wind = scen["generation"]["technologies"]["wind"]
    solar = scen["generation"]["technologies"]["solar"]
    assert wind["capacity_mw"] == 9.5
    assert wind["aep_gwh"] == pytest.approx(
        wind["capacity_mw"] * 8.76 * wind["capacity_factor"], abs=0.005
    )
    # Re-pinned for PR 6 capex: the blended single-turbine mode, USD 936.84/kW
    # (conf/blue_whale_capex_solar_resource.yaml). Before: 1300.0 (the B09 placeholder).
    assert wind["capex_usd"] == pytest.approx(936.84 * 1000.0 * wind["capacity_mw"])
    project = scen["project"]
    assert project["capacity_mw"] == wind["capacity_mw"] + solar["capacity_mw"]
    blend = (
        wind["capacity_mw"] * wind["capacity_factor"]
        + solar["capacity_mw"] * solar["capacity_factor"]
    ) / project["capacity_mw"]
    assert project["capacity_factor"] == pytest.approx(blend, abs=5e-7)
    e_w = wind["capacity_mw"] * wind["capacity_factor"]
    e_s = solar["capacity_mw"] * solar["capacity_factor"]
    tariff = (e_w * 25.73 + e_s * 20.72) / (e_w + e_s)
    assert scen["tariff"]["lkr_per_kwh"] == pytest.approx(tariff, abs=0.005)


@pytest.mark.skipif(
    not os.environ.get("BLUE_WHALE_POWER_CURVE_CSV"),
    reason="needs the confidential curve (BLUE_WHALE_POWER_CURVE_CSV); it is never in the repository",
)
def test_scenario_matches_the_private_curve_yield() -> None:
    raw = yaml.safe_load(CONF.read_text())
    basis = cli.resource_basis(raw["resource"])
    ws, pw = cli.load_private_power_curve(os.environ["BLUE_WHALE_POWER_CURVE_CSV"])
    a_hub = cli.weibull_scale_at_height(
        basis["weibull_a_ref_ms"],
        basis["reference_height_m"],
        130.0,
        basis["shear_exponent"],
    )
    got = cli.single_turbine_yield(
        ws,
        pw,
        derated_power_kw=raw["turbine"]["derated_power_kw"],
        weibull_a_hub=a_hub,
        weibull_k=basis["weibull_k"],
        rho_site_kgm3=basis["air_density_site_kgm3"],
        rho_curve_kgm3=raw["turbine"]["power_curve_air_density_kgm3"],
        losses=basis["losses"],
        integrator_tolerance_pct=raw["resource"]["integrator_tolerance_pct"],
    )
    # From PR 5 the scenario's wind CF rests on the met-mast transfer; this screen's ERA5
    # basis is recorded in that run's summary, which must still equal what the curve yields.
    era5 = json.loads(
        (
            REPO_ROOT / "docs" / "blue_whale" / "met_mast_transfer_summary.json"
        ).read_text()
    )["yield"]["era5_weibull_basis_1530"]
    assert era5["net_capacity_factor"] == pytest.approx(
        got["net_capacity_factor"], abs=5e-7
    )
    assert era5["net_aep_gwh"] == pytest.approx(got["net_aep_gwh"], abs=0.005)
