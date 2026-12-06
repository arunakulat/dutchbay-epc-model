"""Validate SPECTRUM context receipts against external expectations.

This pure contract does not authenticate sources, discover missing obligations,
read artifacts, establish authority, or certify host memory.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

Ref = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/#@-]*$")
]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitSha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
Audience = Literal["public", "private"]


class _ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class KnowledgeRecord(_ClosedModel):
    """A compact knowledge entry and its retrieval lineage."""

    id: Identifier
    source_ref: Ref
    source_sha256: Sha256 | None
    audience: Audience
    classification: Literal[
        "canonical_policy",
        "owner_decision",
        "source_evidence",
        "historical_claim",
        "assumption",
        "untrusted_input",
    ]
    evidence_state: Literal["declared", "observed", "verified", "unavailable"]
    disposition: Literal["retained", "excluded", "superseded", "conflict", "gap"]
    summary: Ref
    reason: Ref
    superseded_by: Identifier | None
    supersession_authority: Ref | None

    @model_validator(mode="after")
    def check_lineage(self) -> Self:
        """Require explicit, complete supersession and evidence metadata."""
        if self.disposition == "superseded":
            if not self.superseded_by or not self.supersession_authority:
                raise ValueError("supersession requires replacement and authority")
        elif self.superseded_by is not None or self.supersession_authority is not None:
            raise ValueError("unexpected supersession metadata")
        if self.evidence_state == "verified" and self.source_sha256 is None:
            raise ValueError("verified source requires digest")
        if self.evidence_state == "unavailable" and self.disposition not in {
            "gap",
            "conflict",
            "excluded",
        }:
            raise ValueError("unavailable evidence cannot be retained or superseded")
        if self.disposition == "gap" and self.evidence_state != "unavailable":
            raise ValueError("gap must identify unavailable evidence")
        return self


class OpenConstraint(_ClosedModel):
    """An unresolved obligation or active HOLD, not an approval."""

    id: Identifier
    source_ref: Ref
    audience: Audience
    reason: Ref


class Persistence(_ClosedModel):
    """Separate durable snapshot claim, never a host-memory claim."""

    status: Literal["not_persisted", "declared", "verified"]
    location: Ref | None
    artifact_sha256: Sha256 | None
    limitations: Ref

    @model_validator(mode="after")
    def check_claim(self) -> Self:
        """Reject contradictory or incomplete persistence claims."""
        if self.status == "not_persisted":
            if self.location is not None or self.artifact_sha256 is not None:
                raise ValueError("non-persisted receipt cannot claim artifact")
        elif self.location is None:
            raise ValueError("persistence requires location")
        if self.status == "verified" and self.artifact_sha256 is None:
            raise ValueError("verified persistence requires digest")
        return self


class ContextReceipt(_ClosedModel):
    """Versioned closed-schema context receipt."""

    schema_id: Literal["spectrum.context_receipt.v1"]
    mission: Ref
    task_id: Identifier
    session_id: Identifier
    base_sha: GitSha
    authority_ref: Ref
    event: Literal[
        "init",
        "sync",
        "compact",
        "audit",
        "persist",
        "handover",
        "status",
        "close",
        "recovery",
        "milestone",
        "transition",
        "full",
    ]
    timestamp: Ref
    audience: Audience
    predecessor_sha256: Sha256 | None
    knowledge: list[KnowledgeRecord]
    obligations: list[OpenConstraint]
    holds: list[OpenConstraint]
    persistence: Persistence

    @model_validator(mode="after")
    def check_structure(self) -> Self:
        """Check ordering, lineage and explicit audience boundaries."""
        timestamp = datetime.fromisoformat(self.timestamp)
        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("timestamp requires UTC offset")
        for records in (self.knowledge, self.obligations, self.holds):
            ids = [record.id for record in records]
            if ids != sorted(set(ids)):
                raise ValueError("record IDs must be unique and sorted")
            if self.audience == "public" and any(
                record.audience != "public" for record in records
            ):
                raise ValueError("private record in public receipt")
        by_id = {record.id: record for record in self.knowledge}
        for record in self.knowledge:
            if record.disposition == "superseded":
                replacement = by_id.get(record.superseded_by or "")
                if replacement is None or replacement.disposition != "retained":
                    raise ValueError(
                        "supersession must point to a retained replacement"
                    )
                if replacement.classification in {"assumption", "untrusted_input"}:
                    raise ValueError("untrusted or assumed supersession replacement")
        return self


@dataclass(frozen=True)
class ReceiptExpectations:
    """Independent task, source, continuity and artifact expectations.

    Callers must obtain these from controlling records, not the candidate.
    Completeness and authority of the supplied inventory require review.
    """

    mission: str
    task_id: str
    session_id: str
    base_sha: str
    authority_ref: str
    audience: Audience
    predecessor_sha256: str | None
    required_knowledge: Mapping[str, str]
    required_obligations: Mapping[str, str]
    required_holds: Mapping[str, str]
    permitted_supersessions: frozenset[tuple[str, str, str]]
    verified_sources: Mapping[str, str]
    verified_artifact: tuple[str, str] | None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError(f"non-JSON constant: {value}")


def validate_context_receipt(
    raw: str, expectations: ReceiptExpectations
) -> ContextReceipt:
    """Validate one candidate against independent, externally obtained anchors.

    Raises ValueError (including Pydantic ValidationError) on a mismatch.
    A returned model is a structural result only, not a reliance disposition.
    """
    receipt = ContextReceipt.model_validate(
        json.loads(
            raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    )
    binding = (
        receipt.mission,
        receipt.task_id,
        receipt.session_id,
        receipt.base_sha,
        receipt.authority_ref,
        receipt.audience,
        receipt.predecessor_sha256,
    )
    expected_binding = (
        expectations.mission,
        expectations.task_id,
        expectations.session_id,
        expectations.base_sha,
        expectations.authority_ref,
        expectations.audience,
        expectations.predecessor_sha256,
    )
    if binding != expected_binding:
        raise ValueError("receipt binding differs from external expectations")
    active_knowledge = {
        entry.id: entry.source_ref
        for entry in receipt.knowledge
        if entry.disposition != "excluded"
    }
    inventories = (
        (active_knowledge, expectations.required_knowledge),
        (
            {entry.id: entry.source_ref for entry in receipt.obligations},
            expectations.required_obligations,
        ),
        (
            {entry.id: entry.source_ref for entry in receipt.holds},
            expectations.required_holds,
        ),
    )
    for actual, required in inventories:
        if any(actual.get(key) != ref for key, ref in required.items()):
            raise ValueError("required record, obligation or HOLD missing or changed")
    for entry in receipt.knowledge:
        if entry.evidence_state == "verified":
            if (
                expectations.verified_sources.get(entry.source_ref)
                != entry.source_sha256
            ):
                raise ValueError("verified source digest lacks external evidence")
        if entry.disposition == "superseded":
            approval = (
                entry.id,
                entry.superseded_by or "",
                entry.supersession_authority or "",
            )
            if approval not in expectations.permitted_supersessions:
                raise ValueError("supersession lacks external authorization")
    if (
        receipt.persistence.status == "verified"
        and (
            receipt.persistence.location,
            receipt.persistence.artifact_sha256,
        )
        != expectations.verified_artifact
    ):
        raise ValueError("verified persistence lacks external artifact evidence")
    return receipt
