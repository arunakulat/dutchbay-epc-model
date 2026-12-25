"""Opt-in feasibility annexure emitter and sealed bundle (Bucket 2, #2541).

Runs the annexures a pipeline run selects, writes each one's full result, and seals a
manifest that lists every file with its SHA-256. No canonical finance, debt, cashflow,
IRR, DSCR, NPV or covenant calculation is altered: annexures read the finished run.

Inputs come from the scenario YAML (:mod:`app.reports.feasibility_annexure_inputs`), each
with an evidence tier that is shown on the output. A selected annexure whose inputs are
missing or invalid stops the emitter before anything is written. An annexure that its own
module declines to compute is recorded as ``refused`` with the reason, never as executed.

Output layout, beside the bundle ``<name>.json``::

    <name>_files/<annexure_id>/annexure.json   inputs, label and full result
    <name>_files/<annexure_id>/...             rendered HTML, Markdown, PDF or XLSX

Paths in the bundle are relative to it, so the set can be moved and re-verified with
:func:`verify_feasibility_annexures_on_disk`. The digests detect changed, missing and
extra files. They are not a signature and do not authenticate who produced the bundle.

Every bundle preserves ``HOLD_UNION``, ``F5_NON_RELIANCE_NOTICE`` and
``release_authorized=False``.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import html
import io
import json
import math
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256
from analytics.yield_consistency import (
    load_strict_json_object,
    write_regular_file_bytes,
)
from app.reports.annexure_quotations import BankQuotationSource, RunQuotations
from app.reports.feasibility_annexure_inputs import (
    SCENARIO_INPUTS_KEY,
    UNSOURCED_TIERS,
    AnnexureInputBlock,
    AnnexureInputError,
    AssessmentInputs,
    ConfigFileInputs,
    EvidenceGuardInputs,
    FeasibilityExecutionInputs,
    HeldEquityInputs,
    HubHeightInputs,
    InputFiles,
    PostcodInputs,
    QuoteInputs,
    SolarTrendInputs,
    StructuresInputs,
    TenderGapInputs,
    input_label,
    parse_inputs,
    scenario_input_blocks,
)

if TYPE_CHECKING:
    from finance.trade_finance_quotations import ResolvedQuotations

BUNDLE_SCHEMA_ID = "dutchbay.feasibility_annexures_bundle.v3"
_BUNDLE_SCHEMA_FAMILY = "dutchbay.feasibility_annexures_bundle."
ANNEXURE_SCHEMA_ID = "dutchbay.feasibility_annexure.v1"
DEFAULT_FEASIBILITY_ANNEXURES_NAME = "feasibility_annexures_bundle.json"
ANNEXURE_JSON_NAME = "annexure.json"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_BODY_TAG_RE = re.compile(r"<body[^>]*>", re.IGNORECASE)


class FeasibilityAnnexuresError(ValueError):
    """Raised when an annexure's inputs, computation, target or bundle is invalid."""


class _RestoreError(FeasibilityAnnexuresError):
    """Publishing failed and the earlier bundle is still in the temporary directory."""


class AnnexureEntrySpec(BaseModel):
    """Registry metadata describing one opt-in feasibility annexure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    annexure_id: str
    module_path: str
    entrypoint: str
    description: str
    rendered_files: tuple[str, ...] = ()
    requires_inputs: bool = True
    synthetic_only: bool = False
    uses_bank_quotations: bool = False


ANNEXURE_REGISTRY: dict[str, AnnexureEntrySpec] = {
    entry.annexure_id: entry
    for entry in (
        AnnexureEntrySpec(
            annexure_id="feasibility_execution",
            module_path="analytics.feasibility_execution",
            entrypoint="execute_evaluation_request",
            description="Held ProjectCase evaluation request, executed or refused.",
        ),
        AnnexureEntrySpec(
            annexure_id="feasibility_inputs",
            module_path="analytics.feasibility_inputs",
            entrypoint="feasibility_inputs_result",
            description="Outside evidence and independent reviews still owed.",
            rendered_files=("feasibility_inputs.html",),
            requires_inputs=False,
        ),
        AnnexureEntrySpec(
            annexure_id="hub_height_finance",
            module_path="analytics.hub_height_finance",
            entrypoint="rank_hub_height_financial_candidates",
            description="Hub-height candidates ranked on one common valuation basis.",
        ),
        AnnexureEntrySpec(
            annexure_id="held_equity_returns",
            module_path="analytics.mc.held_equity_returns",
            entrypoint="evaluate_held_equity_cohort",
            description="Equity returns of named trials on this run's held financing.",
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_assessment",
            module_path="analytics.trade_finance_assessment",
            entrypoint="assess",
            description="Trade-finance structures assessed on this run's cashflows.",
            synthetic_only=True,
            uses_bank_quotations=True,
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_postcod",
            module_path="analytics.trade_finance_postcod",
            entrypoint="replay",
            description="Funded trade credit repaid after COD, replayed on this run.",
            synthetic_only=True,
            uses_bank_quotations=True,
        ),
        AnnexureEntrySpec(
            annexure_id="climate_risk_disclosure",
            module_path="app.reports.climate_risk_disclosure",
            entrypoint="render_climate_risk_disclosure_html",
            description="Climate-risk disclosure page.",
            rendered_files=("climate_risk_disclosure.html",),
        ),
        AnnexureEntrySpec(
            annexure_id="tender_gap_dossier",
            module_path="app.reports.tender_gap_dossier_emit",
            entrypoint="build_dossier",
            description="Tender gap register as Markdown and HTML.",
            rendered_files=("tender_gap_dossier.html", "tender_gap_dossier.md"),
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_annexure",
            module_path="app.reports.trade_finance_annexure",
            entrypoint="compute",
            description="Trade-finance comparison as JSON, PDF and workbook.",
            rendered_files=(
                "trade_finance.json",
                "trade_finance.xlsx",
                "trade_finance_dbpl.pdf",
            ),
            synthetic_only=True,
            uses_bank_quotations=True,
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_extended_emit",
            module_path="app.reports.trade_finance_extended_emit",
            entrypoint="compute_extension",
            description="Post-COD and joint-risk extension as JSON, PDF and workbook.",
            rendered_files=(
                "trade_finance_extension.json",
                "trade_finance_extension.xlsx",
                "trade_finance_extension_dbpl.pdf",
            ),
            synthetic_only=True,
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_core",
            module_path="finance.trade_finance",
            entrypoint="evaluate_synthetic_quote",
            description="Cash events, fees and margin of one synthetic quotation.",
            synthetic_only=True,
            uses_bank_quotations=True,
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_structures",
            module_path="finance.trade_finance_structures",
            entrypoint="from_security",
            description="Multi-party transfer ledgers built from one quotation.",
            synthetic_only=True,
            uses_bank_quotations=True,
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_extended",
            module_path="finance.trade_finance_extended",
            entrypoint="commercial_evidence_status",
            description="Commercial evidence status of the trade-finance work.",
            requires_inputs=False,
        ),
        AnnexureEntrySpec(
            annexure_id="trade_finance_evidence_guard",
            module_path="finance.trade_finance_evidence_guard",
            entrypoint="evaluate_trade_finance_evidence_guard",
            description="Bank-quotation evidence check and its open questions.",
            requires_inputs=False,
            uses_bank_quotations=True,
        ),
        AnnexureEntrySpec(
            annexure_id="solar_long_term_trend",
            module_path="solar_resource.long_term_trend",
            entrypoint="analyze_long_term_solar_resource",
            description="Long-term solar irradiation trend and reference periods.",
            rendered_files=("solar_long_term_trend.md",),
        ),
    )
}


def list_registered_annexures() -> tuple[AnnexureEntrySpec, ...]:
    """Return all registered opt-in feasibility annexures sorted by ``annexure_id``."""
    return tuple(ANNEXURE_REGISTRY[key] for key in sorted(ANNEXURE_REGISTRY))


def annexure_files_dir(bundle_path: Path) -> Path:
    """Return the directory that holds the annexure files of ``bundle_path``."""
    return bundle_path.with_name(f"{bundle_path.stem}_files")


def _expected_files(entry: AnnexureEntrySpec) -> tuple[str, ...]:
    return tuple(sorted((ANNEXURE_JSON_NAME, *entry.rendered_files)))


def annexure_artifact_files(bundle_path: Path) -> list[Path]:
    """Return every file the emitter can write for ``bundle_path``, the bundle included."""
    root = annexure_files_dir(bundle_path)
    return [
        bundle_path,
        *(
            root / entry.annexure_id / name
            for entry in list_registered_annexures()
            for name in _expected_files(entry)
        ),
    ]


def _plain(value: Any) -> Any:
    """Convert a computed result to JSON types, refusing anything it cannot represent."""
    if (
        value is None
        or isinstance(value, (str, bool, int))
        and type(value)
        in (
            str,
            bool,
            int,
        )
    ):
        return value
    if isinstance(value, Enum):
        return _plain(value.value)
    if isinstance(value, date):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        # Fields with a leading underscore are a module's working state, not its result.
        return {
            item.name: _plain(getattr(value, item.name))
            for item in fields(value)
            if not item.name.startswith("_")
        }
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "item") and not isinstance(value, float):
        return _plain(value.item())
    if isinstance(value, float):
        if not math.isfinite(value):
            raise FeasibilityAnnexuresError("annexure result is not finite")
        return float(value)
    raise FeasibilityAnnexuresError(
        f"annexure result holds an unsupported {type(value).__name__}"
    )


def _file_sha256(path: Path) -> str:
    """Hash one output file in a stream, without following a symlink.

    Outputs are not size-capped as inputs are: a period-level annexure is tens of megabytes.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise FeasibilityAnnexuresError(f"not a regular file: {path}")
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError as exc:
        raise FeasibilityAnnexuresError(f"cannot read annexure file {path}") from exc


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _bundle_digest(payload: Mapping[str, Any]) -> str:
    return _canonical_sha256({k: v for k, v in payload.items() if k != "bundle_sha256"})


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    text = json.dumps(
        payload, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
    )
    return (text + "\n").encode("utf-8")


