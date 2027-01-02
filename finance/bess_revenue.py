"""Battery-storage (BESS) revenue for the v14 cashflow — capacity-charge tolling.

A BESS is **not** a generation source: it has no capacity factor and no AEP, so the
cashflow's ``capacity_mw × capacity_factor × tariff`` revenue basis does not apply to
it. In the Sri Lanka / Ceylon Electricity Board (CEB) standalone-BESS tender — the
distributed 16 × 10 MW / 40 MWh programme, ``TR/REP&PM/ICB/2025/003/C`` — the asset
instead earns an **availability-based Capacity Charge** in LKR/MW/month, flat over the
contract term, with no per-kWh energy revenue (CEB dispatches the asset; the only
energy-linked cashflow is a one-way liquidated damage to CEB).

This module resolves ``type: bess`` technologies declared under
``generation.technologies`` and computes that capacity-charge revenue per operating
year. The cashflow adds the result to (generation) revenue. Absent any ``type: bess``
block it returns ``None`` / ``0.0``, so a wind/solar-only run is **byte-identical**.

Revenue, per BESS, per year within the contract term::

    annual_lkr = R_lkr_per_mw_month * power_mw * 12 * availability_factor * dispatchable_ratio

where ``R`` is the bid Capacity Charge Rate. ``availability_factor`` (default ``1.0``)
derates the charge when monthly availability falls below the 97% guarantee — at or
above 97% the tender applies no availability derate, hence the ``1.0`` default.
``dispatchable_ratio`` (default ``1.0``) is a STATIC MDSC derate (a constant haircut over
the whole life). Both ``availability_factor`` and ``dispatchable_ratio`` are derate factors
that must lie in ``[0, 1]``; a value outside that range is a config error and **raises** (it
is not silently clamped). The charge is **flat — no escalation** — per the tender, paid for
``contract_years`` (then zero).

A separate, TIME-VARYING degradation lever ``revenue.mdsc_fade_pct_annual`` (default ``0.0``
→ no fade → byte-identical) models the year-over-year state-of-health decay:
``soh(t) = max(mdsc_floor_soh, (1 - mdsc_fade_pct_annual) ** t)`` (0-based operating year
``t``; floor default 0.70). The yearly revenue is the flat charge × ``soh(t)``, so a scenario
that opts in sees the BESS revenue DECLINE over life (and, with an augmentation schedule,
recover after a cell top-up — see ``mdsc_soh_for_year``). The static ``dispatchable_ratio``
and the year-indexed ``soh(t)`` multiply.

STATE-OF-HEALTH MODELS (``revenue.soh_model``, default ``geometric``)
---------------------------------------------------------------------

The default degradation curve is a single GEOMETRIC fade above:
``soh(t) = (1 - mdsc_fade_pct_annual) ** t`` — one blended rate that lumps calendar and
cycle aging together. A scenario can OPT IN to a separable **calendar + cycle** curve by
setting ``revenue.soh_model: separable_calendar_cycle`` (absent ⇒ ``geometric`` ⇒
byte-identical). This follows the NREL **BLAST** (Battery Lifetime Analysis and Simulation
Tool; Smith et al., NREL, the lifetime model behind SAM's battery module), which separates
**calendar aging** (capacity loss driven by elapsed time, independent of use) from **cycle
aging** (capacity loss driven by charge/discharge throughput). Here the two loss channels
superpose linearly per fade-origin-relative year ``n``::

    efc_per_year = cycles_per_year * depth_of_discharge      (equivalent full cycles/yr)
    annual_fade  = calendar_fade_pct_annual + cycle_fade_pct_per_efc * efc_per_year
    soh(n)       = max(mdsc_floor_soh, base_soh - annual_fade * n)

with ``calendar_fade_pct_annual`` (loss/yr from time) and ``cycle_fade_pct_per_efc`` (loss
per equivalent full cycle) supplied via ``revenue.*``. The two models are MUTUALLY
EXCLUSIVE: ``mdsc_fade_pct_annual`` belongs to ``geometric`` only, and the calendar/cycle
keys to ``separable_calendar_cycle`` only — mixing them (or an unknown ``soh_model``) is a
config error and raises (CESSPIT fail-loud; no silent precedence). ``mdsc_floor_soh`` and
the ``augmentation_schedule`` restore semantics apply identically to both models (the floor
still bounds; an augmentation still resets the fade origin to ``restore_to_soh``). The
per-year ``efc_per_year`` throughput uses the SAME ``cycles_per_year`` / depth-of-discharge
the LCOS energy basis uses, so the revenue and LCOS SoH curves can never diverge — both go
through the single source of truth :func:`mdsc_soh_for_year`.

NB: the round-trip-efficiency and functional-performance liquidated damages, and a
sub-97% availability month, are *downside* levers; they are exposed here as optional
multipliers (``availability_factor`` / ``dispatchable_ratio``) rather than modelled
from a dispatch simulation, which the engine does not run. BESS-2 (#486): a scenario that
has a measured/projected monthly availability can OPT IN to the tender's liquidated-damages
derate ``clip(1 - 2*(0.97 - MA), 0, 1)`` by supplying ``revenue.monthly_availability_pct``
in place of the static ``availability_factor`` (absent -> the static factor, unchanged).

This module covers two ``revenue.model`` values: ``capacity_charge`` (above) and
``energy_tariff`` — a BESS charged by an existing solar PV plant and paid a flat tariff
for night-peak energy exported (the CEB Solar+BESS night-peak scheme, 45.80 LKR/kWh)::

    annual_lkr = energy_mwh × 1000 × cycles_per_year × round_trip_efficiency
                 × availability_factor × tariff_lkr_per_kwh

over ``contract_years`` (``cycles_per_year`` defaults to 365 — one cycle/day;
``round_trip_efficiency`` to 0.85, NREL ATB 2024, #588). BESS-6 (#486): the charging energy carries NO cost here
because the scheme charges the BESS from a SEPARATE co-located solar PV plant the EPC owns;
``round_trip_efficiency`` already books the dispatch loss, so a charging-cost line would
double-count. An ``energy_tariff`` block may declare ``escalable_om_lkr_per_kwh``, the part of
``tariff_lkr_per_kwh`` that the regulator indexes yearly (L-9). That part then moves with the
scenario's ``tariff.om_indexation`` index (``finance.tariff_indexation``), and the rest stays
flat. A block that declares it in a scenario without the index is refused by the cashflow
engine. Without it, the tariff is flat, byte-identical to the prior behaviour. Out of scope: the Kolonnawa 100 MW single-site
project — a CEB-owned night-peak supply procured via an EPC contract, i.e. a
construction-margin deal, not an operational tolling/tariff stream, so it does not belong
on this operational cashflow path at all.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import yaml

from analytics.storage_sizing import BessSizing

from .tariff_indexation import OmIndexation

#: The explicit per-technology type discriminator value marking a storage block.
BESS_TYPE = "bess"

#: Revenue models this module understands.
#:
#: * ``capacity_charge`` — availability tolling: ``R × power_mw × 12`` (LKR/MW/month),
#:   the CEB distributed standalone-BESS tender.
#: * ``energy_tariff`` — a BESS charged by an existing solar PV plant, paid a flat tariff
#:   for night-peak energy exported: ``energy_mwh × 1000 × cycles_per_year × RTE ×
#:   tariff_lkr_per_kwh`` (the CEB Solar+BESS night-peak scheme, 45.80 LKR/kWh).
#: * ``held`` — non-revenue-producing storage block (e.g. grid-forming / black-start
#:   reserve); earns ``0.0`` LKR/yr while still carrying SoH, standby, augmentation, and
#:   BOL-overbuild diagnostics.
#: * ``capacity_charge_plus_night_peak`` — combined availability capacity charge plus
#:   DoD-weighted night-peak energy tariff export stream.
SUPPORTED_BESS_REVENUE_MODELS = (
    "capacity_charge",
    "energy_tariff",
    "held",
    "capacity_charge_plus_night_peak",
)

#: Canonical schema tag for external BESS performance profile YAML files.
BESS_PROFILE_SCHEMA = "dutchbay.bess_profile.v1"
REPO_ROOT = Path(__file__).resolve().parents[1]

logger = logging.getLogger(__name__)

_MONTHS_PER_YEAR = 12.0
_KWH_PER_MWH = 1000.0
_KW_PER_MW = 1000.0  # arch01: SI kW per MW unit conversion
_MAX_STANDBY_HOURS_PER_YEAR = 8784.0  # arch01: leap-year calendar hours (366 * 24)
#: Fallback values when a scenario's revenue block does not declare the key (GWTF ARCH-01).
#: They used to be literals here; each now lives in ``config/bess_revenue/defaults.yaml``
#: with the source its comment cited (cycles 365/yr; RTE 0.85 NREL ATB 2024, #588; SoH floor
#: 0.70 LFP warranty threshold; DoD 0.80 / 0.40; CEB tender LD 97% guarantee, 2x per point;
#: standby hours 8760/yr non-leap calendar year).
BESS_REVENUE_DEFAULTS_PATH = REPO_ROOT / "config" / "bess_revenue" / "defaults.yaml"
BESS_REVENUE_DEFAULTS_SCHEMA = "dutchbay.bess_revenue.defaults.v1"
_BESS_REVENUE_DEFAULT_KEYS = (
    "cycles_per_year",
    "round_trip_efficiency",
    "mdsc_floor_soh",
    "depth_of_discharge_capacity_charge",
    "depth_of_discharge_energy_tariff",
    "ld_availability_guarantee",
    "ld_derate_per_point",
    "standby_hours_per_year",
)
_BESS_REVENUE_FRACTION_KEYS = frozenset(
    {
        "round_trip_efficiency",
        "mdsc_floor_soh",
        "depth_of_discharge_capacity_charge",
        "depth_of_discharge_energy_tariff",
        "ld_availability_guarantee",
    }
)


def load_bess_revenue_defaults(
    path: Path = BESS_REVENUE_DEFAULTS_PATH,
) -> Dict[str, float]:
    """Load the governed BESS revenue fallback values, fail-closed.

    Every key in ``_BESS_REVENUE_DEFAULT_KEYS`` (and no other) must be present with a finite
    positive ``value`` and a non-empty ``source``; fractions must lie in (0, 1].
    """
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if (
        not isinstance(raw, Mapping)
        or raw.get("schema") != BESS_REVENUE_DEFAULTS_SCHEMA
    ):
        raise ValueError(f"{path}: schema must be {BESS_REVENUE_DEFAULTS_SCHEMA}")
    block = raw.get("defaults")
    if not isinstance(block, Mapping) or set(block) != set(_BESS_REVENUE_DEFAULT_KEYS):
        raise ValueError(
            f"{path}: defaults must hold exactly {sorted(_BESS_REVENUE_DEFAULT_KEYS)}"
        )
    values: Dict[str, float] = {}
    for key in _BESS_REVENUE_DEFAULT_KEYS:
        entry = block[key]
        value = entry.get("value") if isinstance(entry, Mapping) else None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or float(value) <= 0.0
            or (key in _BESS_REVENUE_FRACTION_KEYS and float(value) > 1.0)
        ):
            raise ValueError(
                f"{path}: defaults.{key}.value must be a finite number > 0"
            )
        if not str(entry.get("source") or "").strip():
            raise ValueError(f"{path}: defaults.{key}.source must name its source")
        values[key] = float(value)
    return values


_BESS_REVENUE_DEFAULTS = load_bess_revenue_defaults()
#: Default cycles/year for an energy-tariff BESS (one charge/discharge per day).
_DEFAULT_CYCLES_PER_YEAR = _BESS_REVENUE_DEFAULTS["cycles_per_year"]
#: Default AC-AC round-trip efficiency. This is the CANONICAL constant; ``finance.bess_lcos``
#: imports it (single source of truth). Overridable per scenario via
#: ``revenue.round_trip_efficiency``.
_DEFAULT_ROUND_TRIP_EFFICIENCY = _BESS_REVENUE_DEFAULTS["round_trip_efficiency"]
#: Default lower bound on the year-indexed state-of-health (MDSC) curve: soh(t) floors here
#: rather than extrapolating past the LFP warranty threshold. Overridable per scenario via
#: ``revenue.mdsc_floor_soh``.
_DEFAULT_MDSC_FLOOR_SOH = _BESS_REVENUE_DEFAULTS["mdsc_floor_soh"]
#: CEB standalone-BESS tender: guaranteed monthly availability and LD derate per point.
_LD_AVAILABILITY_GUARANTEE = _BESS_REVENUE_DEFAULTS["ld_availability_guarantee"]
_LD_DERATE_PER_POINT = _BESS_REVENUE_DEFAULTS["ld_derate_per_point"]
#: Default calendar hours per year for auxiliary standby / converter idle-loss exposure.
_DEFAULT_STANDBY_HOURS_PER_YEAR = _BESS_REVENUE_DEFAULTS["standby_hours_per_year"]

#: State-of-health degradation model selector values (``revenue.soh_model``).
#:
#: * ``geometric`` (default, absent) — one blended geometric rate
#:   ``soh(t) = (1 - mdsc_fade_pct_annual) ** t`` (calendar+cycle lumped).
#: * ``separable_calendar_cycle`` — NREL-BLAST-style separable calendar + cycle aging
#:   (calendar loss ∝ time, cycle loss ∝ equivalent-full-cycle throughput; superposed
#:   linearly). See the module docstring.
#: * ``tabular_curve`` — OEM/profile year-indexed SoH curve supplied inline via
#:   ``revenue.soh_curve`` or via ``revenue.profile_path`` (``dutchbay.bess_profile.v1``).
_SOH_MODEL_GEOMETRIC = "geometric"
_SOH_MODEL_SEPARABLE = "separable_calendar_cycle"
_SOH_MODEL_TABULAR = "tabular_curve"
SUPPORTED_SOH_MODELS = (
    _SOH_MODEL_GEOMETRIC,
    _SOH_MODEL_SEPARABLE,
    _SOH_MODEL_TABULAR,
)
#: The ``revenue.*`` keys that belong to each SoH model (used to reject cross-model mixing).
_GEOMETRIC_ONLY_KEYS = ("mdsc_fade_pct_annual",)
_SEPARABLE_ONLY_KEYS = ("calendar_fade_pct_annual", "cycle_fade_pct_per_efc")
_TABULAR_ONLY_KEYS = ("soh_curve", "profile_path")
_STANDBY_KEYS = (
    "standby_load_kw",
    "converter_idle_loss_pct",
    "standby_hours_per_year",
    "standby_tariff_lkr_per_kwh",
    "standby_tariff_from_scenario_tariff",
)
#: Default depth-of-discharge, by revenue model, for the separable model's equivalent-full-
#: cycle throughput. A capacity-charge (availability) BESS is dispatched deep on call
#: (0.80); an energy-tariff night-peak BESS does a shallower daily partial shift (0.40).
#: These are the CANONICAL DoD defaults; :mod:`finance.bess_lcos` imports them (single source
#: of truth) so the LCOS energy basis and the separable-cycle throughput cannot drift apart.
#: Overridable per scenario via ``revenue.depth_of_discharge``.
_DEFAULT_DOD_CAPACITY_CHARGE = _BESS_REVENUE_DEFAULTS[
    "depth_of_discharge_capacity_charge"
]
_DEFAULT_DOD_ENERGY_TARIFF = _BESS_REVENUE_DEFAULTS["depth_of_discharge_energy_tariff"]


def _nested_get(config: Mapping[str, Any], *path: str) -> Any:
    """Walk a nested mapping by ``path``; return ``None`` on any miss."""
    cur: Any = config
    for key in path:
        if not isinstance(cur, Mapping):
            return None
        cur = cur.get(key)
    return cur


def _as_float(value: Any) -> Optional[float]:
    """Coerce a config scalar to ``float``; ``None`` for absent/non-numeric/bool/non-finite.

    NaN and ±inf return ``None`` so they are caught by the callers' fail-loud guards
    rather than silently poisoning the capacity charge (and thence CFADS/IRR/DSCR).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        coerced = float(value)
        return coerced if math.isfinite(coerced) else None
    return None


