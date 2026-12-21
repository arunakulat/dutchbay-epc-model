"""Opt-in feasibility annexure dispatcher and sealed bundle emitter (Bucket 2, #2541).

Provides a single typed, fail-closed, default-off registry and invocation surface for
fourteen optional feasibility annexure and domain modules without altering any canonical
finance, debt, cashflow, IRR, DSCR, NPV, or covenant calculation:

- ``feasibility_execution`` — ``analytics.feasibility_execution``
- ``hub_height_finance`` — ``analytics.hub_height_finance``
- ``held_equity_returns`` — ``analytics.mc.held_equity_returns``
- ``trade_finance_assessment`` — ``analytics.trade_finance_assessment``
- ``trade_finance_postcod`` — ``analytics.trade_finance_postcod``
- ``climate_risk_disclosure`` — ``app.reports.climate_risk_disclosure``
- ``tender_gap_dossier`` — ``app.reports.tender_gap_dossier_emit``
- ``trade_finance_annexure`` — ``app.reports.trade_finance_annexure``
- ``trade_finance_extended_emit`` — ``app.reports.trade_finance_extended_emit``
- ``trade_finance_core`` — ``finance.trade_finance``
- ``trade_finance_structures`` — ``finance.trade_finance_structures``
- ``trade_finance_extended`` — ``finance.trade_finance_extended``
- ``trade_finance_evidence_guard`` — ``finance.trade_finance_evidence_guard``
- ``solar_long_term_trend`` — ``solar_resource.long_term_trend``

All emitted bundles preserve ``HOLD_UNION``, ``F5_NON_RELIANCE_NOTICE``, and
``release_authorized=False``, and seal canonical SHA-256 digests for every artifact and
the bundle manifest itself.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.yield_consistency import (
    read_regular_file_bytes,
    write_regular_file_bytes,
)

BUNDLE_SCHEMA_ID = "dutchbay.feasibility_annexures_bundle.v1"
DEFAULT_FEASIBILITY_ANNEXURES_NAME = "feasibility_annexures_bundle.json"

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")


class FeasibilityAnnexuresError(ValueError):
    """Raised when annexure dispatch specs, targets, or bundle receipts fail validation."""


class AnnexureEntrySpec(BaseModel):
    """Registry metadata describing one opt-in feasibility annexure entrypoint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    annexure_id: str
    module_path: str
    entrypoint: str
    description: str


ANNEXURE_REGISTRY: dict[str, AnnexureEntrySpec] = {
    "feasibility_execution": AnnexureEntrySpec(
        annexure_id="feasibility_execution",
        module_path="analytics.feasibility_execution",
        entrypoint="execute_evaluation_request",
        description="Typed feasibility evaluation-request execution hook.",
    ),
    "hub_height_finance": AnnexureEntrySpec(
        annexure_id="hub_height_finance",
        module_path="analytics.hub_height_finance",
        entrypoint="hub_height_finance_screening_enabled",
        description="Hub-height financial screening flag and candidate ranking hook.",
    ),
    "held_equity_returns": AnnexureEntrySpec(
        annexure_id="held_equity_returns",
        module_path="analytics.mc.held_equity_returns",
        entrypoint="evaluate_held_equity_cohort",
        description="Held equity-returns Monte Carlo cohort evaluator hook.",
    ),
    "trade_finance_assessment": AnnexureEntrySpec(
        annexure_id="trade_finance_assessment",
        module_path="analytics.trade_finance_assessment",
        entrypoint="assess",
        description="Trade-finance screening assessment hook.",
    ),
    "trade_finance_postcod": AnnexureEntrySpec(
        annexure_id="trade_finance_postcod",
        module_path="analytics.trade_finance_postcod",
        entrypoint="replay",
        description="Post-COD trade-finance cashflow replay hook.",
    ),
    "climate_risk_disclosure": AnnexureEntrySpec(
        annexure_id="climate_risk_disclosure",
        module_path="app.reports.climate_risk_disclosure",
        entrypoint="render_climate_risk_disclosure_html",
        description="HTML climate-risk disclosure partial/page renderer.",
    ),
    "tender_gap_dossier": AnnexureEntrySpec(
        annexure_id="tender_gap_dossier",
        module_path="app.reports.tender_gap_dossier_emit",
        entrypoint="build_dossier",
        description="Tender-gap dossier register builder and Markdown renderer.",
    ),
    "trade_finance_annexure": AnnexureEntrySpec(
        annexure_id="trade_finance_annexure",
        module_path="app.reports.trade_finance_annexure",
        entrypoint="compute",
        description="Trade-finance screening annexure compute/emit hook.",
    ),
    "trade_finance_extended_emit": AnnexureEntrySpec(
        annexure_id="trade_finance_extended_emit",
        module_path="app.reports.trade_finance_extended_emit",
        entrypoint="compute_extension",
        description="Extended trade-finance annexure compute/emit hook.",
    ),
    "trade_finance_core": AnnexureEntrySpec(
        annexure_id="trade_finance_core",
        module_path="finance.trade_finance",
        entrypoint="evaluate",
        description="Core synthetic trade-finance terms evaluator hook.",
    ),
    "trade_finance_structures": AnnexureEntrySpec(
        annexure_id="trade_finance_structures",
        module_path="finance.trade_finance_structures",
        entrypoint="from_security",
        description="Trade-finance security-to-structure mapper hook.",
    ),
    "trade_finance_extended": AnnexureEntrySpec(
        annexure_id="trade_finance_extended",
        module_path="finance.trade_finance_extended",
        entrypoint="commercial_evidence_status",
        description="Fail-closed commercial evidence status reporter for trade finance.",
    ),
    "trade_finance_evidence_guard": AnnexureEntrySpec(
        annexure_id="trade_finance_evidence_guard",
        module_path="finance.trade_finance_evidence_guard",
        entrypoint="evaluate_trade_finance_evidence_guard",
        description="Trade-finance bank-quotation evidence guard evaluator.",
    ),
    "solar_long_term_trend": AnnexureEntrySpec(
        annexure_id="solar_long_term_trend",
        module_path="solar_resource.long_term_trend",
        entrypoint="analyze_long_term_solar_resource",
        description="Long-term solar GHI trend analysis hook.",
    ),
}


