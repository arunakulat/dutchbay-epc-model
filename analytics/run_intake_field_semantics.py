"""Plain-language field meaning and provenance for run intake (#2541)."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional, Sequence, Tuple

import yaml

_PLACEHOLDER = re.compile(r"PLACEHOLDER|SKELETON|screening placeholder", re.I)
_KEY_LINE = re.compile(r"^(\s*)([A-Za-z_][\w]*):(.*)$")
_ROOT = Path(__file__).resolve().parents[1]
_CURVES_PATH = _ROOT / "wind_resource" / "config" / "power_curves.yaml"
_POI_PATH = _ROOT / "config" / "sri_lanka_grid_poi_catalog.yaml"
_CATALOG_PATH = _ROOT / "config" / "run_intake" / "catalog.yaml"
_CURVE_PATHS = frozenset(
    {
        "turbine.model",
        "resource.turbines.model",
        "resource.power_curve.curve_key",
        "resource.power_curve.alt_curve_key",
        "resource.wind.model",
    }
)
_AEP_PATHS = frozenset(
    {
        "project.capacity_factor",
        "resource.wind.capacity_factor",
        "resource.wind.aep_gwh",
        "expected_results.net_aep_p50_gwh",
        "expected_results.net_aep_p90_gwh",
        "expected_results.capacity_factor",
    }
)

# (path suffix or exact path, explanation builder)
ExplanationFn = Callable[[str, Any, Optional[str]], str]
ProvenanceFn = Callable[[str, str, Any, Mapping[str, Any]], str]


def _fmt_num(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


def _lookup(config: Mapping[str, Any], path: str) -> Any:
    cur: Any = config
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _inline_comment_from_rest(rest: str) -> Optional[str]:
    """Return the ``# comment`` on a YAML value, ignoring hashes inside quotes."""
    in_single = False
    in_double = False
    for index, char in enumerate(rest):
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif char == "#" and not in_single and not in_double:
            comment = rest[index + 1 :].strip()
            return comment or None
    return None


def yaml_inline_comment(file_text: str, path: str) -> Optional[str]:
    """Inline ``# comment`` for the YAML line that sets dotted ``path``."""
    if not path or not file_text:
        return None
    want = path.split(".")
    stack: List[Tuple[int, str]] = []
    found: Optional[str] = None
    for raw in file_text.splitlines():
        stripped = raw.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _KEY_LINE.match(raw)
        if not match:
            continue
        indent = len(match.group(1).replace("\t", "  "))
        key = match.group(2)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, key))
        current = [item[1] for item in stack]
        if current == want:
            found = _inline_comment_from_rest(match.group(3))
    return found


