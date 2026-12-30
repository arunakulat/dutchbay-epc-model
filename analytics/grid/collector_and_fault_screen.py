"""Clean-room MV collector, substation N-1 transformer, and IEC 60909 POI fault-level screen (GEO-SYN-2).

Purely public-standard IEC 60909 / IEEE closed-form electrical engineering screening
engine bound to explicitly labelled synthetic fixtures (`LABELLED_SYNTHETIC_FIXTURE`,
`SCREENING_ONLY`). Contains zero utility base-case or site-specific network data,
carries zero external solver dependencies, and preserves active `HOLD_UNION`
non-reliance invariants (`bankable=False`, `release_authorized=False`).
"""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH = (
    _REPO_ROOT / "conf" / "grid_collector_synthetic_fixture.yaml"
)
COLLECTOR_FAULT_FIXTURE_SCHEMA = "dutchbay.grid_collector_fault_fixture.v1"
LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION: Literal["LABELLED_SYNTHETIC_FIXTURE"] = (
    "LABELLED_SYNTHETIC_FIXTURE"
)
SCREENING_ONLY_TIER: Literal["SCREENING_ONLY"] = "SCREENING_ONLY"

# Physical & mathematical conversion constants (annotated for ARCH-01).
_THREE_PHASE_FACTOR: float = 3.0  # arch01: balanced three-phase phase count
_SQRT_THREE: float = math.sqrt(_THREE_PHASE_FACTOR)
_PCT_SCALE: float = 100.0  # arch01: unit ratio-to-percentage conversion factor
_WATTS_PER_MW: float = 1_000_000.0  # arch01: SI conversion 1 MW = 1e6 W
_AMPS_PER_KA: float = 1_000.0  # arch01: SI conversion 1 kA = 1e3 A
_UNIT_PF: float = 1.0  # arch01: unity power-factor mathematical upper bound
_MIN_N1_REDUNDANT_COUNT: int = 2  # arch01: minimum parallel units required for N-1
_SHA256_HEX_LEN: int = 64  # arch01: SHA-256 hex digest character width
_MAX_FIXTURE_FILE_BYTES: int = (
    10_485_760  # arch01: 10 MiB YAML fixture parser safety ceiling
)
_MAX_COLLECTOR_FEEDERS: int = 256  # arch01: collector feeder cardinality DoS guard

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_PROHIBITED_SOURCE_TOKENS: tuple[str, ...] = ("solargis", "grdc")


class _NoAliasUniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects anchors, aliases, and duplicate mapping keys."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise ValueError("YAML aliases are prohibited in synthetic grid fixtures")
        peek_fn: Any = self.peek_event
        event = peek_fn()
        if getattr(event, "anchor", None) is not None:
            raise ValueError("YAML anchors are prohibited in synthetic grid fixtures")
        return super().compose_node(parent, index)


def _construct_unique_yaml_mapping(
    loader: _NoAliasUniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in synthetic grid fixture: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_NoAliasUniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_yaml_mapping,
)


def _require_sha256_hex(value: Any, field_name: str) -> str:
    cleaned = _require_non_empty_str(value, field_name)
    if len(cleaned) != _SHA256_HEX_LEN or not _SHA256_HEX_RE.fullmatch(cleaned):
        raise ValueError(f"{field_name} must be 64 lowercase hexadecimal chars")
    return cleaned


def _enforce_clean_text_hygiene(value: str, field_name: str) -> str:
    check_no_hold_withdrawal(
        value, f"analytics.grid.collector_and_fault_screen.{field_name}"
    )
    lowered = value.lower()
    for token in _PROHIBITED_SOURCE_TOKENS:
        if token in lowered:
            raise ValueError(
                f"{field_name} contains prohibited non-sovereign source token {token!r}"
            )
    return value


GridStrengthBand = Literal["STRONG", "MODERATE", "WEAK"]
ReactiveMode = Literal["unity_or_inductive", "capacitive_export"]


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string, got {type(value).__name__}")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be a non-empty string")
    return stripped


def _require_strict_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(
            f"{field_name} must be a strict boolean, got {type(value).__name__}"
        )
    return value


def _require_strict_int(
    value: Any, field_name: str, *, minimum: Optional[int] = None
) -> int:
    if (
        isinstance(value, bool)
        or type(value).__name__ == "bool_"
        or not isinstance(value, int)
    ):
        raise ValueError(
            f"{field_name} must be a strict integer, got {type(value).__name__}"
        )
    if minimum is not None and value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}, got {value}")
    return int(value)


