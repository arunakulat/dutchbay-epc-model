"""Phase 1 PR-1C adversarial regression suite for feasibility report contracts & transmission guard (#3061).

Covers all 8 verified Wave 2 / Wave 3 findings:
  - W3-4-B01 (R3): one-veto-blocks on BOTH INDEPENDENTLY_ACCEPTED sections and ASSURED packs
  - W3-4-B02 (R3): EvidenceStatus.SYNTHETIC_ONLY refused across all 4 section-release,
    pack-review, pack-assurance, and package-release authority gates
  - W3-4-M01 (R2): ("full_result", "bess_spv_cfads_fold") registered in D3C_RESULT_PATH_DISPOSITIONS
    and _verify_static_result_table_parity enforces D3C_ARTIFACT_ONLY_PATHS + D3C_KNOWN_REFUSED_PATHS
  - W3-4-M02 (R2): SourceRecord refuses SourceClass.SYNTHETIC / MISSING paired with
    AuthenticityStatus.VERIFIED / AUTHENTICATED
  - W3-4-M04 (R2): EditorialRegisterReceipt enforces all-15 register coverage and
    exact digest-to-bound-artifact reciprocity
  - W3-4-M05 (R2): SectionRecord, FeasibilityReportPackage, and SectionCrosswalk use I/O-free
    taxonomy_identity.FEASIBILITY_SECTION_IDS (zero filesystem load_feasibility_taxonomy calls)
  - W3-4-M03 (R1): assembly_authority and assessment_scope json.dumps(..., allow_nan=False)
  - W2-5-B01 (R3): TransmissionEvidenceGuardResult __post_init__ + hmac.compare_digest payload
    verification & require_authenticated_transmission_for_finance forged-instance refusal
"""

from __future__ import annotations