class AnnexureDispatchSpec(BaseModel):
    """Validated request: which annexures to emit, for which run, from which inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_annexures: tuple[str, ...] = Field(min_length=1)
    config_sha256: str
    inputs: dict[str, AnnexureInputBlock] = Field(default_factory=dict)

    @field_validator("config_sha256")
    @classmethod
    def _check_hex64(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError("config_sha256 must be 64-char lowercase hex")
        return value

    @model_validator(mode="after")
    def _check_annexures(self) -> AnnexureDispatchSpec:
        for name, ids in (
            ("annexure_id", self.selected_annexures),
            ("annexure input block", tuple(self.inputs)),
        ):
            unknown = sorted(set(ids) - set(ANNEXURE_REGISTRY))
            if unknown:
                raise ValueError(
                    f"unknown {name} {unknown}; valid: {sorted(ANNEXURE_REGISTRY)}"
                )
        if len(set(self.selected_annexures)) != len(self.selected_annexures):
            raise ValueError("duplicate annexure_id in selected_annexures")
        missing = [
            aid
            for aid in self.selected_annexures
            if ANNEXURE_REGISTRY[aid].requires_inputs and aid not in self.inputs
        ]
        if missing:
            raise ValueError(
                f"no inputs supplied for selected annexure(s) {missing}; declare "
                f"{SCENARIO_INPUTS_KEY}.<annexure_id> in the scenario YAML"
            )
        for aid in self.selected_annexures:
            block = self.inputs.get(aid)
            if (
                block is not None
                and ANNEXURE_REGISTRY[aid].synthetic_only
                and block.evidence_tier not in UNSOURCED_TIERS
            ):
                raise ValueError(
                    f"{aid} accepts synthetic quotations only in a scenario file; a "
                    "bank's own goes in the run questionnaire; evidence_tier must be "
                    f"one of {sorted(UNSOURCED_TIERS)}, not {block.evidence_tier!r}"
                )
        return self


class AnnexureResultRecord(BaseModel):
    """Outcome, inputs and files of one annexure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    annexure_id: str
    module_path: str
    entrypoint: str
    status: Literal["executed", "refused"]
    input_label: str
    evidence_tier: str | None = None
    source_reference: str | None = None
    input_files: dict[str, str] = Field(default_factory=dict)
    bank_quotations: tuple[BankQuotationSource, ...] = ()
    artifact_sha256: dict[str, str] = Field(min_length=1)
    key_figures: dict[str, Any] = Field(default_factory=dict)
    detail: str | None = None

    @model_validator(mode="after")
    def _check_record(self) -> AnnexureResultRecord:
        for name, digest in (*self.input_files.items(), *self.artifact_sha256.items()):
            pure = PurePosixPath(name)
            if pure.is_absolute() or ".." in pure.parts or pure.as_posix() != name:
                raise ValueError(f"file path must be relative and normalised: {name!r}")
            if not _HEX64_RE.fullmatch(digest):
                raise ValueError(f"digest of {name!r} must be 64-char lowercase hex")
        if self.status == "refused" and not self.detail:
            raise ValueError("a refused annexure must state its reason in detail")
        return self


class FeasibilityAnnexuresBundle(BaseModel):
    """Manifest of one run's feasibility annexures and the digest of every file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.feasibility_annexures_bundle.v3"] = (
        "dutchbay.feasibility_annexures_bundle.v3"
    )
    config_sha256: str
    selected_annexures: tuple[str, ...] = Field(min_length=1)
    results: tuple[AnnexureResultRecord, ...]
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    release_authorized: Literal[False] = False
    bundle_sha256: str

    @field_validator("bundle_sha256", "config_sha256")
    @classmethod
    def _check_hex64(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError("digest must be 64-char lowercase hex")
        return value


#: What the trade-finance annexure calls a run on nothing but its synthetic quotation, and
#: one that uses at least one supplied quotation.
_SYNTHETIC_KIND: str = "OWNER_AUTHORIZED_SYNTHETIC"
_SUPPLIED_KIND: str = "SUPPLIED_AND_SYNTHETIC"

#: The provider register that the extended PDF module reads from the repository.
_PROVIDER_REGISTRY: str = "conf/trade_finance_provider_evidence_2060.json"

#: What a rendered page says about reliance, because it may be read without the bundle.
_NOTICES: str = f"{F5_NON_RELIANCE_NOTICE} release_authorized=False."


@dataclass(frozen=True)
class _Context:
    """What a handler may read: the finished run, its inputs and an output directory."""

    annexure_id: str
    raw_inputs: Mapping[str, Any] | None
    result: Mapping[str, Any]
    config: Mapping[str, Any]
    config_digest: str
    files: InputFiles
    out_dir: Path
    label: str
    scenario_file: Path | None
    quotations: RunQuotations

    def parse(self, contract: type[Any]) -> Any:
        return parse_inputs(self.annexure_id, contract, self.raw_inputs or {})

    def html(self, text: str) -> bytes:
        """Return an HTML page with the label and notices at the top of its body."""
        match = _BODY_TAG_RE.search(text)
        if match is None:
            raise FeasibilityAnnexuresError("rendered page has no body to label")
        banner = (
            f'<p class="annexure-input-label"><strong>{html.escape(self.label)}</strong></p>'
            f'<p class="annexure-non-reliance">{html.escape(_NOTICES)}</p>'
        )
        return (text[: match.end()] + banner + text[match.end() :]).encode("utf-8")

    def markdown(self, text: str) -> bytes:
        """Return Markdown that opens with the label and notices."""
        return f"> **{self.label}**\n>\n> {_NOTICES}\n\n{text}".encode()


@dataclass(frozen=True)
class _Outcome:
    """What a handler computed: the full result, headline figures and rendered files."""

    result: Any
    key_figures: dict[str, Any]
    rendered: dict[str, bytes] = field(default_factory=dict)
    # Files a report module has already written to its directory, with their digests.
    written: dict[str, str] = field(default_factory=dict)
    refusal: str | None = None


class _Declined(Exception):
    """The module cannot compute this annexure for this scenario."""


@contextmanager
def _module_may_decline() -> Iterator[None]:
    """Turn a module's own refusal of a scenario into a recorded refusal.

    Wrap only the calls that read the finished run. Reading and checking the declared
    inputs stays outside, so a faulty input is still an error.
    """
    try:
        yield
    except FeasibilityAnnexuresError:
        raise
    except ValueError as exc:
        raise _Declined(str(exc)) from exc


def _require_wbs(ctx: _Context, wbs_key: str) -> Mapping[str, Any]:
    """Return the capex breakdown, declining a scenario that does not state one."""
    capex = ctx.config.get("capex")
    breakdown = capex.get("breakdown") if isinstance(capex, Mapping) else None
    if not isinstance(breakdown, Mapping):
        raise _Declined(f"the scenario declares no capex.breakdown.{wbs_key}")
    if wbs_key not in breakdown:
        raise FeasibilityAnnexuresError(
            f"wbs_key {wbs_key!r} is not in the scenario's capex.breakdown; "
            f"choose from {sorted(breakdown)}"
        )
    return breakdown


def _placeholder(ctx: _Context, path: str, as_of: date) -> Any:
    """Load the synthetic quotation and check that it is valid on ``as_of``."""
    from finance.trade_finance import (
        evaluate_synthetic_quote,
        parse_synthetic_quote_bytes,
    )

    _path, raw = ctx.files.read(path, label="synthetic quotation")
    quote = parse_synthetic_quote_bytes(raw)
    evaluate_synthetic_quote(quote, as_of=as_of)
    return quote


def _quoted(ctx: _Context, inputs: QuoteInputs) -> ResolvedQuotations:
    """Return the terms to use: each supplied quotation's own, the placeholder for the rest."""
    from finance.trade_finance_procurement import equipment_line, size_placeholder
    from finance.trade_finance_quotations import resolve_quotations

    quote = _placeholder(ctx, inputs.quote, inputs.as_of)
    if inputs.sized_to is not None:
        with _module_may_decline():
            line = equipment_line(ctx.config, inputs.sized_to.wbs_key)
        quote = size_placeholder(quote, line, inputs.sized_to.shipment_pct_of_line)
    return resolve_quotations(
        ctx.quotations.answers,
        quote,
        as_of=inputs.as_of,
        checked_on=ctx.quotations.checked_on,
        repo_root=ctx.files.root,
    )


