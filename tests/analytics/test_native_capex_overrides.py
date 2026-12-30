"""Native input overrides, financial parity, provenance and report reload."""

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides, evaluated_scenario_config
from analytics.pipeline_v14_enhanced import PipelineValidationError
from analytics.run_manifest import build_run_manifest, config_sha256
from analytics.storage_headline import strip_headline_option
from finance.native_cost_inputs import normalize_native_capex


def cases() -> tuple[dict[str, Any], dict[str, Any]]:
    """Author equivalent flat USD and LKR cases from existing public inputs."""
    path = (
        Path(__file__).resolve().parents[2]
        / "scenarios/blue_whale_wind_lot5b_2026.yaml"
    )
    # The flat wind case: the headline battery (#1823) is a separate test's subject.
    usd = strip_headline_option(yaml.safe_load(path.read_text()))
    amount = usd["capex"]["usd_total"]
    rate = usd["fx"]["start_lkr_per_usd"]
    native = copy.deepcopy(usd)
    native["capex"].pop("usd_total")
    native["capex"].pop("capex_per_kw_usd")
    native["capex"].pop("breakdown", None)
    # The scalar is a derived, unused annotation, excluded by the flat contract.
    usd["capex"].pop("capex_per_kw_usd")
    close_year = int(usd["project"]["cod_year"]) - int(
        usd["Financing_Terms"]["construction_periods"]
    )
    close_date = f"{close_year}-01-01"
    native["capex"]["input"] = {
        "currency": "LKR",
        "amount": amount * rate,
        "price_date": "2026-01-01",
        "financial_close_date": close_date,
        "conversion": {
            "rate_lkr_per_usd": rate,
            "date": close_date,
            "source": "synthetic test",
            "basis": "financial_close",
        },
    }
    return usd, native


def test_usd_lkr_parity_reload_manifest_and_override() -> None:
    """Preserve financial parity, single escalation and live override provenance."""
    usd, native = cases()
    baseline = evaluate_with_overrides(raw_config=usd, return_full_result=True)
    actual = evaluate_with_overrides(raw_config=native, return_full_result=True)
    assert actual["annual_rows"] == baseline["annual_rows"]
    assert actual["debt_result"] == baseline["debt_result"]
    assert actual["kpis"] == baseline["kpis"]
    resolved = evaluated_scenario_config(native)
    assert evaluated_scenario_config(resolved) == resolved
    assert actual["run_manifest"]["config_sha256"] == config_sha256(resolved)
    assert (
        actual["run_manifest"]["native_capex"]
        == resolved["capex"]["native_input_applied"]
    )
    assert actual["run_manifest"]["native_capex"]["input"] == native["capex"]["input"]
    changed = evaluate_with_overrides(
        raw_config=native,
        overrides={"capex.input.amount": native["capex"]["input"]["amount"] * 2},
        return_full_result=True,
    )
    assert changed["debt_result"]["funding"]["sources_and_uses"]["uses"][
        "capex_usd"
    ] == pytest.approx(
        2 * actual["debt_result"]["funding"]["sources_and_uses"]["uses"]["capex_usd"]
    )
    assert (
        changed["run_manifest"]["native_capex"]["input"]["amount"]
        == 2 * native["capex"]["input"]["amount"]
    )
    assert changed["kpis"]["project_npv"] < actual["kpis"]["project_npv"]
    with pytest.raises(Exception, match="conflict|stale"):
        evaluate_with_overrides(raw_config=native, overrides={"capex.usd_total": 1})
    with pytest.raises(ValueError, match="stale"):
        altered = normalize_native_capex(native)
        altered["capex"]["usd_total"] = 1
        normalize_native_capex(altered)


