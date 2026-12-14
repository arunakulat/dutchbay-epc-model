"""Read-only held runtime owner-source reference parity, not authority admission."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from analytics.feasibility_report_contract.records import Digest, SourceLocator

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import ArtifactReceiptError, _json
else:
    from verify_native_artifact_receipt import ArtifactReceiptError, _json

_LIMIT = 4 * 1024 * 1024
_FILES = (
    "authority-reconciliation.json",
    "ANN-C-G0-decision-object.json",
    "runtime-confirmation-register.json",
)


class SourcePin(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    id: int = Field(gt=0)
    url: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    updated_at: str


class OwnerSourceExpectation(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    schema_id: Literal["dutchbay.runtime-owner-source-expectation.v1"]
    owner_login: str = Field(min_length=1)
    issue_url: str
    authority_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    runtime_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sources: list[SourcePin] = Field(min_length=1, max_length=1000)
    decision_ids: list[str] = Field(min_length=1, max_length=1000)
    runtime_ids: list[str] = Field(min_length=1, max_length=1000)


class SourceObservation(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    source_id: int
    locator: SourceLocator
    digest: Digest


class DecisionReference(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    decision_id: str
    recorded_status: str
    source_id: int


class OwnerSourceParity(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    schema_id: Literal["dutchbay.runtime-owner-source-parity.v1"] = (
        "dutchbay.runtime-owner-source-parity.v1"
    )
    sources: tuple[SourceObservation, ...]
    decisions: tuple[DecisionReference, ...]
    runtime_ids: tuple[str, ...]
    owner_authority_established: Literal[False] = False
    effective_values_admitted: Literal[0] = 0
    release: Literal["HOLD"] = "HOLD"


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ArtifactReceiptError(message)


def _obj(value: Any, label: str) -> dict[str, Any]:
    _require(isinstance(value, dict), f"invalid {label}")
    return dict(value)


def _rows(value: Any, label: str) -> list[dict[str, Any]]:
    _require(isinstance(value, list) and 0 < len(value) <= 1000, f"invalid {label}")
    return [_obj(row, label) for row in value]


def _read(path: Path, pin: str) -> Any:
    with path.open("rb") as f:
        raw = f.read(_LIMIT + 1)
    _require(0 < len(raw) <= _LIMIT, "archive byte bound")
    _require(hashlib.sha256(raw).hexdigest() == pin, "archive digest mismatch")
    return _json(raw)


def _unique(values: list[Any], label: str) -> None:
    _require(
        all(type(v) is str and bool(v.strip()) for v in values), f"invalid {label}"
    )
    _require(len(set(values)) == len(values), f"duplicate {label}")


def verify_owner_source_parity(
    root: Path, *, expected: OwnerSourceExpectation
) -> OwnerSourceParity:
    """Verify recorded references in a caller-pinned held archive.

    This is not a live identity check, a semantic source interpretation,
    or a report release decision. No effective field can be admitted.
    """
    _require(
        bool(
            re.fullmatch(
                r"https://github\.com/[^/]+/[^/]+/issues/[1-9][0-9]*",
                expected.issue_url,
            )
        ),
        "invalid expected issue",
    )
    _unique(expected.decision_ids, "decision IDs")
    _unique(expected.runtime_ids, "runtime IDs")
    pins = {p.id: p for p in expected.sources}
    _require(len(pins) == len(expected.sources), "duplicate source IDs")
    a = _obj(_read(root / _FILES[0], expected.authority_sha256), "authority")
    d = _obj(_read(root / _FILES[1], expected.decision_sha256), "decisions")
    rt = _rows(_read(root / _FILES[2], expected.runtime_sha256), "runtime register")
    _require(
        a.get("schema") == "g0.authority.reconciliation.v1"
        and d.get("schema_version") == "1.0",
        "unsupported archive schema",
    )
    _require(
        all(
            a.get(k) is False
            for k in ("G0_accepted", "execution_authorized", "G1_selected")
        )
        and "effective_config" in a
        and a["effective_config"] is None,
        "authority archive not held",
    )
    _require(
        d.get("release") == "HOLD"
        and all(
            k in d and d[k] is None
            for k in (
                "actual_effective_current_config",
                "actual_current_override_sha256",
            )
        ),
        "decision archive not held",
    )
    _require(
        json.dumps(a.get("runtime_groups"), sort_keys=True)
        == json.dumps(rt, sort_keys=True),
        "runtime register mismatch",
    )
    rt_ids = [r.get("id") for r in rt]
    _unique(rt_ids, "runtime register IDs")
    _require(rt_ids == expected.runtime_ids, "runtime population mismatch")
    declared = _rows(a.get("decision_sources"), "source register")
    _require(len(declared) == len(pins), "source population mismatch")
    observed: list[SourceObservation] = []
    urls: dict[str, int] = {}
    for row in declared:
        ident = row.get("id")
        _require(type(ident) is int and ident in pins, "source identity mismatch")
        assert type(ident) is int
        p = pins[ident]
        _require(
            p.url == f"{expected.issue_url}#issuecomment-{ident}" and p.url not in urls,
            "source locator mismatch",
        )
        _require(
            row.get("url") == p.url
            and row.get("sha256") == p.sha256
            and row.get("updated_at") == p.updated_at,
            "source register pin mismatch",
        )
        snapshot = _obj(
            _read(root / f"owner-source-{ident}.json", p.sha256), "source snapshot"
        )
        user = _obj(snapshot.get("user"), "source user")
        _require(
            type(snapshot.get("id")) is int
            and snapshot["id"] == ident
            and snapshot.get("html_url") == p.url
            and snapshot.get("updated_at") == p.updated_at,
            "snapshot identity mismatch",
        )
        _require(
            snapshot.get("author_association") == "OWNER"
            and user.get("login") == expected.owner_login,
            "snapshot owner claim mismatch",
        )
        _require(
            type(snapshot.get("body")) is str and bool(snapshot["body"].strip()),
            "empty source body",
        )
        urls[p.url] = ident
        observed.append(
            SourceObservation(
                source_id=ident,
                locator=SourceLocator(url=p.url, pinpoint=f"issuecomment-{ident}"),
                digest=Digest(value=p.sha256),
            )
        )
    rows = _rows(d.get("rows"), "decision rows")
    ids = [r.get("id") for r in rows]
    _unique(ids, "decision row IDs")
    _require(ids == expected.decision_ids, "decision population mismatch")
    refs: list[DecisionReference] = []
    for row in rows:
        binding = _obj(row.get("owner_decision"), "owner reference")
        url = binding.get("tracker")
        _require(
            type(url) is str
            and url in urls
            and type(binding.get("scope")) is str
            and bool(binding["scope"].strip()),
            "unbound owner reference",
        )
        status = row.get("status")
        _require(
            type(status) is str and bool(status.strip()),
            "invalid recorded decision status",
        )
        assert isinstance(url, str) and isinstance(status, str)
        refs.append(
            DecisionReference(
                decision_id=row["id"], recorded_status=status, source_id=urls[url]
            )
        )
    top = _obj(d.get("owner_authorization"), "top owner reference")
    _require(
        type(top.get("tracker")) is str
        and top["tracker"] in urls
        and type(top.get("scope")) is str
        and bool(top["scope"].strip()),
        "unbound top owner reference",
    )
    return OwnerSourceParity(
        sources=tuple(observed),
        decisions=tuple(refs),
        runtime_ids=tuple(expected.runtime_ids),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--expectation", required=True, type=Path)
    args = parser.parse_args()
    with args.expectation.open("rb") as f:
        raw = f.read(_LIMIT + 1)
    _require(len(raw) <= _LIMIT, "expectation byte bound")
    expected = OwnerSourceExpectation.model_validate(_json(raw))
    print(verify_owner_source_parity(args.root, expected=expected).model_dump_json())


if __name__ == "__main__":
    main()