def _irr_figures(project_irr: float | None, equity_irr: float | None) -> dict[str, Any]:
    """Return both IRRs, with the reason beside them when either is undefined."""
    figures: dict[str, Any] = {"project_irr": project_irr, "equity_irr": equity_irr}
    if project_irr is None or equity_irr is None:
        figures["undefined_irr_reason"] = (
            "null means no single IRR is reported: the cashflows do not change sign "
            "exactly once, or no rate was found; use the NPV"
        )
    return figures


def _structures(
    ctx: _Context, inputs: StructuresInputs
) -> tuple[ResolvedQuotations, list[Any], dict[str, str]]:
    """Build the declared structures, with the reason for each one left out.

    Only a supplied quotation can leave one out. Without one, a structure that cannot be
    built is an error in the declared inputs.
    """
    from app.reports.trade_finance_annexure import BACK_TO_BACK_NOT_QUOTED
    from finance.trade_finance_structures import (
        back_to_back,
        from_security,
        funded_credit,
    )

    quoted = _quoted(ctx, inputs)
    base = from_security(quoted.screen)
    built = [base]
    not_run: dict[str, str] = {}
    if inputs.back_to_back is not None:
        if quoted.any_supplied:
            not_run["back_to_back_lc"] = BACK_TO_BACK_NOT_QUOTED
        else:
            built.append(back_to_back(base, **inputs.back_to_back.model_dump()))
    if inputs.funded_credit is not None:
        try:
            built.append(funded_credit(base, **inputs.funded_credit.model_dump()))
        except ValueError as exc:
            if not quoted.any_supplied:
                raise
            not_run["funded_credit"] = str(exc)
    return quoted, built, not_run


def _run_trade_finance_core(ctx: _Context) -> _Outcome:
    quoted = _quoted(ctx, ctx.parse(QuoteInputs))
    screen, quote_id = quoted.screen, quoted.terms.evidence_ref
    return _Outcome(
        result={"quote_id": quote_id, "screen": screen},
        key_figures={
            "quote_id": quote_id,
            "fees_usd": screen.fees_usd,
            "incremental_cost_usd": screen.incremental_cost_usd,
            "peak_restricted_cash_usd": screen.peak_restricted_cash_usd,
        },
    )


def _run_trade_finance_structures(ctx: _Context) -> _Outcome:
    quoted, built, not_run = _structures(ctx, ctx.parse(StructuresInputs))
    quote_id = quoted.terms.evidence_ref
    return _Outcome(
        result={
            "quote_id": quote_id,
            "structures": built,
            "alternatives_not_run": not_run,
        },
        key_figures={
            "quote_id": quote_id,
            "structures": [item.name for item in built],
            "principal_usd": built[0].principal_usd,
        },
    )


def _run_trade_finance_assessment(ctx: _Context) -> _Outcome:
    from analytics.trade_finance_assessment import assess, shipment_reference

    inputs = ctx.parse(AssessmentInputs)
    quoted, built, not_run = _structures(ctx, inputs)
    common = {
        "wbs_key": inputs.wbs_key,
        "existing_fee_overlap_usd": inputs.existing_fee_overlap_usd,
    }
    day = quoted.terms.shipment_day
    included_fees = _require_wbs(ctx, inputs.wbs_key).get("financing_fees_usd", 0)
    if inputs.existing_fee_overlap_usd > included_fees:
        raise FeasibilityAnnexuresError(
            "existing_fee_overlap_usd is above the scenario's "
            f"capex.breakdown.financing_fees_usd ({included_fees})"
        )
    with _module_may_decline():
        baseline = assess(ctx.result, None, **common)
        reference = shipment_reference(
            ctx.result, built[0], **common, shipment_reference_day=day
        )
        cases = [
            assess(ctx.result, item, **common, shipment_reference_day=day)
            for item in built
        ]
    return _Outcome(
        result={
            "quote_id": quoted.terms.evidence_ref,
            "baseline": baseline,
            "shipment_reference": reference,
            "cases": cases,
            "alternatives_not_run": not_run,
        },
        key_figures={
            case.name: {
                "incremental_buyer_cost_usd": case.incremental_buyer_cost_usd,
                "project_npv_usd": case.project_npv_usd,
                **_irr_figures(case.project_irr, case.equity_irr),
            }
            for case in cases
        },
    )


def _run_trade_finance_postcod(ctx: _Context) -> _Outcome:
    from analytics.trade_finance_postcod import replay
    from finance.trade_finance_structures import from_security, funded_credit

    inputs = ctx.parse(PostcodInputs)
    quoted = _quoted(ctx, inputs)
    try:
        credit = funded_credit(
            from_security(quoted.screen), **inputs.funded_credit.model_dump()
        )
    except ValueError as exc:
        if not quoted.any_supplied:
            raise
        raise _Declined(f"the declared credit does not fit the quotation: {exc}") from (
            exc
        )
    _require_wbs(ctx, inputs.wbs_key)
    with _module_may_decline():
        result = replay(
            ctx.result,
            credit,
            wbs_key=inputs.wbs_key,
            capitalize_security_fees=inputs.capitalize_security_fees,
            capitalize_funding_fee=inputs.capitalize_funding_fee,
        )
    return _Outcome(
        result={"quote_id": quoted.terms.evidence_ref, "replay": result},
        key_figures={
            **{
                key: result[key]
                for key in (
                    "minimum_annual_combined_coverage",
                    "canonical_min_dscr",
                    "project_npv_usd",
                    "equity_npv_usd",
                )
            },
            **_irr_figures(result["project_irr"], result["equity_irr"]),
        },
    )


