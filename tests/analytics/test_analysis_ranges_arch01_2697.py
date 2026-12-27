"""ARCH-01 (#2697 Slice 2): analysis & sensitivity ranges live in config/defaults.yaml."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping

import numpy as np
import pytest
import yaml

from analytics import analysis_ranges as ar
from analytics import capital_structure_optimizer_v14 as cso
from analytics import fx_sensitivity_real as fx_real
from analytics.gis import mcdm_suitability as mcdm
from app.reports import capital_structure_section as cap_sec
from app.reports import lender_sensitivity_section as sens_sec
from app.reports import solar_assessment as sa

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULTS_YAML = REPO_ROOT / "config" / "defaults.yaml"


def _copy_defaults(tmp_path: Path, mutate: Any) -> Path:
    raw = yaml.safe_load(DEFAULTS_YAML.read_text(encoding="utf-8"))
    mutate(raw)
    out = tmp_path / "defaults.yaml"
    out.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# 1. Default parity with legacy values
# ---------------------------------------------------------------------------


def test_defaults_yaml_matches_legacy_analysis_ranges() -> None:
    """Loading config/defaults.yaml preserves 100% of legacy analysis ranges."""
    loaded = ar.load_analysis_ranges_defaults()

    assert loaded.capital_structure_optimizer.lkr_bounds == (0.0, 1.0)
    assert loaded.capital_structure_optimizer.dfi_bounds == (0.0, 1.0)
    assert loaded.capital_structure_optimizer.debt_mix_n_steps == 6
    assert loaded.capital_structure_optimizer.contingency_bounds == (0.0, 0.20)
    assert loaded.capital_structure_optimizer.contingency_n_steps == 11

    assert (
        cap_sec.DEFAULT_CAPITAL_STRUCTURE_SETTINGS
        == cap_sec.CapitalStructureSettings(
            enabled=False,
            lkr_bounds=(0.0, 0.6),
            dfi_bounds=(0.0, 0.4),
            mix_steps=6,
            contingency_bounds=(0.0, 0.20),
            contingency_steps=11,
            gearing_bounds=(0.30, 0.80),
            gearing_steps=11,
        )
    )

    fx_cfg = fx_real.FXSensitivityConfig()
    assert fx_cfg.fx_rate_shocks == [-0.10, -0.05, 0.0, 0.05, 0.10]
    assert fx_cfg.hedge_ratio_values == [0.0, 0.5, 1.0]
    assert fx_cfg.spread_shocks_bps == [0.0, 50.0, 100.0]
    assert fx_cfg.confidence_level == 0.95
    assert loaded.fx_sensitivity.fx_variation_pct == 10.0
    assert loaded.fx_sensitivity.fx_steps == 5
    assert loaded.fx_sensitivity.hedge_ratio_steps == (0.0, 0.25, 0.5, 0.75, 1.0)
    assert loaded.fx_sensitivity.spread_variation_bps == 100.0
    assert loaded.fx_sensitivity.spread_steps == 5

    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.ke_values == (
        0.10,
        0.12,
        0.14,
        0.16,
        0.18,
        0.20,
    )
    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.fx_variation_pct == 10.0
    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.fx_steps == 5
    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.hedge_ratio_steps == (
        0.0,
        0.25,
        0.5,
        0.75,
        1.0,
    )
    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.spread_variation_bps == 100.0
    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.spread_steps == 5
    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.pareto_grid == (
        sens_sec.ParetoAxis("Financing_Terms.tenor_years", (-3.0, 0.0, 3.0)),
        sens_sec.ParetoAxis("Financing_Terms.target_dscr", (-0.1, 0.0, 0.1)),
    )
    assert sens_sec.DEFAULT_SENSITIVITY_SETTINGS.sobol_n == 64

    assert sa.TARIFF_FACTORS == (0.6, 0.8, 1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0)
    assert sa.CAPEX_FACTORS == (0.75, 0.875, 1.0, 1.1, 1.25)
    assert sa.BREAKEVEN_BRACKETS == ((0.5, 6.0), (1.0, 6.0))
    assert sa.GEARING_RANGE == (0.30, 0.75)
    assert sa.GEARING_N_STEPS == 10
    assert sa.DSCR_TARGETS == (1.05, 1.10, 1.20, 1.30, 1.40, 1.50, 1.60)
    assert sa.DSCR_N_STEPS == 12
    assert sa.MAP_HALF_WIDTH_DEG == 1.5
    assert sa.MAP_STEP_DEG == 0.5

    assert mcdm.CR_ACCEPTANCE_THRESHOLD == 0.10
    assert mcdm.SAATY_RANDOM_INDEX[3] == 0.58
    assert mcdm.SAATY_RANDOM_INDEX[4] == 0.90


# ---------------------------------------------------------------------------
# 2. Scenario override responsiveness guards (TEST-01)
# ---------------------------------------------------------------------------


def test_capital_structure_optimizer_uses_scenario_analysis_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Custom scenario analysis_ranges.capital_structure_optimizer shifts the evaluated grid."""
    cfg_path = tmp_path / "scen.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "analysis_ranges": {
                    "capital_structure_optimizer": {
                        "lkr_bounds": [0.1, 0.3],
                        "dfi_bounds": [0.2, 0.4],
                        "debt_mix_n_steps": 3,
                        "contingency_bounds": [0.05, 0.15],
                        "contingency_n_steps": 3,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    seen_mix: List[tuple[float, float]] = []
    seen_capex: List[float] = []

    def fake_eval(
        _path: str, *, overrides: Mapping[str, Any] | None = None, **_kw: Any
    ) -> Dict[str, Any]:
        ov = overrides or {}
        if "Financing_Terms.mix.lkr_max" in ov:
            seen_mix.append(
                (
                    float(ov["Financing_Terms.mix.lkr_max"]),
                    float(ov["Financing_Terms.mix.dfi_max"]),
                )
            )
        if "capex.usd_total" in ov:
            seen_capex.append(float(ov["capex.usd_total"]))
        return {"equity_npv": 100.0}

    monkeypatch.setattr(cso, "evaluate_with_overrides", fake_eval)

    mix_res = cso.optimize_debt_mix(str(cfg_path))
    assert len(mix_res.curve) == 9
    assert sorted({round(p.value[0], 6) for p in mix_res.curve}) == [0.1, 0.2, 0.3]
    assert sorted({round(p.value[1], 6) for p in mix_res.curve}) == [0.2, 0.3, 0.4]
    assert len(seen_mix) == 9

    cap_res = cso.optimize_capex_contingency(str(cfg_path), base_capex_usd=1000.0)
    assert [round(p.value[0], 6) for p in cap_res.curve] == [0.05, 0.10, 0.15]
    assert [round(v, 6) for v in seen_capex] == [1050.0, 1100.0, 1150.0]


def test_capital_structure_section_responds_to_scenario_analysis_ranges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario analysis_ranges.capital_structure_section overrides gearing and mix bounds."""
    scenario = {
        "constraints": {"min_dscr_covenant": 1.30},
        "capex": {
            "usd_total": 100_000_000.0,
            "breakdown": {"contingency_usd": 2_000_000.0},
        },
        "Financing_Terms": {
            "debt_ratio": 0.65,
            "mix": {"lkr_max": 0.3, "dfi_max": 0.2},
        },
        "analysis_ranges": {
            "capital_structure_section": {
                "lkr_bounds": [0.1, 0.5],
                "dfi_bounds": [0.1, 0.3],
                "mix_steps": 3,
                "contingency_bounds": [0.02, 0.12],
                "contingency_steps": 3,
                "gearing_bounds": [0.40, 0.70],
                "gearing_steps": 4,
            }
        },
    }
    parsed = cap_sec.settings_from_config({"enabled": True}, scenario=scenario)
    assert parsed.gearing_bounds == (0.40, 0.70)
    assert parsed.gearing_steps == 4
    assert parsed.lkr_bounds == (0.1, 0.5)

    captured: Dict[str, Any] = {}
    import analytics.optimization_v14 as opt_mod

    monkeypatch.setattr(
        cso,
        "optimize_debt_mix",
        lambda path, **kw: (
            captured.setdefault("mix", kw),
            SimpleNamespace(best=None, curve=[], feasible=True, diagnostics=None),
        )[1],
    )
    monkeypatch.setattr(
        cso,
        "optimize_capex_contingency",
        lambda path, **kw: (
            captured.setdefault("contingency", kw),
            SimpleNamespace(best=None, curve=[], feasible=True, diagnostics=None),
        )[1],
    )
    monkeypatch.setattr(
        opt_mod,
        "optimize_parameter",
        lambda path, **kw: (
            captured.setdefault("gearing", kw),
            SimpleNamespace(best=None, curve=[], diagnostics=None),
        )[1],
    )
    monkeypatch.setattr(cap_sec, "_financed_capex", lambda _s: 100_000_000.0)

    block = cap_sec.build_capital_structure_section(
        "dummy.yaml",
        scenario,
        cap_sec.CapitalStructureSettings(enabled=True),
        evaluate=lambda _p, _ov: {
            "equity_npv": 1.0,
            "min_dscr_period": 1.35,
            "min_dscr": 1.35,
            "max_debt_usd": 50_000_000.0,
        },
    )
    assert not isinstance(block, str)
    assert captured["mix"]["lkr_bounds"] == (0.1, 0.5)
    assert captured["mix"]["dfi_bounds"] == (0.1, 0.3)
    assert captured["mix"]["n_steps"] == 3
    assert captured["contingency"]["contingency_bounds"] == (0.02, 0.12)
    assert captured["contingency"]["n_steps"] == 3
    assert captured["gearing"]["lower"] == 0.40
    assert captured["gearing"]["upper"] == 0.70
    assert captured["gearing"]["n_steps"] == 4


def test_fx_sensitivity_responds_to_scenario_analysis_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario analysis_ranges.fx_sensitivity shifts both run() and analyze_fx_sensitivity()."""
    cfg_path = tmp_path / "fx_scen.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "fx": {
                    "start_lkr_per_usd": 300.0,
                    "hedge_ratio": 0.5,
                    "spread_bps": 20.0,
                },
                "analysis_ranges": {
                    "fx_sensitivity": {
                        "fx_rate_shocks": [-0.20, 0.0, 0.20],
                        "hedge_ratio_values": [0.0, 1.0],
                        "spread_shocks_bps": [0.0, 25.0],
                        "confidence_level": 0.90,
                        "fx_variation_pct": 20.0,
                        "fx_steps": 3,
                        "hedge_ratio_steps": [0.2, 0.8],
                        "spread_variation_bps": 50.0,
                        "spread_steps": 3,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    def fake_eval(
        _path: str, overrides: Dict[str, Any], *, return_full_result: bool = False
    ) -> Dict[str, Any]:
        fx = overrides.get("fx", {})
        rate = float(fx.get("start_lkr_per_usd", 300.0))
        hedge = float(fx.get("hedge_ratio", 0.5))
        spread = float(fx.get("spread_bps", 20.0))
        irr = 0.10 + 0.0001 * (rate - 300.0) - 0.01 * hedge - 0.0001 * spread
        if return_full_result:
            return {
                "kpis": {
                    "project_irr": irr,
                    "project_npv": 1e6,
                    "equity_irr": irr + 0.02,
                    "equity_npv": 5e5,
                },
                "debt_result": {"min_dscr": 1.3},
            }
        return {"project_irr": irr}

    monkeypatch.setattr(fx_real, "evaluate_with_overrides", fake_eval)

    analyzer = fx_real.FXSensitivityAnalyzer(cfg_path)
    assert analyzer.config.fx_rate_shocks == [-0.20, 0.0, 0.20]
    assert analyzer.config.hedge_ratio_values == [0.0, 1.0]
    assert analyzer.config.spread_shocks_bps == [0.0, 25.0]
    assert analyzer.config.confidence_level == 0.90

    run_res = analyzer.run()
    assert len(run_res.coefficients) == 3

    sweep = analyzer.analyze_fx_sensitivity()
    assert [round(p.fx_rate, 6) for p in sweep.fx_rate_points] == [240.0, 300.0, 360.0]
    assert [round(p.hedge_ratio, 6) for p in sweep.hedge_ratio_points] == [0.2, 0.8]
    assert [round(p.spread_bps, 6) for p in sweep.spread_points] == [20.0, 45.0, 70.0]


def test_lender_sensitivity_section_responds_to_scenario_analysis_ranges() -> None:
    """Scenario analysis_ranges.lender_sensitivity shifts ke_values, FX args, pareto, and sobol_n."""
    scenario = {
        "project": {"capacity_mw": 100.0, "capacity_factor": 0.35},
        "Financing_Terms": {"tenor_years": 15, "target_dscr": 1.3},
        "wacc": {
            "mode": "build_up",
            "drives_discount_rate": True,
            "cost_of_equity": 0.14,
        },
        "fx": {"enabled": True, "start_lkr_per_usd": 310.0},
        "monte_carlo": {"parameters": {"capacity_factor": {"min": 0.3, "max": 0.4}}},
        "analysis_ranges": {
            "lender_sensitivity": {
                "ke_values": [0.08, 0.14, 0.18],
                "fx_variation_pct": 15.0,
                "fx_steps": 3,
                "hedge_ratio_steps": [0.0, 1.0],
                "spread_variation_bps": 75.0,
                "spread_steps": 4,
                "pareto_grid": [
                    {"key": "Financing_Terms.tenor_years", "offsets": [-2.0, 0.0, 2.0]}
                ],
                "sobol_n": 16,
            }
        },
    }
    parsed = sens_sec.settings_from_config(
        {"enabled": True, "sobol": {"enabled": True}}, scenario=scenario
    )
    assert parsed.ke_values == (0.08, 0.14, 0.18)
    assert parsed.fx_variation_pct == 15.0
    assert parsed.fx_steps == 3
    assert parsed.hedge_ratio_steps == (0.0, 1.0)
    assert parsed.spread_variation_bps == 75.0
    assert parsed.spread_steps == 4
    assert parsed.pareto_grid == (
        sens_sec.ParetoAxis("Financing_Terms.tenor_years", (-2.0, 0.0, 2.0)),
    )
    assert parsed.sobol_n == 16

    seen: Dict[str, Any] = {}

    class _FxStub:
        def analyze_fx_sensitivity(self, **kw: Any) -> Any:
            seen["fx"] = kw
            return SimpleNamespace(
                base_fx_rate=310.0,
                base_hedge_ratio=0.0,
                base_spread_bps=0.0,
                fx_rate_points=[],
                hedge_ratio_points=[],
                spread_points=[],
                base_project_irr=0.08,
            )

    block = sens_sec.build_lender_sensitivity_section(
        "dummy.yaml",
        scenario,
        sens_sec.LenderSensitivitySettings(enabled=True, sobol_enabled=True),
        evaluate=lambda _p, _ov: {
            "equity_npv": 10.0,
            "project_irr": 0.08,
            "min_dscr_period": 1.3,
            "max_debt_usd": 100.0,
        },
        tornado=lambda _s, *, metric: (None, {}),
        ke_band=lambda _p, vals: (
            seen.setdefault("ke", list(vals)),
            [
                {"ke": v, "wacc": 0.09, "project_npv": 1.0, "equity_npv": 10.0}
                for v in vals
            ],
        )[1],
        fx_analyzer=lambda _p: _FxStub(),
        pareto=lambda **kw: (
            seen.setdefault("pareto_grid", kw["grid"]),
            SimpleNamespace(points_pareto=[], points_all=[]),
        )[1],
        sobol=lambda _p, **kw: (
            seen.setdefault("sobol_n", kw["n"]),
            {"metrics": {"equity_npv": {"drivers": {}}}, "n_runs": 16},
        )[1],
    )
    assert not isinstance(block, str)
    assert seen["ke"] == [0.08, 0.14, 0.18]
    assert seen["fx"] == {
        "fx_variation_pct": 15.0,
        "fx_steps": 3,
        "hedge_ratio_steps": [0.0, 1.0],
        "spread_variation_bps": 75.0,
        "spread_steps": 4,
    }
    assert len(seen["pareto_grid"]) == 1
    assert seen["pareto_grid"][0].values == (13.0, 15.0, 17.0)
    assert seen["sobol_n"] == 16


def test_solar_assessment_responds_to_scenario_analysis_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario analysis_ranges.solar_assessment shifts tariff/capex sweeps, brackets, gearing, DSCR."""
    cfg: Dict[str, Any] = {
        "tariff": {"lkr_per_kwh": 40.0},
        "capex": {"usd_total": 100_000_000.0},
        "Financing_Terms": {"target_dscr": 1.30, "debt_ratio": 0.60},
        "analysis_ranges": {
            "solar_assessment": {
                "tariff_factors": [0.9, 1.1],
                "capex_factors": [0.8, 1.2],
                "breakeven_brackets": [[0.8, 3.0]],
                "gearing_range": [0.40, 0.60],
                "gearing_n_steps": 4,
                "dscr_targets": [1.15, 1.35],
                "dscr_n_steps": 5,
            }
        },
    }
    monkeypatch.setattr(
        sa,
        "kpis",
        lambda c: {
            "project_irr": 0.10,
            "equity_irr": 0.12,
            "project_npv": 1_000_000.0,
            "equity_npv": 500_000.0,
            "min_dscr": 1.30,
            "avg_dscr": 1.40,
            "max_debt_usd": 50_000_000.0,
            "discount_rate_used": 0.08,
            "equity_covenant_locked_years": 0,
            "equity_sponsor_cure_usd": 0.0,
            "lockup_threshold": 1.25,
            "equity_irr_caveat": None,
            "equity_irr_ranks_reliably": True,
        },
    )

    t_rows = sa._tariff_sweep(cfg)
    assert [r["factor"] for r in t_rows] == [0.9, 1.1]
    c_rows = sa._capex_sweep(cfg)
    assert [r["factor"] for r in c_rows] == [0.8, 1.2]

    import analytics.core.parameter_solvers as solvers
    import analytics.optimization_v14 as opt_mod

    seen_brackets: List[tuple[float, float]] = []
    monkeypatch.setattr(
        solvers,
        "solve_tariff_breakeven",
        lambda _p, *, bounds, **_kw: (
            seen_brackets.append(bounds),
            SimpleNamespace(status="converged", breakeven_value=42.0, bracket=bounds),
        )[1],
    )
    sa._breakevens("dummy.yaml", cfg, {"discount_rate_used": 0.08})
    assert seen_brackets == [(32.0, 120.0), (32.0, 120.0)]

    seen_opt: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        opt_mod,
        "optimize_parameter",
        lambda _p, **kw: (
            seen_opt.append(kw),
            SimpleNamespace(
                best=SimpleNamespace(value=kw["lower"], objective=500_000.0),
                curve=[
                    SimpleNamespace(
                        value=kw["lower"], objective=500_000.0, feasible=True
                    )
                ],
            ),
        )[1],
    )
    sa._gearing("dummy.yaml", cfg)
    dscr_out = sa._dscr_targets(cfg, tmp_path)
    assert seen_opt[0]["lower"] == 0.40
    assert seen_opt[0]["upper"] == 0.60
    assert seen_opt[0]["n_steps"] == 4
    assert seen_opt[1]["lower"] == 1.15
    assert seen_opt[1]["upper"] == 1.35
    assert seen_opt[1]["n_steps"] == 5
    assert [r["target_dscr"] for r in dscr_out["sweep"]] == [1.15, 1.35]
    caption = sa.dscr_target_caption(dscr_out)
    assert "1.15x-1.35x" in caption


def test_mcdm_suitability_responds_to_cr_threshold_override() -> None:
    """Custom CR acceptance threshold shifts consistency_ok for a mildly inconsistent matrix."""
    r = np.array([[1.0, 2.0], [3.0, 4.0]])
    # Mildly inconsistent 3x3 (CR ~ 0.046): passes 0.10, fails 0.02
    a = np.array(
        [
            [1.0, 2.0, 4.0],
            [1.0 / 2.0, 1.0, 3.0],
            [1.0 / 4.0, 1.0 / 3.0, 1.0],
        ]
    )
    kwargs: Dict[str, Any] = dict(
        criteria={"a": r, "b": r, "c": r},
        directions={"a": mcdm.BENEFIT, "b": mcdm.BENEFIT, "c": mcdm.COST},
        breakpoints={"a": (0.0, 4.0), "b": (0.0, 4.0), "c": (0.0, 4.0)},
        pairwise_matrix=a,
        criterion_order=["a", "b", "c"],
    )
    default_res = mcdm.build_suitability_surface(**kwargs)
    assert default_res["consistency_ok"] is True

    strict_res = mcdm.build_suitability_surface(
        **kwargs,
        scenario={
            "analysis_ranges": {"mcdm_suitability": {"cr_acceptance_threshold": 0.01}}
        },
    )
    assert strict_res["consistency_ok"] is False

    explicit_res = mcdm.build_suitability_surface(**kwargs, cr_threshold=0.01)
    assert explicit_res["consistency_ok"] is False


# ---------------------------------------------------------------------------
# 3. Fail-closed hostile input checks (bool / np.bool_ / NaN / missing / inverted)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mutate, match",
    [
        (
            lambda raw: raw["defaults"].pop("analysis_ranges"),
            "missing defaults.analysis_ranges",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"].pop("mcdm_suitability"),
            "missing required key",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"].update(extra_block={}),
            "unknown key",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"][
                "capital_structure_optimizer"
            ].update(lkr_bounds=[0.8, 0.2]),
            "low <= high",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"][
                "capital_structure_optimizer"
            ].update(debt_mix_n_steps=True),
            "integer >= 2",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"][
                "capital_structure_section"
            ].update(gearing_bounds=[0.2, 1.5]),
            "upper bound must be <= 1.0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["fx_sensitivity"].update(
                confidence_level=1.0
            ),
            "strictly between 0 and 1",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["fx_sensitivity"].update(
                fx_variation_pct=-5.0
            ),
            "fx_variation_pct must be >= 0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["fx_sensitivity"].update(
                spread_variation_bps=-1.0
            ),
            "spread_variation_bps must be >= 0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["fx_sensitivity"].update(
                fx_rate_shocks=[-1.0, 0.0]
            ),
            "must be > -1.0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["lender_sensitivity"].update(
                sobol_n=12
            ),
            "power of 2",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["lender_sensitivity"].update(
                fx_variation_pct=-1.0
            ),
            "fx_variation_pct must be >= 0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["lender_sensitivity"].update(
                spread_variation_bps=-1.0
            ),
            "spread_variation_bps must be >= 0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["lender_sensitivity"].update(
                pareto_grid="bad"
            ),
            "must be a non-empty list",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["lender_sensitivity"].update(
                pareto_grid=[]
            ),
            "must not be empty",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["lender_sensitivity"].update(
                pareto_grid=[123]
            ),
            "must be a mapping",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["lender_sensitivity"].update(
                pareto_grid=[{"key": "", "offsets": [0.0]}]
            ),
            "non-empty string",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["solar_assessment"].update(
                gearing_range=[0.5, 0.5]
            ),
            "low < high",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["solar_assessment"].update(
                breakeven_brackets=[[0.0, 2.0]]
            ),
            "must be > 0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["solar_assessment"].update(
                map_half_width_deg=0.0
            ),
            "map_half_width_deg must be > 0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["solar_assessment"].update(
                map_step_deg=0.0
            ),
            "map_step_deg must be > 0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"][
                "capital_structure_optimizer"
            ].update(lkr_bounds="bad"),
            "2-element",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"][
                "capital_structure_optimizer"
            ].update(lkr_bounds=[0.1]),
            "2 elements",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"][
                "capital_structure_optimizer"
            ].update(lkr_bounds=[-0.1, 0.5]),
            "lower bound must be >= 0.0",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["solar_assessment"].update(
                tariff_factors="bad"
            ),
            "non-empty list of numbers",
        ),
        (
            lambda raw: raw["defaults"]["analysis_ranges"]["mcdm_suitability"].update(
                cr_acceptance_threshold=0.0
            ),
            "must be in",
        ),
    ],
)
def test_defaults_yaml_loader_fails_closed(
    tmp_path: Path, mutate: Any, match: str
) -> None:
    """Missing, unknown, inverted, bool, or out-of-range defaults raise ValueError."""
    bad = _copy_defaults(tmp_path, mutate)
    with pytest.raises(ValueError, match=match):
        ar.load_analysis_ranges_defaults(bad)


@pytest.mark.parametrize(
    "bad_val",
    [True, False, np.bool_(True), float("nan"), float("inf"), float("-inf"), "0.1"],
)
def test_hostile_scalar_types_rejected_fail_closed(bad_val: Any) -> None:
    """Boolean, numpy.bool_, NaN, Inf, and strings are rejected across resolvers."""
    with pytest.raises(ValueError):
        ar.resolve_mcdm_suitability_ranges(
            {
                "analysis_ranges": {
                    "mcdm_suitability": {"cr_acceptance_threshold": bad_val}
                }
            }
        )
    with pytest.raises(ValueError):
        ar.validate_cr_threshold(bad_val)
    with pytest.raises(ValueError):
        ar.resolve_capital_structure_section_ranges(
            {
                "analysis_ranges": {
                    "capital_structure_section": {"gearing_bounds": [0.3, bad_val]}
                }
            }
        )
    with pytest.raises(ValueError):
        ar.resolve_capital_structure_optimizer_ranges(
            {
                "analysis_ranges": {
                    "capital_structure_optimizer": {"debt_mix_n_steps": bad_val}
                }
            }
        )
    with pytest.raises(ValueError):
        cap_sec.settings_from_config({"enabled": True, "gearing_steps": bad_val})
    with pytest.raises(ValueError):
        sens_sec.settings_from_config(
            {"enabled": True, "fx": {"variation_pct": bad_val}}
        )
    with pytest.raises(ValueError):
        fx_real.FXSensitivityConfig(confidence_level=bad_val)


def test_load_scenario_mapping_and_invalid_structures(tmp_path: Path) -> None:
    """Verify load_scenario_mapping and hostile scenario structure errors."""
    assert ar.load_scenario_mapping(tmp_path / "missing.yaml") is None
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    assert ar.load_scenario_mapping(empty) is None

    bad_list = tmp_path / "list.yaml"
    bad_list.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        ar.load_scenario_mapping(bad_list)

    with pytest.raises(ValueError, match="mapping"):
        ar.resolve_solar_assessment_ranges("not-a-mapping")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown key"):
        ar.resolve_solar_assessment_ranges({"analysis_ranges": {"unknown_sec": {}}})
    with pytest.raises(ValueError, match="must be \\[low, high\\]"):
        cap_sec.settings_from_config({"enabled": True, "lkr_bounds": "bad"})
    with pytest.raises(ValueError, match="low <= high"):
        cap_sec.settings_from_config({"enabled": True, "lkr_bounds": [0.8, 0.2]})
    with pytest.raises(ValueError, match="must be >= 0"):
        sens_sec.settings_from_config(
            {"enabled": True, "fx": {"spread_variation_bps": -5}}
        )
    with pytest.raises(ValueError, match="must be a non-empty list"):
        ar.resolve_solar_assessment_ranges(
            {"analysis_ranges": {"solar_assessment": {"breakeven_brackets": "bad"}}}
        )
    with pytest.raises(ValueError, match="must not be empty"):
        ar.resolve_solar_assessment_ranges(
            {"analysis_ranges": {"solar_assessment": {"tariff_factors": []}}}
        )
    with pytest.raises(ValueError, match="must be <= 1.0"):
        ar.resolve_fx_sensitivity_ranges(
            {"analysis_ranges": {"fx_sensitivity": {"hedge_ratio_values": [1.5]}}}
        )
    with pytest.raises(ValueError, match="must be >= 0.0"):
        ar.resolve_fx_sensitivity_ranges(
            {"analysis_ranges": {"fx_sensitivity": {"hedge_ratio_values": [-0.1]}}}
        )
    # Default-resolution paths when no override section is present
    assert ar.resolve_solar_assessment_ranges(None).gearing_n_steps == 10
    assert (
        ar.resolve_solar_assessment_ranges({"analysis_ranges": {}}).gearing_n_steps
        == 10
    )
    assert ar.resolve_mcdm_suitability_ranges(None).cr_acceptance_threshold == 0.10
    assert (
        ar.resolve_mcdm_suitability_ranges(
            {"analysis_ranges": {}}
        ).cr_acceptance_threshold
        == 0.10
    )
    with pytest.raises(ValueError, match="must be in"):
        ar.validate_cr_threshold(0.0)
    with pytest.raises(ValueError, match="must be in"):
        ar.validate_cr_threshold(1.5)
    with pytest.raises(ValueError, match="must be an integer"):
        sens_sec.settings_from_config({"enabled": True, "sobol": {"n": True}})
    with pytest.raises(ValueError, match="must be >= 0"):
        sens_sec.settings_from_config({"enabled": True, "fx": {"variation_pct": -1.0}})
    with pytest.raises(ValueError, match="must be a sequence"):
        sens_sec.settings_from_config({"enabled": True, "ke_values": 123})
    with pytest.raises(ValueError, match="must be an integer >= 2"):
        cap_sec.settings_from_config({"enabled": True, "gearing_steps": 1})
    with pytest.raises(ValueError, match="entries must be finite"):
        cap_sec.settings_from_config({"enabled": True, "lkr_bounds": [0.1, True]})
    with pytest.raises(ValueError, match="must not be empty"):
        ar.resolve_solar_assessment_ranges(
            {"analysis_ranges": {"solar_assessment": {"breakeven_brackets": []}}}
        )
    with pytest.raises(ValueError, match="sequence of numbers"):
        sens_sec.settings_from_config({"enabled": True, "ke_values": "0.15"})


def test_omegaconf_dictconfig_and_listconfig_supported_across_resolvers() -> None:
    """Hydra/OmegaConf DictConfig and ListConfig inputs work across all resolvers & settings."""
    from omegaconf import OmegaConf

    scenario_oc = OmegaConf.create(
        {
            "analysis_ranges": {
                "capital_structure_optimizer": {
                    "lkr_bounds": [0.1, 0.5],
                    "dfi_bounds": [0.1, 0.4],
                    "debt_mix_n_steps": 4,
                    "contingency_bounds": [0.02, 0.15],
                    "contingency_n_steps": 5,
                },
                "capital_structure_section": {
                    "lkr_bounds": [0.1, 0.5],
                    "dfi_bounds": [0.05, 0.35],
                    "mix_steps": 4,
                    "contingency_bounds": [0.01, 0.18],
                    "contingency_steps": 5,
                    "gearing_bounds": [0.35, 0.75],
                    "gearing_steps": 5,
                },
                "fx_sensitivity": {
                    "fx_rate_shocks": [-0.15, 0.0, 0.15],
                    "hedge_ratio_values": [0.0, 1.0],
                    "spread_shocks_bps": [0.0, 50.0],
                    "fx_variation_pct": 15.0,
                    "fx_steps": 3,
                    "hedge_ratio_steps": [0.0, 0.5, 1.0],
                    "spread_variation_bps": 75.0,
                    "spread_steps": 4,
                },
                "lender_sensitivity": {
                    "ke_values": [0.09, 0.15],
                    "fx_variation_pct": 12.0,
                    "fx_steps": 3,
                    "hedge_ratio_steps": [0.25, 0.75],
                    "spread_variation_bps": 60.0,
                    "spread_steps": 3,
                    "pareto_grid": [
                        {
                            "key": "Financing_Terms.tenor_years",
                            "offsets": [-2.0, 0.0, 2.0],
                        }
                    ],
                    "sobol_n": 32,
                },
                "solar_assessment": {
                    "tariff_factors": [0.8, 1.0, 1.2],
                    "capex_factors": [0.9, 1.0, 1.1],
                    "breakeven_brackets": [[0.7, 4.0]],
                    "gearing_range": [0.35, 0.70],
                    "gearing_n_steps": 4,
                    "dscr_targets": [1.15, 1.35],
                    "dscr_n_steps": 4,
                    "map_half_width_deg": 1.0,
                    "map_step_deg": 0.25,
                },
                "mcdm_suitability": {"cr_acceptance_threshold": 0.08},
            }
        }
    )

    cso_r = ar.resolve_capital_structure_optimizer_ranges(scenario_oc)
    assert cso_r.lkr_bounds == (0.1, 0.5)
    assert cso_r.contingency_bounds == (0.02, 0.15)

    sec_r = ar.resolve_capital_structure_section_ranges(scenario_oc)
    assert sec_r.gearing_bounds == (0.35, 0.75)

    fx_r = ar.resolve_fx_sensitivity_ranges(scenario_oc)
    assert fx_r.fx_rate_shocks == (-0.15, 0.0, 0.15)
    assert fx_r.hedge_ratio_steps == (0.0, 0.5, 1.0)

    sens_r = ar.resolve_lender_sensitivity_ranges(scenario_oc)
    assert sens_r.ke_values == (0.09, 0.15)
    assert sens_r.pareto_grid[0].offsets == (-2.0, 0.0, 2.0)

    sol_r = ar.resolve_solar_assessment_ranges(scenario_oc)
    assert sol_r.breakeven_brackets == ((0.7, 4.0),)
    assert sol_r.map_half_width_deg == 1.0
    assert sol_r.map_step_deg == 0.25

    mcdm_r = ar.resolve_mcdm_suitability_ranges(scenario_oc)
    assert mcdm_r.cr_acceptance_threshold == 0.08

    cap_raw = OmegaConf.create(
        {
            "enabled": True,
            "lkr_bounds": [0.1, 0.5],
            "dfi_bounds": [0.0, 0.3],
            "contingency_bounds": [0.0, 0.15],
            "gearing_bounds": [0.35, 0.75],
            "gearing_steps": 5,
        }
    )
    cap_settings = cap_sec.settings_from_config(cap_raw, scenario=scenario_oc)
    assert cap_settings.gearing_bounds == (0.35, 0.75)
    assert cap_settings.lkr_bounds == (0.1, 0.5)

    sens_raw = OmegaConf.create(
        {
            "enabled": True,
            "ke_values": [0.10, 0.16],
            "fx": {"hedge_ratio_steps": [0.0, 1.0]},
            "pareto": {
                "grid": [{"key": "Financing_Terms.tenor_years", "offsets": [-1.0, 1.0]}]
            },
        }
    )
    sens_settings = sens_sec.settings_from_config(sens_raw, scenario=scenario_oc)
    assert sens_settings.ke_values == (0.10, 0.16)
    assert sens_settings.hedge_ratio_steps == (0.0, 1.0)
    assert sens_settings.pareto_grid[0].offsets == (-1.0, 1.0)

    # Hostile str/bytes remain rejected even when OmegaConf is supported
    with pytest.raises(ValueError, match="2-element"):
        ar.resolve_capital_structure_section_ranges(
            {
                "analysis_ranges": {
                    "capital_structure_section": {"gearing_bounds": "0.3"}
                }
            }
        )
    with pytest.raises(ValueError, match="non-empty list"):
        ar.resolve_solar_assessment_ranges(
            {"analysis_ranges": {"solar_assessment": {"tariff_factors": b"12"}}}
        )


def test_make_location_map_respects_scenario_analysis_ranges(tmp_path: Path) -> None:
    """make_location_map resolves map_half_width_deg and map_step_deg from scenario."""
    pytest.importorskip("rasterio")
    calls: List[tuple[float, float]] = []

    def fake_fetch(lat: float, lon: float) -> float:
        calls.append((lat, lon))
        return 1900.0

    scenario = {
        "analysis_ranges": {
            "solar_assessment": {
                "map_half_width_deg": 0.5,
                "map_step_deg": 0.25,
            }
        }
    }
    out = sa.make_location_map(8.0, 80.0, tmp_path, fetch=fake_fetch, scenario=scenario)
    assert out.exists()
    lats = sorted({round(c[0], 6) for c in calls})
    lons = sorted({round(c[1], 6) for c in calls})
    assert lats == [7.5, 7.75, 8.0, 8.25, 8.5]
    assert lons == [79.5, 79.75, 80.0, 80.25, 80.5]
