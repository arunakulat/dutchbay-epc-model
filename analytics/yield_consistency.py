"""Typed cross-technology yield-consistency certificate (#2631).

Reuses the repository's canonical AEP reconciliation, source-provenance,
production, unit-normalization, and run-identity primitives without duplicating
formula paths or modifying any finance output. Produces a tamper-evident,
config-first certificate preserving the active HOLD union and non-reliance
notice.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.aep_provenance import (
    AepProvenanceError,
    enforce_aep_provenance,
    resolve_provenance_policy,
)
from analytics.aep_reconciliation import (
    default_tolerance_pct,
    resolve_billed_capacity_and_factor,
    resolve_tolerance_pct,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256, engine_version

_GWH_PER_MW_AT_CF1: float = 8.760  # arch01: 8760 h/yr divided by 1000 kWh/GWh
_PCT_SCALE: float = 100.0  # arch01: decimal fraction to percentage scaling
_KWH_PER_GWH: float = 1e6  # arch01: SI kWh to GWh unit conversion
_CONSERVATION_ABS_TOL_GWH: float = 1e-6  # arch01: floating-point rounding guard
_THERMO_MAX_RTE: float = 1.0  # arch01: lossless thermodynamic upper bound
_MAX_REF_BYTES: int = 16 * 1024 * 1024  # arch01: bounded single-fd reference cap
_READ_CHUNK_BYTES: int = 65536  # arch01: POSIX os.read chunk buffer size
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

TechName = Literal["wind", "solar", "bess", "hybrid_portfolio"]
CheckStatus = Literal["VERIFIED", "SKIPPED_NO_REFERENCE", "FAILED"]
ProvenanceStatus = Literal["VERIFIED", "SKIPPED", "FAILED"]


class YieldConsistencyError(ValueError):
    """Raised when yield-consistency inputs, references, or certificates fail validation."""


def _is_finite_real(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _require_finite_float(value: Any, label: str) -> float:
    if not _is_finite_real(value):
        raise YieldConsistencyError(f"{label} must be a finite non-boolean number")
    return float(value)


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise YieldConsistencyError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out


def _reject_nonfinite_json(token: str) -> Any:
    raise YieldConsistencyError(f"non-finite JSON constant: {token}")


def read_regular_file_bytes(
    path: Path, *, label: str = "reference"
) -> tuple[bytes, str]:
    """Read a regular non-symlink file once via a bounded single fd and return bytes + SHA-256."""
    if not isinstance(path, Path):
        raise YieldConsistencyError(f"{label} path must be a Path")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise YieldConsistencyError(f"{label} must be a regular file: {path}")
        if info.st_size > _MAX_REF_BYTES:
            raise YieldConsistencyError(f"{label} exceeds byte limit: {path}")
        buf = bytearray()
        while len(buf) <= _MAX_REF_BYTES:
            chunk = os.read(fd, min(_READ_CHUNK_BYTES, _MAX_REF_BYTES + 1 - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) > _MAX_REF_BYTES:
            raise YieldConsistencyError(f"{label} exceeds byte limit: {path}")
        raw = bytes(buf)
        return raw, hashlib.sha256(raw).hexdigest()
    except OSError as exc:
        raise YieldConsistencyError(
            f"cannot read regular non-symlink {label}: {path}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


def _load_json_reference(path: Path, *, label: str) -> tuple[dict[str, Any], str]:
    raw, digest = read_regular_file_bytes(path, label=label)
    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_json_pairs,
            parse_constant=_reject_nonfinite_json,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise YieldConsistencyError(f"{label} is not valid JSON: {path}") from exc
    if not isinstance(data, dict):
        raise YieldConsistencyError(f"{label} JSON root must be an object: {path}")
    return data, digest


def _resolve_ref_path(raw_path: str, config_path: str | Path | None) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute() or candidate.exists() or candidate.is_symlink():
        return candidate
    if config_path is not None:
        rel = Path(config_path).resolve().parent / candidate
        if rel.exists() or rel.is_symlink():
            return rel
    return candidate


def _relative_delta_pct(billed: float, ref: float) -> float:
    if billed == 0.0 and ref == 0.0:
        return 0.0
    return abs(billed - ref) / ref * _PCT_SCALE


def _canonical_cert_sha256(payload: Mapping[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "certificate_sha256"}
    raw = json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class TechYieldCheck(BaseModel):
    """Per-technology or portfolio yield-consistency verification entry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    technology: TechName
    billed_year1_gwh: float
    reference_net_aep_gwh: float | None = None
    reference_source_locator: StrictStr | None = None
    reference_sha256: StrictStr | None = None
    relative_delta_pct: float | None = None
    tolerance_pct: float
    audited_tolerance_override: StrictBool
    status: CheckStatus
    detail: StrictStr | None = None

    @field_validator(
        "billed_year1_gwh",
        "reference_net_aep_gwh",
        "relative_delta_pct",
        "tolerance_pct",
        mode="before",
    )
    @classmethod
    def _validate_finite_numbers(cls, value: Any) -> Any:
        if value is None:
            return None
        if not _is_finite_real(value):
            raise ValueError("must be a finite non-boolean number")
        return float(value)

    @field_validator("reference_sha256")
    @classmethod
    def _validate_sha256(cls, value: str | None) -> str | None:
        if value is not None and not _HEX64_RE.fullmatch(value):
            raise ValueError("reference_sha256 must be 64 lowercase hex characters")
        return value

    @model_validator(mode="after")
    def _validate_bounds(self) -> TechYieldCheck:
        if self.billed_year1_gwh < 0.0:
            raise ValueError("billed_year1_gwh must be non-negative")
        if self.tolerance_pct < 0.0:
            raise ValueError("tolerance_pct must be non-negative")
        if self.reference_net_aep_gwh is not None:
            if self.technology == "bess":
                if self.reference_net_aep_gwh < 0.0:
                    raise ValueError("bess reference_net_aep_gwh must be non-negative")
            elif self.reference_net_aep_gwh <= 0.0:
                raise ValueError("generation reference_net_aep_gwh must be positive")
        return self