def _economic_digest(config: Mapping[str, Any]) -> str:
    """Digest a scenario without the two parts that cannot move a figure.

    Those are its annexure inputs, which no finance path reads, and the loader's
    ``meta.source_path``, which records how the file was named rather than its content.
    """
    economic = {k: v for k, v in config.items() if k != SCENARIO_INPUTS_KEY}
    meta = economic.get("meta")
    if isinstance(meta, Mapping):
        economic["meta"] = {k: v for k, v in meta.items() if k != "source_path"}
    return config_sha256(economic)


def _run_scenario_file(ctx: _Context) -> str:
    """Return the file this run evaluated, relative to the input root.

    A scenario's own ``meta.source_path`` is not used. A scenario copied from another one
    can still hold the first one's name.
    """
    if ctx.scenario_file is not None:
        path = Path(os.path.realpath(ctx.scenario_file))
        root = Path(os.path.realpath(ctx.files.root))
        if path.is_relative_to(root):
            return path.relative_to(root).as_posix()
    raise _Declined(
        "this run was not loaded from a scenario file under the input root; name the "
        "file in the annexure's settings"
    )


def _own_config(ctx: _Context) -> tuple[Path, str]:
    """Read an annexure's settings file and name the scenario it is to evaluate.

    That is this run's own scenario file, unless the settings name one. Were a named file a
    different scenario, the bundle would file its figures under this run's configuration.
    """
    import yaml

    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.scenario_loader import load_scenario_config
    from finance.trade_finance_procurement import equipment_line

    inputs = ctx.parse(ConfigFileInputs)
    path, raw = ctx.files.read(inputs.config, label="annexure settings")
    settings = yaml.safe_load(raw)
    if not isinstance(settings, Mapping) or not all(
        isinstance(settings.get(key), str) for key in ("quote", "as_of", "wbs_key")
    ):
        raise FeasibilityAnnexuresError(
            f"{inputs.config} must name its quote, as_of and wbs_key"
        )
    if "intake_record" in settings:
        # A second record could disagree with the label taken from the run's own.
        raise FeasibilityAnnexuresError(
            f"{inputs.config} names an intake_record; the annexures use the run's own "
            "questionnaire record, given as run_intake.record"
        )
    _placeholder(ctx, settings["quote"], date.fromisoformat(settings["as_of"]))
    name = settings["scenario"] if "scenario" in settings else _run_scenario_file(ctx)
    scenario, _raw = ctx.files.read(name, label="annexure scenario")
    # The run holds the scenario as the engine priced it, so price the file's copy too.
    declared = evaluated_scenario_config(load_scenario_config(scenario))
    if _economic_digest(declared) != _economic_digest(ctx.config):
        raise FeasibilityAnnexuresError(
            f"{inputs.config} evaluates {name}, which is not the "
            "configuration this run evaluated"
        )
    with _module_may_decline():
        equipment_line(ctx.config, settings["wbs_key"])
    return path, name


def _module_files(
    ctx: _Context,
    emitted: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    kind: str = _SYNTHETIC_KIND,
) -> _Outcome:
    """Bind the files a report module wrote to the digests it returned for them."""
    written: dict[str, str] = {}
    for item in sorted(ctx.out_dir.iterdir()):
        digest = _file_sha256(item)
        returned = emitted.get(f"{item.suffix.lower().lstrip('.')}_sha256")
        if type(returned) is not str or not hmac.compare_digest(digest, returned):
            raise FeasibilityAnnexuresError(
                f"digest returned for {item.name} does not match the file"
            )
        written[item.name] = digest
    if result.get("evidence_kind", _SYNTHETIC_KIND) != kind:
        raise FeasibilityAnnexuresError(
            f"module evidence is {result.get('evidence_kind')!r}, not the {kind!r} this "
            "annexure is labelled with"
        )
    settings_digest = result["config_sha256"]
    if settings_digest not in ctx.files.digests.values():
        raise FeasibilityAnnexuresError(
            "annexure settings changed while they were read"
        )
    return _Outcome(
        result={"notice": result["notice"], "module_outputs": dict(emitted)},
        key_figures={"quote_id": result["quote_id"]},
        written=written,
    )


def _run_trade_finance_annexure(ctx: _Context) -> _Outcome:
    from app.reports.trade_finance_annexure import compute, emit

    path, scenario = _own_config(ctx)
    with _module_may_decline():
        data = compute(
            path,
            repo_root=ctx.files.root,
            scenario=scenario,
            intake_record=ctx.quotations.record,
            record_scenario=ctx.quotations.scenario_file,
            checked_on=ctx.quotations.checked_on,
        )
    kind = _SUPPLIED_KIND if ctx.quotations.any_supplied else _SYNTHETIC_KIND
    return _module_files(ctx, emit(data, ctx.out_dir), data, kind=kind)


def _run_trade_finance_extended_emit(ctx: _Context) -> _Outcome:
    from app.reports.trade_finance_extended_emit import (
        compute_extension,
        emit_extension,
    )

    path, scenario = _own_config(ctx)
    ctx.files.read(_PROVIDER_REGISTRY, label="provider evidence registry")
    with _module_may_decline():
        data = compute_extension(path, repo_root=ctx.files.root, scenario=scenario)
    return _module_files(ctx, emit_extension(data, ctx.out_dir), data)


def _run_trade_finance_extended(ctx: _Context) -> _Outcome:
    from finance.trade_finance_extended import commercial_evidence_status

    if ctx.raw_inputs:
        raise FeasibilityAnnexuresError("this annexure takes no inputs")
    status = commercial_evidence_status()
    return _Outcome(
        result=status,
        key_figures={
            "authenticated_bank_evidence": status["authenticated_bank_evidence"],
            "execution_eligible": status["execution_eligible"],
        },
    )


def _run_trade_finance_evidence_guard(ctx: _Context) -> _Outcome:
    from finance.trade_finance_evidence_guard import (
        TradeFinanceCandidateInput,
        evaluate_trade_finance_evidence_guard,
    )
    from finance.trade_finance_quotations import quotation_evidence, supplied_documents

    if ctx.raw_inputs is None:
        inputs = EvidenceGuardInputs(candidate=TradeFinanceCandidateInput())
    else:
        inputs = ctx.parse(EvidenceGuardInputs)
    for quotation in inputs.quotations:
        ctx.files.read(quotation.path, label="bank quotation")
        if not hmac.compare_digest(
            ctx.files.digests[PurePosixPath(quotation.path).as_posix()],
            quotation.sha256,
        ):
            raise FeasibilityAnnexuresError(
                f"sha256 declared for {quotation.path} does not match the file"
            )
    documents = supplied_documents(
        ctx.quotations.answers,
        checked_on=ctx.quotations.checked_on,
        repo_root=ctx.files.root,
    )
    receipt = evaluate_trade_finance_evidence_guard(
        inputs.candidate, [*inputs.quotations, *quotation_evidence(documents)]
    )
    return _Outcome(
        result={
            "candidate": inputs.candidate,
            "quotations": inputs.quotations,
            "receipt": receipt,
            "authentication_basis": (
                "authenticated and owner_approved are declared in the scenario YAML; "
                "this check confirms file digests only"
            ),
        },
        key_figures={
            "quotations_supplied": len(inputs.quotations) + len(documents),
            "satisfied_categories": receipt.satisfied_categories,
            "open_question_count": len(receipt.owner_questions),
        },
    )


