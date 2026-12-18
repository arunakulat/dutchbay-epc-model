"""Verify named cost-register bytes from run-intake evidence answers (#2614 dolphin 2)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from analytics.contracts.ann_c_real_register_lane import (
    assert_register_bytes_admission_permitted,
)
from analytics.run_intake import SYNTHETIC_PACKAGE, IntakeCatalog, load_intake_catalog

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class RegisterByteAdmission:
    """One named register file bound to an intake field."""

    field_id: str
    path: str
    declared_sha256: str
    verified_sha256: str
    size_bytes: int


class IntakeRegisterByteError(ValueError):
    """Raised when register byte admission fails verification."""


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pending_register_evidence_fields(
    record: Mapping[str, Any], catalog: IntakeCatalog
) -> tuple[str, ...]:
    """Return intake field ids holding non-synthetic ``with_registers`` evidence."""
    pending = record.get("summary", {}).get("registers_pending_admission", ())
    if not isinstance(pending, Sequence):
        raise IntakeRegisterByteError(
            "record summary lacks registers_pending_admission"
        )
    out: list[str] = []
    for fid in pending:
        if not isinstance(fid, str):
            raise IntakeRegisterByteError("pending register field ids must be strings")
        field = catalog.field(fid)
        if field.kind != "evidence" or field.applies != "with_registers":
            raise IntakeRegisterByteError(
                f"{fid} is listed as pending but is not with_registers evidence"
            )
        answer = record["answers"][fid]
        if answer.get("status") != "provided":
            raise IntakeRegisterByteError(f"{fid} pending admission but not provided")
        value = answer.get("value")
        if value == SYNTHETIC_PACKAGE or not isinstance(value, Mapping):
            raise IntakeRegisterByteError(
                f"{fid} pending register lacks path and sha256"
            )
        out.append(fid)
    return tuple(out)


def verify_register_bytes_for_record(
    record: Mapping[str, Any],
    catalog: IntakeCatalog | None = None,
    *,
    allow_bytes_admission_enabled: bool = False,
) -> tuple[RegisterByteAdmission, ...]:
    """Verify on-disk bytes for every pending register evidence answer.

    Raises unless ``bytes_admission_enabled`` is true in lane config (or the test
    override is set). Does not build ``AnnCCostRegister`` lines or admit producers.
    """
    assert_register_bytes_admission_permitted(
        context="verify_register_bytes_for_record",
        allow_bytes_admission_enabled=allow_bytes_admission_enabled,
    )
    cat = catalog or load_intake_catalog()
    admitted: list[RegisterByteAdmission] = []
    for fid in pending_register_evidence_fields(record, cat):
        value = record["answers"][fid]["value"]
        path_str = str(value["path"])
        digest = str(value["sha256"])
        if not _SHA256.match(digest):
            raise IntakeRegisterByteError(f"{fid}: sha256 must be 64 lowercase hex")
        path = Path(path_str)
        if not path.is_file():
            raise IntakeRegisterByteError(
                f"{fid}: register file not found at {path_str}"
            )
        verified = _sha256_file(path)
        if verified != digest:
            raise IntakeRegisterByteError(
                f"{fid}: sha256 mismatch for {path_str} "
                f"(declared {digest}, observed {verified})"
            )
        size = path.stat().st_size
        admitted.append(
            RegisterByteAdmission(
                field_id=fid,
                path=path_str,
                declared_sha256=digest,
                verified_sha256=verified,
                size_bytes=size,
            )
        )
    return tuple(admitted)
