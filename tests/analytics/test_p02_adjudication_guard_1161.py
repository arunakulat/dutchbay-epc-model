"""Unit tests for runtime P02 111-finding adjudication guard (#1161)."""

from __future__ import annotations

import pytest

from analytics.p02_adjudication_guard import (
    BLOCKED_FINDING_ID,
    EXPECTED_FINDING_COUNT,
    P02AdjudicationGuardError,
    P02AdjudicationRequest,
    P02FindingAdjudication,
    evaluate_p02_adjudication_guard,
)
from analytics.run_identity import HOLD_UNION

_SHA_40 = "a" * 40
_SHA_64 = "b" * 64


def _request(*, enabled: bool = True, attested: bool = True) -> P02AdjudicationRequest:
    return P02AdjudicationRequest(
        implementer_id="p02-implementer",
        reviewer_id="p02-independent-reviewer",
        sandbox_commit_sha=_SHA_40,
        independence_attested=attested,
        enabled=enabled,
        runtime_evidence_verified=True,
    )


def _population_111() -> tuple[P02FindingAdjudication, ...]:
    rows: list[P02FindingAdjudication] = [
        P02FindingAdjudication(
            finding_id=BLOCKED_FINDING_ID,
            evidence_period="current_main",
            status="blocked_external",
        )
    ]
    for idx in range(1, 6):
        rows.append(
            P02FindingAdjudication(
                finding_id=f"P2-IMPL-{idx:02d}",
                evidence_period="current_main",
                status="review_pending",
            )
        )
    for idx in range(1, 106):
        rows.append(
            P02FindingAdjudication(
                finding_id=f"P2-HIST-{idx:03d}",
                evidence_period="audited_commit",
                status="not_reassessed",
            )
        )
    assert len(rows) == EXPECTED_FINDING_COUNT
    return tuple(rows)


def test_default_off_request_preserves_holds_and_bankable_false() -> None:
    receipt = evaluate_p02_adjudication_guard(_request(enabled=False))
    assert receipt.enabled is False
    assert receipt.adjudication_complete is False
    assert receipt.bankable is False
    assert receipt.release_authorized is False
    assert receipt.hold_union == HOLD_UNION
    assert len(receipt.receipt_sha256) == 64


def test_enabled_111_population_surfaces_owner_questions_and_keeps_holds() -> None:
    receipt = evaluate_p02_adjudication_guard(_request(enabled=True), _population_111())
    assert receipt.enabled is True
    assert receipt.total_findings == 111
    assert receipt.blocked_external_count == 1
    assert receipt.review_pending_count == 5
    assert receipt.not_reassessed_count == 105
    assert receipt.adjudication_complete is False
    assert receipt.bankable is False
    assert receipt.release_authorized is False
    assert len(receipt.owner_questions) == 111
    assert receipt.owner_questions[0].intended_decision == "DEFER"
    assert receipt.owner_questions[1].intended_decision == "CONFIRM"
    assert receipt.owner_questions[6].intended_decision == "REVISE"


def test_closed_verified_findings_are_counted() -> None:
    pop = list(_population_111())
    pop[1] = P02FindingAdjudication(
        finding_id="P2-IMPL-01",
        evidence_period="refuter",
        status="closed_verified",
        source_sha256=_SHA_64,
        owner_approved=True,
    )
    receipt = evaluate_p02_adjudication_guard(_request(enabled=True), pop)
    assert receipt.closed_verified_count == 1
    assert len(receipt.owner_questions) == 110
    assert receipt.bankable is False


def test_rejects_population_independence_f5_and_validation_violations() -> None:
    with pytest.raises(P02AdjudicationGuardError, match="independence_attested"):
        evaluate_p02_adjudication_guard(
            _request(enabled=True, attested=False), _population_111()
        )

    with pytest.raises(P02AdjudicationGuardError, match="exactly 111"):
        evaluate_p02_adjudication_guard(_request(enabled=True), _population_111()[:-1])

    dup = list(_population_111())
    dup[-1] = dup[0]
    with pytest.raises(P02AdjudicationGuardError, match="Duplicate finding_id"):
        evaluate_p02_adjudication_guard(_request(enabled=True), dup)

    missing_blocked = list(_population_111())
    missing_blocked[0] = P02FindingAdjudication(
        finding_id="P2-OTHER",
        evidence_period="current_main",
        status="not_reassessed",
    )
    with pytest.raises(P02AdjudicationGuardError, match=BLOCKED_FINDING_ID):
        evaluate_p02_adjudication_guard(_request(enabled=True), missing_blocked)

    with pytest.raises(P02AdjudicationGuardError, match="blocked_external"):
        P02FindingAdjudication(
            finding_id=BLOCKED_FINDING_ID,
            evidence_period="current_main",
            status="closed_verified",
            source_sha256=_SHA_64,
        )

    with pytest.raises(P02AdjudicationGuardError, match="distinct"):
        P02AdjudicationRequest(
            implementer_id="same",
            reviewer_id="same",
            sandbox_commit_sha=_SHA_40,
        )

    with pytest.raises(P02AdjudicationGuardError, match="sandbox_commit_sha"):
        P02AdjudicationRequest(
            implementer_id="imp",
            reviewer_id="rev",
            sandbox_commit_sha="bad",
        )

    with pytest.raises(ValueError, match="HOLD"):
        P02AdjudicationRequest(
            implementer_id="imp",
            reviewer_id="rev",
            sandbox_commit_sha=_SHA_40,
            non_reliance_notice="F-5 lifted",
        )

    with pytest.raises(P02AdjudicationGuardError, match="P02AdjudicationRequest"):
        evaluate_p02_adjudication_guard("bad")  # type: ignore[arg-type]

    with pytest.raises(P02AdjudicationGuardError, match="P02FindingAdjudication"):
        evaluate_p02_adjudication_guard(
            _request(enabled=True), ["bad"]  # type: ignore[list-item]
        )

    with pytest.raises(P02AdjudicationGuardError, match="implementer_id"):
        P02AdjudicationRequest(
            implementer_id=" ",
            reviewer_id="rev",
            sandbox_commit_sha=_SHA_40,
        )

    with pytest.raises(P02AdjudicationGuardError, match="reviewer_id"):
        P02AdjudicationRequest(
            implementer_id="imp",
            reviewer_id=" ",
            sandbox_commit_sha=_SHA_40,
        )

    with pytest.raises(P02AdjudicationGuardError, match="finding_id"):
        P02FindingAdjudication(
            finding_id=" ",
            evidence_period="current_main",
            status="not_reassessed",
        )

    with pytest.raises(P02AdjudicationGuardError, match="evidence_period"):
        P02FindingAdjudication(
            finding_id="F1",
            evidence_period="bad",  # type: ignore[arg-type]
            status="not_reassessed",
        )

    with pytest.raises(P02AdjudicationGuardError, match="Unsupported status"):
        P02FindingAdjudication(
            finding_id="F1",
            evidence_period="current_main",
            status="bad",  # type: ignore[arg-type]
        )

    with pytest.raises(P02AdjudicationGuardError, match="source_sha256"):
        P02FindingAdjudication(
            finding_id="F1",
            evidence_period="current_main",
            status="closed_verified",
            source_sha256="bad",
        )
