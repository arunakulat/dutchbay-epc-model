"""Unified opt-in bankability pack emitter (``emit_bankability_pack``, #2659).

Provides a thin, zero-duplicated-math orchestrator that evaluates and seals all
seven canonical 2026 bankability surfaces into a single tamper-evident JSON
receipt (``bankability_pack.json``):

- ``facility_inputs`` — ``finance.debt_v14`` (``recorded_facilities_block``,
  ``reconcile_facility_schedule``)
- ``seasonal_sculpting`` — ``finance.debt_v14`` (``SeasonalSculptingSpec``,
  ``solve_seasonal_sculpted_debt``)
- ``fx_hedging_schedule`` — ``analytics.fx.hedging_schedule``
  (``FxHedgingScheduleSpec``, ``evaluate_fx_hedging_schedule``)
- ``pillar_two_globe`` — ``finance.pillar_two_globe``
  (``PillarTwoGlobeOverlaySpec``, ``PillarTwoAnnualInput``,
  ``evaluate_pillar_two_overlay``)
- ``mrm_pma_register`` — ``analytics.mrm_pma_register`` (``PmaOverrideEntry``,
  ``build_pma_override_register``, ``verify_pma_override_register``)
- ``bankability_readiness`` — ``analytics.bankability_readiness``
  (``build_bankability_readiness_summary``,
  ``verify_bankability_readiness_summary``)
- ``benchmark_qualification`` — ``analytics.benchmark_qualification``
  (``BenchmarkKpiInputs``, ``evaluate_challenger_gate``,
  ``verify_challenger_gate_receipt``)

Default-off and KPI-neutral: importing or running this emitter never modifies
any canonical cashflow, debt, tax, IRR, DSCR, NPV, or covenant calculation.
Every emitted pack preserves ``HOLD_UNION``, ``F5_NON_RELIANCE_NOTICE``, and all
five release/authority flags locked strictly to ``False``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import stat
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.bankability_readiness import (
    BankabilityReadinessError,
    BankabilityReadinessSummary,
    build_bankability_readiness_summary,
    verify_bankability_readiness_summary,
)
from analytics.benchmark_qualification import (
    BenchmarkKpiInputs,
    BenchmarkQualificationError,
    ChallengerGateReceipt,
    evaluate_challenger_gate,
    verify_challenger_gate_receipt,
)
from analytics.fx.hedging_schedule import (
    FxHedgingScheduleError,
    FxHedgingScheduleSpec,
    evaluate_fx_hedging_schedule,
)
from analytics.mrm_pma_register import (
    MrmPmaError,
    PmaOverrideEntry,
    PmaOverrideRegister,
    build_pma_override_register,
    verify_pma_override_register,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256 as compute_config_sha256
from analytics.run_manifest import engine_version as resolve_engine_version
from analytics.yield_consistency import (
    YieldConsistencyError,
    load_strict_json_object,
    write_regular_file_bytes,
)
from app.reports.feasibility_contract_emit import (
    FeasibilityContractEmitError,
    evaluate_feasibility_contract_surfaces,
)
from finance.debt_v14 import (
    SeasonalSculptingError,
    SeasonalSculptingSpec,
    parse_payment_support_block,
    reconcile_facility_schedule,
    reconcile_payment_support_exposure,
    recorded_facilities_block,
    solve_seasonal_sculpted_debt,
)
from finance.event_calendar_v14 import resolve_event_calendar
from finance.period_grid_v14 import PeriodGrid
from finance.pillar_two_globe import (
    PillarTwoAnnualInput,
    PillarTwoGlobeOverlaySpec,
    PillarTwoOverlayError,
    evaluate_pillar_two_overlay,
)
from finance.subperiod_coverage_v14 import COVENANT_USE as SUBPERIOD_COVENANT_USE
from finance.subperiod_coverage_v14 import (
    build_subperiod_coverage,
)

PACK_SCHEMA_ID: Literal["dutchbay.bankability_pack.v1"] = "dutchbay.bankability_pack.v1"
DEFAULT_BANKABILITY_PACK_NAME = "bankability_pack.json"

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_ALLOWED_SECTIONS: frozenset[str] = frozenset(
    {
        "bankability_readiness",
        "benchmark_qualification",
        "facility_inputs",
        "feasibility_contract_surfaces",
        "fx_hedging_schedule",
        "mrm_pma_register",
        "payment_support",
        "pillar_two_globe",
        "seasonal_sculpting",
        "subperiod_coverage",
    }
)
_SUBPERIOD_CONSERVATION_TOL_USD = (
    1e-6  # arch01: annual-to-subperiod cashflow conservation tolerance (USD)
)
_SUBPERIOD_CONSERVATION_REL_TOL = (
    1e-9  # arch01: IEEE-754 relative conservation scaling factor
)
_VALID_SUBPERIOD_RESOLUTIONS: frozenset[str] = frozenset({"quarterly", "annual"})
_BENCHMARK_KPI_KEYS: tuple[str, ...] = (
    "project_irr_pct",
    "equity_irr_pct",
    "project_npv_usd",
    "min_dscr",
    "net_aep_gwh",
)


class BankabilityPackError(ValueError):
    """Raised when bankability pack inputs, target paths, or receipts fail validation."""


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _pack_digest(payload: Mapping[str, Any]) -> str:
    return _canonical_sha256({k: v for k, v in payload.items() if k != "pack_sha256"})


def _to_plain_container(obj: Any) -> Any:
    """Recursively normalize OmegaConf configs, mappings, and sequences to plain containers."""
    omega_cls: Any = None
    try:
        from omegaconf import OmegaConf

        omega_cls = OmegaConf
    except ImportError:  # pragma: no cover - optional dependency guard
        pass

    if omega_cls is not None and omega_cls.is_config(obj):
        resolved = omega_cls.to_container(obj, resolve=True)
        return _to_plain_container(resolved)
    if isinstance(obj, Mapping):
        return {str(k): _to_plain_container(v) for k, v in obj.items()}
    if isinstance(obj, (str, bytes, bytearray, date, datetime)):
        return obj
    if isinstance(obj, Sequence):
        return [_to_plain_container(item) for item in obj]
    return obj


def _require_mapping(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BankabilityPackError(
            f"{label} must be a mapping; got {type(value).__name__}"
        )
    return dict(value)


def _require_strict_bool(value: Any, *, label: str) -> bool:
    if type(value) is not bool:
        raise BankabilityPackError(f"{label} must be a strict bool; got {value!r}")
    return value


def _require_locked_false(value: Any, *, label: str) -> Literal[False]:
    if _require_strict_bool(value, label=label) is not False:
        raise BankabilityPackError(f"{label} must remain strictly False")
    return False


def _require_hex64(value: Any, *, label: str) -> str:
    if type(value) is not str or not _HEX64_RE.fullmatch(value):
        raise BankabilityPackError(f"{label} must be 64-char lowercase hex")
    return value


def _require_positive_finite_float(value: Any, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BankabilityPackError(
            f"{label} must be a finite positive number; got {value!r}"
        )
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise BankabilityPackError(
            f"{label} must be a finite positive number; got {value!r}"
        )
    return number


def _validate_target_file(path: Path, *, label: str) -> Path:
    if not isinstance(path, Path):
        raise BankabilityPackError(f"{label} must be a Path")
    if path.is_symlink():
        raise BankabilityPackError(f"refusing symlinked {label}: {path}")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise BankabilityPackError(f"cannot inspect {label}: {path}") from exc
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise BankabilityPackError(f"{label} must be a regular file: {path}")
    return path


def _validate_output_dir(path: Path) -> Path:
    if path.is_symlink():
        raise BankabilityPackError(f"refusing symlinked output_dir: {path}")
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise BankabilityPackError(f"output_dir must be a regular directory: {path}")
    return path.resolve(strict=True)


def _lookup_block(
    pack: Mapping[str, Any], scenario: Mapping[str, Any], key: str
) -> Any:
    if key in pack and pack[key] is not None:
        return pack[key]
    if key in scenario and scenario[key] is not None:
        return scenario[key]
    return None


def _resolve_lkr_per_usd(pack: Mapping[str, Any], scenario: Mapping[str, Any]) -> float:
    if "lkr_per_usd" in pack and pack["lkr_per_usd"] is not None:
        return _require_positive_finite_float(
            pack["lkr_per_usd"], label="pack_config.lkr_per_usd"
        )
    for fx_key in ("fx", "FX"):
        fx_block = scenario.get(fx_key)
        if (
            isinstance(fx_block, Mapping)
            and fx_block.get("start_lkr_per_usd") is not None
        ):
            return _require_positive_finite_float(
                fx_block["start_lkr_per_usd"],
                label=f"scenario.{fx_key}.start_lkr_per_usd",
            )
    for ft_key in ("Financing_Terms", "financing_terms"):
        ft_block = scenario.get(ft_key)
        if isinstance(ft_block, Mapping) and ft_block.get("lkr_per_usd") is not None:
            return _require_positive_finite_float(
                ft_block["lkr_per_usd"], label=f"scenario.{ft_key}.lkr_per_usd"
            )
    if scenario.get("fx_rate_lkr_per_usd") is not None:
        return _require_positive_finite_float(
            scenario["fx_rate_lkr_per_usd"], label="scenario.fx_rate_lkr_per_usd"
        )
    raise BankabilityPackError(
        "Financing_Terms.facilities requires a positive lkr_per_usd FX rate"
    )


def _extract_benchmark_kpis(
    bm_map: Mapping[str, Any], pipeline_result: Mapping[str, Any] | None
) -> dict[str, Any]:
    if "kpis" in bm_map and bm_map["kpis"] is not None:
        return _require_mapping(bm_map["kpis"], label="benchmark_qualification.kpis")
    if pipeline_result is not None:
        nested = pipeline_result.get("kpis")
        source: Mapping[str, Any] = (
            nested if isinstance(nested, Mapping) else pipeline_result
        )
        extracted = {k: source[k] for k in _BENCHMARK_KPI_KEYS if k in source}
        if len(extracted) == len(_BENCHMARK_KPI_KEYS):
            return extracted
    raise BankabilityPackError(
        "benchmark_qualification requires explicit 'kpis' or a pipeline_result "
        f"carrying all KPI keys: {list(_BENCHMARK_KPI_KEYS)}"
    )


def _extract_annual_cfads(
    block: Mapping[str, Any], pipeline_result: Mapping[str, Any] | None
) -> Sequence[Any]:
    if "annual_cfads" in block and block["annual_cfads"] is not None:
        raw = block["annual_cfads"]
        if isinstance(raw, (str, bytes, bytearray, Mapping)) or not isinstance(
            raw, Sequence
        ):
            raise BankabilityPackError(
                "seasonal_sculpting.annual_cfads must be a sequence of numbers"
            )
        return list(raw)
    if pipeline_result is not None and isinstance(
        pipeline_result.get("annual_rows"), Sequence
    ):
        extracted: list[Any] = []
        for row in pipeline_result["annual_rows"]:
            if isinstance(row, Mapping) and "cfads" in row:
                extracted.append(row["cfads"])
        if extracted:
            return extracted
    raise BankabilityPackError(
        "seasonal_sculpting requires explicit annual_cfads or pipeline annual_rows.cfads"
    )


def _split_spec(
    block: Mapping[str, Any], exclude_keys: frozenset[str]
) -> dict[str, Any]:
    nested = block.get("spec")
    if nested is not None:
        spec_dict = _require_mapping(nested, label="section.spec")
        if "enabled" not in spec_dict and "enabled" in block:
            spec_dict["enabled"] = block["enabled"]
        return spec_dict
    return {k: v for k, v in block.items() if k not in exclude_keys}


def _check_optional_enabled(block: Any, *, label: str) -> bool:
    if block is None:
        return False
    block_map = _require_mapping(block, label=label)
    if "enabled" not in block_map:
        return True
    return _require_strict_bool(block_map["enabled"], label=f"{label}.enabled")


def _check_required_enabled(block: Any, *, label: str) -> Mapping[str, Any] | None:
    if block is None:
        return None
    block_map = _require_mapping(block, label=label)
    if "enabled" not in block_map:
        return None
    if not _require_strict_bool(block_map["enabled"], label=f"{label}.enabled"):
        return None
    return block_map


def _eval_facility_inputs(
    scenario: Mapping[str, Any], pack: Mapping[str, Any]
) -> dict[str, Any] | None:
    try:
        fac_block = recorded_facilities_block(scenario)
    except ValueError as exc:
        raise BankabilityPackError(
            f"invalid Financing_Terms.facilities: {exc}"
        ) from exc
    if fac_block is None:
        return None
    lkr_per_usd = _resolve_lkr_per_usd(pack, scenario)
    try:
        summaries = [
            reconcile_facility_schedule(fac, lkr_per_usd=lkr_per_usd).model_dump(
                mode="json"
            )
            for fac in fac_block.facilities
        ]
    except ValueError as exc:
        raise BankabilityPackError(f"facility reconciliation failed: {exc}") from exc
    return {
        "enabled": fac_block.enabled,
        "used_by_model": False,
        "lkr_per_usd": lkr_per_usd,
        "facility_count": len(summaries),
        "summaries": summaries,
        "authenticated_lender_commitment": False,
        "finance_eligible": False,
    }


def _resolve_optional_annual_debt_service_usd(
    pack: Mapping[str, Any],
    pipeline_result: Mapping[str, Any] | None,
) -> tuple[float | None, str | None]:
    ps_pack = pack.get("payment_support")
    if (
        isinstance(ps_pack, Mapping)
        and ps_pack.get("annual_debt_service_usd") is not None
    ):
        raw_ds = ps_pack["annual_debt_service_usd"]
        ds_val = _require_real_float(
            raw_ds, label="pack_config.payment_support.annual_debt_service_usd"
        )
        if ds_val < 0.0:
            raise BankabilityPackError(
                "pack_config.payment_support.annual_debt_service_usd must be >= 0.0; "
                f"got {raw_ds!r}"
            )
        return ds_val, "pack_config"
    if isinstance(pipeline_result, Mapping):
        debt_res = pipeline_result.get("debt_result")
        if not isinstance(debt_res, Mapping) and isinstance(
            pipeline_result.get("scenario_result"), Mapping
        ):
            debt_res = pipeline_result["scenario_result"].get("debt_result")
        if isinstance(debt_res, Mapping):
            ds_seq = debt_res.get("debt_service_total")
            if not isinstance(ds_seq, (str, bytes, bytearray, Mapping)) and isinstance(
                ds_seq, Sequence
            ):
                positive = [
                    _require_real_float(item, label="debt_result.debt_service_total[]")
                    for item in ds_seq
                    if item is not None
                ]
                operating = [val for val in positive if val > 0.0]
                if operating:
                    return max(operating), "max_scheduled_annual_debt_service_usd"
    return None, None


def _eval_payment_support(
    scenario: Mapping[str, Any],
    pack: Mapping[str, Any],
    pipeline_result: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    try:
        ps_block = parse_payment_support_block(scenario)
    except ValueError as exc:
        raise BankabilityPackError(
            f"invalid Financing_Terms.payment_support: {exc}"
        ) from exc
    if ps_block is None:
        return None
    ds_usd, ds_basis = _resolve_optional_annual_debt_service_usd(pack, pipeline_result)
    exposure: dict[str, Any] | None = None
    if ds_usd is not None and (
        ps_block.coverage_months is not None
        or (
            ps_block.instrument_kind == "none"
            and ps_block.annual_fee_pct is None
            and ps_block.upfront_fee_pct is None
        )
    ):
        try:
            exposure = reconcile_payment_support_exposure(ps_block, ds_usd).model_dump(
                mode="json"
            )
        except ValueError as exc:
            raise BankabilityPackError(
                f"payment_support exposure reconciliation failed: {exc}"
            ) from exc
    return {
        "enabled": ps_block.enabled,
        "used_by_model": False,
        "instrument_kind": ps_block.instrument_kind,
        "issuer_role": ps_block.issuer_role,
        "currency": ps_block.currency,
        "coverage_months": ps_block.coverage_months,
        "annual_fee_pct": ps_block.annual_fee_pct,
        "upfront_fee_pct": ps_block.upfront_fee_pct,
        "evidence_tier": ps_block.evidence_tier,
        "source_reference": ps_block.source_reference,
        "annual_debt_service_basis": ds_basis if exposure is not None else None,
        "exposure_summary": exposure,
        "authenticated_lender_commitment": False,
        "finance_eligible": False,
    }


def _eval_seasonal_sculpting(
    pack: Mapping[str, Any],
    scenario: Mapping[str, Any],
    pipeline_result: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    block = _check_required_enabled(
        _lookup_block(pack, scenario, "seasonal_sculpting"),
        label="seasonal_sculpting",
    )
    if block is None:
        return None
    annual_cfads = _extract_annual_cfads(block, pipeline_result)
    spec_dict = _split_spec(block, frozenset({"annual_cfads", "spec"}))
    try:
        spec = SeasonalSculptingSpec.model_validate(spec_dict)
        out = solve_seasonal_sculpted_debt(annual_cfads, spec)
    except (ValidationError, SeasonalSculptingError, ValueError) as exc:
        raise BankabilityPackError(f"seasonal_sculpting failed: {exc}") from exc
    return out.model_dump(mode="json")


def _eval_fx_hedging(
    pack: Mapping[str, Any], scenario: Mapping[str, Any]
) -> dict[str, Any] | None:
    block = _check_required_enabled(
        _lookup_block(pack, scenario, "fx_hedging"),
        label="fx_hedging",
    )
    if block is None:
        return None
    ds_usd = block.get("debt_service_usd")
    spot_fx = block.get("spot_fx_lkr_per_usd")
    if ds_usd is None or spot_fx is None:
        raise BankabilityPackError(
            "fx_hedging requires debt_service_usd and spot_fx_lkr_per_usd"
        )
    spec_dict = _split_spec(
        block, frozenset({"debt_service_usd", "spot_fx_lkr_per_usd", "spec"})
    )
    try:
        spec = FxHedgingScheduleSpec.model_validate(spec_dict)
        out = evaluate_fx_hedging_schedule(ds_usd, spot_fx, spec)
    except (ValidationError, FxHedgingScheduleError, ValueError) as exc:
        raise BankabilityPackError(f"fx_hedging_schedule failed: {exc}") from exc
    return out.model_dump(mode="json")


def _eval_pillar_two(
    pack: Mapping[str, Any], scenario: Mapping[str, Any]
) -> dict[str, Any] | None:
    block = _check_required_enabled(
        _lookup_block(pack, scenario, "pillar_two"),
        label="pillar_two",
    )
    if block is None:
        return None
    raw_rows = block.get("annual_inputs")
    if isinstance(raw_rows, (str, bytes, bytearray, Mapping)) or not isinstance(
        raw_rows, Sequence
    ):
        raise BankabilityPackError(
            "pillar_two.annual_inputs must be a non-empty sequence of mappings"
        )
    spec_dict = _split_spec(block, frozenset({"annual_inputs", "spec"}))
    try:
        spec = PillarTwoGlobeOverlaySpec.model_validate(spec_dict)
        annual_inputs = [PillarTwoAnnualInput.model_validate(row) for row in raw_rows]
        out = evaluate_pillar_two_overlay(spec, annual_inputs)
    except (ValidationError, PillarTwoOverlayError, ValueError) as exc:
        raise BankabilityPackError(f"pillar_two_globe failed: {exc}") from exc
    return out.model_dump(mode="json")


def _eval_mrm_pma(
    pack: Mapping[str, Any], scenario: Mapping[str, Any]
) -> PmaOverrideRegister | None:
    raw_block = _lookup_block(pack, scenario, "mrm_pma")
    if not _check_optional_enabled(raw_block, label="mrm_pma"):
        return None
    block_map = _require_mapping(raw_block, label="mrm_pma")
    if "as_of_date" not in block_map or block_map["as_of_date"] is None:
        raise BankabilityPackError("mrm_pma requires an explicit as_of_date")
    raw_entries = block_map.get("entries", ())
    if isinstance(raw_entries, (str, bytes, bytearray, Mapping)) or not isinstance(
        raw_entries, Sequence
    ):
        raise BankabilityPackError("mrm_pma.entries must be a sequence")
    try:
        entries = [
            (
                entry
                if isinstance(entry, PmaOverrideEntry)
                else PmaOverrideEntry.model_validate(entry)
            )
            for entry in raw_entries
        ]
        register = build_pma_override_register(
            entries, as_of_date=block_map["as_of_date"]
        )
        return verify_pma_override_register(register)
    except (ValidationError, MrmPmaError, ValueError) as exc:
        raise BankabilityPackError(f"mrm_pma_register failed: {exc}") from exc


def _eval_benchmark_qualification(
    pack: Mapping[str, Any],
    scenario: Mapping[str, Any],
    pipeline_result: Mapping[str, Any] | None,
    *,
    cfg_sha256: str,
    eng_version: str,
    pma_register: PmaOverrideRegister | None,
) -> dict[str, Any] | None:
    raw_block = _lookup_block(pack, scenario, "benchmark_qualification")
    if not _check_optional_enabled(raw_block, label="benchmark_qualification"):
        return None
    bm_map = _require_mapping(raw_block, label="benchmark_qualification")
    kpis_raw = _extract_benchmark_kpis(bm_map, pipeline_result)
    raw_ids = bm_map.get("benchmark_ids", ("closed_form_annuity_project_10y",))
    if isinstance(raw_ids, (str, bytes, bytearray, Mapping)) or not isinstance(
        raw_ids, Sequence
    ):
        raise BankabilityPackError(
            "benchmark_qualification.benchmark_ids must be a sequence of strings"
        )
    try:
        kpis = BenchmarkKpiInputs.model_validate(kpis_raw)
        gate_receipt = evaluate_challenger_gate(
            kpis,
            benchmark_ids=tuple(raw_ids),
            config_sha256=cfg_sha256,
            engine_version=eng_version,
            pma_register=pma_register,
        )
        verified = verify_challenger_gate_receipt(gate_receipt)
    except (ValidationError, BenchmarkQualificationError, ValueError) as exc:
        raise BankabilityPackError(f"benchmark_qualification failed: {exc}") from exc
    return verified.model_dump(mode="json")


def _require_real_float(value: Any, *, label: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise BankabilityPackError(
            f"{label} must be a finite real number; got {value!r}"
        )
    out = float(value)
    if not math.isfinite(out):
        raise BankabilityPackError(
            f"{label} must be a finite real number; got {value!r}"
        )
    return out


def _require_real_int(value: Any, *, label: str) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
        raise BankabilityPackError(f"{label} must be an integer; got {value!r}")
    return int(value)


def _require_year_int(value: Any, *, label: str) -> int:
    num = _require_real_float(value, label=label)
    if not num.is_integer():
        raise BankabilityPackError(f"{label} must be an integer year; got {value!r}")
    return int(round(num))


def _subperiod_tol_usd(reference_abs_scale: float) -> float:
    return max(
        _SUBPERIOD_CONSERVATION_TOL_USD,
        _SUBPERIOD_CONSERVATION_REL_TOL * max(abs(reference_abs_scale), 1.0),
    )


def _eval_subperiod_coverage(
    pack: Mapping[str, Any],
    scenario: Mapping[str, Any],
    pipeline_result: Mapping[str, Any] | None,
    *,
    enabled_override: bool = False,
) -> dict[str, Any] | None:
    if not isinstance(enabled_override, bool):
        raise BankabilityPackError(
            "subperiod_coverage_enabled must be a boolean; " f"got {enabled_override!r}"
        )
    raw_block = _lookup_block(pack, scenario, "subperiod_coverage")
    if enabled_override:
        block_map = (
            _require_mapping(raw_block, label="subperiod_coverage")
            if raw_block is not None
            else {}
        )
    else:
        opt_block = _check_required_enabled(raw_block, label="subperiod_coverage")
        if opt_block is None:
            return None
        block_map = dict(opt_block)

    res_nested = (
        pipeline_result.get("scenario_result")
        if isinstance(pipeline_result, Mapping)
        and isinstance(pipeline_result.get("scenario_result"), Mapping)
        else None
    )
    debt_raw = block_map.get("debt_result")
    if debt_raw is None and pipeline_result is not None:
        debt_raw = pipeline_result.get("debt_result")
    if debt_raw is None and res_nested is not None:
        debt_raw = res_nested.get("debt_result")
    if not isinstance(debt_raw, Mapping):
        raise BankabilityPackError(
            "subperiod_coverage requires a debt_result mapping from the pipeline or config"
        )

    rows_raw = block_map.get("coverage_rows")
    if rows_raw is None and pipeline_result is not None:
        rows_raw = pipeline_result.get("coverage_rows")
    if rows_raw is None and isinstance(debt_raw, Mapping):
        rows_raw = debt_raw.get("coverage_rows")
    if rows_raw is None and pipeline_result is not None:
        rows_raw = pipeline_result.get("annual_rows")
    if rows_raw is None and res_nested is not None:
        rows_raw = res_nested.get("annual_rows")
    if isinstance(rows_raw, (str, bytes, bytearray, Mapping)) or not isinstance(
        rows_raw, Sequence
    ):
        raise BankabilityPackError(
            "subperiod_coverage requires levered coverage_rows matching debt_result"
        )

    raw_resolution = block_map.get("resolution", "quarterly")
    if not isinstance(raw_resolution, str):
        raise BankabilityPackError(
            "subperiod_coverage.resolution must be a string ('quarterly' or 'annual'); "
            f"got {raw_resolution!r}"
        )
    resolution = raw_resolution.strip().lower()
    if resolution not in _VALID_SUBPERIOD_RESOLUTIONS:
        raise BankabilityPackError(
            f"subperiod_coverage.resolution must be 'quarterly' or 'annual'; got {resolution!r}"
        )
    periods_per_year = (
        4  # arch01: calendar quarters per year
        if resolution == "quarterly"
        else 1  # arch01: annual period count per year
    )
    grid = PeriodGrid(resolution=resolution, periods_per_year=periods_per_year)
    cal_cfg: Mapping[str, Any] = (
        {
            "cashflow": {
                "resolution": resolution,
                "event_calendar": block_map["event_calendar"],
            }
        }
        if "event_calendar" in block_map and block_map["event_calendar"] is not None
        else {"cashflow": {"resolution": resolution}}
    )
    try:
        calendar = resolve_event_calendar(dict(cal_cfg), grid)
        if calendar is None:
            raise BankabilityPackError(
                "subperiod_coverage could not resolve an event calendar"
            )
        cov = build_subperiod_coverage(
            rows_raw,
            debt_raw,
            calendar,
            profile=block_map.get("profile"),
        )
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise BankabilityPackError(f"subperiod_coverage failed: {exc}") from exc

    try:
        cfads_by_year: dict[int, float] = {}
        ds_by_year: dict[int, float] = {}
        for idx, p in enumerate(cov.periods):
            if not isinstance(p, Mapping):
                raise BankabilityPackError(
                    f"subperiod_coverage period[{idx}] must be a mapping"
                )
            yr_raw = p.get("year")
            if yr_raw is None:
                raise BankabilityPackError(
                    f"subperiod_coverage period[{idx}] is missing required 'year'"
                )
            yr = _require_year_int(
                yr_raw, label=f"subperiod_coverage.periods[{idx}].year"
            )
            raw_cfads = p.get("cfads_usd")
            cfads_val = (
                0.0
                if raw_cfads is None
                else _require_real_float(
                    raw_cfads, label=f"subperiod_coverage.periods[{idx}].cfads_usd"
                )
            )
            raw_ds = p.get("scheduled_service_usd")
            ds_val = (
                0.0
                if raw_ds is None
                else _require_real_float(
                    raw_ds,
                    label=f"subperiod_coverage.periods[{idx}].scheduled_service_usd",
                )
            )
            cfads_sum = cfads_by_year.get(yr, 0.0) + cfads_val
            ds_sum = ds_by_year.get(yr, 0.0) + ds_val
            if not math.isfinite(cfads_sum) or not math.isfinite(ds_sum):
                raise BankabilityPackError(
                    f"subperiod_coverage accumulated non-finite totals for year {yr}"
                )
            cfads_by_year[yr] = cfads_sum
            ds_by_year[yr] = ds_sum

        period_map_raw = debt_raw.get("annual_row_debt_period_map")
        if (
            isinstance(period_map_raw, (str, bytes, bytearray, Mapping))
            or not isinstance(period_map_raw, Sequence)
            or not period_map_raw
        ):
            raise BankabilityPackError(
                "subperiod_coverage requires a non-empty annual_row_debt_period_map"
            )
        service_total_raw = debt_raw.get("debt_service_total")
        if service_total_raw is None:
            service_total: list[Any] = []
        elif isinstance(
            service_total_raw, (str, bytes, bytearray, Mapping)
        ) or not isinstance(service_total_raw, Sequence):
            raise BankabilityPackError(
                "subperiod_coverage debt_service_total must be a sequence"
            )
        else:
            service_total = list(service_total_raw)

        bridge_period = debt_raw.get("bridge_debt_period")
        covered_years: set[int] = set()
        mapped_periods: set[int] = set()
        max_cfads_err = 0.0
        max_ds_err = 0.0
        for map_idx, entry in enumerate(period_map_raw):
            if not isinstance(entry, Mapping):
                raise BankabilityPackError(
                    f"annual_row_debt_period_map[{map_idx}] must be a mapping"
                )
            row_idx = _require_real_int(
                entry.get("annual_row_index"),
                label=f"annual_row_debt_period_map[{map_idx}].annual_row_index",
            )
            if not (0 <= row_idx < len(rows_raw)):
                raise BankabilityPackError(
                    f"annual_row_debt_period_map[{map_idx}].annual_row_index={row_idx} "
                    f"is out of bounds for coverage_rows length {len(rows_raw)}"
                )
            row = rows_raw[row_idx]
            if not isinstance(row, Mapping):
                raise BankabilityPackError(
                    f"coverage_rows[{row_idx}] must be a mapping"
                )
            row_yr_raw = row.get("year", row_idx + 1)
            if row_yr_raw is None:
                raise BankabilityPackError(
                    f"coverage_rows[{row_idx}].year must not be None"
                )
            yr = _require_year_int(row_yr_raw, label=f"coverage_rows[{row_idx}].year")
            if yr not in cfads_by_year:
                raise BankabilityPackError(
                    f"subperiod_coverage is missing sub-period records for year {yr}"
                )
            covered_years.add(yr)
            want_cfads = _require_real_float(
                entry.get("cfads_usd"),
                label=f"annual_row_debt_period_map[{map_idx}].cfads_usd",
            )
            cfads_err = abs(cfads_by_year[yr] - want_cfads)
            cfads_tol = _subperiod_tol_usd(want_cfads)
            if not math.isfinite(cfads_err) or cfads_err >= cfads_tol:
                raise BankabilityPackError(
                    f"subperiod_coverage annual CFADS conservation failed for year {yr} "
                    f"(err={cfads_err:.3e}, tol={cfads_tol:.3e})"
                )
            max_cfads_err = max(max_cfads_err, cfads_err)

            debt_period = _require_real_int(
                entry.get("debt_period"),
                label=f"annual_row_debt_period_map[{map_idx}].debt_period",
            )
            if not 0 <= debt_period < len(service_total):
                raise BankabilityPackError(
                    f"annual_row_debt_period_map[{map_idx}].debt_period={debt_period} is "
                    f"outside debt_service_total (length {len(service_total)}), so its "
                    "debt service cannot be checked"
                )
            # The bridge comes before the first operating year and belongs to no row.
            if debt_period in mapped_periods or debt_period == bridge_period:
                raise BankabilityPackError(
                    f"annual_row_debt_period_map[{map_idx}].debt_period={debt_period} "
                    "belongs to another year or to the bridge, so this year's debt "
                    "service cannot be checked"
                )
            mapped_periods.add(debt_period)
            raw_want_ds = service_total[debt_period]
            want_ds = (
                0.0
                if raw_want_ds is None
                else _require_real_float(
                    raw_want_ds, label=f"debt_service_total[{debt_period}]"
                )
            )
            ds_err = abs(ds_by_year[yr] - want_ds)
            ds_tol = _subperiod_tol_usd(want_ds)
            if not math.isfinite(ds_err) or ds_err >= ds_tol:
                raise BankabilityPackError(
                    "subperiod_coverage annual debt-service conservation failed "
                    f"for year {yr} (err={ds_err:.3e}, tol={ds_tol:.3e})"
                )
            max_ds_err = max(max_ds_err, ds_err)

        unchecked = [
            period
            for period, service in enumerate(service_total)
            if service and period not in mapped_periods and period != bridge_period
        ]
        if unchecked:
            raise BankabilityPackError(
                "subperiod_coverage annual_row_debt_period_map leaves out debt "
                f"period(s) {unchecked}, which have debt service"
            )

        uncovered = sorted(set(cfads_by_year) - covered_years)
        if uncovered:
            raise BankabilityPackError(
                "subperiod_coverage annual_row_debt_period_map does not cover "
                f"period year(s): {uncovered}"
            )
    except BankabilityPackError:
        raise
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise BankabilityPackError(
            f"subperiod_coverage conservation check failed: {exc}"
        ) from exc

    assumptions_dict = dict(cov.assumptions)
    warnings = [SUBPERIOD_COVENANT_USE]
    for kind in sorted(assumptions_dict):
        warnings.append(f"assumed_dates:{kind}: {assumptions_dict[kind]}")
    return {
        "covenant_use": cov.covenant_use,
        "replaces_annual_min_dscr": False,
        "resolution": grid.resolution,
        "periods_per_year": grid.periods_per_year,
        "period_count": len(cov.periods),
        "min_subperiod_dscr": cov.min_subperiod_dscr,
        "assumptions": assumptions_dict,
        "warnings": warnings,
        "max_cfads_conservation_err_usd": max_cfads_err,
        "max_debt_service_conservation_err_usd": max_ds_err,
        "periods": [dict(p) for p in cov.periods],
    }


class BankabilityPackReceipt(BaseModel):
    """Tamper-evident sealed receipt bundling evaluated 2026 bankability surfaces."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.bankability_pack.v1"] = PACK_SCHEMA_ID
    scenario_name: str
    config_sha256: str
    engine_version: str
    included_sections: tuple[str, ...]
    sections: dict[str, dict[str, Any]]
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    report_go: Literal[False] = False
    board_release_ready: Literal[False] = False
    release_authorized: Literal[False] = False
    external_certification_granted: Literal[False] = False
    finance_eligible: Literal[False] = False
    pack_sha256: str

    @field_validator("scenario_name", "engine_version", mode="before")
    @classmethod
    def _validate_non_empty_text(cls, value: Any, info: Any) -> str:
        if type(value) is not str or not value.strip():
            raise ValueError(f"{info.field_name} must be a non-empty string")
        return value.strip()

    @field_validator("config_sha256", "pack_sha256", mode="before")
    @classmethod
    def _validate_hex64_field(cls, value: Any, info: Any) -> str:
        if type(value) is not str or not _HEX64_RE.fullmatch(value):
            raise ValueError(f"{info.field_name} must be 64-char lowercase hex")
        return value

    @field_validator(
        "report_go",
        "board_release_ready",
        "release_authorized",
        "external_certification_granted",
        "finance_eligible",
        mode="before",
    )
    @classmethod
    def _validate_locked_false_field(cls, value: Any, info: Any) -> Literal[False]:
        return _require_locked_false(value, label=str(info.field_name))

    @model_validator(mode="after")
    def _validate_sections_alignment(self) -> BankabilityPackReceipt:
        if len(self.included_sections) != len(set(self.included_sections)):
            raise ValueError("included_sections must not contain duplicates")
        expected = tuple(sorted(self.sections.keys()))
        if self.included_sections != expected:
            raise ValueError(
                "included_sections must equal sorted keys of sections "
                f"({expected!r}), got {self.included_sections!r}"
            )
        unknown = sorted(set(self.included_sections) - _ALLOWED_SECTIONS)
        if unknown:
            raise ValueError(f"unknown bankability pack section(s): {unknown}")
        return self


