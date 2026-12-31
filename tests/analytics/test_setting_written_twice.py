"""A setting written twice in a scenario is refused, whichever command reads it.

On main at ca5ed8c0 each of these inputs loaded without a message and one of the two
values won: a second, empty ``risk_adjustment:`` block lifted the lender case's project IRR
from -0.61% to +0.48%.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import (
    deep_merge_config,
    evaluate_with_overrides,
    expand_dotted_overrides,
)
from analytics.scenario_loader import ScenarioConfigError, load_scenario_config
from finance.debt_v14 import resolve_dated_schedules, resolve_tranche_currency

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
HYBRID = "blue_whale_hybrid_lot5b_2026.yaml"
HYDRO = "nepal_mini_hydro_screening.yaml"
PROJECTS = (LENDER, HYBRID, HYDRO)


def _text(name: str) -> str:
    return (ROOT / "scenarios" / name).read_text(encoding="utf-8")


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load(_text(name))
    assert isinstance(loaded, dict)
    return loaded


def _write(tmp_path: Path, text: str, name: str = "case.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# --- files ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize("block", ["tariff", "TARIFF", "Financing_Terms"])
def test_a_second_block_is_refused_with_the_file_and_the_key(
    tmp_path: Path, name: str, block: str
) -> None:
    path = _write(tmp_path, _text(name) + f"\n{block}: {{}}\n")
    with pytest.raises(ScenarioConfigError) as caught:
        load_scenario_config(path)
    assert str(path) in str(caught.value)
    assert f"'{block}'" in str(caught.value)


@pytest.mark.parametrize("name", PROJECTS)
def test_a_repeated_key_inside_a_block_is_refused_with_both_lines(
    tmp_path: Path, name: str
) -> None:
    lines = _text(name).splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("  capacity_mw:"))
    lines.insert(first + 1, "  capacity_mw: 1")
    path = _write(tmp_path, "\n".join(lines))
    with pytest.raises(
        ScenarioConfigError, match=rf"capacity_mw'.*lines {first + 1} and {first + 2}"
    ):
        load_scenario_config(path)


def test_a_second_empty_risk_block_no_longer_lifts_the_result(tmp_path: Path) -> None:
    path = _write(tmp_path, _text(LENDER) + "\nrisk_adjustment: {}\n")
    with pytest.raises(Exception, match="risk_adjustment.*written twice"):
        evaluate_with_overrides(str(path))


def test_a_json_scenario_is_read_as_strictly(tmp_path: Path) -> None:
    text = json.dumps({"project": {"name": "a"}})
    twice = text[:-1] + ', "project": {"name": "b"}}'
    with pytest.raises(ScenarioConfigError, match="'project' is written twice"):
        load_scenario_config(_write(tmp_path, twice, "case.json"))


def test_the_other_scenario_readers_refuse_it_too(tmp_path: Path) -> None:
    import run_full_pipeline_v14
    from analytics.fx_sensitivity_real import FXSensitivityAnalyzer
    from analytics.scenario_proposal import ScenarioProposalError, propose_scenario
    from finance.spv_land_lease_waterfall import (
        evaluate_spv_land_lease_waterfall_for_scenario,
    )
    from scripts import run_solar_bess_unit_v14, run_wake_rebaseline_v14

    text = _text(LENDER) + "\nrisk_adjustment: {}\n"
    path = _write(tmp_path, text)
    readers: list[Any] = [
        run_full_pipeline_v14._load_yaml_scenario,
        FXSensitivityAnalyzer,
        evaluate_spv_land_lease_waterfall_for_scenario,
        lambda p: run_solar_bess_unit_v14._load_yaml(str(p)),
        lambda p: run_wake_rebaseline_v14.load_mapping(str(p)),
    ]
    for read in readers:
        with pytest.raises(ValueError, match="risk_adjustment.*written twice"):
            read(path)
    with pytest.raises(ScenarioProposalError, match="written twice"):
        propose_scenario(text, LENDER, {})


def test_the_battery_assessment_and_the_example_refuse_it_too(tmp_path: Path) -> None:
    """The review of this change found these three; the first priced the second block."""
    import importlib.util

    from analytics.bess_synthetic_assessment import assess_synthetic_bess
    from solar_resource.pv_bess_sizing_runner import _read
    from tests.finance.test_bess_synthetic_integration import inputs

    battery = "ceb_bess_10mw_capacity_charge.yaml"
    path = _write(tmp_path, _text(battery) + "\nopex: {usd_per_year: 1000}\n")
    _, spec = inputs()
    spec = spec.model_copy(update={"trials": 1, "base_scenario": path.name})
    with pytest.raises(ValueError, match="case.yaml: 'opex' is written twice"):
        assess_synthetic_bess(spec, tmp_path)
    with pytest.raises(ValueError, match="'opex' is written twice"):
        _read(str(path))
    example = ROOT / "examples" / "monte_carlo_lender_pack_example.py"
    module_spec = importlib.util.spec_from_file_location("lender_pack_example", example)
    assert module_spec is not None and module_spec.loader is not None
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    with pytest.raises(ValueError, match="'opex' is written twice"):
        module.load_config(path)


def test_every_committed_scenario_reads_as_plain_yaml_does() -> None:
    from analytics.loader.unique_keys import load_unique_yaml

    paths = sorted((ROOT / "scenarios").rglob("*.yaml"))
    assert len(paths) > 40
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert repr(load_unique_yaml(text, path)) == repr(yaml.safe_load(text)), path


def test_a_merge_may_be_overridden_and_an_alias_may_repeat() -> None:
    from analytics.loader.unique_keys import DuplicateKeyError, load_unique_yaml

    text = """
