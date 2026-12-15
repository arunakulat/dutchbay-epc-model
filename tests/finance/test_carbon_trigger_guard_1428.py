"""Unit tests for runtime carbon-credit three-trigger guard (#1428)."""

from __future__ import annotations

import pytest

from finance.carbon_credits_v14 import (
    CarbonCreditContract,
    evaluate_carbon_credit_schedule,
    resolve_carbon_credit_contract,
)
from finance.carbon_trigger_guard import (
    MANDATORY_HOLD_GATES,
    CarbonTriggerEvidence,
    CarbonTriggerGuardError,
    evaluate_carbon_trigger_guard,
)

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64


def _all_three_triggers() -> tuple[CarbonTriggerEvidence, ...]:
    return (
        CarbonTriggerEvidence(
            trigger_name="named_project",
            evidenced=True,
            source_locator="docs/source/project.pdf",
            evidence_sha256=_SHA_A,
            owner_approved=True,
        ),
        CarbonTriggerEvidence(
            trigger_name="programme_or_standard",
            evidenced=True,
            source_locator="docs/source/verra.pdf",
            evidence_sha256=_SHA_B,
            owner_approved=True,
        ),
        CarbonTriggerEvidence(
            trigger_name="legal_revenue_right",
            evidenced=True,
            source_locator="docs/source/hoa.pdf",
            evidence_sha256=_SHA_C,
            owner_approved=True,
        ),
    )


def test_default_off_contract_surfaces_three_open_owner_questions() -> None:
    contract = resolve_carbon_credit_contract(None)
    schedule = evaluate_carbon_credit_schedule(contract)
    receipt = evaluate_carbon_trigger_guard(contract, (), schedule=schedule)
    assert receipt.trigger_count_satisfied == 0
    assert receipt.all_triggers_verified is False
    assert receipt.revenue_permitted is False
    assert receipt.covenant_eligible is False
    assert receipt.included_in_canonical_kpis is False
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert [q.question_id for q in receipt.owner_questions] == [
        "Q-CARBON-01",
        "Q-CARBON-02",
        "Q-CARBON-03",
    ]
    assert len(receipt.guard_sha256) == 64


def test_nonzero_or_enabled_contract_refused_without_all_three_triggers() -> None:
    enabled_contract = CarbonCreditContract(
        enabled=True,
        gross_eligible_tco2e_per_year=1000.0,
        price_usd_per_tco2e=15.0,
    )
    with pytest.raises(CarbonTriggerGuardError, match="0/3 triggers verified"):
        evaluate_carbon_trigger_guard(enabled_contract)

    partial = (
        CarbonTriggerEvidence(
            trigger_name="named_project",
            evidenced=False,
        ),
        CarbonTriggerEvidence(
            trigger_name="programme_or_standard",
            evidenced=True,
            source_locator="docs/source/verra.pdf",
            evidence_sha256=_SHA_B,
            owner_approved=False,
        ),
    )
    with pytest.raises(CarbonTriggerGuardError, match="3 open owner questions"):
        evaluate_carbon_trigger_guard(enabled_contract, partial)


def test_diagnostic_mode_allows_question_enumeration_when_explicitly_opted_out() -> (
    None
):
    enabled_contract = CarbonCreditContract(enabled=True, project_life_years=1)
    schedule = evaluate_carbon_credit_schedule(enabled_contract)
    receipt = evaluate_carbon_trigger_guard(
        enabled_contract,
        (
            CarbonTriggerEvidence(trigger_name="named_project", evidenced=False),
            CarbonTriggerEvidence(
                trigger_name="programme_or_standard",
                evidenced=True,
                source_locator="docs/source/verra.pdf",
                evidence_sha256=_SHA_B,
                owner_approved=False,
            ),
        ),
        schedule=schedule,
        require_zero_until_triggered=False,
    )
    assert receipt.trigger_count_satisfied == 0
    assert receipt.revenue_permitted is False
    assert len(receipt.owner_questions) == 3


def test_all_three_authenticated_triggers_permit_non_kpi_receipt() -> None:
    contract = CarbonCreditContract(
        enabled=True,
        project_life_years=2,
        gross_eligible_tco2e_per_year=1000.0,
        price_usd_per_tco2e=10.0,
    )
    schedule = evaluate_carbon_credit_schedule(contract)
    receipt = evaluate_carbon_trigger_guard(
        contract, _all_three_triggers(), schedule=schedule
    )
    assert receipt.trigger_count_satisfied == 3
    assert receipt.all_triggers_verified is True
    assert receipt.revenue_permitted is True
    assert receipt.covenant_eligible is False
    assert receipt.included_in_canonical_kpis is False
    assert receipt.owner_questions == ()


def test_rejects_covenant_kpi_smuggling_and_malformed_evidence() -> None:
    with pytest.raises(CarbonTriggerGuardError, match="debt covenants"):
        evaluate_carbon_trigger_guard(CarbonCreditContract(covenant_eligible=True))

    with pytest.raises(CarbonTriggerGuardError, match="canonical KPIs"):
        evaluate_carbon_trigger_guard(
            CarbonCreditContract(included_in_canonical_kpis=True)
        )

    with pytest.raises(CarbonTriggerGuardError, match="CarbonCreditContract"):
        evaluate_carbon_trigger_guard("bad")  # type: ignore[arg-type]

    with pytest.raises(CarbonTriggerGuardError, match="CarbonCreditSchedule"):
        evaluate_carbon_trigger_guard(
            CarbonCreditContract(), schedule="bad"  # type: ignore[arg-type]
        )

    with pytest.raises(CarbonTriggerGuardError, match="CarbonTriggerEvidence"):
        evaluate_carbon_trigger_guard(
            CarbonCreditContract(), ["bad"]  # type: ignore[list-item]
        )

    dup = (_all_three_triggers()[0], _all_three_triggers()[0])
    with pytest.raises(CarbonTriggerGuardError, match="Duplicate trigger_name"):
        evaluate_carbon_trigger_guard(CarbonCreditContract(), dup)

    with pytest.raises(CarbonTriggerGuardError, match="Unsupported trigger_name"):
        CarbonTriggerEvidence(
            trigger_name="unknown",  # type: ignore[arg-type]
            evidenced=False,
        )

    with pytest.raises(CarbonTriggerGuardError, match="source_locator"):
        CarbonTriggerEvidence(
            trigger_name="named_project",
            evidenced=True,
            source_locator="  ",
            evidence_sha256=_SHA_A,
        )

    with pytest.raises(CarbonTriggerGuardError, match="evidence_sha256"):
        CarbonTriggerEvidence(
            trigger_name="named_project",
            evidenced=True,
            source_locator="docs/a.pdf",
            evidence_sha256="not-hex",
        )
