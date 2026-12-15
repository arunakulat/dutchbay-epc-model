"""Synthetic structural and cold-start tests for editorial_scorecard; not report GO."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from analytics.feasibility_report_contract.editorial_projection import (
    REGISTER_IDS,
    EditorialRegisterDisposition,
    EditorialRegisterProjection,
    EditorialRegisterReceipt,
    verify_editorial_projection,
)
from analytics.feasibility_report_contract.editorial_scorecard import (
    MANDATORY_HOLD_GATES,
    EditorialHandoverManifest,
    SectionCrosswalk,
    SectionCrosswalkRow,
    evaluate_editorial_scorecard,
)
from analytics.feasibility_sections import load_feasibility_taxonomy
from tests.contracts.test_feasibility_report_machine_contract import _build_package

_DIGEST = "a" * 64


def _receipt() -> EditorialRegisterReceipt:
    package = _build_package()
    projection = EditorialRegisterProjection(
        report_id=package.identity.report_id,
        run_id=package.identity.run_id,
        dispositions=tuple(
            EditorialRegisterDisposition(
                register_id=rid, status="held", reason="Held pending evidence"
            )
            for rid in REGISTER_IDS
        ),
    )
    return verify_editorial_projection(package, projection, expected_digests={})


def _crosswalk(
    report_id: str,
    run_id: str,
    *,
    first_ready: bool = False,
) -> SectionCrosswalk:
    sections = load_feasibility_taxonomy().section_names
    rows = []
    for idx, sec in enumerate(sections):
        if idx == 0 and first_ready:
            rows.append(
                SectionCrosswalkRow(
                    section_id=sec,
                    status="skeleton_ready",
                    reason="Synthetic skeleton ready",
                    claim_ref="claim-001",
                )
            )
        else:
            rows.append(
                SectionCrosswalkRow(
                    section_id=sec,
                    status="held",
                    reason="Held pending effective gate",
                )
            )
    return SectionCrosswalk(report_id=report_id, run_id=run_id, rows=tuple(rows))


def _handover(
    report_id: str,
    run_id: str,
    *,
    readback_verified: bool = True,
    blockers: tuple[str, ...] = (),
) -> EditorialHandoverManifest:
    return EditorialHandoverManifest(
        report_id=report_id,
        run_id=run_id,
        predecessor_record_id="rw-session-01",
        successor_record_id="rw-session-02",
        master_revision="rev-2026-12-15",
        source_manifest_sha256=_DIGEST,
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        successor_readback_verified=readback_verified,
        unresolved_blockers=blockers,
    )


def test_verified_cold_start_scorecard_never_grants_go() -> None:
    receipt = _receipt()
    crosswalk = _crosswalk(receipt.report_id, receipt.run_id, first_ready=True)
    handover = _handover(receipt.report_id, receipt.run_id, readback_verified=True)

    card = evaluate_editorial_scorecard(receipt, crosswalk, handover)
    assert card.register_total == 15
    assert card.register_held_count == 15
    assert card.section_total == 20
    assert card.section_skeleton_ready_count == 1
    assert card.section_held_count == 19
    assert card.cold_start_status == "verified"
    assert card.qualification == "not_evaluated"
    assert card.report_go is False
    assert card.release_authorized is False


def test_incomplete_when_successor_readback_unverified() -> None:
    receipt = _receipt()
    crosswalk = _crosswalk(receipt.report_id, receipt.run_id)
    handover = _handover(receipt.report_id, receipt.run_id, readback_verified=False)

    card = evaluate_editorial_scorecard(receipt, crosswalk, handover)
    assert card.cold_start_status == "incomplete"
    assert card.report_go is False


def test_blocked_when_unresolved_blockers_present() -> None:
    receipt = _receipt()
    crosswalk = _crosswalk(receipt.report_id, receipt.run_id)
    handover = _handover(
        receipt.report_id,
        receipt.run_id,
        readback_verified=True,
        blockers=("Awaiting #2437 decoupling",),
    )

    card = evaluate_editorial_scorecard(receipt, crosswalk, handover)
    assert card.cold_start_status == "blocked"
    assert card.unresolved_blockers == ("Awaiting #2437 decoupling",)


@pytest.mark.parametrize("kind", ["missing", "duplicate", "unknown"])
def test_crosswalk_requires_all_20_canonical_sections(kind: str) -> None:
    receipt = _receipt()
    crosswalk = _crosswalk(receipt.report_id, receipt.run_id)
    rows = list(crosswalk.rows)
    if kind == "missing":
        rows.pop()
    elif kind == "duplicate":
        rows[-1] = rows[0]
    else:
        rows[-1] = SectionCrosswalkRow(
            section_id="invented_section", status="held", reason="Bad"
        )
    with pytest.raises(ValidationError, match="20 unique canonical sections"):
        SectionCrosswalk(
            report_id=receipt.report_id, run_id=receipt.run_id, rows=tuple(rows)
        )


def test_held_section_cannot_smuggle_claim_ref() -> None:
    with pytest.raises(ValidationError, match="skeleton_ready"):
        SectionCrosswalkRow(
            section_id="executive_investment_thesis",
            status="held",
            reason="Held",
            claim_ref="claim-001",
        )


def test_skeleton_ready_requires_claim_ref() -> None:
    with pytest.raises(ValidationError, match="skeleton_ready"):
        SectionCrosswalkRow(
            section_id="executive_investment_thesis",
            status="skeleton_ready",
            reason="Ready without claim",
        )


def test_handover_rejects_self_handover_and_dropped_hold() -> None:
    receipt = _receipt()
    with pytest.raises(ValidationError, match="distinct"):
        EditorialHandoverManifest(
            report_id=receipt.report_id,
            run_id=receipt.run_id,
            predecessor_record_id="same-id",
            successor_record_id="same-id",
            master_revision="rev-1",
            source_manifest_sha256=_DIGEST,
            preserved_hold_gates=MANDATORY_HOLD_GATES,
            successor_readback_verified=True,
        )

    with pytest.raises(ValidationError, match="mandatory HOLD gates"):
        EditorialHandoverManifest(
            report_id=receipt.report_id,
            run_id=receipt.run_id,
            predecessor_record_id="rw-1",
            successor_record_id="rw-2",
            master_revision="rev-1",
            source_manifest_sha256=_DIGEST,
            preserved_hold_gates=("HOLD-79-80", "F-5"),
            successor_readback_verified=True,
        )


def test_identity_mismatch_rejected() -> None:
    receipt = _receipt()
    crosswalk = _crosswalk(receipt.report_id, "foreign-run")
    handover = _handover(receipt.report_id, receipt.run_id)
    with pytest.raises(ValueError, match="identity mismatch"):
        evaluate_editorial_scorecard(receipt, crosswalk, handover)
