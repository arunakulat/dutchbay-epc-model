"""Negative controls for feasibility-binding integrity (#2144)."""

from __future__ import annotations

import hashlib
from fractions import Fraction
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from analytics.feasibility_sections import (
    FeasibilitySectionsError,
    SectionArtifactBinding,
    bind_feasibility_completeness_to_artifacts,
    load_feasibility_taxonomy,
)

_PAYLOAD = b"synthetic section evidence"
_DIGEST = hashlib.sha256(_PAYLOAD).hexdigest()
_CONFIG = "a" * 64


def _rows() -> list[SectionArtifactBinding]:
    return [
        SectionArtifactBinding(
            section=name,
            status="complete",
            artifact_id="summary.json",
            artifact_sha256=_DIGEST,
            run_id="test-run",
            config_sha256=_CONFIG,
            has_substantive_evidence=True,
        )
        for name in load_feasibility_taxonomy().section_names
    ]


def _args() -> dict[str, Any]:
    return {
        "run_id": "test-run",
        "config_sha256": _CONFIG,
        "bindings": _rows(),
        "hold_active": False,
        "artifact_bytes": {"summary.json": _PAYLOAD},
    }


@pytest.mark.parametrize("bad", [1, 0, 1.0, "yes", "false", np.bool_(True)])
def test_evidence_flag_refuses_coercion(bad: object) -> None:
    row = _rows()[0].model_dump()
    row["has_substantive_evidence"] = bad
    with pytest.raises(ValidationError, match="has_substantive_evidence"):
        SectionArtifactBinding.model_validate(row)
    # Nonvalidating Pydantic copy must not bypass the function boundary.
    args = _args()
    args["bindings"][0] = args["bindings"][0].model_copy(
        update={"has_substantive_evidence": bad}
    )
    args["enforce"] = False
    with pytest.raises(FeasibilitySectionsError, match="has_substantive_evidence"):
        bind_feasibility_completeness_to_artifacts(**args)


@pytest.mark.parametrize("field", ["hold_active", "enforce"])
@pytest.mark.parametrize("bad", [0, 1, 0.0, "false", "yes", None, np.bool_(False)])
def test_controls_require_literal_bools(field: str, bad: object) -> None:
    args = _args()
    args[field] = bad
    with pytest.raises(FeasibilitySectionsError, match=field):
        bind_feasibility_completeness_to_artifacts(**args)


@pytest.mark.parametrize(
    "bad",
    [
        True,
        np.bool_(False),
        "1e-9",
        -1,
        float("nan"),
        float("inf"),
        -float("inf"),
        10**400,
    ],
    ids=["bool", "numpy-bool", "str", "negative", "nan", "inf", "neg-inf", "overflow"],
)
def test_invalid_tolerance_refused_even_in_soft_mode(bad: object) -> None:
    args = _args()
    args.update(
        enforce=False,
        kpi_abs_tol=bad,
        surface_kpis={"pdf": {"irr": 0.12}, "json": {"irr": 0.50}},
    )
    with pytest.raises(FeasibilitySectionsError, match="kpi_abs_tol"):
        bind_feasibility_completeness_to_artifacts(**args)


@pytest.mark.parametrize(
    "bad",
    [True, np.bool_(True), "0.12", float("nan"), float("inf"), 10**400],
    ids=["bool", "numpy-bool", "str", "nan", "inf", "overflow"],
)
@pytest.mark.parametrize("two_surfaces", [False, True])
def test_kpi_values_refused_before_parity_even_in_soft_mode(
    bad: object, two_surfaces: bool
) -> None:
    surfaces: dict[str, dict[str, Any]] = {"pdf": {"irr": bad}}
    if two_surfaces:
        surfaces["json"] = {"irr": 0.12}
    args = _args()
    args.update(enforce=False, surface_kpis=surfaces)
    with pytest.raises(FeasibilitySectionsError, match="surface_kpis.*irr"):
        bind_feasibility_completeness_to_artifacts(**args)


@pytest.mark.parametrize("status", ["complete", "draft"])
@pytest.mark.parametrize("empty", [True, False])
def test_supplied_byte_map_missing_artifact_is_never_complete(
    status: str, empty: bool
) -> None:
    args = _args()
    args["bindings"][0] = args["bindings"][0].model_copy(update={"status": status})
    args["artifact_bytes"] = {} if empty else {"different.json": _PAYLOAD}
    with pytest.raises(FeasibilitySectionsError, match="missing_artifact_bytes"):
        bind_feasibility_completeness_to_artifacts(**args)
    result = bind_feasibility_completeness_to_artifacts(**args, enforce=False)
    assert not result.is_clean and not result.is_complete_bound
    assert any(finding.kind == "missing_artifact_bytes" for finding in result.findings)


