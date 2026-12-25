"""Fail-closed verifier for the Tier-A platform qualification pack (#2663).

The pack is a reconciliation record: a YAML manifest that sorts the programme's
open items into engine controls found on ``main``, external gates that nobody has
attested, and deal-level gates, plus a Markdown dossier rendered from it.

Every source file is bound to its bytes at one named commit, not to the moving
checkout, so ordinary commits cannot invalidate the record. Changes since that
commit are reported by :func:`freshness_report` and never fail verification.

Verification needs full history. A shallow clone may lack the named commit, and it can
never settle which commit introduced a control, so the receipt then names what was not
checked and says ``complete: false``. The clone's checkout is used only to compare
files whose bytes still match.

A passing verification shows that the record is internally consistent and matches
the repository. It does not test free text, receipt outcomes or issue states, which
the compiler of the pack declares. It is not attestation, acceptance or release
authority.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from analysis_tools.audit_recovery import (
    AuditRecoveryError,
    _run_git,
    _safe_relative_path,
    _sha256_bytes,
)
from analytics.governance_profile import (
    GovernanceProfileError,
    _read_yaml_mapping,
    _UniqueSafeLoader,
)

HEX40 = r"^[0-9a-f]{40}$"
HEX64 = r"^[0-9a-f]{64}$"

BindingState = Literal[
    "verified_at_subject_commit",
    "verified_from_checkout",
    "incomplete_shallow_history",
]
CheckState = Literal["verified", "not_checked_shallow_history"]


class QualificationPackError(ValueError):
    """The manifest, its bindings or the dossier failed a fail-closed check."""


def _only_false(value: Any) -> Any:
    # Literal[False] alone also accepts 0, because 0 == False.
    if value is not False:
        raise ValueError("must be false")
    return value


LockedFalse = Annotated[Literal[False], BeforeValidator(_only_false)]


class _Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, str_strip_whitespace=True
    )


class PackPolicy(_Strict):
    """Population the manifest must cover; held in ``conf/``, not in the manifest."""

    manifest_path: str
    dossier_path: str
    profile_path: str
    gate_inventory_paths: list[str] = Field(min_length=1)
    programme_hold_gate: str
    required_engine_issues: list[int] = Field(min_length=1)
    required_external_gates: list[str] = Field(min_length=1)
    required_deal_issues: list[int] = Field(min_length=1)
    required_findings: list[str] = Field(min_length=1)
    required_holds: list[str] = Field(min_length=1)
    forbidden_text: list[str] = Field(min_length=1)


class Subject(_Strict):
    """The commit whose bytes every binding refers to."""

    repository: str = Field(min_length=1)
    commit: str = Field(pattern=HEX40)
    tree: str = Field(pattern=HEX40)
    product_version: str = Field(min_length=1)


class AuthorityFlags(_Strict):
    """Authority this pack never grants; each flag can only be ``false``."""

    report_go: LockedFalse
    board_release_ready: LockedFalse
    release_authorized: LockedFalse
    external_certification_granted: LockedFalse
    bankable: LockedFalse
    platform_release_cut: LockedFalse
    issue_closure_authorized: LockedFalse
    hold_lift_authorized: LockedFalse


class Receipt(_Strict):
    """One check that was run, or an explicit statement that it was not."""

    id: str = Field(min_length=1)
    kind: Literal["local_command", "hosted_ci", "not_run"]
    reference: str = Field(min_length=1)
    outcome: Literal["passed", "failed", "not_run"]
    result: str = Field(min_length=1)

    @model_validator(mode="after")
    def _not_run_is_explicit(self) -> Receipt:
        if (self.kind == "not_run") != (self.outcome == "not_run"):
            raise ValueError(f"{self.id}: kind and outcome disagree on not_run")
        if self.outcome == "not_run" and not self.result.startswith("not run - "):
            raise ValueError(f"{self.id}: a check not run must say 'not run - reason'")
        return self


class SourceBinding(_Strict):
    """A repository file and its SHA-256 at the subject commit."""

    path: str
    sha256: str = Field(pattern=HEX64)


class LandingCommit(_Strict):
    """A commit and a line it introduced that the control still rests on.

    Touching a bound file proves little, because a busy file has many unrelated
    commits. The quoted text must be absent before the commit, present after it and
    still present at the subject commit.
    """

    commit: str = Field(pattern=HEX40)
    path: str
    introduced: str = Field(min_length=8)


class EngineControl(_Strict):
    """A software control on ``main``; never evidence that a gate is satisfied."""

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    issues: list[int] = Field(min_length=1)
    status: Literal["verified_on_main", "landed_not_verified"]
    commits: list[LandingCommit] = Field(min_length=1)
    sources: list[SourceBinding] = Field(min_length=1)
    receipts: list[str] = Field(min_length=1)
    establishes: str = Field(min_length=1)
    does_not_establish: str = Field(min_length=1)


class ExternalGate(_Strict):
    """A gate that needs outside attestation; it can only be recorded as open."""

    gate_id: str = Field(min_length=1)
    issue: int | None
    issue_title: str | None
    issue_state: Literal["open", "no_issue"]
    status: Literal["open_external_gate"]
    external_attestation_recorded: LockedFalse
    configured_description: str = Field(min_length=1)
    engine_controls: list[str]
    on_main: str = Field(min_length=1)
    evidence_required: str = Field(min_length=1)
    findings: list[str]


class DealItem(_Strict):
    """A deal-level item and its place, if any, in the project gate profile."""

    issue: int
    issue_title: str = Field(min_length=1)
    issue_state: Literal["open", "closed"]
    status: Literal["open_deal_gate", "closed_issue_gate_still_open"]
    profile_gate_id: str | None
    configured_description: str | None
    evidence_required: str = Field(min_length=1)
    findings: list[str]

    @model_validator(mode="after")
    def _closed_issue_is_visible(self) -> DealItem:
        closed = self.issue_state == "closed"
        if closed != (self.status == "closed_issue_gate_still_open"):
            raise ValueError(f"#{self.issue}: issue state and status disagree")
        if (self.profile_gate_id is None) != (self.configured_description is None):
            raise ValueError(f"#{self.issue}: gate and description must go together")
        if self.profile_gate_id is None and not self.findings:
            raise ValueError(f"#{self.issue}: an unmapped item needs a finding")
        return self


class Finding(_Strict):
    """A discrepancy that is reported here and changed nowhere."""

    id: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    proposed_correction: str = Field(min_length=1)
    disposition: Literal["reported_not_changed"]


class ChecklistItem(_Strict):
    """One sign-off line; the pack can only carry it unticked."""

    id: str = Field(min_length=1)
    party: Literal["owner", "board", "release_writer", "external_reviewer"]
    text: str = Field(min_length=1)
    ticked: LockedFalse


class PackManifest(_Strict):
    """The complete reconciliation record."""

    schema_id: Literal["dutchbay.tier_a_qualification_pack.v1"]
    work_item: int
    directive: str = Field(min_length=1)
    compiled_on: date
    compiled_by: str = Field(min_length=1)
    subject: Subject
    authority: AuthorityFlags
    holds_retained: list[str] = Field(min_length=1)
    limitations: list[str] = Field(min_length=1)
    receipts: list[Receipt] = Field(min_length=1)
    engine_controls: list[EngineControl] = Field(min_length=1)
    external_gates: list[ExternalGate] = Field(min_length=1)
    deal_items: list[DealItem] = Field(min_length=1)
    findings: list[Finding] = Field(min_length=1)
    signoff_checklist: list[ChecklistItem] = Field(min_length=1)

    @model_validator(mode="after")
    def _cross_references(self) -> PackManifest:
        receipts = _unique("receipt", [r.id for r in self.receipts])
        controls = _unique("engine control", [c.id for c in self.engine_controls])
        findings = _unique("finding", [f.id for f in self.findings])
        _unique("external gate", [g.gate_id for g in self.external_gates])
        _unique("deal item", [str(d.issue) for d in self.deal_items])
        _unique("checklist item", [c.id for c in self.signoff_checklist])
        outcomes = {r.id: r.outcome for r in self.receipts}
        digests: dict[str, str] = {}
        for control in self.engine_controls:
            _unique(f"{control.id} commit", [c.commit for c in control.commits])
            paths = _unique(f"{control.id} source", [s.path for s in control.sources])
            _known(control.id, control.receipts, receipts)
            for source in control.sources:
                _safe_relative_path(source.path)
                if digests.setdefault(source.path, source.sha256) != source.sha256:
                    raise ValueError(f"{source.path}: bound to two different digests")
            _known(control.id, [c.path for c in control.commits], paths)
            passed = all(outcomes[r] == "passed" for r in control.receipts)
            if passed != (control.status == "verified_on_main"):
                raise ValueError(
                    f"{control.id}: status {control.status} does not follow from "
                    "its receipts"
                )
        for gate in self.external_gates:
            _known(gate.gate_id, gate.engine_controls, controls)
            _known(gate.gate_id, gate.findings, findings)
            no_issue = gate.issue_state == "no_issue"
            if (gate.issue is None) != no_issue or (
                gate.issue_title is None
            ) != no_issue:
                raise ValueError(f"{gate.gate_id}: issue fields disagree")
        for item in self.deal_items:
            _known(f"#{item.issue}", item.findings, findings)
        return self


@dataclass(frozen=True)
class BindingReport:
    """What was checked against history, and what a shallow clone left unchecked."""

    state: BindingState
    subject_check: CheckState
    lineage_check: CheckState
    verified: dict[str, bytes]
    unverified: tuple[str, ...]

    @property
    def complete(self) -> bool:
        """Whether the subject, every landing commit and every file were checked."""
        return (
            self.subject_check == "verified"
            and self.lineage_check == "verified"
            and not self.unverified
        )


def _unique(label: str, values: list[str]) -> set[str]:
    if len(set(values)) != len(values):
        raise ValueError(f"duplicate {label} id")
    return set(values)


def _known(owner: str, references: Iterable[str], known: set[str]) -> None:
    missing = sorted(set(references) - known)
    if missing:
        raise ValueError(f"{owner}: unknown reference(s) {missing}")


def _parse_yaml(payload: bytes, label: str) -> dict[str, Any]:
    try:
        parsed = yaml.load(payload, Loader=_UniqueSafeLoader)  # nosec B506
    except yaml.YAMLError as exc:
        raise QualificationPackError(f"{label} is invalid YAML") from exc
    if not isinstance(parsed, dict):
        raise QualificationPackError(f"{label} must be a mapping")
    return parsed


def parse_policy(raw: Any) -> PackPolicy:
    """Validate the population policy taken from the Hydra configuration."""
    try:
        policy = PackPolicy.model_validate(raw)
        for path in (
            policy.manifest_path,
            policy.dossier_path,
            policy.profile_path,
            *policy.gate_inventory_paths,
        ):
            _safe_relative_path(path)
    except (ValidationError, AuditRecoveryError) as exc:
        raise QualificationPackError(f"invalid pack policy: {exc}") from exc
    return policy


def load_manifest(repo_root: Path, policy: PackPolicy) -> tuple[PackManifest, str]:
    """Read and validate the manifest; return it with the SHA-256 of its bytes."""
    path = repo_root / policy.manifest_path
    try:
        raw = _read_yaml_mapping(path, label="qualification pack manifest")
        digest = _sha256_bytes(path.read_bytes())
    except (GovernanceProfileError, OSError) as exc:
        raise QualificationPackError(f"cannot read pack manifest: {exc}") from exc
    return parse_manifest(raw, policy), digest


def parse_manifest(raw: Mapping[str, Any], policy: PackPolicy) -> PackManifest:
    """Validate a parsed manifest's schema, population and publication safety."""
    try:
        manifest = PackManifest.model_validate(dict(raw))
    except (ValidationError, AuditRecoveryError) as exc:
        raise QualificationPackError(f"invalid pack manifest: {exc}") from exc
    covered = {i for c in manifest.engine_controls for i in c.issues}
    _require("engine issues", policy.required_engine_issues, covered)
    _require(
        "external gates",
        policy.required_external_gates,
        {g.gate_id for g in manifest.external_gates},
        exact=True,
    )
    _require(
        "deal items",
        policy.required_deal_issues,
        {d.issue for d in manifest.deal_items},
        exact=True,
    )
    _require("findings", policy.required_findings, {f.id for f in manifest.findings})
    _require("holds", policy.required_holds, set(manifest.holds_retained))
    parties = {c.party for c in manifest.signoff_checklist}
    _require("sign-off parties", ["owner", "board"], parties)
    text = manifest.model_dump_json()
    for token in policy.forbidden_text:
        if token in text:
            raise QualificationPackError(f"manifest contains forbidden text {token!r}")
    return manifest


