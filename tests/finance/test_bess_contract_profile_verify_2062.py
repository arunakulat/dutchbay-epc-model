"""Positive and hostile negative controls for BESS contract profile verification (#2062)."""

from __future__ import annotations

import pytest

from finance.bess_contract_profile_verify import (
    CEB_2025_PROFILE_ID,
    NSO_2026_PROFILE_ID,
    BessContractProfileVerificationError,
    verify_bess_contract_profile,
    verify_profile_pair_separation,
)
from finance.bess_contract_profiles import load_bess_contract_profile


def test_verify_live_governed_profile_pair_separation() -> None:
    pair_receipt = verify_profile_pair_separation()
    assert pair_receipt.separation_verified is True
    assert pair_receipt.settlement_entitlement_granted is False
    assert pair_receipt.independent_r3_approved is False
    assert pair_receipt.ceb_2025.profile_id == CEB_2025_PROFILE_ID
    assert pair_receipt.nso_2026.profile_id == NSO_2026_PROFILE_ID
    assert pair_receipt.ceb_2025.profile_sha256 != pair_receipt.nso_2026.profile_sha256
    assert pair_receipt.ceb_2025.source_reference_count >= 1
    assert pair_receipt.nso_2026.source_reference_count >= 1


def test_verify_rejects_cross_procurement_rule_contamination() -> None:
    ceb = load_bess_contract_profile(CEB_2025_PROFILE_ID)
    contaminated_ceb = ceb.model_copy(
        update={"rate_basis": "one_time_85pct_usd_reset_then_flat_lkr"}
    )
    with pytest.raises(BessContractProfileVerificationError, match="rate_basis"):
        verify_bess_contract_profile(contaminated_ceb)

    nso = load_bess_contract_profile(NSO_2026_PROFILE_ID)
    contaminated_nso = nso.model_copy(update={"availability_in_ld_cap": "unresolved"})
    with pytest.raises(
        BessContractProfileVerificationError, match="availability_in_ld_cap"
    ):
        verify_bess_contract_profile(contaminated_nso)


def test_verify_rejects_duplicate_source_references_and_duplicate_gates() -> None:
    ceb = load_bess_contract_profile(CEB_2025_PROFILE_ID)
    dup_ref = ceb.model_copy(
        update={
            "source_references": (ceb.source_references[0], ceb.source_references[0])
        }
    )
    with pytest.raises(
        BessContractProfileVerificationError, match="Duplicate source reference"
    ):
        verify_bess_contract_profile(dup_ref)

    dup_gate = ceb.model_copy(
        update={"unresolved_gates": (ceb.unresolved_gates[0], ceb.unresolved_gates[0])}
    )
    with pytest.raises(BessContractProfileVerificationError, match="duplicate entries"):
        verify_bess_contract_profile(dup_gate)


def test_verify_pair_rejects_shared_tender_number_or_swapped_profiles() -> None:
    ceb = load_bess_contract_profile(CEB_2025_PROFILE_ID)
    nso = load_bess_contract_profile(NSO_2026_PROFILE_ID)

    with pytest.raises(BessContractProfileVerificationError, match="ceb_2025"):
        verify_profile_pair_separation(ceb_2025=nso, nso_2026=nso)

    same_tender_nso = nso.model_copy(update={"tender_number": ceb.tender_number})
    with pytest.raises(BessContractProfileVerificationError, match="tender_number"):
        verify_profile_pair_separation(ceb_2025=ceb, nso_2026=same_tender_nso)
