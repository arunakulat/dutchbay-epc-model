"""Resource assurance contracts, evidence requests, and labelled fixture guards.

Defines the five challengeable resource assessment strands and evidence tracking
for Milestone P1.2 (Issue #1425):

1. Strand 1: Measurement & Site Identity (mast coordinates, sensor calibrations, QA)
2. Strand 2: Long-Term Reference Selection & MCP Correlation
3. Strand 3: Equipment, Loss Accounting & Yield Bridge
4. Strand 4: Statistical Uncertainty Build-up & Exceedance Probabilities (IEC 61400-15)
5. Strand 5: Frozen-Export-to-Finance Reconciliation & Invariant Guards

Also enforces the Labelled Fixtures Protocol: unverified or reanalysis-only data
must remain explicitly flagged as LABELLED_FIXTURE and cannot be silently promoted
to bankable status without satisfying the evidence register.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from statistics import NormalDist
from typing import Any, Final, Mapping, Optional, Sequence

import numpy as np
import yaml

from analytics.audit_evidence_admission import check_evidence_record
from analytics.run_identity import HOLD_UNION

GATE_ID: Final[str] = "#1425"
_REPO_ROOT = Path(__file__).resolve().parents[1]
_TIGHT_SPACING_THRESHOLD_D = (
    4.0  # arch01: minimum rotor-diameter spacing before multi-model wake warning
)
_Z_90 = NormalDist().inv_cdf(
    0.90  # arch01: one-sided standard normal P90 exceedance quantile
)
_PCT_SCALE = 100.0  # arch01: percentage-to-fraction conversion
_SIGMA_AGREEMENT_REL_TOL = (
    1e-4  # arch01: relative tolerance across co-declared uncertainty sources
)
_MAX_STUDY_BYTES = 2 * 1024 * 1024  # arch01: 2 MiB wake-study JSON read cap
_SCREENING_CONFIDENCE_PATTERNS = tuple(
    re.compile(pat, re.IGNORECASE)
    for pat in (
        r"\bhold\b",
        r"\bscreening\b",
        r"\breanalysis\b",
        r"\b232-day\b",
        r"(?<!\w)<\s*12\b",
        r"\bunvalidated\b",
    )
)
_SCREENING_SOURCE_PATTERNS = tuple(
    re.compile(pat, re.IGNORECASE)
    for pat in (
        r"\bera5\b",
        r"\bmerra\b",
        r"\bnasa\s+power\b",
    )
)


class ResourceEvidenceStatus(str, Enum):
    """Evidence status classification for resource data fixtures."""

    LABELLED_FIXTURE = "LABELLED_FIXTURE"
    PROVISIONAL_CALIBRATED = "PROVISIONAL_CALIBRATED"
    CERTIFIED_BANKABLE = "CERTIFIED_BANKABLE"


class EnergyYieldStrand(str, Enum):
    """The five independently challengeable resource assessment strands."""

    STRAND_1_MEASUREMENT_SITE_IDENTITY = "STRAND_1_MEASUREMENT_SITE_IDENTITY"
    STRAND_2_LONG_TERM_MCP_CORRELATION = "STRAND_2_LONG_TERM_MCP_CORRELATION"
    STRAND_3_EQUIPMENT_LOSS_ACCOUNTING = "STRAND_3_EQUIPMENT_LOSS_ACCOUNTING"
    STRAND_4_UNCERTAINTY_EXCEEDANCE = "STRAND_4_UNCERTAINTY_EXCEEDANCE"
    STRAND_5_FINANCE_RECONCILIATION = "STRAND_5_FINANCE_RECONCILIATION"


@dataclass(frozen=True)
class StrandSpec:
    """Specification and standards adherence for a challengeable resource strand."""

    strand_id: EnergyYieldStrand
    title: str
    primary_standards: Sequence[str]
    description: str
    required_artifacts: Sequence[str]
    done_when: str


@dataclass(frozen=True)
class EvidenceRequest:
    """Formal technical due diligence evidence request item."""

    request_id: str
    title: str
    description: str
    required_verification: str
    strand: EnergyYieldStrand
    status: str = "PENDING_FIELD_DATA"


STRAND_SPECS: Mapping[EnergyYieldStrand, StrandSpec] = {
    EnergyYieldStrand.STRAND_1_MEASUREMENT_SITE_IDENTITY: StrandSpec(
        strand_id=EnergyYieldStrand.STRAND_1_MEASUREMENT_SITE_IDENTITY,
        title="Measurement & Site Identity",
        primary_standards=("IEC 61400-12-1:2017", "MEASNET Site Assessment"),
        description="On-site mast station metadata, anemometer calibrations, and raw QA.",
        required_artifacts=(
            "mast_station_metadata.json",
            "anemometer_calibration_certificates.pdf",
            "raw_10min_timeseries_manifest.sha256",
        ),
        done_when="Sensors and calibration parameters are cryptographically pinned.",
    ),
    EnergyYieldStrand.STRAND_2_LONG_TERM_MCP_CORRELATION: StrandSpec(
        strand_id=EnergyYieldStrand.STRAND_2_LONG_TERM_MCP_CORRELATION,
        title="Long-Term Reference Selection & MCP Correlation",
        primary_standards=("IEC 61400-15",),
        description="Concurrent period correlation between on-site mast and long-term reanalysis.",
        required_artifacts=(
            "reanalysis_provenance_spec.json",
            "concurrent_mcp_correlation_report.json",
            "long_term_weibull_fit.json",
        ),
        done_when="Directional R2 >= 0.85 and 20+ year long-term Weibull derived.",
    ),
    EnergyYieldStrand.STRAND_3_EQUIPMENT_LOSS_ACCOUNTING: StrandSpec(
        strand_id=EnergyYieldStrand.STRAND_3_EQUIPMENT_LOSS_ACCOUNTING,
        title="Equipment, Loss Accounting & Yield Bridge",
        primary_standards=("IEC 61400-12-1", "DTU PyWake"),
        description="OEM power curve normalization, layout wake model, and loss waterfall.",
        required_artifacts=(
            "oem_power_curve_density_matrix.json",
            "pywake_bastankhah_wake_loss.json",
            "loss_waterfall_bridge.json",
        ),
        done_when="All loss categories explicitly tracked in reconciling waterfall ledger.",
    ),
    EnergyYieldStrand.STRAND_4_UNCERTAINTY_EXCEEDANCE: StrandSpec(
        strand_id=EnergyYieldStrand.STRAND_4_UNCERTAINTY_EXCEEDANCE,
        title="Statistical Uncertainty Build-up & Exceedance Probabilities",
        primary_standards=("IEC 61400-15-2",),
        description="Quadrature combination of systematic and random uncertainties to derive P50/P75/P90.",
        required_artifacts=(
            "uncertainty_budget_iec61400_15.json",
            "exceedance_probabilities_p50_p75_p90.json",
        ),
        done_when="P75/P90 derived from statistical quadrature budget rather than flat scalars.",
    ),
    EnergyYieldStrand.STRAND_5_FINANCE_RECONCILIATION: StrandSpec(
        strand_id=EnergyYieldStrand.STRAND_5_FINANCE_RECONCILIATION,
        title="Frozen-Export-to-Finance Reconciliation & Invariant Guards",
        primary_standards=("GWTF CCCDIR (FRAMEWORK-03)",),
        description="Boundary adapter validation and cryptographic scenario integrity.",
        required_artifacts=(
            "wind_cashflow_export.json",
            "scenario_patch_validation_receipt.json",
        ),
        done_when="Capacity factor, generation, and CFADS reconcile with zero silent drift.",
    ),
}

EVIDENCE_REQUEST_REGISTER: Mapping[str, EvidenceRequest] = {
    "EV-REQ-01": EvidenceRequest(
        request_id="EV-REQ-01",
        title="Met-Mast Anemometer Calibration & Geometry",
        description=(
            "ISO 17025 calibration certificates for the site met mast's sensors "
            "(the mast named in the scenario's measurement evidence)."
        ),
        required_verification="Slope/offset verification within 12 months of campaign start.",
        strand=EnergyYieldStrand.STRAND_1_MEASUREMENT_SITE_IDENTITY,
    ),
    "EV-REQ-02": EvidenceRequest(
        request_id="EV-REQ-02",
        title="Raw 10-Minute Concurrent Mast Time-Series",
        description="12 consecutive months of raw 10-minute on-site mast observations.",
        required_verification="SHA-256 sidecar, <10% missing timestamps, range QA.",
        strand=EnergyYieldStrand.STRAND_2_LONG_TERM_MCP_CORRELATION,
    ),
    "EV-REQ-03": EvidenceRequest(
        request_id="EV-REQ-03",
        title="OEM-Certified Turbine Power & Thrust Curves",
        description="Manufacturer IEC 61400-12-1 measured power and Ct curve matrices.",
        required_verification="Third-party accredited test report (DNV/UL/TÜV).",
        strand=EnergyYieldStrand.STRAND_3_EQUIPMENT_LOSS_ACCOUNTING,
    ),
    "EV-REQ-04": EvidenceRequest(
        request_id="EV-REQ-04",
        title="Solar GHI/DNI Ground Calibration Series",
        description="Co-located thermopile pyranometer measurements for solar cross-validation.",
        required_verification="ISO 9060 Class A calibration certificate.",
        strand=EnergyYieldStrand.STRAND_2_LONG_TERM_MCP_CORRELATION,
    ),
}


class ConflictingUncertaintyError(ValueError):
    """Raised when co-declared net-AEP yield uncertainty sources disagree beyond tolerance."""


def assert_labelled_fixture_only(metadata: Mapping[str, Any]) -> None:
    """Enforce the Labelled Fixtures Protocol on uncertified resource fixtures.

    Raises:
        ValueError: If an uncertified fixture attempts to declare bankable status
            without verified registered evidence artifacts or while HOLD_UNION is active.
    """
    if not isinstance(metadata, Mapping):
        raise ValueError("metadata must be a mapping")
    status = metadata.get("evidence_status", ResourceEvidenceStatus.LABELLED_FIXTURE)
    if isinstance(status, ResourceEvidenceStatus):
        pass
    elif type(status) is str:
        try:
            status = ResourceEvidenceStatus(status)
        except ValueError as exc:
            raise ValueError(f"Invalid resource evidence status: {status!r}") from exc
    else:
        raise ValueError(f"Invalid resource evidence status: {status!r}")

    if status == ResourceEvidenceStatus.CERTIFIED_BANKABLE:
        evidence_keys = metadata.get("satisfied_evidence_requests", [])
        if isinstance(evidence_keys, (str, bytes)) or not isinstance(
            evidence_keys, Sequence
        ):
            raise ValueError(
                "satisfied_evidence_requests must be a sequence of request IDs"
            )
        required = {"EV-REQ-01", "EV-REQ-02", "EV-REQ-03"}
        missing = required - set(evidence_keys)
        if missing:
            raise ValueError(
                f"Cannot declare CERTIFIED_BANKABLE without fulfilling required evidence: {sorted(missing)}"
            )
        raw_refs = metadata.get("evidence_references")
        if not isinstance(raw_refs, Mapping):
            raise ValueError(
                "Cannot declare CERTIFIED_BANKABLE without verified registered evidence_references (#2679)"
            )
        site_claim = str(metadata.get("site", "")).strip() or "unspecified_site"
        for req_id in sorted(required):
            ref_entry = raw_refs.get(req_id)
            if not isinstance(ref_entry, Mapping):
                raise ValueError(
                    f"Cannot declare CERTIFIED_BANKABLE: missing verified evidence_references[{req_id!r}] (#2679)"
                )
            ref_path = ref_entry.get("path")
            ref_sha = ref_entry.get("sha256")
            ref_loc = ref_entry.get("locator", req_id)
            if (
                type(ref_path) is not str
                or type(ref_sha) is not str
                or type(ref_loc) is not str
            ):
                raise ValueError(
                    f"Cannot declare CERTIFIED_BANKABLE: evidence_references[{req_id!r}] requires string path, sha256, and locator"
                )
            ev_key = req_id.lower().replace("-", "_")
            decision = check_evidence_record(
                gate=GATE_ID,
                evidence_key=ev_key,
                path=ref_path,
                sha256=ref_sha,
                claims={
                    "request_id": req_id,
                    "site": site_claim,
                    "locator": ref_loc,
                },
            )
            if decision.evidence is None:
                raise ValueError(
                    f"Cannot declare CERTIFIED_BANKABLE: {req_id} failed registered evidence verification (#2679): {decision.reason}"
                )
        if HOLD_UNION:
            raise ValueError(
                f"Cannot declare CERTIFIED_BANKABLE while active HOLD_UNION {HOLD_UNION!r} remains in force"
            )


def get_strand_specification(strand: EnergyYieldStrand) -> StrandSpec:
    """Retrieve the authoritative specification for a challengeable strand."""
    return STRAND_SPECS[strand]


def list_pending_evidence_requests() -> Sequence[EvidenceRequest]:
    """List all open evidence requests for lender technical due diligence."""
    return list(EVIDENCE_REQUEST_REGISTER.values())


def _section(config: Mapping[str, Any], name: str) -> Optional[Mapping[str, Any]]:
    """Return a top-level mapping section by case-insensitive name, or ``None``."""
    for key, value in config.items():
        if str(key).lower() == name.lower() and isinstance(value, Mapping):
            return value
    return None


def _is_wind_scenario(scenario_config: Mapping[str, Any]) -> bool:
    generation = scenario_config.get("generation")
    if isinstance(generation, Mapping):
        techs = generation.get("technologies")
        if isinstance(techs, Mapping) and "wind" in techs:
            return True
    return isinstance(_section(scenario_config, "wind_resource"), Mapping)


def _positive_finite(value: Any) -> Optional[float]:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        return None
    out = float(value)
    return out if math.isfinite(out) and out > 0.0 else None


def _require_positive_sigma(raw: Any, source: str, *, is_pct: bool) -> float:
    if isinstance(raw, (bool, np.bool_)) or not isinstance(
        raw, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{source} must be a finite positive number; got {raw!r}")
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"{source} must be a finite positive number; got {raw!r}")
    if is_pct and val <= 1.0:
        raise ValueError(
            f"{source}={raw!r} is ambiguous in (0, 1.0]; percentage fields expect "
            "percentage points (e.g., 12.5 for 12.5%), not decimal fractions "
            "(use storage_options.uncertainty.wind_yield_sigma for decimal fractions)."
        )
    return val if is_pct else val * _PCT_SCALE


def is_screening_grade_resource(scenario_config: Mapping[str, Any]) -> bool:
    """Return True when wind resource provenance is missing, blank, or screening-grade."""
    wr = _section(scenario_config, "wind_resource")
    if not isinstance(wr, Mapping):
        return True
    raw_conf = wr.get("data_confidence")
    raw_src = wr.get("data_source")
    if not isinstance(raw_conf, str) or not raw_conf.strip():
        return True
    if not isinstance(raw_src, str) or not raw_src.strip():
        return True
    conf = raw_conf.strip()
    src = raw_src.strip()
    if any(pat.search(conf) for pat in _SCREENING_CONFIDENCE_PATTERNS):
        return True
    return any(pat.search(src) for pat in _SCREENING_SOURCE_PATTERNS)


def resolve_declared_yield_uncertainty(
    scenario_config: Mapping[str, Any],
) -> Optional[tuple[str, float, float]]:
    """Resolve declared 1-year net-AEP yield uncertainty as ``(source, sigma_pct, ratio)``.

    Inspects every present non-``None`` source across
    ``resource.uncertainty.total_uncertainty_pct``, ``wind_resource.uncertainty_pct``,
    and ``storage_options.uncertainty.wind_yield_sigma`` (excluding
    ``monte_carlo.weibull_uncertainty_pct``, which covers Weibull parameters rather than
    net-AEP yield uncertainty). Validates every present source, refuses non-positive
    ``P90/P50`` ratios and ambiguous ``(0, 1.0]`` percentage inputs, and raises
    ``ValueError`` when co-declared sources disagree beyond tolerance.
    """
    candidates: list[tuple[str, Any, bool]] = []
    resource = _section(scenario_config, "resource")
    if isinstance(resource, Mapping):
        r_unc = resource.get("uncertainty")
        if isinstance(r_unc, Mapping) and "total_uncertainty_pct" in r_unc:
            candidates.append(
                (
                    "resource.uncertainty.total_uncertainty_pct",
                    r_unc["total_uncertainty_pct"],
                    True,
                )
            )
    wr = _section(scenario_config, "wind_resource")
    if isinstance(wr, Mapping) and "uncertainty_pct" in wr:
        candidates.append(
            ("wind_resource.uncertainty_pct", wr["uncertainty_pct"], True)
        )
    so = _section(scenario_config, "storage_options")
    if isinstance(so, Mapping):
        so_unc = so.get("uncertainty")
        if isinstance(so_unc, Mapping) and "wind_yield_sigma" in so_unc:
            candidates.append(
                (
                    "storage_options.uncertainty.wind_yield_sigma",
                    so_unc["wind_yield_sigma"],
                    False,
                )
            )

    resolved: list[tuple[str, float, float]] = []
    for source, raw, is_pct in candidates:
        if raw is None:
            continue
        sigma_pct = _require_positive_sigma(raw, source, is_pct=is_pct)
        ratio = 1.0 - _Z_90 * (sigma_pct / _PCT_SCALE)
        if not math.isfinite(ratio) or ratio <= 0.0:
            raise ValueError(
                f"{source} ({sigma_pct:.4f}%) yields non-positive P90/P50 ratio={ratio!r}"
            )
        resolved.append((source, sigma_pct, ratio))

    if not resolved:
        return None
    if len(resolved) > 1:
        sigmas = [s for _, s, _ in resolved]
        min_s = min(sigmas)
        max_s = max(sigmas)
        if (max_s - min_s) / max_s > _SIGMA_AGREEMENT_REL_TOL:
            detail = ", ".join(f"{src}={sig:.6g}%" for src, sig, _ in resolved)
            raise ConflictingUncertaintyError(
                f"Conflicting declared net-AEP yield uncertainty sources: {detail}"
            )
    return resolved[0]


def _optional_nonempty_str(mapping: Mapping[str, Any], key: str) -> Optional[str]:
    raw = mapping.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(
            f"wake_basis.{key} must be a string when supplied; got {raw!r}"
        )
    return raw.strip() or None


def _read_verified_repo_file(rel_path: str) -> Optional[bytes]:
    """Read an in-repository non-symlink regular file safely, or return ``None``."""
    stripped = rel_path.strip()
    if not stripped:
        return None
    candidate_input = Path(stripped)
    if candidate_input.is_absolute() or ".." in candidate_input.parts:
        return None
    cursor = _REPO_ROOT
    for part in candidate_input.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None
    try:
        repo_root_resolved = _REPO_ROOT.resolve()
        candidate = cursor.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not candidate.is_relative_to(repo_root_resolved):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd: Optional[int] = None
    try:
        fd = os.open(candidate, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not (0 < info.st_size <= _MAX_STUDY_BYTES):
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = None
            raw = handle.read(_MAX_STUDY_BYTES + 1)
    except OSError:
        return None
    finally:
        if fd is not None:
            os.close(fd)
    if not (0 < len(raw) <= _MAX_STUDY_BYTES):
        return None
    return raw


def _load_verified_study_json(
    study_output: Optional[str],
) -> Optional[Mapping[str, Any]]:
    if study_output is None:
        return None
    raw = _read_verified_repo_file(study_output)
    if raw is None:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    return payload if isinstance(payload, Mapping) else None


def _verify_study_settings_yaml(study_settings: Optional[str]) -> bool:
    if study_settings is None:
        return True
    raw = _read_verified_repo_file(study_settings)
    if raw is None:
        return False
    try:
        parsed = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError, ValueError):
        return False
    return isinstance(parsed, Mapping)


def _read_study_spacing_d(wake_basis: Mapping[str, Any]) -> Optional[float]:
    direct = _positive_finite(wake_basis.get("spacing_d"))
    if direct is not None:
        return direct
    raw_path = wake_basis.get("study_output")
    if not isinstance(raw_path, str):
        return None
    payload = _load_verified_study_json(raw_path)
    if payload is None:
        return None
    for key in ("t2_to_t3_spacing_D", "min_spacing_D", "min_spacing_d", "spacing_d"):
        val = _positive_finite(payload.get(key))
        if val is not None:
            return val
    return None


def build_wake_provenance_summary(scenario_config: Mapping[str, Any]) -> dict[str, Any]:
    """Summarize wake-study provenance and missing/tight-spacing warnings for wind scenarios.

    Read-only; changes no capacity factor, wake loss, or financial KPI.
    """
    if not _is_wind_scenario(scenario_config):
        return {
            "applicable": False,
            "wake_basis_declared": False,
            "study_output": None,
            "study_settings": None,
            "turbines": None,
            "min_spacing_d": None,
            "legacy_wake_loss_pct": None,
            "tight_spacing_warning": None,
            "warning": None,
        }

    resource = scenario_config.get("resource")
    losses = resource.get("losses") if isinstance(resource, Mapping) else None
    legacy_wake = (
        _positive_finite(losses.get("wake_loss_pct"))
        if isinstance(losses, Mapping)
        else None
    )
    res_spacing = (
        _positive_finite(resource.get("spacing_d"))
        if isinstance(resource, Mapping)
        else None
    )
    wake_basis = scenario_config.get("wake_basis")
    study_output: Optional[str] = None
    study_settings: Optional[str] = None
    multi_model = False
    if isinstance(wake_basis, Mapping):
        study_output = _optional_nonempty_str(wake_basis, "study_output")
        study_settings = _optional_nonempty_str(wake_basis, "study_settings")
        raw_mm = wake_basis.get("multi_model_sensitivity")
        if raw_mm is not None and type(raw_mm) is not bool:
            raise ValueError(
                "wake_basis.multi_model_sensitivity must be a boolean when supplied; "
                f"got {raw_mm!r}"
            )
        multi_model = raw_mm is True

    verified_study_payload = _load_verified_study_json(study_output)
    settings_ok = _verify_study_settings_yaml(study_settings)
    study_verified = (
        isinstance(wake_basis, Mapping)
        and study_output is not None
        and verified_study_payload is not None
        and settings_ok
    )

    if study_verified and isinstance(wake_basis, Mapping):
        turbines_raw = wake_basis.get("turbines")
        turbines = (
            [str(t) for t in turbines_raw]
            if isinstance(turbines_raw, Sequence)
            and not isinstance(turbines_raw, (str, bytes))
            else None
        )
        min_spacing_d = _read_study_spacing_d(wake_basis)
        if min_spacing_d is None:
            min_spacing_d = res_spacing
        tight_warn: Optional[str] = None
        if (
            min_spacing_d is not None
            and min_spacing_d < _TIGHT_SPACING_THRESHOLD_D
            and not multi_model
        ):
            tight_warn = (
                f"Tight turbine spacing ({min_spacing_d:.2f} D < "
                f"{_TIGHT_SPACING_THRESHOLD_D:.1f} D) declared without multi-model "
                "wake sensitivity."
            )
        return {
            "applicable": True,
            "wake_basis_declared": True,
            "study_output": study_output,
            "study_settings": study_settings,
            "turbines": turbines,
            "min_spacing_d": min_spacing_d,
            "legacy_wake_loss_pct": legacy_wake,
            "tight_spacing_warning": tight_warn,
            "warning": tight_warn,
        }

    legacy_note = (
        f" (static wake_loss_pct={legacy_wake:.2f}% declared)"
        if legacy_wake is not None
        else ""
    )
    tight_warn_missing: Optional[str] = None
    if res_spacing is not None and res_spacing < _TIGHT_SPACING_THRESHOLD_D:
        tight_warn_missing = (
            f"Tight turbine spacing ({res_spacing:.2f} D < "
            f"{_TIGHT_SPACING_THRESHOLD_D:.1f} D) declared without multi-model "
            "wake sensitivity."
        )
    warning = (
        "WAKE PROVENANCE WARNING: scenario declares wind generation without an "
        f"in-repository wake_basis study binding{legacy_note}."
    )
    if tight_warn_missing is not None:
        warning = f"{warning} {tight_warn_missing}"
    return {
        "applicable": True,
        "wake_basis_declared": False,
        "study_output": None,
        "study_settings": None,
        "turbines": None,
        "min_spacing_d": res_spacing,
        "legacy_wake_loss_pct": legacy_wake,
        "tight_spacing_warning": tight_warn_missing,
        "warning": warning,
    }


def _has_declared_uncertainty(scenario_config: Mapping[str, Any]) -> bool:
    try:
        return resolve_declared_yield_uncertainty(scenario_config) is not None
    except ConflictingUncertaintyError:
        raise
    except ValueError:
        return False


def assess_scenario_resource_assurance(
    scenario_config: Mapping[str, Any],
) -> dict[str, Any]:
    """Classify a scenario's resource assurance posture without promoting to bankable.

    Uses :class:`ResourceEvidenceStatus` and :data:`STRAND_SPECS` to emit a read-only
    assurance receipt suitable for ``result["resource_assurance"]``. Never returns
    ``CERTIFIED_BANKABLE`` automatically.
    """
    applicable = _is_wind_scenario(scenario_config)
    wake_prov = build_wake_provenance_summary(scenario_config)
    screening = is_screening_grade_resource(scenario_config) if applicable else False
    has_unc = _has_declared_uncertainty(scenario_config) if applicable else False

    if applicable and wake_prov["wake_basis_declared"] and not screening and has_unc:
        status = ResourceEvidenceStatus.PROVISIONAL_CALIBRATED
    else:
        status = ResourceEvidenceStatus.LABELLED_FIXTURE

    assert_labelled_fixture_only(
        {"evidence_status": status.value, "satisfied_evidence_requests": []}
    )

    strands = [
        {
            "strand_id": spec.strand_id.value,
            "title": spec.title,
            "primary_standards": list(spec.primary_standards),
            "status": (
                "open_screening_hold"
                if (screening or not applicable)
                else "provisional"
            ),
        }
        for spec in STRAND_SPECS.values()
    ]
    return {
        "schema_id": "dutchbay.wind.resource_assurance.v1",
        "applicable": applicable,
        "evidence_status": status.value,
        "screening_grade_hold": screening,
        "has_declared_uncertainty": has_unc,
        "wake_provenance": wake_prov,
        "strands": strands,
        "open_evidence_requests": [
            req.request_id for req in list_pending_evidence_requests()
        ],
        "lender_reliance_granted": False,
    }
