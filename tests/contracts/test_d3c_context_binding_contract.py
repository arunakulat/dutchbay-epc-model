"""Constructive and hostile controls for the held D3C-1b context binding."""

from __future__ import annotations

import ast
import copy
import hashlib
import inspect
import json
import os
import struct
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

import jsonschema  # type: ignore[import-untyped]
import pytest
from pydantic import ValidationError

import analytics.evaluation_v14 as evaluation_v14
import analytics.feasibility_execution as execution
import analytics.feasibility_report_contract.context_binding as context_binding
from analytics.contracts_v14 import (
    AuthoredScenarioPathAuthority,
    D3BAuthoredNumericValue,
    D3BExecutionSuccess,
    D3BNumericProjectionReceipt,
)
from analytics.feasibility_report_contract import (
    AssumptionReference,
    EvaluationRequest,
    ProjectCase,
    resolved_config_sha256,
)
from analytics.feasibility_report_contract.assembly_authority import (
    AcceptedAssemblyAuthority,
    GovernedByteArtifactRole,
)
from analytics.feasibility_report_contract.context_binding import (
    BlockedD3CContextBinding,
    D3CContextBindingCandidate,
    D3CContextBindingError,
    GovernedArtifactPayload,
    _bind_d3c_context_from_catalogue_for_test,
    _reingress_d3c_context_candidate_from_catalogue_for_test,
    bind_d3c_context,
    d3b_execution_success_content_digest,
    reingress_d3c_context_candidate,
    reingress_d3c_context_candidate_json,
)
from analytics.feasibility_report_contract.result_facade import (
    D3C_SECTION_IDS,
    ResultObservationState,
)
from analytics.feasibility_result_projection import project_d3b_result
from tests.contracts.test_d3b_execution_contract import (
    _AUTHORITY_ID,
    _bundle,
    _gateway_result,
    _install_gateway,
)
from tests.contracts.test_d3c_assembly_authority_contract import _accepted_payload
from tests.contracts.test_project_case_contract import _case_payload

_MODULE = Path(
    cast(
        str,
        __import__(
            "analytics.feasibility_report_contract.context_binding",
            fromlist=["context_binding"],
        ).__file__,
    )
).resolve()
_UTC = timezone.utc
# 16.3.0 (#3061 PR-2A pipeline NaN convergence and zero-WACC discount hardening, DOC-02: only VERSION moved): repinned for the engine identity.
# 16.2.3 (#3061 amounts that cannot be read or cannot be true, DOC-02: only VERSION moved): repinned for the engine identity.
# 16.2.2 (#3061, second names): repinned for the engine identity.
# 16.2.1 (#3061 refuse a setting written twice, DOC-02: only VERSION moved): repinned for the engine identity.
# 16.2.0 (#3059 V17-E4b Wave Global-1a VN/ID/PH jurisdiction packs, DOC-02: only VERSION moved): repinned for the engine identity.
# 16.1.0 (#3057 V17-E3b default-off BESS SPV CFADS integration toggle, DOC-02): repinned for the engine identity and default-zero BESS fold row columns.
# 16.0.0 (#3007 v16.0.0 release cut, DOC-02: only VERSION moved): repinned for the engine identity.
# 15.39.7 (#2960 REM-05 statutory 10% CIF uplift & gross/net terminal-value dividend WHT, DOC-02): repinned for the engine identity.
# #2910 (D-05 explicit boolean tax.interest_deductibility preflight): D3B fixture declares
# tax.interest_deductibility True (the figure the tax engine used to fill in); echoed into
# the config snapshot with zero computed value change.
# 15.39.6 (#2876 BESS-3 monthly reconciliation & quarterly CFADS, DOC-02): repinned for the engine identity.
# 15.39.5 (#2870 BESS tabular_curve SoH, held/combined models, standby load, BOL diagnostics, DOC-02): repinned for the engine identity.
# 15.39.4 (#2697 stated equity rate, DOC-02): repinned for the engine identity.
# 15.39.2 (#2698 wind assessment terms from the scenario, DOC-02): repinned for the engine identity.
# 15.39.1 (#1399 DSRA top-up and release terms, DOC-02): repinned for the engine identity.
# 15.39.0 (#924 edit-01 Dolphin 3 LKR-fixed optimized SPV waterfall, Decision Cards 1-3, DOC-02): repinned for the engine identity.
# 15.38.0 (#924 edit-01 Dolphin 2 commercial-wind, GIS plates & 2032 scenarios, DOC-02): repinned for the engine identity.
# 15.37.9 (#2541 Option A plant-basis scenarios + SPV lease waterfall, DOC-02): repinned for the engine identity.
# 15.37.7 (LLCR covenant read from monte_carlo, owner ruling 18 Dec 2026): repinned for the engine identity.
# #2226 A03a (15.37.3): repinned the controlled mocked-gateway engine identity.
# Moves with the canonical lender-case result and engine identity; last re-pinned by
# #1429's equity-distribution E01 step (15.37.0), whose D3B fixture now declares
# constraints.min_dscr_covenant 1.25 (the figure the equity engine used to fill in):
# the new config key is echoed into the result and no computed value moves. Before that by
# #1629 (native capex FX and #1696 follow-ups, 15.37.0): the digest equals main's engine with
# only the VERSION bump, so only the engine identity moved. Before that by
# #1917 (FX depreciation combined band, 15.36.0): the digest equals main's engine with
# only the VERSION bump, so only the engine identity moved. Before that by
# #1898 (Monte Carlo samples FX depreciation, 15.35.0): the digest equals main's engine with
# only the VERSION bump, so only the engine identity moved. Before that by
# #1899 (capex price date in every capex reader, 15.34.0): the digest equals main's engine
# with only the VERSION bump, so only the engine identity moved. Before that by
# #1845 (annual-covenant lender sizing, 15.33.0): the digest equals main's engine with only
# the VERSION bump, so only the engine identity moved. Before that by
# #1874's revenue-SSCL removal from 15 scenarios (15.32.0): only the engine identity moved
# (main's engine with only the VERSION bump gives the same digest; the lender case is not
# one of the 15). Before that by
# #1779's refinanced-tranche lock-up (15.31.0): only the engine identity moved (main's
# engine with only the VERSION bump gives the same digest). Before that by
# #1823's held battery in the Blue Whale headline KPIs (15.30.0): only the engine identity
# moved (main's engine with only the VERSION bump gives the same digest). Before that by
# #1429's covenant-terms step (D08, D09), whose D3B fixture now declares debt.dsra_months 6
# and constraints.max_balloon_pct 0.10 (the figures the engine used to fill in): the new
# config keys are echoed into the result and no computed value moves (main's engine gives
# the same digest with the same fixture). Before that by
# #1736's one cash basis for the post-maturity sweep (15.29.0): only the engine identity
# moved (this branch at 15.28.0 gives the previous digest; the lender case is a refinance
# and does not reach the sweep). Before that by
# #1578's per-technology capex price basis (15.28.0): only the engine identity moved (main's
# engine with only the VERSION bump gives the same digest). Before that by
# #1429's debt-fallback step, whose D3B fixture now declares debt.debt_ratio 0.70 (the
# gearing the engine used to fill in): the new config key is echoed into the result and no
# computed value moves (main's engine gives the same digest with the same fixture). Before
# that by #1429 (15.27.0), whose D3B fixture now declares returns.project_discount_rate 0.10 (the
# rate it was always discounted at): the new config key is echoed into the result, the
# engine identity moves, and no computed value moves. Before that by
# the Blue Whale capex and opex price dates, #1569 (15.26.0: only the engine identity
# moved), before that by
# DutchBay dropping to 14 turbines (#1577, 15.25.0: the lender-case result and the engine
# identity both moved), before that by
# the construction-period guard, #1570 (15.24.0: only the engine identity moved), before
# that by #1525's undefined project IRR (15.23.0: only the engine identity moved), before
# that by the Blue Whale turbine on DutchBay T2 (15.22.0: only the engine identity moved),
# before that by the PUCSL escalable O&M indexation (15.21.0: only the engine identity moved), before
# that by the opex currency split (15.20.0: only the engine identity moved), before that by
# the Blue Whale turbine shadow (15.19.0: only the engine identity moved), before that by
# Blue Whale PR 7 (15.18.0: only the engine identity moved), before that by
# Blue Whale PR 6 (15.17.0: only the engine identity moved), before that by
# Blue Whale PR 5 (15.16.0: only the engine identity moved), before that by
# Blue Whale PR 4 (15.15.0: only the engine identity moved), before that by
# Blue Whale PR 3 (15.14.0: only the engine identity moved), before that by
# Blue Whale PR 2 (15.13.0: only the engine identity moved), before that by
# Blue Whale PR 1 (15.12.0: only the engine identity moved), before that by
# #1528 (tariff research, 15.11.0: only the engine identity moved), before that by
# #1526 (balloon interest deducted for tax, 15.10.0: only the engine identity moved;
# the digest did not move with #1526's canon change before the bump), before that by
# #1510 (post-maturity balloon carry, 15.9.0: the engine identity moved) and by #1396
# part B (refinance canon, 15.8.0).
_KNOWN_D3B_SUCCESS_DIGEST = (
    "ce0738df91de0c7a244308dff41d4d22cf4e4529901300cdff534802961e4ec3"
)
_FX_RATE_INPUT_ID = (
    "input:project_case.currency_conversion.fx:lkr-to-usd:2026-08-29.rate"
)


@dataclass(frozen=True)
class _ContextFixture:
    project_case: Any
    request: EvaluationRequest
    success: D3BExecutionSuccess
    authority: AcceptedAssemblyAuthority
    payloads: tuple[GovernedArtifactPayload, ...]


