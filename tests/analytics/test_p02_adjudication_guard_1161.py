"""Unit tests for runtime P02 111-finding adjudication guard (#1161)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from analytics import p02_adjudication_guard as guard
from analytics.p02_adjudication_guard import (
    BLOCKED_FINDING_ID,
    EVIDENCE_KEY,
    GATE_ID,
    P02AdjudicationGuardError,
    P02AdjudicationRequest,
    P02FindingAdjudication,
    adjudications_sha256,
    evaluate_p02_adjudication_guard,
    load_finding_population,
)
from analytics.run_identity import HOLD_UNION
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_SHA_40 = "a" * 40
_SHA_64 = "b" * 64


def _request(*, enabled: bool = True, attested: bool = True) -> P02AdjudicationRequest:
    return P02AdjudicationRequest(
        implementer_id="p02-implementer",
        reviewer_id="p02-independent-reviewer",
        sandbox_commit_sha=_SHA_40,
        independence_attested=attested,
        enabled=enabled,
        runtime_evidence_verified=True,
    )


def _registered_ids() -> list[str]:
    """Read the IDs straight from the audit register, not through the guard."""
    register = json.loads(guard.FINDINGS_REGISTER_PATH.read_text(encoding="utf-8"))
    ids = [row["finding_id"] for row in register["findings"]]
    return [BLOCKED_FINDING_ID, *(i for i in ids if i != BLOCKED_FINDING_ID)]


def _population_111() -> tuple[P02FindingAdjudication, ...]:
    blocked, *others = _registered_ids()
    rows = [
        P02FindingAdjudication(
            finding_id=blocked,
            evidence_period="current_main",
            status="blocked_external",
        )
    ]
    for idx, finding_id in enumerate(others):
        delivered = idx < 5
        rows.append(
            P02FindingAdjudication(
                finding_id=finding_id,
                evidence_period="current_main" if delivered else "audited_commit",
                status="review_pending" if delivered else "not_reassessed",
            )
        )
    return tuple(rows)


def _all_closed(prefix: str | None = None) -> tuple[P02FindingAdjudication, ...]:
    """Declare every finding but the blocked one closed, with invented IDs on request."""
    rows = _population_111()
    return (
        rows[0],
        *(
            replace(
                row,
                finding_id=f"{prefix}-{idx:03d}" if prefix else row.finding_id,
                status="closed_verified",
                source_sha256=_SHA_64,
                owner_approved=True,
            )
            for idx, row in enumerate(rows[1:])
        ),
    )


def _with_result(
    repository: EvidenceRepository,
    findings: tuple[P02FindingAdjudication, ...],
) -> P02AdjudicationRequest:
    """Register an independent result for ``findings`` and return a request that names it."""
    request = _request()
    claims: dict[str, str | int] = {
        "implementer_id": request.implementer_id,
        "reviewer_id": request.reviewer_id,
        "sandbox_commit_sha": request.sandbox_commit_sha,
        "locator": "adjudications",
        "findings_register_sha256": hashlib.sha256(
            guard.FINDINGS_REGISTER_PATH.read_bytes()
        ).hexdigest(),
        "adjudications_sha256": adjudications_sha256(findings),
        "closed_verified_count": sum(r.status == "closed_verified" for r in findings),
    }
    path, digest = repository.add_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        claims=claims,
        path=f"evidence/{claims['adjudications_sha256']}.json",
    )
    return replace(
        request, result_path=path, result_locator="adjudications", result_sha256=digest
    )


def test_default_off_request_preserves_holds_and_bankable_false() -> None:
    receipt = evaluate_p02_adjudication_guard(_request(enabled=False))
    assert receipt.enabled is False
    assert receipt.adjudication_complete is False
    assert receipt.bankable is False
    assert receipt.release_authorized is False
    assert receipt.hold_union == HOLD_UNION
    assert len(receipt.receipt_sha256) == 64


def test_a_switched_off_guard_needs_no_register(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The container image leaves docs/ out, so the default request must not read it."""
    rows = _population_111()
    monkeypatch.setattr(guard, "FINDINGS_REGISTER_PATH", tmp_path / "absent")
    receipt = evaluate_p02_adjudication_guard(_request(enabled=False))
    assert receipt.enabled is False and receipt.bankable is False
    with pytest.raises(P02AdjudicationGuardError, match="cannot claim completion"):
        replace(receipt, adjudication_complete=True)
    with pytest.raises(P02AdjudicationGuardError, match="missing or malformed"):
        evaluate_p02_adjudication_guard(_request(enabled=True), rows)


