"""Admit audit evidence only when it is a retrievable, registered record (#2679).

The audit guards for ``#1158``-``#1162`` and ``#2402`` must not accept evidence that a caller
only declares. This module is their single check. A reference is admitted when all of these hold:

1. its digest is not a placeholder;
2. its path names a regular file inside this repository;
3. the SHA-256 of that file's bytes equals the declared digest;
4. the committed register ``config/qualification/audit_evidence_admissions.yaml`` lists the same
   gate, evidence key, path and digest; and
5. the record itself states ``outcome: ACCEPTED``, its ``limitations``, ``release_status: HOLD``
   and every fact that the caller claims for it, with no other field.

The register is read from this checkout and is never an argument, so a caller cannot supply its
own. A consumer that relies on an earlier result calls :func:`refuse_unbound`, which repeats the
full check, so a relabelled or hand-built result is refused. It also calls
:func:`refuse_lifted_hold`, because no admitted record makes a result bankable or lifts a HOLD.

Limits. The check reads the working copy, not reviewed history: someone who can edit this
checkout can edit the register, a record or this code. ``BoundEvidence.register_sha256`` states
which register was read, so a reader can compare it with the one on ``main``. Admission is a
statement about bytes and registration. It does not prove authorship, and it lifts no HOLD.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

RECORD_SCHEMA_ID: Final[str] = "dutchbay.audit_evidence_record.v1"
ACCEPTED_OUTCOME: Final[str] = "ACCEPTED"
_REPO_ROOT: Path = Path(__file__).resolve().parents[1]
_REGISTER_RELATIVE_PATH: Final[str] = (
    "config/qualification/audit_evidence_admissions.yaml"
)
#: Fields of a record that this module sets itself. A caller cannot claim them as facts.
_RESERVED_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "schema_id",
        "gate",
        "evidence_key",
        "outcome",
        "release_status",
        "limitations",
    }
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{64}")
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()

RefusalReason = Literal[
    "evidence_digest_is_placeholder",
    "evidence_path_not_in_repository",
    "evidence_record_missing",
    "evidence_digest_mismatch",
    "evidence_record_not_registered",
    "evidence_record_malformed",
    "evidence_record_contradicts_claim",
    "evidence_record_unknown_field",
    "evidence_record_without_limitations",
    "evidence_claim_is_blank",
]


class AuditEvidenceRegisterError(ValueError):
    """Raised when the committed admission register is missing or malformed."""


def _is_placeholder_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


def _is_repository_relative(path: str) -> bool:
    pure = PurePosixPath(path)
    return (
        bool(pure.parts)
        and not pure.is_absolute()
        and ".." not in pure.parts
        and "\\" not in path
        and "\0" not in path
        and str(pure) == path
    )


class AuditEvidenceAdmission(BaseModel):
    """One registered audit evidence record."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    gate: str = Field(pattern=r"^#[1-9][0-9]*$")
    evidence_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    path: str
    sha256: str
    decision_record: str = Field(
        pattern=(
            r"^https://github\.com/arunakulat/dutchbay-epc-model/"
            r"(issues|pull)/[1-9][0-9]*#issuecomment-[1-9][0-9]*$"
        )
    )

    @field_validator("path")
    @classmethod
    def _path_is_relative(cls, value: str) -> str:
        if not _is_repository_relative(value):
            raise ValueError("path must be a normalized repository-relative path")
        return value

    @field_validator("sha256")
    @classmethod
    def _digest_is_real(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value) or _is_placeholder_digest(value):
            raise ValueError("sha256 must be a real 64-character lowercase hex digest")
        return value


class _AdmissionRegister(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_id: Literal["dutchbay.audit_evidence_admissions.v1"]
    admissions: list[AuditEvidenceAdmission]


@dataclass(frozen=True, slots=True)
class BoundEvidence:
    """One admitted reference with the facts it was admitted for."""

    gate: str
    evidence_key: str
    path: str
    sha256: str
    claims: tuple[tuple[str, str | int], ...]
    register_sha256: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "gate": self.gate,
            "evidence_key": self.evidence_key,
            "path": self.path,
            "sha256": self.sha256,
            "claims": dict(self.claims),
            "register_sha256": self.register_sha256,
        }


