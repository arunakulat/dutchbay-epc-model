"""Source-only provenance and offline rollback evidence, never deployment authority."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import plistlib
import re
import stat
import sys
from pathlib import Path, PurePosixPath
from typing import Any

Json = dict[str, Any]
MAX_FILE = 128 * 1024 * 1024
MAX_FILES = 20000  # arch01: operational file-tree scan cap
SOURCE_SUFFIX = (".py", ".sh", ".c", ".plist", ".py.txt", ".c.txt")
SKIP_DIRS = frozenset(
    (".git", "__pycache__", ".venv", ".mypy_cache", ".pytest_cache", ".ruff_cache")
)
DISPOSITIONS = frozenset(
    ("EXACT_SOURCE", "MAPPED_SUCCESSOR", "ARCHIVE_ONLY", "UNRESOLVED")
)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode()


def unique(pairs: list[tuple[str, Any]]) -> Json:
    result: Json = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def obj(raw: bytes) -> Json:
    result = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError("JSON object required")
    return result


def canonical(path: Path) -> Path:
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("canonical absolute path required")
    return path


def private_dir(path: Path) -> None:
    canonical(path)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("owner-private directory required")


def read(path: Path, pin: str | None = None, *, private: bool = False) -> bytes:
    canonical(path)
    if private:
        private_dir(path.parent)
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE:
            raise ValueError("bounded regular file required")
        if private and (before.st_uid != os.getuid() or before.st_mode & 0o077):
            raise ValueError("private file required")
        raw = stream.read(MAX_FILE + 1)
        after = os.fstat(stream.fileno())
    if len(raw) != before.st_size or (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("source changed during read")
    if pin is not None and digest(raw) != pin:
        raise ValueError("source pin mismatch")
    return raw


def relative(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("relative path required")
    p = PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts or p.as_posix() != value or value == ".":
        raise ValueError("unsafe relative path")
    return p


def token(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", value
    ):
        raise ValueError("invalid inventory token")
    return value


def write(path: Path, raw: bytes) -> None:
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fresh(path: Path) -> None:
    private_dir(path.parent)
    canonical(path)
    if any(
        (p / ".git").exists() or (p / "camp-ops-active-release.json").exists()
        for p in (path, *path.parents)
    ):
        raise ValueError("output must be outside Git and adopted runtime")
    path.mkdir(mode=0o700)


def python_dependencies(raw: bytes) -> Json:
    """Static hints only: never import or execute observed predecessor source."""
    try:
        tree = ast.parse(raw)
    except (SyntaxError, UnicodeError):
        return {
            "parse": "FAILED",
            "imports": [],
            "relative_imports": [],
            "absolute_literals": [],
            "dynamic": [],
        }
    imports: set[str] = set()
    rel: set[str] = set()
    paths: set[str] = set()
    dynamic: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imports.update(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                rel.add("." * n.level + (n.module or ""))
            elif n.module:
                imports.add(n.module)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            if n.value.startswith(
                ("/Users/", "/Volumes/", "/private/", "/opt/", "/usr/", "/bin/", "~/")
            ):
                # Only the category, not the host path or arbitrary literal.
                paths.add(n.value.split("/", 2)[1] or "home")
        elif isinstance(n, ast.Call):
            func = n.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr if isinstance(func, ast.Attribute) else ""
            )
            if name in (
                "home",
                "expanduser",
                "getenv",
                "import_module",
                "__import__",
                "eval",
                "exec",
                "run",
                "Popen",
                "check_output",
                "system",
            ):
                dynamic.add(name)
    return {
        "parse": "OK",
        "imports": sorted(imports),
        "relative_imports": sorted(rel),
        "external_or_local_imports": sorted(
            x for x in imports if x.split(".")[0] not in sys.stdlib_module_names
        ),
        "absolute_literals": sorted(paths),
        "dynamic": sorted(dynamic),
    }


def scan_root(
    root: Path, include: list[str] | None = None
) -> tuple[dict[str, bytes], list[str]]:
    canonical(root)
    if not root.is_dir():
        raise ValueError("source root missing")
    files: dict[str, bytes] = {}
    skipped: list[str] = []
    if include is not None:
        if (
            not isinstance(include, list)
            or not include
            or len(set(include)) != len(include)
            or len(include) > MAX_FILES
        ):
            raise ValueError("invalid explicit source selection")
        for name in include:
            selected = relative(name)
            if not name.endswith(SOURCE_SUFFIX):
                raise ValueError("non-source selection")
            files[name] = read(root / selected)
        return files, skipped

    def walk_error(exc: OSError) -> None:
        raise exc

    for folder, dirs, names in os.walk(root, followlinks=False, onerror=walk_error):
        base = Path(folder)
        for name in list(dirs):
            p = base / name
            if name in SKIP_DIRS or p.is_symlink():
                skipped.append(p.relative_to(root).as_posix())
                dirs.remove(name)
        for name in sorted(names):
            p = base / name
            if not name.endswith(SOURCE_SUFFIX):
                continue
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                skipped.append(rel)
                continue
            if len(files) >= MAX_FILES:
                raise ValueError("source census exceeds bound")
            files[rel] = read(p)
    return files, sorted(skipped)


def inventory(config: Json) -> Json:
    """Every observed source occurrence is classified by exact digest, never basename."""
    roots = config["roots"]
    targets = config["targets"]
    rules = config["rules"]
    if (
        not isinstance(roots, list)
        or not roots
        or not isinstance(targets, dict)
        or not isinstance(rules, dict)
    ):
        raise ValueError("invalid inventory configuration")
    target_paths: dict[str, tuple[Path, str]] = {}
    for key, item in targets.items():
        token(key)
        path = Path(item["path"])
        pin = item["sha256"]
        read(path, pin)
        target_paths[key] = (path, pin)
    for sha, rule in rules.items():
        if (
            not re.fullmatch(r"[0-9a-f]{64}", sha)
            or rule["disposition"] not in DISPOSITIONS
            or not isinstance(rule["reason"], str)
            or len(rule["reason"].strip()) < 15
        ):
            raise ValueError("invalid provenance rule")
        keys = rule.get("targets", [])
        if (
            not isinstance(keys, list)
            or len(set(keys)) != len(keys)
            or any(k not in target_paths for k in keys)
        ):
            raise ValueError("unverified target")
        if rule["disposition"] in ("EXACT_SOURCE", "MAPPED_SUCCESSOR") and not keys:
            raise ValueError("source mapping needs pinned target")
        if rule["disposition"] == "EXACT_SOURCE" and any(
            target_paths[k][1] != sha for k in keys
        ):
            raise ValueError("claimed exact mapping differs")
    entries: list[Json] = []
    seen_names: set[str] = set()
    seen_roots: list[Path] = []
    exclusions: dict[str, list[str]] = {}
    seen_hashes: set[str] = set()
    for spec in roots:
        name = token(spec["name"])
        root = canonical(Path(spec["path"]))
        scope = spec["scope"]
        if (
            scope not in ("ACTIVE", "ARCHIVE")
            or name in seen_names
            or any(
                root == p or p in root.parents or root in p.parents for p in seen_roots
            )
        ):
            raise ValueError("duplicate/overlapping source roots")
        seen_names.add(name)
        seen_roots.append(root)
        files, skipped = scan_root(root, spec.get("include"))
        required_paths = spec.get("required_paths", {})
        if not isinstance(required_paths, dict) or any(
            rel not in files or digest(files[rel]) != pin
            for rel, pin in required_paths.items()
        ):
            raise ValueError("required source occurrence missing or drifted")
        active_paths = spec.get("active_paths", [])
        if not isinstance(active_paths, list) or not set(active_paths) <= set(files):
            raise ValueError("active source occurrence missing")
        exclusions[name] = skipped
        for rel, raw in sorted(files.items()):
            sha = digest(raw)
            seen_hashes.add(sha)
            rule = rules.get(sha)
            if rule is None:
                rule = {
                    "disposition": "UNRESOLVED",
                    "targets": [],
                    "reason": "No exact source digest mapping supplied.",
                }
            hints = python_dependencies(raw) if rel.endswith((".py", ".py.txt")) else {}
            entries.append(
                {
                    "root": name,
                    "scope": "ACTIVE" if rel in active_paths else scope,
                    "path": rel,
                    "sha256": sha,
                    "bytes": len(raw),
                    "disposition": rule["disposition"],
                    "targets": rule.get("targets", []),
                    "reason": rule["reason"],
                    "dependencies": hints,
                }
            )
            if len(entries) > MAX_FILES:
                raise ValueError("total source census exceeds bound")
    # Prevent a declared active asset from disappearing silently.
    required = config.get("required_sha256", [])
    if (
        not isinstance(required, list)
        or len(set(required)) != len(required)
        or not set(required) <= seen_hashes
    ):
        raise ValueError("required predecessor source missing")
    # Re-read exact canonical targets after the observed source census.
    for path, pin in target_paths.values():
        read(path, pin)
    counts = {
        d: sum(e["disposition"] == d for e in entries) for d in sorted(DISPOSITIONS)
    }
    return {
        "schema": "camp.provenance.inventory.v1",
        "status": "INVENTORY_ONLY",
        "occurrences": len(entries),
        "unique_sha256": len(seen_hashes),
        "counts": counts,
        "unresolved_active": sum(
            e["scope"] == "ACTIVE"
            and e["disposition"] in ("UNRESOLVED", "ARCHIVE_ONLY")
            for e in entries
        ),
        "unresolved_archive": sum(
            e["scope"] == "ARCHIVE" and e["disposition"] == "UNRESOLVED"
            for e in entries
        ),
        "excluded_paths": exclusions,
        "root_selection": {
            s["name"]: s.get("include", "ALL_RECOGNIZED_SUFFIXES") for s in roots
        },
        "entries": entries,
        "retirement_authorized": False,
        "deployment_authorized": False,
        "dynamic_dependency_completeness": False,
    }


def launch_parity(old: bytes, proposed: bytes) -> Json:
    """Compare service scheduling and activation controls, not command equivalence."""
    a, b = plistlib.loads(old), plistlib.loads(proposed)
    defaults: Json = {
        "Disabled": False,
        "RunAtLoad": False,
        "KeepAlive": False,
        "StartInterval": None,
        "StartCalendarInterval": None,
        "ThrottleInterval": None,
        "ExitTimeOut": None,
        "ProcessType": None,
    }
    if (
        not isinstance(a, dict)
        or not isinstance(b, dict)
        or not a.get("Label")
        or a["Label"] != b.get("Label")
    ):
        raise ValueError("launch label mismatch")
    differences = [
        k for k, default in defaults.items() if a.get(k, default) != b.get(k, default)
    ]
    return {
        "label": a["Label"],
        "control_parity": not differences,
        "changed_controls": differences,
        "arguments_equal": a.get("ProgramArguments") == b.get("ProgramArguments"),
        "working_directory_equal": a.get("WorkingDirectory")
        == b.get("WorkingDirectory"),
        "runtime_equivalence_certified": False,
        "activation_authorized": False,
    }


def rollback_bundle(inputs: list[Json], destination: Path) -> Json:
    """Rehearse rollback by exact detached copies; no active pointer or executable output."""
    if not inputs or len(inputs) > MAX_FILES:
        raise ValueError("bounded rollback inputs required")
    objects: dict[str, bytes] = {}
    evidence: list[Json] = []
    names: set[str] = set()
    for item in inputs:
        name = token(item["name"])
        if name in names:
            raise ValueError("duplicate rollback input")
        names.add(name)
        raw = read(Path(item["path"]), item["sha256"])
        sha = digest(raw)
        objects[sha] = raw
        evidence.append({"name": name, "sha256": sha, "bytes": len(raw)})
    fresh(destination)
    data_dir = destination / "objects"
    data_dir.mkdir(mode=0o700)
    for sha, raw in objects.items():
        write(data_dir / sha, raw)
    for item in inputs:
        read(Path(item["path"]), item["sha256"])
    receipt = {
        "schema": "camp.provenance.rollback.v1",
        "status": "DETACHED_ROLLBACK_BYTES_VERIFIED",
        "inputs": evidence,
        "object_count": len(objects),
        "activation_authorized": False,
        "state_rollback_authorized": False,
        "ack_replay": False,
    }
    write(destination / "rollback-receipt.json", encode(receipt))
    sync_dir(data_dir)
    sync_dir(destination)
    sync_dir(destination.parent)
    return receipt


def verify_rollback(destination: Path, expected: str) -> Json:
    private_dir(destination)
    rec = obj(read(destination / "rollback-receipt.json", expected, private=True))
    if (
        rec.get("schema") != "camp.provenance.rollback.v1"
        or rec.get("status") != "DETACHED_ROLLBACK_BYTES_VERIFIED"
        or rec.get("activation_authorized") is not False
        or rec.get("state_rollback_authorized") is not False
        or rec.get("ack_replay") is not False
    ):
        raise ValueError("invalid rollback receipt")
    if {p.name for p in destination.iterdir()} != {"objects", "rollback-receipt.json"}:
        raise ValueError("rollback bundle census mismatch")
    directory = destination / "objects"
    private_dir(directory)
    hashes = set()
    names = set()
    for item in rec["inputs"]:
        name, sha = token(item["name"]), item["sha256"]
        if name in names or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("invalid rollback object identity")
        names.add(name)
        hashes.add(sha)
        raw = read(directory / sha, sha, private=True)
        if len(raw) != item["bytes"] or (directory / sha).stat().st_mode & 0o111:
            raise ValueError("rollback object drift or executable")
    if (
        len(hashes) != rec["object_count"]
        or {p.name for p in directory.iterdir()} != hashes
    ):
        raise ValueError("rollback object census mismatch")
    return rec
