"""Verify named cost-register bytes from run-intake evidence answers (#2614 dolphin 2)."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from analytics.contracts.ann_c_real_register_lane import (
    assert_register_bytes_admission_permitted,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.run_intake import SYNTHETIC_PACKAGE, IntakeCatalog, load_intake_catalog

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
# Bounded read cap for external intake register files (DoS guard, not a model input).
_MAX_REGISTER_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class RegisterByteAdmission:
    """One named register file bound to an intake field."""

    field_id: str
    path: str
    declared_sha256: str
    verified_sha256: str
    size_bytes: int

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


class IntakeRegisterByteError(ValueError):
    """Raised when register byte admission fails verification."""


def _read_regular_file_bytes(path: Path, field_id: str) -> bytes:
    """Read a non-symlink regular file from one file descriptor (TOCTOU-safe)."""
    if path.is_symlink():
        raise IntakeRegisterByteError(
            f"{field_id}: register path must not be a symlink: {path}"
        )
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise IntakeRegisterByteError(
            f"{field_id}: register file cannot be opened at {path}: {exc}"
        ) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise IntakeRegisterByteError(
                f"{field_id}: register path is not a regular file: {path}"
            )
        if info.st_size > _MAX_REGISTER_BYTES:
            raise IntakeRegisterByteError(
                f"{field_id}: register file exceeds size cap ({_MAX_REGISTER_BYTES} bytes): {path}"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(_MAX_REGISTER_BYTES + 1)
        if len(raw) > _MAX_REGISTER_BYTES:
            raise IntakeRegisterByteError(
                f"{field_id}: register file exceeds size cap ({_MAX_REGISTER_BYTES} bytes): {path}"
            )
        return raw
    finally:
        if fd >= 0:
            os.close(fd)


def pending_register_evidence_fields(
    record: Mapping[str, Any], catalog: IntakeCatalog
) -> tuple[str, ...]:
    """Return intake field ids holding non-synthetic ``with_registers`` evidence."""
    pending = record.get("summary", {}).get("registers_pending_admission", ())
    if not isinstance(pending, Sequence) or isinstance(
        pending, (str, bytes, bytearray)
    ):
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
    allow_admission_enabled: bool = False,
) -> tuple[RegisterByteAdmission, ...]:
    """Verify on-disk bytes for every pending register evidence answer.

    Raises unless ``bytes_admission_enabled`` is true in lane config (or the test
    override is set). Does not build ``AnnCCostRegister`` lines or admit producers.
    """
    assert_register_bytes_admission_permitted(
        context="verify_register_bytes_for_record",
        allow_bytes_admission_enabled=allow_bytes_admission_enabled,
        allow_admission_enabled=allow_admission_enabled,
    )
    return read_named_register_bytes(record, catalog)


def read_named_register_bytes(
    record: Mapping[str, Any], catalog: IntakeCatalog | None = None
) -> tuple[RegisterByteAdmission, ...]:
    """Check each named register file against its declared SHA-256.

    It holds no permission itself. The caller checks the lane configuration, as
    :func:`verify_register_bytes_for_record` does, or that the run opted in with
    ``cost_packages.use_registers`` (:mod:`analytics.cost_package_registers`).
    """
    cat = catalog or load_intake_catalog()
    admitted: list[RegisterByteAdmission] = []
    for fid in pending_register_evidence_fields(record, cat):
        value = record["answers"][fid]["value"]
        path_str = str(value["path"])
        digest = str(value["sha256"])
        if not _SHA256.fullmatch(digest):
            raise IntakeRegisterByteError(f"{fid}: sha256 must be 64 lowercase hex")
        path = Path(path_str)
        raw = _read_regular_file_bytes(path, fid)
        verified = hashlib.sha256(raw).hexdigest()
        if not hmac.compare_digest(verified, digest):
            raise IntakeRegisterByteError(
                f"{fid}: sha256 mismatch for {path_str} "
                f"(declared {digest}, observed {verified})"
            )
        admitted.append(
            RegisterByteAdmission(
                field_id=fid,
                path=path_str,
                declared_sha256=digest,
                verified_sha256=verified,
                size_bytes=len(raw),
            )
        )
    return tuple(admitted)
