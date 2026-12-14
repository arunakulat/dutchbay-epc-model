"""Prospective impairment and exact supplemental tax/finance feedback."""

from copy import deepcopy
from dataclasses import replace
from fractions import Fraction

import pytest

from analytics.contracts.ann_c_group_cash import GroupCashScope, group_cash_projection
from analytics.contracts.ann_c_joint_mc import _digest
from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.mc.report_population import cohort_content_id
from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_fixture import project_ann_c_books
from finance.ann_c_accounting_risk import SyntheticAccountingStress, stress_schedules
from finance.ann_c_accounting_stress_books import consolidated_stress_books
from finance.ann_c_impairment_lifecycle import impairment_lifecycle
from finance.ann_c_lifecycle_books import lifecycle_books
from finance.ann_c_tax_finance_feedback import senior_eir, tax_finance_feedback
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.fixture(scope="module")
def subject():
    cfg, p = case()
    j = execute_joint_ann(cfg, p.request)
    b = lifecycle_books(j)
    s = stress_schedules(project_ann_c_books(j), SyntheticAccountingStress())
    return j, b, s, consolidated_stress_books(b, s)


def test_prospective_impairment(subject):
    _, b, s, _ = subject
    before = deepcopy(b)
    r = impairment_lifecycle(b, s)
    assert b == before
    assert (
        sum(r["impairment_allocation_cents"].values()) == s["impairment"]["loss_cents"]
    )
    assert r["impairment_years"][-1]["remaining_loss_cents"] == 1545000
    rows = r["impairment_years"]
    assert (
        sum(
            x["depreciation_reduction_cents"] + x["disposal_loss_reduction_cents"]
            for x in rows
        )
        + rows[-1]["remaining_loss_cents"]
        == s["impairment"]["loss_cents"]
    )
    assert rows[4]["disposal_loss_reduction_cents"] == 1346969614
    assert rows[-1]["unrecognized_dta_cents"] == 463500
    assert len(r["years"]) == 22
    for x, y in zip(b["years"], r["years"], strict=True):
        assert y["group"]["balance_sheet"]["balance_check_cents"] == 0
        assert (
            x["group"]["balance_sheet"]["current_assets"]["cash"]
            == y["group"]["balance_sheet"]["current_assets"]["cash"]
        )


def test_tax_and_finance_feedback(subject):
    j, b, s, scenario = subject
    f = tax_finance_feedback(j, b, scenario, s)
    t = f["books"]["incremental_tax_rows"]
    m = f["metrics"]
    assert f["senior_eir"]["effective_rate"] == pytest.approx(0.07, abs=1e-9)
    assert len(f["senior_eir"]["periods"]) == 17
    assert all(x["current_tax_saving_cents"] == 0 for x in t[:10])
    assert t[-1]["current_tax_saving_cents"] == 9930000000
    assert t[-1]["incremental_dta_cents"] == t[-1]["incremental_dtl_cents"] == 0
    assert sum(x["current_tax_saving_cents"] for x in t) == 10200000000
    for _a, z in zip(scenario["years"], f["books"]["years"], strict=True):
        assert z["group"]["balance_sheet"]["balance_check_cents"] == 0
    assert (
        f["books"]["years"][-1]["group"]["balance_sheet"]["current_assets"]["cash"]
        - scenario["years"][-1]["group"]["balance_sheet"]["current_assets"]["cash"]
        == 10200000000
    )
    assert m["project_npv_usd"] == pytest.approx(115545609.69940981)
    assert m["equity_npv_usd"] == pytest.approx(107264647.40884565)
    assert m["min_combined_cash_service_coverage"] == pytest.approx(1.7875269350407765)


def test_refuse_tampered_finance(subject):
    j, b, s, scenario = subject
    j = deepcopy(j)
    j["plant_annual_rows"][0]["tax_lkr"] += 1
    with pytest.raises(ValueError, match="annual source"):
        tax_finance_feedback(j, b, scenario, s)


