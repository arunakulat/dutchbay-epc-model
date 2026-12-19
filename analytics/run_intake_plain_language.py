"""Plain-language copy for the run intake wizard (#2541)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from analytics.ann_c_evidence_submission_guard import (
    GATE_IDS,
    GATE_ISSUE_MAP,
    GATE_SUBJECT_MAP,
)
from analytics.run_intake_editable_fields import (
    enrich_checklist_item,
    section_editable_rows,
)
from analytics.scenario_yaml_view import bundle_member_paths

_CONF_REF = re.compile(r"conf/[\w./_-]+\.yaml")
_PLACEHOLDER = re.compile(r"PLACEHOLDER|SKELETON|screening placeholder", re.I)

GLOSSARY: Dict[str, str] = {
    "ANN-C": (
        "The project's formal annual cost-and-reporting workstream (lender-style cost "
        "build-up and lifecycle accounts). You do not need to know internal code names — "
        "think: 'prove the cost numbers trace to real quotes or contracts.'"
    ),
    "RT-02": (
        "Evidence gate #1 of four: construction and lifecycle costs must be tied to "
        "source documents (quotes, BOQs, contracts), not screening guesses alone."
    ),
    "RT-03": (
        "Evidence gate #2: grid/transmission spend and any annuity receipts need source "
        "documents."
    ),
    "RT-04": (
        "Evidence gate #3: shared operating accounts and covenant replay need evidence "
        "from actual settlement records."
    ),
    "RT-06": (
        "Evidence gate #4: statutory project accounting and tax compliance items need "
        "evidence files."
    ),
    "WBS": (
        "Work Breakdown Structure — the itemised list of what you are buying and "
        "operating (turbines, foundations, grid connection, substation, O&M, insurance, "
        "etc.)."
    ),
    "BOQ": "Bill of Quantities — a priced list of materials and works from a contractor or estimator.",
    "CAPEX": "Capital expenditure — money spent to build the project before it operates.",
    "OPEX": "Operating expenditure — yearly running costs after the project is built.",
    "EPC": (
        "Engineering, Procurement and Construction — the contractor package that builds "
        "the plant."
    ),
    "ERA5": (
        "A global weather dataset used for wind/solar screening when no on-site mast is "
        "in the scenario file. Site coordinates may be asked separately."
    ),
    "Monte Carlo": (
        "A statistical method that runs many random versions of the model to show a range "
        "of outcomes, not a single point estimate."
    ),
    "Synthetic": (
        "A stand-in value used only for software testing — not a real project number. "
        "Keeping 'synthetic' means you are not claiming it is real data."
    ),
    "SHA-256": (
        "A fingerprint of a file's exact contents. If the file changes, the fingerprint "
        "changes — used to prove which document you attached."
    ),
    "JSON": (
        "A machine-readable text file your answers are saved into. The intake assistant "
        "can save it for you; you do not need to edit JSON by hand."
    ),
    "SPV": "Special Purpose Vehicle — the project company that owns the asset and signs contracts.",
    "BESS": "Battery Energy Storage System.",
    "DSCR": "Debt Service Coverage Ratio — cash available to pay debt compared to debt payments.",
    "IRR": "Internal Rate of Return — a summary return measure on project cash flows.",
    "PUCSL": "Public Utilities Commission of Sri Lanka — sets regulated tariffs in many cases.",
    "CEB": "Ceylon Electricity Board — the offtaker / grid utility in many scenarios.",
}


def _file_screening_status(text: str) -> str:
    if _PLACEHOLDER.search(text[:4000]):
        return "screening_placeholder"
    if "estimate_class" in text and "Class 5" in text:
        return "screening_placeholder"
    return "scenario_yaml"


def _status_label(status: str) -> str:
    return {
        "screening_placeholder": "Screening placeholder — attach a real quote or contract to satisfy the gate.",
        "scenario_yaml": "Values live in the scenario file — tie each block to a source document below.",
        "synthetic_package": "Software test package only — replace with a real register file when you have one.",
        "config_support": "Supporting settings file — cite the study or quote that justified these inputs.",
    }.get(status, status)


def _conf_refs(text: str) -> List[str]:
    return sorted(set(_CONF_REF.findall(text)))


def build_gate_evidence_checklist(
    gate_id: str,
    scenario_path: Path,
    config: Mapping[str, Any],
) -> List[Dict[str, str]]:
    """Layman's checklist of what to attach for one RT gate."""
    text = scenario_path.read_text(encoding="utf-8")
    rel = f"scenarios/{scenario_path.name}"
    items: List[Dict[str, str]] = []

    if gate_id == "RT-02":
        capex = config.get("capex") if isinstance(config.get("capex"), Mapping) else {}
        readiness = (
            config.get("development_readiness")
            if isinstance(config.get("development_readiness"), Mapping)
            else {}
        )
        items_map = readiness.get("items")
        items_map = items_map if isinstance(items_map, Mapping) else {}
        epc = items_map.get("epc")
        items.append(
            {
                "where": f"{rel} → section `capex`",
                "what_it_is": (
                    "Total construction cost and line items (turbines, civil works, grid, "
                    "substation, contingency)."
                ),
                "status": _status_label(_file_screening_status(text)),
                "you_might_attach": "EPC quote, Sinohydro or contractor BOQ, audited cost estimate.",
            }
        )
        if capex.get("breakdown"):
            items.append(
                {
                    "where": f"{rel} → `capex.breakdown`",
                    "what_it_is": "Detailed construction cost lines that should sum to the total CAPEX.",
                    "status": _status_label(_file_screening_status(text)),
                    "you_might_attach": "Same EPC/BOQ supporting each line (WTG supply, foundations, grid connection).",
                }
            )
        items.append(
            {
                "where": f"{rel} → section `opex`",
                "what_it_is": "Annual running costs (O&M contract, insurance, land lease, admin).",
                "status": _status_label(_file_screening_status(text)),
                "you_might_attach": "O&M LTSA, insurance policy summary, land lease term sheet.",
            }
        )
        if isinstance(epc, Mapping):
            items.append(
                {
                    "where": f"{rel} → `development_readiness.items.epc`",
                    "what_it_is": f"EPC readiness note: {epc.get('note', '')}".strip(),
                    "status": str(epc.get("status", "unknown")),
                    "you_might_attach": "Signed EPC term sheet or latest binding quote when available.",
                }
            )
        for cref in _conf_refs(text):
            if any(k in cref for k in ("capex", "cost", "wbs", "bess", "pricing")):
                items.append(
                    {
                        "where": f"Repository file `{cref}`",
                        "what_it_is": "Configuration that feeds blended or screened cost figures into this scenario.",
                        "status": _status_label("config_support"),
                        "you_might_attach": "Spreadsheet or memo that produced the blend; keep commercial PDFs private if needed.",
                    }
                )
        items.append(
            {
                "where": "Intake section 'Cost packages (bottom-up registers)'",
                "what_it_is": (
                    "Fourteen detailed cost registers (tower, logistics, civil, etc.). Today "
                    "these are synthetic test packages unless you name a real register file."
                ),
                "status": _status_label("synthetic_package"),
                "you_might_attach": "Approved cost register export (path + file fingerprint) when the real lane is enabled.",
            }
        )
    elif gate_id == "RT-03":
        grid = config.get("grid") if isinstance(config.get("grid"), Mapping) else {}
        items.append(
            {
                "where": f"{rel} → section `grid`",
                "what_it_is": "Grid connection, substation and fault-level assumptions.",
                "status": _status_label(_file_screening_status(text)),
                "you_might_attach": "Grid study, utility offer letter, transmission annuity contract.",
            }
        )
        if grid.get("study_enabled") is False:
            items.append(
                {
                    "where": f"{rel} → `grid.study_enabled`",
                    "what_it_is": "Grid study is off — connection costs may be screening-only.",
                    "status": "warning",
                    "you_might_attach": "Enable study or attach utility quote for interconnection works.",
                }
            )
    elif gate_id == "RT-04":
        items.append(
            {
                "where": "Shared operating / portfolio emitters (intake emitter questions)",
                "what_it_is": (
                    "Evidence that shared BESS or joint SPV cash flows were settled as modelled."
                ),
                "status": _status_label("synthetic_package"),
                "you_might_attach": "Settlement statements or draft allocation memo (hashed file path).",
            }
        )
    elif gate_id == "RT-06":
        tax = config.get("tax") if isinstance(config.get("tax"), Mapping) else {}
        items.append(
            {
                "where": f"{rel} → section `tax` / `statutory`",
                "what_it_is": (
                    f"Tax rates and holidays (e.g. corporate tax {tax.get('corporate_tax_rate')})."
                ),
                "status": _status_label(_file_screening_status(text)),
                "you_might_attach": "Tax opinion, BOI letter, or statutory schedule supporting assumptions.",
            }
        )
    return items


