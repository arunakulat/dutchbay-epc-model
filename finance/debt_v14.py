"""Debt Planning Module for DutchBay V14 Project Finance.

Author: DutchBay V14 Team, Nov 2025
Version: 3.7 (Dynamic debt timeline + explicit CAPEX guard + balloon treatment)

The engine's code lives in the ``finance.debt`` package, moved there verbatim by
``scripts/refactor/split_debt_v14.py``. This module stays the public surface and
re-exports every name it defined before the move, so import from here.
"""

from __future__ import annotations

import logging

from finance.debt.balloon import (  # noqa: F401
    _balloon_resolution_path,
    _balloon_resolution_stream,
    _maturity_period_index,
    _refinance_disclosure,
    _resize_for_amortization,
    resolve_balloon_treatment,
    resolve_refinance_terms,
)
from finance.debt.capex import (  # noqa: F401
    _extract_capex_base_usd,
    _extract_capex_usd,
)
from finance.debt.committed_schedule import (  # noqa: F401
    ModelDebtPeriod,
    ModelFinancingSchedule,
    ModelTranchePeriod,
    NativeAmount,
    NativeCalendarPeriod,
    NativeEventKey,
    NativeFinancingSchedule,
    NativePayment,
    NativePeriodValue,
    NativeTranche,
    OperatingObligation,
    freeze_model_schedule,
    reconcile_native_source_register,
)
from finance.debt.constants import (  # noqa: F401
    _AMORT_ANNUITY_STYLES,
    _AMORT_DEFAULT_STYLE,
    _AMORT_SCULPTED_STYLES,
    _AMORT_VALID_STYLES,
    _BALLOON_DEFAULT_TREATMENT,
    _BALLOON_TOL,
    _BALLOON_VALID_TREATMENTS,
    _BRIDGE_DEFAULT_TREATMENT,
    _BRIDGE_VALID_TREATMENTS,
    _SERVICE_TOL,
    BRIDGE_TREATMENT_CONSTRUCTION_CAPITALIZED,
    BRIDGE_TREATMENT_EQUITY_CFADS_MATCH,
    BRIDGE_TREATMENT_HISTORICAL_FOLD,
    DSRA_TARGET_BASIS,
    REFINANCE_TERMS_BASIS,
)
from finance.debt.construction import (  # noqa: F401
    _DRAWDOWN_SUM_TOL,
    calculate_construction_drawdowns,
    calculate_idc,
)
from finance.debt.dated_schedule import (  # noqa: F401
    TrancheDatedSchedule,
    apply_dated_schedule_lkr,
    apply_dated_schedule_usd,
    resolve_dated_schedules,
)
from finance.debt.dscr_contract import (  # noqa: F401
    _build_dscr_periods,
    _clean_public_dscr_series,
    _finite_dscr,
    _normalize_operating_year,
    _operating_dscr_minimum,
    deprecated_raw_dscr_series,
)
from finance.debt.dsra_terms import (  # noqa: F401
    DEFAULT_TOP_UP_YEARS,
    LC_FEE_MAX,
    MODELLED_FUNDING_FORMS,
    RELEASE_AFTER_FINAL_SERVICE,
    RELEASE_AS_REQUIREMENT_FALLS,
    RELEASE_RULES,
    TERM_SHEET_EVIDENCED_BASIS,
    UNMODELLED_FUNDING_FORMS,
    resolve_dsra_funding_form,
    resolve_dsra_lc_fee_rate,
    resolve_dsra_reserve_terms,
    resolve_dsra_terms_basis,
)
from finance.debt.facility_inputs import (  # noqa: F401
    DEFAULT_ASSUMPTION_SOURCE_REFERENCE,
    EVIDENCE_TIER_TO_REGISTER_MAP,
    CurrencyCode,
    FacilityEvidenceTier,
    FacilityInputSpec,
    FacilityScheduleRow,
    FacilityScheduleSummary,
    FinancingFacilitiesBlock,
    extract_facilities_block,
    reconcile_facility_schedule,
    recorded_facilities_block,
    row_to_native_amounts,
    to_native_amounts,
)
from finance.debt.funding import (  # noqa: F401
    _build_funding,
    resolve_dsra_target_months,
)
from finance.debt.helpers import (  # noqa: F401
    _as_float,
    _case_insensitive_key,
    _config_at_debt_ratio,
    _finite_number,
    _get,
    _lookup_case_insensitive,
    _npv,
    _pmt,
    _rate_decimal,
    _required_number,
    _revenue_guarantee_enabled,
    _section_case_insensitive,
    _truthy_flag,
)
from finance.debt.layer import (  # noqa: F401
    _coverage_ratios,
    apply_debt_layer,
)
from finance.debt.payment_support import (  # noqa: F401
    UNAUTHENTICATED_DEFAULT_TIERS,
    VALID_PAYMENT_SUPPORT_CURRENCIES,
    VALID_PAYMENT_SUPPORT_INSTRUMENTS,
    VALID_PAYMENT_SUPPORT_ISSUER_ROLES,
    PaymentSupportCurrency,
    PaymentSupportExposureSummary,
    PaymentSupportInput,
    PaymentSupportInstrumentKind,
    PaymentSupportIssuerRole,
    extract_payment_support_block,
    load_payment_support_evidence_tiers,
    parse_payment_support_block,
    reconcile_payment_support_exposure,
)
from finance.debt.placeholders import (  # noqa: F401
    _FORBID_TOY_FALLBACK_KEY,
    _PLACEHOLDER_WARNS_EMITTED,
    _allow_toy_capex_fallback,
    _warn_placeholder_once,
    reset_placeholder_warn_dedup,
)
from finance.debt.plan import (  # noqa: F401
    plan_debt,
    resolve_max_balloon_pct,
)
from finance.debt.schedules import (  # noqa: F401
    Tranche,
    _annuity_schedule,
    _sculpted_schedule,
    _solve_mix,
)
from finance.debt.schema import (  # noqa: F401
    _register_debt_schema,
)
from finance.debt.seasonal_sculpting import (  # noqa: F401
    DEFAULT_CONFIG_PATH,
    DEFAULTS_SCHEMA_ID,
    SCHEMA_ID,
    DebtServiceFrequency,
    SculptedPeriodRow,
    SeasonalSculptingDefaults,
    SeasonalSculptingError,
    SeasonalSculptingResult,
    SeasonalSculptingSpec,
    load_seasonal_sculpting_defaults,
    solve_seasonal_sculpted_debt,
)
from finance.debt.sizing import (  # noqa: F401
    _DSCR_SIZING_MODES,
    _ft_tenor,
    _gearing_hint,
    _maybe_autosolve_dscr,
    _resolve_downside_ratio,
    _solve_gearing_for_dscr,
    resolve_debt_sizing_terms,
    size_debt_with_dual_dscr,
)
from finance.debt.terms import (  # noqa: F401
    PostFeeSizingDefaults,
    _build_cfads_timeline,
    _extract_financing_terms,
    _resolve_construction_periods,
    _resolve_first_operating_period,
    _warn_if_decorative_tranches,
    load_post_fee_sizing_defaults,
    placeholder_construction_schedule,
    placeholder_debt_drawdown_pct,
    resolve_bridge_period_treatment,
    resolve_funded_debt_tranche_rates,
    resolve_size_on_post_fee_cfads,
    resolve_sizing_dscr_basis,
    rows_carry_post_fee_cfads,
)
from finance.debt.tranche_currency import (  # noqa: F401
    TrancheCurrency,
    fx_by_debt_period,
    native_lkr_schedule,
    resolve_tranche_currency,
)
from finance.debt.upfront_fee import (  # noqa: F401
    equity_paid_upfront_fee_usd,
    resolve_upfront_fee_payment,
)

logger = logging.getLogger(__name__)


try:  # pragma: no cover - registration must never break the finance engine
    _register_debt_schema()
except Exception:
    logger.exception("Failed to register debt schema; proceeding without it.")


# EOF
