"""The wizard and the reports say which tax rules of a country are left out (#3061)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from openpyxl import Workbook, load_workbook

from app.api.main import _add_tax_rules_sheet
from app.models.inputs import south_asia_countries
from app.models.new_scenario import new_scenario_form
from app.services.tax_rules_left_out import (
    _years_ahead,
    tax_rules_heading,
    tax_rules_left_out,
    tax_rules_left_out_of,
)

REPO = Path(__file__).resolve().parents[2]
_LIMIT = "Limit on interest deductions"
_WRITE_OFF = "Depreciation: the law writes off"


def _reference(country: str) -> Any:
    path = REPO / "config" / "tax_regimes" / f"{country.lower()}_reference_v1.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))["parametric_rules"]


@pytest.mark.parametrize("country", [c for c in south_asia_countries() if c != "LK"])
def test_the_form_says_what_the_countrys_tax_reference_adds(country: str) -> None:
    shown = " ".join(new_scenario_form(country, "hybrid").left_out)
    rules = _reference(country)
    assert (_LIMIT + ": loan interest" in shown) == (
        rules["ebitda_interest_cap_fraction"] is not None
    )
    assert (_WRITE_OFF in shown) == (
        rules["depreciation_method"] == "declining_balance_pool"
    )


def test_bhutans_interest_limit_and_write_off_are_named_with_their_numbers() -> None:
    limit, write_off, free_energy = tax_rules_left_out("BT", 7)
    assert "30% of the year's EBITDA" in limit
    assert "later years without a time limit" in limit
    assert "tax can come out too low" in limit
    assert "writes off 15% of the remaining value" in write_off
    assert "equal parts over 7 years" in write_off
    assert "too low in most" in write_off
    assert "free energy" in free_energy


def test_sri_lankas_interest_limit_is_named_too() -> None:
    assert any(text.startswith(_LIMIT) for text in tax_rules_left_out("LK", 5))


@pytest.mark.parametrize(
    ("country", "years", "direction"),
    [("IN", 5, "high"), ("BD", 5, "low"), ("PK", 7, "low"), ("NP", 5, "low")],
)
def test_the_direction_follows_the_part_written_off_so_far(
    country: str, years: int, direction: str
) -> None:
    text = next(t for t in tax_rules_left_out(country, years) if _WRITE_OFF in t)
    assert f"too {direction} in most" in text


def test_the_years_ahead_are_counted_on_the_running_total() -> None:
    from fractions import Fraction

    # 20, 40, 60, 80, 100% against 40, 64, 78.4, 87.04, 92.224%.
    assert _years_ahead(5, Fraction(2, 5)) == 1
    # 1/7 is below 15% in the first year only.
    assert _years_ahead(7, Fraction(3, 20)) == 6


def test_a_scenario_without_a_known_country_has_no_list() -> None:
    assert tax_rules_left_out_of(None) == ()
    assert tax_rules_left_out_of({"project": {}}) == ()
    assert tax_rules_left_out_of({"project": {"jurisdiction": "Atlantis"}}) == ()


def test_a_committed_scenario_gets_the_list_of_its_country() -> None:
    path = REPO / "scenarios" / "bhutan_mini_hydro_screening.yaml"
    scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert tax_rules_left_out_of(scenario) == tax_rules_left_out("BT", 7)


def test_the_workbook_gets_a_sheet_only_when_something_is_left_out(
    tmp_path: Path,
) -> None:
    path = tmp_path / "book.xlsx"
    Workbook().save(path)
    _add_tax_rules_sheet(str(path), ())
    assert len(load_workbook(path).sheetnames) == 1
    _add_tax_rules_sheet(str(path), ("one", "two"))
    sheet = load_workbook(path)["TaxRulesLeftOut"]
    assert [c.value for c in sheet["A"]] == [tax_rules_heading(), "one", "two"]