def _require(
    label: str, required: Iterable[Any], actual: Iterable[Any], *, exact: bool = False
) -> None:
    missing = sorted(set(required) - set(actual))
    extra = sorted(set(actual) - set(required)) if exact else []
    if missing or extra:
        raise QualificationPackError(f"{label}: missing {missing}, unexpected {extra}")


def _git(repo_root: Path, *args: str) -> str:
    try:
        return _run_git(repo_root, args, "tier_a_bindings")
    except AuditRecoveryError as exc:
        raise QualificationPackError(str(exc)) from exc


def _blob(repo_root: Path, commit: str, path: str) -> bytes:
    # The shared Git helper strips and decodes output, so exact bytes need this call.
    done = subprocess.run(
        ["git", "cat-file", "blob", f"{commit}:{path}"],
        cwd=repo_root,
        capture_output=True,
        check=False,
        timeout=60,
    )
    if done.returncode:
        raise QualificationPackError(f"{path}: not present at the subject commit")
    return done.stdout


def _has_commit(repo_root: Path, commit: str) -> bool:
    try:
        _git(repo_root, "cat-file", "-e", f"{commit}^{{commit}}")
    except QualificationPackError:
        return False
    return True


def _is_ancestor(repo_root: Path, older: str, newer: str) -> bool:
    try:
        _git(repo_root, "merge-base", "--is-ancestor", older, newer)
    except QualificationPackError:
        return False
    return True