def test_enabled_111_population_surfaces_owner_questions_and_keeps_holds() -> None:
    receipt = evaluate_p02_adjudication_guard(_request(enabled=True), _population_111())
    assert receipt.enabled is True
    assert receipt.total_findings == 111
    assert receipt.blocked_external_count == 1
    assert receipt.review_pending_count == 5
    assert receipt.not_reassessed_count == 105
    assert receipt.adjudication_complete is False
    assert receipt.bankable is False
    assert receipt.release_authorized is False
    assert len(receipt.owner_questions) == 111
    assert receipt.owner_questions[0].intended_decision == "DEFER"
    assert receipt.owner_questions[1].intended_decision == "CONFIRM"
    assert receipt.owner_questions[6].intended_decision == "REVISE"


def test_closures_stated_by_a_registered_result_are_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    pop = list(_population_111())
    pop[1] = replace(
        pop[1],
        evidence_period="refuter",
        status="closed_verified",
        source_sha256=_SHA_64,
        owner_approved=True,
    )
    request = _with_result(repository, tuple(pop))
    receipt = evaluate_p02_adjudication_guard(request, pop)
    assert receipt.closed_verified_count == 1
    assert receipt.review_pending_count == 4
    assert [b.sha256 for b in receipt.bound_evidence] == [request.result_sha256]
    assert len(receipt.owner_questions) == 110
    assert receipt.bankable is False
    reordered = evaluate_p02_adjudication_guard(request, pop[::-1])
    assert reordered.receipt_sha256 == receipt.receipt_sha256

    # The blocked finding keeps the adjudication open even when all others are closed.
    closed = _all_closed()
    full = evaluate_p02_adjudication_guard(_with_result(repository, closed), closed)
    assert full.closed_verified_count == len(closed) - 1
    assert [q.finding_id for q in full.owner_questions] == [BLOCKED_FINDING_ID]
    assert full.adjudication_complete is False

    # The result covers the exact rows it was written for, and no others.
    changed = [*pop[:1], replace(pop[1], source_sha256="c" * 64), *pop[2:]]
    refused = evaluate_p02_adjudication_guard(request, changed)
    assert refused.closed_verified_count == 0
    assert "adjudications_sha256" in refused.owner_questions[1].blocking_reason


def test_declared_closures_without_a_result_stay_pending() -> None:
    """The #2679 reproduction with real IDs: declared closures are not closures."""
    closed = _all_closed()
    root = Path(__file__).resolve().parents[2]
    for change, reason in (
        ({}, "evidence_digest_is_placeholder"),
        (
            {
                "result_path": "AGENTS.md",
                "result_sha256": hashlib.sha256(
                    (root / "AGENTS.md").read_bytes()
                ).hexdigest(),
            },
            "evidence_record_not_registered:AGENTS.md",
        ),
    ):
        receipt = evaluate_p02_adjudication_guard(replace(_request(), **change), closed)
        assert receipt.closed_verified_count == 0
        assert receipt.review_pending_count == len(closed) - 1
        assert receipt.bound_evidence == ()
        assert receipt.adjudication_complete is False
        assert len(receipt.owner_questions) == len(closed)
        assert reason in receipt.owner_questions[1].blocking_reason


def test_invented_finding_ids_are_refused() -> None:
    """The #2679 reproduction: 110 invented IDs plus the blocked one."""
    for prefix in ("INVENTED-A", "INVENTED-B"):
        with pytest.raises(P02AdjudicationGuardError, match="110 unknown"):
            evaluate_p02_adjudication_guard(_request(), _all_closed(prefix))


