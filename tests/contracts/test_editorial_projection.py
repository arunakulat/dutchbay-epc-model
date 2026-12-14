"""Synthetic structural and identity checks; not editorial acceptance."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from analytics.feasibility_report_contract.editorial_projection import (
    REGISTER_IDS,
    EditorialRegisterDisposition,
    EditorialRegisterProjection,
    verify_editorial_projection,
)
from analytics.feasibility_report_contract.package import FeasibilityReportPackage
from tests.contracts.test_feasibility_report_machine_contract import (
    _artifact,
    _build_package,
)


def _projection() -> EditorialRegisterProjection:
    package = _build_package()
    return EditorialRegisterProjection(
        report_id=package.identity.report_id,
        run_id=package.identity.run_id,
        dispositions=tuple(
            EditorialRegisterDisposition(
                register_id=rid, status="held", reason="Not evaluated"
            )
            for rid in REGISTER_IDS
        ),
    )


def test_all_held_remain_held() -> None:
    receipt = verify_editorial_projection(
        _build_package(), _projection(), expected_digests={}
    )
    assert len(receipt.dispositions) == 15
    assert receipt.qualification == "not_evaluated"
    assert not receipt.artifact_digests


@pytest.mark.parametrize("kind", ["missing", "duplicate", "unknown"])
def test_bad_census(kind: str) -> None:
    p = _projection()
    rows = list(p.dispositions)
    if kind == "missing":
        rows.pop()
    elif kind == "duplicate":
        rows[-1] = rows[0]
    else:
        rows[-1] = EditorialRegisterDisposition(
            register_id="unknown", status="held", reason="Test"
        )
    with pytest.raises(ValidationError, match="15 unique"):
        EditorialRegisterProjection(
            report_id=p.report_id, run_id=p.run_id, dispositions=tuple(rows)
        )


def test_foreign_run() -> None:
    p = _projection()
    with pytest.raises(ValueError, match="identity mismatch"):
        verify_editorial_projection(
            _build_package(),
            p.model_copy(update={"run_id": "foreign"}),
            expected_digests={},
        )


def test_qualified_status_not_supported() -> None:
    with pytest.raises(ValidationError):
        EditorialRegisterDisposition.model_validate(
            {"register_id": "REG-01", "status": "qualified_current", "reason": "No"}
        )


def test_bound_requires_reference() -> None:
    with pytest.raises(ValidationError, match="artifact_bound"):
        EditorialRegisterDisposition(
            register_id="REG-01", status="artifact_bound", reason="No reference"
        )


def test_held_cannot_smuggle_reference() -> None:
    with pytest.raises(ValidationError, match="artifact_bound"):
        EditorialRegisterDisposition(
            register_id="REG-01", status="held", reason="Held", artifact_id="artifact"
        )


def test_digest_binding() -> None:
    package = _build_package()
    p = _projection()
    artifact = _artifact()
    payload = package.model_dump(mode="python")
    payload["artifact_manifest"]["records"] = (artifact.model_dump(mode="python"),)
    payload["distribution_register"]["records"][0]["artifact_ids"] = (
        artifact.artifact_id,
    )
    package = FeasibilityReportPackage.model_validate(payload)
    row = EditorialRegisterDisposition(
        register_id="REG-01",
        status="artifact_bound",
        reason="Identity only",
        artifact_id=artifact.artifact_id,
    )
    p = EditorialRegisterProjection(
        report_id=p.report_id, run_id=p.run_id, dispositions=(row, *p.dispositions[1:])
    )
    digest = artifact.content_digest.value
    receipt = verify_editorial_projection(
        package, p, expected_digests={artifact.artifact_id: digest}
    )
    assert receipt.artifact_digests == ((artifact.artifact_id, digest),)
    assert receipt.qualification == "not_evaluated"
    for pins in (
        {},
        {artifact.artifact_id: "0" * 64},
        {artifact.artifact_id: digest, "extra": digest},
    ):
        with pytest.raises(ValueError, match="digest"):
            verify_editorial_projection(package, p, expected_digests=pins)


def test_unknown_artifact() -> None:
    p = _projection()
    row = EditorialRegisterDisposition(
        register_id="REG-01",
        status="artifact_bound",
        reason="Test",
        artifact_id="unknown",
    )
    p = EditorialRegisterProjection(
        report_id=p.report_id, run_id=p.run_id, dispositions=(row, *p.dispositions[1:])
    )
    with pytest.raises(ValueError, match="unknown canonical"):
        verify_editorial_projection(_build_package(), p, expected_digests={})
