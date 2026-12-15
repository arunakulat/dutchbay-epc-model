"""Read-only Report Writer predecessor knowledge inventory and RW-ITER register.

Codifies the generic, source-safe disposition rules from
``docs/governance/report_writer_operations.md`` (#2408):
- every identified knowledge object has an explicit disposition
  (``canonical_module``, ``canonical_doc``, ``private_recovery_pointer``, or
  ``superseded``);
- canonical targets resolve inside the repository without path traversal;
- private recovery pointers carry an immutable SHA-256 pin without embedding
  private project data;
- RW-ITER iteration entries are strictly contiguous starting at 1, and
  convergence requires ``confirm`` with zero residuals.

This module never renders reports, alters HOLD gates, or grants Report Writer
GO, qualification, or release authority.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import model_validator

from .vocabulary import Identifier, NonEmptyText, Sha256Hex, StrictFrozenModel

_REPO_ROOT = Path(__file__).resolve().parents[2]


class KnowledgeObjectDisposition(StrictFrozenModel):
    """Disposition record for one predecessor Report Writer knowledge object."""

    object_id: Identifier
    category: Literal["skill", "procedure", "contract", "register", "template", "note"]
    disposition: Literal[
        "canonical_module",
        "canonical_doc",
        "private_recovery_pointer",
        "superseded",
    ]
    target_ref: NonEmptyText
    rationale: NonEmptyText
    pointer_sha256: Sha256Hex | None = None

    @model_validator(mode="after")
    def _check_disposition_contract(self) -> KnowledgeObjectDisposition:
        if self.disposition == "private_recovery_pointer":
            if self.pointer_sha256 is None:
                raise ValueError(
                    "private_recovery_pointer requires an immutable pointer_sha256"
                )
        elif self.pointer_sha256 is not None:
            raise ValueError(
                "pointer_sha256 is only valid for private_recovery_pointer"
            )
        if self.disposition in {"canonical_module", "canonical_doc"}:
            if (
                ".." in Path(self.target_ref).parts
                or Path(self.target_ref).is_absolute()
            ):
                raise ValueError(
                    "canonical target_ref must be a safe repo-relative path"
                )
        return self


class KnowledgeInventory(StrictFrozenModel):
    """Unique, dispositioned inventory of predecessor Report Writer knowledge."""

    report_id: Identifier
    run_id: Identifier
    items: tuple[KnowledgeObjectDisposition, ...]

    @model_validator(mode="after")
    def _check_unique_object_ids(self) -> KnowledgeInventory:
        if not self.items:
            raise ValueError("knowledge inventory must contain at least one item")
        ids = [item.object_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("knowledge inventory object_id values must be unique")
        return self


class IterationRegisterEntry(StrictFrozenModel):
    """One RW-ITER-01..05 iteration record with input/output SHA pins."""

    iteration_index: int
    run_purpose: NonEmptyText
    authority_basis: NonEmptyText
    input_manifest_sha256: Sha256Hex
    output_manifest_sha256: Sha256Hex
    changed_assumptions: tuple[NonEmptyText, ...] = ()
    decision_status: Literal["confirm", "revise", "reject", "defer", "withhold"]
    verifier_id: Identifier
    residuals: tuple[NonEmptyText, ...] = ()

    @model_validator(mode="after")
    def _check_positive_index(self) -> IterationRegisterEntry:
        if self.iteration_index < 1:
            raise ValueError("iteration_index must be >= 1")
        return self


class IterationRegister(StrictFrozenModel):
    """Contiguous, versioned RW-ITER iteration register."""

    report_id: Identifier
    run_id: Identifier
    entries: tuple[IterationRegisterEntry, ...]
    converged: bool = False

    @model_validator(mode="after")
    def _check_contiguous_and_convergence(self) -> IterationRegister:
        if not self.entries:
            raise ValueError("iteration register must contain at least one entry")
        expected = list(range(1, len(self.entries) + 1))
        actual = [entry.iteration_index for entry in self.entries]
        if actual != expected:
            raise ValueError("iteration_index values must be contiguous starting at 1")
        if self.converged:
            last = self.entries[-1]
            if last.decision_status != "confirm" or last.residuals:
                raise ValueError(
                    "converged=True requires final decision_status='confirm' and zero residuals"
                )
        return self


class KnowledgeAndIterationReceipt(StrictFrozenModel):
    """Read-only verification receipt; never grants GO or release authority."""

    report_id: Identifier
    run_id: Identifier
    knowledge_total: int
    canonical_module_count: int
    canonical_doc_count: int
    private_pointer_count: int
    superseded_count: int
    iteration_count: int
    converged: bool
    qualification: Literal["not_evaluated"] = "not_evaluated"
    report_go: Literal[False] = False
    release_authorized: Literal[False] = False


def verify_knowledge_and_iteration_bundle(
    inventory: KnowledgeInventory,
    register: IterationRegister,
    *,
    repo_root: Path | None = None,
) -> KnowledgeAndIterationReceipt:
    """Verify inventory target resolution and RW-ITER register consistency."""
    if (inventory.report_id, inventory.run_id) != (
        register.report_id,
        register.run_id,
    ):
        raise ValueError("knowledge inventory and iteration register identity mismatch")

    root = (_REPO_ROOT if repo_root is None else repo_root).resolve()
    for item in inventory.items:
        if item.disposition in {"canonical_module", "canonical_doc"}:
            candidate = (root / item.target_ref).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                raise ValueError(
                    f"canonical target_ref not found in repository: {item.target_ref}"
                )

    counts = Counter(item.disposition for item in inventory.items)
    return KnowledgeAndIterationReceipt(
        report_id=inventory.report_id,
        run_id=inventory.run_id,
        knowledge_total=len(inventory.items),
        canonical_module_count=counts["canonical_module"],
        canonical_doc_count=counts["canonical_doc"],
        private_pointer_count=counts["private_recovery_pointer"],
        superseded_count=counts["superseded"],
        iteration_count=len(register.entries),
        converged=register.converged,
    )