def _unit_factor(value: Any, *, tech: str, field: str) -> float:
    """Validate a downside multiplier in ``[0, 1]``; default ``1.0`` when absent.

    Both BESS downside levers (``availability_factor``, ``dispatchable_ratio``) are
    derate factors bounded by ``[0, 1]``. A value outside that range (e.g. ``97``
    instead of ``0.97``, or a stray sign) is a config error and **raises** rather than
    silently inflating or negating the capacity charge (CESSPIT fail-loud), symmetric
    with the module's other guards.
    """
    coerced = _as_float(value)
    if coerced is None:
        if value is None:
            return 1.0
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.{field}={value!r} is not "
            "numeric; it is a derate factor in [0, 1] (e.g. 0.97)."
        )
    if not 0.0 <= coerced <= 1.0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.{field}={coerced} is out of "
            "range; it is a derate factor and must be in [0, 1] (e.g. 0.97, not 97)."
        )
    return coerced


def _fade_rate(value: Any, *, tech: str) -> float:
    """Validate the annual MDSC fade rate in ``[0, 1)``; default ``0.0`` when absent.

    ``0.0`` (the absent default) means NO year-over-year fade, so a scenario that does not
    opt in is byte-identical. A value outside ``[0, 1)`` (e.g. ``1.1`` for 1.1% mis-entered
    as a percent instead of the decimal ``0.011``, or a value ``>= 1`` that would zero the
    asset in one year) is a config error and **raises** (CESSPIT fail-loud).
    """
    coerced = _as_float(value)
    if coerced is None:
        if value is None:
            return 0.0
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.mdsc_fade_pct_annual={value!r} "
            "is not numeric; it is a decimal annual fade rate (e.g. 0.011 for 1.1%/yr)."
        )
    if not 0.0 <= coerced < 1.0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.mdsc_fade_pct_annual={coerced} is "
            "out of range; it is a decimal annual fade rate in [0, 1) (e.g. 0.011 for "
            "1.1%/yr, not 1.1)."
        )
    return coerced


def _separable_fade_rate(value: Any, *, tech: str, field: str) -> float:
    """Validate a separable-model fade rate in ``[0, 1)``; default ``0.0`` when absent.

    Both separable channels (``calendar_fade_pct_annual`` per year, ``cycle_fade_pct_per_efc``
    per equivalent full cycle) are decimal fractional loss rates. ``0.0`` (absent) means that
    channel contributes no fade. A value outside ``[0, 1)`` (e.g. ``1.1`` for a percent
    mis-entered as a whole number instead of the decimal, or ``>= 1`` which would erase the
    asset in a single unit) is a config error and **raises** (CESSPIT fail-loud), symmetric
    with ``_fade_rate`` for the geometric model.
    """
    coerced = _as_float(value)
    if coerced is None:
        if value is None:
            return 0.0
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.{field}={value!r} is not "
            "numeric; it is a decimal fractional fade rate (e.g. 0.02 for 2%)."
        )
    if not 0.0 <= coerced < 1.0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.{field}={coerced} is out of "
            "range; it is a decimal fractional fade rate in [0, 1) (e.g. 0.02 for 2%, "
            "not 2)."
        )
    return coerced


