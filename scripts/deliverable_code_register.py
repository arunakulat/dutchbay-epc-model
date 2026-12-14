"""Read-only native deliverable-to-code crosswalk, with no reliance promotion.

The caller independently retains the receipt, its expectation, the observed base
commit, and the declared deliverable requirements. Git object presence is not
proof of invocation, acceptance, or semantic suitability for a deliverable.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

from analytics.emit_selection import EMIT_FLAGS

if not TYPE_CHECKING and __package__:
    from scripts.ann_b_native_ledger import EMITTER_MODULES
    from scripts.verify_native_artifact_receipt import (
        ArtifactBytes,
        ArtifactExpectation,
        ClosedPairExpectation,
        _name,
        verify_closed_native,
        verify_closed_pair,
    )
else:
    from ann_b_native_ledger import EMITTER_MODULES
    from verify_native_artifact_receipt import (
        ArtifactBytes,
        ArtifactExpectation,
        ClosedPairExpectation,
        _name,
        verify_closed_native,
        verify_closed_pair,
    )

SCHEMA = "dutchbay.native_deliverable_code_register.v1"
_SHA = re.compile(r"[0-9a-f]{40}")
_SOURCE = re.compile(r"[A-Za-z0-9_]+(?:/[A-Za-z0-9_]+)*\.py")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"deliverable code register: {message}")


def _pin(value: str) -> None:
    _require(
        type(value) is str and bool(_SHA.fullmatch(value)), "invalid Git object pin"
    )


@dataclass(frozen=True)
class SourceBinding:
    """Caller-declared exact code object; no implied execution or review."""

    path: str
    commit: str
    blob: str

    def __post_init__(self) -> None:
        _pin(self.commit)
        _pin(self.blob)
        _require(
            type(self.path) is str and bool(_SOURCE.fullmatch(self.path)),
            "invalid Python source path",
        )


@dataclass(frozen=True)
class DeliverableRequirement:
    """Explicit report requirement, not derived from the output under review."""

    deliverable_id: str
    emitter_flag: str
    required_artifacts: tuple[str, ...]
    consumer: SourceBinding | None = None

    def __post_init__(self) -> None:
        _require(
            type(self.deliverable_id) is str
            and bool(_ID.fullmatch(self.deliverable_id)),
            "invalid deliverable id",
        )
        _require(
            type(self.emitter_flag) is str and self.emitter_flag in EMIT_FLAGS,
            "unknown emitter flag",
        )
        _require(
            type(self.required_artifacts) is tuple and bool(self.required_artifacts),
            "nonempty artifact tuple required",
        )
        seen: set[str] = set()
        for path in self.required_artifacts:
            _require(type(path) is str, "invalid required artifact path")
            _name(path)
            key = unicodedata.normalize("NFKC", path).casefold()
            _require(key not in seen, "duplicate or ambiguous required artifact")
            seen.add(key)
        _require(
            self.consumer is None or isinstance(self.consumer, SourceBinding),
            "invalid consumer binding",
        )


class _GitObjects:
    """Read pinned objects only; ignore uncommitted files and replacement refs."""

    def __init__(self, repository: Path) -> None:
        self.repository = repository
        self.commits: set[str] = set()

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "git",
                "--no-replace-objects",
                "--literal-pathspecs",
                "-C",
                str(self.repository),
                *args,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def commit(self, pin: str) -> None:
        _pin(pin)
        if pin not in self.commits:
            r = self._run("cat-file", "-t", pin)
            _require(
                r.returncode == 0 and r.stdout.strip() == "commit",
                "unavailable exact commit",
            )
            self.commits.add(pin)

    def blob(self, commit: str, path: str) -> str | None:
        self.commit(commit)
        _require(bool(_SOURCE.fullmatch(path)), "invalid source path")
        r = self._run("ls-tree", "-z", commit, "--", path)
        _require(r.returncode == 0, "Git tree read failed")
        if not r.stdout:
            return None
        entries = r.stdout.rstrip("\0").split("\0")
        _require(len(entries) == 1, "ambiguous Git tree entry")
        header, name = entries[0].split("\t", 1)
        mode, kind, pin = header.split()
        _require(
            name == path and mode in ("100644", "100755") and kind == "blob",
            "not a regular source blob",
        )
        _pin(pin)
        return pin

    def ancestor(self, commit: str, base: str) -> bool:
        self.commit(commit)
        self.commit(base)
        r = self._run("merge-base", "--is-ancestor", commit, base)
        _require(r.returncode in (0, 1), "Git ancestry check failed")
        return r.returncode == 0


def _consumer(
    objects: _GitObjects, base: str, binding: SourceBinding | None
) -> dict[str, Any]:
    if binding is None:
        return {"availability": "UNMAPPED", "invocation": "NOT_OBSERVED"}
    _require(
        objects.blob(binding.commit, binding.path) == binding.blob,
        "consumer source pin mismatch",
    )
    base_blob = objects.blob(base, binding.path)
    ancestor = objects.ancestor(binding.commit, base)
    if base_blob == binding.blob:
        status = "EXACT_AT_PINNED_BASE"
    elif ancestor:
        status = "ANCESTOR_REVISION_NOT_AT_BASE"
    else:
        status = "NON_ANCESTRAL_REVISION_NOT_AT_BASE"
    return {
        **asdict(binding),
        "base_blob": base_blob,
        "commit_ancestor_of_base": ancestor,
        "availability": status,
        "invocation": "NOT_OBSERVED",
    }


def build_deliverable_code_register(
    repository: Path,
    root: Path,
    raw_receipt: bytes,
    *,
    trusted_receipt_sha256: str,
    expected: ArtifactExpectation,
    base_commit: str,
    requirements: Sequence[DeliverableRequirement],
) -> dict[str, Any]:
    """Project a closed native receipt into a deterministic, held crosswalk.

    Includes every canonical emitter and artifact even when not mapped to a
    declared deliverable. Off/not-run is an emitter disposition, not a module
    applicability finding. Source availability is distinct from runtime evidence.
    The caller's observed base is a pin, not a claim about current remote main.
    """
    native = verify_closed_native(
        root, raw_receipt, trusted_sha256=trusted_receipt_sha256, expected=expected
    ).native
    return _project_register(
        repository,
        native.expectation,
        native.artifacts,
        trusted_receipt_sha256=trusted_receipt_sha256,
        base_commit=base_commit,
        requirements=requirements,
    )


def build_paired_deliverable_code_register(
    repository: Path,
    root: Path,
    raw_receipt: bytes,
    *,
    trusted_receipt_sha256: str,
    expected: ClosedPairExpectation,
    base_commit: str,
    requirements: Sequence[DeliverableRequirement],
) -> dict[str, Any]:
    """Verify the closed MC pair before projecting the shared held register.

    The canonical verifier checks the supplemental plot and rejects assignment
    to another emitter. The plot is credited exactly once, even if the native
    outcome omitted it. This is not a common-execution attestation.
    """
    pair = verify_closed_pair(
        root, raw_receipt, trusted_sha256=trusted_receipt_sha256, expected=expected
    )
    return _project_register(
        repository,
        pair.expectation.native,
        pair.artifacts,
        trusted_receipt_sha256=trusted_receipt_sha256,
        base_commit=base_commit,
        requirements=requirements,
        capital_plot=pair.expectation.plot_path,
    )


def _project_register(
    repository: Path,
    expectation: ArtifactExpectation,
    verified_artifacts: tuple[ArtifactBytes, ...],
    *,
    trusted_receipt_sha256: str,
    base_commit: str,
    requirements: Sequence[DeliverableRequirement],
    capital_plot: str | None = None,
) -> dict[str, Any]:
    reqs = tuple(requirements)
    _require(
        bool(reqs) and all(isinstance(x, DeliverableRequirement) for x in reqs),
        "explicit deliverable requirements required",
    )
    _require(
        len({x.deliverable_id.casefold() for x in reqs}) == len(reqs),
        "duplicate deliverable id",
    )
    _require(
        set(EMITTER_MODULES) == set(EMIT_FLAGS)
        and len(set(EMITTER_MODULES.values())) == len(EMIT_FLAGS),
        "canonical emitter mapping mismatch",
    )
    objects = _GitObjects(repository)
    source_commit = expectation.run_identity.git_sha
    objects.commit(base_commit)
    objects.commit(source_commit)
    artifacts = {a.path: a for a in verified_artifacts}
    owners: dict[str, str] = {}
    emitters: dict[str, dict[str, Any]] = {}
    for emitter in expectation.emitters:
        module = EMITTER_MODULES[emitter.flag]
        path = module.replace(".", "/") + ".py"
        blob = objects.blob(source_commit, path)
        _require(blob is not None, "emitter source unavailable at receipt commit")
        paths = emitter.artifact_paths
        if (
            emitter.flag == "emit_capital_risk_report"
            and capital_plot is not None
            and capital_plot not in paths
        ):
            paths = tuple(sorted((*paths, capital_plot)))
        for artifact_path in paths:
            _require(
                artifact_path in artifacts and artifact_path not in owners,
                "invalid verified artifact ownership",
            )
            owners[artifact_path] = emitter.flag
        emitters[emitter.flag] = {
            "producer_module": module,
            "source_path": path,
            "run_source_blob": blob,
            "base_source_blob": objects.blob(base_commit, path),
            "planner_source": emitter.source,
            "emitter_status": emitter.planned_status,
            "producer_evidence": (
                "VERIFIED_DIRECT_EMITTER_ARTIFACTS"
                if emitter.planned_status == "run"
                else "NOT_OBSERVED"
            ),
            "artifact_paths": list(paths),
            "transitive_execution": "NOT_ESTABLISHED",
        }
    rows: list[dict[str, Any]] = []
    mapped: set[str] = set()
    for req in sorted(reqs, key=lambda x: x.deliverable_id):
        emitter_row = emitters[req.emitter_flag]
        found: list[str] = []
        missing: list[str] = []
        for path in sorted(req.required_artifacts):
            if path not in artifacts:
                missing.append(path)
                continue
            _require(
                owners.get(path) == req.emitter_flag,
                "required artifact belongs to another producer or core",
            )
            found.append(path)
            mapped.add(path)
        status = emitter_row["emitter_status"]
        evidence_status = (
            (
                "VERIFIED_ASSIGNED_ARTIFACTS"
                if not missing
                else "MISSING_REQUIRED_ARTIFACTS"
            )
            if status == "run"
            else "EMITTER_" + status.upper()
        )
        rows.append(
            {
                "deliverable_id": req.deliverable_id,
                "emitter_flag": req.emitter_flag,
                "producer_module": emitter_row["producer_module"],
                "artifact_evidence": evidence_status,
                "verified_artifacts": [
                    {"path": path, "sha256": artifacts[path].sha256} for path in found
                ],
                "missing_required_artifacts": missing,
                "consumer": _consumer(objects, base_commit, req.consumer),
                "semantic_parity": "NOT_ESTABLISHED",
                "finance_eligible": False,
            }
        )
    declared = [asdict(x) for x in sorted(reqs, key=lambda x: x.deliverable_id)]
    return {
        "schema": SCHEMA,
        "receipt_sha256": trusted_receipt_sha256,
        "receipt_family": (
            "closed_pair" if capital_plot is not None else "closed_native"
        ),
        "run_identity": expectation.run_identity.model_dump(mode="json"),
        "invocation_config_sha256": expectation.invocation_config_sha256,
        "cohort_content_id": expectation.cohort_content_id,
        "base_commit": base_commit,
        "requirements_sha256": hashlib.sha256(
            json.dumps(
                declared, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            ).encode()
        ).hexdigest(),
        "emitters": emitters,
        "artifacts": [
            {
                **a.model_dump(mode="json"),
                "emitter_flag": owners.get(a.path),
                "mapped_to_deliverable": a.path in mapped,
            }
            for a in verified_artifacts
        ],
        "deliverables": rows,
        "effective_run_status": "NOT_ESTABLISHED",
        "common_execution_authority": "NOT_ESTABLISHED",
        "finance_eligible": False,
    }
