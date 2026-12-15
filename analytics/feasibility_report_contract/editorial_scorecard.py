"""Read-only Report Writer editorial quality scorecard and cold-start verifier.

Consumes an already-verified ``EditorialRegisterReceipt`` (#2430), the canonical
20-section taxonomy from ``analytics.feasibility_sections``, and a cold-start
handover manifest. This module never renders reports, alters HOLD gates, or
grants Report Writer GO, qualification, or release authority.
"""

from __future__ import annotations

from collections import Counter
from typing import Final, Literal

from pydantic import model_validator

from analytics.feasibility_sections import load_feasibility_taxonomy

from .editorial_projection import EditorialRegisterReceipt
from .vocabulary import Identifier, NonEmptyText, Sha256Hex, StrictFrozenModel

MANDATORY_HOLD_GATES: Final[tuple[str, ...]] = (
    "HOLD-79-80",
    "HOLD-1110",
    "F-5",
    "TEST-02",
)


class SectionCrosswalkRow(StrictFrozenModel):
    """Canonical section skeleton status without substantive manuscript content."""

    section_id: Identifier
    status: Literal["skeleton_ready", "held", "pending", "not_applicable"]
    reason: NonEmptyText
    claim_ref: Identifier | None = None

    @model_validator(mode="after")
    def _check_claim_binding(self) -> SectionCrosswalkRow:
        if (self.status == "skeleton_ready") != (self.claim_ref is not None):
            raise ValueError("skeleton_ready requires exactly one claim_ref")
        return self


class SectionCrosswalk(StrictFrozenModel):
    """Complete 20-section crosswalk keyed to ``config/feasibility_sections.yaml``."""

    report_id: Identifier
    run_id: Identifier
    rows: tuple[SectionCrosswalkRow, ...]

    @model_validator(mode="after")
    def _check_canonical_sections(self) -> SectionCrosswalk:
        expected = tuple(load_feasibility_taxonomy().section_names)
        actual = tuple(row.section_id for row in self.rows)
        if len(actual) != len(expected) or set(actual) != set(expected):
            raise ValueError(
                f"section crosswalk requires all {len(expected)} unique canonical sections"
            )
        return self


class EditorialHandoverManifest(StrictFrozenModel):
    """Cold-start handover manifest preserving custody, SHA pins, and active HOLDs."""

    report_id: Identifier
    run_id: Identifier
    predecessor_record_id: Identifier
    successor_record_id: Identifier
    master_revision: NonEmptyText
    source_manifest_sha256: Sha256Hex
    preserved_hold_gates: tuple[Identifier, ...]
    successor_readback_verified: bool
    unresolved_blockers: tuple[NonEmptyText, ...] = ()

    @model_validator(mode="after")
    def _check_custody_and_holds(self) -> EditorialHandoverManifest:
        if self.predecessor_record_id == self.successor_record_id:
            raise ValueError("predecessor and successor record IDs must be distinct")
        missing = sorted(set(MANDATORY_HOLD_GATES) - set(self.preserved_hold_gates))
        if missing:
            raise ValueError(
                f"mandatory HOLD gates must be preserved: {', '.join(missing)}"
            )
        return self


class EditorialQualityScorecard(StrictFrozenModel):
    """Measured editorial preparation & cold-start scorecard; never grants GO."""

    report_id: Identifier
    run_id: Identifier
    register_total: int
    register_artifact_bound_count: int
    register_held_count: int
    register_pending_count: int
    register_not_applicable_count: int
    section_total: int
    section_skeleton_ready_count: int
    section_held_count: int
    section_pending_count: int
    section_not_applicable_count: int
    cold_start_status: Literal["verified", "incomplete", "blocked"]
    preserved_hold_gates: tuple[Identifier, ...]
    unresolved_blockers: tuple[NonEmptyText, ...]
    qualification: Literal["not_evaluated"] = "not_evaluated"
    report_go: Literal[False] = False
    release_authorized: Literal[False] = False


def evaluate_editorial_scorecard(
    receipt: EditorialRegisterReceipt,
    crosswalk: SectionCrosswalk,
    handover: EditorialHandoverManifest,
) -> EditorialQualityScorecard:
    """Compute a deterministic editorial scorecard and cold-start readiness status.

    The caller must independently verify underlying artifact bytes, source
    manifests, and successor readback. This helper never upgrades qualification
    or authorizes Report Writer GO or report release.
    """
    identities = {
        (receipt.report_id, receipt.run_id),
        (crosswalk.report_id, crosswalk.run_id),
        (handover.report_id, handover.run_id),
    }
    if len(identities) != 1:
        raise ValueError("editorial scorecard report/run identity mismatch")

    reg_counts = Counter(row.status for row in receipt.dispositions)
    sec_counts = Counter(row.status for row in crosswalk.rows)

    if handover.unresolved_blockers:
        cold_start_status: Literal["verified", "incomplete", "blocked"] = "blocked"
    elif not handover.successor_readback_verified:
        cold_start_status = "incomplete"
    else:
        cold_start_status = "verified"

    return EditorialQualityScorecard(
        report_id=receipt.report_id,
        run_id=receipt.run_id,
        register_total=len(receipt.dispositions),
        register_artifact_bound_count=reg_counts["artifact_bound"],
        register_held_count=reg_counts["held"],
        register_pending_count=reg_counts["pending"],
        register_not_applicable_count=reg_counts["not_applicable"],
        section_total=len(crosswalk.rows),
        section_skeleton_ready_count=sec_counts["skeleton_ready"],
        section_held_count=sec_counts["held"],
        section_pending_count=sec_counts["pending"],
        section_not_applicable_count=sec_counts["not_applicable"],
        cold_start_status=cold_start_status,
        preserved_hold_gates=handover.preserved_hold_gates,
        unresolved_blockers=handover.unresolved_blockers,
    )
