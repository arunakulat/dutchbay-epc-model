"""Prepare reviewer-owned records and verify exact publication; never post or approve."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from check_pr_review_pair import parse_record, train_cars
else:
    from scripts.ci.check_pr_review_pair import parse_record, train_cars


def positive_number(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("expected a positive PR number")
    return value


def validate_train(
    head_ref: str, commits: list[dict[str, Any]], expected_cars: list[int]
) -> None:
    """Compare canonical subject parsing with an independently supplied ordered car manifest."""
    if not isinstance(head_ref, str) or not head_ref.startswith("train/"):
        raise ValueError("train head_ref must start with 'train/'")
    if not 2 <= len(expected_cars) <= 3:
        raise ValueError("train must have 2 or 3 cars")
    expected = [str(positive_number(car)) for car in expected_cars]
    if len(set(expected)) != len(expected):
        raise ValueError("duplicate manifest car")
    actual = train_cars(head_ref, commits)
    if actual is None or actual != expected:
        raise ValueError(
            "commit subjects do not match the actual ordered car PR manifest"
        )


def render_record(
    *,
    role: str,
    pr: int,
    head: str,
    reviewer: str,
    disposition: str,
    evidence: str,
    car: int | None = None,
) -> str:
    """Serialize explicit reviewer input, including negative dispositions, as canonical LF."""
    positive_number(pr)
    if role not in {"domain", "assurance"} or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("invalid role or full head SHA")
    for value in (reviewer, disposition):
        if not value or value != value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError("invalid header value")
    evidence = evidence.replace("\r\n", "\n").strip("\n")
    if (
        not evidence.strip()
        or "\r" in evidence
        or "\x00" in evidence
        or "\u2028" in evidence
        or "\u2029" in evidence
        or any(
            re.match(
                r"^[ \t]*8<|^(Review-Record|Role|PR|Commit|Reviewer-Session|Disposition|Car):",
                line,
            )
            for line in evidence.split("\n")
        )
    ):
        raise ValueError("evidence is empty or contains reserved syntax")
    lines = [
        "Review-Record: 1",
        f"Role: {role}",
        f"PR: #{pr}",
        f"Commit: {head}",
        f"Reviewer-Session: {reviewer}",
        f"Disposition: {disposition}",
    ]
    if car is not None:
        lines.append(f"Car: #{positive_number(car)}")
    block = "\n".join([*lines, "", evidence]) + "\n"
    digest = hashlib.sha256(block.encode("utf-8")).hexdigest()
    body = f"SHA-256: {digest}\n8<\n{block}8<\n"
    record, reason = parse_record({"body": body, "author_association": "OWNER"})
    if record is None:
        raise ValueError(f"canonical parser rejected local record: {reason}")
    return body


def verify_publication(
    expected_body: str,
    comment: dict[str, Any],
    *,
    pr: int,
    head: str,
    repository: str,
    comment_id: int,
    car: int | None = None,
) -> dict[str, Any]:
    """Verify supplied REST readback; receipt is content evidence, not reviewer authentication."""
    positive_number(pr)
    if car is not None:
        positive_number(car)
    if comment.get("body") != expected_body:
        raise ValueError("published comment differs from prepared bytes")
    record, reason = parse_record(comment)
    if record is None:
        raise ValueError(f"canonical parser rejected readback: {reason}")
    if (record["PR"], record["Commit"], record["Car"]) != (
        f"#{pr}",
        head,
        str(car) if car is not None else "",
    ):
        raise ValueError("published subject does not match expected PR/head/car")
    positive_number(comment_id)
    if (
        not isinstance(repository, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repository)
        or repository.split("/")[1] in {".", ".."}
    ):
        raise ValueError("expected repository must be OWNER/REPO")
    if positive_number(comment.get("id")) != comment_id:
        raise ValueError("readback comment ID does not match expected ID")
    base_url = f"https://api.github.com/repos/{repository}"
    issue_url = comment.get("issue_url")
    if issue_url != f"{base_url}/issues/{pr}":
        raise ValueError("readback issue URL does not match expected repository/PR")
    if comment.get("url") != f"{base_url}/issues/comments/{comment_id}":
        raise ValueError("readback comment URL does not match expected repository/ID")
    created_at = comment.get("created_at")
    updated_at = comment.get("updated_at")
    if (
        not isinstance(created_at, str)
        or not created_at.strip()
        or not isinstance(updated_at, str)
        or not updated_at.strip()
        or updated_at != created_at
    ):
        raise ValueError(
            "published comment must have matching created_at and updated_at timestamps"
        )
    return {
        "comment_id": comment_id,
        "repository": repository,
        "issue_url": issue_url,
        "comment_url": comment["url"],
        "pr": pr,
        "head": head,
        "car": car,
        "body_sha256": hashlib.sha256(expected_body.encode("utf-8")).hexdigest(),
        "role": record["Role"],
        "disposition": record["Disposition"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render")
    render.add_argument(
        "--input", type=Path, required=True, help="explicit reviewer JSON"
    )
    verify = sub.add_parser("verify")
    verify.add_argument("--body", type=Path, required=True)
    verify.add_argument(
        "--comment", type=Path, required=True, help="REST comment readback JSON"
    )
    verify.add_argument("--pr", type=int, required=True)
    verify.add_argument("--head", required=True)
    verify.add_argument("--repository", required=True, help="expected OWNER/REPO")
    verify.add_argument("--comment-id", required=True, type=int)
    verify.add_argument("--car", type=int)
    train = sub.add_parser("train")
    train.add_argument(
        "--input",
        type=Path,
        required=True,
        help="head_ref, commits, expected_cars JSON",
    )
    args = parser.parse_args()
    if args.command == "render":
        print(
            render_record(**json.loads(args.input.read_text(encoding="utf-8"))), end=""
        )
    elif args.command == "train":
        validate_train(**json.loads(args.input.read_text(encoding="utf-8")))
        print("train manifest matches canonical subjects")
    else:
        receipt = verify_publication(
            args.body.read_bytes().decode("utf-8"),
            json.loads(args.comment.read_text(encoding="utf-8")),
            pr=args.pr,
            head=args.head,
            repository=args.repository,
            comment_id=args.comment_id,
            car=args.car,
        )
        print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