def _bound(manifest: PackManifest) -> dict[str, str]:
    return {s.path: s.sha256 for c in manifest.engine_controls for s in c.sources}


def _checkout_bytes(repo_root: Path, path: str) -> bytes | None:
    target = repo_root / path
    if target.is_symlink() or not target.is_file():
        return None
    return target.read_bytes()


def verify_bindings(manifest: PackManifest, repo_root: Path) -> BindingReport:
    """Check the subject commit, every digest and every landing commit.

    A shallow clone cannot prove ancestry or show what a commit at its boundary
    changed, so landing commits are checked only with full history. The report says
    which checks were left out; the caller must not read those as passed.

    Raises:
        QualificationPackError: A digest, tree or landing commit is wrong, or a full
            clone does not contain the subject commit.
    """
    shallow = _git(repo_root, "rev-parse", "--is-shallow-repository") == "true"
    commit = manifest.subject.commit
    bound = _bound(manifest)
    if shallow and not _has_commit(repo_root, commit):
        verified: dict[str, bytes] = {}
        for path, digest in bound.items():
            payload = _checkout_bytes(repo_root, path)
            if payload is not None and _sha256_bytes(payload) == digest:
                verified[path] = payload
        unverified = tuple(sorted(set(bound) - set(verified)))
        state: BindingState = (
            "incomplete_shallow_history" if unverified else "verified_from_checkout"
        )
        skipped: CheckState = "not_checked_shallow_history"
        return BindingReport(state, skipped, skipped, verified, unverified)

    if not _has_commit(repo_root, commit):
        raise QualificationPackError("subject commit is not in this repository")
    if _git(repo_root, "rev-parse", f"{commit}^{{tree}}") != manifest.subject.tree:
        raise QualificationPackError("subject tree does not match the subject commit")
    verified = {}
    for path, digest in bound.items():
        payload = _blob(repo_root, commit, path)
        if _sha256_bytes(payload) != digest:
            raise QualificationPackError(f"{path}: SHA-256 mismatch at subject commit")
        verified[path] = payload
    lineage: CheckState = "not_checked_shallow_history"
    if not shallow:
        _verify_lineage(manifest, repo_root, verified)
        lineage = "verified"
    return BindingReport(
        "verified_at_subject_commit", "verified", lineage, verified, ()
    )


