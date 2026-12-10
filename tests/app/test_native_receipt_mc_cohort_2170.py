"""Closed native receipts for runs that emit a Monte Carlo report (#2170).

The capital-risk and lender-report emitters now record the content identity of the
MC cohort they consumed (``dutchbay.mc.cohort-content.v1``), and the capital-risk
emitter declares its NPV-distribution chart. The closed verifier admits such a run
only when every MC emitter names the one cohort the receipt records and the caller
expects. Synthetic roots pin the rules; one real CLI run (1,000 trials on the lender
case, TEST-03 stochastic qualification only) checks the wiring end to end. No KPI,
calibration or reliance claim.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from analytics.emit_selection import (
    EMIT_FLAGS,
    EmitterDecision,
    reconcile_emitter_outcomes,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    ExpectedEmitter,
    ReceiptRunIdentity,
    capture_closed_native,
    closed_native_expectation_from_summary,
    verify_closed_native,
    write_pipeline_closed_native,
)

REPO = Path(__file__).resolve().parents[2]
_CR = "emit_capital_risk_report"
_COHORT = "dutchbay.mc.cohort-content.v1:sha256:" + "e" * 64
_OTHER = "dutchbay.mc.cohort-content.v1:sha256:" + "f" * 64
_IDENTITY = {
    "config_sha256": "a" * 64,
    "engine_version": "15.37.0",
    "git_sha": "b" * 40,
    "generated_at": "2026-12-10T00:00:00+00:00",
    "manifest_schema_version": "1.0",
    "seed": 7,
    "validation_mode": "strict",
}
_CR_FILES = ("capital_risk_report.html", "npv_distribution_equity_npv.png")


# --- reconcile_emitter_outcomes -------------------------------------------------


def _plan(*run: str) -> dict[str, EmitterDecision]:
    return {
        f: EmitterDecision(
            flag=f,
            run=f in run,
            status="run" if f in run else "off",
            source="explicit",
        )
        for f in EMIT_FLAGS
    }


def _ok(cohort: Any = _COHORT, mc: Any = "140") -> dict[str, Any]:
    return {
        "status": "succeeded",
        "artifact_paths": ["/r/x.html"],
        "mc_object_id": mc,
        "cohort_content_id": cohort,
    }


def test_receipt_records_one_shared_cohort() -> None:
    receipt = reconcile_emitter_outcomes(
        _plan(_CR, "emit_lender_report"),
        {_CR: _ok(), "emit_lender_report": _ok()},
        config_sha256="c" * 64,
    )
    assert receipt.shared_cohort_content_id == _COHORT
    out = receipt.as_dict()
    assert out["shared_cohort_content_id"] == _COHORT
    assert out["outcomes"][_CR]["cohort_content_id"] == _COHORT


def test_receipt_without_cohort_keeps_its_bytes() -> None:
    receipt = reconcile_emitter_outcomes(
        _plan(_CR), {_CR: _ok(cohort=None)}, config_sha256="c" * 64
    )
    out = receipt.as_dict()
    assert receipt.shared_cohort_content_id is None
    assert "shared_cohort_content_id" not in out
    assert "cohort_content_id" not in out["outcomes"][_CR]


@pytest.mark.parametrize(
    ("outcomes", "match"),
    [
        ({_CR: _ok(), "emit_lender_report": _ok(cohort=_OTHER)}, "cohort violation"),
        ({_CR: _ok(cohort="sha256:" + "e" * 64)}, "digest"),
        ({_CR: _ok(cohort=_COHORT.upper())}, "digest"),
        ({_CR: _ok(cohort=7)}, "digest"),
        ({_CR: _ok(mc=None)}, "requires a succeeded"),
        (
            {
                _CR: {
                    "status": "failed",
                    "error": "boom",
                    "mc_object_id": "140",
                    "cohort_content_id": _COHORT,
                }
            },
            "requires a succeeded",
        ),
    ],
    ids=["two-cohorts", "no-schema", "upper-hex", "not-str", "no-mc-id", "failed"],
)
def test_receipt_refuses_bad_cohort(outcomes: dict[str, Any], match: str) -> None:
    run = tuple(outcomes)
    with pytest.raises(ValueError, match=match):
        reconcile_emitter_outcomes(_plan(*run), outcomes, config_sha256="c" * 64)


# --- closed verifier ------------------------------------------------------------


def _summary(root: Path, cohort: str | None = _COHORT) -> dict[str, Any]:
    planner = {f: {"source": "explicit", "status": "off"} for f in EMIT_FLAGS}
    planner[_CR] = {"source": "explicit", "status": "run"}
    outcomes: dict[str, Any] = {
        f: {
            "actual_status": "off",
            "planned_status": "off",
            "source": "explicit",
            "artifact_paths": [],
        }
        for f in EMIT_FLAGS
    }
    outcomes[_CR] = {
        "actual_status": "succeeded",
        "planned_status": "run",
        "source": "explicit",
        "artifact_paths": [str(root / name) for name in _CR_FILES],
        "mc_object_id": "140",
    }
    receipt: dict[str, Any] = {
        "config_sha256": "c" * 64,
        "cli_exit_code": 0,
        "all_planned_succeeded": True,
        "full_output_coverage": False,
        "n_planned_run": 1,
        "n_succeeded": 1,
        "n_failed": 0,
        "n_not_run": 0,
        "n_off": len(EMIT_FLAGS) - 1,
        "shared_mc_object_id": "140",
        "outcomes": outcomes,
    }
    if cohort is not None:
        outcomes[_CR]["cohort_content_id"] = cohort
        receipt["shared_cohort_content_id"] = cohort
    return {
        "status": "success",
        "run_manifest": dict(_IDENTITY),
        "kpis": {"equity_irr": 0.1},
        "emitters": planner,
        "emitter_receipt": receipt,
    }


def _write(root: Path, summary: dict[str, Any]) -> None:
    (root / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "kpis.json").write_text(json.dumps(summary["kpis"]), encoding="utf-8")
    (root / _CR_FILES[0]).write_bytes(b"<html>capital risk</html>")
    (root / _CR_FILES[1]).write_bytes(b"\x89PNG synthetic chart")


def _independent(cohort: str | None = _COHORT) -> ArtifactExpectation:
    return ArtifactExpectation(
        run_identity=ReceiptRunIdentity.model_validate(_IDENTITY),
        invocation_config_sha256="c" * 64,
        artifact_paths=(*_CR_FILES, "kpis.json", "summary.json"),
        emitters=tuple(
            ExpectedEmitter(
                flag=f,
                planned_status="run" if f == _CR else "off",
                source="explicit",
                artifact_paths=_CR_FILES if f == _CR else (),
            )
            for f in sorted(EMIT_FLAGS)
        ),
        cohort_content_id=cohort,
    )


@pytest.fixture
def mc_root(tmp_path: Path) -> Path:
    root = (tmp_path / "run").resolve()
    root.mkdir()
    _write(root, _summary(root))
    return root


def test_mc_run_closes_and_verifies_against_the_expected_cohort(
    mc_root: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "receipt.json"
    _, digest = write_pipeline_closed_native(mc_root, destination)
    assert closed_native_expectation_from_summary(mc_root) == _independent()
    raw = destination.read_bytes()
    verified = verify_closed_native(
        mc_root, raw, trusted_sha256=digest, expected=_independent()
    )
    assert [a.path for a in verified.native.artifacts] == sorted(
        (*_CR_FILES, "kpis.json", "summary.json")
    )
    # A verifier expecting another cohort, or none, is refused.
    for other in (_OTHER, None):
        with pytest.raises(ArtifactReceiptError, match="expectation mismatch"):
            verify_closed_native(
                mc_root, raw, trusted_sha256=digest, expected=_independent(other)
            )
    # Changing the chart's bytes breaks verification.
    (mc_root / _CR_FILES[1]).write_bytes(b"\x89PNG another chart")
    with pytest.raises(ArtifactReceiptError, match="bytes differ"):
        verify_closed_native(
            mc_root, raw, trusted_sha256=digest, expected=_independent()
        )


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (
            lambda s: s["emitter_receipt"]["outcomes"][_CR].pop("cohort_content_id"),
            "cohort receipt unavailable",
        ),
        (
            lambda s: s["emitter_receipt"]["outcomes"][_CR].update(
                cohort_content_id=_OTHER
            ),
            "cohort receipt unavailable",
        ),
        (
            lambda s: s["emitter_receipt"]["outcomes"][_CR].pop("mc_object_id"),
            "cohort receipt unavailable",
        ),
        (
            lambda s: s["emitter_receipt"]["outcomes"]["emit_interaction_grid"].update(
                cohort_content_id=_COHORT
            ),
            "without a Monte Carlo emitter",
        ),
        (
            lambda s: s["emitter_receipt"]["outcomes"][_CR].update(
                artifact_paths=[
                    s["emitter_receipt"]["outcomes"][_CR]["artifact_paths"][0]
                ]
            ),
            "inventory differs",
        ),
    ],
    ids=[
        "outcome-no-cohort",
        "outcome-other-cohort",
        "no-mc-id",
        "cohort-on-non-mc",
        "png-undeclared",
    ],
)
def test_mc_run_that_cannot_bind_its_cohort_is_refused(
    mc_root: Path, tmp_path: Path, mutate: Any, match: str
) -> None:
    summary = _summary(mc_root)
    mutate(summary)
    _write(mc_root, summary)
    destination = tmp_path / "receipt.json"
    with pytest.raises(ArtifactReceiptError, match=match):
        write_pipeline_closed_native(mc_root, destination)
    assert not destination.exists()


@pytest.mark.parametrize("other", [_OTHER, None], ids=["other-cohort", "no-cohort"])
def test_capture_against_a_different_expected_cohort_is_refused(
    mc_root: Path, other: str | None
) -> None:
    with pytest.raises(ArtifactReceiptError, match="cohort mismatch"):
        capture_closed_native(mc_root, _independent(other))


def test_mc_run_with_no_receipt_cohort_is_refused(
    mc_root: Path, tmp_path: Path
) -> None:
    _write(mc_root, _summary(mc_root, cohort=None))
    with pytest.raises(ArtifactReceiptError, match="cohort receipt unavailable"):
        write_pipeline_closed_native(mc_root, tmp_path / "receipt.json")


# --- real CLI run ---------------------------------------------------------------


# 1,000 trials is the capital-risk emitter's lender-grade floor and above TEST-03's
# ordinary 200-evaluation cap, so this runs only under
# `make test-stochastic-qualification`. A pass is a wiring check, not a convergence,
# bankability or lender claim.
@pytest.mark.slow
@pytest.mark.stochastic_qualification
def test_cli_capital_risk_run_closes_with_its_cohort(tmp_path: Path) -> None:
    destination = tmp_path / "receipt.json"
    proc = subprocess.run(
        [
            sys.executable,
            "run_full_pipeline_v14.py",
            "config=scenarios/dutchbay_lendercase_2025Q4.yaml",
            "emit_capital_risk_report=true",
            "emit_lender_report=false",
            "emit_executive_workbook=false",
            "emit_interaction_grid=false",
            "emit_tech_comparison=false",
            "emit_grid_screen=false",
            "capital_risk_report.n_trials=1000",
            "run_scoped=true",
            "run_id=run",
            f"export_dir={tmp_path / 'out'}",
            f"native_receipt.path={destination}",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=1200,
        check=False,
    )
    start = proc.stdout.rfind("\n{\n") + 1
    result, _ = json.JSONDecoder().raw_decode(proc.stdout[start:])
    assert proc.returncode == 0, result.get("error")
    root = (tmp_path / "out" / "run").resolve()
    summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    receipt = summary["emitter_receipt"]
    cohort = receipt["shared_cohort_content_id"]
    assert cohort.startswith("dutchbay.mc.cohort-content.v1:sha256:")
    outcome = receipt["outcomes"][_CR]
    assert outcome["cohort_content_id"] == cohort
    names = sorted(Path(p).name for p in outcome["artifact_paths"])
    assert names == ["capital_risk_report.html", "npv_distribution_equity_npv.png"]

    # An independent verifier asserts the plan and the cohort it expects.
    expected = ArtifactExpectation(
        run_identity=ReceiptRunIdentity.model_validate(
            {k: summary["run_manifest"][k] for k in _IDENTITY}
        ),
        invocation_config_sha256=receipt["config_sha256"],
        artifact_paths=(
            "annual_rows.csv",
            "capital_risk_report.html",
            "debt_result.json",
            "equity_distribution.json",
            "kpis.json",
            "npv_distribution_equity_npv.png",
            "summary.json",
        ),
        emitters=tuple(
            ExpectedEmitter(
                flag=f,
                planned_status=summary["emitters"][f]["status"],
                source=summary["emitters"][f]["source"],
                artifact_paths=tuple(names) if f == _CR else (),
            )
            for f in sorted(EMIT_FLAGS)
        ),
        cohort_content_id=cohort,
    )
    raw = destination.read_bytes()
    assert result["native_receipt"]["sha256"] == hashlib.sha256(raw).hexdigest()
    verify_closed_native(
        root, raw, trusted_sha256=result["native_receipt"]["sha256"], expected=expected
    )
    with pytest.raises(ArtifactReceiptError, match="expectation mismatch"):
        verify_closed_native(
            root,
            raw,
            trusted_sha256=result["native_receipt"]["sha256"],
            expected=expected.model_copy(update={"cohort_content_id": _OTHER}),
        )
