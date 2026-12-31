"""Customer-facing wizard input model — the form → scenario bridge.

``WindFarmInputs`` is the friendly, validated surface a multi-step wizard
submits. ``to_scenario_config()`` loads a committed base scenario variant and
deep-merges the mapped form fields into it, producing a full v14 scenario dict
that the service seam (``app.services.run_finance_case``) runs.

This is a **mapping** layer only — it contains no finance logic (Dolphin). It
maps friendly field names onto the canonical scenario paths and inherits
everything else from the chosen base variant (CCCDIR: the variant→path table is
the single source, no scattered scenario paths).

Note: the synchronous path keeps the base variant's frozen ``aep_summary`` — the
form's capacity/CF edits tweak the finance inputs but do not re-derive AEP. Use
the asynchronous live-ERA5 path (roadmap Sprint 2) when AEP must be recomputed.
"""

from __future__ import annotations

import copy
import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple, Union

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from analytics.jurisdiction_packs.scenario_binding import (
    load_scenario_binding_registry,
)
from analytics.jurisdiction_packs.schema import load_registered_pack
from analytics.scenario_loader import load_scenario_config
from app.api.config import load_serving_security_limits
from app.api.scenario_access import may_use_committed_scenarios
from constants import HOURS_PER_YEAR, MWH_TO_GWH
from finance.cashflow_v14_params import with_project_life
from finance.cashflow_v14_tax import SRI_LANKA_JURISDICTION_NAMES

#: Repo root, resolved relative to this file (app/models/inputs.py → parents[2]).
_REPO_ROOT = Path(__file__).resolve().parents[2]

#: Which committed scenarios the form offers is project data, not code (#1759, #2698). It is
#: read from this repository-relative file.
BASE_SCENARIOS_CONFIG = Path("conf") / "web_base_scenarios.yaml"

#: Multi-technology & South Asia jurisdiction presets (#3016).
SOUTH_ASIA_PRESETS_CONFIG = Path("config") / "web" / "south_asia_presets.yaml"
_SOUTH_ASIA_PRESETS_SCHEMA_ID = "dutchbay.web_south_asia_presets.v1"

ProjectTechnology = Literal["wind", "solar", "bess", "mini_hydro", "hybrid"]
SouthAsiaJurisdiction = Literal["LK", "IN", "BD", "PK", "NP", "BT", "MV"]

_WIND_TECH_FIELDS = frozenset({"num_turbines", "hub_height_m"})
_SOLAR_TECH_FIELDS = frozenset(
    {"solar_capacity_mw", "solar_capacity_factor", "solar_dc_ac_ratio"}
)
_BESS_TECH_FIELDS = frozenset({"bess_power_mw", "bess_energy_mwh"})
_HYDRO_TECH_FIELDS = frozenset(
    {"hydro_gross_head_m", "hydro_design_flow_m3s", "hydro_efficiency"}
)
_ALLOWED_FIELDS_BY_TECH: Dict[str, frozenset[str]] = {
    "wind": _WIND_TECH_FIELDS,
    "solar": _SOLAR_TECH_FIELDS,
    "bess": _BESS_TECH_FIELDS,
    "mini_hydro": _HYDRO_TECH_FIELDS,
    "hybrid": _WIND_TECH_FIELDS | _SOLAR_TECH_FIELDS | _BESS_TECH_FIELDS,
}
_ALL_TECH_SPECIFIC_FIELDS = (
    _WIND_TECH_FIELDS | _SOLAR_TECH_FIELDS | _BESS_TECH_FIELDS | _HYDRO_TECH_FIELDS
)

#: Where the scenario holds each form field. The form is filled from these paths and
#: :meth:`WindFarmInputs.to_overrides` writes back to them, so a form that is submitted
#: unchanged gives the scenario's own result.
_FORM_FIELD_PATHS: Dict[str, Tuple[str, str]] = {
    "site_name": ("project", "name"),
    "location": ("project", "location"),
    "capacity_mw": ("project", "capacity_mw"),
    "capacity_factor": ("project", "capacity_factor"),
    "project_life_years": ("project", "life_years"),
    "cod_year": ("project", "cod_year"),
    "num_turbines": ("turbine", "n_turbines"),
    "hub_height_m": ("turbine", "hub_height_m"),
    "ppa_price_lkr_per_kwh": ("tariff", "lkr_per_kwh"),
    "ppa_term_years": ("tariff", "ppa_term_years"),
    "capex_total_usd": ("capex", "usd_total"),
    "opex_annual_usd": ("opex", "usd_per_year"),
    "fx_start_lkr_per_usd": ("fx", "start_lkr_per_usd"),
}

#: Optional overrides. The form shows them empty, and an empty one keeps the scenario's own.
_OVERRIDE_FIELD_PATHS: Dict[str, Tuple[str, str]] = {
    "debt_ratio": ("Financing_Terms", "debt_ratio"),
    "target_dscr": ("Financing_Terms", "target_dscr"),
}

_NO_HYDRO_SCENARIO = (
    "mini hydro needs a mini hydro base scenario; the costs and energy of another "
    "technology cannot stand in for one"
)

#: Words, not figures: they name the project and are not expected to move the result.
_TEXT_FIELDS = frozenset({"site_name", "location"})


class _UniqueYamlLoader(yaml.SafeLoader):
    """YAML SafeLoader rejecting duplicate mapping keys."""


def _construct_unique_yaml_mapping(
    loader: _UniqueYamlLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> Dict[Any, Any]:
    mapping: Dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in presets config: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueYamlLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_yaml_mapping,
)


def _is_bool_scalar(value: Any) -> bool:
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _reject_boolean_value(value: Any) -> Any:
    if _is_bool_scalar(value):
        raise ValueError("boolean value is not a valid physical quantity")
    return value


def _require_finite_float(
    value: Optional[float], info: ValidationInfo
) -> Optional[float]:
    if value is not None and not math.isfinite(value):
        raise ValueError(f"{info.field_name} must be finite")
    return value


@lru_cache(maxsize=4)
def _cached_south_asia_presets(config_path: str) -> Dict[str, Any]:
    target = Path(config_path)
    if target.is_symlink() or not target.is_file():
        raise ValueError(f"presets config must be a regular non-symlink file: {target}")
    loaded = yaml.load(
        target.read_text(encoding="utf-8"), Loader=_UniqueYamlLoader
    )  # nosec B506
    if not isinstance(loaded, dict):
        raise ValueError(f"{target} must decode to a mapping")
    if loaded.get("schema_id") != _SOUTH_ASIA_PRESETS_SCHEMA_ID:
        raise ValueError(
            f"{target} must declare schema_id={_SOUTH_ASIA_PRESETS_SCHEMA_ID!r}"
        )
    return loaded


def load_south_asia_presets(repo_root: Optional[Path] = None) -> Dict[str, Any]:
    """Load the config-first South Asia country and multi-technology preset catalog."""
    root = repo_root if repo_root is not None else _REPO_ROOT
    return copy.deepcopy(
        _cached_south_asia_presets(str(root / SOUTH_ASIA_PRESETS_CONFIG))
    )


