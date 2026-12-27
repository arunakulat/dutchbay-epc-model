"""G2: canonical hook readiness, not a checkpoint or approval.

Detect Git-visible drift; this is not a sandbox or a writer-lease authenticator.
Any formatter mutation invalidates readiness and requires a fresh lease.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

CONFIG = ".pre-commit-config.yaml"
FORBIDDEN_ENV = (
    "SKIP",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_EXEC_PATH",
    "GIT_REPLACE_REF_BASE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_EXTERNAL_DIFF",
    "GIT_NAMESPACE",
    "GIT_SHALLOW_FILE",
    "GIT_GRAFT_FILE",
    "PRE_COMMIT_ALLOW_NO_CONFIG",
)


class ReadinessError(RuntimeError):
    """The candidate cannot be declared ready."""


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ReadinessError(message)


MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_JSON_DEPTH = 64  # arch01: operational JSON recursion depth cap


def strict_json(raw: str | bytes) -> Any:
    """Decode bounded UTF-8 JSON without ambiguous keys or nonfinite numbers."""
    if isinstance(raw, bytes):
        if len(raw) > MAX_JSON_BYTES:
            raise ValueError("evidence JSON size limit")
        raw = raw.decode("utf-8", errors="strict")
    elif len(raw.encode("utf-8", errors="strict")) > MAX_JSON_BYTES:
        raise ValueError("evidence JSON size limit")
    # Count containers before invoking the recursive decoder. Ignore quoted
    # brackets, including escaped quotes and backslashes in string literals.
    depth = 0
    quoted = False
    escaped = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError("evidence JSON nesting limit")
        elif char in "]}":
            depth -= 1

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate evidence JSON key")
            result[key] = value
        return result

    def finite(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("nonfinite evidence JSON number")
        return number

    def constant(value: str) -> Any:
        raise ValueError("nonfinite evidence JSON constant")

    try:
        return json.loads(
            raw, object_pairs_hook=unique, parse_float=finite, parse_constant=constant
        )
    except RecursionError as exc:
        raise ValueError("evidence JSON nesting limit") from exc


def git_command(*args: str) -> list[str]:
    """Use system Git and real objects, not candidate PATH or replace refs."""
    require(
        not any(k in os.environ for k in FORBIDDEN_ENV)
        and not any(
            k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) for k in os.environ
        ),
        "execution environment override present",
    )
    executable = shutil.which("git", path=os.defpath)
    require(executable is not None, "system Git unavailable")
    if executable is None:
        raise ReadinessError("system Git unavailable")
    return [executable, "--no-replace-objects", *args]


def hook_environment(root: Path) -> dict[str, str]:
    """Construct the hook child environment; never execute or authorize a commit.

    Assumes the coordinator has independently established interpreter, installed
    hook and cache custody. This is not a sandbox or an authentication claim.
    """
    git_command("version")  # Refuse existing Git and hook bypass overrides.
    interpreter_dir = Path(sys.executable).parent
    require(
        interpreter_dir.is_absolute()
        and not interpreter_dir.resolve().is_relative_to(root.resolve()),
        "governed interpreter must be outside candidate worktree",
    )
    ld_library_path = os.environ.get("LD_LIBRARY_PATH")
    trusted_lib_dir = interpreter_dir.parent.resolve()
    untrusted_ld_path = False
    if ld_library_path:
        for part in ld_library_path.split(os.pathsep):
            if not part:
                continue
            try:
                p = Path(part).resolve()
                if not p.is_relative_to(trusted_lib_dir):
                    untrusted_ld_path = True
                    break
            except Exception:
                untrusted_ld_path = True
                break
    require(
        not any(
            k in {"PRE_COMMIT_HOME", "BASH_ENV", "ENV", "LD_PRELOAD"}
            or k.startswith(("DYLD_", "BASH_FUNC_"))
            for k in os.environ
        )
        and not untrusted_ld_path,
        "hook loader, shell or cache override present",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(
        PATH=os.pathsep.join((str(interpreter_dir), os.defpath)),
        PYTHONSAFEPATH="1",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(git_command(*args), cwd=root)


def git_text(root: Path, *args: str) -> str:
    return git(root, *args).decode().strip()


def names(raw: bytes) -> set[str]:
    return {os.fsdecode(item) for item in raw.split(b"\0") if item}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_regular(path: Path) -> bytes:
    """Refuse symlinks and special objects before reading a CLI input."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(
            stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "regular input required"
        )
        return stream.read()


