"""Read-only runtime inventory and signed release observation, NOT pre-exec trust.

A controller running inside Python cannot authenticate code that already executed.
This diagnostic can support an independently installed native verifier; it never
qualifies startup, authorizes a launch, or accesses private signing credentials.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

import camp_mqm as core
import camp_mqm_probe_launcher as launcher

RUNTIME = Path(launcher.SYSTEM_PYTHON).parent.parent
STATE = Path("/private/var/db/dutchbay/camp-mqm")
ANCHOR = Path("/private/etc/dutchbay/camp-mqm/allowed_signers")
MAX_NODES = 10_000
MAX_FILE = 64 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024
ACL_TYPE_EXTENDED = 0x100
MACHO = {
    bytes.fromhex(x)
    for x in (
        "feedface",
        "cefaedfe",
        "feedfacf",
        "cffaedfe",
        "cafebabe",
        "bebafeca",
        "cafebabf",
        "bfbafeca",
    )
}
LOAD_COMMANDS = {
    "LC_LOAD_DYLIB",
    "LC_LOAD_WEAK_DYLIB",
    "LC_REEXPORT_DYLIB",
    "LC_LOAD_UPWARD_DYLIB",
    "LC_LAZY_LOAD_DYLIB",
    "LC_LOAD_DYLINKER",
}
PIN_FIELDS = {
    "subject_manifest_sha256",
    "runtime_inventory_sha256",
    "launcher_sha256",
    "worker_sha256",
    "anchor_sha256",
    "pre_exec_verifier_sha256",
    "challenge",
}
NAMESPACE = "dutchbay-camp-mqm-runtime-release-v1"


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def identity(s: os.stat_result) -> tuple[int, ...]:
    return (
        s.st_dev,
        s.st_ino,
        s.st_mode,
        s.st_uid,
        s.st_gid,
        s.st_nlink,
        s.st_size,
        s.st_mtime_ns,
        s.st_ctime_ns,
    )


def acl_status(path: Path, fd: int | None = None) -> str:
    """Darwin extended ACL observation; unknown and present are never accepted."""
    if sys.platform != "darwin":
        return "UNKNOWN"
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
        lib.acl_get_link_np.restype = ctypes.c_void_p
        lib.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.acl_get_fd_np.restype = ctypes.c_void_p
        lib.acl_free.argtypes = [ctypes.c_void_p]
        lib.acl_free.restype = ctypes.c_int
        ctypes.set_errno(0)
        value = (
            lib.acl_get_fd_np(fd, ACL_TYPE_EXTENDED)
            if fd is not None
            else lib.acl_get_link_np(os.fsencode(path), ACL_TYPE_EXTENDED)
        )
        error = ctypes.get_errno()
        if value:
            lib.acl_free(value)
            return "PRESENT"
        # Darwin returns ENOENT for an existing object without an extended ACL.
        # Callers bind the object identity before and after this observation.
        return "ABSENT" if error == errno.ENOENT else "UNKNOWN"
    except (OSError, AttributeError, ValueError):
        return "UNKNOWN"


def scan_node(path: Path, root: Path, owner: int) -> dict[str, Any]:
    before = path.lstat()
    acl = acl_status(path)
    row: dict[str, Any] = {
        "path": path.relative_to(root).as_posix(),
        "uid": before.st_uid,
        "gid": before.st_gid,
        "mode": stat.S_IMODE(before.st_mode),
        "acl": acl,
        "size": before.st_size,
        "links": before.st_nlink,
    }
    require(before.st_uid == owner and acl == "ABSENT", "Owner or ACL not qualified")
    if stat.S_ISLNK(before.st_mode):
        target = path.resolve(strict=True)
        require(target.is_relative_to(root), "Runtime symlink escapes inventory")
        row.update(
            kind="symlink",
            target=os.readlink(path),
            resolved=target.relative_to(root).as_posix(),
        )
    elif stat.S_ISDIR(before.st_mode):
        require(not before.st_mode & 0o022, "Writable runtime directory")
        row.update(kind="directory")
    elif stat.S_ISREG(before.st_mode):
        require(
            not before.st_mode & 0o022
            and before.st_nlink == 1
            and 0 <= before.st_size <= MAX_FILE,
            "Unsealed runtime file",
        )
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            require(identity(os.fstat(fd)) == identity(before), "Runtime file replaced")
            require(acl_status(path, fd) == "ABSENT", "Descriptor ACL not qualified")
            digest = hashlib.sha256()
            count = 0
            magic = b""
            while block := os.read(fd, 65536):
                if count == 0:
                    magic = block[:4]
                count += len(block)
                require(count <= before.st_size, "Runtime file grew")
                digest.update(block)
            require(
                count == before.st_size and identity(os.fstat(fd)) == identity(before),
                "Runtime file drift",
            )
            row.update(kind="file", sha256=digest.hexdigest(), macho=magic in MACHO)
        finally:
            os.close(fd)
    else:
        raise ValueError("Unexpected runtime object type")
    require(identity(path.lstat()) == identity(before), "Runtime object drift")
    return row


def snapshot_tree(root: Path, owner: int = 0) -> list[dict[str, Any]]:
    require(
        root.is_absolute() and root.resolve(strict=True) == root,
        "Noncanonical runtime root",
    )
    rows = [scan_node(root, root, owner)]
    dev = root.lstat().st_dev

    def fail(exc: OSError) -> None:
        raise exc

    total = 0
    for parent, directories, files in os.walk(root, followlinks=False, onerror=fail):
        for name in sorted(directories + files):
            p = Path(parent) / name
            require(p.lstat().st_dev == dev, "Runtime mount boundary")
            row = scan_node(p, root, owner)
            rows.append(row)
            if row["kind"] == "file":
                total += row["size"]
            require(
                len(rows) <= MAX_NODES and total <= MAX_TOTAL,
                "Runtime inventory budget",
            )
    return sorted(rows, key=lambda row: row["path"])


def ancestry(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for parent in (*reversed(path.parents), path):
        try:
            before = parent.lstat()
            acl = acl_status(parent)
            ok = (
                before.st_uid == 0
                and not before.st_mode & 0o022
                and (
                    stat.S_ISREG(before.st_mode)
                    if parent == ANCHOR
                    else stat.S_ISDIR(before.st_mode)
                )
                and acl == "ABSENT"
                and identity(parent.lstat()) == identity(before)
            )
            rows.append(
                {
                    "path": str(parent),
                    "uid": before.st_uid,
                    "gid": before.st_gid,
                    "mode": stat.S_IMODE(before.st_mode),
                    "acl": acl,
                    "root_controlled_observed": ok,
                }
            )
        except OSError:
            rows.append(
                {
                    "path": str(parent),
                    "acl": "UNKNOWN",
                    "root_controlled_observed": False,
                }
            )
    return rows


def command(args: list[str], timeout: float = 20) -> tuple[str, str, int]:
    # Only fixed read-only host diagnostics call this helper.
    with subprocess.Popen(
        args,
        cwd="/",
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        close_fds=True,
    ) as process:
        out, err, code = launcher.collect_bounded_output(
            process, timeout=timeout, limit=1_048_576
        )
    return (
        out.decode("utf-8", errors="strict"),
        err.decode("utf-8", errors="strict"),
        code,
    )


def parse_loads(text: str) -> tuple[list[str], list[str]]:
    current = ""
    pending = False
    loads: set[str] = set()
    rpaths: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("cmd "):
            require(not pending, "Incomplete native load command")
            current = line[4:]
            pending = current in LOAD_COMMANDS or current == "LC_RPATH"
        elif current in LOAD_COMMANDS and line.startswith("name "):
            value = line[5:].split(" (offset ", 1)[0]
            require(
                pending and bool(value) and " (offset " in line,
                "Invalid native load name",
            )
            loads.add(value)
            pending = False
        elif current == "LC_RPATH" and line.startswith("path "):
            value = line[5:].split(" (offset ", 1)[0]
            require(
                pending and bool(value) and " (offset " in line, "Invalid native rpath"
            )
            rpaths.add(value)
            pending = False
    require(not pending, "Incomplete native load command")
    require(bool(loads), "Native linkage unavailable")
    return sorted(loads), sorted(rpaths)


def dependency(
    root: Path, binary: Path, value: str, inventory: set[str], executable: Path
) -> str:
    if (
        value.startswith(("/usr/lib/", "/System/Library/"))
        and ".." not in Path(value).parts
    ):
        return "SYSTEM_PATH_REQUIRES_INDEPENDENT_OS_TRUST"
    prefix = None
    tail = ""
    if value.startswith("@executable_path/"):
        prefix, tail = (
            executable.parent,
            value[len("@executable_path/") :],
        )
    elif value.startswith("@loader_path/"):
        prefix, tail = binary.parent, value[len("@loader_path/") :]
    elif value.startswith("/"):
        prefix, tail = Path("/"), value[1:]
    if prefix is not None:
        try:
            p = (prefix / tail).resolve(strict=True)
            if p.is_relative_to(root) and p.relative_to(root).as_posix() in inventory:
                return "INVENTORIED_RUNTIME_FILE"
        except OSError:
            pass
    return "UNRESOLVED"


def share_observation(text: str, protected: list[Path]) -> dict[str, Any]:
    # Never retain raw share names or paths in the receipt.
    unknown = {"status": "UNKNOWN", "share_count": None, "overlap_count": None}
    # Recognize the actual sharing -l schema conservatively. Empty, partial,
    # unfamiliar or mixed output is unknown, never an affirmative empty census.
    lines = text.strip().splitlines()
    if not lines or lines[0].strip() != "List of Share Points":
        return unknown
    paths: list[str] = []
    names: list[str] = []
    state = "name"
    fields: set[str] = set()
    smb_fields = {"name", "shared", "guest access", "read-only", "sealed"}
    for line in lines[1:]:
        if not line.strip():
            continue
        value = line.strip()
        if state == "name" and line.startswith("name:") and value[5:].strip():
            names.append(value[5:].strip())
            state = "path"
        elif state == "path" and line.startswith("path:") and value[5:].strip():
            # Strip only the output field separator, not literal pathname suffixes.
            literal = line[5:].lstrip(" \t")
            if literal != literal.rstrip(" \t"):
                return unknown
            paths.append(literal)
            state = "smb"
        elif state == "smb" and value == "smb:\t{":
            fields = set()
            state = "fields"
        elif state == "fields" and value == "}" and fields == smb_fields:
            state = "name"
        elif state == "fields" and ":" in value:
            k, v = (part.strip() for part in value.split(":", 1))
            if (
                k not in smb_fields
                or k in fields
                or not v
                or (k != "name" and v not in {"0", "1"})
            ):
                return unknown
            fields.add(k)
        else:
            return unknown
    if (
        state != "name"
        or not paths
        or len(paths) != len(names)
        or len(set(names)) != len(names)
    ):
        return unknown
    try:
        require(all(Path(p).is_absolute() for p in paths), "Nonabsolute share path")
        roots = [Path(p).resolve(strict=True) for p in paths]
        protected_resolved = [p.resolve(strict=True) for p in protected]

        def object_id(path: Path) -> tuple[int, int]:
            st = path.stat()
            return st.st_dev, st.st_ino

        def lineage(path: Path) -> set[tuple[int, int]]:
            return {object_id(part) for part in (path, *path.parents)}

        overlaps = sum(
            any(
                object_id(r) in lineage(p) or object_id(p) in lineage(r)
                for p in protected_resolved
            )
            for r in roots
        )
        return {
            "status": "OBSERVED",
            "share_count": len(roots),
            "overlap_count": overlaps,
        }
    except (OSError, ValueError):
        return {"status": "UNKNOWN", "share_count": None, "overlap_count": None}


def sharing_command_observation(
    stdout: str, stderr: str, code: int, protected: list[Path]
) -> dict[str, Any]:
    if code != 0 or stderr.strip():
        return {"status": "UNKNOWN", "share_count": None, "overlap_count": None}
    return share_observation(stdout, protected)


def anchor_observation() -> dict[str, Any]:
    path = core.owner_trust_anchor()
    require(path == ANCHOR, "Unexpected trust anchor")
    require(
        all(row["root_controlled_observed"] for row in ancestry(path)),
        "Trust anchor custody or ACL not observed",
    )
    row = scan_node(path, path.parent, 0)
    require(row["kind"] == "file", "Anchor not regular")
    return row


def verify_release_attestation(
    packet: Any, expected: Mapping[str, str]
) -> dict[str, Any]:
    """Verify independently supplied pins and owner signature, advisory only."""
    require(
        set(expected) == PIN_FIELDS
        and all(
            isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
            for v in expected.values()
        ),
        "Invalid independent release pins",
    )
    require(
        isinstance(packet, dict) and set(packet) == {"payload", "signature"},
        "Invalid release attestation",
    )
    payload = {"schema": "camp-mqm.runtime-release.v1", **expected}
    require(packet["payload"] == payload, "Independent release pin mismatch")
    require(
        anchor_observation()["sha256"] == expected["anchor_sha256"],
        "Anchor pin differs",
    )
    receipt = core._verify_owner_signature(
        packet["signature"],
        ("CAMP-MQM-RUNTIME-RELEASE-V1: " + core.digest(payload) + "\n").encode("ascii"),
        NAMESPACE,
        expected_anchor_sha256=expected["anchor_sha256"],
    )
    require(
        receipt["anchor_sha256"] == expected["anchor_sha256"],
        "Signature anchor attribution differs",
    )
    return {
        "status": "SIGNED_RELEASE_OBSERVATION_VERIFIED",
        "signature_sha256": receipt["signature_sha256"],
        "anchor_sha256": receipt["anchor_sha256"],
        "subject_manifest_sha256": expected["subject_manifest_sha256"],
        "independent_preexec_qualified": False,
        "launch_permitted": False,
    }


def audit() -> dict[str, Any]:
    require(sys.platform == "darwin", "Darwin audit only")
    first = snapshot_tree(RUNTIME)
    all_files = {r["path"] for r in first if r["kind"] == "file"}
    linkage: list[dict[str, Any]] = []
    for row in first:
        if row.get("macho"):
            binary = RUNTIME / row["path"]
            out, _, code = command(["/usr/bin/otool", "-l", str(binary)])
            require(code == 0, "Native linkage tool refused")
            loads, rpaths = parse_loads(out)
            linkage.append(
                {
                    "path": row["path"],
                    "rpaths": rpaths,
                    "loads": [
                        {
                            "name": item,
                            "resolution": dependency(
                                RUNTIME,
                                binary,
                                item,
                                all_files,
                                (
                                    binary
                                    if "/usr/lib/dyld" in loads
                                    else Path(launcher.SYSTEM_PYTHON)
                                ),
                            ),
                        }
                        for item in loads
                    ],
                }
            )
    require(
        first == snapshot_tree(RUNTIME), "Runtime tree changed during linkage census"
    )
    _, _, sign_code = command(
        [
            "/usr/bin/codesign",
            "--verify",
            "--deep",
            "--strict",
            str(RUNTIME.parent.parent),
        ]
    )
    seal, _, seal_code = command(["/usr/bin/csrutil", "authenticated-root", "status"])
    build, _, build_code = command(["/usr/bin/sw_vers", "-buildVersion"])
    shares, share_err, share_code = command(["/usr/sbin/sharing", "-l"])
    share_report = sharing_command_observation(
        shares, share_err, share_code, [RUNTIME, STATE, ANCHOR]
    )
    custody = {
        str(path): ancestry(path)
        for path in [
            RUNTIME,
            ANCHOR,
            STATE,
            STATE / "campmqmdomain" / "input",
            STATE / "campmqmassurance" / "input",
            STATE / "campmqmexec" / "input",
        ]
    }
    inventory = {
        "root": str(RUNTIME),
        "nodes": first,
        "native_linkage": linkage,
        "dynamic_loads_requiring_os_trust": [
            "/usr/lib/libSystem.B.dylib",
            "/usr/lib/libsandbox.1.dylib",
        ],
        "os_build": build.strip() if build_code == 0 else None,
    }
    return {
        "schema": "camp-mqm.runtime-observation.v1",
        "inventory": inventory,
        "runtime_inventory_sha256": core.digest(inventory),
        "node_count": len(first),
        "native_binary_count": len(linkage),
        "unresolved_native_loads": sum(
            d["resolution"] == "UNRESOLVED" for b in linkage for d in b["loads"]
        ),
        "framework_codesign_observed": sign_code == 0,
        "authenticated_root_observed": seal_code == 0
        and seal.strip() == "Authenticated Root status: enabled",
        "anchor": anchor_observation(),
        "custody": custody,
        "sharing": share_report,
        "external_signature_present": False,
        "dyld_cache_independently_bound": False,
        "independent_preexec_qualified": False,
        "launch_permitted": False,
    }


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2, sort_keys=True))