def build_bankability_pack(
    *,
    scenario_config: Mapping[str, Any],
    pack_config: Mapping[str, Any] | None = None,
    pipeline_result: Mapping[str, Any] | None = None,
    config_sha256_hex: str | None = None,
    engine_ver: str | None = None,
    subperiod_coverage_enabled: bool = False,
) -> BankabilityPackReceipt:
    """Build and SHA-256 seal a ``BankabilityPackReceipt`` across active surfaces."""
    if not isinstance(subperiod_coverage_enabled, bool):
        raise BankabilityPackError(
            "subperiod_coverage_enabled must be a boolean; "
            f"got {subperiod_coverage_enabled!r}"
        )
    scenario = _require_mapping(
        _to_plain_container(scenario_config), label="scenario_config"
    )
    raw_scenario_pack = scenario.get("bankability_pack")
    if raw_scenario_pack is not None:
        base_pack = _require_mapping(
            _to_plain_container(raw_scenario_pack),
            label="scenario.bankability_pack",
        )
    else:
        base_pack = {}
    if pack_config is not None:
        overlay_pack = _require_mapping(
            _to_plain_container(pack_config), label="pack_config"
        )
        pack = {**base_pack, **overlay_pack}
    else:
        pack = base_pack

    res: dict[str, Any] | None = None
    if pipeline_result is not None:
        res = _require_mapping(
            _to_plain_container(pipeline_result), label="pipeline_result"
        )

    raw_name = scenario.get("scenario_name")
    if (not isinstance(raw_name, str) or not raw_name.strip()) and isinstance(
        scenario.get("project"), Mapping
    ):
        raw_name = scenario["project"].get("name")
    if (not isinstance(raw_name, str) or not raw_name.strip()) and res is not None:
        raw_name = res.get("scenario_name")
        if (not isinstance(raw_name, str) or not raw_name.strip()) and isinstance(
            res.get("kpis"), Mapping
        ):
            raw_name = res["kpis"].get("scenario_name")
    scenario_name = (
        raw_name.strip()
        if isinstance(raw_name, str) and raw_name.strip()
        else "unnamed_scenario"
    )

    manifest = res.get("run_manifest") if res is not None else None
    if config_sha256_hex is not None:
        cfg_digest = _require_hex64(config_sha256_hex, label="config_sha256_hex")
    elif isinstance(manifest, Mapping) and "config_sha256" in manifest:
        if manifest["config_sha256"] is None:
            cfg_digest = compute_config_sha256(scenario)
        else:
            cfg_digest = _require_hex64(
                manifest["config_sha256"], label="run_manifest.config_sha256"
            )
    else:
        cfg_digest = compute_config_sha256(scenario)

    if engine_ver is not None:
        if type(engine_ver) is not str or not engine_ver.strip():
            raise BankabilityPackError("engine_ver must be a non-empty string")
        eng_version = engine_ver.strip()
    elif (
        isinstance(manifest, Mapping)
        and isinstance(manifest.get("engine_version"), str)
        and manifest["engine_version"].strip()
    ):
        eng_version = manifest["engine_version"].strip()
    else:
        eng_version = resolve_engine_version()

    sections: dict[str, dict[str, Any]] = {}

    fac_out = _eval_facility_inputs(scenario, pack)
    if fac_out is not None:
        sections["facility_inputs"] = fac_out

    ps_out = _eval_payment_support(scenario, pack, res)
    if ps_out is not None:
        sections["payment_support"] = ps_out

    sculpt_out = _eval_seasonal_sculpting(pack, scenario, res)
    if sculpt_out is not None:
        sections["seasonal_sculpting"] = sculpt_out

    hedge_out = _eval_fx_hedging(pack, scenario)
    if hedge_out is not None:
        sections["fx_hedging_schedule"] = hedge_out

    p2_out = _eval_pillar_two(pack, scenario)
    if p2_out is not None:
        sections["pillar_two_globe"] = p2_out

    verified_pma = _eval_mrm_pma(pack, scenario)
    if verified_pma is not None:
        sections["mrm_pma_register"] = verified_pma.model_dump(mode="json")

    try:
        readiness = verify_bankability_readiness_summary(
            build_bankability_readiness_summary(
                pma_register=verified_pma, scenario=scenario
            )
        )
    except (BankabilityReadinessError, ValueError) as exc:
        raise BankabilityPackError(f"bankability_readiness failed: {exc}") from exc
    _require_programme_holds(readiness)
    sections["bankability_readiness"] = readiness.model_dump(mode="json")

    bm_out = _eval_benchmark_qualification(
        pack,
        scenario,
        res,
        cfg_sha256=cfg_digest,
        eng_version=eng_version,
        pma_register=verified_pma,
    )
    if bm_out is not None:
        sections["benchmark_qualification"] = bm_out

    subperiod_out = _eval_subperiod_coverage(
        pack,
        scenario,
        res,
        enabled_override=subperiod_coverage_enabled,
    )
    if subperiod_out is not None:
        sections["subperiod_coverage"] = subperiod_out

    raw_fc = _lookup_block(pack, scenario, "feasibility_contract_surfaces")
    if raw_fc is not None:
        try:
            fc_out = evaluate_feasibility_contract_surfaces(raw_fc)
        except (FeasibilityContractEmitError, ValueError, TypeError) as exc:
            raise BankabilityPackError(
                f"feasibility_contract_surfaces failed: {exc}"
            ) from exc
        if fc_out is not None:
            sections["feasibility_contract_surfaces"] = fc_out

    included = tuple(sorted(sections.keys()))
    unsigned: dict[str, Any] = {
        "schema_id": PACK_SCHEMA_ID,
        "scenario_name": scenario_name,
        "config_sha256": cfg_digest,
        "engine_version": eng_version,
        "included_sections": list(included),
        "sections": sections,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "report_go": False,
        "board_release_ready": False,
        "release_authorized": False,
        "external_certification_granted": False,
        "finance_eligible": False,
    }
    digest = _canonical_sha256(unsigned)
    return BankabilityPackReceipt(
        scenario_name=scenario_name,
        config_sha256=cfg_digest,
        engine_version=eng_version,
        included_sections=included,
        sections=sections,
        pack_sha256=digest,
    )


