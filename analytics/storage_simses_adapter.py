"""Import-safe adapter for optional SimSES physics & BLAST-Lite cross-checks (#2880).

Wraps optional open-source battery degradation/efficiency tools (``simses`` and
``blast-lite``) without installing or requiring them in the governed runtime:

- ``probe_simses_availability()`` / ``probe_blast_lite_availability()`` return truthful
  :class:`AdapterAvailability` receipts via ``importlib.util.find_spec``.
- Enforces the upstream 1-minute timestep gate (``<= 60 s``), strict energy-balance and
  RTE bounds (``0 < energy_out_mwh <= energy_in_mwh``, ``0 < raw_ac_rte <= 1.0``), and
  explicit idle-converter + HVAC auxiliary overlay producing
  ``net_ac_rte_incl_aux = energy_out_mwh / (energy_in_mwh + annual_aux_mwh)``.
- Exports validated screening profiles in the ``dutchbay.bess_profile.v1`` YAML schema
  consumed by ``finance/bess_revenue.py:load_bess_profile``, stamped with active
  ``HOLD_UNION`` and ``release_authorized=False``.
- Compares candidate year-by-year SoH curves against NREL ``BLAST-Lite`` reference
  curves and flags divergences exceeding the config-declared tolerance.

Running this module directly prints a JSON-first availability probe receipt.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Sequence

import numpy as np
import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BOUNDS_PATH = _REPO_ROOT / "config" / "bess_profiles" / "simses_adapter_bounds.yaml"
_ZERO = 0.0  # arch01: mathematical zero boundary


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in SimSES adapter bounds: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


@dataclass(frozen=True)
class _AdapterBounds:
    min_timestep_seconds: float
    max_timestep_seconds: float
    min_rte: float
    max_rte: float
    min_soh: float
    max_soh: float
    kw_per_mw: float
    kwh_per_mwh: float
    pct_scale: float
    hours_per_year: float
    default_divergence_warn_pct: float
    output_schema: str
    output_status: str
    default_disclaimer: str


def _load_bounds(path: Path = _BOUNDS_PATH) -> _AdapterBounds:
    raw = yaml.load(
        path.read_text(encoding="utf-8"), Loader=_UniqueSafeLoader
    )  # nosec B506
    if not isinstance(raw, Mapping):
        raise ValueError("SimSES adapter bounds YAML must be a mapping")
    if raw.get("schema_id") != "dutchbay.bess.simses_adapter_bounds.v1":
        raise ValueError(
            f"Unsupported SimSES adapter bounds schema_id: {raw.get('schema_id')!r}"
        )
    return _AdapterBounds(
        min_timestep_seconds=float(raw["min_timestep_seconds"]),
        max_timestep_seconds=float(raw["max_timestep_seconds"]),
        min_rte=float(raw["min_rte"]),
        max_rte=float(raw["max_rte"]),
        min_soh=float(raw["min_soh"]),
        max_soh=float(raw["max_soh"]),
        kw_per_mw=float(raw["kw_per_mw"]),
        kwh_per_mwh=float(raw["kwh_per_mwh"]),
        pct_scale=float(raw["pct_scale"]),
        hours_per_year=float(raw["hours_per_year"]),
        default_divergence_warn_pct=float(raw["default_divergence_warn_pct"]),
        output_schema=str(raw["output_schema"]),
        output_status=str(raw["output_status"]),
        default_disclaimer=str(raw["default_disclaimer"]).strip(),
    )


_BOUNDS = _load_bounds()


def _validate_non_empty_text(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be non-empty")
    return stripped


def _require_finite_real(value: Any, field_name: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{field_name} must be a finite real number; got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{field_name} must be a finite real number; got {value!r}")
    return out


def _validate_finite_non_negative(value: Any, field_name: str) -> float:
    num = _require_finite_real(value, field_name)
    if num < _ZERO:
        raise ValueError(f"{field_name} must be finite and non-negative; got {value!r}")
    return num


def _validate_soh_curve(curve: Sequence[float], field_name: str) -> tuple[float, ...]:
    if isinstance(curve, (str, bytes, bytearray, Mapping)) or not isinstance(
        curve, Sequence
    ):
        raise ValueError(f"{field_name} must be a sequence of real numbers")
    if not curve:
        raise ValueError(f"{field_name} must contain at least one annual value")
    validated: list[float] = []
    for idx, raw_val in enumerate(curve):
        val = _require_finite_real(raw_val, f"{field_name}[{idx}]")
        if not (_BOUNDS.min_soh < val <= _BOUNDS.max_soh):
            raise ValueError(
                f"{field_name}[{idx}] must be within "
                f"({_BOUNDS.min_soh}, {_BOUNDS.max_soh}]; got {raw_val!r}"
            )
        if validated and val > validated[-1]:
            raise ValueError(
                f"{field_name} must be monotonic non-increasing; "
                f"index {idx} ({val}) exceeds previous ({validated[-1]})"
            )
        validated.append(val)
    return tuple(validated)


def _probe_optional_package(
    tool: Literal["simses", "blast-lite"],
    import_name: str,
    dist_name: str,
) -> AdapterAvailability:
    spec = importlib.util.find_spec(import_name)
    if spec is None:
        return AdapterAvailability(
            tool=tool,
            available=False,
            version=None,
            reason=f"optional package {import_name!r} is not installed in this runtime",
        )
    version: str | None = None
    try:
        version = importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        version = None
    return AdapterAvailability(
        tool=tool,
        available=True,
        version=version,
        reason=f"optional package {import_name!r} detected via importlib.util.find_spec",
    )


class AdapterAvailability(BaseModel):
    """Truthful availability receipt for an optional external BESS physics tool."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    tool: Literal["simses", "blast-lite"]
    available: bool
    version: str | None = None
    reason: str


