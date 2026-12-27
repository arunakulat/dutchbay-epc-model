"""Strict opt-in hourly-v1 timestamp precision and replay qualification (#2350).

Standalone qualification and replay-verification helpers for inherited hourly-v1
``ChronologicalDispatchInput``, ``DispatchStep``, and ``DispatchLedger``
receipts without modifying ``analytics/storage_dispatch.py`` or
``analytics/storage_dispatch_contracts.py`` (preventing overlap with #2347).

Default-off and non-financial: preserves legitimate v1 receipts, never silently
coerces timestamps, and never retroactively blesses historical digests.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from analytics.storage_dispatch_contracts import (
    ChronologicalDispatchInput,
    DispatchLedger,
    DispatchStep,
)

# Canonical ISO-8601 UTC timestamp with at most 6 fractional digits (microseconds)
# and explicit 'Z' or '+00:00' zero offset (rejects sub-microsecond truncation
# and sub-second offset strings such as '+00:00:00.1').
_STRICT_UTC_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.(\d{1,6}))?(?:Z|\+00:00)$"
)


class DispatchTimestampQualificationError(ValueError):
    """Fail-closed error for non-replayable or precision-lossy dispatch timestamps."""


def qualify_utc_timestamp(value: object, *, label: str = "timestamp_utc") -> datetime:
    """Validate a strict UTC timestamp without silent truncation or subclass tricks.

    Accepts either:
    - an exact ``datetime`` instance (``type(value) is datetime``, rejecting
      subclasses whose ``isoformat()`` or ``utcoffset()`` may emit non-replayable
      digests), with ``tzinfo`` at zero UTC offset, or
    - a canonical ISO-8601 UTC string with at most 6 fractional digits
      (microseconds) and explicit ``Z`` or ``+00:00`` suffix.

    Always returns a plain ``datetime`` with ``tzinfo=timezone.utc``.
    """
    if isinstance(value, str):
        if _STRICT_UTC_ISO_RE.fullmatch(value) is None:
            raise DispatchTimestampQualificationError(
                f"{label} must be a canonical ISO-8601 UTC timestamp with at most "
                "microsecond precision and explicit Z or +00:00 offset."
            )
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DispatchTimestampQualificationError(
                f"{label} is not a valid calendar UTC timestamp."
            ) from exc
        if type(parsed) is not datetime or parsed.utcoffset() != timedelta(0):
            raise DispatchTimestampQualificationError(
                f"{label} did not parse to a plain UTC datetime."
            )
        return parsed.astimezone(timezone.utc)

    if type(value) is not datetime:
        raise DispatchTimestampQualificationError(
            f"{label} must be an exact datetime (subclasses and non-datetimes rejected)."
        )
    offset = value.utcoffset()
    if offset is None or offset != timedelta(0):
        raise DispatchTimestampQualificationError(
            f"{label} must be timezone-aware with exact UTC offset 0."
        )
    return datetime(
        value.year,
        value.month,
        value.day,
        value.hour,
        value.minute,
        value.second,
        value.microsecond,
        tzinfo=timezone.utc,
    )


def qualify_raw_mapping_timestamps(raw: Mapping[str, Any]) -> tuple[datetime, ...]:
    """Validate raw ``timestamps_utc`` entries before ``ChronologicalDispatchInput.from_mapping``."""
    if not isinstance(raw, Mapping):
        raise DispatchTimestampQualificationError(
            "raw dispatch input must be a mapping."
        )
    raw_ts = raw.get("timestamps_utc")
    if not isinstance(raw_ts, (list, tuple)) or not raw_ts:
        raise DispatchTimestampQualificationError(
            "timestamps_utc must be a non-empty sequence."
        )
    qualified = tuple(
        qualify_utc_timestamp(item, label=f"timestamps_utc[{idx}]")
        for idx, item in enumerate(raw_ts)
    )
    for idx, (earlier, later) in enumerate(zip(qualified, qualified[1:], strict=False)):
        if later - earlier != timedelta(hours=1):
            raise DispatchTimestampQualificationError(
                f"timestamps_utc[{idx}..{idx + 1}] must be strictly consecutive hourly UTC."
            )
    return qualified


def qualify_dispatch_input(inputs: ChronologicalDispatchInput) -> str:
    """Qualify an inherited hourly-v1 ``ChronologicalDispatchInput`` and verify digest replay."""
    if type(inputs) is not ChronologicalDispatchInput:
        raise DispatchTimestampQualificationError(
            "inputs must be an exact ChronologicalDispatchInput instance."
        )
    inputs.__post_init__()
    for idx, ts in enumerate(inputs.timestamps_utc):
        if type(ts) is not datetime:
            raise DispatchTimestampQualificationError(
                f"timestamps_utc[{idx}] must be an exact datetime (subclasses rejected)."
            )
        qualify_utc_timestamp(ts, label=f"timestamps_utc[{idx}]")

    dumped = inputs.model_dump()
    qualify_raw_mapping_timestamps(dumped)
    replayed = ChronologicalDispatchInput.from_mapping(dumped)
    original_sha = inputs.sha256
    replayed_sha = replayed.sha256
    if original_sha != replayed_sha:
        raise DispatchTimestampQualificationError(
            f"canonical input digest replay mismatch: {original_sha} != {replayed_sha}"
        )
    canonical_bytes = json.dumps(
        dumped, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if hashlib.sha256(canonical_bytes).hexdigest() != original_sha:
        raise DispatchTimestampQualificationError(
            "canonical JSON digest disagrees with inputs.sha256."
        )
    return original_sha


def qualify_dispatch_step(
    step: DispatchStep,
    *,
    expected_timestamp_utc: datetime | None = None,
) -> datetime:
    """Reject forged, subclassed, non-UTC, or misaligned ``DispatchStep`` timestamps."""
    if type(step) is not DispatchStep:
        raise DispatchTimestampQualificationError(
            "step must be an exact DispatchStep instance."
        )
    if type(step.timestamp_utc) is not datetime:
        raise DispatchTimestampQualificationError(
            "DispatchStep.timestamp_utc must be an exact datetime (strings and subclasses rejected)."
        )
    qualified = qualify_utc_timestamp(
        step.timestamp_utc, label="DispatchStep.timestamp_utc"
    )
    step.__post_init__()
    if expected_timestamp_utc is not None:
        expected = qualify_utc_timestamp(
            expected_timestamp_utc, label="expected_timestamp_utc"
        )
        if qualified != expected:
            raise DispatchTimestampQualificationError(
                f"DispatchStep.timestamp_utc mismatch: {qualified.isoformat()} != {expected.isoformat()}"
            )
    return qualified


@dataclass(frozen=True)
class DispatchV1QualificationReceipt:
    """Immutable read-only qualification receipt for an inherited hourly-v1 ledger."""

    schema: str
    receipt_version: str
    qualification_mode: str
    input_sha256: str
    replayed_input_sha256: str
    step_count: int
    first_timestamp_utc: str
    last_timestamp_utc: str
    bankable: bool = False
    retroactive_blessing: bool = False

    def __post_init__(self) -> None:
        if type(self.bankable) is not bool or self.bankable is not False:
            raise DispatchTimestampQualificationError(
                "DispatchV1QualificationReceipt.bankable must remain False."
            )
        if (
            type(self.retroactive_blessing) is not bool
            or self.retroactive_blessing is not False
        ):
            raise DispatchTimestampQualificationError(
                "DispatchV1QualificationReceipt.retroactive_blessing must remain False."
            )
        if type(self.step_count) is not int or self.step_count < 1:
            raise DispatchTimestampQualificationError(
                "DispatchV1QualificationReceipt.step_count must be an exact int >= 1."
            )
        if (
            not isinstance(self.input_sha256, str)
            or len(self.input_sha256) != 64
            or self.input_sha256 != self.replayed_input_sha256
        ):
            raise DispatchTimestampQualificationError(
                "DispatchV1QualificationReceipt requires matching 64-hex input_sha256 and replayed_input_sha256."
            )


def qualify_dispatch_ledger(ledger: DispatchLedger) -> DispatchV1QualificationReceipt:
    """Qualify an inherited hourly-v1 ``DispatchLedger`` for strict timestamp and digest replay."""
    if type(ledger) is not DispatchLedger:
        raise DispatchTimestampQualificationError(
            "ledger must be an exact DispatchLedger instance."
        )
    ledger.__post_init__()
    input_sha = qualify_dispatch_input(ledger.inputs)

    for idx, step in enumerate(ledger.steps):
        qualify_dispatch_step(
            step, expected_timestamp_utc=ledger.inputs.timestamps_utc[idx]
        )

    dumped = ledger.model_dump()
    if dumped.get("schema") != "dutchbay.chronological_dispatch.v1":
        raise DispatchTimestampQualificationError("unexpected dispatch ledger schema.")
    if dumped.get("input_sha256") != input_sha:
        raise DispatchTimestampQualificationError(
            "ledger model_dump input_sha256 mismatch."
        )

    replayed_input = ChronologicalDispatchInput.from_mapping(dumped["inputs"])
    replayed_sha = qualify_dispatch_input(replayed_input)
    if replayed_sha != input_sha:
        raise DispatchTimestampQualificationError(
            "ledger round-trip input_sha256 replay mismatch."
        )

    dumped_steps = dumped.get("steps")
    if not isinstance(dumped_steps, list) or len(dumped_steps) != len(ledger.steps):
        raise DispatchTimestampQualificationError("ledger dumped steps malformed.")
    for idx, dumped_step in enumerate(dumped_steps):
        if not isinstance(dumped_step, Mapping):
            raise DispatchTimestampQualificationError(
                f"dumped step[{idx}] is not a mapping."
            )
        step_ts = qualify_utc_timestamp(
            dumped_step.get("timestamp_utc"), label=f"dumped.steps[{idx}].timestamp_utc"
        )
        if step_ts != replayed_input.timestamps_utc[idx]:
            raise DispatchTimestampQualificationError(
                f"dumped step[{idx}] timestamp disagrees with replayed input."
            )

    first_iso = replayed_input.timestamps_utc[0].isoformat().replace("+00:00", "Z")
    last_iso = replayed_input.timestamps_utc[-1].isoformat().replace("+00:00", "Z")
    return DispatchV1QualificationReceipt(
        schema="dutchbay.chronological_dispatch.v1.qualification.v1",
        receipt_version="dutchbay.chronological_dispatch.v1",
        qualification_mode="strict_hourly_v1_replay",
        input_sha256=input_sha,
        replayed_input_sha256=replayed_sha,
        step_count=len(ledger.steps),
        first_timestamp_utc=first_iso,
        last_timestamp_utc=last_iso,
        bankable=False,
        retroactive_blessing=False,
    )
