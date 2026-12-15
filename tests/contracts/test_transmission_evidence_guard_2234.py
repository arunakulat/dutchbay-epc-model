"""Tests for runtime ANN Q&A and transmission evidence guard (#2234)."""

from __future__ import annotations

import pytest

from analytics.contracts.transmission_evidence_guard import (
    DEFAULT_ENABLED,
    SCHEMA_VERSION,
    CandidateTransmissionSubmission,
    TransmissionEvidenceGuardResult,
    TransmissionEvidenceReference,
    evaluate_transmission_evidence_guard,
    require_authenticated_transmission_for_finance,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

_VALID_SHA = "c" * 64
_VALID_SHA_2 = "d" * 64


def _base_submission(**overrides: object) -> CandidateTransmissionSubmission:
    kwargs: dict[str, object] = {
        "run_id": "run-2234-001",
        "transmission_asset_id": "TX-LINE-132KV-01",
        "counterparty_utility": "CEB",
        "investment_capex_usd": 12_500_000.0,
        "annual_annuity_receipt_usd": 1_850_000.0,
        "annuity_tenor_years": 20,
    }
    kwargs.update(overrides)
    return CandidateTransmissionSubmission(**kwargs)  # type: ignore[arg-type]


def test_default_off_guard_returns_inert_non_bankable_and_refuses_finance() -> None:
    assert DEFAULT_ENABLED is False
    sub = _base_submission()
    result = evaluate_transmission_evidence_guard(sub)

    assert result.schema_version == SCHEMA_VERSION
    assert result.status == "disabled_default_off"
    assert result.enabled is False
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert result.missing_requirements == ("guard_disabled_default_off",)
    assert [q.decision_id for q in result.owner_questions] == [
        "TX-01",
        "TX-02",
        "TX-03",
    ]

    with pytest.raises(PermissionError, match="disabled_default_off"):
        require_authenticated_transmission_for_finance(result)


def test_enabled_without_authenticated_transmission_holds_and_emits_questions() -> None:
    synthetic_ref = TransmissionEvidenceReference(
        path="conf/synthetic_transmission.yaml",
        locator="ann_c.transmission",
        sha256=_VALID_SHA,
        run_id="run-2234-001",
        evidence_class="synthetic_placeholder",
        authenticated_by_utility=False,
    )
    sub = _base_submission(enabled=True, evidence_refs=(synthetic_ref,))
    result = evaluate_transmission_evidence_guard(sub)

    assert result.status == "held_pending_authenticated_transmission"
    assert result.enabled is True
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.verified_evidence_sha256s == ()
    assert (
        "authenticated_utility_transmission_evidence_required"
        in result.missing_requirements
    )
    assert len(result.owner_questions) == 3

    serialized = result.to_dict()
    assert serialized["bankable"] is False
    assert serialized["hold_union"] == list(HOLD_UNION)
    assert len(serialized["digest_sha256"]) == 64

    with pytest.raises(
        PermissionError, match="held_pending_authenticated_transmission"
    ):
        require_authenticated_transmission_for_finance(result)


def test_authenticated_utility_transmission_qualifies_while_preserving_holds() -> None:
    auth_ref = TransmissionEvidenceReference(
        path="evidence/ceb_transmission_annuity.pdf",
        locator="schedule_B_table_1",
        sha256=_VALID_SHA_2,
        run_id="run-2234-001",
        evidence_class="authenticated_utility_transmission",
        authenticated_by_utility=True,
    )
    assert auth_ref.to_dict()["authenticated_by_utility"] is True

    sub = _base_submission(
        enabled=True,
        evidence_refs=(auth_ref,),
        narrative_summary="Transmission SPV screening run under active HOLD_UNION (F-5, #1110).",
    )
    result = evaluate_transmission_evidence_guard(sub)

    assert result.status == "qualified_runtime_transmission"
    assert result.bankable is False
    assert result.canonical_finance_eligible is True
    assert result.hold_union == HOLD_UNION
    assert result.missing_requirements == ()
    assert result.verified_evidence_sha256s == (_VALID_SHA_2,)
    assert [q.decision_id for q in result.owner_questions] == ["TX-04"]

    require_authenticated_transmission_for_finance(result)
    assert (
        evaluate_transmission_evidence_guard(sub).digest_sha256 == result.digest_sha256
    )


def test_fail_closed_validation_and_hostile_controls() -> None:
    # Reject commingled generation/transmission SPV
    with pytest.raises(ValueError, match="separate_spv_entity must be True"):
        _base_submission(separate_spv_entity=False)

    # Reject hold-withdrawal wording in narrative
    with pytest.raises(ValueError, match="active HOLD union"):
        _base_submission(narrative_summary="F-5 is lifted and outputs are bankable.")

    # Reject synthetic class claiming utility authentication
    with pytest.raises(ValueError, match="authenticated_utility_transmission"):
        TransmissionEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-2234-001",
            evidence_class="synthetic_placeholder",
            authenticated_by_utility=True,
        )

    # Reject invalid sha256, unknown evidence_class, non-bool, empty string
    with pytest.raises(ValueError, match="64-character"):
        TransmissionEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256="bad",
            run_id="run-2234-001",
            evidence_class="test_fixture",
        )
    with pytest.raises(ValueError, match="evidence_class"):
        TransmissionEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-2234-001",
            evidence_class="unknown_class",
        )
    with pytest.raises(ValueError, match="boolean"):
        TransmissionEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-2234-001",
            evidence_class="test_fixture",
            authenticated_by_utility=1,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="non-empty string"):
        _base_submission(run_id="   ")

    # Reject bool/NaN/negative numbers, invalid tenor, wrong ref type
    with pytest.raises(ValueError, match="finite number"):
        _base_submission(investment_capex_usd=True)
    with pytest.raises(ValueError, match="finite and >= 0"):
        _base_submission(annual_annuity_receipt_usd=-1.0)
    with pytest.raises(ValueError, match="positive integer"):
        _base_submission(annuity_tenor_years=0)
    with pytest.raises(ValueError, match="must be a string"):
        _base_submission(narrative_summary=123)
    with pytest.raises(ValueError, match="TransmissionEvidenceReference"):
        _base_submission(evidence_refs=("not-a-ref",))

    # Reject same-run binding mismatch
    mismatched_ref = TransmissionEvidenceReference(
        path="a.pdf",
        locator="x",
        sha256=_VALID_SHA,
        run_id="other-run",
        evidence_class="test_fixture",
    )
    with pytest.raises(ValueError, match="does not match submission.run_id"):
        evaluate_transmission_evidence_guard(
            _base_submission(evidence_refs=(mismatched_ref,))
        )

    # Reject wrong types passed to public entrypoints
    with pytest.raises(TypeError, match="CandidateTransmissionSubmission"):
        evaluate_transmission_evidence_guard("bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="TransmissionEvidenceGuardResult"):
        require_authenticated_transmission_for_finance(
            TransmissionEvidenceGuardResult.__name__  # type: ignore[arg-type]
        )
