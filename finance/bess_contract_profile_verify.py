"""Fail-closed verifier for recovered CEB 2025 vs. NSO 2026 BESS contract profiles (#2062).

Verifies structural integrity, source-reference hygiene, schedule monotonicity,
unresolved-gate preservation, and strict separation between the CEB 2025 Addendum 2
and NSO 2026 250 MW procurement profiles.

Verification proves transcription/separation consistency ONLY; it never qualifies a
profile for settlement or grants independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from finance.bess_contract_profiles import (
    BessContractProfile,
    ContractResolutionRequired,
    load_bess_contract_profile,
)

CEB_2025_PROFILE_ID: Final[str] = "ceb_2025_addendum2"
NSO_2026_PROFILE_ID: Final[str] = "nso_2026_250mw"
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


class BessContractProfileVerificationError(ValueError):
    """Raised when a BESS contract profile or profile pair fails verification."""


@dataclass(frozen=True, slots=True)
class BessContractProfileReceipt:
    """Immutable receipt returned after verifying one BESS contract profile."""

    profile_id: str
    tender_number: str
    source_reference_count: int
    unresolved_gate_count: int
    profile_sha256: str
    settlement_entitlement_granted: bool = False
    independent_r3_approved: bool = False


@dataclass(frozen=True, slots=True)
class BessContractProfilePairReceipt:
    """Immutable receipt proving strict CEB 2025 vs. NSO 2026 profile separation."""

    ceb_2025: BessContractProfileReceipt
    nso_2026: BessContractProfileReceipt
    separation_verified: bool
    settlement_entitlement_granted: bool = False
    independent_r3_approved: bool = False


def verify_bess_contract_profile(
    profile: BessContractProfile,
) -> BessContractProfileReceipt:
    """Verify every transcription, monotonicity, source-ref, and gate invariant."""
    if not isinstance(profile, BessContractProfile):
        raise BessContractProfileVerificationError(
            "profile must be a BessContractProfile instance"
        )
    if profile.schema_version != "bess.contract-profile.v1":
        raise BessContractProfileVerificationError(
            f"Unsupported schema_version: {profile.schema_version!r}"
        )
    if profile.settlement_status != "blocked_pending_contract_resolution":
        raise BessContractProfileVerificationError(
            f"settlement_status must remain 'blocked_pending_contract_resolution' "
            f"(got {profile.settlement_status!r})"
        )
    if not profile.tender_number.strip():
        raise BessContractProfileVerificationError(
            "tender_number must be a non-empty string"
        )

    # Verify source references: non-empty, valid 64-hex SHA-256, unique (path, locator).
    if not profile.source_references:
        raise BessContractProfileVerificationError(
            "source_references must not be empty"
        )
    seen_refs: set[tuple[str, str]] = set()
    for idx, ref in enumerate(profile.source_references):
        if not ref.path.strip() or not ref.locator.strip():
            raise BessContractProfileVerificationError(
                f"source_references[{idx}] has blank path or locator"
            )
        if _HEX64_RE.fullmatch(ref.sha256) is None:
            raise BessContractProfileVerificationError(
                f"source_references[{idx}].sha256 must be a 64-char lowercase hex digest"
            )
        key = (ref.path.strip(), ref.locator.strip())
        if key in seen_refs:
            raise BessContractProfileVerificationError(
                f"Duplicate source reference (path, locator): {key!r}"
            )
        seen_refs.add(key)

    # Verify 15-year MDSC schedule: finite, in (0, 1], strictly non-increasing.
    if type(profile.contract_years) is not int or profile.contract_years != 15:
        raise BessContractProfileVerificationError("contract_years must be int 15")
    if len(profile.mdsc_end_year_fraction) != 15:
        raise BessContractProfileVerificationError(
            "mdsc_end_year_fraction must have exactly 15 annual entries"
        )
    for year_idx, frac in enumerate(profile.mdsc_end_year_fraction, start=1):
        if isinstance(frac, bool) or not math.isfinite(frac) or not (0.0 < frac <= 1.0):
            raise BessContractProfileVerificationError(
                f"mdsc_end_year_fraction[{year_idx}] must be finite in (0, 1]"
            )
    if any(
        later > earlier for earlier, later in pairwise(profile.mdsc_end_year_fraction)
    ):
        raise BessContractProfileVerificationError(
            "mdsc_end_year_fraction must be non-increasing"
        )

    # Verify GRTE FEC upper bounds strictly increase and GRTE fractions are finite in (0, 1].
    if any(b <= a for a, b in pairwise(profile.grte_fec_upper_bounds)):
        raise BessContractProfileVerificationError(
            "grte_fec_upper_bounds must strictly increase"
        )
    for band_idx, grte in enumerate(profile.appendix_grte_fraction_by_fec_band):
        if isinstance(grte, bool) or not math.isfinite(grte) or not (0.0 < grte <= 1.0):
            raise BessContractProfileVerificationError(
                f"appendix_grte_fraction_by_fec_band[{band_idx}] must be finite in (0, 1]"
            )

    # Verify procurement-specific invariants so 2025 vs. 2026 rules never cross-contaminate.
    if profile.profile_id == CEB_2025_PROFILE_ID:
        if profile.rate_basis != "flat_lkr_no_escalation":
            raise BessContractProfileVerificationError(
                f"{CEB_2025_PROFILE_ID} must retain rate_basis='flat_lkr_no_escalation'"
            )
        if profile.grte_basis != "appendix_fec_tiers":
            raise BessContractProfileVerificationError(
                f"{CEB_2025_PROFILE_ID} must retain grte_basis='appendix_fec_tiers'"
            )
        if profile.grid_forming_basis != "not_qualified_by_this_addendum":
            raise BessContractProfileVerificationError(
                f"{CEB_2025_PROFILE_ID} must retain grid_forming_basis='not_qualified_by_this_addendum'"
            )
    elif profile.profile_id == NSO_2026_PROFILE_ID:
        if profile.rate_basis != "one_time_85pct_usd_reset_then_flat_lkr":
            raise BessContractProfileVerificationError(
                f"{NSO_2026_PROFILE_ID} must retain rate_basis='one_time_85pct_usd_reset_then_flat_lkr'"
            )
        if profile.availability_in_ld_cap != "excluded_by_clarification_54":
            raise BessContractProfileVerificationError(
                f"{NSO_2026_PROFILE_ID} must retain availability_in_ld_cap='excluded_by_clarification_54'"
            )
        if profile.grte_basis != "unresolved_volume_i_85_vs_esa_tiers":
            raise BessContractProfileVerificationError(
                f"{NSO_2026_PROFILE_ID} must retain grte_basis='unresolved_volume_i_85_vs_esa_tiers'"
            )
        if profile.grid_forming_basis != "mandatory_voltage_source":
            raise BessContractProfileVerificationError(
                f"{NSO_2026_PROFILE_ID} must retain grid_forming_basis='mandatory_voltage_source'"
            )
    else:
        raise BessContractProfileVerificationError(
            f"Unsupported profile_id: {profile.profile_id!r}"
        )

    # Verify unresolved gates are non-empty, non-blank, unique, and block settlement readiness.
    if not profile.unresolved_gates or any(
        not g.strip() for g in profile.unresolved_gates
    ):
        raise BessContractProfileVerificationError(
            "unresolved_gates must be a non-empty tuple of concrete gate descriptions"
        )
    if len({g.strip() for g in profile.unresolved_gates}) != len(
        profile.unresolved_gates
    ):
        raise BessContractProfileVerificationError(
            "unresolved_gates must not contain duplicate entries"
        )

    try:
        profile.require_settlement_ready()
    except ContractResolutionRequired:
        pass
    else:
        raise BessContractProfileVerificationError(
            "require_settlement_ready() must raise ContractResolutionRequired"
        )

    canonical_json = json.dumps(
        profile.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    digest = hashlib.sha256(canonical_json).hexdigest()

    return BessContractProfileReceipt(
        profile_id=profile.profile_id,
        tender_number=profile.tender_number,
        source_reference_count=len(profile.source_references),
        unresolved_gate_count=len(profile.unresolved_gates),
        profile_sha256=digest,
        settlement_entitlement_granted=False,
        independent_r3_approved=False,
    )


def verify_profile_pair_separation(
    ceb_2025: BessContractProfile | None = None,
    nso_2026: BessContractProfile | None = None,
) -> BessContractProfilePairReceipt:
    """Verify both governed profiles and prove zero cross-procurement conflation."""
    ceb = (
        ceb_2025
        if ceb_2025 is not None
        else load_bess_contract_profile(CEB_2025_PROFILE_ID)
    )
    nso = (
        nso_2026
        if nso_2026 is not None
        else load_bess_contract_profile(NSO_2026_PROFILE_ID)
    )

    if ceb.profile_id != CEB_2025_PROFILE_ID:
        raise BessContractProfileVerificationError(
            f"ceb_2025 argument must have profile_id={CEB_2025_PROFILE_ID!r}"
        )
    if nso.profile_id != NSO_2026_PROFILE_ID:
        raise BessContractProfileVerificationError(
            f"nso_2026 argument must have profile_id={NSO_2026_PROFILE_ID!r}"
        )

    ceb_receipt = verify_bess_contract_profile(ceb)
    nso_receipt = verify_bess_contract_profile(nso)

    if ceb.tender_number == nso.tender_number:
        raise BessContractProfileVerificationError(
            "CEB 2025 and NSO 2026 profiles must not share the same tender_number"
        )
    if ceb_receipt.profile_sha256 == nso_receipt.profile_sha256:
        raise BessContractProfileVerificationError(
            "CEB 2025 and NSO 2026 profiles must have distinct canonical digests"
        )
    if ceb.rate_basis == nso.rate_basis:
        raise BessContractProfileVerificationError(
            "CEB 2025 and NSO 2026 profiles must preserve distinct rate_basis values"
        )
    if ceb.grid_forming_basis == nso.grid_forming_basis:
        raise BessContractProfileVerificationError(
            "CEB 2025 and NSO 2026 profiles must preserve distinct grid_forming_basis values"
        )

    return BessContractProfilePairReceipt(
        ceb_2025=ceb_receipt,
        nso_2026=nso_receipt,
        separation_verified=True,
        settlement_entitlement_granted=False,
        independent_r3_approved=False,
    )


__all__ = [
    "BessContractProfilePairReceipt",
    "BessContractProfileReceipt",
    "BessContractProfileVerificationError",
    "CEB_2025_PROFILE_ID",
    "NSO_2026_PROFILE_ID",
    "verify_bess_contract_profile",
    "verify_profile_pair_separation",
]
