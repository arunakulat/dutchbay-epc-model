from __future__ import annotations

import importlib
import logging
import math
from collections.abc import Mapping, Sequence
from typing import Any

from analytics.config_schema import get_required_fields
from analytics.loader.unique_keys import refuse_case_variants
from analytics.run_modes import resolve_run_mode

logger = logging.getLogger(__name__)

"""
Schema guard for v14 configs.

Validates YAML/JSON scenario configs against the v14 finance engine schema
before running cashflow or debt calculations.
"""

# Type aliases
PathSpec = tuple[str, ...]

# Constants
FX_START_KEY = "start_lkr_per_usd"
FX_DEPR_KEY = "annual_depr"
FX_DEPR_PCT_KEY = "annual_depr_pct"
FX_LEGACY_DEPR_PCT_KEY = "depr_pct"
FX_REQUIRED_KEYS: tuple[str, ...] = (FX_START_KEY, FX_DEPR_KEY)
SEVERITY_ERROR = "error"


class ConfigValidationError(ValueError):
    """
    Raised when config is missing required fields or fails validation.

    Example
    -------
    >>> try:
    ...     validate_config_for_v14(cfg, "config.yaml", ["cashflow"])
    ... except ConfigValidationError as exc:
    ...     print(f"ERROR: {exc}")
    ...     raise SystemExit(1)
    """


# Logical module -> import path
# A logical module's specs may be split across SEVERAL Python modules; every one
# must be imported so registration is deterministic regardless of import order.
# In particular the EPC capex specs (epc_usd_total, ...) live in
# finance.epc_helper_v14, NOT finance.cashflow_v14 — omitting it silently skipped
# epc_usd_total validation whenever epc_helper_v14 happened not to be imported
# yet (which, since the pipeline's lazy import in #298, is the common case on a
# fresh process). Map each logical module to ALL of its registering modules.
_MODULE_IMPORTS: dict[str, tuple[str, ...]] = {
    "cashflow": ("finance.cashflow_v14", "finance.epc_helper_v14"),
    # `debt` registers validate-when-present specs (tenor / rate / gearing) as of #579.
    "debt": ("finance.debt_v14",),
    # `irr` intentionally registers NO config-field specs: IRR/NPV are computed, not
    # configured; the discount rate lives under the `wacc`/config surface with a documented
    # default, and no live caller requests `irr` validation (the canonical path validates
    # `['cashflow','debt']`). Kept in the map so the surface stays discoverable (audit D11, #579).
    "irr": ("finance.irr",),
    "wind": ("analytics.wind.wind_interface_schema",),
    "era5": ("analytics.wind.era5_interface_schema",),
    # `crossval` registers the OPT-IN second-source cross-validation block (#612); enforced
    # only when a scenario declares `resource.crossval` (see the auto-enforce loop below).
    "crossval": ("analytics.wind.crossval_interface_schema",),
    # `grid` registers the OPT-IN design-stage grid-strength study block (#872); enforced
    # only when a scenario declares a top-level `grid` block (see the auto-enforce loop
    # below). Default-off: `grid.study_enabled` is a strict required bool when present.
    "grid": ("analytics.grid.grid_interface_schema",),
}


def _ensure_module_registered(name: str) -> None:
    """
    Import logical module to trigger schema registration side effects.

    The finance/analytics modules are expected to register their
    required-field specifications with analytics.config_schema on import.

    Registration is an import-time side effect, so a module already in
    ``sys.modules`` will NOT re-register on a plain ``import_module``. If the
    process-global registry has since been CLEARED (e.g. a test that snapshots
    and restores ``config_schema._REGISTRY`` around an isolated case, taking the
    snapshot before this module was first imported), the specs would be silently
    absent and a malformed block would slip through the gate. Guard that: when a
    mapped module is already imported but its specs are missing, ``reload`` it to
    re-run the top-level ``register_required_fields``. In the normal single-import
    lifecycle the specs are present, so this branch never fires and production
    behaviour is unchanged.
    """
    module_paths = _MODULE_IMPORTS.get(name, ())
    modules = [importlib.import_module(path) for path in module_paths]
    # Decide ONCE (not inside the loop) whether the registry lacks this logical
    # module's specs, so a logical name backed by SEVERAL python modules (e.g.
    # "cashflow" -> cashflow_v14 + epc_helper_v14) re-registers ALL of them rather
    # than short-circuiting after the first reload repopulates the bucket.
    if module_paths and not get_required_fields(name):
        for module in modules:
            importlib.reload(module)


def _lookup_key_case_insensitive(
    mapping: Mapping[str, Any], key: str
) -> tuple[bool, Any]:
    """Match ``key`` exactly first, then case-insensitively across string keys."""
    if key in mapping:
        return True, mapping[key]
    target = key.lower()
    for candidate_key, candidate_val in mapping.items():
        if isinstance(candidate_key, str) and candidate_key.lower() == target:
            return True, candidate_val
    return False, None


def _get_nested(container: Mapping[str, Any], path: PathSpec) -> Any:
    """
    Walk a nested mapping by ``path`` (case-insensitively) and return the value or None.

    Parameters
    ----------
    container
        Root mapping (typically the raw config).
    path
        Tuple of keys, e.g. ("project", "capacity_mw").
    """
    current: Any = container
    for segment in path:
        if not isinstance(current, Mapping):
            return None
        found, current = _lookup_key_case_insensitive(current, segment)
        if not found or current is None:
            return None
    return current


def _first_resolved_value(
    raw_config: Mapping[str, Any],
    paths: Sequence[PathSpec],
) -> Any:
    """
    Try each candidate path in order and return the first non-None resolved value.

    Matches :func:`finance.cashflow_v14_utils.resolve_first` case-insensitive lookup
    and ``None``-skipping semantics so pre-flight validation and runtime parameter
    resolution never disagree (#2956).
    """
    for path in paths:
        if not path:
            continue
        parent_path = path[:-1]
        field = path[-1]
        parent = _get_nested(raw_config, parent_path) if parent_path else raw_config
        if isinstance(parent, Mapping):
            found, val = _lookup_key_case_insensitive(parent, field)
            if found and val is not None:
                return val
    return None