def _json_default(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def _digest(value: str) -> dict[str, str]:
    return {"algorithm": "sha256", "value": value}


def _adapt_request_and_authority(
    bundle: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[EvaluationRequest, AuthoredScenarioPathAuthority]:
    request_payload = json.loads(bundle.request.model_dump_json())
    scope_payload = request_payload["scope"]
    scope_payload["project_boundary"] = "Fictional single-site assessment boundary"
    request_payload["scope"]["intended_audiences"] = [
        {
            "audience_id": "audience:internal-engineering",
            "statement": "Internal engineering reviewers",
        }
    ]
    request_payload["scope"]["intended_uses"] = [
        {
            "use_id": "use:d3c-plumbing-verification",
            "statement": "D3C plumbing verification",
        }
    ]
    request = EvaluationRequest.model_validate_json(json.dumps(request_payload))
    binding = replace(
        bundle.authority.bindings[0],
        evaluation_request_sha256=resolved_config_sha256(
            request.model_dump(mode="json")
        ),
    )
    scenario_authority = replace(bundle.authority, bindings=(binding,))
    monkeypatch.setattr(
        execution,
        "_AUTHORED_SCENARIO_AUTHORITIES",
        MappingProxyType({_AUTHORITY_ID: scenario_authority}),
    )
    return request, scenario_authority


def _d3b_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    gateway: Any | None = None,
) -> tuple[Any, EvaluationRequest, D3BExecutionSuccess]:
    bundle = _bundle(tmp_path, monkeypatch)
    request, _ = _adapt_request_and_authority(bundle, monkeypatch)
    _install_gateway(
        monkeypatch,
        gateway
        or (
            lambda **kwargs: _gateway_result(kwargs["raw_config"], kwargs["overrides"])
        ),
    )
    result = execution.execute_evaluation_request(
        project_case=bundle.project_case,
        request=request,
        scenario_authority_id=_AUTHORITY_ID,
    )
    assert type(result) is D3BExecutionSuccess
    return bundle.project_case, request, result


def _aligned_authority_payload(
    project_case: Any,
    request: EvaluationRequest,
    success: D3BExecutionSuccess,
    payload_bytes: dict[GovernedByteArtifactRole, bytes],
) -> dict[str, Any]:
    payload = _accepted_payload()
    manifest = success.run_manifest
    engine_created = datetime.fromisoformat(
        str(manifest["generated_at"]).replace("Z", "+00:00")
    )
    report_created = engine_created - timedelta(hours=1)
    allocated = report_created - timedelta(hours=1)
    artifact_created = engine_created + timedelta(minutes=15)
    captured = engine_created + timedelta(minutes=30)
    authority_created = engine_created + timedelta(hours=1)

    payload["authority_created_at"] = authority_created
    payload["report_identity"].update(
        {
            "project_id": project_case.identity.project_id,
            "case_id": project_case.identity.case_id,
            "created_at": report_created,
        }
    )
    scope = request.scope
    payload["evaluation_request_identity"] = {
        "request_id": request.request_id,
        "project_id": request.project_case.project_id,
        "case_id": request.project_case.case_id,
        "project_case_revision": request.project_case.revision,
        "d3b_scenario_authority_id": success.authority_id,
        "config_id": request.base_scenario.config_id,
        "scope_id": scope.scope_id,
        "project_boundary": scope.project_boundary,
        "jurisdiction_codes": tuple(
            dict.fromkeys(item.jurisdiction_code for item in scope.jurisdiction_scope)
        ),
        "technology_ids": tuple(
            dict.fromkeys(item.technology_id for item in scope.technology_scope)
        ),
        "project_stage": scope.project_stage,
        "intended_audiences": tuple(
            item.model_dump(mode="json") for item in scope.intended_audiences
        ),
        "intended_uses": tuple(
            item.model_dump(mode="json") for item in scope.intended_uses
        ),
        "evidence_cutoff": scope.evidence_cutoff,
        "valuation_date": scope.valuation_date,
    }
    project_digest = resolved_config_sha256(project_case.model_dump(mode="json"))
    request_digest = resolved_config_sha256(request.model_dump(mode="json"))
    success_digest = d3b_execution_success_content_digest(success).value
    payload["upstream_digests"] = {
        "project_case": _digest(project_digest),
        "evaluation_request": _digest(request_digest),
        "d3b_execution_success": _digest(success_digest),
        "d3b_embedded_project_case": _digest(project_digest),
        "d3b_embedded_evaluation_request": _digest(request_digest),
    }
    payload["allocation_authority"]["allocated_at"] = allocated
    payload["runtime_receipt"].update(
        {
            "engine_version": manifest["engine_version"],
            "code_commit": manifest["git_sha"],
            "engine_run_created_at": engine_created,
            "captured_at": captured,
        }
    )

    boundary = scope.project_boundary
    technology_ids = tuple(
        dict.fromkeys(item.technology_id for item in scope.technology_scope)
    )
    jurisdiction_codes = tuple(
        dict.fromkeys(item.jurisdiction_code for item in scope.jurisdiction_scope)
    )
    runtime_source = payload["source_records"][0]
    runtime_source.update(
        {
            "project_boundary": boundary,
            "jurisdictions": jurisdiction_codes,
            "technology_ids": technology_ids,
            "observation_date": scope.evidence_cutoff,
            "retrieval_date": scope.evidence_cutoff,
        }
    )
    project_source = {
        "source_id": "source:project-basis",
        "title": "Controlled ProjectCase basis fixture",
        "issuer_or_author": "DutchBay contract tests",
        "document_or_dataset_id": "project-case-basis-v1",
        "revision": "1",
        "observation_date": scope.valuation_date,
        "retrieval_date": scope.evidence_cutoff,
        "locator": {
            "evidence_path": "tests/fixtures/project-case-basis.json",
            "pinpoint": "whole controlled fixture",
        },
        "source_class": "authenticated_project",
        "authenticity_status": "verified",
        "authority": "Controlled ProjectCase fixture only.",
        "jurisdictions": jurisdiction_codes,
        "technology_ids": technology_ids,
        "project_boundary": boundary,
        "section_ids": (
            "project_description_and_structure",
            "technology_selection_design_basis",
            "capex_opex_contingency_procurement",
            "tax_fx_inflation_accounting",
        ),
        "period": "2026 controlled fixture",
        "licence_or_publication_rights": "Internal test use only.",
        "publication_permitted": False,
        "access_restrictions": "Internal verification only.",
        "confidentiality": "internal",
        "extraction_method": "Deterministic fixture construction.",
        "extracting_actor_id": "actor:d3c-orchestrator",
        "quality_checks": ("Exact ProjectCase source identity checked.",),
    }
    payload["source_records"] = (runtime_source, project_source)
    for pack in payload["pack_bindings"]:
        pack["project_stages"] = (scope.project_stage,)
        pack["effective_date"] = scope.evidence_cutoff
        pack["review_date"] = scope.evidence_cutoff
        if pack["kind"] == "technology":
            pack["source_ids"] = ("source:project-basis",)

    role_order = tuple(GovernedByteArtifactRole)
    artifact_by_role = {
        artifact["artifact_id"].removeprefix("artifact:"): artifact
        for artifact in payload["artifact_records"]
    }
    binding_by_role = {
        binding["role"]: binding for binding in payload["byte_artifact_bindings"]
    }
    for role in role_order:
        content = payload_bytes[role]
        digest = hashlib.sha256(content).hexdigest()
        artifact = artifact_by_role[role.value]
        binding = binding_by_role[role.value]
        artifact.update(
            {
                "created_at": artifact_created,
                "content_digest": _digest(digest),
            }
        )
        binding.update(
            {
                "byte_length": len(content),
                "created_at": artifact_created,
                "content_digest": _digest(digest),
            }
        )
    return payload


def _validate_authority(payload: dict[str, Any]) -> AcceptedAssemblyAuthority:
    return AcceptedAssemblyAuthority.model_validate_json(
        json.dumps(payload, default=_json_default)
    )


def _fixture_for_success(
    project_case: Any,
    request: EvaluationRequest,
    success: D3BExecutionSuccess,
    *,
    payload_bytes: dict[GovernedByteArtifactRole, bytes] | None = None,
) -> _ContextFixture:
    selected_bytes = payload_bytes or {
        GovernedByteArtifactRole.ANNUAL_ROWS: b'[{"year":1}]',
        GovernedByteArtifactRole.DEBT_RESULT: b'{"debt_total":100}',
        GovernedByteArtifactRole.FX_CURVE: b'[{"fx_rate":300}]',
    }
    authority = _validate_authority(
        _aligned_authority_payload(project_case, request, success, selected_bytes)
    )
    payloads = tuple(
        GovernedArtifactPayload(role=role, content=selected_bytes[role])
        for role in GovernedByteArtifactRole
    )
    return _ContextFixture(project_case, request, success, authority, payloads)


def _authority_with_source_observation(
    authority: AcceptedAssemblyAuthority,
    source_id: str,
    observation_date: date,
) -> AcceptedAssemblyAuthority:
    return authority.model_copy(
        update={
            "source_records": tuple(
                (
                    source.model_copy(update={"observation_date": observation_date})
                    if source.source_id == source_id
                    else source
                )
                for source in authority.source_records
            )
        }
    )


def _directed_fx_project_case() -> ProjectCase:
    payload = _case_payload()
    costs = payload["costs"]
    costs["reporting_currency"] = "LKR"
    basis = costs["price_bases"][0]
    basis["reporting_currency"] = "LKR"
    basis["price_level"] = "Controlled LKR valuation basis"
    conversion = costs["currency_conversions"][0]
    conversion.update(
        {
            "conversion_id": "fx:usd-to-lkr:2026-08-29",
            "from_currency": "USD",
            "to_currency": "LKR",
            "rate": {
                "state": "resolved",
                "value": "300",
                "unit": "LKR/USD",
                "bindings": [
                    {"kind": "source", "reference_id": "source:project-basis"}
                ],
            },
            "quote_precision": 2,
        }
    )
    capex_amount = costs["lines"][0]["amount"]
    capex_amount.update(
        {
            "reporting_amount": {
                "state": "resolved",
                "value": "3000000000",
                "unit": "LKR",
                "bindings": [
                    {"kind": "source", "reference_id": "source:project-basis"}
                ],
            },
            "reporting_currency": "LKR",
            "conversion_id": "fx:usd-to-lkr:2026-08-29",
        }
    )
    opex_amount = costs["lines"][1]["amount"]
    opex_amount.update(
        {
            "reporting_amount": copy.deepcopy(opex_amount["native_amount"]),
            "reporting_currency": "LKR",
            "reporting_minor_unit_places": opex_amount["native_minor_unit_places"],
            "conversion_id": None,
        }
    )
    return ProjectCase.model_validate_json(json.dumps(payload))


@pytest.fixture
def context_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> _ContextFixture:
    project_case, request, success = _d3b_success(tmp_path, monkeypatch)
    return _fixture_for_success(project_case, request, success)


def _bind(
    fixture: _ContextFixture,
    *,
    success: D3BExecutionSuccess | None = None,
    authority: AcceptedAssemblyAuthority | None = None,
    payloads: tuple[GovernedArtifactPayload, ...] | None = None,
    projection: Any = None,
) -> Any:
    selected_authority = authority or fixture.authority
    return _bind_d3c_context_from_catalogue_for_test(
        project_case=fixture.project_case,
        request=fixture.request,
        success=success or fixture.success,
        projection=projection,
        authority_id=selected_authority.authority_id,
        artifact_payloads=payloads or fixture.payloads,
        authority_catalogue=MappingProxyType(
            {selected_authority.authority_id: selected_authority}
        ),
    )


def _reingress(
    fixture: _ContextFixture,
    candidate_data: Any,
    *,
    authority: AcceptedAssemblyAuthority | None = None,
    payloads: tuple[GovernedArtifactPayload, ...] | None = None,
) -> Any:
    selected_authority = authority or fixture.authority
    return _reingress_d3c_context_candidate_from_catalogue_for_test(
        candidate_data=candidate_data,
        authority_id=selected_authority.authority_id,
        artifact_payloads=payloads or fixture.payloads,
        authority_catalogue=MappingProxyType(
            {selected_authority.authority_id: selected_authority}
        ),
    )


def _thaw(value: Any, memo: dict[int, Any] | None = None) -> Any:
    copies = memo if memo is not None else {}
    if isinstance(value, MappingProxyType):
        marker = id(value)
        if marker in copies:
            return copies[marker]
        result: dict[Any, Any] = {}
        copies[marker] = result
        result.update({key: _thaw(item, copies) for key, item in value.items()})
        return result
    if type(value) is tuple:
        marker = id(value)
        if marker in copies:
            return copies[marker]
        placeholder: list[Any] = []
        copies[marker] = placeholder
        placeholder.extend(_thaw(item, copies) for item in value)
        result_tuple = tuple(placeholder)
        copies[marker] = result_tuple
        return result_tuple
    return value


def _freeze(value: Any, memo: dict[int, Any] | None = None) -> Any:
    copies = memo if memo is not None else {}
    if type(value) is dict:
        marker = id(value)
        if marker in copies:
            return copies[marker]
        backing: dict[Any, Any] = {}
        proxy = MappingProxyType(backing)
        copies[marker] = proxy
        backing.update({key: _freeze(item, copies) for key, item in value.items()})
        return proxy
    if type(value) in {list, tuple}:
        marker = id(value)
        if marker in copies:
            return copies[marker]
        result = tuple(_freeze(item, copies) for item in value)
        copies[marker] = result
        return result
    return value


def _mutated_success(
    success: D3BExecutionSuccess,
    mutation: Any,
) -> D3BExecutionSuccess:
    root = _thaw(success.full_result)
    mutation(root)
    scenario = root["scenario_result"]
    scenario["annual_rows"] = root["annual_rows"]
    scenario["debt_result"] = root["debt_result"]
    scenario["kpis"] = root["kpis"]
    frozen = _freeze(root)
    return replace(success, full_result=frozen, run_manifest=frozen["run_manifest"])


def _independent_identity_node(value: Any) -> Any:
    """Reference-encode D3B success content without implementation helpers."""

    if value is None:
        return ["none"]
    if type(value) is bool:
        return ["bool", value]
    if type(value) is int:
        return ["integer", str(value)]
    if type(value) is float:
        return ["binary64", struct.pack(">d", value).hex()]
    if type(value) is str:
        return ["text", value]
    if type(value) is date:
        return ["date", value.isoformat()]
    if type(value) is MappingProxyType:
        entries = []
        for key, item in value.items():
            key_node = _independent_identity_node(key)
            key_bytes = json.dumps(
                key_node,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
            entries.append((key_bytes, key_node, _independent_identity_node(item)))
        entries.sort(key=lambda entry: entry[0])
        return ["mapping", [[key, item] for _, key, item in entries]]
    if type(value) is tuple:
        return ["tuple", [_independent_identity_node(item) for item in value]]
    if type(value) is D3BAuthoredNumericValue:
        return [
            "d3b_authored_numeric_value",
            _independent_identity_node(value.json_type),
            _independent_identity_node(value.authored_value),
            _independent_identity_node(value.binary64_hex),
        ]
    if type(value) is D3BNumericProjectionReceipt:
        return [
            "d3b_numeric_projection_receipt",
            _independent_identity_node(value.assertion_id),
            _independent_identity_node(value.project_decimal),
            _independent_identity_node(value.projected_binary64_hex),
            _independent_identity_node(value.authored_values),
        ]
    raise TypeError(type(value).__name__)


def _independent_success_identity_json(success: D3BExecutionSuccess) -> str:
    """Render the success identity without production encoder helpers."""

    fields = (
        ("request_id", success.request_id),
        ("project_id", success.project_id),
        ("case_id", success.case_id),
        ("project_case_revision", success.project_case_revision),
        ("project_case_sha256", success.project_case_sha256),
        ("evaluation_request_sha256", success.evaluation_request_sha256),
        ("authority_id", success.authority_id),
        ("config_id", success.config_id),
        ("source_file_sha256", success.source_file_sha256),
        ("resolved_config_sha256", success.resolved_config_sha256),
        ("evaluated_config_sha256", success.evaluated_config_sha256),
        ("evidence_cutoff", success.evidence_cutoff),
        ("valuation_date", success.valuation_date),
        ("validation_modules", success.validation_modules),
        ("numeric_projection_receipts", success.numeric_projection_receipts),
        ("gateway_call_count", success.gateway_call_count),
        ("full_result", success.full_result),
        ("run_manifest", success.run_manifest),
        ("warnings", success.warnings),
        ("fx_degraded", success.fx_degraded),
        ("outcome", success.outcome),
    )
    preimage = [
        "dutchbay.d3b_execution_success_content_identity.v1",
        [[name, _independent_identity_node(value)] for name, value in fields],
    ]
    return json.dumps(
        preimage,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def _independent_success_digest_oracle(success: D3BExecutionSuccess) -> str:
    """Return the separately implemented like-for-like success digest oracle."""

    encoded = _independent_success_identity_json(success).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _complete_directed_fx_fixture(
    context_fixture: _ContextFixture,
) -> _ContextFixture:
    """Build one fully reciprocal synthetic USD-to-LKR D3C-1b fixture."""

    directed_case = _directed_fx_project_case().model_copy(
        update={"identity": context_fixture.project_case.identity}
    )
    conversion = directed_case.costs.currency_conversions[0]
    request_payload = context_fixture.request.model_dump(mode="json")
    request_payload["scope"].update(
        {
            "valuation_date": conversion.valuation_date.isoformat(),
            "evidence_cutoff": conversion.valuation_date.isoformat(),
            "price_basis_id": conversion.price_basis_id,
            "price_basis_description": "Controlled LKR valuation basis",
            "price_nominality": "real",
            "reporting_currency": "LKR",
        }
    )
    assertions = request_payload["binding_policy"]["assertions"]
    request_payload["binding_policy"]["assertions"] = [
        item for item in assertions if item["category"] not in {"capex", "opex"}
    ]
    price_assertion = next(
        item
        for item in request_payload["binding_policy"]["assertions"]
        if item["category"] == "price_basis"
    )
    price_assertion.update(
        {
            "price_basis_id": conversion.price_basis_id,
            "valuation_date": conversion.valuation_date.isoformat(),
            "reporting_currency": "LKR",
            "nominality": "real",
        }
    )
    for disposition in request_payload["binding_policy"]["material_dispositions"]:
        if disposition["category"] in {"capex", "opex"}:
            disposition.update(
                {
                    "disposition": "explicitly_out_of_v1",
                    "action": "exclude_from_v1_no_fallback",
                }
            )
    directed_request = EvaluationRequest.model_validate_json(
        json.dumps(request_payload)
    )
    directed_success = _mutated_success(
        context_fixture.success,
        lambda root: (
            root["annual_rows"][0].update({"fx_rate": 300.0}),
            root["debt_result"].update(
                {
                    "timeline_periods": 1,
                    "fx_min": 299.0,
                    "fx_max": 301.0,
                    "fx_avg": 300.0,
                }
            ),
        ),
    )
    directed_success = replace(
        directed_success,
        project_case_sha256=resolved_config_sha256(
            directed_case.model_dump(mode="json")
        ),
        evaluation_request_sha256=resolved_config_sha256(
            directed_request.model_dump(mode="json")
        ),
        evidence_cutoff=directed_request.scope.evidence_cutoff,
        valuation_date=directed_request.scope.valuation_date,
    )
    return _fixture_for_success(
        directed_case,
        directed_request,
        directed_success,
    )


def test_constructive_binding_is_candidate_only_and_round_trips(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)

    assert type(candidate) is D3CContextBindingCandidate
    assert candidate.outcome == "candidate"
    assert candidate.authority_status == "candidate_non_authoritative"
    assert candidate.completeness_status == "unresolved"
    assert candidate.evidence_status == "unresolved"
    assert candidate.review_status == "not_performed"
    assert candidate.professional_act_status == "not_performed"
    assert candidate.achieved_grade == "ungraded"
    assert candidate.release_status == "hold"
    assert candidate.reliance_status == "not_permitted"
    assert candidate.publication_status == "not_authorized"
    assert (
        tuple(section.section_id for section in candidate.sections) == D3C_SECTION_IDS
    )
    assert all(
        section.completeness_status == "unresolved" for section in candidate.sections
    )
    assert all(section.release_status == "hold" for section in candidate.sections)
    assert {receipt.role for receipt in candidate.verified_artifact_payloads} == set(
        GovernedByteArtifactRole
    )
    assert candidate.d3b_execution_success_content_digest.value == (
        _KNOWN_D3B_SUCCESS_DIGEST
    )
    assert not any(
        output.output_id.startswith("output:debt_result.fx_")
        for output in candidate.output_references
    )
    round_trip = _reingress(context_fixture, candidate.model_dump_json())
    assert round_trip == candidate
    assert round_trip.canonical_json_bytes() == candidate.canonical_json_bytes()


def test_candidate_ingress_requires_code_selected_authority_and_fresh_bytes(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)
    values = {
        field_name: getattr(candidate, field_name)
        for field_name in D3CContextBindingCandidate.model_fields
    }

    with pytest.raises(ValidationError, match="code-owned authority selection"):
        D3CContextBindingCandidate(**values)
    with pytest.raises(ValidationError, match="code-owned authority selection"):
        D3CContextBindingCandidate.model_validate(values)
    with pytest.raises(ValidationError, match="code-owned authority selection"):
        D3CContextBindingCandidate.model_validate_json(candidate.model_dump_json())

    blocked_python = reingress_d3c_context_candidate(
        candidate_data=values,
        authority_id=candidate.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    blocked_json = reingress_d3c_context_candidate_json(
        json_data=candidate.model_dump_json(),
        authority_id=candidate.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    assert type(blocked_python) is BlockedD3CContextBinding
    assert type(blocked_json) is BlockedD3CContextBinding
    assert blocked_python.code.value == blocked_json.code.value == "authority_not_found"

    forged = candidate.model_dump(mode="json")
    forged["authority_id"] = "authority:caller-forged"
    forged["accepted_authority"]["authority_id"] = "authority:caller-forged"
    with pytest.raises(
        ValidationError, match="embedded authority differs from the code-selected"
    ):
        _reingress(context_fixture, json.dumps(forged))

    with pytest.raises(D3CContextBindingError) as caught:
        _reingress(context_fixture, object())
    assert caught.value.code == "invalid_candidate_ingress_type"

    blocked_test_catalogue = _reingress_d3c_context_candidate_from_catalogue_for_test(
        candidate_data=candidate.model_dump_json(),
        authority_id=candidate.authority_id,
        artifact_payloads=context_fixture.payloads,
        authority_catalogue=MappingProxyType({}),
    )
    assert type(blocked_test_catalogue) is BlockedD3CContextBinding
    assert blocked_test_catalogue.code.value == "authority_not_found"


def test_authenticated_json_reingress_rejects_coherent_untrusted_copy_graphs(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)

    report_forgery = candidate.model_dump(mode="json")
    forged_report_id = "report:caller-forged"
    report_forgery["report_identity"]["report_id"] = forged_report_id
    embedded_report_identity = report_forgery["accepted_authority"]["report_identity"]
    embedded_report_identity["report_id"] = forged_report_id
    for records in (
        report_forgery["artifact_records"],
        report_forgery["accepted_authority"]["artifact_records"],
    ):
        for record in records:
            record["report_id"] = forged_report_id
    for output in report_forgery["output_references"]:
        output["report_id"] = forged_report_id
    with pytest.raises(
        ValidationError, match="embedded authority differs from the code-selected"
    ):
        _reingress(context_fixture, json.dumps(report_forgery))

    pack_forgery = candidate.model_dump(mode="json")
    pack_forgery["pack_bindings"][0]["version"] = "9.9.9"
    pack_forgery["accepted_authority"]["pack_bindings"][0]["version"] = "9.9.9"
    with pytest.raises(
        ValidationError, match="embedded authority differs from the code-selected"
    ):
        _reingress(context_fixture, json.dumps(pack_forgery))

    artifact_forgery = candidate.model_dump(mode="json")
    target = artifact_forgery["byte_artifact_bindings"][0]
    target_role = target["role"]
    target_artifact_id = target["artifact_id"]
    forged_digest = "a" * 64
    forged_length = 987_654
    for bindings in (
        artifact_forgery["byte_artifact_bindings"],
        artifact_forgery["accepted_authority"]["byte_artifact_bindings"],
    ):
        binding = next(item for item in bindings if item["role"] == target_role)
        binding["byte_length"] = forged_length
        binding["content_digest"]["value"] = forged_digest
    for records in (
        artifact_forgery["artifact_records"],
        artifact_forgery["accepted_authority"]["artifact_records"],
    ):
        record = next(
            item for item in records if item["artifact_id"] == target_artifact_id
        )
        record["content_digest"]["value"] = forged_digest
    verified = next(
        item
        for item in artifact_forgery["verified_artifact_payloads"]
        if item["role"] == target_role
    )
    verified["byte_length"] = forged_length
    verified["content_digest"]["value"] = forged_digest
    artifact_output = next(
        item
        for item in artifact_forgery["output_references"]
        if item["output_id"] == f"output:artifact.{target_role}"
    )
    artifact_output["digest"]["value"] = forged_digest
    with pytest.raises(
        ValidationError, match="embedded authority differs from the code-selected"
    ):
        _reingress(context_fixture, json.dumps(artifact_forgery))


def test_authenticated_reingress_rehashes_actual_artifact_bytes(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)
    tampered_payloads = list(context_fixture.payloads)
    tampered_payloads[0] = GovernedArtifactPayload(
        role=tampered_payloads[0].role,
        content=tampered_payloads[0].content + b"!",
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _reingress(
            context_fixture,
            candidate.model_dump_json(),
            payloads=tuple(tampered_payloads),
        )
    assert caught.value.code == "artifact_byte_length_mismatch"

    target = context_fixture.authority.byte_artifact_bindings[0]
    forged_digest = target.content_digest.model_copy(update={"value": "a" * 64})
    forged_binding = target.model_copy(
        update={
            "byte_length": 987_654,
            "content_digest": forged_digest,
        }
    )
    forged_bindings = (
        forged_binding,
        *context_fixture.authority.byte_artifact_bindings[1:],
    )
    forged_records = tuple(
        (
            record.model_copy(update={"content_digest": forged_digest})
            if record.artifact_id == target.artifact_id
            else record
        )
        for record in context_fixture.authority.artifact_records
    )
    forged_authority = context_fixture.authority.model_copy(
        update={
            "byte_artifact_bindings": forged_bindings,
            "artifact_records": forged_records,
        }
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _reingress(
            context_fixture,
            candidate.model_dump_json(),
            authority=forged_authority,
        )
    assert caught.value.code == "artifact_byte_length_mismatch"


def test_success_identity_matches_an_independent_like_for_like_oracle(
    context_fixture: _ContextFixture,
) -> None:
    original = context_fixture.success
    reference_digest = _independent_success_digest_oracle(original)
    assert reference_digest == _KNOWN_D3B_SUCCESS_DIGEST
    assert d3b_execution_success_content_digest(original).value == reference_digest

    altered = _mutated_success(
        original,
        lambda root: root["scenario_result"]["metadata"].update(
            {"independent_oracle_counterexample": "different"}
        ),
    )
    altered_reference = _independent_success_digest_oracle(altered)
    assert altered_reference != reference_digest
    assert d3b_execution_success_content_digest(altered).value == altered_reference


@pytest.mark.parametrize(
    ("field_name", "foreign_value"),
    (
        ("authority_id", "authority:coherent-foreign"),
        ("config_id", "config:coherent-foreign"),
        ("source_file_sha256", "a" * 64),
        ("resolved_config_sha256", "b" * 64),
        ("evidence_cutoff", date(2026, 8, 28)),
        ("valuation_date", date(2026, 8, 28)),
        ("validation_modules", ("cashflow", "debt", "wind")),
    ),
)
@pytest.mark.parametrize("ingress_mode", ("python", "json"))
def test_authenticated_reingress_rejects_each_coherent_success_origin_substitution(
    context_fixture: _ContextFixture,
    field_name: str,
    foreign_value: Any,
    ingress_mode: str,
) -> None:
    candidate = _bind(context_fixture)
    original_value = getattr(context_fixture.success, field_name)
    if foreign_value == original_value:
        foreign_value = ("cashflow", "debt")
    assert foreign_value != original_value
    mutated_success = replace(
        context_fixture.success,
        **{field_name: foreign_value},
    )
    identity_json = _independent_success_identity_json(mutated_success)
    digest_value = hashlib.sha256(identity_json.encode("utf-8")).hexdigest()
    assert digest_value == _independent_success_digest_oracle(mutated_success)
    assert digest_value == d3b_execution_success_content_digest(mutated_success).value
    digest = candidate.d3b_execution_success_content_digest.model_copy(
        update={"value": digest_value}
    )
    upstream = context_fixture.authority.upstream_digests.model_copy(
        update={"d3b_execution_success": digest}
    )
    coherent_authority = context_fixture.authority.model_copy(
        update={"upstream_digests": upstream}
    )
    projection = project_d3b_result(mutated_success)

    if ingress_mode == "python":
        candidate_data: Any = {
            field: getattr(candidate, field)
            for field in D3CContextBindingCandidate.model_fields
        }
        candidate_data.update(
            {
                "accepted_authority": coherent_authority,
                "d3b_execution_success_content_digest": digest,
                "d3b_execution_success_content_identity_json": identity_json,
                "projection": projection,
            }
        )
    else:
        candidate_data = candidate.model_dump(mode="json")
        candidate_data.update(
            {
                "accepted_authority": coherent_authority.model_dump(mode="json"),
                "d3b_execution_success_content_digest": digest.model_dump(mode="json"),
                "d3b_execution_success_content_identity_json": identity_json,
                "projection": projection.model_dump(mode="json"),
            }
        )
        candidate_data = json.dumps(candidate_data)

    expected_error = (
        "request receipt differs"
        if field_name == "authority_id"
        else "success_origin_mismatch"
    )
    with pytest.raises(ValidationError, match=expected_error):
        _reingress(
            context_fixture,
            candidate_data,
            authority=coherent_authority,
        )


@pytest.mark.parametrize(
    "mode",
    ("validation", "serialization"),
)
def test_candidate_schema_is_valid_draft_2020_12(
    context_fixture: _ContextFixture,
    mode: Literal["validation", "serialization"],
) -> None:
    candidate = _bind(context_fixture)
    schema = D3CContextBindingCandidate.model_json_schema(mode=mode)
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.Draft202012Validator(schema).validate(candidate.model_dump(mode="json"))


def test_public_selection_is_closed_and_has_no_receipt_injection(
    context_fixture: _ContextFixture,
) -> None:
    assert tuple(inspect.signature(bind_d3c_context).parameters) == (
        "project_case",
        "request",
        "success",
        "projection",
        "authority_id",
        "artifact_payloads",
    )
    result = bind_d3c_context(
        project_case=context_fixture.project_case,
        request=context_fixture.request,
        success=context_fixture.success,
        projection=None,
        authority_id=context_fixture.authority.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    assert type(result) is BlockedD3CContextBinding
    assert result.code.value == "authority_not_found"
    assert result.candidate_emitted is False
    assert (
        BlockedD3CContextBinding.model_validate_json(result.model_dump_json()) == result
    )
    for mode in ("validation", "serialization"):
        schema = BlockedD3CContextBinding.model_json_schema(mode=mode)
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.Draft202012Validator(schema).validate(result.model_dump(mode="json"))

    blocked = _bind_d3c_context_from_catalogue_for_test(
        project_case=context_fixture.project_case,
        request=context_fixture.request,
        success=context_fixture.success,
        projection=None,
        authority_id="authority:not-present",
        artifact_payloads=context_fixture.payloads,
        authority_catalogue=MappingProxyType({}),
    )
    assert type(blocked) is BlockedD3CContextBinding
    with pytest.raises(D3CContextBindingError) as caught:
        _bind_d3c_context_from_catalogue_for_test(
            project_case=context_fixture.project_case,
            request=context_fixture.request,
            success=context_fixture.success,
            projection=None,
            authority_id="authority:not-present",
            artifact_payloads=context_fixture.payloads,
            authority_catalogue=cast(Any, {}),
        )
    assert caught.value.code == "test_catalogue_not_immutable"


def test_blocked_authority_ids_are_repr_safe_and_json_serializable(
    context_fixture: _ContextFixture,
) -> None:
    class HostileAuthorityId:
        def __repr__(self) -> str:
            raise RuntimeError("caller repr executed")

    for authority_id in (HostileAuthorityId(), "authority:\ud800"):
        result = bind_d3c_context(
            project_case=context_fixture.project_case,
            request=context_fixture.request,
            success=context_fixture.success,
            projection=None,
            authority_id=cast(Any, authority_id),
            artifact_payloads=context_fixture.payloads,
        )
        assert type(result) is BlockedD3CContextBinding
        assert result.authority_id == "invalid:assembly-authority-id"
        assert result.code.value == "invalid_authority_id"
        assert (
            BlockedD3CContextBinding.model_validate_json(result.model_dump_json())
            == result
        )


def test_binding_input_types_and_fresh_projection_failure_are_bounded(
    context_fixture: _ContextFixture,
) -> None:
    common = {
        "project_case": context_fixture.project_case,
        "request": context_fixture.request,
        "success": context_fixture.success,
        "projection": None,
        "authority": context_fixture.authority,
        "artifact_payloads": context_fixture.payloads,
    }
    for field_name, error_code in (
        ("project_case", "invalid_project_case_type"),
        ("request", "invalid_evaluation_request_type"),
        ("success", "invalid_success_type"),
        ("authority", "invalid_selected_authority_type"),
    ):
        inputs = dict(common)
        inputs[field_name] = object()
        with pytest.raises(D3CContextBindingError) as caught:
            context_binding._bind_selected_authority(**inputs)
        assert caught.value.code == error_code

    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._bind_selected_authority(
            **{**common, "projection": cast(Any, "not-a-projection")}
        )
    assert caught.value.code == "invalid_projection_type"

    damaged = copy.copy(context_fixture.success)
    invalid_root: MappingProxyType[str, Any] = MappingProxyType(
        {"run_manifest": MappingProxyType({})}
    )
    object.__setattr__(damaged, "full_result", invalid_root)
    object.__setattr__(damaged, "run_manifest", invalid_root["run_manifest"])
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._bind_selected_authority(**{**common, "success": damaged})
    assert caught.value.code == "fresh_projection_failed"


def test_public_future_code_selected_acceptance_path_has_no_injection_parameter(
    context_fixture: _ContextFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selected_ids: list[str] = []

    def code_owned_resolver(authority_id: str) -> AcceptedAssemblyAuthority:
        selected_ids.append(authority_id)
        return context_fixture.authority

    monkeypatch.setattr(
        context_binding,
        "resolve_assembly_authority",
        code_owned_resolver,
    )
    result = bind_d3c_context(
        project_case=context_fixture.project_case,
        request=context_fixture.request,
        success=context_fixture.success,
        projection=None,
        authority_id=context_fixture.authority.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    assert type(result) is D3CContextBindingCandidate
    python_reingress = reingress_d3c_context_candidate(
        candidate_data=result.model_dump(mode="python"),
        authority_id=context_fixture.authority.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    json_reingress = reingress_d3c_context_candidate_json(
        json_data=result.model_dump_json(),
        authority_id=context_fixture.authority.authority_id,
        artifact_payloads=context_fixture.payloads,
    )
    assert python_reingress == json_reingress == result
    assert selected_ids == [context_fixture.authority.authority_id] * 3


def test_reciprocal_request_case_and_authority_digests_are_independent_guards(
    context_fixture: _ContextFixture,
) -> None:
    foreign_success = replace(
        context_fixture.success,
        request_id="request:foreign",
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, success=foreign_success)
    assert caught.value.code == "success_request_identity_mismatch"

    payload = _aligned_authority_payload(
        context_fixture.project_case,
        context_fixture.request,
        context_fixture.success,
        {item.role: item.content for item in context_fixture.payloads},
    )
    payload["upstream_digests"]["project_case"] = _digest("0" * 64)
    payload["upstream_digests"]["d3b_embedded_project_case"] = _digest("0" * 64)
    digest_drift = _validate_authority(payload)
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, authority=digest_drift)
    assert caught.value.code == "authority_upstream_digest_mismatch"

    payload = _aligned_authority_payload(
        context_fixture.project_case,
        context_fixture.request,
        context_fixture.success,
        {item.role: item.content for item in context_fixture.payloads},
    )
    payload["report_identity"]["project_id"] = "project:foreign"
    payload["report_identity"]["case_id"] = "case:foreign"
    payload["evaluation_request_identity"]["project_id"] = "project:foreign"
    payload["evaluation_request_identity"]["case_id"] = "case:foreign"
    foreign_authority = _validate_authority(payload)
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, authority=foreign_authority)
    assert caught.value.code == "authority_request_identity_mismatch"


def test_actual_artifact_bytes_are_required_before_candidate_emission(
    context_fixture: _ContextFixture,
) -> None:
    tampered = list(context_fixture.payloads)
    original = tampered[0]
    tampered[0] = GovernedArtifactPayload(
        role=original.role,
        content=original.content[:-1] + b"X",
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, payloads=tuple(tampered))
    assert caught.value.code == "artifact_digest_mismatch"
    assert caught.value.pointer.endswith("/annual_rows")

    shortened = list(context_fixture.payloads)
    shortened[0] = GovernedArtifactPayload(
        role=shortened[0].role,
        content=shortened[0].content[:-1],
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, payloads=tuple(shortened))
    assert caught.value.code == "artifact_byte_length_mismatch"

    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, payloads=cast(Any, list(context_fixture.payloads)))
    assert caught.value.code == "invalid_artifact_payload_set"
    duplicated = (
        context_fixture.payloads[0],
        context_fixture.payloads[0],
        context_fixture.payloads[2],
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, payloads=duplicated)
    assert caught.value.code == "artifact_role_set_mismatch"


def test_assumption_origin_edges_are_preserved_without_minting_d2_assumptions() -> None:
    binding = AssumptionReference(reference_id="assumption:controlled")
    source_ids, origins = context_binding._origin_edges(
        "input:controlled",
        (binding,),
        case_source_ids=set(),
        case_assumption_ids={"assumption:controlled"},
        authority_source_ids=set(),
    )
    assert source_ids == ()
    assert origins[0].kind == "assumption"
    assert origins[0].reference_id == "assumption:controlled"

    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._origin_edges(
            "input:controlled",
            (binding,),
            case_source_ids=set(),
            case_assumption_ids=set(),
            authority_source_ids=set(),
        )
    assert caught.value.code == "input_assumption_not_found"


@pytest.mark.parametrize(
    ("missing_field", "candidate_input_id"),
    (
        (
            "native",
            "input:project_case.cost.cost:capex:plant.native_amount",
        ),
        (
            "reporting",
            "input:project_case.cost.cost:capex:plant.reporting_amount",
        ),
        ("conversion", _FX_RATE_INPUT_ID),
    ),
)
def test_candidate_input_table_retains_explicit_missing_values(
    context_fixture: _ContextFixture,
    missing_field: str,
    candidate_input_id: str,
) -> None:
    payload = _case_payload()
    if missing_field in {"native", "reporting"}:
        line = payload["costs"]["lines"][0]
        line["quantity"] = {
            "state": "resolved",
            "value": "1",
            "unit": "item",
            "bindings": [{"kind": "source", "reference_id": "source:project-basis"}],
        }
        line["unit_rate_native"] = {
            "state": "resolved",
            "value": "2.00",
            "unit": "USD/item",
            "bindings": [{"kind": "source", "reference_id": "source:project-basis"}],
        }
        line["amount"]["native_amount"] = {
            "state": "resolved",
            "value": "2.00",
            "unit": "USD",
            "bindings": [{"kind": "source", "reference_id": "source:project-basis"}],
        }
        line["amount"]["reporting_amount"] = copy.deepcopy(
            line["amount"]["native_amount"]
        )
        selected = f"missing:capex-{missing_field}"
        line["amount"][f"{missing_field}_amount"] = {
            "state": "missing",
            "unit": "USD",
            "missing_input_id": selected,
        }
        field_path = f"/costs/lines/0/amount/{missing_field}_amount"
        expected_unit = "USD"
    else:
        selected = "missing:fx-rate"
        payload["costs"]["currency_conversions"][0]["rate"] = {
            "state": "missing",
            "unit": "USD/LKR",
            "missing_input_id": selected,
        }
        field_path = "/costs/currency_conversions/0/rate"
        expected_unit = "USD/LKR"
    payload["costs"]["reconciliation_status"] = "incomplete_missing_input"
    payload["missing_inputs"] = [
        {
            "missing_input_id": selected,
            "field_path": field_path,
            "expected_unit": expected_unit,
            "reason": "Controlled missing-value branch fixture.",
            "consequence": "The candidate value is unavailable.",
            "remedy": "Supply one governed source-bound value.",
        }
    ]
    project_case = ProjectCase.model_validate_json(json.dumps(payload))
    records, origins, contexts = context_binding._candidate_inputs(
        project_case,
        context_fixture.authority,
    )
    record = next(item for item in records if item.input_id == candidate_input_id)
    input_context = next(
        item for item in contexts if item.input_id == candidate_input_id
    )
    assert record.resolution_status.value == "missing"
    assert record.resolved_value is None
    assert record.reason == "Controlled missing-value branch fixture."
    assert record.remedy == "Supply one governed source-bound value."
    assert input_context.state == "missing"
    assert input_context.expected_unit == expected_unit
    assert input_context.missing_input_id == selected
    assert input_context.missing_field_path == field_path
    assert input_context.missing_reason == record.reason
    assert input_context.missing_consequence == "The candidate value is unavailable."
    assert input_context.missing_remedy == record.remedy
    assert all(origin.input_id != candidate_input_id for origin in origins)
    has_non_generation = any(
        asset.kind != "generation" for asset in project_case.assets
    )
    assert has_non_generation, "fixture must exercise non-generation asset branches"


def test_supplied_projection_must_be_graph_identical(
    context_fixture: _ContextFixture,
) -> None:
    projection = project_d3b_result(context_fixture.success).model_copy(
        update={"request_id": "request:foreign"}
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, projection=projection)
    assert caught.value.code == "projection_graph_mismatch"


def test_equal_projection_does_not_hide_different_opaque_metadata(
    context_fixture: _ContextFixture,
) -> None:
    altered = _mutated_success(
        context_fixture.success,
        lambda root: root["scenario_result"]["metadata"].update(
            {"opaque_counterexample": "different"}
        ),
    )
    assert project_d3b_result(altered) == project_d3b_result(context_fixture.success)
    assert d3b_execution_success_content_digest(altered) != (
        d3b_execution_success_content_digest(context_fixture.success)
    )
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(
            context_fixture,
            success=altered,
            projection=project_d3b_result(context_fixture.success),
        )
    assert caught.value.code == "authority_upstream_digest_mismatch"


def test_equal_projection_does_not_hide_different_annual_fx_rate(
    context_fixture: _ContextFixture,
) -> None:
    first = _mutated_success(
        context_fixture.success,
        lambda root: root["annual_rows"][0].update({"fx_rate": 300.0}),
    )
    second = _mutated_success(
        context_fixture.success,
        lambda root: root["annual_rows"][0].update({"fx_rate": 301.0}),
    )
    assert project_d3b_result(first) == project_d3b_result(second)
    assert d3b_execution_success_content_digest(first) != (
        d3b_execution_success_content_digest(second)
    )
    authority_payload = _aligned_authority_payload(
        context_fixture.project_case,
        context_fixture.request,
        first,
        {payload.role: payload.content for payload in context_fixture.payloads},
    )
    first_authority = _validate_authority(authority_payload)
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, success=second, authority=first_authority)
    assert caught.value.code == "authority_upstream_digest_mismatch"


def test_present_fx_statistics_refuse_reversed_project_case_conversion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def gateway(**kwargs: Any) -> dict[str, Any]:
        result = _gateway_result(kwargs["raw_config"], kwargs["overrides"])
        result["annual_rows"][0]["fx_rate"] = 300.0
        result["debt_result"].update(
            {
                "timeline_periods": 1,
                "fx_min": 299.0,
                "fx_max": 301.0,
                "fx_avg": 300.0,
            }
        )
        return result

    project_case, request, success = _d3b_success(
        tmp_path, monkeypatch, gateway=gateway
    )
    payload_bytes = {
        GovernedByteArtifactRole.ANNUAL_ROWS: b"annual",
        GovernedByteArtifactRole.DEBT_RESULT: b"debt",
        GovernedByteArtifactRole.FX_CURVE: b"fx",
    }
    authority = _validate_authority(
        _aligned_authority_payload(project_case, request, success, payload_bytes)
    )
    fixture = _ContextFixture(
        project_case,
        request,
        success,
        authority,
        tuple(
            GovernedArtifactPayload(role=role, content=payload_bytes[role])
            for role in GovernedByteArtifactRole
        ),
    )
    assert project_case.costs.currency_conversions[0].from_currency == "LKR"
    assert project_case.costs.currency_conversions[0].to_currency == "USD"
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(fixture)
    assert caught.value.code == "fx_directional_conversion_missing"


def test_directed_fx_context_has_positive_and_hostile_predicate_oracles(
    context_fixture: _ContextFixture,
) -> None:
    directed_case = _directed_fx_project_case()
    conversion = directed_case.costs.currency_conversions[0]
    scope = context_fixture.request.scope.model_copy(
        update={
            "valuation_date": conversion.valuation_date,
            "price_basis_id": conversion.price_basis_id,
        }
    )
    directed_request = context_fixture.request.model_copy(update={"scope": scope})
    directed_authority = _authority_with_source_observation(
        context_fixture.authority,
        "source:project-basis",
        conversion.valuation_date,
    )

    success = _mutated_success(
        context_fixture.success,
        lambda root: (
            root["annual_rows"][0].update({"fx_rate": 300.0}),
            root["debt_result"].update(
                {
                    "timeline_periods": 1,
                    "fx_min": 299.0,
                    "fx_max": 301.0,
                    "fx_avg": 300.0,
                }
            ),
        ),
    )
    projection = project_d3b_result(success)
    outputs, derivations = context_binding._contextual_fx_outputs(
        directed_case,
        directed_request,
        success,
        projection,
        directed_authority,
        context_fixture.authority.report_identity,
    )
    assert tuple(output.output_id for output in outputs) == (
        "output:debt_result.fx_min",
        "output:debt_result.fx_max",
        "output:debt_result.fx_avg",
    )
    assert tuple(
        output.value.unit for output in outputs if output.value is not None
    ) == (
        "LKR/USD",
        "LKR/USD",
        "LKR/USD",
    )
    assert len(derivations) == 1
    assert derivations[0].annual_row_count == 1
    assert derivations[0].expected_timeline_periods == 1
    assert derivations[0].source_observation_date == conversion.valuation_date
    assert all(
        output.derivation_ids == (derivations[0].derivation_id,) for output in outputs
    )

    incomplete = _mutated_success(
        context_fixture.success,
        lambda root: root["debt_result"].update({"fx_min": 299.0}),
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._contextual_fx_outputs(
            directed_case,
            directed_request,
            incomplete,
            project_d3b_result(incomplete),
            directed_authority,
            context_fixture.authority.report_identity,
        )
    assert caught.value.code == "fx_statistics_incomplete"

    missing_annual = _mutated_success(
        context_fixture.success,
        lambda root: root["debt_result"].update(
            {"fx_min": 299.0, "fx_max": 301.0, "fx_avg": 300.0}
        ),
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._contextual_fx_outputs(
            directed_case,
            directed_request,
            missing_annual,
            project_d3b_result(missing_annual),
            directed_authority,
            context_fixture.authority.report_identity,
        )
    assert caught.value.code == "annual_fx_predicate_unmet"

    damaged = copy.copy(context_fixture.success)
    object.__setattr__(
        damaged,
        "full_result",
        MappingProxyType({"debt_result": ()}),
    )
    assert context_binding._contextual_fx_outputs(
        directed_case,
        directed_request,
        damaged,
        project_d3b_result(context_fixture.success),
        context_fixture.authority,
        context_fixture.authority.report_identity,
    ) == ([], ())


def test_complete_directed_fx_candidate_round_trip_and_coherent_tamper_refusal(
    context_fixture: _ContextFixture,
) -> None:
    directed_fixture = _complete_directed_fx_fixture(context_fixture)
    candidate = _bind(directed_fixture)
    assert type(candidate) is D3CContextBindingCandidate
    assert len(candidate.fx_derivations) == 1
    derivation = candidate.fx_derivations[0]
    assert derivation.from_currency == "USD"
    assert derivation.to_currency == "LKR"
    assert derivation.quote_unit == "LKR/USD"
    assert derivation.source_id == "source:project-basis"
    assert derivation.valuation_date == derivation.source_observation_date
    assert derivation.annual_row_count == derivation.expected_timeline_periods == 1
    assert _reingress(directed_fixture, candidate.model_dump_json()) == candidate

    base = candidate.model_dump(mode="json")

    def rejected(mutation: Any) -> None:
        payload = copy.deepcopy(base)
        mutation(payload)
        with pytest.raises(ValidationError):
            _reingress(directed_fixture, json.dumps(payload))

    rejected(
        lambda payload: payload["fx_derivations"][0].update(
            {"source_id": "source:runtime"}
        )
    )

    def mutate_statistic_and_output_together(payload: dict[str, Any]) -> None:
        value = 298.0
        binary64_hex = struct.pack(">d", value).hex()
        decimal_text = str(Decimal.from_float(value))
        statistic = payload["fx_derivations"][0]["statistics"][0]
        statistic["binary64_be_hex"] = binary64_hex
        statistic["value"]["value"] = decimal_text
        output = next(
            item
            for item in payload["output_references"]
            if item["output_id"] == statistic["output_id"]
        )
        output["value"]["value"] = decimal_text

    rejected(mutate_statistic_and_output_together)

    def mutate_timeline_witness_coherently(payload: dict[str, Any]) -> None:
        derivation_payload = payload["fx_derivations"][0]
        derivation_payload["annual_row_count"] = 2
        derivation_payload["expected_timeline_periods"] = 2
        derivation_payload["annual_fx_rate_binary64_be_hex"].append(
            derivation_payload["annual_fx_rate_binary64_be_hex"][0]
        )

    rejected(mutate_timeline_witness_coherently)
    rejected(
        lambda payload: payload.update(
            {
                "d3b_execution_success_content_identity_json": (
                    payload["d3b_execution_success_content_identity_json"] + " "
                )
            }
        )
    )


def test_candidate_context_and_fx_models_reject_each_contradiction(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(_complete_directed_fx_fixture(context_fixture))
    assert type(candidate) is D3CContextBindingCandidate

    unit_context = next(
        item
        for item in candidate.input_contexts
        if item.family == "generation_unit_count"
    )
    cost_context = next(
        item for item in candidate.input_contexts if item.family == "cost_native_amount"
    )
    conversion_context = next(
        item
        for item in candidate.input_contexts
        if item.family == "currency_conversion_rate"
    )

    def invalid_model(instance: Any, **updates: Any) -> None:
        payload = instance.model_dump(mode="python")
        payload.update(updates)
        with pytest.raises(ValidationError):
            type(instance).model_validate(payload)

    invalid_model(unit_context, missing_input_id="missing:foreign")
    invalid_model(unit_context, state="missing")
    invalid_model(unit_context, precision_source="quote_precision")
    invalid_model(cost_context, line_id=None)
    invalid_model(conversion_context, valuation_date=None)

    derivation = candidate.fx_derivations[0]
    statistic = derivation.statistics[0]
    invalid_model(statistic, output_id="output:debt_result.fx_foreign")
    invalid_model(
        statistic,
        value=statistic.value.model_copy(update={"unit": "USD/LKR"}),
    )
    invalid_model(
        statistic,
        value=statistic.value.model_copy(update={"value": "1"}),
    )
    invalid_model(derivation, derivation_id="candidate-derivation:foreign")
    invalid_model(derivation, conversion_input_id="input:foreign")
    invalid_model(
        derivation,
        request_valuation_date=derivation.request_valuation_date - timedelta(days=1),
    )


def test_candidate_python_reingress_rejects_each_root_graph_substitution(
    context_fixture: _ContextFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directed_fixture = _complete_directed_fx_fixture(context_fixture)
    candidate = _bind(directed_fixture)
    assert type(candidate) is D3CContextBindingCandidate
    values = {
        field_name: getattr(candidate, field_name)
        for field_name in D3CContextBindingCandidate.model_fields
    }

    def rejected(**updates: Any) -> None:
        with pytest.raises(ValidationError):
            _reingress(directed_fixture, {**values, **updates})

    rejected(
        accepted_authority=candidate.accepted_authority.model_copy(
            update={"authority_id": "authority:foreign"}
        )
    )
    foreign_distribution = candidate.accepted_authority.distribution.model_copy(
        update={"non_reliance": False}
    )
    rejected(
        accepted_authority=candidate.accepted_authority.model_copy(
            update={"distribution": foreign_distribution}
        )
    )
    rejected(
        project_case=candidate.project_case.model_copy(
            update={
                "identity": candidate.project_case.identity.model_copy(
                    update={"project_id": "project:foreign"}
                )
            }
        )
    )
    rejected(
        projection=candidate.projection.model_copy(
            update={"project_id": "project:foreign"}
        )
    )
    rejected(
        projection=candidate.projection.model_copy(
            update={"request_id": "request:foreign"}
        )
    )

    foreign_request_identity = candidate.evaluation_request_identity.model_copy(
        update={"scope_id": "scope:foreign"}
    )
    rejected(
        accepted_authority=candidate.accepted_authority.model_copy(
            update={"evaluation_request_identity": foreign_request_identity}
        ),
        evaluation_request_identity=foreign_request_identity,
    )

    original_digest = context_binding.d3b_execution_success_content_digest
    monkeypatch.setattr(
        context_binding,
        "d3b_execution_success_content_digest",
        lambda success: candidate.d3b_execution_success_content_digest.model_copy(
            update={"value": "0" * 64}
        ),
    )
    rejected()
    monkeypatch.setattr(
        context_binding,
        "d3b_execution_success_content_digest",
        original_digest,
    )

    altered_projection = candidate.projection.model_copy(
        update={"limitations": (*candidate.projection.limitations, "foreign")}
    )
    monkeypatch.setattr(
        context_binding,
        "project_d3b_result",
        lambda success: altered_projection,
    )
    rejected()

    alternate_success = _mutated_success(
        directed_fixture.success,
        lambda root: root["run_manifest"].update({"git_sha": "b" * 40}),
    )
    altered_projection = project_d3b_result(alternate_success)
    monkeypatch.setattr(
        context_binding,
        "project_d3b_result",
        lambda success: altered_projection,
    )
    rejected(projection=altered_projection)


def test_authenticated_reingress_defends_corrupt_selected_receipt_and_faults(
    context_fixture: _ContextFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _bind(context_fixture)
    values = {
        field_name: getattr(candidate, field_name)
        for field_name in D3CContextBindingCandidate.model_fields
    }

    bad_distribution = context_fixture.authority.distribution.model_copy(
        update={"non_reliance": False}
    )
    bad_distribution_authority = context_fixture.authority.model_copy(
        update={"distribution": bad_distribution}
    )
    with pytest.raises(ValidationError, match="hold controls contradict"):
        _reingress(
            context_fixture,
            {
                **values,
                "accepted_authority": bad_distribution_authority,
            },
            authority=bad_distribution_authority,
        )

    original_reconcile = context_binding._reconcile_identity_graph
    foreign_digest = candidate.project_case_content_digest.model_copy(
        update={"value": "0" * 64}
    )
    monkeypatch.setattr(
        context_binding,
        "_reconcile_identity_graph",
        lambda *args: (
            foreign_digest,
            candidate.evaluation_request_content_digest,
            candidate.d3b_execution_success_content_digest,
        ),
    )
    with pytest.raises(ValidationError, match="reconciled upstream digests differ"):
        _reingress(context_fixture, values)

    monkeypatch.setattr(
        context_binding, "_reconcile_identity_graph", original_reconcile
    )
    bad_runtime = context_fixture.authority.runtime_receipt.model_copy(
        update={"engine_version": "15.4.0-corrupt"}
    )
    bad_runtime_authority = context_fixture.authority.model_copy(
        update={"runtime_receipt": bad_runtime}
    )
    monkeypatch.setattr(
        context_binding,
        "_reconcile_identity_graph",
        lambda *args: (
            candidate.project_case_content_digest,
            candidate.evaluation_request_content_digest,
            candidate.d3b_execution_success_content_digest,
        ),
    )
    with pytest.raises(ValidationError, match="runtime receipt differs"):
        _reingress(
            context_fixture,
            {
                **values,
                "accepted_authority": bad_runtime_authority,
                "runtime_receipt": bad_runtime,
            },
            authority=bad_runtime_authority,
        )


def test_success_identity_decoder_rejects_every_malformed_node_family(
    context_fixture: _ContextFixture,
) -> None:
    with pytest.raises(ValueError, match="content identity is malformed"):
        context_binding._d3b_success_from_content_identity_json(cast(Any, 42))

    malformed_nodes = (
        None,
        [1],
        ["none", None],
        ["bool", 1],
        ["integer", "+1"],
        ["integer", str(1 << 4096)],
        ["binary64", "foreign"],
        ["binary64", "7ff0000000000000"],
        ["text", 1],
        ["date", 1],
        ["date", "not-a-date"],
        ["date", "20260829"],
        ["mapping", None],
        ["mapping", [["invalid-entry"]]],
        [
            "mapping",
            [
                [["text", "z"], ["none"]],
                [["text", "a"], ["none"]],
            ],
        ],
        ["mapping", [[["bool", True], ["none"]]]],
        ["tuple", None],
        ["d3b_authored_numeric_value"],
        [
            "d3b_authored_numeric_value",
            ["integer", "1"],
            ["text", "1"],
            ["text", "0x1.0000000000000p+0"],
        ],
        ["d3b_numeric_projection_receipt"],
        [
            "d3b_numeric_projection_receipt",
            ["integer", "1"],
            ["text", "1"],
            ["text", "0x1.0000000000000p+0"],
            ["tuple", []],
        ],
        ["foreign"],
    )
    for node in malformed_nodes:
        with pytest.raises(ValueError, match="content identity is malformed"):
            context_binding._decode_identity_node(node)
    with pytest.raises(ValueError, match="content identity is malformed"):
        context_binding._decode_identity_node(["none"], depth=10_000)

    candidate = _bind(context_fixture)
    assert type(candidate) is D3CContextBindingCandidate
    parsed = json.loads(candidate.d3b_execution_success_content_identity_json)

    def rejected(mutation: Any) -> None:
        payload = copy.deepcopy(parsed)
        mutation(payload)
        rendered = json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        with pytest.raises(ValueError, match="content identity is malformed"):
            context_binding._d3b_success_from_content_identity_json(rendered)

    rejected(lambda payload: payload.__setitem__(0, "identity:foreign"))
    rejected(lambda payload: payload[1][0].__setitem__(0, "field:foreign"))

    def replace_manifest(payload: list[Any]) -> None:
        manifest_pair = next(item for item in payload[1] if item[0] == "run_manifest")
        manifest_pair[1] = ["mapping", []]

    rejected(replace_manifest)

    def invalidate_request_id(payload: list[Any]) -> None:
        request_pair = next(item for item in payload[1] if item[0] == "request_id")
        request_pair[1] = ["text", ""]

    rejected(invalidate_request_id)


def test_fx_derivation_reingress_wraps_missing_governed_context(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(_complete_directed_fx_fixture(context_fixture))
    assert type(candidate) is D3CContextBindingCandidate
    with pytest.raises(ValueError, match="lacks exact governed context"):
        context_binding._validate_fx_derivation_graph(
            candidate.fx_derivations,
            context_fixture.project_case,
            context_fixture.request,
            context_fixture.authority,
            candidate.input_records,
        )


@pytest.mark.parametrize(
    ("timeline_periods", "annual_row_count", "expected_code"),
    (
        (None, 1, "fx_timeline_count_unavailable"),
        (True, 1, "fx_timeline_count_unavailable"),
        (0, 1, "fx_timeline_count_unavailable"),
        (-1, 1, "fx_timeline_count_unavailable"),
        (2**31, 1, "fx_timeline_count_unavailable"),
        (2, 1, "fx_timeline_count_mismatch"),
        (1, 2, "fx_timeline_count_mismatch"),
    ),
)
def test_contextual_fx_requires_exact_positive_timeline_cardinality(
    context_fixture: _ContextFixture,
    timeline_periods: Any,
    annual_row_count: int,
    expected_code: str,
) -> None:
    directed_case = _directed_fx_project_case()
    conversion = directed_case.costs.currency_conversions[0]
    directed_request = context_fixture.request.model_copy(
        update={
            "scope": context_fixture.request.scope.model_copy(
                update={
                    "valuation_date": conversion.valuation_date,
                    "price_basis_id": conversion.price_basis_id,
                }
            )
        }
    )

    def mutation(root: dict[str, Any]) -> None:
        first_row = copy.deepcopy(root["annual_rows"][0])
        first_row["fx_rate"] = 300.0
        rows = [first_row]
        if annual_row_count == 2:
            second_row = copy.deepcopy(first_row)
            second_row["year"] = 2.0
            rows.append(second_row)
        root["annual_rows"] = tuple(rows)
        root["debt_result"].update({"fx_min": 299.0, "fx_max": 301.0, "fx_avg": 300.0})
        if timeline_periods is None:
            root["debt_result"].pop("timeline_periods", None)
        else:
            root["debt_result"]["timeline_periods"] = timeline_periods

    success = _mutated_success(context_fixture.success, mutation)
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._contextual_fx_outputs(
            directed_case,
            directed_request,
            success,
            project_d3b_result(success),
            context_fixture.authority,
            context_fixture.authority.report_identity,
        )
    assert caught.value.code == expected_code


def test_directed_fx_context_refuses_quote_basis_source_and_statistic_drift(
    context_fixture: _ContextFixture,
) -> None:
    directed_case = _directed_fx_project_case()
    conversion = directed_case.costs.currency_conversions[0]
    scope = context_fixture.request.scope.model_copy(
        update={
            "valuation_date": conversion.valuation_date,
            "price_basis_id": conversion.price_basis_id,
        }
    )
    directed_request = context_fixture.request.model_copy(update={"scope": scope})
    directed_authority = _authority_with_source_observation(
        context_fixture.authority,
        "source:project-basis",
        conversion.valuation_date,
    )

    def replace_conversion(updated: Any) -> ProjectCase:
        return directed_case.model_copy(
            update={
                "costs": directed_case.costs.model_copy(
                    update={"currency_conversions": (updated,)}
                )
            }
        )

    wrong_unit = conversion.model_copy(
        update={"rate": conversion.rate.model_copy(update={"unit": "USD/LKR"})}
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._fx_conversion_context(
            replace_conversion(wrong_unit),
            directed_request,
            directed_authority,
        )
    assert caught.value.code == "fx_quote_direction_mismatch"

    wrong_basis_request = directed_request.model_copy(
        update={
            "scope": scope.model_copy(update={"price_basis_id": "price-basis:foreign"})
        }
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._fx_conversion_context(
            directed_case,
            wrong_basis_request,
            directed_authority,
        )
    assert caught.value.code == "fx_basis_mismatch"

    assumption_rate = conversion.rate.model_copy(
        update={"bindings": (AssumptionReference(reference_id="assumption:fx"),)}
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._fx_conversion_context(
            replace_conversion(conversion.model_copy(update={"rate": assumption_rate})),
            directed_request,
            directed_authority,
        )
    assert caught.value.code == "fx_source_binding_missing"

    resolved_rate = cast(Any, conversion.rate)
    missing_source = conversion.rate.model_copy(
        update={
            "bindings": (
                resolved_rate.bindings[0].model_copy(
                    update={"reference_id": "source:foreign"}
                ),
            )
        }
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._fx_conversion_context(
            replace_conversion(conversion.model_copy(update={"rate": missing_source})),
            directed_request,
            directed_authority,
        )
    assert caught.value.code == "fx_source_not_authorized"

    source_records = tuple(
        (
            source.model_copy(
                update={
                    "observation_date": conversion.valuation_date - timedelta(days=1)
                }
            )
            if source.source_id == "source:project-basis"
            else source
        )
        for source in directed_authority.source_records
    )
    date_drift_authority = directed_authority.model_copy(
        update={"source_records": source_records}
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._fx_conversion_context(
            directed_case,
            directed_request,
            date_drift_authority,
        )
    assert caught.value.code == "fx_source_observation_date_mismatch"

    wrong_stat = _mutated_success(
        context_fixture.success,
        lambda root: (
            root["annual_rows"][0].update({"fx_rate": 300.0}),
            root["debt_result"].update(
                {
                    "timeline_periods": 1,
                    "fx_min": 299,
                    "fx_max": 301.0,
                    "fx_avg": 300.0,
                }
            ),
        ),
    )
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._contextual_fx_outputs(
            directed_case,
            directed_request,
            wrong_stat,
            project_d3b_result(wrong_stat),
            directed_authority,
            context_fixture.authority.report_identity,
        )
    assert caught.value.code == "fx_statistic_not_binary64"


def test_degraded_warnings_unknown_keys_none_and_limitations_survive_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def gateway(**kwargs: Any) -> dict[str, Any]:
        result = _gateway_result(
            kwargs["raw_config"], kwargs["overrides"], degraded=True
        )
        result["kpis"]["unreviewed_metric"] = 42.0
        return result

    project_case, request, success = _d3b_success(
        tmp_path, monkeypatch, gateway=gateway
    )
    fixture = _fixture_for_success(project_case, request, success)
    candidate = _bind(fixture)

    assert type(candidate) is D3CContextBindingCandidate
    assert candidate.projection.source_outcome == "degraded_success"
    assert candidate.projection.fx_degraded is True
    assert candidate.projection.returned_warnings
    assert candidate.projection.fx_integration.warning == "bounded warning"
    assert candidate.projection.limitations
    assert any(
        item.key_identity == "unreviewed_metric"
        for item in candidate.projection.unrecognized_keys
    )
    assert any(
        item.state is ResultObservationState.NOT_COMPUTED
        or item.state is ResultObservationState.UPSTREAM_NONE
        for item in candidate.projection.route_observations
    )
    assert candidate.release_status == "hold"


def test_runtime_and_origin_mismatches_fail_before_candidate(
    context_fixture: _ContextFixture,
) -> None:
    payload = _aligned_authority_payload(
        context_fixture.project_case,
        context_fixture.request,
        context_fixture.success,
        {item.role: item.content for item in context_fixture.payloads},
    )
    payload["runtime_receipt"]["engine_version"] = "15.4.1"
    authority = _validate_authority(payload)
    with pytest.raises(D3CContextBindingError) as caught:
        _bind(context_fixture, authority=authority)
    assert caught.value.code == "runtime_manifest_mismatch"


def test_no_locator_io_gateway_or_finance_rerun(
    context_fixture: _ContextFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("forbidden execution or I/O")

    source = _MODULE.read_text()
    monkeypatch.setattr(evaluation_v14, "evaluate_with_overrides", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    monkeypatch.setattr(Path, "read_text", forbidden)
    candidate = _bind(context_fixture)
    assert type(candidate) is D3CContextBindingCandidate
    assert _reingress(context_fixture, candidate.model_dump_json()) == candidate

    tree = ast.parse(source)
    forbidden_roots = {"finance", "app", "api", "pathlib", "os", "subprocess"}
    imports = {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    imports.update(
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    )
    assert imports.isdisjoint(forbidden_roots)


def test_fresh_context_import_loads_no_evaluator_finance_or_path_io() -> None:
    script = r"""
import importlib
import sys
from pathlib import Path
from pydantic import BaseModel

class _Prime(BaseModel):
    value: int

_Prime(value=1)
_Prime.model_json_schema()

def denied(*args, **kwargs):
    raise AssertionError('D3C-1b import attempted Path I/O')

Path.read_text = denied
Path.read_bytes = denied
Path.write_text = denied
Path.write_bytes = denied
importlib.import_module('analytics.feasibility_report_contract.context_binding')
assert 'analytics.evaluation_v14' not in sys.modules
assert not any(name == 'finance' or name.startswith('finance.') for name in sys.modules)
print('fresh-import-pure')
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_MODULE.parents[2],
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout.strip() == "fresh-import-pure"


def test_lazy_analytics_facades_preserve_historical_public_imports() -> None:
    script = r"""
from analytics import FXCurveOutput, ScenarioResult, calculate_irr
from analytics.core import solve_tariff_breakeven
import analytics.evaluation_v14 as evaluation_v14

assert FXCurveOutput.__name__ == 'FXCurveOutput'
assert ScenarioResult.__name__ == 'ScenarioResult'
assert callable(calculate_irr)
assert callable(solve_tariff_breakeven)
assert callable(evaluation_v14.evaluate_with_overrides)
print('lazy-facades-compatible')
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_MODULE.parents[2],
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=True,
        capture_output=True,
        text=True,
    )
    assert completed.stdout.strip() == "lazy-facades-compatible"


def test_duplicate_json_keys_and_non_finite_tokens_are_rejected(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)
    rendered = candidate.model_dump_json()
    duplicate = rendered.replace(
        '"outcome":"candidate",',
        '"outcome":"candidate","outcome":"candidate",',
        1,
    )
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json(duplicate)
    assert caught.value.code == "duplicate_json_key"

    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json('{"value":NaN}')
    assert caught.value.code == "non_finite_json_number"
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json('{"value":1e999}')
    assert caught.value.code == "non_finite_json_number"

    long_key = "x" * 2_000
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json(
            json.dumps({long_key: 1})[:-1] + f',"{long_key}":2}}'
        )
    assert caught.value.code == "duplicate_json_key"

    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json('{"value":' + "9" * 2_000 + "}")
    assert caught.value.code == "json_integer_out_of_bounds"
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json('{"value":' + "9" * 5_000 + "}")
    assert caught.value.code == "invalid_json"


def test_json_ingress_type_encoding_unicode_depth_and_volume_guards(
    context_fixture: _ContextFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _bind(context_fixture)
    rendered = candidate.model_dump_json().encode("utf-8")
    assert _reingress(context_fixture, rendered) == candidate
    assert _reingress(context_fixture, bytearray(rendered)) == candidate

    for invalid in (b"\xff", bytearray(b"\xff")):
        with pytest.raises(D3CContextBindingError) as caught:
            D3CContextBindingCandidate.model_validate_json(invalid)
        assert caught.value.code == "invalid_json_encoding"
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json(cast(Any, 42))
    assert caught.value.code == "invalid_json_type"
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json("{")
    assert caught.value.code == "invalid_json"
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json('{"x":"\\ud800"}')
    assert caught.value.code == "invalid_unicode_scalar"
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._scan_json_ingress("\ud800")
    assert caught.value.code == "invalid_unicode_scalar"

    monkeypatch.setattr(context_binding, "_MAX_IDENTITY_DEPTH", 0)
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json('{"x":{"y":1}}')
    assert caught.value.code == "json_ingress_depth_exceeded"
    monkeypatch.setattr(context_binding, "_MAX_IDENTITY_DEPTH", 132)
    monkeypatch.setattr(context_binding, "_MAX_IDENTITY_SCALARS", 0)
    with pytest.raises(D3CContextBindingError) as caught:
        D3CContextBindingCandidate.model_validate_json('{"x":1}')
    assert caught.value.code == "json_ingress_out_of_bounds"
    monkeypatch.setattr(context_binding, "_MAX_JSON_INGRESS_BYTES", 8)
    for oversized in (
        '{"value":1}',
        b"\xff" * 9,
        bytearray(b"\xff" * 9),
    ):
        with pytest.raises(D3CContextBindingError) as caught:
            D3CContextBindingCandidate.model_validate_json(oversized)
        assert caught.value.code == "json_ingress_bytes_exceeded"
    with pytest.raises(D3CContextBindingError) as caught:
        context_binding._scan_json_ingress("é" * 5)
    assert caught.value.code == "json_ingress_bytes_exceeded"
    monkeypatch.setattr(context_binding, "_MAX_JSON_INGRESS_BYTES", 64 * 1024 * 1024)
    monkeypatch.setattr(context_binding, "_MAX_IDENTITY_SCALARS", 100_000)
    assert context_binding._scan_json_ingress("1.5") == 1.5


@pytest.mark.parametrize(
    ("args", "message"),
    (
        (("INVALID", "/", "detail"), "error code"),
        (("valid", "", "detail"), "error pointer"),
        (("valid", "/", ""), "error detail"),
    ),
)
def test_error_receipt_constructor_is_bounded(
    args: tuple[str, str, str],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        D3CContextBindingError(*args)


def test_payload_and_section_candidate_ingress_are_exact(
    context_fixture: _ContextFixture,
) -> None:
    with pytest.raises(D3CContextBindingError) as caught:
        GovernedArtifactPayload(
            role=cast(Any, "annual_rows"),
            content=b"payload",
        )
    assert caught.value.code == "invalid_artifact_role"
    with pytest.raises(D3CContextBindingError) as caught:
        GovernedArtifactPayload(
            role=GovernedByteArtifactRole.ANNUAL_ROWS,
            content=cast(Any, bytearray(b"payload")),
        )
    assert caught.value.code == "invalid_artifact_payload"

    section = _bind(context_fixture).sections[0]
    payload = section.model_dump(mode="python")
    payload["candidate_input_ids"] = ("input:duplicate", "input:duplicate")
    with pytest.raises(ValidationError, match="duplicate identities"):
        type(section).model_validate(payload)


def test_content_identity_is_order_and_alias_independent_but_type_exact(
    context_fixture: _ContextFixture,
) -> None:
    original = context_fixture.success
    thawed = _thaw(original.full_result)
    reordered = {key: thawed[key] for key in reversed(tuple(thawed))}
    reordered["scenario_result"]["annual_rows"] = reordered["annual_rows"]
    reordered["scenario_result"]["debt_result"] = reordered["debt_result"]
    reordered["scenario_result"]["kpis"] = reordered["kpis"]
    frozen = _freeze(reordered)
    equivalent = replace(
        original,
        full_result=frozen,
        run_manifest=frozen["run_manifest"],
    )
    assert d3b_execution_success_content_digest(equivalent) == (
        d3b_execution_success_content_digest(original)
    )

    negative_zero = _mutated_success(
        original,
        lambda root: root["metrics"].update({"signed_zero": -0.0}),
    )
    positive_zero = _mutated_success(
        original,
        lambda root: root["metrics"].update({"signed_zero": 0.0}),
    )
    assert d3b_execution_success_content_digest(negative_zero) != (
        d3b_execution_success_content_digest(positive_zero)
    )


def test_content_identity_has_cycle_and_payload_bounds(
    context_fixture: _ContextFixture,
) -> None:
    cyclic_backing: dict[str, Any] = {}
    cyclic = MappingProxyType(cyclic_backing)
    cyclic_backing["self"] = cyclic
    damaged = copy.copy(context_fixture.success)
    object.__setattr__(damaged, "full_result", cyclic)
    object.__setattr__(damaged, "run_manifest", cyclic)
    with pytest.raises(D3CContextBindingError) as caught:
        d3b_execution_success_content_digest(damaged)
    assert caught.value.code == "success_identity_cycle"

    with pytest.raises(D3CContextBindingError) as caught:
        GovernedArtifactPayload(
            role=GovernedByteArtifactRole.ANNUAL_ROWS,
            content=b"",
        )
    assert caught.value.code == "artifact_payload_out_of_bounds"


@pytest.mark.parametrize(
    ("limit_name", "error_code"),
    (
        ("_MAX_IDENTITY_DEPTH", "success_identity_depth_exceeded"),
        ("_MAX_IDENTITY_CONTAINERS", "success_identity_out_of_bounds"),
        ("_MAX_IDENTITY_SCALARS", "success_identity_out_of_bounds"),
        ("_MAX_IDENTITY_TEXT_CODEPOINTS", "success_identity_out_of_bounds"),
        ("_MAX_IDENTITY_CANONICAL_BYTES", "success_identity_bytes_exceeded"),
    ),
)
def test_content_identity_resource_limits_have_negative_controls(
    context_fixture: _ContextFixture,
    monkeypatch: pytest.MonkeyPatch,
    limit_name: str,
    error_code: str,
) -> None:
    monkeypatch.setattr(context_binding, limit_name, 1)
    with pytest.raises(D3CContextBindingError) as caught:
        d3b_execution_success_content_digest(context_fixture.success)
    assert caught.value.code == error_code


def test_content_identity_refuses_oversized_integer_even_after_object_tamper(
    context_fixture: _ContextFixture,
) -> None:
    damaged = copy.copy(context_fixture.success)
    hostile = MappingProxyType({"hostile_integer": 1 << 4096})
    object.__setattr__(damaged, "full_result", hostile)
    with pytest.raises(D3CContextBindingError) as caught:
        d3b_execution_success_content_digest(damaged)
    assert caught.value.code == "success_identity_integer_out_of_bounds"


def test_content_identity_refuses_surrogates_key_types_and_value_types(
    context_fixture: _ContextFixture,
) -> None:
    surrogate = replace(context_fixture.success, request_id="request:\ud800")
    with pytest.raises(D3CContextBindingError) as caught:
        d3b_execution_success_content_digest(surrogate)
    assert caught.value.code == "invalid_success_unicode"

    for hostile, error_code in (
        (MappingProxyType({True: "value"}), "success_identity_key_type"),
        (MappingProxyType({"bytes": b"value"}), "success_identity_type"),
        (MappingProxyType({"not_finite": float("inf")}), "success_identity_non_finite"),
    ):
        damaged = copy.copy(context_fixture.success)
        object.__setattr__(damaged, "full_result", hostile)
        with pytest.raises(D3CContextBindingError) as caught:
            d3b_execution_success_content_digest(damaged)
        assert caught.value.code == error_code

    with pytest.raises(D3CContextBindingError) as caught:
        d3b_execution_success_content_digest(cast(Any, object()))
    assert caught.value.code == "invalid_success_type"

    cycle_backing: dict[str, Any] = {}
    cycle_proxy = MappingProxyType(cycle_backing)
    cycle_tuple = (cycle_proxy,)
    cycle_backing["back_to_tuple"] = cycle_tuple
    damaged = copy.copy(context_fixture.success)
    object.__setattr__(
        damaged,
        "full_result",
        MappingProxyType({"tuple_cycle": cycle_tuple}),
    )
    with pytest.raises(D3CContextBindingError) as caught:
        d3b_execution_success_content_digest(damaged)
    assert caught.value.code == "success_identity_cycle"


def test_candidate_models_are_strict_frozen_and_unknown_fields_fail(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)
    with pytest.raises(ValidationError, match="frozen"):
        candidate.release_status = "authorized"
    payload = candidate.model_dump(mode="json")
    payload["package_release"] = {"status": "authorized"}
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        _reingress(context_fixture, payload)


def test_candidate_reingress_rechecks_every_reciprocal_edge(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)
    assert type(candidate) is D3CContextBindingCandidate

    def rebuild(**updates: Any) -> None:
        values = {
            field_name: getattr(candidate, field_name)
            for field_name in D3CContextBindingCandidate.model_fields
        }
        values.update(updates)
        _reingress(context_fixture, values)

    with pytest.raises(ValidationError, match="cannot alias"):
        rebuild(authority_id=candidate.report_identity.report_id)
    with pytest.raises(ValidationError, match="authority identity differs"):
        rebuild(authority_id="authority:foreign")
    with pytest.raises(ValidationError, match="authority graph differs"):
        rebuild(
            report_identity=candidate.report_identity.model_copy(
                update={"project_id": "project:foreign"}
            )
        )
    with pytest.raises(ValidationError, match="authority graph differs"):
        rebuild(
            evaluation_request_identity=(
                candidate.evaluation_request_identity.model_copy(
                    update={"request_id": "request:foreign"}
                )
            )
        )
    with pytest.raises(ValidationError, match="upstream content graph"):
        rebuild(
            project_case_content_digest=(
                candidate.project_case_content_digest.model_copy(
                    update={"value": "0" * 64}
                )
            )
        )
    with pytest.raises(ValidationError, match="authority graph differs"):
        rebuild(
            runtime_receipt=candidate.runtime_receipt.model_copy(
                update={"engine_version": "15.4.1"}
            )
        )
    with pytest.raises(ValidationError, match="authority graph differs"):
        rebuild(actor_records=(*candidate.actor_records, candidate.actor_records[0]))
    with pytest.raises(ValidationError, match="verified bytes"):
        rebuild(
            verified_artifact_payloads=(
                candidate.verified_artifact_payloads[0].model_copy(
                    update={"artifact_id": "artifact:foreign"}
                ),
                *candidate.verified_artifact_payloads[1:],
            )
        )
    with pytest.raises(ValidationError, match="verified bytes"):
        rebuild(
            verified_artifact_payloads=(
                candidate.verified_artifact_payloads[0].model_copy(
                    update={"role": GovernedByteArtifactRole.DEBT_RESULT}
                ),
                *candidate.verified_artifact_payloads[1:],
            )
        )
    with pytest.raises(ValidationError, match="input graph"):
        rebuild(
            input_records=(
                candidate.input_records[0].model_copy(
                    update={"source_ids": ("source:missing",)}
                ),
                *candidate.input_records[1:],
            )
        )
    with pytest.raises(ValidationError, match="input graph"):
        rebuild(
            input_origins=(
                candidate.input_origins[0].model_copy(
                    update={"input_id": "input:missing"}
                ),
                *candidate.input_origins[1:],
            )
        )
    with pytest.raises(ValidationError, match="input graph"):
        rebuild(input_origins=(*candidate.input_origins, candidate.input_origins[0]))
    with pytest.raises(ValidationError, match="output graph"):
        rebuild(
            output_references=(
                candidate.output_references[0].model_copy(
                    update={"report_id": "report:foreign"}
                ),
                *candidate.output_references[1:],
            )
        )
    with pytest.raises(ValidationError, match="sections differ"):
        rebuild(
            sections=(
                candidate.sections[1],
                candidate.sections[0],
                *candidate.sections[2:],
            )
        )
    with pytest.raises(ValidationError, match="sections differ"):
        rebuild(
            sections=(
                candidate.sections[0].model_copy(
                    update={"candidate_output_ids": ("output:missing",)}
                ),
                *candidate.sections[1:],
            )
        )

    substituted_origin = candidate.input_origins[0].model_copy(
        update={"reference_id": "source:runtime"}
    )
    with pytest.raises(ValidationError, match="input graph"):
        rebuild(input_origins=(substituted_origin, *candidate.input_origins[1:]))
    with pytest.raises(ValidationError, match="input graph"):
        rebuild(input_origins=())


def test_hostile_json_reingress_refuses_material_graph_mutations(
    context_fixture: _ContextFixture,
) -> None:
    candidate = _bind(context_fixture)
    assert type(candidate) is D3CContextBindingCandidate
    base = candidate.model_dump(mode="json")

    def rejected(mutation: Any) -> None:
        payload = copy.deepcopy(base)
        mutation(payload)
        with pytest.raises(ValidationError):
            _reingress(context_fixture, json.dumps(payload))

    rejected(
        lambda payload: payload["d3b_execution_success_content_digest"].update(
            {"value": "0" * 64}
        )
    )
    rejected(
        lambda payload: payload["distribution_control"].update(
            {
                "permitted_reliance": "External lender reliance permitted.",
                "publication_rights": "Public publication authorized.",
            }
        )
    )
    rejected(lambda payload: payload.update({"pack_bindings": []}))
    rejected(
        lambda payload: payload["artifact_records"][0].update(
            {"mime_type": "application/foreign"}
        )
    )
    rejected(
        lambda payload: payload["artifact_records"][0].update(
            {"report_id": "report:foreign"}
        )
    )
    rejected(
        lambda payload: payload["sections"][0].update(
            {
                "candidate_input_ids": [],
                "candidate_output_ids": [],
                "candidate_artifact_ids": [],
                "unresolved_dependency_ids": [],
            }
        )
    )

    valued_output_index = next(
        index
        for index, output in enumerate(base["output_references"])
        if output["value"] is not None
    )
    rejected(
        lambda payload: payload["output_references"][valued_output_index][
            "value"
        ].update({"value": "999"})
    )
    rejected(lambda payload: payload.update({"input_origins": []}))
    rejected(
        lambda payload: payload["input_origins"][0].update(
            {"reference_id": "source:runtime"}
        )
    )
