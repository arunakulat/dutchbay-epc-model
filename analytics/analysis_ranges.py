"""Fail-closed loader and scenario-override resolvers for analysis & sensitivity ranges.

Centralizes default analysis lattices, sensitivity sweep grids, solar assessment
factor sweeps, and MCDM AHP consistency threshold in ``config/defaults.yaml``
(``defaults.analysis_ranges``) with scenario override support via
``analysis_ranges.*`` (ARCH-01 / #2697 Slice 2).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

_DEFAULTS_PATH = Path(__file__).resolve().parents[1] / "config" / "defaults.yaml"

_SECTIONS = frozenset(
    {
        "capital_structure_optimizer",
        "capital_structure_section",
        "fx_sensitivity",
        "lender_sensitivity",
        "solar_assessment",
        "mcdm_suitability",
        "one_way_sensitivity",
    }
)


@dataclass(frozen=True)
class CapitalStructureOptimizerRanges:
    """Default bounds and step counts for :mod:`analytics.capital_structure_optimizer_v14`."""

    lkr_bounds: Tuple[float, float]
    dfi_bounds: Tuple[float, float]
    debt_mix_n_steps: int
    contingency_bounds: Tuple[float, float]
    contingency_n_steps: int


@dataclass(frozen=True)
class CapitalStructureSectionRanges:
    """Default bounds and step counts for :mod:`app.reports.capital_structure_section`."""

    lkr_bounds: Tuple[float, float]
    dfi_bounds: Tuple[float, float]
    mix_steps: int
    contingency_bounds: Tuple[float, float]
    contingency_steps: int
    gearing_bounds: Tuple[float, float]
    gearing_steps: int


@dataclass(frozen=True)
class FxSensitivityRanges:
    """Default sweep grids and tolerances for :mod:`analytics.fx_sensitivity_real`."""

    fx_rate_shocks: Tuple[float, ...]
    hedge_ratio_values: Tuple[float, ...]
    spread_shocks_bps: Tuple[float, ...]
    confidence_level: float
    fx_variation_pct: float
    fx_steps: int
    hedge_ratio_steps: Tuple[float, ...]
    spread_variation_bps: float
    spread_steps: int


@dataclass(frozen=True)
class ParetoAxisRange:
    """One Pareto grid axis specification: dotted scenario key and numeric offsets."""

    key: str
    offsets: Tuple[float, ...]


@dataclass(frozen=True)
class LenderSensitivityRanges:
    """Default bands and grids for :mod:`app.reports.lender_sensitivity_section`."""

    ke_values: Tuple[float, ...]
    fx_variation_pct: float
    fx_steps: int
    hedge_ratio_steps: Tuple[float, ...]
    spread_variation_bps: float
    spread_steps: int
    pareto_grid: Tuple[ParetoAxisRange, ...]
    sobol_n: int


@dataclass(frozen=True)
class SolarAssessmentRanges:
    """Default sweep multipliers, brackets, and map grid spacing for solar assessment."""

    tariff_factors: Tuple[float, ...]
    capex_factors: Tuple[float, ...]
    breakeven_brackets: Tuple[Tuple[float, float], ...]
    gearing_range: Tuple[float, float]
    gearing_n_steps: int
    dscr_targets: Tuple[float, ...]
    dscr_n_steps: int
    map_half_width_deg: float
    map_step_deg: float


@dataclass(frozen=True)
class McdmSuitabilityRanges:
    """Default AHP consistency acceptance threshold for :mod:`analytics.gis.mcdm_suitability`."""

    cr_acceptance_threshold: float


@dataclass(frozen=True)
class OneWaySensitivityRanges:
    """Bands of the standard one-way drivers of :mod:`analytics.core.sensitivity_runner`."""

    bands_pct: Mapping[str, Tuple[float, float]]
    bands_absolute: Mapping[str, Tuple[float, float]]


@dataclass(frozen=True)
class AnalysisRangesDefaults:
    """Complete validated bundle of ``defaults.analysis_ranges`` from ``config/defaults.yaml``."""

    capital_structure_optimizer: CapitalStructureOptimizerRanges
    capital_structure_section: CapitalStructureSectionRanges
    fx_sensitivity: FxSensitivityRanges
    lender_sensitivity: LenderSensitivityRanges
    solar_assessment: SolarAssessmentRanges
    mcdm_suitability: McdmSuitabilityRanges
    one_way_sensitivity: OneWaySensitivityRanges


def _is_bool_like(value: Any) -> bool:
    return isinstance(value, bool) or type(value).__name__ == "bool_"


def _is_sequence_like(raw: Any) -> bool:
    return isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray))


def _finite_number(value: Any, *, source: str) -> float:
    """Validate and return a finite real float, rejecting bool and numpy.bool_."""
    if _is_bool_like(value) or not isinstance(value, (int, float)):
        raise ValueError(f"{source} must be a finite real number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{source} must be finite, got {value!r}")
    return out


def _int_at_least(value: Any, minimum: int, *, source: str) -> int:
    """Validate an integer >= ``minimum``, rejecting bool, numpy.bool_, and floats."""
    if _is_bool_like(value) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{source} must be an integer >= {minimum}, got {value!r}")
    return int(value)


def _bounds_pair(
    raw: Any,
    *,
    source: str,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
    strict_less: bool = False,
) -> Tuple[float, float]:
    """Validate a 2-element ``[low, high]`` numeric bound pair."""
    if not _is_sequence_like(raw):
        raise ValueError(f"{source} must be a 2-element [low, high] list, got {raw!r}")
    if len(raw) != 2:
        raise ValueError(f"{source} must have 2 elements [low, high], got {raw!r}")
    lo = _finite_number(raw[0], source=f"{source}[0]")
    hi = _finite_number(raw[1], source=f"{source}[1]")
    if strict_less:
        if lo >= hi:
            raise ValueError(f"{source} must satisfy low < high, got ({lo!r}, {hi!r})")
    elif lo > hi:
        raise ValueError(f"{source} must satisfy low <= high, got ({lo!r}, {hi!r})")
    if min_value is not None and lo < min_value:
        raise ValueError(f"{source} lower bound must be >= {min_value}, got {lo!r}")
    if max_value is not None and hi > max_value:
        raise ValueError(f"{source} upper bound must be <= {max_value}, got {hi!r}")
    return (lo, hi)


def _float_sequence(
    raw: Any,
    *,
    source: str,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
    strict_min: Optional[float] = None,
) -> Tuple[float, ...]:
    """Validate a non-empty sequence of finite non-boolean floats."""
    if not _is_sequence_like(raw):
        raise ValueError(f"{source} must be a non-empty list of numbers, got {raw!r}")
    if not raw:
        raise ValueError(f"{source} must not be empty")
    out = []
    for idx, item in enumerate(raw):
        val = _finite_number(item, source=f"{source}[{idx}]")
        if strict_min is not None and val <= strict_min:
            raise ValueError(f"{source}[{idx}] must be > {strict_min}, got {val!r}")
        if min_value is not None and val < min_value:
            raise ValueError(f"{source}[{idx}] must be >= {min_value}, got {val!r}")
        if max_value is not None and val > max_value:
            raise ValueError(f"{source}[{idx}] must be <= {max_value}, got {val!r}")
        out.append(val)
    return tuple(out)


def _require_mapping(raw: Any, *, source: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{source} must be a mapping, got {type(raw).__name__}")
    return raw


def _reject_unknown_keys(
    block: Mapping[str, Any], allowed: frozenset[str], *, source: str
) -> None:
    unknown = sorted(set(block) - allowed, key=str)
    if unknown:
        raise ValueError(f"{source} has unknown key(s): {unknown}")


def _require_keys(
    block: Mapping[str, Any], required: frozenset[str], *, source: str
) -> None:
    missing = sorted(required - set(block), key=str)
    if missing:
        raise ValueError(f"{source} missing required key(s): {missing}")


def _parse_capital_structure_optimizer(
    block: Mapping[str, Any], *, source: str
) -> CapitalStructureOptimizerRanges:
    keys = frozenset(
        {
            "lkr_bounds",
            "dfi_bounds",
            "debt_mix_n_steps",
            "contingency_bounds",
            "contingency_n_steps",
        }
    )
    _reject_unknown_keys(block, keys, source=source)
    _require_keys(block, keys, source=source)
    return CapitalStructureOptimizerRanges(
        lkr_bounds=_bounds_pair(
            block["lkr_bounds"],
            source=f"{source}.lkr_bounds",
            min_value=0.0,
            max_value=1.0,
        ),
        dfi_bounds=_bounds_pair(
            block["dfi_bounds"],
            source=f"{source}.dfi_bounds",
            min_value=0.0,
            max_value=1.0,
        ),
        debt_mix_n_steps=_int_at_least(
            block["debt_mix_n_steps"], 2, source=f"{source}.debt_mix_n_steps"
        ),
        contingency_bounds=_bounds_pair(
            block["contingency_bounds"],
            source=f"{source}.contingency_bounds",
            min_value=0.0,
        ),
        contingency_n_steps=_int_at_least(
            block["contingency_n_steps"], 2, source=f"{source}.contingency_n_steps"
        ),
    )


def _parse_capital_structure_section(
    block: Mapping[str, Any], *, source: str
) -> CapitalStructureSectionRanges:
    keys = frozenset(
        {
            "lkr_bounds",
            "dfi_bounds",
            "mix_steps",
            "contingency_bounds",
            "contingency_steps",
            "gearing_bounds",
            "gearing_steps",
        }
    )
    _reject_unknown_keys(block, keys, source=source)
    _require_keys(block, keys, source=source)
    return CapitalStructureSectionRanges(
        lkr_bounds=_bounds_pair(
            block["lkr_bounds"],
            source=f"{source}.lkr_bounds",
            min_value=0.0,
            max_value=1.0,
        ),
        dfi_bounds=_bounds_pair(
            block["dfi_bounds"],
            source=f"{source}.dfi_bounds",
            min_value=0.0,
            max_value=1.0,
        ),
        mix_steps=_int_at_least(block["mix_steps"], 2, source=f"{source}.mix_steps"),
        contingency_bounds=_bounds_pair(
            block["contingency_bounds"],
            source=f"{source}.contingency_bounds",
            min_value=0.0,
        ),
        contingency_steps=_int_at_least(
            block["contingency_steps"], 2, source=f"{source}.contingency_steps"
        ),
        gearing_bounds=_bounds_pair(
            block["gearing_bounds"],
            source=f"{source}.gearing_bounds",
            min_value=0.0,
            max_value=1.0,
        ),
        gearing_steps=_int_at_least(
            block["gearing_steps"], 2, source=f"{source}.gearing_steps"
        ),
    )


def _parse_fx_sensitivity(
    block: Mapping[str, Any], *, source: str
) -> FxSensitivityRanges:
    keys = frozenset(
        {
            "fx_rate_shocks",
            "hedge_ratio_values",
            "spread_shocks_bps",
            "confidence_level",
            "fx_variation_pct",
            "fx_steps",
            "hedge_ratio_steps",
            "spread_variation_bps",
            "spread_steps",
        }
    )
    _reject_unknown_keys(block, keys, source=source)
    _require_keys(block, keys, source=source)
    conf = _finite_number(
        block["confidence_level"], source=f"{source}.confidence_level"
    )
    if not (0.0 < conf < 1.0):
        raise ValueError(
            f"{source}.confidence_level must be strictly between 0 and 1, got {conf!r}"
        )
    fx_var = _finite_number(
        block["fx_variation_pct"], source=f"{source}.fx_variation_pct"
    )
    if fx_var < 0.0:
        raise ValueError(f"{source}.fx_variation_pct must be >= 0, got {fx_var!r}")
    spread_var = _finite_number(
        block["spread_variation_bps"], source=f"{source}.spread_variation_bps"
    )
    if spread_var < 0.0:
        raise ValueError(
            f"{source}.spread_variation_bps must be >= 0, got {spread_var!r}"
        )
    return FxSensitivityRanges(
        fx_rate_shocks=_float_sequence(
            block["fx_rate_shocks"],
            source=f"{source}.fx_rate_shocks",
            strict_min=-1.0,
        ),
        hedge_ratio_values=_float_sequence(
            block["hedge_ratio_values"],
            source=f"{source}.hedge_ratio_values",
            min_value=0.0,
            max_value=1.0,
        ),
        spread_shocks_bps=_float_sequence(
            block["spread_shocks_bps"],
            source=f"{source}.spread_shocks_bps",
        ),
        confidence_level=conf,
        fx_variation_pct=fx_var,
        fx_steps=_int_at_least(block["fx_steps"], 1, source=f"{source}.fx_steps"),
        hedge_ratio_steps=_float_sequence(
            block["hedge_ratio_steps"],
            source=f"{source}.hedge_ratio_steps",
            min_value=0.0,
            max_value=1.0,
        ),
        spread_variation_bps=spread_var,
        spread_steps=_int_at_least(
            block["spread_steps"], 1, source=f"{source}.spread_steps"
        ),
    )


def _parse_pareto_grid(raw: Any, *, source: str) -> Tuple[ParetoAxisRange, ...]:
    if not _is_sequence_like(raw):
        raise ValueError(f"{source} must be a non-empty list, got {raw!r}")
    if not raw:
        raise ValueError(f"{source} must not be empty")
    axes = []
    for idx, item in enumerate(raw):
        entry = _require_mapping(item, source=f"{source}[{idx}]")
        _reject_unknown_keys(
            entry, frozenset({"key", "offsets"}), source=f"{source}[{idx}]"
        )
        _require_keys(entry, frozenset({"key", "offsets"}), source=f"{source}[{idx}]")
        key = entry["key"]
        if not isinstance(key, str) or not key.strip():
            raise ValueError(
                f"{source}[{idx}].key must be a non-empty string, got {key!r}"
            )
        offsets = _float_sequence(entry["offsets"], source=f"{source}[{idx}].offsets")
        axes.append(ParetoAxisRange(key=key, offsets=offsets))
    return tuple(axes)


def _parse_lender_sensitivity(
    block: Mapping[str, Any], *, source: str
) -> LenderSensitivityRanges:
    keys = frozenset(
        {
            "ke_values",
            "fx_variation_pct",
            "fx_steps",
            "hedge_ratio_steps",
            "spread_variation_bps",
            "spread_steps",
            "pareto_grid",
            "sobol_n",
        }
    )
    _reject_unknown_keys(block, keys, source=source)
    _require_keys(block, keys, source=source)
    fx_var = _finite_number(
        block["fx_variation_pct"], source=f"{source}.fx_variation_pct"
    )
    if fx_var < 0.0:
        raise ValueError(f"{source}.fx_variation_pct must be >= 0, got {fx_var!r}")
    spread_var = _finite_number(
        block["spread_variation_bps"], source=f"{source}.spread_variation_bps"
    )
    if spread_var < 0.0:
        raise ValueError(
            f"{source}.spread_variation_bps must be >= 0, got {spread_var!r}"
        )
    sobol_n = _int_at_least(block["sobol_n"], 1, source=f"{source}.sobol_n")
    if (sobol_n & (sobol_n - 1)) != 0:
        raise ValueError(
            f"{source}.sobol_n must be a positive power of 2, got {sobol_n!r}"
        )
    return LenderSensitivityRanges(
        ke_values=_float_sequence(
            block["ke_values"],
            source=f"{source}.ke_values",
            strict_min=0.0,
        ),
        fx_variation_pct=fx_var,
        fx_steps=_int_at_least(block["fx_steps"], 1, source=f"{source}.fx_steps"),
        hedge_ratio_steps=_float_sequence(
            block["hedge_ratio_steps"],
            source=f"{source}.hedge_ratio_steps",
            min_value=0.0,
            max_value=1.0,
        ),
        spread_variation_bps=spread_var,
        spread_steps=_int_at_least(
            block["spread_steps"], 1, source=f"{source}.spread_steps"
        ),
        pareto_grid=_parse_pareto_grid(
            block["pareto_grid"], source=f"{source}.pareto_grid"
        ),
        sobol_n=sobol_n,
    )


def _parse_breakeven_brackets(
    raw: Any, *, source: str
) -> Tuple[Tuple[float, float], ...]:
    if not _is_sequence_like(raw):
        raise ValueError(f"{source} must be a non-empty list of [low, high] pairs")
    if not raw:
        raise ValueError(f"{source} must not be empty")
    brackets = []
    for idx, pair in enumerate(raw):
        lo, hi = _bounds_pair(
            pair,
            source=f"{source}[{idx}]",
            min_value=0.0,
            strict_less=True,
        )
        if lo <= 0.0:
            raise ValueError(f"{source}[{idx}][0] must be > 0, got {lo!r}")
        brackets.append((lo, hi))
    return tuple(brackets)


def _parse_solar_assessment(
    block: Mapping[str, Any], *, source: str
) -> SolarAssessmentRanges:
    keys = frozenset(
        {
            "tariff_factors",
            "capex_factors",
            "breakeven_brackets",
            "gearing_range",
            "gearing_n_steps",
            "dscr_targets",
            "dscr_n_steps",
            "map_half_width_deg",
            "map_step_deg",
        }
    )
    _reject_unknown_keys(block, keys, source=source)
    _require_keys(block, keys, source=source)
    half_width = _finite_number(
        block["map_half_width_deg"], source=f"{source}.map_half_width_deg"
    )
    if half_width <= 0.0:
        raise ValueError(f"{source}.map_half_width_deg must be > 0, got {half_width!r}")
    step_deg = _finite_number(block["map_step_deg"], source=f"{source}.map_step_deg")
    if step_deg <= 0.0:
        raise ValueError(f"{source}.map_step_deg must be > 0, got {step_deg!r}")
    return SolarAssessmentRanges(
        tariff_factors=_float_sequence(
            block["tariff_factors"],
            source=f"{source}.tariff_factors",
            strict_min=0.0,
        ),
        capex_factors=_float_sequence(
            block["capex_factors"],
            source=f"{source}.capex_factors",
            strict_min=0.0,
        ),
        breakeven_brackets=_parse_breakeven_brackets(
            block["breakeven_brackets"], source=f"{source}.breakeven_brackets"
        ),
        gearing_range=_bounds_pair(
            block["gearing_range"],
            source=f"{source}.gearing_range",
            min_value=0.0,
            max_value=1.0,
            strict_less=True,
        ),
        gearing_n_steps=_int_at_least(
            block["gearing_n_steps"], 2, source=f"{source}.gearing_n_steps"
        ),
        dscr_targets=_float_sequence(
            block["dscr_targets"],
            source=f"{source}.dscr_targets",
            strict_min=0.0,
        ),
        dscr_n_steps=_int_at_least(
            block["dscr_n_steps"], 2, source=f"{source}.dscr_n_steps"
        ),
        map_half_width_deg=half_width,
        map_step_deg=step_deg,
    )


def _parse_mcdm_suitability(
    block: Mapping[str, Any], *, source: str
) -> McdmSuitabilityRanges:
    keys = frozenset({"cr_acceptance_threshold"})
    _reject_unknown_keys(block, keys, source=source)
    _require_keys(block, keys, source=source)
    cr = _finite_number(
        block["cr_acceptance_threshold"], source=f"{source}.cr_acceptance_threshold"
    )
    if not (0.0 < cr <= 1.0):
        raise ValueError(
            f"{source}.cr_acceptance_threshold must be in (0, 1], got {cr!r}"
        )
    return McdmSuitabilityRanges(cr_acceptance_threshold=cr)


def _parse_one_way_sensitivity(
    block: Mapping[str, Any], *, source: str
) -> OneWaySensitivityRanges:
    keys = frozenset({"bands_pct", "bands_absolute"})
    _reject_unknown_keys(block, keys, source=source)
    _require_keys(block, keys, source=source)

    def bands(name: str) -> dict[str, Tuple[float, float]]:
        raw = _require_mapping(block[name], source=f"{source}.{name}")
        return {
            str(driver): _bounds_pair(
                pair, source=f"{source}.{name}.{driver}", strict_less=True
            )
            for driver, pair in raw.items()
        }

    return OneWaySensitivityRanges(
        bands_pct=bands("bands_pct"), bands_absolute=bands("bands_absolute")
    )


def load_analysis_ranges_defaults(
    path: Optional[Path] = None,
) -> AnalysisRangesDefaults:
    """Load and validate ``defaults.analysis_ranges`` from ``config/defaults.yaml``."""
    resolved = _DEFAULTS_PATH if path is None else path
    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    defaults = raw.get("defaults") if isinstance(raw, Mapping) else None
    block = defaults.get("analysis_ranges") if isinstance(defaults, Mapping) else None
    if not isinstance(block, Mapping):
        raise ValueError(f"{resolved}: missing defaults.analysis_ranges block")
    src = f"{resolved}: defaults.analysis_ranges"
    _reject_unknown_keys(block, _SECTIONS, source=src)
    _require_keys(block, _SECTIONS, source=src)
    return AnalysisRangesDefaults(
        capital_structure_optimizer=_parse_capital_structure_optimizer(
            _require_mapping(
                block["capital_structure_optimizer"],
                source=f"{src}.capital_structure_optimizer",
            ),
            source=f"{src}.capital_structure_optimizer",
        ),
        capital_structure_section=_parse_capital_structure_section(
            _require_mapping(
                block["capital_structure_section"],
                source=f"{src}.capital_structure_section",
            ),
            source=f"{src}.capital_structure_section",
        ),
        fx_sensitivity=_parse_fx_sensitivity(
            _require_mapping(
                block["fx_sensitivity"],
                source=f"{src}.fx_sensitivity",
            ),
            source=f"{src}.fx_sensitivity",
        ),
        lender_sensitivity=_parse_lender_sensitivity(
            _require_mapping(
                block["lender_sensitivity"],
                source=f"{src}.lender_sensitivity",
            ),
            source=f"{src}.lender_sensitivity",
        ),
        solar_assessment=_parse_solar_assessment(
            _require_mapping(
                block["solar_assessment"],
                source=f"{src}.solar_assessment",
            ),
            source=f"{src}.solar_assessment",
        ),
        mcdm_suitability=_parse_mcdm_suitability(
            _require_mapping(
                block["mcdm_suitability"],
                source=f"{src}.mcdm_suitability",
            ),
            source=f"{src}.mcdm_suitability",
        ),
        one_way_sensitivity=_parse_one_way_sensitivity(
            _require_mapping(
                block["one_way_sensitivity"],
                source=f"{src}.one_way_sensitivity",
            ),
            source=f"{src}.one_way_sensitivity",
        ),
    )


def _scenario_section_override(
    scenario: Optional[Mapping[str, Any]],
    section: str,
) -> Optional[Mapping[str, Any]]:
    """Extract and validate ``scenario.analysis_ranges.<section>`` if declared."""
    if scenario is None:
        return None
    if not isinstance(scenario, Mapping):
        raise ValueError(f"scenario must be a mapping, got {type(scenario).__name__}")
    if "analysis_ranges" not in scenario or scenario["analysis_ranges"] is None:
        return None
    root = _require_mapping(scenario["analysis_ranges"], source="analysis_ranges")
    _reject_unknown_keys(root, _SECTIONS, source="analysis_ranges")
    raw = root.get(section)
    if raw is None:
        return None
    return _require_mapping(raw, source=f"analysis_ranges.{section}")


def _merge_section_dict(
    base_values: Mapping[str, Any],
    override: Optional[Mapping[str, Any]],
    *,
    allowed_keys: frozenset[str],
    source: str,
) -> dict[str, Any]:
    merged = dict(base_values)
    if override is not None:
        _reject_unknown_keys(override, allowed_keys, source=source)
        for key, value in override.items():
            if value is not None:
                merged[key] = value
    return merged


def load_scenario_mapping(config_path: str | Path) -> Optional[Mapping[str, Any]]:
    """Load a scenario YAML mapping if ``config_path`` exists, else return ``None``."""
    path = Path(config_path)
    if not path.is_file():
        return None
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if loaded is None:
        return None
    if not isinstance(loaded, Mapping):
        raise ValueError(f"{path}: scenario config must be a mapping")
    return loaded


def resolve_capital_structure_optimizer_ranges(
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    defaults_path: Optional[Path] = None,
) -> CapitalStructureOptimizerRanges:
    """Resolve capital-structure optimizer ranges over ``defaults.analysis_ranges``."""
    base = load_analysis_ranges_defaults(defaults_path).capital_structure_optimizer
    override = _scenario_section_override(scenario, "capital_structure_optimizer")
    if override is None:
        return base
    merged = _merge_section_dict(
        {
            "lkr_bounds": base.lkr_bounds,
            "dfi_bounds": base.dfi_bounds,
            "debt_mix_n_steps": base.debt_mix_n_steps,
            "contingency_bounds": base.contingency_bounds,
            "contingency_n_steps": base.contingency_n_steps,
        },
        override,
        allowed_keys=frozenset(
            {
                "lkr_bounds",
                "dfi_bounds",
                "debt_mix_n_steps",
                "contingency_bounds",
                "contingency_n_steps",
            }
        ),
        source="analysis_ranges.capital_structure_optimizer",
    )
    return _parse_capital_structure_optimizer(
        merged, source="analysis_ranges.capital_structure_optimizer"
    )


def resolve_capital_structure_section_ranges(
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    defaults_path: Optional[Path] = None,
) -> CapitalStructureSectionRanges:
    """Resolve lender-report capital-structure section ranges over ``defaults.analysis_ranges``."""
    base = load_analysis_ranges_defaults(defaults_path).capital_structure_section
    override = _scenario_section_override(scenario, "capital_structure_section")
    if override is None:
        return base
    merged = _merge_section_dict(
        {
            "lkr_bounds": base.lkr_bounds,
            "dfi_bounds": base.dfi_bounds,
            "mix_steps": base.mix_steps,
            "contingency_bounds": base.contingency_bounds,
            "contingency_steps": base.contingency_steps,
            "gearing_bounds": base.gearing_bounds,
            "gearing_steps": base.gearing_steps,
        },
        override,
        allowed_keys=frozenset(
            {
                "lkr_bounds",
                "dfi_bounds",
                "mix_steps",
                "contingency_bounds",
                "contingency_steps",
                "gearing_bounds",
                "gearing_steps",
            }
        ),
        source="analysis_ranges.capital_structure_section",
    )
    return _parse_capital_structure_section(
        merged, source="analysis_ranges.capital_structure_section"
    )


def resolve_fx_sensitivity_ranges(
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    defaults_path: Optional[Path] = None,
) -> FxSensitivityRanges:
    """Resolve FX sensitivity ranges over ``defaults.analysis_ranges``."""
    base = load_analysis_ranges_defaults(defaults_path).fx_sensitivity
    override = _scenario_section_override(scenario, "fx_sensitivity")
    if override is None:
        return base
    merged = _merge_section_dict(
        {
            "fx_rate_shocks": base.fx_rate_shocks,
            "hedge_ratio_values": base.hedge_ratio_values,
            "spread_shocks_bps": base.spread_shocks_bps,
            "confidence_level": base.confidence_level,
            "fx_variation_pct": base.fx_variation_pct,
            "fx_steps": base.fx_steps,
            "hedge_ratio_steps": base.hedge_ratio_steps,
            "spread_variation_bps": base.spread_variation_bps,
            "spread_steps": base.spread_steps,
        },
        override,
        allowed_keys=frozenset(
            {
                "fx_rate_shocks",
                "hedge_ratio_values",
                "spread_shocks_bps",
                "confidence_level",
                "fx_variation_pct",
                "fx_steps",
                "hedge_ratio_steps",
                "spread_variation_bps",
                "spread_steps",
            }
        ),
        source="analysis_ranges.fx_sensitivity",
    )
    return _parse_fx_sensitivity(merged, source="analysis_ranges.fx_sensitivity")


def resolve_lender_sensitivity_ranges(
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    defaults_path: Optional[Path] = None,
) -> LenderSensitivityRanges:
    """Resolve lender sensitivity section ranges over ``defaults.analysis_ranges``."""
    base = load_analysis_ranges_defaults(defaults_path).lender_sensitivity
    override = _scenario_section_override(scenario, "lender_sensitivity")
    if override is None:
        return base
    base_pareto = [
        {"key": axis.key, "offsets": axis.offsets} for axis in base.pareto_grid
    ]
    merged = _merge_section_dict(
        {
            "ke_values": base.ke_values,
            "fx_variation_pct": base.fx_variation_pct,
            "fx_steps": base.fx_steps,
            "hedge_ratio_steps": base.hedge_ratio_steps,
            "spread_variation_bps": base.spread_variation_bps,
            "spread_steps": base.spread_steps,
            "pareto_grid": base_pareto,
            "sobol_n": base.sobol_n,
        },
        override,
        allowed_keys=frozenset(
            {
                "ke_values",
                "fx_variation_pct",
                "fx_steps",
                "hedge_ratio_steps",
                "spread_variation_bps",
                "spread_steps",
                "pareto_grid",
                "sobol_n",
            }
        ),
        source="analysis_ranges.lender_sensitivity",
    )
    return _parse_lender_sensitivity(
        merged, source="analysis_ranges.lender_sensitivity"
    )


def resolve_solar_assessment_ranges(
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    defaults_path: Optional[Path] = None,
) -> SolarAssessmentRanges:
    """Resolve solar assessment sweep ranges over ``defaults.analysis_ranges``."""
    base = load_analysis_ranges_defaults(defaults_path).solar_assessment
    override = _scenario_section_override(scenario, "solar_assessment")
    if override is None:
        return base
    merged = _merge_section_dict(
        {
            "tariff_factors": base.tariff_factors,
            "capex_factors": base.capex_factors,
            "breakeven_brackets": base.breakeven_brackets,
            "gearing_range": base.gearing_range,
            "gearing_n_steps": base.gearing_n_steps,
            "dscr_targets": base.dscr_targets,
            "dscr_n_steps": base.dscr_n_steps,
            "map_half_width_deg": base.map_half_width_deg,
            "map_step_deg": base.map_step_deg,
        },
        override,
        allowed_keys=frozenset(
            {
                "tariff_factors",
                "capex_factors",
                "breakeven_brackets",
                "gearing_range",
                "gearing_n_steps",
                "dscr_targets",
                "dscr_n_steps",
                "map_half_width_deg",
                "map_step_deg",
            }
        ),
        source="analysis_ranges.solar_assessment",
    )
    return _parse_solar_assessment(merged, source="analysis_ranges.solar_assessment")


def resolve_mcdm_suitability_ranges(
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    defaults_path: Optional[Path] = None,
) -> McdmSuitabilityRanges:
    """Resolve GIS-MCDM suitability threshold over ``defaults.analysis_ranges``."""
    base = load_analysis_ranges_defaults(defaults_path).mcdm_suitability
    override = _scenario_section_override(scenario, "mcdm_suitability")
    if override is None:
        return base
    merged = _merge_section_dict(
        {"cr_acceptance_threshold": base.cr_acceptance_threshold},
        override,
        allowed_keys=frozenset({"cr_acceptance_threshold"}),
        source="analysis_ranges.mcdm_suitability",
    )
    return _parse_mcdm_suitability(merged, source="analysis_ranges.mcdm_suitability")


def resolve_one_way_sensitivity_ranges(
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    defaults_path: Optional[Path] = None,
) -> OneWaySensitivityRanges:
    """Return the one-way bands: the scenario's own, driver by driver, else the shared ones.

    Raises:
        ValueError: The scenario names a driver that is not a standard one, or a band that
            is not a pair of rising numbers.
    """
    shared = load_analysis_ranges_defaults(defaults_path).one_way_sensitivity
    source = "analysis_ranges.one_way_sensitivity"
    stated = _scenario_section_override(scenario, "one_way_sensitivity") or {}
    names = ("bands_pct", "bands_absolute")
    _reject_unknown_keys(stated, frozenset(names), source=source)
    merged: dict[str, dict[str, Any]] = {}
    not_stated: list[str] = []
    for name in names:
        base = getattr(shared, name)
        block = stated.get(name)
        own = _require_mapping(
            {} if block is None else block, source=f"{source}.{name}"
        )
        merged[name] = _merge_section_dict(
            base, own, allowed_keys=frozenset(base), source=f"{source}.{name}"
        )
        not_stated += [driver for driver in base if own.get(driver) is None]
    if not_stated:
        logger.info(
            "One-way sensitivity bands from the shared defaults, not stated by the "
            "scenario: %s",
            ", ".join(not_stated),
        )
    return _parse_one_way_sensitivity(merged, source=source)


def validate_cr_threshold(value: Any, *, source: str = "cr_threshold") -> float:
    """Validate an explicit AHP consistency-ratio threshold in ``(0, 1]``."""
    cr = _finite_number(value, source=source)
    if not (0.0 < cr <= 1.0):
        raise ValueError(f"{source} must be in (0, 1], got {cr!r}")
    return cr


__all__ = [
    "AnalysisRangesDefaults",
    "CapitalStructureOptimizerRanges",
    "CapitalStructureSectionRanges",
    "FxSensitivityRanges",
    "LenderSensitivityRanges",
    "McdmSuitabilityRanges",
    "OneWaySensitivityRanges",
    "ParetoAxisRange",
    "SolarAssessmentRanges",
    "load_analysis_ranges_defaults",
    "load_scenario_mapping",
    "resolve_capital_structure_optimizer_ranges",
    "resolve_capital_structure_section_ranges",
    "resolve_fx_sensitivity_ranges",
    "resolve_lender_sensitivity_ranges",
    "resolve_mcdm_suitability_ranges",
    "resolve_one_way_sensitivity_ranges",
    "resolve_solar_assessment_ranges",
    "validate_cr_threshold",
]