def _changes(repo_root: Path, commit: str) -> dict[str, str]:
    """Map each path a commit changed to its Git status letter."""
    listing = _git(
        repo_root,
        *("diff-tree", "--root", "--no-commit-id", "--no-renames"),
        *("--name-status", "-r", commit),
    )
    rows = (line.split("\t", 1) for line in listing.splitlines())
    return {path: status for status, path in rows}


def _verify_lineage(
    manifest: PackManifest, repo_root: Path, at_subject: Mapping[str, bytes]
) -> None:
    subject = manifest.subject.commit
    if not _is_ancestor(repo_root, subject, "HEAD"):
        raise QualificationPackError("subject commit is not an ancestor of HEAD")
    for control in manifest.engine_controls:
        touched: set[str] = set()
        for landing in control.commits:
            commit, path = landing.commit, landing.path
            if not _is_ancestor(repo_root, commit, subject):
                raise QualificationPackError(
                    f"{control.id}: {commit} is not in the subject's history"
                )
            changes = _changes(repo_root, commit)
            touched |= set(changes)
            text = landing.introduced.encode()
            introduced = (
                changes.get(path) in ("A", "M")
                and text in _blob(repo_root, commit, path)
                and (
                    changes[path] == "A"
                    or text not in _blob(repo_root, f"{commit}^", path)
                )
            )
            if not introduced:
                raise QualificationPackError(
                    f"{control.id}: {commit} did not introduce the quoted text in {path}"
                )
            if text not in at_subject[path]:
                raise QualificationPackError(
                    f"{control.id}: text from {commit} is gone from {path} at the subject"
                )
        orphans = sorted({s.path for s in control.sources} - touched)
        if orphans:
            raise QualificationPackError(
                f"{control.id}: no listed commit changed {orphans}"
            )


