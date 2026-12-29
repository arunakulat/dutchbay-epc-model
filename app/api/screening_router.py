"""Versioned REST router for open-data site screening badges and measurement QA/QC (#3056)."""

from __future__ import annotations

import base64
import binascii
import csv
import math
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.measurement_qc import (
    InstrumentKind,
    MeasurementQcReceipt,
    run_measurement_qc,
)
from analytics.open_data_screening import (
    OpenDataSourceSpec,
    SiteScreeningPortfolio,
    TechnologyKind,
    evaluate_site_screening_badges,
    load_open_data_registry,
)
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)
from app.api.auth import get_current_subject

router = APIRouter(tags=["screening"])

_MAX_MEASUREMENT_CSV_BYTES: int = (
    2 * 1024 * 1024
)  # arch01: 2 MiB measurement QC upload cap
_HTTP_413_PAYLOAD_TOO_LARGE = 413  # arch01: HTTP Payload Too Large status code
_HTTP_422_UNPROCESSABLE = 422  # arch01: HTTP Unprocessable Content status code
_LAT_MIN = -90.0  # arch01: WGS-84 south pole bound
_LAT_MAX = 90.0  # arch01: WGS-84 north pole bound
_LON_MIN = -180.0  # arch01: WGS-84 west antimeridian bound
_LON_MAX = 180.0  # arch01: WGS-84 east antimeridian bound
_MAX_KNOWN_BYO_SOURCES = 64  # arch01: API cardinality bound for BYO source labels
_MAX_BYO_SOURCE_NAME_LEN = 128  # arch01: API max string length per BYO source label
_MIN_EXPECTED_INTERVAL_SECONDS = (
    1e-3  # arch01: 1 ms physical floor for measurement sampling interval
)


