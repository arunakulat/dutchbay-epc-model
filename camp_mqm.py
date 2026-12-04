#!/usr/bin/env python3
"""CAMP-MQM: guarded queue monitor and exact-object solo merge executor.

Monitor is read-only toward GitHub. A coordinator must independently qualify
each approval packet; the controller is not a semantic reviewer. Execution is
disabled until this controller is on protected main. No train assembly,
draft promotion, automatic approval, branch deletion, or venv mutation.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scripts.ci.check_pr_review_pair import declared_class, evaluate, parse_record

EPC = "arunakulat/dutchbay-epc-model"
RAG = "arunakulat/DutchBay_RAG"
ROOT = Path(__file__).resolve().parent
SHA = re.compile(r"[0-9a-f]{40}")
AUTHORITY = re.compile(
    r"https://github\.com/arunakulat/dutchbay-epc-model/issues/1713#issuecomment-[0-9]+"
)
DEFAULT_STATE = Path.home() / ".local/state/dutchbay/camp-mqm"


class Blocked(RuntimeError):
    """Evidence missing or a policy gate not satisfied."""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise Blocked(reason)


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def command(*args: str, timeout: int = 120) -> str:
    # No shell, inherited git overrides, interactive auth or replacement refs.
    env = {
        key: val
        for key, val in os.environ.items()
        if not key.startswith("GIT_CONFIG_")
        and key
        not in {
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_COMMON_DIR",
            "GIT_CONFIG_PARAMETERS",
        }
    }
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_GRAFT_FILE="/dev/null",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="core.commitGraph",
        GIT_CONFIG_VALUE_0="false",
        GH_PROMPT_DISABLED="1",
        GIT_TERMINAL_PROMPT="0",
    )
    result = subprocess.run(
        args,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    require(result.returncode == 0, f"{args[0]} {args[1]} exit {result.returncode}")
    return result.stdout


def api(repo: str, suffix: str, paged: bool = False) -> Any:
    flags = ("--paginate", "--slurp") if paged else ()
    value = json.loads(command("gh", "api", f"repos/{repo}/{suffix}", *flags))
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


def snapshot(number: int) -> dict[str, Any]:
    pr = api(EPC, f"pulls/{number}")
    require(pr["number"] == number, "Wrong PR identity")
    comments = api(EPC, f"issues/{number}/comments", paged=True)
    commits = api(EPC, f"pulls/{number}/commits", paged=True)
    return {
        "schema": "camp-mqm.snapshot.v1",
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
        "comments": comments,
        "commits": commits,
    }


def verified_records(snap: dict[str, Any], tree: str) -> None:
    require(
        snap["risk"] in {"R2", "R3"},
        "Initial executor supports R2/R3 review pairs only",
    )
    rc, _ = evaluate(
        snap["body"],
        snap["pr"],
        snap["head"],
        snap["commits"],
        snap["comments"],
        author=snap["author"],
        head_ref=snap["head_ref"],
    )
    require(rc == 0, "Canonical review-pair check failed")
    # Recheck ALL exact-head records, not only the pair selected by CI.
    for comment in snap["comments"]:
        record, _ = parse_record(comment)
        if record is None or record["Commit"] != snap["head"]:
            continue
        require(comment["created_at"] == comment["updated_at"], "Edited review record")
        body = comment["body"].replace("\r\n", "\n")
        marks = list(re.finditer(r"^[ \t]*8<[^\n]*$", body, re.MULTILINE))
        require(len(marks) == 2, "Ambiguous review block")
        block = (body[marks[0].end() : marks[1].start()].strip("\n") + "\n").encode()
        path = re.search(
            r"Durable record: " + chr(96) + r"([^" + chr(96) + r"]+)" + chr(96), body
        )
        require(path is not None, "Durable reviewer file unspecified")
        assert path is not None
        file = Path(path.group(1))
        require(
            file.is_absolute() and file.is_file() and file.stat().st_size <= 2_000_000,
            "Missing or oversized durable reviewer file",
        )
        require(file.read_bytes() == block, "Reviewer durable bytes mismatch")
        require(snap["base"].encode() in block, "Review base not bound")
        require(tree.encode() in block, "Review tree not bound")
        require(
            re.search(rb"subject_manifest_sha256:.*[0-9a-f]{64}", block) is not None,
            "Review manifest digest absent",
        )


def approval_valid(packet: dict[str, Any], snap: dict[str, Any]) -> None:
    require(packet.get("schema") == "camp-mqm.approval.v1", "Unknown approval schema")
    require(packet.get("approved") is True, "Coordinator approval missing")
    require(packet.get("snapshot_sha256") == digest(snap), "Approval snapshot changed")
    require(
        packet.get("repo") == snap["repo"]
        and packet.get("pr") == snap["pr"]
        and packet.get("head") == snap["head"]
        and packet.get("base") == snap["base"],
        "Approval identity mismatch",
    )
    require(
        isinstance(packet.get("coordinator"), str)
        and bool(packet["coordinator"].strip()),
        "Coordinator identity missing",
    )
    receipt = packet.get("authority_receipt")
    require(
        isinstance(receipt, str) and AUTHORITY.fullmatch(receipt) is not None,
        "Missing owner authority receipt",
    )
    expires = dt.datetime.fromisoformat(packet["expires_at"])
    require(
        expires.tzinfo is not None and dt.datetime.now(dt.timezone.utc) < expires,
        "Approval expired or timezone missing",
    )
    require(
        packet.get("semantic_gates_verified") is True,
        "Independent coordinator must attest non-CI gates and reviewer independence",
    )
    require(
        packet.get("merge_message_verified") is True,
        "Merge-boundary message not independently verified",
    )
    require(packet.get("custody_verified") is True, "Merge lease not reconciled")


def solo_shape(snap: dict[str, Any]) -> None:
    require(snap["state"] == "open" and snap["draft"] is False, "Not an open Ready PR")
    require(
        snap["base_ref"] == "main" and snap["head_repo"] == EPC, "Unexpected repo/base"
    )
    require(not snap["head_ref"].startswith("train/"), "Train landing not implemented")
    require(
        snap["author"] != "dependabot[bot]",
        "Dependency audit requires separate workflow",
    )
    require(
        all(SHA.fullmatch(snap[key]) is not None for key in ("head", "base")),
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


def log(state: Path, event: str, **fields: Any) -> None:
    line = canonical({"at": now(), "event": event, **fields}) + b"\n"
    with (state / "events.jsonl").open("ab") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def sync_dir(state: Path) -> None:
    fd = os.open(state, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def lock(state: Path) -> Iterator[None]:
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "controller.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Blocked("Controller already owns this state directory") from exc
        yield


def execute(state: Path, packet: dict[str, Any]) -> str:
    require(not (state / "PAUSE").exists(), "Emergency pause")
    require(
        not (state / "pending.json").exists(),
        "Unresolved merge intent; reconcile manually",
    )
    require(
        ROOT == Path(command("git", "rev-parse", "--show-toplevel").strip()).resolve(),
        "Run from controller repository root",
    )
    origin = command("git", "remote", "get-url", "origin").strip()
    require(
        origin
        in {
            f"https://github.com/{EPC}.git",
            f"https://github.com/{EPC}",
            f"git@github.com:{EPC}.git",
        },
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
    # A draft/untracked controller can monitor but cannot submit a merge.
    require(
        command("git", "show", f"{base}:camp_mqm.py") == Path(__file__).read_text(),
        "Controller bytes not on current protected main",
    )
    snap = snapshot(int(packet["pr"]))
    solo_shape(snap)
    approval_valid(packet, snap)
    require(snap["base"] == base, "Current main differs from approved base")
    receipt = str(packet["authority_receipt"]).rsplit("-", 1)[-1]
    auth = api(EPC, f"issues/comments/{receipt}")
    require(
        auth.get("issue_url", "").endswith("/issues/1713")
        and auth.get("created_at") == auth.get("updated_at"),
        "Authority receipt changed",
    )
    number = str(snap["pr"])
    checks = json.loads(
        command(
            "gh",
            "pr",
            "checks",
            number,
            "-R",
            EPC,
            "--required",
            "--json",
            "name,bucket",
        )
    )
    require(
        bool(checks) and all(c["bucket"] == "pass" for c in checks),
        "Required CI not green",
    )
    names = {c["name"] for c in checks}
    require(
        {"Independent review (RECRUIT-01)", "Test Summary"}.issubset(names),
        "Exact Ready review/full-suite gates absent",
    )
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
    verified_records(snap, tree)
    require(
        remote_main() == base and digest(snapshot(int(number))) == digest(snap),
        "Last-moment base or approval evidence changed",
    )
    require(not (state / "PAUSE").exists(), "Emergency pause before merge")
    intent = {
        "repo": EPC,
        "pr": snap["pr"],
        "base": base,
        "head": snap["head"],
        "tree": tree,
        "approval_sha256": digest(packet),
        "at": now(),
    }
    with (state / "pending.json").open("xb") as handle:
        handle.write(canonical(intent))
        handle.flush()
        os.fsync(handle.fileno())
    sync_dir(state)
    log(state, "MERGE_INTENT", **intent)
    # No retries on an unknown outcome; pending.json remains for reconciliation.
    command(
        "gh",
        "pr",
        "merge",
        number,
        "-R",
        EPC,
        "--rebase",
        "--match-head-commit",
        snap["head"],
        timeout=180,
    )
    landed = api(EPC, f"pulls/{number}")
    sha = landed["merge_commit_sha"]
    require(
        landed["merged"] and isinstance(sha, str) and SHA.fullmatch(sha) is not None,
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
    require(
        command("git", "show", "-s", "--format=%P", sha).strip() == base,
        "Landing parent mismatch",
    )
    require(
        command("git", "rev-parse", f"{sha}^{{tree}}").strip() == tree,
        "Landing tree mismatch",
    )
    log(state, "LANDING_VERIFIED", pr=snap["pr"], commit=sha, tree=tree, base=base)
    (state / "pending.json").unlink()
    sync_dir(state)
    return str(sha)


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
    state = args.state.expanduser().resolve()
    protected = Path("/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv").resolve()
    try:
        require(not state.is_relative_to(ROOT), "State must be outside checkout")
        require(
            not state.is_relative_to(protected), "Protected runtime cannot hold state"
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
        with lock(state):
            if args.action == "execute":
                packet = json.loads(args.approval.read_text())
                try:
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
            require(args.interval >= 15, "Monitor interval must be at least 15 seconds")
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
                except (
                    Blocked,
                    OSError,
                    ValueError,
                    KeyError,
                    subprocess.SubprocessError,
                ) as exc:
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
    except (Blocked, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
