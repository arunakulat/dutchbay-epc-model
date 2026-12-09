from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from analytics.contracts import ann_c_tower_mc as m
from analytics.mc.engine import MonteCarloEngine, run_monte_carlo_analysis
from analytics.run_manifest import config_sha256
from tests.contracts.test_ann_c_tower_boq_2226 import inputs, request


@pytest.fixture
def cfg():
    return yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )


def plan(cfg, mass="40"):
    return m.SyntheticTowerMcPlan(
        m.FIXTURE_SHA256,
        config_sha256(cfg),
        request(inputs(mass=mass)),
        "lower",
        150000,
        ((0.9, 1.1), (1200.0, 1800.0), (40.0, 50.0), (0.02, 0.04)),
    )


def run_pair(cfg, n=8, seed=2249):
    return tuple(
        run_monte_carlo_analysis(
            base_config=cfg, n_trials=n, seed=seed, ann_tower_plan=plan(cfg, mass)
        )
        for mass in ("40", "50")
    )


def test_actual_canonical_paired_trials(cfg):
    before = deepcopy(cfg)
    a, b = run_pair(cfg)
    ar = a.metadata["ann_c_synthetic_trials"]
    br = b.metadata["ann_c_synthetic_trials"]
    assert a.iterations == b.iterations == 8
    assert a.metadata["toy_fallback_count"] == b.metadata["toy_fallback_count"] == 0
    assert (
        a.metadata["evaluation_exception_count"]
        == b.metadata["evaluation_exception_count"]
        == 0
    )
    assert a.metadata["dead_param_names"] == b.metadata["dead_param_names"] == []
    assert len(ar) == len(br) == 8
    for i, (x, y) in enumerate(zip(ar, br, strict=True)):
        assert x["trial_index"] == y["trial_index"] == i
        assert x["sample"] == y["sample"]
        assert x["finance_eligible"] is y["finance_eligible"] is False
        assert (
            x["run_manifest"]["validation_mode"]
            == y["run_manifest"]["validation_mode"]
            == "strict"
        )
        assert x["run_manifest"]["config_sha256"] != y["run_manifest"]["config_sha256"]
        assert x["a01_manifest_sha256"] != y["a01_manifest_sha256"]
        delta = float(
            Decimal(20)
            * Decimal(x["realized_multiplier"])
            * Decimal(x["realized_rate_usd_per_t"])
        )
        assert y["tower_usd"] - x["tower_usd"] == pytest.approx(delta)
        assert y["debt_usd"] - x["debt_usd"] == pytest.approx(delta * 0.75)
        assert b.trials["project_npv"][i] < a.trials["project_npv"][i]
    assert cfg == before


def test_off_keeps_ordinary_mc_unchanged(cfg, monkeypatch):
    cfg["monte_carlo"] = {
        "parameters": [{"name": "project.capacity_factor_pct", "low": 40, "high": 50}]
    }
    first = MonteCarloEngine(cfg, seed=5).run(n_trials=4)

    def forbidden(*a, **k):
        raise AssertionError("ANN producer called when disabled")

    monkeypatch.setattr(m, "execute_tower_boq", forbidden)
    second = MonteCarloEngine(cfg, seed=5).run(n_trials=4)
    assert first.trials == second.trials
    assert "ann_c_synthetic_trials" not in second.metadata


@pytest.mark.parametrize(
    "kind",
    ["fixture", "hash", "scope", "range", "nominal", "approval", "marker", "crn"],
)
def test_refuses_bad_plan(cfg, kind):
    p = plan(cfg)
    if kind == "fixture":
        p = replace(p, fixture_sha256="0" * 64)
    elif kind == "hash":
        p = replace(p, base_config_sha256="0" * 64)
    elif kind == "scope":
        p = replace(p, section_id="wrong")
    elif kind == "range":
        p = replace(p, bounds=((1.1, 0.9), *p.bounds[1:]))
    elif kind == "nominal":
        p = replace(p, bounds=((1.1, 1.2), *p.bounds[1:]))
    elif kind == "approval":
        p = replace(
            p,
            base_tower=replace(
                p.base_tower,
                approval=replace(p.base_tower.approval, line_sha256="0" * 64),
            ),
        )
    elif kind == "marker":
        cfg[m.DRIVER] = {}
        with pytest.raises(ValueError):
            MonteCarloEngine(cfg)
        return
    else:
        with pytest.raises(ValueError):
            MonteCarloEngine(cfg, ann_tower_plan=p, common_random_numbers=False)
        return
    with pytest.raises(ValueError):
        MonteCarloEngine(cfg, ann_tower_plan=p)


def test_refuses_unexpected_draw(cfg):
    p = plan(cfg)
    base = m.prepare_tower_mc_base(cfg, p)
    with pytest.raises(ValueError, match="unexpected"):
        m.project_tower_mc_trial(base, {"project": {"capacity_mw": 150}}, p)
    with pytest.raises(ValueError, match="outside"):
        m.project_tower_mc_trial(base, {m.DRIVER: {"mass_multiplier": 1.2}}, p)


def test_producer_failure_is_not_toy(cfg, monkeypatch):
    engine = MonteCarloEngine(cfg, ann_tower_plan=plan(cfg))

    def fail(*a, **k):
        raise ValueError("injected producer refusal")

    monkeypatch.setattr(m, "execute_tower_boq", fail)
    with pytest.raises(RuntimeError, match="fallback is disabled"):
        engine.run(n_trials=2)