class SimsesRunSpec(BaseModel):
    """Validated input specification enforcing upstream SimSES physics guardrails.

    Note: ``converter_idle_loss_pct`` is expressed in percentage points (e.g. ``0.25``
    means ``0.25%`` of rated MW, exported as ``idle_converter_loss_kw`` in kW to
    ``dutchbay.bess_profile.v1``), distinct from ``finance/bess_revenue.py``'s
    ``[0, 1]`` decimal fraction convention.
    """

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    profile_id: str
    rated_power_mw: float
    installed_energy_mwh: float
    timestep_seconds: float
    energy_in_mwh: float
    energy_out_mwh: float
    soh_curve: tuple[float, ...]
    converter_idle_loss_pct: float = _ZERO
    """Converter idle loss in percentage points (0.25 = 0.25% of rated MW)."""
    idle_hours_per_year: float = _ZERO
    hvac_aux_load_kw: float = _ZERO
    aux_hours_per_year: float = _ZERO
    cycles_per_day: float | None = None
    ambient_temp_c: float | None = None
    bol_usable_energy_mwh: float | None = None
    simses_version: str = "unspecified"
    disclaimer: str = _BOUNDS.default_disclaimer

    @field_validator("profile_id", "simses_version", "disclaimer")
    @classmethod
    def _check_text(cls, value: str, info: Any) -> str:
        return _validate_non_empty_text(value, str(info.field_name))

    @field_validator("rated_power_mw", "installed_energy_mwh", "energy_in_mwh")
    @classmethod
    def _check_positive(cls, value: float, info: Any) -> float:
        if not math.isfinite(value) or value <= _ZERO:
            raise ValueError(
                f"{info.field_name} must be finite and positive; got {value!r}"
            )
        return float(value)

    @field_validator("timestep_seconds")
    @classmethod
    def _check_timestep(cls, value: float) -> float:
        if not math.isfinite(value) or not (
            _BOUNDS.min_timestep_seconds < value <= _BOUNDS.max_timestep_seconds
        ):
            raise ValueError(
                f"timestep_seconds must be within "
                f"({_BOUNDS.min_timestep_seconds}, {_BOUNDS.max_timestep_seconds}] "
                f"to prevent upstream hourly-step >100% RTE artifacts; got {value!r}"
            )
        return float(value)

    @field_validator("energy_out_mwh")
    @classmethod
    def _check_energy_out(cls, value: float) -> float:
        if not math.isfinite(value) or value <= _ZERO:
            raise ValueError(
                f"energy_out_mwh must be finite and positive; got {value!r}"
            )
        return float(value)

    @field_validator("converter_idle_loss_pct")
    @classmethod
    def _check_idle_loss_pct(cls, value: float) -> float:
        if not math.isfinite(value) or not (_ZERO <= value < _BOUNDS.pct_scale):
            raise ValueError(
                f"converter_idle_loss_pct must be within [0, {_BOUNDS.pct_scale}); "
                f"got {value!r}"
            )
        return float(value)

    @field_validator("hvac_aux_load_kw")
    @classmethod
    def _check_hvac_aux_kw(cls, value: float) -> float:
        return _validate_finite_non_negative(value, "hvac_aux_load_kw")

    @field_validator("idle_hours_per_year", "aux_hours_per_year")
    @classmethod
    def _check_hours(cls, value: float, info: Any) -> float:
        if not math.isfinite(value) or not (_ZERO <= value <= _BOUNDS.hours_per_year):
            raise ValueError(
                f"{info.field_name} must be within [0, {_BOUNDS.hours_per_year}]; "
                f"got {value!r}"
            )
        return float(value)

    @field_validator("cycles_per_day")
    @classmethod
    def _check_cycles(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value) or value <= _ZERO:
            raise ValueError(
                f"cycles_per_day must be finite and positive; got {value!r}"
            )
        return float(value)

    @field_validator("ambient_temp_c")
    @classmethod
    def _check_ambient_temp(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value):
            raise ValueError(f"ambient_temp_c must be finite; got {value!r}")
        return float(value)

    @field_validator("soh_curve")
    @classmethod
    def _check_soh(cls, value: tuple[float, ...]) -> tuple[float, ...]:
        return _validate_soh_curve(value, "soh_curve")

    @model_validator(mode="after")
    def _check_physics_invariants(self) -> SimsesRunSpec:
        if self.energy_out_mwh > self.energy_in_mwh:
            implied_rte = self.energy_out_mwh / self.energy_in_mwh
            raise ValueError(
                f"energy_out_mwh ({self.energy_out_mwh}) exceeds energy_in_mwh "
                f"({self.energy_in_mwh}); implied RTE={implied_rte:.4f} > {_BOUNDS.max_rte}"
            )
        if self.bol_usable_energy_mwh is not None:
            if not math.isfinite(self.bol_usable_energy_mwh) or not (
                _ZERO < self.bol_usable_energy_mwh <= self.installed_energy_mwh
            ):
                raise ValueError(
                    f"bol_usable_energy_mwh must be within (0, {self.installed_energy_mwh}]; "
                    f"got {self.bol_usable_energy_mwh!r}"
                )
        return self


