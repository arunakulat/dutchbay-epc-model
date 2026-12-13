"""Balanced presentation must not conceal raw funding tampering."""

from copy import deepcopy

import pytest

from analytics.contracts.ann_c_funding_rounding import balanced_funding_view
from tests.contracts.test_ann_c_financing_preview_2226 import case as funding_case


def test_balanced_default_exact_fixture():
    _, _, _, _, core, plan = funding_case.__wrapped__()
    a, b = deepcopy(core), deepcopy(plan)
    c, p, r = balanced_funding_view(core, plan, gross_cents=100000, fee_cents=2000)
    assert core == a and plan == b
    assert r["period_allocation_cents"] == [3000, 6300] and not any(
        r["presentation_residuals_cents"].values()
    )
    assert (
        c["principal_after_idc"]["USD"] == 693
        and p["funding"]["sources_and_uses"]["sources_total_usd"] == 1093
    )


@pytest.mark.parametrize(
    "kind",
    ["period", "principal", "total", "disclosure", "foreign", "fee", "reserve", "bool"],
)
def test_balanced_rounding_refuses_real_mismatch(kind):
    _, _, _, _, core, plan = funding_case.__wrapped__()
    if kind == "period":
        core["idc_schedule"]["USD"][0] += 0.01
    elif kind == "principal":
        core["principal_after_idc"]["USD"] += 0.01
    elif kind == "total":
        plan["total_idc"] += 0.01
    elif kind == "disclosure":
        plan["funding"]["sources_and_uses"]["sources"]["senior_debt_usd"] += 0.01
    elif kind == "foreign":
        core["idc_schedule"]["LKR"][0] = 0.001
    elif kind == "fee":
        plan["funding"]["financing_fees_in_capex_usd"] += 0.01
    elif kind == "reserve":
        plan["funding"]["fund_at_close"] = True
    else:
        core["debt_total"] = True
    with pytest.raises(ValueError):
        balanced_funding_view(core, plan, gross_cents=100000, fee_cents=2000)