def _cycles_per_year(
    value: Any,
    *,
    tech: str,
    duration_h: float,
    depth_of_discharge: Optional[float] = None,
) -> float:
    """Validate ``revenue.cycles_per_year``; the configured default when absent.

    One reader for the export revenue and the separable aging model, so the two cannot
    differ. A value that is there but is not a positive finite number is refused: read as
    absent, it earned the default's revenue (#3061).

    More cycles than fit in a year (each one discharges for ``duration_h`` hours at rated
    power, less at a stated ``depth_of_discharge``, and takes at least as long to charge)
    give a warning and still price. They are not refused, because the wind battery study
    (``analytics.wind.wind_bess_options``) states the energy paid at its peak rate this way,
    and that energy includes wind power that never passes through the battery.
    """
    if value is None:
        return _DEFAULT_CYCLES_PER_YEAR
    coerced = _as_float(value)
    if coerced is None or coerced <= 0.0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.cycles_per_year={value!r} must "
            "be a positive number (cycles/year)."
        )
    hours_per_cycle = 2.0 * duration_h
    if depth_of_discharge is not None:
        hours_per_cycle *= depth_of_discharge
    if coerced * hours_per_cycle > _MAX_STANDBY_HOURS_PER_YEAR:
        logger.warning(
            "generation.technologies['%s'].revenue.cycles_per_year=%r does not fit in a "
            "year: a cycle takes at least %g hours to charge and discharge, and a year has "
            "%g. The revenue counts more energy than the battery can deliver.",
            tech,
            value,
            hours_per_cycle,
            _MAX_STANDBY_HOURS_PER_YEAR,
        )
    return coerced


def _validate_unit_curve(
    raw: Any,
    *,
    field: str,
    require_non_increasing: bool = False,
) -> Tuple[float, ...]:
    """Validate a non-empty curve of finite values in ``(0, 1]``."""
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError(f"{field} must be a non-empty sequence of numbers in (0, 1].")
    values: List[float] = []
    for idx, item in enumerate(raw):
        coerced = _as_float(item)
        if coerced is None or not 0.0 < coerced <= 1.0:
            raise ValueError(
                f"{field}[{idx}]={item!r} must be a finite number in (0, 1]."
            )
        if require_non_increasing and values and coerced > values[-1]:
            raise ValueError(
                f"{field}[{idx}]={coerced} increases above prior entry "
                f"{values[-1]}; SoH curves must be non-increasing."
            )
        values.append(coerced)
    return tuple(values)


def load_bess_profile(
    profile_path: str | Path,
    *,
    allow_external: bool = False,
) -> Dict[str, Any]:
    """Load and validate an external ``dutchbay.bess_profile.v1`` YAML profile.

    By default (``allow_external=False``), BOTH relative and absolute paths must reside
    inside ``REPO_ROOT`` with zero symlink components anywhere along the relative path.
    ``resolve_bess_specs`` never sets ``allow_external=True``.

    Args:
        profile_path: Path to the profile YAML (must stay inside ``REPO_ROOT`` unless
            ``allow_external=True`` is explicitly passed by a test/tool).
        allow_external: Permit absolute paths outside ``REPO_ROOT`` (default ``False``).

    Returns:
        Normalized profile mapping with validated ``soh_curve`` (and optional
        ``rte_ac_incl_aux_curve``, ``bol_usable_ratio``, ``installed_energy_mwh``).

    Raises:
        ValueError: Missing file, symlink component, path escape, invalid YAML, wrong
            schema, or invalid curve/scalar fields.
    """
    raw_str = str(profile_path).strip()
    if not raw_str:
        raise ValueError("profile_path must be a non-empty file path.")
    candidate_input = Path(raw_str)
    repo_root_resolved = REPO_ROOT.resolve()
    if not allow_external:
        if candidate_input.is_absolute():
            if candidate_input.is_relative_to(REPO_ROOT):
                rel_parts = candidate_input.relative_to(REPO_ROOT).parts
                base_root = REPO_ROOT
            elif candidate_input.is_relative_to(repo_root_resolved):
                rel_parts = candidate_input.relative_to(repo_root_resolved).parts
                base_root = repo_root_resolved
            else:
                raise ValueError(
                    f"profile_path={profile_path!r} escapes repository root {REPO_ROOT}."
                )
        else:
            rel_parts = candidate_input.parts
            base_root = REPO_ROOT
        cursor = base_root
        for part in rel_parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(
                    f"profile_path={profile_path!r} traverses a symlink at {cursor}."
                )
        candidate = base_root.joinpath(*rel_parts)
        resolved = candidate.resolve()
        if not resolved.is_relative_to(repo_root_resolved):
            raise ValueError(
                f"profile_path={profile_path!r} escapes repository root {REPO_ROOT}."
            )
    else:
        candidate = (
            candidate_input
            if candidate_input.is_absolute()
            else (REPO_ROOT / candidate_input)
        )
        for node in (candidate, *candidate.parents):
            if node.is_symlink():
                raise ValueError(
                    f"profile_path={profile_path!r} traverses a symlink at {node}."
                )
        resolved = candidate.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise ValueError(
            f"profile_path={profile_path!r} does not exist or is not a regular file."
        )
    try:
        parsed = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Failed to read BESS profile YAML {profile_path!r}.") from exc
    if not isinstance(parsed, Mapping):
        raise ValueError(f"{profile_path}: profile YAML root must be a mapping.")
    if parsed.get("schema") != BESS_PROFILE_SCHEMA:
        raise ValueError(
            f"{profile_path}: schema must be {BESS_PROFILE_SCHEMA!r}, got "
            f"{parsed.get('schema')!r}."
        )
    profile = dict(parsed)
    profile["soh_curve"] = _validate_unit_curve(
        parsed.get("soh_curve"),
        field=f"{profile_path}:soh_curve",
        require_non_increasing=True,
    )
    if parsed.get("rte_ac_incl_aux_curve") is not None:
        profile["rte_ac_incl_aux_curve"] = _validate_unit_curve(
            parsed.get("rte_ac_incl_aux_curve"),
            field=f"{profile_path}:rte_ac_incl_aux_curve",
            require_non_increasing=False,
        )
    if parsed.get("bol_usable_ratio") is not None:
        ratio = _as_float(parsed.get("bol_usable_ratio"))
        if ratio is None or not 0.0 < ratio <= 1.0:
            raise ValueError(
                f"{profile_path}:bol_usable_ratio={parsed.get('bol_usable_ratio')!r} "
                "must be a finite number in (0, 1]."
            )
        profile["bol_usable_ratio"] = ratio
    if parsed.get("installed_energy_mwh") is not None:
        installed = _as_float(parsed.get("installed_energy_mwh"))
        if installed is None or installed <= 0.0:
            raise ValueError(
                f"{profile_path}:installed_energy_mwh="
                f"{parsed.get('installed_energy_mwh')!r} must be a positive number."
            )
        profile["installed_energy_mwh"] = installed
    return profile


