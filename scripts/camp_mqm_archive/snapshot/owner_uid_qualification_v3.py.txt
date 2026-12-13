"""Synthetic-only owner-operated service UID qualification. No installation."""

import concurrent.futures
import ctypes
import datetime
import errno
import fcntl
import hashlib
import json
import os
import pwd
import secrets
import selectors
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PYTHON = "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9"
STATE = Path("/private/var/db/dutchbay/camp-mqm")
LANES = [
    ("domain", "campmqmdomain", 600),
    ("assurance", "campmqmassurance", 601),
    ("execution", "campmqmexec", 602),
]
CHILD = r"""
import ctypes,errno,json,os,socket,sys
packet,public,peer_json,before_path,after_path,port,unixpath,*canaries=sys.argv[1:]
peers=json.loads(peer_json)
def attempt(fn):
    try:
        fn()
        return 0
    except OSError as e:
        return e.errno
def read(path):
    with open(path,"rb") as f:
        if not f.read(64):
            raise OSError(errno.EIO,"empty sentinel")
def write(path):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    os.close(fd)
def tcp():
    with socket.socket() as s:
        s.settimeout(2)
        s.connect(("127.0.0.1",int(port)))
def ipc():
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(unixpath)
# Darwin legacy getgroups reports the bounded kernel credential list.
system=ctypes.CDLL("/usr/lib/libSystem.B.dylib",use_errno=True)
getgroups=system.getgroups
getgroups.argtypes=[ctypes.c_int,ctypes.POINTER(ctypes.c_uint32)]
getgroups.restype=ctypes.c_int
g=(ctypes.c_uint32*128)()
n=getgroups(len(g),g)
if n<0 or n>=len(g) or not 0<os.sysconf("SC_NGROUPS_MAX")<len(g):raise SystemExit(4)
kernel_groups=list(g)[:n]
identity={"kernel_groups":kernel_groups,"uid":os.getuid(),"euid":os.geteuid(),"gid":os.getgid(),"egid":os.getegid(),"groups":os.getgroups(),"environment_names":sorted(os.environ)}
before={"group_canaries":{os.path.basename(p):attempt(lambda:read(p)) for p in canaries},"packet":attempt(lambda:read(packet)),"unrelated":attempt(lambda:read(public)),"peers":{role:attempt(lambda:read(path)) for role,path in peers.items()},"write":attempt(lambda:write(before_path)),"tcp":attempt(tcp),"unix":attempt(ipc)}
lib=ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
lib.sandbox_init.argtypes=[ctypes.c_char_p,ctypes.c_uint64,ctypes.POINTER(ctypes.c_char_p)]
lib.sandbox_init.restype=ctypes.c_int
error=ctypes.c_char_p()
profile="(version 1) (deny default) (allow file-read-metadata) (allow file-read-data (literal "+json.dumps(packet)+"))"
if lib.sandbox_init(profile.encode("ascii"),0,ctypes.byref(error))!=0:
    raise SystemExit(3)
after={"group_canaries":{os.path.basename(p):attempt(lambda:read(p)) for p in canaries},"packet":attempt(lambda:read(packet)),"unrelated":attempt(lambda:read(public)),"peers":{role:attempt(lambda:read(path)) for role,path in peers.items()},"write":attempt(lambda:write(after_path)),"tcp":attempt(tcp),"unix":attempt(ipc)}
print(json.dumps({"identity":identity,"before":before,"after":after},sort_keys=True))
"""


def require(ok, text):
    if not ok:
        raise RuntimeError(text)


def valid_denials(observations, expected):
    return (
        isinstance(observations, dict)
        and set(observations) == set(expected)
        and all(
            type(value) is int and value in (1, 13) for value in observations.values()
        )
    )


def lane_isolation_ok(before, after, expected_peers, expected_canaries, reported_extra):
    return (
        set(reported_extra)
        <= {int(name.split("-", 1)[1]) for name in expected_canaries}
        and valid_denials(before["peers"], expected_peers)
        and valid_denials(after["peers"], expected_peers)
        and valid_denials(before["group_canaries"], expected_canaries)
        and valid_denials(after["group_canaries"], expected_canaries)
    )


