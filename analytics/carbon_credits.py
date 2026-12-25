"""Carbon credits as an opt-in, advisory result for any scenario (#1428).

A scenario switches the module on with ``carbon_credits.enabled: true``. That is refused
unless the committed register says carbon credits are available in the scenario's
jurisdiction, and unless the scenario gives every input with its evidence status.

The result is a separate block beside the main results. Carbon revenue never enters IRR, NPV,
DSCR, a covenant or a canonical KPI. Nothing here is a registry, Article 6, ESG or ownership
claim, and no input or document counts as accepted because a scenario says so (#2679).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal, Optional

import yaml
from pydantic import Field, model_validator

from analytics.feasibility_report_contract.vocabulary import (
    JurisdictionCode,
    NonEmptyText,
    StrictFrozenModel,
)
from analytics.jurisdiction_packs.resolver import JurisdictionRefusal
from analytics.jurisdiction_packs.scenario_binding import scenario_jurisdiction_entry

#: The scenario's block, and the key of the advisory result.
CONFIG_KEY: Final = "carbon_credits"
REGISTER_PATH: Final = (
    Path(__file__).resolve().parents[1] / "conf" / "jurisdiction_carbon_credits.yaml"
)
AVAILABLE: Final = "available"
PLACEHOLDER: Final = "placeholder"
ESTIMATE: Final = "estimate"
DOCUMENTED: Final = "documented"
STATUSES: Final = (PLACEHOLDER, ESTIMATE, DOCUMENTED)
#: The scenario's name for each input, and the contract's.
INPUTS: Final[Mapping[str, str]] = {
    "registry_name": "registry_name",
    "methodology_id": "methodology_id",
    "methodology_version": "methodology_version",
    "crediting_years": "project_life_years",
    "gross_eligible_tco2e_per_year": "gross_eligible_tco2e_per_year",
    "deduction_pct": "deduction_pct",
    "rejection_rate_pct": "rejection_rate_pct",
    "issuance_delay_years": "issuance_delay_years",
    "price_usd_per_tco2e": "price_usd_per_tco2e",
    "issuance_cost_usd_per_tco2e": "issuance_cost_usd_per_tco2e",
    "tax_rate_pct": "tax_rate_pct",
    "revenue_share_pct": "revenue_share_pct",
}
NOTES: Final = (
    "ADVISORY ONLY. These amounts are in no IRR, NPV, DSCR, covenant or other headline "
    "result of this run.",
    "Amounts are in US dollars, not inflated and not discounted. Year 1 is the first "
    "crediting year.",
    "Every credit is taken as sold in the year it is issued. Credits that would be issued "
    "after the last crediting year are left out.",
    "Nothing here claims registration, issuance, authorisation or ownership of any credit.",
)
_SHA256: Final = re.compile(r"[0-9a-f]{64}")


class CarbonCreditsError(ValueError):
    """The scenario's ``carbon_credits`` block, or its jurisdiction, does not allow a run."""


class OfficialSource(StrictFrozenModel):
    """One official source behind a jurisdiction's entry."""

    title: NonEmptyText
    reference: NonEmptyText
    dated: date
    url: str = Field(pattern=r"^https://\S+$")


class JurisdictionAvailability(StrictFrozenModel):
    """Whether carbon credits can be claimed in one jurisdiction, and how that is known."""

    jurisdiction_code: JurisdictionCode
    availability: Literal["available", "not_available", "unconfirmed"]
    checked_on: date
    finding: NonEmptyText
    sources: tuple[OfficialSource, ...] = Field(min_length=1)


