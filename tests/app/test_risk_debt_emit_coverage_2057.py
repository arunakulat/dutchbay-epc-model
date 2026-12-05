"""Fail-closed parsing and request tests for ``app.reports.risk_debt_emit`` (#2057)."""

from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from omegaconf import OmegaConf

from analytics.contracts_v14 import CovenantConstraint
from app.reports.risk_debt_emit import (
    _parse_native_alternative,
    emit_risk_debt_from_pipeline,
    parse_constraints,
    run_model_risk_debt,
)
from tests.app.test_risk_debt_emit_2040 import SCENARIO, _write_model_risk_request


def test_parse_constraints_forms_and_bounds() -> None:
    assert parse_constraints(None) == []
    cfg = OmegaConf.create([{"key": "dscr", "minimum": 1, "maximum": None}])
    assert parse_constraints(cfg) == [
        CovenantConstraint(key="dscr", minimum=1.0, maximum=None)
    ]
    assert parse_constraints([{"key": "llcr", "maximum": "2.5"}]) == [
        CovenantConstraint(key="llcr", minimum=None, maximum=2.5)
    ]


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ({"key": "x"}, "must be a list, got dict"),
        ("x", "must be a list, got str"),
        ([["key"]], "must be a mapping with a 'key'"),
        ([{"minimum": 1}], "must be a mapping with a 'key'"),
    ],
)
def test_parse_constraints_refusals(raw: Any, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_constraints(raw)


def native_payload() -> dict[str, Any]:
    key = {"period": 0, "event_date": "2030-06-30", "tranche_id": "lkr"}
    return {
        "key": "native-1",
        "financial_close": "2030-01-01",
        "close_fx_lkr_per_usd": 300.0,
        "principal_by_tranche": {"lkr": 100.0},
        "schedule": {
            "periods": [
                {
                    "period": 0,
                    "start_date": "2030-01-01",
                    "end_date": "2030-06-30",
                    "operating_year": 1,
                }
            ],
            "tranches": [
                {"tranche_id": "lkr", "currency": "LKR", "source_reference": "src"}
            ],
            "expected_events": [key],
            "payments": [
                {
                    "key": key,
                    "interest_paid": 5.0,
                    "principal_paid": 10.0,
                    "senior_fee_paid": 1.0,
                    "balloon_payment": 0.0,
                    "balloon_interest_accrued": 0.0,
                    "balloon_interest_paid": 0.0,
                }
            ],
            "calendar_source_reference": "calendar",
        },
    }


def test_parse_native_alternative_builds_exact_objects() -> None:
    alt = _parse_native_alternative(native_payload())
    assert alt.key == "native-1"
    assert alt.financial_close == date(2030, 1, 1)
    assert alt.close_fx_lkr_per_usd == 300.0
    assert alt.principal_by_tranche == (("lkr", 100.0),)
    sched = alt.schedule
    assert sched.periods[0].end_date == date(2030, 6, 30)
    assert sched.tranches[0].currency == "LKR"
    assert sched.payments[0].principal_paid == 10.0
    assert sched.expected_events[0].tranche_id == "lkr"
    assert sched.calendar_source_reference == "calendar"


def _mutations() -> list[tuple[str, Any, str]]:
    def drop(path: list[Any]) -> Any:
        def f(p: dict[str, Any]) -> None:
            obj: Any = p
            for k in path[:-1]:
                obj = obj[k]
            del obj[path[-1]]

        return f

    def setv(path: list[Any], value: Any) -> Any:
        def f(p: dict[str, Any]) -> None:
            obj: Any = p
            for k in path[:-1]:
                obj = obj[k]
            obj[path[-1]] = value

        return f

    fields = "unexpected or missing native alternative fields"
    return [
        ("top-extra", setv(["extra"], 1), fields),
        ("schedule-missing", drop(["schedule", "periods"]), fields),
        ("period-row", setv(["schedule", "periods", 0, "extra"], 1), fields),
        ("tranche-row", setv(["schedule", "tranches", 0, "extra"], 1), fields),
        ("payment-row", setv(["schedule", "payments", 0, "extra"], 1), fields),
        ("event-row", setv(["schedule", "expected_events", 0, "extra"], 1), fields),
        ("payment-key", setv(["schedule", "payments", 0, "key", "extra"], 1), fields),
        (
            "collection",
            setv(["schedule", "payments"], {}),
            "native calendar collections must be lists",
        ),
        (
            "principal",
            setv(["principal_by_tranche"], [["lkr", 1]]),
            "declared native principal mapping required",
        ),
    ]


@pytest.mark.parametrize(("name", "mutate", "match"), _mutations())
def test_parse_native_alternative_refusals(name: str, mutate: Any, match: str) -> None:
    payload = copy.deepcopy(native_payload())
    mutate(payload)
    with pytest.raises(ValueError, match=match):
        _parse_native_alternative(payload)
    with pytest.raises(ValueError, match="unexpected or missing"):
        _parse_native_alternative([1])


def request(tmp_path: Path) -> dict[str, Any]:
    path = _write_model_risk_request(tmp_path / "base-request.json")
    return json.loads(path.read_text(encoding="utf-8"))


def run(tmp_path: Path, req: Any, **kw: Any) -> Any:
    path = tmp_path / "req.json"
    path.write_text(json.dumps(req), encoding="utf-8")
    return run_model_risk_debt(
        str(SCENARIO), str(path), kw.pop("constraints", []), **kw
    )


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda r: r.update(extra=1), "unexpected or missing model risk request"),
        (lambda r: r.pop("confidence"), "unexpected or missing model risk request"),
        (
            lambda r: r.update(risk_cap={"numerator": 1}),
            "unexpected or missing model risk request",
        ),
        (
            lambda r: r.update(risk_cap={"numerator": 1.0, "denominator": 2}),
            "risk cap must be an exact rational",
        ),
        (
            lambda r: r["cohort"].update(columns="x"),
            "columns and rows must be lists",
        ),
        (
            lambda r: r["cohort"]["rows"][0].update(drivers="x"),
            "drivers must be a list",
        ),
        (
            lambda r: r["cohort"]["columns"][0].update(extra=1),
            "unexpected or missing model risk request",
        ),
        (
            lambda r: r["cohort"]["rows"][0].pop("identity"),
            "unexpected or missing model risk request",
        ),
        (lambda r: r.update(alternatives="x"), "alternatives must be a list"),
        (
            lambda r: r["alternatives"][0].update(extra=1),
            "unexpected or missing model risk request",
        ),
    ],
)
def test_run_model_risk_debt_request_refusals(
    tmp_path: Path, mutate: Any, match: str
) -> None:
    req = request(tmp_path)
    mutate(req)
    with pytest.raises(ValueError, match=match):
        run(tmp_path, req)


