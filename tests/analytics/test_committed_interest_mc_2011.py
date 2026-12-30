"""R03-C model-assumption integration; exact dependency overlay required."""

from __future__ import annotations

import copy
import math
from typing import Any, Iterator

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
from analytics.mc import engine
from analytics.mc.fixed_debt_coverage import (
    committed_interest_fixed_debt_min_dscr,
    fixed_debt_coverage_by_row,
    freeze_committed_model_schedule,
)
from analytics.scenario_loader import load_scenario_config


def _config() -> dict[str, Any]:
    cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    cfg["monte_carlo"] = {
        "fixed_debt_stress": True,
        "fixed_debt_tax_basis": "committed_model_interest",
        "allow_toy_fallback": False,
        "parameters": [
            {"name": "project.capacity_factor", "low": 0.29, "high": 0.37},
            {"name": "fx.start_lkr_per_usd", "low": 300, "high": 367},
        ],
    }
    return cfg


def test_bad_mode_is_refused() -> None:
    cfg = _config()
    cfg["monte_carlo"]["fixed_debt_stress"] = False
    with pytest.raises(engine.MonteCarloConfigError, match="requires"):
        engine.MonteCarloEngine(cfg)
    cfg["monte_carlo"]["fixed_debt_tax_basis"] = "unsupported"
    with pytest.raises(engine.MonteCarloConfigError, match="unsupported"):
        engine.MonteCarloEngine(cfg)


def test_seeded_actual_trials_and_fixed_financing_oracle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from finance.cashflow_v14 import build_annual_rows

    cfg = _config()
    seen: list[tuple[dict[str, Any], dict[str, Any]]] = []
    original = evaluate_with_overrides

    def record(**kwargs: Any) -> dict[str, Any]:
        full = original(**kwargs)
        seen.append((kwargs["overrides"], full))
        return full

    monkeypatch.setattr(engine, "evaluate_with_overrides", record)
    new = engine.MonteCarloEngine(cfg, seed=42).run(n_trials=3)
    assert len(seen) == 4
    base = seen[0][1]
    schedule = freeze_committed_model_schedule(base)
    base_debt = base["debt_result"]
    values = []
    old_values = []
    for overrides, full in seen[1:]:
        evaluated = resolved_trial_config(cfg, overrides, full)
        rows = full["annual_rows"]
        # Independent row arithmetic: held USD-equivalent interest, valued at
        # actual trial FX, never the base FX or trial-sized loan's interest.
        held = [
            (b["interest_usd"] + b["balloon_interest_paid_usd"]) * t["fx_rate"]
            for b, t in zip(base["annual_rows"], rows, strict=True)
        ]
        annual = build_annual_rows(evaluated, interest_expense_series=held)
        view = {
            "annual_row_debt_period_map": [
                {"annual_row_index": i, "cfads_usd": r["cfads_usd"]}
                for i, r in enumerate(annual)
            ]
        }
        expected = min(r[2] for r in fixed_debt_coverage_by_row(base_debt, view))
        actual = committed_interest_fixed_debt_min_dscr(
            schedule, base_debt, full, evaluated
        )
        assert actual == pytest.approx(expected, abs=1e-12)
        values.append(expected)
        old_values.append(
            min(
                r[2] for r in fixed_debt_coverage_by_row(base_debt, full["debt_result"])
            )
        )
    stress = new.metadata["fixed_debt_stress"]
    assert stress["status"] == "ok"
    assert stress["n"] == stress["breach_denominator_count"] == 3
    assert stress["min_dscr_min"] == pytest.approx(min(values))
    assert stress["breach_probability"] == pytest.approx(
        sum(v < stress["covenant"] - 1e-9 for v in values) / 3
    )
    assert stress["tax_basis"] == "committed_model_interest"
    assert stress["equity_return_basis"] == "trial_resized_not_fixed_financing"
    assert any(abs(a - b) > 1e-6 for a, b in zip(values, old_values, strict=True))
    # Execute the legacy mode independently with the same seed and bounds.
    saved = list(seen)
    legacy_cfg = copy.deepcopy(cfg)
    del legacy_cfg["monte_carlo"]["fixed_debt_tax_basis"]
    monkeypatch.setattr(engine, "evaluate_with_overrides", original)
    legacy = engine.MonteCarloEngine(legacy_cfg, seed=42).run(n_trials=3)
    assert new.trials == legacy.trials
    assert legacy.metadata["fixed_debt_stress"]["min_dscr_min"] == pytest.approx(
        min(old_values)
    )
    assert "tax_basis" not in legacy.metadata["fixed_debt_stress"]
    print(
        "SEEDED_ORACLE",
        {
            "committed": values,
            "trial_own_tax": old_values,
            "committed_breach": stress["breach_probability"],
            "legacy_breach": legacy.metadata["fixed_debt_stress"]["breach_probability"],
            "all_trial_kpis_identical": new.trials == legacy.trials,
        },
    )
    corrupted = copy.deepcopy(saved[1][1])
    corrupted["run_manifest"]["config_sha256"] = "bad"
    with pytest.raises(ValueError, match="manifest"):
        resolved_trial_config(cfg, saved[1][0], corrupted)


