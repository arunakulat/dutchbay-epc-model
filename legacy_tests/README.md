# Legacy Tests Archive

**Date:** 2025-12-13
**Reason:** Cleanup for v14 focus

This directory contains:
- Duplicate/experimental test versions
- Beta/alpha test iterations
- One-off test utilities

## Status

These tests are kept for **historical reference only**.

For v14 test suite, use tests in:
- `tests/api/` - API/contract tests
- `tests/analytics_layer/` - Analytics layer tests
- `tests/finance/` - Finance module tests

## Issue #2041 (2026-12-02)

The unwired deterministic stress engine tests were moved from `tests/legacy/`
to `archive/` without changing assertions. Run explicitly with
`python -m pytest legacy_tests/archive/test_stress_tests_v14.py -q` from the
repository root before any reactivation. They are not statistical tail-risk
qualification and are outside the ordinary test collection.
