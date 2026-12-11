"""Root-operated offline smoke launcher, NOT an AI reviewer or merger.

No root installation is performed here. Only an independently reviewed,
root-installed copy may be executed with the system interpreter. No user
command, credentials, provider traffic, mutation or root-side output write.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import selectors
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SYSTEM_PYTHON = "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9"
STATE = Path("/private/var/db/dutchbay/camp-mqm")
ACCOUNTS = {
    "domain": ("campmqmdomain", 600),
    "assurance": ("campmqmassurance", 601),
    "execution": ("campmqmexec", 602),
}


def check(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def sha(value: str) -> str:
    check(re.fullmatch("[0-9a-f]{64}", value) is not None, "Invalid SHA256")
    return value


def root_file(path: Path, expected: str | None = None) -> None:
    """Root-controlled, regular, non-aliased file; reject writable ancestors."""
    check(path.is_absolute() and path.resolve() == path, "Noncanonical path")
    for parent in reversed(path.parents):
        s = parent.lstat()
        check(
            stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022,
            "Unsafe ancestor",
        )
    s = path.lstat()
    check(
        stat.S_ISREG(s.st_mode)
        and s.st_uid == 0
        and not s.st_mode & 0o022
        and s.st_nlink == 1,
        "Unsafe executable",
    )
    if expected is not None:
        check(
            s.st_size <= 1_000_000
            and hashlib.sha256(path.read_bytes()).hexdigest() == sha(expected),
            "Executable hash differs",
        )


def launch_spec(
    role: str, release: Path, pin: str
) -> tuple[list[str], dict[str, str], int]:
    check(role in ACCOUNTS, "Unknown lane")
    account, uid = ACCOUNTS[role]
    home = STATE / account
    args = [
        SYSTEM_PYTHON,
        "-I",
        "-S",
        "-B",
        str(release / "camp_mqm_sealed_probe.py"),
        sha(pin),
    ]
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "USER": account,
        "LOGNAME": account,
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": str(home / "tmp"),
    }
    return args, env, uid


def verify_result(
    raw: bytes, role: str, pin: str, challenge: str, subject: str
) -> dict[str, Any]:
    check(0 < len(raw) <= 4096, "Unexpected worker output size")

    def pairs(rows: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for k, v in rows:
            check(k not in result, "Duplicate result key")
            result[k] = v
        return result

    obj = json.loads(raw, object_pairs_hook=pairs)
    account, uid = ACCOUNTS[role]
    expected = {
        "status": "OFFLINE_PACKET_PROBE",
        "role": role,
        "account": account,
        "uid": uid,
        "gid": uid,
        "packet_sha256": pin,
        "challenge": challenge,
        "subject": subject,
        "technical_review": False,
        "mutation_permitted": False,
    }
    check(
        obj == expected
        and type(obj.get("uid")) is int
        and type(obj.get("gid")) is int
        and obj.get("technical_review") is False
        and obj.get("mutation_permitted") is False,
        "Unexpected worker evidence",
    )
    return expected


def collect_bounded_output(
    process: subprocess.Popen[bytes], *, timeout: float = 20.0, limit: int = 4096
) -> tuple[bytes, bytes, int]:
    """Read both pipes concurrently, with a combined byte and wall-clock cap."""
    streams = (process.stdout, process.stderr)
    chunks = [bytearray(), bytearray()]
    deadline = time.monotonic() + timeout
    try:
        check(0 < limit <= 1_048_576 and 0 < timeout <= 120, "Invalid capture budget")
        check(
            process.stdout is not None and process.stderr is not None,
            "Missing output pipes",
        )
        assert process.stdout is not None and process.stderr is not None
        pipes = (process.stdout, process.stderr)
        with selectors.DefaultSelector() as selector:
            for index, stream in enumerate(pipes):
                selector.register(stream, selectors.EVENT_READ, index)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                check(remaining > 0, "Worker output timeout")
                ready = selector.select(remaining)
                check(bool(ready), "Worker output timeout")
                for key, _ in ready:
                    used = len(chunks[0]) + len(chunks[1])
                    data = os.read(key.fd, min(4096, limit + 1 - used))
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    check(used + len(data) <= limit, "Worker output limit exceeded")
                    chunks[key.data].extend(data)
        remaining = deadline - time.monotonic()
        check(remaining > 0, "Worker exit timeout")
        try:
            code = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Worker exit timeout") from exc
        return bytes(chunks[0]), bytes(chunks[1]), code
    finally:
        for maybe_stream in streams:
            if maybe_stream is not None:
                maybe_stream.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=1)


def launch(
    role: str, subject: str, pin: str, challenge: str, worker_sha: str
) -> dict[str, Any]:
    check(os.getuid() == os.geteuid() == 0, "Root operator required")
    # Python imports have already executed by the time this function runs.
    # Neither a caller-supplied worker digest nor a self-verified manifest
    # authenticates the interpreter/launcher startup. There is deliberately
    # no conditional escape hatch or process-spawn path in this successor.
    # A separately reviewed native pre-exec trust boundary must replace this
    # refusal, with actual owner-controlled qualification.
    raise ValueError("Independent pre-exec runtime closure not qualified")


def main() -> int:
    try:
        check(
            len(sys.argv) == 6,
            "Expected role, subject, packet pin, challenge, worker SHA256",
        )
        print(json.dumps(launch(*sys.argv[1:]), sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        print(
            "REFUSED: offline launcher boundary or worker validation failed",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
