"""Default-off clean-room reproducibility and private-artifact exclusion guard (#2402).

Reconciles the five landed ``#2402`` CAMP-STEWARD engineering lots (``#2405``,
``#2409``, ``#2413``, ``#2418``, ``#2423``), verifies runtime package/pin
presence and private-artifact exclusion (no live SQLite/WAL files, secrets,
workstation UUIDs, provider transcripts, or raw operational journals), emits
structured ``IntendedDecision``-style owner questions for runtime adoption and
cutover, and enforces ``bankable=False`` + ``HOLD_UNION``
(``check_no_hold_withdrawal``) until authenticated runtime adoption evidence is
submitted.

Verification proves clean-room reproducibility guard enforcement ONLY; it
never activates a disabled supervisor, confers deployment/cutover authority,
lifts active HOLDs (HOLD-79-80, HOLD-1110, TEST-02), or grants
independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

MANDATORY_HOLD_GATES: Final[tuple[str, ...]] = (
    "HOLD-79-80",
    "HOLD-1110",
    "TEST-02",
)
LANDED_2402_LOTS: Final[dict[str, str]] = {
    "lot_1_camp_runtime": "scripts/camp_runtime/__init__.py",
    "lot_2_steward_recovery": "scripts/steward_recovery/__init__.py",
    "lot_3_batch100_throughput": "scripts/camp_ops_supervisor.py",
    "lot_4_camp_reconstruction": "scripts/camp_reconstruction/__init__.py",
    "lot_5_camp_provenance": "scripts/camp_provenance/__init__.py",
}
REQUIRED_CLEAN_ROOM_KEYS: Final[tuple[str, ...]] = (
    "clean_room_manifest_pin",
    "recovery_drill_receipt",
    "owner_go_adoption",
    "independent_assurance_attestation",
)
_HEX40_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_PRIVATE_RE: Final[re.Pattern[str]] = re.compile(
    r"(\.(sqlite|sqlite3|db|wal|shm|pem|key|env)$|"
    r"workstation_uuid|provider_transcript|raw_operational_journal|id_rsa)",
    re.IGNORECASE,
)

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str, str]]] = {
    "clean_room_manifest_pin": (
        "Q-CAMP-REPRO-01",
        "Confirm authenticated clean-room source manifest and SHA-256 package pins from protected main.",
        "Project Owner / Release Steward",
    ),
    "recovery_drill_receipt": (
        "Q-CAMP-REPRO-02",
        "Confirm sandboxed backup/restore and deletion-guard drill receipt without live DB/WAL state.",
        "Project Owner / Operations Steward",
    ),
    "owner_go_adoption": (
        "Q-CAMP-REPRO-03",
        "Confirm explicit owner GO for separate runtime adoption and batch100 cutover.",
        "Project Owner",
    ),
    "independent_assurance_attestation": (
        "Q-CAMP-REPRO-04",
        "Confirm independent exact-subject RECRUIT-01 domain and assurance acceptance.",
        "Independent Assurance Reviewer",
    ),
}


GATE_ID: Final[str] = "#2402"


class CampCleanRoomGuardError(ValueError):
    """Raised when clean-room reproducibility or private-artifact checks fail."""


def _validate_notice_with_holds(notice: str, surface: str) -> None:
    if not notice.strip():
        raise CampCleanRoomGuardError(
            f"{surface}: non-reliance notice must be non-empty"
        )
    check_no_hold_withdrawal(notice, surface)
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise CampCleanRoomGuardError(
            f"{surface}: notice missing HOLD_UNION tokens: {', '.join(missing_tokens)}"
        )


def _check_candidate_paths(paths: tuple[str, ...]) -> None:
    for raw_path in paths:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise CampCleanRoomGuardError(
                "candidate_paths entries must be non-empty strings"
            )
        norm = raw_path.strip().replace("\\", "/")
        if norm.startswith("/") or ".." in norm.split("/"):
            raise CampCleanRoomGuardError(
                f"candidate_paths must be relative without '..': {raw_path!r}"
            )
        if _FORBIDDEN_PRIVATE_RE.search(norm):
            raise CampCleanRoomGuardError(
                f"Forbidden private/runtime artifact path rejected: {raw_path!r}"
            )


@dataclass(frozen=True, slots=True)
class CleanRoomReproCandidate:
    """Default-off candidate clean-room reproducibility and adoption state.

    ``source_commit_sha`` is the protected-main commit that the adoption is about. The evidence
    records must state the same commit, so nothing counts while it is empty.
    """

    enabled: bool = False
    supervisor_enabled: bool = False
    repo_root: Path | None = None
    candidate_paths: tuple[str, ...] = ()
    source_commit_sha: str = ""
    notice: str = F5_NON_RELIANCE_NOTICE

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool) or not isinstance(
            self.supervisor_enabled, bool
        ):
            raise CampCleanRoomGuardError(
                "enabled and supervisor_enabled must be booleans"
            )
        if not isinstance(self.candidate_paths, tuple):
            raise CampCleanRoomGuardError("candidate_paths must be a tuple of strings")
        _check_candidate_paths(self.candidate_paths)
        if self.source_commit_sha and not _HEX40_RE.fullmatch(self.source_commit_sha):
            raise CampCleanRoomGuardError(
                "source_commit_sha must be 40-char lowercase hex"
            )
        if self.repo_root is not None:
            if not isinstance(self.repo_root, Path):
                raise CampCleanRoomGuardError("repo_root must be a Path or None")
            missing_lots = [
                f"{lot}:{rel}"
                for lot, rel in LANDED_2402_LOTS.items()
                if not (self.repo_root / rel).is_file()
            ]
            if missing_lots:
                raise CampCleanRoomGuardError(
                    f"Missing landed #2402 lot entrypoints: {', '.join(missing_lots)}"
                )
        _validate_notice_with_holds(self.notice, "camp_clean_room_candidate.notice")


@dataclass(frozen=True, slots=True)
class CleanRoomEvidenceRef:
    """Authenticated evidence reference for one mandatory #2402 adoption key."""

    evidence_key: Literal[
        "clean_room_manifest_pin",
        "recovery_drill_receipt",
        "owner_go_adoption",
        "independent_assurance_attestation",
    ]
    evidenced: bool
    path: str = ""
    locator: str = ""
    sha256: str = ""
    owner_approved: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.evidence_key not in REQUIRED_CLEAN_ROOM_KEYS:
            raise CampCleanRoomGuardError(
                f"Unsupported evidence_key: {self.evidence_key!r}"
            )
        if not isinstance(self.evidenced, bool) or not isinstance(
            self.owner_approved, bool
        ):
            raise CampCleanRoomGuardError(
                "evidenced and owner_approved must be booleans"
            )
        if self.evidenced or self.owner_approved:
            if not self.path.strip():
                raise CampCleanRoomGuardError(
                    f"{self.evidence_key} requires a non-empty path when evidenced or approved"
                )
            if not self.locator.strip():
                raise CampCleanRoomGuardError(
                    f"{self.evidence_key} requires a non-empty locator when evidenced or approved"
                )
            if not _HEX64_RE.fullmatch(self.sha256):
                raise CampCleanRoomGuardError(
                    f"{self.evidence_key} requires a 64-char lowercase hex sha256"
                )
        if self.note.strip():
            check_no_hold_withdrawal(
                self.note, f"clean_room_evidence:{self.evidence_key}"
            )