def is_trusted_os_symlink_ancestor(ancestor: Path) -> bool:
    """Allow OS-managed macOS firmlinks/mount aliases above the workspace/target.

    Specifically permits macOS root ``/private/*`` symlinks (``/tmp``, ``/var``,
    ``/etc``) and user-home external volume mount aliases (direct children of
    ``Path.home()`` resolving under ``/Volumes``), while rejecting any symlink
    inside the workspace, temp subtree, or target directory tree.
    """
    if sys.platform != "darwin":
        return False
    resolved = ancestor.resolve()
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    home = Path.home()
    if ancestor.parent in (home, home.resolve()) and resolved.is_relative_to(
        Path("/Volumes")
    ):
        return True
    return False


def external_path(path: Path) -> Path:
    path = path.absolute()
    require(path.parent.is_dir(), "external parent missing")
    require(not path.is_symlink(), "symlink external path")
    require(
        all(
            not p.is_symlink() or is_trusted_os_symlink_ancestor(p)
            for p in path.parents
        ),
        "symlink external path",
    )
    resolved = path.resolve()
    require(
        not any((p / ".git").exists() for p in (*path.parents, *resolved.parents)),
        "external path must be outside Git worktrees",
    )
    return resolved


def path_at(root: Path, name: str) -> Path:
    rel = Path(name)
    require(
        bool(name)
        and name != "."
        and not rel.is_absolute()
        and not name.startswith("-")
        and ".." not in rel.parts
        and ".git" not in rel.parts
        and rel.as_posix() == name,
        "unsafe path",
    )
    resolved_root = root.resolve()
    path = resolved_root / rel
    require(
        path.parent.resolve().is_relative_to(resolved_root), "path escapes worktree"
    )
    require(
        all(
            not p.is_symlink()
            for p in path.parents
            if p != resolved_root and p.is_relative_to(resolved_root)
        ),
        "symlink ancestor",
    )
    return path


