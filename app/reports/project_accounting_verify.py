"""Standalone read-only post-emission verifier for private project accounting annexures (#2052).

Verifies an annexure directory emitted by ``app.reports.project_accounting_emit``
without executing model runs, mutating files, or granting lender reliance or R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from analytics.run_identity import F5_NON_RELIANCE_NOTICE

EXPECTED_SCHEMA = "private-project-accounting-annexure-v1"
EXPECTED_FILES: frozenset[str] = frozenset(
    {
        "accounting.json",
        "accounting.xlsx",
        "accounting.html",
        "accounting.pdf",
        "accounting-casper.json",
    }
)
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


class ProjectAccountingVerificationError(ValueError):
    """Fail-closed private project accounting annexure custody or parity failure."""


@dataclass(frozen=True)
class ProjectAccountingVerificationReceipt:
    """Read-only verification summary; never grants lender reliance or R3 approval."""

    schema: str
    receipt_sha256: str
    scenario_sha256: str
    manifest_sha256: str
    verified_files: tuple[str, ...]
    assessment_years: int
    lender_reliance_granted: bool = False
    independent_r3_approved: bool = False


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ProjectAccountingVerificationError(f"duplicate JSON key: {key}")
        out[key] = value
    return out


def _reject_nonfinite(token: str) -> Any:
    raise ProjectAccountingVerificationError(f"non-finite JSON constant: {token}")


def _validate_child_name(name: str) -> None:
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise ProjectAccountingVerificationError(
            f"unsafe annexure entry name: {name!r}"
        )


def _open_annexure_dir(annexure_path: Path) -> tuple[Path, int]:
    if not isinstance(annexure_path, Path):
        raise ProjectAccountingVerificationError("annexure_path must be a Path")
    if annexure_path.is_symlink():
        raise ProjectAccountingVerificationError("annexure path must not be a symlink")
    if annexure_path.name == "manifest.json":
        annexure_dir = annexure_path.parent
        if annexure_dir.is_symlink():
            raise ProjectAccountingVerificationError(
                "annexure directory must not be a symlink"
            )
    else:
        annexure_dir = annexure_path
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(annexure_dir, flags)
    except OSError as exc:
        raise ProjectAccountingVerificationError(
            f"cannot open non-symlink annexure directory: {annexure_dir}"
        ) from exc
    return annexure_dir, dir_fd


def _read_regular_child(dir_fd: int, name: str, *, limit: int) -> bytes:
    _validate_child_name(name)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ProjectAccountingVerificationError(
                f"annexure entry is not a regular file: {name}"
            )
        if st.st_size == 0 or st.st_size > limit:
            raise ProjectAccountingVerificationError(
                f"annexure entry empty or exceeds byte limit: {name}"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = None
            data = handle.read(limit + 1)
    except ProjectAccountingVerificationError:
        if fd is not None:
            os.close(fd)
        raise
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        raise ProjectAccountingVerificationError(
            f"cannot read regular non-symlink annexure entry: {name}"
        ) from exc
    if not 0 < len(data) <= limit:
        raise ProjectAccountingVerificationError(
            f"annexure entry empty or exceeds byte limit: {name}"
        )
    return data


def _parse_strict_json(raw: bytes, label: str) -> dict[str, Any]:
    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_strict_object_pairs,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProjectAccountingVerificationError(f"invalid JSON in {label}") from exc
    if not isinstance(parsed, dict):
        raise ProjectAccountingVerificationError(f"{label} must be a JSON object")
    return parsed


def _require_hex64(value: object, label: str) -> str:
    if not isinstance(value, str) or _HEX64_RE.fullmatch(value) is None:
        raise ProjectAccountingVerificationError(
            f"{label} must be a 64-char hex SHA-256"
        )
    return value


def verify_project_accounting_annexure(
    annexure_path: Path,
) -> ProjectAccountingVerificationReceipt:
    """Verify an emitted private project accounting annexure fail-closed."""
    _, dir_fd = _open_annexure_dir(annexure_path)
    try:
        raw_manifest = _read_regular_child(
            dir_fd, "manifest.json", limit=MAX_JSON_BYTES
        )
        manifest = _parse_strict_json(raw_manifest, "manifest.json")
        if set(manifest) != {"schema", "receipt_sha256", "files"}:
            raise ProjectAccountingVerificationError(
                "unexpected or missing keys in manifest.json"
            )
        if manifest["schema"] != EXPECTED_SCHEMA:
            raise ProjectAccountingVerificationError(
                f"unsupported annexure schema: {manifest['schema']!r}"
            )
        manifest_receipt_sha = _require_hex64(
            manifest["receipt_sha256"], "manifest.receipt_sha256"
        )

        listed_files = manifest["files"]
        if not isinstance(listed_files, dict) or set(listed_files) != EXPECTED_FILES:
            raise ProjectAccountingVerificationError(
                "manifest.json files inventory does not match required annexure set"
            )

        actual_entries = set(os.listdir(dir_fd))
        expected_entries = EXPECTED_FILES | {"manifest.json"}
        if actual_entries != expected_entries:
            missing = sorted(expected_entries - actual_entries)
            extra = sorted(actual_entries - expected_entries)
            raise ProjectAccountingVerificationError(
                f"annexure directory inventory mismatch (missing={missing}, extra={extra})"
            )

        artifact_bytes: dict[str, bytes] = {}
        for filename in sorted(EXPECTED_FILES):
            expected_sha = _require_hex64(
                listed_files[filename], f"manifest.files[{filename!r}]"
            )
            limit = MAX_JSON_BYTES if filename.endswith(".json") else MAX_ARTIFACT_BYTES
            data = _read_regular_child(dir_fd, filename, limit=limit)
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != expected_sha:
                raise ProjectAccountingVerificationError(
                    f"SHA-256 mismatch for {filename}"
                )
            artifact_bytes[filename] = data

        if not artifact_bytes["accounting.pdf"].startswith(b"%PDF"):
            raise ProjectAccountingVerificationError(
                "accounting.pdf does not start with %PDF signature"
            )

        accounting = _parse_strict_json(
            artifact_bytes["accounting.json"], "accounting.json"
        )
        acct_receipt_sha = _require_hex64(
            accounting.get("receipt_sha256"), "accounting.receipt_sha256"
        )
        scenario_sha = _require_hex64(
            accounting.get("scenario_sha256"), "accounting.scenario_sha256"
        )
        if acct_receipt_sha != manifest_receipt_sha:
            raise ProjectAccountingVerificationError(
                "receipt_sha256 mismatch between manifest.json and accounting.json"
            )
        acct_block = accounting.get("accounting")
        if (
            not isinstance(acct_block, dict)
            or not isinstance(acct_block.get("rows"), list)
            or not acct_block["rows"]
        ):
            raise ProjectAccountingVerificationError(
                "accounting.json missing non-empty accounting.rows"
            )
        assessment_years = len(acct_block["rows"])

        casper = _parse_strict_json(
            artifact_bytes["accounting-casper.json"], "accounting-casper.json"
        )
        metadata = casper.get("metadata")
        internal = (
            metadata.get("internal_project_accounting")
            if isinstance(metadata, dict)
            else None
        )
        if not isinstance(internal, dict):
            raise ProjectAccountingVerificationError(
                "accounting-casper.json missing metadata.internal_project_accounting"
            )
        if internal.get("receipt_sha256") != manifest_receipt_sha:
            raise ProjectAccountingVerificationError(
                "receipt_sha256 mismatch in accounting-casper.json"
            )
        if internal.get("scenario_sha256") != scenario_sha:
            raise ProjectAccountingVerificationError(
                "scenario_sha256 mismatch in accounting-casper.json"
            )
        if internal.get("assessment_years") != assessment_years:
            raise ProjectAccountingVerificationError(
                "assessment_years mismatch in accounting-casper.json"
            )
        if internal.get("non_reliance_notice") != F5_NON_RELIANCE_NOTICE:
            raise ProjectAccountingVerificationError(
                "accounting-casper.json missing verbatim F5_NON_RELIANCE_NOTICE"
            )

        return ProjectAccountingVerificationReceipt(
            schema=EXPECTED_SCHEMA,
            receipt_sha256=manifest_receipt_sha,
            scenario_sha256=scenario_sha,
            manifest_sha256=hashlib.sha256(raw_manifest).hexdigest(),
            verified_files=tuple(sorted(EXPECTED_FILES)),
            assessment_years=assessment_years,
            lender_reliance_granted=False,
            independent_r3_approved=False,
        )
    finally:
        os.close(dir_fd)
