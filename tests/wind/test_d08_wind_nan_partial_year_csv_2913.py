"""Independent TEST-01 verification suite for D-08 (#2913).

Covers:
1. Closed-form piecewise-linear AEP and Rayleigh (k=2) Weibull analytical oracles +
   responsiveness guards across EnergyCalculator, oem_parser, and weibull_fit.
2. IEEE-754 NaN / +/-inf / negative / bool / numpy.bool_ / non-numeric string refusals
   across wind_resource.energy_calculator, analytics.power_curves.oem_parser,
   wind_resource.wind_pipeline, wind_resource.power_curve_sourcing, and
   wind_resource.weibull_fit (LESSON-01).
3. Sub-annual partial-year refusal (< 8760 h) by default and explicit
   allow_partial_year=True screening opt-in (with strict bool enforcement).
4. Strict cached wind CSV and NREL turbine-models / tabular CSV schema validation.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pandas as pd
import pytest

from analytics.power_curves.oem_parser import (
    compute_aep_from_curve,
    interpolate_power_curve,
)
from tests.wind._terms import TERMS
from wind_resource.energy_calculator import EnergyCalculator
from wind_resource.power_curve_sourcing import (
    PowerCurve,
    fetch_turbine_models_curve,
    from_tabular_file,
    manual_power_curve,
    validate_power_curve,
)
from wind_resource.weibull_fit import (
    energy_moment_gof_pct,
    fit_weibull_on_series,
    weibull_drift,
    weibull_std,
)
from wind_resource.wind_pipeline import WindPipeline

SYNTHETIC_LINEAR_CURVE_DICT: dict[str, list[float]] = {
    "ws": [0.0, 4.0, 12.0, 25.0, 25.5],
    "power": [0.0, 0.0, 1000.0, 1000.0, 0.0],
}


def _synthetic_linear_curve_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "wind_speed_ms": SYNTHETIC_LINEAR_CURVE_DICT["ws"],
            "power_kw": SYNTHETIC_LINEAR_CURVE_DICT["power"],
        }
    )


# ── 1. Independent TEST-01 Closed-Form AEP & Weibull Oracles + Responsiveness ──


def test_closed_form_bimodal_aep_oracle_and_responsiveness() -> None:
    """Closed-form oracle: 4380h @ 8 m/s (500 kW) + 4380h @ 12 m/s (1000 kW) -> 750 kW mean."""
    half = 4380
    ws_base = np.concatenate([np.full(half, 8.0), np.full(half, 12.0)])
    df_base = pd.DataFrame(
        {"ws_150m": ws_base},
        index=pd.date_range("2023-01-01", periods=8760, freq="h"),
    )

    calc = EnergyCalculator(
        df=df_base,
        ws_column="ws_150m",
        power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
        num_turbines=4,
        project_terms=TERMS,
    )
    gross = calc.calculate_gross_aep()
    # Closed-form: mean = 0.5 * 500 + 0.5 * 1000 = 750 kW; 1-turbine = 6570 MWh; 4-turbine = 26280 MWh.
    assert gross["average_power_kw"] == pytest.approx(750.0, rel=0.0, abs=1e-12)
    assert gross["capacity_factor_gross"] == pytest.approx(75.0, rel=0.0, abs=1e-12)
    assert gross["single_turbine_aep_mwh"] == pytest.approx(6570.0, rel=0.0, abs=1e-9)
    assert gross["windfarm_aep_mwh"] == pytest.approx(26280.0, rel=0.0, abs=1e-9)

    # Cross-check oem_parser.compute_aep_from_curve at the two exact curve knots (4 m/s=0, 12 m/s=1000 kW)
    ws_knots = np.concatenate([np.full(half, 4.0), np.full(half, 12.0)])
    aep_gwh, cf, _ = compute_aep_from_curve(
        ws_knots,
        _synthetic_linear_curve_df(),
        n_turbines=4,
        capacity_mw=1.0,
        apply_losses=False,
    )
    # 0.5 * 0 + 0.5 * 1000 = 500 kW -> 500 * 8760 * 4 / 1e6 = 17.52 GWh, CF = 0.50.
    assert aep_gwh == pytest.approx(17.52, rel=0.0, abs=1e-12)
    assert cf == pytest.approx(0.50, rel=0.0, abs=1e-12)

    # Responsiveness guard: increasing first half from 8 m/s (500 kW) to 10 m/s (750 kW)
    # raises mean power from 750 kW to 875 kW (+16.6667%).
    ws_higher = np.concatenate([np.full(half, 10.0), np.full(half, 12.0)])
    calc_higher = EnergyCalculator(
        df=pd.DataFrame({"ws_150m": ws_higher}),
        ws_column="ws_150m",
        power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
        num_turbines=4,
    )
    assert calc_higher.calculate_gross_aep()["average_power_kw"] == pytest.approx(
        875.0, rel=0.0, abs=1e-12
    )


def test_rayleigh_weibull_closed_form_std_and_mle_responsiveness() -> None:
    """Closed-form Rayleigh (k=2) std = A * sqrt(1 - pi/4) and monotone scale responsiveness."""
    for scale_a in (7.0, 9.5):
        expected_std = scale_a * math.sqrt(1.0 - math.pi / 4.0)
        assert weibull_std(scale_a, 2.0) == pytest.approx(
            expected_std, rel=0.0, abs=1e-12
        )

    rng = np.random.default_rng(2913)
    unit_draws = rng.weibull(2.0, 12000)
    fit_8 = fit_weibull_on_series(pd.DataFrame({"ws": unit_draws * 8.0}), "ws")
    fit_10 = fit_weibull_on_series(pd.DataFrame({"ws": unit_draws * 10.0}), "ws")
    assert fit_10.weibull_a == pytest.approx(fit_8.weibull_a * 1.25, rel=1e-6)
    assert fit_10.weibull_k == pytest.approx(fit_8.weibull_k, rel=1e-6)


# ── 2. IEEE-754 NaN / +/-inf / Negative / Bool / String Refusals (LESSON-01) ──


@pytest.mark.parametrize(
    "bad_value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        -0.1,
        True,
        False,
        np.bool_(True),
        np.bool_(False),
        "8.5",
        "corrupt",
        None,
    ],
)
def test_energy_calculator_oem_parser_and_weibull_reject_corrupt_wind_speeds(
    bad_value: Any,
) -> None:
    """NaN, +/-inf, negative, boolean, and string speeds fail closed across all 3 engines."""
    if (
        isinstance(bad_value, (bool, np.bool_))
        or isinstance(bad_value, str)
        or bad_value is None
    ):
        series_list: list[Any] = [8.0] * 8759 + [bad_value]
        df_bad = pd.DataFrame({"ws_150m": pd.Series(series_list, dtype=object)})
        arr_bad: Any = np.array(series_list, dtype=object)
    else:
        arr_f = np.full(8760, 8.0, dtype="float64")
        arr_f[42] = float(bad_value)
        df_bad = pd.DataFrame({"ws_150m": arr_f})
        arr_bad = arr_f

    with pytest.raises(ValueError):
        EnergyCalculator(
            df=df_bad,
            ws_column="ws_150m",
            power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
            num_turbines=2,
        )

    curve_df = _synthetic_linear_curve_df()
    with pytest.raises(ValueError):
        interpolate_power_curve(curve_df, arr_bad)
    with pytest.raises(ValueError):
        compute_aep_from_curve(
            arr_bad, curve_df, n_turbines=2, capacity_mw=1.0, apply_losses=False
        )
    with pytest.raises(ValueError):
        fit_weibull_on_series(df_bad, "ws_150m")


def test_post_init_mutation_and_parameter_guards_in_calculator_and_oem_parser() -> None:
    """Mutating calc.df after __init__ or passing boolean/invalid parameters fails closed."""
    df_ok = pd.DataFrame({"ws_150m": np.full(8760, 8.0)})
    calc = EnergyCalculator(
        df=df_ok,
        ws_column="ws_150m",
        power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
        num_turbines=2,
    )
    # Post-init NaN injection into calc.df still fails closed at calculate_gross_aep & monthly!
    calc.df.loc[10, "ws_150m"] = np.nan
    with pytest.raises(ValueError, match="non-finite"):
        calc.calculate_gross_aep()
    with pytest.raises(ValueError, match="non-finite"):
        calc.calculate_monthly_energy()

    # Duplicate DatetimeIndex rejected at calculate_gross_aep
    dup_idx = pd.DatetimeIndex(["2023-01-01T00:00:00"] * 8760)
    calc_dup = EnergyCalculator(
        df=pd.DataFrame({"ws_150m": np.full(8760, 8.0)}, index=dup_idx),
        ws_column="ws_150m",
        power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
        num_turbines=2,
    )
    with pytest.raises(ValueError, match="duplicate"):
        calc_dup.calculate_gross_aep()

    # Strict bool and positive num_turbines / manual curve guards
    for bad_turb in (0, -2, True, np.bool_(True)):
        with pytest.raises(ValueError):
            EnergyCalculator(
                df=pd.DataFrame({"ws_150m": np.full(8760, 8.0)}),
                power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
                num_turbines=bad_turb,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="strict bool"):
        EnergyCalculator(
            df=pd.DataFrame({"ws_150m": np.full(8760, 8.0)}),
            power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
            num_turbines=2,
            allow_partial_year=1,  # type: ignore[arg-type]
        )
    for bad_manual in (
        {"ws": [0.0], "power": [0.0]},
        {"ws": [0.0, True], "power": [0.0, 100.0]},
        {"ws": [0.0, float("nan")], "power": [0.0, 100.0]},
        {"ws": [-1.0, 10.0], "power": [0.0, 100.0]},
        {"ws": [5.0, 5.0], "power": [0.0, 100.0]},
        {"ws": [0.0, 10.0], "power": [0.0, 0.0]},
    ):
        with pytest.raises(ValueError):
            EnergyCalculator(
                df=pd.DataFrame({"ws_150m": np.full(8760, 8.0)}),
                power_curve=bad_manual,
                num_turbines=2,
            )

    # oem_parser parameter guards
    curve_df = _synthetic_linear_curve_df()
    good_8760 = np.full(8760, 8.0)
    with pytest.raises(ValueError, match="strict bool"):
        compute_aep_from_curve(
            good_8760, curve_df, 2, 1.0, apply_losses=False, allow_partial_year=1  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="n_turbines"):
        compute_aep_from_curve(good_8760, curve_df, True, 1.0, apply_losses=False)
    with pytest.raises(ValueError, match="capacity_mw"):
        compute_aep_from_curve(good_8760, curve_df, 2, -1.0, apply_losses=False)
    with pytest.raises(ValueError, match="wake_loss_pct"):
        compute_aep_from_curve(
            good_8760,
            curve_df,
            2,
            1.0,
            apply_losses=True,
            wake_loss_pct=120.0,
            availability_pct=97.0,
            electrical_loss_pct=2.0,
        )
    with pytest.raises(ValueError, match="boolean"):
        interpolate_power_curve(curve_df, np.array([True, False], dtype=bool))


# ── 3. Sub-Annual Partial-Year Refusal & Explicit allow_partial_year=True Opt-In ──


def test_partial_year_series_refused_by_default_and_allowed_only_on_explicit_opt_in() -> (
    None
):
    """100-hour partial series raises ValueError unless allow_partial_year=True is explicit."""
    ws_100 = np.full(100, 12.0)  # rated 1000 kW plateau
    df_100 = pd.DataFrame(
        {"ws_150m": ws_100},
        index=pd.date_range("2023-01-01", periods=100, freq="h"),
    )

    calc_strict = EnergyCalculator(
        df=df_100,
        ws_column="ws_150m",
        power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
        num_turbines=3,
        project_terms=TERMS,
    )
    with pytest.raises(ValueError, match="Refusing sub-annual wind series"):
        calc_strict.calculate_gross_aep()
    with pytest.raises(ValueError, match="Refusing sub-annual wind series"):
        calc_strict.calculate_net_aep()
    with pytest.raises(ValueError, match="Refusing sub-annual wind series"):
        calc_strict.calculate_monthly_energy()

    calc_opt_in = EnergyCalculator(
        df=df_100,
        ws_column="ws_150m",
        power_curve=SYNTHETIC_LINEAR_CURVE_DICT,
        num_turbines=3,
        project_terms=TERMS,
        allow_partial_year=True,
    )
    gross_opt = calc_opt_in.calculate_gross_aep()
    assert gross_opt["windfarm_aep_mwh"] == pytest.approx(1000.0 * 8760 * 3 / 1000.0)

    curve_df = _synthetic_linear_curve_df()
    with pytest.raises(ValueError, match="Expected 8760-hour timeseries"):
        compute_aep_from_curve(ws_100, curve_df, 3, 1.0, apply_losses=False)

    aep_opt, cf_opt, _ = compute_aep_from_curve(
        ws_100,
        curve_df,
        3,
        1.0,
        apply_losses=False,
        allow_partial_year=True,
    )
    assert aep_opt == pytest.approx(1.0 * 8.760 * 3)
    assert cf_opt == pytest.approx(1.0)


# ── 4. WindPipeline Cached CSV Schema & Injected Series Hardening ──


@pytest.mark.parametrize(
    ("csv_body", "err_match"),
    [
        ("", "empty"),
        ("timestamp,\n2023-01-01T00:00:00,5.0\n", "blank column header"),
        (
            "timestamp,ws_100m,ws_100m,alpha\n2023-01-01T00:00:00,6.0,6.0,0.14\n",
            "duplicate column headers",
        ),
        ("timestamp,ws_100m,alpha\n", "no data rows"),
        ("ws_100m,alpha\n6.0,0.14\n", "missing required 'timestamp'"),
        ("timestamp,ws_10m\n2023-01-01T00:00:00,5.0\n", "missing required columns"),
        (
            "timestamp,ws_100m,alpha\nnot-a-date,6.0,0.14\n",
            "unparseable timestamp",
        ),
        (
            "timestamp,ws_100m,alpha\n2023-01-01T00:00:00,6.0,0.14\n2023-01-01T00:00:00,7.0,0.14\n",
            "duplicate timestamp",
        ),
        (
            "timestamp,ws_100m,alpha\n2023-01-01T00:00:00,corrupt,0.14\n",
            "non-numeric cell",
        ),
        (
            "timestamp,ws_100m,alpha\n2023-01-01T00:00:00,NaN,0.14\n",
            "invalid/non-finite token",
        ),
        (
            "timestamp,ws_100m,alpha\n2023-01-01T00:00:00,inf,0.14\n",
            "invalid/non-finite token",
        ),
        (
            "timestamp,ws_100m,alpha\n2023-01-01T00:00:00,True,0.14\n",
            "invalid/non-finite token",
        ),
        (
            "timestamp,ws_100m,alpha\n2023-01-01T00:00:00,,0.14\n",
            "invalid/non-finite token",
        ),
        (
            "timestamp,ws_100m,alpha\n2023-01-01T00:00:00,-1.5,0.14\n",
            "cannot be negative",
        ),
        (
            "timestamp,ws_100m,wd_100m,alpha\n2023-01-01T00:00:00,6.0,400.0,0.14\n",
            "outside \\[0, 360\\]",
        ),
    ],
)
def test_wind_pipeline_rejects_corrupt_cached_csvs(
    tmp_path: Path, csv_body: str, err_match: str
) -> None:
    """WindPipeline._read_and_validate_cached_wind_csv fails closed on schema/cell corruption."""
    pipe = WindPipeline(
        location={"name": "CsvSite", "lat": 8.27, "lon": 79.75},
        hub_height=120.0,
        turbine_model="iea_reference_10mw",
        num_turbines=2,
        project_terms=TERMS,
        cache_dir=str(tmp_path / "cache"),
        output_dir=str(tmp_path / "out"),
    )
    bad_csv = tmp_path / "bad_wind.csv"
    bad_csv.write_text(csv_body, encoding="utf-8")
    with mock.patch.object(pipe.fetcher, "download_wind_data", return_value=bad_csv):
        with pytest.raises(ValueError, match=err_match):
            pipe.run_complete_assessment(
                start_date="2023-01-01",
                end_date="2023-12-31",
            )


def test_wind_pipeline_enforces_annual_coverage_and_validates_injected_series(
    tmp_path: Path,
) -> None:
    """WindPipeline enforces full-year coverage by default and rejects NaN injected series."""
    pipe = WindPipeline(
        location={"name": "PipeGuard", "lat": 8.27, "lon": 79.75},
        hub_height=120.0,
        turbine_model="iea_reference_10mw",
        num_turbines=2,
        project_terms=TERMS,
        cache_dir=str(tmp_path / "cache"),
        output_dir=str(tmp_path / "out"),
    )
    short_series = pd.DataFrame(
        {"ws_120m": np.linspace(7.0, 9.0, 100)},
        index=pd.date_range("2023-01-01", periods=100, freq="h", name="timestamp"),
    )
    with pytest.raises(ValueError, match="Refusing sub-annual wind series"):
        pipe.run_complete_assessment(hub_height_series=short_series)

    # Explicit opt-in succeeds on partial-year screening series
    res_opt = pipe.run_complete_assessment(
        hub_height_series=short_series, allow_partial_year=True
    )
    assert res_opt["energy_production"]["gross_aep"]["windfarm_aep_mwh"] > 0.0

    # Injected series with NaN or duplicate timestamps fails closed
    nan_series = short_series.copy()
    nan_series.iloc[5, 0] = np.nan
    with pytest.raises(ValueError, match="non-finite"):
        pipe.run_complete_assessment(
            hub_height_series=nan_series, allow_partial_year=True
        )


# ── 5. power_curve_sourcing & weibull_fit Fail-Closed Tabular / Parameter Tests ──


@pytest.mark.parametrize(
    ("csv_text", "err_match"),
    [
        (
            "Wind Speed [m/s],Power [kW]\n3.0,0\ncorrupt,5000\n12.0,10000\n",
            "non-numeric cell",
        ),
        (
            "Wind Speed [m/s],Power [kW]\n3.0,0\n8.0,NaN\n12.0,10000\n",
            "invalid numeric cell",
        ),
        (
            "Wind Speed [m/s],Power [kW]\n3.0,0\n8.0,inf\n12.0,10000\n",
            "invalid numeric cell",
        ),
        (
            "Wind Speed [m/s],Power [kW]\n3.0,0\n8.0,\n12.0,10000\n",
            "invalid numeric cell",
        ),
        (
            "Wind Speed [m/s],Power [kW]\nTrue,0\n12.0,10000\n",
            "invalid numeric cell",
        ),
        (
            "Wind Speed [m/s],Power [kW]\n-1.0,0\n12.0,10000\n",
            "wind speeds must be non-negative",
        ),
        (
            "Wind Speed [m/s],Power [kW]\n3.0,0\n8.0,-50\n12.0,10000\n",
            "power must be non-negative",
        ),
        (
            "Wind Speed [m/s],Power [kW],Ct [-]\n3.0,0,0.8\n8.0,5000,bad_ct\n12.0,10000,0.4\n",
            "non-numeric cell",
        ),
        (
            "Wind Speed [m/s],Power [kW]\n\n",
            "no curve data rows",
        ),
    ],
)
def test_fetch_turbine_models_curve_fails_closed_on_corrupt_cells(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    csv_text: str,
    err_match: str,
) -> None:
    """fetch_turbine_models_curve never coerces/drops corrupt ws, power, or Ct rows."""
    data_dir = tmp_path / "tm_data"
    data_dir.mkdir()
    (data_dir / "Ref_10MW.csv").write_text(csv_text, encoding="utf-8")
    monkeypatch.setattr(
        "wind_resource.power_curve_sourcing._turbine_models_data_dir",
        lambda: data_dir,
    )
    with pytest.raises(ValueError, match=err_match):
        fetch_turbine_models_curve("Ref_10MW")


def test_power_curve_sourcing_and_weibull_helper_hostile_guards(tmp_path: Path) -> None:
    """manual_power_curve, from_tabular_file, validate_power_curve, and weibull helpers reject booleans/NaN/inf."""
    with pytest.raises(ValueError):
        manual_power_curve("k", "M", "m", 1000, [0.0, True, 12.0], [0.0, 500.0, 1000.0])
    with pytest.raises(ValueError):
        manual_power_curve("k", "M", "m", 1000, [0.0, -2.0, 12.0], [0.0, 500.0, 1000.0])
    with pytest.raises(ValueError):
        manual_power_curve(
            "k", "M", "m", float("nan"), [0.0, 5.0, 12.0], [0.0, 500.0, 1000.0]
        )

    pc_bool = PowerCurve(
        key="k",
        manufacturer="M",
        model="m",
        rated_capacity_kw=1000.0,
        wind_speeds_ms=[0.0, 5.0, 12.0],
        power_kw=[0.0, True, 1000.0],
        cut_in_ms=3.0,
        cut_out_ms=25.0,
    )
    assert any(
        "power_kw must contain only finite" in msg
        for msg in validate_power_curve(pc_bool)
    )

    bad_tab = tmp_path / "bool_tab.csv"
    bad_tab.write_text(
        "wind speed (m/s),power (kW)\n3.0,0\nTrue,5000\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="invalid numeric cell"):
        from_tabular_file(bad_tab, key="k", manufacturer="M", model="m")

    # weibull_std, energy_moment_gof_pct, and weibull_drift reject bool/NaN/non-positive inputs
    for bad_param in (0.0, -1.0, float("nan"), float("inf"), True, np.bool_(True)):
        with pytest.raises(ValueError):
            weibull_std(bad_param, 2.0)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            weibull_std(8.0, bad_param)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            energy_moment_gof_pct(np.array([5.0, 7.0]), bad_param, 2.0)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            weibull_drift(bad_param, 2.0, 8.0, 2.0, 5.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        weibull_drift(8.0, 2.0, 8.0, 2.0, -0.5)
    with pytest.raises(ValueError):
        weibull_drift(8.0, 2.0, 8.0, 2.0, True)
    with pytest.raises(ValueError):
        energy_moment_gof_pct(np.array([True, False], dtype=bool), 8.0, 2.0)
    with pytest.raises(ValueError):
        fit_weibull_on_series(
            pd.DataFrame({"ws": pd.Series([], dtype="float64")}), "ws"
        )
    with pytest.raises(ValueError):
        fit_weibull_on_series(pd.DataFrame({"ws": [True, False]}), "ws")


def test_remaining_defensive_branches_d08(tmp_path: Path) -> None:
    """Exercise remaining defensive guards across oem_parser, weibull_fit, and wind_pipeline."""
    curve_df = _synthetic_linear_curve_df()
    # Cubic interpolation + bad curve / string / 2D / apply_losses non-bool guards in oem_parser
    cubic_out = interpolate_power_curve(
        curve_df, np.array([0.0, 8.0, 12.0, 30.0]), method="cubic"
    )
    assert cubic_out[0] == pytest.approx(0.0) and cubic_out[-1] == pytest.approx(0.0)
    with pytest.raises(ValueError, match="Unknown interpolation"):
        interpolate_power_curve(curve_df, np.array([8.0]), method="bad")
    with pytest.raises(ValueError, match="DataFrame"):
        interpolate_power_curve(pd.DataFrame({"x": [1.0]}), np.array([8.0]))
    with pytest.raises(ValueError, match="insufficient"):
        interpolate_power_curve(
            pd.DataFrame({"wind_speed_ms": [1.0], "power_kw": [0.0]}), np.array([8.0])
        )
    with pytest.raises(ValueError, match="1-D numeric"):
        interpolate_power_curve(curve_df, "not-an-array")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="non-empty 1-D"):
        interpolate_power_curve(curve_df, np.array([]))
    with pytest.raises(ValueError, match="strict bool"):
        compute_aep_from_curve(
            np.full(8760, 8.0), curve_df, 2, 1.0, apply_losses=1  # type: ignore[arg-type]
        )

    # Valid object-dtype numeric series in weibull_fit & missing column guard
    obj_fit = fit_weibull_on_series(
        pd.DataFrame({"ws": pd.Series([6.0, 7.5, 9.0, 10.5], dtype=object)}), "ws"
    )
    assert obj_fit.n_samples == 4
    with pytest.raises(ValueError, match="no column"):
        fit_weibull_on_series(pd.DataFrame({"other": [5.0, 6.0]}), "ws")
    assert math.isnan(energy_moment_gof_pct(np.array([0.0, 0.0]), 8.0, 2.0))

    # WindPipeline defensive guards (allow_partial_year non-bool, empty/bad injected series, missing CSV)
    pipe = WindPipeline(
        location={"name": "DefSite", "lat": 8.27, "lon": 79.75},
        hub_height=120.0,
        turbine_model="iea_reference_10mw",
        num_turbines=2,
        project_terms=TERMS,
        cache_dir=str(tmp_path / "cache"),
        output_dir=str(tmp_path / "out"),
    )
    with pytest.raises(ValueError, match="strict bool"):
        pipe.run_complete_assessment(allow_partial_year=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="non-empty DataFrame"):
        pipe.run_complete_assessment(hub_height_series=pd.DataFrame())
    with pytest.raises(ValueError, match="boolean"):
        pipe.run_complete_assessment(
            hub_height_series=pd.DataFrame(
                {"timestamp": [True, False], "ws_120m": [7.0, 8.0]}
            ),
            allow_partial_year=True,
        )
    with pytest.raises(ValueError, match="NaT or duplicate"):
        pipe.run_complete_assessment(
            hub_height_series=pd.DataFrame(
                {
                    "timestamp": ["2023-01-01T00:00:00", "2023-01-01T00:00:00"],
                    "ws_120m": [7.0, 8.0],
                }
            ),
            allow_partial_year=True,
        )
    with pytest.raises(FileNotFoundError):
        pipe._read_and_validate_cached_wind_csv(tmp_path / "missing.csv")
