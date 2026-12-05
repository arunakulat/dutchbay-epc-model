"""Fail-closed request-parsing tests for ``app.reports.integrated_portfolio_emit`` (#2057)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from app.reports.integrated_portfolio_emit import (
    evaluate_integrated_portfolio_request,
)
from tests.app.test_internal_risk_joint_bess_emitters import (
    SCENARIO_PATH,
    _manifest_sha256,
    _write_joint_request,
)

CAPITAL_EVENT = {
    "asset_identity": "asset",
    "source": "src",
    "settlement_identity": "s1",
    "settlement_date": "2027-03-01",
    "currency": "USD",
    "kind": "capex",
    "minor_units": 100,
    "a_bps": 5000,
    "b_bps": 5000,
}
CAPITAL_PLAN = {
    "asset_identity": "asset",
    "financial_close": {"date": "2027-01-01", "lkr_per_usd": "300", "source": "fx"},
    "events": [CAPITAL_EVENT],
    "source": "plan",
    "declared_nonoverlap": True,
    "depreciation_years": 10,
}


def base_request(joint: str = "joint.json") -> dict[str, Any]:
    return {
        "joint_request": joint,
        "calendar_years": [2027],
        "declared_nonoverlap": True,
        "alternatives": [{"key": "g65", "maximum_gearing": 0.65}],
        "risk_cap": {"numerator": 1, "denominator": 2},
    }


def run(tmp_path: Path, request: Any) -> Any:
    path = tmp_path / "integrated.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return evaluate_integrated_portfolio_request(
        SCENARIO_PATH,
        str(path),
        {},
        expected_manifest_config_sha256=_manifest_sha256(),
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.pop("risk_cap"),
        lambda r: r.update(unknown_field=1),
        lambda r: r.pop("alternatives"),
    ],
)
def test_request_field_set_is_exact(tmp_path: Path, mutate: Any) -> None:
    req = base_request()
    mutate(req)
    with pytest.raises(ValueError, match="invalid integrated portfolio request fields"):
        run(tmp_path, req)


def test_non_mapping_request_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid integrated portfolio request fields"):
        run(tmp_path, [1, 2])


def test_capital_plan_shape_refusals(tmp_path: Path) -> None:
    req = base_request() | {"capital_plan": "nope"}
    with pytest.raises(ValueError, match="capital plan mapping required"):
        run(tmp_path, req)

    plan = copy.deepcopy(CAPITAL_PLAN)
    plan["extra"] = 1
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, base_request() | {"capital_plan": plan})

    plan = copy.deepcopy(CAPITAL_PLAN)
    plan["events"] = "x"
    with pytest.raises(ValueError, match="event list required"):
        run(tmp_path, base_request() | {"capital_plan": plan})

    plan = copy.deepcopy(CAPITAL_PLAN)
    plan["events"] = [{"asset_identity": "asset"}]
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, base_request() | {"capital_plan": plan})


@pytest.mark.parametrize("components", [[], "x"])
def test_component_list_must_be_nonempty_list(tmp_path: Path, components: Any) -> None:
    plan = copy.deepcopy(CAPITAL_PLAN)
    plan["components"] = components
    with pytest.raises(ValueError, match="nonempty WBS component list"):
        run(tmp_path, base_request() | {"capital_plan": plan})


def test_component_schema_and_rational_refusals(tmp_path: Path) -> None:
    row = {
        "settlement_identity": "s1",
        "wbs_key": "k",
        "imported_fraction": "1/2",
        "tax_class": "c",
        "source_reference": "r",
    }
    plan = copy.deepcopy(CAPITAL_PLAN)
    plan["components"] = [{**row, "unexpected": 1}]
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, base_request() | {"capital_plan": plan})
    for bad in (0.5, " ", None):
        plan = copy.deepcopy(CAPITAL_PLAN)
        plan["components"] = [{**row, "imported_fraction": bad}]
        with pytest.raises(ValueError, match="explicit rational string required"):
            run(tmp_path, base_request() | {"capital_plan": plan})


def test_native_pair_refusals(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, base_request() | {"native_pair": {"schedules": {}}})
    native = {
        "schedules": {"A": {}, "B": {}},
        "fx_by_trial": {"A": {}, "B": {}},
        "source_registers": {"A": {}, "B": {}},
    }
    # Schedules are parsed before FX: an empty schedule is itself refused.
    with pytest.raises(ValueError):
        run(tmp_path, base_request() | {"native_pair": native})
    bad_registers = copy.deepcopy(native)
    bad_registers["source_registers"] = {"A": {}}
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, base_request() | {"native_pair": bad_registers})


def test_fx_list_refusals_via_settlement_fx(tmp_path: Path) -> None:
    joint = tmp_path / "joint.json"
    _write_joint_request(joint)
    req = base_request(str(joint))
    req["settlement_fx"] = "not-a-list"
    with pytest.raises(ValueError, match="explicit dated FX list required"):
        run(tmp_path, req)
    req["settlement_fx"] = [{"date": "2027-01-01", "lkr_per_usd": "300"}]
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, req)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(joint_request=" "),
        lambda r: r.update(joint_request=3),
        lambda r: r.update(calendar_years="2027"),
        lambda r: r.update(alternatives="g65"),
    ],
)
def test_explicit_request_types(tmp_path: Path, mutate: Any) -> None:
    req = base_request()
    mutate(req)
    with pytest.raises(
        ValueError, match="explicit integrated portfolio request required"
    ):
        run(tmp_path, req)


def test_joint_request_failures_after_parsing(tmp_path: Path) -> None:
    joint = tmp_path / "joint.json"
    _write_joint_request(joint)

    req = base_request(str(joint))
    req["risk_cap"] = {"numerator": 1.0, "denominator": 2}
    with pytest.raises(ValueError, match="exact rational empirical risk cap"):
        run(tmp_path, req)

    req = base_request(str(joint))
    req["risk_cap"] = {"numerator": 1}
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, req)

    req = base_request(str(joint))
    req["alternatives"] = [{"key": "g65"}]
    with pytest.raises(ValueError, match="invalid integrated portfolio request schema"):
        run(tmp_path, req)

    # A manifest digest that differs from the paired entity A is refused.
    path = tmp_path / "integrated.json"
    path.write_text(json.dumps(base_request(str(joint))), encoding="utf-8")
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        evaluate_integrated_portfolio_request(
            SCENARIO_PATH, str(path), {}, expected_manifest_config_sha256="0" * 64
        )