def _run_hub_height_finance(ctx: _Context) -> _Outcome:
    from analytics.hub_height_finance import rank_hub_height_financial_candidates

    inputs = ctx.parse(HubHeightInputs)
    report = rank_hub_height_financial_candidates(
        config=ctx.config,
        candidates=inputs.candidates,
        baseline_candidate_id=inputs.baseline_candidate_id,
        basis=inputs.valuation_basis,
    )
    return _Outcome(
        result=report.to_dict(),
        key_figures={
            "ranked": {v.candidate_id: v.project_npv_usd for v in report.ranked},
            "excluded": [item.candidate_id for item in report.excluded],
            "best": report.best.candidate_id if report.best is not None else None,
            "optimum_selection_allowed": report.optimum_selection_allowed,
            "evidence_grade": report.evidence_grade,
            "finance_eligible": report.finance_eligible,
        },
        refusal=(
            None
            if report.enabled
            else "hub_height_finance.enabled is not true in the scenario"
        ),
    )


def _override_leaves(
    overrides: Mapping[str, Any], prefix: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Flatten overrides to one dotted path for each value they set."""
    leaves: dict[str, Any] = {}
    for key, value in overrides.items():
        path = (*prefix, str(key))
        if isinstance(value, Mapping) and value:
            leaves.update(_override_leaves(value, path))
        else:
            leaves[".".join(path)] = value
    return leaves


def _declares(config: Mapping[str, Any], path: str) -> bool:
    """Whether the scenario already has a value at a dotted path."""
    node: Any = config
    for key in path.split("."):
        if not isinstance(node, Mapping) or key not in node:
            return False
        node = node[key]
    return True


def _same_held_figures(left: Any, right: Any) -> bool:
    """Whether two trials publish the same held-financing returns."""
    if (left.held_equity_irr is None) != (right.held_equity_irr is None):
        return False
    return all(
        math.isclose(a, b)
        for a, b in zip(
            (
                *left.held_sponsor_cashflows_usd,
                left.held_equity_npv_usd,
                left.held_equity_irr or 0.0,
                left.committed_fixed_debt_min_dscr,
            ),
            (
                *right.held_sponsor_cashflows_usd,
                right.held_equity_npv_usd,
                right.held_equity_irr or 0.0,
                right.committed_fixed_debt_min_dscr,
            ),
            strict=True,
        )
    )


def _run_held_equity_returns(ctx: _Context) -> _Outcome:
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.mc.held_equity_returns import (
        BoundModelEvaluation,
        evaluate_held_equity_cohort,
    )
    from analytics.pipeline_v14_enhanced import PipelineValidationError

    def evaluate(overrides: Mapping[str, Any]) -> Any:
        if not overrides:
            return ctx.result
        return evaluate_with_overrides(
            raw_config=ctx.config, overrides=overrides, return_full_result=True
        )

    def hold(trials: Sequence[tuple[str, Mapping[str, Any], Any]]) -> Any:
        return evaluate_held_equity_cohort(
            base_config=ctx.config,
            base_evaluation=ctx.result,
            evaluations=[
                BoundModelEvaluation(
                    trial_identity=name,
                    overrides=dict(overrides),
                    full_result=full_result,
                    index=index,
                )
                for index, (name, overrides, full_result) in enumerate(trials)
            ],
            expected_trial_identities=[name for name, _overrides, _result in trials],
        )

    inputs = ctx.parse(HeldEquityInputs)
    named = [
        (trial.trial_identity, trial.overrides, evaluate(trial.overrides))
        for trial in inputs.trials
    ]
    with _module_may_decline():
        cohort = hold(named)
    # A misspelt path, or a term this annexure holds fixed, would publish the remaining
    # case's figures under this trial's name. Overrides may also belong together, such as
    # a capex total and its breakdown, so one without its own effect is named, not refused.
    with _module_may_decline():
        base = hold([("base", {}, ctx.result)]).trials[0]
    without_effect: dict[str, list[str]] = {}
    for trial, outcome in zip(inputs.trials, cohort.trials, strict=True):
        name = trial.trial_identity
        if _same_held_figures(outcome, base):
            raise FeasibilityAnnexuresError(
                f"trial {name!r} does not change the held-financing returns: its "
                f"overrides {sorted(_override_leaves(trial.overrides))} are misspelt, "
                "equal the scenario's own values, or set terms that this annexure "
                "holds fixed or this scenario's returns do not use"
            )
        without_effect[name] = []
        leaves = _override_leaves(trial.overrides)
        for path in leaves if len(leaves) > 1 else ():
            others = {key: value for key, value in leaves.items() if key != path}
            try:
                rest = hold([("rest", others, evaluate(others))]).trials[0]
            except (PipelineValidationError, ValueError):
                continue  # The trial cannot run without this override, so it matters.
            if not _same_held_figures(outcome, rest):
                continue
            if not _declares(ctx.config, path):
                raise FeasibilityAnnexuresError(
                    f"trial {name!r}: override {path!r} is not in the scenario and does "
                    "not change the held-financing returns; check its spelling"
                )
            without_effect[name].append(path)
    return _Outcome(
        result={
            "overrides": {t.trial_identity: t.overrides for t in inputs.trials},
            "overrides_without_effect_of_their_own": without_effect,
            "cohort": cohort,
        },
        key_figures={
            "min_committed_dscr": cohort.min_committed_dscr,
            "trials": {
                trial.trial_identity: {
                    "held_equity_irr": trial.held_equity_irr,
                    "held_irr_ranks_reliably": trial.held_irr_ranks_reliably,
                    "held_equity_npv_usd": trial.held_equity_npv_usd,
                    "overrides_without_effect_of_their_own": without_effect[
                        trial.trial_identity
                    ],
                }
                for trial in cohort.trials
            },
        },
    )


def _run_climate_risk_disclosure(ctx: _Context) -> _Outcome:
    from app.reports.climate_risk_disclosure import (
        ClimateRiskDisclosureContext,
        render_climate_risk_disclosure_html,
    )

    context = ctx.parse(ClimateRiskDisclosureContext)
    page = render_climate_risk_disclosure_html(context)
    return _Outcome(
        result=context,
        key_figures={
            "risk_drivers": len(context.drivers),
            "drivers_not_evaluated": [
                item.risk_id for item in context.missing_analyses_drivers
            ],
        },
        rendered={"climate_risk_disclosure.html": ctx.html(page)},
    )


def _run_tender_gap_dossier(ctx: _Context) -> _Outcome:
    from app.reports.tender_gap_dossier_emit import (
        build_dossier,
        render_dossier_html,
        render_dossier_markdown,
    )

    inputs = ctx.parse(TenderGapInputs)
    dossier = build_dossier(
        **{name: getattr(inputs, name) for name in type(inputs).model_fields}
    )
    return _Outcome(
        result=dossier,
        key_figures={
            "gaps_by_severity": dict(dossier.severity_counts),
            "unverified_gaps": [gap.gap_id for gap in dossier.unverified],
            "register_digest": dossier.register_digest,
        },
        rendered={
            "tender_gap_dossier.html": ctx.html(render_dossier_html(dossier)),
            "tender_gap_dossier.md": ctx.markdown(render_dossier_markdown(dossier)),
        },
    )


def _annual_ghi(raw: bytes, inputs: SolarTrendInputs) -> Any:
    """Parse a one-row-per-year GHI table; refuse gaps, duplicates and bad numbers."""
    import pandas as pd

    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8")), strict=True))
    try:
        years = [int(row[inputs.year_column]) for row in rows]
        values = [float(row[inputs.ghi_column]) for row in rows]
    except (KeyError, TypeError, ValueError) as exc:
        raise FeasibilityAnnexuresError(
            f"{inputs.series_csv}: every row needs a whole {inputs.year_column} and a "
            f"numeric {inputs.ghi_column}"
        ) from exc
    if not years or years != list(range(years[0], years[0] + len(years))):
        raise FeasibilityAnnexuresError(
            f"{inputs.series_csv}: years must be consecutive, ascending and unique"
        )
    if not all(math.isfinite(value) and value > 0 for value in values):
        raise FeasibilityAnnexuresError(
            f"{inputs.series_csv}: irradiation must be finite and positive"
        )
    return pd.DataFrame(
        {inputs.ghi_column: values}, index=pd.to_datetime([f"{y}-12-31" for y in years])
    )


def _run_solar_long_term_trend(ctx: _Context) -> _Outcome:
    from solar_resource.long_term_trend import (
        MIN_TREND_YEARS,
        PERIOD_ENERGY_BASIS,
        analyze_long_term_solar_resource,
    )

    inputs = ctx.parse(SolarTrendInputs)
    _path, raw = ctx.files.read(inputs.series_csv, label="annual GHI table")
    series = _annual_ghi(raw, inputs)
    years = len(series)
    if years < MIN_TREND_YEARS:
        reason = (
            f"the series spans {years} year(s); a trend needs at least "
            f"{MIN_TREND_YEARS}"
        )
        return _Outcome(result={"years": years}, key_figures={}, refusal=reason)
    analysis = analyze_long_term_solar_resource(
        series,
        inputs.ghi_column,
        base_energy_gwh=inputs.base_energy_gwh,
        base_cf=inputs.base_cf,
        source=inputs.source,
    )
    trend = analysis["trend"]
    return _Outcome(
        result={
            "trend": trend,
            "period_ghi": analysis["period_ghi"],
            "period_energy_basis": PERIOD_ENERGY_BASIS,
            "recommendation": analysis["recommendation"],
            "source": inputs.source,
        },
        key_figures={
            "classification": trend.classification,
            "sen_slope_per_decade": trend.sen_slope_per_decade,
            "mk_pvalue": trend.mk_pvalue,
        },
        rendered={"solar_long_term_trend.md": ctx.markdown(analysis["markdown"])},
    )


def _run_feasibility_execution(ctx: _Context) -> _Outcome:
    from analytics.contracts_v14 import D3BExecutionFailure
    from analytics.feasibility_execution import execute_evaluation_request
    from analytics.feasibility_report_contract import EvaluationRequest, ProjectCase

    inputs = ctx.parse(FeasibilityExecutionInputs)
    _case_path, case_raw = ctx.files.read(inputs.project_case, label="project case")
    _req_path, request_raw = ctx.files.read(inputs.request, label="evaluation request")
    outcome = execute_evaluation_request(
        project_case=ProjectCase.model_validate_json(case_raw),
        request=EvaluationRequest.model_validate_json(request_raw),
        scenario_authority_id=inputs.scenario_authority_id,
    )
    if isinstance(outcome, D3BExecutionFailure):
        failure = outcome.failure
        return _Outcome(
            result=outcome.model_dump(),
            key_figures={"failure_code": failure.code, "phase": failure.phase},
            refusal=f"{failure.code.value} in phase {failure.phase.value}",
        )
    if outcome.evaluated_config_sha256 != ctx.config_digest:
        raise FeasibilityAnnexuresError(
            "the evaluation request names a scenario other than the one this run evaluated"
        )
    identity = {
        name: getattr(outcome, name)
        for name in (
            "request_id",
            "project_id",
            "case_id",
            "project_case_revision",
            "project_case_sha256",
            "evaluation_request_sha256",
            "authority_id",
            "config_id",
            "source_file_sha256",
            "resolved_config_sha256",
            "evaluated_config_sha256",
            "evidence_cutoff",
            "valuation_date",
            "warnings",
            "fx_degraded",
            "outcome",
        )
    }
    return _Outcome(
        result={"execution": identity, "kpis": outcome.full_result["kpis"]},
        key_figures={"outcome": outcome.outcome, "request_id": outcome.request_id},
    )


def _run_feasibility_inputs(ctx: _Context) -> _Outcome:
    """Print the run's own list. The run makes it when the scenario asks (#1991)."""
    if "feasibility_inputs" not in ctx.result:
        raise _Declined(
            "the run made no list: set feasibility_inputs.enabled in the scenario"
        )
    listed = ctx.result["feasibility_inputs"]

    def table(head: Sequence[str], rows: Iterator[Sequence[Any]]) -> str:
        def line(tag: str, cells: Sequence[Any]) -> str:
            inner = "".join(f"<{tag}>{html.escape(str(c))}</{tag}>" for c in cells)
            return f"<tr>{inner}</tr>"

        body = "".join(line("td", row) for row in rows)
        return f"<table>{line('th', head)}{body}</table>"

    coverage, grid, reliance = listed["coverage"], listed["grid"], listed["reliance"]
    page = (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        "<title>Feasibility evidence and reviews</title>"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto}"
        "td,th{border-bottom:1px solid;padding:.4rem;text-align:left;"
        "vertical-align:top}</style></head>"
        "<body><h1>Feasibility evidence and reviews</h1>"
        "<p>This study is not qualified and not bankable.</p><h2>Inputs</h2>"
        + table(
            ("Input", "Status", "What the results use"),
            (
                (row["label"], row["status_text"], row["used_in_results"] or "")
                for row in listed["inputs"]
            ),
        )
        + "<h2>Independent reviews</h2>"
        + table(
            ("Review", "Status", "Outcome", "Signed on"),
            (
                (
                    row["label"],
                    row["status_text"],
                    str(row["outcome"] or "").replace("_", " "),
                    row["signed_on"] or "",
                )
                for row in listed["reviews"]
            ),
        )
        + "<h2>Other checks</h2>"
        + table(
            ("Check", "Status"),
            iter(
                (
                    (grid["label"], grid["status_text"]),
                    (
                        coverage["label"],
                        f"{coverage['status'].replace('_', ' ')}. {coverage['detail']}",
                    ),
                    ("Permission to rely on the study", reliance["status_text"]),
                )
            ),
        )
        + "".join(f"<p>{html.escape(note)}</p>" for note in listed["notes"])
        + f"<p>Scenario SHA-256: {listed['scenario_sha256']}</p></body></html>"
    )
    return _Outcome(
        result=listed,
        key_figures=dict(listed["counts"]),
        rendered={"feasibility_inputs.html": ctx.html(page)},
    )


