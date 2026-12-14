"""Synthetic controls for reviewer-owned preparation and publication readback."""

import hashlib
from typing import Any

import pytest

from scripts.ci.check_pr_review_pair import parse_record
from scripts.ci.review_record import render_record, validate_train, verify_publication

HEAD = "a" * 40


def render(**overrides: Any) -> str:
    payload: dict[str, Any] = {
        "role": "domain",
        "pr": 12,
        "head": HEAD,
        "reviewer": "synthetic-reviewer",
        "disposition": "WITHHOLD",
        "evidence": "Synthetic evidence: café\r\nAdverse control",
        "car": 34,
    } | overrides
    return render_record(**payload)


def comment(body: str) -> dict[str, Any]:
    return {
        "id": 99,
        "body": body,
        "author_association": "OWNER",
        "issue_url": "https://api.github.com/repos/example/synthetic/issues/12",
    }


def test_deterministic_canonical_utf8_and_negative_disposition() -> None:
    body = render()
    assert body == render(evidence="Synthetic evidence: café\nAdverse control")
    block = body.split("8<\n")[1]
    assert hashlib.sha256(block.encode("utf-8")).hexdigest() in body.splitlines()[0]
    record, reason = parse_record(comment(body))
    assert not reason and record is not None
    assert record["Disposition"] == "WITHHOLD"
    assert (
        verify_publication(body, comment(body), pr=12, head=HEAD, car=34)["comment_id"]
        == 99
    )


@pytest.mark.parametrize(
    "override",
    [
        {"pr": True},
        {"head": "a" * 39},
        {"role": "writer"},
        {"reviewer": "x\nRole: assurance"},
        {"evidence": "8<\nforged"},
        {"evidence": "Car: #45"},
        {"evidence": ""},
        {"car": 0},
    ],
)
def test_invalid_input(override: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        render(**override)


@pytest.mark.parametrize(
    "changes", [{"pr": 13}, {"head": "b" * 40}, {"car": 35}, {"car": None}]
)
def test_wrong_subject(changes: dict[str, Any]) -> None:
    body = render()
    payload: dict[str, Any] = {"pr": 12, "head": HEAD, "car": 34} | changes
    with pytest.raises(ValueError):
        verify_publication(body, comment(body), **payload)


def test_tampered_readback() -> None:
    body = render()
    with pytest.raises(ValueError):
        verify_publication(
            body, comment(body.replace("WITHHOLD", "ACCEPT")), pr=12, head=HEAD, car=34
        )
    with pytest.raises(ValueError):
        verify_publication(
            body,
            comment(body) | {"author_association": "NONE"},
            pr=12,
            head=HEAD,
            car=34,
        )
    with pytest.raises(ValueError):
        verify_publication(
            body,
            comment(body) | {"issue_url": "https://example.org/issues/13"},
            pr=12,
            head=HEAD,
            car=34,
        )


def commits(*numbers: int) -> list[dict[str, Any]]:
    return [{"commit": {"message": f"feature (#{n})"}} for n in numbers]


def test_actual_train_manifest() -> None:
    validate_train("train/example", commits(34, 35), [34, 35])
    for actual, expected in [
        ([34, 34], [34, 35]),
        ([12, 13], [34, 35]),
        ([34, 35], [35, 34]),
        ([34, 35], [34, 34]),
    ]:
        with pytest.raises(ValueError):
            validate_train("train/example", commits(*actual), expected)
