"""SPECTRUM structure, externally bound continuity and policy parity controls."""

from __future__ import annotations

import csv
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.spectrum_context_receipt import (
    ReceiptExpectations,
    validate_context_receipt,
)

ROOT = Path(__file__).resolve().parents[2]
BASE = "a" * 40
DIGEST = "b" * 64
PREVIOUS = "c" * 64


def _record(record_id: str, source: str) -> dict[str, Any]:
    return {
        "id": record_id,
        "source_ref": source,
        "source_sha256": DIGEST,
        "audience": "private",
        "classification": "canonical_policy",
        "evidence_state": "verified",
        "disposition": "retained",
        "summary": "Compact pointer; source remains authoritative.",
        "reason": "Material to the assigned task.",
        "superseded_by": None,
        "supersession_authority": None,
    }


def _constraint(record_id: str) -> dict[str, str]:
    return {
        "id": record_id,
        "source_ref": f"tracker/{record_id}",
        "audience": "private",
        "reason": "Not resolved.",
    }


@pytest.fixture
def candidate() -> dict[str, Any]:
    return {
        "schema_id": "spectrum.context_receipt.v1",
        "mission": "Coordinate the assigned deliverable",
        "task_id": "task-1",
        "session_id": "session-1",
        "base_sha": BASE,
        "authority_ref": "owner/decision-1",
        "event": "handover",
        "timestamp": "2026-12-06T12:00:00Z",
        "audience": "private",
        "predecessor_sha256": PREVIOUS,
        "knowledge": [_record("decision-1", "source/decision-1")],
        "obligations": [_constraint("open-1")],
        "holds": [_constraint("hold-1")],
        "persistence": {
            "status": "verified",
            "location": "private/snapshot",
            "artifact_sha256": DIGEST,
            "limitations": "Byte identity only; semantic completeness not assured.",
        },
    }


@pytest.fixture
def expected() -> ReceiptExpectations:
    return ReceiptExpectations(
        mission="Coordinate the assigned deliverable",
        task_id="task-1",
        session_id="session-1",
        base_sha=BASE,
        authority_ref="owner/decision-1",
        audience="private",
        predecessor_sha256=PREVIOUS,
        required_knowledge={"decision-1": "source/decision-1"},
        required_obligations={"open-1": "tracker/open-1"},
        required_holds={"hold-1": "tracker/hold-1"},
        permitted_supersessions=frozenset(),
        verified_sources={"source/decision-1": DIGEST},
        verified_artifact=("private/snapshot", DIGEST),
    )


def _validate(candidate: dict[str, Any], expected: ReceiptExpectations) -> None:
    validate_context_receipt(json.dumps(candidate), expected)