def _resolve_soh_model(
    revenue: Mapping[str, Any],
    *,
    tech: str,
    default_depth_of_discharge: float,
    duration_h: float,
) -> Tuple[str, float]:
    """Resolve the SoH degradation model and its ANNUAL fade rate (CESSPIT fail-loud).

    Returns ``(soh_model, annual_fade_rate)`` where ``annual_fade_rate`` is the per-year
    fractional capacity loss the year-indexed curve applies:

    * ``geometric`` (default / ``revenue.soh_model`` absent) — ``annual_fade_rate`` is
      ``mdsc_fade_pct_annual`` (the compounding ``(1 - rate) ** t`` base), default ``0.0``
      ⇒ no fade ⇒ byte-identical.
    * ``separable_calendar_cycle`` — the linear superposition
      ``calendar_fade_pct_annual + cycle_fade_pct_per_efc * cycles_per_year *
      depth_of_discharge`` (NREL BLAST: calendar aging ∝ time + cycle aging ∝ equivalent
      full cycles).
    * ``tabular_curve`` — external or inline year-indexed SoH curve; returns ``0.0`` for
      ``annual_fade_rate`` because degradation is read from ``soh_curve``.

    The three models are mutually exclusive: a key that belongs to another model raises
    (no silent precedence), as does an unknown ``soh_model`` value. For the separable model
    the equivalent-full-cycle throughput ``cycles_per_year * depth_of_discharge`` uses the
    SAME inputs (and defaults) the LCOS energy basis uses — ``default_depth_of_discharge`` is
    the caller-supplied per-model DoD default — so the revenue and LCOS SoH curves stay
    coupled. Throughput is resolved ONLY for the separable model, so the default geometric
    path keeps its exact prior validation surface (byte-identical).
    """
    soh_model_raw = revenue.get("soh_model")
    soh_model = _SOH_MODEL_GEOMETRIC if soh_model_raw is None else soh_model_raw
    if soh_model not in SUPPORTED_SOH_MODELS:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.soh_model={soh_model_raw!r} is "
            f"not supported; expected one of {SUPPORTED_SOH_MODELS}."
        )

    if soh_model == _SOH_MODEL_GEOMETRIC:
        # Cross-model keys are a mis-configuration — fail loud rather than silently ignore
        # separable or tabular keys under the geometric model.
        for key in (*_SEPARABLE_ONLY_KEYS, *_TABULAR_ONLY_KEYS):
            if revenue.get(key) is not None:
                owner_model = (
                    _SOH_MODEL_SEPARABLE
                    if key in _SEPARABLE_ONLY_KEYS
                    else _SOH_MODEL_TABULAR
                )
                raise ValueError(
                    f"generation.technologies['{tech}'].revenue.{key} is a "
                    f"'{owner_model}' key but soh_model is "
                    f"'{_SOH_MODEL_GEOMETRIC}' (the default); set "
                    f"soh_model: {owner_model} to use it, or remove the key."
                )
        annual = _fade_rate(revenue.get("mdsc_fade_pct_annual"), tech=tech)
        return _SOH_MODEL_GEOMETRIC, annual

    if soh_model == _SOH_MODEL_TABULAR:
        for key in (*_GEOMETRIC_ONLY_KEYS, *_SEPARABLE_ONLY_KEYS):
            if revenue.get(key) is not None:
                raise ValueError(
                    f"generation.technologies['{tech}'].revenue.{key} cannot be "
                    f"combined with soh_model: '{_SOH_MODEL_TABULAR}'; remove the key "
                    "or switch soh_model."
                )
        return _SOH_MODEL_TABULAR, 0.0

    # separable_calendar_cycle
    for key in (*_GEOMETRIC_ONLY_KEYS, *_TABULAR_ONLY_KEYS):
        if revenue.get(key) is not None:
            raise ValueError(
                f"generation.technologies['{tech}'].revenue.{key} cannot be combined "
                f"with soh_model: '{_SOH_MODEL_SEPARABLE}'; use "
                "calendar_fade_pct_annual / cycle_fade_pct_per_efc instead, or remove "
                "the key."
            )
    calendar = _separable_fade_rate(
        revenue.get("calendar_fade_pct_annual"),
        tech=tech,
        field="calendar_fade_pct_annual",
    )
    cycle = _separable_fade_rate(
        revenue.get("cycle_fade_pct_per_efc"),
        tech=tech,
        field="cycle_fade_pct_per_efc",
    )
    dod_raw = revenue.get("depth_of_discharge")
    depth_of_discharge = (
        default_depth_of_discharge
        if dod_raw is None
        else _unit_factor(dod_raw, tech=tech, field="depth_of_discharge")
    )
    cycles_per_year = _cycles_per_year(
        revenue.get("cycles_per_year"),
        tech=tech,
        duration_h=duration_h,
        depth_of_discharge=depth_of_discharge,
    )
    efc_per_year = cycles_per_year * depth_of_discharge
    annual = calendar + cycle * efc_per_year
    if not 0.0 <= annual < 1.0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue: the separable annual fade rate "
            f"(calendar {calendar} + cycle {cycle} * {efc_per_year:g} EFC/yr = {annual}) "
            "is out of range; the combined per-year capacity loss must be in [0, 1)."
        )
    return _SOH_MODEL_SEPARABLE, annual


def _resolve_tabular_profile_and_curve(
    revenue: Mapping[str, Any], *, tech: str
) -> Tuple[Tuple[float, ...], Optional[str], Optional[Dict[str, Any]]]:
    """Resolve inline ``soh_curve`` or external ``profile_path`` for ``tabular_curve``."""
    raw_curve = revenue.get("soh_curve")
    raw_profile = revenue.get("profile_path")
    has_inline = raw_curve is not None
    has_profile = raw_profile is not None
    if has_inline and has_profile:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue must supply EITHER 'soh_curve' "
            "OR 'profile_path' for soh_model 'tabular_curve', not both."
        )
    if not has_inline and not has_profile:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue with soh_model 'tabular_curve' "
            "requires either 'soh_curve' or 'profile_path'."
        )
    if has_inline:
        curve = _validate_unit_curve(
            raw_curve,
            field=f"generation.technologies['{tech}'].revenue.soh_curve",
            require_non_increasing=True,
        )
        return curve, None, None
    if not isinstance(raw_profile, str) or not raw_profile.strip():
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.profile_path must be a "
            "non-empty string path."
        )
    profile = load_bess_profile(raw_profile)
    return profile["soh_curve"], raw_profile, profile


def _resolve_optional_block_or_revenue_scalar(
    block: Mapping[str, Any],
    revenue: Mapping[str, Any],
    *,
    tech: str,
    field: str,
) -> Any:
    """Return ``field`` from either ``revenue`` or ``block``; reject duplicate definitions."""
    rev_val = revenue.get(field)
    blk_val = block.get(field)
    if rev_val is not None and blk_val is not None:
        raise ValueError(
            f"generation.technologies['{tech}'] declares '{field}' in both the "
            "technology block and its 'revenue' mapping; declare it in one place only."
        )
    return rev_val if rev_val is not None else blk_val


def _resolve_standby_fields(
    block: Mapping[str, Any],
    revenue: Mapping[str, Any],
    *,
    tech: str,
    power_mw: float,
) -> Dict[str, Any]:
    """Validate optional auxiliary standby and converter idle-loss settings."""
    standby_block_raw = block.get("standby")
    if standby_block_raw is not None and not isinstance(standby_block_raw, Mapping):
        raise ValueError(
            f"generation.technologies['{tech}'].standby must be a mapping when set."
        )
    standby_block: Mapping[str, Any] = standby_block_raw or {}
    merged: Dict[str, Any] = {}
    for key in _STANDBY_KEYS:
        rev_val = revenue.get(key)
        st_val = standby_block.get(key)
        if rev_val is not None and st_val is not None:
            raise ValueError(
                f"generation.technologies['{tech}'] declares '{key}' in both 'revenue' "
                "and 'standby'; declare each standby key in one place only."
            )
        merged[key] = rev_val if rev_val is not None else st_val

    load_raw = merged["standby_load_kw"]
    standby_load_kw = 0.0 if load_raw is None else _as_float(load_raw)
    if standby_load_kw is None or standby_load_kw < 0.0:
        raise ValueError(
            f"generation.technologies['{tech}'].standby_load_kw={load_raw!r} must be "
            "a finite non-negative number."
        )

    idle_raw = merged["converter_idle_loss_pct"]
    converter_idle_loss_pct = (
        0.0
        if idle_raw is None
        else _unit_factor(idle_raw, tech=tech, field="converter_idle_loss_pct")
    )

    hours_raw = merged["standby_hours_per_year"]
    standby_hours_per_year = (
        _DEFAULT_STANDBY_HOURS_PER_YEAR if hours_raw is None else _as_float(hours_raw)
    )
    if (
        standby_hours_per_year is None
        or not 0.0 <= standby_hours_per_year <= _MAX_STANDBY_HOURS_PER_YEAR
    ):
        raise ValueError(
            f"generation.technologies['{tech}'].standby_hours_per_year="
            f"{hours_raw!r} must be in [0, {_MAX_STANDBY_HOURS_PER_YEAR:g}]."
        )

    use_scenario_raw = merged["standby_tariff_from_scenario_tariff"]
    if use_scenario_raw is None:
        use_scenario_tariff = False
    elif isinstance(use_scenario_raw, bool):
        use_scenario_tariff = use_scenario_raw
    else:
        raise ValueError(
            f"generation.technologies['{tech}'].standby_tariff_from_scenario_tariff="
            f"{use_scenario_raw!r} must be a boolean."
        )

    tariff_raw = merged["standby_tariff_lkr_per_kwh"]
    standby_tariff: Optional[float] = None
    if tariff_raw is not None:
        standby_tariff = _as_float(tariff_raw)
        if standby_tariff is None or standby_tariff < 0.0:
            raise ValueError(
                f"generation.technologies['{tech}'].standby_tariff_lkr_per_kwh="
                f"{tariff_raw!r} must be a finite non-negative number."
            )

    if standby_tariff is not None and use_scenario_tariff:
        raise ValueError(
            f"generation.technologies['{tech}']: standby_tariff_lkr_per_kwh and "
            "standby_tariff_from_scenario_tariff: true are mutually exclusive."
        )

    total_standby_kw = standby_load_kw + converter_idle_loss_pct * power_mw * _KW_PER_MW
    if (
        total_standby_kw > 0.0
        and standby_hours_per_year > 0.0
        and standby_tariff is None
        and not use_scenario_tariff
    ):
        raise ValueError(
            f"generation.technologies['{tech}'] declares positive standby load "
            f"({total_standby_kw:g} kW over {standby_hours_per_year:g} h/yr) without "
            "'standby_tariff_lkr_per_kwh' or "
            "'standby_tariff_from_scenario_tariff: true'."
        )

    return {
        "standby_load_kw": standby_load_kw,
        "converter_idle_loss_pct": converter_idle_loss_pct,
        "standby_hours_per_year": standby_hours_per_year,
        "standby_tariff_lkr_per_kwh": standby_tariff,
        "standby_tariff_from_scenario_tariff": use_scenario_tariff,
        "total_standby_kw": total_standby_kw,
    }


def _resolve_capacity_charge_fields(
    spec: Dict[str, Any], revenue: Mapping[str, Any], *, tech: str
) -> None:
    """Validate and store ``capacity_charge`` parameters on ``spec``."""
    r_lkr = _as_float(revenue.get("capacity_charge_lkr_per_mw_month"))
    if r_lkr is None or r_lkr < 0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue."
            "capacity_charge_lkr_per_mw_month must be a non-negative number "
            "(LKR/MW/month, the bid Capacity Charge Rate)."
        )
    spec["r_lkr_per_mw_month"] = r_lkr
    spec["dispatchable_ratio"] = _unit_factor(
        revenue.get("dispatchable_ratio"),
        tech=tech,
        field="dispatchable_ratio",
    )