class SimsesPhysicsSummary(BaseModel):
    """Validated SimSES screening physics summary with idle and HVAC standby overlay."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_id: Literal["dutchbay.bess.simses_summary.v1"] = (
        "dutchbay.bess.simses_summary.v1"
    )
    profile_id: str
    status: str = _BOUNDS.output_status
    disclaimer: str
    simses_version: str
    timestep_seconds: float
    rated_power_mw: float
    installed_energy_mwh: float
    bol_usable_energy_mwh: float | None = None
    cycles_per_day: float | None = None
    ambient_temp_c: float | None = None
    energy_in_mwh: float
    energy_out_mwh: float
    raw_ac_rte: float
    idle_converter_loss_kw: float
    idle_hours_per_year: float
    idle_converter_loss_mwh: float
    auxiliary_load_kw: float
    aux_hours_per_year: float
    hvac_aux_mwh: float
    annual_aux_mwh: float
    net_ac_rte_incl_aux: float
    soh_curve: tuple[float, ...]
    rte_ac_incl_aux_curve: tuple[float, ...]
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    release_authorized: Literal[False] = False


class BlastLiteCrossCheck(BaseModel):
    """Bounded year-by-year SoH cross-check comparison against NREL BLAST-Lite."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    candidate_soh_curve: tuple[float, ...]
    reference_soh_curve: tuple[float, ...]
    max_abs_diff_pct: float
    year_of_max_diff: int
    end_of_life_diff_pct: float
    tolerance_pct: float
    within_tolerance: bool


