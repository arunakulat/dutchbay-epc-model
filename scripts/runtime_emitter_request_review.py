"""Review historical emit-all omissions without constructing executable requests."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

from analytics.emit_selection import EMIT_FLAGS, plan_emitters, plan_report
from analytics.run_manifest import config_sha256

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )
else:
    from verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )

_LIMIT = 4 * 1024 * 1024


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ArtifactReceiptError(message)


def _object(value: Any) -> dict[str, Any]:
    _require(isinstance(value, dict), "invalid mapping")
    return dict(value)


def _bounded(path: Path) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _require(0 < len(raw) <= _LIMIT, "archive byte bound")
    return raw


def review_emitter_requests(
    root: Path,
    receipt: bytes,
    *,
    trusted_sha256: str,
    expected: ArtifactExpectation,
    case: str,
    review: bytes,
    review_sha256: str,
) -> dict[str, Any]:
    """Verify a closed successful native root and pinned held review.

    Replay only the explicit counterfactual emit_all=True/write_artifacts=True
    with no other invocation fields. Equality is not invocation reconstruction.
    No producer or executable request is created or invoked.
    """
    _require(bool(case.strip()), "empty case")
    _require(
        0 < len(review) <= _LIMIT
        and bool(re.fullmatch(r"[0-9a-f]{64}", review_sha256))
        and hashlib.sha256(review).hexdigest() == review_sha256,
        "review digest mismatch",
    )
    verified = verify_closed_native(
        root, receipt, trusted_sha256=trusted_sha256, expected=expected
    )
    pins = {entry.path: entry for entry in verified.native.artifacts}
    fd = _root_fd(root)
    try:
        actual, raw, _ = _read_artifact(fd, "summary.json")
        _require(
            actual == pins["summary.json"] and raw is not None,
            "summary changed after verification",
        )
    finally:
        os.close(fd)
    assert raw is not None
    summary = _object(_json(raw))
    cfg = _object(_object(summary.get("scenario_result")).get("config"))
    _require(
        config_sha256(cfg) == expected.run_identity.config_sha256,
        "resolved config digest mismatch",
    )
    observed_plan = _object(summary.get("emitters"))
    actual_receipt = _object(summary.get("emitter_receipt"))
    outcomes = _object(actual_receipt.get("outcomes"))
    replay = plan_report(plan_emitters({"emit_all": True}, cfg, write_artifacts=True))
    _require(observed_plan == replay, "counterfactual planner mismatch")
    review_rows = _json(review)
    _require(
        isinstance(review_rows, list)
        and 0
        < len(review_rows)
        <= 50000,  # arch01: operational review census row count safety cap
        "invalid review census",
    )
    assert isinstance(review_rows, list)
    scoped: dict[str, dict[str, Any]] = {}
    all_keys: set[tuple[str, str]] = set()
    for item in review_rows:
        row = _object(item)
        identity, flag = row.get("case"), row.get("flag")
        _require(
            type(identity) is str
            and bool(identity)
            and type(flag) is str
            and flag in EMIT_FLAGS,
            "invalid review identity",
        )
        assert isinstance(identity, str) and isinstance(flag, str)
        key = (identity, flag)
        _require(key not in all_keys, "duplicate review row")
        all_keys.add(key)
        if identity == case:
            scoped[flag] = row
    _require(set(scoped) == set(EMIT_FLAGS), "incomplete review census")
    rows: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    for flag in EMIT_FLAGS:
        o = _object(outcomes[flag])
        r = scoped[flag]
        status = o["actual_status"]
        _require(
            r.get("receipt_config_sha256") == expected.invocation_config_sha256
            and r.get("actual_status") == status
            and "reason" in r
            and r["reason"] == o.get("reason"),
            "historical review mismatch",
        )
        disposition = (
            "VERIFIED_DIRECT_SUCCESS" if status == "succeeded" else "HELD_NOT_RUN"
        )
        # The canonical closed receipt refuses failed or otherwise unqualified outcomes.
        # Do not classify all not_run reasons as missing data; preserve the actual reason.
        _require(status in {"succeeded", "not_run"}, "outside emit-all replay scope")
        counts[disposition] += 1
        rows.append(
            {
                "flag": flag,
                "status": status,
                "reason": r["reason"],
                "disposition": disposition,
            }
        )
    return {
        "schema": "dutchbay.runtime-emitter-request-review.v1",
        "case": case,
        "receipt_sha256": trusted_sha256,
        "resolved_config_sha256": expected.run_identity.config_sha256,
        "invocation_config_sha256": expected.invocation_config_sha256,
        "counterfactual_assumptions": {
            "emit_all": True,
            "write_artifacts": True,
            "other_invocation_fields": False,
        },
        "rows": rows,
        "counts": dict(counts),
        "invocation_reconstructed": False,
        "new_requests_generated": 0,
        "new_executions": 0,
        "effective_values_admitted": 0,
        "release": "HOLD",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--expectation", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--review-sha256", required=True)
    args = parser.parse_args()
    expected = ArtifactExpectation.model_validate_json(_bounded(args.expectation))
    result = review_emitter_requests(
        args.root,
        _bounded(args.receipt),
        trusted_sha256=args.receipt_sha256,
        expected=expected,
        case=args.case,
        review=_bounded(args.review),
        review_sha256=args.review_sha256,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