def test_receipt_digest_covers_each_row_and_not_only_the_counts() -> None:
    rows = _population_111()
    swapped = list(rows)
    swapped[1] = replace(rows[1], status=rows[-1].status)
    swapped[-1] = replace(rows[-1], status=rows[1].status)
    first = evaluate_p02_adjudication_guard(_request(), rows)
    second = evaluate_p02_adjudication_guard(_request(), swapped)
    assert first.not_reassessed_count == second.not_reassessed_count
    assert first.review_pending_count == second.review_pending_count
    assert first.receipt_sha256 != second.receipt_sha256


def _blocked_row_only() -> tuple[P02FindingAdjudication, ...]:
    return (
        P02FindingAdjudication(
            finding_id=BLOCKED_FINDING_ID,
            evidence_period="current_main",
            status="blocked_external",
        ),
    )


def test_population_is_the_committed_register(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    population, digest = load_finding_population()
    assert population == set(_registered_ids())
    assert len(population) == 111
    assert digest in (
        guard.FINDINGS_REGISTER_PATH.parents[1] / "PUBLICATION_MANIFEST.sha256"
    ).read_text(encoding="utf-8")

    register = tmp_path / "findings_register.v2.json"
    monkeypatch.setattr(guard, "FINDINGS_REGISTER_PATH", register)
    bodies = (
        None,
        "not json",
        "[]",
        json.dumps({"findings": [{"finding_id": "P2-OTHER"}]}),
        json.dumps({"findings": [{"finding_id": BLOCKED_FINDING_ID}] * 2}),
    )
    for body in bodies:
        if body is not None:
            register.write_text(body, encoding="utf-8")
        with pytest.raises(P02AdjudicationGuardError, match="findings register"):
            evaluate_p02_adjudication_guard(_request(), _blocked_row_only())


def test_relabelled_or_hand_built_receipts_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each case is tried beside one genuine registered result that closes one finding."""
    repository = use_evidence_repository(monkeypatch, tmp_path)
    rows = list(_population_111())
    rows[1] = replace(
        rows[1], status="closed_verified", source_sha256=_SHA_64, owner_approved=True
    )
    genuine = evaluate_p02_adjudication_guard(
        _with_result(repository, tuple(rows)), rows
    )
    held = evaluate_p02_adjudication_guard(_request(), _population_111())
    evidence = genuine.bound_evidence
    all_closed = {
        "closed_verified_count": 110,
        "review_pending_count": 0,
        "not_reassessed_count": 0,
    }
    inflated = replace(
        evidence[0],
        claims=tuple(
            sorted({**dict(evidence[0].claims), "closed_verified_count": 110}.items())
        ),
    )
    for change in (
        {"closed_verified_count": 110},
        {"adjudication_complete": True},
        {"adjudication_complete": True, "bound_evidence": evidence},
        all_closed,
        {**all_closed, "bound_evidence": evidence},
        {**all_closed, "bound_evidence": (inflated,)},
        {"bankable": True},
        {"release_authorized": True},
        {"hold_union": ()},
        {"owner_questions": ()},
        {"owner_questions": held.owner_questions[1:]},
        {"enabled": False},
        {"enabled": 1},
        {"total_findings": 1, "review_pending_count": 0, "not_reassessed_count": 0},
        {
            "blocked_external_count": 0,
            "review_pending_count": held.review_pending_count + 1,
        },
    ):
        with pytest.raises(P02AdjudicationGuardError, match="receipt"):
            replace(held, **change)

    self_reviewed = replace(
        evidence[0],
        claims=tuple(
            sorted(
                {
                    **dict(evidence[0].claims),
                    "reviewer_id": dict(evidence[0].claims)["implementer_id"],
                }.items()
            )
        ),
    )
    with pytest.raises(P02AdjudicationGuardError, match="receipt"):
        replace(genuine, bound_evidence=(self_reviewed,))

    (repository.root / evidence[0].path).unlink()
    with pytest.raises(P02AdjudicationGuardError, match="evidence_record_missing"):
        replace(genuine)


def test_rejects_population_independence_f5_and_validation_violations() -> None:
    with pytest.raises(P02AdjudicationGuardError, match="independence_attested"):
        evaluate_p02_adjudication_guard(
            _request(enabled=True, attested=False), _population_111()
        )

    with pytest.raises(P02AdjudicationGuardError, match="1 missing"):
        evaluate_p02_adjudication_guard(_request(enabled=True), _population_111()[:-1])

    dup = list(_population_111())
    dup[-1] = dup[0]
    with pytest.raises(P02AdjudicationGuardError, match="Duplicate finding_id"):
        evaluate_p02_adjudication_guard(_request(enabled=True), dup)

    missing_blocked = list(_population_111())
    missing_blocked[0] = P02FindingAdjudication(
        finding_id="P2-OTHER",
        evidence_period="current_main",
        status="not_reassessed",
    )
    with pytest.raises(P02AdjudicationGuardError, match=BLOCKED_FINDING_ID):
        evaluate_p02_adjudication_guard(_request(enabled=True), missing_blocked)

    with pytest.raises(P02AdjudicationGuardError, match="blocked_external"):
        P02FindingAdjudication(
            finding_id=BLOCKED_FINDING_ID,
            evidence_period="current_main",
            status="closed_verified",
            source_sha256=_SHA_64,
        )

    with pytest.raises(P02AdjudicationGuardError, match="distinct"):
        P02AdjudicationRequest(
            implementer_id="same",
            reviewer_id="same",
            sandbox_commit_sha=_SHA_40,
        )

    with pytest.raises(P02AdjudicationGuardError, match="sandbox_commit_sha"):
        P02AdjudicationRequest(
            implementer_id="imp",
            reviewer_id="rev",
            sandbox_commit_sha="bad",
        )

    with pytest.raises(ValueError, match="HOLD"):
        P02AdjudicationRequest(
            implementer_id="imp",
            reviewer_id="rev",
            sandbox_commit_sha=_SHA_40,
            non_reliance_notice="F-5 lifted",
        )

    with pytest.raises(P02AdjudicationGuardError, match="P02AdjudicationRequest"):
        evaluate_p02_adjudication_guard("bad")  # type: ignore[arg-type]

    with pytest.raises(P02AdjudicationGuardError, match="P02FindingAdjudication"):
        evaluate_p02_adjudication_guard(
            _request(enabled=True), ["bad"]  # type: ignore[list-item]
        )

    with pytest.raises(P02AdjudicationGuardError, match="implementer_id"):
        P02AdjudicationRequest(
            implementer_id=" ",
            reviewer_id="rev",
            sandbox_commit_sha=_SHA_40,
        )

    with pytest.raises(P02AdjudicationGuardError, match="reviewer_id"):
        P02AdjudicationRequest(
            implementer_id="imp",
            reviewer_id=" ",
            sandbox_commit_sha=_SHA_40,
        )

    with pytest.raises(P02AdjudicationGuardError, match="finding_id"):
        P02FindingAdjudication(
            finding_id=" ",
            evidence_period="current_main",
            status="not_reassessed",
        )

    with pytest.raises(P02AdjudicationGuardError, match="evidence_period"):
        P02FindingAdjudication(
            finding_id="F1",
            evidence_period="bad",  # type: ignore[arg-type]
            status="not_reassessed",
        )

    with pytest.raises(P02AdjudicationGuardError, match="Unsupported status"):
        P02FindingAdjudication(
            finding_id="F1",
            evidence_period="current_main",
            status="bad",  # type: ignore[arg-type]
        )

    with pytest.raises(P02AdjudicationGuardError, match="source_sha256"):
        P02FindingAdjudication(
            finding_id="F1",
            evidence_period="current_main",
            status="closed_verified",
            source_sha256="bad",
        )
