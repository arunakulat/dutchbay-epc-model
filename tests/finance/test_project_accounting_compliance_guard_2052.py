"""Tests for the runtime ACC-01..ACC-12 compliance guard (#2052)."""

from __future__ import annotations

import pytest

from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import HOLD_UNION
from finance.project_accounting_compliance_guard import (
    ACC_DETERMINATION_IDS,
    DEFAULT_NON_RELIANCE_NOTICE,
    AccountingComplianceGateError,
    AccountingEvidenceReference,
    build_owner_accounting_questions,
    collect_accounting_evidence_references,
    evaluate_accounting_compliance_gate,
    evaluate_project_accounting_compliance_guard,
)

_SHA_A = "a" * 64
_SHA_B = "b" * 64


def _all_auth_refs() -> list[dict[str, object]]:
    return [
        {
            "determination_id": det_id,
            "jurisdiction": "LK",
            "entity_id": "SPV-A",
            "path": f"docs/source_materials/acc/{det_id.lower()}.pdf",
            "locator": "section:1",
            "sha256": _SHA_A,
            "authenticated": True,
        }
        for det_id in ACC_DETERMINATION_IDS
    ]


def test_default_off_returns_none() -> None:
    assert evaluate_project_accounting_compliance_guard(None) is None
    assert evaluate_project_accounting_compliance_guard({}) is None
    assert (
        evaluate_project_accounting_compliance_guard(
            {"project_accounting_compliance_guard": {"enabled": False}}
        )
        is None
    )


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ("bad", "mapping or None"),
        ({"project_accounting_compliance_guard": "bad"}, "must be a mapping"),
        (
            {"project_accounting_compliance_guard": {"enabled": True, "extra": 1}},
            "unsupported keys",
        ),
        (
            {"project_accounting_compliance_guard": {"enabled": "yes"}},
            "enabled must be a bool",
        ),
        (
            {
                "project_accounting_compliance_guard": {
                    "enabled": True,
                    "fail_closed": "no",
                }
            },
            "fail_closed must be a bool",
        ),
        (
            {
                "project_accounting_compliance_guard": {
                    "enabled": True,
                    "non_reliance_notice": 123,
                }
            },
            "non_reliance_notice must be a string",
        ),
        (
            {
                "project_accounting_compliance_guard": {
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
        evaluate_project_accounting_compliance_guard(config)  # type: ignore[arg-type]


def test_collect_accounting_evidence_references_valid_and_deduplicates() -> None:
    ref = AccountingEvidenceReference(
        determination_id="ACC-01",
        jurisdiction="LK",
        entity_id="SPV-A",
        path="docs/source_materials/acc/acc-01.pdf",
        locator="page:1",
        sha256=_SHA_A,
    )
    refs = collect_accounting_evidence_references(
        [
            ref,
            {
                "determination_id": "ACC-01",
                "jurisdiction": " LK ",
                "entity_id": " SPV-A ",
                "path": " docs/source_materials/acc/acc-01.pdf ",
                "locator": " page:1 ",
                "sha256": _SHA_A,
            },
        ]
    )
    assert refs == (ref,)


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("bad", "not a string"),
        (["bad"], "must be a mapping or AccountingEvidenceReference"),
        (
            [
                {
                    "determination_id": "ACC-01",
                    "jurisdiction": "LK",
                    "entity_id": "SPV-A",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                    "extra": 1,
                }
            ],
            "unsupported keys",
        ),
        (
            [
                {
                    "determination_id": 1,
                    "jurisdiction": "LK",
                    "entity_id": "SPV-A",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                }
            ],
            "determination_id must be a string",
        ),
        (
            [
                {
                    "determination_id": "ACC-99",
                    "jurisdiction": "LK",
                    "entity_id": "SPV-A",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                }
            ],
            "unknown determination_id",
        ),
        (
            [
                {
                    "determination_id": "ACC-01",
                    "jurisdiction": "  ",
                    "entity_id": "SPV-A",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                }
            ],
            "jurisdiction must be a non-empty string",
        ),
        (
            [
                {
                    "determination_id": "ACC-01",
                    "jurisdiction": "LK",
                    "entity_id": "SPV-A",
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
                    "determination_id": "ACC-01",
                    "jurisdiction": "LK",
                    "entity_id": "SPV-A",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                    "authenticated": "yes",
                }
            ],
            "authenticated must be a bool",
        ),
    ],
)
def test_collect_accounting_evidence_references_refuses_bad_inputs(
    raw: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        collect_accounting_evidence_references(raw)  # type: ignore[arg-type]


def test_collect_accounting_evidence_references_refuses_conflicting_sha256() -> None:
    with pytest.raises(ValueError, match="conflicting sha256"):
        collect_accounting_evidence_references(
            [
                {
                    "determination_id": "ACC-01",
                    "jurisdiction": "LK",
                    "entity_id": "SPV-A",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_A,
                },
                {
                    "determination_id": "ACC-01",
                    "jurisdiction": "LK",
                    "entity_id": "SPV-A",
                    "path": "a.pdf",
                    "locator": "p1",
                    "sha256": _SHA_B,
                },
            ]
        )


def test_dataclass_refuses_non_bool_authenticated() -> None:
    with pytest.raises(ValueError, match="authenticated must be a bool"):
        AccountingEvidenceReference(
            determination_id="ACC-01",
            jurisdiction="LK",
            entity_id="SPV-A",
            path="a.pdf",
            locator="p1",
            sha256=_SHA_A,
            authenticated=1,  # type: ignore[arg-type]
        )


def test_owner_questions_match_intended_decision_contract() -> None:
    ref = AccountingEvidenceReference(
        determination_id="ACC-01",
        jurisdiction="LK",
        entity_id="SPV-A",
        path="docs/source_materials/acc/acc-01.pdf",
        locator="page:1",
        sha256=_SHA_A,
    )
    questions = build_owner_accounting_questions(
        missing_determinations=("ACC-01", "ACC-02"),
        candidate_references=(ref,),
    )
    assert len(questions) == 2
    assert "SPV-A/LK" in questions[0].decision_question
    assert "no candidate reference submitted" in questions[1].decision_question
    for q in questions:
        model = IntendedDecision.model_validate(q.to_intended_decision_dict())
        assert model.decision_id == q.decision_id


def test_owner_questions_refuses_bad_role_or_determination() -> None:
    with pytest.raises(ValueError, match="owner_role"):
        build_owner_accounting_questions(
            missing_determinations=("ACC-01",),
            candidate_references=(),
            owner_role="  ",
        )
    with pytest.raises(ValueError, match="unknown determination_id"):
        build_owner_accounting_questions(
            missing_determinations=("ACC-99",),
            candidate_references=(),
        )


def test_fail_closed_blocks_and_advisory_mode_emits_qa() -> None:
    with pytest.raises(AccountingComplianceGateError, match="bankable=False"):
        evaluate_accounting_compliance_gate(fail_closed=True)

    decision = evaluate_project_accounting_compliance_guard(
        {
            "project_accounting_compliance_guard": {
                "enabled": True,
                "fail_closed": False,
                "required_determinations": ["ACC-01", "ACC-02"],
                "candidate_references": [
                    {
                        "determination_id": "ACC-01",
                        "jurisdiction": "LK",
                        "entity_id": "SPV-A",
                        "path": "docs/source_materials/acc/acc-01.pdf",
                        "locator": "page:1",
                        "sha256": _SHA_A,
                        "authenticated": True,
                    }
                ],
                "authenticated_determinations": ["ACC-01"],
            }
        }
    )
    assert decision is not None
    assert decision.status == "HELD_UNAUTHENTICATED"
    assert decision.bankable is False
    assert decision.authenticated_determinations == ("ACC-01",)
    assert decision.missing_determinations == ("ACC-02",)
    assert decision.hold_union == HOLD_UNION
    payload = decision.to_dict()
    assert payload["bankable"] is False
    assert payload["owner_questions"][0]["determination_id"] == "ACC-02"


def test_all_authenticated_still_enforces_bankable_false_and_hold_union() -> None:
    decision = evaluate_project_accounting_compliance_guard(
        {
            "project_accounting_compliance_guard": {
                "enabled": True,
                "fail_closed": True,
                "candidate_references": _all_auth_refs(),
                "authenticated_determinations": list(ACC_DETERMINATION_IDS),
            }
        }
    )
    assert decision is not None
    assert decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    assert decision.bankable is False
    assert decision.missing_determinations == ()
    assert decision.non_reliance_notice == DEFAULT_NON_RELIANCE_NOTICE


@pytest.mark.parametrize(
    ("flag", "match"),
    [
        ("allow_pooled_debt_or_tax", "pooled debt/tax is forbidden"),
        ("allow_blended_tariff", "blended tariff is forbidden"),
        ("allow_inferred_statutory_consolidation", "inferred statutory consolidation"),
    ],
)
def test_refuses_forbidden_pooling_blending_or_consolidation(
    flag: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_project_accounting_compliance_guard(
            {
                "project_accounting_compliance_guard": {
                    "enabled": True,
                    "fail_closed": False,
                    flag: True,
                }
            }
        )


def test_refuses_hold_withdrawal_and_invalid_gate_args() -> None:
    with pytest.raises(ValueError, match="contradicting the active HOLD union"):
        evaluate_accounting_compliance_gate(
            non_reliance_notice="F-5 #1110 v15.6.1 bankable=True lender-ready",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="lacks HOLD_UNION token"):
        evaluate_accounting_compliance_gate(
            non_reliance_notice="Non-reliance notice without hold tokens.",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="non-empty string"):
        evaluate_accounting_compliance_gate(
            non_reliance_notice="  ",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="not a string"):
        evaluate_accounting_compliance_gate(
            required_determinations="ACC-01",  # type: ignore[arg-type]
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="must not be empty"):
        evaluate_accounting_compliance_gate(
            required_determinations=[],
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="unknown determination_id"):
        evaluate_accounting_compliance_gate(
            required_determinations=["ACC-99"],
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="not a string"):
        evaluate_accounting_compliance_gate(
            authenticated_determinations="ACC-01",  # type: ignore[arg-type]
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="unknown authenticated determination"):
        evaluate_accounting_compliance_gate(
            authenticated_determinations=["ACC-99"],
            fail_closed=False,
        )
