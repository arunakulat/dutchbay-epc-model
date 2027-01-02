from __future__ import annotations

import copy
import logging
import math
import numbers
from collections.abc import Mapping
from collections.abc import Sequence as Seq
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

from analytics.loader.unique_keys import key_case_insensitive, lookup_case_insensitive

from .cashflow_v14_contracts import CashflowParams
from .cashflow_v14_fx import (
    FX_CURVE_PATHS,
    FX_DRIFT_PATHS,
    _financial_close_spot,
)
from .cashflow_v14_utils import (
    CAPACITY_FACTOR_PATHS,
    CAPACITY_MW_PATHS,
    CAPEX_TOTAL_PATHS,
    CURTAILMENT_PATHS,
    DEGRADATION_PATHS,
    ENV_SURCHARGE_PATHS,
    FX_START_PATHS,
    GRID_LOSS_PATHS,
    GRID_OUTAGE_PATHS,
    OPEX_ESCALATION_PATHS,
    RISK_HAIRCUT_PATHS,
    SOCIAL_LEVY_PATHS,
    SUCCESS_FEE_PATHS,
    _as_float_or_none,
    _pct_to_decimal,
    _resolve_first,
    as_float,
    as_int,
    as_int_or_none,
    as_path_tuples,
    get_nested,
)
from .cost_input_currency import validate_cost_input_currencies
from .import_levies import resolve_indirect_taxes

logger = logging.getLogger(__name__)


def _resolve_self_curtailment_composed(
    raw: Dict[str, Any], config_curtailment_pct: float
) -> float:
    """Compose the self-curtailment fraction into curtailment_pct — DEFAULT-OFF (#885, D6b).

    Returns ``config_curtailment_pct`` UNCHANGED (byte-identical) unless the explicit
    finance-wiring opt-in ``grid.qsts.finance_wiring.enabled: true`` is set. The opt-in
    check runs FIRST and short-circuits before any grid/QSTS import, so the committed canon
    never touches the ``[grid]`` extra and stays byte-identical.

    When the opt-in IS set, it runs the gated D6a QSTS study
    (:func:`analytics.grid.curtailment_qsts.run_qsts_curtailment` — itself default-off /
    real-feeder-guarded) and composes ONLY ``self_curtailed_pct`` (never deemed-paid) into
    the loss key via :func:`finance.self_curtailment_v14.compose_curtailment`.
    """
    # Lazy imports: keep the committed cashflow free of the analytics.grid / self_curtailment
    # dependency surface (and the [grid] OpenDSS extra) on the default-off path.
    from .self_curtailment_v14 import (
        compose_curtailment,
        require_canonical_self_curtailment_finance_config,
        resolve_self_curtailment_decimal,
        self_curtailment_finance_wiring_enabled,
    )

    if not self_curtailment_finance_wiring_enabled(raw):
        return config_curtailment_pct

    # CESSPIT before CASPER: reject an incomplete/synthetic KPI-moving configuration before
    # importing or invoking the optional OpenDSS layer. Direct _build_cashflow_params calls
    # therefore get the same deterministic pre-flight error precedence as full pipelines.
    require_canonical_self_curtailment_finance_config(raw)

    from analytics.grid.curtailment_qsts import run_qsts_curtailment

    result = run_qsts_curtailment(raw)
    self_curtail = resolve_self_curtailment_decimal(raw, result)
    if self_curtail <= 0.0:
        return config_curtailment_pct
    composed = compose_curtailment(config_curtailment_pct, self_curtail)
    logger.info(
        "D6b self-curtailment wired into curtailment_pct: config=%.6f self=%.6f "
        "composed=%.6f (deemed-paid excluded — KPI-neutral per CEB SPPA).",
        config_curtailment_pct,
        self_curtail,
        composed,
    )
    return composed


def _stated_number(
    raw: Dict[str, Any], *paths: tuple[str, ...] | str
) -> tuple[float | None, str]:
    """Return the first stated number among ``paths`` and the key that states it.

    An absent or null setting gives ``None``. A setting that is there but is not a finite
    number (``"2.5%"``, ``true``, ``.nan``) is refused and named: read as absent, a loss,
    levy or haircut became zero and the result improved without a message (#3061).
    """
    # Refuses one setting that is stated differently under two names.
    _resolve_first(raw, *paths)
    for path in paths:
        value = _resolve_first(raw, path)
        if value is not None:
            key = path if isinstance(path, str) else ".".join(path)
            return as_float(value, key=key), key
    return None, ""


def _stated_rate(
    raw: Dict[str, Any],
    *paths: tuple[str, ...] | str,
    lowest: float = 0.0,
) -> float:
    """Return a stated rate as a decimal from ``lowest`` to 1, or 0 when none is stated.

    A negative loss, levy, fee or haircut adds cash, so it is refused. Only an escalation
    may be negative, and passes its own ``lowest``.
    """
    value, key = _stated_number(raw, *paths)
    if value is None:
        return 0.0
    try:
        rate = _pct_to_decimal(value)
    except ValueError as exc:
        raise ValueError(f"{key}: {value!r} is above 100 percent") from exc
    if rate is None or rate < lowest:
        floor = (
            "a loss, levy, fee or haircut must be 0 or more"
            if lowest == 0.0
            else f"the lowest escalation is {lowest:g}, a decimal"
        )
        raise ValueError(f"{key}: {value!r} is out of range; {floor}")
    return rate


def _opex_escalation(raw: Dict[str, Any]) -> float:
    """Return the single-rate opex escalation; negative means falling costs."""
    return _stated_rate(
        raw, *OPEX_ESCALATION_PATHS, lowest=_LOWEST_ESCALATION_PCT / 100.0
    )


def _resolve_fx_start(raw: Dict[str, Any]) -> float:
    """Resolve a start FX rate for USD tariff translation.

    Prefers the scenario's explicit ``fx.start_lkr_per_usd``; when no fx block is
    present (lightweight / hand-authored configs) falls back to the single
    config-sourced reference rate (``config/defaults.yaml``), never a Python
    literal (CESSPIT / ARCH-01).
    """
    from analytics.fx.fx_fetch import default_fx_lkr_per_usd

    fx_start, key = _stated_number(raw, *FX_START_PATHS)
    if fx_start is not None:
        if fx_start <= 0:
            raise ValueError(f"{key}: {fx_start!r} must be above 0")
        return fx_start
    return default_fx_lkr_per_usd()


TARIFF_LKR_PER_KWH_PATHS: tuple[tuple[str, ...] | str, ...] = (
    ("tariff", "lkr_per_kwh"),
    ("tariff", "lkr_kwh"),
    ("tariff", "tariff_lkr_per_kwh"),
    ("revenue", "tariff_lkr_per_kwh"),
    ("revenue", "tariff_lkr_kwh"),
    "tariff_lkr_per_kwh",
    "tariff_lkr",
    "tariff",
)

TARIFF_USD_PER_MWH_PATHS: tuple[tuple[str, ...] | str, ...] = (
    ("tariff", "usd_per_mwh"),
    ("tariff", "tariff_usd_per_mwh"),
    ("revenue", "tariff_usd_per_mwh"),
    "tariff_usd_per_mwh",
)

TARIFF_USD_PER_KWH_PATHS: tuple[tuple[str, ...] | str, ...] = (
    ("tariff", "usd_per_kwh"),
    ("tariff", "tariff_usd_per_kwh"),
    ("revenue", "tariff_usd_per_kwh"),
    "tariff_usd_per_kwh",
)