@pytest.mark.parametrize("permissive", [False, True])
def test_incomplete_population_never_emits_survivor_probability(
    monkeypatch: pytest.MonkeyPatch, permissive: bool
) -> None:
    cfg = _config()
    cfg["monte_carlo"]["allow_toy_fallback"] = permissive
    # Unit seam: controlled model evaluations and a failed reconstruction.
    # Actual canonical reconstruction and manifest binding are covered above.
    debt = {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "debt_period": 0, "cfads_usd": 79}
        ],
        "debt_service_total": [60],
        "senior_fee_usd": [0],
    }
    full = {"debt_result": debt, "kpis": {"equity_irr": 0.10, "dscr_min": 79 / 60}}
    monkeypatch.setattr(engine, "evaluate_with_overrides", lambda **kw: full)
    monkeypatch.setattr(
        engine, "freeze_committed_model_schedule", lambda full: object()
    )
    monkeypatch.setattr(engine, "resolved_trial_config", lambda *args: {})
    seq: Iterator[float | ValueError] = iter(
        [79 / 60, 73 / 60, ValueError("missing trial interest"), 79 / 60]
    )

    def value(*args: Any) -> float:
        item = next(seq)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(engine, "committed_interest_fixed_debt_min_dscr", value)
    if not permissive:
        with pytest.raises(RuntimeError, match="committed-interest validation failed"):
            engine.MonteCarloEngine(cfg, seed=42).run(n_trials=3)
    else:
        result = engine.MonteCarloEngine(cfg, seed=42).run(n_trials=3)
        block = result.metadata["fixed_debt_stress"]
        assert block["status"] == "unavailable"
        assert block["complete_coverage_count"] == 2
        assert "missing trial interest" in block["reason"]
        assert block["breach_denominator_count"] is None
        assert block.get("breach_probability") is None
        assert "min_dscr_p50" not in block
        assert len(result.trials["equity_irr"]) == 3


