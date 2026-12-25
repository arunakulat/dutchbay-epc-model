"""Detached byte receipts for a closed native CLI output set (#2170).

The caller supplies trusted expected identities and the exact output inventory.
Capture is a post-run operation in a fresh, quiescent, caller-controlled output
root. It neither authenticates the producer nor proves MC cohort membership,
freshness or presentation correctness. The receipt digest must be retained via
an independent trusted channel; hashing an attacker-replaced receipt is not
verification. No default CLI behavior is changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import unicodedata
import zipfile
from collections.abc import Mapping, Sequence
from datetime import datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any

from openpyxl import load_workbook
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.emit_selection import EMIT_FLAGS
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from analytics.run_identity import RUN_IDENTITY_FIELDS

SCHEMA = "dutchbay.native-artifact-receipt.v1"
_HASH = r"^[0-9a-f]{64}$"
_COHORT = r"^dutchbay\.mc\.cohort-content\.v1:sha256:[0-9a-f]{64}$"
_SUMMARY = "summary.json"
_CHUNK = 1024 * 1024
_MAX_SUMMARY = 64 * _CHUNK
_MAX_RECEIPT = 4 * _CHUNK
# Figure files the CLI writes beside summary.json when the result carries the key.
_CORE_OUTPUTS = (
    ("kpis", "kpis.json"),
    ("debt_result", "debt_result.json"),
    ("equity_distribution", "equity_distribution.json"),
    ("annual_rows", "annual_rows.csv"),
)


class ArtifactReceiptError(ValueError):
    """Invalid, inconsistent or altered detached evidence."""


class _StrictFrozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ReceiptRunIdentity(_StrictFrozen):
    config_sha256: str = Field(pattern=_HASH)
    engine_version: str = Field(min_length=1)
    git_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    generated_at: str
    manifest_schema_version: str = Field(min_length=1)
    validation_mode: str | None
    seed: int | None

    @field_validator("generated_at")
    @classmethod
    def _timestamp(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("invalid run timestamp") from exc
        if parsed.utcoffset() is None:
            raise ValueError("run timestamp must carry a timezone")
        return value

    @field_validator("engine_version", "manifest_schema_version", "validation_mode")
    @classmethod
    def _token(cls, value: str | None) -> str | None:
        if value is not None and (
            not value.strip()
            or value != value.strip()
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value)
        ):
            raise ValueError("invalid run identity token")
        return value


def _identity(raw: Any) -> ReceiptRunIdentity:
    if not isinstance(raw, Mapping) or not set(RUN_IDENTITY_FIELDS) <= raw.keys():
        raise ArtifactReceiptError("run manifest lacks exact identity fields")
    return ReceiptRunIdentity.model_validate({k: raw[k] for k in RUN_IDENTITY_FIELDS})


def _name(value: str) -> str:
    if (
        not value
        or value.startswith("/")
        or "\\" in value
        or ":" in value
        or value != unicodedata.normalize("NFC", value)
        or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value)
        or any(
            part in {"", ".", ".."} or part.strip() != part for part in value.split("/")
        )
        or PurePosixPath(value).as_posix() != value
    ):
        raise ArtifactReceiptError(f"unsafe artifact path {value!r}")
    return value


def _inventory(values: Sequence[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise ArtifactReceiptError("artifact inventory must be a sequence of paths")
    names: list[str] = []
    folded: set[str] = set()
    for value in values:
        if type(value) is not str:
            raise ArtifactReceiptError("artifact path must be a string")
        name = _name(value)
        key = unicodedata.normalize("NFKC", name).casefold()
        if key in folded:
            raise ArtifactReceiptError("duplicate or ambiguous artifact path")
        folded.add(key)
        names.append(name)
    if _SUMMARY not in names:
        raise ArtifactReceiptError("summary.json must be in the inventory")
    return tuple(sorted(names))


class ExpectedEmitter(_StrictFrozen):
    flag: str
    planned_status: str
    source: str
    artifact_paths: tuple[str, ...]

    @model_validator(mode="after")
    def _validate_plan(self) -> ExpectedEmitter:
        if self.flag not in EMIT_FLAGS or self.planned_status not in {
            "run",
            "off",
            "not_run",
        }:
            raise ValueError("unknown emitter or planned status")
        if self.source not in {"explicit", "default", "emit_all"}:
            raise ValueError("unknown planner source")
        if bool(self.artifact_paths) != (self.planned_status == "run"):
            raise ValueError("planned emitter requires exact artifact assignment")
        if tuple(sorted(set(self.artifact_paths))) != self.artifact_paths:
            raise ValueError("emitter artifact paths must be sorted and unique")
        for path in self.artifact_paths:
            _name(path)
        return self


class ArtifactExpectation(_StrictFrozen):
    """Explicit caller authority, independent of the output files."""

    run_identity: ReceiptRunIdentity
    invocation_config_sha256: str = Field(pattern=_HASH)
    artifact_paths: tuple[str, ...]
    emitters: tuple[ExpectedEmitter, ...]
    # Caller-asserted expected normalized cohort; not derived from process id.
    cohort_content_id: str | None = Field(default=None, pattern=_COHORT)

    @field_validator("artifact_paths")
    @classmethod
    def _paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _inventory(values)

    @model_validator(mode="after")
    def _validate_emitter_inventory(self) -> ArtifactExpectation:
        if tuple(e.flag for e in self.emitters) != tuple(sorted(EMIT_FLAGS)):
            raise ValueError(
                "expected plan must contain each canonical emitter in sorted order"
            )
        assigned = [p for e in self.emitters for p in e.artifact_paths]
        if len(set(assigned)) != len(assigned) or not set(assigned) <= set(
            self.artifact_paths
        ):
            raise ValueError(
                "expected emitter ownership is overlapping or outside inventory"
            )
        return self


class ArtifactBytes(_StrictFrozen):
    path: str
    size: int = Field(ge=1)
    sha256: str = Field(pattern=_HASH)

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return _name(value)


class NativeArtifactReceipt(_StrictFrozen):
    schema_version: str = SCHEMA
    expectation: ArtifactExpectation
    artifacts: tuple[ArtifactBytes, ...]

    @model_validator(mode="after")
    def _closed_inventory(self) -> NativeArtifactReceipt:
        if self.schema_version != SCHEMA:
            raise ValueError("unsupported receipt schema")
        if tuple(x.path for x in self.artifacts) != self.expectation.artifact_paths:
            raise ValueError("receipt artifact inventory differs from expectation")
        return self

    def canonical_bytes(self) -> bytes:
        return (
            json.dumps(
                self.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactReceiptError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _bad_constant(value: str) -> None:
    raise ArtifactReceiptError(f"non-finite JSON token {value!r}")


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ArtifactReceiptError("JSON numeric overflow")
    return result


def _json(raw: bytes) -> Any:
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_pairs,
        parse_constant=_bad_constant,
        parse_float=_finite_float,
    )


def _flags() -> tuple[int, int]:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise ArtifactReceiptError("descriptor-anchored no-follow access unavailable")
    common = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    return common | os.O_DIRECTORY, common | os.O_NONBLOCK


def _root_fd(root: Path) -> int:
    # Require the caller to provide the real absolute root, not a symlink alias.
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ArtifactReceiptError(
            "artifact root must be an exact real absolute directory"
        )
    directory_flags, _ = _flags()
    fd = os.open(root.anchor, directory_flags)
    try:
        for part in root.parts[1:]:
            next_fd = os.open(part, directory_flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_at(root_fd: int, name: str) -> int:
    directory_flags, file_flags = _flags()
    parts = PurePosixPath(_name(name)).parts
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, directory_flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return os.open(parts[-1], file_flags, dir_fd=fd)
    finally:
        os.close(fd)


def _stat_key(value: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def _read_artifact(
    root_fd: int, name: str, *, retain_limit: int | None = None
) -> tuple[ArtifactBytes, bytes | None, tuple[int, int, int, int, int]]:
    fd = _open_at(root_fd, name)
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size < 1
        ):
            raise ArtifactReceiptError(
                f"artifact must be a nonempty singly-linked regular file: {name}"
            )
        if name == _SUMMARY and retain_limit is None:
            retain_limit = _MAX_SUMMARY
        if retain_limit is not None and before.st_size > retain_limit:
            raise ArtifactReceiptError("artifact exceeds bounded capture size")

        digest = hashlib.sha256()
        chunks: list[bytes] = []
        size = 0
        while block := os.read(fd, _CHUNK):
            size += len(block)
            if size > before.st_size:
                raise ArtifactReceiptError(f"artifact grew during capture: {name}")
            digest.update(block)
            if retain_limit is not None:
                chunks.append(block)
        key = _stat_key(before)
        if key != _stat_key(os.fstat(fd)) or size != before.st_size:
            raise ArtifactReceiptError(f"artifact changed during capture: {name}")
        return (
            ArtifactBytes(path=name, size=size, sha256=digest.hexdigest()),
            b"".join(chunks) if retain_limit is not None else None,
            key,
        )
    finally:
        os.close(fd)


def _emitter_invocation_config_sha256(receipt: Mapping[str, Any]) -> Any:
    """Extract invocation_config_sha256 with backward-compatible config_sha256 parity (#2170)."""
    has_explicit = "invocation_config_sha256" in receipt
    has_legacy = "config_sha256" in receipt
    if has_explicit and has_legacy:
        explicit = receipt["invocation_config_sha256"]
        legacy = receipt["config_sha256"]
        if type(explicit) is not type(legacy) or explicit != legacy:
            raise ArtifactReceiptError(
                "summary invocation_config_sha256 disagrees with config_sha256"
            )
        return explicit
    if has_explicit:
        return receipt["invocation_config_sha256"]
    if has_legacy:
        return receipt["config_sha256"]
    return None


def _check_summary(
    raw: bytes,
    root: Path,
    expected: ArtifactExpectation,
    *,
    paired: bool = False,
    supplemental: tuple[str, ...] = (),
) -> None:
    summary = _json(raw)
    if not isinstance(summary, dict) or summary.get("status") != "success":
        raise ArtifactReceiptError("summary does not record a successful run")
    if _identity(summary.get("run_manifest")) != expected.run_identity:
        raise ArtifactReceiptError("summary resolved run identity mismatch")
    receipt = summary.get("emitter_receipt")
    if (
        not isinstance(receipt, dict)
        or _emitter_invocation_config_sha256(receipt)
        != expected.invocation_config_sha256
    ):
        raise ArtifactReceiptError("summary invocation configuration mismatch")
    if (
        type(receipt.get("cli_exit_code")) is not int
        or receipt["cli_exit_code"] != 0
        or receipt.get("all_planned_succeeded") is not True
    ):
        raise ArtifactReceiptError("summary records unsuccessful planned emission")
    outcomes = receipt.get("outcomes")
    if not isinstance(outcomes, dict) or set(outcomes) != set(EMIT_FLAGS):
        raise ArtifactReceiptError("summary lacks actual emitter outcomes")
    planner = summary.get("emitters")
    if (
        planner is None
        and paired
        and all(e.source == "explicit" for e in expected.emitters)
    ):
        # Native explicit-only CLI does not serialize the planner separately.
        # The independently supplied plan must still match every outcome.
        planner = {
            e.flag: {"status": e.planned_status, "source": e.source}
            for e in expected.emitters
        }
    if not isinstance(planner, dict) or set(planner) != set(EMIT_FLAGS):
        raise ArtifactReceiptError("summary lacks canonical planner record")
    if "monte_carlo" in summary or "mc_result" in summary:
        raise ArtifactReceiptError("native persistent cohort receipt unavailable")
    expected_plan = {item.flag: item for item in expected.emitters}
    counts = {"succeeded": 0, "off": 0, "not_run": 0}
    declared: set[str] = set()
    for flag, outcome in outcomes.items():
        if not isinstance(outcome, dict):
            raise ArtifactReceiptError("invalid emitter outcome")
        plan = planner[flag]
        wanted = expected_plan[flag]
        if (
            not isinstance(plan, dict)
            or plan.get("status") != wanted.planned_status
            or plan.get("source") != wanted.source
            or outcome.get("planned_status") != wanted.planned_status
            or outcome.get("source") != wanted.source
            or plan.get("reason") != outcome.get("reason")
        ):
            raise ArtifactReceiptError(f"planner or expected emitter mismatch: {flag}")
        actual = outcome.get("actual_status")
        planned = outcome.get("planned_status")
        paths = outcome.get("artifact_paths")
        if (
            type(actual) is not str
            or actual not in counts
            or planned != ("run" if actual == "succeeded" else actual)
            or type(paths) is not list
            or bool(paths) != (actual == "succeeded")
            or outcome.get("error") is not None
        ):
            raise ArtifactReceiptError(f"unqualified emitter outcome: {flag}")
        if not paired and (
            outcome.get("mc_object_id") is not None
            or (flag == "emit_capital_risk_report" and actual == "succeeded")
        ):
            # #2170: a Monte Carlo emitter is admitted only when it names the run's
            # one persistent cohort identity; a process-local object id alone is not.
            cohort = receipt.get("shared_cohort_content_id")
            if (
                actual != "succeeded"
                or outcome.get("mc_object_id") is None
                or cohort is None
                or outcome.get("cohort_content_id") != cohort
            ):
                raise ArtifactReceiptError(
                    "native persistent cohort receipt unavailable"
                )
        elif outcome.get("cohort_content_id") is not None:
            raise ArtifactReceiptError("cohort identity without a Monte Carlo emitter")
        counts[actual] += 1
        observed_paths: list[str] = []
        for path in paths:
            if type(path) is not str:
                raise ArtifactReceiptError("non-string emitter output path")
            candidate = Path(path)
            if not candidate.is_absolute() or str(candidate) != path:
                # Native receipts can use relative CLI paths. This detached
                # contract deliberately requires an unambiguous absolute root.
                raise ArtifactReceiptError("emitter output path must be absolute")
            try:
                name = _name(candidate.relative_to(root).as_posix())
            except ValueError as exc:
                raise ArtifactReceiptError(
                    "emitter output outside expected root"
                ) from exc
            if (
                name == _SUMMARY
                or name in declared
                or name not in expected.artifact_paths
            ):
                raise ArtifactReceiptError("duplicate or undeclared emitter output")
            declared.add(name)
            observed_paths.append(name)
        if tuple(sorted(observed_paths)) != wanted.artifact_paths:
            raise ArtifactReceiptError(f"emitter artifact ownership mismatch: {flag}")
    if receipt.get("full_output_coverage") is not (
        counts["succeeded"] == len(EMIT_FLAGS)
    ):
        raise ArtifactReceiptError("emitter full output coverage disagrees")
    expected_counts = {
        "n_planned_run": counts["succeeded"],
        "n_succeeded": counts["succeeded"],
        "n_failed": 0,
        "n_off": counts["off"],
        "n_not_run": counts["not_run"],
    }
    if any(
        type(receipt.get(k)) is not int or receipt[k] != v
        for k, v in expected_counts.items()
    ):
        raise ArtifactReceiptError("emitter outcome counters disagree")
    core = {_SUMMARY}
    for key, filename in _CORE_OUTPUTS:
        if key in summary:
            core.add(filename)
    extras = set(supplemental)
    if (
        extras & (core | declared)
        or core & declared
        or core | declared | extras != set(expected.artifact_paths)
    ):
        raise ArtifactReceiptError("expected inventory differs from native outputs")
    if counts["succeeded"] == 0:
        raise ArtifactReceiptError("no successful native emitters")
    # #2170: the receipt's persistent cohort identity must be exactly the cohort the
    # caller expects. A run with a Monte Carlo must name one; a run without must not.
    if not paired:
        cohort = receipt.get("shared_cohort_content_id")
        has_mc = receipt.get("shared_mc_object_id") is not None or cohort is not None
        if has_mc and (cohort is None or not re.fullmatch(_COHORT, str(cohort))):
            raise ArtifactReceiptError("native persistent cohort receipt unavailable")
        if expected.cohort_content_id != cohort:
            raise ArtifactReceiptError("expected Monte Carlo cohort mismatch")


def capture_receipt(root: Path, expected: ArtifactExpectation) -> NativeArtifactReceipt:
    """Hash the explicitly expected closed files and reconcile the native summary.

    Requires a fresh, quiescent output directory. Unlisted extra files are not
    part of the receipt. No filesystem lock or producer authentication is implied.
    """
    # Revalidate even if caller used Pydantic model_construct/model_copy.
    expected = ArtifactExpectation.model_validate_json(expected.model_dump_json())
    root_fd = _root_fd(root)
    try:
        records: list[ArtifactBytes] = []
        identities: dict[str, tuple[int, int, int, int, int]] = {}
        summary: bytes | None = None
        for name in expected.artifact_paths:
            record, raw, key = _read_artifact(root_fd, name)
            if any(key[:2] == old[:2] for old in identities.values()):
                raise ArtifactReceiptError(
                    "multiple artifact paths name the same inode"
                )
            records.append(record)
            identities[name] = key
            if raw is not None:
                summary = raw
        if summary is None:
            raise ArtifactReceiptError("summary not captured")
        _check_summary(summary, root, expected)
        # Detect replacement or changes while later files were read.
        for name, key in identities.items():
            fd = _open_at(root_fd, name)
            try:
                if _stat_key(os.fstat(fd)) != key:
                    raise ArtifactReceiptError(
                        f"artifact changed after capture: {name}"
                    )
            finally:
                os.close(fd)
        reopened = _root_fd(root)
        try:
            if _stat_key(os.fstat(root_fd))[:2] != _stat_key(os.fstat(reopened))[:2]:
                raise ArtifactReceiptError("artifact root was replaced")
        finally:
            os.close(reopened)
        return NativeArtifactReceipt(expectation=expected, artifacts=tuple(records))
    finally:
        os.close(root_fd)


def verify_receipt(
    root: Path, raw: bytes, *, trusted_sha256: str, expected: ArtifactExpectation
) -> NativeArtifactReceipt:
    """Verify a previously trusted detached receipt and re-read the actual files."""
    if not re.fullmatch(_HASH, trusted_sha256) or len(raw) > _MAX_RECEIPT:
        raise ArtifactReceiptError("invalid trusted digest or oversized receipt")
    if hashlib.sha256(raw).hexdigest() != trusted_sha256:
        raise ArtifactReceiptError("detached receipt digest mismatch")
    _json(raw)  # Refuse duplicate keys and non-finite values before model parsing.
    prior = NativeArtifactReceipt.model_validate_json(raw)
    if prior.canonical_bytes() != raw:
        raise ArtifactReceiptError("receipt is not in canonical encoding")
    if prior.expectation != expected:
        raise ArtifactReceiptError("receipt expectation mismatch")
    actual = capture_receipt(root, expected)
    if actual != prior:
        raise ArtifactReceiptError("actual artifact bytes differ from receipt")
    return actual


# A separate pair schema must not silently qualify a legacy stochastic
# CLI summary. This bridge is intentionally usable before shared CLI custody
# has been reconciled.
PAIR_SCHEMA = "dutchbay.cohort-artifact-pair.v2"
_PRODUCER_SCHEMA = "dutchbay.capital-risk-html-receipt.v1"
_WORKBOOK_LIMIT = 64 * _CHUNK
_WORKBOOK_EXPANDED_LIMIT = 256 * _CHUNK
_WORKBOOK_ROW_LIMIT = 100_000


class CohortPairExpectation(_StrictFrozen):
    run_identity: ReceiptRunIdentity
    cohort_content_id: str = Field(pattern=_COHORT)
    producer_receipt_sha256: str = Field(pattern=_HASH)
    # Supplied independently from the qualified workbook writer/authority.
    # Never calculate the expectation from a candidate at verification time.
    workbook_sha256: str = Field(pattern=_HASH)
    dscr_floor: float = Field(gt=0, allow_inf_nan=False)
    producer_receipt_path: str
    html_path: str
    workbook_path: str

    @model_validator(mode="after")
    def _pair_paths(self) -> CohortPairExpectation:
        paths = (self.producer_receipt_path, self.html_path, self.workbook_path)
        folded = {unicodedata.normalize("NFKC", _name(p)).casefold() for p in paths}
        if len(folded) != 3 or any(
            PurePosixPath(p).parent != PurePosixPath(self.html_path).parent
            for p in paths
        ):
            raise ValueError("pair artifacts must be distinct siblings")
        if (
            PurePosixPath(self.producer_receipt_path).suffix != ".json"
            or PurePosixPath(self.html_path).suffix != ".html"
            or PurePosixPath(self.workbook_path).suffix != ".xlsx"
        ):
            raise ValueError("pair artifact extensions disagree")
        if self.run_identity.validation_mode != "strict":
            raise ValueError("pair requires strict resolved run")
        return self


class _ProducerReceipt(_StrictFrozen):
    schema_version: str
    resolved_run_identity: ReceiptRunIdentity
    cohort_content_id: str = Field(pattern=_COHORT)
    mc_seed: int
    mc_engine_config_hash: str = Field(pattern=r"^[0-9a-f]{16}$")
    mc_metadata_sha256: str = Field(pattern=_HASH)
    requested_trials: int = Field(gt=0)
    effective_trials: int = Field(gt=0)
    configured_minimum_trials: int = Field(gt=0)
    production_trial_floor: int = Field(gt=0)
    npv_metric: str
    assembled_at: str
    artifact: ArtifactBytes
    scope: str

    @model_validator(mode="after")
    def _contract(self) -> _ProducerReceipt:
        if (
            self.schema_version != _PRODUCER_SCHEMA
            or self.scope
            != "capital-risk HTML only; no producer authentication or reliance"
        ):
            raise ValueError("unsupported producer receipt")
        if (
            self.requested_trials < self.configured_minimum_trials
            or self.effective_trials < self.requested_trials
        ):
            raise ValueError("producer trial counts disagree")
        if self.npv_metric not in {"equity_npv", "project_npv"}:
            raise ValueError("unsupported producer NPV metric")
        if self.resolved_run_identity.validation_mode != "strict":
            raise ValueError("producer run is not strict")
        if datetime.fromisoformat(self.assembled_at).utcoffset() is None:
            raise ValueError("assembly timestamp requires timezone")
        return self


class CohortPairReceipt(_StrictFrozen):
    schema_version: str = PAIR_SCHEMA
    expectation: CohortPairExpectation
    artifacts: tuple[ArtifactBytes, ...]

    @model_validator(mode="after")
    def _closed_pair(self) -> CohortPairReceipt:
        names = tuple(
            sorted(
                (
                    self.expectation.producer_receipt_path,
                    self.expectation.html_path,
                    self.expectation.workbook_path,
                )
            )
        )
        if (
            self.schema_version != PAIR_SCHEMA
            or tuple(a.path for a in self.artifacts) != names
        ):
            raise ValueError("pair receipt inventory or schema disagrees")
        return self

    def canonical_bytes(self) -> bytes:
        return (
            json.dumps(
                self.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


def _workbook_pair_parity(
    raw: bytes, producer: _ProducerReceipt, expected: CohortPairExpectation
) -> None:
    """Read literal native workbook identity fields, not formula caches.

    A receipt binds the observed bytes/declared cohort; this does not recompute
    financial metrics or authenticate the producer. Bound zip expansion and
    row counts before parsing a caller-controlled workbook.
    """
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        entries = archive.infolist()
        if (
            len(entries) > 1000
            or sum(e.file_size for e in entries) > _WORKBOOK_EXPANDED_LIMIT
            or len({e.filename for e in entries}) != len(entries)
        ):
            raise ArtifactReceiptError(
                "workbook archive exceeds bounded unique inventory"
            )
    workbook = load_workbook(BytesIO(raw), read_only=True, data_only=False)
    try:
        if not {"Summary", "Manifest", "MC_Population", "MC_Risk"} <= set(
            workbook.sheetnames
        ):
            raise ArtifactReceiptError("workbook lacks native paired cohort sheets")
        manifest_sheet = workbook["Manifest"]
        pop = workbook["MC_Population"]
        risk = workbook["MC_Risk"]
        summary = workbook["Summary"]
        for sheet in (summary, pop, risk):
            if (
                sheet.sheet_state != "visible"
                or sheet["A1"].value != EXECUTIVE_WORKBOOK_F5_CAVEAT
                or sheet["A1"].data_type == "f"
            ):
                raise ArtifactReceiptError(
                    "workbook non-reliance notice or sheet visibility disagrees"
                )
        if (
            manifest_sheet.sheet_state != "visible"
            or pop.sheet_state != "visible"
            or manifest_sheet.max_row != len(RUN_IDENTITY_FIELDS) + 1
            or manifest_sheet.max_column != 2
            or pop.max_column != 3
            or pop.max_row is None
            or not 5 <= pop.max_row <= _WORKBOOK_ROW_LIMIT
        ):
            raise ArtifactReceiptError(
                "unexpected native workbook identity sheet layout"
            )
        manifest: dict[str, Any] = {}
        if tuple(c.value for c in manifest_sheet[1]) != ("Field", "Value"):
            raise ArtifactReceiptError("unexpected workbook manifest header")
        for row in manifest_sheet.iter_rows(min_row=2):
            if any(c.data_type == "f" for c in row):
                raise ArtifactReceiptError("workbook identity must be literal")
            key, value = (c.value for c in row)
            if (
                type(key) is not str
                or key not in RUN_IDENTITY_FIELDS
                or key in manifest
            ):
                raise ArtifactReceiptError(
                    "unexpected or duplicate workbook manifest field"
                )
            if key == "seed" and value is not None:
                # The native workbook writer uses str(int) for non-null seed.
                # Accept canonical text or an actual integer, never bool/float,
                # leading zeros, whitespace, exponent, or formula.
                if type(value) is str and re.fullmatch(r"0|-?[1-9][0-9]*", value):
                    value = int(value)
                elif type(value) is not int:
                    raise ArtifactReceiptError("invalid literal workbook manifest seed")
            manifest[key] = value
        if _identity(manifest) != producer.resolved_run_identity:
            raise ArtifactReceiptError("workbook resolved run identity mismatch")
        if tuple(c.value for c in pop[4]) != ("Section", "Field", "Value"):
            raise ArtifactReceiptError("unexpected MC population header")
        facts: dict[tuple[str, str], Any] = {}
        for row in pop.iter_rows(min_row=5):
            if any(c.data_type == "f" for c in row):
                raise ArtifactReceiptError("MC population evidence must be literal")
            section, field, value = (c.value for c in row)
            if (
                type(section) is not str
                or type(field) is not str
                or (section, field) in facts
            ):
                raise ArtifactReceiptError("invalid or duplicate MC population field")
            facts[section, field] = value
        required = {
            ("Run", "status"): "available",
            ("Run", "source"): "shared_canonical_mc_result",
            ("Run", "cohort_content_id"): producer.cohort_content_id,
            ("Run", "iterations"): producer.effective_trials,
            ("Run", "seed"): producer.mc_seed,
            ("Run", "config_hash"): producer.mc_engine_config_hash,
            ("Run", "n_trials_requested"): producer.requested_trials,
            ("Run", "n_trials_effective"): producer.effective_trials,
            ("Run", "toy_fallback_count"): 0,
            ("Run", "failed_iterations"): 0,
            ("Engine population", "trial_population.failed_or_degraded_count"): 0,
            (
                "Engine population",
                "trial_population.nondegraded_count",
            ): producer.effective_trials,
            (
                "Engine population",
                "trial_population.effective_count",
            ): producer.effective_trials,
            (
                "Engine population",
                "trial_population.requested_count",
            ): producer.requested_trials,
            ("Engine population", "trial_population.toy_count"): 0,
        }
        if any(
            type(facts.get(k)) is not type(v) or facts[k] != v
            for k, v in required.items()
        ):
            raise ArtifactReceiptError("workbook cohort or MC metadata mismatch")
        floor = facts.get(("Run", "dscr_floor"))
        if type(floor) not in {int, float} or floor != expected.dscr_floor:
            raise ArtifactReceiptError("workbook DSCR floor differs from expectation")
        # This is a narrow structural/population gate, not recalculation of
        # finance statistics. The independent workbook digest remains mandatory.
        headers = tuple(c.value for c in risk[4])
        required_headers = (
            "metric",
            "P50",
            "P90",
            "P95",
            "mean",
            "std",
            "defined_trials",
            "total_trials",
            "unavailable_trials",
            "mean_basis",
            "mean_count",
            "percentile_basis",
            "percentile_population_count",
            "percentile_direction",
            "defined_toy_count",
        )
        if (
            risk.max_row is None
            or not 7 <= risk.max_row <= _WORKBOOK_ROW_LIMIT
            or headers not in (required_headers, required_headers + ("coverage_note",))
        ):
            raise ArtifactReceiptError("unexpected MC risk sheet layout")
        metrics: dict[str, dict[Any, Any]] = {}
        for row in risk.iter_rows(min_row=5):
            if any(c.data_type == "f" for c in row):
                raise ArtifactReceiptError("MC risk evidence must be literal")
            record: dict[Any, Any] = dict(
                zip(headers, (c.value for c in row), strict=True)
            )
            label = record["metric"]
            if type(label) is not str or label in metrics:
                raise ArtifactReceiptError("invalid or duplicate MC risk metric")
            metrics[label] = record
            defined, total, unavailable = (
                record[k]
                for k in ("defined_trials", "total_trials", "unavailable_trials")
            )
            if (
                any(type(v) is not int or v < 0 for v in (defined, total, unavailable))
                or total != producer.effective_trials
                or defined + unavailable != total
                or type(record["mean_count"]) is not int
                or record["mean_count"] != defined
                or type(record["defined_toy_count"]) is not int
                or record["defined_toy_count"] != 0
            ):
                raise ArtifactReceiptError("MC risk population counts disagree")
        if (
            not {
                "DSCR (min)",
                f"Prob(DSCR < {expected.dscr_floor:.2f})",
                "Worst-year DSCR (P95 downside)",
            }
            <= metrics.keys()
        ):
            raise ArtifactReceiptError("MC risk lacks mandatory DSCR rows")
    finally:
        workbook.close()


def capture_cohort_pair(
    root: Path, expected: CohortPairExpectation
) -> CohortPairReceipt:
    """Bind an independently expected cohort and producer receipt to actual
    HTML/workbook bytes, including an independently expected workbook digest. Requires a fresh, quiescent caller-controlled root.
    No producer authentication, whole-CLI success or lender qualification.
    """
    expected = CohortPairExpectation.model_validate_json(expected.model_dump_json())
    root_fd = _root_fd(root)
    try:
        names = sorted(
            (expected.producer_receipt_path, expected.html_path, expected.workbook_path)
        )
        records: dict[str, ArtifactBytes] = {}
        keys: dict[str, tuple[int, int, int, int, int]] = {}
        payloads: dict[str, bytes] = {}
        for name in names:
            limit = (
                _MAX_RECEIPT
                if name == expected.producer_receipt_path
                else _WORKBOOK_LIMIT if name == expected.workbook_path else None
            )
            record, raw, key = _read_artifact(root_fd, name, retain_limit=limit)
            if any(key[:2] == old[:2] for old in keys.values()):
                raise ArtifactReceiptError("multiple pair paths name same inode")
            records[name] = record
            keys[name] = key
            if raw is not None:
                payloads[name] = raw
        if (
            records[expected.producer_receipt_path].sha256
            != expected.producer_receipt_sha256
        ):
            raise ArtifactReceiptError("trusted producer receipt digest mismatch")
        raw = payloads[expected.producer_receipt_path]
        _json(raw)
        producer = _ProducerReceipt.model_validate_json(raw)
        if (
            producer.resolved_run_identity != expected.run_identity
            or producer.cohort_content_id != expected.cohort_content_id
        ):
            raise ArtifactReceiptError("producer run/cohort expectation mismatch")
        html = records[expected.html_path]
        if (
            producer.artifact.path != PurePosixPath(html.path).name
            or producer.artifact.sha256 != html.sha256
            or producer.artifact.size != html.size
        ):
            raise ArtifactReceiptError("producer HTML bytes mismatch")
        if records[expected.workbook_path].sha256 != expected.workbook_sha256:
            raise ArtifactReceiptError("trusted workbook bytes mismatch")
        _workbook_pair_parity(payloads[expected.workbook_path], producer, expected)
        for name, key in keys.items():
            fd = _open_at(root_fd, name)
            try:
                if _stat_key(os.fstat(fd)) != key:
                    raise ArtifactReceiptError("pair artifact changed during capture")
            finally:
                os.close(fd)
        reopened = _root_fd(root)
        try:
            if _stat_key(os.fstat(root_fd))[:2] != _stat_key(os.fstat(reopened))[:2]:
                raise ArtifactReceiptError("pair root changed during capture")
        finally:
            os.close(reopened)
        return CohortPairReceipt(
            expectation=expected, artifacts=tuple(records[n] for n in names)
        )
    finally:
        os.close(root_fd)


def verify_cohort_pair(
    root: Path, raw: bytes, *, trusted_sha256: str, expected: CohortPairExpectation
) -> CohortPairReceipt:
    if (
        len(raw) > _MAX_RECEIPT
        or not re.fullmatch(_HASH, trusted_sha256)
        or hashlib.sha256(raw).hexdigest() != trusted_sha256
    ):
        raise ArtifactReceiptError("trusted pair receipt digest mismatch")
    _json(raw)
    prior = CohortPairReceipt.model_validate_json(raw)
    if prior.canonical_bytes() != raw or prior.expectation != expected:
        raise ArtifactReceiptError("pair receipt expectation or encoding mismatch")
    actual = capture_cohort_pair(root, expected)
    if actual != prior:
        raise ArtifactReceiptError("actual pair bytes differ from receipt")
    return actual


# Closed inventory, paired native profile. This extends the existing verifier,
# not the legacy deterministic or pair-v2 schemas. The expected digest channel
# must be independently retained; an output directory cannot authorize itself.
CLOSED_PAIR_SCHEMA = "dutchbay.native-paired-output-receipt.v1"


class ClosedPairExpectation(_StrictFrozen):
    native: ArtifactExpectation
    pair: CohortPairExpectation
    pair_receipt_path: str
    pair_receipt_sha256: str = Field(pattern=_HASH)
    workbook_receipt_path: str
    workbook_receipt_sha256: str = Field(pattern=_HASH)
    # Historical/current CLI omits the capital-risk plot from its declared
    # outcome list. Require it separately; never discover extra files as trust.
    plot_path: str

    @model_validator(mode="after")
    def _contract(self) -> ClosedPairExpectation:
        if (
            self.native.run_identity != self.pair.run_identity
            or self.native.cohort_content_id != self.pair.cohort_content_id
        ):
            raise ValueError("native and pair expected run/cohort disagree")
        paths = (
            self.pair_receipt_path,
            self.workbook_receipt_path,
            self.plot_path,
            self.pair.producer_receipt_path,
            self.pair.html_path,
            self.pair.workbook_path,
        )
        if len(set(paths)) != len(paths) or not set(paths) <= set(
            self.native.artifact_paths
        ):
            raise ValueError("closed pair receipt inventory disagrees")
        if any(_name(p) != p for p in paths):
            raise ValueError("unsafe receipt paths")
        plans = {e.flag: e for e in self.native.emitters}
        if not {self.pair.html_path, self.pair.producer_receipt_path} <= set(
            plans["emit_capital_risk_report"].artifact_paths
        ):
            raise ValueError("capital-risk producer ownership mismatch")
        if not {
            self.pair.workbook_path,
            self.workbook_receipt_path,
            self.pair_receipt_path,
        } <= set(plans["emit_executive_workbook"].artifact_paths):
            raise ValueError("workbook producer ownership mismatch")
        if (
            plans["emit_capital_risk_report"].planned_status != "run"
            or plans["emit_executive_workbook"].planned_status != "run"
        ):
            raise ValueError("paired emitters must be planned to run")
        return self


class ClosedPairReceipt(_StrictFrozen):
    schema_version: str = CLOSED_PAIR_SCHEMA
    expectation: ClosedPairExpectation
    artifacts: tuple[ArtifactBytes, ...]

    @model_validator(mode="after")
    def _contract(self) -> ClosedPairReceipt:
        if (
            self.schema_version != CLOSED_PAIR_SCHEMA
            or tuple(a.path for a in self.artifacts)
            != self.expectation.native.artifact_paths
        ):
            raise ValueError("closed pair receipt schema or inventory mismatch")
        return self

    def canonical_bytes(self) -> bytes:
        return (
            json.dumps(
                self.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


def _closed_files(root: Path) -> tuple[str, ...]:
    names: list[str] = []

    def fail_walk(error: OSError) -> None:
        raise ArtifactReceiptError("closed inventory cannot be read") from error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail_walk):
        for name in (*dirs, *files):
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise ArtifactReceiptError(
                    "closed inventory contains unsafe filesystem entry"
                )
            if stat.S_ISREG(mode):
                names.append(path.relative_to(root).as_posix())
    return _inventory(names)


CLOSED_NATIVE_SCHEMA = "dutchbay.closed-native-artifact-receipt.v1"


class ClosedNativeReceipt(_StrictFrozen):
    """Distinct opt-in closure claim; legacy listed-file receipts are not upgraded."""

    schema_version: str = CLOSED_NATIVE_SCHEMA
    native: NativeArtifactReceipt

    @model_validator(mode="after")
    def _contract(self) -> ClosedNativeReceipt:
        if self.schema_version != CLOSED_NATIVE_SCHEMA:
            raise ValueError("unsupported closed native receipt schema")
        return self

    def canonical_bytes(self) -> bytes:
        return (
            json.dumps(
                self.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


def capture_closed_native(
    root: Path, expected: ArtifactExpectation
) -> ClosedNativeReceipt:
    """Capture exact file inventory in a fresh, quiescent deterministic root.

    Retain the legacy producer/summary admission, and reject unexpected
    filesystem entries on both sides of capture. No atomic filesystem
    snapshot, authenticated producer, or stochastic cohort claim.
    """
    expected = ArtifactExpectation.model_validate_json(expected.model_dump_json())
    root_fd = _root_fd(root)
    try:
        if _closed_files(root) != expected.artifact_paths:
            raise ArtifactReceiptError(
                "closed native inventory differs from expectation"
            )
        native = capture_receipt(root, expected)
        if _closed_files(root) != expected.artifact_paths:
            raise ArtifactReceiptError("closed native inventory changed during capture")
        reopened = _root_fd(root)
        try:
            if _stat_key(os.fstat(root_fd))[:2] != _stat_key(os.fstat(reopened))[:2]:
                raise ArtifactReceiptError("closed native root was replaced")
        finally:
            os.close(reopened)
        return ClosedNativeReceipt(native=native)
    finally:
        os.close(root_fd)


def verify_closed_native(
    root: Path, raw: bytes, *, trusted_sha256: str, expected: ArtifactExpectation
) -> ClosedNativeReceipt:
    """Verify trusted closure receipt and recheck exact actual file inventory."""
    if not re.fullmatch(_HASH, trusted_sha256) or len(raw) > _MAX_RECEIPT:
        raise ArtifactReceiptError("invalid trusted digest or oversized closed receipt")
    if hashlib.sha256(raw).hexdigest() != trusted_sha256:
        raise ArtifactReceiptError("closed native receipt digest mismatch")
    _json(raw)
    prior = ClosedNativeReceipt.model_validate_json(raw)
    if prior.canonical_bytes() != raw:
        raise ArtifactReceiptError("closed native receipt is not canonical")
    if prior.native.expectation != expected:
        raise ArtifactReceiptError("closed native expectation mismatch")
    actual = capture_closed_native(root, expected)
    if actual != prior:
        raise ArtifactReceiptError("actual closed native artifact bytes differ")
    return actual


PIPELINE_ATTESTATION = "producer_self_attested"


def closed_native_expectation_from_summary(root: Path) -> ArtifactExpectation:
    """Derive the expectation the run itself asserts in its own ``summary.json``.

    This is producer self-attestation (#2170): it binds the run's own planner
    record, emitter outcomes, resolved run identity and invocation hash to the
    exact closed file set. It is not independent caller authority. An
    independent verifier must build its own expectation and call
    :func:`verify_closed_native` with a digest retained through a trusted channel.
    """
    root_fd = _root_fd(root)
    try:
        _, raw, _ = _read_artifact(root_fd, _SUMMARY)
    finally:
        os.close(root_fd)
    if raw is None:
        raise ArtifactReceiptError("summary not captured")
    summary = _json(raw)
    if not isinstance(summary, dict):
        raise ArtifactReceiptError("summary is not a JSON object")
    receipt = summary.get("emitter_receipt")
    planner = summary.get("emitters")
    if (
        not isinstance(receipt, dict)
        or not isinstance(planner, dict)
        or not isinstance(receipt.get("outcomes"), dict)
    ):
        raise ArtifactReceiptError("summary lacks planner record and emitter receipt")
    outcomes = receipt["outcomes"]
    emitters: list[ExpectedEmitter] = []
    declared: list[str] = []
    try:
        for flag in sorted(EMIT_FLAGS):
            plan = planner.get(flag)
            outcome = outcomes.get(flag)
            if not isinstance(plan, dict) or not isinstance(outcome, dict):
                raise ArtifactReceiptError(f"summary lacks emitter record: {flag}")
            raw_paths = outcome.get("artifact_paths")
            if type(raw_paths) is not list:
                raise ArtifactReceiptError(f"invalid emitter output list: {flag}")
            names: list[str] = []
            for path in raw_paths:
                if type(path) is not str or not Path(path).is_absolute():
                    raise ArtifactReceiptError("emitter output path must be absolute")
                try:
                    relative = Path(path).relative_to(root).as_posix()
                except ValueError as exc:
                    raise ArtifactReceiptError(
                        "emitter output outside the run root"
                    ) from exc
                names.append(_name(relative))
            emitters.append(
                ExpectedEmitter.model_validate(
                    {
                        "flag": flag,
                        "planned_status": plan.get("status"),
                        "source": plan.get("source"),
                        "artifact_paths": tuple(sorted(names)),
                    }
                )
            )
            declared.extend(names)
        core = [_SUMMARY, *(name for key, name in _CORE_OUTPUTS if key in summary)]
        return ArtifactExpectation.model_validate(
            {
                "run_identity": _identity(summary.get("run_manifest")),
                "invocation_config_sha256": _emitter_invocation_config_sha256(receipt),
                "artifact_paths": tuple(core + declared),
                "emitters": tuple(emitters),
                # Self-attested like the rest: the cohort the run's receipt names.
                "cohort_content_id": receipt.get("shared_cohort_content_id"),
            }
        )
    except ValidationError as exc:
        raise ArtifactReceiptError(
            "summary cannot express a closed native expectation"
        ) from exc


def write_pipeline_closed_native(
    root: Path, destination: Path
) -> tuple[ClosedNativeReceipt, str]:
    """Capture the run's self-attested closed receipt to a fresh detached file.

    Used by ``run_full_pipeline_v14.py`` when ``native_receipt.path`` is set.
    The destination must be absolute, outside ``root`` and not yet exist.
    Returns the receipt and the SHA-256 of the exact bytes written.
    """
    if not destination.is_absolute():
        raise ArtifactReceiptError("receipt destination must be absolute")
    if destination.resolve().is_relative_to(root.resolve()):
        raise ArtifactReceiptError("receipt must be outside the artifact root")
    closed = capture_closed_native(root, closed_native_expectation_from_summary(root))
    raw = closed.canonical_bytes()
    with destination.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return closed, hashlib.sha256(raw).hexdigest()


def capture_closed_pair(
    root: Path, expected: ClosedPairExpectation
) -> ClosedPairReceipt:
    """Bind a closed, quiescent native output directory to trusted expectations.

    The producer/paired receipts are separately trusted; PDF, CSV, PNG and
    summary are observed byte identities, not recomputed financial semantics.
    Does not provide an atomic multi-file snapshot or producer authentication.
    """
    expected = ClosedPairExpectation.model_validate_json(expected.model_dump_json())
    root_fd = _root_fd(root)
    try:
        if _closed_files(root) != expected.native.artifact_paths:
            raise ArtifactReceiptError(
                "closed directory inventory differs from expectation"
            )
        records: dict[str, ArtifactBytes] = {}
        payloads: dict[str, bytes] = {}
        keys: dict[str, tuple[int, int, int, int, int]] = {}
        retained = {
            _SUMMARY,
            expected.pair_receipt_path,
            expected.workbook_receipt_path,
            expected.pair.producer_receipt_path,
        }
        for name in expected.native.artifact_paths:
            limit = (
                (_MAX_SUMMARY if name == _SUMMARY else _MAX_RECEIPT)
                if name in retained
                else None
            )
            record, raw, key = _read_artifact(root_fd, name, retain_limit=limit)
            if any(key[:2] == old[:2] for old in keys.values()):
                raise ArtifactReceiptError("closed inventory contains duplicate inode")
            records[name] = record
            keys[name] = key
            if raw is not None:
                payloads[name] = raw
        for name, digest in (
            (expected.pair_receipt_path, expected.pair_receipt_sha256),
            (expected.workbook_receipt_path, expected.workbook_receipt_sha256),
            (
                expected.pair.producer_receipt_path,
                expected.pair.producer_receipt_sha256,
            ),
        ):
            if records[name].sha256 != digest:
                raise ArtifactReceiptError(
                    "trusted native producer/pair receipt digest mismatch"
                )
        raw_pair = payloads[expected.pair_receipt_path]
        pair = verify_cohort_pair(
            root,
            raw_pair,
            trusted_sha256=expected.pair_receipt_sha256,
            expected=expected.pair,
        )
        if any(records[a.path] != a for a in pair.artifacts):
            raise ArtifactReceiptError("pair artifacts changed during closed capture")
        producer = _ProducerReceipt.model_validate_json(
            payloads[expected.pair.producer_receipt_path]
        )
        plot = (
            PurePosixPath(expected.pair.html_path).parent
            / f"npv_distribution_{producer.npv_metric}.png"
        ).as_posix()
        if expected.plot_path != plot:
            raise ArtifactReceiptError("capital-risk PNG ownership disagrees")
        side = _json(payloads[expected.workbook_receipt_path])
        if not isinstance(side, dict) or set(side) != {
            "schema_version",
            "resolved_run_identity",
            "cohort_content_id",
            "mc_metadata_sha256",
            "mc_engine_config_hash",
            "mc_seed",
            "effective_trials",
            "requested_trials",
            "risk_config",
            "derived_statistics_sha256",
            "artifact",
            "scope",
        }:
            raise ArtifactReceiptError("invalid validated workbook producer schema")
        if (
            side["schema_version"] != "dutchbay.validated-mc-workbook-producer.v1"
            or side["scope"]
            != "canonical copied tail and IRR coverage; no raw engine or financial reliance qualification"
            or _identity(side["resolved_run_identity"]) != expected.native.run_identity
            or side["cohort_content_id"] != producer.cohort_content_id
            or side["mc_metadata_sha256"] != producer.mc_metadata_sha256
            or side["mc_engine_config_hash"] != producer.mc_engine_config_hash
            or type(side["mc_seed"]) is not int
            or side["mc_seed"] != producer.mc_seed
            or type(side["effective_trials"]) is not int
            or side["effective_trials"] != producer.effective_trials
            or type(side["requested_trials"]) is not int
            or side["requested_trials"] != producer.requested_trials
            or type(side["derived_statistics_sha256"]) is not str
            or not re.fullmatch(_HASH, side["derived_statistics_sha256"])
            or not isinstance(side["risk_config"], dict)
            or type(side["risk_config"].get("min_dscr")) not in {int, float}
            or side["risk_config"]["min_dscr"] != expected.pair.dscr_floor
        ):
            raise ArtifactReceiptError("workbook producer evidence disagrees")
        wb = ArtifactBytes.model_validate(side["artifact"])
        observed = records[expected.pair.workbook_path]
        if (
            wb.path != PurePosixPath(observed.path).name
            or wb.sha256 != observed.sha256
            or wb.size != observed.size
        ):
            raise ArtifactReceiptError("workbook producer bytes disagree")
        if any(
            expected.plot_path in e.artifact_paths
            and e.flag != "emit_capital_risk_report"
            for e in expected.native.emitters
        ):
            raise ArtifactReceiptError("capital-risk PNG assigned to incorrect emitter")
        supplemental = (
            ()
            if expected.plot_path
            in {p for e in expected.native.emitters for p in e.artifact_paths}
            else (expected.plot_path,)
        )
        _check_summary(
            payloads[_SUMMARY],
            root,
            expected.native,
            paired=True,
            supplemental=supplemental,
        )
        summary = _json(payloads[_SUMMARY])
        info = summary.get("mc_artifact_pair")
        expected_info = {
            "cohort_content_id": expected.pair.cohort_content_id,
            "producer_receipt_path": str(root / expected.pair.producer_receipt_path),
            "producer_receipt_sha256": expected.pair.producer_receipt_sha256,
            "workbook_receipt_path": str(root / expected.workbook_receipt_path),
            "workbook_receipt_sha256": expected.workbook_receipt_sha256,
            "workbook_sha256": expected.pair.workbook_sha256,
            "pair_receipt_path": str(root / expected.pair_receipt_path),
            "pair_receipt_sha256": expected.pair_receipt_sha256,
            "scope": "paired MC HTML and workbook only; no financial reliance",
        }
        if info != expected_info:
            raise ArtifactReceiptError("summary pair authority disagrees")
        # Recheck all file identities and the complete directory set after
        # pair and sidecar validation. Not a replacement for filesystem lock.
        for name, key in keys.items():
            fd = _open_at(root_fd, name)
            try:
                if _stat_key(os.fstat(fd)) != key:
                    raise ArtifactReceiptError("closed artifact changed during capture")
            finally:
                os.close(fd)
        if _closed_files(root) != expected.native.artifact_paths:
            raise ArtifactReceiptError("closed directory inventory changed")
        reopened = _root_fd(root)
        try:
            if _stat_key(os.fstat(root_fd))[:2] != _stat_key(os.fstat(reopened))[:2]:
                raise ArtifactReceiptError("closed root changed")
        finally:
            os.close(reopened)
        return ClosedPairReceipt(
            expectation=expected,
            artifacts=tuple(records[n] for n in expected.native.artifact_paths),
        )
    finally:
        os.close(root_fd)


def verify_closed_pair(
    root: Path, raw: bytes, *, trusted_sha256: str, expected: ClosedPairExpectation
) -> ClosedPairReceipt:
    if (
        len(raw) > _MAX_RECEIPT
        or not re.fullmatch(_HASH, trusted_sha256)
        or hashlib.sha256(raw).hexdigest() != trusted_sha256
    ):
        raise ArtifactReceiptError("trusted closed receipt digest mismatch")
    _json(raw)
    prior = ClosedPairReceipt.model_validate_json(raw)
    if prior.canonical_bytes() != raw or prior.expectation != expected:
        raise ArtifactReceiptError("closed receipt expectation or encoding mismatch")
    actual = capture_closed_pair(root, expected)
    if actual != prior:
        raise ArtifactReceiptError("closed native artifact bytes differ from receipt")
    return actual


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "operation",
        choices=(
            "capture",
            "verify",
            "capture-pair",
            "verify-pair",
            "capture-closed-native",
            "verify-closed-native",
            "capture-closed-pair",
            "verify-closed-pair",
        ),
    )
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--expectation", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--trusted-sha256")
    args = parser.parse_args()
    root: Path = args.root
    destination: Path = args.receipt
    if destination.resolve().is_relative_to(root.resolve()):
        parser.error("receipt must be outside the artifact root")
    with args.expectation.open("rb") as stream:
        raw_expectation = stream.read(_MAX_RECEIPT + 1)
    if len(raw_expectation) > _MAX_RECEIPT:
        parser.error("expectation exceeds size limit")
    _json(raw_expectation)
    if args.operation in {"capture-closed-pair", "verify-closed-pair"}:
        closed_expected = ClosedPairExpectation.model_validate_json(raw_expectation)
        if args.operation == "capture-closed-pair":
            if args.trusted_sha256 is not None:
                parser.error("trusted closed digest is for verification only")
            closed = capture_closed_pair(root, closed_expected)
            with destination.open("xb") as stream:
                stream.write(closed.canonical_bytes())
                stream.flush()
                os.fsync(stream.fileno())
        else:
            if args.trusted_sha256 is None:
                parser.error("verify-closed-pair requires independently trusted digest")
            with destination.open("rb") as stream:
                closed_raw = stream.read(_MAX_RECEIPT + 1)
            closed = verify_closed_pair(
                root,
                closed_raw,
                trusted_sha256=args.trusted_sha256,
                expected=closed_expected,
            )
        print(closed.digest())
        return
    if args.operation in {"capture-pair", "verify-pair"}:
        pair_expected = CohortPairExpectation.model_validate_json(raw_expectation)
        if args.operation == "capture-pair":
            if args.trusted_sha256 is not None:
                parser.error("trusted pair digest is for verification only")
            pair = capture_cohort_pair(root, pair_expected)
            with destination.open("xb") as stream:
                stream.write(pair.canonical_bytes())
                stream.flush()
                os.fsync(stream.fileno())
        else:
            if args.trusted_sha256 is None:
                parser.error("verify-pair requires independently trusted SHA-256")
            with destination.open("rb") as stream:
                raw_pair = stream.read(_MAX_RECEIPT + 1)
            pair = verify_cohort_pair(
                root,
                raw_pair,
                trusted_sha256=args.trusted_sha256,
                expected=pair_expected,
            )
        print(pair.digest())
        return
    expected = ArtifactExpectation.model_validate_json(raw_expectation)
    if args.operation in {"capture-closed-native", "verify-closed-native"}:
        if args.operation == "capture-closed-native":
            if args.trusted_sha256 is not None:
                parser.error("trusted closed digest is for verification only")
            native_closed = capture_closed_native(root, expected)
            with destination.open("xb") as stream:
                stream.write(native_closed.canonical_bytes())
                stream.flush()
                os.fsync(stream.fileno())
        else:
            if args.trusted_sha256 is None:
                parser.error(
                    "verify-closed-native requires independently trusted SHA-256"
                )
            with destination.open("rb") as stream:
                closed_native_raw = stream.read(_MAX_RECEIPT + 1)
            native_closed = verify_closed_native(
                root,
                closed_native_raw,
                trusted_sha256=args.trusted_sha256,
                expected=expected,
            )
        print(native_closed.digest())
        return
    if args.operation == "capture":
        if args.trusted_sha256 is not None:
            parser.error("trusted digest is for verification only")
        record = capture_receipt(root, expected)
        # Exclusive creation: never overwrite a prior trusted receipt.
        with destination.open("xb") as stream:
            stream.write(record.canonical_bytes())
            stream.flush()
            os.fsync(stream.fileno())
    else:
        if args.trusted_sha256 is None:
            parser.error("verify requires an independently trusted SHA-256")
        with destination.open("rb") as stream:
            raw_receipt = stream.read(_MAX_RECEIPT + 1)
        record = verify_receipt(
            root,
            raw_receipt,
            trusted_sha256=args.trusted_sha256,
            expected=expected,
        )
    print(record.digest())


if __name__ == "__main__":
    main()
