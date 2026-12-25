"""Editable field rows for run intake YAML and evidence tables (#2541)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from analytics.run_intake_field_semantics import (
    evidence_register_entry,
    explain_yaml_field,
    provenance_for_field,
    value_in_plain_units,
    yaml_inline_comment,
)

_PLACEHOLDER = re.compile(r"PLACEHOLDER|SKELETON|screening placeholder", re.I)

# Headline figures the engine reconciles or derives — read-only in the intake UI.
_CALCULATED_EXACT = frozenset(
    {
        "project.capacity_factor",
        "capex.capex_per_kw_usd",
        "opex.opex_per_kw_yr_usd",
    }
)
_CALCULATED_PREFIXES = (
    "expected_results.",
    "fx.exposure_summary.",
)

_SKIP_PREFIXES = (
    "metadata",
    "changelog",
    "ann_c_evidence_submission_guard",
    "run_intake",
)

_MAX_LEAVES_PER_SECTION = 500


def _is_calculated_path(path: str) -> bool:
    return (
        path in _CALCULATED_EXACT
        or path.startswith(_CALCULATED_PREFIXES)
        or path == "total_loss_pct"
        or path.endswith(".total_loss_pct")
    )


def display_value(value: Any) -> str:
    """A scenario value as the page shows it in its box."""
    if value is None:
        return "(not set)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value if len(value) <= 200 else value[:197] + "..."
    if isinstance(value, list):
        return f"[{len(value)} items]"
    if isinstance(value, Mapping):
        return "{...}"
    return str(value)


def classify_value(
    path: str,
    value: Any,
    *,
    file_is_screening: bool,
    synthetic_hint: bool = False,
    config: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return ``synthetic``, ``calculated``, or ``real`` for one YAML leaf."""
    if _is_calculated_path(path):
        return "calculated"
    if isinstance(value, (list, Mapping)):
        return "calculated"
    if synthetic_hint:
        return "synthetic"
    if isinstance(value, str) and _PLACEHOLDER.search(value):
        return "synthetic"
    if config is not None:
        entry = evidence_register_entry(config, path)
        if entry and str(entry.get("tier")) == "placeholder":
            return "synthetic"
    if file_is_screening and isinstance(value, str) and not value.strip():
        return "synthetic"
    return "real"


def _should_skip_path(path: str) -> bool:
    return any(path == p or path.startswith(p + ".") for p in _SKIP_PREFIXES)


def _walk_leaves(
    obj: Any,
    prefix: str,
    rows: List[Dict[str, Any]],
    *,
    config: Mapping[str, Any],
    file_text: str,
    file_is_screening: bool,
    depth: int = 0,
) -> bool:
    if depth > 6 or len(rows) >= _MAX_LEAVES_PER_SECTION:
        return True
    if _should_skip_path(prefix):
        return False
    truncated = False
    if isinstance(obj, Mapping):
        for key in sorted(obj):
            child = f"{prefix}.{key}" if prefix else key
            if _walk_leaves(
                obj[key],
                child,
                rows,
                config=config,
                file_text=file_text,
                file_is_screening=file_is_screening,
                depth=depth + 1,
            ):
                truncated = True
        return truncated
    value_class = classify_value(
        prefix, obj, file_is_screening=file_is_screening, config=config
    )
    comment = yaml_inline_comment(file_text, prefix) if file_text else None
    rows.append(
        {
            "path": prefix,
            "explanation": explain_yaml_field(prefix, obj, file_comment=comment),
            "provenance": provenance_for_field(
                prefix,
                value_class,
                obj,
                config,
                file_is_screening=file_is_screening,
                file_comment=comment,
            ),
            "current_value": display_value(obj),
            "value_class": value_class,
            "stored_value": obj,
        }
    )
    return False