def test_non_mapping_request_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unexpected or missing model risk request"):
        run(tmp_path, [1])


def test_native_request_refuses_deterministic_constraints(tmp_path: Path) -> None:
    req = request(tmp_path)
    req["native_alternatives"] = [native_payload()]
    del req["alternatives"]
    with pytest.raises(ValueError, match="native deterministic KPI constraints"):
        run(
            tmp_path,
            req,
            constraints=[CovenantConstraint(key="llcr", minimum=1.0, maximum=None)],
        )


def test_manifest_mismatch_and_existing_destination(tmp_path: Path) -> None:
    req = request(tmp_path)
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        run(tmp_path, req, expected_manifest_config_sha256="f" * 64)
    existing = tmp_path / "already"
    existing.mkdir()
    with pytest.raises(FileExistsError, match="already exists"):
        run(tmp_path, req, annexure_dir=existing)


def test_emit_risk_debt_from_pipeline_refusals(tmp_path: Path) -> None:
    result: dict[str, Any] = {"run_manifest": {"config_sha256": "a" * 64}}
    good_dir = str(tmp_path / "out")
    for cfg in (
        {},
        {"risk_debt_request": " ", "risk_debt_annexure_dir": good_dir},
        {"risk_debt_request": "r.json", "risk_debt_annexure_dir": ""},
        {"risk_debt_request": 3, "risk_debt_annexure_dir": good_dir},
    ):
        with pytest.raises(ValueError, match="explicit request and private annexure"):
            emit_risk_debt_from_pipeline(cfg, SCENARIO, result)
    cfg = {"risk_debt_request": "r.json", "risk_debt_annexure_dir": good_dir}
    for bad in ({}, {"run_manifest": "x"}, {"run_manifest": {"config_sha256": 1}}):
        with pytest.raises(ValueError, match="requires pipeline config manifest"):
            emit_risk_debt_from_pipeline(cfg, SCENARIO, bad)