_HANDLERS: dict[str, Callable[[_Context], _Outcome]] = {
    "feasibility_execution": _run_feasibility_execution,
    "feasibility_inputs": _run_feasibility_inputs,
    "hub_height_finance": _run_hub_height_finance,
    "held_equity_returns": _run_held_equity_returns,
    "trade_finance_assessment": _run_trade_finance_assessment,
    "trade_finance_postcod": _run_trade_finance_postcod,
    "climate_risk_disclosure": _run_climate_risk_disclosure,
    "tender_gap_dossier": _run_tender_gap_dossier,
    "trade_finance_annexure": _run_trade_finance_annexure,
    "trade_finance_extended_emit": _run_trade_finance_extended_emit,
    "trade_finance_core": _run_trade_finance_core,
    "trade_finance_structures": _run_trade_finance_structures,
    "trade_finance_extended": _run_trade_finance_extended,
    "trade_finance_evidence_guard": _run_trade_finance_evidence_guard,
    "solar_long_term_trend": _run_solar_long_term_trend,
}


def _run_annexure(
    entry: AnnexureEntrySpec,
    spec: AnnexureDispatchSpec,
    result: Mapping[str, Any],
    config: Mapping[str, Any],
    input_root: Path,
    staging: Path,
    scenario_file: Path | None,
    quotations: RunQuotations,
) -> AnnexureResultRecord:
    """Compute one annexure and write its files under ``staging``."""
    from analytics.pipeline_v14_enhanced import PipelineValidationError

    block = spec.inputs.get(entry.annexure_id)
    label = input_label(block, placeholder_quote=entry.synthetic_only)
    if entry.synthetic_only or entry.uses_bank_quotations:
        label = quotations.label(label, used=entry.uses_bank_quotations)
    sources = quotations.sources if entry.uses_bank_quotations else ()
    out_dir = staging / entry.annexure_id
    ctx = _Context(
        annexure_id=entry.annexure_id,
        raw_inputs=None if block is None else block.inputs,
        result=result,
        config=config,
        config_digest=spec.config_sha256,
        files=InputFiles(input_root),
        out_dir=out_dir,
        label=label,
        scenario_file=scenario_file,
        quotations=quotations,
    )
    try:
        try:
            outcome = _HANDLERS[entry.annexure_id](ctx)
        except _Declined as exc:
            outcome = _Outcome(result=None, key_figures={}, refusal=str(exc))
        result_json = _plain(outcome.result)
        key_figures = _plain(outcome.key_figures)
    except (
        ArithmeticError,
        LookupError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        PipelineValidationError,
    ) as exc:
        raise FeasibilityAnnexuresError(f"{entry.annexure_id}: {exc}") from exc

    header = {
        "annexure_id": entry.annexure_id,
        "module_path": entry.module_path,
        "entrypoint": entry.entrypoint,
        "status": "executed" if outcome.refusal is None else "refused",
        "input_label": label,
        "evidence_tier": None if block is None else block.evidence_tier,
        "source_reference": None if block is None else block.source_reference,
        "input_files": dict(sorted(ctx.files.digests.items())),
        "bank_quotations": [row.model_dump(mode="json") for row in sources],
        "key_figures": key_figures,
        "detail": outcome.refusal,
    }
    files = dict(outcome.rendered)
    files[ANNEXURE_JSON_NAME] = _json_bytes(
        {
            "schema_id": ANNEXURE_SCHEMA_ID,
            "config_sha256": spec.config_sha256,
            "hold_union": list(HOLD_UNION),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "release_authorized": False,
            **header,
            "inputs": None if block is None else block.inputs,
            "result": result_json,
        }
    )
    expected = _expected_files(entry)
    if (
        outcome.refusal is None
        and tuple(sorted({*files, *outcome.written})) != expected
    ):
        raise FeasibilityAnnexuresError(
            f"{entry.annexure_id}: wrote {sorted({*files, *outcome.written})}, "
            f"expected {list(expected)}"
        )
    out_dir.mkdir(exist_ok=True)
    digests = dict(outcome.written)
    for name, content in files.items():
        write_regular_file_bytes(out_dir / name, content, label="annexure file")
        digests[name] = hashlib.sha256(content).hexdigest()
    return AnnexureResultRecord(
        **header,
        artifact_sha256={
            f"{entry.annexure_id}/{name}": digests[name] for name in sorted(digests)
        },
    )