def probe_simses_availability() -> AdapterAvailability:
    """Return an import-safe availability receipt for optional package ``simses``."""
    return _probe_optional_package("simses", "simses", "simses")


def probe_blast_lite_availability() -> AdapterAvailability:
    """Return an import-safe availability receipt for optional package ``blast``."""
    return _probe_optional_package("blast-lite", "blast", "blast-lite")


def build_simses_physics_summary(
    spec: SimsesRunSpec,
    *,
    raw_ac_rte: float | None = None,
    per_year_rte_incl_aux: Sequence[float] | None = None,
) -> SimsesPhysicsSummary:
    """Compute energy-balance-checked efficiency with idle-converter and HVAC overlay.

    ``net_ac_rte_incl_aux`` uses the AC-side parasitic convention::

        net_ac_rte_incl_aux = energy_out_mwh / (energy_in_mwh + annual_aux_mwh)

    ensuring ``0 < net_ac_rte_incl_aux <= raw_ac_rte <= 1.0`` for every valid run.
    """
    if not isinstance(spec, SimsesRunSpec):
        raise TypeError(f"spec must be a SimsesRunSpec; got {type(spec).__name__}")
    balance_rte = spec.energy_out_mwh / spec.energy_in_mwh
    if raw_ac_rte is not None:
        checked_raw_rte = _require_finite_real(raw_ac_rte, "raw_ac_rte")
        if not (_BOUNDS.min_rte < checked_raw_rte <= _BOUNDS.max_rte):
            raise ValueError(
                f"raw_ac_rte must be within ({_BOUNDS.min_rte}, {_BOUNDS.max_rte}]; "
                f"got {raw_ac_rte!r}"
            )
        if checked_raw_rte > balance_rte:
            raise ValueError(
                f"raw_ac_rte ({checked_raw_rte}) exceeds energy-balance ratio "
                f"({balance_rte})"
            )
    else:
        checked_raw_rte = balance_rte

    if not (_BOUNDS.min_rte < checked_raw_rte <= _BOUNDS.max_rte):
        raise ValueError(
            f"raw_ac_rte must be within ({_BOUNDS.min_rte}, {_BOUNDS.max_rte}]; "
            f"got {checked_raw_rte!r}"
        )

    idle_kw = (
        (spec.converter_idle_loss_pct / _BOUNDS.pct_scale)
        * spec.rated_power_mw
        * _BOUNDS.kw_per_mw
    )
    idle_mwh = (idle_kw * spec.idle_hours_per_year) / _BOUNDS.kwh_per_mwh
    hvac_mwh = (spec.hvac_aux_load_kw * spec.aux_hours_per_year) / _BOUNDS.kwh_per_mwh
    annual_aux_mwh = idle_mwh + hvac_mwh
    net_rte = spec.energy_out_mwh / (spec.energy_in_mwh + annual_aux_mwh)
    if net_rte > checked_raw_rte:
        net_rte = checked_raw_rte

    if per_year_rte_incl_aux is not None:
        if len(per_year_rte_incl_aux) != len(spec.soh_curve):
            raise ValueError(
                f"per_year_rte_incl_aux length ({len(per_year_rte_incl_aux)}) must "
                f"match soh_curve length ({len(spec.soh_curve)})"
            )
        rte_curve: list[float] = []
        for idx, item in enumerate(per_year_rte_incl_aux):
            val = _require_finite_real(item, f"per_year_rte_incl_aux[{idx}]")
            if not (_BOUNDS.min_rte < val <= checked_raw_rte):
                raise ValueError(
                    f"per_year_rte_incl_aux[{idx}] must be within "
                    f"({_BOUNDS.min_rte}, {checked_raw_rte}]; got {item!r}"
                )
            rte_curve.append(val)
        rte_curve_tuple = tuple(rte_curve)
    else:
        rte_curve_tuple = tuple(net_rte for _ in spec.soh_curve)

    return SimsesPhysicsSummary(
        profile_id=spec.profile_id,
        disclaimer=spec.disclaimer,
        simses_version=spec.simses_version,
        timestep_seconds=spec.timestep_seconds,
        rated_power_mw=spec.rated_power_mw,
        installed_energy_mwh=spec.installed_energy_mwh,
        bol_usable_energy_mwh=spec.bol_usable_energy_mwh,
        cycles_per_day=spec.cycles_per_day,
        ambient_temp_c=spec.ambient_temp_c,
        energy_in_mwh=spec.energy_in_mwh,
        energy_out_mwh=spec.energy_out_mwh,
        raw_ac_rte=checked_raw_rte,
        idle_converter_loss_kw=idle_kw,
        idle_hours_per_year=spec.idle_hours_per_year,
        idle_converter_loss_mwh=idle_mwh,
        auxiliary_load_kw=spec.hvac_aux_load_kw,
        aux_hours_per_year=spec.aux_hours_per_year,
        hvac_aux_mwh=hvac_mwh,
        annual_aux_mwh=annual_aux_mwh,
        net_ac_rte_incl_aux=net_rte,
        soh_curve=spec.soh_curve,
        rte_ac_incl_aux_curve=rte_curve_tuple,
    )