def section_editable_rows_report(
    config: Mapping[str, Any],
    section_key: str,
    *,
    file_text: str,
    member_label: str = "",
) -> Tuple[List[Dict[str, Any]], bool]:
    """Return ``(rows, truncated)`` for scalar leaves under one top-level section."""
    if section_key == "File header":
        # Comment-only block; editable project fields appear on the `project` section.
        return [], False
    file_is_screening = bool(_PLACEHOLDER.search(file_text[:6000]))
    block = config.get(section_key)
    root = section_key
    if not isinstance(block, Mapping):
        return [], False
    rows: List[Dict[str, Any]] = []
    truncated = _walk_leaves(
        block,
        root,
        rows,
        config=config,
        file_text=file_text,
        file_is_screening=file_is_screening,
    )
    for row in rows:
        row["row_id"] = f"{member_label}|{row['path']}".strip("|")
        row["member"] = member_label
    return rows, truncated


def section_editable_rows(
    config: Mapping[str, Any],
    section_key: str,
    *,
    file_text: str,
    member_label: str = "",
) -> List[Dict[str, Any]]:
    """Scalar leaves under one top-level YAML section for the wizard table."""
    rows, _truncated = section_editable_rows_report(
        config, section_key, file_text=file_text, member_label=member_label
    )
    return rows


def enrich_checklist_item(
    item: Mapping[str, str],
    *,
    gate_id: str,
    index: int,
    member: str,
    config: Mapping[str, Any],
    file_text: str,
) -> Dict[str, Any]:
    """Add value class and optional scalar for one evidence checklist row."""
    row_id = f"{gate_id}|{member}|{index}"
    file_is_screening = bool(_PLACEHOLDER.search(file_text[:6000]))
    synthetic_hint = (
        "synthetic" in item.get("status", "").lower()
        or "placeholder" in item.get("status", "").lower()
    )
    path = ""
    if "→ `" in item.get("where", ""):
        path = item["where"].split("→ `", 1)[-1].rstrip("`").strip()
    elif "→ section `" in item.get("where", ""):
        raw = item["where"].split("section `", 1)[-1]
        raw = raw.replace("`", "").strip()
        path = raw.replace(" / ", ".")
    current = "(section — see YAML steps)"
    value_class = "synthetic" if synthetic_hint else "real"
    if path and path in config:
        current = display_value(config.get(path))
    elif "." in path:
        val = _lookup_dotted(config, path)
        if val is not _MISSING:
            current = display_value(val)
            value_class = classify_value(
                path, val, file_is_screening=file_is_screening, config=config
            )
    if "config_support" in item.get("status", ""):
        value_class = "synthetic"
    if item.get("where", "").startswith("Intake section"):
        value_class = "synthetic"
    val_for_explain: Any = current
    if "." in path:
        looked = _lookup_dotted(config, path)
        if looked is not _MISSING:
            val_for_explain = looked
    comment = yaml_inline_comment(file_text, path) if path else None
    explanation = item.get("what_it_is", "")
    if path and val_for_explain is not current:
        explanation = explain_yaml_field(path, val_for_explain, file_comment=comment)
    elif path and comment:
        explanation = explain_yaml_field(path, val_for_explain, file_comment=comment)
    provenance = provenance_for_field(
        path or row_id,
        value_class,
        val_for_explain,
        config,
        file_is_screening=file_is_screening,
        file_comment=comment,
    )
    units_note = value_in_plain_units(path, val_for_explain) if path else ""
    if units_note and units_note not in explanation:
        explanation = f"{explanation} {units_note}"
    return {
        **dict(item),
        "member": member,
        "row_id": row_id,
        "yaml_path": path,
        "what_it_is": explanation,
        "explanation": explanation,
        "provenance": provenance,
        "current_value": current,
        "value_class": value_class,
        "editable": value_class != "calculated"
        and current != "(section — see YAML steps)",
    }


def _lookup_dotted(config: Mapping[str, Any], path: str) -> Any:
    cur: Any = config
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


_MISSING = object()
