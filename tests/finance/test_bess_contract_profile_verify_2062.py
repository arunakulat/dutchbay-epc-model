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

    with pytest.raises(BessContractProfileVerificationError, match="nso_2026"):
        verify_profile_pair_separation(ceb_2025=ceb, nso_2026=ceb)

    same_tender_nso = nso.model_copy(update={"tender_number": ceb.tender_number})
    with pytest.raises(BessContractProfileVerificationError, match="tender_number"):
        verify_profile_pair_separation(ceb_2025=ceb, nso_2026=same_tender_nso)


def test_verify_comprehensive_error_branches() -> None:
    ceb = load_bess_contract_profile(CEB_2025_PROFILE_ID)
    nso = load_bess_contract_profile(NSO_2026_PROFILE_ID)

    # 1. Not a BessContractProfile instance
    with pytest.raises(
        BessContractProfileVerificationError,
        match="must be a BessContractProfile instance",
    ):
        verify_bess_contract_profile("not-a-profile")  # type: ignore[arg-type]

    # 2. Unsupported schema_version
    bad_schema = ceb.model_copy(update={"schema_version": "unsupported.v0"})
    with pytest.raises(
        BessContractProfileVerificationError, match="Unsupported schema_version"
    ):
        verify_bess_contract_profile(bad_schema)

    # 3. Settlement status not blocked
    bad_status = ceb.model_copy(update={"settlement_status": "settlement_approved"})
    with pytest.raises(
        BessContractProfileVerificationError, match="settlement_status must remain"
    ):
        verify_bess_contract_profile(bad_status)

    # 4. Tender number empty/blank
    bad_tender = ceb.model_copy(update={"tender_number": "   "})
    with pytest.raises(
        BessContractProfileVerificationError,
        match="tender_number must be a non-empty string",
    ):
        verify_bess_contract_profile(bad_tender)

    # 5. Source references empty
    empty_refs = ceb.model_copy(update={"source_references": ()})
    with pytest.raises(
        BessContractProfileVerificationError,
        match="source_references must not be empty",
    ):
        verify_bess_contract_profile(empty_refs)

    # 6. Source reference blank path or locator
    from finance.bess_contract_profiles import SourceReference

    bad_ref_path = ceb.model_copy(
        update={
            "source_references": (
                SourceReference(path=" ", locator="loc", sha256="a" * 64),
            )
        }
    )
    with pytest.raises(
        BessContractProfileVerificationError, match="has blank path or locator"
    ):
        verify_bess_contract_profile(bad_ref_path)

    # 7. Source reference invalid sha256
    bad_ref = object.__new__(SourceReference)
    object.__setattr__(bad_ref, "path", "path")
    object.__setattr__(bad_ref, "locator", "loc")
    object.__setattr__(bad_ref, "sha256", "not-hex")
    bad_ref_sha = ceb.model_copy(update={"source_references": (bad_ref,)})
    with pytest.raises(
        BessContractProfileVerificationError,
        match="sha256 must be a 64-char lowercase hex digest",
    ):
        verify_bess_contract_profile(bad_ref_sha)

    # 8. Contract years not int 15
    bad_years = ceb.model_copy(update={"contract_years": 10})
    with pytest.raises(
        BessContractProfileVerificationError, match="contract_years must be int 15"
    ):
        verify_bess_contract_profile(bad_years)

    # 9. mdsc_end_year_fraction length not 15
    bad_mdsc_len = ceb.model_copy(update={"mdsc_end_year_fraction": (1.0,) * 10})
    with pytest.raises(
        BessContractProfileVerificationError,
        match="mdsc_end_year_fraction must have exactly 15 annual entries",
    ):
        verify_bess_contract_profile(bad_mdsc_len)

    # 10. mdsc_end_year_fraction bool/non-finite/out of bounds
    bad_mdsc_val = ceb.model_copy(
        update={"mdsc_end_year_fraction": (True,) + (1.0,) * 14}
    )
    with pytest.raises(
        BessContractProfileVerificationError, match="must be finite in \\(0, 1\\]"
    ):
        verify_bess_contract_profile(bad_mdsc_val)

    # 11. mdsc_end_year_fraction not non-increasing
    bad_mdsc_inc = ceb.model_copy(
        update={"mdsc_end_year_fraction": (0.5, 0.6) + (1.0,) * 13}
    )
    with pytest.raises(
        BessContractProfileVerificationError,
        match="mdsc_end_year_fraction must be non-increasing",
    ):
        verify_bess_contract_profile(bad_mdsc_inc)

    # 12. grte_fec_upper_bounds not strictly increasing
    bad_grte_bounds = ceb.model_copy(
        update={"grte_fec_upper_bounds": (100.0, 100.0) + ceb.grte_fec_upper_bounds[2:]}
    )
    with pytest.raises(
        BessContractProfileVerificationError,
        match="grte_fec_upper_bounds must strictly increase",
    ):
        verify_bess_contract_profile(bad_grte_bounds)

    # 13. appendix_grte_fraction_by_fec_band bool/non-finite/out of bounds
    bad_grte_frac = ceb.model_copy(
        update={
            "appendix_grte_fraction_by_fec_band": (0.0,)
            + ceb.appendix_grte_fraction_by_fec_band[1:]
        }
    )
    with pytest.raises(
        BessContractProfileVerificationError, match="must be finite in \\(0, 1\\]"
    ):
        verify_bess_contract_profile(bad_grte_frac)

    # 14. CEB invalid grte_basis or grid_forming_basis
    bad_ceb_grte = ceb.model_copy(update={"grte_basis": "wrong"})
    with pytest.raises(
        BessContractProfileVerificationError, match="must retain grte_basis"
    ):
        verify_bess_contract_profile(bad_ceb_grte)

    bad_ceb_gfm = ceb.model_copy(update={"grid_forming_basis": "wrong"})
    with pytest.raises(
        BessContractProfileVerificationError, match="must retain grid_forming_basis"
    ):
        verify_bess_contract_profile(bad_ceb_gfm)

    # 15. NSO invalid rate_basis, availability_in_ld_cap, grte_basis, grid_forming_basis
    bad_nso_rate = nso.model_copy(update={"rate_basis": "wrong"})
    with pytest.raises(
        BessContractProfileVerificationError, match="must retain rate_basis"
    ):
        verify_bess_contract_profile(bad_nso_rate)

    bad_nso_ld = nso.model_copy(update={"availability_in_ld_cap": "wrong"})
    with pytest.raises(
        BessContractProfileVerificationError, match="must retain availability_in_ld_cap"
    ):
        verify_bess_contract_profile(bad_nso_ld)

    bad_nso_grte = nso.model_copy(update={"grte_basis": "wrong"})
    with pytest.raises(
        BessContractProfileVerificationError, match="must retain grte_basis"
    ):
        verify_bess_contract_profile(bad_nso_grte)

    bad_nso_gfm = nso.model_copy(update={"grid_forming_basis": "wrong"})
    with pytest.raises(
        BessContractProfileVerificationError, match="must retain grid_forming_basis"
    ):
        verify_bess_contract_profile(bad_nso_gfm)

    # 16. Unsupported profile_id
    bad_id = ceb.model_copy(update={"profile_id": "unknown_profile"})
    with pytest.raises(
        BessContractProfileVerificationError, match="Unsupported profile_id"
    ):
        verify_bess_contract_profile(bad_id)

    # 17. Unresolved gates empty or blank
    empty_gates = ceb.model_copy(update={"unresolved_gates": ()})
    with pytest.raises(
        BessContractProfileVerificationError,
        match="unresolved_gates must be a non-empty tuple",
    ):
        verify_bess_contract_profile(empty_gates)

    blank_gate = ceb.model_copy(update={"unresolved_gates": ("   ",)})
    with pytest.raises(
        BessContractProfileVerificationError,
        match="unresolved_gates must be a non-empty tuple",
    ):
        verify_bess_contract_profile(blank_gate)

    # 18. Profile require_settlement_ready does not raise ContractResolutionRequired (stubbed/mocked case)
    class ReadyMockProfile(type(ceb)):
        def require_settlement_ready(self) -> None:
            pass

    ready_mock = ReadyMockProfile(**ceb.model_dump())
    with pytest.raises(
        BessContractProfileVerificationError,
        match="require_settlement_ready\\(\\) must raise",
    ):
        verify_bess_contract_profile(ready_mock)