def run_simses_screening(
    spec: SimsesRunSpec,
    *,
    runner: Callable[[SimsesRunSpec], Mapping[str, Any]] | None = None,
) -> tuple[AdapterAvailability, SimsesPhysicsSummary | None]:
    """Run SimSES screening via an injectable ``runner`` or return truthful unavailability."""
    if not isinstance(spec, SimsesRunSpec):
        raise TypeError(f"spec must be a SimsesRunSpec; got {type(spec).__name__}")
    if runner is not None:
        raw_output = runner(spec)
        if not isinstance(raw_output, Mapping):
            raise ValueError("SimSES runner must return a mapping")
        for req_key in (
            "timestep_seconds",
            "energy_in_mwh",
            "energy_out_mwh",
            "soh_curve",
        ):
            if req_key not in raw_output:
                raise ValueError(
                    f"SimSES runner output missing required key {req_key!r}"
                )
        raw_soh = raw_output["soh_curve"]
        if isinstance(raw_soh, (str, bytes, bytearray, Mapping)) or not isinstance(
            raw_soh, Sequence
        ):
            raise ValueError("SimSES runner 'soh_curve' must be a sequence")
        raw_version = raw_output.get("simses_version", spec.simses_version)
        if not isinstance(raw_version, str):
            raise ValueError(
                f"SimSES runner 'simses_version' must be a string; got {raw_version!r}"
            )
        out_spec = SimsesRunSpec(
            profile_id=spec.profile_id,
            rated_power_mw=spec.rated_power_mw,
            installed_energy_mwh=spec.installed_energy_mwh,
            timestep_seconds=_require_finite_real(
                raw_output["timestep_seconds"], "timestep_seconds"
            ),
            energy_in_mwh=_require_finite_real(
                raw_output["energy_in_mwh"], "energy_in_mwh"
            ),
            energy_out_mwh=_require_finite_real(
                raw_output["energy_out_mwh"], "energy_out_mwh"
            ),
            soh_curve=tuple(
                _require_finite_real(v, f"soh_curve[{idx}]")
                for idx, v in enumerate(raw_soh)
            ),
            converter_idle_loss_pct=spec.converter_idle_loss_pct,
            idle_hours_per_year=spec.idle_hours_per_year,
            hvac_aux_load_kw=spec.hvac_aux_load_kw,
            aux_hours_per_year=spec.aux_hours_per_year,
            cycles_per_day=spec.cycles_per_day,
            ambient_temp_c=spec.ambient_temp_c,
            bol_usable_energy_mwh=spec.bol_usable_energy_mwh,
            simses_version=raw_version,
            disclaimer=spec.disclaimer,
        )
        raw_rte_opt = raw_output.get("raw_ac_rte")
        raw_rte_val = (
            _require_finite_real(raw_rte_opt, "raw_ac_rte")
            if raw_rte_opt is not None
            else None
        )
        per_year_raw = raw_output.get("rte_ac_incl_aux_curve")
        if per_year_raw is not None:
            if isinstance(
                per_year_raw, (str, bytes, bytearray, Mapping)
            ) or not isinstance(per_year_raw, Sequence):
                raise ValueError(
                    "SimSES runner 'rte_ac_incl_aux_curve' must be a sequence"
                )
            per_year_seq: tuple[float, ...] | None = tuple(
                _require_finite_real(v, f"rte_ac_incl_aux_curve[{idx}]")
                for idx, v in enumerate(per_year_raw)
            )
        else:
            per_year_seq = None
        summary = build_simses_physics_summary(
            out_spec,
            raw_ac_rte=raw_rte_val,
            per_year_rte_incl_aux=per_year_seq,
        )
        return (
            AdapterAvailability(
                tool="simses",
                available=True,
                version=out_spec.simses_version,
                reason="executed via injected SimSES runner hook",
            ),
            summary,
        )

    availability = probe_simses_availability()
    if not availability.available:
        return availability, None
    raise NotImplementedError(
        "Package 'simses' is installed, but direct execution requires a version-pinned "
        "runner callback passed to run_simses_screening(..., runner=...)"
    )