def verify_gate_mapping(
    manifest: PackManifest, policy: PackPolicy, verified: Mapping[str, bytes]
) -> bool:
    """Check gate IDs and quoted descriptions against the configuration as bound.

    Returns:
        ``False`` when a shallow clone could not supply the configuration bytes, so
        the mapping was not checked; ``True`` when it was checked and holds.
    """
    needed = [policy.profile_path, *policy.gate_inventory_paths]
    unbound = sorted(set(needed) - set(_bound(manifest)))
    if unbound:
        raise QualificationPackError(f"gate configuration is not bound: {unbound}")
    if any(path not in verified for path in needed):
        return False
    descriptions: dict[str, str] = {}
    for path in policy.gate_inventory_paths:
        for gate in _parse_yaml(verified[path], path)["gates"]:
            descriptions[gate["gate_id"]] = gate["description"]
    profile = _parse_yaml(verified[policy.profile_path], policy.profile_path)
    site = set(profile["site_specific_gate_ids"])
    platform = set(profile["platform_gate_ids"]) - {policy.programme_hold_gate}

    for item in manifest.deal_items:
        expected = f"#{item.issue}" if f"#{item.issue}" in site else None
        if item.profile_gate_id != expected:
            raise QualificationPackError(
                f"#{item.issue}: profile gate is {expected}, not {item.profile_gate_id}"
            )
        if expected and item.configured_description != descriptions[expected]:
            raise QualificationPackError(f"{expected}: description is misquoted")
    _require(
        "site gates without a deal item",
        site,
        {d.profile_gate_id for d in manifest.deal_items if d.profile_gate_id},
    )
    gates = {g.gate_id: g.configured_description for g in manifest.external_gates}
    _require("platform gates without an external gate", platform, gates)
    for gate_id, quoted in gates.items():
        if descriptions.get(gate_id) != quoted:
            raise QualificationPackError(f"{gate_id}: description is misquoted")
    return True