def resolve_jurisdiction_pack_metadata(
    jurisdiction: str,
    *,
    fallback_currency: str = "",
    fallback_label: str = "",
    fallback_disclosure: str = "",
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Discover whether ``jurisdiction`` binds a committed statutory jurisdiction pack."""
    unbound: Dict[str, Any] = {
        "pack_bound": False,
        "proxy_tax_regime_active": True,
        "pack_status": "screening_preset",
        "pack_id": None,
        "pack_version": None,
        "jurisdiction_code": jurisdiction,
        "jurisdiction_name": fallback_label or jurisdiction,
        "functional_currency": fallback_currency,
        "bankable": False,
        "release_authorized": False,
        "statute_summary": None,
        "direct_tax_corporate_rate": None,
        "status_badge": f"Screening Proxy ({jurisdiction} — Statutory Pack Pending)",
        "disclosure": fallback_disclosure,
    }
    try:
        if repo_root is None:
            registry = load_scenario_binding_registry()
            packs_root: Optional[Path] = None
        else:
            bindings_path = repo_root / "conf" / "jurisdiction_scenario_bindings.yaml"
            if not bindings_path.is_file():
                return unbound
            registry = load_scenario_binding_registry(bindings_path)
            packs_root = repo_root / "conf" / "jurisdiction_packs"
        entry = registry.entry_for(jurisdiction)
        if entry is None:
            return unbound
        pack = load_registered_pack(
            entry.jurisdiction_code, entry.pack_version, root=packs_root
        )
    except (FileNotFoundError, ValueError):
        return unbound

    if pack.pack_id != entry.pack_id or pack.status.value == "unsupported":
        return unbound

    cit_param = next(
        (p for p in pack.parameters if p.scenario_key == "tax.corporate_tax_rate"),
        None,
    )
    direct_cit: Optional[float] = (
        float(cit_param.value)
        if cit_param is not None and not isinstance(cit_param.value, bool)
        else None
    )
    statute_summary: Optional[str] = None
    if cit_param is not None and cit_param.sources:
        src = cit_param.sources[0]
        statute_summary = (
            f"{src.instrument} ({src.clause})" if src.clause else str(src.instrument)
        )
    reliance_tag = "Bankable" if pack.bankable else "Non-Bankable"
    functional_currency = pack.functional_currency or fallback_currency
    return {
        "pack_bound": True,
        "proxy_tax_regime_active": False,
        "pack_status": "live_jurisdiction_pack",
        "pack_id": pack.pack_id,
        "pack_version": pack.version,
        "jurisdiction_code": pack.jurisdiction_code,
        "jurisdiction_name": pack.jurisdiction_name,
        "functional_currency": functional_currency,
        "bankable": bool(pack.bankable),
        "release_authorized": bool(pack.release_authorized),
        "statute_summary": statute_summary,
        "direct_tax_corporate_rate": direct_cit,
        "status_badge": (
            f"Statutory Screening Pack ({pack.jurisdiction_code} v{pack.version} "
            f"— {functional_currency}, {reliance_tag})"
        ),
        "disclosure": (
            f"Bound to committed {pack.jurisdiction_name} statutory pack "
            f"({pack.pack_id} v{pack.version}, currency {functional_currency}; "
            f"{statute_summary or 'statutory direct tax resolved live'}); "
            f"bankable={str(pack.bankable).lower()}, "
            f"release_authorized={str(pack.release_authorized).lower()} — active "
            "HOLDs still prohibit lender reliance."
        ),
    }


def south_asia_countries(repo_root: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Return South Asia jurisdictions enriched with live jurisdiction-pack bindings."""
    countries = load_south_asia_presets(repo_root).get("countries")
    if not isinstance(countries, dict) or not countries:
        raise ValueError("south_asia_presets.yaml must declare 'countries'")
    enriched: Dict[str, Dict[str, Any]] = {}
    for code, raw in countries.items():
        code_str = str(code)
        item = dict(raw)
        meta = resolve_jurisdiction_pack_metadata(
            code_str,
            fallback_currency=str(item.get("currency_code") or ""),
            fallback_label=str(item.get("label") or code_str),
            fallback_disclosure=str(item.get("disclosure") or ""),
            repo_root=repo_root,
        )
        item.update(meta)
        if meta["direct_tax_corporate_rate"] is not None:
            item["default_corporate_tax_rate"] = meta["direct_tax_corporate_rate"]
        enriched[code_str] = item
    return enriched


def technology_catalog(repo_root: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Return configured project technologies keyed by canonical selector slug."""
    techs = load_south_asia_presets(repo_root).get("technologies")
    if not isinstance(techs, dict) or not techs:
        raise ValueError("south_asia_presets.yaml must declare 'technologies'")
    return {str(k): dict(v) for k, v in techs.items()}


def hydro_capacity_mw(
    gross_head_m: float,
    flow_m3s: float,
    *,
    efficiency: float,
    head_loss: float,
    repo_root: Optional[Path] = None,
) -> float:
    """Hydraulic power in MW: efficiency x density x gravity x net head x flow."""
    physics = load_south_asia_presets(repo_root)["hydro_defaults"]
    net_head = float(gross_head_m) * (1.0 - float(head_loss))
    return (
        float(efficiency)
        * float(physics["water_density_kg_m3"])
        * float(physics["gravity_m_s2"])
        * net_head
        * float(flow_m3s)
    ) / float(physics["watts_per_mw"])


@lru_cache(maxsize=None)
def _raw_scenario_header(path: Path) -> Dict[str, Any]:
    """Read raw YAML scenario metadata without executing heavy resource/wake validators."""
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


class NoOwnScenarioError(ValueError):
    """The country has no offered scenario of its own for the technology."""


def default_variant_for(
    technology: str,
    jurisdiction: str = "LK",
    repo_root: Optional[Path] = None,
) -> str:
    """The scenario that opens first for one country and technology, always its own.

    Raises:
        NoOwnScenarioError: the country has no such scenario. Another country's scenario
            never stands in for it.
        ValueError: the country or the technology is unknown.
    """
    countries = south_asia_countries(repo_root)
    if jurisdiction not in countries:
        raise ValueError(
            f"unknown jurisdiction {jurisdiction!r}; use one of {list(countries)}"
        )
    techs = technology_catalog(repo_root)
    if technology not in techs:
        raise ValueError(f"unknown technology {technology!r}; use one of {list(techs)}")

    own = [
        variant
        for variant in variant_scenario_paths(repo_root)
        if scenario_jurisdiction(variant, repo_root) == jurisdiction
        and infer_technology_for_variant(variant, repo_root) == technology
    ]
    chosen = (countries[jurisdiction].get("default_scenario_by_technology") or {}).get(
        technology
    )
    if chosen is not None and may_use_committed_scenarios():
        if chosen not in own:
            raise ValueError(
                f"preset variant {chosen!r} is not an offered {technology} scenario of "
                f"{countries[jurisdiction]['label']}"
            )
        return str(chosen)
    for preferred in ("lendercase", "basecase"):
        if preferred in own:
            return preferred
    if own:
        return own[0]
    raise NoOwnScenarioError(
        f"{countries[jurisdiction]['label']} has no {technology} scenario of its own yet. "
        "Begin a new one in the web wizard; no other country's scenario is used instead."
    )


def scenario_jurisdiction(
    variant: str, repo_root: Optional[Path] = None
) -> Optional[str]:
    """The country code of an offered scenario, from its own ``project.jurisdiction``."""
    root = repo_root if repo_root is not None else _REPO_ROOT
    header = _raw_scenario_header(root / variant_scenario_paths(root)[variant])
    declared = (header.get("project") or {}).get("jurisdiction")
    if not isinstance(declared, str):
        return None
    bindings = root / "conf" / "jurisdiction_scenario_bindings.yaml"
    entry = load_scenario_binding_registry(
        bindings if repo_root is not None and bindings.is_file() else None
    ).entry_for(declared)
    return entry.jurisdiction_code if entry is not None else None


def infer_technology_for_variant(
    variant: str, repo_root: Optional[Path] = None
) -> ProjectTechnology:
    """Infer the display technology selector for a committed scenario variant."""
    root = repo_root if repo_root is not None else _REPO_ROOT
    scenario = _raw_scenario_header(root / variant_scenario_paths(root)[variant])
    techs = (scenario.get("generation") or {}).get("technologies")
    if isinstance(techs, dict) and techs:
        types = {
            str((blk or {}).get("type") or name).lower()
            for name, blk in techs.items()
            if isinstance(blk, dict)
        }
        has_bess = any("bess" in t for t in types)
        has_solar = any("solar" in t for t in types)
        has_wind = any("wind" in t for t in types)
        has_hydro = any("hydro" in t for t in types)
        active_count = sum((has_bess, has_solar, has_wind, has_hydro))
        if active_count > 1:
            return "hybrid"
        if has_bess:
            return "bess"
        if has_solar:
            return "solar"
        if has_hydro:
            return "mini_hydro"
        if has_wind:
            return "wind"
    return "wind"


def variant_scenario_paths(repo_root: Optional[Path] = None) -> Dict[str, str]:
    """Return the variant → repository-relative base scenario map from the conf file.

    Empty for a web request of an account that does not own the committed scenarios: for it
    they do not exist (:mod:`app.api.scenario_access`).

    Raises:
        FileNotFoundError: the conf file is missing.
        ValueError: the file has no ``variants`` mapping of names to scenario paths.
    """
    root = repo_root if repo_root is not None else _REPO_ROOT
    path = root / BASE_SCENARIOS_CONFIG
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    variants = loaded.get("variants") if isinstance(loaded, dict) else None
    if not isinstance(variants, dict) or not variants:
        raise ValueError(f"{path} must declare a 'variants' mapping")
    for name, scenario in variants.items():
        if not isinstance(scenario, str) or not scenario:
            raise ValueError(f"{path}: variants.{name} must be a scenario path")
    if not may_use_committed_scenarios():
        return {}
    return {str(k): str(v) for k, v in variants.items()}


def _unknown_scenario(name: str, offered: Mapping[str, str]) -> str:
    if not offered:
        return f"unknown scenario {name!r}; begin a new one in the web wizard"
    return f"unknown scenario {name!r}; use one of {list(offered)}"


@lru_cache(maxsize=None)
def _committed_scenario(path: Path) -> Dict[str, Any]:
    return dict(load_scenario_config(str(path)))


def scenario_form_values(
    variant: str, repo_root: Optional[Path] = None
) -> Dict[str, Any]:
    """The chosen scenario's own value for each form field that it holds.

    A field that the scenario does not hold, or holds as zero because it does not apply to
    it (the energy tariff of a battery paid for capacity), is left out.
    """
    root = repo_root if repo_root is not None else _REPO_ROOT
    scenario = _committed_scenario(root / variant_scenario_paths(root)[variant])
    values: Dict[str, Any] = {}
    for field, (block, key) in _FORM_FIELD_PATHS.items():
        section = scenario.get(block)
        value = section.get(key) if isinstance(section, dict) else None
        if value or (value == 0 and field == "opex_annual_usd"):
            values[field] = value
    return values


def base_scenario_label(variant: str, repo_root: Optional[Path] = None) -> str:
    """The name that the form shows for one offered scenario, from the scenario itself."""
    root = repo_root if repo_root is not None else _REPO_ROOT
    stem = Path(variant_scenario_paths(root)[variant]).stem
    return f"{scenario_form_values(variant, root)['site_name']} ({stem})"


def scenario_labels(repo_root: Optional[Path] = None) -> Dict[str, str]:
    """The name that the form shows for each offered scenario, from the scenario itself."""
    root = repo_root if repo_root is not None else _REPO_ROOT
    return {
        variant: base_scenario_label(variant, root)
        for variant in variant_scenario_paths(root)
    }


def variants_with_parameter_ranges(repo_root: Optional[Path] = None) -> List[str]:
    """The offered scenarios that declare ``monte_carlo.parameters`` as a list."""
    root = repo_root if repo_root is not None else _REPO_ROOT
    found = []
    for variant, path in variant_scenario_paths(root).items():
        block = _committed_scenario(root / path).get("monte_carlo")
        ranges = block.get("parameters") if isinstance(block, dict) else None
        if isinstance(ranges, list) and ranges:
            found.append(variant)
    return found


def _deep_merge(base: Dict[str, Any], overrides: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge ``overrides`` into a copy of ``base`` (overrides win).

    Generic nested-dict merge mirroring the engine's override semantics: nested
    dicts recurse; scalars and lists are replaced. Not finance logic.
    """
    out: Dict[str, Any] = dict(base)
    for key, value in overrides.items():
        existing = out.get(key)
        if isinstance(value, dict) and isinstance(existing, dict):
            out[key] = _deep_merge(existing, value)
        else:
            out[key] = value
    return out


class WindFarmInputs(BaseModel):
    """One multi-step wizard submission, validated and mapped to a v14 scenario.

    Only the fields a client edits are exposed; everything else is inherited from
    the chosen ``scenario_variant`` base. Validation mirrors the engine's physical
    constraints (capacity > 0, capacity factor in (0, 1], life 1–60 years, …).
    Unknown fields are rejected (CESSPIT).
    """

    model_config = ConfigDict(extra="forbid")

    #: Required: no scenario stands in for another (#2698).
    scenario_variant: str = Field(
        ...,
        description="The committed scenario to start from, by its name in "
        "conf/web_base_scenarios.yaml.",
    )

    # Site / project
    site_name: str = Field(..., min_length=1)
    location: Optional[str] = None
    # Optional on the model so the ASYNC live-ERA5 wind path (#1023) may OMIT them:
    # there capacity is DERIVED from num_turbines × turbine nameplate and the capacity
    # factor from the selected p_level export, then overwritten by the screening seam
    # (#997). The SYNC wizard still REQUIRES both — enforced at the route
    # (app.web.routes._inputs_from_form), never weakened here. When supplied they keep
    # the engine's physical constraints (capacity > 0, capacity factor in (0, 1]).
    capacity_mw: Optional[float] = Field(default=None, gt=0)
    capacity_factor: Optional[float] = Field(default=None, gt=0, le=1)
    project_life_years: int = Field(..., ge=1, le=60)
    cod_year: Optional[int] = Field(None, ge=2000, le=2100)
    num_turbines: Optional[int] = Field(None, gt=0)
    hub_height_m: Optional[float] = Field(None, gt=0)

    # Commercial / finance
    # Left out only for a scenario that has none, such as a battery paid for capacity.
    ppa_price_lkr_per_kwh: Optional[float] = Field(default=None, gt=0)
    ppa_term_years: Optional[int] = Field(default=None, ge=1, le=40)
    capex_total_usd: float = Field(..., gt=0)
    opex_annual_usd: float = Field(..., ge=0)
    fx_start_lkr_per_usd: float = Field(..., gt=0)

    # Optional debt knobs (inherited from the variant when omitted)
    debt_ratio: Optional[float] = Field(None, ge=0, le=1)
    target_dscr: Optional[float] = Field(None, gt=0)

    @field_validator(
        "capacity_mw",
        "capacity_factor",
        "project_life_years",
        "cod_year",
        "num_turbines",
        "hub_height_m",
        "ppa_price_lkr_per_kwh",
        "ppa_term_years",
        "capex_total_usd",
        "opex_annual_usd",
        "fx_start_lkr_per_usd",
        "debt_ratio",
        "target_dscr",
        mode="before",
    )
    @classmethod
    def _reject_boolean_physical_scalars(cls, value: Any) -> Any:
        if isinstance(value, bool) or (
            type(value).__name__ in ("bool", "bool_")
            and type(value).__module__.startswith("numpy")
        ):
            raise ValueError("boolean value is not a valid physical quantity")
        return value

    @field_validator(
        "capacity_mw",
        "capacity_factor",
        "ppa_price_lkr_per_kwh",
        "capex_total_usd",
        "opex_annual_usd",
        "fx_start_lkr_per_usd",
        "debt_ratio",
        "target_dscr",
    )
    @classmethod
    def _require_finite_float_fields(
        cls, value: Optional[float], info: ValidationInfo
    ) -> Optional[float]:
        if value is not None and not math.isfinite(value):
            raise ValueError(f"{info.field_name} must be finite")
        return value

    @field_validator("num_turbines")
    @classmethod
    def _enforce_num_turbines_upper_bound(cls, value: Optional[int]) -> Optional[int]:
        if value is None:
            return None
        limits = load_serving_security_limits()
        if value > limits.max_num_turbines:
            raise ValueError(
                f"num_turbines ({value}) exceeds configured maximum "
                f"({limits.max_num_turbines})"
            )
        return value

    @field_validator("hub_height_m")
    @classmethod
    def _enforce_hub_height_upper_bound(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        if not math.isfinite(value):
            raise ValueError("hub_height_m must be finite")
        limits = load_serving_security_limits()
        if value > limits.max_hub_height_m:
            raise ValueError(
                f"hub_height_m ({value}) exceeds configured maximum "
                f"({limits.max_hub_height_m})"
            )
        return value

    @field_validator("scenario_variant")
    @classmethod
    def _known_scenario(cls, value: str) -> str:
        offered = variant_scenario_paths()
        if value not in offered:
            raise ValueError(_unknown_scenario(value, offered))
        return value

    @model_validator(mode="after")
    def _tariff_given_where_the_scenario_has_one(self) -> "WindFarmInputs":
        if self.ppa_price_lkr_per_kwh is None or self.ppa_term_years is None:
            held = scenario_form_values(self.scenario_variant)
            for field in ("ppa_price_lkr_per_kwh", "ppa_term_years"):
                if getattr(self, field) is None and field in held:
                    raise ValueError(
                        f"{field} is required: scenario {self.scenario_variant!r} has one"
                    )
        return self

    @model_validator(mode="after")
    def _no_figure_the_scenario_does_not_have(self) -> "WindFarmInputs":
        held = scenario_form_values(self.scenario_variant)
        absent = [
            field
            for field in _FORM_FIELD_PATHS
            if field not in _TEXT_FIELDS
            and field not in held
            and getattr(self, field) is not None
        ]
        if absent:
            raise ValueError(
                f"scenario {self.scenario_variant!r} has no {', '.join(absent)}: "
                "leave it out"
            )
        return self

    def edited_fields(self) -> Dict[str, Any]:
        """The figures that differ from the scenario's own, each with the scenario's value."""
        held = scenario_form_values(self.scenario_variant)
        scenario = _committed_scenario(self.base_scenario_path())
        for field, (block, key) in _OVERRIDE_FIELD_PATHS.items():
            held[field] = (scenario.get(block) or {}).get(key)
        return {
            field: held[field]
            for field in (*_FORM_FIELD_PATHS, *_OVERRIDE_FIELD_PATHS)
            if field not in _TEXT_FIELDS
            and getattr(self, field) is not None
            and getattr(self, field) != held[field]
        }

    def to_overrides(self) -> Dict[str, Any]:
        """Build the nested scenario-override dict from the set fields.

        When ``capacity_mw`` / ``capacity_factor`` are omitted (the async
        derive-authoritative path, #1023) the corresponding keys are LEFT OUT of the
        ``project`` dict — and ``turbine.total_capacity_mw`` is left out when
        ``capacity_mw`` is None — so the base scenario variant's value survives the
        deep-merge and (async) the screening export overwrites it. When BOTH are
        present the returned mapping is byte-identical to the pre-#1023 output.
        """
        project: Dict[str, Any] = {"name": self.site_name}
        if self.capacity_mw is not None:
            project["capacity_mw"] = self.capacity_mw
        if self.capacity_factor is not None:
            project["capacity_factor"] = self.capacity_factor
        project["life_years"] = self.project_life_years
        if self.location is not None:
            project["location"] = self.location
        if self.cod_year is not None:
            project["cod_year"] = self.cod_year

        turbine: Dict[str, Any] = {}
        if self.capacity_mw is not None:
            turbine["total_capacity_mw"] = self.capacity_mw
        if self.num_turbines is not None:
            turbine["n_turbines"] = self.num_turbines
        if self.hub_height_m is not None:
            turbine["hub_height_m"] = self.hub_height_m

        financing: Dict[str, Any] = {}
        if self.debt_ratio is not None:
            financing["debt_ratio"] = self.debt_ratio
        if self.target_dscr is not None:
            financing["target_dscr"] = self.target_dscr

        overrides: Dict[str, Any] = {
            "project": project,
            "turbine": turbine,
            "capex": {"usd_total": self.capex_total_usd},
            "opex": {"usd_per_year": self.opex_annual_usd},
            "tariff": {
                key: value
                for key, value in (
                    ("lkr_per_kwh", self.ppa_price_lkr_per_kwh),
                    ("ppa_term_years", self.ppa_term_years),
                )
                if value is not None
            },
            "fx": {"start_lkr_per_usd": self.fx_start_lkr_per_usd},
        }
        if financing:
            overrides["Financing_Terms"] = financing
        return overrides

    def base_scenario_path(self, repo_root: Optional[Path] = None) -> Path:
        """Resolve the committed base scenario file for this variant."""
        root = repo_root if repo_root is not None else _REPO_ROOT
        return root / variant_scenario_paths(root)[self.scenario_variant]

    def to_scenario_config(self, repo_root: Optional[Path] = None) -> Dict[str, Any]:
        """Load the base variant and merge the form fields → full scenario dict.

        The returned dict is a ready-to-run v14 scenario suitable for
        ``app.services.run_finance_case``.
        """
        base = dict(load_scenario_config(str(self.base_scenario_path(repo_root))))
        overrides = self.to_overrides()
        turbine, project = base.get("turbine") or {}, base.get("project") or {}
        if turbine.get("total_capacity_mw") != project.get("capacity_mw"):
            # The turbines are not the whole plant, or there are none: the form's capacity
            # is the plant's and belongs in ``project`` alone.
            overrides["turbine"].pop("total_capacity_mw", None)
        if not overrides["turbine"]:
            del overrides["turbine"]
        return with_project_life(_deep_merge(base, overrides), self.project_life_years)


class ProjectInputs(BaseModel):
    """Multi-technology & South Asia project-finance input model (#3016).

    Supports wind, solar PV, standalone BESS, screening-grade mini-hydro, and hybrid
    portfolios across South Asian jurisdictions (``LK`` active jurisdiction pack plus
    ``IN``/``BD``/``PK``/``NP``/``BT``/``MV`` explicitly marked screening presets).
    Omitted financial or project-level defaults inherit cleanly from the resolved
    committed base scenario so callers can supply either minimal tech parameters or
    full lender overrides without duplicating scenario YAML blocks.
    """

    model_config = ConfigDict(extra="forbid")

    technology: ProjectTechnology = "wind"
    jurisdiction: SouthAsiaJurisdiction = "LK"
    scenario_variant: str = ""

    # Site / project
    site_name: str = ""
    location: Optional[str] = None
    capacity_mw: Optional[float] = Field(default=None, gt=0)
    capacity_factor: Optional[float] = Field(default=None, gt=0, le=1)
    project_life_years: Optional[int] = Field(default=None, ge=1, le=60)
    cod_year: Optional[int] = Field(default=None, ge=2000, le=2100)

    # Wind parameters
    num_turbines: Optional[int] = Field(default=None, gt=0)
    hub_height_m: Optional[float] = Field(default=None, gt=0)

    # Solar PV parameters
    solar_capacity_mw: Optional[float] = Field(default=None, gt=0)
    solar_capacity_factor: Optional[float] = Field(default=None, gt=0, le=1)
    solar_dc_ac_ratio: Optional[float] = Field(default=None, gt=0)

    # BESS parameters
    bess_power_mw: Optional[float] = Field(default=None, gt=0)
    bess_energy_mwh: Optional[float] = Field(default=None, gt=0)

    # Mini-hydro hydraulic screening parameters
    hydro_gross_head_m: Optional[float] = Field(default=None, gt=0)
    hydro_design_flow_m3s: Optional[float] = Field(default=None, gt=0)
    hydro_efficiency: Optional[float] = Field(default=None, gt=0, le=1)

    # Commercial / finance
    ppa_price_lkr_per_kwh: Optional[float] = Field(default=None, gt=0)
    ppa_term_years: Optional[int] = Field(default=None, ge=1, le=40)
    capex_total_usd: Optional[float] = Field(default=None, gt=0)
    opex_annual_usd: Optional[float] = Field(default=None, ge=0)
    fx_start_lkr_per_usd: Optional[float] = Field(default=None, gt=0)

    # Optional debt & tax screening overrides
    debt_ratio: Optional[float] = Field(default=None, ge=0, le=1)
    target_dscr: Optional[float] = Field(default=None, gt=0)
    corporate_tax_rate: Optional[float] = Field(default=None, ge=0, le=1)

    @field_validator("scenario_variant", "site_name", mode="before")
    @classmethod
    def _coerce_none_to_empty_str(cls, value: Any) -> Any:
        return "" if value is None else value

    @field_validator(
        "capacity_mw",
        "capacity_factor",
        "project_life_years",
        "cod_year",
        "num_turbines",
        "hub_height_m",
        "solar_capacity_mw",
        "solar_capacity_factor",
        "solar_dc_ac_ratio",
        "bess_power_mw",
        "bess_energy_mwh",
        "hydro_gross_head_m",
        "hydro_design_flow_m3s",
        "hydro_efficiency",
        "ppa_price_lkr_per_kwh",
        "ppa_term_years",
        "capex_total_usd",
        "opex_annual_usd",
        "fx_start_lkr_per_usd",
        "debt_ratio",
        "target_dscr",
        "corporate_tax_rate",
        mode="before",
    )
    @classmethod
    def _reject_boolean_scalars(cls, value: Any) -> Any:
        return _reject_boolean_value(value)

    @field_validator(
        "capacity_mw",
        "capacity_factor",
        "hub_height_m",
        "solar_capacity_mw",
        "solar_capacity_factor",
        "solar_dc_ac_ratio",
        "bess_power_mw",
        "bess_energy_mwh",
        "hydro_gross_head_m",
        "hydro_design_flow_m3s",
        "hydro_efficiency",
        "ppa_price_lkr_per_kwh",
        "capex_total_usd",
        "opex_annual_usd",
        "fx_start_lkr_per_usd",
        "debt_ratio",
        "target_dscr",
        "corporate_tax_rate",
    )
    @classmethod
    def _require_finite_floats(
        cls, value: Optional[float], info: ValidationInfo
    ) -> Optional[float]:
        return _require_finite_float(value, info)

    @model_validator(mode="after")
    def _validate_and_resolve_defaults(self) -> "ProjectInputs":
        presets = load_south_asia_presets()
        bounds = presets["bounds"]
        limits = load_serving_security_limits()

        if "scenario_variant" in self.model_fields_set:
            if not self.scenario_variant.strip():
                raise ValueError("scenario_variant must not be blank when supplied")
            offered = variant_scenario_paths()
            if self.scenario_variant not in offered:
                raise ValueError(_unknown_scenario(self.scenario_variant, offered))
            country = scenario_jurisdiction(self.scenario_variant)
            if country is None:
                raise ValueError(
                    f"scenario {self.scenario_variant!r} does not state its country "
                    "in project.jurisdiction"
                )
            if "jurisdiction" not in self.model_fields_set:
                object.__setattr__(self, "jurisdiction", country)
            elif country != self.jurisdiction:
                raise ValueError(
                    f"scenario {self.scenario_variant!r} belongs to {country}, not to "
                    f"{self.jurisdiction}: one country's figures are not used for another"
                )
        else:
            object.__setattr__(
                self,
                "scenario_variant",
                default_variant_for(self.technology, self.jurisdiction),
            )

        if self.technology == "mini_hydro" and (
            infer_technology_for_variant(self.scenario_variant) != "mini_hydro"
        ):
            raise ValueError(_NO_HYDRO_SCENARIO)

        if "site_name" in self.model_fields_set and not self.site_name.strip():
            raise ValueError("site_name must not be blank when supplied")

        allowed = _ALLOWED_FIELDS_BY_TECH[self.technology]
        disallowed = [
            field
            for field in sorted(_ALL_TECH_SPECIFIC_FIELDS - allowed)
            if getattr(self, field) is not None
        ]
        if disallowed:
            raise ValueError(
                f"{', '.join(disallowed)} not valid for technology={self.technology!r}"
            )

        if (self.hydro_gross_head_m is None) != (self.hydro_design_flow_m3s is None):
            raise ValueError(
                "hydro_gross_head_m and hydro_design_flow_m3s must be supplied together"
            )

        if (
            self.num_turbines is not None
            and self.num_turbines > limits.max_num_turbines
        ):
            raise ValueError(
                f"num_turbines ({self.num_turbines}) exceeds configured maximum "
                f"({limits.max_num_turbines})"
            )
        if (
            self.hub_height_m is not None
            and self.hub_height_m > limits.max_hub_height_m
        ):
            raise ValueError(
                f"hub_height_m ({self.hub_height_m}) exceeds configured maximum "
                f"({limits.max_hub_height_m})"
            )
        if self.solar_dc_ac_ratio is not None and not (
            bounds["min_solar_dc_ac_ratio"]
            <= self.solar_dc_ac_ratio
            <= bounds["max_solar_dc_ac_ratio"]
        ):
            raise ValueError(
                f"solar_dc_ac_ratio ({self.solar_dc_ac_ratio}) must be within "
                f"[{bounds['min_solar_dc_ac_ratio']}, {bounds['max_solar_dc_ac_ratio']}]"
            )
        if self.bess_power_mw is not None and self.bess_energy_mwh is not None:
            duration_h = self.bess_energy_mwh / self.bess_power_mw
            if not (
                bounds["min_bess_duration_hours"]
                <= duration_h
                <= bounds["max_bess_duration_hours"]
            ):
                raise ValueError(
                    f"bess duration ({duration_h:.2f} h) must be within "
                    f"[{bounds['min_bess_duration_hours']}, "
                    f"{bounds['max_bess_duration_hours']}] hours"
                )
        if (
            self.hydro_gross_head_m is not None
            and self.hydro_gross_head_m > bounds["max_hydro_head_m"]
        ):
            raise ValueError(
                f"hydro_gross_head_m ({self.hydro_gross_head_m}) exceeds "
                f"configured maximum ({bounds['max_hydro_head_m']})"
            )
        if (
            self.hydro_design_flow_m3s is not None
            and self.hydro_design_flow_m3s > bounds["max_hydro_flow_m3s"]
        ):
            raise ValueError(
                f"hydro_design_flow_m3s ({self.hydro_design_flow_m3s}) exceeds "
                f"configured maximum ({bounds['max_hydro_flow_m3s']})"
            )
        if (
            self.corporate_tax_rate is not None
            and self.corporate_tax_rate > bounds["max_corporate_tax_rate"]
        ):
            raise ValueError(
                f"corporate_tax_rate ({self.corporate_tax_rate}) exceeds "
                f"configured maximum ({bounds['max_corporate_tax_rate']})"
            )

        held = scenario_form_values(self.scenario_variant)
        if not self.site_name.strip():
            object.__setattr__(self, "site_name", str(held["site_name"]))
        if self.project_life_years is None:
            object.__setattr__(
                self, "project_life_years", int(held["project_life_years"])
            )
        if self.capex_total_usd is None:
            object.__setattr__(self, "capex_total_usd", float(held["capex_total_usd"]))
        if self.opex_annual_usd is None:
            object.__setattr__(self, "opex_annual_usd", float(held["opex_annual_usd"]))
        if self.fx_start_lkr_per_usd is None:
            object.__setattr__(
                self, "fx_start_lkr_per_usd", float(held["fx_start_lkr_per_usd"])
            )
        if self.ppa_price_lkr_per_kwh is None and "ppa_price_lkr_per_kwh" in held:
            object.__setattr__(
                self, "ppa_price_lkr_per_kwh", float(held["ppa_price_lkr_per_kwh"])
            )
        if self.ppa_term_years is None and "ppa_term_years" in held:
            object.__setattr__(self, "ppa_term_years", int(held["ppa_term_years"]))
        if self.capacity_mw is None:
            derived = self._derive_capacity_mw()
            object.__setattr__(
                self,
                "capacity_mw",
                derived if derived is not None else float(held["capacity_mw"]),
            )
        if self.capacity_factor is None and "capacity_factor" in held:
            object.__setattr__(self, "capacity_factor", float(held["capacity_factor"]))
        return self

    def _derive_capacity_mw(self, repo_root: Optional[Path] = None) -> Optional[float]:
        """Derive headline MW from technology-specific inputs when set."""
        if self.technology == "solar" and self.solar_capacity_mw is not None:
            return float(self.solar_capacity_mw)
        if self.technology == "bess" and self.bess_power_mw is not None:
            return float(self.bess_power_mw)
        if (
            self.technology == "mini_hydro"
            and self.hydro_gross_head_m is not None
            and self.hydro_design_flow_m3s is not None
        ):
            hydro = load_south_asia_presets(repo_root)["hydro_defaults"]
            return hydro_capacity_mw(
                self.hydro_gross_head_m,
                self.hydro_design_flow_m3s,
                efficiency=(
                    self.hydro_efficiency
                    if self.hydro_efficiency is not None
                    else hydro["default_overall_efficiency"]
                ),
                head_loss=hydro["default_head_loss_fraction"],
                repo_root=repo_root,
            )
        if self.technology == "hybrid" and self.solar_capacity_mw is not None:
            scenario = _committed_scenario(self.base_scenario_path(repo_root))
            techs = (scenario.get("generation") or {}).get("technologies")
            if isinstance(techs, dict) and techs:
                non_solar_mw = sum(
                    float(blk["capacity_mw"])
                    for name, blk in techs.items()
                    if name != "solar"
                    and isinstance(blk, dict)
                    and str(blk.get("type", "")).lower() != "bess"
                    and blk.get("capacity_mw") is not None
                )
                return non_solar_mw + float(self.solar_capacity_mw)
        return None

    def screening_context(self, repo_root: Optional[Path] = None) -> Dict[str, Any]:
        """Return country/technology metadata and live jurisdiction-pack disclosure."""
        countries = south_asia_countries(repo_root)
        techs = technology_catalog(repo_root)
        country = countries[self.jurisdiction]
        tech = techs[self.technology]
        return {
            "jurisdiction": self.jurisdiction,
            "country_label": str(country["label"]),
            "currency_code": str(
                country["functional_currency"] or country["currency_code"]
            ),
            "functional_currency": str(
                country["functional_currency"] or country["currency_code"]
            ),
            "pack_bound": bool(country["pack_bound"]),
            "proxy_tax_regime_active": bool(country["proxy_tax_regime_active"]),
            "pack_status": str(country["pack_status"]),
            "pack_id": country["pack_id"],
            "pack_version": country["pack_version"],
            "bankable": bool(country["bankable"]),
            "release_authorized": bool(country["release_authorized"]),
            "statute_summary": country["statute_summary"],
            "status_badge": str(country["status_badge"]),
            "disclosure": str(country["disclosure"]),
            "technology": self.technology,
            "technology_label": str(tech["label"]),
            "scenario_variant": self.scenario_variant,
        }

    def base_scenario_path(self, repo_root: Optional[Path] = None) -> Path:
        """Resolve the committed base scenario file for this submission."""
        root = repo_root if repo_root is not None else _REPO_ROOT
        return root / variant_scenario_paths(root)[self.scenario_variant]

    def edited_fields(self, repo_root: Optional[Path] = None) -> Dict[str, Any]:
        """Return explicitly edited figures that must affect the calculation."""
        held = scenario_form_values(self.scenario_variant, repo_root=repo_root)
        scenario = _committed_scenario(self.base_scenario_path(repo_root))
        for field, (block, key) in _OVERRIDE_FIELD_PATHS.items():
            held[field] = (scenario.get(block) or {}).get(key)
        country = south_asia_countries(repo_root)[self.jurisdiction]
        held_cit = (
            country["direct_tax_corporate_rate"]
            if country["pack_bound"]
            and country.get("direct_tax_corporate_rate") is not None
            else (scenario.get("tax") or {}).get("corporate_tax_rate")
        )
        edits: Dict[str, Any] = {}
        for field in (*_FORM_FIELD_PATHS, *_OVERRIDE_FIELD_PATHS):
            if field in _TEXT_FIELDS or field not in self.model_fields_set:
                continue
            val = getattr(self, field)
            if val is not None and val != held.get(field):
                edits[field] = held.get(field)

        techs = (scenario.get("generation") or {}).get("technologies")
        solar_blk = techs.get("solar") if isinstance(techs, dict) else None
        bess_blk = (
            (techs.get("bess_unit") or techs.get("bess_1"))
            if isinstance(techs, dict)
            else None
        )
        bess_rev_model = (
            (bess_blk.get("revenue") or {}).get("model")
            if isinstance(bess_blk, dict) and isinstance(bess_blk.get("revenue"), dict)
            else None
        )
        tech_held: Dict[str, Any] = {
            "solar_capacity_mw": (
                solar_blk.get("capacity_mw") if isinstance(solar_blk, dict) else None
            ),
            "solar_capacity_factor": (
                solar_blk.get("capacity_factor")
                if isinstance(solar_blk, dict)
                else None
            ),
            "solar_dc_ac_ratio": (
                (scenario.get("resource") or {}).get("solar") or {}
            ).get("dc_ac_ratio"),
            "hydro_gross_head_m": None,
            "hydro_design_flow_m3s": None,
            "hydro_efficiency": None,
            "bess_power_mw": None,
            "bess_energy_mwh": None,
            "corporate_tax_rate": held_cit,
        }
        if isinstance(bess_blk, dict):
            power, energy = bess_blk.get("power_mw"), bess_blk.get("energy_mwh")
            tech_held.update(bess_power_mw=power, bess_energy_mwh=energy)
            if power and energy:
                # One of the two earns the revenue. The other is no edit of its own while it
                # keeps the scenario's value or follows the first at the same duration.
                if bess_rev_model == "energy_tariff":
                    follower = "bess_power_mw"
                    scaled = (self.bess_energy_mwh or energy) * power / energy
                else:
                    follower = "bess_energy_mwh"
                    scaled = (self.bess_power_mw or power) * energy / power
                given = getattr(self, follower)
                if given is not None and math.isclose(given, scaled):
                    tech_held[follower] = scaled
        for field, own in tech_held.items():
            value = getattr(self, field)
            if field not in self.model_fields_set or value is None:
                continue
            if own is None or not math.isclose(value, own):
                edits[field] = own
        return edits

    def to_overrides(self, repo_root: Optional[Path] = None) -> Dict[str, Any]:
        """Build canonical scenario overrides from validated multi-tech inputs."""
        held = scenario_form_values(self.scenario_variant, repo_root=repo_root)
        country = south_asia_countries(repo_root)[self.jurisdiction]
        project: Dict[str, Any] = {"name": self.site_name}
        if country["pack_bound"]:
            project["jurisdiction"] = self.jurisdiction
        derived_mw = self._derive_capacity_mw(repo_root=repo_root)
        effective_mw = (
            float(self.capacity_mw)
            if "capacity_mw" in self.model_fields_set
            and self.capacity_mw is not None
            and not (
                # The form sends the scenario's own capacity along with a head and flow.
                self.technology == "mini_hydro"
                and derived_mw is not None
                and self.capacity_mw == held.get("capacity_mw")
            )
            else (
                derived_mw
                if derived_mw is not None
                else (
                    float(held["capacity_mw"])
                    if "capacity_mw" in held
                    else self.capacity_mw
                )
            )
        )
        if effective_mw is not None:
            project["capacity_mw"] = effective_mw

        effective_cf: Optional[float] = (
            self.capacity_factor
            if "capacity_factor" in self.model_fields_set
            else held.get("capacity_factor")
        )
        if self.technology == "solar" and self.solar_capacity_factor is not None:
            effective_cf = float(self.solar_capacity_factor)
        if effective_cf is not None:
            project["capacity_factor"] = effective_cf
        if self.project_life_years is not None:
            project["life_years"] = self.project_life_years
        if self.location is not None:
            project["location"] = self.location
        if self.cod_year is not None:
            project["cod_year"] = self.cod_year

        turbine: Dict[str, Any] = {}
        if self.num_turbines is not None:
            turbine["n_turbines"] = self.num_turbines
        if self.hub_height_m is not None:
            turbine["hub_height_m"] = self.hub_height_m

        financing: Dict[str, Any] = {}
        if self.debt_ratio is not None:
            financing["debt_ratio"] = self.debt_ratio
        if self.target_dscr is not None:
            financing["target_dscr"] = self.target_dscr

        overrides: Dict[str, Any] = {
            "project": project,
            "capex": {"usd_total": self.capex_total_usd},
            "opex": {"usd_per_year": self.opex_annual_usd},
            "tariff": {
                key: value
                for key, value in (
                    ("lkr_per_kwh", self.ppa_price_lkr_per_kwh),
                    ("ppa_term_years", self.ppa_term_years),
                )
                if value is not None
            },
            "fx": {"start_lkr_per_usd": self.fx_start_lkr_per_usd},
        }
        if turbine:
            overrides["turbine"] = turbine
        if financing:
            overrides["Financing_Terms"] = financing
        if country["pack_bound"]:
            overrides["jurisdiction_pack"] = {
                "pack_id": country["pack_id"],
                "version": country["pack_version"],
                "jurisdiction_code": self.jurisdiction,
                "functional_currency": country["functional_currency"],
                "bankable": bool(country["bankable"]),
                "release_authorized": bool(country["release_authorized"]),
            }
        if self.corporate_tax_rate is not None:
            if country["pack_bound"]:
                overrides["tax"] = {
                    "corporate_tax_rate": self.corporate_tax_rate,
                    "pack_overrides": {
                        "tax.corporate_tax_rate": {
                            "value": self.corporate_tax_rate,
                            "provenance": "ProjectInputs explicit corporate_tax_rate override (#3029)",
                        }
                    },
                }
            else:
                overrides["tax"] = {"corporate_tax_rate": self.corporate_tax_rate}
        return overrides

    def to_scenario_config(self, repo_root: Optional[Path] = None) -> Dict[str, Any]:
        """Load the base scenario, apply overrides, and reconcile per-tech blocks."""
        base = dict(load_scenario_config(str(self.base_scenario_path(repo_root))))
        overrides = self.to_overrides(repo_root=repo_root)
        merged = _deep_merge(base, overrides)

        # Clear Sri-Lanka-only indirect-import-levy cascades when a live non-LK pack
        # binds the evaluation (finance/import_levies.py enforces require_sri_lanka_jurisdiction).
        declared_jur = (
            str((merged.get("project") or {}).get("jurisdiction") or "").strip().lower()
        )
        if declared_jur and declared_jur not in SRI_LANKA_JURISDICTION_NAMES:
            for key in [k for k in merged if str(k).lower() == "taxes_indirect"]:
                merged.pop(key, None)

        # Keep generation.technologies reconciled with project capacity/CF so
        # finance.cashflow_v14_production checks stay consistent across edits.
        gen = merged.get("generation")
        techs = gen.get("technologies") if isinstance(gen, dict) else None
        if isinstance(techs, dict) and techs:
            self._reconcile_generation_technologies(merged, techs)

        life = (
            self.project_life_years
            if self.project_life_years is not None
            else int(merged["project"]["life_years"])
        )
        return with_project_life(merged, life)

    def _reconcile_generation_technologies(
        self, merged: Dict[str, Any], techs: Dict[str, Any]
    ) -> None:
        proj = merged["project"]
        solar_blk = techs.get("solar") if isinstance(techs.get("solar"), dict) else None
        if solar_blk is not None:
            if self.solar_capacity_mw is not None:
                solar_blk["capacity_mw"] = float(self.solar_capacity_mw)
            elif (
                self.technology == "solar"
                and "capacity_mw" in self.model_fields_set
                and self.capacity_mw is not None
            ):
                solar_blk["capacity_mw"] = float(self.capacity_mw)
            if self.solar_capacity_factor is not None:
                solar_blk["capacity_factor"] = float(self.solar_capacity_factor)
            elif (
                self.technology == "solar"
                and "capacity_factor" in self.model_fields_set
                and self.capacity_factor is not None
            ):
                solar_blk["capacity_factor"] = float(self.capacity_factor)
            if (
                solar_blk.get("capacity_mw") is not None
                and solar_blk.get("capacity_factor") is not None
            ):
                solar_blk["aep_gwh"] = (
                    float(solar_blk["capacity_mw"])
                    * float(solar_blk["capacity_factor"])
                    * HOURS_PER_YEAR
                    * MWH_TO_GWH
                )
            if self.solar_dc_ac_ratio is not None:
                res_blk = merged.get("resource")
                solar_res = res_blk.get("solar") if isinstance(res_blk, dict) else None
                if isinstance(solar_res, dict):
                    solar_res["dc_ac_ratio"] = float(self.solar_dc_ac_ratio)
                    if solar_blk.get("capacity_mw") is not None:
                        solar_res["dc_capacity_mw"] = float(
                            solar_blk["capacity_mw"]
                        ) * float(self.solar_dc_ac_ratio)

        bess_key = (
            "bess_unit"
            if isinstance(techs.get("bess_unit"), dict)
            else ("bess_1" if isinstance(techs.get("bess_1"), dict) else None)
        )
        if bess_key is not None:
            bess_blk = techs[bess_key]
            if self.bess_power_mw is not None:
                bess_blk["power_mw"] = float(self.bess_power_mw)
            elif (
                self.technology == "bess"
                and "capacity_mw" in self.model_fields_set
                and self.capacity_mw is not None
            ):
                bess_blk["power_mw"] = float(self.capacity_mw)
            if self.bess_energy_mwh is not None:
                bess_blk["energy_mwh"] = float(self.bess_energy_mwh)
            if bess_blk.get("power_mw") and bess_blk.get("energy_mwh"):
                bess_blk["duration_h"] = float(bess_blk["energy_mwh"]) / float(
                    bess_blk["power_mw"]
                )

        if self.technology == "solar" and solar_blk is not None:
            proj["capacity_mw"] = float(solar_blk["capacity_mw"])
            proj["capacity_factor"] = float(solar_blk["capacity_factor"])
            self._sync_unpinned_expected_results(merged, proj)
            return

        if self.technology == "mini_hydro":
            hydro = [
                blk
                for blk in techs.values()
                if isinstance(blk, dict) and "hydro" in str(blk.get("type", "")).lower()
            ]
            if len(hydro) == 1 and any(
                hydro[0].get(key) != proj.get(key)
                for key in ("capacity_mw", "capacity_factor")
            ):
                hydro[0]["capacity_mw"] = float(proj["capacity_mw"])
                hydro[0]["capacity_factor"] = float(proj["capacity_factor"])
                hydro[0]["aep_gwh"] = (
                    hydro[0]["capacity_mw"]
                    * hydro[0]["capacity_factor"]
                    * HOURS_PER_YEAR
                    * MWH_TO_GWH
                )
                self._sync_unpinned_expected_results(merged, proj)
            return

        if self.technology == "hybrid":
            gen_entries = [
                blk
                for blk in techs.values()
                if isinstance(blk, dict)
                and str(blk.get("type", "")).lower() != "bess"
                and "capacity_mw" in blk
                and "capacity_factor" in blk
            ]
            if gen_entries:
                if (
                    "capacity_mw" in self.model_fields_set
                    and self.capacity_mw is not None
                    and self.solar_capacity_mw is None
                ):
                    cur_total = sum(float(b["capacity_mw"]) for b in gen_entries)
                    if cur_total > 0:
                        scale = float(self.capacity_mw) / cur_total
                        for blk in gen_entries:
                            blk["capacity_mw"] = float(blk["capacity_mw"]) * scale
                total_mw = sum(float(b["capacity_mw"]) for b in gen_entries)
                total_eff = sum(
                    float(b["capacity_mw"]) * float(b["capacity_factor"])
                    for b in gen_entries
                )
                if total_mw > 0:
                    proj["capacity_mw"] = total_mw
                    proj["capacity_factor"] = total_eff / total_mw
            self._sync_unpinned_expected_results(merged, proj)

    @staticmethod
    def _sync_unpinned_expected_results(
        merged: Dict[str, Any], proj: Dict[str, Any]
    ) -> None:
        """Keep scenario-local expected_results aligned when no external AEP file pins it."""
        res_blk = merged.get("resource")
        if isinstance(res_blk, dict) and res_blk.get("aep_summary_path"):
            return
        expected = merged.get("expected_results")
        if not isinstance(expected, dict):
            return
        if proj.get("capacity_mw") and proj.get("capacity_factor"):
            new_p50 = (
                float(proj["capacity_mw"])
                * float(proj["capacity_factor"])
                * HOURS_PER_YEAR
                * MWH_TO_GWH
            )
            old_p50 = expected.get("net_aep_p50_gwh")
            if isinstance(old_p50, (int, float)) and old_p50 > 0:
                old_p90 = expected.get("net_aep_p90_gwh")
                if isinstance(old_p90, (int, float)) and old_p90 > 0:
                    expected["net_aep_p90_gwh"] = float(old_p90) * (
                        new_p50 / float(old_p50)
                    )
            expected["net_aep_p50_gwh"] = new_p50
            expected["capacity_factor"] = float(proj["capacity_factor"])


CaseRequestInputs = Union[WindFarmInputs, ProjectInputs]
