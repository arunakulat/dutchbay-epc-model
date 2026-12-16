# Held native deliverable-to-code register

`build_deliverable_code_register` in `scripts/deliverable_code_register.py` projects the canonical closed native receipt into a deterministic JSON-ready register. It reuses the canonical ten-emitter map and receipt verification rather than creating a new execution ledger or financial engine.

Provide a local Git repository containing the exact receipt source commit and the independently observed base, the quiescent native output directory, the independently retained closed receipt bytes and digest, its independently established `ArtifactExpectation`, and explicit `DeliverableRequirement` records. Each requirement identifies its report deliverable, emitter flag, required artifact paths and optional `SourceBinding(path, commit, blob)` for its proposed consumer. These expectations must not be invented from the report under review.

```python
from scripts.deliverable_code_register import (
    DeliverableRequirement, SourceBinding, build_deliverable_code_register,
)

# receipt_bytes, receipt_digest, expected, observed_base and consumer_pin
# below are independently retained caller inputs, not reconstructed from output.
register = build_deliverable_code_register(
    repository, output_dir, receipt_bytes,
    trusted_receipt_sha256=receipt_digest, expected=expected,
    base_commit=observed_base,
    requirements=(DeliverableRequirement(
        "V7-lender", "emit_lender_report", ("lender_report.pdf",),
        SourceBinding(*consumer_pin),
    ),),
)
```

The register includes every canonical emitter, every authenticated artifact (including core and unmapped artifacts), and each declared requirement. The code inventory reads exact Git objects rather than the working tree. The producer source is pinned to the receipt's Git commit; the consumer's explicit blob pin is checked against its declared commit and compared with the base. `EXACT_AT_PINNED_BASE` describes byte presence; `ANCESTOR_REVISION_NOT_AT_BASE` and `NON_ANCESTRAL_REVISION_NOT_AT_BASE` distinguish historical and other revisions, not GitHub PR status or approval. An unmapped consumer remains `UNMAPPED`. Artifact ownership conflicts refuse. Missing required artifacts and off/not-run emitter dispositions remain visible.

This is a **held, opt-in register** for the closed-native flat receipt contract. It does not verify actual consumer invocation, transitive execution, financial or semantic parity, actual project authority, or a shared financial execution. It cannot attest that the caller's observed base remains current remote main. `build_paired_deliverable_code_register` also accepts the canonical `ClosedPairExpectation` and trusted closed-pair receipt. It verifies the paired workbook/HTML contract, credits the explicitly verified supplemental capital-risk plot exactly once, and marks the receipt family `closed_pair` (ordinary native receipts use `closed_native`). The common crosswalk still does not certify semantic parity of every deliverable or common execution authority. Standalone ANN-C report adapters are described below. DFI evidence needs a separate future adapter. No generated register or project data is committed. Keep the external expectation, source pins and resulting receipt under the existing evidence custody rules.

## Standalone ANN-C reports

`build_joint_deliverable_register`, `build_lifecycle_deliverable_register` and `build_entity_deliverable_register` use the respective native verifier before projecting a standalone closed report inventory. Supply the independently retained receipt digest, explicit producer source binding and base, and `StandaloneRequirement` declarations; joint/lifecycle also require the expected binding and cohort, and entity requires its original typed plan and draws. The native source Git pin is checked against the joint/lifecycle receipt manifest. Independent entity receipts have no Git manifest, so their source is explicitly `CALLER_DECLARED_NOT_RECEIPT_BOUND`. All bundle bytes (including the receipt) are rechecked after native verification; a quiescent directory is still required. No standalone producer is added to the generic ten-emitter census; no invocation or common execution is inferred. Missing required artifacts remain visible. DFI and cross-family requirement completeness remain separate tasks.

## Canonical section requirement census

`build_section_requirement_census` projects explicit `SectionRequirements` and register-scoped `DeliverableReference` declarations across the existing 20-section taxonomy. Supply independently retained held register output bytes and their SHA-256 pins. This layer does not replay producer verifiers: retain the separate generation evidence. It distinguishes no declaration, declared-empty, missing observation, observed artifact gap and observed declared links, and retains unmapped observations. Section links may reuse a deliverable; neither links nor byte identity establish applicability, achieved grade, source admission, release or common-run authority. This is a structural census, not an authored complete V7 requirement mapping. The DFI adapter remains dependent on the independent workbook verifier landing.

## Committed requirement set

`config/deliverable_requirements/ann_c_v1.yaml` is the authored requirement set for the three held standalone families (`ann_c_joint`, `ann_c_lifecycle`, `independent_entity`). It names each deliverable, its required native artifacts and its purpose, and links deliverables to all 20 canonical sections in canonical order. Sections the ANN-C families cannot serve are declared empty, so the census reports `DECLARED_EMPTY` rather than `NO_DECLARATION`. `scripts/deliverable_requirement_set.py` validates the file (unknown families or artifacts, native artifacts with no deliverable, missing or reordered sections, undeclared or unused links, duplicate YAML keys) and returns `RequirementSet.standalone(register_id)` and `RequirementSet.sections` for the register builders and `build_section_requirement_census`. A link is a declaration, not an applicability ruling, grade, source admission or release; every output stays `finance_eligible=False`.

```python
from scripts.deliverable_requirement_set import load_requirement_set

rs = load_requirement_set()
register = build_joint_deliverable_register(..., requirements=rs.standalone("ann_c_joint"))
census = build_section_requirement_census(declarations=rs.sections, ...)
```