def compare_soh_against_blast_lite(
    candidate_soh_curve: Sequence[float],
    reference_soh_curve: Sequence[float] | None = None,
    *,
    tolerance_pct: float | None = None,
    blast_runner: Callable[[], Sequence[float]] | None = None,
) -> tuple[AdapterAvailability, BlastLiteCrossCheck | None]:
    """Compare a candidate SoH curve against an NREL BLAST-Lite reference curve.

    Returns ``(availability, None)`` gracefully when neither a reference curve,
    ``blast_runner``, nor the optional ``blast`` package is available.
    """
    cand = _validate_soh_curve(candidate_soh_curve, "candidate_soh_curve")
    tol = (
        _BOUNDS.default_divergence_warn_pct
        if tolerance_pct is None
        else _validate_finite_non_negative(tolerance_pct, "tolerance_pct")
    )

    if reference_soh_curve is not None:
        ref = _validate_soh_curve(reference_soh_curve, "reference_soh_curve")
        availability = AdapterAvailability(
            tool="blast-lite",
            available=True,
            version=None,
            reason="compared against caller-supplied BLAST-Lite reference curve",
        )
    elif blast_runner is not None:
        ref = _validate_soh_curve(blast_runner(), "reference_soh_curve")
        availability = AdapterAvailability(
            tool="blast-lite",
            available=True,
            version=None,
            reason="compared against injected BLAST-Lite runner hook",
        )
    else:
        probe = probe_blast_lite_availability()
        if not probe.available:
            return probe, None
        raise NotImplementedError(
            "Package 'blast' is installed, but direct execution requires a "
            "version-pinned reference curve or blast_runner callback"
        )

    if len(cand) != len(ref):
        raise ValueError(
            f"SoH curve length mismatch: candidate={len(cand)}, reference={len(ref)}"
        )

    abs_diffs_pct = [
        abs(c - r) * _BOUNDS.pct_scale for c, r in zip(cand, ref, strict=True)
    ]
    max_abs = max(abs_diffs_pct)
    year_max = abs_diffs_pct.index(max_abs)
    eol_diff_pct = (cand[-1] - ref[-1]) * _BOUNDS.pct_scale
    return (
        availability,
        BlastLiteCrossCheck(
            candidate_soh_curve=cand,
            reference_soh_curve=ref,
            max_abs_diff_pct=max_abs,
            year_of_max_diff=year_max,
            end_of_life_diff_pct=eol_diff_pct,
            tolerance_pct=tol,
            within_tolerance=max_abs <= tol,
        ),
    )


