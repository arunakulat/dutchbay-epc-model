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

import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from analytics.scenario_loader import load_scenario_config
from app.api.config import load_serving_security_limits
from finance.cashflow_v14_params import with_project_life

#: Repo root, resolved relative to this file (app/models/inputs.py → parents[2]).
_REPO_ROOT = Path(__file__).resolve().parents[2]

#: Which committed scenarios the form offers is project data, not code (#1759, #2698). It is
#: read from this repository-relative file.
BASE_SCENARIOS_CONFIG = Path("conf") / "web_base_scenarios.yaml"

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

#: Words, not figures: they name the project and are not expected to move the result.
_TEXT_FIELDS = frozenset({"site_name", "location"})


def variant_scenario_paths(repo_root: Optional[Path] = None) -> Dict[str, str]:
    """Return the variant → repository-relative base scenario map from the conf file.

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
    return {str(k): str(v) for k, v in variants.items()}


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
            raise ValueError(f"unknown scenario {value!r}; use one of {list(offered)}")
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
