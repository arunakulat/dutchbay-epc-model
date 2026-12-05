"""Tests for CAMP-05 canonical 20-section feasibility artifact binding (#2032)."""

from __future__ import annotations

import hashlib

import pytest

from analytics.feasibility_sections import (
    FeasibilitySectionsError,
    SectionArtifactBinding,
    bind_feasibility_completeness_to_artifacts,
    load_feasibility_taxonomy,
)

_RUN_ID = "run-20261201-camp05"
_CFG_SHA = "a" * 64
_ART_BYTES = b'{"project_irr": 0.040481, "min_dscr": 0.82849}'
_ART_SHA = hashlib.sha256(_ART_BYTES).hexdigest()


def test_partial_report_preserves_not_run_missing_and_hold() -> None:
    """Partial 14-draft / 2-not_run / 4-missing case preserves distinctions and active HOLD."""
    names = load_feasibility_taxonomy().section_names
    assert len(names) == 20

    bindings = [
        SectionArtifactBinding(
            section=name,
            status="draft",
            artifact_id="summary.json",
            artifact_sha256=_ART_SHA,
            run_id=_RUN_ID,
            config_sha256=_CFG_SHA,
            has_substantive_evidence=True,
        )
        for name in names[:14]
    ] + [
        SectionArtifactBinding(
            section=name,
            status="not_run",
            reason="grid QSTS deferred under screening profile",
        )
        for name in names[14:16]
    ]

    result = bind_feasibility_completeness_to_artifacts(
        run_id=_RUN_ID,
        config_sha256=_CFG_SHA,
        bindings=bindings,
        hold_active=True,
        artifact_bytes={"summary.json": _ART_BYTES},
        surface_kpis={
            "summary_json": {"project_irr": 0.040481, "min_dscr": 0.82849},
            "workbook": {"project_irr": 0.040481, "min_dscr": 0.82849},
            "pdf_report": {"project_irr": 0.040481, "min_dscr": 0.82849},
        },
    )

    assert result.total_canonical == 20
    assert result.n_draft == 14
    assert result.n_complete == 0
    assert result.n_not_run == 2
    assert result.n_missing == 4
    assert result.hold_active is True
    assert result.kpi_parity_checked is True
    assert result.is_clean is True
    assert result.is_complete_bound is False


def test_heading_only_complete_section_rejected_fail_closed() -> None:
    """Applicable section marked 'complete' without substantive evidence fails closed."""
    first = load_feasibility_taxonomy().section_names[0]
    with pytest.raises(FeasibilitySectionsError, match="heading_only_completion"):
        bind_feasibility_completeness_to_artifacts(
            run_id=_RUN_ID,
            config_sha256=_CFG_SHA,
            bindings=[
                SectionArtifactBinding(
                    section=first,
                    status="complete",
                    artifact_id="summary.json",
                    artifact_sha256=_ART_SHA,
                    run_id=_RUN_ID,
                    config_sha256=_CFG_SHA,
                    has_substantive_evidence=False,
                )
            ],
        )


def test_stale_artifact_and_wrong_run_rejected_fail_closed() -> None:
    """Stale bytes or wrong-run artifact fails closed."""
    first = load_feasibility_taxonomy().section_names[0]

    # Stale/corrupted artifact bytes
    with pytest.raises(FeasibilitySectionsError, match="stale_artifact"):
        bind_feasibility_completeness_to_artifacts(
            run_id=_RUN_ID,
            config_sha256=_CFG_SHA,
            bindings=[
                SectionArtifactBinding(
                    section=first,
                    status="draft",
                    artifact_id="summary.json",
                    artifact_sha256=_ART_SHA,
                    run_id=_RUN_ID,
                    config_sha256=_CFG_SHA,
                )
            ],
            artifact_bytes={"summary.json": b"stale-bytes"},
        )

    # Wrong run_id
    with pytest.raises(FeasibilitySectionsError, match="wrong_run_artifact"):
        bind_feasibility_completeness_to_artifacts(
            run_id=_RUN_ID,
            config_sha256=_CFG_SHA,
            bindings=[
                SectionArtifactBinding(
                    section=first,
                    status="draft",
                    artifact_id="summary.json",
                    artifact_sha256=_ART_SHA,
                    run_id="run-other",
                    config_sha256=_CFG_SHA,
                )
            ],
        )


def test_duplicate_unknown_and_kpi_parity_mismatch_rejected() -> None:
    """Duplicate sections, unknown sections, and cross-format KPI drift fail closed."""
    first = load_feasibility_taxonomy().section_names[0]
    valid = SectionArtifactBinding(
        section=first,
        status="draft",
        artifact_id="summary.json",
        artifact_sha256=_ART_SHA,
        run_id=_RUN_ID,
        config_sha256=_CFG_SHA,
    )

    with pytest.raises(FeasibilitySectionsError, match="duplicate_section"):
        bind_feasibility_completeness_to_artifacts(
            run_id=_RUN_ID, config_sha256=_CFG_SHA, bindings=[valid, valid]
        )

    with pytest.raises(FeasibilitySectionsError, match="unknown_section"):
        bind_feasibility_completeness_to_artifacts(
            run_id=_RUN_ID,
            config_sha256=_CFG_SHA,
            bindings=[
                SectionArtifactBinding(
                    section="invented_section_99",
                    status="draft",
                    artifact_id="summary.json",
                    artifact_sha256=_ART_SHA,
                    run_id=_RUN_ID,
                    config_sha256=_CFG_SHA,
                )
            ],
        )

    with pytest.raises(FeasibilitySectionsError, match="kpi_parity_mismatch"):
        bind_feasibility_completeness_to_artifacts(
            run_id=_RUN_ID,
            config_sha256=_CFG_SHA,
            bindings=[valid],
            surface_kpis={
                "summary_json": {"project_irr": 0.040481},
                "workbook": {"project_irr": 0.055000},
            },
        )
