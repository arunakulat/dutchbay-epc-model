"""WACC Calculation Module for DutchBay V14 Project Finance.

COMPLIANCE / DESIGN GOALS
-------------------------
- Project-specific WACC using CAPM for the cost of equity.
- Asset beta de-levering and re-levering at target capital structure.
- Nominal and real after-tax WACC.
- Prudential WACC for conservative valuation / IC cases.
- Full component breakdown for lender / equity disclosure.
- YAML-driven, with a small, explicit config surface.

FEATURES
--------
- CAPM cost of equity: Ke = Rf + β_equity × MRP.
- Beta re-levering:   β_equity = β_asset × [1 + (1 - T) × (D/E)].
- After-tax WACC:     WACC = (E/V × Ke) + (D/V × Kd × (1 - T)).
- Real WACC:          WACC_real = [(1 + WACC_nominal) / (1 + inflation)] - 1.
- Prudential bump:    WACC_prudential = WACC_nominal + X bps.

CONFIG MODES
------------
Simple / fixed:
    wacc:
      discount_rate: 12.0              # percent or decimal
      prudential_spread_bps: 100       # required, in basis points

CAPM (canonical project-finance mode):
    wacc:
      mode: capm
      risk_free: 5.0                   # or risk_free_rate
      market_premium: 6.0              # or market_risk_premium
      beta: 0.8                        # or asset_beta

      # Capital structure (choose ONE of the following):
      gearing: 60.0                    # D/V, percent or decimal
      # or
      target_debt_to_equity: 1.5       # D/E

      # Cost of debt:
      cost_of_debt: 8.0                # or (base_rate + margin)

      # Tax:
      tax_rate: 24.0                   # or tax.corporate_tax_rate(_pct)

      # Optional:
      inflation_rate: 2.0              # for real WACC
      prudential_spread_bps: 100       # bps added to nominal WACC

EXTERNAL CONTRACT
-----------------
- `compute_wacc_from_config(config)` returns a dict compatible with
  `analytics.contracts_v14.WaccComponents`.
- We keep that dict surface stable so that analytics / lenders can
  depend on a predictable JSON / dataclass contract.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

from analytics.core.strict_validation import (
    is_boolean_scalar,
    require_finite_real,
    require_strict_bool,
)
from analytics.loader.unique_keys import key_case_insensitive
from finance.cashflow_v14_tax import (
    _get_tax_rate_with_compat,
    _lookup_case_insensitive,
    declared_project_jurisdiction,
    resolve_direct_tax_from_pack,
)
from finance.cashflow_v14_utils import (
    OneSettingWrittenTwiceError,
    _as_float_or_none,
    _pct_to_decimal,
)
from finance.cashflow_v14_utils import get_nested as get_nested

logger = logging.getLogger(__name__)


# =============================================================================
# Dataclass contract
# =============================================================================


@dataclass
class WaccComponents:
    """Canonical WACC components contract.

    This is the internal representation used by the WACC engine.
    Callers that prefer dicts can use dataclasses.asdict().
    """

    # High-level mode / headline outputs
    mode: str
    wacc_nominal: float
    wacc_real: Optional[float]
    wacc_prudential: float

    # CAPM inputs / drivers
    risk_free_rate: float
    market_risk_premium: float
    asset_beta: float

    # Capital structure
    target_debt_to_equity: float
    target_debt_to_value: float
    target_equity_to_value: float

    # Debt / equity pricing
    cost_of_debt_pretax: float
    cost_of_debt_aftertax: float
    equity_beta_levered: float
    cost_of_equity: float

    # Tax and ancillary parameters
    tax_rate: float
    inflation_rate: Optional[float]
    prudential_spread_bps: int


# =============================================================================
# Helper utilities
# =============================================================================
#
# `_as_float_or_none`, `_pct_to_decimal` and `get_nested` are imported from
# `finance.cashflow_v14_utils` — the engine's canonical helper implementations —
# instead of private mirrors. The mirrors this replaced had drifted in two ways
# (the cfb3908 "local mirror" lesson):
#
# - `_pct_to_decimal` still carried the pre-#573 heuristic: an impossible input
#   > 100 was silently divided by 100 (150 -> 1.5) where the canonical helper
#   fail-louds. For every valid input (<= 100, incl. negatives) the two are
#   byte-identical.
# - `get_nested` was case-SENSITIVE where the cashflow engine resolves config
#   keys case-insensitively (exact first), so a title-case scenario (`Tax:`)
#   priced tax into cashflow but silently dropped it from the WACC build-up.
#
# NOTE: `finance.utils.get_nested` (used by debt_v14) is a THIRD, deliberately
# case-sensitive variant — not interchangeable with this one.


_ENGINE_TAX_RATE_KEYS = (
    "corporate_tax_rate",
    "corporate_rate",
    "corporate_tax_rate_pct",
)


def _wacc_legacy_rate_to_decimal(
    raw: Any, *, field: str, allow_negative: bool = False
) -> float:
    """Convert a legacy dual-scale WACC rate to decimal, rejecting bool/NaN/Inf and the 1.0 cliff."""
    if is_boolean_scalar(raw):
        raise ValueError(f"Invalid {field}: boolean {raw!r} is not a rate")
    val = _as_float_or_none(raw)
    if val is None or not math.isfinite(val):
        raise ValueError(f"Invalid {field}: {raw!r}")
    if not allow_negative and val < 0.0:
        raise ValueError(f"Invalid {field}: {raw!r}")
    if abs(val) > 100.0:
        raise ValueError(
            f"Percentage value out of range [-100, 100] for {field}: {raw!r}"
        )
    if abs(val) == 1.0:
        raise ValueError(
            f"Ambiguous {field}={raw!r} at the 1.0 decimal/percent cliff "
            f"(use 0.01 or explicit {field}_pct: 1.0 for 1%, or 100.0 for 100%)."
        )
    dec = _pct_to_decimal(val)
    assert dec is not None
    return dec


def _wacc_explicit_pct_to_decimal(
    raw: Any, *, field: str, allow_negative: bool = False
) -> float:
    """Convert an explicit ``*_pct`` WACC rate in percentage points to decimal."""
    if is_boolean_scalar(raw):
        raise ValueError(f"Invalid {field}: boolean {raw!r} is not a percentage")
    val = _as_float_or_none(raw)
    if val is None or not math.isfinite(val):
        raise ValueError(f"Invalid {field}: {raw!r}")
    if not allow_negative and val < 0.0:
        raise ValueError(f"Invalid {field}: {raw!r}")
    if abs(val) > 100.0:
        raise ValueError(
            f"Percentage value out of range [-100, 100] for {field}: {raw!r}"
        )
    return val / 100.0


def _resolve_wacc_tax_rate_with_scale(
    config: Dict[str, Any], wacc_cfg: Dict[str, Any]
) -> Tuple[Any, str]:
    """Return ``(raw_value, scale)`` where ``scale`` is ``'pct'``, ``'legacy'``, ``'decimal'``, or ``'none'``."""
    if wacc_cfg.get("tax_rate_pct") is not None:
        return wacc_cfg.get("tax_rate_pct"), "pct"
    raw = wacc_cfg.get("tax_rate")
    if raw is not None:
        return raw, "legacy"
    if declared_project_jurisdiction(config) is not None:
        return resolve_direct_tax_from_pack(config).corporate_tax_rate, "decimal"
    tax = _lookup_case_insensitive(config, "tax")
    if isinstance(tax, Mapping) and any(
        _lookup_case_insensitive(tax, key) is not None for key in _ENGINE_TAX_RATE_KEYS
    ):
        return _get_tax_rate_with_compat(tax), "decimal"
    return None, "none"


def _resolve_wacc_tax_rate(config: Dict[str, Any], wacc_cfg: Dict[str, Any]) -> Any:
    """Return the WACC tax rate, or ``None`` when the scenario declares none."""
    val, _ = _resolve_wacc_tax_rate_with_scale(config, wacc_cfg)
    return val


def _names(*pct_stems: str, plain: Tuple[str, ...]) -> Tuple[str, ...]:
    return tuple(f"{stem}_pct" for stem in pct_stems) + plain


#: The names of each WACC input, the one read first ahead (#3061).
_WACC_INPUT_NAMES: Tuple[Tuple[str, ...], ...] = (
    _names(
        "cost_of_equity",
        "target_equity_return",
        plain=("cost_of_equity", "target_equity_return"),
    ),
    _names("risk_free_rate", "risk_free", plain=("risk_free_rate", "risk_free")),
    _names(
        "market_risk_premium",
        "market_premium",
        plain=("market_risk_premium", "market_premium"),
    ),
    ("asset_beta", "beta"),
    ("target_debt_to_equity",)
    + _names("target_gearing", "gearing", plain=("target_gearing", "gearing")),
) + tuple(
    (f"{name}_pct", name)
    for name in (
        "discount_rate",
        "cost_of_debt",
        "base_rate",
        "margin",
        "tax_rate",
        "inflation_rate",
    )
)
_BUILD_UP_PARTS = (
    "risk_free",
    "country_risk_premium",
    "equity_risk_premium",
    "size_premium",
)
_BUILD_UP_NAMES = tuple((f"{name}_pct", name) for name in _BUILD_UP_PARTS)


def wacc_term_names() -> List[Tuple[Tuple[str, ...], ...]]:
    """The accepted names of each rate in the ``wacc`` block, the one read first ahead.

    The names of the gearing are left out, because debt to equity and gearing are two
    figures that need a conversion. An override of one over another is therefore refused
    by :func:`refuse_repeated_wacc_inputs` instead of replacing it.
    """
    return [
        tuple(("wacc", *section, name) for name in names)
        for section, groups in (
            ((), _WACC_INPUT_NAMES),
            (("build_up",), _BUILD_UP_NAMES),
        )
        for names in groups
        if "target_debt_to_equity" not in names
    ]


def _as_read(name: str, value: Any) -> Any:
    """The figure the readers below take from ``value`` under this name."""
    number = None if is_boolean_scalar(value) else _as_float_or_none(value)
    if number is None or name in ("asset_beta", "beta"):
        return value if number is None else number
    if name == "target_debt_to_equity":
        return number / (1.0 + number) if number > -1.0 else number
    if name.endswith("_pct") or abs(number) > 1.0:
        return number / 100.0
    return number


def refuse_repeated_wacc_inputs(wacc_cfg: Mapping[str, Any]) -> None:
    """Refuse a WACC input stated differently under two of its names.

    ``cost_of_equity: 0.155`` beside ``cost_of_equity_pct: 6`` used to run at 6% without a
    message and moved the project NPV (#3061).

    Raises:
        ValueError: If ``wacc_cfg`` (or ``wacc.build_up``) is not a mapping, if a numeric
            WACC input is a boolean, or if two names of one input state different values.
    """
    if not isinstance(wacc_cfg, Mapping):
        raise ValueError(
            f"wacc configuration must be a mapping (got {type(wacc_cfg).__name__})"
        )
    build_up = _lookup_case_insensitive(wacc_cfg, "build_up")
    if build_up is not None and not isinstance(build_up, Mapping):
        raise ValueError(
            f"wacc.build_up must be a mapping (got {type(build_up).__name__})"
        )
    sections = [("wacc.", wacc_cfg, _WACC_INPUT_NAMES)]
    if isinstance(build_up, Mapping):
        sections.append(("wacc.build_up.", build_up, _BUILD_UP_NAMES))
    for prefix, section, groups in sections:
        for names in groups:
            stated: list[tuple[str, Any, Any]] = []
            for canonical_name in names:
                actual_key = key_case_insensitive(section, canonical_name)
                if actual_key is None:
                    continue
                raw_val = section[actual_key]
                if raw_val is None:
                    continue
                if is_boolean_scalar(raw_val):
                    raise ValueError(
                        f"Invalid {prefix}{actual_key}: boolean {raw_val!r} is not a numeric WACC input"
                    )
                stated.append(
                    (str(actual_key), raw_val, _as_read(canonical_name, raw_val))
                )
            for name, value, read in stated[1:]:
                first, first_value, first_read = stated[0]
                same = (
                    math.isclose(first_read, read, rel_tol=1e-12)
                    if isinstance(first_read, float) and isinstance(read, float)
                    else first_read == read
                )
                if not same:
                    raise OneSettingWrittenTwiceError(
                        f"{prefix}{first} ({first_value!r}) and {prefix}{name} "
                        f"({value!r}) are one setting written twice; keep one."
                    )
    _refuse_two_debt_costs(wacc_cfg)


def _refuse_two_debt_costs(wacc_cfg: Mapping[str, Any]) -> None:
    """Refuse a cost of debt that is not the base rate plus the margin beside it."""

    def read(key: str) -> Any:
        for canonical_name in (f"{key}_pct", key):
            actual_key = key_case_insensitive(wacc_cfg, canonical_name)
            if actual_key is not None and wacc_cfg[actual_key] is not None:
                return _as_read(canonical_name, wacc_cfg[actual_key])
        return None

    parts = [read(key) for key in ("cost_of_debt", "base_rate", "margin")]
    if not all(isinstance(part, float) for part in parts):
        return
    cost, base_rate, margin = parts
    if not math.isclose(cost, base_rate + margin, rel_tol=1e-9):
        raise OneSettingWrittenTwiceError(
            f"wacc.cost_of_debt ({cost:g}) and wacc.base_rate + wacc.margin "
            f"({base_rate + margin:g}) are one setting written twice; keep one."
        )


def _parse_prudential_spread_bps(raw: Any) -> int:
    """Parse prudential spread expressed in basis points.

    Accepts
    -------
    - int / float:
        Interpreted directly as bps (e.g. 100 -> 100).
    - str:
        e.g. "100", "+75bps", "50bp", "  +25  " etc.

    Returns
    -------
    int
        Integer number of basis points.

    Raises
    ------
    ValueError
        If the spread is not stated, or cannot be read as a number of bps.
    """
    if raw is None:
        raise ValueError(
            "the wacc block does not state the prudential spread: give "
            "wacc.prudential_spread_bps, in basis points (0 for none)"
        )

    if is_boolean_scalar(raw):
        raise ValueError(f"Invalid prudential_spread_bps type: bool ({raw!r})")

    # Numeric types
    if isinstance(raw, int):
        return int(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise ValueError(
                f"Invalid prudential_spread_bps: expected integer basis points, got {raw!r}"
            )
        return int(raw)

    # String formats
    if isinstance(raw, str):
        s = raw.strip().lower()
        # Drop optional "bps"/"bp" suffix
        if s.endswith("bps"):
            s = s[:-3]
        elif s.endswith("bp"):
            s = s[:-2]
        s = s.strip()

        # Allow optional + / -
        try:
            val = float(s)
        except ValueError:
            raise ValueError(f"Invalid prudential_spread_bps: {raw!r}") from None
        if not math.isfinite(val) or not val.is_integer():
            raise ValueError(
                f"Invalid prudential_spread_bps: expected integer basis points, got {raw!r}"
            )
        return int(val)

    raise ValueError(f"Invalid prudential_spread_bps type: {type(raw).__name__}")


# =============================================================================
# CAPM Cost of Equity
# =============================================================================


def calculate_cost_of_equity_capm(
    risk_free_rate: float,
    beta: float,
    market_risk_premium: float,
) -> float:
    """CAPM cost of equity.

    Ke = Rf + β × MRP
    """
    return risk_free_rate + (beta * market_risk_premium)


def relever_beta(
    asset_beta: float,
    debt_to_equity: float,
    tax_rate: float,
) -> float:
    """Re-lever asset beta to equity beta at target capital structure.

    β_equity = β_asset × [1 + (1 - T) × (D/E)]
    """
    return asset_beta * (1.0 + (1.0 - tax_rate) * debt_to_equity)


# =============================================================================
# After-Tax WACC
# =============================================================================


def calculate_after_tax_wacc(
    cost_of_equity: float,
    cost_of_debt: float,
    equity_to_value: float,
    debt_to_value: float,
    tax_rate: float,
) -> float:
    """After-tax WACC in nominal terms.

    WACC = (E/V × Ke) + (D/V × Kd × (1 - T))
    """
    equity_component = equity_to_value * cost_of_equity
    debt_component = debt_to_value * cost_of_debt * (1.0 - tax_rate)
    return equity_component + debt_component


def calculate_real_wacc(
    wacc_nominal: float,
    inflation_rate: float,
) -> float:
    """Convert nominal WACC to real WACC via Fisher relationship.

    WACC_real = [(1 + WACC_nominal) / (1 + inflation)] - 1
    """
    nom = require_finite_real(wacc_nominal, "wacc_nominal")
    infl = require_finite_real(inflation_rate, "inflation_rate")
    if infl <= -1.0:
        raise ValueError(
            f"inflation_rate must be > -1.0 for Fisher real WACC; got {inflation_rate!r}"
        )
    return ((1.0 + nom) / (1.0 + infl)) - 1.0


# =============================================================================
# Pure WACC builder (explicit inputs)
# =============================================================================


def build_wacc(
    risk_free_rate: float,
    asset_beta: float,
    market_risk_premium: float,
    debt_to_value: float,
    cost_of_debt: float,
    tax_rate: float,
    inflation_rate: Optional[float] = None,
    *,
    prudential_spread_bps: int,
) -> WaccComponents:
    """
    Pure WACC builder from explicit inputs.

    Parameters
    ----------
    risk_free_rate : float
        Risk-free rate (decimal).
    asset_beta : float
        Asset (unlevered) beta.
    market_risk_premium : float
        Market risk premium (decimal).
    debt_to_value : float
        D/V in decimal (0–1).
    cost_of_debt : float
        Pre-tax cost of debt (decimal).
    tax_rate : float
        Corporate tax rate (decimal).
    inflation_rate : Optional[float]
        Expected inflation (decimal).
    prudential_spread_bps : int
        Prudential bump in basis points applied to nominal WACC.

    Returns
    -------
    WaccComponents
        Structured WACC components; callers may use dataclasses.asdict()
        if they prefer a plain dict.
    """
    risk_free_rate = require_finite_real(risk_free_rate, "risk_free_rate")
    asset_beta = require_finite_real(asset_beta, "asset_beta")
    market_risk_premium = require_finite_real(
        market_risk_premium, "market_risk_premium"
    )
    debt_to_value = require_finite_real(debt_to_value, "debt_to_value")
    cost_of_debt = require_finite_real(cost_of_debt, "cost_of_debt")
    tax_rate = require_finite_real(tax_rate, "tax_rate")
    prudential_bps_checked = _parse_prudential_spread_bps(prudential_spread_bps)
    if not (0.0 <= debt_to_value < 1.0):
        raise ValueError(f"Invalid debt_to_value: {debt_to_value}")
    if not (0.0 <= tax_rate <= 1.0):
        raise ValueError(f"Invalid tax_rate: {tax_rate} (must be in [0.0, 1.0])")

    equity_to_value = 1.0 - debt_to_value
    d_to_e = debt_to_value / equity_to_value if equity_to_value > 0 else 0.0

    equity_beta = relever_beta(asset_beta, d_to_e, tax_rate)
    cost_of_equity = calculate_cost_of_equity_capm(
        risk_free_rate=risk_free_rate,
        beta=equity_beta,
        market_risk_premium=market_risk_premium,
    )

    wacc_nominal = calculate_after_tax_wacc(
        cost_of_equity=cost_of_equity,
        cost_of_debt=cost_of_debt,
        equity_to_value=equity_to_value,
        debt_to_value=debt_to_value,
        tax_rate=tax_rate,
    )

    wacc_real: Optional[float] = None
    if inflation_rate is not None:
        inflation_rate = require_finite_real(inflation_rate, "inflation_rate")
        if inflation_rate <= -1.0:
            raise ValueError(
                f"Invalid inflation_rate: {inflation_rate} (must be > -1.0)"
            )
        wacc_real = calculate_real_wacc(wacc_nominal, inflation_rate)

    prudential_spread = prudential_bps_checked / 10000.0
    wacc_prudential = wacc_nominal + prudential_spread

    return WaccComponents(
        mode="capm",
        wacc_nominal=wacc_nominal,
        wacc_real=wacc_real,
        wacc_prudential=wacc_prudential,
        risk_free_rate=risk_free_rate,
        market_risk_premium=market_risk_premium,
        asset_beta=asset_beta,
        target_debt_to_equity=d_to_e,
        target_debt_to_value=debt_to_value,
        target_equity_to_value=equity_to_value,
        cost_of_debt_pretax=cost_of_debt,
        cost_of_debt_aftertax=cost_of_debt * (1.0 - tax_rate),
        equity_beta_levered=equity_beta,
        cost_of_equity=cost_of_equity,
        tax_rate=tax_rate,
        inflation_rate=inflation_rate,
        prudential_spread_bps=prudential_bps_checked,
    )


# =============================================================================
# Build-up WACC (target-return cost of equity; ported from wacc_engine_yaml)
# =============================================================================


def build_wacc_build_up(
    *,
    debt_to_value: float,
    cost_of_debt_pretax: float,
    cost_of_equity: float,
    tax_rate: float,
    debt_fee_rate: float = 0.0,
    inflation_rate: Optional[float] = None,
    prudential_spread_bps: int,
) -> WaccComponents:
    """After-tax WACC from a *target-return* cost of equity (no CAPM beta).

    The build-up method states the required return directly rather than deriving it
    from a beta + market premium — better suited to frontier/post-default markets
    where a defensible beta is hard to argue. Cost of debt is fee-inclusive
    (``cost_of_debt_pretax + debt_fee_rate``, e.g. guarantee/PRI + amortised upfront)
    and tax-shielded. Gearing/cost-of-debt should come from the ACTUAL sized debt
    (Financing_Terms.mix + rates via the debt engine), not hand-set values.
    """
    debt_to_value = require_finite_real(debt_to_value, "debt_to_value")
    cost_of_debt_pretax = require_finite_real(
        cost_of_debt_pretax, "cost_of_debt_pretax"
    )
    cost_of_equity = require_finite_real(cost_of_equity, "cost_of_equity")
    tax_rate = require_finite_real(tax_rate, "tax_rate")
    debt_fee_rate = require_finite_real(debt_fee_rate, "debt_fee_rate")
    prudential_bps_checked = _parse_prudential_spread_bps(prudential_spread_bps)
    if not (0.0 <= debt_to_value < 1.0):
        raise ValueError(f"Invalid debt_to_value: {debt_to_value}")
    if not (0.0 <= tax_rate <= 1.0):
        raise ValueError(f"Invalid tax_rate: {tax_rate} (must be in [0.0, 1.0])")

    equity_to_value = 1.0 - debt_to_value
    kd_pretax = cost_of_debt_pretax + debt_fee_rate
    kd_aftertax = kd_pretax * (1.0 - tax_rate)
    wacc_nominal = equity_to_value * cost_of_equity + debt_to_value * kd_aftertax

    wacc_real: Optional[float] = None
    if inflation_rate is not None:
        inflation_rate = require_finite_real(inflation_rate, "inflation_rate")
        if inflation_rate <= -1.0:
            raise ValueError(
                f"Invalid inflation_rate: {inflation_rate} (must be > -1.0)"
            )
        wacc_real = calculate_real_wacc(wacc_nominal, inflation_rate)

    prudential_spread = prudential_bps_checked / 10000.0
    return WaccComponents(
        mode="build_up",
        wacc_nominal=wacc_nominal,
        wacc_real=wacc_real,
        wacc_prudential=wacc_nominal + prudential_spread,
        risk_free_rate=0.0,
        market_risk_premium=0.0,
        asset_beta=0.0,
        target_debt_to_equity=(
            debt_to_value / equity_to_value if equity_to_value > 0 else 0.0
        ),
        target_debt_to_value=debt_to_value,
        target_equity_to_value=equity_to_value,
        cost_of_debt_pretax=kd_pretax,
        cost_of_debt_aftertax=kd_aftertax,
        equity_beta_levered=0.0,
        cost_of_equity=cost_of_equity,
        tax_rate=tax_rate,
        inflation_rate=inflation_rate,
        prudential_spread_bps=prudential_bps_checked,
    )


def wacc_drives_discount_rate(wacc_cfg: Mapping[str, Any]) -> bool:
    """Return whether the scenario discounts at its WACC (``wacc.drives_discount_rate``).

    The one reader of the switch, so the pipeline, the metrics and the reports agree. Absent
    means no. Anything but ``true`` or ``false`` is refused: the text ``"false"`` counted as
    true and moved the discount rate (#3061).
    """
    flag = wacc_cfg.get("drives_discount_rate")
    if flag is None:
        return False
    return require_strict_bool(flag, "wacc.drives_discount_rate")


def resolve_cost_of_equity(wacc_cfg: Dict[str, Any]) -> float:
    """Cost of equity for build-up mode: a direct figure or a transparent build-up.

    Accepts either ``cost_of_equity`` (decimal or %), or a ``build_up`` block of
    ``risk_free`` + ``country_risk_premium`` + ``equity_risk_premium`` (+ optional
    ``size_premium``) which are summed. Raises if neither is present/valid.
    """
    direct_pct = wacc_cfg.get(
        "cost_of_equity_pct", wacc_cfg.get("target_equity_return_pct")
    )
    if direct_pct is not None:
        ke = _wacc_explicit_pct_to_decimal(direct_pct, field="wacc.cost_of_equity_pct")
        if ke <= 0:
            raise ValueError(f"Invalid wacc.cost_of_equity_pct: {direct_pct!r}")
        return ke
    direct = wacc_cfg.get("cost_of_equity", wacc_cfg.get("target_equity_return"))
    if direct is not None:
        ke = _wacc_legacy_rate_to_decimal(direct, field="wacc.cost_of_equity")
        if ke <= 0:
            raise ValueError(f"Invalid wacc.cost_of_equity: {direct!r}")
        return ke

    bu = wacc_cfg.get("build_up")
    if isinstance(bu, dict):
        total = 0.0
        seen = False
        for key in _BUILD_UP_PARTS:
            pct_key = f"{key}_pct"
            if bu.get(pct_key) is not None:
                val = _wacc_explicit_pct_to_decimal(
                    bu[pct_key], field=f"wacc.build_up.{pct_key}"
                )
            elif bu.get(key) is not None:
                val = _wacc_legacy_rate_to_decimal(
                    bu[key], field=f"wacc.build_up.{key}"
                )
            else:
                continue
            total += val
            seen = True
        if not seen or total <= 0:
            raise ValueError(
                "wacc.build_up requires positive risk_free/premia components"
            )
        return total

    raise ValueError(
        "build_up WACC requires wacc.cost_of_equity or a wacc.build_up component block"
    )


def compute_build_up_wacc(
    config: Dict[str, Any],
    *,
    debt_to_value: float,
    cost_of_debt_pretax: float,
    debt_fee_rate: float = 0.0,
) -> Dict[str, Any]:
    """Build-up WACC from config, using ACTUAL gearing + cost of debt from the engine.

    Reads the cost of equity (and tax) from the ``wacc`` block; gearing and cost of
    debt are passed in from the sized debt so the WACC reflects the real structure.
    """
    wacc_cfg = config.get("wacc", {}) or {}
    refuse_repeated_wacc_inputs(wacc_cfg)
    cost_of_equity = resolve_cost_of_equity(wacc_cfg)

    tax_raw, tax_scale = _resolve_wacc_tax_rate_with_scale(config, wacc_cfg)
    if tax_scale == "none" or tax_raw is None:
        tax_rate = 0.0
    elif tax_scale == "decimal":
        tax_rate = float(tax_raw)
    elif tax_scale == "pct":
        tax_rate = _wacc_explicit_pct_to_decimal(
            tax_raw, field="wacc.tax_rate_pct", allow_negative=True
        )
    else:
        tax_rate = _wacc_legacy_rate_to_decimal(
            tax_raw, field="wacc.tax_rate", allow_negative=True
        )
    if not (0.0 <= tax_rate <= 1.0):
        raise ValueError(f"Invalid tax_rate for build_up WACC: {tax_raw!r}")

    if wacc_cfg.get("inflation_rate_pct") is not None:
        inflation_rate: Optional[float] = _wacc_explicit_pct_to_decimal(
            wacc_cfg["inflation_rate_pct"],
            field="wacc.inflation_rate_pct",
            allow_negative=True,
        )
    elif wacc_cfg.get("inflation_rate") is not None:
        inflation_rate = _wacc_legacy_rate_to_decimal(
            wacc_cfg["inflation_rate"],
            field="wacc.inflation_rate",
            allow_negative=True,
        )
    else:
        inflation_rate = None
    prudential_bps = _parse_prudential_spread_bps(wacc_cfg.get("prudential_spread_bps"))

    components = build_wacc_build_up(
        debt_to_value=debt_to_value,
        cost_of_debt_pretax=cost_of_debt_pretax,
        cost_of_equity=cost_of_equity,
        tax_rate=tax_rate,
        debt_fee_rate=debt_fee_rate,
        inflation_rate=inflation_rate,
        prudential_spread_bps=prudential_bps,
    )
    return asdict(components)


# =============================================================================
# WACC from Config (YAML-driven)
# =============================================================================


def compute_wacc_from_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Compute project-specific WACC from a v14 scenario config.

    Returns
    -------
    Dict[str, Any]
        Dict compatible with `contracts_v14.WaccComponents`.

    Notes
    -----
    - If the 'wacc' block is absent, returns {} and caller should fall back
      to a default discount rate (e.g. constants.DEFAULT_DISCOUNT_RATE).
    - Internally uses WaccComponents but preserves the dict surface for
      backwards compatibility with existing callers.
    """
    wacc_cfg = config.get("wacc", {})
    if not wacc_cfg:
        # No WACC config – use default discount rate upstream.
        logger.warning("No 'wacc' block in config; evaluator will use default rate.")
        return {}
    refuse_repeated_wacc_inputs(wacc_cfg)

    # -------------------------------------------------------------------------
    # Simple / discount-rate-only mode
    # -------------------------------------------------------------------------
    dr_pct_raw = wacc_cfg.get("discount_rate_pct")
    dr_raw = wacc_cfg.get("discount_rate")
    simple_mode = wacc_cfg.get("mode", "").lower() in {"", "simple", "fixed"}

    if (dr_pct_raw is not None or dr_raw is not None) and simple_mode:
        if dr_pct_raw is not None:
            discount_rate = _wacc_explicit_pct_to_decimal(
                dr_pct_raw, field="wacc.discount_rate_pct", allow_negative=True
            )
            if discount_rate <= 0:
                raise ValueError(f"Invalid wacc.discount_rate_pct: {dr_pct_raw}")
        else:
            discount_rate = _wacc_legacy_rate_to_decimal(
                dr_raw, field="wacc.discount_rate", allow_negative=True
            )
            if discount_rate <= 0:
                raise ValueError(f"Invalid wacc.discount_rate: {dr_raw}")

        prudential_bps = _parse_prudential_spread_bps(
            wacc_cfg.get("prudential_spread_bps")
        )
        prudential_spread = prudential_bps / 10000.0

        # A stated discount rate carries no capital structure: no debt share, so the
        # equity share is all of it.
        debt_to_value = 0.0
        components = WaccComponents(
            mode="fixed",
            wacc_nominal=discount_rate,
            wacc_real=None,
            wacc_prudential=discount_rate + prudential_spread,
            risk_free_rate=0.0,
            market_risk_premium=0.0,
            asset_beta=0.0,
            target_debt_to_equity=0.0,
            target_debt_to_value=debt_to_value,
            target_equity_to_value=1 - debt_to_value,
            cost_of_debt_pretax=0.0,
            cost_of_debt_aftertax=0.0,
            equity_beta_levered=0.0,
            cost_of_equity=discount_rate,
            tax_rate=0.0,
            inflation_rate=None,
            prudential_spread_bps=prudential_bps,
        )
        return asdict(components)

    # -------------------------------------------------------------------------
    # Build-up mode — needs the SIZED debt (gearing + cost of debt), so it is
    # computed in the pipeline via compute_build_up_wacc(); not resolvable here.
    # -------------------------------------------------------------------------
    if wacc_cfg.get("mode", "").lower() == "build_up":
        logger.debug(
            "wacc.mode=build_up resolved in-pipeline from sized debt; "
            "compute_wacc_from_config returns {} here."
        )
        return {}

    # -------------------------------------------------------------------------
    # CAPM mode
    # -------------------------------------------------------------------------
    mode = wacc_cfg.get("mode", "capm").lower()
    if mode != "capm":
        raise ValueError(
            f"Unknown wacc.mode: '{mode}'. Use 'capm', 'build_up', or 'fixed/simple'."
        )

    # CAPM inputs (dual naming + explicit *_pct variants)
    rf_pct_raw = wacc_cfg.get("risk_free_rate_pct", wacc_cfg.get("risk_free_pct"))
    rf_raw = wacc_cfg.get("risk_free_rate", wacc_cfg.get("risk_free"))
    mrp_pct_raw = wacc_cfg.get(
        "market_risk_premium_pct", wacc_cfg.get("market_premium_pct")
    )
    mrp_raw = wacc_cfg.get("market_risk_premium", wacc_cfg.get("market_premium"))
    asset_beta_raw = wacc_cfg.get("asset_beta", wacc_cfg.get("beta"))

    if rf_pct_raw is None and rf_raw is None:
        raise ValueError("wacc.risk_free or wacc.risk_free_rate required for CAPM mode")
    if mrp_pct_raw is None and mrp_raw is None:
        raise ValueError(
            "wacc.market_premium or wacc.market_risk_premium required for CAPM mode"
        )
    if asset_beta_raw is None:
        raise ValueError("wacc.beta or wacc.asset_beta required for CAPM mode")

    if rf_pct_raw is not None:
        risk_free_rate = _wacc_explicit_pct_to_decimal(rf_pct_raw, field="risk_free")
    else:
        risk_free_rate = _wacc_legacy_rate_to_decimal(rf_raw, field="risk_free")

    if mrp_pct_raw is not None:
        market_risk_premium = _wacc_explicit_pct_to_decimal(
            mrp_pct_raw, field="market_premium"
        )
    else:
        market_risk_premium = _wacc_legacy_rate_to_decimal(
            mrp_raw, field="market_premium"
        )

    asset_beta_opt: Optional[float] = (
        None if is_boolean_scalar(asset_beta_raw) else _as_float_or_none(asset_beta_raw)
    )
    if (
        asset_beta_opt is None
        or not math.isfinite(asset_beta_opt)
        or asset_beta_opt < 0
    ):
        raise ValueError(f"Invalid beta: {asset_beta_raw}")
    asset_beta: float = asset_beta_opt

    # Capital structure (D/V or D/E)
    d_to_e_raw = wacc_cfg.get("target_debt_to_equity")
    gearing_pct_raw = wacc_cfg.get("target_gearing_pct", wacc_cfg.get("gearing_pct"))
    gearing_raw = wacc_cfg.get("target_gearing", wacc_cfg.get("gearing"))

    if d_to_e_raw is not None:
        d_to_e_opt: Optional[float] = (
            None if is_boolean_scalar(d_to_e_raw) else _as_float_or_none(d_to_e_raw)
        )
        if d_to_e_opt is None or not math.isfinite(d_to_e_opt) or d_to_e_opt < 0:
            raise ValueError(f"Invalid target_debt_to_equity: {d_to_e_raw}")
        d_to_e = d_to_e_opt
        d_to_v = d_to_e / (1.0 + d_to_e)
    elif gearing_pct_raw is not None or gearing_raw is not None:
        shown_gearing = gearing_pct_raw if gearing_pct_raw is not None else gearing_raw
        try:
            d_to_v = (
                _wacc_explicit_pct_to_decimal(
                    gearing_pct_raw, field="gearing (D/V)", allow_negative=True
                )
                if gearing_pct_raw is not None
                else _wacc_legacy_rate_to_decimal(
                    gearing_raw, field="gearing (D/V)", allow_negative=True
                )
            )
        except ValueError as exc:
            if "cliff" in str(exc) or "out of range" in str(exc):
                raise
            raise ValueError(f"Invalid gearing (D/V): {shown_gearing}") from exc
        if not (0 <= d_to_v < 1):
            raise ValueError(f"Invalid gearing (D/V): {shown_gearing}")
        d_to_e = d_to_v / (1.0 - d_to_v) if d_to_v < 1.0 else 0.0
    else:
        raise ValueError(
            "wacc: requires either target_debt_to_equity or gearing/target_gearing"
        )

    # Cost of debt
    kd_pct_raw = wacc_cfg.get("cost_of_debt_pct")
    kd_raw = wacc_cfg.get("cost_of_debt")
    if kd_pct_raw is not None or kd_raw is not None:
        cost_of_debt = (
            _wacc_explicit_pct_to_decimal(kd_pct_raw, field="cost_of_debt")
            if kd_pct_raw is not None
            else _wacc_legacy_rate_to_decimal(kd_raw, field="cost_of_debt")
        )
    else:
        base_pct_raw = wacc_cfg.get("base_rate_pct")
        base_rate_raw = wacc_cfg.get("base_rate")
        margin_pct_raw = wacc_cfg.get("margin_pct")
        margin_raw = wacc_cfg.get("margin")
        if (base_pct_raw is None and base_rate_raw is None) or (
            margin_pct_raw is None and margin_raw is None
        ):
            raise ValueError(
                "wacc: requires either cost_of_debt or "
                "(base_rate + margin) for CAPM mode"
            )
        base_rate_val = (
            _wacc_explicit_pct_to_decimal(base_pct_raw, field="base_rate")
            if base_pct_raw is not None
            else _wacc_legacy_rate_to_decimal(base_rate_raw, field="base_rate")
        )
        margin_val = (
            _wacc_explicit_pct_to_decimal(margin_pct_raw, field="margin")
            if margin_pct_raw is not None
            else _wacc_legacy_rate_to_decimal(margin_raw, field="margin")
        )
        cost_of_debt = base_rate_val + margin_val

    # Tax rate
    tax_rate_raw, tax_scale = _resolve_wacc_tax_rate_with_scale(config, wacc_cfg)
    if tax_scale == "none" or tax_rate_raw is None:
        raise ValueError(
            "wacc.tax_rate or tax.corporate_tax_rate (or tax.corporate_rate / "
            "tax.corporate_tax_rate_pct) required"
        )
    if tax_scale == "decimal":
        tax_rate = float(tax_rate_raw)
    elif tax_scale == "pct":
        tax_rate = _wacc_explicit_pct_to_decimal(
            tax_rate_raw, field="tax_rate", allow_negative=True
        )
    else:
        tax_rate = _wacc_legacy_rate_to_decimal(
            tax_rate_raw, field="tax_rate", allow_negative=True
        )
    if not (0 <= tax_rate <= 1):
        raise ValueError(f"Invalid tax_rate: {tax_rate_raw}")

    # Optional inflation
    inflation_rate: Optional[float] = None
    if wacc_cfg.get("inflation_rate_pct") is not None:
        inflation_rate = _wacc_explicit_pct_to_decimal(
            wacc_cfg["inflation_rate_pct"],
            field="inflation_rate",
            allow_negative=True,
        )
    elif wacc_cfg.get("inflation_rate") is not None:
        inflation_rate = _wacc_legacy_rate_to_decimal(
            wacc_cfg["inflation_rate"],
            field="inflation_rate",
            allow_negative=True,
        )

    prudential_bps = _parse_prudential_spread_bps(wacc_cfg.get("prudential_spread_bps"))

    components = build_wacc(
        risk_free_rate=risk_free_rate,
        asset_beta=asset_beta,
        market_risk_premium=market_risk_premium,
        debt_to_value=d_to_v,
        cost_of_debt=cost_of_debt,
        tax_rate=tax_rate,
        inflation_rate=inflation_rate,
        prudential_spread_bps=prudential_bps,
    )
    components.mode = "capm"

    # Log in human-readable terms
    logger.info(
        "WACC calculated: nominal=%.2f%%, real=%s, prudential=%.2f%%",
        components.wacc_nominal * 100.0,
        (
            f"{components.wacc_real * 100.0:.2f}%"
            if components.wacc_real is not None
            else "N/A"
        ),
        components.wacc_prudential * 100.0,
    )

    return asdict(components)


# =============================================================================
# Convenience helper for analytics / reporting
# =============================================================================


def extract_wacc_rates(config: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """Convenience helper to pull headline discount rates from config.

    Returns
    -------
    Dict[str, Optional[float]]
        {
          "wacc_nominal": float | None,
          "wacc_real": float | None,
          "wacc_prudential": float | None,
        }

    Notes
    -----
    - If there is no `wacc` block, all values are None.
    - This is a thin wrapper around `compute_wacc_from_config` and is
      intended mainly for dashboards / quick analytics where you want
      a single call that surfaces the three key rates.
    """
    components = compute_wacc_from_config(config)
    if not components:
        return {
            "wacc_nominal": None,
            "wacc_real": None,
            "wacc_prudential": None,
        }

    return {
        "wacc_nominal": float(components.get("wacc_nominal", 0.0)),
        "wacc_real": (
            float(components["wacc_real"])
            if components.get("wacc_real") is not None
            else None
        ),
        "wacc_prudential": float(components.get("wacc_prudential", 0.0)),
    }


__all__ = [
    "WaccComponents",
    "calculate_cost_of_equity_capm",
    "relever_beta",
    "calculate_after_tax_wacc",
    "calculate_real_wacc",
    "build_wacc",
    "compute_wacc_from_config",
    "extract_wacc_rates",
    "refuse_repeated_wacc_inputs",
    "wacc_term_names",
]
