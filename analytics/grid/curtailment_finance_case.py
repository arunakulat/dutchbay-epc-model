"""What a grid study's curtailment would do to any scenario's results (#1078).

A scenario opts in with ``grid_curtailment_case: {enabled: true}``. The run then solves
the grid study of its feeder package (#1075), where every item that nobody supplied is a
labelled placeholder sized to the scenario's own plant. It evaluates the scenario twice:
as it is, and with the plant's own curtailment taken off its energy. Both sets of results
are shown beside the run's own results, which never change.

Energy that the grid operator ordered the plant not to export is paid as deemed energy, so
it is reported and takes nothing off the results. No study is accepted into the main
results here, whoever supplied it: that needs the reviewed evidence of #1075 and #1076 and
the owner's decision, and a declared status is not enough (#2679).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from math import fsum, isclose, isfinite
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from analytics.evidence_document import (
    SOURCE_TEXT,
    SUPPLIED,
    UNANSWERED,
    EvidenceDocumentError,
    document_source,
    parse_document,
    verify_document,
)
from analytics.grid.feeder_package import CLASS_PLACEHOLDER, FeederPackage

if TYPE_CHECKING:
    from analytics.contracts_v14 import CurtailmentShareResult

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
CONFIG_KEY: Final = "grid_curtailment_case"
SECTION: Final = "grid_finance"
LABEL_PLACEHOLDER: Final = "PLACEHOLDER grid study: not evidence, not for a lender"
LABEL_SUPPLIED: Final = "Supplied grid data, not accepted: not for a lender"
#: The documents that must exist, and be accepted, before a study can count.
DOCUMENTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "study": "Grid study of the real connection (#1076)",
        "engineering_review": "Engineer's review of that study (#1076)",
        "owner_decision": "Owner's decision on its use in the results (#1078)",
    }
)
_FIGURES: Final = (
    ("year_1_energy_mwh", "MWh"),
    ("lifetime_energy_mwh", "MWh"),
    ("year_1_revenue_usd", "USD"),
    ("lifetime_revenue_usd", "USD"),
    ("project_irr", "fraction"),
    ("equity_irr", "fraction"),
    ("project_npv", "USD"),
    ("min_dscr", "ratio"),
)
_KWH_PER_MWH: Final = 1000.0
_PCT: Final = 100.0
#: Rounding only: the engine takes the loss off the energy by one multiplication.
_ENERGY_TOLERANCE: Final = 1e-9


#: Shown for a scenario whose battery is paid for the energy that it sells.
BATTERY_SALES_NOTE: Final = (
    "The battery sells energy, and an export limit could cut those sales. This case does "
    "not cover that loss: the battery's income is the same before and after."
)


class CurtailmentCaseError(ValueError):
    """The case cannot be worked out, or its settings or documents are not usable."""


def case_enabled(config: Mapping[str, Any]) -> bool:
    """Whether the scenario asks for the case. A misspelt block is refused."""
    if CONFIG_KEY not in config:
        return False
    block = config[CONFIG_KEY]
    if not isinstance(block, Mapping) or set(block) != {"enabled"}:
        raise CurtailmentCaseError(
            f"{CONFIG_KEY} must be a mapping with only 'enabled'"
        )
    if not isinstance(block["enabled"], bool):
        raise CurtailmentCaseError(f"{CONFIG_KEY}.enabled must be true or false")
    enabled: bool = block["enabled"]
    return enabled


def check_documents(answers: Mapping[str, Any], *, on: date) -> None:
    """Refuse a supplied document that is incomplete, out of date or changed."""
    for name, answer in answers.items():
        where = f"{SECTION}.{name}"
        if name not in DOCUMENTS:
            raise CurtailmentCaseError(f"{where} is not a question of this section")
        if document_source(answer) != SUPPLIED:
            continue
        try:
            verify_document(
                where, parse_document(where, answer, ()), on=on, repo_root=REPO_ROOT
            )
        except EvidenceDocumentError as exc:
            raise CurtailmentCaseError(str(exc)) from exc


def _documents(answers: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for name, label in DOCUMENTS.items():
        answer: Any = answers[name] if name in answers else UNANSWERED
        source = document_source(answer)
        rows.append(
            {
                "id": name,
                "label": label,
                "source_text": SOURCE_TEXT[source],
                "sha256": answer["sha256"] if source == SUPPLIED else None,
                "accepted": False,
            }
        )
    return rows


def _results(config: Mapping[str, Any]) -> dict[str, float | None]:
    """The figures of one evaluation. A result the engine cannot give stays ``None``."""
    from analytics.evaluation_v14 import evaluate_with_overrides

    result: Mapping[str, Any] = evaluate_with_overrides(
        raw_config=config, return_full_result=True
    )
    rows, kpis = result["annual_rows"], result["kpis"]
    energy = [float(row["net_kwh"]) / _KWH_PER_MWH for row in rows]
    revenue = [float(row["revenue_usd"]) for row in rows]
    found: dict[str, float | None] = {
        "year_1_energy_mwh": energy[0],
        "lifetime_energy_mwh": fsum(energy),
        "year_1_revenue_usd": revenue[0],
        "lifetime_revenue_usd": fsum(revenue),
    }
    for name in ("project_irr", "equity_irr", "project_npv", "min_dscr"):
        value = kpis[name] if name in kpis else None
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and type(value).__name__ != "bool_"
            and isfinite(float(value))
        ):
            found[name] = float(value)
        else:
            found[name] = None
    return found


def _battery_sells_energy(config: Mapping[str, Any]) -> bool:
    """Whether any battery of the scenario is paid for energy, and not for capacity."""
    from finance.bess_revenue import resolve_bess_specs

    specs = resolve_bess_specs(config) or []
    return any(spec["model"] == "energy_tariff" for spec in specs)


def _study_summary(
    package: FeederPackage, study: CurtailmentShareResult
) -> dict[str, Any]:
    largest = max(package.value("time_series.generation_mw"))
    return {
        "classification": package.classification,
        "open_items": list(package.open_items),
        "plant_mw": package.plant_mw,
        "largest_output_mw": largest,
        "reaches_plant_output": isclose(largest, package.plant_mw, rel_tol=1e-3),
        "export_limit_mw": study.export_cap_mw,
        "hours": len(package.value("time_series.generation_mw"))
        * package.value("time_series.timestep_hours"),
        "energy_before_limits_mwh": study.gross_energy_mwh,
        "plant_curtailed_mwh": study.self_curtailed_energy_mwh,
        "plant_curtailed_pct": study.self_curtailed_pct,
        "deemed_paid_mwh": study.deemed_paid_energy_mwh,
        "deemed_paid_pct": study.deemed_paid_pct,
    }


def _loss(study: CurtailmentShareResult) -> float:
    """The plant's own unpaid loss as a fraction. An incomplete study is refused."""
    telemetry = study.qsts_solve_telemetry
    if study.ran is not True or telemetry is None:
        raise CurtailmentCaseError("the grid study did not run")
    if telemetry.nonconverged_steps != 0:
        raise CurtailmentCaseError(
            f"the grid study has no solution at {telemetry.nonconverged_steps} of "
            f"{telemetry.attempted_steps} time steps"
        )
    pct = study.self_curtailed_pct
    if pct is None or not 0.0 <= pct < _PCT:
        raise CurtailmentCaseError(
            f"the plant's own curtailment must be from 0% to below 100%, not {pct}"
        )
    return pct / _PCT


