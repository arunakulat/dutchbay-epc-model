"""Typed scenario inputs for the opt-in feasibility annexures (#2541).

Every value an annexure uses is declared in the scenario YAML under
``feasibility_annexure_inputs.<annexure_id>``::

    feasibility_annexure_inputs:
      trade_finance_core:
        evidence_tier: assumption
        source_reference: "Synthetic quotation, no bank offer"
        inputs:
          quote: conf/trade_finance_synthetic_2060.json
          as_of: "2026-12-02"

``evidence_tier`` uses the vocabulary of ``config/evidence_register.yaml``. The tier is a
declaration made by the scenario author; nothing here authenticates it, and the label
returned by :func:`input_label` says so on every annexure. Unknown keys, wrong types,
non-finite numbers and missing values are refused. There are no default values for
project facts.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from analytics.evidence_register import load_taxonomy
from analytics.hub_height_finance import FinancialCandidateSpec, ValuationBasis
from analytics.run_identity import check_no_hold_withdrawal
from analytics.yield_consistency import read_regular_file_bytes
from app.reports.tender_gap_dossier_emit import EvidenceLine, GapItem, SourceDocument
from finance.trade_finance_evidence_guard import (
    BankQuotationEvidence,
    TradeFinanceCandidateInput,
)

SCENARIO_INPUTS_KEY = "feasibility_annexure_inputs"

#: Tiers that carry no external evidence; their output is labelled assumed or synthetic.
UNSOURCED_TIERS: frozenset[str] = frozenset({"assumption", "placeholder"})

NO_INPUT_LABEL = "NO SCENARIO INPUT SUPPLIED"
PLACEHOLDER_QUOTE_LABEL = "PLACEHOLDER QUOTATION, NOT A BANK OFFER"

_T = TypeVar("_T")


class AnnexureInputError(ValueError):
    """Raised when a scenario's annexure inputs are missing, malformed or unsafe."""


