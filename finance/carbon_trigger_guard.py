"""Default-off runtime three-trigger guard and owner-question register (#1428).

Enforces the #1428 three-trigger admission gate (``named_project``,
``programme_or_standard``, ``legal_revenue_right``) around
``finance.carbon_credits_v14`` contracts and schedules without modifying
canonical KPIs or covenants.

Verification proves trigger-gate enforcement ONLY; it never creates revenue
rights, lifts active HOLDs (HOLD-79-80, HOLD-1110, F-5, TEST-02), or grants
independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from finance.carbon_credits_v14 import CarbonCreditContract, CarbonCreditSchedule

MANDATORY_HOLD_GATES: Final[tuple[str, ...]] = (
    "HOLD-79-80",
    "HOLD-1110",
    "F-5",
    "TEST-02",
)
REQUIRED_TRIGGERS: Final[tuple[str, ...]] = (
    "named_project",
    "programme_or_standard",
    "legal_revenue_right",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str]]] = {
    "named_project": (
        "Q-CARBON-01",
        "Confirm the authenticated project identity and boundary locator for carbon-credit admission.",
    ),
    "programme_or_standard": (
        "Q-CARBON-02",
        "Confirm the authenticated registry, methodology, and version governing eligibility and issuance.",
    ),
    "legal_revenue_right": (
        "Q-CARBON-03",
        "Confirm host-country authorization, legal title, and contractual revenue right.",
    ),
}


class CarbonTriggerGuardError(ValueError):
    """Raised when carbon-credit inputs violate the three-trigger admission gate."""


@dataclass(frozen=True, slots=True)
class CarbonTriggerEvidence:
    """Authentication record for one of the three mandatory #1428 triggers."""

    trigger_name: Literal[
        "named_project", "programme_or_standard", "legal_revenue_right"
    ]
    evidenced: bool
    source_locator: str = ""
    evidence_sha256: str = ""
    owner_approved: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.trigger_name not in REQUIRED_TRIGGERS:
            raise CarbonTriggerGuardError(
                f"Unsupported trigger_name: {self.trigger_name!r}"
            )
        if self.evidenced or self.owner_approved:
            if not self.source_locator.strip():
                raise CarbonTriggerGuardError(
                    f"{self.trigger_name} requires a non-empty source_locator when evidenced or approved"
                )
            if not _HEX64_RE.fullmatch(self.evidence_sha256):
                raise CarbonTriggerGuardError(
                    f"{self.trigger_name} requires a 64-char lowercase hex evidence_sha256"
                )


@dataclass(frozen=True, slots=True)
class CarbonOwnerQuestion:
    """Structured question surfaced to the owner for an unsatisfied trigger."""

    question_id: str
    trigger_name: str
    question_text: str
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class CarbonTriggerGuardReceipt:
    """Immutable read-only receipt from the runtime carbon-credit trigger guard."""

    schema_version: str
    trigger_count_satisfied: int
    all_triggers_verified: bool
    revenue_permitted: bool
    covenant_eligible: bool
    included_in_canonical_kpis: bool
    owner_questions: tuple[CarbonOwnerQuestion, ...]
    preserved_hold_gates: tuple[str, ...]
    guard_sha256: str


