"""Fail-closed bankability readiness summary aggregator (#2635).

Aggregates machine-checkable states from existing Bucket 1 governance guards
(``analytics.p01_completion_guard``, ``analytics.p02_adjudication_guard``,
``analytics.camp_clean_room_guard``) together with the YAML-declared external-evidence
gate inventory (``config/qualification/external_bankability_gates.yaml``). Never lifts
``HOLD-1110``, ``v15.6.1``, or ``report_go=False``, and keeps ``board_release_ready``,
``release_authorized``, and ``external_certification_granted`` permanently ``False``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from analytics.camp_clean_room_guard import (
    REQUIRED_CLEAN_ROOM_KEYS,
    CampCleanRoomReceipt,
    CleanRoomReproCandidate,
    evaluate_camp_clean_room_guard,
)
from analytics.governance_profile import (
    DEFAULT_GOVERNANCE_PROFILE_ID,
    GovernanceProfileError,
    ScenarioGovernanceProfile,
    load_governance_profile,
    resolve_scenario_governance_profile,
)
from analytics.mrm_pma_register import (
    MrmPmaError,
    PmaOverrideRegister,
    verify_pma_override_register,
)
from analytics.p01_completion_guard import (
    REQUIRED_P01_EVIDENCE_KEYS,
    P01CompletionCandidate,
    P01CompletionReceipt,
    evaluate_p01_completion_guard,
)
from analytics.p02_adjudication_guard import P02AdjudicationReceipt
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_GATES_PATH = (
    _REPO_ROOT / "config" / "qualification" / "external_bankability_gates.yaml"
)
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_REQUIRED_MANDATORY_HOLD_GATES: tuple[str, ...] = (
    "HOLD-1110",
    "v15.6.1",
    "report_go=False",
)


class BankabilityReadinessError(ValueError):
    """Raised when guard receipts or readiness summaries violate fail-closed invariants."""


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader rejecting duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in external gates config: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


_MAX_YAML_BYTES: int = 1024 * 1024  # arch01: bounded YAML config read limit


def _validate_mandatory_hold_gates(
    value: Any,
    *,
    label: str,
    required_gates: tuple[str, ...] = _REQUIRED_MANDATORY_HOLD_GATES,
) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise BankabilityReadinessError(
            f"{label} must be a non-empty list of strict strings"
        )
    cleaned: list[str] = []
    for item in value:
        if type(item) is not str or not item.strip():
            raise BankabilityReadinessError(
                f"{label} entries must be non-empty strict strings; got {item!r}"
            )
        cleaned.append(item.strip())
    missing = [tok for tok in required_gates if tok not in cleaned]
    if missing:
        raise BankabilityReadinessError(
            f"{label} missing required hold gates: {', '.join(missing)}"
        )
    if tuple(value) != required_gates:
        raise BankabilityReadinessError(f"{label} differs from profile")
    return tuple(cleaned)


def _summary_digest(payload: Mapping[str, Any]) -> str:
    return _canonical_sha256(
        {k: v for k, v in payload.items() if k != "summary_sha256"}
    )


def load_external_gates_config(
    path: Path = _DEFAULT_GATES_PATH,
    *,
    required_hold_gates: tuple[str, ...] = _REQUIRED_MANDATORY_HOLD_GATES,
) -> dict[str, Any]:
    """Load the tracked external bankability gate inventory from a regular YAML file."""
    if not isinstance(path, Path):
        raise BankabilityReadinessError("external gates path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise BankabilityReadinessError(
                f"external gates config must be a regular non-symlink file: {path}"
            )
        if info.st_size > _MAX_YAML_BYTES:
            raise BankabilityReadinessError(
                f"external gates config exceeds byte limit: {path}"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = None
            raw_bytes = handle.read(_MAX_YAML_BYTES + 1)
    except OSError as exc:
        raise BankabilityReadinessError(
            f"cannot read regular non-symlink external gates config: {path}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw_bytes) > _MAX_YAML_BYTES:
        raise BankabilityReadinessError(
            f"external gates config exceeds byte limit: {path}"
        )
    try:
        data = yaml.load(
            raw_bytes.decode("utf-8"), Loader=_UniqueSafeLoader
        )  # nosec B506
    except (UnicodeDecodeError, yaml.YAMLError, ValueError) as exc:
        raise BankabilityReadinessError(f"invalid external gates YAML: {exc}") from exc
    if not isinstance(data, Mapping):
        raise BankabilityReadinessError("external gates YAML root must be a mapping")
    if data.get("schema_id") != "dutchbay.external_bankability_gates.v1":
        raise BankabilityReadinessError(
            f"unsupported external gates schema_id: {data.get('schema_id')!r}"
        )
    _validate_mandatory_hold_gates(
        data.get("mandatory_hold_gates"),
        label="mandatory_hold_gates",
        required_gates=required_hold_gates,
    )
    gates = data.get("gates")
    if not isinstance(gates, list) or not gates:
        raise BankabilityReadinessError(
            "external gates YAML must define a non-empty list"
        )
    return dict(data)


class GuardGateState(BaseModel):
    """Normalized read-only status snapshot for one internal guard or external gate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gate_id: str
    guard_module: str
    status: Literal["pending", "complete", "open_external_gate"]
    evidence_satisfied: StrictInt = Field(ge=0)
    evidence_required: StrictInt = Field(ge=0)
    open_question_count: StrictInt = Field(ge=0)
    guard_sha256: str | None = None
    blocking_release: bool

    @field_validator("guard_sha256")
    @classmethod
    def _check_opt_hex64(cls, value: str | None) -> str | None:
        if value is not None and not _HEX64_RE.fullmatch(value):
            raise ValueError("guard_sha256 must be a 64-character lowercase hex digest")
        return value

    @field_validator("blocking_release", mode="before")
    @classmethod
    def _check_bool(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError("blocking_release must be a strict bool")
        return value


class BankabilityReadinessSummary(BaseModel):
    """Fail-closed summary aggregating Bucket 1 guards and tracked external HOLD gates."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.bankability_readiness_summary.v1"] = (
        "dutchbay.bankability_readiness_summary.v1"
    )
    governance_profile_id: str = DEFAULT_GOVERNANCE_PROFILE_ID
    p01_state: GuardGateState
    p02_state: GuardGateState | None = None
    pma_state: GuardGateState | None = None
    camp_clean_room_state: GuardGateState
    external_gates: tuple[GuardGateState, ...]
    open_blocking_gate_count: int
    hold_union: tuple[str, ...] = HOLD_UNION
    mandatory_hold_gates: tuple[str, ...]
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    report_go: Literal[False] = False
    board_release_ready: Literal[False] = False
    release_authorized: Literal[False] = False
    external_certification_granted: Literal[False] = False
    summary_sha256: str

    @field_validator("summary_sha256")
    @classmethod
    def _check_hex64(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError(
                "summary_sha256 must be a 64-character lowercase hex digest"
            )
        return value


def _check_hold_tokens(tokens: tuple[str, ...], label: str) -> None:
    missing = [tok for tok in HOLD_UNION if tok not in tokens]
    if missing:
        raise BankabilityReadinessError(
            f"{label} missing active HOLD_UNION tokens: {', '.join(missing)}"
        )


def _count_open_blocking(
    p01_state: GuardGateState,
    p02_state: GuardGateState | None,
    camp_state: GuardGateState,
    external_gates: tuple[GuardGateState, ...],
    pma_state: GuardGateState | None = None,
) -> int:
    states = [p01_state, camp_state, *external_gates]
    if p02_state is not None:
        states.append(p02_state)
    if pma_state is not None:
        states.append(pma_state)
    return sum(1 for st in states if st.blocking_release and st.status != "complete")


def _check_external_gates(
    gates: tuple[GuardGateState, ...], profile: ScenarioGovernanceProfile
) -> None:
    required = set(profile.platform_gate_ids + profile.site_specific_gate_ids)
    if len(gates) != len(required) or {gate.gate_id for gate in gates} != required:
        raise BankabilityReadinessError("external gate inventory differs from profile")
    for gate in gates:
        if (
            not gate.blocking_release
            or gate.status != "open_external_gate"
            or gate.evidence_satisfied != 0
            or gate.evidence_required != 1
            or gate.open_question_count != 1
            or gate.guard_sha256 is not None
            or gate.guard_module != "config.qualification.external_bankability_gates"
        ):
            raise BankabilityReadinessError(
                "external gate must remain open and blocking"
            )


def build_bankability_readiness_summary(
    *,
    p01_receipt: P01CompletionReceipt | None = None,
    p02_receipt: P02AdjudicationReceipt | None = None,
    camp_receipt: CampCleanRoomReceipt | None = None,
    pma_register: PmaOverrideRegister | None = None,
    gates_path: Path | None = None,
    governance_profile: str | None = None,
    scenario: Mapping[str, Any] | None = None,
) -> BankabilityReadinessSummary:
    """Aggregate Bucket 1 guard receipts and tracked external gates into a sealed summary.

    When ``p01_receipt`` or ``camp_receipt`` is omitted, the corresponding default-off
    guard is evaluated live with empty evidence so every missing external attestation
    remains visibly open and blocking.
    """
    try:
        if scenario is None:
            profile = load_governance_profile(governance_profile)
        else:
            profile = resolve_scenario_governance_profile(scenario)
            if (
                governance_profile is not None
                and governance_profile != profile.profile_id
            ):
                raise GovernanceProfileError(
                    "conflicting scenario and profile selection"
                )
    except GovernanceProfileError as exc:
        raise BankabilityReadinessError(
            f"invalid governance_profile {governance_profile!r}: {exc}"
        ) from exc
    effective_gates_path = (
        gates_path
        if gates_path is not None
        else (_REPO_ROOT / profile.gates_manifest_path)
    )
    gates_cfg = load_external_gates_config(
        effective_gates_path,
        required_hold_gates=profile.mandatory_hold_gates,
    )
    mandatory_holds = _validate_mandatory_hold_gates(
        gates_cfg["mandatory_hold_gates"],
        label="mandatory_hold_gates",
        required_gates=profile.mandatory_hold_gates,
    )

    p01 = (
        evaluate_p01_completion_guard(P01CompletionCandidate())
        if p01_receipt is None
        else p01_receipt
    )
    if not isinstance(p01, P01CompletionReceipt):
        raise BankabilityReadinessError(
            "p01_receipt must be a P01CompletionReceipt instance"
        )
    if p01.bankable is not False:
        raise BankabilityReadinessError("p01_receipt must keep bankable=False")
    if p01.hold_retained is not True:
        raise BankabilityReadinessError("p01_receipt must keep hold_retained=True")
    _check_hold_tokens(p01.preserved_hold_union, "p01_receipt.preserved_hold_union")

    camp = (
        evaluate_camp_clean_room_guard(CleanRoomReproCandidate())
        if camp_receipt is None
        else camp_receipt
    )
    if not isinstance(camp, CampCleanRoomReceipt):
        raise BankabilityReadinessError(
            "camp_receipt must be a CampCleanRoomReceipt instance"
        )
    if camp.bankable is not False:
        raise BankabilityReadinessError("camp_receipt must keep bankable=False")
    _check_hold_tokens(camp.preserved_hold_union, "camp_receipt.preserved_hold_union")

    p01_state = GuardGateState(
        gate_id="P01-#1160",
        guard_module="analytics.p01_completion_guard",
        status=p01.p01_status,
        evidence_satisfied=p01.evidence_count_satisfied,
        evidence_required=len(REQUIRED_P01_EVIDENCE_KEYS),
        open_question_count=len(p01.owner_questions),
        guard_sha256=p01.guard_sha256,
        blocking_release=True,
    )
    camp_state = GuardGateState(
        gate_id="CAMP-#2402",
        guard_module="analytics.camp_clean_room_guard",
        status="complete" if camp.all_evidence_verified else "pending",
        evidence_satisfied=camp.evidence_count_satisfied,
        evidence_required=len(REQUIRED_CLEAN_ROOM_KEYS),
        open_question_count=len(camp.owner_questions),
        guard_sha256=camp.guard_sha256,
        blocking_release=True,
    )

    p02_state: GuardGateState | None = None
    if p02_receipt is not None:
        if not isinstance(p02_receipt, P02AdjudicationReceipt):
            raise BankabilityReadinessError(
                "p02_receipt must be a P02AdjudicationReceipt instance"
            )
        if (
            p02_receipt.bankable is not False
            or p02_receipt.release_authorized is not False
        ):
            raise BankabilityReadinessError(
                "p02_receipt must keep bankable=False and release_authorized=False"
            )
        _check_hold_tokens(p02_receipt.hold_union, "p02_receipt.hold_union")
        p02_state = GuardGateState(
            gate_id="P02-#1161",
            guard_module="analytics.p02_adjudication_guard",
            status="complete" if p02_receipt.adjudication_complete else "pending",
            evidence_satisfied=p02_receipt.closed_verified_count,
            evidence_required=p02_receipt.total_findings,
            open_question_count=len(p02_receipt.owner_questions),
            guard_sha256=p02_receipt.receipt_sha256,
            blocking_release=True,
        )

    external_gates: list[GuardGateState] = []
    seen_gate_ids: set[str] = set()
    for row in gates_cfg["gates"]:
        if not isinstance(row, Mapping):
            raise BankabilityReadinessError(
                "each external gate entry must be a mapping"
            )
        gid_raw = row.get("gate_id")
        if type(gid_raw) is not str or not gid_raw.strip():
            raise BankabilityReadinessError(
                f"external gate_id must be a non-empty strict string; got {gid_raw!r}"
            )
        gid = gid_raw.strip()
        if gid in seen_gate_ids:
            raise BankabilityReadinessError(f"duplicate gate_id: {gid!r}")
        seen_gate_ids.add(gid)
        blocking = row.get("blocking_release", True)
        if not isinstance(blocking, bool):
            raise BankabilityReadinessError(
                f"blocking_release must be bool for gate {gid!r}"
            )
        external_gates.append(
            GuardGateState(
                gate_id=gid,
                guard_module="config.qualification.external_bankability_gates",
                status="open_external_gate",
                evidence_satisfied=0,
                evidence_required=1,
                open_question_count=1,
                guard_sha256=None,
                blocking_release=blocking,
            )
        )

    _check_external_gates(tuple(external_gates), profile)
    pma_state: GuardGateState | None = None
    if pma_register is not None:
        try:
            verified_pma = verify_pma_override_register(pma_register)
        except MrmPmaError as exc:
            raise BankabilityReadinessError(
                f"pma_register failed verification: {exc}"
            ) from exc
        blocking_len = len(verified_pma.blocking_pma_ids)
        total_len = len(verified_pma.entries)
        pma_state = GuardGateState(
            gate_id="MRM-PMA",
            guard_module="analytics.mrm_pma_register",
            status="complete" if not verified_pma.has_blocking_pma else "pending",
            evidence_satisfied=total_len - blocking_len,
            evidence_required=total_len,
            open_question_count=blocking_len,
            guard_sha256=verified_pma.register_sha256,
            blocking_release=verified_pma.has_blocking_pma,
        )

    ext_tuple = tuple(external_gates)
    open_blocking = _count_open_blocking(
        p01_state, p02_state, camp_state, ext_tuple, pma_state
    )
    unsigned = {
        "schema_id": "dutchbay.bankability_readiness_summary.v1",
        "governance_profile_id": profile.profile_id,
        "p01_state": p01_state.model_dump(mode="json"),
        "p02_state": (
            p02_state.model_dump(mode="json") if p02_state is not None else None
        ),
        "pma_state": (
            pma_state.model_dump(mode="json") if pma_state is not None else None
        ),
        "camp_clean_room_state": camp_state.model_dump(mode="json"),
        "external_gates": [g.model_dump(mode="json") for g in ext_tuple],
        "open_blocking_gate_count": open_blocking,
        "hold_union": list(profile.hold_union),
        "mandatory_hold_gates": list(mandatory_holds),
        "non_reliance_notice": profile.non_reliance_notice,
        "report_go": False,
        "board_release_ready": False,
        "release_authorized": False,
        "external_certification_granted": False,
    }
    digest = _canonical_sha256(unsigned)
    return BankabilityReadinessSummary(
        governance_profile_id=profile.profile_id,
        p01_state=p01_state,
        p02_state=p02_state,
        pma_state=pma_state,
        camp_clean_room_state=camp_state,
        external_gates=ext_tuple,
        open_blocking_gate_count=open_blocking,
        hold_union=profile.hold_union,
        mandatory_hold_gates=mandatory_holds,
        non_reliance_notice=profile.non_reliance_notice,
        summary_sha256=digest,
    )


def verify_bankability_readiness_summary(
    summary_or_mapping: BankabilityReadinessSummary | Mapping[str, Any],
) -> BankabilityReadinessSummary:
    """Validate schema, false release flags, gate counts, HOLDs, and summary SHA-256."""
    raw = (
        summary_or_mapping.model_dump(mode="json")
        if isinstance(summary_or_mapping, BankabilityReadinessSummary)
        else summary_or_mapping
    )
    if not isinstance(raw, Mapping):
        raise BankabilityReadinessError(
            "summary must be a BankabilityReadinessSummary or mapping"
        )
    summary = BankabilityReadinessSummary.model_validate(dict(raw))
    if "governance_profile_id" not in raw:
        # Authenticate the exact original v1 shape before adding the default ID.
        normalized = summary.model_dump(mode="json")
        legacy = dict(normalized)
        del legacy["governance_profile_id"]
        if (
            set(raw) != set(legacy)
            or _canonical_sha256(raw) != _canonical_sha256(legacy)
            or not hmac.compare_digest(summary.summary_sha256, _summary_digest(legacy))
        ):
            raise BankabilityReadinessError("legacy summary_sha256 mismatch")
        summary = summary.model_copy(
            update={"summary_sha256": _summary_digest(normalized)}
        )
    try:
        expected_profile = load_governance_profile(summary.governance_profile_id)
    except GovernanceProfileError as exc:
        raise BankabilityReadinessError(
            f"summary references invalid governance_profile_id "
            f"{summary.governance_profile_id!r}: {exc}"
        ) from exc
    if summary.hold_union != expected_profile.hold_union:
        raise BankabilityReadinessError(
            "summary hold_union does not match governance profile "
            f"{expected_profile.profile_id!r}"
        )
    _validate_mandatory_hold_gates(
        summary.mandatory_hold_gates,
        label="summary.mandatory_hold_gates",
        required_gates=expected_profile.mandatory_hold_gates,
    )
    try:
        check_no_hold_withdrawal(
            summary.non_reliance_notice, "summary.non_reliance_notice"
        )
    except ValueError as exc:
        raise BankabilityReadinessError(str(exc)) from exc
    if summary.non_reliance_notice != expected_profile.non_reliance_notice:
        raise BankabilityReadinessError(
            "summary non_reliance_notice does not match governance profile "
            f"{expected_profile.profile_id!r}"
        )
    if any(
        (
            summary.report_go,
            summary.board_release_ready,
            summary.release_authorized,
            summary.external_certification_granted,
        )
    ):
        raise BankabilityReadinessError("all release/authority flags must be False")
    _check_external_gates(summary.external_gates, expected_profile)
    expected_open = _count_open_blocking(
        summary.p01_state,
        summary.p02_state,
        summary.camp_clean_room_state,
        summary.external_gates,
        summary.pma_state,
    )
    if summary.open_blocking_gate_count != expected_open:
        raise BankabilityReadinessError("open_blocking_gate_count mismatch")
    expected_digest = _summary_digest(summary.model_dump(mode="json"))
    if not hmac.compare_digest(summary.summary_sha256, expected_digest):
        raise BankabilityReadinessError("summary_sha256 mismatch")
    return summary


__all__ = [
    "BankabilityReadinessError",
    "BankabilityReadinessSummary",
    "GuardGateState",
    "build_bankability_readiness_summary",
    "load_external_gates_config",
    "verify_bankability_readiness_summary",
]
