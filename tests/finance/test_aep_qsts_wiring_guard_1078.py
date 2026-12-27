"""Tests for the #1078 authenticated AEP/QSTS finance-wiring guard."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from analytics.feasibility_report_contract.assessment_scope import IntendedDecision
from analytics.run_identity import HOLD_UNION
from finance.aep_qsts_wiring_guard import (
    DEFAULT_NON_RELIANCE_NOTICE,
    GATE_ID,
    OUTCOME_EVIDENCE_KEY,
    AepQstsOutcomeReference,
    AepQstsWiringGateError,
    build_owner_wiring_questions,
    collect_aep_qsts_outcome_references,
    evaluate_aep_qsts_wiring_gate,
    evaluate_aep_qsts_wiring_guard,
)
from tests._audit_evidence import use_evidence_repository

_SHA_A = "a" * 64
_SHA_B = hashlib.sha256(b"before-after-oracle-1078").hexdigest()


def test_default_off_returns_none() -> None:
    assert evaluate_aep_qsts_wiring_guard(None) is None
    assert evaluate_aep_qsts_wiring_guard({}) is None
    assert (
        evaluate_aep_qsts_wiring_guard({"aep_qsts_wiring_guard": {"enabled": False}})
        is None
    )


@pytest.mark.parametrize(
    ("config", "match"),
    [
        ("bad", "mapping or None"),
        ({"aep_qsts_wiring_guard": "bad"}, "must be a mapping"),
        ({"aep_qsts_wiring_guard": {"enabled": True, "extra": 1}}, "unsupported keys"),
        ({"aep_qsts_wiring_guard": {"enabled": "yes"}}, "enabled must be a bool"),
        (
            {"aep_qsts_wiring_guard": {"enabled": True, "fail_closed": "no"}},
            "fail_closed must be a bool",
        ),
        (
            {"aep_qsts_wiring_guard": {"enabled": True, "non_reliance_notice": 123}},
            "non_reliance_notice must be a string",
        ),
        (
            {"aep_qsts_wiring_guard": {"enabled": True, "owner_role": 123}},
            "owner_role must be a string",
        ),
    ],
)
def test_config_entry_point_refuses_malformed_blocks(
    config: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_aep_qsts_wiring_guard(config)  # type: ignore[arg-type]


def test_collect_outcome_references_valid_and_deduplicates() -> None:
    ref = AepQstsOutcomeReference(
        run_id="qsts-run-01",
        path="docs/source_materials/qsts/outcome.json",
        locator="summary.aep_mwh",
        sha256=_SHA_A,
    )
    refs = collect_aep_qsts_outcome_references(
        [
            ref,
            {
                "run_id": " qsts-run-01 ",
                "path": " docs/source_materials/qsts/outcome.json ",
                "locator": " summary.aep_mwh ",
                "sha256": _SHA_A,
            },
        ]
    )
    assert refs == (ref,)


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("bad", "not a string"),
        (["bad"], "must be a mapping or AepQstsOutcomeReference"),
        (
            [
                {
                    "run_id": "r1",
                    "path": "a.json",
                    "locator": "k",
                    "sha256": _SHA_A,
                    "extra": 1,
                }
            ],
            "unsupported keys",
        ),
        (
            [{"run_id": 1, "path": "a.json", "locator": "k", "sha256": _SHA_A}],
            "run_id must be a string",
        ),
        (
            [{"run_id": "  ", "path": "a.json", "locator": "k", "sha256": _SHA_A}],
            "run_id must be a non-empty string",
        ),
        (
            [{"run_id": "r1", "path": "a.json", "locator": "k", "sha256": "deadbeef"}],
            "64-character lowercase hex",
        ),
        (
            [
                {
                    "run_id": "r1",
                    "path": "a.json",
                    "locator": "k",
                    "sha256": _SHA_A,
                    "authenticated": "yes",
                }
            ],
            "authenticated must be a bool",
        ),
    ],
)
def test_collect_outcome_references_refuses_bad_inputs(raw: object, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        collect_aep_qsts_outcome_references(raw)  # type: ignore[arg-type]


def test_collect_outcome_references_refuses_conflicting_sha256() -> None:
    with pytest.raises(ValueError, match="conflicting sha256"):
        collect_aep_qsts_outcome_references(
            [
                {
                    "run_id": "r1",
                    "path": "a.json",
                    "locator": "k",
                    "sha256": _SHA_A,
                },
                {
                    "run_id": "r1",
                    "path": "a.json",
                    "locator": "k",
                    "sha256": _SHA_B,
                },
            ]
        )


def test_dataclass_refuses_non_bool_authenticated() -> None:
    with pytest.raises(ValueError, match="authenticated must be a bool"):
        AepQstsOutcomeReference(
            run_id="r1",
            path="a.json",
            locator="k",
            sha256=_SHA_A,
            authenticated=1,  # type: ignore[arg-type]
        )


def test_owner_questions_match_intended_decision_contract() -> None:
    questions = build_owner_wiring_questions(
        upstream_1075_accepted=False,
        upstream_1076_accepted=False,
        has_authenticated_outcome=False,
        has_oracle=False,
        has_owner_signoff=False,
    )
    assert len(questions) == 5
    for q in questions:
        model = IntendedDecision.model_validate(q.to_intended_decision_dict())
        assert model.decision_id == q.decision_id

    with pytest.raises(ValueError, match="owner_role"):
        build_owner_wiring_questions(
            upstream_1075_accepted=False,
            upstream_1076_accepted=True,
            has_authenticated_outcome=True,
            has_oracle=True,
            has_owner_signoff=True,
            owner_role="  ",
        )


def test_fail_closed_blocks_and_advisory_mode_emits_qa() -> None:
    with pytest.raises(AepQstsWiringGateError, match="bankable=False"):
        evaluate_aep_qsts_wiring_gate(fail_closed=True)

    decision = evaluate_aep_qsts_wiring_guard(
        {
            "aep_qsts_wiring_guard": {
                "enabled": True,
                "fail_closed": False,
                "finance_wiring_mode": "advisory_oracle_only",
                "upstream_1075_accepted": True,
            }
        }
    )
    assert decision is not None
    assert decision.status == "HELD_UNAUTHENTICATED"
    assert decision.bankable is False
    assert decision.finance_wired is False
    assert decision.hold_union == HOLD_UNION
    payload = decision.to_dict()
    assert payload["bankable"] is False
    assert len(payload["owner_questions"]) == 4


def test_admitted_wiring_still_enforces_bankable_false_and_hold_union(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Caller-asserted outcome without registered #1078 record fails closed (#2679).
    with pytest.raises(AepQstsWiringGateError, match="bankable=False"):
        evaluate_aep_qsts_wiring_guard(
            {
                "aep_qsts_wiring_guard": {
                    "enabled": True,
                    "fail_closed": True,
                    "finance_wiring_mode": "wired_with_owner_signoff",
                    "upstream_1075_accepted": True,
                    "upstream_1076_accepted": True,
                    "outcome_references": [
                        {
                            "run_id": "qsts-run-01",
                            "path": "private/qsts/outcome.json",
                            "locator": "summary.aep_mwh",
                            "sha256": _SHA_A,
                            "authenticated": True,
                        }
                    ],
                    "before_after_oracle_sha256": _SHA_B,
                    "owner_signoff_id": "ak-signoff-2026-12-16",
                }
            }
        )

    repo = use_evidence_repository(monkeypatch, tmp_path)
    out_path, out_sha = repo.add_record(
        gate=GATE_ID,
        evidence_key=OUTCOME_EVIDENCE_KEY,
        claims={
            "run_id": "qsts-run-01",
            "locator": "summary.aep_mwh",
            "finance_wiring_mode": "wired_with_owner_signoff",
            "upstream_1075_accepted": 1,
            "upstream_1076_accepted": 1,
            "before_after_oracle_sha256": _SHA_B,
            "owner_signoff_id": "ak-signoff-2026-12-16",
        },
    )
    decision = evaluate_aep_qsts_wiring_guard(
        {
            "aep_qsts_wiring_guard": {
                "enabled": True,
                "fail_closed": True,
                "finance_wiring_mode": "wired_with_owner_signoff",
                "upstream_1075_accepted": True,
                "upstream_1076_accepted": True,
                "outcome_references": [
                    {
                        "run_id": "qsts-run-01",
                        "path": out_path,
                        "locator": "summary.aep_mwh",
                        "sha256": out_sha,
                        "authenticated": True,
                    }
                ],
                "before_after_oracle_sha256": _SHA_B,
                "owner_signoff_id": "ak-signoff-2026-12-16",
            }
        }
    )
    assert decision is not None
    assert decision.status == "EVIDENCE_ADMITTED_HOLD_ACTIVE"
    assert decision.bankable is False
    assert decision.finance_wired is True
    assert decision.owner_questions == ()
    assert decision.non_reliance_notice == DEFAULT_NON_RELIANCE_NOTICE


@pytest.mark.parametrize(
    ("flag", "match"),
    [
        ("allow_inferred_revenue", "inferred revenue"),
        ("allow_synthetic_feeder_in_finance", "synthetic feeder data"),
    ],
)
def test_refuses_inferred_revenue_or_synthetic_feeder(flag: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        evaluate_aep_qsts_wiring_guard(
            {
                "aep_qsts_wiring_guard": {
                    "enabled": True,
                    "fail_closed": False,
                    flag: True,
                }
            }
        )


def test_refuses_hold_withdrawal_and_invalid_mode_or_oracle() -> None:
    with pytest.raises(ValueError, match="contradicting the active HOLD union"):
        evaluate_aep_qsts_wiring_gate(
            non_reliance_notice="F-5 #1110 v15.6.1 bankable=True lender-ready",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="lacks HOLD_UNION token"):
        evaluate_aep_qsts_wiring_gate(
            non_reliance_notice="Non-reliance notice without hold tokens.",
            fail_closed=False,
        )
    with pytest.raises(ValueError, match="non-empty string"):
        evaluate_aep_qsts_wiring_gate(non_reliance_notice="  ", fail_closed=False)
    with pytest.raises(ValueError, match="finance_wiring_mode must be one of"):
        evaluate_aep_qsts_wiring_gate(finance_wiring_mode="auto", fail_closed=False)
    with pytest.raises(ValueError, match="before_after_oracle_sha256"):
        evaluate_aep_qsts_wiring_gate(
            before_after_oracle_sha256="bad", fail_closed=False
        )