#: Ordered schema-validation paths placing 2-segment keys ahead of bare top-level ``tariff``
#: so ``{"tariff": {"usd_per_mwh": ...}}`` resolves the numeric leaf before the parent mapping.
TARIFF_SCHEMA_PATHS: tuple[tuple[str, ...], ...] = (
    ("tariff", "lkr_per_kwh"),
    ("tariff", "lkr_kwh"),
    ("tariff", "tariff_lkr_per_kwh"),
    ("revenue", "tariff_lkr_per_kwh"),
    ("revenue", "tariff_lkr_kwh"),
    ("tariff", "usd_per_mwh"),
    ("tariff", "tariff_usd_per_mwh"),
    ("revenue", "tariff_usd_per_mwh"),
    ("tariff", "usd_per_kwh"),
    ("tariff", "tariff_usd_per_kwh"),
    ("revenue", "tariff_usd_per_kwh"),
    ("tariff_lkr_per_kwh",),
    ("tariff_lkr",),
    ("tariff_usd_per_mwh",),
    ("tariff_usd_per_kwh",),
    ("tariff",),
)

OPEX_USD_PER_YEAR_PATHS: tuple[tuple[str, ...] | str, ...] = (
    ("opex", "usd_per_year"),
    ("opex", "usd_annual"),
    ("opex", "annual_opex_usd"),
    ("costs", "opex_usd_per_year"),
    ("costs", "opex_annual_usd"),
    "opex_usd_per_year",
)


def _resolve_scalar_tariff_candidate(
    raw: Dict[str, Any],
    candidates: tuple[tuple[str, ...] | str, ...],
) -> float | None:
    raw_val = _resolve_first(raw, *candidates)
    if raw_val is None or isinstance(raw_val, Mapping):
        return None
    converted = _as_float_or_none(raw_val)
    if converted is None:
        raise ValueError(f"Invalid non-finite or boolean tariff value: {raw_val!r}")
    return converted


def _resolve_tariff_lkr_per_kwh(raw: Dict[str, Any]) -> float | None:
    """Resolve tariff in canonical LKR/kWh units.

    Canonical scenarios provide LKR/kWh directly. Lightweight lender-stack
    tests and some hand-authored scenario dictionaries provide USD/MWh; convert
    those using the same legacy FX fallback as cashflow_v14_fx when no explicit
    FX block exists.
    """
    tariff_lkr = _resolve_scalar_tariff_candidate(raw, TARIFF_LKR_PER_KWH_PATHS)
    tariff_usd_mwh = _resolve_scalar_tariff_candidate(raw, TARIFF_USD_PER_MWH_PATHS)
    tariff_usd_kwh = _resolve_scalar_tariff_candidate(raw, TARIFF_USD_PER_KWH_PATHS)
    stated = {
        "LKR per kWh": tariff_lkr,
        "USD per MWh": tariff_usd_mwh,
        "USD per kWh": tariff_usd_kwh,
    }
    units = [unit for unit, value in stated.items() if value is not None]
    if len(units) > 1:
        raise ValueError(
            f"the tariff is stated in {' and in '.join(units)}: one setting written "
            "twice; keep one."
        )
    if tariff_lkr is not None:
        return tariff_lkr
    if tariff_usd_mwh is not None:
        return tariff_usd_mwh * _resolve_fx_start(raw) / 1000.0
    if tariff_usd_kwh is not None:
        return tariff_usd_kwh * _resolve_fx_start(raw)
    return None


#: The fields that state the project's life in years. They are not ranked: every one that a
#: scenario states must give the same number.
PROJECT_LIFE_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("project", "life_years"),
    ("project", "project_life_years"),
    ("parameters", "project_life_years"),
    ("parameters", "life_years"),
    ("returns", "project_life_years"),
)
#: Operating years stated elsewhere do not state the life, but must agree with it.
_OPERATING_YEARS_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("timeline", "ops_years"),
    ("project", "operating_years"),
)
_PROJECT_LIFE_RANGE_YEARS = (5, 60)


def _extract_project_life_years(
    raw: Dict[str, Any],
    *,
    log: bool = True,
) -> int:
    """The project life in years, as the scenario states it (#2712).

    It is never worked out from another figure: not from the loan tenor, nor from a field
    whose name happens to mention a life or a horizon.

    Raises:
        ValueError: No field states the life, one of them is not a whole number in range, or
            they disagree.
    """
    stated: Dict[str, int] = {}
    low, high = _PROJECT_LIFE_RANGE_YEARS
    for path in (*PROJECT_LIFE_FIELDS, *_OPERATING_YEARS_FIELDS):
        value = get_nested(raw, list(path), None)
        if value is None:
            continue
        years = as_int_or_none(value)
        whole = not isinstance(value, bool) and (
            not isinstance(value, float) or value.is_integer()
        )
        if years is None or not whole or not low <= years <= high:
            raise ValueError(
                f"{'.'.join(path)} must be a whole number of years from {low} to {high}, "
                f"got {value!r}"
            )
        stated[".".join(path)] = years
    if not set(stated) & {".".join(path) for path in PROJECT_LIFE_FIELDS}:
        raise ValueError(
            "the scenario does not state the project life: give project.life_years, in "
            "years. It is not taken from the loan tenor or from any other figure"
        )
    if len(set(stated.values())) > 1:
        listed = ", ".join(f"{name} = {years}" for name, years in stated.items())
        raise ValueError(f"the scenario states different project lives: {listed}")
    label, life = next(iter(stated.items()))
    if log:
        logger.debug("Project life resolved from %s = %d years", label, life)
    return life


def stated_project_life(raw: Mapping[str, Any]) -> Optional[int]:
    """The project life the scenario states, or None when no field states one (#2697).

    Raises:
        ValueError: As :func:`_extract_project_life_years`, for a life that is stated but
            unusable, or stated twice with different figures.
    """
    config = dict(raw)
    if all(
        get_nested(config, list(path), None) is None for path in PROJECT_LIFE_FIELDS
    ):
        return None
    return _extract_project_life_years(config, log=False)


def with_project_life(config: Dict[str, Any], years: int) -> Dict[str, Any]:
    """A copy of ``config`` with its project life set to ``years`` (#2712).

    The life is written to ``project.life_years`` and to every other field in which this
    scenario already states it, so an edited life never disagrees with itself.
    """
    updated = dict(config)
    for block, key in (*PROJECT_LIFE_FIELDS, *_OPERATING_YEARS_FIELDS):
        section = updated.get(block)
        stated = isinstance(section, dict) and section.get(key) is not None
        if stated or (block, key) == PROJECT_LIFE_FIELDS[0]:
            updated[block] = {**(section or {}), key: years}
    return updated


def _resolve_first_year_grid_unavailable_months(raw: Dict[str, Any]) -> float:
    """Return ``project.first_year_grid_unavailable_months`` (#1403), default 0.0.

    The value is the number of months of the first operating year in which the plant
    cannot export because its grid connection is not ready. It must be a finite number
    in ``[0, 12)``. A delay of a whole year or more is modelled as a longer construction
    window, so 12 or more is refused rather than silently capped.
    """
    project = raw.get("project")
    value = (
        project.get("first_year_grid_unavailable_months")
        if isinstance(project, dict)
        else None
    )
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            "project.first_year_grid_unavailable_months must be a number of months; "
            f"got {value!r}."
        )
    months = float(value)
    if not math.isfinite(months) or months < 0.0 or months >= 12.0:
        raise ValueError(
            "project.first_year_grid_unavailable_months must be in [0, 12); got "
            f"{value!r}. Model a delay of a whole year or more as additional "
            "Financing_Terms.construction_periods."
        )
    return months


