#!/usr/bin/env python3
"""CAMP-MQM: guarded queue monitor and exact-object, rebase-only solo merge executor.

The monitor is read-only toward GitHub and runs outside the controller lock. A
coordinator must independently qualify each approval packet; the controller is
not a semantic reviewer. Execution is enabled only by a verifiable local
activation receipt whose reviewer evidence is parsed, whose release manifest
covers every executable dependency, and whose owner approval is a locally verified signature over the activation digest.
Every external repository write is
gated on live authentication of the pinned owner authority receipt.
No automatic approval, no squash, no protected-runtime mutation.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import ctypes
import datetime as dt
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import stat
import struct
import subprocess
import sys
import time
import types
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
LOCAL = Path(__file__).resolve().parent
PROTECTED_VENV = Path(sys.prefix)
PYTHON = PROTECTED_VENV / "bin/python"
GIT = "/usr/bin/git"
GH = "/opt/homebrew/bin/gh"

# --------------------------------------------------------------------------- pinned gate
# The review-pair gate is vendored byte-for-byte from ROOT scripts/ci/check_pr_review_pair.py
# (blob below, at ROOT main 6528c0b7) and executed only from bytes whose digest is pinned
# here, so a later change to the mutable ROOT checkout cannot change the controller's gate.
REVIEW_PAIR_FILE = "camp_mqm_review_pair.py"
REVIEW_PAIR_SHA256 = "db031089d91329c3e2f8c1f1058fdd2cccd7c3256dfb7e50ff43667f573d3e59"
REVIEW_PAIR_UPSTREAM_BLOB = "84c7f9360220cc03cf9deade63814615277febeb"
# Canonical TRAIN-01 KPI block extracted from main's steward SKILL.md (6528c0b7). A changed
# block is a changed executable dependency and requires requalification.
KPI_BLOCK_SHA256 = "b971723504e832f346cb1519f56db0367623f891202db48e5311b9816dec2c9b"

#: Every file of the frozen release; activation must cover exactly this set.
MANIFEST_FILES = (
    "OPERATIONS.md",
    "camp_mqm.py",
    "camp_mqm_ops.py",
    REVIEW_PAIR_FILE,
    "conftest.py",
    "test_camp_mqm.py",
    "test_camp_mqm_gates.py",
    "test_camp_mqm_ops.py",
    "camp_mqm_evidence.py",
    "test_camp_mqm_evidence.py",
    "camp_mqm_boundary.py",
    "camp_mqm_sealed_probe.py",
    "test_camp_mqm_boundary.py",
    "camp_mqm_probe_launcher.py",
    "camp_mqm_broker.py",
    "test_camp_mqm_broker.py",
    "camp_mqm_native_probe.c",
    "camp_mqm_runtime_audit.py",
    "test_camp_mqm_runtime_audit.py",
    "owner_uid_qualification_v3.py",
    "test_owner_uid_qualification_v3.py",
)
EXECUTABLE_FILES = (
    "camp_mqm.py",
    "camp_mqm_ops.py",
    REVIEW_PAIR_FILE,
    "camp_mqm_evidence.py",
    "camp_mqm_boundary.py",
    "camp_mqm_broker.py",
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_blob(data: bytes) -> str:
    """Return the Git blob ID of ``data`` (``git hash-object --stdin``)."""
    return hashlib.sha1(
        b"blob %d\0" % len(data) + data, usedforsecurity=False
    ).hexdigest()


def _pyc_shadow(path: Path) -> bool:
    try:
        return Path(importlib.util.cache_from_source(str(path))).exists()
    except (NotImplementedError, ValueError):
        return False


#: Digest of the bytes each controller module was loaded from, captured at import time.
_LOADED: dict[str, str] = {"camp_mqm.py": _sha256_file(Path(__file__))}
_PYC_SHADOWS: set[str] = {"camp_mqm.py"} if _pyc_shadow(Path(__file__)) else set()


def register_loaded(name: str, path: Path) -> None:
    """Record the digest of a sibling controller module as it is imported."""
    if path.resolve().parent != LOCAL:
        raise ImportError(f"{name} loaded outside the frozen release directory {LOCAL}")
    _LOADED[name] = _sha256_file(path)
    if _pyc_shadow(path):
        _PYC_SHADOWS.add(name)


def _load_pinned_gate() -> types.ModuleType:
    path = LOCAL / REVIEW_PAIR_FILE
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != REVIEW_PAIR_SHA256:
        raise ImportError(
            f"{REVIEW_PAIR_FILE} does not match the pinned review-pair gate digest"
        )
    module = types.ModuleType("camp_mqm_review_pair")
    module.__file__ = str(path)
    sys.modules["camp_mqm_review_pair"] = module
    exec(
        compile(data, str(path), "exec", dont_inherit=True), module.__dict__
    )  # noqa: S102
    _LOADED[REVIEW_PAIR_FILE] = REVIEW_PAIR_SHA256
    return module


_GATE = _load_pinned_gate()
declared_class = _GATE.declared_class
evaluate = _GATE.evaluate
parse_record = _GATE.parse_record

# --------------------------------------------------------------------------- identities
EPC = "arunakulat/dutchbay-epc-model"
RAG = "arunakulat/DutchBay_RAG"
SHA = re.compile(r"[0-9a-f]{40}")
SHA64 = re.compile(r"[0-9a-f]{64}")
DEFAULT_STATE = Path.home() / ".local/state/dutchbay/camp-mqm"
ACCEPTING = frozenset({"ACCEPT", "APPROVE", "PASS"})
TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
R18_SUBJECT = re.compile(
    r"(?:feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(?:\([^()\r\n]+\))?!?: \S[^\r\n]*"
)

# Pinned owner authority receipt (verified live, read-only, on 2026-12-04; see evidence).
# Its body states "Rebase merge only", which is why the executor never squashes.
AUTH = "https://github.com/arunakulat/dutchbay-epc-model/issues/1713#issuecomment-7403874191"
AUTH_COMMENT_ID = 7403874191
AUTH_ISSUE_URL = f"https://api.github.com/repos/{EPC}/issues/1713"
AUTH_LOGIN = "arunakulat"
AUTH_USER_ID = 160489
AUTH_ASSOCIATION = "OWNER"
AUTH_CREATED_AT = "2026-12-04T06:47:24Z"
AUTH_BODY_SHA256 = "e29dac8975aaf882b0d2f682a3f8ad7451a378d8f08f7283596aaa24ddf87f7a"
# The trust anchor is provisioned by the owner outside controller write custody.
# No controller command creates it, generates an owner key, or signs activation.
OWNER_SIGNERS = Path("/private/etc/dutchbay/camp-mqm/allowed_signers")
OWNER_PRINCIPAL = "camp-mqm-owner"
OWNER_NAMESPACE = "dutchbay-camp-mqm-activation-v3"
ACTION_NAMESPACE = "dutchbay-camp-mqm-owner-action-v1"
MAX_ACTIVATION_TTL = dt.timedelta(days=7)

APPROVAL_SCHEMA = "camp-mqm.approval.v2"
ACTIVATION_SCHEMA = "camp-mqm.local-activation.v3"
MAX_APPROVAL_TTL = dt.timedelta(minutes=60)
CLOCK_SKEW = dt.timedelta(minutes=2)
MAX_JSON_BYTES = 1_000_000
MAX_EVIDENCE_BYTES = 2_000_000


class Blocked(RuntimeError):
    """Evidence missing or a policy gate not satisfied."""


#: Exceptions every CLI converts into a recorded, fail-closed BLOCKED exit.
FAIL_CLOSED = (
    Blocked,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    subprocess.SubprocessError,
)


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise Blocked(reason)


def text(value: Any, reason: str) -> str:
    """Return ``value`` if it is a non-empty string, else block."""
    if not isinstance(value, str) or not value:
        raise Blocked(reason)
    return value


def mapping(value: Any, reason: str) -> dict[str, Any]:
    """Return ``value`` if it is a JSON object, else block."""
    if not isinstance(value, dict):
        raise Blocked(reason)
    return value


def items(value: Any, reason: str) -> list[Any]:
    """Return ``value`` if it is a JSON array, else block."""
    if not isinstance(value, list):
        raise Blocked(reason)
    return value


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def exact_int(value: Any, name: str) -> int:
    """Return ``value`` if it is a positive JSON integer (``true`` is not PR #1)."""
    require(type(value) is int and value > 0, f"{name} must be a positive integer")
    return int(value)


def timestamp(value: Any, name: str) -> dt.datetime:
    require(isinstance(value, str) and len(value) <= 64, f"{name} must be a string")
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise Blocked(f"{name} is not an ISO-8601 timestamp") from exc
    require(parsed.utcoffset() is not None, f"{name} has no timezone")
    return parsed


def bounded_window(packet: Mapping[str, Any]) -> None:
    """Require a short, explicit approval lifetime (D-05)."""
    issued = timestamp(packet.get("issued_at"), "issued_at")
    expires = timestamp(packet.get("expires_at"), "expires_at")
    current = dt.datetime.now(dt.timezone.utc)
    require(issued <= current + CLOCK_SKEW, "Approval issued in the future")
    require(expires > issued, "Approval expires before it is issued")
    require(expires - issued <= MAX_APPROVAL_TTL, "Approval lifetime exceeds bound")
    require(current < expires, "Approval expired")


# --------------------------------------------------------------------------- subprocess
GIT_CONFIG = (
    ("core.commitGraph", "false"),
    ("advice.graftFileDeprecated", "false"),
    ("core.hooksPath", "/dev/null"),
    ("core.fsmonitor", "false"),
    ("core.autocrlf", "false"),
    ("core.safecrlf", "false"),
    ("apply.whitespace", "nowarn"),
    ("diff.noprefix", "false"),
    ("commit.gpgSign", "false"),
    ("i18n.commitEncoding", "UTF-8"),
    ("color.ui", "never"),
)
_DROPPED_GH = frozenset(
    {"GH_HOST", "GH_REPO", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_DEBUG"}
)


def controlled_env() -> dict[str, str]:
    """Environment without inherited Git overrides, with hooks and replacements off."""
    env = {
        key: val
        for key, val in os.environ.items()
        if not key.startswith("GIT_") and key not in _DROPPED_GH
    }
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_GRAFT_FILE="/dev/null",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GH_PROMPT_DISABLED="1",
        GH_NO_UPDATE_NOTIFIER="1",
        GIT_CONFIG_COUNT=str(len(GIT_CONFIG)),
    )
    for index, (key, value) in enumerate(GIT_CONFIG):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def _argv(args: tuple[str, ...]) -> list[str]:
    require(bool(args), "Empty command")
    return [{"git": GIT, "gh": GH}.get(args[0], args[0]), *args[1:]]


def command_status(
    *args: str, timeout: int = 120, stdin: bytes | None = None
) -> tuple[int, bytes]:
    result = subprocess.run(
        _argv(args),
        cwd=ROOT,
        env=controlled_env(),
        input=stdin,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return result.returncode, result.stdout


def command_bytes(*args: str, timeout: int = 120, stdin: bytes | None = None) -> bytes:
    """Run without a shell and return stdout bytes unchanged (no newline translation)."""
    result = subprocess.run(
        _argv(args),
        cwd=ROOT,
        env=controlled_env(),
        input=stdin,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    detail = result.stderr[:300].decode("utf-8", "replace").strip()
    require(
        result.returncode == 0,
        f"{args[0]} {args[1] if len(args) > 1 else ''} exit {result.returncode}: {detail}",
    )
    return result.stdout


def command(*args: str, timeout: int = 120) -> str:
    """Run a command and decode stdout strictly as UTF-8 without translating CRLF."""
    return command_bytes(*args, timeout=timeout).decode("utf-8")


def api(repo: str, suffix: str, paged: bool = False) -> Any:
    flags = ("--paginate", "--slurp") if paged else ()
    value = json.loads(
        command("gh", "api", "-X", "GET", f"repos/{repo}/{suffix}", *flags)
    )
    if paged:
        require(
            isinstance(value, list) and all(isinstance(p, list) for p in value),
            "Unexpected paginated GitHub response",
        )
        return [row for page in value for row in page]
    return value


def remote_main() -> str:
    result = command(
        "git", "ls-remote", "--exit-code", "origin", "refs/heads/main"
    ).split()
    require(
        len(result) == 2
        and result[1] == "refs/heads/main"
        and SHA.fullmatch(result[0]) is not None,
        "Ambiguous origin/main",
    )
    return result[0]


# --------------------------------------------------------------------------- journal
@contextmanager
def owned_directory(path: Path, *, create: bool = False) -> Iterator[int]:
    """Open an absolute directory chain without following symlinks.

    Root-owned sticky shared ancestors (such as macOS temporary storage) are
    allowed; the final directory must belong to this UID and not be writable by
    group/other. This does not isolate a hostile process of the same UID.
    """
    require(
        path.is_absolute() and ".." not in path.parts, "Unsafe state directory path"
    )
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for index, component in enumerate(path.parts[1:], 1):
            last = index == len(path.parts) - 1
            if create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                else:
                    os.fsync(fd)
            child = os.open(
                component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            shared_sticky = (
                not last and info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            )
            require(
                info.st_uid in ({os.getuid()} if last else {0, os.getuid()})
                and (not (info.st_mode & 0o022) or shared_sticky),
                "Unsafe state directory ownership or permissions",
            )
        require(path != Path("/"), "Root cannot be a state directory")
        yield fd
    finally:
        os.close(fd)


def local_name(name: str) -> None:
    require(
        bool(name)
        and name not in {".", ".."}
        and "/" not in name
        and "\x00" not in name,
        "Unsafe state filename",
    )


def regular_at(directory: int, name: str, fd: int) -> None:
    """Validate the open object and its current directory entry before effects."""
    info = os.fstat(fd)
    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and not (info.st_mode & 0o022)
        and (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino),
        "Unsafe state file custody",
    )


def journal_bytes(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        count = os.write(fd, view)
        require(count > 0, "Short state write")
        view = view[count:]


def log(state: Path, event: str, /, **fields: Any) -> None:
    """Append a durable line only through validated directory/file descriptors."""
    record: dict[str, Any] = {"at": now(), "event": event}
    for key, value in fields.items():
        record[f"field_{key}" if key in record else key] = value
    line = (
        json.dumps(
            record, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str
        ).encode()
        + b"\n"
    )
    with owned_directory(state) as directory:
        fd = os.open(
            "events.jsonl",
            os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=directory,
        )
        try:
            regular_at(directory, "events.jsonl", fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            regular_at(directory, "events.jsonl", fd)
            journal_bytes(fd, line)
            os.fsync(fd)
            os.fsync(directory)
        finally:
            os.close(fd)


def sync_dir(state: Path) -> None:
    with owned_directory(state) as fd:
        os.fsync(fd)


@contextmanager
def lock(state: Path, name: str = "controller.lock") -> Iterator[None]:
    local_name(name)
    with owned_directory(state, create=True) as directory:
        fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=directory,
        )
        try:
            regular_at(directory, name, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Blocked(
                    f"Another process owns {name} in this state directory"
                ) from exc
            regular_at(directory, name, fd)
            yield
        finally:
            os.close(fd)


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"Nonstandard JSON constant: {value}")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"Duplicate JSON object key: {key!r}")
        value[key] = item
    return value


def strict_json(raw: bytes) -> Any:
    """Parse untrusted JSON once and require safe canonical serialization.

    Reject nonstandard numeric constants, duplicate keys at any depth, floats
    that overflow to infinity, and excessive nesting before dispatch.
    """
    try:
        value = json.loads(
            raw,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_object,
        )
        # Explicit depth limit is independent of the interpreter recursion limit.
        pending: list[tuple[Any, int]] = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            if depth > 64:
                raise ValueError("JSON nesting exceeds 64 levels")
            if isinstance(item, dict):
                pending.extend((child, depth + 1) for child in item.values())
            elif isinstance(item, list):
                pending.extend((child, depth + 1) for child in item)
        canonical(value)
    except RecursionError as exc:
        raise ValueError("JSON nesting exceeds parser limits") from exc
    return value


def read_json_file(path: Path, limit: int = MAX_JSON_BYTES) -> dict[str, Any]:
    require(
        path.is_file() and not path.is_symlink(), f"{path.name} missing or not a file"
    )
    require(path.stat().st_size <= limit, f"{path.name} oversized")
    try:
        value = strict_json(path.read_bytes())
    except ValueError as exc:
        raise Blocked(f"{path.name} is not valid JSON") from exc
    return mapping(value, f"{path.name} must hold a JSON object")


# --------------------------------------------------------------------------- authority
def authenticate_authority(receipt: Any) -> dict[str, Any]:
    """Live-authenticate the pinned owner authority receipt; shared by every write (D-02).

    The receipt must be exactly the pinned owner comment: same ID, issue, author account
    and association, unedited since its pinned creation time, with a body whose SHA-256
    equals the pinned owner text. Any other #1713 comment, account or body blocks.
    """
    require(receipt == AUTH, "Authority receipt is not the pinned owner appointment")
    live = api(EPC, f"issues/comments/{AUTH_COMMENT_ID}")
    require(isinstance(live, dict), "Authority receipt unreadable")
    user = live.get("user") if isinstance(live.get("user"), dict) else {}
    body = live.get("body")
    require(
        type(live.get("id")) is int
        and live["id"] == AUTH_COMMENT_ID
        and live.get("html_url") == AUTH
        and live.get("issue_url") == AUTH_ISSUE_URL,
        "Authority receipt identity mismatch",
    )
    require(
        user.get("login") == AUTH_LOGIN
        and user.get("id") == AUTH_USER_ID
        and user.get("type") == "User"
        and live.get("author_association") == AUTH_ASSOCIATION,
        "Authority receipt not posted by the owner account",
    )
    require(
        live.get("created_at") == AUTH_CREATED_AT
        and live.get("updated_at") == AUTH_CREATED_AT,
        "Authority receipt changed",
    )
    require(
        isinstance(body, str)
        and hashlib.sha256(body.encode("utf-8")).hexdigest() == AUTH_BODY_SHA256,
        "Authority receipt body differs from the pinned owner text",
    )
    return {"receipt": AUTH, "body_sha256": AUTH_BODY_SHA256}


def anchor_acl_absent(path: Path) -> bool:
    """Fail closed if an extended ACL exists or cannot be inspected on Darwin."""
    if sys.platform != "darwin":
        return False
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        lib.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
        lib.acl_get_link_np.restype = ctypes.c_void_p
        lib.acl_free.argtypes = [ctypes.c_void_p]
        lib.acl_free.restype = ctypes.c_int
        before = path.lstat()
        ctypes.set_errno(0)
        acl = lib.acl_get_link_np(os.fsencode(path), 0x100)
        err = ctypes.get_errno()
        if acl:
            lib.acl_free(acl)
        return not acl and err == errno.ENOENT and before == path.lstat()
    except (OSError, AttributeError, ValueError):
        return False


def owner_trust_anchor() -> Path:
    """Return the fixed, root-owned, non-writable public trust anchor, or block.

    Verify every ancestor without following symlinks. The owner's private signing
    key is never needed or stored by the controller. A same-uid worker cannot
    provision or replace this anchor under ordinary filesystem permissions.
    """
    path = OWNER_SIGNERS
    require(path.is_absolute(), "Local owner trust anchor must be absolute")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except OSError as exc:
            raise Blocked("Local owner trust anchor not provisioned") from exc
        require(
            info.st_uid == 0 and not (info.st_mode & 0o022),
            "Local owner trust anchor or ancestor is not root-controlled",
        )
        require(
            stat.S_ISREG(info.st_mode) if part == path else stat.S_ISDIR(info.st_mode),
            "Local owner trust anchor path is not a regular non-symlink path",
        )
        require(
            anchor_acl_absent(part),
            "Local owner trust anchor or ancestor ACL not qualified",
        )
        if part == path:
            require(0 < info.st_size <= 65536, "Local owner trust anchor size invalid")
    return path


def activation_message(activation_sha256: str) -> bytes:
    require(
        SHA64.fullmatch(activation_sha256) is not None,
        "Invalid activation digest",
    )
    return f"CAMP-MQM-ACTIVATION-V3: {activation_sha256}\n".encode("ascii")


def verify_ed25519_sshsig(
    anchor: bytes, signature: str, message: bytes, namespace: str
) -> None:
    """Verify the single pinned Ed25519 owner key directly, without mutable staging."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise Blocked("Owner signature backend unavailable") from exc

    def string(value: bytes) -> bytes:
        return struct.pack(">I", len(value)) + value

    def take(data: bytes, pos: int) -> tuple[bytes, int]:
        require(pos + 4 <= len(data), "Truncated SSH field")
        n = struct.unpack_from(">I", data, pos)[0]
        pos += 4
        require(n <= len(data) - pos, "Truncated SSH field")
        return data[pos : pos + n], pos + n

    try:
        anchor_lines = anchor.decode("ascii").splitlines()
        require(len(anchor_lines) == 1, "Unsupported owner anchor format")
        parts = anchor_lines[0].split(maxsplit=3)
        require(
            len(parts) in (3, 4) and parts[:2] == [OWNER_PRINCIPAL, "ssh-ed25519"],
            "Unsupported owner anchor format",
        )
        public = base64.b64decode(parts[2], validate=True)
        kind, pos = take(public, 0)
        key, pos = take(public, pos)
        require(
            kind == b"ssh-ed25519" and len(key) == 32 and pos == len(public),
            "Invalid owner public key",
        )
        lines = signature.splitlines()
        raw = base64.b64decode("".join(lines[1:-1]), validate=True)
        require(
            raw[:6] == b"SSHSIG" and raw[6:10] == b"\x00\x00\x00\x01",
            "Invalid SSH signature version",
        )
        pub, pos = take(raw, 10)
        ns, pos = take(raw, pos)
        reserved, pos = take(raw, pos)
        alg, pos = take(raw, pos)
        sig, pos = take(raw, pos)
        require(
            pos == len(raw)
            and pub == public
            and ns == namespace.encode("ascii")
            and reserved == b""
            and alg in (b"sha256", b"sha512"),
            "SSH signature binding differs",
        )
        sig_type, end = take(sig, 0)
        value, end = take(sig, end)
        require(
            sig_type == b"ssh-ed25519" and len(value) == 64 and end == len(sig),
            "Invalid SSH signature payload",
        )
        digest = hashlib.new(alg.decode("ascii"), message).digest()
        Ed25519PublicKey.from_public_bytes(key).verify(
            value,
            b"SSHSIG" + string(ns) + string(reserved) + string(alg) + string(digest),
        )
    except (
        InvalidSignature,
        ValueError,
        UnicodeError,
        binascii.Error,
        struct.error,
    ) as exc:
        raise Blocked("Local owner signature verification failed") from exc


def _verify_owner_signature(
    receipt: Any,
    message: bytes,
    namespace: str,
    *,
    expected_anchor_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify an offline SSH signature using an independently provisioned anchor."""
    require(
        isinstance(receipt, dict) and set(receipt) == {"principal", "signature"},
        "Local owner signature receipt missing or malformed",
    )
    require(receipt["principal"] == OWNER_PRINCIPAL, "Local owner principal mismatch")
    signature = receipt["signature"]
    require(
        isinstance(signature, str)
        and 0 < len(signature) <= 8192
        and signature.isascii()
        and signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
        and signature.endswith("-----END SSH SIGNATURE-----\n"),
        "Local owner signature is malformed",
    )
    anchor = owner_trust_anchor()
    # The public anchor is captured once; the hash and verifier use the same bytes.
    # This is an observation of a pinned public anchor, not proof of freshness.
    try:
        before = anchor.lstat()
        fd = os.open(anchor, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            first = os.fstat(handle.fileno())
            require(
                stat.S_ISREG(first.st_mode) and 0 < first.st_size <= 65536,
                "Local owner trust anchor size/type invalid",
            )
            anchor_bytes = handle.read(65537)
            last = os.fstat(handle.fileno())

        def stamp(info: os.stat_result) -> tuple[int, ...]:
            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_uid,
                info.st_gid,
                info.st_nlink,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        require(
            stamp(before) == stamp(first) == stamp(last) == stamp(anchor.lstat())
            and len(anchor_bytes) == first.st_size,
            "Local owner trust anchor changed during observation",
        )
    except OSError as exc:
        raise Blocked("Local owner trust anchor snapshot unavailable") from exc
    anchor_digest = hashlib.sha256(anchor_bytes).hexdigest()
    require(
        expected_anchor_sha256 is None or anchor_digest == expected_anchor_sha256,
        "Local owner trust anchor pin differs",
    )
    verify_ed25519_sshsig(anchor_bytes, signature, message, namespace)
    return {
        "principal": OWNER_PRINCIPAL,
        "signature_sha256": hashlib.sha256(signature.encode("ascii")).hexdigest(),
        "trust_anchor": str(anchor),
        "anchor_sha256": anchor_digest,
    }


def authenticate_owner_activation(
    receipt: Any, activation_sha256: str
) -> dict[str, Any]:
    return _verify_owner_signature(
        receipt, activation_message(activation_sha256), OWNER_NAMESPACE
    )


def action_message(packet: Mapping[str, Any]) -> bytes:
    """Bind every action field (including nested approvals) except its signature."""
    payload = {k: v for k, v in packet.items() if k != "action_signature"}
    return f"CAMP-MQM-OWNER-ACTION-V1: {digest(payload)}\n".encode("ascii")


def verify_action_signature(
    activation: Mapping[str, Any], packet: Mapping[str, Any]
) -> dict[str, Any]:
    """Verify exact owner-approved action bytes, activation and short validity.

    This is action attribution, not a replay barrier, independent proof of
    historical chronology, or permission to enable the advisory-only release.
    """
    bind_activated_coordinator(activation, packet)
    bounded_window(packet)
    require(
        isinstance(packet.get("action_id"), str)
        and re.fullmatch(r"[0-9a-f]{32}", packet["action_id"]) is not None,
        "Action ID missing or malformed",
    )
    require(
        isinstance(activation.get("activation_sha256"), str)
        and SHA64.fullmatch(activation["activation_sha256"]) is not None
        and packet.get("activation_sha256") == activation["activation_sha256"],
        "Action activation digest mismatch",
    )
    return _verify_owner_signature(
        packet.get("action_signature"), action_message(packet), ACTION_NAMESPACE
    )


def reserve_signed_action(
    state: Path, activation: Mapping[str, Any], packet: Mapping[str, Any]
) -> dict[str, Any]:
    """Consume a verified action ID before any effect; never automatically retry.

    Exclusive, fsynced claims protect against cooperative concurrent replay and
    interrupted execution. They are not tamper-proof against the state-owning UID.
    The production containment gate remains mandatory.
    """
    require_mutation_qualification()
    signature = verify_action_signature(activation, packet)
    action_id = packet["action_id"]
    require(
        isinstance(action_id, str)
        and re.fullmatch(r"[0-9a-f]{32}", action_id) is not None,
        "Action ID missing or malformed",
    )
    state_fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            os.mkdir("action-claims", mode=0o700, dir_fd=state_fd)
        except FileExistsError:
            pass
        os.fsync(state_fd)
        directory_fd = os.open(
            "action-claims",
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=state_fd,
        )
        try:
            info = os.fstat(directory_fd)
            require(
                info.st_uid == os.getuid() and not (info.st_mode & 0o077),
                "Action claim directory is not private",
            )
            record = {
                "schema": "camp-mqm.action-claim.v1",
                "action_id": action_id,
                "activation_sha256": activation["activation_sha256"],
                "packet_sha256": digest(packet),
                "signature_sha256": signature["signature_sha256"],
                "claimed_at": now(),
                "status": "CONSUMED_NO_AUTOMATIC_RETRY",
            }
            try:
                fd = os.open(
                    action_id + ".json",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory_fd,
                )
            except FileExistsError as exc:
                raise Blocked(
                    "Action ID already consumed; explicit reconciliation required"
                ) from exc
            with os.fdopen(fd, "wb") as handle:
                handle.write(canonical(record) + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.fsync(directory_fd)
            return record
        finally:
            os.close(directory_fd)
    finally:
        os.close(state_fd)


def activation_window(value: Mapping[str, Any]) -> None:
    issued = timestamp(value.get("issued_at"), "activation issued_at")
    expires = timestamp(value.get("expires_at"), "activation expires_at")
    current = dt.datetime.now(dt.timezone.utc)
    require(issued <= current, "Activation issued in the future")
    require(
        issued < expires <= issued + MAX_ACTIVATION_TTL, "Activation lifetime invalid"
    )
    require(current < expires, "Local activation expired")


# --------------------------------------------------------------------------- release integrity
def release_manifest(local: Path = LOCAL) -> dict[str, dict[str, str]]:
    """Return ``{path: {sha256, blob}}`` for every frozen release file."""
    manifest: dict[str, dict[str, str]] = {}
    for name in MANIFEST_FILES:
        path = local / name
        require(
            path.is_file() and not path.is_symlink(), f"Release file missing: {name}"
        )
        data = path.read_bytes()
        manifest[name] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "blob": git_blob(data),
        }
    return manifest


def manifest_digest(manifest: Mapping[str, Mapping[str, str]]) -> str:
    """SHA-256 of ``LC_ALL=C`` sorted ``path<TAB>blob`` lines (RECRUIT-01 module 3 §2)."""
    lines = b"".join(
        name.encode() + b"\t" + manifest[name]["blob"].encode() + b"\n"
        for name in sorted(manifest, key=lambda item: item.encode())
    )
    return hashlib.sha256(lines).hexdigest()


def local_hashes() -> dict[str, str]:
    return {name: item["sha256"] for name, item in release_manifest().items()}


def loaded_integrity() -> dict[str, str]:
    """Require the running module bytes to equal the release bytes on disk (D-03)."""
    require(
        not _PYC_SHADOWS,
        f"Bytecode cache shadows controller source: {sorted(_PYC_SHADOWS)}",
    )
    for name, loaded in _LOADED.items():
        require(
            _sha256_file(LOCAL / name) == loaded,
            f"{name} on disk differs from the loaded bytes; restart required",
        )
    return dict(_LOADED)


def toolchain() -> dict[str, dict[str, str]]:
    """Identify the interpreter and external tools the controller executes."""
    version = subprocess.run(
        [GIT, "--version"],
        capture_output=True,
        timeout=30,
        check=False,
        env=controlled_env(),
    )
    entries = {
        "python": Path(sys.executable).resolve(),
        "gh": Path(GH).resolve(),
        "git": Path(GIT).resolve(),
        "ssh-keygen": Path("/usr/bin/ssh-keygen").resolve(),
    }
    result = {
        name: {"path": str(path), "sha256": _sha256_file(path)}
        for name, path in entries.items()
    }
    result["python"]["version"] = sys.version
    result["python"]["prefix"] = str(Path(sys.prefix).resolve())
    result["git"]["version"] = version.stdout.decode("utf-8", "replace").strip()
    return result


ACTIVATION_KEYS = frozenset(
    {
        "schema",
        "issued_at",
        "expires_at",
        "manifest",
        "subject_manifest_sha256",
        "toolchain",
        "kpi_block_sha256",
        "review_pair_upstream_blob",
        "writer_sessions",
        "coordinator",
        "reviews",
        "owner_activation_receipt",
    }
)
_EVIDENCE_FIELDS = (
    "Review-Record",
    "Role",
    "Reviewer-Session",
    "Disposition",
    "Subject",
    "subject_manifest_sha256",
)


def _block_fields(block: str) -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    for found in re.finditer(
        r"^([A-Za-z][A-Za-z0-9_-]*):[ \t]*([^\r\n]*?)[ \t]*$", block, re.M
    ):
        fields.setdefault(found.group(1), []).append(found.group(2))
    return fields


def _identity(value: str) -> str:
    return str(_GATE._identity(value))


def parse_review_evidence(entry: Any, expected_manifest: str) -> dict[str, str]:
    """Parse one reviewer's durable evidence file instead of trusting transcribed fields."""
    require(isinstance(entry, dict), "Review entry must be an object")
    path = Path(str(entry.get("path", "")))
    require(path.is_absolute(), "Review evidence path must be absolute")
    require(path.is_file() and not path.is_symlink(), "Local review evidence missing")
    require(
        path.stat().st_size <= MAX_EVIDENCE_BYTES, "Local review evidence oversized"
    )
    data = path.read_bytes()
    require(
        hashlib.sha256(data).hexdigest() == entry.get("sha256"),
        "Local review evidence changed",
    )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Blocked("Local review evidence is not UTF-8") from exc
    blocks = [b for b in _GATE._blocks(text) if "Review-Record:" in b]
    require(len(blocks) == 1, "Review evidence needs exactly one 8< record block")
    fields = _block_fields(blocks[0])
    for name in _EVIDENCE_FIELDS:
        require(
            len(fields.get(name, [])) == 1,
            f"Review evidence field {name} absent or repeated",
        )
    value = {name: fields[name][0] for name in _EVIDENCE_FIELDS}
    require(value["Review-Record"] == "1", "Unknown review record version")
    require(
        value["Subject"] == "camp-mqm-local-release",
        "Review evidence names another subject",
    )
    require(
        value["subject_manifest_sha256"] == expected_manifest,
        "Review evidence not bound to this release manifest",
    )
    role = value["Role"].strip().lower()
    session = _identity(value["Reviewer-Session"])
    require(bool(session), "Empty reviewer session identity")
    require(role == entry.get("role"), "Review role differs from evidence")
    require(
        isinstance(entry.get("session"), str)
        and session == _identity(entry["session"]),
        "Review session differs from evidence",
    )
    return {
        "role": role,
        "session": session,
        "disposition": value["Disposition"].strip().upper(),
        "path": str(path.resolve()),
        "sha256": str(entry["sha256"]),
    }


def activation_core(value: Mapping[str, Any]) -> dict[str, Any]:
    return {key: val for key, val in value.items() if key != "owner_activation_receipt"}


def local_activation(state: Path) -> dict[str, Any]:
    """Verify the local release receipt, parsed evidence and offline owner signature."""
    receipt = state / "activation.json"
    require(receipt.exists(), "Local production activation missing; monitor only")
    value = read_json_file(receipt)
    require(value.get("schema") == ACTIVATION_SCHEMA, "Invalid activation")
    require(set(value) == ACTIVATION_KEYS, "Unexpected activation fields")
    activation_window(value)
    require(
        Path(sys.prefix).resolve() == PROTECTED_VENV.resolve(),
        "Controller must run under the governed interpreter",
    )
    loaded = loaded_integrity()
    manifest = release_manifest()
    require(value["manifest"] == manifest, "Local controller bytes changed")
    for name, loaded_digest in loaded.items():
        require(
            manifest[name]["sha256"] == loaded_digest, f"Loaded {name} not activated"
        )
    subject = manifest_digest(manifest)
    require(value["subject_manifest_sha256"] == subject, "Manifest digest mismatch")
    require(value["toolchain"] == toolchain(), "Executable toolchain changed")
    require(value["kpi_block_sha256"] == KPI_BLOCK_SHA256, "KPI block pin mismatch")
    require(
        value["review_pair_upstream_blob"] == REVIEW_PAIR_UPSTREAM_BLOB,
        "Review-pair gate provenance mismatch",
    )
    writers = value["writer_sessions"]
    require(
        isinstance(writers, list)
        and bool(writers)
        and all(isinstance(w, str) and w.strip() for w in writers),
        "Writer sessions undeclared",
    )
    coordinator = value["coordinator"]
    require(
        isinstance(coordinator, str) and bool(_identity(coordinator)),
        "Coordinator missing",
    )
    reviews = value["reviews"]
    require(
        isinstance(reviews, list) and len(reviews) == 2,
        "Independent local pair missing",
    )
    parsed = [parse_review_evidence(r, subject) for r in reviews]
    require(
        {p["role"] for p in parsed} == {"domain", "assurance"},
        "Independent local pair missing",
    )
    require(
        len({p["path"] for p in parsed}) == 2,
        "One evidence file cannot serve two lanes",
    )
    require(len({p["sha256"] for p in parsed}) == 2, "Identical evidence for two lanes")
    stats = [Path(p["path"]).stat() for p in parsed]
    require(
        (stats[0].st_dev, stats[0].st_ino) != (stats[1].st_dev, stats[1].st_ino),
        "One evidence file cannot serve two lanes",
    )
    excluded = {_identity(w) for w in writers} | {_identity(coordinator)}
    sessions = {p["session"] for p in parsed}
    require(len(sessions) == 2, "Reviewer independence missing")
    require(not sessions & excluded, "A reviewer is also a writer or the coordinator")
    for p in parsed:
        require(
            p["disposition"] in ACCEPTING, f"{p['role']} review withholds acceptance"
        )
    activation_sha256 = digest(activation_core(value))
    owner = authenticate_owner_activation(
        value["owner_activation_receipt"], activation_sha256
    )
    return {
        "activation_sha256": activation_sha256,
        "subject_manifest_sha256": subject,
        "owner_activation": owner,
        "coordinator": _identity(coordinator),
        "expires_at": value["expires_at"],
    }


def bind_activated_coordinator(
    activation: Mapping[str, Any], packet: Mapping[str, Any]
) -> None:
    coordinator = packet.get("coordinator")
    require(
        isinstance(coordinator, str)
        and bool(_identity(coordinator))
        and _identity(coordinator) == activation.get("coordinator"),
        "Action coordinator differs from activated coordinator",
    )


# --------------------------------------------------------------------------- git preflight
def git_preflight() -> None:
    """Prove Git honours GIT_CONFIG_COUNT (>= 2.31) and that hooks are suppressed."""
    require(
        command("git", "config", "--get", "core.commitGraph").strip() == "false",
        "Git ignores GIT_CONFIG_COUNT; Git 2.31 or newer required",
    )
    require(
        command("git", "config", "--get", "core.hooksPath").strip() == "/dev/null",
        "Repository hook suppression not honoured",
    )
    rc, out = command_status("git", "config", "--local", "--get-all", "core.hooksPath")
    require(rc == 1 and not out, "Repository-local core.hooksPath must be unset")


ORIGINS = frozenset(
    {
        f"https://github.com/{EPC}.git",
        f"https://github.com/{EPC}",
        f"git@github.com:{EPC}.git",
    }
)


def controller_preflight() -> str:
    """Shared checkout checks for every executing action (N-07, N-09)."""
    git_preflight()
    require(
        Path(command("git", "rev-parse", "--show-toplevel").strip()).resolve() == ROOT,
        "Controller checkout is not the repository root",
    )
    git_dir = command("git", "rev-parse", "--path-format=absolute", "--git-dir").strip()
    common = command(
        "git", "rev-parse", "--path-format=absolute", "--git-common-dir"
    ).strip()
    require(
        Path(git_dir).resolve() == ROOT / ".git"
        and Path(common).resolve() == ROOT / ".git",
        "Controller checkout is not the primary worktree",
    )
    require(
        command("git", "remote", "get-url", "origin").strip() in ORIGINS,
        "Unexpected origin",
    )
    require(
        command("git", "branch", "--show-current").strip() == "main",
        "Controller execution requires protected main checkout",
    )
    require(
        not command("git", "status", "--porcelain"), "Controller checkout not clean"
    )
    base = remote_main()
    require(
        command("git", "rev-parse", "HEAD").strip() == base, "Controller main is stale"
    )
    return base


# --------------------------------------------------------------------------- objects
def commit_object(sha: str) -> dict[str, Any]:
    """Parse a commit's raw bytes (no pretty-format, no newline translation)."""
    require(SHA.fullmatch(sha) is not None, "Invalid commit identity")
    require(command("git", "cat-file", "-t", sha).strip() == "commit", "Not a commit")
    raw = command_bytes("git", "cat-file", "commit", sha)
    header, sep, message = raw.partition(b"\n\n")
    require(bool(sep), "Malformed commit object")
    headers: dict[str, list[bytes]] = {}
    last = ""
    for line in header.split(b"\n"):
        if line.startswith(b" ") and last:
            headers[last][-1] += b"\n" + line[1:]
            continue
        key, _, val = line.partition(b" ")
        last = key.decode("ascii")
        headers.setdefault(last, []).append(val)
    require("encoding" not in headers, "Non-default commit encoding")
    require(
        len(headers.get("tree", [])) == 1 and len(headers.get("author", [])) == 1,
        "Malformed commit",
    )
    author = re.fullmatch(
        rb"(.+ <[^<>\n]*>) ([0-9]+ [+-][0-9]{4})", headers["author"][0]
    )
    require(author is not None, "Malformed commit author")
    assert author is not None
    try:
        text = message.decode("utf-8")
        ident = author.group(1).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Blocked("Commit message or author is not UTF-8") from exc
    return {
        "sha": sha,
        "tree": headers["tree"][0].decode("ascii"),
        "parents": [p.decode("ascii") for p in headers.get("parent", [])],
        "author": ident,
        "author_date": author.group(2).decode("ascii"),
        "message": text,
        "message_bytes": message,
        "message_blob": git_blob(message),
    }


def pr_changed_paths(number: int) -> list[str]:
    files = api(EPC, f"pulls/{number}/files", paged=True)
    pr = api(EPC, f"pulls/{number}")
    require(
        len(files) == pr["changed_files"] and len(files) < 3000,
        "Incomplete changed paths",
    )
    paths = {f["filename"] for f in files}
    paths.update(f["previous_filename"] for f in files if f.get("previous_filename"))
    return sorted(paths)


def subject_manifest(commit: str, paths: Iterable[str]) -> str:
    """Digest of sorted ``path<TAB>blob`` for changed paths present at ``commit``."""
    entries: dict[bytes, bytes] = {}
    for item in command_bytes(
        "git", "ls-tree", "-r", "-z", "--full-tree", commit
    ).split(b"\0"):
        if not item:
            continue
        meta, _, name = item.partition(b"\t")
        parts = meta.split(b" ")
        require(len(parts) == 3, "Malformed tree entry")
        entries[name] = parts[2]
    lines = [
        name + b"\t" + entries[name] + b"\n"
        for name in sorted({p.encode("utf-8") for p in paths})
        if name in entries
    ]
    require(bool(lines), "Empty subject manifest")
    return hashlib.sha256(b"".join(lines)).hexdigest()


# --------------------------------------------------------------------------- snapshot
def snapshot(number: int) -> dict[str, Any]:
    """Freeze every PR surface a veto or condition can appear on (D-05)."""
    number = exact_int(number, "pr")
    pr = api(EPC, f"pulls/{number}")
    require(
        type(pr.get("number")) is int and pr["number"] == number, "Wrong PR identity"
    )
    comments = api(EPC, f"issues/{number}/comments", paged=True)
    commits = api(EPC, f"pulls/{number}/commits", paged=True)
    reviews = api(EPC, f"pulls/{number}/reviews", paged=True)
    threads = api(EPC, f"pulls/{number}/comments", paged=True)
    require(
        len(comments) == pr["comments"]
        and len(commits) == pr["commits"]
        and len(threads) == pr["review_comments"],
        "Incomplete PR conversation read",
    )
    return {
        "schema": "camp-mqm.snapshot.v2",
        "repo": EPC,
        "pr": number,
        "head": pr["head"]["sha"],
        "base": pr["base"]["sha"],
        "head_ref": pr["head"]["ref"],
        "base_ref": pr["base"]["ref"],
        "head_repo": pr["head"]["repo"]["full_name"],
        "state": pr["state"],
        "draft": pr["draft"],
        "risk": declared_class(pr.get("body") or "", pr["user"]["login"]),
        "author": pr["user"]["login"],
        "title": pr["title"],
        "body": pr.get("body") or "",
        "labels": sorted(label["name"] for label in pr.get("labels") or []),
        "comments": comments,
        "commits": commits,
        "reviews": reviews,
        "review_comments": threads,
    }


HOLD_LABEL = re.compile(r"(?i)\b(?:hold|do[ -]?not[ -]?merge|blocked|wip)\b")


def adverse_gate(snap: Mapping[str, Any]) -> None:
    """Raise on vetoes visible on labels, title or review objects (never clears any)."""
    require(
        not any(HOLD_LABEL.search(name) for name in snap.get("labels", [])),
        "HOLD or merge-veto label present",
    )
    require(
        re.search(r"\bDO NOT MERGE\b", snap["title"], re.I) is None, "Title merge veto"
    )
    latest: dict[str, str] = {}
    for review in snap.get("reviews", []):
        state = review.get("state")
        if state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            latest[str((review.get("user") or {}).get("login"))] = state
    require(
        "CHANGES_REQUESTED" not in latest.values(), "Review object requests changes"
    )


def _hex_field(block: str, name: str, width: int) -> str:
    pattern = (
        rf"^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?{re.escape(name)}(?:\*\*)?:[ \t]*`?"
        rf"([0-9a-f]{{{width}}})`?[ \t]*$"
    )
    mentions = re.findall(
        rf"(?im)^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?{re.escape(name)}\b", block
    )
    values = re.findall(pattern, block, re.M)
    require(
        len(values) == 1 and len(mentions) == 1,
        f"Review field {name} absent, repeated or not an exact object ID",
    )
    return str(values[0])


def verified_records(
    snap: Mapping[str, Any], tree: str, manifests: Mapping[str, str]
) -> list[dict[str, str]]:
    """Recheck every exact-head record: unedited, durable bytes, exact base/tree/manifest."""
    require(snap["risk"] in {"R2", "R3"}, "Executor supports R2/R3 review pairs only")
    rc, reason = evaluate(
        snap["body"],
        snap["pr"],
        snap["head"],
        snap["commits"],
        snap["comments"],
        author=snap["author"],
        head_ref=snap["head_ref"],
    )
    require(rc == 0, f"Canonical review-pair check failed: {reason}")
    records = []
    for comment in snap["comments"]:
        record, _ = parse_record(comment)
        if record is None or record["Commit"] != snap["head"]:
            continue
        require(comment["created_at"] == comment["updated_at"], "Edited review record")
        body = comment["body"].replace("\r\n", "\n")
        marks = list(re.finditer(r"^[ \t]*8<[^\n]*$", body, re.MULTILINE))
        require(len(marks) == 2, "Ambiguous review block")
        text = body[marks[0].end() : marks[1].start()].strip("\n") + "\n"
        path = re.search(r"Durable record: `([^`]+)`", body)
        require(path is not None, "Durable reviewer file unspecified")
        assert path is not None
        file = Path(path.group(1))
        require(
            file.is_absolute()
            and file.is_file()
            and file.stat().st_size <= MAX_EVIDENCE_BYTES,
            "Missing or oversized durable reviewer file",
        )
        require(file.read_bytes() == text.encode(), "Reviewer durable bytes mismatch")
        require(
            _hex_field(text, "base_sha", 40) == snap["base"], "Review base not bound"
        )
        require(_hex_field(text, "candidate_tree", 40) == tree, "Review tree not bound")
        expected = manifests.get(record["Car"])
        require(
            expected is not None
            and _hex_field(text, "subject_manifest_sha256", 64) == expected,
            "Review manifest digest does not match the computed subject manifest",
        )
        records.append(
            {
                "role": record["Role"],
                "session": record["Reviewer-Session"],
                "car": record["Car"],
            }
        )
    return records


def independence_gate(packet: Mapping[str, Any], records: list[dict[str, str]]) -> None:
    coordinator = _identity(str(packet.get("coordinator", "")))
    require(
        all(r["session"] != coordinator for r in records),
        "Coordinator cannot supply a review disposition",
    )


# --------------------------------------------------------------------------- approval
def _message_binding(value: Any) -> dict[str, Any]:
    binding = mapping(value, "Merge message binding missing")
    require(
        isinstance(binding.get("head_message_blob"), str)
        and SHA.fullmatch(binding["head_message_blob"]) is not None,
        "Merge message blob missing",
    )
    require(
        isinstance(binding.get("head_author"), str) and bool(binding["head_author"]),
        "Merge author missing",
    )
    texts = binding.get("required_texts")
    require(
        isinstance(texts, list)
        and bool(texts)
        and all(isinstance(t, str) and t.strip() and "\r" not in t for t in texts),
        "Merge-boundary texts must be an explicit list of strings",
    )
    return binding


def approval_valid(packet: Any, snap: Mapping[str, Any]) -> None:
    require(isinstance(packet, dict), "Approval packet must be an object")
    require(packet.get("schema") == APPROVAL_SCHEMA, "Unknown approval schema")
    require(packet.get("approved") is True, "Coordinator approval missing")
    require(packet.get("snapshot_sha256") == digest(snap), "Approval snapshot changed")
    require(
        packet.get("repo") == snap["repo"]
        and exact_int(packet.get("pr"), "pr") == snap["pr"]
        and packet.get("head") == snap["head"]
        and packet.get("base") == snap["base"],
        "Approval identity mismatch",
    )
    require(
        isinstance(packet.get("coordinator"), str)
        and bool(packet["coordinator"].strip()),
        "Coordinator identity missing",
    )
    require(packet.get("authority_receipt") == AUTH, "Missing owner authority receipt")
    bounded_window(packet)
    require(
        packet.get("semantic_gates_verified") is True,
        "Independent coordinator must attest non-CI gates and reviewer independence",
    )
    require(packet.get("custody_verified") is True, "Merge lease not reconciled")
    require(
        packet.get("merge_method") == "rebase",
        "Owner authority requires rebase merge only",
    )
    require(
        packet.get("merge_message_verified") is True,
        "Merge-boundary message not independently verified",
    )
    _message_binding(packet.get("merge_message"))
    require(
        isinstance(packet.get("subject_manifest_sha256"), str)
        and SHA64.fullmatch(packet["subject_manifest_sha256"]) is not None,
        "Subject manifest digest missing",
    )


def message_gate(binding: Mapping[str, Any], snap: Mapping[str, Any]) -> dict[str, Any]:
    """Bind the immutable head commit message and author before a rebase merge (D-04)."""
    head = commit_object(snap["head"])
    require(
        head["message_blob"] == binding["head_message_blob"],
        "Head message differs from approval",
    )
    require(
        head["author"] == binding["head_author"], "Head author differs from approval"
    )
    subject = head["message"].split("\n", 1)[0]
    require(
        R18_SUBJECT.fullmatch(subject) is not None, "Head subject does not meet R18"
    )
    for text in binding["required_texts"]:
        require(
            text in head["message"],
            f"Merge-boundary text absent from the commit message: {text[:80]!r}",
        )
    listed = ((snap["commits"][0].get("commit") or {}).get("message")) or ""
    require(
        listed.rstrip("\n") == head["message"].rstrip("\n"),
        "GitHub and Git disagree on the head commit message",
    )
    return head


def solo_shape(snap: Mapping[str, Any]) -> None:
    require(snap["state"] == "open" and snap["draft"] is False, "Not an open Ready PR")
    require(
        snap["base_ref"] == "main" and snap["head_repo"] == EPC, "Unexpected repo/base"
    )
    require(not snap["head_ref"].startswith("train/"), "Train landing uses train-land")
    require(
        snap["author"] != "dependabot[bot]",
        "Dependency audit requires separate workflow",
    )
    require(
        all(
            isinstance(snap[key], str) and SHA.fullmatch(snap[key]) is not None
            for key in ("head", "base")
        ),
        "Invalid object identity",
    )
    require(
        len(snap["commits"]) == 1 and snap["commits"][0]["sha"] == snap["head"],
        "Initial executor accepts exactly one commit",
    )
    parents = snap["commits"][0]["parents"]
    require(
        len(parents) == 1 and parents[0]["sha"] == snap["base"],
        "Not a single linear commit on current base",
    )


def required_checks(number: int) -> None:
    checks = json.loads(
        command(
            "gh",
            "pr",
            "checks",
            str(number),
            "-R",
            EPC,
            "--required",
            "--json",
            "name,bucket",
        )
    )
    require(
        isinstance(checks, list)
        and bool(checks)
        and all(c["bucket"] == "pass" for c in checks),
        "Required CI not green",
    )
    require(
        {"Independent review (RECRUIT-01)", "Test Summary"}.issubset(
            {c["name"] for c in checks}
        ),
        "Exact Ready review/full-suite gates absent",
    )


def require_automatic_landing() -> None:
    """No proven server-atomic base, review, veto and check precondition exists."""
    raise Blocked(
        "Automatic landing unavailable: atomic base/review/veto/check preconditions "
        "unproven; governed external landing required"
    )


def require_mutation_qualification() -> None:
    """Contain unqualified automation; not a configurable approval bypass.

    Exact action signature, independently authenticated intake chronology and
    semantic HOLD derivation, custody and reviewer isolation are not yet qualified.
    This release is advisory only. A future reviewed source release is required.
    """
    raise Blocked(
        "Advisory-only candidate: action authentication, semantic boundaries "
        "and execution custody not qualified"
    )


def mutate(
    state: Path,
    label: str,
    *args: str,
    timeout: int = 180,
    on_intent: Callable[[], None] | None = None,
    packets: tuple[Mapping[str, Any], ...] = (),
) -> str:
    """The single gate for every external write: authority, activation, expiry, pause.

    ``on_intent`` runs only after every pre-check passes, immediately before the call, so
    a durable intent record never claims an attempt that a pre-check refused. The intent
    is journaled before the call; an exception leaves an AMBIGUOUS record and is
    re-raised. No caller retries an ambiguous write.
    """
    require_mutation_qualification()
    if args[:3] == ("gh", "pr", "merge"):
        require_automatic_landing()
    authority = authenticate_authority(AUTH)
    loaded_integrity()
    require(bool(packets), "Write requires an explicit approval packet")
    activation = local_activation(state)
    for packet in packets:
        require(packet.get("approved") is True, "Write approval missing")
        bind_activated_coordinator(activation, packet)
        bounded_window(packet)
        verify_action_signature(activation, packet)
    # The pause is read last, immediately before the intent record and the call.
    require(not (state / "PAUSE").exists(), "Emergency pause before write")
    if on_intent is not None:
        on_intent()
    log(state, "WRITE_INTENT", label=label, argv=list(args), authority=authority)
    try:
        out = command(*args, timeout=timeout)
    except BaseException as exc:
        log(
            state,
            "WRITE_OUTCOME_AMBIGUOUS",
            label=label,
            error=type(exc).__name__,
            reason=str(exc)[:500],
        )
        raise
    log(state, "WRITE_DONE", label=label)
    return out


def write_exclusive(path: Path, value: Any) -> None:
    local_name(path.name)
    data = canonical(value) + b"\n"
    with owned_directory(path.parent) as directory:
        fd = os.open(
            path.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        try:
            regular_at(directory, path.name, fd)
            journal_bytes(fd, data)
            os.fsync(fd)
            regular_at(directory, path.name, fd)
            os.fsync(directory)
        finally:
            os.close(fd)


def execute(state: Path, packet: Any) -> str:
    require_automatic_landing()
    require_mutation_qualification()
    require(isinstance(packet, dict), "Approval packet must be an object")
    require(not (state / "PAUSE").exists(), "Emergency pause")
    require(
        not (state / "pending.json").exists(),
        "Unresolved merge intent; reconcile manually",
    )
    base = controller_preflight()
    activation = local_activation(state)
    authority = authenticate_authority(packet.get("authority_receipt"))
    snap = snapshot(exact_int(packet.get("pr"), "pr"))
    solo_shape(snap)
    adverse_gate(snap)
    approval_valid(packet, snap)
    bind_activated_coordinator(activation, packet)
    reserve_signed_action(state, activation, packet)
    require(snap["base"] == base, "Current main differs from approved base")
    number = str(snap["pr"])
    required_checks(snap["pr"])
    pr_state = json.loads(
        command(
            "gh",
            "pr",
            "view",
            number,
            "-R",
            EPC,
            "--json",
            "headRefOid,baseRefOid,mergeStateStatus,isDraft",
        )
    )
    require(
        pr_state
        == {
            "headRefOid": snap["head"],
            "baseRefOid": base,
            "mergeStateStatus": "CLEAN",
            "isDraft": False,
        },
        "PR is no longer clean at approved head/base",
    )
    command("git", "fetch", "origin", f"refs/pull/{number}/head", timeout=180)
    require(
        command("git", "rev-parse", "FETCH_HEAD").strip() == snap["head"],
        "Fetched PR head moved",
    )
    tree = command("git", "rev-parse", f"{snap['head']}^{{tree}}").strip()
    manifest = subject_manifest(snap["head"], pr_changed_paths(snap["pr"]))
    require(
        manifest == packet["subject_manifest_sha256"],
        "Approved manifest differs from head",
    )
    records = verified_records(snap, tree, {"": manifest})
    independence_gate(packet, records)
    head = message_gate(packet["merge_message"], snap)
    require(
        head["tree"] == tree and head["parents"] == [base], "Head object shape changed"
    )
    require(
        remote_main() == base and digest(snapshot(snap["pr"])) == digest(snap),
        "Last-moment base or approval evidence changed",
    )
    require(not (state / "PAUSE").exists(), "Emergency pause before merge")
    intent = {
        "repo": EPC,
        "pr": snap["pr"],
        "base": base,
        "head": snap["head"],
        "tree": tree,
        "message_blob": head["message_blob"],
        "author": head["author"],
        "approval_sha256": digest(packet),
        "activation_sha256": activation["activation_sha256"],
        "authority_body_sha256": authority["body_sha256"],
        "at": now(),
    }

    def record_intent() -> None:
        write_exclusive(state / "pending.json", intent)
        log(state, "MERGE_INTENT", **intent)

    # Rebase only (owner authority). No --subject/--body: the bound head message lands.
    # No retries on an unknown outcome; pending.json remains for reconciliation.
    mutate(
        state,
        "solo-rebase-merge",
        "gh",
        "pr",
        "merge",
        number,
        "-R",
        EPC,
        "--rebase",
        "--match-head-commit",
        snap["head"],
        on_intent=record_intent,
        packets=(packet,),
    )
    landed = api(EPC, f"pulls/{number}")
    sha = landed["merge_commit_sha"]
    require(
        landed["merged"] is True
        and isinstance(sha, str)
        and SHA.fullmatch(sha) is not None,
        "GitHub did not confirm merge",
    )
    command(
        "git",
        "fetch",
        "origin",
        "refs/heads/main:refs/remotes/origin/main",
        timeout=180,
    )
    require(
        remote_main() == sha
        and command("git", "rev-parse", "origin/main").strip() == sha,
        "Protected main advanced or merge result mismatch",
    )
    result = commit_object(sha)
    require(result["parents"] == [base], "Landing parent mismatch")
    require(result["tree"] == tree, "Landing tree mismatch")
    require(
        result["message_bytes"] == head["message_bytes"]
        and result["message_blob"] == packet["merge_message"]["head_message_blob"],
        "Landed message differs from the bound head message",
    )
    require(
        result["author"] == head["author"]
        and result["author_date"] == head["author_date"],
        "Landed author differs from the bound head author",
    )
    log(
        state,
        "LANDING_VERIFIED",
        pr=snap["pr"],
        commit=sha,
        tree=tree,
        base=base,
        message_blob=result["message_blob"],
    )
    (state / "pending.json").unlink()
    sync_dir(state)
    return str(sha)


# --------------------------------------------------------------------------- monitor
def inventory(repo: str) -> dict[str, Any]:
    fields = "number,title,isDraft,mergeStateStatus,headRefOid,baseRefOid,headRefName"
    rows = json.loads(
        command("gh", "pr", "list", "-R", repo, "--limit", "1000", "--json", fields)
    )
    require(
        isinstance(rows, list) and len(rows) < 1000,
        "Queue incomplete at pagination limit",
    )
    ready = [row for row in rows if not row["isDraft"]]
    ready_checks = []
    for row in ready:
        detail = json.loads(
            command(
                "gh",
                "pr",
                "view",
                str(row["number"]),
                "-R",
                repo,
                "--json",
                "headRefOid,statusCheckRollup",
            )
        )
        require(
            detail["headRefOid"] == row["headRefOid"], "PR head moved during monitoring"
        )
        ready_checks.append(
            {
                "pr": row["number"],
                "head": detail["headRefOid"],
                "checks": detail["statusCheckRollup"],
            }
        )
    return {
        "repo": repo,
        "open": len(rows),
        "draft": sum(row["isDraft"] for row in rows),
        "ready": ready,
        "ready_checks": ready_checks,
        "trains": [row for row in rows if row["headRefName"].startswith("train/")],
        "queue": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    sub = parser.add_subparsers(dest="action", required=True)
    monitor = sub.add_parser("monitor")
    monitor.add_argument("--interval", type=int, default=30)
    monitor.add_argument("--once", action="store_true")
    snap = sub.add_parser("snapshot")
    snap.add_argument("--pr", type=int, required=True)
    run = sub.add_parser("execute")
    run.add_argument("--approval", type=Path, required=True)
    args = parser.parse_args()
    state = args.state.expanduser().absolute()
    try:
        require(not state.is_relative_to(ROOT), "State must be outside checkout")
        require(
            not state.is_relative_to(PROTECTED_VENV.resolve()),
            "Protected runtime cannot hold state",
        )
        if args.action == "execute":
            require(
                state == DEFAULT_STATE.resolve(),
                "Executor requires canonical state lock",
            )
        if args.action == "snapshot":
            current = snapshot(args.pr)
            print(
                json.dumps(
                    {"snapshot_sha256": digest(current), "snapshot": current}, indent=2
                )
            )
            return 0
        if args.action == "execute":
            require_automatic_landing()
            require_mutation_qualification()
            with lock(state):
                try:
                    packet = read_json_file(args.approval)
                    print(f"Landing verified: {execute(state, packet)}")
                except Exception as exc:
                    log(
                        state,
                        "EXECUTION_BLOCKED",
                        error=type(exc).__name__,
                        reason=str(exc),
                    )
                    raise
            return 0
        # The read-only monitor never holds the controller lock (N-08).
        require(args.interval >= 15, "Monitor interval must be at least 15 seconds")
        with lock(state, "monitor.lock"):
            previous = None
            while True:
                try:
                    queues = [inventory(repo) for repo in (EPC, RAG)]
                    observed = digest(queues)
                    if observed != previous:
                        log(state, "QUEUE_OBSERVED", queues=queues)
                        print(
                            json.dumps({"at": now(), "queues": queues}, indent=2),
                            flush=True,
                        )
                        previous = observed
                except FAIL_CLOSED as exc:
                    if args.once:
                        raise
                    log(
                        state,
                        "MONITOR_BLOCKED",
                        error=type(exc).__name__,
                        reason=str(exc),
                    )
                    print(f"MONITOR_BLOCKED: {exc}", file=sys.stderr, flush=True)
                    previous = None
                if args.once:
                    return 0
                time.sleep(args.interval)
    except FAIL_CLOSED as exc:
        print(f"BLOCKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