def build_scenario_evidence_guides(
    scenario_file: str,
    config: Mapping[str, Any],
    scenario_dir: Path,
) -> Dict[str, Any]:
    """Per-gate plain-language guide for the selected scenario (or bundle members)."""
    path = scenario_dir / scenario_file
    guides: Dict[str, Any] = {"scenario_file": scenario_file, "gates": {}}
    members = bundle_member_paths(config, scenario_dir=scenario_dir)
    paths: List[tuple[str, Path, Mapping[str, Any]]] = []
    if members:
        import yaml

        for role, member_path in members:
            if member_path.is_file():
                cfg = yaml.safe_load(member_path.read_text(encoding="utf-8"))
                if isinstance(cfg, Mapping):
                    paths.append((role, member_path, cfg))
    else:
        paths.append(("This scenario", path, config))

    for gate_id in GATE_IDS:
        subject = GATE_SUBJECT_MAP[gate_id]
        issue = GATE_ISSUE_MAP[gate_id]
        checklist: List[Dict[str, str]] = []
        for role, member_path, cfg in paths:
            text = member_path.read_text(encoding="utf-8")
            rel = f"scenarios/{member_path.name}"
            for idx, row in enumerate(
                build_gate_evidence_checklist(gate_id, member_path, cfg)
            ):
                checklist.append(
                    enrich_checklist_item(
                        row,
                        gate_id=gate_id,
                        index=idx,
                        member=role,
                        config=cfg,
                        file_text=text,
                    )
                )
            for section in _gate_editable_sections(gate_id):
                for er in section_editable_rows(
                    cfg, section, file_text=text, member_label=role
                ):
                    checklist.append(
                        {
                            "where": f"{rel} → `{er['path']}`",
                            "what_it_is": er["explanation"],
                            "explanation": er["explanation"],
                            "provenance": er["provenance"],
                            "you_might_attach": "Change the value if needed, or cite evidence in the note column.",
                            "member": role,
                            "row_id": f"{gate_id}|{er['row_id']}",
                            "yaml_path": er["path"],
                            "current_value": er["current_value"],
                            "value_class": er["value_class"],
                            "editable": er["value_class"] != "calculated",
                        }
                    )
        guides["gates"][gate_id] = {
            "gate_id": gate_id,
            "issue": issue,
            "title_plain": _gate_title_plain(gate_id),
            "subject_technical": subject,
            "checklist": checklist,
        }
    return guides


