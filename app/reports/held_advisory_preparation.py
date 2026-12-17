"""Held Report Writer advisory preparation, separate from effective report emission.

Uses canonical advisory producers without reimplementing their calculations, changing
scenario inputs, authenticating source references or authorizing reliance. The CLI reads
private, supplied configuration and optional Budget requests and emits JSON to stdout.
"""

from __future__ import annotations

import argparse
import hashlib
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

import yaml
from pydantic import BaseModel, ConfigDict

from analytics.budget_2027_advisory import (
    EvidenceRefusal,
    LevyEvidence,
    StorageCapacityQuote,
    pal_advisory_saving,
    storage_capacity_screen,
    upstream_schedule_screen,
    validate_mpip_totals,
)
from analytics.conditions_precedent import build_cp_report
from analytics.development_readiness import build_readiness_report
from analytics.run_manifest import config_sha256
from analytics.tariff_legal_status import TariffRegistry
from app.reports.tariff_status_section import build_tariff_status

_SCREEN_STATUS = Literal[
    "not_requested", "not_declared", "incomplete", "prepared_held", "refused"
]


class AdvisoryPreparationError(ValueError):
    """The preparation subject cannot be bound to the supplied request."""


@dataclass(frozen=True)
class UpstreamRequest:
    assumed_project_cod_year: int
    planned_upstream_completion_year: int


@dataclass(frozen=True)
class MpipRequest:
    total_cost_million_lkr: Decimal
    yearly_million_lkr: tuple[Decimal, ...]


class BudgetAdvisoryRequests(BaseModel):
    """Every Budget input is explicit; absent screens have no computed result."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )

    pal: LevyEvidence | None = None
    storage_capacity: StorageCapacityQuote | None = None
    upstream_schedule: UpstreamRequest | None = None
    mpip: MpipRequest | None = None


class HeldDisposition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: _SCREEN_STATUS
    note: str
    payload: dict[str, Any] | None = None


class HeldAdvisoryPreparation(BaseModel):
    """Private preparation projection, not a report or financial evidence receipt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.report-writer.held-advisories.v1"] = (
        "dutchbay.report-writer.held-advisories.v1"
    )
    scenario_name: str
    config_sha256: str
    supplied_config_pin_matched: Literal[True] | None
    budget_request_sha256: str | None
    tariff_legal_status: HeldDisposition
    development_readiness: HeldDisposition
    conditions_precedent: HeldDisposition
    budget_2027: dict[str, HeldDisposition]
    qualification: Literal["not_evaluated"] = "not_evaluated"
    report_go: Literal[False] = False
    release_authorized: Literal[False] = False


def _refused(label: str, exc: Exception) -> HeldDisposition:
    return HeldDisposition(
        status="refused",
        note=f"{label}: canonical producer refused input ({type(exc).__name__}); no reliance.",
    )


def _tariff(
    config: Mapping[str, Any], scenario_name: str, registry: TariffRegistry | None
) -> HeldDisposition:
    try:
        _, block = build_tariff_status(config, scenario_name, registry)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        return _refused("Tariff status", exc)
    status: _SCREEN_STATUS
    if not block.recorded:
        status = "not_declared"
    elif (
        block.headline_needs_label
        or block.window_flags
        or any(row.needs_label for row in block.rows)
    ):
        status = "incomplete"
    else:
        status = "prepared_held"
    return HeldDisposition(
        status=status,
        note="Canonical recorded tariff labels and windows only; not a legal opinion or revenue admission.",
        payload=block.model_dump(mode="json"),
    )


def _register_status(
    declared: bool, missing: tuple[str, ...], findings: bool
) -> _SCREEN_STATUS:
    if not declared and not findings:
        return "not_declared"
    if missing or findings:
        return "incomplete"
    return "prepared_held"


def _readiness(config: Mapping[str, Any]) -> HeldDisposition:
    try:
        result = build_readiness_report(config)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        return _refused("Development readiness", exc)
    return HeldDisposition(
        status=_register_status(
            "development_readiness" in config, result.missing, bool(result.findings)
        ),
        note="Declared register only; a missing or incomplete register is not development approval.",
        payload=asdict(result),
    )


def _conditions(config: Mapping[str, Any]) -> HeldDisposition:
    try:
        result = build_cp_report(config)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        return _refused("Conditions precedent", exc)
    return HeldDisposition(
        status=_register_status(
            "conditions_precedent" in config, result.missing, bool(result.findings)
        ),
        note="Declared checklist only; no drawdown clearance, even when declared items are satisfied.",
        payload=asdict(result),
    )