def curtailment_finance_case(
    config: Mapping[str, Any],
    *,
    enabled: bool,
    package: FeederPackage,
    study: CurtailmentShareResult | None,
    answers: Mapping[str, Any],
) -> dict[str, Any]:
    """The scenario's results before and after the study's curtailment, labelled."""
    label = (
        LABEL_PLACEHOLDER
        if package.classification == CLASS_PLACEHOLDER
        else LABEL_SUPPLIED
    )
    out: dict[str, Any] = {
        "enabled": enabled,
        "label": label,
        "documents": _documents(answers),
        "finance_eligible": False,
    }
    if not enabled:
        return out | {"reason": f"The scenario does not set {CONFIG_KEY}.enabled."}
    if study is None:
        raise CurtailmentCaseError("the grid study did not run")
    from analytics.evaluation_v14 import compose_noncanonical_project_curtailment
    from finance.epc_margin import is_epc_only_scenario

    added = _loss(study)
    out["study"] = _study_summary(package, study)
    if is_epc_only_scenario(config):
        return out | {
            "applies": False,
            "reason": "This scenario only builds the plant, so it sells no energy.",
        }
    battery = [BATTERY_SALES_NOTE] if _battery_sells_energy(config) else []
    before = _results(config)
    base_energy = before["lifetime_energy_mwh"]
    if not base_energy:
        return out | {
            "applies": False,
            "reason": " ".join(
                [
                    "The scenario's results hold no generated energy that could be lost.",
                    *battery,
                ]
            ),
        }
    present, total = compose_noncanonical_project_curtailment(config, added)
    project = dict(config["project"]) | {"curtailment_pct": total}
    # Without a loss nothing is evaluated again, so that zero is reported as exactly zero.
    after = _results(dict(config) | {"project": project}) if added else dict(before)
    left = after["lifetime_energy_mwh"]
    if left is None or not isclose(
        left, base_energy * (1.0 - added), rel_tol=_ENERGY_TOLERANCE
    ):
        raise CurtailmentCaseError(
            "the scenario's energy did not fall by the study's curtailment, so the "
            "results after it cannot be shown"
        )
    figures = {}
    for name, unit in _FIGURES:
        old, new = before[name], after[name]
        figures[name] = {
            "unit": unit,
            "before": old,
            "after": new,
            "change": None if old is None or new is None else new - old,
            "label": label,
        }
    return out | {
        "applies": True,
        "effect": "none" if added == 0.0 else "loss",
        "loss": {
            "scenario_curtailment": present,
            "added_by_study": added,
            "after": total,
            "taken_off_for_deemed_paid": 0.0,
        },
        "figures": figures,
        "notes": [
            "The study's share of lost energy is applied to every year. A placeholder "
            "study covers one made-up day at full plant output, so its share is not an "
            "estimate for a real year.",
            "The study counts no energy that a battery could save.",
            *battery,
            "Each set of results sizes the debt again. With less energy the debt can be "
            "smaller, so the minimum DSCR does not always fall.",
            "Curtailment that the scenario already states is kept, and the study's is "
            "taken off what is left.",
        ],
    }


__all__ = [
    "CONFIG_KEY",
    "DOCUMENTS",
    "SECTION",
    "CurtailmentCaseError",
    "case_enabled",
    "check_documents",
    "curtailment_finance_case",
]