def test_canonical_paired_feedback():
    cfg, p = case()
    p = replace(
        p, accounting_stress=SyntheticAccountingStress(), accounting_feedback=True
    )
    a = run_monte_carlo_analysis(
        base_config=cfg, n_trials=4, seed=2249, ann_joint_plan=p
    )
    b = run_monte_carlo_analysis(
        base_config=cfg, n_trials=4, seed=2249, ann_joint_plan=p
    )
    assert a.trials == b.trials and cohort_content_id(a) == cohort_content_id(b)
    assert (
        a.metadata["toy_fallback_count"]
        == a.metadata["evaluation_exception_count"]
        == 0
    )
    for x, y in zip(
        a.metadata["ann_c_synthetic_trials"],
        b.metadata["ann_c_synthetic_trials"],
        strict=True,
    ):
        f = x["accounting"]["feedback"]
        assert f == y["accounting"]["feedback"]
        assert len(f["tax_statements"]) == len(f["impairment_statements"]) == 22
        assert all(
            z["balance_sheet"]["balance_check_cents"]
            == z["cashflow"]["difference_cents"]
            == 0
            for z in f["tax_statements"] + f["impairment_statements"]
        )
        assert f["metrics"]["project_npv_delta_usd"] < 0


def test_refuse_tampered_impairment_and_stress_replay(subject):
    _, b, s, _ = subject
    for mut in (
        lambda x: x["impairment"].__setitem__("loss_cents", 100),
        lambda x: x.__setitem__("terms_sha256", "0" * 64),
        lambda x: x.__setitem__("synthetic_only", False),
    ):
        bad_s = deepcopy(s)
        mut(bad_s)
        with pytest.raises(ValueError):
            impairment_lifecycle(b, bad_s)
    bad_b = deepcopy(b)
    bad_s = deepcopy(s)
    bad_b["initial_ledger_sha256"] = bad_s["source_ledger_sha256"] = "a" * 64
    with pytest.raises(ValueError):
        impairment_lifecycle(bad_b, bad_s)

    bad_b2 = deepcopy(b)
    bad_b2["component_rows"][0]["tax_base_cents"] += 10_000_000_000
    with pytest.raises(ValueError, match="component tax base"):
        impairment_lifecycle(bad_b2, s)

    bad_b3 = deepcopy(b)
    bad_b3["component_rows"][4]["retired_cents"]["cells"] //= 2
    with pytest.raises(ValueError, match="component retired"):
        impairment_lifecycle(bad_b3, s)

    bad_b4 = deepcopy(b)
    bad_b4["component_rows"][1]["carrying_cents"]["wind"] += 100_000_000
    bad_b4["component_rows"][1]["carrying_cents"]["bess_other"] -= 100_000_000
    with pytest.raises(ValueError, match="component carrying/depreciation"):
        impairment_lifecycle(bad_b4, s)

    bad_b5 = deepcopy(b)
    for row in bad_b5["component_rows"]:
        row["carrying_cents"]["land"] -= 30_000_000
        row["carrying_cents"]["wind"] += 30_000_000
    with pytest.raises(ValueError, match="component land/terminal"):
        impairment_lifecycle(bad_b5, s)

    bad_b6 = deepcopy(b)
    bad_b6["component_rows"][-1]["tax_base_cents"] += 10_000_000
    with pytest.raises(ValueError, match="component tax base"):
        impairment_lifecycle(bad_b6, s)