def _screen(request: Callable[[], dict[str, Any]] | None, note: str) -> HeldDisposition:
    if request is None:
        return HeldDisposition(status="not_requested", note=note)
    try:
        payload = request()
    except EvidenceRefusal as exc:
        return HeldDisposition(status="refused", note=f"{note} Refused: {exc}")
    return HeldDisposition(status="prepared_held", note=note, payload=payload)


def _mpip(request: MpipRequest) -> dict[str, Any]:
    validate_mpip_totals(request.total_cost_million_lkr, request.yearly_million_lkr)
    return {"stated_total_reconciles": True}


def _pal(request: LevyEvidence) -> dict[str, Any]:
    return {"conditional_pal_saving_lkr": pal_advisory_saving(request)}


def _storage(request: StorageCapacityQuote) -> dict[str, Any]:
    return asdict(storage_capacity_screen(request))


def _upstream(request: UpstreamRequest) -> dict[str, Any]:
    return asdict(
        upstream_schedule_screen(
            request.assumed_project_cod_year, request.planned_upstream_completion_year
        )
    )


def _budget(requests: BudgetAdvisoryRequests | None) -> dict[str, HeldDisposition]:
    req = requests if requests is not None else BudgetAdvisoryRequests()
    pal = partial(_pal, req.pal) if req.pal is not None else None
    storage = (
        partial(_storage, req.storage_capacity)
        if req.storage_capacity is not None
        else None
    )
    upstream = (
        partial(_upstream, req.upstream_schedule)
        if req.upstream_schedule is not None
        else None
    )
    mpip = partial(_mpip, req.mpip) if req.mpip is not None else None
    return {
        "pal": _screen(
            pal,
            "Conditional PAL arithmetic only; source references are not authenticated or legally admitted.",
        ),
        "storage_capacity": _screen(
            storage,
            "Nominal capacity-service arithmetic only; not equipment CAPEX or guaranteed revenue.",
        ),
        "upstream_schedule": _screen(
            upstream,
            "Calendar-year comparison only; no grid readiness finding or COD change.",
        ),
        "mpip": _screen(
            mpip,
            "Arithmetic reconciliation only; no project allocation or construction financing admitted.",
        ),
    }


def prepare_held_advisories(
    config: Mapping[str, Any],
    scenario_name: str,
    *,
    expected_config_sha256: str | None = None,
    budget_requests: BudgetAdvisoryRequests | None = None,
    registry: TariffRegistry | None = None,
) -> HeldAdvisoryPreparation:
    """Prepare canonical advisory projections without running the model or admitting inputs.

    A matching config pin proves equality to the caller's supplied pin, not provenance
    of an effective native run or independent review. The scenario registry key is explicit.
    """
    if not isinstance(scenario_name, str) or not scenario_name.strip():
        raise AdvisoryPreparationError("scenario registry key is required")
    digest = config_sha256(config)
    if expected_config_sha256 is not None and digest != expected_config_sha256:
        raise AdvisoryPreparationError("supplied config digest mismatch")
    # Revalidate a caller-supplied model including a potentially copied nested value.
    if budget_requests is not None:
        budget_requests = BudgetAdvisoryRequests.model_validate_json(
            budget_requests.model_dump_json()
        )
    pin_matched: Literal[True] | None = (
        True if expected_config_sha256 is not None else None
    )
    return HeldAdvisoryPreparation(
        scenario_name=scenario_name,
        config_sha256=digest,
        supplied_config_pin_matched=pin_matched,
        budget_request_sha256=(
            hashlib.sha256(
                budget_requests.model_dump_json().encode("utf-8")
            ).hexdigest()
            if budget_requests is not None
            else None
        ),
        tariff_legal_status=_tariff(config, scenario_name, registry),
        development_readiness=_readiness(config),
        conditions_precedent=_conditions(config),
        budget_2027=_budget(budget_requests),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "config", type=Path, help="explicit supplied YAML mapping (no Hydra resolution)"
    )
    parser.add_argument(
        "--scenario-name", required=True, help="explicit canonical tariff registry key"
    )
    parser.add_argument("--expected-config-sha256")
    parser.add_argument(
        "--budget-request",
        type=Path,
        help="private JSON with explicit Budget screen requests",
    )
    args = parser.parse_args()
    try:
        config = yaml.safe_load(args.config.read_text())
        if not isinstance(config, dict):
            raise AdvisoryPreparationError("configuration must be a mapping")
        requests = (
            BudgetAdvisoryRequests.model_validate_json(args.budget_request.read_bytes())
            if args.budget_request is not None
            else None
        )
        result = prepare_held_advisories(
            config,
            args.scenario_name,
            expected_config_sha256=args.expected_config_sha256,
            budget_requests=requests,
        )
    except (ValueError, OSError, yaml.YAMLError) as exc:
        parser.exit(2, f"Held advisory preparation refused: {type(exc).__name__}\n")
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