def _check_target(path: Path) -> Path:
    """Resolve the bundle target, refusing symlinks and files that are not our bundle."""
    if path.suffix != ".json":
        raise FeasibilityAnnexuresError(f"bundle path must end in .json: {path}")
    if path.is_symlink() or path.parent.is_symlink():
        raise FeasibilityAnnexuresError(f"refusing symlinked bundle path: {path}")
    if path.exists() and not stat.S_ISREG(os.lstat(path).st_mode):
        raise FeasibilityAnnexuresError(f"bundle path must be a regular file: {path}")
    if path.exists():
        _check_own_bundle(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.parent.resolve(strict=True) / path.name


def _check_own_bundle(path: Path) -> None:
    """Refuse to replace a JSON file that is not a feasibility annexures bundle."""
    try:
        schema = load_strict_json_object(path, label="existing bundle")[0].get(
            "schema_id"
        )
    except ValueError as exc:
        raise FeasibilityAnnexuresError(
            f"refusing to replace {path}: it is not an annexures bundle"
        ) from exc
    if not isinstance(schema, str) or not schema.startswith(_BUNDLE_SCHEMA_FAMILY):
        raise FeasibilityAnnexuresError(
            f"refusing to replace {path}: it is not an annexures bundle"
        )


def _check_replaceable(files_dir: Path, bundle_path: Path) -> None:
    """Refuse to replace a files directory that holds anything this emitter did not name."""
    if files_dir.is_symlink() or (files_dir.exists() and not files_dir.is_dir()):
        raise FeasibilityAnnexuresError(f"refusing to replace {files_dir}")
    if not files_dir.exists():
        return
    known = set(annexure_artifact_files(bundle_path))
    known_dirs = {path.parent for path in known}
    for item in files_dir.rglob("*"):
        ours = (
            item in known_dirs
            if item.is_dir() and not item.is_symlink()
            else item in known
        )
        if not ours or item.is_symlink():
            raise FeasibilityAnnexuresError(
                f"refusing to replace {files_dir}: unexpected entry {item.name}"
            )


def _publish(new_bundle: Path, target: Path, old_dir: Path) -> None:
    """Swap a finished bundle and its files into place, or put the earlier ones back.

    The earlier bundle and files are moved to ``old_dir`` and checked there, where no one
    can still add to them by their published path. They are deleted by the caller, only
    once the new bundle has been verified in place.
    """
    moves = [
        (annexure_files_dir(target), old_dir / annexure_files_dir(target).name),
        (target, old_dir / target.name),
    ]
    new_moves = [
        (annexure_files_dir(new_bundle), annexure_files_dir(target)),
        (new_bundle, target),
    ]
    done: list[tuple[Path, Path]] = []
    try:
        for source, destination in moves:
            if os.path.lexists(source):
                os.replace(source, destination)
                done.append((source, destination))
        old_bundle = old_dir / target.name
        _check_replaceable(annexure_files_dir(old_bundle), old_bundle)
        if os.path.lexists(old_bundle):
            _check_target(old_bundle)
        for source, destination in new_moves:
            if os.path.lexists(destination):
                raise FeasibilityAnnexuresError(
                    f"{destination} appeared while the bundle was being published"
                )
            os.replace(source, destination)
            done.append((source, destination))
        verify_feasibility_annexures_on_disk(target)
    except BaseException as exc:
        try:
            for source, destination in reversed(done):
                os.replace(destination, source)
        except OSError as failure:
            raise _RestoreError(
                f"publishing failed ({exc}) and the earlier bundle could not be put "
                f"back; its files are in {old_dir.parent}"
            ) from failure
        raise


def emit_feasibility_annexures(
    spec: AnnexureDispatchSpec,
    output_path: Path,
    *,
    result: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    input_root: Path = _REPO_ROOT,
    scenario_file: Path | None = None,
    quotations: RunQuotations | None = None,
) -> tuple[Path, FeasibilityAnnexuresBundle]:
    """Compute the selected annexures, write their files and seal the bundle.

    All annexures are computed in a temporary directory first. If any of them fails, or
    publishing fails, an earlier bundle at ``output_path`` is left as it was. Two runs
    writing to one path at the same time are not supported.

    Args:
        spec: Validated selection, run digest and inputs.
        output_path: Destination of the bundle JSON.
        result: Full result of the finished run.
        effective_config: Scenario configuration that run evaluated.
        input_root: Directory that every input file must lie under.
        scenario_file: File the run evaluated, for annexures that evaluate it again.
        quotations: The run questionnaire's bank quotations; none when not given.

    Returns:
        The written bundle path and the bundle.

    Raises:
        FeasibilityAnnexuresError: An input, computation or target is invalid.
    """
    if not isinstance(spec, AnnexureDispatchSpec):
        raise FeasibilityAnnexuresError(
            f"spec must be an AnnexureDispatchSpec; got {type(spec).__name__}"
        )
    if config_sha256(effective_config) != spec.config_sha256:
        raise FeasibilityAnnexuresError(
            "effective_config is not the configuration named by config_sha256"
        )
    target = _check_target(Path(output_path))
    files_dir = annexure_files_dir(target)
    _check_replaceable(files_dir, target)

    work = Path(tempfile.mkdtemp(prefix=f".{target.stem}.", dir=target.parent))
    keep_work = False
    try:
        new_bundle = work / "new" / target.name
        staging = annexure_files_dir(new_bundle)
        staging.mkdir(parents=True)
        records = tuple(
            _run_annexure(
                ANNEXURE_REGISTRY[aid],
                spec,
                result,
                effective_config,
                input_root,
                staging,
                scenario_file,
                quotations or RunQuotations(checked_on=date.today()),
            )
            for aid in spec.selected_annexures
        )
        unsigned = FeasibilityAnnexuresBundle(
            config_sha256=spec.config_sha256,
            selected_annexures=spec.selected_annexures,
            results=records,
            bundle_sha256="0" * hashlib.sha256().digest_size * 2,
        )
        bundle = unsigned.model_copy(
            update={"bundle_sha256": _bundle_digest(unsigned.model_dump(mode="json"))}
        )
        write_regular_file_bytes(
            new_bundle,
            _json_bytes(bundle.model_dump(mode="json")),
            label="annexures bundle",
        )
        old_dir = work / "old"
        old_dir.mkdir()
        _publish(new_bundle, target, old_dir)
    except _RestoreError:
        keep_work = True
        raise
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)
    return target, bundle


