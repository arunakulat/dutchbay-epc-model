"""Disconnected, source-bound BESS procurement profiles; no settlement entitlement.

These records keep physical SoH separate from contractual MDSC and preserve unresolved
source conflicts. They do not change the annual revenue engine or qualify a payment.
"""

from __future__ import annotations

import math
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    model_validator,
)

Fraction = Annotated[StrictFloat, Field(ge=0.0, le=1.0)]
PositiveInt = Annotated[StrictInt, Field(gt=0)]


class ContractResolutionRequired(ValueError):
    """A source ambiguity or missing operational contract prevents settlement."""


class SourceReference(BaseModel):
    """A file identity and source locator, not an authentication assertion."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    locator: str = Field(min_length=1)


class BessContractProfile(BaseModel):
    """Read-only parameter shape with explicit unresolved settlement gates.

    Structural validation does not authenticate arbitrary caller-reconstructed policy
    combinations against a procurement. The loader supplies the governed discovery
    records; external-config or settlement integration requires a separately reviewed
    procurement-consistency boundary. No record can qualify settlement here.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    schema_version: Literal["bess.contract-profile.v1"]
    profile_id: Literal["ceb_2025_addendum2", "nso_2026_250mw"]
    tender_number: str = Field(min_length=1)
    source_references: tuple[SourceReference, ...] = Field(min_length=1)
    contract_years: Annotated[StrictInt, Field(ge=15, le=15)]
    mdsc_end_year_fraction: tuple[Fraction, ...] = Field(min_length=15, max_length=15)
    monthly_availability_min_fraction: Fraction
    availability_deduction_multiplier: Annotated[StrictFloat, Field(gt=0.0)]
    monthly_ld_cap_fraction: Fraction
    availability_in_ld_cap: Literal["unresolved", "excluded_by_clarification_54"]
    annual_availability_denominator: PositiveInt | None
    first_year_storage_basis: Literal["unresolved", "declared_and_commissioned_storage"]
    annual_reconciliation_basis: Literal["unresolved_implementation_details"]
    appendix_grte_fraction_by_fec_band: tuple[Fraction, Fraction, Fraction, Fraction]
    grte_fec_upper_bounds: tuple[PositiveInt, PositiveInt, PositiveInt]
    grte_basis: Literal["appendix_fec_tiers", "unresolved_volume_i_85_vs_esa_tiers"]
    volume_i_monthly_rte_min_fraction: Fraction | None
    annual_base_fec_count: PositiveInt
    monthly_min_cycles_count: PositiveInt | None
    cycle_method: Literal["rainflow_15min_soc"]
    unused_cycles: Literal["carry_to_next_contract_year"]
    rate_basis: Literal[
        "flat_lkr_no_escalation", "one_time_85pct_usd_reset_then_flat_lkr"
    ]
    grid_forming_basis: Literal[
        "not_qualified_by_this_addendum", "mandatory_voltage_source"
    ]
    pcs_120pct_min_duration_minutes: PositiveInt
    settlement_status: Literal["blocked_pending_contract_resolution"]
    unresolved_gates: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_schedule(self) -> BessContractProfile:
        """Reject increasing/zero MDSC floors and blank resolution gates."""
        values = self.mdsc_end_year_fraction
        if any(v <= 0.0 for v in values) or any(
            later > earlier for earlier, later in pairwise(values)
        ):
            raise ValueError(
                "MDSC end-year fractions must be positive and nonincreasing"
            )
        if any(not gate.strip() for gate in self.unresolved_gates):
            raise ValueError("unresolved_gates must name concrete missing decisions")
        if any(b <= a for a, b in pairwise(self.grte_fec_upper_bounds)):
            raise ValueError("GRTE FEC upper bounds must strictly increase")
        return self

    def mdsc_fraction_at_year_end(self, contract_year: int) -> float:
        """Return the year-end contractual floor; this is not physical SoH.

        Args:
            contract_year: One-based completed contract year, 1 through 15.

        Returns:
            Fraction of contracted storage required at that year end.

        Raises:
            ValueError: The year is not an integer within the term.
        """
        if (
            type(contract_year) is not int
            or not 1 <= contract_year <= self.contract_years
        ):
            raise ValueError("contract_year must be an integer in [1, 15]")
        return self.mdsc_end_year_fraction[contract_year - 1]

    def grte_fraction_for_month(self, full_equivalent_cycles: float) -> float:
        """Return a sourced GRTE tier only when its procurement basis is resolved.

        Args:
            full_equivalent_cycles: Nonnegative finite Rainflow cycle count.

        Returns:
            Minimum AC-to-AC efficiency as a fraction.

        Raises:
            ValueError: Count is invalid.
            ContractResolutionRequired: NSO Volume I and ESA requirements conflict.
        """
        valid_shape = (
            not isinstance(full_equivalent_cycles, bool)
            and isinstance(full_equivalent_cycles, (int, float))
            and full_equivalent_cycles >= 0
        )
        finite = False
        if valid_shape:
            try:
                finite = math.isfinite(full_equivalent_cycles)
            except OverflowError:
                pass
        if not finite:
            raise ValueError("full_equivalent_cycles must be nonnegative and finite")
        if self.grte_basis != "appendix_fec_tiers":
            raise ContractResolutionRequired(self.grte_basis)
        index = sum(
            full_equivalent_cycles > boundary for boundary in self.grte_fec_upper_bounds
        )
        return self.appendix_grte_fraction_by_fec_band[index]

    def require_settlement_ready(self) -> None:
        """Refuse use as a qualified payment engine until a later governed resolution.

        Raises:
            ContractResolutionRequired: Always; neither recorded profile is qualified.
        """
        raise ContractResolutionRequired(
            f"{self.profile_id}: settlement blocked: "
            + "; ".join(self.unresolved_gates)
        )


def load_bess_contract_profile(profile_id: str) -> BessContractProfile:
    """Load one explicit versioned procurement; unknown IDs never fall back.

    Args:
        profile_id: Exact CEB 2025 or NSO 2026 profile identifier.

    Returns:
        Validated immutable parameter record, with unresolved gates preserved.

    Raises:
        ValueError: Unknown ID or mismatched file identity.
        pydantic.ValidationError: A field, unit-scale or required gate is invalid.
    """
    if profile_id not in ("ceb_2025_addendum2", "nso_2026_250mw"):
        raise ValueError(f"Unknown BESS contract profile: {profile_id!r}")
    path = (
        Path(__file__).resolve().parents[1]
        / "config"
        / "bess_contract_profiles"
        / f"{profile_id}.yaml"
    )
    profile = BessContractProfile.model_validate(yaml.safe_load(path.read_text()))
    if profile.profile_id != profile_id:
        raise ValueError(f"Profile identity mismatch: {path}")
    return profile
