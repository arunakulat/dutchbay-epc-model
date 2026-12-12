# Inherited Hourly v1 Dispatch Timestamp Precision & Replay Qualification (#2350)

Follow-up to `#2346` / `#2347`. This document records the backward-compatibility
and receipt-version policy for inherited hourly-v1 chronological dispatch
receipts (`dutchbay.chronological_dispatch.v1`) and documents the standalone,
opt-in qualification boundary in `analytics/storage_dispatch_qualification.py`.

## Reproduced Base Defects on Protected `main`

1. **Sub-microsecond ISO truncation:** Python 3.12's `datetime.fromisoformat`
   silently truncates fractional seconds beyond 6 digits (for example,
   `2026-01-01T00:00:00.123456789Z` parses as `2026-01-01T00:00:00.123456+00:00`),
   discarding input precision without raising.
2. **`datetime` subclass digest drift:** `isinstance(value, datetime)` in the
   inherited hourly-v1 contract accepts `datetime` subclasses whose overridden
   `isoformat()` emits a non-canonical string into `model_dump()`, producing an
   `input_sha256` that does not replay when reloaded through
   `ChronologicalDispatchInput.from_mapping`.
3. **Forged `DispatchStep.timestamp_utc`:** `DispatchStep.__post_init__` calls
   `_utc(self.timestamp_utc)`, which accepts ISO strings and `datetime`
   subclasses rather than strictly requiring an exact `datetime` instance.

## Backward-Compatibility & Receipt-Version Policy

- **Preserve legitimate v1 receipts:** Existing hourly-v1 receipts
  (`schema: "dutchbay.chronological_dispatch.v1"`) whose timestamps are exact
  `datetime` UTC values (or canonical ISO-8601 UTC strings with at most
  microsecond precision and explicit `Z` or `+00:00` offset) remain valid and
  replay to byte-identical `input_sha256` digests.
- **No silent coercion or retroactive blessing:** Sub-microsecond strings,
  sub-second offset strings (e.g., `+00:00:00.1`), `datetime` subclasses, and
  forged `DispatchStep` timestamps are rejected fail-closed by
  `analytics/storage_dispatch_qualification.py` rather than coerced.
- **Hourly vs. quarter-hour boundary:** Quarter-hour interval support remains
  owned by `#2346` / PR `#2347`. This slice adds zero edits to
  `analytics/storage_dispatch.py` or `analytics/storage_dispatch_contracts.py`
  and stays strictly default-off and non-financial (`bankable: false`,
  `retroactive_blessing: false`).