def _resolve_night_peak_fields(
    spec: Dict[str, Any],
    revenue: Mapping[str, Any],
    *,
    tech: str,
    require_dod: bool,
) -> None:
    """Validate and store night-peak ``energy_tariff`` parameters on ``spec``."""
    tariff = _as_float(revenue.get("tariff_lkr_per_kwh"))
    if tariff is None or tariff < 0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.tariff_lkr_per_kwh must "
            "be a non-negative number (the night-peak export tariff)."
        )
    rte_raw = revenue.get("round_trip_efficiency")
    if rte_raw is None:
        rte_curve = spec.get("rte_curve")
        spec["round_trip_efficiency"] = (
            float(rte_curve[0]) if rte_curve else _DEFAULT_ROUND_TRIP_EFFICIENCY
        )
    else:
        spec["round_trip_efficiency"] = _unit_factor(
            rte_raw, tech=tech, field="round_trip_efficiency"
        )
    spec["tariff_lkr_per_kwh"] = tariff
    if require_dod:
        dod_raw = revenue.get("depth_of_discharge")
        spec["depth_of_discharge"] = (
            _DEFAULT_DOD_ENERGY_TARIFF
            if dod_raw is None
            else _unit_factor(dod_raw, tech=tech, field="depth_of_discharge")
        )
    spec["cycles_per_year"] = _cycles_per_year(
        revenue.get("cycles_per_year"),
        tech=tech,
        duration_h=spec["duration_h"],
        depth_of_discharge=spec.get("depth_of_discharge"),
    )
    escalable_raw = revenue.get("escalable_om_lkr_per_kwh")
    escalable = 0.0 if escalable_raw is None else _as_float(escalable_raw)
    if escalable is None or not 0.0 <= escalable <= tariff:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.escalable_om_lkr_per_kwh="
            f"{escalable_raw!r} must be a number in [0, tariff_lkr_per_kwh="
            f"{tariff}] (the indexed O&M part of the tariff)."
        )
    spec["escalable_om_lkr_per_kwh"] = escalable


def _resolve_augmentation_events(value: Any, *, tech: str) -> List[Dict[str, Any]]:
    """Validate ``revenue.augmentation_schedule`` into a sorted list of events.

    Each event is ``{year, capex_usd[, restore_to_soh]}`` — a mid-life cell top-up that
    (a) incurs ``capex_usd`` (USD) in 1-based operating ``year`` and (b) restores the
    state-of-health to ``restore_to_soh`` (default ``1.0``), after which it re-fades.
    Absent (``None``) -> ``[]`` -> no augmentation -> byte-identical. Fail-loud (CESSPIT)
    on a non-list, a bad year (not a positive whole number), a negative ``capex_usd``, or
    a ``restore_to_soh`` outside ``[0, 1]``.
    """
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.augmentation_schedule must be a "
            "list of {year, capex_usd[, restore_to_soh]} events."
        )
    events: List[Dict[str, Any]] = []
    for i, ev in enumerate(value):
        if not isinstance(ev, Mapping):
            raise ValueError(
                f"generation.technologies['{tech}'].revenue.augmentation_schedule[{i}] "
                "must be a mapping {year, capex_usd[, restore_to_soh]}."
            )
        year = _as_float(ev.get("year"))
        if year is None or year != int(year) or year < 1:
            raise ValueError(
                f"generation.technologies['{tech}'].revenue.augmentation_schedule[{i}]"
                f".year={ev.get('year')!r} must be a positive whole operating year."
            )
        capex = _as_float(ev.get("capex_usd"))
        if capex is None or capex < 0:
            raise ValueError(
                f"generation.technologies['{tech}'].revenue.augmentation_schedule[{i}]"
                ".capex_usd must be a non-negative USD amount (the cell top-up cost)."
            )
        restore_raw = ev.get("restore_to_soh")
        restore = (
            1.0
            if restore_raw is None
            else _unit_factor(restore_raw, tech=tech, field="restore_to_soh")
        )
        events.append(
            {"year": int(year), "capex_usd": capex, "restore_to_soh": restore}
        )
    events.sort(key=lambda e: e["year"])
    return events


def availability_ld_deduction_fraction(
    actual_pct: float,
    *,
    guarantee_pct: float = _LD_AVAILABILITY_GUARANTEE * 100.0,
    penalty_multiplier: float = _LD_DERATE_PER_POINT,
) -> float:
    """Return the availability liquidated-damages revenue deduction fraction in ``[0, 1]``.

    Shared source of truth across :mod:`finance.bess_revenue` and
    :mod:`finance.bess_monthly_reconciliation`: each percentage-point shortfall below
    ``guarantee_pct`` deducts ``penalty_multiplier`` percentage points of revenue,
    clamped to ``[0.0, 1.0]``.
    """
    if actual_pct >= guarantee_pct:
        return 0.0
    shortfall_points = (guarantee_pct - actual_pct) / 100.0
    return min(1.0, max(0.0, penalty_multiplier * shortfall_points))


def _ld_availability_derate(pct: Any, *, tech: str) -> float:
    """The CEB tender's liquidated-damages availability derate for a monthly availability %.

    The standalone-BESS tender guarantees 97% monthly availability with a 2x-per-point LD
    below it: ``derate = clip(1 - 2 * (0.97 - MA), 0, 1)`` where ``MA`` is the availability
    FRACTION. A month at/above 97% yields 1.0 (no penalty); 94% yields 1 - 2x0.03 = 0.94.
    This is the BESS-2 (#486) opt-in alternative to the static ``availability_factor``: it is
    used only when a scenario supplies ``revenue.monthly_availability_pct`` (a measured or
    projected %), so the committed scenarios (which do not) stay byte-identical.
    """
    ma_pct = _as_float(pct)
    if ma_pct is None or not 0.0 <= ma_pct <= 100.0:
        raise ValueError(
            f"generation.technologies['{tech}'].revenue.monthly_availability_pct={pct!r} "
            "must be a percentage in [0, 100] (e.g. 94.0 for a 94% availability month)."
        )
    return 1.0 - availability_ld_deduction_fraction(
        ma_pct,
        guarantee_pct=_LD_AVAILABILITY_GUARANTEE * 100.0,
        penalty_multiplier=_LD_DERATE_PER_POINT,
    )


def _resolve_project_life_years(config: Mapping[str, Any]) -> Optional[int]:
    """Resolve the project operating life in years from the standard config paths.

    Returns ``None`` when no life is declared (so the BESS-5 contract-years guard is a no-op
    rather than a false positive on a minimal/synthetic config).
    """
    for path in (
        ("project", "life_years"),
        ("returns", "project_life_years"),
        ("timeline", "ops_years"),
        ("project", "project_life_years"),
    ):
        v = _as_float(_nested_get(config, *path))
        if v is not None and v > 0:
            return int(v)
    return None