class AvailabilityRegister(StrictFrozenModel):
    """The committed register of carbon-credit availability."""

    schema_id: Literal["dutchbay.jurisdiction_carbon_credits.v1"]
    jurisdictions: tuple[JurisdictionAvailability, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _codes_are_unique(self) -> "AvailabilityRegister":
        codes = [entry.jurisdiction_code for entry in self.jurisdictions]
        if len(codes) != len(set(codes)):
            raise ValueError("each jurisdiction code may appear once")
        return self


@lru_cache(maxsize=4)
def load_availability_register(path: Path = REGISTER_PATH) -> AvailabilityRegister:
    """Load and check the register (the committed one unless a path is given)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return AvailabilityRegister.model_validate_json(json.dumps(data, default=str))


def _block(config: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The scenario's block when it switches the module on, else ``None``."""
    if CONFIG_KEY not in config:
        return None
    block = config[CONFIG_KEY]
    if not isinstance(block, Mapping):
        raise CarbonCreditsError(f"{CONFIG_KEY} must be a mapping")
    known = {"enabled", "evidence_status", "sources", "evidence", *INPUTS}
    unknown = sorted(str(key) for key in block if key not in known)
    if unknown:
        raise CarbonCreditsError(
            f"{CONFIG_KEY} has keys this module does not read: {', '.join(unknown)}"
        )
    if "enabled" not in block or not isinstance(block["enabled"], bool):
        raise CarbonCreditsError(f"{CONFIG_KEY}.enabled must be true or false")
    return block if block["enabled"] else None


def _jurisdiction(config: Mapping[str, Any]) -> JurisdictionAvailability:
    """The scenario's jurisdiction, refused unless carbon credits are available there."""
    try:
        code = scenario_jurisdiction_entry(config).jurisdiction_code
    except JurisdictionRefusal as exc:
        raise CarbonCreditsError(f"{CONFIG_KEY}.enabled is true, but {exc}") from exc
    for entry in load_availability_register().jurisdictions:
        if entry.jurisdiction_code == code:
            break
    else:
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.enabled is true, but conf/{REGISTER_PATH.name} has no entry "
            f"for jurisdiction {code}"
        )
    if entry.availability != AVAILABLE:
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.enabled is true, but carbon credits are "
            f"{entry.availability.replace('_', ' ')} in {code} (checked "
            f"{entry.checked_on.isoformat()}): {entry.finding} Leave the module off, or "
            f"update conf/{REGISTER_PATH.name} from an official source"
        )
    return entry