def test_refuse_tampered_feedback_and_senior_eir(subject):
    j, b, s, scenario = subject

    bad_s = deepcopy(s)
    bad_s["rows"][9]["lease_closing_cents"] = 0
    with pytest.raises(ValueError):
        tax_finance_feedback(j, b, scenario, bad_s)

    bad_s2 = deepcopy(s)
    bad_s2["finance_eligible"] = True
    bad_s2["schema"] = "wrong"
    with pytest.raises(ValueError):
        tax_finance_feedback(j, b, scenario, bad_s2)

    bad_s3 = deepcopy(s)
    bad_s3["source_binding_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        tax_finance_feedback(j, b, scenario, bad_s3)

    with pytest.raises(ValueError):
        tax_finance_feedback(j, scenario, scenario, s)

    bad_j = deepcopy(j)
    bad_j["group_cash_projection"]["finance_eligible"] = True
    bad_j["group_cash_projection"]["schema"] = "wrong"
    with pytest.raises(ValueError):
        tax_finance_feedback(bad_j, b, scenario, s)

    bad_j2 = deepcopy(j)
    bad_j2["plant_annual_rows"][19]["tax_lkr"] += 1_000_000
    bad_j2["plant_annual_rows_sha256"] = config_sha256(
        {"rows": bad_j2["plant_annual_rows"]}
    )
    with pytest.raises(ValueError, match="base tax"):
        tax_finance_feedback(bad_j2, b, scenario, s)

    bad_j3 = deepcopy(j)
    bad_j3["funding"]["senior_debt_cents"] += 2
    with pytest.raises(ValueError, match="principal"):
        senior_eir(bad_j3)

    other_s = stress_schedules(
        project_ann_c_books(j),
        SyntheticAccountingStress(annual_additional_lease_lkr=50_000_000),
    )
    bad_scen = consolidated_stress_books(b, other_s)
    bad_scen["stress_terms_sha256"] = s["terms_sha256"]
    with pytest.raises(ValueError, match="matched accounting feedback"):
        tax_finance_feedback(j, b, bad_scen, s)

    for mut_fn in (
        lambda x: x["plant_annual_rows"][0].__setitem__("tax_lkr", 999_999_999.0),
        lambda x: x["plant_annual_rows"][15].__setitem__("cfads_usd", 1.0),
        lambda x: x["plant_annual_rows"][10].__setitem__("fx_rate", 999.0),
        lambda x: (
            x["plant_annual_rows"][10].__setitem__(
                "opex_usd", x["plant_annual_rows"][10]["opex_usd"] / 2.0
            ),
            x["plant_annual_rows"][10].__setitem__(
                "fx_rate", x["plant_annual_rows"][10]["fx_rate"] * 2.0
            ),
        ),
        lambda x: x["plant_annual_rows"][15].__setitem__("debt_service_total", 1.0),
    ):
        bad_j4 = deepcopy(j)
        mut_fn(bad_j4)
        bad_j4["plant_annual_rows_sha256"] = config_sha256(
            {"rows": bad_j4["plant_annual_rows"]}
        )
        with pytest.raises(ValueError):
            tax_finance_feedback(bad_j4, b, scenario, s)

    bad_j5 = deepcopy(j)
    bad_j5["group_cash_projection"]["rows"][0]["group_project_cash_usd"] += 1_000_000.0
    bad_j5["group_cash_projection"]["common_rate_project_npv_usd"] += 1_000_000.0
    with pytest.raises(ValueError, match="group cash projection"):
        tax_finance_feedback(bad_j5, b, scenario, s)

    for mut_gcp in (
        lambda g: (
            g["rows"][0].__setitem__(
                "plant_project_cash_usd", g["rows"][0]["plant_project_cash_usd"] + 1e6
            ),
            g["rows"][0].__setitem__(
                "group_project_cash_usd", g["rows"][0]["group_project_cash_usd"] + 1e6
            ),
            g.__setitem__(
                "common_rate_project_npv_usd", g["common_rate_project_npv_usd"] + 1e6
            ),
        ),
        lambda g: (
            g["rows"][0].__setitem__(
                "plant_equity_cash_usd", g["rows"][0]["plant_equity_cash_usd"] + 1e6
            ),
            g["rows"][0].__setitem__(
                "group_equity_cash_usd", g["rows"][0]["group_equity_cash_usd"] + 1e6
            ),
            g.__setitem__(
                "common_rate_equity_npv_usd", g["common_rate_equity_npv_usd"] + 1e6
            ),
        ),
        lambda g: (
            g["rows"][10].__setitem__("transmission_project_cash_usd", 5_000_000.0),
            g["rows"][10].__setitem__(
                "group_project_cash_usd", g["rows"][10]["group_project_cash_usd"] + 5e6
            ),
            g.__setitem__(
                "common_rate_project_npv_usd",
                g["common_rate_project_npv_usd"] + 5e6 / 1.1**10,
            ),
        ),
        lambda g: (
            g["rows"][5].__setitem__("vat_bridge_interest_cash_usd", 500_000.0),
            g["rows"][5].__setitem__(
                "group_equity_cash_usd", g["rows"][5]["group_equity_cash_usd"] + 5e5
            ),
            g.__setitem__(
                "common_rate_equity_npv_usd",
                g["common_rate_equity_npv_usd"] + 5e5 / 1.12**5,
            ),
        ),
    ):
        bad_gcp = deepcopy(j)
        mut_gcp(bad_gcp["group_cash_projection"])
        with pytest.raises(ValueError):
            tax_finance_feedback(bad_gcp, b, scenario, s)

    bad_c5 = deepcopy(j)
    bad_c5["plant_annual_rows"][18]["opex_usd"] /= 2.0
    bad_c5["plant_annual_rows"][18]["cfads_usd"] /= 2.0
    bad_c5["plant_annual_rows"][18]["fx_rate"] *= 2.0
    bad_c5["plant_annual_rows_sha256"] = config_sha256(
        {"rows": bad_c5["plant_annual_rows"]}
    )
    bad_c5["group_cash_projection"]["rows"][21]["plant_project_cash_usd"] = bad_c5[
        "plant_annual_rows"
    ][18]["cfads_usd"]
    with pytest.raises(ValueError, match="fx_rate schedule"):
        tax_finance_feedback(bad_c5, b, scenario, s)

    alt_j = deepcopy(j)
    alt_scope = GroupCashScope(
        2030, 2030, 2030, 0.08, 0.11, (("event", Fraction(309)),)
    )
    alt_j["group_cash_projection"] = group_cash_projection(alt_j, alt_scope)
    alt_res = tax_finance_feedback(alt_j, b, scenario, s)
    assert alt_res["metrics"]["project_npv_usd"] > 115545609.69940981

    for missing_key in ("plant_equity_distribution", "transmission_finance"):
        bad_miss = deepcopy(j)
        bad_miss.pop(missing_key)
        with pytest.raises(KeyError):
            tax_finance_feedback(bad_miss, b, scenario, s)

    bad_vat = deepcopy(j)
    bad_vat["group_cash_projection"]["rows"][1]["vat_bridge_interest_cash_usd"] -= 5e6
    bad_vat["group_cash_projection"]["rows"][1]["group_equity_cash_usd"] -= 5e6
    bad_vat["group_cash_projection"]["common_rate_equity_npv_usd"] -= 5e6 / 1.12
    with pytest.raises(ValueError, match="VAT bridge"):
        tax_finance_feedback(bad_vat, b, scenario, s)

    bad_ped = deepcopy(j)
    bad_ped["plant_equity_distribution"]["equity_cashflows_usd"][5] += 1e6
    bad_ped["group_cash_projection"]["rows"][5]["plant_equity_cash_usd"] += 1e6
    bad_ped["group_cash_projection"]["rows"][5]["group_equity_cash_usd"] += 1e6
    bad_ped["group_cash_projection"]["common_rate_equity_npv_usd"] += 1e6 / 1.12**5
    with pytest.raises(ValueError, match="equity distribution parity"):
        tax_finance_feedback(bad_ped, b, scenario, s)

    bad_eq_f = deepcopy(j)
    bad_eq_f["funding"]["equity_cents"] -= 100_000_000
    with pytest.raises(ValueError, match="funding parity"):
        tax_finance_feedback(bad_eq_f, b, scenario, s)

    bad_tx_f = deepcopy(j)
    bad_tx_f["transmission_finance"]["project_cashflows_usd"] = (
        bad_tx_f["transmission_finance"]["project_cashflows_usd"][0] + 1e6,
        *bad_tx_f["transmission_finance"]["project_cashflows_usd"][1:],
    )
    with pytest.raises(ValueError, match="transmission construction parity"):
        tax_finance_feedback(bad_tx_f, b, scenario, s)

    bad_tx_op = deepcopy(j)
    bad_tx_op["transmission_finance"]["project_cashflows_usd"] = (
        *bad_tx_op["transmission_finance"]["project_cashflows_usd"][:2],
        bad_tx_op["transmission_finance"]["project_cashflows_usd"][2] + 50_000_000.0,
        bad_tx_op["transmission_finance"]["project_cashflows_usd"][3],
    )
    bad_tx_op["group_cash_projection"]["rows"][2][
        "transmission_project_cash_usd"
    ] += 50_000_000.0
    bad_tx_op["group_cash_projection"]["rows"][2][
        "group_project_cash_usd"
    ] += 50_000_000.0
    bad_tx_op["group_cash_projection"]["common_rate_project_npv_usd"] += (
        50_000_000.0 / 1.1**2
    )
    with pytest.raises(ValueError, match="transmission operating parity"):
        tax_finance_feedback(bad_tx_op, b, scenario, s)

    bad_dsra = deepcopy(j)
    for row_idx, ad in enumerate(
        bad_dsra["plant_equity_distribution"]["annual_distributions"]
    ):
        delta = ad["reserve_balance_usd"]
        if delta:
            ad["reserve_balance_usd"] = 0.0
            ad["equity_distribution_usd"] += delta if row_idx == 0 else 0.0
    with pytest.raises(ValueError, match="equity distribution parity"):
        tax_finance_feedback(bad_dsra, b, scenario, s)

    bad_cfads_pl = deepcopy(j)
    r18 = bad_cfads_pl["plant_annual_rows"][18]
    r18["cfads_usd"] += 20_000_000.0
    r18["cfads_coverage_usd"] += 20_000_000.0
    r18["cf_after_debt"] += 20_000_000.0
    r18["cfads_final_lkr"] += 20_000_000.0 * r18["fx_rate"]
    bad_cfads_pl["plant_annual_rows_sha256"] = config_sha256(
        {"rows": bad_cfads_pl["plant_annual_rows"]}
    )
    with pytest.raises(ValueError):
        tax_finance_feedback(bad_cfads_pl, b, scenario, s)

    bad_prin = deepcopy(j)
    bad_prin["plant_debt_result"]["debt_schedules"]["USD"] = [
        (i_amt, p_amt / 2.0, i_amt + p_amt / 2.0)
        for i_amt, p_amt, _ in bad_prin["plant_debt_result"]["debt_schedules"]["USD"]
    ]
    bad_prin["plant_debt_result_sha256"] = config_sha256(
        {"debt": bad_prin["plant_debt_result"]}
    )
    with pytest.raises(ValueError, match="principal parity"):
        tax_finance_feedback(bad_prin, b, scenario, s)

    import json as _json
    from hashlib import sha256 as _sha256

    bad_ser = deepcopy(j)
    debt_raw = bad_ser.pop("plant_debt_result")
    bad_ser["debt_payload_json"] = _json.dumps(
        {"debt": debt_raw}, sort_keys=True, default=str
    )
    bad_ser["plant_debt_result_sha256"] = _sha256(
        bad_ser["debt_payload_json"].encode("utf-8")
    ).hexdigest()
    bad_ser["plant_annual_rows"][0]["cfads_coverage_usd"] += 10_000_000.0
    bad_ser["plant_annual_rows_sha256"] = config_sha256(
        {"rows": bad_ser["plant_annual_rows"]}
    )
    bad_ser["plant_equity_distribution"]["annual_distributions"][0][
        "cf_pre_debt_usd"
    ] += 10_000_000.0
    bad_ser["plant_equity_distribution"]["annual_distributions"][0][
        "cf_after_debt_usd"
    ] += 10_000_000.0
    bad_ser["plant_equity_distribution"]["annual_distributions"][0][
        "equity_distribution_usd"
    ] += 10_000_000.0
    bad_ser["plant_equity_distribution"]["equity_cashflows_usd"][3] += 10_000_000.0
    bad_ser["group_cash_projection"]["rows"][3]["plant_equity_cash_usd"] += 10_000_000.0
    bad_ser["group_cash_projection"]["rows"][3]["group_equity_cash_usd"] += 10_000_000.0
    bad_ser["group_cash_projection"]["common_rate_equity_npv_usd"] += (
        10_000_000.0 / 1.12**3
    )
    with pytest.raises(ValueError, match="DSCR mismatch"):
        tax_finance_feedback(bad_ser, b, scenario, s)


def test_driver_responsiveness_and_non_interference(subject):
    j, b, s, _ = subject
    from finance.ann_c_accounting_fixture import project_ann_c_books

    higher_rec = stress_schedules(
        project_ann_c_books(j),
        SyntheticAccountingStress(cgu_viu_fraction=Fraction(97, 100)),
    )
    r_base = impairment_lifecycle(b, s)
    r_high = impairment_lifecycle(b, higher_rec)
    assert (
        r_high["impairment_years"][-1]["remaining_loss_cents"]
        < r_base["impairment_years"][-1]["remaining_loss_cents"]
    )

    cfg, p = case()
    p_off = replace(
        p, accounting_stress=SyntheticAccountingStress(), accounting_feedback=False
    )
    p_on = replace(
        p, accounting_stress=SyntheticAccountingStress(), accounting_feedback=True
    )
    assert _digest(p_off) != _digest(p_on)
    mc_off = run_monte_carlo_analysis(
        base_config=cfg, n_trials=2, seed=2249, ann_joint_plan=p_off
    )
    mc_on = run_monte_carlo_analysis(
        base_config=cfg, n_trials=2, seed=2249, ann_joint_plan=p_on
    )
    assert mc_off.trials == mc_on.trials
    assert cohort_content_id(mc_off) == cohort_content_id(mc_on)