def _require_finite_float(
    value: Any,
    field_name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
    maximum: Optional[float] = None,
) -> float:
    if (
        isinstance(value, bool)
        or type(value).__name__ == "bool_"
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
    ):
        raise ValueError(f"{field_name} must be a finite real number, got {value!r}")
    val = float(value)
    if strictly_positive and val <= 0.0:
        raise ValueError(f"{field_name} must be > 0, got {val!r}")
    if non_negative and val < 0.0:
        raise ValueError(f"{field_name} must be >= 0, got {val!r}")
    if maximum is not None and val > maximum:
        raise ValueError(f"{field_name} must be <= {maximum}, got {val!r}")
    return val


class CollectorScreeningThresholds(BaseModel):
    """Config-first electrical screening thresholds from ``conf/grid_collector_synthetic_fixture.yaml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_scr_weak_grid_threshold: float
    min_scr_strong_grid_threshold: float
    max_voltage_step_pct: float
    max_collector_loss_pct: float
    max_feeder_ampacity_loading_pct: float
    max_n1_transformer_loading_pct: float
    nominal_pf: float
    c_factor_max: float
    c_factor_min: float
    emergency_overload_factor: float

    @field_validator(
        "min_scr_weak_grid_threshold",
        "min_scr_strong_grid_threshold",
        "max_voltage_step_pct",
        "max_collector_loss_pct",
        "max_feeder_ampacity_loading_pct",
        "max_n1_transformer_loading_pct",
        "c_factor_max",
        "c_factor_min",
        "emergency_overload_factor",
        mode="before",
    )
    @classmethod
    def _validate_positive(cls, value: Any, info: Any) -> float:
        return _require_finite_float(
            value, str(info.field_name), strictly_positive=True
        )

    @field_validator("nominal_pf", mode="before")
    @classmethod
    def _validate_pf(cls, value: Any) -> float:
        return _require_finite_float(
            value, "nominal_pf", strictly_positive=True, maximum=_UNIT_PF
        )

    @model_validator(mode="after")
    def _validate_ordering(self) -> CollectorScreeningThresholds:
        if self.min_scr_strong_grid_threshold <= self.min_scr_weak_grid_threshold:
            raise ValueError(
                "min_scr_strong_grid_threshold must exceed min_scr_weak_grid_threshold"
            )
        if self.c_factor_max < self.c_factor_min:
            raise ValueError("c_factor_max must be >= c_factor_min")
        return self


class CollectorFeederSpec(BaseModel):
    """Single medium-voltage (MV) collector feeder string specification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feeder_id: str
    string_power_mw: float
    collector_voltage_kv: float
    power_factor: float
    cable_length_km: float
    cable_r_ohm_per_km: float
    cable_ampacity_a: float
    parallel_circuits: int

    @field_validator("feeder_id", mode="before")
    @classmethod
    def _validate_id(cls, value: Any) -> str:
        cleaned = _require_non_empty_str(value, "feeder_id")
        return _enforce_clean_text_hygiene(cleaned, "feeder_id")

    @field_validator(
        "string_power_mw",
        "collector_voltage_kv",
        "cable_length_km",
        "cable_r_ohm_per_km",
        "cable_ampacity_a",
        mode="before",
    )
    @classmethod
    def _validate_positive_floats(cls, value: Any, info: Any) -> float:
        return _require_finite_float(
            value, str(info.field_name), strictly_positive=True
        )

    @field_validator("power_factor", mode="before")
    @classmethod
    def _validate_pf(cls, value: Any) -> float:
        return _require_finite_float(
            value, "power_factor", strictly_positive=True, maximum=_UNIT_PF
        )

    @field_validator("parallel_circuits", mode="before")
    @classmethod
    def _validate_circuits(cls, value: Any) -> int:
        return _require_strict_int(value, "parallel_circuits", minimum=1)