@dataclass(frozen=True, slots=True)
class EvidenceDecision:
    """Outcome of one admission check: a refusal, or the evidence that was admitted."""

    refusal: RefusalReason | None
    detail: str = ""
    evidence: BoundEvidence | None = None

    @property
    def reason(self) -> str:
        """Return the refusal as one ``reason:detail`` string, or an empty string."""
        return "" if self.refusal is None else f"{self.refusal}:{self.detail}"


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that refuses a repeated mapping key."""

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Hashable, Any]:
        """Build one mapping, or raise if a key appears twice."""
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise yaml.constructor.ConstructorError(
                None, None, "duplicate key in mapping", node.start_mark
            )
        return mapping


def _load_register() -> tuple[tuple[AuditEvidenceAdmission, ...], str]:
    path = _REPO_ROOT / _REGISTER_RELATIVE_PATH
    try:
        data = path.read_bytes()
        raw = yaml.load(data.decode("utf-8"), Loader=_UniqueKeyLoader)  # nosec B506
        register = _AdmissionRegister.model_validate(raw)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise AuditEvidenceRegisterError(
            f"{_REGISTER_RELATIVE_PATH} is missing or malformed: {exc}"
        ) from exc
    entries = tuple(register.admissions)
    identities = {(e.gate, e.evidence_key, e.path) for e in entries}
    if len(identities) != len(entries):
        raise AuditEvidenceRegisterError(
            f"{_REGISTER_RELATIVE_PATH} lists the same gate, key and path twice"
        )
    return entries, hashlib.sha256(data).hexdigest()


def load_admissions() -> tuple[AuditEvidenceAdmission, ...]:
    """Load the committed admission register.

    Raises:
        AuditEvidenceRegisterError: If the register is absent, malformed or has duplicates.
    """
    return _load_register()[0]


def _read_repository_file(path: str) -> bytes | None:
    root = _REPO_ROOT.resolve()
    candidate = root / path
    try:
        # A resolved path that differs from the literal one went through a symbolic link.
        if candidate.resolve(strict=True) != candidate or not candidate.is_file():
            return None
        return candidate.read_bytes()
    except (OSError, RuntimeError, UnicodeError):
        return None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in evidence record")
    return result


def check_evidence_record(
    *,
    gate: str,
    evidence_key: str,
    path: str,
    sha256: str,
    claims: Mapping[str, str | int],
) -> EvidenceDecision:
    """Check one declared evidence reference against its record and the register.

    Args:
        gate: Audit gate that the evidence is offered to, for example ``"#1159"``.
        evidence_key: Evidence item within that gate.
        path: Declared repository-relative path of the record.
        sha256: Declared SHA-256 of the record's bytes.
        claims: Facts the caller relies on, at least one. The record must state each one, with
            the same value and type. A field that the record format reserves, such as ``gate``
            or ``outcome``, is not a fact and cannot be claimed. Blank text states nothing, so
            it is refused even when the record repeats it.

    Returns:
        The admitted evidence, or the first refusal found.

    Raises:
        ValueError: If ``claims`` is empty or names a reserved field.
        AuditEvidenceRegisterError: If the committed register cannot be read.
    """
    if not claims:
        raise ValueError("claims must name every fact that the caller relies on")
    reserved = sorted(_RESERVED_FIELDS & set(claims))
    if reserved:
        raise ValueError(f"claims must not name a reserved field: {reserved[0]}")
    if not _HEX64_RE.fullmatch(sha256) or _is_placeholder_digest(sha256):
        return EvidenceDecision("evidence_digest_is_placeholder", path)
    if not _is_repository_relative(path):
        return EvidenceDecision("evidence_path_not_in_repository", path)
    data = _read_repository_file(path)
    if data is None:
        return EvidenceDecision("evidence_record_missing", path)
    if hashlib.sha256(data).hexdigest() != sha256:
        return EvidenceDecision("evidence_digest_mismatch", path)
    admissions, register_sha256 = _load_register()
    if not any(
        (e.gate, e.evidence_key, e.path, e.sha256) == (gate, evidence_key, path, sha256)
        for e in admissions
    ):
        return EvidenceDecision("evidence_record_not_registered", path)
    try:
        record = json.loads(
            data.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
    except (ValueError, RecursionError):
        return EvidenceDecision("evidence_record_malformed", path)
    if not isinstance(record, dict):
        return EvidenceDecision("evidence_record_malformed", path)
    expected: dict[str, str | int] = {
        **claims,
        "schema_id": RECORD_SCHEMA_ID,
        "gate": gate,
        "evidence_key": evidence_key,
        "outcome": ACCEPTED_OUTCOME,
        "release_status": "HOLD",
    }
    for name, value in expected.items():
        stated = record.get(name)
        if type(stated) is not type(value) or stated != value:
            return EvidenceDecision(
                "evidence_record_contradicts_claim", f"{path}:{name}"
            )
    blank = sorted(k for k, v in claims.items() if isinstance(v, str) and not v.strip())
    if blank:
        return EvidenceDecision("evidence_claim_is_blank", f"{path}:{blank[0]}")
    unknown = sorted(set(record) - set(expected) - {"limitations"})
    if unknown:
        return EvidenceDecision("evidence_record_unknown_field", f"{path}:{unknown[0]}")
    limitations = record.get("limitations")
    if not isinstance(limitations, str) or not limitations.strip():
        return EvidenceDecision("evidence_record_without_limitations", path)
    return EvidenceDecision(
        None,
        evidence=BoundEvidence(
            gate=gate,
            evidence_key=evidence_key,
            path=path,
            sha256=sha256,
            claims=tuple(sorted(claims.items())),
            register_sha256=register_sha256,
        ),
    )


def refuse_unbound(
    evidence: Sequence[BoundEvidence],
    *,
    gate: str,
    evidence_keys: Sequence[str],
    facts: Mapping[str, str | int],
) -> str | None:
    """Repeat the full check on evidence that an earlier result carries.

    Args:
        evidence: Evidence that the result says it rests on.
        gate: Audit gate that the result belongs to.
        evidence_keys: The keys that must each be present at least once, and no others.
        facts: What the result itself states. Every piece of evidence must have been admitted
            for these same facts.

    Returns:
        Why the result cannot be relied on, or ``None`` when every piece is still bound. A
        result made before the register changed is refused, so evaluate it again.
    """
    if {item.evidence_key for item in evidence} != set(evidence_keys):
        return "evidence_keys_incomplete"
    if len({item.path for item in evidence}) != len(evidence) or len(
        {item.sha256 for item in evidence}
    ) != len(evidence):
        return "evidence_repeated"
    for item in evidence:
        claims = dict(item.claims)
        if item.gate != gate:
            return f"evidence_for_another_gate:{item.gate}"
        reserved = sorted(_RESERVED_FIELDS & set(claims))
        if reserved:
            return f"evidence_claims_reserved_field:{reserved[0]}"
        for name, value in facts.items():
            if type(claims.get(name)) is not type(value) or claims[name] != value:
                return f"evidence_for_other_facts:{name}"
        decision = check_evidence_record(
            gate=item.gate,
            evidence_key=item.evidence_key,
            path=item.path,
            sha256=item.sha256,
            claims=claims,
        )
        if decision.refusal is not None:
            return decision.reason
        if decision.evidence != item:
            return f"evidence_from_another_register:{item.path}"
    return None


def refuse_lifted_hold(
    *, bankable: object, holds: object, notice: str | None = None
) -> str | None:
    """Check that a result still states every HOLD that its evidence cannot lift.

    Args:
        bankable: The result's own statement. Only ``False`` is accepted.
        holds: The HOLD list that the result states. It must be the canonical one.
        notice: The result's non-reliance notice. It must name every HOLD and withdraw none.
            Leave it out only for a result type that has no notice.

    Returns:
        Why the result cannot be relied on, or ``None`` when every HOLD is stated.
    """
    if bankable is not False:
        return "result_claims_bankable"
    if holds != HOLD_UNION:
        return "result_changes_hold_list"
    if notice is not None:
        if any(hold not in notice for hold in HOLD_UNION):
            return "result_notice_omits_hold"
        try:
            check_no_hold_withdrawal(notice, "non_reliance_notice")
        except ValueError:
            return "result_notice_withdraws_hold"
    return None


__all__ = [
    "ACCEPTED_OUTCOME",
    "RECORD_SCHEMA_ID",
    "AuditEvidenceAdmission",
    "AuditEvidenceRegisterError",
    "BoundEvidence",
    "EvidenceDecision",
    "RefusalReason",
    "check_evidence_record",
    "load_admissions",
    "refuse_lifted_hold",
    "refuse_unbound",
]