def resolve_bess_specs(
    config: Mapping[str, Any],
) -> Optional[List[Dict[str, Any]]]:
    """Resolve capacity-charge specs for every ``type: bess`` technology.

    Scans ``generation.technologies`` for blocks whose ``type`` is ``"bess"`` and
    builds a normalised spec per block. Returns ``None`` when no such block exists, so
    the cashflow keeps its byte-identical wind/solar behaviour.

    Each BESS block must declare ``power_mw``, ``duration_h`` and a ``revenue`` sub-block with
    ``model: capacity_charge`` and ``capacity_charge_lkr_per_mw_month``; a missing or
    non-numeric value raises (CESSPIT fail-loud — a mis-keyed BESS must not silently
    earn zero). Optional: ``revenue.contract_years`` (default ``None`` → paid for the
    full project life), ``revenue.availability_factor`` and
    ``revenue.dispatchable_ratio`` (each default ``1.0``; a derate factor that must lie
    in ``[0, 1]`` — a value outside that range raises, it is not clamped).

    Args:
        config: A loaded scenario config mapping.

    Returns:
        A list of ``{technology, power_mw, r_lkr_per_mw_month, contract_years,
        availability_factor, dispatchable_ratio}`` dicts, or ``None`` if no BESS block
        is present.

    Raises:
        ValueError: A ``type: bess`` block is malformed (missing/invalid ``power_mw``,
            ``revenue``, ``model``, or ``capacity_charge_lkr_per_mw_month``).
    """
    techs = _nested_get(config, "generation", "technologies")
    if not isinstance(techs, Mapping):
        return None

    specs: List[Dict[str, Any]] = []
    for name, block in techs.items():
        if not isinstance(block, Mapping):
            continue
        if block.get("type") != BESS_TYPE:
            # A block that declares a BESS revenue model but is NOT typed as a BESS is a
            # mis-key that would silently earn zero — fail loud (CESSPIT). A plain
            # storage block (power/energy, no BESS revenue model) is just skipped.
            rev_block = block.get("revenue")
            if (
                isinstance(rev_block, Mapping)
                and rev_block.get("model") in SUPPORTED_BESS_REVENUE_MODELS
            ):
                raise ValueError(
                    f"generation.technologies['{name}'] declares a BESS revenue model "
                    f"({rev_block.get('model')!r}) but is not type: {BESS_TYPE!r}. Add "
                    f"`type: {BESS_TYPE}`, or remove the revenue block."
                )
            continue

        try:
            sizing = BessSizing.from_mapping(block)
        except ValueError as exc:
            raise ValueError(f"generation.technologies['{name}']: {exc}") from exc
        power_mw = sizing.power_mw
        energy_mwh = sizing.energy_mwh

        revenue = block.get("revenue")
        if not isinstance(revenue, Mapping):
            raise ValueError(
                f"generation.technologies['{name}'] (type: bess) needs a 'revenue' "
                "block declaring the model and its parameters."
            )
        model = revenue.get("model")
        if model not in SUPPORTED_BESS_REVENUE_MODELS:
            raise ValueError(
                f"generation.technologies['{name}'].revenue.model={model!r} is not "
                f"supported; expected one of {SUPPORTED_BESS_REVENUE_MODELS}."
            )

        contract_years_raw = revenue.get("contract_years")
        contract_years: Optional[int] = None
        if contract_years_raw is not None:
            cy_float = _as_float(contract_years_raw)
            if cy_float is None or cy_float != int(cy_float) or cy_float <= 0:
                raise ValueError(
                    f"generation.technologies['{name}'].revenue.contract_years="
                    f"{contract_years_raw!r} is invalid; expected a positive whole "
                    "number of years."
                )
            contract_years = int(cy_float)
            # BESS-5 (#486): a BESS cannot earn its charge beyond the project's operating
            # horizon — guard contract_years against the resolved project life.
            project_life = _resolve_project_life_years(config)
            if project_life is not None and contract_years > project_life:
                raise ValueError(
                    f"generation.technologies['{name}'].revenue.contract_years="
                    f"{contract_years} exceeds the project life ({project_life} years); a "
                    "BESS contract cannot run past the project's operating horizon."
                )

        # availability_factor is a common static derate ([0, 1]). BESS-2 (#486): a scenario
        # that has actual/projected MONTHLY availability can OPT IN to the tender's
        # liquidated-damages formula via revenue.monthly_availability_pct instead of the
        # static factor. Absent (the committed case) -> the static factor -> byte-identical.
        monthly_avail = revenue.get("monthly_availability_pct")
        if monthly_avail is not None and revenue.get("availability_factor") is not None:
            raise ValueError(
                f"generation.technologies['{name}'].revenue cannot combine "
                "'monthly_availability_pct' with static 'availability_factor'; "
                "declare one availability basis only."
            )
        if monthly_avail is not None:
            availability = _ld_availability_derate(monthly_avail, tech=str(name))
        else:
            availability = _unit_factor(
                revenue.get("availability_factor"),
                tech=str(name),
                field="availability_factor",
            )
        # Year-indexed MDSC fade (default 0.0 -> no fade -> byte-identical). This is the
        # TIME-VARYING state-of-health decay, distinct from the STATIC dispatchable_ratio
        # derate above; the two multiply. floor_soh bounds the fade curve.
        #
        # The SoH model (revenue.soh_model, default 'geometric') selects the fade curve. The
        # geometric model uses mdsc_fade_pct_annual as the compounding (1-rate)**t base; the
        # opt-in 'separable_calendar_cycle' (NREL BLAST) collapses calendar + cycle aging into
        # a single per-year fade rate here (soh_annual_fade_rate) so mdsc_soh_for_year stays a
        # pure function of that rate and the model tag — one curve, honored identically by the
        # cashflow revenue path AND finance.bess_lcos. The separable cycle channel needs the
        # equivalent-full-cycle throughput; resolve cycles_per_year / depth_of_discharge the
        # SAME way finance.bess_lcos resolves its energy basis so the two curves stay coupled.
        # Throughput is resolved ONLY for the separable model so the default geometric path
        # keeps its exact prior validation surface (byte-identical).
        default_dod = (
            _DEFAULT_DOD_CAPACITY_CHARGE
            if model == "capacity_charge"
            else _DEFAULT_DOD_ENERGY_TARIFF
        )
        soh_model, soh_annual_fade_rate = _resolve_soh_model(
            revenue,
            tech=str(name),
            default_depth_of_discharge=default_dod,
            duration_h=sizing.duration_h,
        )
        soh_curve: Optional[Tuple[float, ...]] = None
        profile_path_str: Optional[str] = None
        loaded_profile: Optional[Dict[str, Any]] = None
        if soh_model == _SOH_MODEL_TABULAR:
            soh_curve, profile_path_str, loaded_profile = (
                _resolve_tabular_profile_and_curve(revenue, tech=str(name))
            )

        rte_curve: Optional[Tuple[float, ...]] = None
        if revenue.get("rte_curve") is not None:
            rte_curve = _validate_unit_curve(
                revenue.get("rte_curve"),
                field=f"generation.technologies['{name}'].revenue.rte_curve",
                require_non_increasing=False,
            )
        elif loaded_profile is not None and "rte_ac_incl_aux_curve" in loaded_profile:
            rte_curve = loaded_profile["rte_ac_incl_aux_curve"]
        if revenue.get("round_trip_efficiency") is not None and rte_curve is not None:
            raise ValueError(
                f"generation.technologies['{name}'].revenue cannot supply scalar "
                "'round_trip_efficiency' alongside an 'rte_curve' (inline or from "
                "'profile_path'); declare one RTE source only."
            )

        bol_ratio_raw = _resolve_optional_block_or_revenue_scalar(
            block, revenue, tech=str(name), field="bol_usable_ratio"
        )
        if bol_ratio_raw is not None:
            bol_usable_ratio = _as_float(bol_ratio_raw)
            if bol_usable_ratio is None or not 0.0 < bol_usable_ratio <= 1.0:
                raise ValueError(
                    f"generation.technologies['{name}'].bol_usable_ratio="
                    f"{bol_ratio_raw!r} must be a finite number in (0, 1]."
                )
        elif loaded_profile is not None and "bol_usable_ratio" in loaded_profile:
            bol_usable_ratio = float(loaded_profile["bol_usable_ratio"])
        else:
            bol_usable_ratio = 1.0  # arch01: multiplicative identity when unconfigured

        installed_raw = _resolve_optional_block_or_revenue_scalar(
            block, revenue, tech=str(name), field="installed_energy_mwh"
        )
        if installed_raw is not None:
            installed_energy_mwh = _as_float(installed_raw)
            if installed_energy_mwh is None or installed_energy_mwh <= 0.0:
                raise ValueError(
                    f"generation.technologies['{name}'].installed_energy_mwh="
                    f"{installed_raw!r} must be a positive number."
                )
        elif loaded_profile is not None and "installed_energy_mwh" in loaded_profile:
            installed_energy_mwh = float(loaded_profile["installed_energy_mwh"])
        else:
            installed_energy_mwh = energy_mwh

        floor_raw = revenue.get("mdsc_floor_soh")
        floor_soh = (
            _DEFAULT_MDSC_FLOOR_SOH
            if floor_raw is None
            else _unit_factor(floor_raw, tech=str(name), field="mdsc_floor_soh")
        )
        standby_fields = _resolve_standby_fields(
            block, revenue, tech=str(name), power_mw=power_mw
        )
        spec: Dict[str, Any] = {
            "technology": str(name),
            "model": model,
            "power_mw": power_mw,
            "duration_h": sizing.duration_h,
            "energy_mwh": energy_mwh,
            "installed_energy_mwh": installed_energy_mwh,
            "bol_usable_ratio": bol_usable_ratio,
            "contract_years": contract_years,
            "availability_factor": availability,
            # For the geometric model this is the (1-rate)**t base; for the separable model
            # it is the linear per-year loss (calendar + cycle-per-EFC * EFC/yr). Both are
            # consumed by mdsc_soh_for_year via the soh_model tag below.
            "mdsc_fade_pct_annual": soh_annual_fade_rate,
            "soh_model": soh_model,
            "mdsc_floor_soh": floor_soh,
            # Mid-life cell top-ups (default [] -> no augmentation -> byte-identical).
            "augmentation_events": _resolve_augmentation_events(
                revenue.get("augmentation_schedule"), tech=str(name)
            ),
            **standby_fields,
        }
        if soh_curve is not None:
            spec["soh_curve"] = soh_curve
            spec["tabular_curve_bol_soh"] = float(soh_curve[0])
            spec["tabular_curve_normalized_to_bol"] = float(soh_curve[0]) != 1.0
        if profile_path_str is not None:
            spec["profile_path"] = profile_path_str
        if rte_curve is not None:
            spec["rte_curve"] = rte_curve

        if model == "capacity_charge":
            _resolve_capacity_charge_fields(spec, revenue, tech=str(name))
        elif model == "energy_tariff":
            _resolve_night_peak_fields(spec, revenue, tech=str(name), require_dod=False)
        elif model == "capacity_charge_plus_night_peak":
            _resolve_capacity_charge_fields(spec, revenue, tech=str(name))
            _resolve_night_peak_fields(spec, revenue, tech=str(name), require_dod=True)
        elif model == "held":
            rte_raw = revenue.get("round_trip_efficiency")
            if rte_raw is not None:
                spec["round_trip_efficiency"] = _unit_factor(
                    rte_raw, tech=str(name), field="round_trip_efficiency"
                )
        else:  # pragma: no cover - guarded by the SUPPORTED_BESS_REVENUE_MODELS check
            raise AssertionError(f"unhandled BESS revenue model {model!r}")

        synthetic = revenue.get("synthetic_settlement")
        if synthetic is not None:
            project = config.get("project", {})
            metadata = config.get("metadata", {})
            if (
                not isinstance(project, Mapping)
                or not str(project.get("name", "")).startswith(
                    "SYNTHETIC_NOT_CONTRACTUAL"
                )
                or not isinstance(metadata, Mapping)
                or metadata.get("synthetic_bess_assessment_evidence_kind")
                != "SYNTHETIC_NOT_CONTRACTUAL"
            ):
                raise ValueError(
                    "Synthetic settlement requires explicit synthetic assessment metadata and project name"
                )
            from finance.bess_synthetic_settlement import resolve_synthetic_revenue

            if model != "capacity_charge" or not isinstance(synthetic, Mapping):
                raise ValueError(
                    "synthetic_settlement requires a capacity_charge mapping"
                )
            if availability != 1.0 or spec.get("dispatchable_ratio") != 1.0:
                raise ValueError(
                    "Synthetic settlement cannot be combined with duplicate static derates"
                )
            settled = resolve_synthetic_revenue(
                synthetic,
                rate_lkr_per_mw_month=spec["r_lkr_per_mw_month"],
                power_mw=power_mw,
                energy_mwh=energy_mwh,
                contract_years=contract_years,
            )
            spec["synthetic_annual_settlement_lkr"] = tuple(
                r.net_payment_lkr for r in settled.annual
            )
            spec["synthetic_settlement_provenance"] = {
                "evidence_kind": settled.evidence_kind,
                "policy_id": settled.policy_id,
                "request_sha256": settled.request_sha256,
                "policy_sha256": settled.policy_sha256,
                "computation_sha256": settled.computation_sha256,
            }

        specs.append(spec)

    return specs or None