class SubstationTransformerSpec(BaseModel):
    """Main HV/MV substation step-up transformer bank specification for N-1 thermal screening."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    transformer_count: int
    transformer_rating_mva: float
    emergency_overload_factor: Optional[float] = None

    @field_validator("transformer_count", mode="before")
    @classmethod
    def _validate_count(cls, value: Any) -> int:
        return _require_strict_int(value, "transformer_count", minimum=1)

    @field_validator("transformer_rating_mva", mode="before")
    @classmethod
    def _validate_rating(cls, value: Any) -> float:
        return _require_finite_float(
            value, "transformer_rating_mva", strictly_positive=True
        )

    @field_validator("emergency_overload_factor", mode="before")
    @classmethod
    def _validate_overload(cls, value: Any) -> Optional[float]:
        if value is None:
            return None
        return _require_finite_float(
            value, "emergency_overload_factor", strictly_positive=True
        )


class PoiFaultSpec(BaseModel):
    """Point-of-interconnection (POI) voltage, fault level (or symmetrical fault current), and X/R ratio."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    poi_voltage_kv: float
    poi_short_circuit_mva: Optional[float] = None
    poi_fault_current_ka: Optional[float] = None
    poi_x_over_r_ratio: float

    @field_validator("poi_voltage_kv", "poi_x_over_r_ratio", mode="before")
    @classmethod
    def _validate_positive(cls, value: Any, info: Any) -> float:
        return _require_finite_float(
            value, str(info.field_name), strictly_positive=True
        )

    @field_validator("poi_short_circuit_mva", "poi_fault_current_ka", mode="before")
    @classmethod
    def _validate_optional_positive(cls, value: Any, info: Any) -> Optional[float]:
        if value is None:
            return None
        return _require_finite_float(
            value, str(info.field_name), strictly_positive=True
        )

    @model_validator(mode="after")
    def _require_fault_basis(self) -> PoiFaultSpec:
        if self.poi_short_circuit_mva is None and self.poi_fault_current_ka is None:
            raise ValueError(
                "PoiFaultSpec requires either poi_short_circuit_mva or poi_fault_current_ka"
            )
        if (
            self.poi_short_circuit_mva is not None
            and self.poi_fault_current_ka is not None
        ):
            derived_mva = _SQRT_THREE * self.poi_voltage_kv * self.poi_fault_current_ka
            if not math.isclose(
                derived_mva, self.poi_short_circuit_mva, rel_tol=1e-4, abs_tol=1e-6
            ):
                raise ValueError(
                    "Inconsistent poi_short_circuit_mva and poi_fault_current_ka for poi_voltage_kv"
                )
        return self

    def resolved_short_circuit_mva(self) -> float:
        """Return three-phase symmetrical short-circuit apparent power S_sc (MVA)."""
        if self.poi_short_circuit_mva is not None:
            return self.poi_short_circuit_mva
        assert self.poi_fault_current_ka is not None
        return _SQRT_THREE * self.poi_voltage_kv * self.poi_fault_current_ka