def list_registered_annexures() -> tuple[AnnexureEntrySpec, ...]:
    """Return all registered opt-in feasibility annexures sorted by ``annexure_id``."""
    return tuple(ANNEXURE_REGISTRY[key] for key in sorted(ANNEXURE_REGISTRY))


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _bundle_digest(payload: Mapping[str, Any]) -> str:
    return _canonical_sha256({k: v for k, v in payload.items() if k != "bundle_sha256"})


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_target_file(path: Path, *, label: str) -> Path:
    if not isinstance(path, Path):
        raise FeasibilityAnnexuresError(f"{label} must be a Path")
    if path.is_symlink():
        raise FeasibilityAnnexuresError(f"refusing symlinked {label}: {path}")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise FeasibilityAnnexuresError(f"cannot inspect {label}: {path}") from exc
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise FeasibilityAnnexuresError(f"{label} must be a regular file: {path}")
    return path


def _validate_output_dir(path: Path) -> Path:
    if path.is_symlink():
        raise FeasibilityAnnexuresError(f"refusing symlinked output_dir: {path}")
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise FeasibilityAnnexuresError(
            f"output_dir must be a regular directory: {path}"
        )
    return path.resolve(strict=True)


def _write_text_artifact(
    out_dir: Path, filename: str, content: str
) -> tuple[str, dict[str, str]]:
    encoded = content.encode("utf-8")
    target = _validate_target_file(out_dir / filename, label="annexure artifact")
    write_regular_file_bytes(target, encoded, label="annexure artifact")
    return str(target), {str(target): _sha256_bytes(encoded)}