def test_hand_tax_and_no_tax_identity() -> None:
    from finance.debt.committed_schedule import (
        ModelFinancingSchedule,
        OperatingObligation,
    )

    cfg: dict[str, Any] = {
        "project": {
            "name": "synthetic oracle",
            "capacity_mw": 1.0,
            "capacity_factor": 0.5,
            "degradation": 0.0,
            "life_years": 5,
            "grid_loss_pct": 0.0,
            "jurisdiction": "Sri Lanka",
        },
        "tariff": {"lkr_per_kwh": 30000 / 4380000, "tariff_type": "fixed"},
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.0},
        "capex": {"usd_total": 200.0},
        "opex": {"usd_per_year": 0.0, "escalation_pct": 0.0},
        "tax": {
            "corporate_tax_rate": 0.3,
            "depreciation_method": "straight_line",
            "depreciation_start_year": 6,
            "depreciation_years": 2,
            "enhanced_allowance_applies": False,
            "enhanced_capital_allowance_multiple": 1.0,
            "loss_carryforward_years": 6,
            "tax_holiday_start_year": 1,
            "tax_holiday_years": 0,
            "wht_on_interest_enabled": False,
            "wht_gross_up": False,
            "wht_on_interest_to_nonresidents": 0.1,
            "interest_deductibility": True,
        },
        "statutory": {
            "success_fee_pct": 0.0,
            "env_surcharge_pct": 0.0,
            "social_services_levy_pct": 0.0,
        },
        "risk_adjustment": {"cfads_haircut_pct": 0.0},
        "timeline": {"construction_years": 0, "ops_years": 5},
    }
    # Synthetic typed obligation: USD 10 interest and USD 60 service; trial own
    # interest USD 30. Pre-tax CFADS USD 100; tax 30%, no depreciation or losses.
    held = ModelFinancingSchedule(
        (),
        tuple(
            OperatingObligation(
                y - 1,
                y,
                y - 1,
                10.0 if y == 1 else 0.0,
                60.0 if y == 1 else 0.0,
                60.0 if y == 1 else 0.0,
                0.0,
                None,
                0.0,
                0.0,
                0.0,
            )
            for y in range(1, 6)
        ),
        "historical_fold",
        "bullet",
    )
    annual = [
        {
            "year": y,
            "fx_rate": 300.0,
            "interest_usd": 30.0 if y == 1 else 0.0,
            "balloon_interest_paid_usd": 0.0,
            "balloon_interest_accrued_usd": 0.0,
            "bridge_period_treatment": "historical_fold",
        }
        for y in range(1, 6)
    ]

    def trial(cfads: float, trailing: float) -> dict[str, Any]:
        return {
            "annual_rows": annual,
            "debt_result": {
                "construction_periods": 0,
                "bridge_debt_period": None,
                "first_operating_period": 0,
                "timeline_periods": 5,
                "annual_row_debt_period_map": [
                    {
                        "annual_row_index": y - 1,
                        "year": y,
                        "debt_period": y - 1,
                        "cfads_usd": cfads if y == 1 else trailing,
                    }
                    for y in range(1, 6)
                ],
                "debt_service_total": [60.0, 0.0, 0.0, 0.0, 0.0],
                "senior_fee_usd": [0.0] * 5,
            },
        }

    own = trial(79.0, 70.0)
    value = committed_interest_fixed_debt_min_dscr(held, own["debt_result"], own, cfg)
    assert value == pytest.approx(73 / 60)
    assert 79 / 60 > 1.3 > value
    cfg["tax"]["tax_holiday_years"] = 5
    no_tax = trial(100.0, 100.0)
    assert committed_interest_fixed_debt_min_dscr(
        held, no_tax["debt_result"], no_tax, cfg
    ) == pytest.approx(100 / 60)


def test_actual_p90_and_mc_share_fixed_financing_basis() -> None:
    from analytics.finance.p90_recomputed_downside import (
        p90_energy_ratio,
        p90_production_config,
        recomputed_p90_downside,
    )

    cfg = _config()
    pair = p90_energy_ratio(cfg)
    assert pair is not None
    down_cfg = p90_production_config(cfg, pair[2])
    base: dict[str, Any] = evaluate_with_overrides(
        raw_config=cfg, return_full_result=True
    )
    down: dict[str, Any] = evaluate_with_overrides(
        raw_config=down_cfg, return_full_result=True
    )
    held = freeze_committed_model_schedule(base)
    result = committed_interest_fixed_debt_min_dscr(
        held, base["debt_result"], down, resolved_trial_config(down_cfg, {}, down)
    )
    p90 = recomputed_p90_downside(cfg)
    assert p90["status"] == "ok"
    assert result == pytest.approx(p90["cases"]["recomputed"]["min_dscr"], abs=1e-12)
    print("P90_MC_ORACLE", result)


def test_web_screening_policy_disables_both_fixed_financing_modes() -> None:
    from app.jobs.analysis_runner import _without_fixed_debt_stress

    cfg = _config()
    screen = _without_fixed_debt_stress(cfg)
    assert screen["monte_carlo"]["fixed_debt_stress"] is False
    assert "fixed_debt_tax_basis" not in screen["monte_carlo"]
    assert cfg["monte_carlo"]["fixed_debt_tax_basis"] == "committed_model_interest"
    assert cfg["monte_carlo"]["fixed_debt_stress"] is True
    engine.MonteCarloEngine(screen, seed=42)


