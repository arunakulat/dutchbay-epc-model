"""Negative controls for feasibility-binding integrity (#2144)."""

from __future__ import annotations

import hashlib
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
    # None retains the pre-existing metadata-only contract, unlike a supplied map.
    args["artifact_bytes"] = None
    assert bind_feasibility_completeness_to_artifacts(**args).is_complete_bound
