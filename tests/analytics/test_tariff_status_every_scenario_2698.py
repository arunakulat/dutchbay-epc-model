"""Every committed scenario states what its tariff legally rests on (#2698).

The registry used to cover four of the committed scenarios. A scenario that is missing from
it is now a failure here, not a line in a report that a reader may overlook.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.tariff_legal_status import (
    REGISTRY_PATH,
    STATUS_MISMATCH,
    STATUS_NO_ENERGY_SALES,
    STATUS_NOT_KNOWN,
    STATUS_NOT_RECORDED,
    STATUS_PUBLISHED,
    STATUS_UNCONFIRMED,
    TariffLegalStatusError,
    load_registry,
    read_registry,
    resolve_scenario_status,
)
from app.reports.tariff_status_section import build_tariff_status

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "scenarios"

#: A scenario file describes a project, or a construction contract. The other YAML files
#: beside them (sweep parameters) price nothing.
PRICED_BY = ("project", "epc")


def _documents(path: Path) -> list[Any]:
    with open(path, encoding="utf-8") as handle:
        return list(yaml.safe_load_all(handle))


def _committed() -> Dict[str, Dict[str, Any]]:
    """Every scenario file that holds one project or contract, by file stem."""
    found: Dict[str, Dict[str, Any]] = {}
    for path in sorted(SCENARIOS.glob("*.yaml")):
        documents = _documents(path)
        # A file of several documents is a syntax example that no loader reads as a scenario.
        if len(documents) != 1 or not isinstance(documents[0], dict):
            continue
        if any(key in documents[0] for key in PRICED_BY):
            found[path.stem] = documents[0]
    return found


COMMITTED = _committed()


def _raw() -> Dict[str, Any]:
    with open(ROOT / REGISTRY_PATH, encoding="utf-8") as handle:
        data: Dict[str, Any] = yaml.safe_load(handle)
    return data


def test_the_registry_and_the_scenario_folder_name_the_same_scenarios() -> None:
    assert set(load_registry().scenarios) == set(COMMITTED)


@pytest.mark.parametrize("name", sorted(COMMITTED))
def test_every_scenario_resolves_to_a_stated_status(name: str) -> None:
    status, block = build_tariff_status(COMMITTED[name], name)
    assert status.recorded
    # A mismatch would mean that the entry names a rate the scenario does not price.
    assert status.headline.status not in (STATUS_NOT_RECORDED, STATUS_MISMATCH)
    assert block.headline_status_label in block.headline_line
    if status.headline.rate is None:
        assert status.headline.detail in block.headline_line


@pytest.mark.parametrize(
    "name", sorted(n for n, s in COMMITTED.items() if "storage_options" in s)
)
def test_every_battery_revenue_basis_a_scenario_can_use_is_recorded(name: str) -> None:
    with open(ROOT / "conf" / "wind_bess_options.yaml", encoding="utf-8") as handle:
        method = yaml.safe_load(handle)["method"]["revenue_bases"]
    status = resolve_scenario_status(COMMITTED[name], name)
    assert {method["base"], *method["sensitivities"]} <= set(status.storage_options)


@pytest.mark.parametrize(
    ("name", "expected", "labelled"),
    [
        ("dutchbay_basecase_2025Q4", STATUS_UNCONFIRMED, True),
        ("dutchbay_spv_t15_10mw_2032", STATUS_PUBLISHED, False),
        ("dutchbay_consolidated_130mw_2032", STATUS_NOT_KNOWN, True),
        ("mullikulam_2x50mw_mannar", STATUS_NOT_KNOWN, True),
        ("nso250_ltl_unit_base", STATUS_NOT_KNOWN, True),
        ("kolonnawa_epc_100mw", STATUS_NO_ENERGY_SALES, False),
    ],
)
def test_different_projects_get_their_own_status(
    name: str, expected: str, labelled: bool
) -> None:
    status = resolve_scenario_status(COMMITTED[name], name)
    assert status.headline.status == expected
    assert status.headline.needs_label is labelled


def test_the_published_rate_is_not_claimed_for_more_than_one_agreement_may_hold() -> (
    None
):
    """The published rate is for agreements up to 10 MW, so a larger plant keeps a label."""
    limit_mw = 10.0
    for name, scenario in COMMITTED.items():
        status = resolve_scenario_status(scenario, name)
        if status.headline.status == STATUS_PUBLISHED:
            assert scenario["project"]["capacity_mw"] <= limit_mw, name


def test_a_scenario_said_to_sell_no_energy_may_not_price_any() -> None:
    priced = {**COMMITTED["kolonnawa_epc_100mw"], "tariff": {"lkr_per_kwh": 20.0}}
    status = resolve_scenario_status(priced, "kolonnawa_epc_100mw")
    assert status.headline.status == STATUS_MISMATCH
    assert "20 LKR/kWh" in status.headline.detail


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({}, "give exactly one of"),
        (
            {"headline_revenue": "pucsl_fit_2026_wind", "not_known": "a reason"},
            "give exactly one of",
        ),
        ({"not_known": "a", "no_energy_sales": "b"}, "give exactly one of"),
        ({"not_known": " "}, "not_known: expected non-empty text"),
        ({"no_energy_sales": None}, "no_energy_sales: expected non-empty text"),
    ],
)
def test_an_entry_states_one_thing_with_its_reason(
    entry: Dict[str, Any], message: str
) -> None:
    data = copy.deepcopy(_raw())
    data["scenarios"]["a_new_project"] = entry
    with pytest.raises(TariffLegalStatusError, match=message):
        read_registry(data)