class YieldConsistencyCertificate(BaseModel):
    """Tamper-evident cross-technology yield-consistency certificate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.yield_consistency_certificate.v1"] = (
        "dutchbay.yield_consistency_certificate.v1"
    )
    config_sha256: StrictStr
    engine_version: StrictStr
    checks: tuple[TechYieldCheck, ...] = Field(min_length=1)
    overall_status: CheckStatus
    provenance_status: ProvenanceStatus
    certificate_sha256: StrictStr
    hold_union: tuple[StrictStr, ...] = HOLD_UNION
    non_reliance_notice: StrictStr = F5_NON_RELIANCE_NOTICE
    release_authorized: Literal[False] = False

    @field_validator("config_sha256", "certificate_sha256")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError("digest must be 64 lowercase hex characters")
        return value


def _extract_wind_export_aep(data: Mapping[str, Any]) -> float | None:
    for key in ("net_site_aep_gwh", "net_aep_p50_gwh", "net_aep_gwh"):
        if key in data and data[key] is not None:
            return _require_finite_float(data[key], key)
    return None


def _extract_solar_export_aep(data: Mapping[str, Any]) -> float | None:
    from finance.cashflow_v14_utils import pct_to_decimal

    for key in ("net_aep_gwh", "aep_gwh", "net_site_aep_gwh"):
        if key in data and data[key] is not None:
            return _require_finite_float(data[key], key)
    cap = data.get("capacity_mw")
    cf = data.get("capacity_factor")
    if cap is not None and cf is not None:
        cap_f = _require_finite_float(cap, "solar_export.capacity_mw")
        cf_f = pct_to_decimal(_require_finite_float(cf, "solar_export.capacity_factor"))
        if cf_f is not None:
            return cap_f * cf_f * _GWH_PER_MW_AT_CF1
    return None


def _resolve_gen_tech_blocks(
    config: Mapping[str, Any],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    from finance.tech_types import is_generation_type, is_storage_type

    gen = config.get("generation")
    techs = gen.get("technologies") if isinstance(gen, Mapping) else None
    if not isinstance(techs, Mapping):
        return {}, {}
    gen_blocks: dict[str, Mapping[str, Any]] = {}
    storage_blocks: dict[str, Mapping[str, Any]] = {}
    for name, block in techs.items():
        if not isinstance(block, Mapping):
            continue
        tech_type = block.get("type")
        if is_storage_type(tech_type):
            storage_blocks[str(name)] = block
        elif tech_type is None or is_generation_type(tech_type):
            gen_blocks[str(name)] = block
    return gen_blocks, storage_blocks


def _worst_check(
    technology: TechName,
    billed_gwh: float,
    comparisons: list[
        tuple[str, str | None, float | None, float | None, CheckStatus, str | None]
    ],
    *,
    tolerance_pct: float,
    audited_override: bool,
) -> TechYieldCheck:
    if not comparisons:
        return TechYieldCheck(
            technology=technology,
            billed_year1_gwh=billed_gwh,
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="SKIPPED_NO_REFERENCE",
            detail="no reference declared",
        )
    failed = [c for c in comparisons if c[4] == "FAILED"]
    chosen_pool = failed if failed else comparisons
    chosen = max(
        chosen_pool,
        key=lambda c: (-1.0 if c[3] is None else c[3], 1 if c[1] is not None else 0),
    )
    locator, sha, ref_val, delta, status, detail = chosen
    return TechYieldCheck(
        technology=technology,
        billed_year1_gwh=billed_gwh,
        reference_net_aep_gwh=ref_val,
        reference_source_locator=locator,
        reference_sha256=sha,
        relative_delta_pct=delta,
        tolerance_pct=tolerance_pct,
        audited_tolerance_override=audited_override,
        status=status,
        detail=detail,
    )


def _compare_generation_refs(
    technology: TechName,
    billed_gwh: float,
    refs: list[tuple[str, str | None, float]],
    failures: list[
        tuple[str, str | None, float | None, float | None, CheckStatus, str | None]
    ],
    *,
    tolerance_pct: float,
    audited_override: bool,
) -> TechYieldCheck:
    comparisons = list(failures)
    for locator, sha, ref_val in refs:
        if not math.isfinite(ref_val) or ref_val <= 0.0:
            comparisons.append(
                (
                    locator,
                    sha,
                    None,
                    None,
                    "FAILED",
                    f"non-positive reference {ref_val}",
                )
            )
            continue
        delta = _relative_delta_pct(billed_gwh, ref_val)
        ok = delta <= tolerance_pct
        comparisons.append(
            (
                locator,
                sha,
                ref_val,
                delta,
                "VERIFIED" if ok else "FAILED",
                (
                    None
                    if ok
                    else f"delta {delta:.4f}% exceeds tolerance {tolerance_pct:.4f}%"
                ),
            )
        )
    return _worst_check(
        technology,
        billed_gwh,
        comparisons,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )


def _build_wind_check(
    config: dict[str, Any],
    gen_blocks: Mapping[str, Mapping[str, Any]],
    *,
    config_path: str | Path | None,
    wind_export: Mapping[str, Any] | None,
    wind_export_path: Path | None,
    tolerance_pct: float,
    audited_override: bool,
) -> TechYieldCheck | None:
    from finance.cashflow_v14_utils import pct_to_decimal

    wind_block = gen_blocks.get("wind")
    is_single_tech = not gen_blocks
    if wind_block is not None:
        raw_cap = wind_block.get("capacity_mw")
        raw_cf = wind_block.get("capacity_factor")
        if raw_cap is None or raw_cf is None:
            return TechYieldCheck(
                technology="wind",
                billed_year1_gwh=0.0,
                tolerance_pct=tolerance_pct,
                audited_tolerance_override=audited_override,
                status="FAILED",
                detail="generation.technologies.wind missing capacity_mw or capacity_factor",
            )
        cap_mw = _require_finite_float(raw_cap, "wind.capacity_mw")
        cf_dec = pct_to_decimal(_require_finite_float(raw_cf, "wind.capacity_factor"))
        if cap_mw < 0.0 or cf_dec is None or cf_dec < 0.0:
            return TechYieldCheck(
                technology="wind",
                billed_year1_gwh=0.0,
                tolerance_pct=tolerance_pct,
                audited_tolerance_override=audited_override,
                status="FAILED",
                detail="wind capacity_mw or capacity_factor is negative",
            )
    elif is_single_tech:
        cap_opt, cf_opt = resolve_billed_capacity_and_factor(config)
        if cap_opt is None or cf_opt is None:
            return None
        cap_mw, cf_dec = cap_opt, cf_opt
        if cap_mw < 0.0 or cf_dec < 0.0:
            return TechYieldCheck(
                technology="wind",
                billed_year1_gwh=0.0,
                tolerance_pct=tolerance_pct,
                audited_tolerance_override=audited_override,
                status="FAILED",
                detail="single-tech wind capacity_mw or capacity_factor is negative",
            )
    else:
        return None

    billed_gwh = cap_mw * cf_dec * _GWH_PER_MW_AT_CF1
    refs: list[tuple[str, str | None, float]] = []
    failures: list[
        tuple[str, str | None, float | None, float | None, CheckStatus, str | None]
    ] = []

    resource = config.get("resource")
    if isinstance(resource, Mapping):
        raw_summary = resource.get("aep_summary_path")
        if isinstance(raw_summary, str) and raw_summary.strip():
            resolved = _resolve_ref_path(raw_summary, config_path)
            try:
                data, digest = _load_json_reference(
                    resolved, label="resource.aep_summary_path"
                )
                val = _extract_wind_export_aep(data)
                if val is None:
                    failures.append(
                        (
                            raw_summary,
                            digest,
                            None,
                            None,
                            "FAILED",
                            "aep_summary_path JSON lacks net_site_aep_gwh / net_aep_p50_gwh",
                        )
                    )
                else:
                    refs.append((raw_summary, digest, val))
            except YieldConsistencyError as exc:
                failures.append((raw_summary, None, None, None, "FAILED", str(exc)))

    if is_single_tech:
        expected = config.get("expected_results")
        if (
            isinstance(expected, Mapping)
            and expected.get("net_aep_p50_gwh") is not None
        ):
            try:
                refs.append(
                    (
                        "expected_results.net_aep_p50_gwh",
                        None,
                        _require_finite_float(
                            expected["net_aep_p50_gwh"],
                            "expected_results.net_aep_p50_gwh",
                        ),
                    )
                )
            except YieldConsistencyError as exc:
                failures.append(
                    (
                        "expected_results.net_aep_p50_gwh",
                        None,
                        None,
                        None,
                        "FAILED",
                        str(exc),
                    )
                )
    elif wind_block is not None and wind_block.get("aep_gwh") is not None:
        refs.append(
            (
                "generation.technologies.wind.aep_gwh",
                None,
                _require_finite_float(
                    wind_block["aep_gwh"], "generation.technologies.wind.aep_gwh"
                ),
            )
        )

    if wind_export is not None:
        val = _extract_wind_export_aep(wind_export)
        if val is None:
            failures.append(
                (
                    "wind_export",
                    None,
                    None,
                    None,
                    "FAILED",
                    "wind_export lacks net_site_aep_gwh / net_aep_p50_gwh / net_aep_gwh",
                )
            )
        else:
            refs.append(("wind_export", None, val))

    if wind_export_path is not None:
        try:
            data, digest = _load_json_reference(
                wind_export_path, label="wind_export_path"
            )
            val = _extract_wind_export_aep(data)
            if val is None:
                failures.append(
                    (
                        str(wind_export_path),
                        digest,
                        None,
                        None,
                        "FAILED",
                        "wind_export_path JSON lacks net_site_aep_gwh / net_aep_p50_gwh / net_aep_gwh",
                    )
                )
            else:
                refs.append((str(wind_export_path), digest, val))
        except YieldConsistencyError as exc:
            failures.append(
                (str(wind_export_path), None, None, None, "FAILED", str(exc))
            )

    return _compare_generation_refs(
        "wind",
        billed_gwh,
        refs,
        failures,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )


def _build_solar_check(
    config: Mapping[str, Any],
    gen_blocks: Mapping[str, Mapping[str, Any]],
    *,
    solar_export: Mapping[str, Any] | None,
    solar_export_path: Path | None,
    tolerance_pct: float,
    audited_override: bool,
) -> TechYieldCheck | None:
    from finance.cashflow_v14_utils import pct_to_decimal

    solar_block = gen_blocks.get("solar")
    resource = config.get("resource")
    res_solar = (
        resource.get("solar")
        if isinstance(resource, Mapping) and isinstance(resource.get("solar"), Mapping)
        else None
    )
    if (
        solar_block is None
        and res_solar is None
        and solar_export is None
        and solar_export_path is None
    ):
        return None

    billed_gwh: float | None = None
    src_block = solar_block if solar_block is not None else res_solar
    if src_block is not None:
        raw_cap = src_block.get("capacity_mw")
        raw_cf = src_block.get("capacity_factor")
        if raw_cap is not None and raw_cf is not None:
            cap_mw = _require_finite_float(raw_cap, "solar.capacity_mw")
            cf_dec = pct_to_decimal(
                _require_finite_float(raw_cf, "solar.capacity_factor")
            )
            if cap_mw < 0.0 or cf_dec is None or cf_dec < 0.0:
                return TechYieldCheck(
                    technology="solar",
                    billed_year1_gwh=0.0,
                    tolerance_pct=tolerance_pct,
                    audited_tolerance_override=audited_override,
                    status="FAILED",
                    detail="solar capacity_mw or capacity_factor is negative",
                )
            billed_gwh = cap_mw * cf_dec * _GWH_PER_MW_AT_CF1

    refs: list[tuple[str, str | None, float]] = []
    failures: list[
        tuple[str, str | None, float | None, float | None, CheckStatus, str | None]
    ] = []
    if solar_block is not None and solar_block.get("aep_gwh") is not None:
        refs.append(
            (
                "generation.technologies.solar.aep_gwh",
                None,
                _require_finite_float(
                    solar_block["aep_gwh"], "generation.technologies.solar.aep_gwh"
                ),
            )
        )
    if res_solar is not None and res_solar.get("aep_gwh") is not None:
        refs.append(
            (
                "resource.solar.aep_gwh",
                None,
                _require_finite_float(res_solar["aep_gwh"], "resource.solar.aep_gwh"),
            )
        )
    if solar_export is not None:
        val = _extract_solar_export_aep(solar_export)
        if val is None:
            failures.append(
                (
                    "solar_export",
                    None,
                    None,
                    None,
                    "FAILED",
                    "solar_export lacks net_aep_gwh / aep_gwh / capacity_mw+capacity_factor",
                )
            )
        else:
            refs.append(("solar_export", None, val))
    if solar_export_path is not None:
        try:
            data, digest = _load_json_reference(
                solar_export_path, label="solar_export_path"
            )
            val = _extract_solar_export_aep(data)
            if val is None:
                failures.append(
                    (
                        str(solar_export_path),
                        digest,
                        None,
                        None,
                        "FAILED",
                        "solar_export_path JSON lacks net_aep_gwh / aep_gwh / capacity_mw+capacity_factor",
                    )
                )
            else:
                refs.append((str(solar_export_path), digest, val))
        except YieldConsistencyError as exc:
            failures.append(
                (str(solar_export_path), None, None, None, "FAILED", str(exc))
            )

    if billed_gwh is None:
        billed_gwh = refs[0][2] if refs else 0.0
    return _compare_generation_refs(
        "solar",
        billed_gwh,
        refs,
        failures,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )


def _build_bess_check(
    storage_blocks: Mapping[str, Mapping[str, Any]],
    *,
    bess_dispatch: Mapping[str, Any] | None,
    tolerance_pct: float,
    audited_override: bool,
) -> TechYieldCheck | None:
    if not storage_blocks and bess_dispatch is None:
        return None

    for name, block in storage_blocks.items():
        if block.get("capacity_factor") is not None:
            return TechYieldCheck(
                technology="bess",
                billed_year1_gwh=0.0,
                tolerance_pct=tolerance_pct,
                audited_tolerance_override=audited_override,
                status="FAILED",
                detail=f"storage block {name!r} illegally declares generation capacity_factor",
            )

    declared_discharge: float | None = None
    has_declared_discharge = False
    for name, block in storage_blocks.items():
        if block.get("annual_discharge_gwh") is not None:
            val = _require_finite_float(
                block["annual_discharge_gwh"], f"{name}.annual_discharge_gwh"
            )
            if val < 0.0:
                return TechYieldCheck(
                    technology="bess",
                    billed_year1_gwh=0.0,
                    tolerance_pct=tolerance_pct,
                    audited_tolerance_override=audited_override,
                    status="FAILED",
                    detail=f"storage block {name!r} declares negative annual_discharge_gwh",
                )
            declared_discharge = (declared_discharge or 0.0) + val
            has_declared_discharge = True

    if bess_dispatch is None:
        if has_declared_discharge and declared_discharge is not None:
            return TechYieldCheck(
                technology="bess",
                billed_year1_gwh=declared_discharge,
                reference_net_aep_gwh=declared_discharge,
                reference_source_locator="generation.technologies.annual_discharge_gwh",
                relative_delta_pct=0.0,
                tolerance_pct=tolerance_pct,
                audited_tolerance_override=audited_override,
                status="VERIFIED",
                detail="declared storage throughput without dispatch override",
            )
        return TechYieldCheck(
            technology="bess",
            billed_year1_gwh=0.0,
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="SKIPPED_NO_REFERENCE",
            detail="storage block is capacity/availability only (no throughput reference)",
        )

    charge_raw = bess_dispatch.get("charge_gwh")
    discharge_raw = bess_dispatch.get("discharge_gwh")
    if charge_raw is None or discharge_raw is None:
        return TechYieldCheck(
            technology="bess",
            billed_year1_gwh=0.0,
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="FAILED",
            detail="bess_dispatch requires charge_gwh and discharge_gwh",
        )
    charge_gwh = _require_finite_float(charge_raw, "bess_dispatch.charge_gwh")
    discharge_gwh = _require_finite_float(discharge_raw, "bess_dispatch.discharge_gwh")
    if charge_gwh < 0.0 or discharge_gwh < 0.0:
        return TechYieldCheck(
            technology="bess",
            billed_year1_gwh=max(0.0, discharge_gwh),
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="FAILED",
            detail="bess_dispatch charge_gwh and discharge_gwh must be non-negative",
        )
    rte_raw = bess_dispatch.get("round_trip_efficiency")
    rte = (
        _THERMO_MAX_RTE
        if rte_raw is None
        else _require_finite_float(rte_raw, "bess_dispatch.round_trip_efficiency")
    )
    if not 0.0 < rte <= 1.0:
        return TechYieldCheck(
            technology="bess",
            billed_year1_gwh=discharge_gwh,
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="FAILED",
            detail="bess_dispatch round_trip_efficiency must be in (0, 1]",
        )
    max_allowed = charge_gwh * rte + _CONSERVATION_ABS_TOL_GWH
    if discharge_gwh > max_allowed:
        return TechYieldCheck(
            technology="bess",
            billed_year1_gwh=discharge_gwh,
            reference_net_aep_gwh=charge_gwh * rte,
            reference_source_locator="bess_dispatch.conservation",
            relative_delta_pct=(
                _relative_delta_pct(discharge_gwh, charge_gwh * rte)
                if charge_gwh > 0.0
                else None
            ),
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="FAILED",
            detail="bess_dispatch violates thermodynamic conservation (discharge > charge * rte)",
        )
    exp_raw = bess_dispatch.get("expected_discharge_gwh", declared_discharge)
    if exp_raw is None:
        return TechYieldCheck(
            technology="bess",
            billed_year1_gwh=discharge_gwh,
            reference_net_aep_gwh=charge_gwh * rte,
            reference_source_locator="bess_dispatch.conservation",
            relative_delta_pct=0.0,
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="VERIFIED",
            detail="thermodynamic conservation satisfied",
        )
    exp_gwh = _require_finite_float(exp_raw, "bess_dispatch.expected_discharge_gwh")
    if exp_gwh < 0.0:
        return TechYieldCheck(
            technology="bess",
            billed_year1_gwh=discharge_gwh,
            tolerance_pct=tolerance_pct,
            audited_tolerance_override=audited_override,
            status="FAILED",
            detail="expected_discharge_gwh must be non-negative",
        )
    delta = _relative_delta_pct(discharge_gwh, exp_gwh)
    ok = delta <= tolerance_pct
    return TechYieldCheck(
        technology="bess",
        billed_year1_gwh=discharge_gwh,
        reference_net_aep_gwh=exp_gwh,
        reference_source_locator="bess_dispatch.expected_discharge_gwh",
        relative_delta_pct=delta,
        tolerance_pct=tolerance_pct,
        audited_tolerance_override=audited_override,
        status="VERIFIED" if ok else "FAILED",
        detail=(
            None if ok else f"delta {delta:.4f}% exceeds tolerance {tolerance_pct:.4f}%"
        ),
    )


def _extract_row0_net_gwh(row0: Mapping[str, Any]) -> tuple[str, float] | None:
    for key in ("net_energy_gwh", "net_production_gwh", "production_gwh"):
        if row0.get(key) is not None:
            return key, _require_finite_float(row0[key], f"annual_rows[0].{key}")
    for key in ("net_kwh", "energy_kwh"):
        if row0.get(key) is not None:
            return (
                key,
                _require_finite_float(row0[key], f"annual_rows[0].{key}")
                / _KWH_PER_GWH,
            )
    return None


def _build_portfolio_check(
    config: dict[str, Any],
    gen_blocks: Mapping[str, Mapping[str, Any]],
    *,
    rows: Sequence[Mapping[str, Any]] | None,
    tolerance_pct: float,
    audited_override: bool,
) -> TechYieldCheck | None:
    from finance.cashflow_v14_params import _resolve_self_curtailment_composed
    from finance.cashflow_v14_production import _calculate_net_production
    from finance.cashflow_v14_utils import as_float, get_nested, pct_to_decimal

    def _resolve_pct_field(field_name: str) -> float:
        for path_keys in (
            ("project", field_name),
            ("parameters", field_name),
            field_name,
        ):
            raw_val = get_nested(config, path_keys)
            if raw_val is not None:
                key_label = (
                    ".".join(path_keys) if isinstance(path_keys, tuple) else path_keys
                )
                parsed = as_float(raw_val, key=key_label)
                dec = pct_to_decimal(parsed)
                if dec is not None:
                    return dec
        return 0.0

    has_rows = rows is not None and len(rows) > 0
    if not gen_blocks and not has_rows:
        return None

    cap_opt, cf_opt = resolve_billed_capacity_and_factor(config)
    headline_gwh = (
        cap_opt * cf_opt * _GWH_PER_MW_AT_CF1
        if cap_opt is not None and cf_opt is not None
        else 0.0
    )
    comparisons: list[
        tuple[str, str | None, float | None, float | None, CheckStatus, str | None]
    ] = []

    if gen_blocks and cap_opt is not None and cf_opt is not None:
        tech_sum = 0.0
        sum_ok = True
        for name, block in gen_blocks.items():
            rc = block.get("capacity_mw")
            rf = block.get("capacity_factor")
            if rc is None or rf is None:
                sum_ok = False
                comparisons.append(
                    (
                        f"generation.technologies.{name}",
                        None,
                        None,
                        None,
                        "FAILED",
                        f"generation block {name!r} missing capacity_mw or capacity_factor",
                    )
                )
                break
            cf_dec = pct_to_decimal(
                _require_finite_float(rf, f"{name}.capacity_factor")
            )
            cap_val = _require_finite_float(rc, f"{name}.capacity_mw")
            if cf_dec is None:
                sum_ok = False
                break
            tech_sum += cap_val * cf_dec * _GWH_PER_MW_AT_CF1
        if sum_ok:
            if headline_gwh <= 0.0:
                comparisons.append(
                    (
                        "generation.technologies.sum",
                        None,
                        None,
                        None,
                        "FAILED",
                        "non-positive headline capacity_mw * capacity_factor",
                    )
                )
            else:
                delta = _relative_delta_pct(tech_sum, headline_gwh)
                ok = delta <= tolerance_pct
                comparisons.append(
                    (
                        "generation.technologies.sum_vs_project",
                        None,
                        headline_gwh,
                        delta,
                        "VERIFIED" if ok else "FAILED",
                        (
                            None
                            if ok
                            else f"sum {tech_sum:.4f} vs headline {headline_gwh:.4f}"
                        ),
                    )
                )
                headline_gwh = tech_sum

    if has_rows and rows is not None:
        extracted = _extract_row0_net_gwh(rows[0])
        if extracted is None:
            comparisons.append(
                (
                    "annual_rows[0]",
                    None,
                    None,
                    None,
                    "FAILED",
                    "annual_rows[0] lacks recognizable net energy key",
                )
            )
        else:
            row_key, row_gwh = extracted
            grid_loss_pct = _resolve_pct_field("grid_loss_pct")
            curtailment_pct = _resolve_self_curtailment_composed(
                config, _resolve_pct_field("curtailment_pct")
            )
            grid_outage_pct = _resolve_pct_field("grid_outage_pct")
            if gen_blocks and all(
                b.get("capacity_mw") is not None
                and b.get("capacity_factor") is not None
                for b in gen_blocks.values()
            ):
                expected_kwh = 0.0
                for b in gen_blocks.values():
                    b_cap = _require_finite_float(b["capacity_mw"], "capacity_mw")
                    b_cf = pct_to_decimal(
                        _require_finite_float(b["capacity_factor"], "capacity_factor")
                    )
                    if b_cf is None:
                        continue
                    _, net_kwh = _calculate_net_production(
                        b_cap,
                        b_cf,
                        0.0,
                        grid_loss_pct,
                        0,
                        curtailment_pct=curtailment_pct,
                        grid_outage_pct=grid_outage_pct,
                    )
                    expected_kwh += net_kwh
            elif cap_opt is not None and cf_opt is not None:
                _, expected_kwh = _calculate_net_production(
                    cap_opt,
                    cf_opt,
                    0.0,
                    grid_loss_pct,
                    0,
                    curtailment_pct=curtailment_pct,
                    grid_outage_pct=grid_outage_pct,
                )
            else:
                expected_kwh = 0.0
            expected_gwh = expected_kwh / _KWH_PER_GWH
            headline_gwh = row_gwh
            if expected_gwh <= 0.0:
                comparisons.append(
                    (
                        f"annual_rows[0].{row_key}",
                        None,
                        None,
                        None,
                        "FAILED",
                        "expected Year-1 net energy is non-positive",
                    )
                )
            else:
                delta = _relative_delta_pct(row_gwh, expected_gwh)
                ok = delta <= tolerance_pct
                comparisons.append(
                    (
                        f"annual_rows[0].{row_key}",
                        None,
                        expected_gwh,
                        delta,
                        "VERIFIED" if ok else "FAILED",
                        (
                            None
                            if ok
                            else f"billed {row_gwh:.4f} vs expected {expected_gwh:.4f}"
                        ),
                    )
                )

    return _worst_check(
        "hybrid_portfolio",
        headline_gwh,
        comparisons,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )


def _evaluate_provenance_status(
    config: dict[str, Any], *, config_path: str | Path | None
) -> ProvenanceStatus:
    try:
        policy = resolve_provenance_policy(config)
        if not policy.enforce:
            return "SKIPPED"
        enforce_aep_provenance(
            config, config_path=str(config_path) if config_path is not None else None
        )
    except (AepProvenanceError, ValueError):
        return "FAILED"
    resource = config.get("resource")
    pc = resource.get("power_curve") if isinstance(resource, Mapping) else None
    source_id = pc.get("source_id") if isinstance(pc, Mapping) else None
    if isinstance(source_id, str) and source_id.strip():
        return "VERIFIED"
    return "SKIPPED"


def _roll_up_overall_status(
    checks: Sequence[TechYieldCheck], provenance_status: ProvenanceStatus
) -> CheckStatus:
    if provenance_status == "FAILED" or any(c.status == "FAILED" for c in checks):
        return "FAILED"
    if any(c.status == "VERIFIED" for c in checks):
        return "VERIFIED"
    return "SKIPPED_NO_REFERENCE"


def build_yield_consistency_certificate(
    config: Mapping[str, Any],
    *,
    config_path: str | Path | None = None,
    annual_rows: Sequence[Mapping[str, Any]] | None = None,
    pipeline_result: Mapping[str, Any] | None = None,
    wind_export: Mapping[str, Any] | None = None,
    wind_export_path: Path | None = None,
    solar_export: Mapping[str, Any] | None = None,
    solar_export_path: Path | None = None,
    bess_dispatch: Mapping[str, Any] | None = None,
) -> YieldConsistencyCertificate:
    """Build a tamper-evident cross-technology yield-consistency certificate."""
    if not isinstance(config, Mapping):
        raise YieldConsistencyError("config must be a mapping")
    cfg_dict = dict(config)
    cfg_sha = config_sha256(cfg_dict)
    eng_ver = engine_version()

    try:
        tolerance_pct = resolve_tolerance_pct(cfg_dict)
        default_tol = default_tolerance_pct()
    except ValueError as exc:
        raise YieldConsistencyError(str(exc)) from exc
    if not math.isfinite(tolerance_pct) or tolerance_pct < 0.0:
        raise YieldConsistencyError(
            f"aep_reconciliation.tolerance_pct must be finite and >= 0; got {tolerance_pct!r}"
        )
    audited_override = tolerance_pct != default_tol

    gen_blocks, storage_blocks = _resolve_gen_tech_blocks(cfg_dict)
    rows = annual_rows
    if rows is None and isinstance(pipeline_result, Mapping):
        maybe_rows = pipeline_result.get("annual_rows")
        if isinstance(maybe_rows, Sequence) and not isinstance(
            maybe_rows, (str, bytes)
        ):
            rows = maybe_rows

    checks: list[TechYieldCheck] = []
    wind_chk = _build_wind_check(
        cfg_dict,
        gen_blocks,
        config_path=config_path,
        wind_export=wind_export,
        wind_export_path=wind_export_path,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )
    if wind_chk is not None:
        checks.append(wind_chk)
    solar_chk = _build_solar_check(
        cfg_dict,
        gen_blocks,
        solar_export=solar_export,
        solar_export_path=solar_export_path,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )
    if solar_chk is not None:
        checks.append(solar_chk)
    bess_chk = _build_bess_check(
        storage_blocks,
        bess_dispatch=bess_dispatch,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )
    if bess_chk is not None:
        checks.append(bess_chk)
    portfolio_chk = _build_portfolio_check(
        cfg_dict,
        gen_blocks,
        rows=rows,
        tolerance_pct=tolerance_pct,
        audited_override=audited_override,
    )
    if portfolio_chk is not None:
        checks.append(portfolio_chk)
    if not checks:
        checks.append(
            TechYieldCheck(
                technology="hybrid_portfolio",
                billed_year1_gwh=0.0,
                tolerance_pct=tolerance_pct,
                audited_tolerance_override=audited_override,
                status="SKIPPED_NO_REFERENCE",
                detail="no resolvable technology or energy series",
            )
        )

    provenance_status = _evaluate_provenance_status(cfg_dict, config_path=config_path)
    overall_status = _roll_up_overall_status(checks, provenance_status)

    unsigned_payload: dict[str, Any] = {
        "schema_id": "dutchbay.yield_consistency_certificate.v1",
        "config_sha256": cfg_sha,
        "engine_version": eng_ver,
        "checks": [c.model_dump(mode="json") for c in checks],
        "overall_status": overall_status,
        "provenance_status": provenance_status,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "release_authorized": False,
    }
    digest = _canonical_cert_sha256(unsigned_payload)
    return YieldConsistencyCertificate(**unsigned_payload, certificate_sha256=digest)


def verify_yield_consistency_certificate(
    cert_or_mapping: YieldConsistencyCertificate | Mapping[str, Any],
) -> YieldConsistencyCertificate:
    """Validate schema, HOLD union, status roll-up, and canonical SHA-256 of a certificate."""
    raw = (
        cert_or_mapping.model_dump(mode="json")
        if isinstance(cert_or_mapping, YieldConsistencyCertificate)
        else cert_or_mapping
    )
    if not isinstance(raw, Mapping):
        raise YieldConsistencyError("certificate must be a mapping or model instance")
    try:
        cert = YieldConsistencyCertificate.model_validate(raw)
    except ValidationError as exc:
        raise YieldConsistencyError(
            f"invalid yield-consistency certificate: {exc}"
        ) from exc
    if cert.hold_union != HOLD_UNION:
        raise YieldConsistencyError(
            "certificate hold_union does not match canonical HOLD_UNION"
        )
    if cert.release_authorized is not False:
        raise YieldConsistencyError("certificate release_authorized must be False")
    expected_overall = _roll_up_overall_status(cert.checks, cert.provenance_status)
    if cert.overall_status != expected_overall:
        raise YieldConsistencyError(
            f"certificate overall_status {cert.overall_status!r} != expected {expected_overall!r}"
        )
    expected_digest = _canonical_cert_sha256(cert.model_dump(mode="json"))
    if not hmac.compare_digest(cert.certificate_sha256, expected_digest):
        raise YieldConsistencyError("certificate_sha256 mismatch")
    return cert


__all__ = [
    "TechYieldCheck",
    "YieldConsistencyCertificate",
    "YieldConsistencyError",
    "build_yield_consistency_certificate",
    "read_regular_file_bytes",
    "verify_yield_consistency_certificate",
]