@dataclass(frozen=True, slots=True)
class CleanRoomOwnerQuestion:
    """Structured IntendedDecision-style question surfaced to the owner."""

    decision_id: str
    evidence_key: str
    decision_question: str
    decision_owner_role: str
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class CampCleanRoomReceipt:
    """Immutable read-only receipt from the #2402 clean-room reproducibility guard."""

    schema_version: str
    landed_lots_checked: tuple[str, ...]
    evidence_count_satisfied: int
    all_evidence_verified: bool
    adoption_authorized: bool
    bankable: bool
    owner_questions: tuple[CleanRoomOwnerQuestion, ...]
    preserved_hold_union: tuple[str, ...]
    preserved_hold_gates: tuple[str, ...]
    non_reliance_notice: str
    guard_sha256: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a receipt that counts evidence it does not carry (#2679).

        The full admission check runs again here, so a relabelled or hand-built receipt cannot
        lower the readiness summary's open-gate count, and none can lift a HOLD.
        """
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.preserved_hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is None and self.preserved_hold_gates != MANDATORY_HOLD_GATES:
            lifted = "result_changes_hold_gates"
        if lifted is not None:
            raise CampCleanRoomGuardError(f"receipt lifts a HOLD: {lifted}")
        required = len(REQUIRED_CLEAN_ROOM_KEYS)
        keys = [item.evidence_key for item in self.bound_evidence]
        if len(set(keys)) != len(keys) or len(keys) != self.evidence_count_satisfied:
            raise CampCleanRoomGuardError(
                "receipt counts clean-room evidence that it does not carry"
            )
        if self.bound_evidence:
            commit = dict(self.bound_evidence[0].claims).get("source_commit_sha", "")
            facts = {"source_commit_sha": commit}
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=keys,
                facts=facts,
            )
            if refusal is not None or not set(keys) <= set(REQUIRED_CLEAN_ROOM_KEYS):
                raise CampCleanRoomGuardError(
                    f"receipt carries unbound clean-room evidence: {refusal}"
                )
        asked = [
            (item.decision_id, item.decision_question, item.decision_owner_role)
            for item in self.owner_questions
        ]
        still_open = [
            _QUESTION_TEMPLATES[key]
            for key in REQUIRED_CLEAN_ROOM_KEYS
            if key not in keys
        ]
        verified = len(keys) == required
        if (
            self.all_evidence_verified is not verified
            or self.adoption_authorized is not verified
            or asked != still_open
        ):
            raise CampCleanRoomGuardError(
                "receipt status disagrees with the clean-room evidence it counts"
            )


def evaluate_camp_clean_room_guard(
    candidate: CleanRoomReproCandidate,
    evidence_refs: Sequence[CleanRoomEvidenceRef] = (),
    *,
    require_authenticated_evidence: bool = True,
    claim_bankable: bool = False,
) -> CampCleanRoomReceipt:
    """Verify #2402 clean-room reproducibility and private-artifact exclusion.

    Args:
        candidate: Default-off ``CleanRoomReproCandidate`` configuration.
        evidence_refs: Optional sequence of authenticated ``CleanRoomEvidenceRef``.
        require_authenticated_evidence: When ``True`` (default), refuses
            ``candidate.enabled=True`` or ``candidate.supervisor_enabled=True``
            unless all 4 adoption evidence items are evidenced, approved and
            bound to a registered record in this repository (#2679).
        claim_bankable: Must remain ``False`` while ``HOLD_UNION`` is active;
            passing ``True`` fails closed.
    """
    if not isinstance(candidate, CleanRoomReproCandidate):
        raise CampCleanRoomGuardError(
            "candidate must be a CleanRoomReproCandidate instance"
        )
    if claim_bankable:
        raise CampCleanRoomGuardError(
            "Cannot claim bankable=True while HOLD_UNION "
            f"({', '.join(HOLD_UNION)}) is active"
        )

    by_key: dict[str, CleanRoomEvidenceRef] = {}
    for item in evidence_refs:
        if not isinstance(item, CleanRoomEvidenceRef):
            raise CampCleanRoomGuardError(
                "evidence_refs entries must be CleanRoomEvidenceRef instances"
            )
        if item.evidence_key in by_key:
            raise CampCleanRoomGuardError(
                f"Duplicate evidence_key in evidence_refs: {item.evidence_key!r}"
            )
        by_key[item.evidence_key] = item

    questions: list[CleanRoomOwnerQuestion] = []
    bound: list[BoundEvidence] = []
    for key in REQUIRED_CLEAN_ROOM_KEYS:
        qid, qtext, owner_role = _QUESTION_TEMPLATES[key]
        record = by_key.get(key)
        if record is None:
            questions.append(
                CleanRoomOwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Authenticated clean-room evidence reference is missing.",
                )
            )
        elif not record.evidenced:
            questions.append(
                CleanRoomOwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Clean-room item is not backed by evidenced source data.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                CleanRoomOwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Clean-room evidence awaits explicit owner approval.",
                )
            )
        else:
            decision = check_evidence_record(
                gate=GATE_ID,
                evidence_key=key,
                path=record.path,
                sha256=record.sha256,
                claims={
                    "locator": record.locator,
                    "source_commit_sha": candidate.source_commit_sha,
                },
            )
            if decision.evidence is not None:
                bound.append(decision.evidence)
                continue
            questions.append(
                CleanRoomOwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason=(
                        "Clean-room evidence is not bound to a registered record: "
                        f"{decision.reason}"
                    ),
                )
            )

    satisfied = len(bound)
    all_verified = satisfied == len(REQUIRED_CLEAN_ROOM_KEYS)
    if (
        not all_verified
        and require_authenticated_evidence
        and (candidate.enabled or candidate.supervisor_enabled)
    ):
        raise CampCleanRoomGuardError(
            f"Clean-room adoption/supervisor activation refused: only {satisfied}/4 "
            f"evidence items verified ({len(questions)} open owner questions)"
        )

    _validate_notice_with_holds(
        candidate.notice, "camp_clean_room_receipt.non_reliance_notice"
    )

    lot_keys = tuple(LANDED_2402_LOTS.keys())
    canonical_payload = {
        "schema_version": "camp.clean_room_guard.v1",
        "enabled": candidate.enabled,
        "supervisor_enabled": candidate.supervisor_enabled,
        "satisfied": satisfied,
        "all_verified": all_verified,
        "adoption_authorized": all_verified,
        "bankable": False,
        "lots": list(lot_keys),
        "candidate_paths": list(candidate.candidate_paths),
        "source_commit_sha": candidate.source_commit_sha,
        "evidence": [
            {
                "evidence_key": key,
                "path": by_key[key].path if key in by_key else "",
                "locator": by_key[key].locator if key in by_key else "",
                "sha256": by_key[key].sha256 if key in by_key else "",
                "approved": by_key[key].owner_approved if key in by_key else False,
            }
            for key in REQUIRED_CLEAN_ROOM_KEYS
        ],
        "hold_union": list(HOLD_UNION),
        "holds": list(MANDATORY_HOLD_GATES),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return CampCleanRoomReceipt(
        schema_version="camp.clean_room_guard.v1",
        landed_lots_checked=lot_keys,
        evidence_count_satisfied=satisfied,
        all_evidence_verified=all_verified,
        adoption_authorized=all_verified,
        bankable=False,
        owner_questions=tuple(questions),
        preserved_hold_union=HOLD_UNION,
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        non_reliance_notice=candidate.notice,
        guard_sha256=digest,
        bound_evidence=tuple(bound),
    )