base: &base {rate: 1, term: 2}
middle: &middle
  <<: *base
  rate: 3
top:
  <<: *middle
  term: 4
again: [*base, *middle, *middle]
loop: &loop {self: *loop}
"""
    loaded = load_unique_yaml(text)
    plain = yaml.safe_load(text)
    assert loaded["top"] == plain["top"] == {"rate": 3, "term": 4}
    assert loaded["again"] == plain["again"]
    assert loaded["loop"]["self"] is loaded["loop"]
    for repeated in (
        "1: a\n0x1: b",
        "a: [{b: 1, b: 2}]",
        "x: &x {A: 1}\ny: {<<: *x, a: 2}",
    ):
        with pytest.raises(DuplicateKeyError):
            load_unique_yaml(repeated)


# --- configurations built in memory ----------------------------------------------------


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize(
    ("edit", "message"),
    [
        ({"rates": {"usd_nominal_pct": 12}}, "usd_nominal_pct"),
        ({"rates": {"lkr_nominal_pct": 1}}, "lkr_nominal_pct"),
        ({"leverage_pct": 10}, "leverage_pct"),
        ({"term_years": 5}, "term_years"),
        (
            {"debt_drawdown_pct": [0.5, 0.5], "drawdown_pct": [1.0, 0.0]},
            "drawdown_pct",
        ),
    ],
)
def test_a_loan_term_in_two_spellings_is_refused(
    name: str, edit: dict[str, Any], message: str
) -> None:
    config = deep_merge_config(_config(name), {"Financing_Terms": edit})
    with pytest.raises(Exception, match=rf"{message}.*written twice"):
        evaluate_with_overrides(raw_config=config)


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize("section", ["financing_terms", "TAX", "Capex"])
def test_an_override_in_other_capitals_is_refused(name: str, section: str) -> None:
    config = _config(name)
    before = copy.deepcopy(config)
    with pytest.raises(Exception, match="one setting written twice|case-variant"):
        evaluate_with_overrides(raw_config=config, overrides={section: {"x": 1}})
    assert config == before


@pytest.mark.parametrize("name", [*PROJECTS, "bangladesh_solar_bess_screening.yaml"])
@pytest.mark.parametrize(
    "path",
    [
        "finance.capex_usd",
        "finance.capex_total_usd",
        "capex.epc_usd",
        "costs.total_capex",
        "capex_total_usd",
    ],
)
def test_a_total_cost_under_two_names_is_refused(name: str, path: str) -> None:
    """Half the cost under a second name lifted the lender case to +6.36% on main."""
    config = _config(name)
    second = expand_dotted_overrides({path: config["capex"]["usd_total"] / 2})
    config = deep_merge_config(config, second)
    with pytest.raises(Exception, match=r"one setting\s+written twice"):
        evaluate_with_overrides(raw_config=config)


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("project.capacity_factor_pct", 47.5),
        ("production.capacity_factor", 0.475),
        ("project.capacity", 20),
        ("opex.annual_opex_usd", 1000),
        ("costs.opex_usd_per_year", 1000),
    ],
)
def test_a_plant_figure_under_two_names_is_refused(
    name: str, path: str, value: float
) -> None:
    config = _config(name)
    project = config["project"]
    project.setdefault("capacity_factor", project.pop("capacity_factor_pct", None))
    section, key = path.split(".")
    config.setdefault(section, {})[key] = value
    with pytest.raises(Exception, match=r"one setting\s+written twice"):
        evaluate_with_overrides(raw_config=config)


@pytest.mark.parametrize("name", PROJECTS)
def test_a_percentage_and_the_same_fraction_are_one_value(name: str) -> None:
    config = _config(name)
    base = evaluate_with_overrides(raw_config=config)
    fraction = config["project"]["capacity_factor"]
    config["project"]["capacity_factor_pct"] = 100.0 * fraction
    both = evaluate_with_overrides(raw_config=config)
    assert both["project_irr"] == pytest.approx(base["project_irr"], rel=1e-9)
    config["project"]["capacity_factor_pct"] = 100.0 * fraction + 0.01
    with pytest.raises(Exception, match=r"one setting\s+written twice"):
        evaluate_with_overrides(raw_config=config)


def test_two_names_that_state_the_same_amount_change_nothing() -> None:
    config = _config(LENDER)
    base = evaluate_with_overrides(raw_config=config)
    config["finance"] = {
        **(config.get("finance") or {}),
        "capex_usd": config["capex"]["usd_total"],
    }
    assert evaluate_with_overrides(raw_config=config) == base
    with pytest.raises(Exception, match="finance.capex_usd .* and capex.usd_total"):
        evaluate_with_overrides(raw_config=config, overrides={"capex.usd_total": 1e8})


def test_the_compact_debt_section_states_one_rate() -> None:
    from finance.debt_v14 import _extract_financing_terms

    debt = {"debt_ratio": 0.7, "tenor_years": 10, "interest_rate": 0.08}
    config: dict[str, Any] = {"timeline": {"construction_years": 2}, "debt": debt}
    assert _extract_financing_terms(config)["rates"] == {"usd_nominal": 0.08}
    debt["interest_rate_pct"] = 5
    with pytest.raises(ValueError, match="interest_rate_pct and debt.interest_rate "):
        _extract_financing_terms(config)


def test_an_unset_spelling_is_not_a_second_statement() -> None:
    config = _config(LENDER)
    base = evaluate_with_overrides(raw_config=config)
    config["CAPEX"] = None
    config["Financing_Terms"]["rates"]["usd_nominal_pct"] = None
    assert evaluate_with_overrides(raw_config=config) == base


def test_repeated_currency_and_schedule_blocks_are_refused() -> None:
    usd = {"denomination": "USD", "repayment_currency": "USD"}
    bad = {"denomination": "INVALID", "repayment_currency": "USD"}
    currency = {"tranche_currency": {"LKR": bad}, "TRANCHE_CURRENCY": {"LKR": usd}}
    with pytest.raises(ValueError, match="written twice"):
        resolve_tranche_currency({"Financing_Terms": currency})
    with pytest.raises(ValueError, match="written twice"):
        resolve_dated_schedules(
            {"Financing_Terms": {"dated_schedule": {}, "Dated_Schedule": {"USD": {}}}}
        )
    twice: dict[str, Any] = {"Financing_Terms": {}, "FINANCING_TERMS": {}}
    with pytest.raises(ValueError, match="written twice"):
        resolve_tranche_currency(twice)


@pytest.mark.parametrize("capex", ["capex", "CAPEX"])
@pytest.mark.parametrize("line", ["financing_fees_usd", "Financing_Fees_USD"])
def test_a_fee_already_in_the_capital_cost_is_found_in_any_capitals(
    capex: str, line: str
) -> None:
    from finance.debt.upfront_fee import resolve_upfront_fee_payment

    config = {
        capex: {"Breakdown": {"turbines_usd": 95.0, line: 5.0}},
        "Financing_Terms": {
            "fees": {"upfront_pct": 0.02, "upfront_paid_from": "equity"}
        },
    }
    with pytest.raises(ValueError, match="counted twice"):
        resolve_upfront_fee_payment(config)


@pytest.mark.parametrize("flag", ["false", "true", 1, 0])
def test_derive_from_breakdown_must_be_true_or_false(flag: Any) -> None:
    from finance.debt_v14 import _extract_capex_base_usd

    capex = {"usd_total": 100.0, "breakdown": {"turbines_usd": 100.0}}
    for allowed in (True, False, None):
        config = {"capex": {**capex, "derive_from_breakdown": allowed}}
        assert _extract_capex_base_usd(config) == 100.0
    with pytest.raises(ValueError, match="derive_from_breakdown must be true or false"):
        _extract_capex_base_usd({"capex": {**capex, "derive_from_breakdown": flag}})