class PlantInjectionSpec(BaseModel):
    """Rated plant active/apparent power and reactive power-factor operating point at POI."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    plant_rated_mw: float
    plant_rated_mva: Optional[float] = None
    power_factor: Optional[float] = None
    reactive_injection_mvar: Optional[float] = None
    reactive_mode: ReactiveMode = "unity_or_inductive"

    @field_validator("plant_rated_mw", mode="before")
    @classmethod
    def _validate_mw(cls, value: Any) -> float:
        return _require_finite_float(value, "plant_rated_mw", strictly_positive=True)

    @field_validator("plant_rated_mva", mode="before")
    @classmethod
    def _validate_mva(cls, value: Any) -> Optional[float]:
        if value is None:
            return None
        return _require_finite_float(value, "plant_rated_mva", strictly_positive=True)

    @field_validator("power_factor", mode="before")
    @classmethod
    def _validate_pf(cls, value: Any) -> Optional[float]:
        if value is None:
            return None
        return _require_finite_float(
            value, "power_factor", strictly_positive=True, maximum=_UNIT_PF
        )

    @field_validator("reactive_injection_mvar", mode="before")
    @classmethod
    def _validate_q(cls, value: Any) -> Optional[float]:
        if value is None:
            return None
        return _require_finite_float(value, "reactive_injection_mvar")

    @model_validator(mode="after")
    def _validate_apparent_power(self) -> PlantInjectionSpec:
        if (
            self.plant_rated_mva is not None
            and self.plant_rated_mva + 1e-9 < self.plant_rated_mw
        ):
            raise ValueError("plant_rated_mva must be >= plant_rated_mw")
        return self


class GridCollectorFaultFixture(BaseModel):
    """Validated config-first synthetic collector, transformer, and POI fault-level fixture."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: str
    fixture_id: str
    fixture_sha256: str
    data_classification: Literal["LABELLED_SYNTHETIC_FIXTURE"]
    synthetic_fixture: bool
    screening_tier: Literal["SCREENING_ONLY"]
    bankable: bool
    release_authorized: bool
    description: str
    thresholds: CollectorScreeningThresholds
    plant: PlantInjectionSpec
    poi: PoiFaultSpec
    substation_transformers: SubstationTransformerSpec
    collector_feeders: tuple[CollectorFeederSpec, ...]

    @field_validator("schema_id", mode="before")
    @classmethod
    def _validate_schema_id(cls, value: Any) -> str:
        return _require_non_empty_str(value, "schema_id")

    @field_validator("fixture_id", "description", mode="before")
    @classmethod
    def _validate_hygienic_strings(cls, value: Any, info: Any) -> str:
        fname = str(info.field_name)
        cleaned = _require_non_empty_str(value, fname)
        return _enforce_clean_text_hygiene(cleaned, fname)

    @field_validator("fixture_sha256", mode="before")
    @classmethod
    def _validate_sha(cls, value: Any) -> str:
        return _require_sha256_hex(value, "fixture_sha256")

    @field_validator(
        "synthetic_fixture", "bankable", "release_authorized", mode="before"
    )
    @classmethod
    def _validate_bools(cls, value: Any, info: Any) -> bool:
        return _require_strict_bool(value, str(info.field_name))

    @model_validator(mode="after")
    def _enforce_synthetic_non_reliance(self) -> GridCollectorFaultFixture:
        if self.schema_id != COLLECTOR_FAULT_FIXTURE_SCHEMA:
            raise ValueError(
                f"schema must equal {COLLECTOR_FAULT_FIXTURE_SCHEMA!r}, got {self.schema_id!r}"
            )
        if not self.synthetic_fixture:
            raise ValueError("synthetic_fixture must be True for GEO-SYN-2 fixtures")
        if self.bankable or self.release_authorized:
            raise ValueError(
                "bankable and release_authorized must both be False on synthetic screening fixtures"
            )
        if not self.collector_feeders:
            raise ValueError("collector_feeders must contain at least one feeder spec")
        if len(self.collector_feeders) > _MAX_COLLECTOR_FEEDERS:
            raise ValueError(
                f"collector_feeders count ({len(self.collector_feeders)}) exceeds maximum ({_MAX_COLLECTOR_FEEDERS})"
            )
        seen_ids: set[str] = set()
        for feeder in self.collector_feeders:
            if feeder.feeder_id in seen_ids:
                raise ValueError(
                    f"Duplicate feeder_id {feeder.feeder_id!r} in collector_feeders"
                )
            seen_ids.add(feeder.feeder_id)
        return self


class CollectorFeederScreenResult(BaseModel):
    """Per-feeder MV collector current, ampacity utilization, and 3-phase ohmic loss result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feeder_id: str
    string_power_mw: float
    string_apparent_mva: float
    collector_voltage_kv: float
    parallel_circuits: int
    per_circuit_current_a: float
    cable_ampacity_a: float
    ampacity_loading_pct: float
    equivalent_r_ohm: float
    feeder_loss_mw: float
    feeder_loss_pct: float
    ampacity_compliant: bool


class GridCollectorFaultScreenReport(BaseModel):
    """Deterministic closed-form collector, N-1 transformer, and POI fault-level screen receipt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fixture_id: str
    fixture_sha256: str
    plant_rated_mw: float
    plant_rated_mva: float
    poi_voltage_kv: float
    poi_short_circuit_mva: float
    poi_x_over_r_ratio: float
    scr_ratio: float
    fault_current_ka: float
    iec60909_ik_max_ka: float
    iec60909_ik_min_ka: float
    grid_strength_band: GridStrengthBand
    thevenin_z_ohm: float
    thevenin_r_ohm: float
    thevenin_x_ohm: float
    reactive_injection_mvar: float
    signed_voltage_step_pct: float
    voltage_step_pct: float
    feeder_results: tuple[CollectorFeederScreenResult, ...]
    total_feeder_power_mw: float
    total_collector_loss_mw: float
    collector_loss_pct: float
    transformer_count: int
    transformer_rating_mva: float
    normal_transformer_loading_pct: float
    n1_transformer_loading_pct: Optional[float]
    n1_compliant: bool
    violations: tuple[str, ...]
    feasible_for_screening: bool
    data_classification: Literal["LABELLED_SYNTHETIC_FIXTURE"] = (
        LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION
    )
    screening_tier: Literal["SCREENING_ONLY"] = SCREENING_ONLY_TIER
    bankable: bool = False
    release_authorized: bool = False
    hold_union: list[str] = Field(default_factory=lambda: list(HOLD_UNION))
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE

    @field_validator("fixture_id", mode="before")
    @classmethod
    def _validate_report_fixture_id(cls, value: Any) -> str:
        cleaned = _require_non_empty_str(value, "fixture_id")
        return _enforce_clean_text_hygiene(cleaned, "fixture_id")

    @field_validator("fixture_sha256", mode="before")
    @classmethod
    def _validate_report_sha(cls, value: Any) -> str:
        return _require_sha256_hex(value, "fixture_sha256")

    @field_validator(
        "bankable",
        "release_authorized",
        "n1_compliant",
        "feasible_for_screening",
        mode="before",
    )
    @classmethod
    def _validate_strict_bools(cls, value: Any, info: Any) -> bool:
        return _require_strict_bool(value, str(info.field_name))

    @model_validator(mode="after")
    def _enforce_hold_and_synthetic_invariants(self) -> GridCollectorFaultScreenReport:
        expected_feasible = len(self.violations) == 0
        if self.feasible_for_screening != expected_feasible:
            raise ValueError(
                f"feasible_for_screening ({self.feasible_for_screening}) is inconsistent with "
                f"violations ({self.violations!r}); expected {expected_feasible}"
            )
        if self.bankable:
            raise ValueError(
                f"bankable=True is forbidden while HOLD_UNION {HOLD_UNION!r} is active"
            )
        if self.release_authorized:
            raise ValueError(
                f"release_authorized=True is forbidden while HOLD_UNION {HOLD_UNION!r} is active"
            )
        if tuple(self.hold_union) != HOLD_UNION:
            raise ValueError(f"hold_union must match active HOLD_UNION {HOLD_UNION!r}")
        check_no_hold_withdrawal(
            self.non_reliance_notice,
            "analytics.grid.collector_and_fault_screen.GridCollectorFaultScreenReport",
        )
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
            )
        return self