def _is_boolean_scalar(value: Any) -> bool:
    """Return True for Python ``bool`` and NumPy ``bool`` / ``bool_`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _validate_fx_pct_field(
    raw_value: Any,
    key_name: str,
    errors: list[str],
) -> float | None:
    """Validate an FX ``*_pct`` depreciation rate and return its resolved decimal rate.

    Mirrors :func:`finance.cashflow_v14_fx._build_parametric_fx_curve` and
    :func:`finance.cashflow_v14_utils.pct_to_decimal` while guarding the ambiguous
    ``(0.0, 1.0]`` band (and negative values) where ``pct_to_decimal`` does not divide
    by 100 and would cause 100x scale corruption (#2910).
    """
    if not _is_finite_number(raw_value):
        errors.append(
            f"FX `{key_name}` must be a finite number (percentage, e.g. 0.0 or 3.0 for 3%/yr), "
            f"got {raw_value!r}."
        )
        return None
    pct_val = float(raw_value)
    if 0.0 < pct_val <= 1.0:
        errors.append(
            f"FX `{key_name}`={raw_value!r} lies in the ambiguous (0.0, 1.0] band where "
            "`pct_to_decimal` treats values as decimal ratios (100x scale corruption). "
            f"Use `fx.{FX_DEPR_KEY}` for decimal fractions (e.g. 0.005 for 0.5%/yr) or "
            f"supply a percentage > 1.0 (or 0.0) on `fx.{key_name}` (#2910)."
        )
        return None
    if pct_val < 0.0:
        errors.append(
            f"FX `{key_name}`={raw_value!r} cannot be negative because `pct_to_decimal` "
            "does not divide negative values by 100; declare currency appreciation as a "
            f"decimal in (-1.0, 0.0) under `fx.{FX_DEPR_KEY}` (#2910)."
        )
        return None
    if pct_val > 100.0:
        errors.append(
            f"FX `{key_name}`={raw_value!r} is out of range (must be <= 100.0%) (#2910)."
        )
        return None
    return pct_val / 100.0 if pct_val > 1.0 else 0.0


def _validate_fx_section(
    raw_config: Mapping[str, Any],
    errors: list[str],
    *,
    allow_flat_fx: bool = False,
) -> None:
    """
    Validate the FX section structure.

    v14 requires an `fx` mapping with `start_lkr_per_usd` and either `annual_depr`
    (decimal scalar or per-year decimal list) or `annual_depr_pct` (percentage, with
    the `(0.0, 1.0]` scale guard), unless `allow_flat_fx=True` is explicitly passed by
    a unit-test caller (#2906, #2910). Scalar `fx` configs are explicitly rejected.
    """
    if type(allow_flat_fx) is not bool:
        errors.append(
            f"FX `allow_flat_fx` must be a bool (True or False), got {allow_flat_fx!r}."
        )
        return

    fx_cfg = raw_config.get("fx")

    if fx_cfg is None:
        if allow_flat_fx:
            return
        errors.append(
            "Missing `fx` section. Expected mapping with keys: "
            f"`{FX_START_KEY}`, `{FX_DEPR_KEY}` (or `{FX_DEPR_PCT_KEY}`)."
        )
        return

    if _is_boolean_scalar(fx_cfg) or isinstance(fx_cfg, (int, float, str)):
        errors.append(
            "Invalid FX config: scalar `fx` is no longer supported in v14. "
            f"Use a mapping with `{FX_START_KEY}` and `{FX_DEPR_KEY}` (or `{FX_DEPR_PCT_KEY}`)."
        )
        return

    if not isinstance(fx_cfg, Mapping):
        errors.append(
            f"Invalid FX config type: {type(fx_cfg)!r} (expected mapping/dict)."
        )
        return

    has_start = fx_cfg.get(FX_START_KEY) is not None
    has_depr = (
        fx_cfg.get(FX_DEPR_KEY) is not None or fx_cfg.get(FX_DEPR_PCT_KEY) is not None
    )
    missing: list[str] = []
    if not has_start:
        missing.append(FX_START_KEY)
    if not has_depr and not allow_flat_fx:
        missing.append(FX_DEPR_KEY)
    if missing:
        missing_keys = ", ".join(missing)
        errors.append(
            f"FX config missing required key(s): {missing_keys}. "
            f"Expected `{FX_START_KEY}` and `{FX_DEPR_KEY}` (or `{FX_DEPR_PCT_KEY}`)."
        )

    # Numeric validation of present keys (audit D14, #581; aligned with cashflow_v14_fx in #2910).
    start = fx_cfg.get(FX_START_KEY)
    if start is not None:
        if not _is_finite_number(start):
            errors.append(
                f"FX `{FX_START_KEY}` must be a finite number (LKR per USD), got {start!r}."
            )
        elif float(start) <= 0.0:
            errors.append(
                f"FX `{FX_START_KEY}` must be > 0 (LKR per USD), got {start!r}."
            )

    depr = fx_cfg.get(FX_DEPR_KEY)
    resolved_depr_scalar: float | None = None
    depr_is_list = False
    if depr is not None:
        if isinstance(depr, (list, tuple)):
            depr_is_list = True
            if not depr:
                errors.append(f"FX `{FX_DEPR_KEY}` list must not be empty.")
            else:
                for idx, item in enumerate(depr):
                    if not _is_finite_number(item):
                        errors.append(
                            f"FX `{FX_DEPR_KEY}[{idx}]` must be a finite number "
                            f"(annual FX depreciation), got {item!r}."
                        )
                    elif 1.0 + float(item) <= 0.0:
                        errors.append(
                            f"FX `{FX_DEPR_KEY}[{idx}]` must exceed -1.0 (-100%) so FX "
                            f"rates stay positive, got {item!r}."
                        )
        elif not _is_finite_number(depr):
            errors.append(
                f"FX `{FX_DEPR_KEY}` must be a finite number "
                f"(annual FX depreciation), got {depr!r}."
            )
        elif 1.0 + float(depr) <= 0.0:
            errors.append(
                f"FX `{FX_DEPR_KEY}` must exceed -1.0 (-100%) so FX rates stay "
                f"positive, got {depr!r}."
            )
        else:
            resolved_depr_scalar = float(depr)

    depr_pct = fx_cfg.get(FX_DEPR_PCT_KEY)
    resolved_depr_pct: float | None = None
    if depr_pct is not None:
        resolved_depr_pct = _validate_fx_pct_field(depr_pct, FX_DEPR_PCT_KEY, errors)

    legacy_depr_pct = fx_cfg.get(FX_LEGACY_DEPR_PCT_KEY)
    resolved_legacy_pct: float | None = None
    if legacy_depr_pct is not None:
        resolved_legacy_pct = _validate_fx_pct_field(
            legacy_depr_pct, FX_LEGACY_DEPR_PCT_KEY, errors
        )

    if depr is not None and depr_pct is not None:
        if depr_is_list:
            errors.append(
                f"FX config co-declares per-year list `fx.{FX_DEPR_KEY}` alongside "
                f"scalar `fx.{FX_DEPR_PCT_KEY}`={depr_pct!r}, which `fx.{FX_DEPR_KEY}` "
                "shadows; declare only one (#2910)."
            )
        elif (
            resolved_depr_scalar is not None
            and resolved_depr_pct is not None
            and not math.isclose(
                resolved_depr_scalar, resolved_depr_pct, rel_tol=1e-9, abs_tol=1e-12
            )
        ):
            errors.append(
                f"FX config declares contradictory `fx.{FX_DEPR_KEY}`={depr!r} and "
                f"`fx.{FX_DEPR_PCT_KEY}`={depr_pct!r} (resolved decimal "
                f"{resolved_depr_pct!r}); declare only one or make them agree (#2910)."
            )

    if resolved_legacy_pct is not None:
        if depr_is_list:
            errors.append(
                f"FX config co-declares per-year list `fx.{FX_DEPR_KEY}` alongside "
                f"`fx.{FX_LEGACY_DEPR_PCT_KEY}`={legacy_depr_pct!r}; declare only one (#2910)."
            )
        elif resolved_depr_scalar is not None and not math.isclose(
            resolved_depr_scalar, resolved_legacy_pct, rel_tol=1e-9, abs_tol=1e-12
        ):
            errors.append(
                f"FX config declares contradictory `fx.{FX_DEPR_KEY}`={depr!r} and "
                f"`fx.{FX_LEGACY_DEPR_PCT_KEY}`={legacy_depr_pct!r}; declare only one (#2910)."
            )
        elif resolved_depr_pct is not None and not math.isclose(
            resolved_depr_pct, resolved_legacy_pct, rel_tol=1e-9, abs_tol=1e-12
        ):
            errors.append(
                f"FX config declares contradictory `fx.{FX_DEPR_PCT_KEY}`={depr_pct!r} and "
                f"`fx.{FX_LEGACY_DEPR_PCT_KEY}`={legacy_depr_pct!r}; declare only one (#2910)."
            )

    # FX-forward hedge levers (both optional; default 0.0 -> pure-spot, byte-identical).
    # Mirrors finance.cashflow_v14_params.validate_parameters so the strict CLI pre-flight
    # gate names the offending field before the engine runs (CESSPIT).
    hedge_ratio = fx_cfg.get("hedge_ratio")
    if hedge_ratio is not None:
        if not _is_finite_number(hedge_ratio):
            errors.append(
                f"FX `hedge_ratio` must be a finite number (decimal 0-1), got {hedge_ratio!r}."
            )
        elif not (0.0 <= float(hedge_ratio) <= 1.0):
            errors.append(
                f"FX `hedge_ratio` must be in [0.0, 1.0], got {hedge_ratio!r}."
            )

    spread_bps = fx_cfg.get("spread_bps")
    if spread_bps is not None:
        if not _is_finite_number(spread_bps):
            errors.append(
                f"FX `spread_bps` must be a finite number (basis points), got {spread_bps!r}."
            )
        elif float(spread_bps) < 0.0:
            errors.append(
                f"FX `spread_bps` must be >= 0 basis points, got {spread_bps!r}."
            )


def _is_finite_number(value: Any) -> bool:
    """True when ``value`` coerces to a finite float (Python/NumPy ``bool`` excluded)."""
    if _is_boolean_scalar(value):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _validate_technology_types(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Validate any declared ``generation.technologies.<name>.type`` against the enum.

    ARCH-6 (#488): the schema guard is the pre-flight gatekeeper (CESSPIT), but it did not
    check the technology ``type`` — a typo (``wnid``) or an unsupported class (``battery``)
    slipped through here and only surfaced (if at all) downstream. This fails fast at
    pre-flight against the single source of truth (:mod:`finance.tech_types`).

    A ``type`` is validated only when declared: blocks without an explicit ``type`` are the
    backward-compatible key-sniff path (a ``capacity_factor`` -> generation), so this does
    not force a ``type`` on legacy scenarios. This complements the downstream #474 ARCH-1
    gate (which only fires for an explicitly-typed, billed, unmodelled generation tech).
    """
    generation = (
        raw_config.get("generation") if isinstance(raw_config, Mapping) else None
    )
    techs = generation.get("technologies") if isinstance(generation, Mapping) else None
    if not isinstance(techs, Mapping):
        return

    from finance.tech_types import GENERATION_TYPES, STORAGE_TYPES, is_known_type

    valid = ", ".join(sorted(GENERATION_TYPES | STORAGE_TYPES))
    for name, block in techs.items():
        if not isinstance(block, Mapping):
            continue
        declared = block.get("type")
        if declared is None:
            continue  # untyped -> backward-compatible key-sniff path, not gated here
        if not is_known_type(declared):
            errors.append(
                f"generation.technologies['{name}'].type={declared!r} is not a "
                f"recognised technology type (valid: {valid})"
            )


def _validate_run_mode(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Validate any declared run mode (``run.mode`` / ``run_mode``) at pre-flight.

    #733 slice 1 (CESSPIT, the #601 lesson: validate at config time, not first
    use). The run mode is OPT-IN — an ABSENT declaration is not an error and the
    config passes byte-identically. A PRESENT-but-malformed declaration (bad
    token, non-string token, non-mapping ``run`` block, unrecognised keys
    inside the ``run`` block — a typo'd ``Mode:``/``mdoe:`` must not silently
    resolve to no-mode — or conflicting keys) is collected as a validation
    error naming the key, the bad value, and the valid tokens.

    The check delegates to :func:`analytics.run_modes.resolve_run_mode` — the
    single resolution authority — so this gate can never drift from what the
    #733b/#733c wiring will actually resolve (a guard must reuse the engine's
    exact resolution).
    """
    try:
        resolve_run_mode(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_bess_sizing(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Require the same explicit battery ratings consumed by finance (#1401)."""
    from analytics.storage_sizing import BessSizing

    generation = raw_config.get("generation")
    techs = generation.get("technologies") if isinstance(generation, Mapping) else None
    if not isinstance(techs, Mapping):
        return
    for name, block in techs.items():
        if isinstance(block, Mapping) and block.get("type") == "bess":
            try:
                BessSizing.from_mapping(block)
            except ValueError as exc:
                errors.append(f"generation.technologies['{name}']: {exc}")


def _validate_taxes_indirect(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Validate any declared ``taxes_indirect`` block at pre-flight (#738).

    Opt-in — an ABSENT block is not an error and the config passes
    byte-identically. A PRESENT block is delegated verbatim to
    :func:`finance.import_levies.resolve_indirect_taxes` — the engine's single
    resolution authority (strict decimal rates in ``[0, 1)``,
    ``import_share_pct`` in ``[0, 1]``, unknown-key/typo rejection, bool flags,
    the ``relief`` sub-block) — so pre-flight and call-time can never disagree
    (the #733a ``_validate_run_mode`` pattern: a guard must reuse the engine's
    exact resolution).
    """
    from finance.import_levies import resolve_indirect_taxes

    try:
        resolve_indirect_taxes(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_cashflow_period_fields(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Validate the A3 period fields at pre-flight (F-03, #1394).

    ``cashflow.resolution`` and ``cashflow.within_year_profile`` are both OPT-IN: with
    neither declared the config resolves to the annual grid and an even profile, which
    is what every committed scenario already does, so an absent pair is byte-identical.
    A PRESENT-but-unsupported value is refused HERE, before evaluation begins, naming
    the config path and the accepted values (``FRAMEWORK-02``).

    The rules are not restated. Each field is delegated verbatim to its owning
    resolver -- :func:`finance.period_grid_v14.resolve_period_grid`,
    :func:`finance.period_grid_v14.require_engine_support` and
    :func:`finance.subannual_rows_v14.resolve_within_year_profile` -- the same pattern
    as ``_validate_run_mode`` (#733a) and ``_validate_taxes_indirect`` (#738): a guard
    must reuse the engine's exact resolution, or pre-flight and call time drift apart.

    Five delegations. The first two must succeed before the next two can run, because
    both measure against the resolved grid. The fifth does not read the grid, but it
    runs only once the grid has resolved, so a config with a bad resolution reports that
    error alone and its ``cashflow.monthly`` error on the next run:

    * ``resolve_period_grid`` rejects a non-string, blank or unrecognised resolution,
      and a ``cashflow`` node that is a mapping but not a ``dict`` -- the silent
      demotion to annual that resolver documents. Without a grid there is nothing to
      measure a profile against, so a failure here RETURNS rather than falling back to
      ``ANNUAL``: the fallback would add a second, misleading error about profile
      length on top of the real one.
    * ``require_engine_support`` rejects a resolution this grid can describe but the
      cashflow engine cannot build rows for. ``SUPPORTED_RESOLUTIONS`` and
      ``ENGINE_SUPPORTED_RESOLUTIONS`` are the same set as this is written -- read them
      rather than trust this sentence -- so it cannot fire on a real config today. It is
      here so that the refusal happens at pre-flight rather than mid-run for the next
      entry to ``SUPPORTED_RESOLUTIONS`` that outruns its builder.
    * ``resolve_within_year_profile`` rejects a profile whose length does not match the
      resolved grid, or that carries a non-numeric, negative or non-finite weight, or
      that does not sum to 1.
    * :func:`finance.event_calendar_v14.resolve_event_calendar` (#1395 (b)) rejects a
      ``cashflow.event_calendar`` declared on the annual grid, an unknown or unmodelled
      event kind (``working_capital``), and malformed periods or weights. On a
      sub-annual grid it also names, in a warning, any kind left on its illustrative
      default date.
    * :func:`finance.monthly_cascade_v14.resolve_monthly_spec` rejects a malformed
      ``cashflow.monthly`` node (unknown key, ``cod_month`` outside 1-12, an
      ``energy_shape`` that is not 12 weights summing to 1, or a shape with no
      ``cod_month``). It does not read the grid, but runs after it (see above).

    The cross-field consequence is the reason the grid is resolved first, and it is the
    mistake most likely to reach a real config: a four-weight
    ``cashflow.within_year_profile`` with no ``cashflow.resolution`` is REFUSED, because
    the default annual grid has one period per year. Previously that config ran, and the
    profile was never consulted.
    """
    from finance.period_grid_v14 import require_engine_support, resolve_period_grid
    from finance.subannual_rows_v14 import resolve_within_year_profile

    try:
        grid = resolve_period_grid(raw_config)
        require_engine_support(grid)
    except ValueError as exc:
        errors.append(str(exc))
        return

    try:
        resolve_within_year_profile(raw_config, grid)
    except ValueError as exc:
        errors.append(str(exc))

    # #1395 (b): the within-year event calendar, resolved against the same grid. It is
    # independent of the profile, so a bad profile does not hide a bad calendar.
    from finance.event_calendar_v14 import resolve_event_calendar

    try:
        resolve_event_calendar(raw_config, grid)
    except ValueError as exc:
        errors.append(str(exc))

    # Monthly CFADS cascade, dolphin 1 (2026-11-22): ``cashflow.monthly`` is opt-in and
    # does not read the grid, so it is checked for ANY grid that resolved. It is not
    # reached when the grid itself fails (the early return above); the config is still
    # refused, on the grid error.
    from finance.monthly_cascade_v14 import resolve_monthly_spec

    try:
        resolve_monthly_spec(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_refinance_terms(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Refuse a balloon refinance whose terms are not in YAML (#1396).

    Present-only: nothing is checked unless ``Financing_Terms.balloon_treatment``
    resolves to ``refinance``. Delegates to
    :func:`finance.debt_v14.resolve_refinance_terms`, the engine's own resolver, so
    pre-flight and the debt engine cannot disagree (the ``_validate_run_mode``
    pattern). There is no code default for either term.
    """
    from finance.debt_v14 import resolve_refinance_terms

    try:
        resolve_refinance_terms(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_debt_sizing_terms(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse a scenario that omits a required debt-sizing term (#1429).

    The gearing, the target DSCR and (when the DSCR autosolve reads it) the flat P99
    downside factor have no code default. Runs whenever the ``debt`` module is
    validated. Delegates to :func:`finance.debt_v14.resolve_debt_sizing_terms`, which
    makes the engine's own reads, so pre-flight and the debt engine cannot disagree.
    """
    from finance.debt_v14 import resolve_debt_sizing_terms

    try:
        resolve_debt_sizing_terms(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_debt_covenant_terms(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse a scenario that omits its balloon limit or DSRA months (#1429, D08 and D09).

    ``constraints.max_balloon_pct`` and the DSRA target months have no code default (they
    used to fall back to 0.10 and 6). Delegates to the debt engine's own resolvers, so
    pre-flight and the engine cannot disagree.
    """
    from finance.debt_v14 import (
        resolve_dsra_target_months,
        resolve_max_balloon_pct,
        resolve_upfront_fee_payment,
    )

    for resolve in (
        resolve_max_balloon_pct,
        resolve_dsra_target_months,
        resolve_upfront_fee_payment,
    ):
        try:
            resolve(raw_config)
        except ValueError as exc:
            errors.append(str(exc))


def _validate_equity_lockup_threshold(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse a scenario that omits its equity lock-up DSCR threshold (#1429, E01)."""
    from finance.equity_distribution_v14_hydra import (
        _named_equity_section,
        resolve_equity_min_dscr_threshold,
    )

    _, equity_section = _named_equity_section(raw_config)
    if equity_section and not bool(equity_section.get("enabled", True)):
        return
    try:
        resolve_equity_min_dscr_threshold(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_equity_reserve_months(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse invalid, out-of-range, or inconsistent equity reserve months (#1862, #1429 E01, #1399 DOM-1)."""
    from finance.debt_v14 import resolve_dsra_target_months
    from finance.equity_distribution_v14_hydra import (
        _named_equity_section,
        resolve_equity_min_reserve_months,
    )

    equity_section_name, equity_section = _named_equity_section(raw_config)
    allow_distinct = False
    if equity_section_name:
        allow_keys = [
            key
            for key in equity_section
            if isinstance(key, str) and key.lower() == "allow_distinct_reserve_months"
        ]
        if len(allow_keys) > 1:
            errors.append(
                f"Conflicting case-variant keys under `{equity_section_name}`: "
                f"{sorted(allow_keys)} (#1399)."
            )
            return
        if allow_keys:
            allow_key = allow_keys[0]
            allow_raw = equity_section[allow_key]
            if not isinstance(allow_raw, bool):
                errors.append(
                    f"{equity_section_name}.{allow_key} must be an explicit boolean "
                    f"(true or false), got {allow_raw!r} ({type(allow_raw).__name__}) (#1399)."
                )
                return
            allow_distinct = allow_raw

    if equity_section and not bool(equity_section.get("enabled", True)):
        return
    try:
        resolved_months, resolved_source = resolve_equity_min_reserve_months(raw_config)
    except ValueError as exc:
        msg = str(exc)
        if msg not in errors:
            errors.append(msg)
        return

    explicit_equity_reserve = bool(
        equity_section_name
        and any(str(key).lower() == "min_reserve_months" for key in equity_section)
    )
    if not explicit_equity_reserve or allow_distinct:
        return

    try:
        dsra_months, dsra_source = resolve_dsra_target_months(raw_config)
    except ValueError:
        return

    if not math.isclose(resolved_months, float(dsra_months), rel_tol=0.0, abs_tol=1e-9):
        errors.append(
            f"Inconsistent reserve months: {dsra_source}={dsra_months!r} differs from "
            f"{resolved_source}={resolved_months!r} (#1399 DOM-1). Align the two values, "
            f"omit {resolved_source} to inherit {dsra_source}, or explicitly declare "
            f"{equity_section_name}.allow_distinct_reserve_months: true."
        )


def _validate_mmra_terms(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Refuse a malformed major-maintenance reserve block (#1400 slice 2b).

    Delegates to the waterfall's own resolver, so pre-flight and the run cannot
    disagree. An absent block is not an error.
    """
    from finance.debt_v14 import resolve_balloon_treatment
    from finance.equity_distribution_v14_hydra import resolve_mmra_terms

    try:
        events = resolve_mmra_terms(raw_config)[0]
        if events and resolve_balloon_treatment(raw_config) == "cash_sweep":
            # The waterfall refuses this pair too. Saying so here lets the scenario form
            # refuse it when the scenario is built, not when it is first run.
            raise ValueError(
                "reserves.mmra is not supported with Financing_Terms.balloon_treatment "
                "cash_sweep, which is the default when it is not stated (#1400)"
            )
    except ValueError as exc:
        errors.append(str(exc))


def _validate_dsra_reserve_terms(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse malformed DSRA top-up or release terms (#1399 Part B)."""
    from finance.debt_v14 import (
        DEFAULT_TOP_UP_YEARS,
        RELEASE_AS_REQUIREMENT_FALLS,
        resolve_balloon_treatment,
        resolve_dsra_reserve_terms,
    )

    try:
        top_up_years, release, _ = resolve_dsra_reserve_terms(raw_config)
        if (top_up_years, release) != (
            DEFAULT_TOP_UP_YEARS,
            RELEASE_AS_REQUIREMENT_FALLS,
        ) and resolve_balloon_treatment(raw_config) == "cash_sweep":
            raise ValueError(
                "Financing_Terms.dsra.top_up_years and dsra.release are not supported "
                "with Financing_Terms.balloon_treatment cash_sweep, which is the default "
                "when it is not stated (#1399)"
            )
    except ValueError as exc:
        msg = str(exc)
        if msg not in errors:
            errors.append(msg)


def _validate_equity_lockup_terms(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse malformed lock-up tests or cure periods (#1400 slice 2a).

    Delegates to the waterfall's own resolver, so pre-flight and the run cannot
    disagree. Absent keys are not an error: they default to today's behaviour.
    """
    from finance.equity_distribution_v14_hydra import resolve_equity_lockup_terms

    try:
        resolve_equity_lockup_terms(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_tranche_currency(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse malformed or unmodelled per-tranche currency terms (#2295 T7).

    Delegates to the debt layer's own resolver, so pre-flight and the run cannot
    disagree. An absent ``Financing_Terms.tranche_currency`` is not an error.
    """
    from finance.debt_v14 import resolve_tranche_currency

    try:
        resolve_tranche_currency(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_dated_schedules(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Refuse malformed per-tranche dated repayment schedules (#2295 T8).

    Delegates to the debt layer's own resolver, so pre-flight and the run cannot
    disagree. An absent ``Financing_Terms.dated_schedule`` is not an error.
    """
    from finance.debt_v14 import resolve_dated_schedules

    try:
        resolve_dated_schedules(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_facilities_block(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse a malformed or switched-on ``Financing_Terms.facilities`` block (#2295).

    The debt engine does not read the list, so a run must not accept one that says it is in
    use. Delegates to :func:`finance.debt_v14.recorded_facilities_block`. An omitted
    ``Financing_Terms.facilities`` block is not an error.
    """
    from finance.debt_v14 import recorded_facilities_block

    try:
        recorded_facilities_block(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_payment_support_block(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse a malformed or switched-on ``Financing_Terms.payment_support`` block (#2295 T4, #1399).

    Payment-support cashflows are not wired into the engine, so pre-flight refuses
    ``enabled: true`` while validating all fields when ``enabled: false`` is declared.
    Delegates to :func:`finance.debt_v14.parse_payment_support_block`. An omitted
    ``Financing_Terms.payment_support`` block is not an error.
    """
    from finance.debt_v14 import parse_payment_support_block

    try:
        parse_payment_support_block(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_p90_cover(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Refuse a bad opt-in ``Financing_Terms.p90_cover_min_dscr`` (#1895).

    Delegates to the pipeline's own resolver, so pre-flight and the run cannot disagree.
    An absent term is not an error: it has no default and sizes nothing.
    """
    from analytics.finance.p90_cover import resolve_p90_cover

    try:
        resolve_p90_cover(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_bridge_period_treatment(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse an unknown bridge_period_treatment (#1564).

    Opt-in: absent defaults to 'historical_fold'. Delegates to
    :func:`finance.debt_v14.resolve_bridge_period_treatment`, the engine's own resolver.
    """
    from finance.debt_v14 import resolve_bridge_period_treatment

    try:
        resolve_bridge_period_treatment(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_project_discount_rate(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse a scenario that declares no project discount rate (#1429).

    Runs whenever the ``cashflow`` module is validated, which every pipeline caller
    requests: such a scenario must carry ``returns.project_discount_rate``. Delegates to
    :func:`analytics.core.metrics.resolve_project_discount_rate`, the resolver the
    pipeline uses, so pre-flight and the KPI pass cannot disagree.
    There is no code default.
    """
    from analytics.core.metrics import resolve_project_discount_rate

    try:
        resolve_project_discount_rate(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


#: P3-COV-05 (#1399 part A): a declared receivables guarantee that nothing models.
RECEIVABLES_GUARANTEE_KEY = "receivables_guarantee_months"


def _validate_no_receivables_guarantee(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Refuse ``receivables_guarantee_months``, which has no consumer (#1399 part A).

    The key was declared in every committed scenario, usually as nine months of "CEB
    payment risk", yet nothing in the engine read it: no receivables guarantee, standby
    letter of credit or other payment-support cash flow is modelled, so the value changed
    nothing while reading as a modelled protection (``FRAMEWORK-02``: no silent dead
    config). Refused wherever it appears under ``Financing_Terms``, either directly or
    under ``reserves``, until a consumer exists. The real support terms await an
    authenticated term sheet (#920, #1399 part B).
    """
    if not isinstance(raw_config, Mapping):
        return
    for section_key, section in raw_config.items():
        if not (
            isinstance(section_key, str) and section_key.lower() == "financing_terms"
        ):
            continue
        if not isinstance(section, Mapping):
            continue
        candidates = [(f"{section_key}.{RECEIVABLES_GUARANTEE_KEY}", section)]
        reserves = section.get("reserves")
        if isinstance(reserves, Mapping):
            candidates.append(
                (f"{section_key}.reserves.{RECEIVABLES_GUARANTEE_KEY}", reserves)
            )
        for path, node in candidates:
            if RECEIVABLES_GUARANTEE_KEY in node:
                errors.append(
                    f"{path} is not modelled: nothing in the engine reads it, so no "
                    "receivables guarantee, standby letter of credit or payment-support "
                    "cash flow follows from it and the value would be silently ignored "
                    "(FRAMEWORK-02, audit P3-COV-05). Remove the key; to record advisory "
                    "non-cashflow payment-support metadata, use "
                    "`Financing_Terms.payment_support` with `enabled: false` (#2295 T4). "
                    "Receivables support awaits authenticated term-sheet terms (#920)."
                )


def _validate_grid_conditionals(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Validate the CROSS-FIELD / conditional grid rules a flat spec cannot express (#873 D2).

    Opt-in / present-only. The flat required-field specs (module ``"grid"``) already
    enforce presence + per-leaf type of the D1 core and the D2 structured ``poc`` /
    ``thevenin`` fields; this delegates the DEPENDENT rules to
    :func:`analytics.grid.grid_interface_schema.validate_grid_block` — the schema module's
    single authority — so pre-flight and the study layer can never drift:

      * ``thevenin.short_circuit_mva_min`` must be <= ``..._max`` (the IEC-60909 min case
        governs the screen);
      * an ESTIMATED ``thevenin.assumption_basis`` (``screening_estimate``) requires the
        opt-in ``grid.allow_unvalidated_grid: true`` (mirrors ``allow_unvalidated_flat_cf``);
      * a per-tech ``generation.technologies.<name>.grid`` block is validated (rated_mva,
        converter_type enum, converter-interfaced tech, enum-only-needs-opt-in).

    It runs only when a top-level ``grid`` block OR a per-tech ``grid`` interface is
    present, so every grid-absent scenario is byte-identical (no import, no error).
    """
    has_top_grid = isinstance(raw_config, Mapping) and isinstance(
        raw_config.get("grid"), Mapping
    )
    generation = (
        raw_config.get("generation") if isinstance(raw_config, Mapping) else None
    )
    techs = generation.get("technologies") if isinstance(generation, Mapping) else None
    has_tech_grid = isinstance(techs, Mapping) and any(
        isinstance(block, Mapping) and "grid" in block for block in techs.values()
    )
    if not (has_top_grid or has_tech_grid):
        return

    from analytics.grid.grid_interface_schema import validate_grid_block

    validate_grid_block(raw_config, errors)


def _validate_site_analysis_blocks(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Validate the optional site-analysis blocks a scenario declares (#1754).

    Present-only: a scenario with none of ``storage_options``, ``solar_storage_sizing``,
    ``financing_screening`` or ``equipment_cost_parity`` imports nothing and gets no error,
    so it stays byte-identical. A declared block is checked by
    :func:`analytics.site_analysis_blocks.validate_site_analysis_blocks`, the contract the
    analyses themselves resolve through, so pre-flight and the analyses cannot drift.
    """
    if not isinstance(raw_config, Mapping) or not any(
        name in raw_config
        for name in (
            "storage_options",
            "solar_storage_sizing",
            "financing_screening",
            "equipment_cost_parity",
        )
    ):
        return

    from analytics.site_analysis_blocks import validate_site_analysis_blocks

    validate_site_analysis_blocks(raw_config, errors)


def _validate_bess_economics_block(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Validate a declared ``bess_economics`` block (#1774).

    Present-only: a scenario without the block imports nothing and gets no error. A declared
    block is checked by :func:`finance.bess_project_economics.validate_bess_economics_block`,
    the contract the analysis itself reads, so pre-flight and the analysis cannot drift.
    """
    if not isinstance(raw_config, Mapping) or "bess_economics" not in raw_config:
        return

    from finance.bess_project_economics import validate_bess_economics_block

    validate_bess_economics_block(raw_config, errors)


def _validate_epc_block(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Validate a declared ``epc`` block (#1780) or ``scenario_kind`` (#2698).

    Present-only: a scenario with neither imports nothing and gets no error. A declared
    block is checked by :func:`finance.epc_margin.validate_epc_block`, the contract the
    computation itself reads, so pre-flight and the computation cannot drift.
    """
    if not isinstance(raw_config, Mapping):
        return
    if "epc" not in raw_config and "scenario_kind" not in raw_config:
        return

    from finance.epc_margin import validate_epc_block

    validate_epc_block(raw_config, errors)


def _validate_lender_terms(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Validate a declared ``lender_terms`` block (#1629); present-only, as ``epc`` is."""
    if not isinstance(raw_config, Mapping) or "lender_terms" not in raw_config:
        return

    from analytics.lender_terms import LenderTermsError, validate_block

    try:
        validate_block(raw_config)
    except LenderTermsError as exc:
        errors.append(str(exc))


def _validate_carbon_credits(raw_config: Mapping[str, Any], errors: list[str]) -> None:
    """Validate a declared ``carbon_credits`` block (#1428); present-only, as ``epc`` is."""
    if not isinstance(raw_config, Mapping) or "carbon_credits" not in raw_config:
        return

    from analytics.carbon_credits import CarbonCreditsError, carbon_credits_result

    try:
        carbon_credits_result(raw_config)
    except CarbonCreditsError as exc:
        errors.append(str(exc))


def _validate_spv_commercial_structure(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Validate an optional ``spv_commercial_structure`` block (#2541).

    Present-only: absent scenarios are untouched. Present blocks validate strictly against
    :func:`finance.spv_land_lease_waterfall.validate_spv_commercial_structure_block`.
    """
    if (
        not isinstance(raw_config, Mapping)
        or "spv_commercial_structure" not in raw_config
    ):
        return

    from finance.spv_land_lease_waterfall import (
        validate_spv_commercial_structure_block,
    )

    validate_spv_commercial_structure_block(raw_config, errors)


def _validate_funded_debt_tranche_rates(
    raw_config: Mapping[str, Any], errors: list[str]
) -> None:
    """Require at least one explicit positive funded debt tranche rate (#2910).

    Delegates to :func:`finance.debt_v14.resolve_funded_debt_tranche_rates`, so pre-flight
    and :func:`finance.debt_v14.apply_debt_layer` agree on every config shape while keeping
    unlevered (``debt_ratio == 0``), ``allow_toy_fallback``, and EPC-only scenarios clean.
    """
    from finance.debt_v14 import resolve_funded_debt_tranche_rates

    try:
        resolve_funded_debt_tranche_rates(raw_config)
    except ValueError as exc:
        errors.append(str(exc))


def _validate_tax_interest_deductibility(
    raw_config: Mapping[str, Any],
    errors: list[str],
    *,
    require_tax: bool,
) -> None:
    """Require an explicit Python ``bool`` ``tax.interest_deductibility`` (#2910).

    Operating scenarios where ``tax`` is active (or ``"cashflow"`` validation is requested)
    must declare ``tax.interest_deductibility`` as a strict boolean (``True`` or ``False``),
    never ``int`` ``0``/``1``, ``np.bool_``, ``None``, or string ``"true"``. EPC-only
    scenarios (:func:`finance.epc_margin.is_epc_only_scenario`) have no operating tax block
    and are skipped.
    """
    if not isinstance(raw_config, Mapping):
        return

    from finance.epc_margin import is_epc_only_scenario

    if is_epc_only_scenario(raw_config):
        return

    tax_keys = [k for k in raw_config if isinstance(k, str) and k.lower() == "tax"]
    if len(tax_keys) > 1:
        errors.append(
            f"Conflicting case-variant tax sections declared: {sorted(tax_keys)} (#2910)."
        )
        return

    if not tax_keys:
        if require_tax:
            errors.append(
                "Missing `tax` section: operating scenarios must declare "
                "`tax.interest_deductibility` as an explicit boolean (true or false) (#2910)."
            )
        return

    tax_section_key = tax_keys[0]
    tax_cfg = raw_config[tax_section_key]
    if not isinstance(tax_cfg, Mapping):
        errors.append(
            f"Invalid `{tax_section_key}` section: expected mapping/dict, got {tax_cfg!r} (#2910)."
        )
        return

    if not require_tax and not tax_cfg:
        return

    id_keys = [
        k
        for k in tax_cfg
        if isinstance(k, str) and k.lower() == "interest_deductibility"
    ]
    if len(id_keys) > 1:
        errors.append(
            f"Conflicting case-variant keys under `{tax_section_key}`: {sorted(id_keys)} (#2910)."
        )
        return

    if not id_keys:
        errors.append(
            "tax.interest_deductibility is required on operating scenarios and must be "
            "an explicit boolean (true or false) (#2910)."
        )
        return

    id_key = id_keys[0]
    if id_key != "interest_deductibility":
        errors.append(
            f"{tax_section_key}.{id_key} must be spelled `tax.interest_deductibility` "
            "with an explicit boolean (true or false) (#2910)."
        )
        return

    val = tax_cfg["interest_deductibility"]
    if not isinstance(val, bool):
        errors.append(
            "tax.interest_deductibility must be an explicit boolean (true or false), "
            f"got {val!r} ({type(val).__name__}) (#2910)."
        )


def validate_config_for_v14(
    raw_config: Mapping[str, Any],
    config_path: str | None,
    modules: Sequence[str] | None,
    *,
    allow_flat_fx: bool = False,
) -> None:
    """
    Validate raw config against registered field specs for v14.

    Parameters
    ----------
    raw_config
        Configuration dictionary produced by scenario_loader.
    config_path
        Human-friendly identifier for errors (filename or label).
    modules
        Logical module names to validate against
        (e.g. ["cashflow"], ["cashflow", "debt"]).

    Raises
    ------
    ConfigValidationError
        If required fields are missing or invalid.
    """
    from finance.native_cost_inputs import normalize_native_capex

    try:
        raw_config = normalize_native_capex(raw_config)
    except ValueError as exc:
        raise ConfigValidationError(f"Config '{config_path}': {exc}") from exc
    errors: list[str] = []

    # A per-block spec cannot see an unused case-variant section (#1643).
    from finance.cost_input_currency import validate_cost_input_currencies

    try:
        validate_cost_input_currencies(raw_config)
    except ValueError as exc:
        errors.append(str(exc))

    # 1. Validate FX section (always required for v14 unless allow_flat_fx=True)
    _validate_fx_section(raw_config, errors, allow_flat_fx=allow_flat_fx)

    # 1b. Validate any declared technology `type` against the enum (ARCH-6, #488).
    _validate_technology_types(raw_config, errors)
    _validate_bess_sizing(raw_config, errors)

    # 1c. Validate any declared run mode (`run.mode` / `run_mode`) against the
    # #733 contract (opt-in: absent -> no error).
    _validate_run_mode(raw_config, errors)

    # 1d. Validate any declared taxes_indirect block against the #738 contract
    # (opt-in: absent -> no error; present -> the engine resolver's exact rules).
    _validate_taxes_indirect(raw_config, errors)

    # 1e. Validate the CROSS-FIELD grid rules a flat spec cannot express (#873 D2):
    # the Thevenin min<=max range, the estimated-basis opt-in gate, and any per-tech
    # `generation.technologies.<name>.grid` interface. Opt-in / present-only, so
    # grid-absent scenarios are byte-identical.
    _validate_grid_conditionals(raw_config, errors)

    # 1f. A balloon refinance takes both of its terms from YAML; there is no code
    # default (#1396). Present-only: other treatments are untouched.
    _validate_refinance_terms(raw_config, errors)

    # 1f. Validate any declared cashflow.resolution / cashflow.within_year_profile
    # against the A3 contract (F-03, #1394). Opt-in: both absent -> the annual grid and
    # an even profile, no error, byte-identical. A present-but-unsupported value fails
    # here, before evaluation begins, naming the path and the accepted values.
    _validate_cashflow_period_fields(raw_config, errors)

    # 1g. Refuse Financing_Terms receivables_guarantee_months, which nothing in the
    # engine reads (P3-COV-05, #1399 part A), and validate any opt-in default-off
    # Financing_Terms.payment_support record block (#2295 T4, #1399).
    _validate_no_receivables_guarantee(raw_config, errors)
    _validate_payment_support_block(raw_config, errors)

    # 1h. Validate any declared Financing_Terms.bridge_period_treatment (#1564).
    # Opt-in: absent defaults to "historical_fold" (byte-identical baseline).
    _validate_bridge_period_treatment(raw_config, errors)

    # 1i. Validate any declared site-analysis block (#1754): storage options, solar
    # storage sizing, financing screening and equipment cost parity. Present-only, so a
    # scenario without them is byte-identical; a present block is strict.
    _validate_site_analysis_blocks(raw_config, errors)

    # 1j. Validate a declared standalone battery-economics block (#1774). Present-only.
    _validate_bess_economics_block(raw_config, errors)

    # 1k. Validate a declared EPC construction-margin block (#1780). Present-only.
    _validate_epc_block(raw_config, errors)
    _validate_lender_terms(raw_config, errors)
    _validate_carbon_credits(raw_config, errors)

    # 1l. Validate an optional SPV land-ownership / lease-back waterfall block (#2541).
    _validate_spv_commercial_structure(raw_config, errors)

    # 1m. Validate an optional mini-hydro block (#3015). Present-only.
    from analytics.hydro_wiring import validate_hydro_block_for_schema_guard

    try:
        validate_hydro_block_for_schema_guard(raw_config)
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        errors.append(f"hydro block validation failed: {exc}")

    # 2. Ensure modules are imported so they can register field specs
    module_list = list(modules) if modules is not None else []

    # Auto-enforce the wind / era5 interface schemas whenever the scenario actually
    # declares a resource.wind / resource.era5 block. These lender-grade interface guards
    # were registered but DORMANT: every live caller passes ['cashflow','debt'], so a
    # scenario could carry a malformed wind/era5 block that never got validated. Adding the
    # module only when the block is present keeps non-wind scenarios untouched (and all
    # shipped wind scenarios already satisfy the schema, so this is byte-identical today).
    # `crossval` (#612) is the OPT-IN second-source cross-validation block: validated only
    # when declared, so scenarios without it are untouched (byte-identical, feature default
    # OFF). Same auto-enforce approach as wind/era5.
    resource = raw_config.get("resource") if isinstance(raw_config, Mapping) else None
    if isinstance(resource, Mapping):
        for _block in ("wind", "era5", "crossval"):
            if isinstance(resource.get(_block), Mapping) and _block not in module_list:
                module_list.append(_block)
    # `grid` (#872) is a TOP-LEVEL block (design-stage grid-strength study), not a
    # `resource.*` sub-block. Validate its strict fields only when a scenario declares a
    # top-level `grid` mapping, so every non-grid scenario stays byte-identical (the
    # feature is default-off — `grid.study_enabled` gates it).
    if isinstance(raw_config, Mapping):
        if isinstance(raw_config.get("grid"), Mapping) and "grid" not in module_list:
            module_list.append("grid")
    for name in module_list:
        _ensure_module_registered(name)

    # 2b. A run that computes cashflows discounts them, so it must declare its project
    # discount rate; there is no code default (#1429). Every pipeline caller passes
    # "cashflow". Narrower validations (an FX-only or grid-only check) do not discount
    # and are not asked for one. Operating scenarios with active tax must also declare
    # explicit boolean tax.interest_deductibility (#2910).
    if "cashflow" in module_list:
        _validate_project_discount_rate(raw_config, errors)
    _validate_tax_interest_deductibility(
        raw_config, errors, require_tax=("cashflow" in module_list)
    )

    # 2c. A run that sizes debt reads its gearing, target DSCR and (under DSCR sizing)
    # downside factor from YAML; none has a code default (#1429). Every strict pipeline
    # run validates "debt". When funded debt is active, an explicit positive tranche
    # rate is also required at pre-flight (#2910).
    if "debt" in module_list:
        _validate_debt_sizing_terms(raw_config, errors)
        _validate_funded_debt_tranche_rates(raw_config, errors)
        _validate_debt_covenant_terms(raw_config, errors)
        _validate_equity_lockup_threshold(raw_config, errors)
        _validate_equity_reserve_months(raw_config, errors)
        _validate_p90_cover(raw_config, errors)
        _validate_mmra_terms(raw_config, errors)
        # #1399 Part B: a declared top-up period or release rule must be one it models.
        _validate_dsra_reserve_terms(raw_config, errors)
        _validate_equity_lockup_terms(raw_config, errors)
        _validate_tranche_currency(raw_config, errors)
        _validate_dated_schedules(raw_config, errors)
        _validate_facilities_block(raw_config, errors)

    # 3. Collect and validate registered specs for requested modules
    specs: list[Any] = []
    try:
        refuse_case_variants(raw_config)
    except ValueError as exc:
        # The specs find their paths without regard to capitals, so with one setting in
        # two spellings they could not say which of the two they checked (#3061).
        errors.append(str(exc))
    else:
        for name in module_list:
            specs.extend(get_required_fields(name))

    for spec in specs:
        logical_name: str = str(getattr(spec, "name", "<unknown>"))
        paths: Sequence[PathSpec] = getattr(spec, "paths", ()) or ()
        required: bool = bool(getattr(spec, "required", True))
        validator = getattr(spec, "validator", None)
        severity: str = str(getattr(spec, "severity", SEVERITY_ERROR)).lower()

        # Only hard-enforce error-level fields here.
        if severity != SEVERITY_ERROR:
            continue

        if (
            logical_name == "fx_start_lkr_per_usd"
            and allow_flat_fx is True
            and isinstance(raw_config, Mapping)
            and raw_config.get("fx") is None
        ):
            continue

        # The EPC scalar path list cannot express a bottom-up cost contract.
        # For the already-supported derived branch, validate using the same
        # pre-levy resolver as finance, on a price-basis-resolved copy. Do not
        # synthesize an authored flat total or relax the other required fields.
        if logical_name == "epc_usd_total":
            from finance.debt_v14 import (
                _lookup_case_insensitive,
                _section_case_insensitive,
            )

            capex = _section_case_insensitive(raw_config, "capex")
            if capex and _lookup_case_insensitive(capex, "derive_from_breakdown"):
                from finance.capex_price_basis import apply_capex_price_basis
                from finance.debt_v14 import _extract_capex_base_usd

                try:
                    _extract_capex_base_usd(apply_capex_price_basis(raw_config))
                except (ValueError, TypeError, ArithmeticError) as exc:
                    errors.append(f"epc_usd_total: {exc}")
                continue

        value = _first_resolved_value(raw_config, paths)
        tax_resolution_error: str | None = None
        if (
            logical_name == "corporate_tax_rate"
            and value is None
            and isinstance(raw_config, Mapping)
        ):
            from finance.cashflow_v14_tax import (
                _refuse_explicit_null_tax_fields,
                declared_project_jurisdiction,
                resolve_direct_tax_from_pack,
            )

            _, tax_block = _lookup_key_case_insensitive(raw_config, "tax")
            try:
                if (
                    isinstance(tax_block, Mapping)
                    and declared_project_jurisdiction(raw_config) is not None
                ):
                    _refuse_explicit_null_tax_fields(tax_block)
                    resolved_tax = resolve_direct_tax_from_pack(raw_config)
                    value = resolved_tax.corporate_tax_rate
            except (ValueError, TypeError, KeyError) as exc:
                tax_resolution_error = str(exc)
                value = None

        ok = True
        validator_error: str | None = None

        if required and value is None:
            ok = False

        if ok and validator is not None:
            try:
                if not validator(value):
                    ok = False
            except (
                ValueError,
                TypeError,
                KeyError,
                ArithmeticError,
                RuntimeError,
            ) as exc:
                validator_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "Validator for '%s' raised %s: %s",
                    logical_name,
                    type(exc).__name__,
                    exc,
                )
                ok = False

        if not ok:
            path_labels = [".".join(p) for p in paths] or ["<no paths>"]
            detail = f"{logical_name} (paths: {', '.join(path_labels)})"
            if tax_resolution_error is not None:
                detail = f"{detail} [jurisdiction pack resolution failed: {tax_resolution_error}]"
            elif validator_error is not None:
                detail = f"{detail} [validator raised {validator_error}]"
            errors.append(detail)

    # 4. Raise aggregate error if any checks failed
    if errors:
        header = (
            f"Config '{config_path}' is missing or has invalid required fields: "
            if config_path
            else "Config is missing or has invalid required fields: "
        )
        details = "; ".join(sorted(errors))
        raise ConfigValidationError(header + details)


__all__: list[str] = [
    "ConfigValidationError",
    "validate_config_for_v14",
]
# EOF
