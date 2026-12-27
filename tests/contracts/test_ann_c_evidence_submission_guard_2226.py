"""Tests for the runtime ANN Q&A and evidence-submission guard (#2226)."""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.ann_c_evidence_submission_guard import (
    AUDIT_GATE_ID,
    DEFAULT_NON_RELIANCE_NOTICE,
    GATE_IDS,
    GATE_ISSUE_MAP,
    CandidateEvidenceReference,
    EvidenceSubmissionGateError,
    build_owner_evidence_questions,
    collect_candidate_evidence_references,
    evaluate_ann_c_evidence_submission_guard,
    evaluate_evidence_submission_gate,
    gate_evidence_key,
)
from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import HOLD_UNION
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64
_SHA_D = "d" * 64


def _all_auth_refs() -> list[dict[str, object]]:
    return [
        {
            "gate_id": "RT-02",
            "path": "docs/source_materials/wbs/cost_basis.pdf",
            "locator": "page:3#table-2",
            "sha256": _SHA_A,
            "authenticated": True,
        },
        {
            "gate_id": "RT-03",
            "path": "docs/source_materials/tx/annuity_letter.pdf",
            "locator": "section:4.1",
            "sha256": _SHA_B,
            "authenticated": True,
        },
        {
            "gate_id": "RT-04",
            "path": "docs/source_materials/settlement/r10_log.csv",
            "locator": "row:1-12",
            "sha256": _SHA_C,
            "authenticated": True,
        },
        {
            "gate_id": "RT-06",
            "path": "docs/source_materials/acc/tax_memo.pdf",
            "locator": "para:12",
            "sha256": _SHA_D,
            "authenticated": True,
        },
    ]


# --- Default-off -----------------------------------------------------------------------