def evaluate_carbon_trigger_guard(
    contract: CarbonCreditContract,
    triggers: Sequence[CarbonTriggerEvidence] = (),
    *,
    schedule: CarbonCreditSchedule | None = None,
    require_zero_until_triggered: bool = True,
) -> CarbonTriggerGuardReceipt:
    """Verify #1428 three-trigger admission and surface open owner questions.

    Args:
        contract: Resolved ``CarbonCreditContract`` from ``carbon_credits_v14``.
        triggers: Optional sequence of authenticated ``CarbonTriggerEvidence``.
        schedule: Optional ``CarbonCreditSchedule`` to check for non-zero revenue.
        require_zero_until_triggered: When ``True`` (default), refuses enabled
            contracts or positive carbon revenue unless all 3 triggers are
            evidenced and owner-approved.
    """
    if not isinstance(contract, CarbonCreditContract):
        raise CarbonTriggerGuardError(
            "contract must be a CarbonCreditContract instance"
        )
    if schedule is not None and not isinstance(schedule, CarbonCreditSchedule):
        raise CarbonTriggerGuardError(
            "schedule must be a CarbonCreditSchedule instance"
        )

    if contract.covenant_eligible or (
        schedule is not None and schedule.covenant_eligible
    ):
        raise CarbonTriggerGuardError(
            "Carbon credits must remain excluded from debt covenants (covenant_eligible=False)"
        )
    if contract.included_in_canonical_kpis or (
        schedule is not None and schedule.included_in_canonical_kpis
    ):
        raise CarbonTriggerGuardError(
            "Carbon credits must remain excluded from canonical KPIs (included_in_canonical_kpis=False)"
        )

    by_name: dict[str, CarbonTriggerEvidence] = {}
    for item in triggers:
        if not isinstance(item, CarbonTriggerEvidence):
            raise CarbonTriggerGuardError(
                "triggers entries must be CarbonTriggerEvidence instances"
            )
        if item.trigger_name in by_name:
            raise CarbonTriggerGuardError(
                f"Duplicate trigger_name in triggers: {item.trigger_name!r}"
            )
        by_name[item.trigger_name] = item

    questions: list[CarbonOwnerQuestion] = []
    satisfied = 0
    for name in REQUIRED_TRIGGERS:
        qid, qtext = _QUESTION_TEMPLATES[name]
        record = by_name.get(name)
        if record is None:
            questions.append(
                CarbonOwnerQuestion(
                    question_id=qid,
                    trigger_name=name,
                    question_text=qtext,
                    blocking_reason="Trigger evidence record is missing.",
                )
            )
        elif not record.evidenced:
            questions.append(
                CarbonOwnerQuestion(
                    question_id=qid,
                    trigger_name=name,
                    question_text=qtext,
                    blocking_reason="Trigger is not evidenced with authenticated source data.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                CarbonOwnerQuestion(
                    question_id=qid,
                    trigger_name=name,
                    question_text=qtext,
                    blocking_reason="Trigger evidence awaits explicit owner approval.",
                )
            )
        else:
            satisfied += 1

    all_verified = satisfied == len(REQUIRED_TRIGGERS)
    has_nonzero_activity = (
        contract.enabled
        or contract.gross_eligible_tco2e_per_year > 0.0
        or contract.price_usd_per_tco2e > 0.0
        or (
            schedule is not None
            and (
                schedule.enabled
                or schedule.total_gross_revenue_usd > 0.0
                or schedule.total_net_revenue_usd > 0.0
            )
        )
    )
    if not all_verified and require_zero_until_triggered and has_nonzero_activity:
        raise CarbonTriggerGuardError(
            f"Carbon revenue/activation refused: only {satisfied}/3 triggers verified "
            f"({len(questions)} open owner questions)"
        )

    canonical_payload = {
        "schema_version": "carbon.trigger-guard.v1",
        "satisfied": satisfied,
        "all_verified": all_verified,
        "triggers": [
            {
                "name": name,
                "sha256": by_name[name].evidence_sha256 if name in by_name else "",
                "approved": by_name[name].owner_approved if name in by_name else False,
            }
            for name in REQUIRED_TRIGGERS
        ],
        "holds": list(MANDATORY_HOLD_GATES),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return CarbonTriggerGuardReceipt(
        schema_version="carbon.trigger-guard.v1",
        trigger_count_satisfied=satisfied,
        all_triggers_verified=all_verified,
        revenue_permitted=all_verified,
        covenant_eligible=False,
        included_in_canonical_kpis=False,
        owner_questions=tuple(questions),
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        guard_sha256=digest,
    )
