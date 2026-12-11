"""Fixed offline packet probe; not a provider or arbitrary-command launcher.

Run only as a provisioned non-admin worker from a separately installed,
root-owned, hash-verified release. No model call, no GitHub access, no output
file writes. A root-side collector may record bounded stdout after checking
process identity and exit. This does not itself enforce network isolation.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

STATE = Path("/private/var/db/dutchbay/camp-mqm")
LANES = {
    600: ("domain", "campmqmdomain"),
    601: ("assurance", "campmqmassurance"),
    602: ("execution", "campmqmexec"),
}
MAX_PACKET = 1_000_000


def check(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def exact_json(raw: bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        d = {}
        for k, v in items:
            check(k not in d, "Duplicate key")
            d[k] = v
        return d

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)


CREDENTIAL_NAMES = frozenset(
    {
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "SSH_AUTH_SOCK",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    }
)
WORKER_ENV = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "__CF_USER_TEXT_ENCODING",
    }
)


NATIVE_GROUP_CAPACITY = 128


def decode_kernel_groups(count: int, buffer: list[int]) -> list[int]:
    # A full buffer is ambiguous: never treat it as a complete group list.
    check(
        0 <= count < len(buffer) == NATIVE_GROUP_CAPACITY,
        "Native group query incomplete",
    )
    groups = buffer[:count]
    check(len(set(groups)) == len(groups), "Duplicate native groups")
    return groups


def native_kernel_groups() -> list[int]:
    """Darwin legacy getgroups reads the bounded kernel credential list.

    Python's macOS getgroups may instead expose account-directory membership.
    This query is not proof of ACL, remote sharing or all IPC isolation.
    """
    check(sys.platform == "darwin", "Native Darwin group query required")
    check(
        0 < os.sysconf("SC_NGROUPS_MAX") < NATIVE_GROUP_CAPACITY,
        "Native group capacity not established",
    )
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        query = lib.getgroups
        query.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)]
        query.restype = ctypes.c_int
        buffer = (ctypes.c_uint32 * NATIVE_GROUP_CAPACITY)()
        count = query(NATIVE_GROUP_CAPACITY, buffer)
    except (AttributeError, OSError) as exc:
        raise ValueError("Native group query unavailable") from exc
    return decode_kernel_groups(count, list(buffer))


def primary_only(uid: int, groups: list[int]) -> bool:
    return groups == [] or groups == [uid]


def read_profile(path: Path) -> str:
    """Deny default after trusted runtime startup; allow only packet data.
    Metadata is not confidential under this bounded offline profile.
    """
    check(
        path.is_absolute()
        and ".." not in path.parts
        and path.as_posix().isascii()
        and not any(ord(c) < 32 for c in str(path)),
        "Unsafe sandbox path",
    )
    return (
        "(version 1) (deny default) (allow file-read-metadata) (allow file-read-data (literal "
        + json.dumps(str(path))
        + "))"
    )


def enter_read_boundary(path: Path) -> None:
    """One-way Seatbelt confinement. If unavailable, refuse before packet read."""
    check(sys.platform == "darwin", "macOS sandbox required")
    lib = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    lib.sandbox_init.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_char_p),
    ]
    lib.sandbox_init.restype = ctypes.c_int
    lib.sandbox_free_error.argtypes = [ctypes.c_char_p]
    lib.sandbox_free_error.restype = None
    error = ctypes.c_char_p()
    rc = lib.sandbox_init(read_profile(path).encode("ascii"), 0, ctypes.byref(error))
    if error.value is not None:
        lib.sandbox_free_error(error)
    check(rc == 0, "Post-startup sandbox refused")


def sealed_read(path: Path, uid: int) -> bytes:
    """Require root-owned input file and non-writable root-owned ancestors."""
    check(path.is_absolute(), "Absolute path required")
    for parent in reversed(path.parents):
        s = parent.lstat()
        check(
            stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022,
            "Unsealed ancestor",
        )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        check(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == 0
            and before.st_gid == uid
            and stat.S_IMODE(before.st_mode) == 0o440
            and before.st_nlink == 1
            and 0 < before.st_size <= MAX_PACKET,
            "Unsealed packet",
        )
        with os.fdopen(fd, "rb", closefd=False) as f:
            raw = f.read(MAX_PACKET + 1)
        after = os.fstat(fd)

        def identity(s: os.stat_result) -> tuple[int, ...]:
            return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

        check(
            len(raw) == before.st_size
            and identity(before) == identity(after) == identity(path.lstat()),
            "Packet drift",
        )
        return raw
    finally:
        os.close(fd)


class PacketPinMismatch(ValueError):
    """The sealed packet was read and its digest actually differed."""


def probe(
    raw: bytes, expected: str, uid: int, gid: int, groups: list[int]
) -> dict[str, Any]:
    check(
        uid in LANES and gid == uid and uid != 0 and primary_only(uid, groups),
        "Unexpected worker identity or supplementary groups",
    )
    role, account = LANES[uid]
    if hashlib.sha256(raw).hexdigest() != expected:
        raise PacketPinMismatch("Packet pin differs")
    p = exact_json(raw)
    check(
        isinstance(p, dict) and set(p) == {"schema", "role", "challenge", "subject"},
        "Malformed probe packet",
    )
    check(
        p["schema"] == "camp-mqm.offline-probe.v1" and p["role"] == role, "Wrong lane"
    )
    for k in ("challenge", "subject"):
        v = p[k]
        check(
            isinstance(v, str)
            and len(v) == 64
            and all(c in "0123456789abcdef" for c in v),
            "Malformed probe binding",
        )
    return {
        "status": "OFFLINE_PACKET_PROBE",
        "role": role,
        "account": account,
        "uid": uid,
        "gid": gid,
        "packet_sha256": expected,
        "challenge": p["challenge"],
        "subject": p["subject"],
        "technical_review": False,
        "mutation_permitted": False,
    }


def run_packet(path: Path, pin: str) -> dict[str, Any]:
    """Shared actual worker operation; the CLI selects only its fixed lane path."""
    uid = os.getuid()
    check(
        uid in LANES and os.geteuid() == uid and os.getegid() == uid,
        "Wrong process identity",
    )
    check(os.getgid() == uid, "Wrong real group")
    groups = native_kernel_groups()
    check(primary_only(uid, groups), "Unexpected supplementary groups")
    check(
        set(os.environ) <= WORKER_ENV and not CREDENTIAL_NAMES.intersection(os.environ),
        "Unexpected worker environment",
    )
    enter_read_boundary(path)
    return probe(sealed_read(path, uid), pin, uid, os.getgid(), groups)


def main() -> int:
    try:
        check(len(sys.argv) == 2, "Supply only independently pinned packet SHA256")
        uid = os.getuid()
        check(uid in LANES, "Wrong process identity")
        path = STATE / LANES[uid][1] / "input" / "offline-probe.json"
        print(json.dumps(run_packet(path, sys.argv[1]), sort_keys=True))
        return 0
    except PacketPinMismatch:
        print("REFUSED: sealed packet digest mismatch", file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError):
        print("REFUSED: offline packet or worker boundary invalid", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