def emit_bankability_pack(
    *,
    scenario_config: Mapping[str, Any],
    output_path: Path,
    pack_config: Mapping[str, Any] | None = None,
    pipeline_result: Mapping[str, Any] | None = None,
    config_sha256_hex: str | None = None,
    engine_ver: str | None = None,
    subperiod_coverage_enabled: bool = False,
) -> BankabilityPackReceipt:
    """Build and atomically write ``bankability_pack.json`` to a regular non-symlink path."""
    target = _validate_target_file(output_path, label="bankability pack path")
    out_dir = _validate_output_dir(target.parent)
    target = _validate_target_file(out_dir / target.name, label="bankability pack path")

    receipt = build_bankability_pack(
        scenario_config=scenario_config,
        pack_config=pack_config,
        pipeline_result=pipeline_result,
        config_sha256_hex=config_sha256_hex,
        engine_ver=engine_ver,
        subperiod_coverage_enabled=subperiod_coverage_enabled,
    )
    payload = (
        json.dumps(
            receipt.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    try:
        write_regular_file_bytes(target, payload, label="bankability pack")
    except YieldConsistencyError as exc:
        raise BankabilityPackError(f"failed to write bankability pack: {exc}") from exc
    return receipt


def emit_bankability_pack_from_pipeline(
    result: Mapping[str, Any],
    effective_config: Mapping[str, Any],
    output_path: Path,
    *,
    pack_config: Mapping[str, Any] | None = None,
) -> tuple[Path, BankabilityPackReceipt]:
    """Emit ``bankability_pack.json`` from a completed pipeline result mapping."""
    if not isinstance(result, Mapping):
        raise BankabilityPackError("pipeline result must be a mapping")
    if not isinstance(effective_config, Mapping):
        raise BankabilityPackError("effective_config must be a mapping")
    target = _validate_target_file(output_path, label="bankability pack path")
    out_dir = _validate_output_dir(target.parent)
    resolved_target = _validate_target_file(
        out_dir / target.name, label="bankability pack path"
    )
    receipt = emit_bankability_pack(
        scenario_config=effective_config,
        output_path=resolved_target,
        pack_config=pack_config,
        pipeline_result=result,
    )
    return resolved_target, receipt


def _require_programme_holds(readiness: BankabilityReadinessSummary) -> None:
    """Refuse a readiness section whose governance profile drops a hold of the programme.

    A scenario chooses its own profile. ``global_scenario_default`` carries none of the
    programme's holds, so it is for screening and never for this lender pack (#2698 item 1).
    """
    missing = [token for token in HOLD_UNION if token not in readiness.hold_union]
    if missing or readiness.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise BankabilityPackError(
            f"governance profile {readiness.governance_profile_id!r} does not carry the "
            f"programme's holds and notice (missing: {', '.join(missing) or 'the notice'}); "
            "the bankability pack needs a profile that does"
        )


def _verify_nested_sections(sections: Mapping[str, dict[str, Any]]) -> None:
    """Verify nested sealed receipts and cross-section linkage invariants."""
    if "bankability_readiness" not in sections:
        raise BankabilityPackError(
            "bankability pack must include 'bankability_readiness' section"
        )
    try:
        readiness = verify_bankability_readiness_summary(
            BankabilityReadinessSummary.model_validate(
                sections["bankability_readiness"]
            )
        )
    except (ValidationError, BankabilityReadinessError, ValueError) as exc:
        raise BankabilityPackError(
            f"nested bankability_readiness failed verification: {exc}"
        ) from exc
    _require_programme_holds(readiness)

    verified_pma: PmaOverrideRegister | None = None
    if "mrm_pma_register" in sections:
        try:
            verified_pma = verify_pma_override_register(
                PmaOverrideRegister.model_validate(sections["mrm_pma_register"])
            )
        except (ValidationError, MrmPmaError, ValueError) as exc:
            raise BankabilityPackError(
                f"nested mrm_pma_register failed verification: {exc}"
            ) from exc

    verified_bm: ChallengerGateReceipt | None = None
    if "benchmark_qualification" in sections:
        try:
            verified_bm = verify_challenger_gate_receipt(
                ChallengerGateReceipt.model_validate(
                    sections["benchmark_qualification"]
                )
            )
        except (ValidationError, BenchmarkQualificationError, ValueError) as exc:
            raise BankabilityPackError(
                f"nested benchmark_qualification failed verification: {exc}"
            ) from exc

    if verified_pma is not None:
        if (
            readiness.pma_state is None
            or readiness.pma_state.guard_sha256 != verified_pma.register_sha256
        ):
            raise BankabilityPackError(
                "bankability_readiness.pma_state digest mismatch with mrm_pma_register"
            )
        if verified_bm is not None and (
            verified_bm.pma_register_sha256 != verified_pma.register_sha256
            or verified_bm.pma_blocking_count != len(verified_pma.blocking_pma_ids)
        ):
            raise BankabilityPackError(
                "benchmark_qualification PMA binding mismatch with mrm_pma_register"
            )
    else:
        if readiness.pma_state is not None:
            raise BankabilityPackError(
                "bankability_readiness.pma_state must be None without mrm_pma_register"
            )
        if verified_bm is not None and verified_bm.pma_register_sha256 is not None:
            raise BankabilityPackError(
                "benchmark_qualification.pma_register_sha256 must be None without mrm_pma_register"
            )

    if "facility_inputs" in sections:
        fac = sections["facility_inputs"]
        if (
            fac.get("authenticated_lender_commitment") is not False
            or fac.get("finance_eligible") is not False
            or fac.get("used_by_model", False) is not False
        ):
            raise BankabilityPackError(
                "facility_inputs must keep authenticated_lender_commitment=False, "
                "finance_eligible=False and used_by_model=False"
            )
    if "payment_support" in sections:
        ps = sections["payment_support"]
        if (
            ps.get("enabled") is not False
            or ps.get("authenticated_lender_commitment") is not False
            or ps.get("finance_eligible") is not False
            or ps.get("used_by_model", False) is not False
        ):
            raise BankabilityPackError(
                "payment_support must keep enabled=False, "
                "authenticated_lender_commitment=False, "
                "finance_eligible=False and used_by_model=False"
            )
    if "feasibility_contract_surfaces" in sections:
        fc = sections["feasibility_contract_surfaces"]
        expected_holds = list(HOLD_UNION)
        if (
            fc.get("report_go") is not False
            or fc.get("board_release_ready") is not False
            or fc.get("release_authorized") is not False
            or fc.get("allow_production_index_write") is not False
            or fc.get("ocria_commercial_licence_gated") is not True
            or fc.get("hold_union") != expected_holds
        ):
            raise BankabilityPackError(
                "feasibility_contract_surfaces must preserve report_go=False, "
                "board_release_ready=False, release_authorized=False, "
                "allow_production_index_write=False, ocria_commercial_licence_gated=True, "
                "and canonical hold_union"
            )
        for sub_name in ("dolphin_3c3d", "editorial_knowledge", "liteparse_shadow"):
            sub_fc = fc.get(sub_name)
            if not isinstance(sub_fc, Mapping):
                raise BankabilityPackError(
                    f"feasibility_contract_surfaces.{sub_name} must be a mapping"
                )
            if (
                sub_fc.get("report_go") is not False
                or sub_fc.get("board_release_ready") is not False
                or sub_fc.get("release_authorized") is not False
                or sub_fc.get("hold_union") != expected_holds
            ):
                raise BankabilityPackError(
                    f"feasibility_contract_surfaces.{sub_name} must preserve "
                    "report_go=False, board_release_ready=False, "
                    "release_authorized=False, and canonical hold_union"
                )
        ek_fc = fc["editorial_knowledge"]
        if ek_fc.get("report_writer_go") is not False:
            raise BankabilityPackError(
                "feasibility_contract_surfaces.editorial_knowledge must preserve "
                "report_writer_go=False"
            )
        lp_fc = fc["liteparse_shadow"]
        if (
            lp_fc.get("allow_production_index_write") is not False
            or lp_fc.get("ocria_commercial_licence_gated") is not True
        ):
            raise BankabilityPackError(
                "feasibility_contract_surfaces.liteparse_shadow must preserve "
                "allow_production_index_write=False and "
                "ocria_commercial_licence_gated=True"
            )
    if "subperiod_coverage" in sections:
        sub = sections["subperiod_coverage"]
        if (
            sub.get("covenant_use") != SUBPERIOD_COVENANT_USE
            or sub.get("replaces_annual_min_dscr") is not False
        ):
            raise BankabilityPackError(
                "subperiod_coverage must preserve non-covenant COVENANT_USE "
                "and replaces_annual_min_dscr=False"
            )
        resolution = sub.get("resolution")
        if (
            type(resolution) is not str
            or resolution not in _VALID_SUBPERIOD_RESOLUTIONS
        ):
            raise BankabilityPackError(
                "subperiod_coverage.resolution must be 'quarterly' or 'annual'; "
                f"got {resolution!r}"
            )
        periods = sub.get("periods")
        if not isinstance(periods, list):
            raise BankabilityPackError("subperiod_coverage.periods must be a list")
        period_count = sub.get("period_count")
        if (
            isinstance(period_count, (bool, np.bool_))
            or type(period_count) is not int
            or period_count != len(periods)
        ):
            raise BankabilityPackError(
                "subperiod_coverage.period_count must equal len(periods)"
            )
        cfads_scale = 1.0
        ds_scale = 1.0
        for p in periods:
            if not isinstance(p, Mapping):
                continue
            raw_c = p.get("cfads_usd")
            if (
                not isinstance(raw_c, (bool, np.bool_))
                and isinstance(raw_c, (int, float, np.integer, np.floating))
                and math.isfinite(float(raw_c))
            ):
                cfads_scale += abs(float(raw_c))
            raw_d = p.get("scheduled_service_usd")
            if (
                not isinstance(raw_d, (bool, np.bool_))
                and isinstance(raw_d, (int, float, np.integer, np.floating))
                and math.isfinite(float(raw_d))
            ):
                ds_scale += abs(float(raw_d))
        for err_key, scale in (
            ("max_cfads_conservation_err_usd", cfads_scale),
            ("max_debt_service_conservation_err_usd", ds_scale),
        ):
            err_val = _require_real_float(
                sub.get(err_key), label=f"subperiod_coverage.{err_key}"
            )
            tol = _subperiod_tol_usd(scale)
            if err_val < 0.0 or err_val >= tol:
                raise BankabilityPackError(
                    f"subperiod_coverage.{err_key}={err_val!r} is out of bounds "
                    f"[0, {tol:.3e})"
                )


def verify_bankability_pack_receipt(
    receipt_or_path: BankabilityPackReceipt | Mapping[str, Any] | Path,
) -> BankabilityPackReceipt:
    """Verify schema, HOLD union, non-reliance notice, authority flags, nested receipts, and SHA-256."""
    if isinstance(receipt_or_path, Path):
        try:
            raw_obj, _ = load_strict_json_object(
                receipt_or_path, label="bankability pack receipt"
            )
        except YieldConsistencyError as exc:
            raise BankabilityPackError(
                f"cannot read valid bankability pack JSON: {exc}"
            ) from exc
        raw: Any = raw_obj
    elif isinstance(receipt_or_path, BankabilityPackReceipt):
        raw = receipt_or_path.model_dump(mode="json")
    elif isinstance(receipt_or_path, Mapping):
        raw = _to_plain_container(receipt_or_path)
    else:
        raise BankabilityPackError(
            "receipt_or_path must be a BankabilityPackReceipt, mapping, or Path"
        )

    try:
        receipt = BankabilityPackReceipt.model_validate(raw)
    except (ValidationError, ValueError) as exc:
        raise BankabilityPackError(f"invalid bankability pack receipt: {exc}") from exc

    if receipt.hold_union != HOLD_UNION:
        raise BankabilityPackError(
            "bankability pack hold_union does not match canonical HOLD_UNION"
        )
    if receipt.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise BankabilityPackError(
            "bankability pack non_reliance_notice does not match F5_NON_RELIANCE_NOTICE"
        )
    if any(
        (
            receipt.report_go,
            receipt.board_release_ready,
            receipt.release_authorized,
            receipt.external_certification_granted,
            receipt.finance_eligible,
        )
    ):
        raise BankabilityPackError("all release/authority flags must remain False")
    _verify_nested_sections(receipt.sections)
    expected_digest = _pack_digest(receipt.model_dump(mode="json"))
    if not hmac.compare_digest(receipt.pack_sha256, expected_digest):
        raise BankabilityPackError("pack_sha256 mismatch")
    return receipt


__all__ = [
    "DEFAULT_BANKABILITY_PACK_NAME",
    "PACK_SCHEMA_ID",
    "BankabilityPackError",
    "BankabilityPackReceipt",
    "build_bankability_pack",
    "emit_bankability_pack",
    "emit_bankability_pack_from_pipeline",
    "verify_bankability_pack_receipt",
]