def verify_feasibility_annexures_bundle(
    bundle_or_mapping: FeasibilityAnnexuresBundle | Mapping[str, Any],
) -> FeasibilityAnnexuresBundle:
    """Check a bundle's schema, holds, registry metadata and own digest.

    This does not read the annexure files; use
    :func:`verify_feasibility_annexures_on_disk` for those.
    """
    raw = (
        bundle_or_mapping.model_dump(mode="json")
        if isinstance(bundle_or_mapping, FeasibilityAnnexuresBundle)
        else bundle_or_mapping
    )
    if not isinstance(raw, Mapping):
        raise FeasibilityAnnexuresError(
            "bundle must be a FeasibilityAnnexuresBundle or mapping"
        )
    bundle = FeasibilityAnnexuresBundle.model_validate(dict(raw))
    if bundle.hold_union != HOLD_UNION:
        raise FeasibilityAnnexuresError(
            "bundle hold_union does not match canonical HOLD_UNION"
        )
    if bundle.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise FeasibilityAnnexuresError(
            "bundle non_reliance_notice does not match canonical F5_NON_RELIANCE_NOTICE"
        )
    ids = tuple(record.annexure_id for record in bundle.results)
    if len(set(ids)) != len(ids) or ids != bundle.selected_annexures:
        raise FeasibilityAnnexuresError(
            "bundle results must match selected_annexures once each, in order"
        )
    for record in bundle.results:
        entry = ANNEXURE_REGISTRY.get(record.annexure_id)
        if entry is None:
            raise FeasibilityAnnexuresError(
                f"unknown annexure_id in bundle: {record.annexure_id!r}"
            )
        if (record.module_path, record.entrypoint) != (
            entry.module_path,
            entry.entrypoint,
        ):
            raise FeasibilityAnnexuresError(
                f"bundle metadata mismatch for {record.annexure_id!r}"
            )
        expected = {f"{entry.annexure_id}/{name}" for name in _expected_files(entry)}
        listed = set(record.artifact_sha256)
        if listed != expected and not (
            record.status == "refused"
            and listed == {f"{entry.annexure_id}/{ANNEXURE_JSON_NAME}"}
        ):
            raise FeasibilityAnnexuresError(
                f"bundle file list mismatch for {record.annexure_id!r}"
            )
    if not hmac.compare_digest(
        bundle.bundle_sha256, _bundle_digest(bundle.model_dump(mode="json"))
    ):
        raise FeasibilityAnnexuresError("bundle_sha256 mismatch")
    return bundle


def verify_feasibility_annexures_on_disk(
    bundle_path: Path,
) -> FeasibilityAnnexuresBundle:
    """Check a written bundle and re-hash every annexure file beside it.

    Raises:
        FeasibilityAnnexuresError: A file is altered, missing, extra or not regular.
    """
    raw, _digest = load_strict_json_object(bundle_path, label="annexures bundle")
    bundle = verify_feasibility_annexures_bundle(raw)
    files_dir = annexure_files_dir(bundle_path)
    listed = {
        name: digest
        for record in bundle.results
        for name, digest in record.artifact_sha256.items()
    }
    if files_dir.is_symlink() or not files_dir.is_dir():
        raise FeasibilityAnnexuresError(f"annexure files are missing: {files_dir}")
    entries = list(files_dir.rglob("*"))
    folders = {item for item in entries if item.is_dir() and not item.is_symlink()}
    present = {item.relative_to(files_dir).as_posix() for item in entries} - {
        item.relative_to(files_dir).as_posix()
        for item in folders
        if any(item.iterdir())
    }
    if present != set(listed):
        raise FeasibilityAnnexuresError(
            f"annexure files differ from the bundle: missing "
            f"{sorted(set(listed) - present)}, unexpected {sorted(present - set(listed))}"
        )
    for name, digest in listed.items():
        if not hmac.compare_digest(_file_sha256(files_dir / name), digest):
            raise FeasibilityAnnexuresError(f"annexure file was altered: {name}")
    for record in bundle.results:
        _check_record_matches_file(bundle, record, files_dir)
    return bundle


def _check_record_matches_file(
    bundle: FeasibilityAnnexuresBundle, record: AnnexureResultRecord, files_dir: Path
) -> None:
    """Refuse a bundle that describes an annexure differently from its own file."""
    path = files_dir / record.annexure_id / ANNEXURE_JSON_NAME
    written = json.loads(path.read_bytes())
    stated = {
        **record.model_dump(mode="json", exclude={"artifact_sha256"}),
        "config_sha256": bundle.config_sha256,
        "hold_union": list(bundle.hold_union),
        "non_reliance_notice": bundle.non_reliance_notice,
        "release_authorized": bundle.release_authorized,
    }
    differing = sorted(key for key, value in stated.items() if written[key] != value)
    if differing:
        raise FeasibilityAnnexuresError(
            f"bundle and {record.annexure_id}/{ANNEXURE_JSON_NAME} disagree on {differing}"
        )


def emit_feasibility_annexures_from_pipeline(
    result: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    output_path: Path,
    *,
    selected_annexures: Sequence[str],
    input_root: Path = _REPO_ROOT,
    scenario_file: Path | None = None,
    quotations: RunQuotations | None = None,
) -> tuple[Path, FeasibilityAnnexuresBundle]:
    """Emit the annexures a run selected, with inputs from its scenario YAML.

    ``quotations`` holds the bank quotations from the run's own questionnaire record.
    """
    if not isinstance(result, Mapping):
        raise FeasibilityAnnexuresError("pipeline result must be a mapping")
    if not isinstance(effective_config, Mapping):
        raise FeasibilityAnnexuresError("effective_config must be a mapping")
    if not selected_annexures:
        raise FeasibilityAnnexuresError(
            "the emitter is on but feasibility_annexures.annexures selects nothing; "
            f"choose from {sorted(ANNEXURE_REGISTRY)}"
        )
    manifest = result.get("run_manifest")
    digest = manifest.get("config_sha256") if isinstance(manifest, Mapping) else None
    try:
        spec = AnnexureDispatchSpec.model_validate(
            {
                "selected_annexures": tuple(selected_annexures),
                "config_sha256": digest,
                "inputs": scenario_input_blocks(
                    effective_config, tuple(ANNEXURE_REGISTRY)
                ),
            }
        )
    except AnnexureInputError as exc:
        raise FeasibilityAnnexuresError(str(exc)) from exc
    except ValueError as exc:
        raise FeasibilityAnnexuresError(f"invalid annexure request: {exc}") from exc
    return emit_feasibility_annexures(
        spec,
        Path(output_path),
        result=result,
        effective_config=effective_config,
        input_root=input_root,
        scenario_file=scenario_file,
        quotations=quotations,
    )


__all__ = [
    "ANNEXURE_JSON_NAME",
    "ANNEXURE_REGISTRY",
    "ANNEXURE_SCHEMA_ID",
    "BUNDLE_SCHEMA_ID",
    "DEFAULT_FEASIBILITY_ANNEXURES_NAME",
    "AnnexureDispatchSpec",
    "AnnexureEntrySpec",
    "AnnexureResultRecord",
    "FeasibilityAnnexuresBundle",
    "FeasibilityAnnexuresError",
    "annexure_artifact_files",
    "annexure_files_dir",
    "emit_feasibility_annexures",
    "emit_feasibility_annexures_from_pipeline",
    "list_registered_annexures",
    "verify_feasibility_annexures_bundle",
    "verify_feasibility_annexures_on_disk",
]