def _reject_bool(value: Any, field_name: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric, not bool")
    return value


class ScreeningSourcesResponse(BaseModel):
    """Commercial-safe sovereign open-data screening source catalogue."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sources: tuple[OpenDataSourceSpec, ...]
    count: int
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    bankable: bool = False
    release_authorized: bool = False

    @model_validator(mode="after")
    def _validate_non_reliance(self) -> ScreeningSourcesResponse:
        if HOLD_UNION and (self.bankable or self.release_authorized):
            raise ValueError(
                "bankable=True or release_authorized=True forbidden while HOLD_UNION is active"
            )
        if self.hold_union != HOLD_UNION:
            raise ValueError(f"hold_union must match {HOLD_UNION!r}")
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
            )
        check_no_hold_withdrawal(
            self.non_reliance_notice, "ScreeningSourcesResponse.non_reliance_notice"
        )
        return self


class ScreeningBadgesRequest(BaseModel):
    """Site coordinates, technology, and optional customer BYO measurement labels."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    latitude: float
    longitude: float
    technology: TechnologyKind
    known_byo_sources: list[
        Annotated[str, Field(min_length=1, max_length=_MAX_BYO_SOURCE_NAME_LEN)]
    ] = Field(default_factory=list, max_length=_MAX_KNOWN_BYO_SOURCES)

    @field_validator("latitude", "longitude", mode="before")
    @classmethod
    def _reject_bool_coords(cls, value: Any, info: Any) -> Any:
        return _reject_bool(value, str(info.field_name))

    @model_validator(mode="after")
    def _validate_coords(self) -> ScreeningBadgesRequest:
        if (
            not math.isfinite(self.latitude)
            or self.latitude < _LAT_MIN
            or self.latitude > _LAT_MAX
        ):
            raise ValueError("latitude must be finite within [-90, 90]")
        if (
            not math.isfinite(self.longitude)
            or self.longitude < _LON_MIN
            or self.longitude > _LON_MAX
        ):
            raise ValueError("longitude must be finite within [-180, 180]")
        return self


class MeasurementQcRequest(BaseModel):
    """JSON payload carrying inline CSV text or base64 CSV bytes for QA/QC."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str
    instrument: InstrumentKind
    csv_text: Optional[str] = None
    csv_base64: Optional[str] = None
    timestamp_column: str = "timestamp_utc"
    value_column: str = "value"
    expected_interval_seconds: Optional[float] = Field(
        default=None, ge=_MIN_EXPECTED_INTERVAL_SECONDS
    )

    @field_validator("expected_interval_seconds", mode="before")
    @classmethod
    def _reject_bool_interval(cls, value: Any, info: Any) -> Any:
        if value is None:
            return None
        return _reject_bool(value, str(info.field_name))

    @field_validator("expected_interval_seconds", mode="after")
    @classmethod
    def _reject_non_finite_interval(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not math.isfinite(value):
            raise ValueError("expected_interval_seconds must be finite")
        return value

    @model_validator(mode="after")
    def _validate_exactly_one_payload(self) -> MeasurementQcRequest:
        has_text = self.csv_text is not None
        has_b64 = self.csv_base64 is not None
        if has_text == has_b64:
            raise ValueError("Provide exactly one of 'csv_text' or 'csv_base64'.")
        return self


@router.get(
    "/screening/sources",
    response_model=ScreeningSourcesResponse,
    operation_id="list_screening_sources",
)
def list_screening_sources(
    subject: str = Depends(get_current_subject),
) -> ScreeningSourcesResponse:
    """List sovereign commercial-safe open-data screening sources (auth-gated)."""
    del subject
    registry = load_open_data_registry()
    sources = tuple(registry.values())
    return ScreeningSourcesResponse(sources=sources, count=len(sources))


@router.post(
    "/screening/badges",
    response_model=SiteScreeningPortfolio,
    operation_id="evaluate_screening_badges",
)
def evaluate_screening_badges_endpoint(
    payload: ScreeningBadgesRequest,
    subject: str = Depends(get_current_subject),
) -> SiteScreeningPortfolio:
    """Evaluate known/modelled/missing screening badges for a candidate site."""
    del subject
    try:
        return evaluate_site_screening_badges(
            latitude=payload.latitude,
            longitude=payload.longitude,
            technology=payload.technology,
            known_byo_sources=payload.known_byo_sources,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=_HTTP_422_UNPROCESSABLE,
            detail=str(exc),
        ) from exc


@router.post(
    "/measurements/qc",
    response_model=MeasurementQcReceipt,
    operation_id="run_measurement_qc_upload",
)
def run_measurement_qc_endpoint(
    payload: MeasurementQcRequest,
    subject: str = Depends(get_current_subject),
) -> MeasurementQcReceipt:
    """Run automated QA/QC on a customer BYO measurement CSV (JSON text or base64)."""
    del subject
    if payload.csv_text is not None:
        raw_bytes = payload.csv_text.encode("utf-8")
        if len(raw_bytes) > _MAX_MEASUREMENT_CSV_BYTES:
            raise HTTPException(
                status_code=_HTTP_413_PAYLOAD_TOO_LARGE,
                detail="Measurement CSV payload exceeds 2 MiB maximum size.",
            )
    else:
        assert payload.csv_base64 is not None
        # Reject clearly oversized base64 strings before decoding (~4/3 expansion).
        if len(payload.csv_base64) > _MAX_MEASUREMENT_CSV_BYTES * 2:
            raise HTTPException(
                status_code=_HTTP_413_PAYLOAD_TOO_LARGE,
                detail="Measurement CSV payload exceeds 2 MiB maximum size.",
            )
        try:
            raw_bytes = base64.b64decode(payload.csv_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(
                status_code=_HTTP_422_UNPROCESSABLE,
                detail="Invalid base64 CSV payload.",
            ) from exc
        if len(raw_bytes) > _MAX_MEASUREMENT_CSV_BYTES:
            raise HTTPException(
                status_code=_HTTP_413_PAYLOAD_TOO_LARGE,
                detail="Measurement CSV payload exceeds 2 MiB maximum size.",
            )

    try:
        return run_measurement_qc(
            raw_bytes,
            filename=payload.filename,
            instrument=payload.instrument,
            timestamp_column=payload.timestamp_column,
            value_column=payload.value_column,
            expected_interval_seconds=payload.expected_interval_seconds,
        )
    except csv.Error as exc:
        raise HTTPException(
            status_code=_HTTP_422_UNPROCESSABLE,
            detail="Malformed Measurement CSV or field exceeds maximum cell length.",
        ) from exc
    except OverflowError as exc:
        raise HTTPException(
            status_code=_HTTP_422_UNPROCESSABLE,
            detail="Measurement CSV timestamp or interval exceeds supported range.",
        ) from exc
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=_HTTP_422_UNPROCESSABLE,
            detail=str(exc),
        ) from exc


__all__ = [
    "MeasurementQcRequest",
    "ScreeningBadgesRequest",
    "ScreeningSourcesResponse",
    "evaluate_screening_badges_endpoint",
    "list_screening_sources",
    "router",
    "run_measurement_qc_endpoint",
]
