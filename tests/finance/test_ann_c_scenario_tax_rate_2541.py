"""ANN-C accounts take the corporate tax rate from the scenario YAML (#2541).

Owner, 17 Dec 2026: the 30% Sri Lanka corporate rate must not be hardcoded in the
books; it must come from the scenario's ``tax.corporate_tax_rate``.
"""

from copy import deepcopy
from dataclasses import replace
from fractions import Fraction as F

import pytest

from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from finance.ann_c_accounting_fixture import project_ann_c_books, scenario_tax_rate
from finance.ann_c_accounting_risk import SyntheticAccountingStress, stress_schedules
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.fixture(scope="module")
def joint():
    cfg, p = case()
    return execute_joint_ann(cfg, p.request)


def test_books_and_stress_use_the_scenario_rate(joint):
    assert joint["plant_scenario_result"]["config"]["tax"]["corporate_tax_rate"] == 0.24
    books = project_ann_c_books(joint)
    assert books["statutory_tax_rate"] == "6/25"
    assert "24% (scenario tax.corporate_tax_rate)" in books["book_policy"]["tax"]
    s = stress_schedules(books, SyntheticAccountingStress())
    assert F(s["terms"]["tax_rate"]) == F(24, 100)
    # A stated rate equal to the scenario's is accepted and records the same terms.
    same = stress_schedules(
        books, replace(SyntheticAccountingStress(), tax_rate=F(6, 25))
    )
    assert same["terms"] == s["terms"]


def test_a_different_stated_rate_is_refused(joint):
    books = project_ann_c_books(joint)
    with pytest.raises(ValueError, match="scenario's tax.corporate_tax_rate"):
        stress_schedules(books, replace(SyntheticAccountingStress(), tax_rate=F(3, 10)))


def test_rate_must_match_the_plant_run(joint):
    # A config rate the plant rows were not taxed at is refused, not booked.
    bad = deepcopy(joint)
    bad["plant_scenario_result"]["config"]["tax"]["corporate_tax_rate"] = 0.30
    with pytest.raises(ValueError, match="disagrees with the plant run"):
        project_ann_c_books(bad)


@pytest.mark.parametrize("raw", [None, True, "x", 0, 1, 1.2])
def test_missing_or_bad_scenario_rate_is_refused(joint, raw):
    bad = deepcopy(joint)
    tax = bad["plant_scenario_result"]["config"]["tax"]
    if raw is None:
        del tax["corporate_tax_rate"]
    else:
        tax["corporate_tax_rate"] = raw
    with pytest.raises(ValueError, match="corporate_tax_rate"):
        scenario_tax_rate(bad)