def test_default_off_returns_none() -> None:
    assert evaluate_ann_c_evidence_submission_guard(None) is None
    assert evaluate_ann_c_evidence_submission_guard({}) is None
    assert (
        evaluate_ann_c_evidence_submission_guard(
            {"ann_c_evidence_submission_guard": {"enabled": False}}
        )
        is None
    )


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ("bad", "mapping or None"),
        ({"ann_c_evidence_submission_guard": "bad"}, "must be a mapping"),
        (
            {"ann_c_evidence_submission_guard": {"enabled": True, "extra": 1}},
            "unsupported keys",
        ),
        ({"ann_c_evidence_submission_guard": {"enabled": "yes"}}, "must be a bool"),
        (
            {
                "ann_c_evidence_submission_guard": {
                    "enabled": True,
                    "fail_closed": "no",
                }
            },
            "fail_closed must be a bool",
        ),
        (
            {
                "ann_c_evidence_submission_guard": {
                    "enabled": True,
                    "non_reliance_notice": 123,
                }
            },
            "non_reliance_notice must be a string",
        ),
        (
            {
                "ann_c_evidence_submission_guard": {
                    "enabled": True,
                    "owner_role": 123,
                }
            },
            "owner_role must be a string",
        ),
    ],
)
def test_config_entry_point_refuses_malformed_blocks(
    config: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_ann_c_evidence_submission_guard(config)  # type: ignore[arg-type]


# --- Candidate reference collection & hostile validation -------------------------------


def test_collect_candidate_references_valid_and_deduplicates() -> None:
    ref_obj = CandidateEvidenceReference(
        gate_id="RT-02",
        path="docs/source_materials/wbs/cost_basis.pdf",
        locator="page:3",
        sha256=_SHA_A,
    )
    refs = collect_candidate_evidence_references(
        [
            ref_obj,
            {
                "gate_id": "RT-02",
                "path": " docs/source_materials/wbs/cost_basis.pdf ",
                "locator": " page:3 ",
                "sha256": _SHA_A,
            },
        ]
    )
    assert refs == (ref_obj,)


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("not-a-sequence", "not a string"),
        (["bad-item"], "must be a mapping or CandidateEvidenceReference"),
        (
            [
                {
                    "gate_id": "RT-02",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                    "extra": 1,
                }
            ],
            "unsupported keys",
        ),
        (
            [{"gate_id": 1, "path": "a.pdf", "locator": "p1", "sha256": _SHA_A}],
            "gate_id must be a string",
        ),
        (
            [{"gate_id": "RT-99", "path": "a.pdf", "locator": "p1", "sha256": _SHA_A}],
            "unknown gate_id",
        ),
        (
            [{"gate_id": "RT-02", "path": 1, "locator": "p1", "sha256": _SHA_A}],
            "path must be a string",
        ),
        (
            [{"gate_id": "RT-02", "path": "  ", "locator": "p1", "sha256": _SHA_A}],
            "path must be a non-empty string",
        ),
        (
            [{"gate_id": "RT-02", "path": "a.pdf", "locator": 1, "sha256": _SHA_A}],
            "locator must be a string",
        ),
        (
            [{"gate_id": "RT-02", "path": "a.pdf", "locator": "  ", "sha256": _SHA_A}],
            "locator must be a non-empty string",
        ),
        (
            [{"gate_id": "RT-02", "path": "a.pdf", "locator": "p1", "sha256": 1}],
            "sha256 must be a string",
        ),
        (
            [
                {
                    "gate_id": "RT-02",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": "deadbeef",
                }
            ],
            "64-character lowercase hex",
        ),
        (
            [
                {
                    "gate_id": "RT-02",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                    "authenticated": "true",
                }
            ],
            "authenticated must be a bool",
        ),
    ],
)
def test_collect_candidate_references_refuses_bad_inputs(
    raw: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        collect_candidate_evidence_references(raw)  # type: ignore[arg-type]


def test_collect_candidate_references_refuses_conflicting_sha256() -> None:
    with pytest.raises(ValueError, match="conflicting sha256"):
        collect_candidate_evidence_references(
            [
                {
                    "gate_id": "RT-02",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                },
                {
                    "gate_id": "RT-02",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_B,
                },
            ]
        )


def test_dataclass_refuses_non_bool_authenticated() -> None:
    with pytest.raises(ValueError, match="authenticated must be a bool"):
        CandidateEvidenceReference(
            gate_id="RT-02",
            path="a.pdf",
            locator="p1",
            sha256=_SHA_A,
            authenticated=1,  # type: ignore[arg-type]
        )


# --- Owner Q&A (IntendedDecision-style) & fail-closed gate ----------------------------


def test_owner_questions_match_intended_decision_contract() -> None:
    candidate = CandidateEvidenceReference(
        gate_id="RT-02",
        path="docs/source_materials/wbs/cost_basis.pdf",
        locator="page:3",
        sha256=_SHA_A,
    )
    questions = build_owner_evidence_questions(
        missing_gates=("RT-02", "RT-03"),
        candidate_references=(candidate,),
    )
    assert len(questions) == 2
    assert "page:3" in questions[0].decision_question
    assert "no candidate reference submitted" in questions[1].decision_question
    for q in questions:
        # Must validate cleanly against the canonical IntendedDecision model
        model = IntendedDecision.model_validate(q.to_intended_decision_dict())
        assert model.decision_id == q.decision_id


def test_owner_questions_refuses_bad_role_or_gate() -> None:
    with pytest.raises(ValueError, match="owner_role"):
        build_owner_evidence_questions(
            missing_gates=("RT-02",),
            candidate_references=(),
            owner_role="   ",
        )
    with pytest.raises(ValueError, match="unknown gate_id"):
        build_owner_evidence_questions(
            missing_gates=("RT-99",),
            candidate_references=(),
        )


def test_fail_closed_blocks_missing_or_unauthenticated_gates() -> None:
    with pytest.raises(EvidenceSubmissionGateError, match="bankable=False"):
        evaluate_evidence_submission_gate(
            candidate_references=[
                {
                    "gate_id": "RT-02",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                    "authenticated": False,
                }
            ],
            authenticated_gates=("RT-02",),
            fail_closed=True,
        )


def _registered_gate_refs(
    repo: EvidenceRepository,
    *,
    gates: tuple[str, ...] = GATE_IDS,
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for gate_id in gates:
        locator = f"section:{gate_id.lower()}"
        path, digest = repo.add_record(
            gate=AUDIT_GATE_ID,
            evidence_key=gate_evidence_key(gate_id),
            claims={
                "gate_id": gate_id,
                "issue_ref": GATE_ISSUE_MAP[gate_id],
                "locator": locator,
            },
        )
        out.append(
            {
                "gate_id": gate_id,
                "path": path,
                "locator": locator,
                "sha256": digest,
                "authenticated": True,
            }
        )
    return out


def test_advisory_mode_emits_structured_qa_and_enforces_hold_union(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = use_evidence_repository(monkeypatch, tmp_path)
    decision = evaluate_ann_c_evidence_submission_guard(
        {
            "ann_c_evidence_submission_guard": {
                "enabled": True,
                "fail_closed": False,
                "candidate_references": _registered_gate_refs(repo, gates=("RT-02",)),
                "authenticated_gates": ["RT-02"],
            }
        }
    )
    assert decision is not None
    assert decision.status == "HELD_UNAUTHENTICATED"
    assert decision.bankable is False
    assert decision.authenticated_gates == ("RT-02",)
    assert decision.missing_gates == ("RT-03", "RT-04", "RT-06")
    assert decision.hold_union == HOLD_UNION
    assert len(decision.owner_questions) == 3
    payload = decision.to_dict()
    assert payload["bankable"] is False
    assert payload["hold_union"] == list(HOLD_UNION)
    assert [q["gate_id"] for q in payload["owner_questions"]] == [
        "RT-03",
        "RT-04",
        "RT-06",
    ]


def test_all_gates_authenticated_still_enforces_bankable_false_and_hold_union(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Unregistered caller-asserted references fail closed (#2679).
    with pytest.raises(EvidenceSubmissionGateError, match="bankable=False"):
        evaluate_ann_c_evidence_submission_guard(
            {
                "ann_c_evidence_submission_guard": {
                    "enabled": True,
                    "fail_closed": True,
                    "candidate_references": _all_auth_refs(),
                    "authenticated_gates": list(GATE_IDS),
                }
            }
        )

    repo = use_evidence_repository(monkeypatch, tmp_path)
    decision = evaluate_ann_c_evidence_submission_guard(
        {
            "ann_c_evidence_submission_guard": {
                "enabled": True,
                "fail_closed": True,
                "candidate_references": _registered_gate_refs(repo),
                "authenticated_gates": list(GATE_IDS),
            }
        }
    )
    assert decision is not None
    assert decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    assert decision.bankable is False
    assert decision.missing_gates == ()
    assert decision.authenticated_gates == GATE_IDS
    assert decision.hold_union == HOLD_UNION
    assert decision.non_reliance_notice == DEFAULT_NON_RELIANCE_NOTICE


# --- Hostile HOLD_UNION / gate-list guards ---------------------------------------------


def test_refuses_hold_withdrawal_or_missing_hold_tokens() -> None:
    with pytest.raises(ValueError, match="contradicting the active HOLD union"):
        evaluate_evidence_submission_gate(
            non_reliance_notice="F-5 #1110 v15.6.1 bankable=True lender-ready",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="lacks HOLD_UNION token"):
        evaluate_evidence_submission_gate(
            non_reliance_notice="Non-reliance notice without hold tokens.",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="non-empty string"):
        evaluate_evidence_submission_gate(
            non_reliance_notice="   ",
            fail_closed=False,
        )


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"required_gates": "RT-02"}, "not a string"),
        ({"required_gates": []}, "must not be empty"),
        ({"required_gates": ["RT-99"]}, "unknown gate_id"),
        ({"authenticated_gates": "RT-02"}, "not a string"),
        ({"authenticated_gates": ["RT-99"]}, "unknown authenticated gate"),
    ],
)
def test_refuses_invalid_gate_arguments(kwargs: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_evidence_submission_gate(fail_closed=False, **kwargs)  # type: ignore[arg-type]