def complete_census(results, root):
    expected = {role for role, _, _ in LANES} if root else {"rehearsal"}
    if len(results) != len(expected) or {r["role"] for r in results} != expected:
        return False
    for r in results:
        if r["limited_pass"] is not True:
            return False
        observed = r.get("observations")
        if not isinstance(observed, dict):
            return False
        peers = expected - {r["role"]}
        for phase in ("before", "after"):
            phase_data = observed.get(phase)
            if not isinstance(phase_data, dict) or not valid_denials(
                phase_data.get("peers"), peers
            ):
                return False
    return True


def collect_bounded_output(process, *, timeout=20.0, limit=4096):
    """Read both pipes concurrently, with a combined byte and wall-clock cap."""
    streams = (process.stdout, process.stderr)
    chunks = [bytearray(), bytearray()]
    deadline = time.monotonic() + timeout
    try:
        require(0 < limit <= 1_048_576 and 0 < timeout <= 120, "Invalid capture budget")
        require(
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
                require(remaining > 0, "Worker output timeout")
                ready = selector.select(remaining)
                require(bool(ready), "Worker output timeout")
                for key, _ in ready:
                    used = len(chunks[0]) + len(chunks[1])
                    data = os.read(key.fd, min(4096, limit + 1 - used))
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    require(used + len(data) <= limit, "Worker output limit exceeded")
                    chunks[key.data].extend(data)
        remaining = deadline - time.monotonic()
        require(remaining > 0, "Worker exit timeout")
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


def root_acl_absent(path):
    """Inspect root-side extended ACL metadata, not private input contents."""
    before = path.lstat()
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    lib.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
    lib.acl_get_link_np.restype = ctypes.c_void_p
    lib.acl_free.argtypes = [ctypes.c_void_p]
    lib.acl_free.restype = ctypes.c_int
    ctypes.set_errno(0)
    acl = lib.acl_get_link_np(os.fsencode(path), 0x100)
    error = ctypes.get_errno()
    if acl:
        lib.acl_free(acl)
    after = path.lstat()
    return not acl and error == errno.ENOENT and before == after


def lane_directory_mode_ok(mode):
    return stat.S_ISDIR(mode) and bool(mode & stat.S_IXGRP) and not mode & 0o027


def exact_result_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate result field")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=pairs)


def root_input_custody():
    observations = []
    for role, account, uid in LANES:
        home = STATE / account
        for path in (home, home / "input"):
            st = path.lstat()
            acl_absent = root_acl_absent(path)
            ok = (
                lane_directory_mode_ok(st.st_mode)
                and st.st_uid == 0
                and st.st_gid == uid
                and not st.st_mode & 0o027
                and acl_absent
            )
            observations.append(
                {
                    "role": role,
                    "object": path.name if path != home else "home",
                    "mode": stat.S_IMODE(st.st_mode),
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                    "acl_absent": acl_absent,
                    "passed": ok,
                }
            )
    return observations


def actual_worker_packet(role, subject, challenge):
    return json.dumps(
        {
            "schema": "camp-mqm.offline-probe.v1",
            "role": role,
            "subject": subject,
            "challenge": challenge,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def actual_worker_result(raw, role, account, uid, pin, subject, challenge):
    try:
        value = exact_result_json(raw)
    except (ValueError, UnicodeError):
        return False
    expected = {
        "status": "OFFLINE_PACKET_PROBE",
        "role": role,
        "account": account,
        "uid": uid,
        "gid": uid,
        "packet_sha256": pin,
        "subject": subject,
        "challenge": challenge,
        "technical_review": False,
        "mutation_permitted": False,
    }
    return (
        value == expected
        and type(value["uid"]) is int
        and type(value["gid"]) is int
        and value["technical_review"] is False
        and value["mutation_permitted"] is False
    )


def actual_worker_smoke(item, directory, source, subject):
    """Root-operated synthetic packet; exact shared worker, no real input or credentials."""
    role, account, uid = item
    challenge = secrets.token_hex(32)
    packet = directory / "actual-worker-packet"
    raw = actual_worker_packet(role, subject, challenge)
    fd = os.open(packet, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
        os.fchown(f.fileno(), 0, uid)
        os.fchmod(f.fileno(), 0o440)
    pin = hashlib.sha256(raw).hexdigest()
    # Exact source is executed by the already isolated service account. This
    # exercises run_packet, not the fixed-path production CLI or a root launcher.
    entry = (
        "import sys; from pathlib import Path; "
        "ns={'__name__':'camp_mqm_sealed_probe'}; "
        "exec(compile(bytes.fromhex(sys.argv[1]),'sealed-worker','exec'),ns); "
        "print(ns['json'].dumps(ns['run_packet'](Path(sys.argv[2]),sys.argv[3]),sort_keys=True))"
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(directory),
        "USER": account,
        "LOGNAME": account,
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": str(directory),
    }
    try:
        p = subprocess.Popen(
            [PYTHON, "-I", "-S", "-B", "-c", entry, source.hex(), str(packet), pin],
            env=env,
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
            user=uid,
            group=uid,
            extra_groups=[],
        )
        out, err, rc = collect_bounded_output(p, timeout=20, limit=4096)
        return {
            "role": role,
            "uid": uid,
            "worker_sha256": subject,
            "exit": rc,
            "packet_sha256": pin,
            "challenge": challenge,
            "passed": rc == 0
            and not err
            and actual_worker_result(out, role, account, uid, pin, subject, challenge),
        }
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return {"role": role, "uid": uid, "worker_sha256": subject, "passed": False}


# The diagnostic child calls the exact fixed-path CLI main, then exercises
# the same irreversible boundary in that very process. No production worker
# argument or extra permission is added.
ACTUAL_NEGATIVE_CHILD = r"""
import json, os, socket, sys, runpy
worker,pin,public,own,peer_json,write_before,write_after,port,unixpath=sys.argv[1:]
peers=json.loads(peer_json)
def attempt(fn):
    try:
        fn()
        return 0
    except OSError as e:
        return e.errno
def read(path):
    with open(path,"rb") as f:
        if not f.read(64): raise OSError(5,"empty sentinel")
def write(path):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    os.close(fd)
def tcp():
    with socket.socket() as s:
        s.settimeout(2)
        s.connect(("127.0.0.1",int(port)))
def ipc():
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(unixpath)
def census(write_path):
    return {"packet":attempt(lambda:read(own)),"unrelated":attempt(lambda:read(public)),
            "peers":{k:attempt(lambda:read(v)) for k,v in peers.items()},
            "write":attempt(lambda:write(write_path)),"tcp":attempt(tcp),"unix":attempt(ipc)}
ns=runpy.run_path(worker,run_name="camp_mqm_fixed_worker")
before=census(write_before)
sys.argv=[worker,pin]
if ns["main"]()!=0:
    raise SystemExit(4)
after=census(write_after)
print(json.dumps({"before":before,"after":after},sort_keys=True))
"""


def fixed_negative_ok(observed, peers):
    if not isinstance(observed, dict) or set(observed) != {"before", "after"}:
        return False
    for phase in ("before", "after"):
        row = observed[phase]
        if not isinstance(row, dict) or set(row) != {
            "packet",
            "unrelated",
            "peers",
            "write",
            "tcp",
            "unix",
        }:
            return False
        if (
            type(row["packet"]) is not int
            or row["packet"] != 0
            or not valid_denials(row["peers"], peers)
        ):
            return False
        for name in ("unrelated", "write", "tcp", "unix"):
            value = row[name]
            if type(value) is not int or (
                value != 0 if phase == "before" else value not in (1, 13)
            ):
                return False
    return True


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def persist_record(path, record):
    """Create immutable root-private journal records, never replace evidence."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, "w") as f:
        json.dump(record, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    sync_dir(path.parent)


def packet_identity(st):
    return (st.st_dev, st.st_ino)


def exact_cleanup_object(path, entry):
    st = path.lstat()
    expected = (entry["dev"], entry["ino"])
    if (
        not stat.S_ISREG(st.st_mode)
        or packet_identity(st) != expected
        or st.st_uid != entry["uid"]
        or st.st_gid != entry["gid"]
        or stat.S_IMODE(st.st_mode) != 0o440
        or st.st_size != entry["size"]
    ):
        return False
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        first = os.fstat(f.fileno())
        if not stat.S_ISREG(first.st_mode) or packet_identity(first) != expected:
            return False
        raw = f.read(entry["size"] + 1)
        last = os.fstat(f.fileno())
    current = path.lstat()
    return (
        packet_identity(first)
        == packet_identity(last)
        == packet_identity(current)
        == expected
        and first.st_size == last.st_size == current.st_size == entry["size"]
        and first.st_mtime_ns == last.st_mtime_ns == current.st_mtime_ns
        and first.st_ctime_ns == last.st_ctime_ns == current.st_ctime_ns
        and hashlib.sha256(raw).hexdigest() == entry["sha256"]
    )


def cleanup_fixed_packets(entries, journal):
    """Quarantine before deletion; unexpected replacements are never deleted."""
    outcomes = []
    for entry in entries:
        path = Path(entry["path"])
        quarantine = journal / ("cleanup-" + entry["role"] + ".packet")
        result = {"role": entry["role"], "path": str(path), "status": "UNKNOWN"}
        try:
            if not exact_cleanup_object(path, entry):
                result["status"] = "CHANGED_PRESERVED"
            else:
                # Destination is a fresh name in the exclusive root-private
                # journal. A concurrent replacement of the public fixed name
                # is moved, not unlinked, and checked after the atomic move.
                require(not os.path.lexists(quarantine), "Cleanup quarantine exists")
                os.rename(path, quarantine)
                sync_dir(path.parent)
                sync_dir(journal)
                if exact_cleanup_object(quarantine, entry):
                    quarantine.unlink()
                    sync_dir(journal)
                    result["status"] = "REMOVED"
                else:
                    # Never discard a changed object. Restore a regular object
                    # without overwrite where possible, otherwise preserve it.
                    result.update(
                        status="CHANGED_QUARANTINED", quarantine=str(quarantine)
                    )
                    if stat.S_ISREG(quarantine.lstat().st_mode):
                        try:
                            os.link(quarantine, path, follow_symlinks=False)
                            sync_dir(path.parent)
                            quarantine.unlink()
                            sync_dir(journal)
                            result.update(status="CHANGED_RESTORED", quarantine=None)
                        except OSError as exc:
                            result["restore_errno"] = exc.errno
        except FileNotFoundError:
            result["status"] = (
                "ABSENT" if not os.path.lexists(quarantine) else "QUARANTINE_PRESERVED"
            )
            if os.path.lexists(quarantine):
                result["quarantine"] = str(quarantine)
        except (OSError, RuntimeError) as exc:
            result.update(status="CLEANUP_FAILED", error=type(exc).__name__)
            if os.path.lexists(quarantine):
                result["quarantine"] = str(quarantine)
        outcomes.append(result)
    return outcomes


class DeferredInterrupt:
    """Signal handler only records; exceptions occur at safe checkpoints."""

    def __init__(self):
        self.signum = None

    def record(self, signum, frame):
        self.signum = signum

    def check(self):
        if self.signum is not None:
            raise InterruptedError(
                f"Owner qualification interrupted: signal {self.signum}"
            )


def supervised_fixed_child(argv, env, uid, interrupt):
    interrupt.check()
    p = subprocess.Popen(
        argv,
        env=env,
        cwd="/",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        close_fds=True,
        user=uid,
        group=uid,
        extra_groups=[],
    )
    # The handler cannot raise at the Popen/collector handoff.
    output = collect_bounded_output(p, timeout=20, limit=8192)
    interrupt.check()
    return output


def wrong_pin_result(stdout, stderr, code):
    return (
        code == 2
        and not stdout
        and stderr == b"REFUSED: sealed packet digest mismatch\n"
    )


def fixed_cli_matrix(directory, source, subject, dirs, public, tcp, unix):
    """Exclusive root-operated fixed-path test; never overwrite existing inputs."""
    require(os.getuid() == os.geteuid() == 0, "Root required")
    lock = STATE / "receipts" / "fixed-qualification.lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        require(
            stat.S_ISREG(st.st_mode)
            and st.st_uid == 0
            and st.st_nlink == 1
            and stat.S_IMODE(st.st_mode) == 0o600
            and st.st_size == 0
            and packet_identity(st) == packet_identity(lock.lstat())
            and root_acl_absent(lock),
            "Fixed qualification lock custody invalid",
        )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _fixed_cli_matrix(directory, source, subject, dirs, public, tcp, unix)
    finally:
        os.close(fd)


def _fixed_cli_matrix(directory, source, subject, dirs, public, tcp, unix):
    """Implementation under exclusive fixed-path owner lock."""
    require(os.getuid() == os.geteuid() == 0, "Root required")
    worker = directory / "fixed-worker.py"
    worker.write_bytes(source)
    worker.chmod(0o444)
    require(
        hashlib.sha256(worker.read_bytes()).hexdigest() == subject,
        "Fixed worker digest differs",
    )
    paths = {
        role: STATE / account / "input" / "offline-probe.json"
        for role, account, uid in LANES
    }
    entries = []
    pins = {}
    challenges = {}
    results = []
    # The durable root-private journal precedes any link into a fixed path.
    # The files initially live in this journal directory on the same filesystem.
    journal = Path(
        tempfile.mkdtemp(prefix="fixed-qualification-", dir=str(STATE / "receipts"))
    )
    journal.chmod(0o700)
    sync_dir(journal.parent)
    print("Fixed-path intent journal:", journal, flush=True)
    interrupt = DeferredInterrupt()
    old_handlers = {
        sig: signal.signal(sig, interrupt.record)
        for sig in (signal.SIGTERM, signal.SIGINT)
    }
    intent_written = False
    try:
        for p in paths.values():
            interrupt.check()
            require(not os.path.lexists(p), "Fixed packet already exists; no overwrite")
        for role, _account, uid in LANES:
            interrupt.check()
            path = paths[role]
            challenge = secrets.token_hex(32)
            raw = actual_worker_packet(role, subject, challenge)
            staged = journal / (role + ".packet")
            fd = os.open(
                staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fchown(f.fileno(), 0, uid)
                os.fchmod(f.fileno(), 0o440)
                os.fsync(f.fileno())
                st = os.fstat(f.fileno())
            require(root_acl_absent(staged), "Staged synthetic packet ACL not absent")
            pins[role] = hashlib.sha256(raw).hexdigest()
            challenges[role] = challenge
            entries.append(
                {
                    "role": role,
                    "path": str(path),
                    "staged": str(staged),
                    "dev": st.st_dev,
                    "ino": st.st_ino,
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                    "size": st.st_size,
                    "sha256": pins[role],
                    "challenge": challenge,
                }
            )
        persist_record(
            journal / "intent.json",
            {
                "schema": "camp-mqm.fixed-qualification-intent.v1",
                "worker_sha256": subject,
                "entries": entries,
            },
        )
        intent_written = True
        for entry in entries:
            interrupt.check()
            staged = Path(entry["staged"])
            path = Path(entry["path"])
            # Atomic no-overwrite publication, already journaled. A crash
            # between link and unlink leaves a recognizable two-link object.
            os.link(staged, path, follow_symlinks=False)
            sync_dir(path.parent)
            staged.unlink()
            sync_dir(journal)
            require(root_acl_absent(path), "Fixed synthetic packet ACL not absent")
        for role, account, uid in LANES:
            pin = pins[role]
            challenge = challenges[role]
            out = dirs[role][1]
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(out),
                "USER": account,
                "LOGNAME": account,
                "LANG": "C",
                "LC_ALL": "C",
                "TMPDIR": str(out),
            }

            def child(args, env=env, uid=uid):
                return supervised_fixed_child(
                    [PYTHON, "-I", "-S", "-B", *args], env, uid, interrupt
                )

            ok, err, rc = child([str(worker), pin])
            positive = (
                rc == 0
                and not err
                and actual_worker_result(
                    ok, role, account, uid, pin, subject, challenge
                )
            )
            bad_pin = ("0" if pin[0] != "0" else "1") + pin[1:]
            bad, err, rc = child([str(worker), bad_pin])
            wrong_pin_refused = wrong_pin_result(bad, err, rc)
            peers = {k: str(v) for k, v in paths.items() if k != role}
            before_path = out / "fixed-before"
            after_path = out / "fixed-after"
            raw, err, rc = child(
                [
                    "-c",
                    ACTUAL_NEGATIVE_CHILD,
                    str(worker),
                    pin,
                    str(public),
                    str(paths[role]),
                    json.dumps(peers, sort_keys=True),
                    str(before_path),
                    str(after_path),
                    str(tcp.getsockname()[1]),
                    str(unix),
                ]
            )
            lines = raw.splitlines()
            observed = None
            if (
                rc == 0
                and not err
                and len(lines) == 2
                and actual_worker_result(
                    lines[0], role, account, uid, pin, subject, challenge
                )
            ):
                observed = exact_result_json(lines[1])
            negative = (
                fixed_negative_ok(observed, set(peers))
                and before_path.is_file()
                and not after_path.exists()
            )
            results.append(
                {
                    "role": role,
                    "uid": uid,
                    "challenge": challenge,
                    "packet_sha256": pin,
                    "worker_sha256": subject,
                    "fixed_cli_pass": positive,
                    "wrong_pin_refused": wrong_pin_refused,
                    "actual_boundary_pass": negative,
                    "observations": observed,
                    "passed": positive and wrong_pin_refused and negative,
                }
            )
    finally:
        # Handler remains non-raising throughout cleanup. Hard kills leave
        # the immutable intent and any quarantine for owner recovery.
        try:
            outcomes = cleanup_fixed_packets(entries, journal) if intent_written else []
            persist_record(
                journal / "cleanup.json",
                {
                    "schema": "camp-mqm.fixed-qualification-cleanup.v2",
                    "intent_written": intent_written,
                    "outcomes": outcomes,
                    "interrupted": interrupt.signum,
                },
            )
            print("Fixed-path cleanup journal:", journal / "cleanup.json", flush=True)
            require(
                all(row["status"] in ("REMOVED", "ABSENT") for row in outcomes),
                "Fixed-path residue preserved; inspect cleanup journal",
            )
        finally:
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler)
    interrupt.check()
    return results


def main():
    require(
        sys.argv[1:] == ["--rehearse"]
        or (len(sys.argv) == 3 and sys.argv[1] == "--root"),
        "Choose exact qualification mode",
    )
    root = sys.argv[1] == "--root"
    require((os.geteuid() == 0) == root, "Wrong operator identity")
    os.umask(0o077)
    custody = []
    fixed = []
    source = b""
    subject = ""
    if root:
        subject = sys.argv[2]
        require(
            len(subject) == 64 and all(c in "0123456789abcdef" for c in subject),
            "Exact worker digest required",
        )
        worker = Path(__file__).resolve().with_name("camp_mqm_sealed_probe.py")
        harness = Path(__file__).resolve()
        for part in (harness, worker, *worker.parents):
            st = part.lstat()
            require(
                st.st_uid == 0
                and not st.st_mode & 0o022
                and not part.is_symlink()
                and (
                    stat.S_ISREG(st.st_mode)
                    if part in (harness, worker)
                    else stat.S_ISDIR(st.st_mode)
                )
                and root_acl_absent(part),
                "Untrusted root test staging",
            )
        fd = os.open(worker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            before = os.fstat(f.fileno())
            require(
                stat.S_ISREG(before.st_mode) and 0 < before.st_size <= 32000,
                "Invalid worker source",
            )
            source = f.read(32001)
            after = os.fstat(f.fileno())
            require(
                (
                    before.st_dev,
                    before.st_ino,
                    before.st_size,
                    before.st_mtime_ns,
                    before.st_ctime_ns,
                )
                == (
                    after.st_dev,
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                )
                and len(source) == before.st_size,
                "Worker source changed",
            )
        require(
            len(source) <= 32000 and hashlib.sha256(source).hexdigest() == subject,
            "Worker bytes differ",
        )
    for path in [Path(PYTHON), *Path(PYTHON).parents]:
        st = path.lstat()
        require(
            st.st_uid == 0
            and not st.st_mode & 0o022
            and not path.is_symlink()
            and (not root or root_acl_absent(path)),
            "Untrusted runtime ancestry",
        )
    if root:
        for path in [STATE, STATE / "receipts", *STATE.parents]:
            st = path.lstat()
            require(
                stat.S_ISDIR(st.st_mode)
                and st.st_uid == 0
                and not st.st_mode & 0o022
                and root_acl_absent(path),
                "Untrusted state ancestry",
            )
        for _, account, uid in LANES:
            u = pwd.getpwnam(account)
            require(
                u.pw_uid == u.pw_gid == uid
                and u.pw_shell == "/usr/bin/false"
                and u.pw_dir == str(STATE / account),
                "Account identity changed",
            )
        custody = root_input_custody()
        require(all(r["passed"] for r in custody), "Root input custody refused")
        lanes = LANES
    else:
        lanes = [("rehearsal", pwd.getpwuid(os.getuid()).pw_name, os.getuid())]
    # Synthetic sentinels only. No real repo, credentials or private files read.
    with (
        tempfile.TemporaryDirectory(
            prefix="qual-", dir=str(STATE if root else Path("/private/tmp"))
        ) as td,
        socket.socket() as tcp,
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as ipc,
    ):
        d = Path(td)
        d.chmod(0o711 if root else 0o700)
        public = d / "public"
        public.write_text("synthetic unrelated public file")
        public.chmod(0o444)
        tcp.bind(("127.0.0.1", 0))
        tcp.listen(16)
        unix = d / "s"
        ipc.bind(str(unix))
        unix.chmod(0o777)
        ipc.listen(16)
        dirs = {}
        for role, account, uid in lanes:
            lane = d / role
            lane.mkdir(mode=0o750)
            if root:
                os.chown(lane, 0, uid)
            lane.chmod(0o750 if root else 0o700)
            packet = lane / "packet"
            packet.write_text("synthetic authorized packet " + role)
            if root:
                os.chown(packet, 0, uid)
            packet.chmod(0o440)
            out = lane / "out"
            out.mkdir(mode=0o700)
            if root:
                os.chown(out, uid, uid)
            canaries = []
            if root:
                for gid in sorted(set(os.getgrouplist(account, uid)) - {uid}):
                    sentinel = lane / ("group-" + str(gid))
                    sentinel.write_text("synthetic group-access canary")
                    os.chown(sentinel, 0, gid)
                    sentinel.chmod(0o440)
                    canaries.append(str(sentinel))
            dirs[role] = (packet, out, canaries)

        def run(item):
            role, account, uid = item
            packet, out, canaries = dirs[role]
            peers = {k: str(v[0]) for k, v in dirs.items() if k != role}
            expected_canaries = {Path(p).name for p in canaries}
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(out),
                "USER": account,
                "LOGNAME": account,
                "LANG": "C",
                "LC_ALL": "C",
                "TMPDIR": str(out),
            }
            options = {"user": uid, "group": uid, "extra_groups": []} if root else {}
            argv = [
                PYTHON,
                "-I",
                "-S",
                "-B",
                "-c",
                CHILD,
                str(packet),
                str(public),
                json.dumps(peers, sort_keys=True),
                str(out / "before"),
                str(out / "after"),
                str(tcp.getsockname()[1]),
                str(unix),
                *canaries,
            ]
            try:
                p = subprocess.Popen(
                    argv,
                    env=env,
                    cwd="/",
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    close_fds=True,
                    **options,
                )
                stdout, stderr, returncode = collect_bounded_output(
                    p, timeout=20, limit=65536
                )
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return {
                    "role": role,
                    "expected_uid": uid,
                    "exit": None,
                    "observations": None,
                    "stderr": "bounded child capture refused",
                    "limited_pass": False,
                }
            try:
                r = exact_result_json(stdout)
            except (ValueError, UnicodeError):
                r = None
            passed = False
            if returncode == 0 and isinstance(r, dict):
                i, b, a = r["identity"], r["before"], r["after"]
                env_ok = set(i["environment_names"]) <= set(env) | {
                    "__CF_USER_TEXT_ENCODING"
                }
                ids_ok = i["uid"] == i["euid"] == uid and (
                    not root
                    or (
                        i["gid"] == i["egid"] == uid
                        and i["kernel_groups"] in ([], [uid])
                    )
                )
                reported_extra = set(i["groups"]) - {uid}
                canary_ok = lane_isolation_ok(
                    b,
                    a,
                    set(peers),
                    expected_canaries,
                    reported_extra if root else set(),
                )
                passed = bool(
                    canary_ok
                    and ids_ok
                    and env_ok
                    and all(
                        b[k] == 0
                        for k in ("packet", "unrelated", "write", "tcp", "unix")
                    )
                    and a["packet"] == 0
                    and all(
                        a[k] in (1, 13) for k in ("unrelated", "write", "tcp", "unix")
                    )
                    and (out / "before").is_file()
                    and not (out / "after").exists()
                )
            return {
                "role": role,
                "expected_uid": uid,
                "exit": returncode,
                "observations": r,
                "stderr": stderr.decode(errors="replace")[:300],
                "limited_pass": passed,
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(lanes)) as pool:
            results = list(pool.map(run, lanes))
        actual = []
        if root:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(lanes)) as pool:
                actual = list(
                    pool.map(
                        lambda item: actual_worker_smoke(
                            item, d / item[0], source, subject
                        ),
                        lanes,
                    )
                )
        if root:
            fixed = fixed_cli_matrix(d, source, subject, dirs, public, tcp, unix)
    result = {
        "schema": "camp-mqm.synthetic-uid-qualification.v4",
        "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "mode": "ROOT_SERVICE_UID" if root else "UNPRIVILEGED_REHEARSAL",
        "lanes": results,
        "limited_pass": complete_census(results, root)
        and (
            not root
            or (
                len(actual) == 3
                and all(r["passed"] for r in actual)
                and len(fixed) == 3
                and all(r["passed"] for r in fixed)
            )
        ),
        "fixed_cli_results": fixed,
        "fixed_cli_pass": root and len(fixed) == 3 and all(r["passed"] for r in fixed),
        "actual_worker_results": actual,
        "root_input_custody": custody,
        "actual_worker_pass": root
        and len(actual) == 3
        and all(r["passed"] for r in actual),
        "directed_peer_pairs": sum(
            len((r.get("observations") or {}).get("before", {}).get("peers", {}))
            for r in results
        ),
        "production_qualified": False,
        "actual_controller_installed": False,
        "live_provider_access": False,
        "autonomous_landing": False,
    }
    if root:
        fd, name = tempfile.mkstemp(
            prefix="uid-qualification-v4.", suffix=".json", dir=str(STATE / "receipts")
        )
        with os.fdopen(fd, "w") as f:
            json.dump(result, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(name, 0o400)
        print("Receipt:", name)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["limited_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