def test_positive_controls_and_tamper_detection() -> None:
    args = _args()
    args["surface_kpis"] = {
        "pdf": {"irr": 0.12, "dscr": 1},
        "json": {"irr": 0.12, "dscr": 1.0},
    }
    result = bind_feasibility_completeness_to_artifacts(**args)
    assert result.is_complete_bound and result.kpi_parity_checked
    assert result.n_complete == result.total_canonical == 20
    assert result.hold_active is False
    args["hold_active"] = True
    assert not bind_feasibility_completeness_to_artifacts(**args).is_complete_bound
    args["hold_active"] = False
    args["artifact_bytes"] = {"summary.json": b"tampered"}
    with pytest.raises(FeasibilitySectionsError, match="stale_artifact"):
        bind_feasibility_completeness_to_artifacts(**args)
    # None retains metadata-only cleanliness without upgrading to is_complete_bound (#2958).
    args["artifact_bytes"] = None
    meta_only = bind_feasibility_completeness_to_artifacts(**args)
    assert meta_only.is_clean
    assert not meta_only.artifact_bytes_verified
    assert not meta_only.is_complete_bound


@pytest.mark.parametrize("enforce", [True, False])
@pytest.mark.parametrize("denominator", [10**400, 2**2048], ids=["decimal", "binary"])
def test_negative_tolerance_keeps_sign_before_float_conversion(
    enforce: bool, denominator: int
) -> None:
    tolerance = Fraction(-1, denominator)
    assert tolerance < 0 and float(tolerance) == 0.0
    args = _args()
    args.update(enforce=enforce, kpi_abs_tol=tolerance)
    with pytest.raises(FeasibilitySectionsError, match="kpi_abs_tol.*non-negative"):
        bind_feasibility_completeness_to_artifacts(**args)


@pytest.mark.parametrize("enforce", [True, False])
@pytest.mark.parametrize("tolerance", [0.0, -0.0, Fraction(0), Fraction(1, 10**400)])
def test_zero_and_positive_rational_tolerances_remain_valid(
    enforce: bool, tolerance: object
) -> None:
    args = _args()
    args.update(
        enforce=enforce,
        kpi_abs_tol=tolerance,
        surface_kpis={"pdf": {"dscr": np.int64(2)}, "json": {"dscr": Fraction(2)}},
    )
    result = bind_feasibility_completeness_to_artifacts(**args)
    assert result.is_complete_bound and result.kpi_parity_checked


@pytest.mark.parametrize(
    "duration",
    [
        np.timedelta64(1, "ns"),
        np.timedelta64(1, "ps"),
        np.timedelta64(1),
        np.timedelta64(1, "ms"),
    ],
    ids=["ns", "ps", "generic", "ms"],
)
@pytest.mark.parametrize("enforce", [True, False])
@pytest.mark.parametrize("two_surfaces", [True, False])
def test_duration_is_not_a_numeric_kpi(
    duration: object, enforce: bool, two_surfaces: bool
) -> None:
    args = _args()
    surfaces: dict[str, dict[str, Any]] = {"pdf": {"dscr": duration}}
    if two_surfaces:
        surfaces["json"] = {"dscr": 1.0}
    args.update(enforce=enforce, surface_kpis=surfaces)
    with pytest.raises(FeasibilitySectionsError, match="surface_kpis.*dscr"):
        bind_feasibility_completeness_to_artifacts(**args)


@pytest.mark.parametrize(
    "duration",
    [
        np.timedelta64(1, "ns"),
        np.timedelta64(1, "ps"),
        np.timedelta64(1),
        np.timedelta64(1, "ms"),
    ],
    ids=["ns", "ps", "generic", "ms"],
)
@pytest.mark.parametrize("enforce", [True, False])
def test_duration_cannot_widen_tolerance(duration: object, enforce: bool) -> None:
    args = _args()
    args.update(
        enforce=enforce,
        kpi_abs_tol=duration,
        surface_kpis={"pdf": {"irr": 0.1}, "json": {"irr": 0.9}},
    )
    with pytest.raises(FeasibilitySectionsError, match="kpi_abs_tol"):
        bind_feasibility_completeness_to_artifacts(**args)


class _ChangingAvailability(dict[str, bytes]):
    observations = 0

    def __contains__(self, key: object) -> bool:
        self.observations += 1
        return self.observations % 2 == 1


@pytest.mark.parametrize("enforce", [True, False])
def test_byte_map_availability_cannot_skip_digest_verification(enforce: bool) -> None:
    args = _args()
    args["artifact_bytes"] = _ChangingAvailability({"summary.json": b"altered"})
    args["enforce"] = enforce
    if enforce:
        with pytest.raises(FeasibilitySectionsError, match="stale_artifact"):
            bind_feasibility_completeness_to_artifacts(**args)
    else:
        result = bind_feasibility_completeness_to_artifacts(**args)
        assert not result.is_complete_bound
        assert any(finding.kind == "stale_artifact" for finding in result.findings)


class _MisleadingBytes(bytes):
    def __bytes__(self) -> bytes:
        return _PAYLOAD


@pytest.mark.parametrize("enforce", [True, False])
def test_snapshot_hashes_buffer_content_not_custom_bytes_conversion(
    enforce: bool,
) -> None:
    args = _args()
    payload = _MisleadingBytes(b"altered")
    assert hashlib.sha256(payload).hexdigest() != _DIGEST
    args.update(artifact_bytes={"summary.json": payload}, enforce=enforce)
    if enforce:
        with pytest.raises(FeasibilitySectionsError, match="stale_artifact"):
            bind_feasibility_completeness_to_artifacts(**args)
    else:
        result = bind_feasibility_completeness_to_artifacts(**args)
        assert not result.is_complete_bound
        assert any(finding.kind == "stale_artifact" for finding in result.findings)
