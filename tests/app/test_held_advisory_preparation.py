"""Held advisory preparation reuses existing producers without a finance run."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from analytics.budget_2027_advisory import (
    LevyEvidence,
    StorageCapacityQuote,
    pal_advisory_saving,
    storage_capacity_screen,
    upstream_schedule_screen,
)
from analytics.conditions_precedent import build_cp_report, load_cp_taxonomy
from analytics.development_readiness import (
    build_readiness_report,
    load_readiness_taxonomy,
)
from analytics.run_manifest import config_sha256
from analytics.tariff_legal_status import (
    STATUS_PUBLISHED,
    USE_HEADLINE_REVENUE,
    TariffRate,
    TariffRegistry,
)
from app.reports import held_advisory_preparation as held
from app.reports.tariff_status_section import build_tariff_status


def _registry() -> TariffRegistry:
    rate = TariffRate(
        rate_id="fictional",
        status=STATUS_PUBLISHED,
        lkr_per_kwh=12.5,
        instrument="fictional",
        clause="fixture",
        source="fixture",
        effective_from=None,
        effective_to=None,
    )
    return TariffRegistry(
        rates={"fictional": rate},
        scenarios={"fictional": {USE_HEADLINE_REVENUE: "fictional"}},
    )


def _requests() -> held.BudgetAdvisoryRequests:
    return held.BudgetAdvisoryRequests(
        pal=LevyEvidence(
            category="battery_module",
            hs_code="fixture",
            cif_lkr=Decimal("2000"),
            original_pal_rate=Decimal("0.1"),
            effective_pal_rate=Decimal("0.04"),
            import_date=date(2027, 2, 2),
            project_technology="wind_bess",
            classification_ruling_ref="fictional-ruling",
            implementing_instrument_ref="fictional-instrument",
            eligibility_determination_ref="fictional-eligibility",
        ),
        storage_capacity=StorageCapacityQuote(
            rate_lkr_per_mw_month=Decimal("50"),
            power_mw=Decimal("2"),
            energy_mwh=Decimal("8"),
            contract_years=3,
            vat_excluded=True,
            non_escalating=True,
            evidence_ref="fictional-quote",
        ),
        upstream_schedule=held.UpstreamRequest(2029, 2030),
        mpip=held.MpipRequest(Decimal("4"), (Decimal("1"), Decimal("3"))),
    )


def test_no_inputs_means_explicitly_unprepared() -> None:
    out = held.prepare_held_advisories({}, "unknown", registry=_registry())
    assert out.tariff_legal_status.status == "not_declared"
    assert out.development_readiness.status == "not_declared"
    assert out.conditions_precedent.status == "not_declared"
    assert all(
        row.status == "not_requested" and row.payload is None
        for row in out.budget_2027.values()
    )
    assert out.budget_request_sha256 is None
    assert out.supplied_config_pin_matched is None
    assert out.qualification == "not_evaluated"
    assert out.report_go is out.release_authorized is False


def test_canonical_register_and_tariff_parity() -> None:
    readiness = load_readiness_taxonomy()
    cp = load_cp_taxonomy()
    config = {
        "tariff": {"lkr_per_kwh": 12.5},
        "development_readiness": {
            "items": {name: {"status": "green"} for name in readiness.workstreams}
        },
        "conditions_precedent": {
            "items": {name: {"status": "satisfied"} for name in cp.item_names}
        },
    }
    original = config_sha256(config)
    reg = _registry()
    out = held.prepare_held_advisories(
        config, "fictional", expected_config_sha256=original, registry=reg
    )
    assert out.config_sha256 == original == config_sha256(config)
    assert out.supplied_config_pin_matched is True
    assert out.tariff_legal_status.status == "prepared_held"
    assert out.tariff_legal_status.payload == build_tariff_status(
        config, "fictional", reg
    )[1].model_dump(mode="json")
    assert out.development_readiness.payload == asdict(build_readiness_report(config))
    assert out.conditions_precedent.payload == asdict(build_cp_report(config))
    assert (
        out.development_readiness.status
        == out.conditions_precedent.status
        == "prepared_held"
    )
    assert not out.release_authorized


def test_partial_and_mismatch_remain_held() -> None:
    config = {
        "tariff": {"lkr_per_kwh": 99.9},
        "development_readiness": {"items": {"land": {"status": "red"}}},
        "conditions_precedent": {
            "items": {load_cp_taxonomy().item_names[0]: {"status": "pending"}}
        },
    }
    out = held.prepare_held_advisories(config, "fictional", registry=_registry())
    assert out.tariff_legal_status.status == "incomplete"
    assert out.development_readiness.status == "incomplete"
    assert out.conditions_precedent.status == "incomplete"


def test_canonical_budget_parity_and_no_admission() -> None:
    req = _requests()
    assert req.pal is not None and req.storage_capacity is not None
    out = held.prepare_held_advisories(
        {}, "unknown", registry=_registry(), budget_requests=req
    )
    b = out.budget_2027
    assert all(row.status == "prepared_held" for row in b.values())
    assert b["pal"].payload == {
        "conditional_pal_saving_lkr": pal_advisory_saving(req.pal)
    }
    assert b["storage_capacity"].payload == asdict(
        storage_capacity_screen(req.storage_capacity)
    )
    assert b["upstream_schedule"].payload == asdict(
        upstream_schedule_screen(2029, 2030)
    )
    assert b["mpip"].payload == {"stated_total_reconciles": True}
    assert out.budget_request_sha256 is not None
    assert out.report_go is out.release_authorized is False
    assert "conditional" in b["pal"].note.lower()
    assert "not equipment CAPEX" in b["storage_capacity"].note


def test_refused_budget_evidence_does_not_invent_or_zero() -> None:
    req = _requests()
    assert req.pal is not None and req.storage_capacity is not None
    refused = held.BudgetAdvisoryRequests(
        pal=replace(req.pal, classification_ruling_ref=""),
        storage_capacity=replace(req.storage_capacity, vat_excluded=False),
        upstream_schedule=held.UpstreamRequest(1, 2030),
        mpip=held.MpipRequest(Decimal("4"), (Decimal("1"),)),
    )
    out = held.prepare_held_advisories(
        {}, "unknown", registry=_registry(), budget_requests=refused
    )
    assert all(
        row.status == "refused" and row.payload is None
        for row in out.budget_2027.values()
    )


@pytest.mark.parametrize(
    "bad",
    [
        '{"unknown":{}}',
        '{"upstream_schedule":{"assumed_project_cod_year":2029,"planned_upstream_completion_year":2030,"typo":true}}',
        '{"upstream_schedule":{"assumed_project_cod_year":true,"planned_upstream_completion_year":2030}}',
    ],
)
def test_strict_requests(bad: str) -> None:
    with pytest.raises(ValueError):
        held.BudgetAdvisoryRequests.model_validate_json(bad)


def test_bad_config_pin_and_name() -> None:
    with pytest.raises(held.AdvisoryPreparationError, match="digest mismatch"):
        held.prepare_held_advisories({}, "unknown", expected_config_sha256="0" * 64)
    with pytest.raises(held.AdvisoryPreparationError, match="registry key"):
        held.prepare_held_advisories({}, "")


def test_malformed_registers_withheld() -> None:
    out = held.prepare_held_advisories(
        {"development_readiness": {"items": 5}, "conditions_precedent": {"items": 5}},
        "unknown",
        registry=_registry(),
    )
    assert (
        out.development_readiness.status == out.conditions_precedent.status == "refused"
    )
    assert out.development_readiness.payload is out.conditions_precedent.payload is None


def test_tariff_builder_refusal_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: object, **kwargs: object) -> None:
        raise ValueError("fictional malformed tariff registry")

    monkeypatch.setattr(held, "build_tariff_status", refused)
    out = held.prepare_held_advisories({}, "unknown")
    assert out.tariff_legal_status.status == "refused"
    assert out.tariff_legal_status.payload is None


def test_cli_reproducible_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "scenario.yaml"
    config.write_text("{}\n")
    request = tmp_path / "budget.json"
    request.write_text(_requests().model_dump_json())
    command = [
        "held",
        str(config),
        "--scenario-name",
        "unknown",
        "--budget-request",
        str(request),
    ]
    monkeypatch.setattr(sys, "argv", command)
    held.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["budget_2027"]["pal"]["status"] == "prepared_held"
    assert payload["release_authorized"] is False
    config.write_text("[]\n")
    with pytest.raises(SystemExit) as err:
        held.main()
    assert err.value.code == 2
    assert "refused" in capsys.readouterr().err