class AnnexureDispatchSpec(BaseModel):
    """Validated opt-in dispatch request selecting feasibility annexures to emit."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    selected_annexures: tuple[str, ...] = ()
    config_sha256: str | None = None
    options: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("enabled must be a strict bool")
        return value

    @field_validator("config_sha256")
    @classmethod
    def _check_opt_hex64(cls, value: str | None) -> str | None:
        if value is not None and not _HEX64_RE.fullmatch(value):
            raise ValueError("config_sha256 must be 64-char lowercase hex")
        return value

    @model_validator(mode="after")
    def _check_annexures(self) -> AnnexureDispatchSpec:
        seen: set[str] = set()
        for aid in self.selected_annexures:
            if aid not in ANNEXURE_REGISTRY:
                raise ValueError(
                    f"unknown annexure_id {aid!r}; valid: {sorted(ANNEXURE_REGISTRY)}"
                )
            if aid in seen:
                raise ValueError(f"duplicate annexure_id {aid!r}")
            seen.add(aid)
        unknown_opts = sorted(set(self.options) - set(ANNEXURE_REGISTRY))
        if unknown_opts:
            raise ValueError(f"unknown annexure option key(s): {unknown_opts}")
        return self


class AnnexureResultRecord(BaseModel):
    """Execution or skipped-no-input status for one requested annexure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    annexure_id: str
    module_path: str
    entrypoint: str
    status: Literal["executed", "skipped_no_input"]
    artifact_paths: tuple[str, ...] = ()
    artifact_sha256: dict[str, str] = Field(default_factory=dict)
    summary: dict[str, Any] = Field(default_factory=dict)
    detail: str | None = None

    @model_validator(mode="after")
    def _check_artifacts_and_digests(self) -> AnnexureResultRecord:
        if len(self.artifact_paths) != len(set(self.artifact_paths)):
            raise ValueError("artifact_paths must not contain duplicates")
        if set(self.artifact_sha256.keys()) != set(self.artifact_paths):
            raise ValueError("artifact_sha256 keys must match artifact_paths exactly")
        for path_key, digest in self.artifact_sha256.items():
            if type(digest) is not str or not _HEX64_RE.fullmatch(digest):
                raise ValueError(
                    f"artifact_sha256[{path_key!r}] must be 64-char lowercase hex"
                )
        return self