def write_dossier(repo_root: Path, policy: PackPolicy, text: str) -> None:
    """Write the dossier, refusing to follow a symbolic link out of its place."""
    target = repo_root / policy.dossier_path
    if target.resolve() != repo_root.resolve() / policy.dossier_path:
        raise QualificationPackError("dossier path goes through a symbolic link")
    target.write_text(text, encoding="utf-8")


def verify_dossier(
    manifest: PackManifest, digest: str, repo_root: Path, policy: PackPolicy
) -> None:
    """Refuse a dossier that is not exactly what the manifest renders to."""
    payload = _checkout_bytes(repo_root, policy.dossier_path)
    if payload != render_dossier(manifest, digest).encode("utf-8"):
        raise QualificationPackError(
            "dossier does not match the manifest; run mode=render"
        )


def verify_pack(repo_root: Path, policy: PackPolicy) -> dict[str, Any]:
    """Run every check and return a JSON-ready receipt."""
    manifest, digest = load_manifest(repo_root, policy)
    report = verify_bindings(manifest, repo_root)
    mapped = verify_gate_mapping(manifest, policy, report.verified)
    verify_dossier(manifest, digest, repo_root, policy)
    return {
        "pack": manifest.schema_id,
        "manifest_sha256": digest,
        "subject_commit": manifest.subject.commit,
        "binding_state": report.state,
        "subject_check": report.subject_check,
        "lineage_check": report.lineage_check,
        "bound_files": len(_bound(manifest)),
        "unverified_files": list(report.unverified),
        "gate_mapping_checked": mapped,
        "engine_controls": len(manifest.engine_controls),
        "external_gates_open": len(manifest.external_gates),
        "deal_items_open": len(manifest.deal_items),
        "findings": len(manifest.findings),
        "release_authorized": manifest.authority.release_authorized,
        "complete": mapped and report.complete,
    }


