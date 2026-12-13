"""Actual all-package canonical MC, derived funding and SPV identities."""

from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
import yaml

from analytics.contracts.ann_c_group_cash import GroupCashScope
from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan
from analytics.contracts.ann_c_vat_bridge import VatBridgeTerms
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.mc.report_population import cohort_content_id
from analytics.run_manifest import config_sha256
from tests.analytics.test_ann_c_joint_pipeline_2249 import joint_request


def case():
    cfg = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )
    r = joint_request(cfg, balanced=True, broad=True)
    terms = VatBridgeTerms(
        "event",
        date(2030, 1, 1),
        date(2031, 1, 1),
        Fraction(1, 10),
        "synthetic explicit bridge terms",
    )
    scope = GroupCashScope(2030, 2030, 2030, 0.1, 0.12, (("event", Fraction(309)),))
    return cfg, SyntheticJointMcPlan(
        replace(
            r,
            contemporaneous_vat_recovery=False,
            vat_bridge_terms=(terms,),
            group_cash_scope=scope,
        ),
        ((0.9, 1.1),) * 9,
    )


def test_joint_mc_population_and_exact_replay():
    cfg, p = case()
    original = deepcopy(cfg)
    a = run_monte_carlo_analysis(
        base_config=cfg, n_trials=8, seed=2249, ann_joint_plan=p
    )
    b = run_monte_carlo_analysis(
        base_config=cfg, n_trials=8, seed=2249, ann_joint_plan=p
    )
    assert (
        cfg == original
        and a.trials == b.trials
        and cohort_content_id(a) == cohort_content_id(b)
    )
    assert a.iterations == b.iterations == 8
    assert (
        a.metadata["toy_fallback_count"]
        == a.metadata["evaluation_exception_count"]
        == 0
    )
    assert not a.metadata["dead_param_names"]
    ar = deepcopy(a.metadata["ann_c_synthetic_trials"])
    br = deepcopy(b.metadata["ann_c_synthetic_trials"])
    for i, (x, y) in enumerate(zip(ar, br, strict=True)):
        assert x["trial_index"] == y["trial_index"] == i and x["package_ids"] == tuple(
            range(1, 16)
        )
        assert (
            x["finance_eligible"] is False
            and x["plant_project_npv_usd"] == a.trials["project_npv"][i]
        )
        assert x["input_binding_sha256"] == config_sha256(x["input_binding"])
        assert (
            len(x["input_binding"]["plant"]["producer_receipts"]) == 9
            and len(x["input_binding"]["broad_risk"]["rows"]) == 21
        )
        f = x["funding"]
        assert f["uses_cents"] == f["senior_debt_cents"] + f["equity_cents"] and f[
            "gross_capex_cents"
        ] == round(x["plant_capex_usd"] * 100)
        assert f["idc_cents"] == sum(v for _, v in f["idc_by_year_cents"])
        spv = x["spv"]
        multiplier = Decimal(x["realized_rate_multipliers"]["bess"])
        assert (
            spv["external_cash_minor"]
            == int(Decimal(190000000) * multiplier)
            == spv["group_net_cash_minor"]
        )
        assert (
            spv["eliminated_internal_paid_minor"]
            == spv["eliminated_internal_received_minor"]
            == int(Decimal(114000000) * multiplier)
        )
        assert (
            x["vat_bridge"]["total_draw_lkr"] == 34830
            and x["vat_bridge"]["total_interest_lkr"] == 3483
        )
        assert x["input_binding"]["transmission"]["finance"][
            "project_cashflows_usd"
        ] == (-960, 0, 530, 530)
        for z in (x, y):
            z["plant_run_manifest"].pop("generated_at")
    assert ar == br and len({x["funding"]["register_sha256"] for x in ar}) == 8
    assert len({x["spv"]["scope"]["register_sha256"] for x in ar}) > 1


@pytest.mark.parametrize(
    "kind",
    ["missing_group", "missing_risk", "rounding", "bounds", "preexisting_marker"],
)
def test_joint_mc_refuses_unqualified_plan(kind):
    cfg, p = case()
    if kind == "missing_group":
        p = replace(p, request=replace(p.request, group_cash_scope=None))
    elif kind == "missing_risk":
        p = replace(p, request=replace(p.request, broad_risk_scope=None))
    elif kind == "rounding":
        p = replace(p, request=replace(p.request, balanced_funding_rounding=False))
    elif kind == "bounds":
        p = replace(p, bounds=((0.8, 1.1),) * 9)
    else:
        cfg["ann_c_joint_mc_fixture"] = "forged"
    with pytest.raises(ValueError):
        run_monte_carlo_analysis(base_config=cfg, n_trials=2, ann_joint_plan=p)