def load_collector_fault_fixture(
    path: Path = DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH,
) -> GridCollectorFaultFixture:
    """Load, hash, and strictly validate a synthetic collector/fault screening YAML fixture."""
    target = Path(path)
    stat_size = target.stat().st_size
    if stat_size > _MAX_FIXTURE_FILE_BYTES:
        raise ValueError(
            f"{target}: fixture file size ({stat_size} bytes) exceeds maximum ({_MAX_FIXTURE_FILE_BYTES} bytes)"
        )
    raw_bytes = target.read_bytes()
    if len(raw_bytes) > _MAX_FIXTURE_FILE_BYTES:
        raise ValueError(
            f"{target}: fixture payload ({len(raw_bytes)} bytes) exceeds maximum ({_MAX_FIXTURE_FILE_BYTES} bytes)"
        )
    fixture_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        parsed = yaml.load(  # nosec B506 - _NoAliasUniqueSafeLoader subclasses yaml.SafeLoader
            raw_bytes.decode("utf-8"), Loader=_NoAliasUniqueSafeLoader
        )
    except yaml.YAMLError as exc:
        raise ValueError(f"{target}: malformed YAML fixture: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise ValueError(f"{target}: fixture root must be a YAML mapping")

    expected_keys = {
        "schema",
        "fixture_id",
        "data_classification",
        "synthetic_fixture",
        "screening_tier",
        "bankable",
        "release_authorized",
        "description",
        "thresholds",
        "plant",
        "poi",
        "substation_transformers",
        "collector_feeders",
    }
    unknown = sorted(set(parsed.keys()) - expected_keys)
    if unknown:
        raise ValueError(f"{target}: unexpected top-level keys {unknown}")
    missing = sorted(expected_keys - set(parsed.keys()))
    if missing:
        raise ValueError(f"{target}: missing required top-level keys {missing}")

    feeders_raw = parsed["collector_feeders"]
    if not isinstance(feeders_raw, Sequence) or isinstance(feeders_raw, (str, bytes)):
        raise ValueError(f"{target}: collector_feeders must be a sequence of mappings")
    if len(feeders_raw) > _MAX_COLLECTOR_FEEDERS:
        raise ValueError(
            f"{target}: collector_feeders count ({len(feeders_raw)}) exceeds maximum ({_MAX_COLLECTOR_FEEDERS})"
        )

    return GridCollectorFaultFixture(
        schema_id=parsed["schema"],
        fixture_id=parsed["fixture_id"],
        fixture_sha256=fixture_sha256,
        data_classification=parsed["data_classification"],
        synthetic_fixture=parsed["synthetic_fixture"],
        screening_tier=parsed["screening_tier"],
        bankable=parsed["bankable"],
        release_authorized=parsed["release_authorized"],
        description=parsed["description"],
        thresholds=CollectorScreeningThresholds.model_validate(parsed["thresholds"]),
        plant=PlantInjectionSpec.model_validate(parsed["plant"]),
        poi=PoiFaultSpec.model_validate(parsed["poi"]),
        substation_transformers=SubstationTransformerSpec.model_validate(
            parsed["substation_transformers"]
        ),
        collector_feeders=tuple(
            CollectorFeederSpec.model_validate(item) for item in feeders_raw
        ),
    )


def classify_scr_band(
    scr_ratio: float,
    *,
    weak_below: float,
    strong_at_or_above: float,
) -> GridStrengthBand:
    """Classify Short-Circuit Ratio into ``WEAK``, ``MODERATE``, or ``STRONG`` bands."""
    scr = _require_finite_float(scr_ratio, "scr_ratio", strictly_positive=True)
    weak = _require_finite_float(weak_below, "weak_below", strictly_positive=True)
    strong = _require_finite_float(
        strong_at_or_above, "strong_at_or_above", strictly_positive=True
    )
    if strong <= weak:
        raise ValueError("strong_at_or_above must exceed weak_below")
    if scr < weak:
        return "WEAK"
    if scr >= strong:
        return "STRONG"
    return "MODERATE"


def decompose_thevenin_impedance(
    *,
    poi_voltage_kv: float,
    poi_short_circuit_mva: float,
    poi_x_over_r_ratio: float,
) -> tuple[float, float, float]:
    """Return ``(Z_th_ohm, R_th_ohm, X_th_ohm)`` at POI nominal voltage from ``S_sc`` and ``X/R``."""
    v_kv = _require_finite_float(
        poi_voltage_kv, "poi_voltage_kv", strictly_positive=True
    )
    s_sc_mva = _require_finite_float(
        poi_short_circuit_mva, "poi_short_circuit_mva", strictly_positive=True
    )
    xr = _require_finite_float(
        poi_x_over_r_ratio, "poi_x_over_r_ratio", strictly_positive=True
    )
    # (kV)^2 / MVA == Ohms in consistent three-phase SI units.
    z_th = (v_kv * v_kv) / s_sc_mva
    r_th = z_th / math.sqrt(1.0 + xr * xr)
    x_th = r_th * xr
    return z_th, r_th, x_th


def compute_steady_state_voltage_step_pct(
    *,
    active_power_mw: float,
    reactive_power_mvar: float,
    thevenin_r_ohm: float,
    thevenin_x_ohm: float,
    poi_voltage_kv: float,
) -> float:
    """Compute signed first-order steady-state POI voltage step ``100 * (P*R + Q*X) / V^2`` (%)."""
    p_mw = _require_finite_float(active_power_mw, "active_power_mw", non_negative=True)
    q_mvar = _require_finite_float(reactive_power_mvar, "reactive_power_mvar")
    r_ohm = _require_finite_float(thevenin_r_ohm, "thevenin_r_ohm", non_negative=True)
    x_ohm = _require_finite_float(thevenin_x_ohm, "thevenin_x_ohm", non_negative=True)
    v_kv = _require_finite_float(
        poi_voltage_kv, "poi_voltage_kv", strictly_positive=True
    )
    return _PCT_SCALE * (p_mw * r_ohm + q_mvar * x_ohm) / (v_kv * v_kv)


def screen_mv_collector_feeder(
    feeder: CollectorFeederSpec,
    *,
    max_ampacity_loading_pct: float,
) -> CollectorFeederScreenResult:
    """Evaluate per-circuit current, ampacity utilization, and 3-phase I^2*R ohmic loss for one MV feeder."""
    amp_ceiling = _require_finite_float(
        max_ampacity_loading_pct, "max_ampacity_loading_pct", strictly_positive=True
    )
    apparent_mva = feeder.string_power_mw / feeder.power_factor
    # S (MVA) * 1000 / (sqrt(3) * V_kV * n_circuits) -> Amperes per parallel circuit.
    per_circuit_current_a = (apparent_mva * _AMPS_PER_KA) / (
        _SQRT_THREE * feeder.collector_voltage_kv * feeder.parallel_circuits
    )
    ampacity_loading_pct = _PCT_SCALE * (
        per_circuit_current_a / feeder.cable_ampacity_a
    )
    per_circuit_r_ohm = feeder.cable_r_ohm_per_km * feeder.cable_length_km
    equivalent_r_ohm = per_circuit_r_ohm / feeder.parallel_circuits
    # Total three-phase loss across n_circuits, each carrying I:
    # n * (3 * I^2 * R_circuit) == 3 * (n * I)^2 * (R_circuit / n).
    total_current_a = per_circuit_current_a * feeder.parallel_circuits
    loss_watts = (
        _THREE_PHASE_FACTOR * (total_current_a * total_current_a) * equivalent_r_ohm
    )
    loss_mw = loss_watts / _WATTS_PER_MW
    loss_pct = _PCT_SCALE * (loss_mw / feeder.string_power_mw)
    return CollectorFeederScreenResult(
        feeder_id=feeder.feeder_id,
        string_power_mw=feeder.string_power_mw,
        string_apparent_mva=apparent_mva,
        collector_voltage_kv=feeder.collector_voltage_kv,
        parallel_circuits=feeder.parallel_circuits,
        per_circuit_current_a=per_circuit_current_a,
        cable_ampacity_a=feeder.cable_ampacity_a,
        ampacity_loading_pct=ampacity_loading_pct,
        equivalent_r_ohm=equivalent_r_ohm,
        feeder_loss_mw=loss_mw,
        feeder_loss_pct=loss_pct,
        ampacity_compliant=ampacity_loading_pct <= amp_ceiling,
    )


def run_collector_and_fault_screen(
    fixture: Optional[GridCollectorFaultFixture] = None,
    *,
    fixture_path: Path = DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH,
) -> GridCollectorFaultScreenReport:
    """Execute closed-form IEC 60909 SCR/fault, voltage-step, MV collector loss, and N-1 transformer screen."""
    fx = fixture if fixture is not None else load_collector_fault_fixture(fixture_path)
    thresholds = fx.thresholds
    plant = fx.plant
    poi = fx.poi
    tx = fx.substation_transformers

    eff_pf = (
        plant.power_factor if plant.power_factor is not None else thresholds.nominal_pf
    )
    plant_rated_mva = (
        plant.plant_rated_mva
        if plant.plant_rated_mva is not None
        else plant.plant_rated_mw / eff_pf
    )

    if plant.reactive_injection_mvar is not None:
        q_mvar = plant.reactive_injection_mvar
    elif plant.reactive_mode == "capacitive_export":
        phi = math.acos(min(_UNIT_PF, eff_pf))
        q_mvar = plant.plant_rated_mw * math.tan(phi)
    else:
        q_mvar = 0.0

    # 1. IEC 60909 Short-Circuit Ratio & Fault Current.
    s_sc_mva = poi.resolved_short_circuit_mva()
    scr_ratio = s_sc_mva / plant_rated_mva
    fault_current_ka = s_sc_mva / (_SQRT_THREE * poi.poi_voltage_kv)
    iec_ik_max_ka = fault_current_ka * thresholds.c_factor_max
    iec_ik_min_ka = fault_current_ka * thresholds.c_factor_min
    strength_band = classify_scr_band(
        scr_ratio,
        weak_below=thresholds.min_scr_weak_grid_threshold,
        strong_at_or_above=thresholds.min_scr_strong_grid_threshold,
    )

    # 2. Thevenin X/R Decomposition & Steady-State Voltage Step.
    z_th, r_th, x_th = decompose_thevenin_impedance(
        poi_voltage_kv=poi.poi_voltage_kv,
        poi_short_circuit_mva=s_sc_mva,
        poi_x_over_r_ratio=poi.poi_x_over_r_ratio,
    )
    signed_dv_pct = compute_steady_state_voltage_step_pct(
        active_power_mw=plant.plant_rated_mw,
        reactive_power_mvar=q_mvar,
        thevenin_r_ohm=r_th,
        thevenin_x_ohm=x_th,
        poi_voltage_kv=poi.poi_voltage_kv,
    )
    dv_mag_pct = abs(signed_dv_pct)

    # 3. MV Collector Feeder Cable Loss & Ampacity Model.
    feeder_results = tuple(
        screen_mv_collector_feeder(
            f, max_ampacity_loading_pct=thresholds.max_feeder_ampacity_loading_pct
        )
        for f in fx.collector_feeders
    )
    total_feeder_power_mw = sum(r.string_power_mw for r in feeder_results)
    total_collector_loss_mw = sum(r.feeder_loss_mw for r in feeder_results)
    collector_loss_pct = _PCT_SCALE * (total_collector_loss_mw / plant.plant_rated_mw)

    # 4. N-1 Substation Main Transformer Thermal Screen.
    eff_overload = (
        tx.emergency_overload_factor
        if tx.emergency_overload_factor is not None
        else thresholds.emergency_overload_factor
    )
    normal_tx_loading_pct = _PCT_SCALE * (
        plant_rated_mva / (tx.transformer_count * tx.transformer_rating_mva)
    )

    violations: list[str] = []
    if strength_band == "WEAK":
        violations.append("SCR_BELOW_WEAK_GRID_THRESHOLD")
    if dv_mag_pct > thresholds.max_voltage_step_pct:
        violations.append("VOLTAGE_STEP_EXCEEDS_LIMIT")
    for fr in feeder_results:
        if not fr.ampacity_compliant:
            violations.append(f"FEEDER_AMPACITY_EXCEEDED:{fr.feeder_id}")
    if collector_loss_pct > thresholds.max_collector_loss_pct:
        violations.append("COLLECTOR_OHMIC_LOSS_EXCEEDS_LIMIT")

    n1_tx_loading_pct: Optional[float]
    if tx.transformer_count < _MIN_N1_REDUNDANT_COUNT:
        n1_tx_loading_pct = None
        n1_compliant = False
        violations.append("N1_SINGLE_TRANSFORMER_NO_REDUNDANCY")
    else:
        remaining_capacity_mva = (
            (tx.transformer_count - 1) * tx.transformer_rating_mva * eff_overload
        )
        n1_tx_loading_pct = _PCT_SCALE * (plant_rated_mva / remaining_capacity_mva)
        n1_compliant = n1_tx_loading_pct <= thresholds.max_n1_transformer_loading_pct
        if not n1_compliant:
            violations.append("N1_TRANSFORMER_THERMAL_OVERLOAD")

    return GridCollectorFaultScreenReport(
        fixture_id=fx.fixture_id,
        fixture_sha256=fx.fixture_sha256,
        plant_rated_mw=plant.plant_rated_mw,
        plant_rated_mva=plant_rated_mva,
        poi_voltage_kv=poi.poi_voltage_kv,
        poi_short_circuit_mva=s_sc_mva,
        poi_x_over_r_ratio=poi.poi_x_over_r_ratio,
        scr_ratio=scr_ratio,
        fault_current_ka=fault_current_ka,
        iec60909_ik_max_ka=iec_ik_max_ka,
        iec60909_ik_min_ka=iec_ik_min_ka,
        grid_strength_band=strength_band,
        thevenin_z_ohm=z_th,
        thevenin_r_ohm=r_th,
        thevenin_x_ohm=x_th,
        reactive_injection_mvar=q_mvar,
        signed_voltage_step_pct=signed_dv_pct,
        voltage_step_pct=dv_mag_pct,
        feeder_results=feeder_results,
        total_feeder_power_mw=total_feeder_power_mw,
        total_collector_loss_mw=total_collector_loss_mw,
        collector_loss_pct=collector_loss_pct,
        transformer_count=tx.transformer_count,
        transformer_rating_mva=tx.transformer_rating_mva,
        normal_transformer_loading_pct=normal_tx_loading_pct,
        n1_transformer_loading_pct=n1_tx_loading_pct,
        n1_compliant=n1_compliant,
        violations=tuple(violations),
        feasible_for_screening=(len(violations) == 0),
        data_classification=LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION,
        screening_tier=SCREENING_ONLY_TIER,
        bankable=False,
        release_authorized=False,
        hold_union=list(HOLD_UNION),
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
    )


__all__ = [
    "COLLECTOR_FAULT_FIXTURE_SCHEMA",
    "CollectorFeederScreenResult",
    "CollectorFeederSpec",
    "CollectorScreeningThresholds",
    "DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH",
    "GridCollectorFaultFixture",
    "GridCollectorFaultScreenReport",
    "GridStrengthBand",
    "LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION",
    "PlantInjectionSpec",
    "PoiFaultSpec",
    "ReactiveMode",
    "SCREENING_ONLY_TIER",
    "SubstationTransformerSpec",
    "classify_scr_band",
    "compute_steady_state_voltage_step_pct",
    "decompose_thevenin_impedance",
    "load_collector_fault_fixture",
    "run_collector_and_fault_screen",
    "screen_mv_collector_feeder",
]

if __name__ == "__main__":  # pragma: no cover
    print(run_collector_and_fault_screen().model_dump_json(indent=2))