def test_mc_perturbs_native_amount_and_records_each_trial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Native Monte Carlo samples the source amount rather than a stale USD alias."""
    import analytics.evaluation_v14 as evaluation_v14
    from analytics.cost.mc_capex import run_capex_mc

    _, native = cases()
    before = copy.deepcopy(native)
    manifests: list[dict[str, Any]] = []
    real_eval = evaluation_v14.evaluate_with_overrides

    def capture(*args: Any, **kwargs: Any) -> Any:
        result = real_eval(*args, **kwargs)
        manifests.append(result["run_manifest"]["native_capex"])
        return result

    monkeypatch.setattr(evaluation_v14, "evaluate_with_overrides", capture)
    result = run_capex_mc(native, n_samples=3, sigma_pct=15, seed=12)
    assert len(manifests) == 3
    assert len({x["input"]["amount"] for x in manifests}) == 3
    assert result.capex_usd["p10"] < result.capex_usd["p90"]
    for entry in manifests:
        assert (
            entry["usd_at_price_date"]
            == entry["input"]["amount"]
            / entry["input"]["conversion"]["rate_lkr_per_usd"]
        )
    assert native == before
    with pytest.raises(ValueError, match="authored"):
        run_capex_mc(normalize_native_capex(native), n_samples=1, sigma_pct=15)


def test_fx_perturbation_matches_equivalent_usd_ledger() -> None:
    """A changed close FX reconciles to the corresponding independent USD case."""
    usd, native = cases()
    rate = native["fx"]["start_lkr_per_usd"] * 1.2
    native["fx"]["start_lkr_per_usd"] = rate
    native["capex"]["input"]["conversion"].update(
        rate_lkr_per_usd=rate, source="synthetic changed close rate"
    )
    usd["fx"]["start_lkr_per_usd"] = rate
    usd["capex"]["usd_total"] = native["capex"]["input"]["amount"] / rate
    left = evaluate_with_overrides(raw_config=native, return_full_result=True)
    right = evaluate_with_overrides(raw_config=usd, return_full_result=True)
    assert left["annual_rows"] == right["annual_rows"]
    assert left["debt_result"] == right["debt_result"]
    assert left["kpis"] == right["kpis"]


def test_manifest_freezes_native_provenance_and_declares_its_schema() -> None:
    """Later input mutation must not detach provenance from its original hash."""
    usd, native = cases()
    resolved = normalize_native_capex(native)
    manifest = build_run_manifest(resolved)
    before = manifest.as_dict()
    resolved["capex"]["native_input_applied"]["input"]["amount"] = 1.0
    assert manifest.as_dict() == before
    assert before["manifest_schema_version"] == "1.1"
    legacy = build_run_manifest(usd).as_dict()
    assert legacy["manifest_schema_version"] == "1.0"
    assert "native_capex" not in legacy


def test_resolved_native_config_refuses_changed_construction_phasing() -> None:
    """Saved price escalation cannot conceal a changed construction draw basis."""
    _, native = cases()
    native["project"]["cod_year"] = 2029
    native["capex"]["input"]["financial_close_date"] = "2027-01-01"
    native["capex"]["input"]["conversion"]["date"] = "2027-01-01"
    native["timeline"]["construction_years"] = 2
    native["Financing_Terms"].update(
        construction_periods=2, construction_schedule=[1, 0]
    )
    resolved = evaluated_scenario_config(native)
    assert evaluated_scenario_config(resolved) == resolved
    override = {"Financing_Terms.construction_schedule": [0, 1]}
    fresh = evaluate_with_overrides(
        raw_config=native, overrides=override, return_full_result=True
    )
    assert fresh["debt_result"]["funding"]["sources_and_uses"]["uses"][
        "capex_usd"
    ] == pytest.approx(
        native["capex"]["input"]["amount"] / native["fx"]["start_lkr_per_usd"] * 1.05**2
    )
    stale = copy.deepcopy(resolved)
    stale["Financing_Terms"]["construction_schedule"] = [0, 1]
    with pytest.raises(ValueError, match="stale.*price|price.*stale"):
        normalize_native_capex(stale)
    with pytest.raises(PipelineValidationError, match="stale.*price|price.*stale"):
        evaluate_with_overrides(
            raw_config=resolved, overrides=override, return_full_result=True
        )


def test_default_tornado_keeps_native_capex_bar() -> None:
    """The CAPEX bar shocks the authored amount and matches the USD case (DOM-1645-01)."""
    from analytics.core.sensitivity_runner import _default_parameters

    usd, native = cases()
    usd_drivers = {p.variable_name: p for p in _default_parameters(usd)}
    native_drivers = {p.variable_name: p for p in _default_parameters(native)}
    assert "capex.usd_total" in usd_drivers
    assert "capex.usd_total" not in native_drivers
    bar = native_drivers["capex.input.amount"]
    assert bar.label == usd_drivers["capex.usd_total"].label
    assert set(native_drivers) - {"capex.input.amount"} == set(usd_drivers) - {
        "capex.usd_total"
    }
    shocked = evaluate_with_overrides(
        raw_config=native,
        overrides={"capex.input.amount": native["capex"]["input"]["amount"] * 1.1},
    )
    reference = evaluate_with_overrides(
        raw_config=usd, overrides={"capex.usd_total": usd["capex"]["usd_total"] * 1.1}
    )
    assert shocked["project_npv"] == pytest.approx(reference["project_npv"], rel=1e-9)
    assert (
        shocked["project_npv"]
        < evaluate_with_overrides(raw_config=native)["project_npv"]
    )


@pytest.mark.parametrize(
    "param",
    [
        {"name": "capex.usd_total", "low": 1.0, "high": 2.0},
        {"name": "fx.start_lkr_per_usd", "low": 300.0, "high": 330.0},
        {"name": "fx.start_lkr_per_usd", "distribution": "fx_calibrated"},
        {"name": "fx_spot_driver", "distribution": "fx_calibrated"},
        {"name": " Capex.USD_Total ", "low": 1.0, "high": 2.0},
        {"name": "FX.Start_LKR_per_USD", "low": 300.0, "high": 330.0},
        {"name": "CAPEX", "low": 1.0, "high": 2.0},
        {"name": " capex ", "low": 1.0, "high": 2.0},
        {"name": "capex.contingency_pct", "low": 0.0, "high": 0.1},
        {"name": "Capex.Contingency_Pct", "low": 0.0, "high": 0.1},
        {
            "name": "capex.input.conversion.rate_lkr_per_usd",
            "low": 300.0,
            "high": 330.0,
        },
        {
            "name": "CAPEX.Input.Conversion.Rate_LKR_per_USD",
            "low": 300.0,
            "high": 330.0,
        },
    ],
    ids=[
        "usd_total",
        "fx_spot",
        "fx_calibrated",
        "fx_calibrated_any_name",
        "usd_total_spelling",
        "fx_spot_spelling",
        "capex_alias",
        "capex_alias_spelling",
        "contingency_pct",
        "contingency_pct_spelling",
        "conversion_rate",
        "conversion_rate_spelling",
    ],
)
def test_mc_refuses_sweeps_every_native_trial_would_reject(
    param: dict[str, Any],
) -> None:
    """Fail before sampling rather than report fallback KPIs (DOM-1645-02)."""
    from analytics.mc.engine import MonteCarloConfigError, MonteCarloEngine

    usd, native = cases()
    is_fx_sweep = (
        param.get("distribution") == "fx_calibrated"
        or param["name"] == "fx.start_lkr_per_usd"
    )
    resolved_native = normalize_native_capex(native)
    if is_fx_sweep:
        # DOM-1645-03: authored native configs derive LKR conversion from fx.start_lkr_per_usd,
        # while already-resolved configs still refuse FX sweeps as stale provenance.
        authored_cfg = copy.deepcopy(native)
        authored_cfg["monte_carlo"] = {"parameters": [param]}
        MonteCarloEngine(authored_cfg)
        resolved_cfg = copy.deepcopy(resolved_native)
        resolved_cfg["monte_carlo"] = {"parameters": [param]}
        with pytest.raises(MonteCarloConfigError, match="native-CAPEX.*#1629"):
            MonteCarloEngine(resolved_cfg)
    else:
        for cfg in (native, resolved_native):
            cfg = copy.deepcopy(cfg)
            cfg["monte_carlo"] = {"parameters": [param]}
            with pytest.raises(MonteCarloConfigError, match="#1629"):
                MonteCarloEngine(cfg)
    if param["name"].strip().lower() in {
        "capex",
        "capex.usd_total",
        "capex.contingency_pct",
    }:
        # The native guard does not apply to the USD twin. The bare "capex" name, in any
        # case or padding, is the exception: it merges a scalar over the capex section,
        # which every trial rejects since #1767, so it is refused on the USD twin too
        # (#1793).
        usd["monte_carlo"] = {"parameters": [param]}
        if param["name"].strip().lower() == "capex":
            with pytest.raises(
                MonteCarloConfigError, match=r"refused before sampling \(#1793\)"
            ):
                MonteCarloEngine(usd)
        elif param["name"] != param["name"].strip().lower():
            # A sweep in other capitals wrote a second section that no trial read, so it
            # ran without effect. The trial now refuses the second spelling (#3061).
            with pytest.raises(MonteCarloConfigError, match="written twice"):
                MonteCarloEngine(usd)
        else:
            MonteCarloEngine(usd)
    native["monte_carlo"] = {
        "parameters": [{"name": "capex.input.amount", "low": 1.0, "high": 2.0}]
    }
    MonteCarloEngine(native)


@pytest.mark.parametrize(
    ("name", "low", "high"),
    [
        ("capex.lkr_total", 1.0e9, 2.0e9),
        ("capex.epc_usd", 1.0e6, 2.0e6),
        ("capex.contingency", 1.0e6, 2.0e6),
        ("capex.freight_pct", 0.01, 0.02),
        ("capex.total_capex", 1.0e8, 2.0e8),
        ("finance.capex_usd", 1.0e8, 2.0e8),
    ],
)
def test_mc_dry_run_refuses_what_every_native_trial_refuses(
    name: str, low: float, high: float
) -> None:
    """#1629 (#1695 domain M-1): names outside the hand-kept guard list are refused by
    the pre-sampling dry run, on the authored and the resolved native config alike."""
    from analytics.mc.engine import MonteCarloConfigError, MonteCarloEngine

    _usd, native = cases()
    for cfg in (native, normalize_native_capex(native)):
        cfg = copy.deepcopy(cfg)
        cfg["monte_carlo"] = {"parameters": [{"name": name, "low": low, "high": high}]}
        with pytest.raises(MonteCarloConfigError, match="refused before sampling"):
            MonteCarloEngine(cfg)


def test_lone_fx_spot_override_moves_native_capex_and_matches_usd_twin() -> None:
    """DOM-1645-03: a lone fx.start_lkr_per_usd override moves LKR->USD CAPEX and matches
    the equivalent USD-twin evaluation."""
    usd, native = cases()
    base_rate = float(native["fx"]["start_lkr_per_usd"])
    new_rate = base_rate + 25.0
    lkr_amount = float(native["capex"]["input"]["amount"])

    base_native = evaluate_with_overrides(raw_config=native)
    moved_native = evaluate_with_overrides(
        raw_config=native,
        overrides={"fx.start_lkr_per_usd": new_rate},
    )
    usd_oracle = evaluate_with_overrides(
        raw_config=usd,
        overrides={
            "fx.start_lkr_per_usd": new_rate,
            "capex.usd_total": lkr_amount / new_rate,
        },
    )
    assert moved_native["project_npv"] != pytest.approx(
        base_native["project_npv"], rel=1e-6
    )
    assert moved_native["project_npv"] == pytest.approx(
        usd_oracle["project_npv"], rel=1e-9
    )
    assert moved_native["equity_irr"] == pytest.approx(
        usd_oracle["equity_irr"], rel=1e-9
    )


def test_mc_fx_spot_sweep_runs_on_authored_native_scenario() -> None:
    """DOM-1645-03: Monte Carlo sweeps of fx.start_lkr_per_usd succeed on authored native
    configs with zero failed trials."""
    from analytics.mc.engine import MonteCarloEngine

    _, native = cases()
    base_rate = float(native["fx"]["start_lkr_per_usd"])
    cfg = copy.deepcopy(native)
    cfg["monte_carlo"] = {
        "n_simulations": 4,
        "seed": 42,
        "parameters": [
            {
                "name": "fx.start_lkr_per_usd",
                "low": base_rate - 15.0,
                "high": base_rate + 15.0,
            }
        ],
    }
    engine = MonteCarloEngine(cfg)
    results = engine.run(n_trials=4)
    assert results.failed_iterations == 0
    assert results.iterations == 4
    assert len(set(results.trials["project_npv"])) > 1


def test_mc_dry_run_sends_a_resolved_config_back_to_the_authored_one() -> None:
    """#1629 item 3: on a resolved native config, ``capex.input.amount`` fails every
    trial; the refusal says to start from the authored config."""
    from analytics.mc.engine import MonteCarloConfigError, MonteCarloEngine

    _usd, native = cases()
    amount = native["capex"]["input"]["amount"]
    param = {"name": "capex.input.amount", "low": 0.9 * amount, "high": 1.1 * amount}
    native["monte_carlo"] = {"parameters": [param]}
    MonteCarloEngine(copy.deepcopy(native))  # the authored config is accepted
    resolved = normalize_native_capex(native)
    with pytest.raises(MonteCarloConfigError, match="start the Monte Carlo from"):
        MonteCarloEngine(resolved)


def test_batch_analytics_native_matches_usd(tmp_path: Path) -> None:
    """Batch analytics converts native CAPEX in its own cash-flow path (DOM-1645-R2-01).

    ScenarioAnalytics hands the authored config to the cash-flow builder, so the
    builder's own normalization is the only conversion on this path. Batch refuses
    native CAPEX with a price basis, so both twins drop it here.
    """
    from analytics.scenario_analytics import ScenarioAnalytics

    usd, native = cases()
    for cfg in (usd, native):
        cfg["capex"].pop("price_basis")
    results = {}
    for name, cfg in (("usd", usd), ("native", native)):
        path = tmp_path / f"{name}.yaml"
        path.write_text(yaml.safe_dump(cfg, sort_keys=False))
        results[name] = ScenarioAnalytics(
            tmp_path, global_default_discount_rate=0.10
        )._run_single(path)
    left, right = results["native"], results["usd"]
    assert left.fail_reason is None and right.fail_reason is None
    assert left.annual_rows == right.annual_rows
    assert left.debt_result == right.debt_result
    assert left.kpis == right.kpis
    assert any(row.get("total_depreciation_lkr") for row in left.annual_rows)
    # The batch manifest is stamped from the authored scenario (declared boundary).
    assert left.run_manifest["manifest_schema_version"] == "1.0"
    assert "native_capex" not in left.run_manifest


def test_capex_mc_native_matches_usd_magnitude() -> None:
    """Each native trial scales the authored amount once (ASSURANCE-1645-05d).

    The same seed draws the same factors, so every percentile must match the USD
    twin; the native path differs only by the float order of (amount * f) / rate.
    """
    from analytics.cost.mc_capex import run_capex_mc

    usd, native = cases()
    left = run_capex_mc(native, n_samples=4, sigma_pct=15, seed=21).as_dict()
    right = run_capex_mc(usd, n_samples=4, sigma_pct=15, seed=21).as_dict()
    assert left["base_capex_usd"] == pytest.approx(right["base_capex_usd"], rel=1e-12)
    for field in (
        "capex_usd",
        "project_irr",
        "equity_irr",
        "project_npv_usd",
        "min_dscr",
    ):
        assert left[field] == pytest.approx(right[field], rel=1e-9), field
    assert right["capex_usd"]["p10"] < right["capex_usd"]["p90"]


def test_declared_boundaries_fail_closed(tmp_path: Path) -> None:
    """The changelog's refusing surfaces refuse, rather than run (DOM-1645-R3-04)."""
    from analytics.capital_structure_optimizer_v14 import optimize_capex_contingency
    from analytics.core.parameter_solvers import solve_for_min_capex_given_irr_floor
    from analytics.scenario_analytics import ScenarioAnalytics

    _, native = cases()
    path = tmp_path / "native.yaml"
    path.write_text(yaml.safe_dump(native, sort_keys=False))
    batch = ScenarioAnalytics(tmp_path, global_default_discount_rate=0.10)._run_single(
        path
    )
    assert batch.fail_reason is not None and "capex.price_basis" in batch.fail_reason
    assert batch.kpis == {}
    with pytest.raises(PipelineValidationError, match="conflicts with capex.input"):
        solve_for_min_capex_given_irr_floor(str(path), None, 0.05)
    with pytest.raises(PipelineValidationError, match="conflicts with capex.input"):
        optimize_capex_contingency(str(path), base_capex_usd=1.0e7, n_steps=3)


def test_declared_analytics_boundaries(tmp_path: Path) -> None:
    """The multi-technology tornado refuses per-technology generation CAPEX, and the
    returns block is omitted, on a native scenario (DOM-1645-R4-03)."""
    from analytics.pipeline_analytics_v14 import run_v14_pipeline_with_analytics
    from analytics.portfolio.multi_tech_tornado import run_multi_tech_tornado

    usd, native = cases()
    assert run_multi_tech_tornado(usd)
    with pytest.raises(ValueError, match="capex.usd_total is required to couple"):
        run_multi_tech_tornado(native)
    returns = {}
    for name, cfg in (("usd", usd), ("native", native)):
        path = tmp_path / f"{name}.yaml"
        path.write_text(yaml.safe_dump(cfg, sort_keys=False))
        result = run_v14_pipeline_with_analytics(
            str(path), enable_returns=True, enable_risk=False
        )
        returns[name] = result["analytics_result"]["returns_analysis"]
    assert returns["usd"] is not None
    assert returns["native"] is None