@dataclass(frozen=True)
class OpexCurrencySplit:
    """A resolved ``opex.currency_split`` block (decimals throughout).

    Attributes:
        usd_share: Share of ``opex.usd_per_year`` that is USD-denominated (0-1).
        usd_escalation: Yearly escalation of the USD share, in USD.
        lkr_escalation: Yearly escalation of the LKR share, in LKR.
        usd_lkr_depreciation: Yearly LKR depreciation for the USD share's own FX path
            (given as a percent, or derived by relative PPP from the two escalation
            rates), or ``None`` to translate the USD share on the model FX curve.
        usd_fx_reference: The ``fx`` block the USD share's own path was authored
            against, or ``None``. Set by the evaluation gateway when an override (an FX
            stress or a Monte Carlo draw) changed ``fx``: when the model curve's shape
            changed, the engine translates the USD share on the stressed model curve
            in place of its own path, from the first operating year whose shape
            differs, carrying on from the own path's level there
            (:func:`with_usd_opex_fx_reference`). ``None`` for an authored scenario.
        usd_fx_drift_override: ``True`` when the override explicitly set an FX drift
            key (see :data:`FX_DRIFT_KEYS`), even to the authored value: the engine
            then translates the USD share on the model curve even when its shape is
            the authored one (from year 1), so any drift override is a stress (owner
            ruling, 2026-11-16). ``False`` for an authored scenario.
    """

    usd_share: float
    usd_escalation: float
    lkr_escalation: float
    usd_lkr_depreciation: float | None
    usd_fx_reference: Dict[str, Any] | None = None
    usd_fx_drift_override: bool = False


_OPEX_SPLIT_KEYS = frozenset(
    {
        "usd_share",
        "components",
        "usd_escalation_pct",
        "lkr_escalation_pct",
        "usd_lkr_depreciation_pct",
        "usd_fx_reference",
        "usd_fx_drift_override",
        "basis",
        "source",
        "note",
    }
)
_OPEX_COMPONENT_KEYS = frozenset(
    {
        "name",
        "usd_per_year",
        "usd_per_unit_year",
        "units",
        "unit",
        "usd_share",
        "source",
        "note",
    }
)