def changed(root: Path) -> set[str]:
    return (
        names(git(root, "diff", "--name-only", "--no-renames", "-z", "HEAD"))
        | names(git(root, "diff", "--cached", "--name-only", "--no-renames", "-z"))
        | names(git(root, "diff", "--name-only", "--no-renames", "-z"))
        | names(git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    )


def identity(root: Path) -> dict[str, str]:
    return {
        "branch": git_text(root, "branch", "--show-current"),
        "head": git_text(root, "rev-parse", "HEAD"),
        "tree": git_text(root, "rev-parse", "HEAD^{tree}"),
        "base": git_text(root, "rev-parse", "--verify", "refs/remotes/origin/main"),
        "index_sha256": sha(git(root, "ls-files", "--stage", "-z")),
    }


def reject_intent_to_add(root: Path) -> None:
    """Compare explicit index views; an empty blob alone is not an ITA flag."""
    common = ("diff", "--cached", "--no-renames", "--name-only", "-z")
    visible = names(git(root, *common, "--ita-visible-in-index", "HEAD"))
    invisible = names(git(root, *common, "--ita-invisible-in-index", "HEAD"))
    require(visible == invisible, "intent-to-add index entries unsupported")


def snapshot(root: Path) -> dict[str, str]:
    """Hash tracked and nonignored untracked files, including modes and links."""
    reject_intent_to_add(root)
    flags = git(root, "ls-files", "-v", "-z").split(b"\0")
    require(
        not any(x and (x[:1].islower() or x[:1] == b"S") for x in flags),
        "assume-unchanged or skip-worktree entries unsupported",
    )
    files = names(
        git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    )
    result = {}
    for name in sorted(files):
        p = path_at(root, name)
        if p.is_symlink():
            result[name] = "link:" + sha(os.fsencode(os.readlink(p)))
        elif not p.exists():
            result[name] = "missing"
        else:
            mode = p.stat().st_mode
            require(stat.S_ISREG(mode), f"unsupported Git-visible object: {name}")
            result[name] = f"{stat.S_IMODE(mode):o}:" + digest(p)
    return result


def git_mode(path: Path) -> str:
    """Git regular-file mode, not a certification of filesystem permissions."""
    mode = path.lstat().st_mode
    require(stat.S_ISREG(mode), "candidate must be a regular file")
    return "100755" if mode & stat.S_IXUSR else "100644"


def staged_entries(root: Path) -> dict[str, tuple[str, str]]:
    """Read actual stage-zero index modes and object IDs, rejecting conflicts."""
    reject_intent_to_add(root)
    entries = {}
    for raw in git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if not raw:
            continue
        meta, name = raw.split(b"\t", 1)
        mode, oid, stage = meta.decode("ascii").split()
        require(stage == "0", "unmerged index entry")
        entries[os.fsdecode(name)] = (mode, oid)
    return entries


def verify_candidate(
    root: Path, lease: dict[str, Any], *, staged: bool = False
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    require(
        not any(k in os.environ for k in FORBIDDEN_ENV),
        "execution environment override present",
    )
    require(
        Path(git_text(root, "rev-parse", "--show-toplevel")).resolve() == root,
        "incorrect worktree",
    )
    require(Path(lease["worktree"]).resolve() == root, "lease worktree mismatch")
    require(
        lease["state"] == "PATCH_APPLIED" and bool(lease["lease_id"]),
        "fresh applied-patch lease required",
    )
    require(
        bool(lease["holder"]) and bool(lease["coordinator"]),
        "writer authority not recorded",
    )
    reject_intent_to_add(root)
    ident = identity(root)
    require(
        bool(ident["branch"]) and ident["branch"] not in {"main", "master"},
        "protected or detached branch",
    )
    require(
        all(ident[k] == lease[k] for k in ("branch", "head", "tree", "base")),
        "lease Git identity mismatch",
    )
    if not staged:
        require(
            ident["index_sha256"] == lease.get("index_sha256"), "initial index drift"
        )
        require(
            not git(root, "diff", "--cached", "--name-only", "-z"),
            "pre-staged candidate prohibited",
        )
    scope = lease["allowlist"]
    require(
        isinstance(scope, list)
        and bool(scope)
        and all(isinstance(x, str) for x in scope)
        and len(set(scope)) == len(scope),
        "invalid exact file allowlist",
    )
    require(changed(root) == set(scope), "candidate changes differ from allowlist")
    require(
        CONFIG not in scope
        and (root / CONFIG).is_file()
        and not (root / CONFIG).is_symlink(),
        "canonical hook configuration change requires separate review",
    )
    require(
        (root / CONFIG).read_bytes() == git(root, "show", f"HEAD:{CONFIG}"),
        "canonical hook configuration differs from HEAD",
    )
    cfg = subprocess.run(
        git_command("config", "--get", "core.hooksPath"),
        cwd=root,
        capture_output=True,
        check=False,
    )
    require(cfg.returncode == 1, "custom or indeterminate hooks path")
    hook = root / git_text(root, "rev-parse", "--git-path", "hooks/pre-commit")
    require(
        hook.is_file() and not hook.is_symlink() and os.access(hook, os.X_OK),
        "installed executable pre-commit hook required",
    )
    candidate = {}
    modes = {}
    for name in scope:
        p = path_at(root, name)
        require(
            p.is_file() and not p.is_symlink(),
            "G2 requires regular candidate files; deletions require separate handling",
        )
        candidate[name] = digest(p)
        modes[name] = git_mode(p)
    require(candidate == lease["candidate_sha256"], "candidate content drift")
    require(
        modes == lease.get("candidate_modes"),
        "candidate Git mode drift or missing mode evidence",
    )
    if staged:
        require(
            names(git(root, "diff", "--cached", "--name-only", "--no-renames", "-z"))
            == set(scope),
            "staged scope mismatch",
        )
        entries = staged_entries(root)
        for name in scope:
            require(name in entries, "candidate missing from index")
            mode, oid = entries[name]
            require(mode == modes[name], "staged Git mode mismatch")
            require(
                sha(git(root, "cat-file", "blob", oid)) == candidate[name],
                "staged blob mismatch",
            )
    return ident, snapshot(root), sorted(scope)


def verify_staged(root: Path, lease: dict[str, Any]) -> dict[str, Any]:
    """Read-only exact staged comparison; no stage, commit or approval authority."""
    ident, _, scope = verify_candidate(root.resolve(), lease, staged=True)
    entries = staged_entries(root.resolve())
    return {
        "identity": ident,
        "candidate_sha256": lease["candidate_sha256"],
        "candidate_modes": lease["candidate_modes"],
        "index_objects": {
            name: {"mode": entries[name][0], "oid": entries[name][1]} for name in scope
        },
        "staged_matches_candidate": True,
        "checkpoint_verified": False,
        "independent_review_complete": False,
    }


def run_readiness(root: Path, lease: dict[str, Any], receipt: Path) -> None:
    """Two clean pinned-hook passes; stop on any visible drift, never stage."""
    root = root.resolve()
    require(isinstance(lease, dict), "invalid lease object")
    receipt = external_path(receipt)
    require(
        not receipt.is_relative_to(root)
        and not any(
            (p / ".git").exists() for p in (receipt.parent, *receipt.parent.parents)
        ),
        "receipt must be outside Git worktrees",
    )
    require(receipt.parent.is_dir(), "receipt parent must already exist")
    fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:

        def emit(state: str, **fields: Any) -> None:
            stream.write(
                json.dumps(
                    {"state": state, "lease_id": lease.get("lease_id"), **fields}
                )
                + "\n"
            )
            stream.flush()
            os.fsync(stream.fileno())

        emit(
            "STARTED",
            checkpoint_verified=False,
            tests_verified=False,
            independent_review_complete=False,
            limitations="Git-visible tracked/nonignored paths only; not a sandbox, live remote-base attestation, lease authentication, installed-hook authentication or release authority. Coordinator verifies live base and exclusive writer.",
        )
        try:
            ident, before, scope = verify_candidate(root, lease)
            emit(
                "PREFLIGHTED",
                identity=ident,
                candidate_sha256=lease["candidate_sha256"],
                candidate_modes=lease["candidate_modes"],
                config_sha256=digest(root / CONFIG),
            )
            command = [
                sys.executable,
                "-I",
                "-m",
                "pre_commit",
                "run",
                "--config",
                CONFIG,
                "--hook-stage",
                "pre-commit",
                "--files",
                *scope,
            ]
            for attempt in (1, 2):
                result = subprocess.run(
                    command,
                    cwd=root,
                    env=hook_environment(root),
                    capture_output=True,
                    check=False,
                )
                log = receipt.with_name(receipt.name + f".pass{attempt}.log")
                logfd = os.open(
                    log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                )
                with os.fdopen(logfd, "wb") as out:
                    out.write(result.stdout + result.stderr)
                    out.flush()
                    os.fsync(out.fileno())
                after = snapshot(root)
                drift = sorted(
                    k
                    for k in before.keys() | after.keys()
                    if before.get(k) != after.get(k)
                )
                same_identity = identity(root) == ident
                emit(
                    "HOOK_PASS_OBSERVED",
                    pass_number=attempt,
                    command=command,
                    exit_code=result.returncode,
                    log_sha256=digest(log),
                    drift=drift,
                    index_and_identity_unchanged=same_identity,
                )
                require(
                    same_identity and not drift,
                    "hook changed candidate, index or worktree; preserve state and revoke lease",
                )
                require(result.returncode == 0, "canonical pre-commit readiness failed")
                require(changed(root) == set(scope), "scope drift after hook pass")
            emit(
                "READY_FOR_FINAL_BYTE_TESTS",
                candidate_sha256=lease["candidate_sha256"],
                candidate_modes=lease["candidate_modes"],
                identity=ident,
                checkpoint_verified=False,
                tests_verified=False,
                independent_review_complete=False,
            )
        except BaseException as exc:
            emit(
                "STOPPED_RECONCILIATION_REQUIRED",
                error_type=type(exc).__name__,
                message="readiness stopped; preserve evidence and reconcile",
            )
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", type=Path, required=True)
    parser.add_argument("--lease", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument(
        "--verify-staged",
        action="store_true",
        help="read-only staged comparison instead of hooks",
    )
    args = parser.parse_args()
    try:
        lease = strict_json(read_regular(external_path(args.lease)))
        require(isinstance(lease, dict), "invalid lease object")
        if args.verify_staged:
            proof = verify_staged(args.worktree, lease)
            path = external_path(args.receipt)
            root = args.worktree.resolve()
            require(
                not path.is_relative_to(root)
                and not any((p / ".git").exists() for p in path.parents),
                "receipt must be outside Git worktrees",
            )
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(proof, out, sort_keys=True)
                out.write("\n")
                out.flush()
                os.fsync(out.fileno())
            print("STAGED_MATCHES_CANDIDATE — no commit or approval")
            return 0
        run_readiness(args.worktree, lease, args.receipt)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ReadinessError,
        subprocess.CalledProcessError,
    ):
        print(
            "STOP: checkpoint readiness refused; preserve evidence and reconcile",
            file=sys.stderr,
        )
        return 1
    print("READY_FOR_FINAL_BYTE_TESTS — no staging or commit performed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