@lru_cache(maxsize=1)
def _decimal_fraction_pct_paths() -> frozenset[str]:
    if not _CATALOG_PATH.is_file():
        return frozenset()
    raw = yaml.safe_load(_CATALOG_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        return frozenset()
    items = raw.get("decimal_fraction_pct_paths") or []
    if not isinstance(items, list):
        return frozenset()
    return frozenset(str(item).strip() for item in items if str(item).strip())


def validate_decimal_fraction_pct_value(path: str, value: Any) -> float:
    """Validate a ``decimal_fraction_pct_paths`` entry at its ``[0.0, 1.0]`` scale boundary.

    Args:
        path: Dotted scenario configuration path.
        value: Candidate scalar value for ``path``.

    Returns:
        Validated finite ``float`` in ``[0.0, 1.0]``.

    Raises:
        ValueError: If ``path`` is registered in ``decimal_fraction_pct_paths`` and
            ``value`` is boolean, non-finite, negative, or ``> 1.0`` (e.g. percentage
            points supplied where a decimal fraction is required).
    """
    from analytics.core.strict_validation import require_finite_real

    numeric = require_finite_real(value, path)
    if path in _decimal_fraction_pct_paths() and not (0.0 <= numeric <= 1.0):
        raise ValueError(
            f"{path} is a decimal-fraction *_pct field and must lie in [0.0, 1.0] "
            f"(e.g. 0.05 for 5%), got {value!r}"
        )
    return numeric


def value_in_plain_units(path: str, value: Any) -> str:
    """How the stored number should be read (scale and units)."""
    from analytics.core.strict_validation import is_finite_real

    if not is_finite_real(value):
        return ""
    v = float(value)
    lower = path.lower()
    if path.endswith("degradation") or path.endswith("degradation_pct"):
        if "generation.technologies" in path and path.endswith("degradation_pct"):
            return (
                f"Stored as {_fmt_num(value)} meaning {_fmt_num(value)}% per year "
                f"(engine divides by 100 → {v / 100:.4f} decimal per year)."
            )
        if path.startswith("project.") and path.endswith("degradation"):
            return (
                f"Stored as {_fmt_num(value)}; the v14 engine reads `project.degradation` as "
                f"**percent per year**, not a decimal fraction — so {_fmt_num(value)} means "
                f"**{_fmt_num(value)}% annual energy loss**, not {v * 100:.0f}% and not "
                f"{v:.3f} decimal unless you intended a different convention."
            )
        return (
            "Percent-style rate; confirm whether the file uses % per year or a decimal."
        )
    if path.endswith("_pct") or path.endswith("_percent"):
        if path in _decimal_fraction_pct_paths():
            if not (0.0 <= v <= 1.0):
                return (
                    f"Stored as {_fmt_num(value)} — out of [0, 1] range for a "
                    "**0–1 decimal-fraction** `*_pct` field (confirm percent points were "
                    "not entered by mistake)."
                )
            return (
                f"Stored as {_fmt_num(value)} — treated as a **0–1 decimal fraction** "
                f"(e.g. 0.05 = 5%; {_fmt_num(value)} means {v * 100:.2f}%)."
            )
        return (
            f"Stored as {_fmt_num(value)} — treated as **{_fmt_num(value)}%** "
            "(0–100 percent points, not a 0–1 fraction)."
        )
    if path.endswith("_ratio") or path.endswith("capacity_factor"):
        if path.endswith("capacity_factor"):
            if v > 1.0:
                return (
                    f"Stored as {_fmt_num(value)} — expected a **0–1 fraction** "
                    f"(confirm whether {_fmt_num(value)} was entered as percent points "
                    "rather than a fraction)."
                )
            return (
                f"Stored as {_fmt_num(value)} — a **0–1 fraction** "
                f"(≈ {v * 100:.1f}% net capacity factor)."
            )
        return f"Stored as {_fmt_num(value)} — unitless ratio in 0–1 unless noted otherwise in YAML."
    if lower.endswith("_usd_share") or lower.endswith(".usd_share"):
        return f"USD cost share (0–1 fraction): {_fmt_num(value)}."
    if lower.endswith("_lkr_per_usd") or lower.endswith(".lkr_per_usd"):
        return f"Exchange rate (LKR per USD): {_fmt_num(value)}."
    if lower.endswith("_usd_per_eur") or lower.endswith(".usd_per_eur"):
        return f"Exchange rate (USD per EUR): {_fmt_num(value)}."
    if lower.endswith("_lkr_per_kwh") or lower.endswith(".lkr_per_kwh"):
        return f"Tariff / rate (LKR per kWh): {_fmt_num(value)}."
    if lower.endswith("_per_kw_yr_usd") or lower.endswith(".per_kw_yr_usd"):
        return f"OPEX intensity (USD per kW-year): {_fmt_num(value)}."
    if lower.endswith("_per_kw_usd") or lower.endswith(".per_kw_usd"):
        return f"Cost intensity (USD per kW): {_fmt_num(value)}."
    if path.endswith("_mw"):
        return f"Megawatts (MW): {_fmt_num(value)} MW."
    if path.endswith(("hub_height_m", "rotor_diameter_m", "turbine_spacing_avg_m")) or (
        path.endswith("_m")
        and any(k in lower for k in ("rotor", "height", "spacing", "diameter"))
    ):
        return f"Meters: {_fmt_num(value)} m."
    if path.endswith("_years") or path.endswith("life_years"):
        return f"Years: {_fmt_num(value)}."
    if "tax_rate" in path or "corporate_tax" in path:
        if v <= 1:
            return (
                f"Stored as {_fmt_num(value)} — usually a **0–1 fraction** "
                f"({v * 100:.1f}% tax rate); confirm against your tax schedule."
            )
        return f"Stored as {_fmt_num(value)} — confirm whether this is % or absolute."
    if "usd" in lower or path.endswith("_usd"):
        return f"US dollars: {_fmt_num(value)}."
    if path.endswith("_lkr") or "lkr" in lower:
        return f"Sri Lankan rupees (LKR): {_fmt_num(value)}."
    return ""


def _base_label(path: str) -> str:
    labels = {
        "project.degradation": (
            "**Annual energy degradation** — year-on-year reduction in expected generation "
            "from turbine aging, blade soiling, and similar losses (not the same as "
            "financial tariff escalation)."
        ),
        "project.capacity_factor": (
            "**Net capacity factor** — average annual output divided by nameplate capacity "
            "after wake, electrical, curtailment, and availability losses."
        ),
        "project.curtailment_pct": (
            "**Incremental grid curtailment** (finance lever) — extra energy not sold due to "
            "grid constraints, on top of curtailment already baked into the resource stack."
        ),
        "project.capacity_mw": "**Installed nameplate capacity** at the project level (MW).",
        "project.life_years": "**Operational life** used for cash flows (years from COD).",
        "capex.usd_total": "**Total capital expenditure** in USD (price basis year in YAML).",
        "capex.capex_per_kw_usd": "**Capital cost intensity** — USD per kW of installed capacity.",
        "opex.usd_per_year": "**Fixed operating cost** per year in USD.",
        "opex.opex_per_kw_yr_usd": "**OPEX intensity** — USD per kW per year.",
        "tax.corporate_tax_rate": (
            "**Statutory corporate income tax rate** applied in cash-flow tax calculations."
        ),
    }
    if path in labels:
        return labels[path]
    leaf = path.rsplit(".", 1)[-1].replace("_", " ")
    return f"**{leaf}** (`{path}`)."


def explain_yaml_field(
    path: str,
    value: Any,
    *,
    file_comment: Optional[str] = None,
) -> str:
    """Explicit plain explanation for one YAML leaf."""
    parts: List[str] = [_base_label(path)]
    units = value_in_plain_units(path, value)
    if units:
        parts.append(units)
    if file_comment:
        parts.append(f"Scenario file note: {file_comment}")
    return " ".join(parts)


# Longest-prefix match from a YAML path to ``evidence_register.entries`` keys.
_REGISTER_BY_PREFIX: Tuple[Tuple[str, str], ...] = (
    ("project.degradation", "degradation"),
    ("project.capacity_factor", "capacity_factor"),
    ("project.capacity_mw", "project_capacity"),
    ("wind_resource.", "capacity_factor"),
    ("resource.wind.", "capacity_factor"),
    ("capex.", "capex"),
    ("opex.", "opex"),
    ("taxes_indirect.", "tax"),
    ("statutory.", "tax"),
    ("tax.", "tax"),
    ("fx.", "fx"),
    ("ppa.", "tariff"),
    ("tariff.", "tariff"),
    ("Financing_Terms.", "debt_terms"),
    ("constraints.", "debt_terms"),
    ("debt.", "debt_terms"),
    ("financing.", "debt_terms"),
    ("returns.", "discount_rate"),
    ("wacc.", "discount_rate"),
    ("discount.", "discount_rate"),
)


def evidence_register_entry(
    config: Mapping[str, Any], path: str
) -> Optional[Mapping[str, Any]]:
    """Return the evidence-register entry that covers ``path``, if any."""
    block = config.get("evidence_register")
    if not isinstance(block, Mapping):
        return None
    entries = block.get("entries")
    if not isinstance(entries, Mapping):
        return None
    key = ""
    for prefix, register_key in _REGISTER_BY_PREFIX:
        if path == prefix or path.startswith(prefix):
            key = register_key
            break
    entry = entries.get(key) if key else None
    if not isinstance(entry, Mapping):
        return None
    return {"key": key, **dict(entry)}


def _fmt_inputs(pairs: Sequence[Tuple[str, Any]]) -> str:
    bits = [f"`{name}` = {_fmt_num(val)}" for name, val in pairs if val is not None]
    return "; ".join(bits) if bits else "none recorded in this file"


def calculation_trace(
    path: str, value: Any, config: Mapping[str, Any]
) -> Tuple[str, str]:
    """Return (formula sentence, primary-input sentence) for a known identity."""
    if path == "capex.capex_per_kw_usd":
        total = _lookup(config, "capex.usd_total")
        cap = _lookup(config, "project.capacity_mw")
        return (
            f"`capex.usd_total` ÷ (`project.capacity_mw` × 1000) = {total} ÷ ({cap} × 1000).",
            _fmt_inputs((("capex.usd_total", total), ("project.capacity_mw", cap))),
        )
    if path == "opex.opex_per_kw_yr_usd":
        total = _lookup(config, "opex.usd_per_year")
        cap = _lookup(config, "project.capacity_mw")
        return (
            f"`opex.usd_per_year` ÷ (`project.capacity_mw` × 1000) = {total} ÷ ({cap} × 1000).",
            _fmt_inputs((("opex.usd_per_year", total), ("project.capacity_mw", cap))),
        )
    if path == "project.capacity_factor":
        aep = _lookup(config, "expected_results.net_aep_p50_gwh")
        if aep is None:
            aep = _lookup(config, "resource.wind.aep_gwh")
        cap = _lookup(config, "project.capacity_mw")
        return (
            "Net P50 energy (GWh) ÷ (`project.capacity_mw` × 8.760). "
            f"File figures: {aep} GWh ÷ ({cap} MW × 8.760) "
            f"≈ {(float(aep) / (float(cap) * 8.760)) if isinstance(aep, (int, float)) and isinstance(cap, (int, float)) and cap else 'n/a'}. "
            "Chain named in the evidence register: ERA5 Weibull → PyWake wake → power curve → AEP, then a 2% pre-construction haircut.",
            _fmt_inputs(
                (
                    ("expected_results.net_aep_p50_gwh or resource AEP", aep),
                    ("project.capacity_mw", cap),
                )
            ),
        )
    if path == "project.degradation" or path.endswith(".degradation_pct"):
        return (
            "No arithmetic inside this YAML. The number is stated directly as percent per year "
            f"(stored {_fmt_num(value)}).",
            "none — not computed from other keys; benchmark stated in the evidence register",
        )
    if path.startswith("tax."):
        return (
            "Statutory rate copied into the scenario; not computed from other YAML keys.",
            "none — source is the tax statute cited in the evidence register",
        )
    return (
        "No separate calculation is recorded for this key; the scenario stores the number directly.",
        "none — not derived from other keys in this file",
    )


def _register_sentence(entry: Optional[Mapping[str, Any]]) -> str:
    if not entry:
        return ""
    source = str(entry.get("source") or "").strip()
    tier = str(entry.get("tier") or "unspecified")
    as_of = str(entry.get("as_of") or "undated")
    note = str(entry.get("note") or "").strip()
    text = (
        f"Evidence register `{entry.get('key')}` (tier **{tier}**, as of {as_of}). "
        f"Where it came from: {source}."
    )
    if note:
        text += f" Register note: {note}"
    return text


@lru_cache(maxsize=1)
def _power_curve_store() -> Mapping[str, Any]:
    if not _CURVES_PATH.is_file():
        return {}
    raw = yaml.safe_load(_CURVES_PATH.read_text(encoding="utf-8")) or {}
    return raw if isinstance(raw, Mapping) else {}


@lru_cache(maxsize=1)
def _grid_poi_store() -> Mapping[str, Any]:
    if not _POI_PATH.is_file():
        return {}
    raw = yaml.safe_load(_POI_PATH.read_text(encoding="utf-8")) or {}
    return raw if isinstance(raw, Mapping) else {}


def _resolve_curve_key(
    path: str, value: Any, config: Mapping[str, Any]
) -> Optional[str]:
    store = _power_curve_store()
    candidates: List[str] = []
    if path in _CURVE_PATHS and value not in (None, ""):
        candidates.append(str(value).strip())
    curve_key = _lookup(config, "resource.power_curve.curve_key")
    if curve_key:
        candidates.append(str(curve_key).strip())
    model = _lookup(config, "turbine.model")
    if model:
        candidates.append(str(model).strip())
    for key in candidates:
        if key in store and isinstance(store.get(key), Mapping):
            return key
        for store_key, block in store.items():
            if not isinstance(block, Mapping):
                continue
            labels = {
                str(store_key),
                str(block.get("model") or ""),
                f"{block.get('manufacturer') or ''} {block.get('model') or ''}".strip(),
            }
            if key in labels:
                return str(store_key)
    return None


def _power_curve_sentence(path: str, value: Any, config: Mapping[str, Any]) -> str:
    if path not in _CURVE_PATHS and not path.startswith("resource.power_curve."):
        return ""
    key = _resolve_curve_key(path, value, config)
    bits: List[str] = []
    if key:
        block = _power_curve_store().get(key) or {}
        bits.append(
            f"Power-curve store `wind_resource/config/power_curves.yaml` key `{key}`: "
            f"{block.get('manufacturer') or ''} {block.get('model') or key} "
            f"({block.get('rated_capacity_kw')} kW)."
        )
        if block.get("external_only"):
            ext_meta = [
                f"{name}={block[name]}"
                for name in (
                    "external_only",
                    "handling_id",
                    "certificate",
                    "air_density_kgm3",
                )
                if block.get(name) is not None
            ]
            bits.append("External-only curve metadata: " + "; ".join(ext_meta) + ".")
        elif block.get("air_density_kgm3") is not None:
            bits.append(
                f"Reference air density: {block.get('air_density_kgm3')} kg/m³."
            )
        prov = block.get("provenance")
        if isinstance(prov, Mapping) and prov:
            bits.append(
                "Store provenance: "
                + "; ".join(f"{name}={prov[name]}" for name in sorted(prov))
                + "."
            )
    curve = _lookup(config, "resource.power_curve")
    if isinstance(curve, Mapping):
        for name in ("source_id", "source_type", "certificate_ref", "iec_standard"):
            if curve.get(name) not in (None, ""):
                bits.append(
                    f"Scenario `resource.power_curve.{name}` = {curve.get(name)}."
                )
    return " ".join(bits)


def _grid_poi_sentence(path: str, value: Any, config: Mapping[str, Any]) -> str:
    if path != "project.grid_poi" and not path.startswith("grid."):
        return ""
    bits: List[str] = []
    if path == "project.grid_poi":
        catalog = _grid_poi_store()
        provenance = (
            catalog.get("provenance")
            if isinstance(catalog.get("provenance"), Mapping)
            else {}
        )
        label = str(value or "").strip()
        norm_label = re.sub(r"\s+", "", label).lower()
        match: Optional[Mapping[str, Any]] = None
        for item in catalog.get("substations") or []:
            if not isinstance(item, Mapping):
                continue
            item_label = str(item.get("label") or "")
            if re.sub(r"\s+", "", item_label).lower() == norm_label:
                match = item
                break
        bits.append("Grid POI catalog `config/sri_lanka_grid_poi_catalog.yaml`.")
        if match:
            source_key = str(match.get("source") or "")
            source_block = (
                provenance.get(source_key) if isinstance(provenance, Mapping) else None
            )
            bits.append(
                f"Catalog key `{match.get('key')}` — {match.get('label')} "
                f"({match.get('voltage_kv')} kV)."
            )
            if match.get("technical_note"):
                bits.append(f"Technical note: {match.get('technical_note')}.")
            fault = match.get("fault_current_ka")
            if fault is None:
                fault = match.get("fault_ka_33kv")
            if fault not in (None, ""):
                bits.append(f"Ifault {fault} kA.")
            if match.get("latitude") or match.get("longitude"):
                bits.append(
                    f"Coordinates {match.get('latitude')}, {match.get('longitude')}."
                )
            if isinstance(source_block, Mapping):
                if source_block.get("source"):
                    bits.append(f"Catalog source: {source_block.get('source')}.")
                if source_block.get("mirror"):
                    bits.append(f"RAG mirror: {source_block.get('mirror')}.")
        else:
            bits.append(
                f"Label `{label}` is not in the catalog; treat as a user-entered POI."
            )
    artifact = _lookup(config, "grid.screening_artifact")
    screen_cfg = _lookup(config, "grid.interconnection_config")
    if artifact:
        bits.append(f"Grid screening artifact `{artifact}`.")
    if screen_cfg:
        bits.append(f"Screening config `{screen_cfg}`.")
    return " ".join(bits)


def _aep_sentence(path: str, config: Mapping[str, Any]) -> str:
    if path not in _AEP_PATHS:
        return ""
    bits: List[str] = []
    summary = _lookup(config, "resource.aep_summary_path") or config.get(
        "aep_summary_path"
    )
    if summary:
        bits.append(f"AEP summary `{summary}`.")
    source_id = _lookup(config, "resource.power_curve.source_id") or _lookup(
        config, "resource.wind.source_id"
    )
    curve_key = _lookup(config, "resource.power_curve.curve_key")
    if source_id:
        bits.append(f"AEP source_id `{source_id}`.")
    if curve_key:
        bits.append(f"Power-curve key `{curve_key}`.")
    data_source = _lookup(config, "wind_resource.data_source")
    data_years = _lookup(config, "wind_resource.data_years")
    if data_source:
        years = f" ({data_years})" if data_years else ""
        bits.append(f"Wind resource basis: {data_source}{years}.")
    return " ".join(bits)


def _parent_source_sentence(path: str, config: Mapping[str, Any]) -> str:
    if "." not in path:
        return ""
    parent = _lookup(config, path.rsplit(".", 1)[0])
    if not isinstance(parent, Mapping):
        return ""
    bits = []
    for name in (
        "source_id",
        "source_type",
        "certificate_ref",
        "data_source",
        "data_years",
    ):
        if path.endswith("." + name):
            continue
        if parent.get(name) not in (None, ""):
            bits.append(f"Sibling `{name}` = {parent.get(name)}.")
    return " ".join(bits)


def _source_trace(
    path: str,
    value: Any,
    config: Mapping[str, Any],
    *,
    file_comment: Optional[str],
) -> str:
    """Cite the concrete files and notes that locate this number."""
    parts = [
        _register_sentence(evidence_register_entry(config, path)),
        _power_curve_sentence(path, value, config),
        _grid_poi_sentence(path, value, config),
        _aep_sentence(path, config),
        _parent_source_sentence(path, config),
    ]
    if file_comment:
        parts.append(f"Scenario file note: {file_comment}")
    text = " ".join(part for part in parts if part)
    if text:
        return text
    return (
        f"Stored in this scenario file at `{path}`. "
        "No evidence-register row, catalog entry, or inline YAML note names a further source."
    )


def provenance_for_field(
    path: str,
    value_class: str,
    value: Any,
    config: Mapping[str, Any],
    *,
    file_is_screening: bool,
    file_comment: Optional[str] = None,
) -> str:
    """How the value was chosen and whether it chains off other YAML inputs."""
    formula, primaries = calculation_trace(path, value, config)
    sources = _source_trace(path, value, config, file_comment=file_comment)
    entry = evidence_register_entry(config, path)
    if value_class == "real":
        return (
            "**Primary scenario input** — stored directly on this key. "
            f"{sources} Calculation: {formula} Primary numbers: {primaries}."
        )
    if value_class == "synthetic":
        why = []
        if isinstance(value, str) and _PLACEHOLDER.search(value):
            why.append(
                f"the stored text matches a placeholder marker ({_fmt_num(value)})"
            )
        if entry and str(entry.get("tier")) == "placeholder":
            why.append("the evidence register tier is placeholder")
        if file_is_screening and not entry:
            why.append(
                "the scenario file is marked screening/placeholder and this key has no evidence-register row"
            )
        if file_comment and _PLACEHOLDER.search(file_comment):
            why.append(f"the YAML comment says: {file_comment}")
        if "register" in path or "synthetic" in path.lower():
            why.append(
                "the path names a synthetic evidence package rather than a signed contract"
            )
        because = (
            "; ".join(why)
            if why
            else "intake labelled it synthetic pending a contracted source"
        )
        return (
            f"**Synthetic / placeholder** — marked synthetic because {because}. "
            f"{sources} Calculation: {formula} Primary numbers: {primaries}."
        )

    if isinstance(value, Mapping):
        return (
            "**Nested block** — not a single scalar; expand child rows to edit leaves."
        )
    if isinstance(value, list):
        return "**List / table** — not one number; edit in YAML or child rows if listed separately."
    return (
        f"**Calculated / reconciled** — {sources} Calculation: {formula} "
        f"Primary numbers: {primaries}."
    )


__all__ = [
    "explain_yaml_field",
    "provenance_for_field",
    "value_in_plain_units",
    "yaml_inline_comment",
]