import ast
import copy
import inspect
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import analytics.feasibility_report_contract.assembly_authority as aa_mod
import analytics.feasibility_report_contract.assessment_scope as as_mod
import analytics.feasibility_report_contract.editorial_scorecard as es_mod
import analytics.feasibility_report_contract.package as pkg_mod
import analytics.feasibility_report_contract.records as rec_mod
import analytics.feasibility_report_contract.result_facade as rf_mod
from analytics.contracts.transmission_evidence_guard import (
    SCHEMA_VERSION,
    CandidateTransmissionSubmission,
    TransmissionEvidenceGuardResult,
    TransmissionEvidenceReference,
    evaluate_transmission_evidence_guard,
    require_authenticated_transmission_for_finance,
)
from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.feasibility_report_contract.editorial_projection import (
    REGISTER_IDS,
    EditorialRegisterDisposition,
    EditorialRegisterReceipt,
)
from analytics.feasibility_report_contract.editorial_scorecard import (
    SectionCrosswalk,
    SectionCrosswalkRow,
)
from analytics.feasibility_report_contract.package import FeasibilityReportPackage
from analytics.feasibility_report_contract.records import (
    ActorRecord,
    DecisionRecord,
    EvidenceRecord,
    PackVersionSubjectBinding,
    ReviewFindingRecord,
    ReviewRecord,
    SectionRecord,
    SourceRecord,
)
from analytics.feasibility_report_contract.result_facade import (
    D3C_ARTIFACT_ONLY_PATHS,
    D3C_INSPECTED_LAYER_KEYS,
    D3C_KNOWN_REFUSED_PATHS,
    D3C_RESULT_FIELD_ROUTES,
    D3C_RESULT_PATH_DISPOSITIONS,
    D3C_SECTION_IDS,
    ResultPathDisposition,
    _verify_static_result_table_parity,
)
from analytics.feasibility_report_contract.taxonomy_identity import (
    FEASIBILITY_SECTION_IDS,
)
from analytics.feasibility_report_contract.vocabulary import (
    ActorKind,
    AssessmentGrade,
    AuthenticityStatus,
    DecisionKind,
    DecisionOutcome,
    EvidenceStatus,
    FindingStatus,
    IndependenceStatus,
    PackStatus,
    ReviewStatus,
    SectionReleaseStatus,
    SourceClass,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from tests.contracts.test_feasibility_report_machine_contract import (
    _NOW,
    _add_completed_section_review,
    _authorize_partial_artifact,
    _build_package,
    _first_applicable,
    _make_assured_lk_pack,
    _payload,
    _report_subject,
)

# --------------------------------------------------------------------------- #
# 1. W3-4-B01 (R3): One-Veto-Blocks on Sections and Assured Packs
# --------------------------------------------------------------------------- #


def test_w3_4_b01_section_independently_accepted_blocked_by_sibling_open_blocking_review() -> (
    None
):
    payload = _payload(_build_package())
    section_id = _add_completed_section_review(payload)
    # Baseline passes with one clean independent review:
    assert FeasibilityReportPackage.model_validate(payload)

    # Add a second independent reviewer whose review carries an OPEN_BLOCKING finding.
    veto_actor = ActorRecord(
        actor_id="actor:veto-reviewer",
        kind=ActorKind.HUMAN,
        name="Second independent lane reviewer",
        organization="Assurance Veto Partners Ltd",
        identity_verified=True,
        authority_basis="Independent assurance lane appointment.",
    ).model_dump(mode="python")
    binding = _report_subject(section_ids=(section_id,))
    veto_finding = ReviewFindingRecord(
        finding_id="finding:veto-open-blocking",
        status=FindingStatus.OPEN_BLOCKING,
        statement="Unresolved blocking defect in section calculations.",
        affected_claim_ids=(),
        affected_section_ids=(section_id,),
    ).model_dump(mode="python")
    veto_review = ReviewRecord(
        review_id="review:section-veto",
        reviewer_actor_id=veto_actor["actor_id"],
        independence_status=IndependenceStatus.INDEPENDENT,
        scope="Exact section assurance review",
        subject_binding=binding,
        method="Independent assurance audit.",
        finding_ids=(veto_finding["finding_id"],),
        response="Blocked pending remediation.",
        signed_decision_id=None,
        completed_at=None,
    ).model_dump(mode="python")

    payload["actor_register"]["records"] = (
        *payload["actor_register"]["records"],
        veto_actor,
    )
    payload["review_finding_register"]["records"] = (
        *payload["review_finding_register"]["records"],
        veto_finding,
    )
    payload["review_register"]["records"] = (
        *payload["review_register"]["records"],
        veto_review,
    )
    section = _first_applicable(payload)
    section["review_ids"] = (*section["review_ids"], veto_review["review_id"])
    assert section["review_status"] is ReviewStatus.INDEPENDENTLY_ACCEPTED

    with pytest.raises(ValidationError, match="one veto blocks"):
        FeasibilityReportPackage.model_validate(payload)

    # Also verify INDEPENDENTLY_ACCEPTED with only a pending (incomplete) review fails closed cleanly:
    payload_pending_only = _payload(_build_package())
    pending_review = ReviewRecord(
        review_id="review:section-pending-only",
        reviewer_actor_id=veto_actor["actor_id"],
        independence_status=IndependenceStatus.INDEPENDENT,
        scope="Exact section pending review",
        subject_binding=binding,
        method="Independent audit in progress.",
        finding_ids=(),
        response="Pending completion.",
        signed_decision_id=None,
        completed_at=None,
    ).model_dump(mode="python")
    payload_pending_only["actor_register"]["records"] = (
        *payload_pending_only["actor_register"]["records"],
        veto_actor,
    )
    payload_pending_only["review_register"]["records"] = (pending_review,)
    sec_pending = _first_applicable(payload_pending_only)
    sec_pending["review_ids"] = (pending_review["review_id"],)
    sec_pending["review_status"] = ReviewStatus.INDEPENDENTLY_ACCEPTED
    with pytest.raises(
        ValidationError,
        match="independently accepted section lacks exact accepted review",
    ):
        FeasibilityReportPackage.model_validate(payload_pending_only)


def test_w3_4_b01_assured_pack_blocked_by_sibling_open_blocking_review() -> None:
    payload = _payload(_build_package())
    _make_assured_lk_pack(payload)
    assert FeasibilityReportPackage.model_validate(payload)

    section_id = _first_applicable(payload)["section_id"]
    veto_actor = ActorRecord(
        actor_id="actor:pack-veto-reviewer",
        kind=ActorKind.HUMAN,
        name="Second pack reviewer",
        organization="Second Pack Audit LLP",
        identity_verified=True,
        authority_basis="Named pack assurance reviewer.",
    ).model_dump(mode="python")
    pack_binding = PackVersionSubjectBinding(
        pack_id="pack:lk",
        pack_version="1.0.0-fixture",
        grade=AssessmentGrade.SCREENING,
        effective_from=date(2026, 8, 1),
        effective_until=date(2027, 8, 1),
    )
    veto_finding = ReviewFindingRecord(
        finding_id="finding:pack-open-blocking",
        status=FindingStatus.OPEN_BLOCKING,
        statement="Statutory rate mismatch in LK pack.",
        affected_claim_ids=(),
        affected_section_ids=(section_id,),
    ).model_dump(mode="python")
    veto_review = ReviewRecord(
        review_id="review:pack-lk-veto",
        reviewer_actor_id=veto_actor["actor_id"],
        independence_status=IndependenceStatus.INDEPENDENT,
        scope="Exact LK pack review veto",
        subject_binding=pack_binding,
        method="Controlled pack audit.",
        finding_ids=(veto_finding["finding_id"],),
        response="Blocked pending statutory citation fix.",
        signed_decision_id=None,
        completed_at=None,
    ).model_dump(mode="python")

    payload["actor_register"]["records"] = (
        *payload["actor_register"]["records"],
        veto_actor,
    )
    payload["review_finding_register"]["records"] = (
        *payload["review_finding_register"]["records"],
        veto_finding,
    )
    payload["review_register"]["records"] = (
        *payload["review_register"]["records"],
        veto_review,
    )
    pack = next(
        item
        for item in payload["pack_registry"]["records"]
        if item["pack_id"] == "pack:lk"
    )
    pack["review_ids"] = (*pack["review_ids"], veto_review["review_id"])
    assert pack["status"] is PackStatus.ASSURED

    with pytest.raises(ValidationError, match="assured pack pack:lk.*one veto blocks"):
        FeasibilityReportPackage.model_validate(payload)


# --------------------------------------------------------------------------- #
# 2. W3-4-B02 (R3): SYNTHETIC_ONLY Blocked Across All 4 Release/Assurance Gates
# --------------------------------------------------------------------------- #


def _set_first_section_evidence_synthetic_only(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    section = _first_applicable(payload)
    evidence_id = section["evidence_ids"][0]
    ev = next(
        item
        for item in payload["evidence_register"]["records"]
        if item["evidence_id"] == evidence_id
    )
    ev["source_id"] = "source:lk"
    ev["sufficiency"] = EvidenceStatus.SYNTHETIC_ONLY
    ev["required_external_item"] = None
    ev["period"] = "2026 fixture"
    section["evidence_status"] = EvidenceStatus.SYNTHETIC_ONLY
    return section, str(evidence_id)


def test_w3_4_b02_synthetic_only_refused_on_section_release_gate() -> None:
    payload = _payload(_build_package())
    section, evidence_id = _set_first_section_evidence_synthetic_only(payload)
    claim_id = section["claim_ids"][0]
    authority = ActorRecord(
        actor_id="actor:section-release-auth",
        kind=ActorKind.HUMAN,
        name="Section release authority",
        organization="Release Governance Ltd",
        identity_verified=True,
        authority_basis="Named section release authority.",
    ).model_dump(mode="python")
    decision = DecisionRecord(
        decision_id="decision:section-release",
        kind=DecisionKind.RELEASE,
        outcome=DecisionOutcome.AUTHORIZED,
        authority_actor_id=authority["actor_id"],
        authority_basis="Named section release authority.",
        scope="Section release attempt on synthetic_only evidence",
        subject_binding=_report_subject(
            section_ids=(section["section_id"],),
            claim_ids=(claim_id,),
            evidence_ids=(evidence_id,),
        ),
        decision="Attempt section release.",
        conditions=(),
        evidence_ids=(evidence_id,),
        decided_at=_NOW,
    ).model_dump(mode="python")
    payload["actor_register"]["records"] = (
        *payload["actor_register"]["records"],
        authority,
    )
    payload["decision_register"]["records"] = (
        *payload["decision_register"]["records"],
        decision,
    )
    section["decision_ids"] = (*section["decision_ids"], decision["decision_id"])
    section["release_status"] = SectionReleaseStatus.AUTHORIZED

    with pytest.raises(
        ValidationError,
        match="section release requires exact positive evidence-backed authority",
    ):
        FeasibilityReportPackage.model_validate(payload)


def test_w3_4_b02_synthetic_only_refused_on_pack_review_and_pack_assurance_gates() -> (
    None
):
    # Gate 2: Assured pack qualifying review decision backed by SYNTHETIC_ONLY evidence
    payload_rev = _payload(_build_package())
    _make_assured_lk_pack(payload_rev)
    _set_first_section_evidence_synthetic_only(payload_rev)
    with pytest.raises(
        ValidationError,
        match="assured pack pack:lk lacks exact current independent review",
    ):
        FeasibilityReportPackage.model_validate(payload_rev)

    # Gate 3: Qualifying review uses LIMITED evidence, but PACK_ASSURANCE decision cites
    # a second SYNTHETIC_ONLY evidence item on the same LK-covered section.
    payload_assur = _payload(_build_package())
    _make_assured_lk_pack(payload_assur)
    first_sec = _first_applicable(payload_assur)
    claim_id = first_sec["claim_ids"][0]
    synth_ev = EvidenceRecord(
        evidence_id="evidence:synthetic-extra",
        claim_id=claim_id,
        source_id="source:lk",
        locator="Synthetic placeholder schedule",
        authenticity_status=AuthenticityStatus.UNVERIFIED,
        relevance="Synthetic-only fixture test item.",
        jurisdictions=("LK",),
        technology_ids=("wind",),
        project_boundary="Controlled global contract fixture",
        period="2026 fixture",
        independence_status=IndependenceStatus.NOT_ASSESSED,
        sufficiency=EvidenceStatus.SYNTHETIC_ONLY,
    ).model_dump(mode="python")
    payload_assur["evidence_register"]["records"] = (
        *payload_assur["evidence_register"]["records"],
        synth_ev,
    )
    claim = next(
        c
        for c in payload_assur["claim_register"]["records"]
        if c["claim_id"] == claim_id
    )
    claim["evidence_ids"] = (*claim["evidence_ids"], synth_ev["evidence_id"])
    first_sec["evidence_ids"] = (*first_sec["evidence_ids"], synth_ev["evidence_id"])
    assurance = next(
        item
        for item in payload_assur["decision_register"]["records"]
        if item["decision_id"] == "decision:pack-assurance"
    )
    assurance["evidence_ids"] = (*assurance["evidence_ids"], synth_ev["evidence_id"])

    with pytest.raises(
        ValidationError,
        match="pack-assurance decision evidence is not relevant usable pack evidence",
    ):
        FeasibilityReportPackage.model_validate(payload_assur)


def test_w3_4_b02_synthetic_only_refused_on_package_release_gate() -> None:
    payload = _payload(_build_package())
    _authorize_partial_artifact(payload)
    assert FeasibilityReportPackage.model_validate(payload)

    _set_first_section_evidence_synthetic_only(payload)
    with pytest.raises(
        ValidationError,
        match="package release requires exact positive evidence-backed authority",
    ):
        FeasibilityReportPackage.model_validate(payload)


# --------------------------------------------------------------------------- #
# 3. W3-4-M01 (R2): bess_spv_cfads_fold Disposition & Static Parity Guard
# --------------------------------------------------------------------------- #


def test_w3_4_m01_bess_spv_cfads_fold_disposition_and_static_table_parity() -> None:
    fold_path = ("full_result", "bess_spv_cfads_fold")
    assert fold_path in D3C_ARTIFACT_ONLY_PATHS
    assert (
        D3C_RESULT_PATH_DISPOSITIONS[fold_path] is ResultPathDisposition.OPAQUE_ARTIFACT
    )
    assert "bess_spv_cfads_fold" in D3C_INSPECTED_LAYER_KEYS[("full_result",)]

    # Live tables pass the parity verifier cleanly.
    _verify_static_result_table_parity(
        routes=D3C_RESULT_FIELD_ROUTES,
        dispositions=D3C_RESULT_PATH_DISPOSITIONS,
        inspected_keys=D3C_INSPECTED_LAYER_KEYS,
        artifact_only_paths=D3C_ARTIFACT_ONLY_PATHS,
        known_refused_paths=D3C_KNOWN_REFUSED_PATHS,
        section_ids=D3C_SECTION_IDS,
    )

    # Negative control 1: uncatalogued path in D3C_ARTIFACT_ONLY_PATHS raises RuntimeError.
    with pytest.raises(
        RuntimeError, match="D3C_ARTIFACT_ONLY_PATHS.*closed inspected-container"
    ):
        _verify_static_result_table_parity(
            routes=D3C_RESULT_FIELD_ROUTES,
            dispositions=D3C_RESULT_PATH_DISPOSITIONS,
            inspected_keys=D3C_INSPECTED_LAYER_KEYS,
            artifact_only_paths={
                **D3C_ARTIFACT_ONLY_PATHS,
                ("full_result", "undeclared_ghost"): (
                    "appendices_provenance_audit_trail",
                ),
            },
            known_refused_paths=D3C_KNOWN_REFUSED_PATHS,
            section_ids=D3C_SECTION_IDS,
        )

    # Negative control 2: wrong disposition class on a D3C_KNOWN_REFUSED_PATHS entry raises RuntimeError.
    bad_dispositions = dict(D3C_RESULT_PATH_DISPOSITIONS)
    bad_dispositions[("full_result", "kpis", "npv")] = (
        ResultPathDisposition.OPAQUE_ARTIFACT
    )
    with pytest.raises(RuntimeError, match="D3C_KNOWN_REFUSED_PATHS.*expected"):
        _verify_static_result_table_parity(
            routes=D3C_RESULT_FIELD_ROUTES,
            dispositions=bad_dispositions,
            inspected_keys=D3C_INSPECTED_LAYER_KEYS,
            artifact_only_paths=D3C_ARTIFACT_ONLY_PATHS,
            known_refused_paths=D3C_KNOWN_REFUSED_PATHS,
            section_ids=D3C_SECTION_IDS,
        )

    # Negative control 3: non-taxonomy section in D3C_ARTIFACT_ONLY_PATHS raises RuntimeError.
    with pytest.raises(RuntimeError, match="non-taxonomy section"):
        _verify_static_result_table_parity(
            routes=D3C_RESULT_FIELD_ROUTES,
            dispositions=D3C_RESULT_PATH_DISPOSITIONS,
            inspected_keys=D3C_INSPECTED_LAYER_KEYS,
            artifact_only_paths={
                **D3C_ARTIFACT_ONLY_PATHS,
                fold_path: ("non_existent_section",),
            },
            known_refused_paths=D3C_KNOWN_REFUSED_PATHS,
            section_ids=D3C_SECTION_IDS,
        )

    # Negative control 4 & 5: route with non-taxonomy section or uncatalogued source_path.
    sample_route = D3C_RESULT_FIELD_ROUTES[0]
    bad_sec_route = sample_route.model_copy(update={"section_ids": ("ghost_section",)})
    with pytest.raises(
        RuntimeError, match="result route references a non-taxonomy section"
    ):
        _verify_static_result_table_parity(
            routes=(bad_sec_route,),
            dispositions=D3C_RESULT_PATH_DISPOSITIONS,
            inspected_keys=D3C_INSPECTED_LAYER_KEYS,
            artifact_only_paths=D3C_ARTIFACT_ONLY_PATHS,
            known_refused_paths=D3C_KNOWN_REFUSED_PATHS,
            section_ids=D3C_SECTION_IDS,
        )

    bad_path_route = sample_route.model_copy(
        update={"source_path": ("full_result", "uncatalogued_leaf")}
    )
    with pytest.raises(
        RuntimeError, match="result route lacks a closed inspected-container"
    ):
        _verify_static_result_table_parity(
            routes=(bad_path_route,),
            dispositions=D3C_RESULT_PATH_DISPOSITIONS,
            inspected_keys=D3C_INSPECTED_LAYER_KEYS,
            artifact_only_paths=D3C_ARTIFACT_ONLY_PATHS,
            known_refused_paths=D3C_KNOWN_REFUSED_PATHS,
            section_ids=D3C_SECTION_IDS,
        )


# --------------------------------------------------------------------------- #
# 4. W3-4-M02 (R2): SourceRecord Refuses SYNTHETIC / MISSING + VERIFIED / AUTHENTICATED
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("source_class", [SourceClass.SYNTHETIC, SourceClass.MISSING])
@pytest.mark.parametrize(
    "auth_status", [AuthenticityStatus.VERIFIED, AuthenticityStatus.AUTHENTICATED]
)
def test_w3_4_m02_source_record_refuses_synthetic_or_missing_with_verified_or_authenticated(
    source_class: SourceClass,
    auth_status: AuthenticityStatus,
) -> None:
    src_payload = _payload(_build_package())["source_register"]["records"][0]
    src_payload["source_class"] = source_class
    src_payload["authenticity_status"] = auth_status
    with pytest.raises(ValidationError, match="cannot pair with authenticity_status"):
        SourceRecord.model_validate(src_payload)

    # Positive control: UNVERIFIED remains valid for SYNTHETIC and MISSING sources.
    src_payload["authenticity_status"] = AuthenticityStatus.UNVERIFIED
    valid = SourceRecord.model_validate(src_payload)
    assert valid.source_class is source_class
    assert valid.authenticity_status is AuthenticityStatus.UNVERIFIED


# --------------------------------------------------------------------------- #
# 5. W3-4-M04 (R2): EditorialRegisterReceipt Coverage & Digest Reciprocity
# --------------------------------------------------------------------------- #


def test_w3_4_m04_editorial_register_receipt_enforces_coverage_and_digest_reciprocity() -> (
    None
):
    digest_a = "a" * 64
    digest_b = "b" * 64
    full_held = tuple(
        EditorialRegisterDisposition(
            register_id=rid, status="held", reason="Held pending evidence"
        )
        for rid in REGISTER_IDS
    )
    valid_held = EditorialRegisterReceipt(
        report_id="report:01",
        run_id="run:01",
        dispositions=full_held,
        artifact_digests=(),
    )
    assert len(valid_held.dispositions) == 15

    # 1. Incomplete dispositions (empty or <15) fail closed.
    with pytest.raises(ValidationError, match="15 unique register IDs"):
        EditorialRegisterReceipt(
            report_id="report:01",
            run_id="run:01",
            dispositions=(),
            artifact_digests=(),
        )

    # 2. Orphan digest without bound disposition fails closed.
    with pytest.raises(
        ValidationError, match="artifact_digests must match bound disposition"
    ):
        EditorialRegisterReceipt(
            report_id="report:01",
            run_id="run:01",
            dispositions=full_held,
            artifact_digests=(("artifact:orphan", digest_a),),
        )

    # 3. Bound disposition missing its digest fails closed.
    bound_first = (
        EditorialRegisterDisposition(
            register_id=REGISTER_IDS[0],
            status="artifact_bound",
            reason="Bound artifact",
            artifact_id="artifact:01",
        ),
        *full_held[1:],
    )
    with pytest.raises(
        ValidationError, match="artifact_digests must match bound disposition"
    ):
        EditorialRegisterReceipt(
            report_id="report:01",
            run_id="run:01",
            dispositions=bound_first,
            artifact_digests=(),
        )

    # 4. Duplicate artifact IDs in artifact_digests fail closed.
    with pytest.raises(ValidationError, match="duplicate artifact IDs"):
        EditorialRegisterReceipt(
            report_id="report:01",
            run_id="run:01",
            dispositions=bound_first,
            artifact_digests=(
                ("artifact:01", digest_a),
                ("artifact:01", digest_b),
            ),
        )

    # 5. Exact reciprocal bound disposition + digest passes.
    valid_bound = EditorialRegisterReceipt(
        report_id="report:01",
        run_id="run:01",
        dispositions=bound_first,
        artifact_digests=(("artifact:01", digest_a),),
    )
    assert valid_bound.artifact_digests == (("artifact:01", digest_a),)


# --------------------------------------------------------------------------- #
# 6. W3-4-M05 (R2) & W3-4-M03 (R1): I/O-Free Taxonomy & allow_nan=False Guards
# --------------------------------------------------------------------------- #


def test_w3_4_m05_and_m03_io_free_taxonomy_and_allow_nan_false_json_dumps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import analytics.feasibility_sections as fs_mod

    def _forbid_disk_taxonomy() -> Any:
        raise AssertionError(
            "Pure contract validator must not call load_feasibility_taxonomy()"
        )

    monkeypatch.setattr(fs_mod, "load_feasibility_taxonomy", _forbid_disk_taxonomy)
    for mod in (rec_mod, pkg_mod, es_mod):
        assert not hasattr(mod, "load_feasibility_taxonomy")

    # Validate SectionRecord, FeasibilityReportPackage, and SectionCrosswalk with disk loader poisoned!
    pkg = _build_package()
    revalidated = FeasibilityReportPackage.model_validate(_payload(pkg))
    assert tuple(s.section_id for s in revalidated.sections) == FEASIBILITY_SECTION_IDS

    sec_payload = _payload(pkg)["sections"][0]
    assert (
        SectionRecord.model_validate(sec_payload).section_id
        == FEASIBILITY_SECTION_IDS[0]
    )

    crosswalk = SectionCrosswalk(
        report_id="report:01",
        run_id="run:01",
        rows=tuple(
            SectionCrosswalkRow(section_id=sid, status="held", reason="Held")
            for sid in FEASIBILITY_SECTION_IDS
        ),
    )
    assert len(crosswalk.rows) == len(FEASIBILITY_SECTION_IDS)

    # AST verification for W3-4-M03: every json.dumps(...) call in assembly_authority.py
    # and assessment_scope.py explicitly passes allow_nan=False.
    for mod_obj in (aa_mod, as_mod, rf_mod):
        source = Path(inspect.getsourcefile(mod_obj) or "").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "json"
                and node.func.attr == "dumps"
            ):
                kw_map = {kw.arg: kw.value for kw in node.keywords}
                assert (
                    "allow_nan" in kw_map
                ), f"{mod_obj.__name__}:{node.lineno} missing allow_nan"
                val_node = kw_map["allow_nan"]
                assert isinstance(val_node, ast.Constant) and val_node.value is False


# --------------------------------------------------------------------------- #
# 7. W2-5-B01 (R3): Forged TransmissionEvidenceGuardResult Refusal
# --------------------------------------------------------------------------- #


def test_w2_5_b01_forged_transmission_evidence_guard_result_refused() -> None:
    auth_ref = TransmissionEvidenceReference(
        path="evidence/utility_transmission_concession.pdf",
        locator="annex_1_schedule",
        sha256="e" * 64,
        run_id="run-pr1c-001",
        evidence_class="authenticated_utility_transmission",
        authenticated_by_utility=True,
    )
    sub = CandidateTransmissionSubmission(
        run_id="run-pr1c-001",
        transmission_asset_id="TX-220KV-01",
        counterparty_utility="UtilityGridCorp",
        investment_capex_usd=15_000_000.0,
        annual_annuity_receipt_usd=2_100_000.0,
        annuity_tenor_years=20,
        enabled=True,
        evidence_refs=(auth_ref,),
    )
    legit = evaluate_transmission_evidence_guard(sub)
    require_authenticated_transmission_for_finance(legit)

    question = IntendedDecision(
        decision_id="TX-04",
        decision_question="Confirm HOLD_UNION disposition.",
        decision_owner_role="Owner",
    )
    base_fields: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "status": "qualified_runtime_transmission",
        "enabled": True,
        "run_id": "run-pr1c-001",
        "bankable": False,
        "canonical_finance_eligible": True,
        "hold_union": HOLD_UNION,
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "owner_questions": (question,),
        "missing_requirements": (),
        "verified_evidence_sha256s": ("e" * 64,),
        "digest_sha256": legit.digest_sha256,
    }

    # Exact exploit from W2-5-B01 audit finding MUST fail closed at construction!
    with pytest.raises(ValueError, match="schema_version"):
        TransmissionEvidenceGuardResult(
            schema_version="forged",
            status="qualified_runtime_transmission",
            enabled=True,
            run_id="run-pr1c-001",
            bankable=True,
            canonical_finance_eligible=True,
            hold_union=(),
            non_reliance_notice="forged",
            owner_questions=(),
            missing_requirements=(),
            verified_evidence_sha256s=(),
            digest_sha256="0" * 64,
        )

    # Exhaustive field-by-field forgery negative controls:
    forgery_cases: list[tuple[dict[str, Any], str]] = [
        ({"status": "forged_status"}, "result.status"),
        ({"bankable": True}, "bankable must be False"),
        ({"hold_union": ()}, "hold_union must equal active HOLD_UNION"),
        ({"non_reliance_notice": "Modified notice"}, "F5_NON_RELIANCE_NOTICE"),
        ({"owner_questions": ()}, "non-empty tuple"),
        ({"owner_questions": ("not-an-intended-decision",)}, "IntendedDecision"),
        (
            {"missing_requirements": ("still_missing",)},
            "qualified_runtime_transmission requires",
        ),
        ({"verified_evidence_sha256s": ()}, "qualified_runtime_transmission requires"),
        ({"verified_evidence_sha256s": ("NOT_HEX",)}, "64-char lowercase hex"),
        ({"enabled": False}, "qualified_runtime_transmission requires"),
        (
            {"canonical_finance_eligible": False},
            "qualified_runtime_transmission requires",
        ),
        ({"digest_sha256": "bad"}, "64-character lowercase hex"),
        ({"digest_sha256": "f" * 64}, "does not match canonical payload digest"),
        ({"missing_requirements": ("",)}, "tuple of non-empty strings"),
        (
            {
                "status": "disabled_default_off",
                "enabled": True,
                "canonical_finance_eligible": False,
                "missing_requirements": ("guard_disabled_default_off",),
                "verified_evidence_sha256s": (),
            },
            "disabled_default_off status is inconsistent",
        ),
        (
            {
                "status": "held_pending_authenticated_transmission",
                "enabled": True,
                "canonical_finance_eligible": True,
                "missing_requirements": ("missing_auth",),
                "verified_evidence_sha256s": (),
            },
            "held_pending_authenticated_transmission status is inconsistent",
        ),
    ]
    for patch, err_pattern in forgery_cases:
        forged_kwargs = copy.copy(base_fields)
        forged_kwargs.update(patch)
        with pytest.raises(ValueError, match=err_pattern):
            TransmissionEvidenceGuardResult(**forged_kwargs)

    # Bypassing __post_init__ via object.__setattr__ on a legitimate instance is ALSO
    # caught by require_authenticated_transmission_for_finance re-verifying invariants + HMAC digest!
    tampered = copy.copy(legit)
    object.__setattr__(tampered, "hold_union", ())
    with pytest.raises(ValueError, match="hold_union"):
        require_authenticated_transmission_for_finance(tampered)

    tampered_digest = copy.copy(legit)
    object.__setattr__(tampered_digest, "verified_evidence_sha256s", ("a" * 64,))
    with pytest.raises(ValueError, match="does not match canonical payload digest"):
        require_authenticated_transmission_for_finance(tampered_digest)

    # Also test completed sibling review with OPEN_BLOCKING finding (positive signed review decision + open blocking finding):
    payload_comp = _payload(_build_package())
    sec_id = _add_completed_section_review(payload_comp)
    comp_actor = ActorRecord(
        actor_id="actor:comp-veto",
        kind=ActorKind.HUMAN,
        name="Completed review with blocking finding",
        organization="Independent Audit Co",
        identity_verified=True,
        authority_basis="Appointed assurance reviewer.",
    ).model_dump(mode="python")
    comp_binding = _report_subject(section_ids=(sec_id,))
    comp_finding = ReviewFindingRecord(
        finding_id="finding:comp-blocking",
        status=FindingStatus.OPEN_BLOCKING,
        statement="Open blocking defect logged on completed review.",
        affected_claim_ids=(),
        affected_section_ids=(sec_id,),
    ).model_dump(mode="python")
    comp_decision = DecisionRecord(
        decision_id="decision:comp-veto-ack",
        kind=DecisionKind.REVIEW,
        outcome=DecisionOutcome.ACCEPTED,
        authority_actor_id=comp_actor["actor_id"],
        authority_basis="Appointed assurance reviewer.",
        scope="Completed review act",
        subject_binding=comp_binding,
        decision="Record completed review with open blocking finding.",
        conditions=(),
        evidence_ids=(),
        decided_at=_NOW,
    ).model_dump(mode="python")
    comp_review = ReviewRecord(
        review_id="review:comp-veto",
        reviewer_actor_id=comp_actor["actor_id"],
        independence_status=IndependenceStatus.INDEPENDENT,
        scope="Completed review act",
        subject_binding=comp_binding,
        method="Audit",
        finding_ids=(comp_finding["finding_id"],),
        response="Open blocking finding recorded.",
        signed_decision_id=comp_decision["decision_id"],
        completed_at=_NOW,
    ).model_dump(mode="python")
    payload_comp["actor_register"]["records"] = (
        *payload_comp["actor_register"]["records"],
        comp_actor,
    )
    payload_comp["review_finding_register"]["records"] = (
        *payload_comp["review_finding_register"]["records"],
        comp_finding,
    )
    payload_comp["decision_register"]["records"] = (
        *payload_comp["decision_register"]["records"],
        comp_decision,
    )
    payload_comp["review_register"]["records"] = (
        *payload_comp["review_register"]["records"],
        comp_review,
    )
    sec_obj = _first_applicable(payload_comp)
    sec_obj["review_ids"] = (*sec_obj["review_ids"], comp_review["review_id"])
    with pytest.raises(ValidationError, match="one veto blocks"):
        FeasibilityReportPackage.model_validate(payload_comp)