class StrictInputs(BaseModel):
    """Base for annexure inputs: unknown keys and coerced types are refused."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class AnnexureInputBlock(StrictInputs):
    """One annexure's scenario block: its evidence tier, source and raw inputs."""

    evidence_tier: str
    source_reference: str = Field(min_length=1)
    inputs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("evidence_tier")
    @classmethod
    def _known_tier(cls, value: str) -> str:
        tiers = load_taxonomy().tiers
        if value not in tiers:
            raise ValueError(f"evidence_tier must be one of {list(tiers)}")
        return value

    @field_validator("source_reference")
    @classmethod
    def _bounded_claim(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("source_reference must not have surrounding whitespace")
        check_no_hold_withdrawal(value, "feasibility annexure source_reference")
        return value


def input_label(
    block: AnnexureInputBlock | None, *, placeholder_quote: bool = False
) -> str:
    """Return the label an annexure must show for the inputs it was computed from.

    Args:
        block: The scenario block, or ``None`` when the annexure ran without one.
        placeholder_quote: Whether the figures rest on a synthetic quotation.
    """
    if block is None:
        return NO_INPUT_LABEL
    if placeholder_quote:
        return f"{PLACEHOLDER_QUOTE_LABEL} (evidence tier: {block.evidence_tier})"
    if block.evidence_tier in UNSOURCED_TIERS:
        return f"ASSUMED OR SYNTHETIC INPUT (evidence tier: {block.evidence_tier})"
    return (
        f"DECLARED INPUT (evidence tier: {block.evidence_tier}); "
        "not independently authenticated"
    )


class BackToBackInputs(StrictInputs):
    """Terms of the back-to-back letter-of-credit alternative."""

    upstream_fee_usd: float
    downstream_fee_usd: float
    intermediary_margin_usd: float
    release_day: int


class FundedCreditInputs(StrictInputs):
    """Terms of the funded trade-credit alternative."""

    draw_usd: float
    annual_interest_pct: float
    maturity_day: int
    funding_fee_usd: float


class CostLineShare(StrictInputs):
    """A placeholder shipment, as a share of one line of the scenario's own capex."""

    wbs_key: str
    shipment_pct_of_line: float = Field(gt=0, le=100)


class QuoteInputs(StrictInputs):
    """A synthetic quotation file and the date it is evaluated at.

    ``sized_to`` replaces the file's own shipment amount (#2698).
    """

    quote: str
    as_of: date
    sized_to: CostLineShare | None = None


class StructuresInputs(QuoteInputs):
    """Quotation plus any alternative structures to build from it."""

    back_to_back: BackToBackInputs | None = None
    funded_credit: FundedCreditInputs | None = None


class AssessmentInputs(StructuresInputs):
    """Structures assessed against this run's canonical cashflows."""

    wbs_key: str
    existing_fee_overlap_usd: float = Field(ge=0)


class PostcodInputs(QuoteInputs):
    """Funded credit repaid after COD and the declared capitalisation policy."""

    funded_credit: FundedCreditInputs
    wbs_key: str
    capitalize_security_fees: bool
    capitalize_funding_fee: bool


class ConfigFileInputs(StrictInputs):
    """Repository-relative settings file of an annexure that reads its own YAML."""

    config: str


class EvidenceGuardInputs(StrictInputs):
    """Trade-finance candidate terms and the bank quotations offered as evidence."""

    candidate: TradeFinanceCandidateInput
    quotations: tuple[BankQuotationEvidence, ...] = ()


class HubHeightInputs(StrictInputs):
    """Common valuation basis and the hub-height candidates to rank on it."""

    valuation_basis: ValuationBasis
    baseline_candidate_id: str
    candidates: tuple[FinancialCandidateSpec, ...] = Field(min_length=1)


class HeldTrialInputs(StrictInputs):
    """One named trial: scenario overrides evaluated on held base financing."""

    trial_identity: str
    overrides: dict[str, Any] = Field(min_length=1)


class HeldEquityInputs(StrictInputs):
    """Ordered cohort of trials for the held-financing equity returns."""

    trials: tuple[HeldTrialInputs, ...] = Field(min_length=1)

    @field_validator("trials")
    @classmethod
    def _unique_names(
        cls, value: tuple[HeldTrialInputs, ...]
    ) -> tuple[HeldTrialInputs, ...]:
        names = [trial.trial_identity for trial in value]
        if len(set(names)) != len(names):
            raise ValueError("two trials have the same trial_identity")
        return value


class TenderGapInputs(StrictInputs):
    """Tender gap register; ``generated_at`` is explicit so output is reproducible."""

    tender_ref: str = Field(min_length=1)
    tender_title: str = Field(min_length=1)
    oem_label: str = Field(min_length=1)
    bidder_label: str = Field(min_length=1)
    generated_at: str = Field(min_length=1)
    gaps: tuple[GapItem, ...] = Field(min_length=1)
    evidence: tuple[EvidenceLine, ...] = ()
    sources: tuple[SourceDocument, ...] = ()
    sections: dict[str, str] = Field(default_factory=dict)
    submission_deadline: str | None = None
    working_days_remaining: int | None = None


class SolarTrendInputs(StrictInputs):
    """Frozen annual GHI table and its provenance label."""

    series_csv: str
    year_column: str
    ghi_column: str
    source: str = Field(min_length=1)
    base_energy_gwh: float | None = Field(default=None, gt=0)
    base_cf: float | None = Field(default=None, gt=0, le=1)


class FeasibilityExecutionInputs(StrictInputs):
    """Files and authority of one held ProjectCase evaluation request."""

    project_case: str
    request: str
    scenario_authority_id: str


def _reject_unknown_keys(raw: Any, parsed: Any, path: str) -> None:
    """Refuse keys a dataclass field would otherwise drop without a word."""
    if isinstance(raw, Mapping) and isinstance(parsed, Mapping):
        unknown = sorted(str(key) for key in raw if key not in parsed)
        if unknown:
            raise AnnexureInputError(f"{path}: unknown field(s) {unknown}")
        for key, value in raw.items():
            _reject_unknown_keys(value, parsed[key], f"{path}.{key}")
    elif isinstance(raw, (list, tuple)) and isinstance(parsed, (list, tuple)):
        for index, (left, right) in enumerate(zip(raw, parsed, strict=True)):
            _reject_unknown_keys(left, right, f"{path}[{index}]")


def parse_inputs(annexure_id: str, contract: type[_T], raw: Mapping[str, Any]) -> _T:
    """Parse one annexure's raw YAML inputs into its strict contract.

    Args:
        annexure_id: Registry identifier, used in error messages.
        contract: Pydantic model or dataclass describing the inputs.
        raw: The ``inputs`` mapping from the scenario block.

    Raises:
        AnnexureInputError: A key is unknown or missing, or a value has the wrong type.
    """
    path = f"{SCENARIO_INPUTS_KEY}.{annexure_id}.inputs"
    try:
        encoded = json.dumps(raw, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AnnexureInputError(
            f"{path}: values must be plain finite YAML values, with dates quoted ({exc})"
        ) from exc
    adapter: TypeAdapter[_T] = TypeAdapter(contract)
    try:
        parsed = adapter.validate_json(encoded, strict=True)
    except ValueError as exc:
        raise AnnexureInputError(f"{path}: {exc}") from exc
    _reject_unknown_keys(raw, adapter.dump_python(parsed), path)
    return parsed


class InputFiles:
    """Resolves repository-relative input files and records the digest of each."""

    def __init__(self, root: Path) -> None:
        """Bind the resolver to ``root``; every input file must lie under it."""
        self._root = root.resolve(strict=True)
        self.digests: dict[str, str] = {}

    @property
    def root(self) -> Path:
        """Return the resolved root directory."""
        return self._root

    def read(self, relative: str, *, label: str) -> tuple[Path, bytes]:
        """Return the path and bytes of a contained, regular, non-symlink file."""
        pure = PurePosixPath(relative)
        if not relative or pure.is_absolute() or ".." in pure.parts:
            raise AnnexureInputError(
                f"{label} must be a path inside the repository: {relative!r}"
            )
        current = self._root
        for part in pure.parts:
            current = current / part
            if current.is_symlink():
                raise AnnexureInputError(f"{label} must not use a symlink: {relative}")
        if not current.is_file():
            raise AnnexureInputError(f"{label} is not a regular file: {relative}")
        raw, digest = read_regular_file_bytes(current, label=label)
        self.digests[pure.as_posix()] = digest
        return current, raw


def scenario_input_blocks(
    config: Mapping[str, Any], known: Sequence[str]
) -> dict[str, AnnexureInputBlock]:
    """Read every annexure block declared in the scenario configuration."""
    section = config.get(SCENARIO_INPUTS_KEY)
    if section is None:
        return {}
    if not isinstance(section, Mapping):
        raise AnnexureInputError(f"{SCENARIO_INPUTS_KEY} must be a mapping")
    unknown = sorted(str(key) for key in section if key not in known)
    if unknown:
        raise AnnexureInputError(
            f"{SCENARIO_INPUTS_KEY}: unknown annexure id(s) {unknown}; "
            f"valid: {sorted(known)}"
        )
    blocks: dict[str, AnnexureInputBlock] = {}
    for annexure_id, raw in section.items():
        try:
            blocks[annexure_id] = AnnexureInputBlock.model_validate(raw)
        except ValueError as exc:
            raise AnnexureInputError(
                f"{SCENARIO_INPUTS_KEY}.{annexure_id}: {exc}"
            ) from exc
    return blocks


__all__ = [
    "NO_INPUT_LABEL",
    "PLACEHOLDER_QUOTE_LABEL",
    "SCENARIO_INPUTS_KEY",
    "UNSOURCED_TIERS",
    "AnnexureInputBlock",
    "AnnexureInputError",
    "AssessmentInputs",
    "BackToBackInputs",
    "ConfigFileInputs",
    "EvidenceGuardInputs",
    "FeasibilityExecutionInputs",
    "FundedCreditInputs",
    "HeldEquityInputs",
    "HeldTrialInputs",
    "HubHeightInputs",
    "InputFiles",
    "PostcodInputs",
    "QuoteInputs",
    "SolarTrendInputs",
    "StrictInputs",
    "StructuresInputs",
    "TenderGapInputs",
    "input_label",
    "parse_inputs",
    "scenario_input_blocks",
]