def _finite(value: Any, where: str) -> float:
    """Return ``value`` as a finite float, or raise naming ``where``.

    Only real numbers are accepted: a bool, or a string such as ``"0.5"`` (a quoted YAML
    value), is refused rather than coerced.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{where} must be a number; got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{where} must be finite; got {value!r}")
    return out


def _share(value: Any, where: str) -> float:
    """Return a 0-1 decimal share, or raise naming ``where``."""
    out = _finite(value, where)
    if not 0.0 <= out <= 1.0:
        raise ValueError(f"{where} must be a decimal share in [0, 1]; got {value!r}")
    return out


#: The steepest yearly fall any escalation may state, in percent.
_LOWEST_ESCALATION_PCT = -50.0  # arch01: the bound the currency-split rates already had


def _rate_pct(block: Mapping[str, Any], key: str, *, required: bool) -> float | None:
    """Return ``block[key]`` (a percent) as a decimal, or raise.

    These keys are PERCENT, always: ``2.5`` means 2.5%/yr and ``0.5`` means 0.5%/yr. The
    repository's older ``*_pct`` keys go through :func:`pct_to_decimal`, which reads a
    value at or below 1 as already decimal; a new key has no legacy values to protect, so
    it takes the unambiguous reading.
    """
    where = f"opex.currency_split.{key}"
    if block.get(key) is None:
        if required:
            raise ValueError(
                f"{where} is required when opex.currency_split is declared"
            )
        return None
    pct = _finite(block[key], where)
    if not _LOWEST_ESCALATION_PCT <= pct <= 100.0:
        raise ValueError(
            f"{where} must be a percent per year in [-50, 100]; got {pct!r}"
        )
    return pct / 100.0


RELATIVE_PPP = "relative_ppp"


def _usd_lkr_depreciation(
    split: Mapping[str, Any], usd_escalation: float, lkr_escalation: float
) -> float | None:
    """Return the USD share's own LKR depreciation rate (decimal), or ``None``.

    ``usd_lkr_depreciation_pct`` is either a percent per year (read by
    :func:`_rate_pct`) or the word ``relative_ppp``, which derives the rate from the
    block's own inflation inputs so the two cannot drift apart:
    ``(1 + lkr_escalation) / (1 + usd_escalation) - 1``. Under relative purchasing-power
    parity the LKR cost of the USD share then grows at LKR inflation, the same real
    path as the LKR share.
    """
    value = split.get("usd_lkr_depreciation_pct")
    if isinstance(value, str):
        if value != RELATIVE_PPP:
            raise ValueError(
                "opex.currency_split.usd_lkr_depreciation_pct must be a percent per "
                f"year or {RELATIVE_PPP!r}; got {value!r}"
            )
        derived = (1.0 + lkr_escalation) / (1.0 + usd_escalation) - 1.0
        if not -0.5 <= derived <= 1.0:
            raise ValueError(
                "opex.currency_split.usd_lkr_depreciation_pct: relative_ppp derives "
                f"{derived * 100.0:.4g}%/yr from the escalation inputs, outside the "
                "[-50, 100] percent-per-year bound every rate in the block must meet"
            )
        return derived
    return _rate_pct(split, "usd_lkr_depreciation_pct", required=False)


def _usd_share_from_components(components: Any) -> float:
    """Return the amount-weighted USD share of ``opex.currency_split.components``.

    Each component is ``{name, usd_per_year | usd_per_unit_year + units, usd_share}``.
    Only the SHARE leaves this function: the engine applies it to ``opex.usd_per_year``,
    so a shock to that total (a sensitivity or a Monte Carlo draw) scales every
    component pro rata. That the components add up to the committed total is a
    property of the committed scenario, checked by its tests, not a runtime gate.
    """
    if not isinstance(components, Seq) or isinstance(components, (str, bytes)):
        raise ValueError("opex.currency_split.components must be a list of mappings")
    if not components:
        raise ValueError("opex.currency_split.components must not be empty")
    total = 0.0
    usd = 0.0
    names: set[str] = set()
    for i, comp in enumerate(components):
        where = f"opex.currency_split.components[{i}]"
        if not isinstance(comp, Mapping):
            raise ValueError(f"{where} must be a mapping")
        unknown = sorted(set(comp) - _OPEX_COMPONENT_KEYS)
        if unknown:
            raise ValueError(f"{where} has unknown key(s) {unknown}")
        name = comp.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{where}.name must be a non-empty string")
        if name in names:
            raise ValueError(f"{where}.name {name!r} is duplicated")
        names.add(name)
        flat = comp.get("usd_per_year")
        rate = comp.get("usd_per_unit_year")
        units = comp.get("units")
        if (flat is None) == (rate is None and units is None):
            raise ValueError(
                f"{where} must declare either usd_per_year or "
                "usd_per_unit_year with units, not both and not neither"
            )
        if flat is not None:
            amount = _finite(flat, f"{where}.usd_per_year")
        else:
            if rate is None or units is None:
                raise ValueError(f"{where} needs both usd_per_unit_year and units")
            # Each factor is checked on its own: a negative rate times negative units
            # is a positive product that the amount check below would let through.
            per_unit = _finite(rate, f"{where}.usd_per_unit_year")
            count = _finite(units, f"{where}.units")
            for factor, label in ((per_unit, "usd_per_unit_year"), (count, "units")):
                if factor < 0.0:
                    raise ValueError(f"{where}.{label} must be >= 0; got {factor!r}")
            amount = per_unit * count
        if not math.isfinite(amount):
            raise ValueError(f"{where} derived amount must be finite")
        if amount < 0.0:
            raise ValueError(f"{where} amount must be >= 0; got {amount!r}")
        if comp.get("usd_share") is None:
            raise ValueError(f"{where}.usd_share is required")
        share = _share(comp["usd_share"], f"{where}.usd_share")
        total += amount
        usd += amount * share
        if not math.isfinite(total) or not math.isfinite(usd):
            raise ValueError("opex.currency_split.components rollup must be finite")
    if total <= 0.0:
        raise ValueError("opex.currency_split.components must sum to a positive amount")
    return usd / total


def opex_component_amounts_usd(raw: Mapping[str, Any]) -> Dict[str, float]:
    """Return each ``opex.currency_split.components`` amount in USD per year, by name.

    For reports and for the committed-scenario tests that check the components add up
    to ``opex.usd_per_year``. Empty when the scenario declares no components.
    """
    opex = raw.get("opex")
    split = opex.get("currency_split") if isinstance(opex, Mapping) else None
    comps = split.get("components") if isinstance(split, Mapping) else None
    if comps is None:
        return {}
    _usd_share_from_components(comps)  # validates
    out: Dict[str, float] = {}
    for comp in comps:
        if comp.get("usd_per_year") is not None:
            out[comp["name"]] = float(comp["usd_per_year"])
        else:
            out[comp["name"]] = float(comp["usd_per_unit_year"]) * float(comp["units"])
    return out


def _resolve_opex_currency_split(raw: Mapping[str, Any]) -> OpexCurrencySplit | None:
    """Resolve the optional ``opex.currency_split`` block (location-agnostic).

    Absent (or null) returns ``None``: every opex dollar stays on the single-currency
    path, byte-identical to before the block existed. Present, it must declare the USD
    share either directly (``usd_share``) or as amount-weighted ``components``, and
    both escalation rates. ``opex.escalation_pct``, when also present, must equal
    ``lkr_escalation_pct``: single-rate screening tools read it as the project's opex
    rate, and two different numbers for one input are a drift the engine refuses.

    Raises:
        ValueError: On any malformed, out-of-range or ambiguous input.
    """
    opex = raw.get("opex")
    if not isinstance(opex, Mapping):
        return None
    split = opex.get("currency_split")
    if split is None:
        return None
    if not isinstance(split, Mapping):
        raise ValueError("opex.currency_split must be a mapping")
    unknown = sorted(set(split) - _OPEX_SPLIT_KEYS)
    if unknown:
        raise ValueError(f"opex.currency_split has unknown key(s) {unknown}")
    has_share = split.get("usd_share") is not None
    has_components = split.get("components") is not None
    if has_share == has_components:
        raise ValueError(
            "opex.currency_split must declare exactly one of usd_share or components"
        )
    usd_share = (
        _share(split["usd_share"], "opex.currency_split.usd_share")
        if has_share
        else _usd_share_from_components(split["components"])
    )
    usd_escalation = _rate_pct(split, "usd_escalation_pct", required=True) or 0.0
    lkr_escalation = _rate_pct(split, "lkr_escalation_pct", required=True) or 0.0
    depreciation = _usd_lkr_depreciation(split, usd_escalation, lkr_escalation)

    # Every spelling the single-rate reader in _build_cashflow_params accepts, read
    # under that reader's own convention (pct_to_decimal), so the two cannot disagree
    # unseen.
    legacy, _ = _stated_number(dict(raw), *OPEX_ESCALATION_PATHS)
    if legacy is not None:
        legacy_dec = _opex_escalation(dict(raw))
        if not math.isclose(legacy_dec, lkr_escalation, rel_tol=0.0, abs_tol=1e-12):
            raise ValueError(
                "the single-rate opex escalation (opex.escalation_pct or an alias) and "
                "opex.currency_split.lkr_escalation_pct disagree "
                f"({legacy!r} vs {split['lkr_escalation_pct']!r}; the single-rate key "
                "reads a value <= 1 as a decimal, the split key always as percent). With "
                "a currency split the engine escalates the LKR share at "
                "lkr_escalation_pct; keep the single-rate key equal to it or remove it."
            )
    return OpexCurrencySplit(
        usd_share=usd_share,
        usd_escalation=usd_escalation,
        lkr_escalation=lkr_escalation,
        usd_lkr_depreciation=depreciation,
        usd_fx_reference=_usd_fx_reference(split, depreciation),
        usd_fx_drift_override=_usd_fx_drift_override(split),
    )


USD_FX_REFERENCE = "usd_fx_reference"
USD_FX_DRIFT_OVERRIDE = "usd_fx_drift_override"

#: Keys of the ``fx`` block that set the model curve's drift. An override that names
#: any of them, even with the authored value, is an FX drift stress.
FX_DRIFT_KEYS = frozenset(
    {"annual_depr", "annual_depr_pct", "depr_pct", "curve", "curve_lkr_per_usd"}
)


def _fx_drift_keys_read(fx: Mapping[str, Any]) -> frozenset[str] | None:
    """Return the drift key(s) the FX curve resolver reads from this ``fx`` block.

    Mirrors ``finance.cashflow_v14_fx._fx_curve``: a non-empty explicit curve list wins
    (``curve`` before ``curve_lkr_per_usd``); otherwise ``annual_depr`` when present,
    even 0.0; otherwise ``annual_depr_pct``, then ``depr_pct``, the first that is
    truthy (when neither is, both read as 0). ``None`` when the block has neither a
    curve list nor a parametric start, which the resolver itself refuses.
    """
    curve_key = "curve" if fx.get("curve") else "curve_lkr_per_usd"
    curve = fx.get(curve_key)
    if isinstance(curve, (list, tuple)) and len(curve) > 0:
        return frozenset({curve_key})
    if not any(
        fx.get(k) is not None
        for k in ("start_lkr_per_usd", "start", "base", "base_rate")
    ):
        return None
    if fx.get("annual_depr") is not None:
        return frozenset({"annual_depr"})
    if fx.get("annual_depr_pct"):
        return frozenset({"annual_depr_pct"})
    if fx.get("depr_pct"):
        return frozenset({"depr_pct"})
    return frozenset({"annual_depr_pct", "depr_pct"})


def _refuse_shadowed_drift_override(
    named: frozenset[str], merged_fx: Mapping[str, Any]
) -> None:
    """Refuse an override of a drift key that the merged ``fx`` block shadows.

    Such an override would not move the model curve, yet as a drift override it
    would put the USD share on that curve: a 3%/yr stress written as
    ``fx.annual_depr_pct`` beside an authored ``fx.annual_depr: 0.0`` would run the
    share at 0%/yr. It is refused, naming the key the curve does read.
    """
    read = _fx_drift_keys_read(merged_fx)
    if read is None:
        return
    shadowed = sorted(named - read)
    if shadowed:
        raise ValueError(
            "FX drift override names "
            + ", ".join(f"fx.{k}" for k in shadowed)
            + ", which the FX curve does not read in this scenario: "
            + " / ".join(f"fx.{k}" for k in sorted(read))
            + " takes precedence, so the stress would not move the curve. Override "
            "the key the curve reads instead (#1578 L-12)."
        )


def _usd_fx_drift_override(split: Mapping[str, Any]) -> bool:
    """Return ``opex.currency_split.usd_fx_drift_override`` validated as a bool.

    The flag has a meaning only beside a reference, which the gateway sets with it.
    """
    flag = split.get(USD_FX_DRIFT_OVERRIDE)
    if flag is None:
        return False
    where = f"opex.currency_split.{USD_FX_DRIFT_OVERRIDE}"
    if not isinstance(flag, bool):
        raise ValueError(f"{where} must be true or false; got {flag!r}")
    if flag and split.get(USD_FX_REFERENCE) is None:
        raise ValueError(
            f"{where} applies only beside {USD_FX_REFERENCE}, which the override "
            "gateway sets with it"
        )
    return flag


def _usd_fx_reference(
    split: Mapping[str, Any], depreciation: float | None
) -> Dict[str, Any] | None:
    """Return a validated copy of ``opex.currency_split.usd_fx_reference``, or ``None``.

    The reference is the ``fx`` block the USD share's own path was authored against.
    It has a meaning only beside that path, and it needs a financial-close spot to
    anchor its curve, so either gap is refused.
    """
    ref = split.get(USD_FX_REFERENCE)
    if ref is None:
        return None
    where = f"opex.currency_split.{USD_FX_REFERENCE}"
    if not isinstance(ref, Mapping):
        raise ValueError(f"{where} must be an fx mapping; got {ref!r}")
    if depreciation is None:
        raise ValueError(
            f"{where} applies only when the USD share has its own FX path "
            "(usd_lkr_depreciation_pct); without one the USD share already follows "
            "the model FX curve"
        )
    out = copy.deepcopy(dict(ref))
    if _financial_close_spot({"fx": out}) is None:
        raise ValueError(
            f"{where} needs a scalar financial-close spot (start_lkr_per_usd) to anchor "
            "the reference curve"
        )
    return out


def refuse_authored_usd_fx_reference(cfg: Mapping[str, Any], where: str) -> None:
    """Refuse a scenario that authors the gateway-only currency-split keys (#1578 N-4).

    ``opex.currency_split.usd_fx_reference`` and ``usd_fx_drift_override`` are set by
    :func:`with_usd_opex_fx_reference` when an override moves ``fx``. Written by hand in
    a scenario, a reference would shift that scenario's base case against a curve
    nobody stressed. The scenario loader and the web API's inline configs refuse them.

    Args:
        cfg: Authored scenario configuration (before any override gateway runs).
        where: The scenario's path or ``<inline>``, for the error message.

    Raises:
        ValueError: Either key is present.
    """
    opex = cfg.get("opex")
    split = opex.get("currency_split") if isinstance(opex, Mapping) else None
    if not isinstance(split, Mapping):
        return
    authored = [
        f"opex.currency_split.{key}"
        for key in (USD_FX_REFERENCE, USD_FX_DRIFT_OVERRIDE)
        if split.get(key) is not None
    ]
    if authored:
        raise ValueError(
            f"{where}: {', '.join(authored)} is set by the override gateways when an "
            "override moves fx, and cannot be authored in a scenario. To stress the "
            "USD opex share's FX path, override fx (for example fx.annual_depr) instead."
        )


def _names_of_one_setting() -> list[tuple[tuple[str, ...], ...]]:
    """The accepted names of each setting; the engine reads the first one that is stated."""
    from finance.debt_v14 import debt_term_names
    from finance.setting_names import EQUITY_AMOUNT_NAMES, SIDE_NAMES
    from finance.wacc_v14 import wacc_term_names

    tariff = (
        *TARIFF_LKR_PER_KWH_PATHS,
        *TARIFF_USD_PER_MWH_PATHS,
        *TARIFF_USD_PER_KWH_PATHS,
    )
    plant = (
        CAPEX_TOTAL_PATHS,
        CAPACITY_FACTOR_PATHS,
        CAPACITY_MW_PATHS,
        OPEX_USD_PER_YEAR_PATHS,
        tariff,
        FX_START_PATHS,
        DEGRADATION_PATHS,
        GRID_LOSS_PATHS,
        CURTAILMENT_PATHS,
        GRID_OUTAGE_PATHS,
        OPEX_ESCALATION_PATHS,
        SUCCESS_FEE_PATHS,
        ENV_SURCHARGE_PATHS,
        SOCIAL_LEVY_PATHS,
        RISK_HAIRCUT_PATHS,
    )
    return [
        *(as_path_tuples(paths) for paths in (*plant, FX_CURVE_PATHS, FX_DRIFT_PATHS)),
        *debt_term_names(),
        *wacc_term_names(),
        *EQUITY_AMOUNT_NAMES,
        *SIDE_NAMES,
    ]


def refuse_any_setting_written_twice(config: Dict[str, Any]) -> None:
    """Refuse a scenario that states two values for one setting, whichever part reads it.

    The Monte Carlo runs this before it samples, so a drawn setting that the scenario also
    states under another name is refused there and not at the first trial.

    Raises:
        OneSettingWrittenTwiceError: The message names both places.
    """
    from finance.cashflow_v14_utils import resolve_first
    from finance.setting_names import refuse_settings_written_twice
    from finance.wacc_v14 import refuse_repeated_wacc_inputs

    wacc_block = lookup_case_insensitive(config, "wacc")
    if wacc_block is not None:
        refuse_repeated_wacc_inputs(wacc_block)
    refuse_settings_written_twice(config)
    for paths in _names_of_one_setting():
        resolve_first(config, *paths)


def _with_value(config: Dict[str, Any], path: tuple[str, ...], value: Any) -> Any:
    """A copy of ``config`` with ``value`` at an existing ``path``; ``None`` removes it."""
    key = key_case_insensitive(config, path[0])
    copied = dict(config)
    if len(path) > 1:
        copied[key] = _with_value(config[key], path[1:], value)
    elif value is None:
        del copied[key]
    else:
        copied[key] = value
    return copied


def with_overridden_names_replaced(
    merged: Dict[str, Any], overrides: Mapping[str, Any]
) -> Dict[str, Any]:
    """Let an override that names a setting differently replace the scenario's own figure.

    ``finance.capex_usd`` over a scenario that states ``capex.usd_total`` worked, because
    the engine reads the first name first. Both would now stand in the merged scenario and
    be refused as one setting written twice (#3061), so the scenario's is replaced here. An
    override under a name that the engine reads *after* the scenario's never took effect;
    it stays in place and is refused.

    The total cost, the capacity factor, the loan rates and the WACC rates go under the
    name the scenario uses, because other readers and checks look for them there.
    """
    capex, capacity_factor = map(
        as_path_tuples, (CAPEX_TOTAL_PATHS, CAPACITY_FACTOR_PATHS)
    )

    def stated(config: Mapping[str, Any], path: tuple[str, ...]) -> Any:
        value = get_nested(config, path, None)
        return None if isinstance(value, Mapping) else value

    for paths in _names_of_one_setting():
        named = [path for path in paths if stated(overrides, path) is not None]
        if not named:
            continue
        others = [
            path
            for path in paths[paths.index(named[0]) + 1 :]
            if path not in named and stated(merged, path) is not None
        ]
        if not others:
            continue
        rate = "rates" in named[0] or named[0][0] == "wacc"
        if (rate or paths in (capex, capacity_factor)) and len(named) == 1:
            value = stated(overrides, named[0])
            number = as_float(value, key=".".join(named[0]))
            assert number is not None
            if paths == capacity_factor:
                value = _pct_to_decimal(number)
            elif rate:
                in_percent = [
                    path[-1].endswith("_pct") for path in (named[0], others[0])
                ]
                if in_percent == [True, False]:
                    value = number / 100.0
            merged = _with_value(merged, others[0], value)
            others = [named[0], *others[1:]]
        for path in others:
            merged = _with_value(merged, path, None)
    return merged


def with_usd_opex_fx_reference(
    base: Mapping[str, Any],
    merged: Dict[str, Any],
    overrides: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Pin the base ``fx`` block beside a USD opex path when overrides touched ``fx``.

    A scenario whose USD opex share has its own FX path
    (``opex.currency_split.usd_lkr_depreciation_pct``) does not read the model FX curve,
    so an override of ``fx`` (an FX stress, or a Monte Carlo drift draw) would not reach
    that share. The Python override gateways (``evaluate_with_overrides``,
    ``evaluate_scenario_from_dict`` and ``analytics.evaluate_scenario``) call this after
    merging, passing the expanded (nested) overrides, and so does the web API's
    ``POST /run-pipeline`` route (``api.pipeline_api.run_pipeline``).

    When ``overrides`` names an FX drift key (:data:`FX_DRIFT_KEYS`) under ``fx``, the
    override is a drift stress whatever its value, even the authored one (owner ruling,
    2026-11-16: any override is a stress). The base ``fx`` block is recorded as
    ``opex.currency_split.usd_fx_reference`` and ``usd_fx_drift_override`` is set, and
    the engine translates the USD share on the model curve in place of its own path, so
    a drift of x runs the share at x, not at x on top of the authored rate (owner ruling,
    2026-11-15), and an override at the model curve's own drift does not jump back to
    the own path. A drift that departs from the authored curve only in a later year
    replaces the own path from that first drifted year onward, and the years before it
    keep the own path (owner ruling, 2026-11-16 14:28Z). From that year the stressed
    curve's year-on-year moves carry on from the level the own path had reached, so the
    path does not step onto the model curve (owner ruling, 2026-11-16 14:47Z). A drift
    from year 1 starts at the financial-close spot, where both paths begin, so it runs
    on the model curve itself. When ``fx`` changed without a
    drift key (a spot or curve-neutral override), only the reference is recorded: the
    engine compares the two curves' shapes, each relative to its own spot, and keeps the
    own path while they match.

    An override of a drift key that the merged ``fx`` block shadows (a percent form
    beside ``annual_depr``, or a parametric key beside an explicit curve) is refused
    for every scenario, with or without a USD path, because it would move neither the
    model curve nor the USD share: the stress would run as the unstressed case. The
    merged config is otherwise returned unchanged (the same object) when there is no
    USD path, when a reference is already set, or when the overrides name no drift key
    and ``fx`` did not change. Otherwise a copy is returned with fresh ``opex`` and
    ``currency_split`` mappings, so no input is mutated.
    """
    fx_overrides = (overrides or {}).get("fx")
    named = (
        frozenset(k for k in fx_overrides if k in FX_DRIFT_KEYS)
        if isinstance(fx_overrides, Mapping)
        else frozenset()
    )
    drift_override = bool(named)
    merged_fx = merged.get("fx")
    # Checked for every scenario, with or without a USD path: a stress on a key the
    # curve does not read would otherwise run as the unstressed case (#1578).
    if drift_override and isinstance(merged_fx, Mapping):
        _refuse_shadowed_drift_override(named, merged_fx)
    opex = merged.get("opex")
    if not isinstance(opex, Mapping):
        return merged
    split = opex.get("currency_split")
    if not isinstance(split, Mapping):
        return merged
    if split.get("usd_lkr_depreciation_pct") is None:
        return merged
    if split.get(USD_FX_REFERENCE) is not None:
        return merged
    base_fx = base.get("fx")
    if not isinstance(base_fx, Mapping):
        return merged
    if not drift_override and merged_fx == base_fx:
        return merged
    new_split: Dict[str, Any] = {
        **dict(split),
        USD_FX_REFERENCE: copy.deepcopy(dict(base_fx)),
    }
    if drift_override:
        new_split[USD_FX_DRIFT_OVERRIDE] = True
    out = dict(merged)
    out["opex"] = dict(opex)
    out["opex"]["currency_split"] = new_split
    return out


def _whole_year(value: Any, where: str) -> int:
    """Return ``value`` as a calendar year, refusing anything that is not a whole number."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where} must be a whole calendar year, got {value!r}")
    return int(value)


def _resolve_opex_pre_cod_years(raw: Mapping[str, Any]) -> int:
    """Return the opex escalation steps between its price date and COD (#1569).

    ``opex.price_year`` states the year the opex amounts are priced in. Opex then
    escalates from that year, so operating year 1 (``project.cod_year``) carries
    ``cod_year - price_year`` years of escalation before its own. Absent -> 0, the
    convention before #1569 (opex stated at COD), so undeclared scenarios do not move.

    Raises:
        ValueError: If the price year is declared without ``project.cod_year``, is not a
            whole year, or falls after COD.
    """
    opex = raw.get("opex")
    price_raw = opex.get("price_year") if isinstance(opex, Mapping) else None
    if price_raw is None:
        return 0
    price_year = _whole_year(price_raw, "opex.price_year")
    project = raw.get("project")
    cod_raw = project.get("cod_year") if isinstance(project, Mapping) else None
    if cod_raw is None:
        raise ValueError(
            "opex.price_year needs project.cod_year: opex escalates from its price year "
            "to operating year 1, so the engine must know when operation starts"
        )
    cod_year = _whole_year(cod_raw, "project.cod_year")
    if price_year > cod_year:
        raise ValueError(
            f"opex.price_year={price_year} is after project.cod_year={cod_year}; "
            "a price date after COD would de-escalate the first operating years"
        )
    return cod_year - price_year


def _build_cashflow_params(raw: Dict[str, Any]) -> CashflowParams:
    """Extract and normalize parameters required for v14 CFADS calculation."""
    from finance.setting_names import refuse_settings_written_twice

    refuse_settings_written_twice(raw)
    validate_cost_input_currencies(raw)
    project_life_years = _extract_project_life_years(raw, log=True)

    # Path lists centralised in cashflow_v14_utils so the AEP reconciliation guard
    # reconciles EXACTLY the capacity / capacity_factor this engine bills off.
    capacity_mw, _ = _stated_number(raw, *CAPACITY_MW_PATHS)

    capacity_factor_raw, _ = _stated_number(raw, *CAPACITY_FACTOR_PATHS)
    capacity_factor = _pct_to_decimal(capacity_factor_raw)

    degradation_pct_raw, _ = _stated_number(raw, *DEGRADATION_PATHS)
    if degradation_pct_raw is None:
        # A1/#92/#109: a missing degradation input means NO turbine aging — the most
        # optimistic possible assumption. Keep the 0.0 default (byte-identical; every banked
        # scenario sets degradation explicitly) but WARN so an omission cannot silently
        # flatter output. The documented house default is 0.6/yr
        # (config/defaults.yaml degradation.annual_rate_pct).
        degradation = 0.0
        logger.warning(
            "degradation input missing — assuming 0.0/yr (no aging), the most optimistic "
            "case. Set project.degradation_pct explicitly; the documented house default is "
            "0.6/yr (config/defaults.yaml degradation.annual_rate_pct)."
        )
    else:
        if degradation_pct_raw < 0:
            raise ValueError(
                f"degradation_pct: {degradation_pct_raw} invalid (must be >= 0, percent)"
            )
        degradation = degradation_pct_raw / 100.0
        if degradation > 0.05:
            logger.warning(
                "Unusually high degradation_pct=%.3f%% (%.4f per year). Check units.",
                degradation_pct_raw,
                degradation,
            )

    grid_loss_pct = _stated_rate(raw, *GRID_LOSS_PATHS)

    # Incremental financed grid-curtailment haircut (default 0.0 → byte-identical; the
    # physical/embedded curtailment is already in the bankable net AEP / capacity_factor).
    # First-class risk lever: stressed by the tornado + Monte-Carlo (see sensitivity_runner).
    curtailment_pct = _stated_rate(raw, *CURTAILMENT_PATHS)

    # D6b (#885) — the SOLE KPI-mover of grid-epic #870, DEFAULT-OFF. ONLY when the explicit
    # finance-wiring opt-in (grid.qsts.finance_wiring.enabled: true) is set AND a real QSTS
    # study ran do we compose the plant's OWN self-curtailment fraction into curtailment_pct.
    # The deemed-paid / grid-instructed fraction is NEVER read (CEB SPPA: paid as deemed
    # energy → KPI-neutral). Absent the opt-in, resolve_self_curtailment_decimal short-
    # circuits to 0.0 BEFORE any QSTS is consulted, so no [grid] dep is touched and the
    # committed curtailment_pct (hence the whole cashflow) is byte-identical.
    curtailment_pct = _resolve_self_curtailment_composed(raw, curtailment_pct)

    # Incremental grid-UNAVAILABILITY / outage haircut (default 0.0 → byte-identical; the
    # embedded availability is already in the bankable net AEP / capacity_factor). The
    # config-first grid-outage assumptions input (#744): documented ADDITIONAL grid
    # downtime, applied after curtailment. Distinct from curtailment_pct (economic dispatch
    # curtailment). Do not also declare resource.losses.grid_availability_pct for the same
    # downtime (that reduces the AEP summary) or the haircut double-counts.
    grid_outage_pct = _stated_rate(raw, *GRID_OUTAGE_PATHS)

    # #1403: months of operating year 1 with no grid export (a sub-year grid-connection
    # delay). Absent -> 0.0, and production skips the scaling at 0.0 (byte-identical).
    # Refused outside [0, 12): a whole year or more is a longer construction window.
    first_year_grid_unavailable_months = _resolve_first_year_grid_unavailable_months(
        raw
    )

    tariff_lkr_per_kwh = _resolve_tariff_lkr_per_kwh(raw)

    opex_usd_per_year, _ = _stated_number(raw, *OPEX_USD_PER_YEAR_PATHS)

    # Annual O&M escalation (USD-real inflation), e.g. opex.escalation_pct: 2.5 -> 0.025.
    # Optional; defaults to 0.0 (flat USD) so existing scenarios are unchanged. The LKR
    # opex then escalates further via the per-year FX curve (inflation AND FX effects).
    opex_escalation_pct = _opex_escalation(raw)

    success_fee_pct = _stated_rate(raw, *SUCCESS_FEE_PATHS)

    env_surcharge_pct = _stated_rate(raw, *ENV_SURCHARGE_PATHS)

    social_levy_pct = _stated_rate(raw, *SOCIAL_LEVY_PATHS)

    # NOTE: the corporate tax RATE and the tax-detail inputs (enhanced_capital_allowance_multiple,
    # depreciation_years, tax_holiday_years, tax_holiday_start_year) are resolved + validated
    # by finance.cashflow_v14_tax.TaxConfig — the LIVE tax/depreciation/holiday path reads them
    # off that object (tax_config.tax_rate, .depreciation_years, .tax_holiday_years, .holiday
    # window). The parallel resolution that once lived here fed CashflowParams fields that NO
    # computation ever read — dead second sources of truth that could silently drift from the
    # live TaxConfig — so they were removed (CCCDIR). The config KEY is still required + range-
    # validated for the whole config in validate_parameters() below.

    risk_haircut_pct = _stated_rate(raw, *RISK_HAIRCUT_PATHS)

    # #738: unrecoverable input VAT on O&M — resolved via the single indirect-tax
    # authority (finance.import_levies; strict decimals, fail-loud). The effective
    # rate is 0.0 when the taxes_indirect block is absent or
    # relief.vat_opex_relieved is true -> byte-identical opex line.
    indirect_taxes = resolve_indirect_taxes(raw)
    opex_vat_pct = indirect_taxes.opex_vat_rate if indirect_taxes is not None else 0.0

    # Optional opex currency split (owner rule, 2026-11-02: part of opex is USD, the rest
    # LKR). None -> the single-currency path, byte-identical.
    opex_split = _resolve_opex_currency_split(raw)

    params = CashflowParams(
        project_life_years=project_life_years,
        capacity_mw=float(capacity_mw) if capacity_mw is not None else 0.0,
        capacity_factor=float(capacity_factor) if capacity_factor is not None else 0.0,
        degradation=float(degradation),
        grid_loss_pct=float(grid_loss_pct),
        curtailment_pct=float(curtailment_pct),
        grid_outage_pct=float(grid_outage_pct),
        tariff_lkr_per_kwh=(
            float(tariff_lkr_per_kwh) if tariff_lkr_per_kwh is not None else 0.0
        ),
        opex_usd_per_year=(
            float(opex_usd_per_year) if opex_usd_per_year is not None else 0.0
        ),
        opex_escalation_pct=float(opex_escalation_pct),
        success_fee_pct=float(success_fee_pct),
        env_surcharge_pct=float(env_surcharge_pct),
        social_levy_pct=float(social_levy_pct),
        risk_haircut_pct=float(risk_haircut_pct),
        opex_vat_pct=float(opex_vat_pct),
        first_year_grid_unavailable_months=first_year_grid_unavailable_months,
        opex_usd_share=opex_split.usd_share if opex_split is not None else None,
        opex_usd_escalation_pct=(
            opex_split.usd_escalation if opex_split is not None else 0.0
        ),
        opex_lkr_escalation_pct=(
            opex_split.lkr_escalation if opex_split is not None else 0.0
        ),
        opex_usd_lkr_depreciation_pct=(
            opex_split.usd_lkr_depreciation if opex_split is not None else None
        ),
        opex_usd_fx_reference=(
            opex_split.usd_fx_reference if opex_split is not None else None
        ),
        opex_usd_fx_drift_override=(
            opex_split.usd_fx_drift_override if opex_split is not None else False
        ),
        opex_pre_cod_years=_resolve_opex_pre_cod_years(raw),
    )

    from analytics.core.strict_validation import is_finite_real, is_strict_int

    missing_or_invalid: List[str] = []

    def _check_required(name: str, predicate: Any, *, present: bool = True) -> None:
        value = getattr(params, name)
        if not present or not predicate(value):
            missing_or_invalid.append(name)

    _check_required(
        "project_life_years",
        lambda v: is_strict_int(v) and v > 0,
    )
    _check_required(
        "capacity_mw",
        lambda v: is_finite_real(v) and v > 0,
        present=capacity_mw is not None,
    )
    # BESS-5 (#486): 0.0 is valid for a storage-only scenario (no generation CF; revenue
    # is the BESS capacity charge). Negatives and >1 remain invalid, and missing/invalid
    # raw capacity_factor values (e.g. bool or NaN) fail closed rather than defaulting to 0.0.
    _check_required(
        "capacity_factor",
        lambda v: is_finite_real(v) and 0.0 <= float(v) <= 1.0,
        present=capacity_factor is not None,
    )
    _check_required(
        "tariff_lkr_per_kwh",
        lambda v: is_finite_real(v) and v >= 0,
        present=tariff_lkr_per_kwh is not None,
    )
    _check_required(
        "opex_usd_per_year",
        lambda v: is_finite_real(v) and v >= 0,
        present=opex_usd_per_year is not None,
    )
    if missing_or_invalid:
        raise ValueError(
            "Missing or invalid required fields for v14 cashflow: "
            + ", ".join(sorted(missing_or_invalid))
        )

    return params


def _extract_parameters(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Return normalized cashflow parameters as a plain dict."""
    params = _build_cashflow_params(raw)
    return asdict(params)


def validate_parameters(config: Dict[str, Any]) -> List[str]:
    """Validate cashflow parameters from configuration."""
    errors: List[str] = []

    def _number(name: str, *paths: tuple[str, ...] | str) -> float | None:
        """Read a number, turning an unreadable one into an error that names its key."""
        try:
            return _stated_number(config, *paths)[0]
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
            return None

    def _pct_or_raw(raw: float | None) -> float | None:
        """Normalize a rate for validation, degrading to the raw value on failure.

        ``pct_to_decimal`` now fails loud on an impossible (>100) rate (audit D7,
        #573). In *validation* we want the field-named "out of range" error rather
        than a bare ``ValueError``, so an out-of-range value falls back to the raw
        (which is >100, hence outside every valid band) and trips the caller's own
        range check with the offending field named.
        """
        try:
            return _pct_to_decimal(raw)
        except ValueError:
            return raw

    tax_rate_raw = _number(
        "corporate_tax_rate",
        ("tax", "corporate_tax_rate_pct"),
        ("tax", "corporate_tax_rate"),
        ("tax", "corporate_rate"),
        ("project", "corporate_tax_rate_pct"),
        "corporate_tax_rate_pct",
        "corporate_tax_rate",
    )
    if tax_rate_raw is None:
        from finance.cashflow_v14_tax import (
            _refuse_explicit_null_tax_fields,
            declared_project_jurisdiction,
            resolve_direct_tax_from_pack,
        )

        tax_section = config.get("tax") or config.get("Tax")
        if (
            isinstance(tax_section, Mapping)
            and declared_project_jurisdiction(config) is not None
        ):
            try:
                _refuse_explicit_null_tax_fields(tax_section)
                tax_rate_raw = resolve_direct_tax_from_pack(config).corporate_tax_rate
            except (ValueError, TypeError, KeyError):
                tax_rate_raw = None

    if tax_rate_raw is None:
        errors.append("corporate_tax_rate: missing (required field)")
    else:
        tax_rate = _pct_or_raw(tax_rate_raw)
        if tax_rate is None or not (0.0 <= tax_rate <= 1.0):
            errors.append(
                "corporate_tax_rate: "
                f"{tax_rate} out of range (must be 0.0-1.0 or 0-100%)"
            )

    try:
        project_life = _extract_project_life_years(config, log=False)
        if project_life < 1:
            errors.append(f"project_life_years: {project_life} invalid (must be >= 1)")
    except ValueError as e:
        errors.append(f"project_life_years: {e}")

    capacity_mw = _number("capacity_mw", *CAPACITY_MW_PATHS)
    if capacity_mw is None or capacity_mw <= 0:
        errors.append(f"capacity_mw: {capacity_mw} invalid (must be > 0)")

    cf_raw = _number("capacity_factor", *CAPACITY_FACTOR_PATHS)
    if cf_raw is None:
        errors.append("capacity_factor: missing (required field)")
    else:
        cf = _pct_or_raw(cf_raw)
        # BESS-5 (#486): admit 0.0 — a storage-only scenario has no generation capacity
        # factor (its revenue is the BESS capacity charge), so a literal 0 is valid rather
        # than the former 0.0001 placeholder. Negatives and >1 remain config errors.
        if cf is None or not (0.0 <= cf <= 1.0):
            errors.append(
                f"capacity_factor: {cf} out of range (must be 0.0-1.0 or 0-100%)"
            )

    tariff = _resolve_tariff_lkr_per_kwh(config)
    if tariff is None or tariff < 0:
        errors.append(f"tariff_lkr_per_kwh: {tariff} invalid (must be >= 0)")

    opex = _number("opex_usd_per_year", *OPEX_USD_PER_YEAR_PATHS)
    if opex is None or opex < 0:
        errors.append(f"opex_usd_per_year: {opex} invalid (must be >= 0)")

    degradation_raw = _number("degradation_pct", *DEGRADATION_PATHS)
    if degradation_raw is not None:
        if degradation_raw < 0:
            errors.append(
                f"degradation_pct: {degradation_raw} invalid (must be >= 0, percent)"
            )
        elif degradation_raw > 30:
            errors.append(
                f"degradation_pct: {degradation_raw}% implausibly high (>30%/year). Check units."
            )

    grid_loss_raw = _number("grid_loss_pct", *GRID_LOSS_PATHS)
    if grid_loss_raw is not None:
        loss = _pct_or_raw(grid_loss_raw)
        if loss and not (0.0 <= loss < 1.0):
            errors.append(f"grid_loss_pct: {loss} out of range (must be 0.0-1.0)")

    risk_haircut_raw = _number("risk_haircut_pct", *RISK_HAIRCUT_PATHS)
    if risk_haircut_raw is not None:
        risk = _pct_or_raw(risk_haircut_raw)
        if risk and not (0.0 <= risk < 1.0):
            errors.append(f"risk_haircut_pct: {risk} out of range (must be 0.0-1.0)")

    # as_int fails loud on a present-but-malformed value (#585); convert that into a
    # field-named validation error so this collector keeps its report-all contract
    # (mirrors the project_life_years try/except above). Previously a malformed
    # depreciation_years silently coerced to None and PASSED validation.
    try:
        depreciation_years = as_int(
            _resolve_first(config, ("tax", "depreciation_years"), "depreciation_years")
        )
    except ValueError as e:
        errors.append(f"depreciation_years: {e}")
        depreciation_years = None
    if depreciation_years is not None and depreciation_years < 1:
        errors.append(
            f"depreciation_years: {depreciation_years} invalid (must be >= 1)"
        )

    fx_cfg = config.get("fx") or config.get("FX")
    if isinstance(fx_cfg, dict):
        start = fx_cfg.get("start_lkr_per_usd")
        curve = fx_cfg.get("curve") or fx_cfg.get("curve_lkr_per_usd")
        if start is None and not isinstance(curve, (list, tuple)):
            errors.append(
                "fx: invalid configuration; expected 'start_lkr_per_usd' or an explicit 'curve' list"
            )

        # FX-forward hedge levers (both optional; default 0.0 -> pure-spot, byte-identical).
        # fx.hedge_ratio: fraction 0.0-1.0 of CFADS converted at the CIP forward; fail-loud
        # rather than silently clamp an out-of-band ratio (CESSPIT / FIN-2 unit naming).
        # Bools are rejected (a YAML `hedge_ratio: true` would float() to a silent FULL
        # hedge) and non-finite values are rejected (`.nan` would otherwise pass a bare
        # `< 0.0` check and propagate NaN into the load-bearing cfads_usd stream) —
        # mirroring analytics.schema_guard._is_finite_number (Fable review of cfb3908).
        hedge_ratio_raw = fx_cfg.get("hedge_ratio")
        if hedge_ratio_raw is not None:
            hedge_ratio = (
                None
                if isinstance(hedge_ratio_raw, bool)
                else _as_float_or_none(hedge_ratio_raw)
            )
            if (
                hedge_ratio is None
                or not math.isfinite(hedge_ratio)
                or not (0.0 <= hedge_ratio <= 1.0)
            ):
                errors.append(
                    f"fx.hedge_ratio: {hedge_ratio_raw!r} out of range "
                    "(must be a finite decimal 0.0-1.0)"
                )
        # fx.spread_bps: hedging cost in basis points, finite and >= 0.
        spread_bps_raw = fx_cfg.get("spread_bps")
        if spread_bps_raw is not None:
            spread_bps = (
                None
                if isinstance(spread_bps_raw, bool)
                else _as_float_or_none(spread_bps_raw)
            )
            if spread_bps is None or not math.isfinite(spread_bps) or spread_bps < 0.0:
                errors.append(
                    f"fx.spread_bps: {spread_bps_raw!r} invalid "
                    "(must be finite and >= 0 basis points)"
                )

    for paths, lowest in (
        (CURTAILMENT_PATHS, 0.0),
        (GRID_OUTAGE_PATHS, 0.0),
        (SUCCESS_FEE_PATHS, 0.0),
        (ENV_SURCHARGE_PATHS, 0.0),
        (SOCIAL_LEVY_PATHS, 0.0),
        (OPEX_ESCALATION_PATHS, _LOWEST_ESCALATION_PCT / 100.0),
    ):
        try:
            _stated_rate(config, *paths, lowest=lowest)
        except ValueError as exc:
            errors.append(str(exc))

    if errors:
        error_msg = "Configuration validation failed:\n" + "\n".join(
            f"  • {err}" for err in errors
        )
        raise ValueError(error_msg)

    return []


__all__ = [
    "PROJECT_LIFE_FIELDS",
    "_extract_project_life_years",
    "with_project_life",
    "_build_cashflow_params",
    "_extract_parameters",
    "validate_parameters",
    "refuse_authored_usd_fx_reference",
    "with_overridden_names_replaced",
    "with_usd_opex_fx_reference",
    "FX_DRIFT_KEYS",
]