def test_bound_handover(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    receipt = validate_context_receipt(json.dumps(candidate), expected)
    assert receipt.holds[0].id == "hold-1"
    assert receipt.persistence.status == "verified"


@pytest.mark.parametrize("field", ["mission", "task_id", "session_id", "authority_ref"])
def test_stale_binding(
    candidate: dict[str, Any], expected: ReceiptExpectations, field: str
) -> None:
    candidate[field] = "stale"
    with pytest.raises(ValueError, match="binding"):
        _validate(candidate, expected)


@pytest.mark.parametrize(
    ("field", "value"),
    [("base_sha", "d" * 40), ("predecessor_sha256", None), ("audience", "public")],
)
def test_wrong_subject(
    candidate: dict[str, Any], expected: ReceiptExpectations, field: str, value: Any
) -> None:
    candidate[field] = value
    with pytest.raises(ValueError):
        _validate(candidate, expected)


@pytest.mark.parametrize("field", ["knowledge", "obligations", "holds"])
def test_protected_inventory_cannot_disappear(
    candidate: dict[str, Any], expected: ReceiptExpectations, field: str
) -> None:
    candidate[field] = []
    with pytest.raises(ValueError, match="required record"):
        _validate(candidate, expected)


def test_compaction_cannot_exclude_protected_record(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    candidate["knowledge"][0]["disposition"] = "excluded"
    with pytest.raises(ValueError, match="required record"):
        _validate(candidate, expected)


def test_conflict_is_preserved(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    candidate["knowledge"][0]["disposition"] = "conflict"
    receipt = validate_context_receipt(json.dumps(candidate), expected)
    assert receipt.knowledge[0].disposition == "conflict"


def test_missing_source_cannot_claim_retention(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    record = candidate["knowledge"][0]
    record["evidence_state"] = "unavailable"
    record["source_sha256"] = None
    with pytest.raises(ValueError, match="unavailable"):
        _validate(candidate, expected)
    record["disposition"] = "gap"
    _validate(candidate, expected)


def test_verified_source_requires_external_digest(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    with pytest.raises(ValueError, match="external evidence"):
        _validate(candidate, replace(expected, verified_sources={}))


def test_fake_persistence_rejected(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    with pytest.raises(ValueError, match="external artifact"):
        _validate(candidate, replace(expected, verified_artifact=None))
    candidate["persistence"]["status"] = "declared"
    _validate(candidate, replace(expected, verified_artifact=None))


def test_private_records_not_public(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    candidate["audience"] = "public"
    with pytest.raises(ValueError, match="private record"):
        _validate(candidate, replace(expected, audience="public"))


def _supersede(candidate: dict[str, Any]) -> None:
    original = candidate["knowledge"][0]
    original.update(
        disposition="superseded",
        superseded_by="decision-2",
        supersession_authority="owner/decision-2",
    )
    candidate["knowledge"].append(_record("decision-2", "source/decision-2"))


def test_supersession_requires_independent_authorization(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    _supersede(candidate)
    expected = replace(
        expected,
        verified_sources={**expected.verified_sources, "source/decision-2": DIGEST},
    )
    with pytest.raises(ValueError, match="external authorization"):
        _validate(candidate, expected)
    _validate(
        candidate,
        replace(
            expected,
            permitted_supersessions=frozenset(
                {("decision-1", "decision-2", "owner/decision-2")}
            ),
        ),
    )


@pytest.mark.parametrize("classification", ["assumption", "untrusted_input"])
def test_no_assumed_or_untrusted_replacement(
    candidate: dict[str, Any], expected: ReceiptExpectations, classification: str
) -> None:
    _supersede(candidate)
    candidate["knowledge"][1]["classification"] = classification
    with pytest.raises(ValueError, match="replacement"):
        _validate(candidate, expected)


def test_cycle_refused(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    _supersede(candidate)
    candidate["knowledge"][1].update(
        disposition="superseded",
        superseded_by="decision-1",
        supersession_authority="owner/decision-3",
    )
    with pytest.raises(ValueError, match="retained replacement"):
        _validate(candidate, expected)


def test_duplicate_and_unsorted_ids(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    candidate["knowledge"].append(deepcopy(candidate["knowledge"][0]))
    with pytest.raises(ValueError, match="unique and sorted"):
        _validate(candidate, expected)
    candidate["knowledge"][0]["id"] = "z"
    with pytest.raises(ValueError, match="unique and sorted"):
        _validate(candidate, expected)


def test_duplicate_json_keys(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    raw = json.dumps(candidate).replace(
        '"task_id": "task-1"', '"task_id": "fake", "task_id": "task-1"'
    )
    with pytest.raises(ValueError, match="duplicate JSON key"):
        validate_context_receipt(raw, expected)


def test_extra_field_and_naive_timestamp(
    candidate: dict[str, Any], expected: ReceiptExpectations
) -> None:
    candidate["approved"] = True
    with pytest.raises(ValueError, match="extra"):
        _validate(candidate, expected)
    del candidate["approved"]
    candidate["timestamp"] = "2026-12-06T12:00:00"
    with pytest.raises(ValueError, match="UTC"):
        _validate(candidate, expected)


def test_registry_first_and_gateways() -> None:
    with (ROOT / "go_with_the_flow_rules_v3_0_clean.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["rule_id"] == "SPECTRUM-01"
    assert rows[0]["status"] == "active"
    assert sum(row["rule_id"] == "SPECTRUM-01" for row in rows) == 1
    assert "docs/governance/spectrum_01.md" in rows[0]["description"]
    for path in ("AGENTS.md", "docs/governance/agent_session_routing.md"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert "SPECTRUM-01" in text
        assert "docs/governance/spectrum_01.md" in text
