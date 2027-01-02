"""Read-only editorial register index over canonical report artifacts.

An artifact digest match establishes identity, not evidence qualification.
This projection never changes report grades, release status or producer records.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Literal

from pydantic import model_validator

from .package import FeasibilityReportPackage
from .vocabulary import Identifier, NonEmptyText, Sha256Hex, StrictFrozenModel

REGISTER_IDS: Final = (
    *(f"REG-{i:02d}" for i in range(1, 7)),
    *(f"ESG-{i:02d}" for i in range(1, 9)),
    "VIS-REG-01",
)


class EditorialRegisterDisposition(StrictFrozenModel):
    """Presentation disposition, deliberately not a qualification certificate."""

    register_id: Identifier
    status: Literal["artifact_bound", "held", "pending", "not_applicable"]
    reason: NonEmptyText
    artifact_id: Identifier | None = None

    @model_validator(mode="after")
    def _check_artifact_binding(self) -> EditorialRegisterDisposition:
        if (self.status == "artifact_bound") != (self.artifact_id is not None):
            raise ValueError("artifact_bound requires exactly one artifact reference")
        return self


class EditorialRegisterProjection(StrictFrozenModel):
    report_id: Identifier
    run_id: Identifier
    dispositions: tuple[EditorialRegisterDisposition, ...]

    @model_validator(mode="after")
    def _check_coverage(self) -> EditorialRegisterProjection:
        ids = tuple(row.register_id for row in self.dispositions)
        if len(ids) != len(REGISTER_IDS) or set(ids) != set(REGISTER_IDS):
            raise ValueError("editorial projection requires all 15 unique register IDs")
        return self


class EditorialRegisterReceipt(StrictFrozenModel):
    """Identity-only receipt; no achieved grade or release authority."""

    report_id: Identifier
    run_id: Identifier
    dispositions: tuple[EditorialRegisterDisposition, ...]
    artifact_digests: tuple[tuple[Identifier, Sha256Hex], ...]
    qualification: Literal["not_evaluated"] = "not_evaluated"

    @model_validator(mode="after")
    def _check_coverage_and_digest_reciprocity(self) -> EditorialRegisterReceipt:
        ids = tuple(row.register_id for row in self.dispositions)
        if len(ids) != len(REGISTER_IDS) or set(ids) != set(REGISTER_IDS):
            raise ValueError("editorial receipt requires all 15 unique register IDs")
        bound_artifact_ids = {
            row.artifact_id for row in self.dispositions if row.artifact_id is not None
        }
        digest_artifact_ids = tuple(aid for aid, _ in self.artifact_digests)
        if len(digest_artifact_ids) != len(set(digest_artifact_ids)):
            raise ValueError(
                "editorial receipt artifact_digests cannot contain duplicate artifact IDs"
            )
        if set(digest_artifact_ids) != bound_artifact_ids:
            raise ValueError(
                "editorial receipt artifact_digests must match bound disposition artifact IDs"
            )
        return self


def verify_editorial_projection(
    package: FeasibilityReportPackage,
    projection: EditorialRegisterProjection,
    *,
    expected_digests: Mapping[str, str],
) -> EditorialRegisterReceipt:
    """Check canonical identity and externally retained digest expectations.

    The caller must independently establish the expected digest mapping and
    artifact content. This function does not open files or authenticate sources.
    """
    if (projection.report_id, projection.run_id) != (
        package.identity.report_id,
        package.identity.run_id,
    ):
        raise ValueError("editorial projection report/run identity mismatch")
    artifacts = {row.artifact_id: row for row in package.artifact_manifest.records}
    selected: dict[str, str] = {}
    for row in projection.dispositions:
        if row.artifact_id is None:
            continue
        artifact = artifacts.get(row.artifact_id)
        if artifact is None:
            raise ValueError("unknown canonical artifact reference")
        if (artifact.report_id, artifact.run_id) != (
            projection.report_id,
            projection.run_id,
        ):
            raise ValueError("foreign canonical artifact")
        digest = artifact.content_digest.value
        if expected_digests.get(row.artifact_id) != digest:
            raise ValueError("missing or mismatched independent digest pin")
        selected[row.artifact_id] = digest
    if set(expected_digests) != set(selected):
        raise ValueError("independent digest inventory must match selected artifacts")
    by_id = {row.register_id: row for row in projection.dispositions}
    return EditorialRegisterReceipt(
        report_id=projection.report_id,
        run_id=projection.run_id,
        dispositions=tuple(by_id[rid] for rid in REGISTER_IDS),
        artifact_digests=tuple(sorted(selected.items())),
    )
