"""Native, paired nine-package MC integration against pinned synthetic inputs."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from analytics.contracts import ann_c_multi_mc as m
from analytics.mc.engine import MonteCarloEngine, run_monte_carlo_analysis
from tests.analytics.test_ann_c_multi_pipeline_2249 import request
from tests.contracts import test_ann_c_service_opex_2226 as sf


@pytest.fixture
def cfg():
    return yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )


def plan(cfg, variant=False):
    r = replace(
        request(cfg, variant, True),
        wind_service=sf.request(sf.fixture(8)),
        replaced_wind_opex_usd=132000,
    )
    return m.SyntheticMultiMcPlan(r, ((0.9, 1.1),) * 9)


def run(cfg, p, n=8, seed=2249):
    return run_monte_carlo_analysis(
        base_config=cfg, n_trials=n, seed=seed, ann_multi_plan=p
    )


def test_native_paired_trials_and_replay(cfg):
    original = deepcopy(cfg)
    a = run(cfg, plan(cfg))
    b = run(cfg, plan(cfg, True))
    c = run(cfg, plan(cfg))
    assert a.trials == c.trials
    ar = a.metadata["ann_c_synthetic_trials"]
    br = b.metadata["ann_c_synthetic_trials"]

    def numerical_receipts(rows):
        copied = deepcopy(rows)
        for row in copied:
            # The actual manifest carries its wall-clock execution timestamp.
            row["evaluated_receipt"]["run_manifest"].pop("generated_at")
        return copied

    assert numerical_receipts(ar) == numerical_receipts(
        c.metadata["ann_c_synthetic_trials"]
    )
    assert len(ar) == len(br) == 8 and cfg == original
    for res in (a, b, c):
        assert (
            res.metadata["toy_fallback_count"]
            == res.metadata["evaluation_exception_count"]
            == 0
        )
        assert not res.metadata["dead_param_names"]
    for index, (x, y) in enumerate(zip(ar, br, strict=True)):
        assert (
            x["trial_index"] == y["trial_index"] == index and x["sample"] == y["sample"]
        )
        d = {k: Decimal(v) for k, v in x["realized_rate_multipliers"].items()}
        assert len(d) == 9
        delta = float(30000 * d["tower"] + 5000 * d["civil"] + 13200 * d["electrical"])
        for z, variant in ((x, False), (y, True)):
            r = z["evaluated_receipt"]
            assert r["finance_eligible"] is False
            oracle = Decimal(120000000 - 615840) + sum(
                (
                    Decimal(180000 if variant else 150000) * d["tower"],
                    Decimal(9000) * d["logistics"],
                    Decimal(50640 if variant else 45640) * d["civil"],
                    Decimal(19200) * d["erection"],
                    Decimal(405200 if variant else 392000) * d["electrical"],
                    Decimal(1960000) * d["bess"],
                )
            )
            assert r["pre_levy_capex_usd"] == pytest.approx(
                float(oracle), abs=1e-5, rel=0
            )
            assert r["annual_opex_usd"] == pytest.approx(
                float(
                    Decimal(10000000 - 132000)
                    + Decimal(132000) * (d["wind_service"] + d["bess_service"])
                ),
                abs=1e-5,
                rel=0,
            )
            assert z["debt_usd"] == pytest.approx(float(oracle) * 0.75, abs=1e-5, rel=0)
            assert len(r["producer_receipts"]) == 9
            assert r["run_manifest"]["validation_mode"] == "strict"
        assert y["debt_usd"] - x["debt_usd"] == pytest.approx(
            0.75 * delta, abs=1e-5, rel=0
        )
        assert b.trials["project_npv"][index] < a.trials["project_npv"][index]
        ax = {
            r["package"]: r["register_sha256"]
            for r in x["evaluated_receipt"]["producer_receipts"]
        }
        bx = {
            r["package"]: r["register_sha256"]
            for r in y["evaluated_receipt"]["producer_receipts"]
        }
        assert {k for k in ax if ax[k] != bx[k]} == {1, 3, 5}


@pytest.mark.parametrize(
    "kind",
    [
        "bounds",
        "fixture",
        "missing_bess",
        "missing_wind",
        "approval",
        "marker",
        "crn",
        "extra_override",
        "outside",
        "bool_draw",
        "changed_base",
    ],
)
def test_refusals(cfg, kind):
    p = plan(cfg)
    if kind == "bounds":
        p = replace(p, bounds=((0.8, 1.1),) * 9)
    elif kind == "fixture":
        p = replace(p, request=replace(p.request, base_config_sha256="0" * 64))
    elif kind == "missing_bess":
        p = replace(p, request=replace(p.request, bess=None))
    elif kind == "missing_wind":
        p = replace(p, request=replace(p.request, wind_service=None))
    elif kind == "approval":
        p = replace(
            p,
            request=replace(
                p.request,
                tower=replace(
                    p.request.tower,
                    approval=replace(p.request.tower.approval, line_sha256="0" * 64),
                ),
            ),
        )
    elif kind == "marker":
        cfg[m.DRIVER] = {}
    elif kind in ("extra_override", "outside", "bool_draw", "changed_base"):
        base = m.prepare_multi_mc_base(cfg, p)
        ov = (
            {"project": {"capacity_mw": 150}}
            if kind == "extra_override"
            else {m.DRIVER: {"tower": True if kind == "bool_draw" else 2.0}}
        )
        if kind == "changed_base":
            base["project"]["capacity_mw"] = 150
            ov = {}
        with pytest.raises(ValueError):
            m.project_multi_mc_trial(base, ov, p)
        return
    with pytest.raises(ValueError):
        MonteCarloEngine(cfg, ann_multi_plan=p, common_random_numbers=kind != "crn")


def test_default_off(cfg, monkeypatch):
    cfg["monte_carlo"] = {
        "parameters": [{"name": "project.capacity_factor_pct", "low": 40, "high": 50}]
    }
    first = MonteCarloEngine(cfg, seed=5).run(n_trials=4)

    def forbidden(*a, **k):
        raise AssertionError("multi producer executed while off")

    monkeypatch.setattr(m, "prepare_multi_mc_base", forbidden)
    second = MonteCarloEngine(cfg, seed=5).run(n_trials=4)
    assert (
        first.trials == second.trials
        and "ann_c_synthetic_trials" not in second.metadata
    )