def export_bess_profile_yaml(
    summary: SimsesPhysicsSummary,
    output_path: Path,
) -> Path:
    """Export a validated :class:`SimsesPhysicsSummary` as ``dutchbay.bess_profile.v1`` YAML."""
    if not isinstance(summary, SimsesPhysicsSummary):
        raise TypeError(
            f"summary must be a SimsesPhysicsSummary; got {type(summary).__name__}"
        )
    target = Path(output_path)
    if target.is_symlink():
        raise ValueError(f"Refusing to overwrite symlinked output_path: {target}")
    if target.parent.is_symlink():
        raise ValueError(
            f"Refusing to write inside symlinked parent directory: {target.parent}"
        )
    ancestor = target.parent
    while ancestor != ancestor.parent:
        if ancestor.is_symlink():
            is_macos_firmlink = (
                ancestor.parent == Path("/")
                and ancestor.resolve() == Path("/private") / ancestor.name
            )
            if not is_macos_firmlink:
                raise ValueError(
                    f"Refusing to traverse symlinked directory component: {ancestor}"
                )
        ancestor = ancestor.parent
    if target.is_dir():
        raise ValueError(f"Refusing to overwrite directory output_path: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.is_symlink():
        raise ValueError(
            f"Refusing to write inside symlinked parent directory: {target.parent}"
        )

    payload: dict[str, Any] = {
        "schema": _BOUNDS.output_schema,
        "profile_id": summary.profile_id,
        "status": summary.status,
        "disclaimer": summary.disclaimer,
        "simses_version": summary.simses_version,
        "timestep_seconds": summary.timestep_seconds,
        "rated_power_mw": summary.rated_power_mw,
        "installed_energy_mwh": summary.installed_energy_mwh,
    }
    if summary.bol_usable_energy_mwh is not None:
        payload["bol_usable_energy_mwh"] = summary.bol_usable_energy_mwh
    if summary.cycles_per_day is not None:
        payload["cycles_per_day"] = summary.cycles_per_day
    if summary.ambient_temp_c is not None:
        payload["ambient_temp_c"] = summary.ambient_temp_c
    payload.update(
        {
            "auxiliary_load_kw": summary.auxiliary_load_kw,
            "idle_converter_loss_kw": summary.idle_converter_loss_kw,
            "idle_hours_per_year": summary.idle_hours_per_year,
            "aux_hours_per_year": summary.aux_hours_per_year,
            "annual_aux_mwh": summary.annual_aux_mwh,
            "raw_ac_rte": summary.raw_ac_rte,
            "net_ac_rte_incl_aux": summary.net_ac_rte_incl_aux,
            "soh_curve": list(summary.soh_curve),
            "rte_ac_incl_aux_curve": list(summary.rte_ac_incl_aux_curve),
            "hold_union": list(summary.hold_union),
            "release_authorized": False,
        }
    )

    rendered = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True).encode(
        "utf-8"
    )
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(rendered)
        if target.is_symlink():
            raise ValueError(f"Refusing to replace symlinked output_path: {target}")
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


__all__ = [
    "AdapterAvailability",
    "BlastLiteCrossCheck",
    "SimsesPhysicsSummary",
    "SimsesRunSpec",
    "build_simses_physics_summary",
    "compare_soh_against_blast_lite",
    "export_bess_profile_yaml",
    "probe_blast_lite_availability",
    "probe_simses_availability",
    "run_simses_screening",
]


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "schema_id": "dutchbay.bess.simses_adapter_probe.v1",
                "simses": probe_simses_availability().model_dump(mode="json"),
                "blast_lite": probe_blast_lite_availability().model_dump(mode="json"),
                "hold_union": list(HOLD_UNION),
                "release_authorized": False,
            },
            sort_keys=True,
        )
    )