@pytest.mark.parametrize("permissive", [False, True])
def test_base_evaluation_failure_withholds_entire_stress(
    monkeypatch: pytest.MonkeyPatch, permissive: bool
) -> None:
    cfg = _config()
    cfg["monte_carlo"]["allow_toy_fallback"] = permissive
    calls = 0

    def evaluate(**kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("missing base schedule")
        return {"kpis": {"equity_irr": 0.10, "dscr_min": 1.3}}

    monkeypatch.setattr(engine, "evaluate_with_overrides", evaluate)
    if not permissive:
        with pytest.raises(
            RuntimeError, match="committed-interest base evaluation failed"
        ):
            engine.MonteCarloEngine(cfg, seed=42).run(n_trials=3)
        assert calls == 1
    else:
        result = engine.MonteCarloEngine(cfg, seed=42).run(n_trials=3)
        block = result.metadata["fixed_debt_stress"]
        assert block["status"] == "unavailable"
        assert block["complete_coverage_count"] == 0
        assert block["breach_denominator_count"] is None
        assert "missing base schedule" in block["reason"]
        assert block.get("breach_probability") is None
        assert result.trials["equity_irr"] == [0.10] * 3
        assert calls == 4


def test_actual_solver_iteration_interest_provenance_and_tamper() -> None:
    """Exact production-floor trial 8, which exposed final-vs-sizing input drift."""
    from finance.cashflow_v14 import (
        CovenantInterestInput,
        build_covenant_cfads_on_interest,
    )

    cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    cfg["monte_carlo"]["fixed_debt_tax_basis"] = "committed_model_interest"
    overrides = {
        "project": {
            "capacity_factor": 0.3229322160887439,
            "curtailment_pct": 0.0414252097210536,
        },
        "tariff": {"lkr_per_kwh": 23.77919294549495},
        "opex": {"usd_per_year": 2353871.2750554928},
        "capex": {"usd_total": 162422069.79390022},
        "fx": {
            "start_lkr_per_usd": 303.8073017672502,
            "annual_depr": 0.06370866716500129,
        },
    }
    base: dict[str, Any] = evaluate_with_overrides(
        raw_config=cfg, return_full_result=True
    )
    full: dict[str, Any] = evaluate_with_overrides(
        raw_config=cfg, overrides=overrides, return_full_result=True
    )
    schedule = freeze_committed_model_schedule(base)
    evaluated = resolved_trial_config(cfg, overrides, full)
    debt = full["debt_result"]
    basis = debt["covenant_sizing_interest_basis"]
    assert basis["convergence_tolerance_usd"] == 0.01
    row = basis["rows"][14]
    # #2541 (2026-12-20): characterization re-pin for the EN-206 147 MW / P50 417.1 GWh
    # lender case, 1914739029.7431977 -> 1912134417.8592408 LKR in operating year 15.
    # #2960 (2026-12-27): statutory 10% CIF uplift re-pin -> 1803740060.647815 LKR.
    assert row["deductible_interest_lkr"] == pytest.approx(1803740060.647815, abs=0.01)
    # Provenance, derived rather than pinned: under the paid basis the deductible
    # interest is the year's interest actually paid (scheduled interest plus the
    # refinanced balloon's interest) in USD, translated at that row's own FX. The basis
    # row comes from the converged sizing iteration, so it agrees with the final row to
    # the solver's declared USD convergence tolerance, translated at the same FX.
    annual = full["annual_rows"][14]
    fx = float(annual["fx_rate"])
    assert row["fx_rate"] == fx
    paid_usd = float(annual["interest_usd"]) + float(
        annual["balloon_interest_paid_usd"]
    )
    assert paid_usd > 0.0
    assert row["paid_interest_lkr"] == pytest.approx(
        paid_usd * fx, rel=0, abs=float(basis["convergence_tolerance_usd"]) * fx
    )
    assert row["deductible_interest_lkr"] == pytest.approx(
        row["paid_interest_lkr"], rel=1e-12
    )
    sizing = build_covenant_cfads_on_interest(
        evaluated,
        [
            CovenantInterestInput(
                r["operating_year"],
                r["deductible_interest_lkr"],
                r["paid_interest_lkr"],
            )
            for r in basis["rows"]
        ],
    )
    published = debt["annual_row_debt_period_map"]
    assert [r.covenant_cfads_usd for r in sizing] == pytest.approx(
        [r["cfads_usd"] for r in published], abs=1e-6, rel=0
    )
    assert math.isfinite(
        committed_interest_fixed_debt_min_dscr(
            schedule, base["debt_result"], full, evaluated
        )
    )
    for fault, match in (
        ("missing", "missing or invalid covenant sizing-interest"),
        ("tolerance", "tolerance differs"),
        ("tax", "tax_lkr parity failed"),
        ("interest", "parity failed"),
        ("final_schedule", "convergence tolerance"),
    ):
        altered = copy.deepcopy(full)
        ev = altered["debt_result"]["covenant_sizing_interest_basis"]
        if fault == "missing":
            del altered["debt_result"]["covenant_sizing_interest_basis"]
        elif fault == "tolerance":
            ev["convergence_tolerance_usd"] = 100.0
        elif fault == "tax":
            ev["rows"][14]["tax_lkr"] += 100
        elif fault == "interest":
            ev["rows"][14]["deductible_interest_lkr"] += 1000000
        elif fault == "final_schedule":
            altered["annual_rows"][14]["balloon_interest_paid_usd"] += 100000
        with pytest.raises(ValueError, match=match):
            committed_interest_fixed_debt_min_dscr(
                schedule, base["debt_result"], altered, evaluated
            )
    # Independent default-off evaluation must retain the exact original KPIs.
    legacy_cfg = copy.deepcopy(cfg)
    del legacy_cfg["monte_carlo"]["fixed_debt_tax_basis"]
    legacy: dict[str, Any] = evaluate_with_overrides(
        raw_config=legacy_cfg, overrides=overrides, return_full_result=True
    )
    assert full["kpis"] == legacy["kpis"]
    assert "covenant_sizing_interest_basis" not in legacy["debt_result"]


def test_committed_interest_adapter_fail_closed_tax_year_and_bridge() -> None:
    """Delegation to covenant_interest_from_model_schedule rejects bool years, bad basis, and missing bridge."""
    cfg = _config()
    base: dict[str, Any] = evaluate_with_overrides(
        raw_config=cfg, return_full_result=True
    )
    schedule = freeze_committed_model_schedule(base)
    evaluated = resolved_trial_config(cfg, {}, base)

    # Boolean year (True == 1) must be refused fail-closed.
    bool_year = copy.deepcopy(base)
    bool_year["annual_rows"][0]["year"] = True
    with pytest.raises(ValueError, match="expected finite numeric value"):
        committed_interest_fixed_debt_min_dscr(
            schedule, base["debt_result"], bool_year, evaluated
        )

    # Non-string balloon_interest_tax_basis must be refused without str() coercion.
    bad_basis = copy.deepcopy(evaluated)
    bad_basis["tax"]["balloon_interest_tax_basis"] = 123
    with pytest.raises(ValueError, match="unsupported balloon interest tax basis"):
        committed_interest_fixed_debt_min_dscr(
            schedule, base["debt_result"], base, bad_basis
        )

    # Missing bridge_period_treatment on trial rows must be refused (require_bridge_treatment=True).
    missing_bridge = copy.deepcopy(base)
    del missing_bridge["annual_rows"][0]["bridge_period_treatment"]
    with pytest.raises(ValueError, match="bridge treatment differs"):
        committed_interest_fixed_debt_min_dscr(
            schedule, base["debt_result"], missing_bridge, evaluated
        )

    # Case-insensitive conflicting tax keys must fail closed.
    conflicting_tax = copy.deepcopy(evaluated)
    conflicting_tax["Tax"] = dict(conflicting_tax["tax"])
    with pytest.raises(ValueError, match="conflicting tax"):
        committed_interest_fixed_debt_min_dscr(
            schedule, base["debt_result"], base, conflicting_tax
        )


def test_non_bool_fixed_debt_stress_and_monte_carlo_case_alignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject non-bool fixed_debt_stress, support mixed-case Monte_Carlo, refuse conflicts."""
    from types import SimpleNamespace

    from analytics.pipeline_v14_enhanced import PipelineValidationError
    from app.jobs import analysis_runner as ar

    # Non-bool fixed_debt_stress (e.g. "false", "true", 1) must raise MonteCarloConfigError.
    for bad_flag in ("false", "true", 1, 0, None):
        cfg = _config()
        cfg["monte_carlo"]["fixed_debt_stress"] = bad_flag
        with pytest.raises(engine.MonteCarloConfigError, match="must be a boolean"):
            engine.MonteCarloEngine(cfg)

    # Conflicting monte_carlo / Monte_Carlo keys fail closed everywhere.
    conflict = _config()
    conflict["Monte_Carlo"] = copy.deepcopy(conflict["monte_carlo"])
    with pytest.raises(engine.MonteCarloConfigError, match="conflicting monte_carlo"):
        engine.MonteCarloEngine(conflict)
    with pytest.raises(
        PipelineValidationError,
        match="conflicting monte_carlo|one setting written twice",
    ):
        evaluate_with_overrides(raw_config=conflict, return_full_result=True)
    with pytest.raises(ValueError, match="conflicting monte_carlo"):
        ar._without_fixed_debt_stress(conflict)

    # Single mixed-case "Monte_Carlo" works consistently across engine, pipeline, and web suppression.
    mixed = _config()
    mixed["Monte_Carlo"] = mixed.pop("monte_carlo")
    res_mixed = engine.MonteCarloEngine(mixed, seed=42).run(n_trials=2)
    res_lower = engine.MonteCarloEngine(_config(), seed=42).run(n_trials=2)
    assert (
        res_mixed.metadata["fixed_debt_stress"]
        == res_lower.metadata["fixed_debt_stress"]
    )

    sanitized = ar._without_fixed_debt_stress(mixed)
    assert "Monte_Carlo" not in sanitized
    assert sanitized["monte_carlo"]["fixed_debt_stress"] is False
    assert "fixed_debt_tax_basis" not in sanitized["monte_carlo"]

    # End-to-end default_analysis web dispatch strips Monte_Carlo & fixed_debt_tax_basis cleanly.
    captured: dict[str, Any] = {}

    class _FakeMC:
        def model_dump(self) -> dict[str, Any]:
            return {"summary": {}, "metadata": {}}

    def _spy(*, base_config: Any, **_kw: Any) -> _FakeMC:
        captured["base_config"] = base_config
        return _FakeMC()

    monkeypatch.setattr(ar, "run_monte_carlo_analysis", _spy)
    req: Any = SimpleNamespace(
        analysis_type="mc",
        metric="equity_irr",
        n_trials=200,
        seed=42,
        wind=SimpleNamespace(inputs=SimpleNamespace(scenario_variant="lender_2025q4")),
    )
    ar.default_analysis(req, mixed, lambda _s, _m: None)
    sent = captured["base_config"]
    assert "Monte_Carlo" not in sent
    assert sent["monte_carlo"]["fixed_debt_stress"] is False
    assert "fixed_debt_tax_basis" not in sent["monte_carlo"]


def test_base_identity_analytical_tolerance_and_explicit_parity_tol_usd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Base identity honors canonical solver tolerance / min_service and honors explicit parity_tol_usd."""
    from analytics.mc.fixed_debt_coverage import committed_base_dscr_tolerance
    from finance.cashflow_v14 import (
        covenant_interest_from_model_schedule,
        reconstruct_covenant_cfads,
    )

    cfg = _config()
    base: dict[str, Any] = evaluate_with_overrides(
        raw_config=cfg, return_full_result=True
    )
    evaluated = resolved_trial_config(cfg, {}, base)
    dscr_tol = committed_base_dscr_tolerance(base["debt_result"], evaluated)
    assert 1e-12 < dscr_tol < 1e-6

    # Explicit stricter parity_tol_usd is honored even when covenant_sizing_interest_basis is present.
    schedule = freeze_committed_model_schedule(base)
    inputs = covenant_interest_from_model_schedule(
        schedule, evaluated, base["annual_rows"], require_bridge_treatment=True
    )
    # Trial 8 has non-zero final-vs-sizing residual (~9e-5 USD): passes default, fails at parity_tol_usd=1e-9.
    overrides_t8 = {
        "project": {
            "capacity_factor": 0.3229322160887439,
            "curtailment_pct": 0.0414252097210536,
        },
        "tariff": {"lkr_per_kwh": 23.77919294549495},
        "opex": {"usd_per_year": 2353871.2750554928},
        "capex": {"usd_total": 162422069.79390022},
        "fx": {
            "start_lkr_per_usd": 303.8073017672502,
            "annual_depr": 0.06370866716500129,
        },
    }
    full_t8: dict[str, Any] = evaluate_with_overrides(
        raw_config=cfg, overrides=overrides_t8, return_full_result=True
    )
    eval_t8 = resolved_trial_config(cfg, overrides_t8, full_t8)
    inputs_t8 = covenant_interest_from_model_schedule(
        schedule, eval_t8, full_t8["annual_rows"], require_bridge_treatment=True
    )
    assert len(
        reconstruct_covenant_cfads(
            eval_t8, full_t8["annual_rows"], full_t8["debt_result"], inputs_t8
        )
    ) == len(inputs)
    with pytest.raises(ValueError, match="own-interest CFADS parity failed"):
        reconstruct_covenant_cfads(
            eval_t8,
            full_t8["annual_rows"],
            full_t8["debt_result"],
            inputs_t8,
            parity_tol_usd=1e-9,
        )

    # Permissive real trial-evaluation exception withholds the entire fixed_debt_stress block.
    perm = _config()
    perm["monte_carlo"]["allow_toy_fallback"] = True
    orig_eval = engine.evaluate_with_overrides
    call_n = 0

    def fail_second_trial(**kwargs: Any) -> Any:
        nonlocal call_n
        call_n += 1
        if call_n == 3:
            raise RuntimeError("simulated trial failure")
        return orig_eval(**kwargs)

    monkeypatch.setattr(engine, "evaluate_with_overrides", fail_second_trial)
    perm_res = engine.MonteCarloEngine(perm, seed=42).run(n_trials=3)
    stress = perm_res.metadata["fixed_debt_stress"]
    assert stress["status"] == "unavailable"
    assert stress["complete_coverage_count"] == 2
    assert stress["breach_denominator_count"] is None
    assert "breach_probability" not in stress


def test_mixed_case_and_malformed_monte_carlo_across_helpers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed-case Monte_Carlo preserves correlation/degradation/breakdown/covenant/morris; malformed fails closed."""
    from types import SimpleNamespace

    from analytics.mc.correlation import load_correlation_from_config
    from analytics.mc.covenant import resolve_min_dscr_covenant
    from analytics.mc.degradation import apply_degradation_if_enabled
    from analytics.sensitivity.engine import declared_breakdown_reconciliation
    from app.jobs import analysis_runner as ar

    # 1. Full lendercase WITH enabled Iman-Conover correlation matrix: "Monte_Carlo" == "monte_carlo".
    full_lower = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    full_lower["monte_carlo"]["fixed_debt_stress"] = True
    full_lower["monte_carlo"]["fixed_debt_tax_basis"] = "committed_model_interest"
    full_mixed = copy.deepcopy(full_lower)
    full_mixed["Monte_Carlo"] = full_mixed.pop("monte_carlo")

    eng_lower = engine.MonteCarloEngine(full_lower, seed=42)
    eng_mixed = engine.MonteCarloEngine(full_mixed, seed=42)
    res_lower = eng_lower.run(n_trials=2)
    res_mixed = eng_mixed.run(n_trials=2)
    assert res_lower.metadata["correlation_enabled"] is True
    assert res_mixed.metadata["correlation_enabled"] is True
    assert eng_lower._correlation is not None and eng_mixed._correlation is not None
    assert eng_lower._correlation.matrix is not None
    assert eng_mixed._correlation.matrix is not None
    assert (
        eng_mixed._correlation.matrix.tolist() == eng_lower._correlation.matrix.tolist()
    )
    assert (
        res_mixed.metadata["fixed_debt_stress"]
        == res_lower.metadata["fixed_debt_stress"]
    )
    assert res_mixed.summary == res_lower.summary

    # 2. Non-mapping monte_carlo & conflicting keys fail closed with MonteCarloConfigError (never AttributeError).
    for bad_mc in ("invalid", 123, ["bad"]):
        bad_cfg = copy.deepcopy(full_lower)
        bad_cfg["monte_carlo"] = bad_mc
        with pytest.raises(
            engine.MonteCarloConfigError, match="invalid monte_carlo configuration"
        ):
            engine.MonteCarloEngine(bad_cfg)
        with pytest.raises(ValueError, match="invalid monte_carlo configuration"):
            load_correlation_from_config(bad_cfg)
        with pytest.raises(ValueError, match="invalid monte_carlo configuration"):
            apply_degradation_if_enabled(base_cfg=bad_cfg, overrides={})
        with pytest.raises(ValueError, match="invalid monte_carlo configuration"):
            declared_breakdown_reconciliation(bad_cfg)
        with pytest.raises(ValueError, match="invalid monte_carlo configuration"):
            ar._without_fixed_debt_stress(bad_cfg)

    conflict_bad = copy.deepcopy(full_lower)
    conflict_bad["Monte_Carlo"] = copy.deepcopy(conflict_bad["monte_carlo"])
    conflict_bad["monte_carlo"] = "bad"
    with pytest.raises(
        engine.MonteCarloConfigError, match="conflicting monte_carlo configuration keys"
    ):
        engine.MonteCarloEngine(conflict_bad)

    # 3. Correlation, degradation, breakdown reconciliation, and covenant fallback under "Monte_Carlo".
    corr_spec = load_correlation_from_config(full_mixed)
    assert corr_spec is not None and corr_spec.enabled is True
    with pytest.raises(ValueError, match="invalid monte_carlo.correlation"):
        load_correlation_from_config({"Monte_Carlo": {"correlation": "bad"}})

    degr_out = apply_degradation_if_enabled(
        base_cfg={
            "Monte_Carlo": {"degradation": {"enabled": True, "default_rate": 0.75}}
        },
        overrides={},
    )
    assert degr_out["project.degradation"] == pytest.approx(0.75)
    with pytest.raises(ValueError, match="invalid monte_carlo.degradation"):
        apply_degradation_if_enabled(
            base_cfg={"Monte_Carlo": {"degradation": "bad"}}, overrides={}
        )

    breakdown_cfg: dict[str, Any] = {
        "capex": {
            "derive_from_breakdown": True,
            "breakdown": {"turbines": 100.0, "bop": 50.0},
        },
        "Monte_Carlo": {
            "parameters": [
                {
                    "name": "capex.usd_total",
                    "low": 140.0,
                    "high": 160.0,
                    "reconcile_breakdown": "pro_rata",
                }
            ]
        },
    }
    assert declared_breakdown_reconciliation(breakdown_cfg) == {
        "capex.usd_total": "pro_rata"
    }

    assert resolve_min_dscr_covenant(
        {"Monte_Carlo": {"min_dscr_covenant": 1.27}}
    ) == pytest.approx(1.27)
    with pytest.raises(ValueError, match="invalid monte_carlo configuration"):
        resolve_min_dscr_covenant({"monte_carlo": "bad"})
    with pytest.raises(ValueError, match="conflicting monte_carlo configuration keys"):
        resolve_min_dscr_covenant(
            {
                "monte_carlo": {"min_dscr_covenant": 1.25},
                "Monte_Carlo": {"min_dscr_covenant": 1.35},
            }
        )

    # 4. Web Morris branch reads "Monte_Carlo.parameters" cleanly and fails closed on malformed blocks.
    seen_params: list[Any] = []

    def _spy_build_problem(
        _path: str, *, params: Any = None, config: Any = None
    ) -> dict[str, Any]:
        seen_params.append(params)
        return {"names": [p["name"] for p in (params or [])]}

    def _spy_run_morris(**_kw: Any) -> dict[str, Any]:
        return {"metric": "equity_irr", "drivers": []}

    monkeypatch.setattr(ar, "build_problem", _spy_build_problem)
    monkeypatch.setattr(ar, "run_morris", _spy_run_morris)
    morris_req: Any = SimpleNamespace(
        analysis_type="morris",
        metric="equity_irr",
        n_trajectories=4,
        seed=42,
        wind=SimpleNamespace(inputs=SimpleNamespace(scenario_variant="lender_2025q4")),
    )
    ar.default_analysis(morris_req, full_mixed, lambda _s, _m: None)
    assert seen_params == [full_mixed["Monte_Carlo"]["parameters"]]

    with pytest.raises(ValueError, match="invalid monte_carlo configuration"):
        ar.default_analysis(morris_req, {"monte_carlo": "bad"}, lambda _s, _m: None)
