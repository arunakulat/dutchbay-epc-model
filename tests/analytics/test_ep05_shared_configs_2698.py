"""Multi-scenario TEST-01 verification for EP-05 shared configs (#2698 Slice 2).

Covers:
1. ``config/sensitivity_parameters.yaml`` + ``scripts/run_tornado_from_cli.py`` resolving
   base values from each active scenario across DutchBay and Mullikulam with zero KPI shift
   on ``dutchbay_lendercase_2025Q4.yaml``.
2. ``monte_carlo/default.yaml`` running cleanly across DutchBay and Mullikulam with zero
   dead parameters, zero base-outside-bounds warnings, and non-degenerate sweeps.
3. ``conf/bess_synthetic_assessment.yaml`` failing closed when ``base_scenario`` is omitted
   and reconciling to closed-form ``R * MW * 12`` across distinct BESS inputs.
4. General vs scenario-bound what-if cases operating across DutchBay and Mullikulam with
   zero KPI shift on ``dutchbay_lendercase_2025Q4.yaml``.
"""

from __future__ import annotations

import copy
import importlib.util
import sys
import warnings
from pathlib import Path
from typing import Any, Mapping

import pandas as pd
import pytest
import yaml

from analytics.bess_synthetic_assessment import (
    AssessmentSpec,
    _battery_capex_usd,
    assess_synthetic_bess,
    settle_case,
    synthetic_request,
)
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.mc.engine import MonteCarloEngine
from analytics.scenario_loader import load_scenario_config
from analytics.what_if_cases import load_what_if_case, run_what_if_case
from tests._canon import (
    LENDER_MIN_DSCR,
    LENDER_PROJECT_IRR,
    LENDER_PROJECT_NPV,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DUTCHBAY_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
MULLIKULAM_SCENARIO = REPO_ROOT / "scenarios" / "mullikulam_2x50mw_mannar.yaml"
SENSITIVITY_YAML = REPO_ROOT / "config" / "sensitivity_parameters.yaml"
MC_DEFAULT_YAML = REPO_ROOT / "monte_carlo" / "default.yaml"
BESS_CONF_YAML = REPO_ROOT / "conf" / "bess_synthetic_assessment.yaml"
GENERAL_DELAY_YAML = (
    REPO_ROOT / "conf" / "what_if" / "every_scenario_grid_connection_delay.yaml"
)


def _load_tornado_cli() -> Any:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    spec = importlib.util.spec_from_file_location(
        "scripts.run_tornado_from_cli",
        REPO_ROOT / "scripts" / "run_tornado_from_cli.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts.run_tornado_from_cli"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_sensitivity_parameters_yaml_resolves_across_two_scenarios(
    tmp_path: Path,
) -> None:
    raw = yaml.safe_load(SENSITIVITY_YAML.read_text(encoding="utf-8"))
    assert isinstance(raw, list) and len(raw) >= 5
    for entry in raw:
        assert "base_value" not in entry

    cli = _load_tornado_cli()
    dutchbay_cfg = load_scenario_config(DUTCHBAY_SCENARIO)
    mullikulam_cfg = load_scenario_config(MULLIKULAM_SCENARIO)

    db_params = cli.load_parameters_from_yaml(
        SENSITIVITY_YAML, base_config=dutchbay_cfg
    )
    mk_params = cli.load_parameters_from_yaml(
        SENSITIVITY_YAML, base_config=mullikulam_cfg
    )
    db_by_name = {p.variable_name: p.base_value for p in db_params}
    mk_by_name = {p.variable_name: p.base_value for p in mk_params}

    assert db_by_name["tariff.lkr_per_kwh"] == pytest.approx(20.3)
    assert mk_by_name["tariff.lkr_per_kwh"] == pytest.approx(13.22)
    assert db_by_name["project.capacity_factor"] == pytest.approx(0.324)
    assert mk_by_name["project.capacity_factor"] == pytest.approx(0.2713)

    db_out = tmp_path / "dutchbay_tornado.csv"
    mk_out = tmp_path / "mullikulam_tornado.csv"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        rc_db = cli.main(
            [
                "--config",
                str(DUTCHBAY_SCENARIO),
                "--parameters",
                str(SENSITIVITY_YAML),
                "--metric",
                "project_irr",
                "--output",
                str(db_out),
            ]
        )
        rc_mk = cli.main(
            [
                "--config",
                str(MULLIKULAM_SCENARIO),
                "--parameters",
                str(SENSITIVITY_YAML),
                "--metric",
                "project_irr",
                "--output",
                str(mk_out),
            ]
        )
    assert rc_db == 0
    assert rc_mk == 0

    df_db = pd.read_csv(db_out)
    df_mk = pd.read_csv(mk_out)
    assert df_db["base_case"].iloc[0] == pytest.approx(LENDER_PROJECT_IRR, rel=1e-12)
    assert df_db["base_case"].iloc[0] != pytest.approx(
        df_mk["base_case"].iloc[0], abs=1e-4
    )
    for df in (df_db, df_mk):
        tariff_row = df[df["variable_name"] == "tariff.lkr_per_kwh"].iloc[0]
        assert tariff_row["impact_abs"] > 0.0


def test_tornado_cli_omitted_base_value_validation_and_native_capex(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = _load_tornado_cli()

    with pytest.raises(ValueError, match="omits base_value"):
        cli.load_parameters_from_yaml(SENSITIVITY_YAML)

    missing_key = tmp_path / "missing_key.yaml"
    missing_key.write_text(
        "- variable_name: nonexistent.key\n  low_pct: -10\n  high_pct: 10\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="could not be resolved"):
        cli.load_parameters_from_yaml(
            missing_key, base_config=load_scenario_config(DUTCHBAY_SCENARIO)
        )

    rc = cli.main(
        [
            "--config",
            str(DUTCHBAY_SCENARIO),
            "--parameters",
            str(missing_key),
            "--metric",
            "project_irr",
        ]
    )
    assert rc == 2
    assert "ERROR loading parameters" in capsys.readouterr().err

    native_cfg = {"capex": {"input": {"amount": 42_000_000.0}}}
    capex_only = tmp_path / "capex_only.yaml"
    capex_only.write_text(
        "- variable_name: capex.usd_total\n  low_pct: -10\n  high_pct: 10\n",
        encoding="utf-8",
    )
    resolved = cli.load_parameters_from_yaml(capex_only, base_config=native_cfg)
    assert resolved[0].variable_name == "capex.input.amount"
    assert resolved[0].base_value == pytest.approx(42_000_000.0)

    # Boolean value is rejected as non-numeric when resolving base_value.
    with pytest.raises(ValueError, match="could not be resolved"):
        cli.load_parameters_from_yaml(
            capex_only, base_config={"capex": {"usd_total": True}}
        )

    # Mapping with one custom list key resolves cleanly; ambiguous/empty/bad YAML fail loud.
    custom_map = tmp_path / "custom_map.yaml"
    custom_map.write_text(
        "custom_list:\n  - variable_name: capex.usd_total\n    base_value: 10.0\n    low_pct: -5\n    high_pct: 5\n",
        encoding="utf-8",
    )
    assert len(cli.load_parameters_from_yaml(custom_map)) == 1

    ambiguous = tmp_path / "ambiguous.yaml"
    ambiguous.write_text("a: []\nb: []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="single parameter list"):
        cli.load_parameters_from_yaml(ambiguous)

    scalar_yaml = tmp_path / "scalar.yaml"
    scalar_yaml.write_text("just_a_string\n", encoding="utf-8")
    with pytest.raises(ValueError, match="expected a YAML list or mapping"):
        cli.load_parameters_from_yaml(scalar_yaml)

    bad_item = tmp_path / "bad_item.yaml"
    bad_item.write_text("- not_a_mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a mapping"):
        cli.load_parameters_from_yaml(bad_item)

    empty_list = tmp_path / "empty.yaml"
    empty_list.write_text("[]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no parameters found"):
        cli.load_parameters_from_yaml(empty_list)

    empty_scenario = tmp_path / "empty_scenario.yaml"
    empty_scenario.write_text("project: {name: Empty}\n", encoding="utf-8")
    assert cli.main(["--config", str(empty_scenario), "--preset", "tax"]) == 2


def test_monte_carlo_default_yaml_runs_two_scenarios_and_preserves_lender_kpis() -> (
    None
):
    mc_raw = yaml.safe_load(MC_DEFAULT_YAML.read_text(encoding="utf-8"))
    mc_params = mc_raw["monte_carlo"]["parameters"]
    assert all(p["name"] != "tariff.lkr_per_kwh" for p in mc_params)

    for scenario_path in (DUTCHBAY_SCENARIO, MULLIKULAM_SCENARIO):
        cfg = copy.deepcopy(load_scenario_config(scenario_path))
        cfg["monte_carlo"] = copy.deepcopy(mc_raw["monte_carlo"])
        cfg["monte_carlo"]["n_trials"] = 4
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            engine = MonteCarloEngine(cfg)
            result = engine.run(n_trials=4)
        assert engine._dead_param_names == []
        assert engine._base_outside_bounds == []
        assert result.failed_iterations == 0
        assert result.metadata["degenerate_sweep"] is False
        irrs = [float(v) for v in result.trials["project_irr"] if v is not None]
        assert len(irrs) == 4
        assert max(irrs) > min(irrs)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        base_out = evaluate_with_overrides(
            raw_config=load_scenario_config(DUTCHBAY_SCENARIO),
            return_full_result=True,
        )
    assert isinstance(base_out, dict)
    kpis = base_out["kpis"]
    assert isinstance(kpis, Mapping)
    assert kpis["project_irr"] == pytest.approx(LENDER_PROJECT_IRR, rel=1e-12)
    assert kpis["project_npv"] == pytest.approx(LENDER_PROJECT_NPV, rel=1e-12)
    assert kpis["min_dscr"] == pytest.approx(LENDER_MIN_DSCR, rel=1e-12)


def test_bess_synthetic_assessment_requires_explicit_scenario_and_matches_oracle() -> (
    None
):
    raw = yaml.safe_load(BESS_CONF_YAML.read_text(encoding="utf-8"))
    assert raw["base_scenario"] is None

    omitted_spec = AssessmentSpec.model_validate(
        {k: v for k, v in raw.items() if k not in {"defaults", "hydra"}}
    )
    with pytest.raises(ValueError, match="must be provided explicitly"):
        assess_synthetic_bess(omitted_spec, REPO_ROOT)

    blank_spec = omitted_spec.model_copy(update={"base_scenario": "   "})
    with pytest.raises(ValueError, match="must be provided explicitly"):
        assess_synthetic_bess(blank_spec, REPO_ROOT)

    # Multi-case closed-form oracle check (R * MW * 12) for a distinct synthetic plant.
    other_bess: dict[str, Any] = {
        "project": {"name": "Synthetic 25MW BESS", "cod_year": 2028},
        "capex": {"usd_total": 12_000_000.0},
        "generation": {
            "technologies": {
                "bess_unit": {
                    "type": "bess",
                    "power_mw": 25.0,
                    "energy_mwh": 100.0,
                    "duration_h": 4.0,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 1_500_000.0,
                        "contract_years": 10,
                        "availability_factor": 1.0,
                        "dispatchable_ratio": 1.0,
                        "mdsc_fade_pct_annual": 0.0,
                    },
                }
            }
        },
    }
    explicit_spec = omitted_spec.model_copy(
        update={"base_scenario": "scenarios/ceb_bess_10mw_capacity_charge.yaml"}
    )
    settled = settle_case(other_bess, explicit_spec)
    expected_annual_lkr = 1_500_000.0 * 25.0 * 12.0
    assert [row.net_payment_lkr for row in settled.annual] == pytest.approx(
        [expected_annual_lkr] * 10
    )

    # Multi-technology capex resolution and synthetic_request validation guards.
    hybrid = copy.deepcopy(other_bess)
    hybrid["generation"]["technologies"]["wind"] = {"type": "wind", "capacity_mw": 50.0}
    with pytest.raises(ValueError, match="capex_usd is required"):
        _battery_capex_usd(hybrid, "bess_unit")
    hybrid["generation"]["technologies"]["bess_unit"]["capex_usd"] = 8_500_000.0
    assert _battery_capex_usd(hybrid, "bess_unit") == pytest.approx(8_500_000.0)

    with pytest.raises(ValueError, match="Export loss"):
        synthetic_request(other_bess, explicit_spec, export_loss_fraction=1.5)
    with pytest.raises(ValueError, match="Cycle depth"):
        synthetic_request(other_bess, explicit_spec, cycle_depth_fraction=0.0)
    with pytest.raises(ValueError, match="exceed 24 hours"):
        synthetic_request(
            other_bess,
            explicit_spec.model_copy(
                update={"charge_hours": 12, "discharge_hours": 13}
            ),
        )
    with pytest.raises(ValueError, match="exceed stored"):
        synthetic_request(
            other_bess,
            explicit_spec.model_copy(
                update={
                    "charge_efficiency_fraction": 0.80,
                    "output_efficiency_fraction": 0.90,
                }
            ),
        )
    with pytest.raises(ValueError, match="Charging efficiency"):
        synthetic_request(
            other_bess,
            explicit_spec.model_copy(
                update={
                    "charge_efficiency_fraction": 0.0,
                    "output_efficiency_fraction": 0.0,
                }
            ),
        )
    with pytest.raises(ValueError, match="exactly one battery"):
        synthetic_request({"generation": {"technologies": {}}}, explicit_spec)

    bad_years = copy.deepcopy(other_bess)
    bad_years["generation"]["technologies"]["bess_unit"]["revenue"][
        "contract_years"
    ] = 20
    with pytest.raises(ValueError, match="1..15-year contract"):
        synthetic_request(bad_years, explicit_spec)


def test_what_if_general_delay_runs_across_two_scenarios_without_kpi_shift() -> None:
    for scenario_path in (DUTCHBAY_SCENARIO, MULLIKULAM_SCENARIO):
        case = load_what_if_case(GENERAL_DELAY_YAML, scenario=scenario_path)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = run_what_if_case(case)
        if scenario_path == DUTCHBAY_SCENARIO:
            assert result["base"]["kpis"]["project_irr"] == pytest.approx(
                LENDER_PROJECT_IRR, rel=1e-12
            )
            assert result["base"]["kpis"]["project_npv"] == pytest.approx(
                LENDER_PROJECT_NPV, rel=1e-12
            )
        by_months = {v["parameters"]["delay_months"]: v for v in result["variants"]}
        assert {12, 24} <= set(by_months)
        assert (
            by_months[24]["kpis"]["project_npv"]
            < by_months[12]["kpis"]["project_npv"]
            < result["base"]["kpis"]["project_npv"]
        )