def _gate_editable_sections(gate_id: str) -> Sequence[str]:
    return {
        "RT-02": ("capex", "opex"),
        "RT-03": ("grid",),
        "RT-06": ("tax", "statutory"),
    }.get(gate_id, ())


def _gate_title_plain(gate_id: str) -> str:
    return {
        "RT-02": "Construction and running costs — source documents",
        "RT-03": "Grid and transmission — source documents",
        "RT-04": "Shared operations and covenant replay — evidence",
        "RT-06": "Tax and accounting compliance — evidence",
    }[gate_id]


def augment_ann_question_plain(
    q: Mapping[str, Any], guide: Mapping[str, Any]
) -> Dict[str, Any]:
    """Add plain-language fields to an ANN question dict."""
    gate_id = str(q.get("gate_id"))
    gate_guide = (guide.get("gates") or {}).get(gate_id) or {}
    return {
        **dict(q),
        "title_plain": gate_guide.get("title_plain", gate_id),
        "plain_intro": (
            f"This question is about **{gate_guide.get('title_plain', gate_id)}**. "
            f"It does not change model numbers by itself — you are recording what evidence "
            f"exists and where it lives. Work item {q.get('issue_ref', '')} tracks the "
            f"engineering behind this gate."
        ),
        "evidence_checklist": gate_guide.get("checklist") or [],
        "glossary_refs": (
            ["ANN-C", gate_id, "WBS", "SHA-256"]
            if gate_id == "RT-02"
            else ["ANN-C", gate_id, "SHA-256"]
        ),
    }


def field_plain_help(field_id: str, label: str, asks: str, applies: str) -> str:
    """One paragraph plain help for a catalog field."""
    when = {
        "Applies to this run.": "Your answer can affect today's run (within non-finance screening limits).",
        "Applies once real registers replace the synthetic packages.": (
            "Recorded now; full effect waits until real cost register files replace test packages."
        ),
        "Recorded only; does not switch report sections on.": (
            "Recorded for traceability only — does not turn on extra report sections by itself."
        ),
        "Merged into the scenario copy for wind/solar screening when provided.": (
            "Updates weather/site inputs on a copy of the scenario used for the run."
        ),
    }.get(applies, applies)
    return (
        f"**{label}** — {asks} "
        f"When you change it: {when} "
        f"(Field id `{field_id}` is for auditors; you can ignore it if the label is clear.)"
    )


__all__ = [
    "GLOSSARY",
    "augment_ann_question_plain",
    "build_scenario_evidence_guides",
    "field_plain_help",
]