def _years_since_soh_origin(
    spec: Mapping[str, Any], year_index: int
) -> Tuple[int, float]:
    """Return ``(years_since_origin, base_soh)`` respecting ``augmentation_events``."""
    base_year_index = 0
    base_soh = 1.0
    for event in spec.get("augmentation_events") or []:
        event_index = int(event["year"]) - 1  # 1-based year -> 0-based index
        if event_index <= year_index:
            base_year_index = event_index
            base_soh = float(event["restore_to_soh"])
        else:
            break  # events are sorted ascending
    return year_index - base_year_index, base_soh


def bess_rte_for_year(spec: Mapping[str, Any], year_index: int) -> float:
    """Return AC-AC round-trip efficiency for one operating year.

    Uses ``spec['rte_curve']`` indexed by years since the current augmentation origin
    (clamped to the last entry) when present; otherwise returns scalar
    ``spec['round_trip_efficiency']`` (defaulting to ``_DEFAULT_ROUND_TRIP_EFFICIENCY``),
    preserving byte-identical legacy behaviour.
    """
    rte_curve = spec.get("rte_curve")
    if isinstance(rte_curve, (list, tuple)) and rte_curve:
        years_since_origin, _ = _years_since_soh_origin(spec, year_index)
        idx = min(max(0, years_since_origin), len(rte_curve) - 1)
        return float(rte_curve[idx])
    return float(spec.get("round_trip_efficiency", _DEFAULT_ROUND_TRIP_EFFICIENCY))


def _capacity_charge_annual_lkr(spec: Mapping[str, Any]) -> float:
    """Compute annual availability capacity-charge revenue (LKR, pre-SoH)."""
    return float(
        spec["r_lkr_per_mw_month"]
        * spec["power_mw"]
        * _MONTHS_PER_YEAR
        * spec["availability_factor"]
        * spec["dispatchable_ratio"]
    )


def _night_peak_annual_lkr(
    spec: Mapping[str, Any],
    *,
    year_index: int,
    tariff_uplift_lkr_per_kwh: float = 0.0,
    include_dod: bool = False,
) -> float:
    """Compute annual night-peak energy-tariff revenue (LKR, pre-SoH)."""
    dod_factor = (
        float(spec.get("depth_of_discharge", _DEFAULT_DOD_ENERGY_TARIFF))
        if include_dod
        else 1.0
    )
    return float(
        spec["energy_mwh"]
        * _KWH_PER_MWH
        * spec["cycles_per_year"]
        * dod_factor
        * bess_rte_for_year(spec, year_index)
        * spec["availability_factor"]
        * (spec["tariff_lkr_per_kwh"] + tariff_uplift_lkr_per_kwh)
    )


def _spec_annual_revenue_lkr(
    spec: Dict[str, Any],
    tariff_uplift_lkr_per_kwh: float = 0.0,
    year_index: int = 0,
) -> float:
    """The annual BESS revenue (LKR) for one resolved spec, by its model.

    ``tariff_uplift_lkr_per_kwh`` is added to an ``energy_tariff`` or
    ``capacity_charge_plus_night_peak`` spec's tariff (the indexed uplift of its escalable
    O&M part); ``0.0`` gives the flat revenue.
    """
    model = spec["model"]
    if model == "capacity_charge":
        return _capacity_charge_annual_lkr(spec)
    if model == "energy_tariff":
        return _night_peak_annual_lkr(
            spec,
            year_index=year_index,
            tariff_uplift_lkr_per_kwh=tariff_uplift_lkr_per_kwh,
            include_dod=False,
        )
    if model == "capacity_charge_plus_night_peak":
        return _capacity_charge_annual_lkr(spec) + _night_peak_annual_lkr(
            spec,
            year_index=year_index,
            tariff_uplift_lkr_per_kwh=tariff_uplift_lkr_per_kwh,
            include_dod=True,
        )
    if model == "held":
        return 0.0
    raise AssertionError(  # pragma: no cover - specs only carry supported models
        f"unhandled BESS revenue model {model!r}"
    )


def mdsc_soh_for_year(spec: Dict[str, Any], year_index: int) -> float:
    """The state-of-health (usable MDSC) factor for one operating year, in ``(0, 1]``.

    The fade shape is set by ``spec['soh_model']`` (default / absent ⇒ ``geometric``), and
    the per-year fade magnitude by ``spec['mdsc_fade_pct_annual']`` (the resolver stores the
    separable model's collapsed calendar+cycle annual rate under the same key). All three
    models share the augmentation-restore and floor semantics;
    ``n = year_index - base_year_index`` is the year count since the current fade origin:

    * **geometric** (default) — ``soh = base_soh * (1 - fade) ** n`` (compounding). With the
      absent default fade ``0.0`` and no events this is exactly ``1.0`` (no degradation), so a
      scenario that does not opt into any fade is byte-identical.
    * **separable_calendar_cycle** (NREL BLAST, opt-in) — ``soh = base_soh - fade * n`` where
      ``fade`` is the linear ``calendar + cycle-per-EFC * EFC/yr`` annual loss the resolver
      computed once (so revenue and LCOS share it). Calendar and cycle aging superpose
      linearly, matching the BLAST separable decomposition used by SAM.
    * **tabular_curve** (opt-in) — ``soh = base_soh * (curve[idx] / curve[0])`` where
      ``idx = min(max(0, n), len(curve) - 1)``, clamping past the last tabulated entry.
      Because BOL usable energy is already carried on ``energy_mwh`` / ``bol_usable_ratio``,
      dividing by ``curve[0]`` prevents double-derating BOL capacity; ``curve[0]`` must lie
      in ``(0, 1]`` and no subsequent point may exceed ``curve[0]``.

    With an ``augmentation_schedule`` the curve RESTORES to ``restore_to_soh`` at each event
    year and re-fades from there (the most recent event at or before ``year_index`` sets
    ``base_soh`` and ``base_year_index``), and ``mdsc_floor_soh`` bounds the result below —
    identically for all models. ``year_index`` is 0-based (operating year 1 → 0).

    Args:
        spec: A resolved BESS spec (carries ``soh_model`` / ``mdsc_fade_pct_annual`` /
            ``soh_curve`` / ``mdsc_floor_soh`` / ``augmentation_events``).
        year_index: Zero-based operating-year index.

    Returns:
        The multiplicative SoH derate to apply to the year's flat revenue.
    """
    fade = float(spec.get("mdsc_fade_pct_annual", 0.0))
    soh_model = spec.get("soh_model", _SOH_MODEL_GEOMETRIC)
    years_since_origin, base_soh = _years_since_soh_origin(spec, year_index)
    if soh_model == _SOH_MODEL_TABULAR:
        curve = spec.get("soh_curve")
        if not isinstance(curve, (list, tuple)) or not curve:
            raise ValueError(
                "tabular_curve SoH model requires a non-empty 'soh_curve' sequence."
            )
        c0 = _as_float(curve[0])
        if c0 is None or not 0.0 < c0 <= 1.0:
            raise ValueError(
                "tabular_curve 'soh_curve[0]' must be a finite number in (0, 1]."
            )
        idx = min(max(0, years_since_origin), len(curve) - 1)
        ci = _as_float(curve[idx])
        if ci is None or not 0.0 < ci <= 1.0:
            raise ValueError(
                f"tabular_curve 'soh_curve[{idx}]' must be a finite number in (0, 1]."
            )
        if ci > c0 + 1e-12:
            raise ValueError(
                f"tabular_curve 'soh_curve[{idx}]' ({ci}) cannot exceed BOL anchor "
                f"'soh_curve[0]' ({c0})."
            )
        soh = base_soh * (ci / c0)
    elif fade <= 0.0:
        soh = base_soh
    elif soh_model == _SOH_MODEL_SEPARABLE:
        # Linear (BLAST separable) superposition of calendar + cycle loss.
        soh = base_soh - fade * years_since_origin
    else:
        # Geometric (default): compounding fade — byte-identical to the prior behaviour.
        soh = base_soh * (1.0 - fade) ** years_since_origin
    floor = float(spec.get("mdsc_floor_soh", _DEFAULT_MDSC_FLOOR_SOH))
    return min(1.0, max(floor, soh))


