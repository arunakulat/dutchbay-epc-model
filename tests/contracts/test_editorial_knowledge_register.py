"""Synthetic tests for editorial_knowledge_register; not report GO or release."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from analytics.feasibility_report_contract.editorial_knowledge_register import (
    IterationRegister,
    IterationRegisterEntry,
    KnowledgeInventory,
    KnowledgeObjectDisposition,
    verify_knowledge_and_iteration_bundle,
)

_SHA_A = "a" * 64
_SHA_B = "b" * 64


def _valid_inventory() -> KnowledgeInventory:
    return KnowledgeInventory(
        report_id="rep-001",
        run_id="run-001",
        items=(
            KnowledgeObjectDisposition(
                object_id="rw-skill",
                category="skill",
                disposition="canonical_doc",
                target_ref=".agents/skills/dutchbay-report-writer/SKILL.md",
                rationale="Canonical Report Writer skill",
            ),
            KnowledgeObjectDisposition(
                object_id="rw-projection",
                category="contract",
                disposition="canonical_module",
                target_ref="analytics/feasibility_report_contract/editorial_projection.py",
                rationale="Canonical editorial projection module",
            ),
            KnowledgeObjectDisposition(
                object_id="rw-private-master",
                category="register",
                disposition="private_recovery_pointer",
                target_ref="private-custody://rw-master-v1",
                rationale="Private master retained outside public Git",
                pointer_sha256=_SHA_A,
            ),
            KnowledgeObjectDisposition(
                object_id="rw-legacy-note",
                category="note",
                disposition="superseded",
                target_ref="docs/governance/report_writer_operations.md",
                rationale="Superseded by canonical operating procedure",
            ),
        ),
    )


def _valid_register(*, converged: bool = True) -> IterationRegister:
    return IterationRegister(
        report_id="rep-001",
        run_id="run-001",
        entries=(
            IterationRegisterEntry(
                iteration_index=1,
                run_purpose="Initial synthetic screening",
                authority_basis="G0-synthetic",
                input_manifest_sha256=_SHA_A,
                output_manifest_sha256=_SHA_B,
                changed_assumptions=("Wind shear baseline",),
                decision_status="revise",
                verifier_id="rw-verifier-1",
                residuals=("Pending owner confirmation",),
            ),
            IterationRegisterEntry(
                iteration_index=2,
                run_purpose="Confirmed synthetic convergence",
                authority_basis="G0-synthetic",
                input_manifest_sha256=_SHA_B,
                output_manifest_sha256=_SHA_A,
                decision_status="confirm",
                verifier_id="rw-verifier-2",
                residuals=(),
            ),
        ),
        converged=converged,
    )


def test_verify_knowledge_and_iteration_bundle_succeeds() -> None:
    receipt = verify_knowledge_and_iteration_bundle(
        _valid_inventory(), _valid_register(converged=True)
    )
    assert receipt.knowledge_total == 4
    assert receipt.canonical_module_count == 1
    assert receipt.canonical_doc_count == 1
    assert receipt.private_pointer_count == 1
    assert receipt.superseded_count == 1
    assert receipt.iteration_count == 2
    assert receipt.converged is True
    assert receipt.qualification == "not_evaluated"
    assert receipt.report_go is False
    assert receipt.release_authorized is False


def test_private_pointer_and_canonical_path_guards() -> None:
    with pytest.raises(ValidationError, match="pointer_sha256"):
        KnowledgeObjectDisposition(
            object_id="priv-1",
            category="register",
            disposition="private_recovery_pointer",
            target_ref="private-custody://x",
            rationale="Missing SHA",
        )

    with pytest.raises(
        ValidationError, match="only valid for private_recovery_pointer"
    ):
        KnowledgeObjectDisposition(
            object_id="doc-1",
            category="procedure",
            disposition="canonical_doc",
            target_ref="docs/governance/report_writer_operations.md",
            rationale="Extra SHA",
            pointer_sha256=_SHA_A,
        )

    with pytest.raises(ValidationError, match="repo-relative path"):
        KnowledgeObjectDisposition(
            object_id="doc-2",
            category="procedure",
            disposition="canonical_doc",
            target_ref="../outside.md",
            rationale="Traversal rejected",
        )


def test_inventory_rejects_empty_and_duplicate_ids() -> None:
    with pytest.raises(ValidationError, match="at least one item"):
        KnowledgeInventory(report_id="rep-001", run_id="run-001", items=())

    inv = _valid_inventory()
    with pytest.raises(ValidationError, match="unique"):
        KnowledgeInventory(
            report_id="rep-001",
            run_id="run-001",
            items=(inv.items[0], inv.items[0]),
        )


def test_register_enforces_positive_contiguous_and_convergence_rules() -> None:
    with pytest.raises(ValidationError, match=">= 1"):
        IterationRegisterEntry(
            iteration_index=0,
            run_purpose="Bad",
            authority_basis="G0",
            input_manifest_sha256=_SHA_A,
            output_manifest_sha256=_SHA_B,
            decision_status="withhold",
            verifier_id="v1",
        )

    with pytest.raises(ValidationError, match="at least one entry"):
        IterationRegister(report_id="rep-001", run_id="run-001", entries=())

    reg = _valid_register(converged=False)
    with pytest.raises(ValidationError, match="contiguous"):
        IterationRegister(
            report_id="rep-001",
            run_id="run-001",
            entries=(reg.entries[1],),
        )

    with pytest.raises(ValidationError, match="zero residuals"):
        IterationRegister(
            report_id="rep-001",
            run_id="run-001",
            entries=(reg.entries[0],),
            converged=True,
        )


def test_bundle_rejects_identity_mismatch_and_missing_repo_target(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="identity mismatch"):
        verify_knowledge_and_iteration_bundle(
            _valid_inventory(),
            _valid_register().model_copy(update={"run_id": "foreign"}),
        )

    with pytest.raises(ValueError, match="not found in repository"):
        verify_knowledge_and_iteration_bundle(
            _valid_inventory(),
            _valid_register(),
            repo_root=tmp_path,
        )
