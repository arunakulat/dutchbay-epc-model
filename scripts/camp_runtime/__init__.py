"""Generate a non-adopted CAMP runtime candidate from canonical source.

The source templates preserve the flat-file ABI of the independently adopted
controller. Materialization is explicit and offline; it does not establish
runtime authority, install a service, or read any operational database.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

SOURCE = Path(__file__).resolve().parent / "templates"
PREDECESSOR_MANIFEST = (
    "858d7ca64f50f1060ca549cc42909e88ecc78de9255b2934eff0bdeafffac514"
)
PREDECESSOR = {
    "camp_ops_entry.py": "6a7ebb3fd18649474805eb9914bd361a9c8700762ff34d7b8771ee43921e718b",
    "camp_cycle.py": "f75678903397b19d9dd605365c4f9653d9894eb3bc46d68f96c55cbb48b7e5da",
    "camp_scan.py": "b40e480ae1e2d7a7465d081f78a1684a5fc2cace28c67181a13edb85f314b27c",
    "camp_acceptance.py": "68955066821de45675271c6871da2452b01d8a9cd94140960ff5575198d9b225",
    "camp_matrix.py": "cc35969598d0e29e0510922296db0f38399363150b8905b9a753a0cf25b7e282",
    "camp_history_work.py": "f9be357a265b69761a19ac17cfa30acdf20631f2556bc4433f885a80c2f8214f",
    "steward_delta.py": "1b5a8ce56b419ec632cb280872c81c269f48b529400e89159c7a8d6d0ca4d926",
    "test_batch100.py": "a52076b01bf8427cad2971b79a8aca2b3ec9eaf887a4d2205b05496c8a15cc94",
    "test_camp_cycle.py": "7cdeb85d08e4213ed1061a1125f16e06d07339597ef846b9b9a17fc9c88a292b",
    "test_camp_ops_entry.py": "4d5aee123ba66b407375be14f28d0d38446b7910f912ecce2c356b78b51d2f5c",
    "test_camp_ops_regression.py": "262a84cddf6dc0d075e187128d1c16ef1028b85e4ad25d72c6e8d72745b21813",
}
UTILITIES = (
    "camp_scan.py",
    "camp_acceptance.py",
    "camp_matrix.py",
    "camp_history_work.py",
    "steward_delta.py",
)
IDS = (
    "master_tracker",
    "role_c_tracker",
    "coordination_tracker",
    "restricted_tracker",
    "heartbeat_publisher",
    "intake_comment",
    "plan_comment",
    "wave_comment",
    "scoped_authority_comment",
)
NAMES = ("owner", "public_repo", "restricted_repo")
PATHS = ("journal", "dispatch")
TOKEN = re.compile(r"@\{([A-Z_]+)\}@")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def checked_path(value: Any) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("explicit absolute path required")
    p = Path(value)
    if not p.is_absolute() or ".." in p.parts or p != p.resolve():
        raise ValueError("absolute canonical non-symlink path required")
    return p


def scenario(config: dict[str, Any], destination: Path) -> dict[str, str]:
    """Closed scenario schema; IDs and repository slugs cannot inject Python."""
    if set(config) != set(IDS + NAMES + PATHS + ("public_successor_trackers",)):
        raise ValueError("scenario fields missing or unexpected")
    result: dict[str, str] = {"ROOT_LITERAL": repr(str(destination))}
    for key in IDS:
        value = config[key]
        if type(value) is not int or not 1 <= value <= 2**63 - 1:
            raise ValueError("positive integer scenario identity required")
        result[key.upper()] = str(value)
    if len({config[key] for key in IDS[:4]}) != 4:
        raise ValueError("tracker identities must be distinct")
    successors = config["public_successor_trackers"]
    if not isinstance(successors, list) or any(
        type(value) is not int or not 1 <= value <= 2**63 - 1 for value in successors
    ):
        raise ValueError("explicit list of positive integer public successors required")
    original = tuple(config[key] for key in IDS[:3])
    all_public = (*original, *successors)
    if (
        len(set(all_public)) != len(all_public)
        or config["restricted_tracker"] in all_public
    ):
        raise ValueError(
            "public tracker lineage must be distinct and exclude restricted tracker"
        )
    result["PUBLIC_JOURNAL_TRACKERS_LITERAL"] = repr(tuple(sorted(all_public)))
    for key in NAMES:
        value = config[key]
        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", value
        ):
            raise ValueError("invalid repository slug")
        result[key.upper()] = value
    if config["public_repo"].casefold() == config["restricted_repo"].casefold():
        raise ValueError("public and restricted repositories must differ")
    for key in PATHS:
        p = checked_path(config[key])
        result[key.upper() + "_LITERAL"] = repr(str(p))
    if config["journal"] == config["dispatch"]:
        raise ValueError("journal and dispatch paths must differ")
    return result


def _render(template: bytes, values: dict[str, str], name: str) -> bytes:
    text = template.decode("utf-8")

    def substitute(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise ValueError("unknown source substitution: " + key)
        return values[key]

    text = TOKEN.sub(substitute, text)
    if "@{" in text:
        raise ValueError("unresolved or injected source substitution")
    compile(text, name, "exec")
    return text.encode("utf-8")


def _write(path: Path, data: bytes) -> None:
    # New, private files only. Never overwrite an existing runtime/adoption.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _candidate(
    config: dict[str, Any], root: Path
) -> tuple[dict[str, bytes], dict[str, Any]]:
    values = scenario(config, root)
    raw = {name: (SOURCE / (name + ".txt")).read_bytes() for name in PREDECESSOR}
    rendered = {}
    # Compute pins from the exact scenario-specific utility bytes first.
    for name in UTILITIES:
        rendered[name] = _render(raw[name], values, name)
        values["PIN_" + Path(name).stem.upper()] = digest(rendered[name])
    for name in PREDECESSOR:
        if name not in rendered:
            rendered[name] = _render(raw[name], values, name)
    manifest = {
        "schema": "camp.runtime.candidate.v1",
        "status": "CANDIDATE_NOT_ADOPTED",
        "predecessor_manifest_sha256": PREDECESSOR_MANIFEST,
        "predecessor_source_sha256": PREDECESSOR,
        "template_sha256": {name: digest(data) for name, data in raw.items()},
        "files": {name: digest(data) for name, data in rendered.items()},
        "scenario_sha256": digest(
            json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
        ),
    }
    return rendered, manifest


def materialize(config: dict[str, Any], destination: Path) -> dict[str, Any]:
    """Produce a candidate, not an active release, in a new owner-only directory."""
    root = checked_path(str(destination))
    if root.exists() or root.is_symlink():
        raise ValueError("destination already exists")
    parent = root.parent
    if (
        not parent.is_dir()
        or parent.stat().st_uid != os.getuid()
        or parent.stat().st_mode & 0o077
    ):
        raise ValueError("destination parent must be an existing private directory")
    for ancestor in (root, *root.parents):
        if (ancestor / ".git").exists():
            raise ValueError("generated runtime must remain outside Git")
        if (ancestor / "camp-ops-active-release.json").exists():
            raise ValueError("destination must not be inside an adopted runtime")
    rendered, manifest = _candidate(config, root)
    # Validate all renderings before touching disk. Exclusive mkdir refuses an
    # intervening claimant. A write failure leaves only an unadopted partial
    # candidate; do not delete or retry over it.
    root.mkdir(mode=0o700)
    for name, data in rendered.items():
        _write(root / name, data)
    _write(
        root / "candidate-manifest.json",
        (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(),
    )
    fd = os.open(root, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return manifest


def verify_candidate(config: dict[str, Any], destination: Path) -> dict[str, Any]:
    """Check exact candidate bytes against canonical sources and private config.

    This is read-only candidate verification, not review or adoption. Extra
    files, including any active pointer, are refused.
    """
    root = checked_path(str(destination))
    if (
        not root.is_dir()
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise ValueError("private candidate directory required")
    rendered, expected = _candidate(config, root)
    if {p.name for p in root.iterdir()} != {*rendered, "candidate-manifest.json"}:
        raise ValueError("candidate file census mismatch")
    for name, data in rendered.items():
        p = root / name
        if (
            p.is_symlink()
            or not p.is_file()
            or p.stat().st_mode & 0o077
            or p.read_bytes() != data
        ):
            raise ValueError("candidate byte or custody mismatch: " + name)
    p = root / "candidate-manifest.json"
    if (
        p.is_symlink()
        or not p.is_file()
        or p.stat().st_mode & 0o077
        or json.loads(p.read_bytes()) != expected
    ):
        raise ValueError("candidate manifest mismatch")
    return expected