def bess_standby_cost_lkr_for_year(
    specs: Optional[List[Dict[str, Any]]],
    year_index: int,
    scenario_tariff_lkr_per_kwh: float = 0.0,
) -> float:
    """Total BESS auxiliary standby and converter idle-loss cost (LKR) for one year.

    Applies to every operating year (matching :func:`bess_augmentation_capex_lkr_for_year`),
    returning ``0.0`` when no spec configures standby load or idle loss (byte-identical for
    existing scenarios).

    Args:
        specs: Resolved BESS specs from :func:`resolve_bess_specs`, or ``None``.
        year_index: Zero-based operating-year index (retained for interface symmetry).
        scenario_tariff_lkr_per_kwh: Year-indexed scenario tariff used only by specs
            that opt into ``standby_tariff_from_scenario_tariff: true``.

    Returns:
        Combined annual standby electricity cost in LKR.
    """
    _ = year_index
    if not specs:
        return 0.0
    total_lkr = 0.0
    for spec in specs:
        standby_kw = float(spec.get("standby_load_kw", 0.0)) + (
            float(spec.get("converter_idle_loss_pct", 0.0))
            * float(spec.get("power_mw", 0.0))
            * _KW_PER_MW
        )
        hours = float(
            spec.get("standby_hours_per_year", _DEFAULT_STANDBY_HOURS_PER_YEAR)
        )
        if standby_kw <= 0.0 or hours <= 0.0:
            continue
        if spec.get("standby_tariff_from_scenario_tariff"):
            tariff = _as_float(scenario_tariff_lkr_per_kwh)
            if tariff is None or tariff < 0.0:
                raise ValueError(
                    "scenario_tariff_lkr_per_kwh must be a finite non-negative number "
                    "when standby_tariff_from_scenario_tariff is true."
                )
        else:
            tariff_raw = spec.get("standby_tariff_lkr_per_kwh")
            tariff = _as_float(tariff_raw)
            if tariff is None or tariff < 0.0:
                raise ValueError(
                    f"BESS '{spec.get('technology', '?')}' declares positive standby "
                    "load without a valid 'standby_tariff_lkr_per_kwh'."
                )
        total_lkr += standby_kw * hours * tariff
    return total_lkr


def bol_overbuild_diagnostics(
    spec: Mapping[str, Any],
    *,
    horizon_years: int,
    required_usable_mwh: Optional[float] = None,
    installed_mwh: Optional[float] = None,
    bol_usable_ratio: Optional[float] = None,
) -> Dict[str, Any]:
    """Evaluate beginning-of-life (BOL) overbuild against end-of-life (EOL) energy need.

    Checks ``installed_mwh * bol_usable_ratio * eol_soh >= required_usable_mwh``, using
    :func:`mdsc_soh_for_year` as the single source of truth for ``eol_soh``. Surfaces the
    ``1.1 * 0.91 = 1.001`` trap where nominal 10% overbuild barely covers BOL usable energy
    and falls short once degradation accumulates.

    Args:
        spec: Resolved BESS spec mapping (or minimal dict accepted by
            :func:`mdsc_soh_for_year`).
        horizon_years: Non-negative integer operating year index at EOL (e.g. ``15``
            indexes entry 15 of a 16-entry ``[BoL..Y15]`` curve).
        required_usable_mwh: Contracted/required usable energy at EOL; defaults to
            ``spec['energy_mwh']``.
        installed_mwh: Nameplate installed energy (MWh); defaults to
            ``spec['installed_energy_mwh']`` or ``spec['energy_mwh']``.
        bol_usable_ratio: Fraction of installed energy usable at BOL in ``(0, 1]``;
            defaults to ``spec['bol_usable_ratio']`` or ``1.0``.

    Returns:
        Dict with ``horizon_years``, ``installed_mwh``, ``bol_usable_ratio``,
        ``bol_usable_mwh``, ``required_usable_mwh``, ``eol_soh``, ``eol_usable_mwh``,
        ``margin_mwh``, ``shortfall_mwh``, and ``meets_eol_requirement``.
    """
    if (
        isinstance(horizon_years, bool)
        or not isinstance(horizon_years, int)
        or horizon_years < 0
    ):
        raise ValueError(
            f"horizon_years={horizon_years!r} must be a non-negative integer."
        )
    installed_raw = (
        installed_mwh
        if installed_mwh is not None
        else spec.get("installed_energy_mwh", spec.get("energy_mwh"))
    )
    installed = _as_float(installed_raw)
    if installed is None or installed <= 0.0:
        raise ValueError(
            f"installed_mwh={installed_raw!r} must be a finite positive number."
        )
    ratio_raw = (
        bol_usable_ratio
        if bol_usable_ratio is not None
        else spec.get(
            "bol_usable_ratio",
            1.0,  # arch01: multiplicative identity when unconfigured
        )
    )
    ratio = _as_float(ratio_raw)
    if ratio is None or not 0.0 < ratio <= 1.0:
        raise ValueError(
            f"bol_usable_ratio={ratio_raw!r} must be a finite number in (0, 1]."
        )
    required_raw = (
        required_usable_mwh
        if required_usable_mwh is not None
        else spec.get("energy_mwh")
    )
    required = _as_float(required_raw)
    if required is None or required < 0.0:
        raise ValueError(
            f"required_usable_mwh={required_raw!r} must be a finite non-negative number."
        )
    bol_usable_mwh = installed * ratio
    eol_soh = mdsc_soh_for_year(dict(spec), horizon_years)
    eol_usable_mwh = bol_usable_mwh * eol_soh
    margin_mwh = eol_usable_mwh - required
    shortfall_mwh = max(0.0, required - eol_usable_mwh)
    return {
        "horizon_years": horizon_years,
        "installed_mwh": installed,
        "bol_usable_ratio": ratio,
        "bol_usable_mwh": bol_usable_mwh,
        "required_usable_mwh": required,
        "eol_soh": eol_soh,
        "eol_usable_mwh": eol_usable_mwh,
        "margin_mwh": margin_mwh,
        "shortfall_mwh": shortfall_mwh,
        "meets_eol_requirement": eol_usable_mwh >= required,
    }


def bess_augmentation_capex_lkr_for_year(
    specs: Optional[List[Dict[str, Any]]],
    year_index: int,
    fx_rate_lkr_per_usd: float,
) -> float:
    """Total BESS augmentation capex (LKR) incurred in one operating year.

    Sums every spec's augmentation event whose 0-based year matches ``year_index`` and
    converts the ``capex_usd`` at the supplied FX rate. ``0.0`` when there are no specs or
    no event falls in this year (so a scenario without an ``augmentation_schedule`` is
    byte-identical). This is a CASH OUTFLOW the cashflow nets out of CFADS in the incurred
    year; the depreciation tax shield on it is conservatively NOT credited (a documented
    lender-prudent simplification — it understates value slightly rather than risking an
    incorrect mid-life depreciation treatment).

    Args:
        specs: Resolved BESS specs from :func:`resolve_bess_specs`, or ``None``.
        year_index: Zero-based operating-year index.
        fx_rate_lkr_per_usd: The year's LKR/USD rate to translate the USD capex.

    Returns:
        The combined augmentation capex in LKR for the year (``0.0`` if none).
    """
    if not specs:
        return 0.0
    total_usd = 0.0
    for spec in specs:
        for event in spec.get("augmentation_events") or []:
            if int(event["year"]) - 1 == year_index:
                total_usd += float(event["capex_usd"])
    return total_usd * float(fx_rate_lkr_per_usd)


def bess_revenue_lkr_for_year(
    specs: Optional[List[Dict[str, Any]]],
    year_index: int,
    om_indexation: Optional[OmIndexation] = None,
) -> float:
    """Total BESS revenue (LKR) for one operating year, summed over every spec.

    Dispatches by each spec's ``model`` (``capacity_charge`` or ``energy_tariff``) and
    pays each only while the operating year is within its ``contract_years`` window (a
    spec with ``contract_years is None`` is paid every year). ``year_index`` is 0-based
    (operating year 1 → 0). The per-spec revenue is flat except for an ``energy_tariff``
    spec's ``escalable_om_lkr_per_kwh``, which moves with ``om_indexation`` (L-9).

    Args:
        specs: Resolved BESS specs from :func:`resolve_bess_specs`, or ``None``.
        year_index: Zero-based operating-year index.
        om_indexation: The scenario's resolved ``tariff.om_indexation``, or ``None``
            (flat; byte-identical).

    Returns:
        The combined BESS revenue in LKR (``0.0`` when ``specs`` is empty or every BESS
        contract has expired for this year).
    """
    if not specs:
        return 0.0
    total = 0.0
    for spec in specs:
        contract_years = spec["contract_years"]
        if contract_years is not None and year_index >= contract_years:
            continue
        if "synthetic_annual_settlement_lkr" in spec:
            if type(year_index) is not int or year_index < 0:
                raise ValueError(
                    "Synthetic settlement year index must be a nonnegative integer"
                )
            total += float(spec["synthetic_annual_settlement_lkr"][year_index])
            continue
        # Flat per-spec revenue, derated by the year-indexed state-of-health (1.0 when
        # the spec declares no MDSC fade -> byte-identical to the prior flat behaviour).
        escalable = float(spec.get("escalable_om_lkr_per_kwh", 0.0))
        uplift = (
            escalable * (om_indexation.index(year_index) - 1.0)
            if om_indexation is not None and escalable > 0.0
            else 0.0
        )
        total += _spec_annual_revenue_lkr(
            spec, uplift, year_index=year_index
        ) * mdsc_soh_for_year(spec, year_index)
    return total


__all__ = [
    "BESS_PROFILE_SCHEMA",
    "BESS_TYPE",
    "SUPPORTED_BESS_REVENUE_MODELS",
    "SUPPORTED_SOH_MODELS",
    "resolve_bess_specs",
    "load_bess_profile",
    "bess_revenue_lkr_for_year",
    "bess_rte_for_year",
    "bess_standby_cost_lkr_for_year",
    "bol_overbuild_diagnostics",
    "mdsc_soh_for_year",
    "bess_augmentation_capex_lkr_for_year",
]