class FeasibilityAnnexuresBundle(BaseModel):
    """Tamper-evident manifest bundling opt-in feasibility annexure outcomes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.feasibility_annexures_bundle.v1"] = (
        "dutchbay.feasibility_annexures_bundle.v1"
    )
    config_sha256: str | None = None
    selected_annexures: tuple[str, ...]
    results: tuple[AnnexureResultRecord, ...]
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    release_authorized: Literal[False] = False
    bundle_sha256: str

    @field_validator("bundle_sha256")
    @classmethod
    def _check_bundle_hex64(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError("bundle_sha256 must be 64-char lowercase hex")
        return value

    @field_validator("config_sha256")
    @classmethod
    def _check_opt_cfg_hex64(cls, value: str | None) -> str | None:
        if value is not None and not _HEX64_RE.fullmatch(value):
            raise ValueError("config_sha256 must be 64-char lowercase hex")
        return value


_DispatchHandler = Callable[
    [AnnexureEntrySpec, Mapping[str, Any], Mapping[str, Any] | None, Path],
    AnnexureResultRecord,
]


def _skipped(entry: AnnexureEntrySpec, detail: str) -> AnnexureResultRecord:
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="skipped_no_input",
        detail=detail,
    )


def _run_feasibility_execution(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from analytics.feasibility_execution import execute_evaluation_request

    if "kwargs" not in opts:
        return _skipped(entry, "options.kwargs not supplied")
    result = execute_evaluation_request(**opts["kwargs"])
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"result_type": type(result).__name__},
    )


def _run_hub_height_finance(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from analytics.hub_height_finance import hub_height_finance_screening_enabled

    target_cfg = opts.get("config", cfg)
    if not isinstance(target_cfg, Mapping):
        return _skipped(entry, "effective_config or options.config not supplied")
    enabled = bool(hub_height_finance_screening_enabled(target_cfg))
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"screening_enabled": enabled},
    )


def _run_held_equity_returns(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from analytics.mc.held_equity_returns import evaluate_held_equity_cohort

    if "cohort_kwargs" not in opts:
        return _skipped(entry, "options.cohort_kwargs not supplied")
    cohort = evaluate_held_equity_cohort(**opts["cohort_kwargs"])
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"result_type": type(cohort).__name__},
    )


def _run_trade_finance_assessment(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from analytics.trade_finance_assessment import assess

    if "kwargs" not in opts:
        return _skipped(entry, "options.kwargs not supplied")
    result = assess(**opts["kwargs"])
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"result_type": type(result).__name__},
    )


def _run_trade_finance_postcod(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from analytics.trade_finance_postcod import replay

    if "replay_kwargs" not in opts:
        return _skipped(entry, "options.replay_kwargs not supplied")
    result = replay(**opts["replay_kwargs"])
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"result_type": type(result).__name__},
    )


def _run_climate_risk_disclosure(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    out_dir: Path,
) -> AnnexureResultRecord:
    from app.reports.climate_risk_disclosure import render_climate_risk_disclosure_html

    if "context" not in opts:
        return _skipped(entry, "options.context not supplied")
    html_text = render_climate_risk_disclosure_html(opts["context"])
    path_str, digests = _write_text_artifact(
        out_dir, "climate_risk_disclosure.html", html_text
    )
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        artifact_paths=(path_str,),
        artifact_sha256=digests,
        summary={"bytes": len(html_text.encode("utf-8"))},
    )


def _run_tender_gap_dossier(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    out_dir: Path,
) -> AnnexureResultRecord:
    from app.reports.tender_gap_dossier_emit import (
        build_dossier,
        render_dossier_markdown,
    )

    if "kwargs" not in opts:
        return _skipped(entry, "options.kwargs not supplied")
    dossier = build_dossier(**opts["kwargs"])
    md_text = render_dossier_markdown(dossier)
    path_str, digests = _write_text_artifact(out_dir, "tender_gap_dossier.md", md_text)
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        artifact_paths=(path_str,),
        artifact_sha256=digests,
        summary={"bytes": len(md_text.encode("utf-8"))},
    )


_SUFFIX_TO_DIGEST_KEY: dict[str, str] = {
    ".json": "json_sha256",
    ".pdf": "pdf_sha256",
    ".xlsx": "xlsx_sha256",
}


def _collect_and_verify_subdir_artifacts(
    sub_dir: Path, returned: Mapping[str, Any]
) -> tuple[tuple[str, ...], dict[str, str], dict[str, Any]]:
    """Collect regular files inside ``sub_dir`` and cross-check returned ``*_sha256``."""
    if sub_dir.is_symlink() or not sub_dir.is_dir():
        raise FeasibilityAnnexuresError(
            f"emitted annexure directory must be a regular directory: {sub_dir}"
        )
    paths: list[str] = []
    digests: dict[str, str] = {}
    for item in sorted(sub_dir.iterdir()):
        if item.is_symlink():
            raise FeasibilityAnnexuresError(
                f"refusing symlinked emitted artifact: {item}"
            )
        if not item.is_file():
            raise FeasibilityAnnexuresError(
                f"unexpected non-regular entry in annexure directory: {item}"
            )
        _raw, actual_sha = read_regular_file_bytes(item, label="annexure artifact")
        resolved_str = str(item.resolve(strict=True))
        paths.append(resolved_str)
        digests[resolved_str] = actual_sha
        digest_key = _SUFFIX_TO_DIGEST_KEY.get(item.suffix.lower())
        if digest_key is not None and digest_key in returned:
            expected_sha = returned[digest_key]
            if type(expected_sha) is not str or not _HEX64_RE.fullmatch(expected_sha):
                raise FeasibilityAnnexuresError(
                    f"returned {digest_key} is not valid 64-char lowercase hex"
                )
            if not hmac.compare_digest(actual_sha, expected_sha):
                raise FeasibilityAnnexuresError(
                    f"returned {digest_key} does not match {item.name}"
                )
    if not paths:
        raise FeasibilityAnnexuresError(
            f"annexure emitter wrote no regular artifacts under {sub_dir}"
        )
    summary: dict[str, Any] = {"artifact_count": len(paths)}
    for key, val in returned.items():
        if not key.endswith("_sha256"):
            summary[key] = val
    return tuple(paths), digests, summary


def _run_trade_finance_annexure(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    out_dir: Path,
) -> AnnexureResultRecord:
    from app.reports.trade_finance_annexure import compute, emit

    if "config_path" not in opts or "repo_root" not in opts:
        return _skipped(entry, "options.config_path and options.repo_root required")
    sub_dir = out_dir / "trade_finance_annexure"
    if sub_dir.is_symlink() or sub_dir.exists():
        raise FeasibilityAnnexuresError(
            f"refusing pre-existing or symlinked annexure directory: {sub_dir}"
        )
    data = compute(Path(opts["config_path"]), repo_root=Path(opts["repo_root"]))
    emitted = emit(data, sub_dir)
    paths, digests, summary = _collect_and_verify_subdir_artifacts(sub_dir, emitted)
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        artifact_paths=paths,
        artifact_sha256=digests,
        summary=summary,
    )


def _run_trade_finance_extended_emit(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    out_dir: Path,
) -> AnnexureResultRecord:
    from app.reports.trade_finance_extended_emit import (
        compute_extension,
        emit_extension,
    )

    if "config_path" not in opts or "repo_root" not in opts:
        return _skipped(entry, "options.config_path and options.repo_root required")
    sub_dir = out_dir / "trade_finance_extended"
    if sub_dir.is_symlink() or sub_dir.exists():
        raise FeasibilityAnnexuresError(
            f"refusing pre-existing or symlinked annexure directory: {sub_dir}"
        )
    data = compute_extension(
        Path(opts["config_path"]), repo_root=Path(opts["repo_root"])
    )
    emitted = emit_extension(data, sub_dir)
    paths, digests, summary = _collect_and_verify_subdir_artifacts(sub_dir, emitted)
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        artifact_paths=paths,
        artifact_sha256=digests,
        summary=summary,
    )


def _run_trade_finance_core(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from finance.trade_finance import evaluate

    if "terms" not in opts:
        return _skipped(entry, "options.terms not supplied")
    req_verified = opts.get("require_verified", False)
    if not isinstance(req_verified, bool):
        raise FeasibilityAnnexuresError(
            "trade_finance_core options.require_verified must be a strict bool"
        )
    screen = evaluate(opts["terms"], require_verified=req_verified)
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"result_type": type(screen).__name__},
    )


def _run_trade_finance_structures(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from finance.trade_finance_structures import from_security

    if "screen" not in opts:
        return _skipped(entry, "options.screen not supplied")
    structure = from_security(opts["screen"])
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"result_type": type(structure).__name__},
    )


def _run_trade_finance_extended(
    entry: AnnexureEntrySpec,
    _opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from finance.trade_finance_extended import commercial_evidence_status

    status = commercial_evidence_status()
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={
            "authenticated_bank_evidence": status["authenticated_bank_evidence"],
            "execution_eligible": status["execution_eligible"],
            "evidence_guard_schema": status["evidence_guard_schema"],
        },
    )


def _run_trade_finance_evidence_guard(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from finance.trade_finance_evidence_guard import (
        TradeFinanceCandidateInput,
        evaluate_trade_finance_evidence_guard,
    )

    candidate = opts.get("candidate", TradeFinanceCandidateInput())
    quotations = opts.get("quotations", ())
    receipt = evaluate_trade_finance_evidence_guard(candidate, quotations)
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={
            "bankable": receipt.bankable,
            "all_quotations_verified": receipt.all_quotations_verified,
            "open_question_count": len(receipt.owner_questions),
            "guard_sha256": receipt.guard_sha256,
        },
    )


def _run_solar_long_term_trend(
    entry: AnnexureEntrySpec,
    opts: Mapping[str, Any],
    _cfg: Mapping[str, Any] | None,
    _out_dir: Path,
) -> AnnexureResultRecord:
    from solar_resource.long_term_trend import analyze_long_term_solar_resource

    if "series" not in opts:
        return _skipped(entry, "options.series not supplied")
    result = analyze_long_term_solar_resource(opts["series"], **opts.get("kwargs", {}))
    return AnnexureResultRecord(
        annexure_id=entry.annexure_id,
        module_path=entry.module_path,
        entrypoint=entry.entrypoint,
        status="executed",
        summary={"result_type": type(result).__name__},
    )


_DISPATCHERS: dict[str, _DispatchHandler] = {
    "feasibility_execution": _run_feasibility_execution,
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


def emit_feasibility_annexures(
    spec: AnnexureDispatchSpec,
    output_path: Path,
    *,
    effective_config: Mapping[str, Any] | None = None,
) -> tuple[Path, FeasibilityAnnexuresBundle]:
    """Execute selected opt-in feasibility annexures and write a sealed JSON manifest.

    Args:
        spec: Validated :class:`AnnexureDispatchSpec` naming annexures and options.
        output_path: Regular non-symlink destination path for the bundle JSON.
        effective_config: Optional effective scenario configuration mapping.

    Returns:
        Tuple of ``(written_bundle_path, FeasibilityAnnexuresBundle)``.

    Raises:
        FeasibilityAnnexuresError: Invalid spec type, symlinked/non-regular target.
    """
    if not isinstance(spec, AnnexureDispatchSpec):
        raise FeasibilityAnnexuresError(
            f"spec must be an AnnexureDispatchSpec; got {type(spec).__name__}"
        )
    target = _validate_target_file(Path(output_path), label="bundle output_path")
    out_dir = _validate_output_dir(target.parent)
    target = out_dir / target.name
    _validate_target_file(target, label="bundle output_path")

    results: list[AnnexureResultRecord] = []
    for aid in spec.selected_annexures:
        entry = ANNEXURE_REGISTRY[aid]
        handler = _DISPATCHERS[aid]
        opts = spec.options.get(aid, {})
        results.append(handler(entry, opts, effective_config, out_dir))

    unsigned = {
        "schema_id": BUNDLE_SCHEMA_ID,
        "config_sha256": spec.config_sha256,
        "selected_annexures": list(spec.selected_annexures),
        "results": [r.model_dump(mode="json") for r in results],
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "release_authorized": False,
    }
    digest = _canonical_sha256(unsigned)
    bundle = FeasibilityAnnexuresBundle(
        config_sha256=spec.config_sha256,
        selected_annexures=spec.selected_annexures,
        results=tuple(results),
        bundle_sha256=digest,
    )
    payload = (
        json.dumps(
            bundle.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    write_regular_file_bytes(target, payload, label="feasibility annexures bundle")
    return target, bundle


def verify_feasibility_annexures_bundle(
    bundle_or_mapping: FeasibilityAnnexuresBundle | Mapping[str, Any],
) -> FeasibilityAnnexuresBundle:
    """Validate schema, HOLD union, non-reliance notice, authority flag, and SHA-256."""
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
    if bundle.release_authorized is not False:
        raise FeasibilityAnnexuresError("release_authorized must remain False")
    if len(bundle.selected_annexures) != len(set(bundle.selected_annexures)):
        raise FeasibilityAnnexuresError(
            "bundle selected_annexures must not contain duplicates"
        )
    result_ids = [r.annexure_id for r in bundle.results]
    if len(result_ids) != len(set(result_ids)):
        raise FeasibilityAnnexuresError(
            "bundle results must not contain duplicate annexure_id entries"
        )
    if tuple(result_ids) != bundle.selected_annexures:
        raise FeasibilityAnnexuresError(
            "bundle results must match selected_annexures in order"
        )
    for record in bundle.results:
        entry = ANNEXURE_REGISTRY.get(record.annexure_id)
        if entry is None:
            raise FeasibilityAnnexuresError(
                f"unknown annexure_id in bundle: {record.annexure_id!r}"
            )
        if (
            record.module_path != entry.module_path
            or record.entrypoint != entry.entrypoint
        ):
            raise FeasibilityAnnexuresError(
                f"bundle metadata mismatch for {record.annexure_id!r}"
            )
    expected_digest = _bundle_digest(bundle.model_dump(mode="json"))
    if not hmac.compare_digest(bundle.bundle_sha256, expected_digest):
        raise FeasibilityAnnexuresError("bundle_sha256 mismatch")
    return bundle


def emit_feasibility_annexures_from_pipeline(
    result: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    output_path: Path,
    *,
    selected_annexures: Sequence[str] = (),
    options: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[Path, FeasibilityAnnexuresBundle]:
    """Emit ``feasibility_annexures_bundle.json`` from a completed pipeline result."""
    if not isinstance(result, Mapping):
        raise FeasibilityAnnexuresError("pipeline result must be a mapping")
    if not isinstance(effective_config, Mapping):
        raise FeasibilityAnnexuresError("effective_config must be a mapping")
    manifest = result.get("run_manifest")
    cfg_digest: str | None = None
    if isinstance(manifest, Mapping) and "config_sha256" in manifest:
        raw_sha = manifest["config_sha256"]
        if raw_sha is not None:
            if type(raw_sha) is not str or not _HEX64_RE.fullmatch(raw_sha):
                raise FeasibilityAnnexuresError(
                    "run_manifest.config_sha256 must be 64-char lowercase hex"
                )
            cfg_digest = raw_sha
    spec = AnnexureDispatchSpec(
        enabled=True,
        selected_annexures=tuple(selected_annexures),
        config_sha256=cfg_digest,
        options={k: dict(v) for k, v in (options or {}).items()},
    )
    return emit_feasibility_annexures(
        spec, Path(output_path), effective_config=effective_config
    )


__all__ = [
    "ANNEXURE_REGISTRY",
    "BUNDLE_SCHEMA_ID",
    "DEFAULT_FEASIBILITY_ANNEXURES_NAME",
    "AnnexureDispatchSpec",
    "AnnexureEntrySpec",
    "AnnexureResultRecord",
    "FeasibilityAnnexuresBundle",
    "FeasibilityAnnexuresError",
    "emit_feasibility_annexures",
    "emit_feasibility_annexures_from_pipeline",
    "list_registered_annexures",
    "verify_feasibility_annexures_bundle",
]