def freshness_report(repo_root: Path, policy: PackPolicy) -> dict[str, Any]:
    """List bound files whose checkout bytes differ from the subject commit's."""
    manifest, _ = load_manifest(repo_root, policy)
    changed: list[str] = []
    absent: list[str] = []
    for path, digest in sorted(_bound(manifest).items()):
        payload = _checkout_bytes(repo_root, path)
        if payload is None:
            absent.append(path)
        elif _sha256_bytes(payload) != digest:
            changed.append(path)
    return {
        "subject_commit": manifest.subject.commit,
        "changed_since_subject": changed,
        "absent_from_checkout": absent,
        "current": not changed and not absent,
    }


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _table(header: list[str], rows: Iterable[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return [*lines, ""]


def _refs(values: Iterable[str]) -> str:
    return ", ".join(values) or "none"


def render_dossier(manifest: PackManifest, manifest_sha256: str) -> str:
    """Render the Markdown dossier; the result depends only on the manifest."""
    m = manifest
    out = [
        "# Tier-A platform qualification reconciliation dossier",
        "",
        "Generated from the repository root by",
        "`python -m scripts.tier_a_qualification_pack mode=render`. Do not edit; change the",
        "manifest and render again.",
        "",
        "**This is a reconciliation record, not a qualification, attestation or release.**",
        "Every authority flag below is false, and every external and deal gate is open.",
        "",
        *_table(
            ["Field", "Value"],
            [
                ["Work item", f"#{m.work_item}"],
                ["Owner directive", m.directive],
                ["Compiled", f"{m.compiled_on.isoformat()} by {m.compiled_by}"],
                ["Subject commit", f"`{m.subject.commit}`"],
                ["Subject tree", f"`{m.subject.tree}`"],
                ["Product version at subject", m.subject.product_version],
                ["Manifest SHA-256", f"`{manifest_sha256}`"],
                ["Holds retained", _refs(m.holds_retained)],
            ],
        ),
        "## Authority",
        "",
        *_table(
            ["Flag", "Value"],
            [[k, str(v).lower()] for k, v in m.authority.model_dump().items()],
        ),
        "## Limitations",
        "",
        *[f"- {_cell(text)}" for text in m.limitations],
        "",
        "## A. Engine-level controls",
        "",
        "`verified_on_main` means every receipt listed for the control passed. It says the",
        "software passed its own checks, not that the gate it serves is satisfied.",
        "",
        *_table(
            ["ID", "Control", "Issues", "Status", "Receipts"],
            [
                [
                    c.id,
                    c.title,
                    _refs(f"#{i}" for i in c.issues),
                    f"`{c.status}`",
                    _refs(c.receipts),
                ]
                for c in m.engine_controls
            ],
        ),
    ]
    for c in m.engine_controls:
        out += [
            f"### {c.id}: {c.title}",
            "",
            f"- Establishes: {_cell(c.establishes)}",
            f"- Does not establish: {_cell(c.does_not_establish)}",
            "",
            *_table(
                ["Commit on `main`", "Text it introduced", "File"],
                [
                    [f"`{k.commit}`", f"`{k.introduced}`", f"`{k.path}`"]
                    for k in c.commits
                ],
            ),
            *_table(
                ["Source at the subject commit", "SHA-256"],
                [[f"`{s.path}`", f"`{s.sha256}`"] for s in c.sources],
            ),
        ]
    out += [
        "## B. External gates",
        "",
        "No outside attestation is recorded on `main` for any of these.",
        "",
    ]
    for g in m.external_gates:
        title = f"#{g.issue} {g.issue_title}" if g.issue else "none"
        out += [
            f"### {g.gate_id}: `{g.status}`",
            "",
            f"- Issue and state: {_cell(title)} ({g.issue_state})",
            f"- Description in the gate configuration: {_cell(g.configured_description)}",
            f"- On `main` now: {_cell(g.on_main)}",
            f"- Evidence required: {_cell(g.evidence_required)}",
            f"- Related engine controls: {_refs(g.engine_controls)}",
            f"- Findings: {_refs(g.findings)}",
            "",
        ]
    out += [
        "## C. Deal-level items",
        "",
        *_table(
            [
                "Issue",
                "Title",
                "Status",
                "Profile gate",
                "Configured description",
                "Evidence required",
                "Findings",
            ],
            [
                [
                    f"#{d.issue}",
                    d.issue_title,
                    f"`{d.status}`",
                    d.profile_gate_id or "not in the profile",
                    d.configured_description or "none",
                    d.evidence_required,
                    _refs(d.findings),
                ]
                for d in m.deal_items
            ],
        ),
        "## Findings",
        "",
        "Reported for a separate change. Nothing named here was edited.",
        "",
    ]
    for f in m.findings:
        out += [
            f"### {f.id}: {f.subject}",
            "",
            _cell(f.statement),
            "",
            f"Proposed correction: {_cell(f.proposed_correction)}",
            "",
        ]
    out += [
        "## Receipts",
        "",
        *_table(
            ["ID", "Kind", "Command or source", "Outcome", "Result"],
            [
                [r.id, r.kind, f"`{r.reference}`", r.outcome, r.result]
                for r in m.receipts
            ],
        ),
        "## Sign-off checklist for a separate v16.0.0 release-cut pull request",
        "",
        "Every line is unticked. This pack cannot carry a ticked line; signatures belong",
        "in the release-cut pull request.",
        "",
    ]
    for party in dict.fromkeys(c.party for c in m.signoff_checklist):
        out += [f"### {party.replace('_', ' ').capitalize()}", ""]
        out += [
            f"- [ ] **{c.id}** {_cell(c.text)}"
            for c in m.signoff_checklist
            if c.party == party
        ]
        out.append("")
    out += [
        "### Signatures",
        "",
        *_table(
            ["Party", "Name", "Decision", "Date", "Reference"],
            [
                [party, "", "", "", ""]
                for party in ("Owner", "Board", "External reviewer", "Release writer")
            ],
        ),
    ]
    return "\n".join(out).rstrip("\n") + "\n"