def _inputs(block: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Every input with its value, evidence status and source. Nothing is assumed."""
    missing = [name for name in INPUTS if name not in block or block[name] is None]
    if missing:
        raise CarbonCreditsError(
            f"{CONFIG_KEY} needs a value for {', '.join(missing)}; none is assumed"
        )
    statuses = block["evidence_status"] if "evidence_status" in block else None
    if isinstance(statuses, str):
        statuses = dict.fromkeys(INPUTS, statuses)
    if not isinstance(statuses, Mapping) or set(statuses) != set(INPUTS):
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.evidence_status must be one status for every input, or a "
            "mapping that gives each input its own"
        )
    wrong = sorted(name for name, status in statuses.items() if status not in STATUSES)
    if wrong:
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.evidence_status must be one of {', '.join(STATUSES)}: "
            + ", ".join(wrong)
        )
    sources = block["sources"] if "sources" in block else {}
    if isinstance(sources, str):
        sources = dict.fromkeys(INPUTS, sources)
    if not isinstance(sources, Mapping) or not set(sources) <= set(INPUTS):
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.sources must be one source for every input, or a mapping "
            "from an input to its source"
        )
    if any(not isinstance(text, str) or not text.strip() for text in sources.values()):
        raise CarbonCreditsError(f"{CONFIG_KEY}.sources must name each source in words")
    unsourced = [
        name for name in INPUTS if statuses[name] != PLACEHOLDER and name not in sources
    ]
    if unsourced:
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.sources must say where these come from, because they are not "
            f"placeholders: {', '.join(unsourced)}"
        )
    return {
        name: {
            "value": block[name],
            "status": statuses[name],
            "source": sources[name] if name in sources else None,
        }
        for name in INPUTS
    }


def _contract(config: Mapping[str, Any], block: Mapping[str, Any]) -> Any:
    from finance.carbon_credits_v14 import (
        CarbonCreditConfigError,
        resolve_carbon_credit_contract,
    )

    try:
        contract = resolve_carbon_credit_contract(
            {"enabled": True, "placeholder_data": True}
            | {INPUTS[name]: block[name] for name in INPUTS}
        )
    except CarbonCreditConfigError as exc:
        # The contract calls the crediting period by its own name.
        text = str(exc).replace("project_life_years", "crediting_years")
        raise CarbonCreditsError(f"{CONFIG_KEY}: {text}") from exc
    if contract.project_life_years < 1:
        raise CarbonCreditsError(f"{CONFIG_KEY}.crediting_years must be at least 1")
    # The engine's own reading, so the limit is the life that the results use (#2712).
    from finance.cashflow_v14_params import _extract_project_life_years

    try:
        life = _extract_project_life_years(dict(config), log=False)
    except ValueError as exc:
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.crediting_years cannot be checked against the project's life: "
            f"{exc}"
        ) from exc
    if contract.project_life_years > life:
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.crediting_years is {contract.project_life_years}, longer "
            f"than the project's {life} years"
        )
    return contract


def _triggers(block: Mapping[str, Any]) -> list[Any]:
    """The documents the scenario names. Naming one never makes it accepted."""
    from finance.carbon_trigger_guard import REQUIRED_TRIGGERS, CarbonTriggerEvidence

    named = block["evidence"] if "evidence" in block else {}
    if not isinstance(named, Mapping) or not set(named) <= set(REQUIRED_TRIGGERS):
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.evidence may name only {', '.join(REQUIRED_TRIGGERS)}"
        )
    found = []
    for trigger, document in named.items():
        if (
            not isinstance(document, Mapping)
            or set(document) != {"reference", "sha256"}
            or not isinstance(document["reference"], str)
            or not document["reference"].strip()
            or not isinstance(document["sha256"], str)
            or not _SHA256.fullmatch(document["sha256"])
        ):
            raise CarbonCreditsError(
                f"{CONFIG_KEY}.evidence.{trigger} needs exactly a reference and the "
                "document's 64-character lowercase sha256"
            )
        found.append(
            CarbonTriggerEvidence(
                trigger_name=trigger,
                evidenced=True,
                source_locator=document["reference"],
                evidence_sha256=document["sha256"],
                owner_approved=False,
            )
        )
    return found


def carbon_credits_result(config: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Return the advisory carbon-credit block, or ``None`` when the module is off.

    Raises:
        CarbonCreditsError: The block is malformed, an input or its evidence status is
            missing, or carbon credits are not available in the scenario's jurisdiction.
    """
    block = _block(config)
    if block is None:
        return None
    from finance.carbon_credits_v14 import evaluate_carbon_credit_schedule
    from finance.carbon_trigger_guard import evaluate_carbon_trigger_guard
    from finance.epc_margin import is_epc_only_scenario

    if is_epc_only_scenario(config):
        raise CarbonCreditsError(
            f"{CONFIG_KEY}.enabled is true, but this scenario only builds a plant, so it "
            "has no generation to credit"
        )
    place = _jurisdiction(config)
    inputs = _inputs(block)
    contract = _contract(config, block)
    schedule = evaluate_carbon_credit_schedule(contract)
    receipt = evaluate_carbon_trigger_guard(
        contract,
        _triggers(block),
        schedule=schedule,
        require_zero_until_triggered=False,
    )
    placeholders = [name for name in INPUTS if inputs[name]["status"] == PLACEHOLDER]
    totals = {
        key.removeprefix("total_"): value
        for key, value in asdict(schedule).items()
        if key.startswith("total_")
    }
    return {
        "status": "advisory",
        "included_in_canonical_kpis": False,
        "covenant_eligible": False,
        "finance_eligible": False,
        "jurisdiction": place.model_dump(mode="json"),
        "inputs": inputs,
        "uses_placeholders": bool(placeholders),
        "placeholder_inputs": placeholders,
        "inputs_accepted": False,
        "open_evidence": [
            {
                "question": row.question_id,
                "trigger": row.trigger_name,
                "asks": row.question_text,
                "why_open": row.blocking_reason,
            }
            for row in receipt.owner_questions
        ],
        "years": [asdict(row) for row in schedule.rows],
        "totals": totals,
        "notes": list(NOTES),
    }
