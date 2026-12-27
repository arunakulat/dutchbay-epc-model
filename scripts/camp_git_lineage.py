"""Read-only Git lineage evidence for an independently pinned private inventory.

No fetch, checkout, ref mutation, source execution, retirement or adoption.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

Json = dict[str, Any]
MAX_BYTES = 128 * 1024 * 1024
MAX_OCCURRENCES = 20000  # arch01: operational git-log occurrence scan cap
MAX_COMMITS = 4096  # arch01: operational git commit walk limit


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()


def unique(pairs: list[tuple[str, Any]]) -> Json:
    result: Json = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON field")
        result[k] = v
    return result


def obj(raw: bytes) -> Json:
    value = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("JSON object required")
    return value


def canonical(path: Path) -> Path:
    if not path.is_absolute() or path != path.resolve():
        raise ValueError("canonical absolute path required")
    return path


def private_dir(path: Path) -> None:
    s = canonical(path).lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("owner-private directory required")


def read(path: Path, pin: str, *, private: bool = False) -> bytes:
    canonical(path)
    if private:
        private_dir(path.parent)
    if not isinstance(pin, str) or not re.fullmatch(r"[a-f0-9]{64}", pin):
        raise ValueError("explicit SHA256 required")
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        a = os.fstat(stream.fileno())
        if not stat.S_ISREG(a.st_mode) or a.st_size > MAX_BYTES:
            raise ValueError("bounded regular input required")
        if private and (a.st_uid != os.getuid() or a.st_mode & 0o077):
            raise ValueError("private input required")
        raw = stream.read(MAX_BYTES + 1)
        b = os.fstat(stream.fileno())
    if (
        len(raw) != a.st_size
        or (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns)
        != (b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns)
        or digest(raw) != pin
    ):
        raise ValueError("input drift or pin mismatch")
    return raw


def relative(value: str) -> PurePosixPath:
    p = PurePosixPath(value)
    if (
        not value
        or p.is_absolute()
        or ".." in p.parts
        or p.as_posix() != value
        or value == "."
    ):
        raise ValueError("unsafe source path")
    return p


def write(path: Path, raw: bytes) -> None:
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Git:
    """Fixed read-only command vocabulary, exact commit OIDs only."""

    def __init__(self, executable: Path, repository: Path) -> None:
        self.executable = canonical(executable)
        self.repository = canonical(repository)
        if not self.executable.is_file() or not self.repository.is_dir():
            raise ValueError("explicit Git executable and repository required")
        self.env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PROTOCOL_FROM_USER": "0",
            "GIT_ALLOW_PROTOCOL": "",
        }
        if self.run(("rev-parse", "--is-shallow-repository")).strip() != b"false":
            raise ValueError(
                "shallow repository cannot establish complete reachability"
            )
        fmt = self.run(("rev-parse", "--show-object-format")).strip()
        if fmt not in (b"sha1", b"sha256"):
            raise ValueError("unsupported Git object format")
        self.format = fmt.decode()
        self.width = 40 if self.format == "sha1" else 64

    def run(self, args: tuple[str, ...], data: bytes | None = None) -> bytes:
        result = subprocess.run(
            [str(self.executable), "-C", str(self.repository), *args],
            input=data,
            capture_output=True,
            timeout=180,
            env=self.env,
            check=False,
        )
        if result.returncode != 0 or len(result.stdout) > MAX_BYTES:
            raise ValueError("read-only Git command failed or exceeded bound")
        return result.stdout

    def oid(self, value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(
            r"[a-f0-9]{%d}" % self.width, value
        ):
            raise ValueError("full Git object ID required")
        return value

    def commit(self, value: str) -> str:
        oid = self.oid(value)
        if self.run(("cat-file", "-t", oid)).strip() != b"commit":
            raise ValueError("commit object required")
        return oid

    def blob_id(self, raw: bytes) -> str:
        return hashlib.new(
            self.format,
            b"blob " + str(len(raw)).encode() + b"\0" + raw,
            usedforsecurity=False,
        ).hexdigest()

    def reachable(self, commits: list[str], wanted: set[str]) -> set[str]:
        if not commits:
            return set()
        for c in commits:
            self.commit(c)
        raw = self.run(
            ("rev-list", "--objects", "--no-object-names", "--stdin"),
            ("\n".join(commits) + "\n").encode(),
        )
        return {line for line in raw.decode("ascii").splitlines() if line in wanted}

    def verify_blob(self, oid: str, source: bytes) -> bytes:
        self.oid(oid)
        if self.run(("cat-file", "-t", oid)).strip() != b"blob":
            raise ValueError("expected Git blob")
        if self.run(("cat-file", "-s", oid)).strip() != str(len(source)).encode():
            raise ValueError("Git blob size mismatch")
        raw = self.run(("cat-file", "blob", oid))
        if raw != source or self.blob_id(raw) != oid:
            raise ValueError("Git blob byte mismatch")
        return raw


def reconcile(cfg: Json) -> Json:
    inventory = obj(read(Path(cfg["inventory"]), cfg["inventory_sha256"], private=True))
    if (
        inventory.get("schema") != "camp.provenance.inventory.v1"
        or inventory.get("status") != "INVENTORY_ONLY"
    ):
        raise ValueError("pinned provenance inventory required")
    entries = inventory["entries"]
    if (
        not isinstance(entries, list)
        or len(entries) > MAX_OCCURRENCES
        or inventory["occurrences"] != len(entries)
    ):
        raise ValueError("inventory census mismatch")
    roots = {k: canonical(Path(v)) for k, v in cfg["roots"].items()}
    git = Git(Path(cfg["git"]), Path(cfg["repository"]))
    main = git.commit(cfg["main_commit"])
    others = cfg["other_commits"]
    if (
        not isinstance(others, list)
        or len(others) > MAX_COMMITS
        or len(set(others)) != len(others)
        or main in others
    ):
        raise ValueError("distinct pinned secondary commits required")
    for c in others:
        git.oid(c)
    sources: dict[str, bytes] = {}
    occurrence_count: dict[str, int] = {}
    identities = set()
    for e in entries:
        identity = (e["root"], e["path"])
        if identity in identities:
            raise ValueError("duplicate inventory occurrence")
        identities.add(identity)
        if e["disposition"] != "UNRESOLVED":
            continue
        sha = e["sha256"]
        raw = read(roots[e["root"]] / relative(e["path"]), sha)
        if len(raw) != e["bytes"] or (sha in sources and sources[sha] != raw):
            raise ValueError("source identity mismatch")
        sources[sha] = raw
        occurrence_count[sha] = occurrence_count.get(sha, 0) + 1
    oid_map = {git.blob_id(raw): sha for sha, raw in sources.items()}
    if len(oid_map) != len(sources):
        raise ValueError("Git object identity collision")
    primary = git.reachable([main], set(oid_map))
    secondary = git.reachable(others, set(oid_map)) - primary
    found: dict[str, bytes] = {}
    evidence: list[Json] = []
    for oid in sorted(primary | secondary):
        sha = oid_map[oid]
        found[sha] = git.verify_blob(oid, sources[sha])
        evidence.append(
            {
                "sha256": sha,
                "git_oid": oid,
                "reachable_from": "PINNED_MAIN" if oid in primary else "PINNED_OTHER",
                "occurrences": occurrence_count[sha],
            }
        )
    dest = Path(cfg["destination"])
    private_dir(dest.parent)
    canonical(dest)
    if any(
        (p / ".git").exists() or (p / "camp-ops-active-release.json").exists()
        for p in (dest, *dest.parents)
    ):
        raise ValueError("output outside Git and adopted state required")
    dest.mkdir(mode=0o700)
    objects = dest / "objects"
    objects.mkdir(mode=0o700)
    targets: Json = {}
    rules: Json = {}
    for row in evidence:
        sha = row["sha256"]
        path = objects / sha
        write(path, found[sha])
        key = "git-blob-" + row["git_oid"]
        targets[key] = {"path": str(path), "sha256": sha}
        rules[sha] = {
            "disposition": "EXACT_SOURCE",
            "targets": [key],
            "reason": "Exact SHA256 bytes reachable from "
            + row["reachable_from"]
            + " commit set; not current integration or activation.",
        }
    result = {
        "schema": "camp.git.lineage.v1",
        "status": "HISTORICAL_EVIDENCE_ONLY",
        "inventory_sha256": cfg["inventory_sha256"],
        "object_format": git.format,
        "main_commit": main,
        "other_commits": others,
        "evidence": evidence,
        "targets": targets,
        "rules": rules,
        "unresolved": sorted(set(sources) - set(found)),
        "unique_examined": len(sources),
        "main_matches": len(primary),
        "other_matches": len(secondary),
        "retirement_authorized": False,
        "deployment_authorized": False,
    }
    write(dest / "lineage.json", encode(result))
    sync_dir(objects)
    sync_dir(dest)
    sync_dir(dest.parent)
    return result


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--config-sha256", required=True)
    args = parser.parse_args()
    cfg = obj(read(args.config, args.config_sha256, private=True))
    result = reconcile(cfg)
    print(
        encode(
            {
                k: result[k]
                for k in ("status", "unique_examined", "main_matches", "other_matches")
            }
        )
        .decode()
        .strip()
    )


if __name__ == "__main__":
    main()
