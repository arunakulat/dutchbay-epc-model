"""Regression and fail-closed tests for D-14 ARCH-01 default retirement (#2919)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.cli.cli_capital_structure_optimize_hydra import default_n_steps
from analytics.cost.contingency import (
    default_qra_confidence_level,
    resolve_contingency,
)
from analytics.dscr_sensitivity import (
    analyze_dscr_sensitivity,
    default_dscr_sensitivity_params,
)
from analytics.fx.fx_calibration import default_horizon_years
from analytics.fx.fx_fetch import FXRequestConfig, default_timeout_s
from analytics.gis.gis_export import grid_specs
from analytics.power_curves.oem_parser import ENVISION_EN171_65_SPECS, _build_specs
from scripts.ci import check_magic_constants as arch01
from solar_resource.pv_bess_sizing_runner import default_n_workers
from wind_resource.bankable_aep import default_wind_rose_sectors
from wind_resource.era5_grid import GridSpec, fetch_cell_results

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_global_sa_cli() -> Any:
    spec = importlib.util.spec_from_file_location(
        "run_global_sensitivity", REPO_ROOT / "scripts" / "run_global_sensitivity.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_governed_defaults_load_from_yaml() -> None:
    """Each retired Python fallback now resolves from its governed YAML source."""
    assert default_dscr_sensitivity_params() == (20.0, 9)
    assert default_qra_confidence_level() == pytest.approx(0.80)
    assert default_horizon_years() == pytest.approx(1.0)
    assert default_timeout_s() == pytest.approx(10.0)
    assert default_wind_rose_sectors() == 12
    assert default_n_steps() == 6
    assert default_n_workers() == 1
    assert rfp._resolve_pipeline_float_default(
        OmegaConf.create({}), "wind_tolerance_pct"
    ) == pytest.approx(0.5)
    assert rfp._resolve_pipeline_float_default(
        OmegaConf.create({}), "solar_tolerance_pct"
    ) == pytest.approx(0.5)
    assert rfp._resolve_ann_c_joint_run_params(OmegaConf.create({})) == (2, 2249)
    gsa_cli = _load_global_sa_cli()
    assert gsa_cli._default_global_sa_counts() == {
        "morris_trajectories": 16,
        "sobol_n": 256,
        "pawn_n": 256,
        "pawn_slices": 10,
    }


def test_missing_governed_yaml_defaults_fail_closed(tmp_path: Path) -> None:
    """Omitting required keys from governed YAML fails closed with ValueError."""
    empty_yaml = tmp_path / "empty.yaml"
    empty_yaml.write_text("defaults: {}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="dscr_sensitivity"):
        default_dscr_sensitivity_params(empty_yaml)
    with pytest.raises(ValueError, match="qra_confidence_level"):
        default_qra_confidence_level(empty_yaml)
    with pytest.raises(ValueError, match="horizon_years"):
        default_horizon_years(empty_yaml)
    with pytest.raises(ValueError, match="timeout_s|schema"):
        default_timeout_s(empty_yaml)
    with pytest.raises(ValueError, match="n_steps"):
        default_n_steps(empty_yaml)
    with pytest.raises(ValueError, match="n_workers"):
        default_n_workers(empty_yaml)
    with pytest.raises(ValueError, match="wind_tolerance_pct"):
        rfp._resolve_pipeline_float_default(
            OmegaConf.create({}), "wind_tolerance_pct", conf_path=empty_yaml
        )
    with pytest.raises(ValueError, match="ann_c_joint"):
        rfp._resolve_ann_c_joint_run_params(OmegaConf.create({}), conf_path=empty_yaml)
    gsa_cli = _load_global_sa_cli()
    with pytest.raises(ValueError, match="global_sensitivity"):
        gsa_cli._default_global_sa_counts(empty_yaml)


def test_dscr_sensitivity_uses_governed_yaml_when_section_omitted() -> None:
    cfg = OmegaConf.create(
        {
            "project": {"capex_usd": 200e6, "degradation": 0.006, "life_years": 20},
            "wind_resource": {"aep_p50_mwh": 100_000, "aep_p99_mwh": 85_000},
            "revenue": {"tariff_usd_mwh": 50.0},
            "operations": {"opex_usd_year": 2.5e6},
            "financing": {
                "dscr_target_p50": 1.30,
                "dscr_target_p99": 1.00,
                "debt_ratio_max": 0.70,
                "debt_rate": 0.08,
            },
        }
    )
    res = analyze_dscr_sensitivity(cfg, variables=["tariff"])
    assert res["sensitivity_config"]["perturbation_range_pct"] == pytest.approx(20.0)
    assert res["sensitivity_config"]["n_steps"] == 9


def test_qra_contingency_and_fx_timeout_resolve_from_governed_defaults() -> None:
    qra = resolve_contingency(
        100_000_000.0,
        {"contingency": {"method": "qra", "base_cost_uncertainty_pct": 10.0}},
    )
    assert qra.confidence_level == pytest.approx(0.80)

    fx_cfg = FXRequestConfig.from_scenario({"fx": {"source": {"mode": "latest"}}})
    assert fx_cfg.timeout_s == pytest.approx(10.0)
    with pytest.raises(ValueError, match="timeout_s"):
        FXRequestConfig.from_scenario(
            {"fx": {"source": {"mode": "latest", "timeout_s": True}}}
        )


def test_standalone_required_keys_fail_closed() -> None:
    """Missing required standalone keys fail closed instead of inventing defaults."""
    with pytest.raises(ValueError, match="requires integer 'n'"):
        grid_specs(
            {
                "center_lat": 8.27,
                "center_lon": 79.75,
                "grids": [{"name": "coarse", "cell_deg": 0.25, "mode": "native"}],
            }
        )

    spec = GridSpec("coarse", 8.27, 79.75, n=3, cell_deg=0.25, mode="native")
    with pytest.raises(ValueError, match="num_turbines"):
        fetch_cell_results(spec, SimpleNamespace(project_name="x"))
    with pytest.raises(ValueError, match="num_turbines"):
        fetch_cell_results(spec, SimpleNamespace(project_name="x", num_turbines=0))


def test_oem_parser_does_not_invent_hub_height_when_absent() -> None:
    """_build_specs returns None for missing/empty hub_heights instead of [150.0]."""
    assert ENVISION_EN171_65_SPECS["hub_height_m"] == pytest.approx(150.0)
    entry = {
        "rated_capacity_kw": 10000,
        "hub_heights": [],
        "cut_in": 3.0,
        "rated": 11.0,
        "cut_out": 25.0,
    }
    specs = _build_specs(entry, "synthetic_ref")
    assert specs["hub_height_m"] is None


def test_arch01_baseline_ratcheted_cleanly() -> None:
    """ARCH-01 baseline shrunk below 732 and target modules carry zero defaults."""
    baseline = arch01.load_baseline()
    total = sum(sum(v.values()) for v in baseline.values())
    assert total < 732

    retired_files = (
        "analytics/cli/cli_capital_structure_optimize_hydra.py",
        "analytics/cost/contingency.py",
        "analytics/dscr_sensitivity.py",
        "analytics/fx/fx_calibration.py",
        "analytics/fx/fx_fetch.py",
        "analytics/gis/gis_export.py",
        "analytics/power_curves/oem_parser.py",
        "run_full_pipeline_v14.py",
        "scripts/run_global_sensitivity.py",
        "solar_resource/pv_bess_sizing_runner.py",
        "wind_resource/aep_summary.py",
        "wind_resource/era5_grid.py",
        "wind_resource/era5_retrieval.py",
    )
    for rel in retired_files:
        hits = arch01.scan_file(REPO_ROOT / rel, REPO_ROOT)
        assert not [h for h in hits if h.kind == "default"], rel
