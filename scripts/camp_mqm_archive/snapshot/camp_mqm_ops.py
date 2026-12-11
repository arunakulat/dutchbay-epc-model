#!/usr/bin/env python3
"""Mac-only CAMP-MQM operations. No autonomous semantic approval.

The daemon polls continuously outside the controller lock and consumes explicit
coordinator action packets from a local inbox under the lock. It never
manufactures review evidence, never re-executes an action whose effect may be
ambiguous, and quarantines malformed packets exactly once with their raw bytes.
Every external write goes through ``camp_mqm.mutate``, which live-authenticates
the pinned owner authority receipt. Reviewer launch fails closed on this host
because reviewer isolation cannot be enforced (see ``reviewer_isolation``).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import itertools
import json
import os
import plistlib
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import camp_mqm as core
import camp_mqm_boundary as boundary
import camp_mqm_broker as broker
import camp_mqm_evidence as evidence

if Path(core.__file__).resolve().parent != Path(__file__).resolve().parent:
    raise ImportError("camp_mqm resolved outside the frozen release directory")
core.register_loaded("camp_mqm_ops.py", Path(__file__))

STATE = core.DEFAULT_STATE
LOCAL = core.LOCAL
ROOT = core.ROOT
PYTHON = core.PYTHON
AUTH = core.AUTH
LABEL = "local.dutchbay.camp-mqm"
AGY = Path.home() / ".local/bin/agy"
#: Reviewer sandboxes live outside controller STATE (never beside activation.json or inbox/).
REVIEW_ROOT = Path.home() / ".local/state/dutchbay/camp-mqm-review-sandboxes"
ACTION_SCHEMA = "camp-mqm.action.v2"
RECRUIT_SCHEMA = "camp-mqm.recruit.v2"
TRAIN_BRANCH = re.compile(r"train/[0-9]{4}-[0-9]{2}-[0-9]{2}-[1-9][0-9]*")
AUTHOR = re.compile(r"[^<>\s][^<>\x00-\x1f\x7f]* <[^<>\s]+@[^<>\s]+>")
TRAIN_RECORD = re.compile(r"[1-9][0-9]*:[0-9a-f]{40}:[0-9a-f]{40}:[0-9a-f]{40}")
LIFECYCLE = frozenset(
    {"PLANNED", "RUNNING", "COMPLETED", "FAILED", "INTERRUPTED", "UNKNOWN"}
)


def write_json(path: Path, obj: Any) -> None:
    """Generic state update; the queue requires a fresh serialized observation."""
    core.require(path.name != "queue.json", "Queue publication requires observe_queues")
    _write_json_atomic(path, obj)


def _write_json_atomic(
    path: Path, obj: Any, *, before_replace: Callable[[], None] | None = None
) -> None:
    """Atomic descriptor-relative state update; reject existing unsafe targets."""
    core.local_name(path.name)
    data = core.canonical(obj) + b"\n"
    with core.owned_directory(path.parent) as directory:

        def check_existing() -> None:
            try:
                fd = os.open(
                    path.name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=directory,
                )
            except FileNotFoundError:
                return
            try:
                core.regular_at(directory, path.name, fd)
            finally:
                os.close(fd)

        check_existing()
        temp = f".{path.name}.{secrets.token_hex(16)}.tmp"
        fd = os.open(
            temp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        try:
            try:
                core.regular_at(directory, temp, fd)
                core.journal_bytes(fd, data)
                os.fsync(fd)
                check_existing()
                core.regular_at(directory, temp, fd)
                if before_replace is not None:
                    before_replace()
                os.replace(temp, path.name, src_dir_fd=directory, dst_dir_fd=directory)
                core.regular_at(directory, path.name, fd)
                os.fsync(directory)
            finally:
                os.close(fd)
        finally:
            try:
                os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass


def read_json(path: Path) -> dict[str, Any]:
    raw, _ = _capture_packet(path)
    try:
        value = core.strict_json(raw)
    except ValueError as exc:
        raise core.Blocked(f"{path.name} is not valid JSON") from exc
    return core.mapping(value, f"{path.name} must hold a JSON object")


def git(*args: str) -> str:
    return core.command("git", *args, timeout=180)


def git_bytes(*args: str) -> bytes:
    return core.command_bytes("git", *args, timeout=180)


def suffix_of(branch: str) -> str:
    return branch.split("/", 1)[1]


def authorize(packet: Any, action: str, *, activation: bool = True) -> dict[str, Any]:
    """Common action gate: schema, bounded window, live authority, activation."""
    core.require_mutation_qualification()
    core.require(isinstance(packet, dict), "Action packet must be an object")
    core.require(
        packet.get("schema") == ACTION_SCHEMA and packet.get("action") == action,
        "Wrong action packet",
    )
    core.require(packet.get("approved") is True, "Coordinator action not approved")
    core.require(
        isinstance(packet.get("coordinator"), str)
        and bool(packet["coordinator"].strip()),
        "Coordinator identity missing",
    )
    core.bounded_window(packet)
    core.require(not (STATE / "PAUSE").exists(), "Emergency pause")
    core.require(not (STATE / "pending.json").exists(), "Unresolved landing intent")
    authority = core.authenticate_authority(packet.get("owner_authority"))
    result: dict[str, Any] = {"authority": authority}
    if activation:
        result["activation"] = core.local_activation(STATE)
        core.bind_activated_coordinator(result["activation"], packet)
        core.reserve_signed_action(STATE, result["activation"], packet)
    return result


def approval(packet: Any, action: str) -> dict[str, Any]:
    return authorize(packet, action)


# --------------------------------------------------------------------------- cars and trains
def admissible_car(snap: dict[str, Any], base: str) -> dict[str, Any]:
    core.require(snap["state"] == "open" and snap["draft"] is True, "Car must be draft")
    core.require(
        snap["base"] == base
        and snap["base_ref"] == "main"
        and snap["head_repo"] == core.EPC,
        "Car base or repository mismatch",
    )
    core.require(
        snap["risk"] in {"R2", "R3"} and not snap["head_ref"].startswith("train/"),
        "Unsupported car risk or nested train",
    )
    core.require(
        snap["author"] != "dependabot[bot]", "Dependency audit required; solo only"
    )
    # A conservative train builder accepts explicitly zero-KPI cars only.
    core.require(
        re.search(r"(?im)KPI impact:\s*(?:\*\*)?none\b", snap["body"]) is not None,
        "Explicit zero-KPI declaration absent",
    )
    core.adverse_gate(snap)
    git("fetch", "origin", f"refs/pull/{snap['pr']}/head")
    core.require(git("rev-parse", "FETCH_HEAD").strip() == snap["head"], "Car moved")
    core.require(
        git("merge-base", base, snap["head"]).strip() == base,
        "Car needs current-base rebind",
    )
    tree = git("rev-parse", f"{snap['head']}^{{tree}}").strip()
    paths = core.pr_changed_paths(snap["pr"])
    manifest = core.subject_manifest(snap["head"], paths)
    core.verified_records(snap, tree, {"": manifest})
    return {
        "pr": snap["pr"],
        "head": snap["head"],
        "tree": tree,
        "risk": snap["risk"],
        "author_login": snap["author"],
        "paths": paths,
        "subject_manifest_sha256": manifest,
        "snapshot_sha256": core.digest(snap),
    }


def train_shape(cars: list[dict[str, Any]]) -> None:
    core.require(2 <= len(cars) <= 3, "TRAIN-01 requires two or three cars")
    core.require(len({c["pr"] for c in cars}) == len(cars), "Duplicate train car")
    core.require(sum(c["risk"] == "R3" for c in cars) <= 1, "At most one R3 car")
    for left, right in itertools.combinations(cars, 2):
        core.require(not set(left["paths"]) & set(right["paths"]), "Overlapping paths")
        core.require(left["head"] != right["head"], "Duplicate head")


def train_plan() -> dict[str, Any]:
    base = core.remote_main()
    rows = core.inventory(core.EPC)["queue"]
    candidates, blocked = [], []
    # Do not fetch/mutate Git during ordinary discovery. The plan is provisional.
    for row in rows:
        if not row["isDraft"] or row["headRefName"].startswith("train/"):
            continue
        try:
            s = core.snapshot(row["number"])
            rc, reason = core.evaluate(
                s["body"],
                s["pr"],
                s["head"],
                s["commits"],
                s["comments"],
                author=s["author"],
                head_ref=s["head_ref"],
            )
            core.require(s["base"] == base, "Base stale")
            core.require(rc == 0, reason)
            core.require(s["risk"] in {"R2", "R3"}, "Unsupported risk")
            core.require(s["author"] != "dependabot[bot]", "Dependency audit required")
            core.require(
                re.search(r"(?im)KPI impact:\s*(?:\*\*)?none\b", s["body"]) is not None,
                "Zero KPI impact not explicit",
            )
            core.adverse_gate(s)
            candidates.append(
                {
                    "pr": s["pr"],
                    "head": s["head"],
                    "risk": s["risk"],
                    "paths": core.pr_changed_paths(s["pr"]),
                }
            )
        except core.FAIL_CLOSED as exc:
            blocked.append({"pr": row["number"], "reason": str(exc)})
    proposals = []
    for size in (3, 2):
        for combo in itertools.combinations(candidates, size):
            try:
                train_shape(list(combo))
                proposals.append([c["pr"] for c in combo])
            except core.Blocked:
                pass
    return {
        "base": base,
        "candidates": candidates,
        "provisional_trains": proposals,
        "blocked": blocked,
        "limitation": "Import isolation, carry-forward and KPI proof not yet qualified",
    }


def _verify_car_author(author: str, login: str) -> None:
    """The car author must be the car PR author as a squash merge would record it (N-05)."""
    data = json.loads(
        core.command("gh", "api", "-X", "GET", f"users/{quote(login, safe='')}")
    )
    core.require(
        isinstance(data, dict) and data.get("login") == login, "Car author unreadable"
    )
    name, _, email = author.rpartition(" <")
    email = email[:-1]
    noreply = f"{data.get('id')}+{login}@users.noreply.github.com"
    core.require(
        email in {noreply, data.get("email") or noreply}
        and name in {data.get("name") or login, login},
        "Car author is not the car pull request's author",
    )


def _human_comment(comment_id: int, issue: int) -> dict[str, Any]:
    """Validate a specific immutable comment attributed to a trusted User account.

    Account and app metadata do not establish who physically authored the text.
    Action-specific authorization and independent chronology remain unqualified.
    """
    live = core.mapping(
        core.api(core.EPC, f"issues/comments/{comment_id}"),
        "Train comment must be an object",
    )
    user = live.get("user")
    expected_url = (
        f"https://github.com/{core.EPC}/issues/{issue}#issuecomment-{comment_id}"
    )
    core.require(
        type(live.get("id")) is int
        and live["id"] == comment_id
        and live.get("issue_url")
        == f"https://api.github.com/repos/{core.EPC}/issues/{issue}"
        and live.get("html_url") == expected_url
        and live.get("author_association") in core.TRUSTED
        and isinstance(user, dict)
        and user.get("type") == "User"
        and isinstance(user.get("login"), str)
        and bool(user["login"].strip())
        and not user["login"].casefold().endswith("[bot]")
        and type(user.get("id")) is int
        and user["id"] > 0
        and isinstance(live.get("body"), str)
        and bool(live["body"].strip())
        and live.get("created_at") == live.get("updated_at"),
        "Train record comment missing, edited or untrusted",
    )
    core.timestamp(live.get("created_at"), "train comment creation")
    return live


def train_intake(packet: dict[str, Any], issue: int, before: str) -> dict[str, Any]:
    """Prove the focused issue and human tracker receipt predate the authorized build."""
    focused = core.mapping(
        core.api(core.EPC, f"issues/{issue}"), "Train issue must be an object"
    )
    core.require(
        type(focused.get("number")) is int
        and focused["number"] == issue
        and focused.get("state") == "open"
        and "pull_request" not in focused
        and issue != 1353,
        "Invalid train issue",
    )
    url = packet.get("tracker_record")
    found = re.fullmatch(
        r"https://github\.com/arunakulat/dutchbay-epc-model/issues/1353#issuecomment-([1-9][0-9]*)",
        url if isinstance(url, str) else "",
    )
    core.require(found is not None, "Tracker record for the train issue missing")
    assert found is not None
    live = _human_comment(int(found.group(1)), 1353)
    core.require(
        _references(live["body"], issue), "Train issue is not recorded on #1353"
    )
    created = core.timestamp(live["created_at"], "tracker creation")
    opened = core.timestamp(focused.get("created_at"), "train issue creation")
    cutoff = core.timestamp(before, "train build authorization")
    core.require(opened <= created <= cutoff, "Train tracker chronology invalid")
    receipt = {
        "url": url,
        "issue": issue,
        "issue_created_at": focused["created_at"],
        "comment_created_at": live["created_at"],
        "author_id": live["user"]["id"],
        "author_login": live["user"]["login"],
        "performed_via_github_app": live.get("performed_via_github_app"),
        "body_sha256": hashlib.sha256(live["body"].encode()).hexdigest(),
        "build_authorized_at": before,
    }
    return receipt


def _train_record(packet: dict[str, Any], issue: int) -> list[str]:
    """Read the unedited TRAIN_CARS record comment on the focused train issue (N-05)."""
    comment_id = core.exact_int(packet.get("train_record"), "train_record")
    live = _human_comment(comment_id, issue)
    lines = re.findall(
        r"^TRAIN_CARS:[ \t]*([^\r\n]*?)[ \t]*$", live.get("body") or "", re.M
    )
    core.require(len(lines) == 1, "Train record must carry exactly one TRAIN_CARS line")
    records: list[str] = str(lines[0]).split(" ")
    core.require(
        2 <= len(records) <= 3 and all(TRAIN_RECORD.fullmatch(r) for r in records),
        "Malformed TRAIN_CARS record",
    )
    return records


def _car_texts(
    p: dict[str, Any], record: str, pr: int, head: str
) -> tuple[bytes, bytes]:
    number, rec_head, msg_blob, author_blob = record.split(":")
    core.require(
        int(number) == pr and rec_head == head, "Train record order or head mismatch"
    )
    message = core.text(p.get("message"), "Car texts missing")
    author = core.text(p.get("author"), "Car texts missing")
    msg = message.encode("utf-8")
    ident = author.encode("utf-8") + b"\n"
    core.require(
        core.git_blob(msg) == msg_blob, "Car message differs from recorded blob"
    )
    core.require(
        core.git_blob(ident) == author_blob, "Car author differs from recorded blob"
    )
    core.require(AUTHOR.fullmatch(author) is not None, "Invalid car author")
    normalized = core.command_bytes("git", "stripspace", stdin=msg)
    core.require(normalized == msg, "Car message is not stripspace-normal")
    subject = message.split("\n", 1)[0]
    core.require(
        subject.endswith(f" (#{pr})"), "Car subject must end with its PR number"
    )
    core.require(
        core.R18_SUBJECT.fullmatch(subject) is not None, "Car subject does not meet R18"
    )
    return msg, ident


def train_build(packet: dict[str, Any]) -> dict[str, Any]:
    authorize(packet, "train-build")
    base = core.controller_preflight()
    core.require(packet.get("base") == base, "Train base advanced")
    proposed = core.items(packet.get("cars"), "Cars missing")
    core.require(2 <= len(proposed) <= 3, "Cars missing")
    cars = [
        admissible_car(core.snapshot(core.exact_int(c.get("pr"), "pr")), base)
        for c in proposed
    ]
    train_shape(cars)
    core.require(
        packet.get("import_isolation_verified") is True, "Import isolation not verified"
    )
    issue_no = core.exact_int(packet.get("issue"), "issue")
    core.require(issue_no != 1353, "Focused train issue absent")
    issue = core.api(core.EPC, f"issues/{issue_no}")
    core.require(
        issue["state"] == "open" and "pull_request" not in issue, "Invalid train issue"
    )
    intake = train_intake(packet, issue_no, packet["issued_at"])
    records = _train_record(packet, issue_no)
    train_comment = _human_comment(packet["train_record"], issue_no)
    core.require(
        core.timestamp(issue["created_at"], "train issue creation")
        <= core.timestamp(train_comment["created_at"], "car record creation")
        <= core.timestamp(packet["issued_at"], "train build authorization"),
        "Train car record chronology invalid",
    )
    core.require(len(records) == len(cars), "Train record car count differs")
    name = core.text(packet.get("branch"), "Invalid train branch")
    core.require(TRAIN_BRANCH.fullmatch(name) is not None, "Invalid train branch")
    core.require(
        git("check-ref-format", "--branch", name).strip() == name, "Invalid train ref"
    )
    trains = STATE / "trains"
    path = trains / suffix_of(name)
    car_dir = trains / f"{suffix_of(name)}.cars"
    core.require(
        not path.exists() and not car_dir.exists(), "Train path already exists"
    )
    trains.mkdir(mode=0o700, parents=True, exist_ok=True)
    texts = []
    for car, p, record in zip(cars, proposed, records, strict=True):
        core.require(car["head"] == p.get("head"), "Car head changed")
        core.require(
            car["snapshot_sha256"] == p.get("snapshot_sha256"),
            "Car qualification changed",
        )
        msg, ident = _car_texts(p, record, car["pr"], car["head"])
        _verify_car_author(ident.decode().rstrip("\n"), car["author_login"])
        texts.append((msg, ident, record))
    car_dir.mkdir(mode=0o700)
    core.require(core.remote_main() == base, "Main advanced")
    core.mutate(
        STATE,
        "train-worktree-add",
        "git",
        "worktree",
        "add",
        "-b",
        name,
        str(path),
        base,
        packets=(packet,),
    )
    # No push on any failure. The dedicated worktree is retained for inspection.
    for car, (msg, ident, record) in zip(cars, texts, strict=True):
        previous = git("-C", str(path), "rev-parse", "HEAD").strip()
        patch = git_bytes(
            "diff",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            base,
            car["head"],
            "--",
        )
        patch_file = car_dir / f"{car['pr']}.patch"
        patch_file.write_bytes(patch)
        message_file = car_dir / f"{car['pr']}.msg"
        message_file.write_bytes(msg)
        (car_dir / f"{car['pr']}.author").write_bytes(ident)
        core.mutate(
            STATE,
            f"train-apply-{car['pr']}",
            "git",
            "-C",
            str(path),
            "apply",
            "--index",
            str(patch_file),
            packets=(packet,),
        )
        core.mutate(
            STATE,
            f"train-commit-{car['pr']}",
            "git",
            "-C",
            str(path),
            "commit",
            "-q",
            "--no-verify",
            "--cleanup=verbatim",
            "--author",
            ident.decode().rstrip("\n"),
            "-F",
            str(message_file),
            packets=(packet,),
        )
        tip = git("-C", str(path), "rev-parse", "HEAD").strip()
        expected = _raw_diff(base, car["head"])
        actual = _raw_diff(previous, tip)
        core.require(
            bool(expected) and expected == actual, "Train commit not exact car raw diff"
        )
        car["train_commit"] = tip
        car["message"] = msg.decode()
        car["author"] = ident.decode().rstrip("\n")
        car["record"] = record
    tip = git("-C", str(path), "rev-parse", "HEAD").strip()
    result = {
        "base": base,
        "head": tip,
        "branch": name,
        "path": str(path),
        "car_dir": str(car_dir),
        "cars": cars,
        "issue": issue_no,
        "train_record": packet["train_record"],
        "intake": intake,
        "status": "LOCAL_BUILT_NOT_PUBLISHED",
    }
    write_json(trains / f"{suffix_of(name)}.json", result)
    core.log(STATE, "TRAIN_BUILT", **result)
    return result


def _raw_diff(left: str, right: str) -> bytes:
    return git_bytes(
        "diff",
        "--raw",
        "-z",
        "--no-renames",
        "--no-abbrev",
        "--no-ext-diff",
        "--ignore-submodules=none",
        left,
        right,
        "--",
    )


def train_manifest(packet: dict[str, Any]) -> dict[str, Any]:
    name = core.text(packet.get("branch"), "Invalid train branch")
    core.require(TRAIN_BRANCH.fullmatch(name) is not None, "Invalid train branch")
    manifest = read_json(STATE / "trains" / f"{suffix_of(name)}.json")
    core.require(
        manifest["head"] == packet.get("head")
        and manifest["base"] == packet.get("base"),
        "Train manifest mismatch",
    )
    core.require(manifest["branch"] == name, "Train branch mismatch")
    train_shape(manifest["cars"])
    return manifest


def train_owned_path(manifest: dict[str, Any]) -> Path:
    """Bind train publication to its dedicated worktree and canonical origin."""
    branch = core.text(manifest.get("branch"), "Invalid train branch")
    core.require(TRAIN_BRANCH.fullmatch(branch) is not None, "Invalid train branch")
    expected = STATE / "trains" / suffix_of(branch)
    path = Path(core.text(manifest.get("path"), "Train path missing"))
    core.require(
        path == expected
        and path.is_dir()
        and not path.is_symlink()
        and path.resolve() == expected.absolute(),
        "Train path is not the dedicated controller worktree",
    )
    core.require(
        Path(git("-C", str(path), "rev-parse", "--show-toplevel").strip()).resolve()
        == path.resolve()
        and Path(
            git(
                "-C",
                str(path),
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ).strip()
        ).resolve()
        == ROOT / ".git"
        and git("-C", str(path), "branch", "--show-current").strip() == branch,
        "Train repository or checked-out branch mismatch",
    )
    core.require(
        git("-C", str(path), "remote", "get-url", "--all", "origin").splitlines()
        in [[url] for url in core.ORIGINS]
        and git(
            "-C", str(path), "remote", "get-url", "--push", "--all", "origin"
        ).splitlines()
        in [[url] for url in core.ORIGINS],
        "Unexpected train origin or push destination",
    )
    return path


def verify_train(manifest: dict[str, Any]) -> None:
    """Canonical pre-landing check (steward TRAIN-01 step 6), byte-safe."""
    base, head = manifest["base"], manifest["head"]
    intake = manifest["intake"]
    core.require(
        train_intake(
            {"tracker_record": intake["url"]},
            manifest["issue"],
            intake["build_authorized_at"],
        )
        == intake,
        "Train intake receipt changed",
    )
    core.require(
        _train_record(manifest, manifest["issue"])
        == [c["record"] for c in manifest["cars"]],
        "Train car record changed",
    )
    core.require(core.remote_main() == base, "Train base moved; rebuild required")
    core.require(
        not git("rev-list", "--merges", f"{base}..{head}").strip(),
        "Merge commit on train",
    )
    n = len(manifest["cars"])
    core.require(
        git("rev-parse", "--verify", f"{head}~{n}").strip() == base,
        "Wrong train length",
    )
    commits = git("rev-list", "--reverse", f"{base}..{head}").splitlines()
    core.require(len(commits) == n, "Wrong train commit count")
    previous = base
    for car, commit in zip(manifest["cars"], commits, strict=True):
        core.require(commit == car["train_commit"], "Train commit identity changed")
        obj = core.commit_object(commit)
        core.require(obj["parents"] == [previous], "Train is not linear")
        remote = git(
            "ls-remote", "--exit-code", "origin", f"refs/pull/{car['pr']}/head"
        ).strip()
        core.require(
            remote == f"{car['head']}\trefs/pull/{car['pr']}/head", "Car PR head moved"
        )
        live = admissible_car(core.snapshot(car["pr"]), base)
        core.require(
            live["head"] == car["head"]
            and live["snapshot_sha256"] == car["snapshot_sha256"],
            "Car head or review record changed",
        )
        expected = _raw_diff(base, car["head"])
        core.require(
            bool(expected) and expected == _raw_diff(previous, commit),
            "Train raw diff mismatch",
        )
        _, _, msg_blob, author_blob = car["record"].split(":")
        core.require(obj["message_blob"] == msg_blob, "Train message mismatch")
        core.require(
            core.git_blob(obj["author"].encode() + b"\n") == author_blob,
            "Train author mismatch",
        )
        core.require(
            obj["message"].split("\n", 1)[0].endswith(f" (#{car['pr']})"),
            "Train subject mismatch",
        )
        previous = commit
    core.require(previous == head, "Wrong train head")


def kpi_proof(manifest: dict[str, Any]) -> dict[str, Any]:
    """Run the pinned canonical KPI block verbatim with repository hooks disabled."""
    base, head = manifest["base"], manifest["head"]
    skill = git_bytes("show", f"{base}:.agents/skills/steward/SKILL.md").decode("utf-8")
    blocks = [
        b
        for b in re.findall(
            r"(?ms)^   \x60\x60\x60bash\n(.*?)^   \x60\x60\x60\s*$", skill
        )
        if 'echo "TRAIN-01 KPI check: OK"' in b
    ]
    core.require(len(blocks) == 1, "Canonical KPI verification block not unique")
    script = (
        "\n".join(
            line[3:] if line.startswith("   ") else line
            for line in blocks[0].splitlines()
        )
        + "\n"
    )
    core.require(
        hashlib.sha256(script.encode()).hexdigest() == core.KPI_BLOCK_SHA256,
        "Canonical KPI block changed since qualification; requalify the controller",
    )
    trains = STATE / "trains"
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    evidence = trains / f"{suffix_of(manifest['branch'])}.kpi.{stamp}.log"
    # The block resets GIT_CONFIG_COUNT, so hooks are disabled through a controller-owned
    # global config instead (git_preflight proves no repository-local hooksPath exists).
    gitconfig = trains / "kpi.gitconfig"
    gitconfig.write_bytes(b"[core]\n\thooksPath = /dev/null\n\tfsmonitor = false\n")
    env = core.controlled_env()
    env.update(
        REFERENCE_SHA=base,
        TRAIN_SHA=head,
        DUTCHBAY_VENV=str(core.PROTECTED_VENV),
        PYTHONDONTWRITEBYTECODE="1",
        GIT_CONFIG_GLOBAL=str(gitconfig),
        GIT_CONFIG_NOSYSTEM="1",
    )
    with evidence.open("xb") as f:
        result = subprocess.run(
            ["/bin/bash", "-c", script],
            cwd=ROOT,
            env=env,
            stdout=f,
            stderr=subprocess.STDOUT,
            timeout=1800,
            check=False,
        )
    data = evidence.read_bytes()
    core.require(
        result.returncode == 0 and b"TRAIN-01 KPI check: OK" in data,
        "Canonical KPI check failed",
    )
    return {
        "base": base,
        "head": head,
        "path": str(evidence),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _references(text: str, number: int) -> bool:
    return bool(
        re.search(rf"(?<![\w#])#{number}\b", text)
        or re.search(rf"/issues/{number}(?![A-Za-z0-9_-])", text)
    )


def intake_body(
    *, issue: int, base: str, sweep: str, risk: str, cars: str, kpi: str
) -> str:
    """PR body carrying INTAKE-01 fields and a VERIFY-01 receipts table (N-04)."""
    return (
        f"Work item: #{issue}\n"
        f"Base SHA: {base}\n"
        f"Open PR sweep: {sweep}\n"
        f"Recorded before edits: yes (train issue #{issue}, recorded on #1353 before build)\n"
        f"Risk class: {risk}\n\n"
        f"TRAIN-01 cars (queue order): {cars}\n\n"
        "## Verification receipts\n\n"
        "| Check | Command | Result |\n"
        "|---|---|---|\n"
        "| TRAIN-01 pre-landing check | camp_mqm_ops verify_train (byte-safe raw diff, message/author blobs) | pass |\n"
        f"| TRAIN-01 KPI check | canonical steward KPI block (pinned {core.KPI_BLOCK_SHA256[:12]}) | pass; log sha256 {kpi} |\n"
        "| Full suite | required Test Summary on the ready train head | not run - runs once on this ready PR |\n"
        "| Independent review (RECRUIT-01) | module 3 section 8 carry-forward per car | not run - lanes post per-car records on this PR |\n"
    )


def intake_body_ok(
    body: str, issue: int, open_prs: list[int], number: int | None = None
) -> None:
    core.require(
        re.findall(r"^Work item:[ \t]*#([1-9][0-9]*)[ \t]*$", body, re.M)
        == [str(issue)],
        "Body must name exactly one focused work item",
    )
    core.require(
        re.search(r"^Base SHA:[ \t]*[0-9a-f]{40}[ \t]*$", body, re.M) is not None,
        "Base SHA absent",
    )
    sweep = re.search(r"^Open PR sweep:[ \t]*([^\r\n]+)$", body, re.M)
    core.require(sweep is not None, "Open PR sweep absent")
    assert sweep is not None
    missing = [
        n for n in open_prs if n != number and not _references(sweep.group(1), n)
    ]
    core.require(not missing, f"Open PR sweep omits {missing}")
    recorded = re.search(r"^Recorded before edits:[ \t]*([^\r\n]+)$", body, re.M)
    core.require(
        recorded is not None and _references(recorded.group(1), issue),
        "Recorded-before-edits citation absent",
    )
    table = re.search(
        r"(?m)^## Verification receipts\n\n\| Check \|[^\n]*\| Result \|\n\|[-| ]+\|\n((?:\|[^\n]*\|\n)+)",
        body,
    )
    core.require(table is not None, "Receipts table absent")
    assert table is not None
    for row in table.group(1).splitlines():
        result = row.strip("|").split("|")[-1].strip().strip("`*_").lower()
        core.require(
            result not in {"", "...", "-", "n/a", "none", "tbd", "todo", "?"},
            "Silent receipt",
        )


def _ledger(path: Path) -> dict[str, Any]:
    if path.exists():
        ledger = read_json(path)
        ambiguous = [k for k, v in ledger["steps"].items() if v == "intent"]
        core.require(
            not ambiguous,
            f"Write outcome ambiguous for {ambiguous}; reconcile manually",
        )
        return ledger
    ledger = {"steps": {}, "created": core.now()}
    core.write_exclusive(path, ledger)
    return ledger


def _step(
    path: Path,
    ledger: dict[str, Any],
    step: str,
    *args: str,
    packets: tuple[dict[str, Any], ...],
) -> str | None:
    """Run one external write once: journal intent durably, then mark done."""
    if ledger["steps"].get(step) == "done":
        return None

    def record_intent() -> None:
        ledger["steps"][step] = "intent"
        write_json(path, ledger)

    out = core.mutate(STATE, step, *args, on_intent=record_intent, packets=packets)
    ledger["steps"][step] = "done"
    write_json(path, ledger)
    return out


def train_publish(packet: dict[str, Any]) -> dict[str, Any]:
    authorize(packet, "train-publish")
    manifest = train_manifest(packet)
    core.controller_preflight()
    verify_train(manifest)
    core.require(
        packet.get("import_isolation_verified") is True
        and packet.get("merge_boundary_verified") is True
        and packet.get("coordinator_not_car_writer") is True,
        "Independent train qualification missing",
    )
    path = train_owned_path(manifest)
    core.require(
        git("-C", str(path), "rev-parse", "HEAD").strip() == manifest["head"]
        and not git("-C", str(path), "status", "--porcelain"),
        "Train worktree changed",
    )
    intake = manifest["intake"]
    core.require(
        train_intake(packet, manifest["issue"], intake["build_authorized_at"])
        == intake,
        "Train intake receipt changed",
    )
    proof = kpi_proof(manifest)
    write_json(STATE / "trains" / f"{suffix_of(manifest['branch'])}.kpi.json", proof)
    verify_train(manifest)
    ledger_path = STATE / "trains" / f"{suffix_of(manifest['branch'])}.publish.json"
    ledger = _ledger(ledger_path)
    if ledger["steps"].get("train-push") != "done":
        core.require(
            not git("ls-remote", "origin", f"refs/heads/{manifest['branch']}").strip(),
            "Remote train branch already exists",
        )
    open_prs = sorted(row["number"] for row in core.inventory(core.EPC)["queue"])
    sweep = core.text(packet.get("open_pr_sweep"), "Open PR sweep missing")
    core.require(bool(sweep.strip()), "Open PR sweep missing")
    risk = "R3" if any(c["risk"] == "R3" for c in manifest["cars"]) else "R2"
    cars = ", ".join(f"#{c['pr']} {c['head']}" for c in manifest["cars"])
    body = intake_body(
        issue=manifest["issue"],
        base=manifest["base"],
        sweep=sweep,
        risk=risk,
        cars=cars,
        kpi=proof["sha256"],
    )
    intake_body_ok(body, manifest["issue"], open_prs)
    _step(
        ledger_path,
        ledger,
        "train-push",
        "git",
        "-C",
        str(path),
        "push",
        "origin",
        f"{manifest['head']}:refs/heads/{manifest['branch']}",
        packets=(packet,),
    )
    remote = git("ls-remote", "origin", f"refs/heads/{manifest['branch']}").split()
    core.require(
        remote == [manifest["head"], f"refs/heads/{manifest['branch']}"],
        "Pushed head mismatch",
    )
    # TRAIN-01: the train is opened ready for review so the full suite runs once.
    url = _step(
        ledger_path,
        ledger,
        "train-pr-create",
        "gh",
        "pr",
        "create",
        "-R",
        core.EPC,
        "--base",
        "main",
        "--head",
        manifest["branch"],
        "--title",
        f"train: {manifest['branch']} ({', '.join('#' + str(c['pr']) for c in manifest['cars'])})",
        "--body",
        body,
        packets=(packet,),
    )
    _step(
        ledger_path,
        ledger,
        "train-tracker-comment",
        "gh",
        "issue",
        "comment",
        "1353",
        "-R",
        core.EPC,
        "--body",
        f"CAMP-MQM train issue #{manifest['issue']}; pushed exact head {manifest['head']}; "
        f"canonical KPI proof {proof['sha256']}; per-car module 3 section 8 carry-forward required.",
        packets=(packet,),
    )
    result = {"url": (url or "").strip(), "manifest": manifest, "kpi": proof}
    core.log(STATE, "TRAIN_PUBLISHED", **result)
    return result


def promote(packet: dict[str, Any]) -> dict[str, Any]:
    authorize(packet, "promote")
    base = core.controller_preflight()
    s = core.snapshot(core.exact_int(packet.get("pr"), "pr"))
    core.require(
        s["state"] == "open" and s["draft"] is True and s["base"] == base,
        "Draft base or state changed",
    )
    core.require(
        s["head"] == packet.get("head")
        and core.digest(s) == packet.get("snapshot_sha256"),
        "Draft approval stale",
    )
    core.adverse_gate(s)
    core.require(
        packet.get("semantic_gates_verified") is True
        and packet.get("custody_verified") is True,
        "Coordinator qualification absent",
    )
    git("fetch", "origin", f"refs/pull/{s['pr']}/head")
    core.require(
        git("rev-parse", "FETCH_HEAD").strip() == s["head"], "Draft head moved"
    )
    tree = git("rev-parse", f"{s['head']}^{{tree}}").strip()
    if s["head_ref"].startswith("train/"):
        manifest = train_manifest(
            {"branch": s["head_ref"], "head": s["head"], "base": s["base"]}
        )
        verify_train(manifest)
        core.require(
            core.subject_manifest(s["head"], core.pr_changed_paths(s["pr"]))
            == packet.get("subject_manifest_sha256"),
            "Train approval manifest differs",
        )
        core.verified_records(s, tree, _car_manifests(manifest))
        _kpi_valid(manifest, s["head"], base)
    else:
        core.require(
            len(s["commits"]) == 1
            and [p["sha"] for p in s["commits"][0]["parents"]] == [base],
            "Only current-base single-commit solo promotion is supported",
        )
        manifest_sha = core.subject_manifest(s["head"], core.pr_changed_paths(s["pr"]))
        core.require(
            manifest_sha == packet.get("subject_manifest_sha256"), "Manifest differs"
        )
        core.verified_records(s, tree, {"": manifest_sha})
    core.require(
        core.remote_main() == base
        and core.digest(core.snapshot(s["pr"])) == core.digest(s),
        "Draft moved during qualification",
    )
    core.mutate(
        STATE,
        "promote-ready",
        "gh",
        "pr",
        "ready",
        str(s["pr"]),
        "-R",
        core.EPC,
        packets=(packet,),
    )
    live = core.snapshot(s["pr"])
    core.require(
        live["head"] == s["head"] and live["draft"] is False,
        "Ready promotion not verified",
    )
    result = {"pr": s["pr"], "head": s["head"], "base": base, "lifecycle": "READY"}
    core.log(STATE, "READY_PROMOTED", **result)
    return result


def _car_manifests(manifest: dict[str, Any]) -> dict[str, str]:
    """Per-car subject manifests at the train head (blob identity carries per module 3 §8)."""
    return {
        str(c["pr"]): core.subject_manifest(manifest["head"], c["paths"])
        for c in manifest["cars"]
    }


def _kpi_valid(manifest: dict[str, Any], head: str, base: str) -> None:
    proof = read_json(STATE / "trains" / f"{suffix_of(manifest['branch'])}.kpi.json")
    core.require(
        proof["base"] == base
        and proof["head"] == head
        and hashlib.sha256(Path(proof["path"]).read_bytes()).hexdigest()
        == proof["sha256"],
        "Train KPI evidence missing or changed",
    )


def train_land(packet: dict[str, Any]) -> dict[str, Any]:
    core.require_automatic_landing()
    authorization = authorize(packet, "train-land")
    base = (
        core.controller_preflight()
    )  # N-07: origin, toplevel, primary worktree, clean main
    manifest = train_manifest(packet)
    verify_train(manifest)
    pr = core.snapshot(core.exact_int(packet.get("pr"), "pr"))
    core.require(
        pr["head_ref"] == manifest["branch"]
        and pr["head"] == manifest["head"]
        and pr["base"] == base
        and pr["state"] == "open"
        and pr["draft"] is False,
        "Train PR changed or not Ready",
    )
    core.adverse_gate(pr)
    inner = packet.get("approval")
    core.require(isinstance(inner, dict), "Train approval missing")
    assert isinstance(inner, dict)
    core.approval_valid(inner, pr)
    core.bind_activated_coordinator(authorization["activation"], inner)
    core.reserve_signed_action(STATE, authorization["activation"], inner)
    core.require(
        core.subject_manifest(pr["head"], core.pr_changed_paths(pr["pr"]))
        == inner["subject_manifest_sha256"],
        "Train approval manifest differs",
    )
    bound = [[c["pr"], c["record"]] for c in manifest["cars"]]
    binding = inner["merge_message"]
    core.require(binding.get("train_cars") == bound, "Train messages not bound")
    head_obj = core.commit_object(pr["head"])
    core.require(
        head_obj["message_blob"] == binding["head_message_blob"]
        and head_obj["author"] == binding["head_author"],
        "Train head message differs from approval",
    )
    messages = [
        core.commit_object(c["train_commit"])["message"] for c in manifest["cars"]
    ]
    for text in binding["required_texts"]:
        core.require(
            any(text in m for m in messages),
            f"Merge-boundary text absent from every car message: {text[:80]!r}",
        )
    tree = git("rev-parse", f"{pr['head']}^{{tree}}").strip()
    records = core.verified_records(pr, tree, _car_manifests(manifest))
    core.independence_gate(inner, records)
    _kpi_valid(manifest, pr["head"], base)
    core.required_checks(pr["pr"])
    state = json.loads(
        core.command(
            "gh",
            "pr",
            "view",
            str(pr["pr"]),
            "-R",
            core.EPC,
            "--json",
            "mergeStateStatus,headRefOid,baseRefOid,isDraft",
        )
    )
    core.require(
        state
        == {
            "mergeStateStatus": "CLEAN",
            "headRefOid": pr["head"],
            "baseRefOid": base,
            "isDraft": False,
        },
        "Train not clean",
    )
    verify_train(manifest)
    core.require(
        core.digest(core.snapshot(pr["pr"])) == core.digest(pr)
        and not (STATE / "PAUSE").exists(),
        "Train snapshot changed or paused",
    )
    intent = {
        "pr": pr["pr"],
        "head": pr["head"],
        "base": base,
        "tree": tree,
        "manifest": manifest,
        "at": core.now(),
    }

    def record_intent() -> None:
        core.write_exclusive(STATE / "pending.json", intent)
        core.log(STATE, "TRAIN_MERGE_INTENT", **intent)

    core.mutate(
        STATE,
        "train-rebase-merge",
        "gh",
        "pr",
        "merge",
        str(pr["pr"]),
        "-R",
        core.EPC,
        "--rebase",
        "--match-head-commit",
        pr["head"],
        on_intent=record_intent,
        packets=(packet, inner),
    )
    landed = core.api(core.EPC, f"pulls/{pr['pr']}")
    tip = landed["merge_commit_sha"]
    core.require(
        landed["merged"] is True
        and isinstance(tip, str)
        and core.SHA.fullmatch(tip) is not None,
        "Train not confirmed merged",
    )
    git("fetch", "origin", "refs/heads/main:refs/remotes/origin/main")
    core.require(
        core.remote_main() == tip and git("rev-parse", "origin/main").strip() == tip,
        "Main changed during train landing",
    )
    n = len(manifest["cars"])
    core.require(
        not git("rev-list", "--merges", f"{base}..{tip}").strip()
        and git("rev-parse", "--verify", f"{tip}~{n}").strip() == base,
        "Landed train shape differs",
    )
    commits = git("rev-list", "--reverse", f"{base}..{tip}").splitlines()
    core.require(len(commits) == n, "Landed train length differs")
    previous = base
    for c, commit in zip(manifest["cars"], commits, strict=True):
        got = core.commit_object(commit)
        want = core.commit_object(c["train_commit"])
        core.require(got["parents"] == [previous], "Landed parent mismatch")
        core.require(got["tree"] == want["tree"], "Landed tree mismatch")
        core.require(
            got["message_bytes"] == want["message_bytes"]
            and got["author"] == want["author"],
            "Landed message or author mismatch",
        )
        c["landed"] = commit
        previous = commit
    core.require(previous == tip, "Landed train tip mismatch")
    core.require(
        git("rev-parse", f"{tip}^{{tree}}").strip()
        == git("rev-parse", f"{manifest['head']}^{{tree}}").strip(),
        "Landed final tree mismatch",
    )
    result = {
        "pr": pr["pr"],
        "head": pr["head"],
        "base": base,
        "landed": tip,
        "cars": manifest["cars"],
    }
    core.log(STATE, "TRAIN_LANDING_VERIFIED", **result)
    landed_path = STATE / "trains" / f"{suffix_of(manifest['branch'])}.landed.json"
    core.write_exclusive(landed_path, result)
    (STATE / "pending.json").unlink()
    core.sync_dir(STATE)
    # Close original car PRs only once their exact landed commits have been proven.
    ledger_path = STATE / "trains" / f"{suffix_of(manifest['branch'])}.cars-closed.json"
    ledger = _ledger(ledger_path)
    for c in manifest["cars"]:
        live = core.snapshot(c["pr"])
        core.require(
            live["head"] == c["head"], "Car changed after train landing; preserve it"
        )
        _step(
            ledger_path,
            ledger,
            f"car-{c['pr']}-pointer",
            "gh",
            "pr",
            "comment",
            str(c["pr"]),
            "-R",
            core.EPC,
            "--body",
            f"TRAIN-01: landed via train #{pr['pr']} as {c['landed']}; exact tree/parent/message verification passed.",
            packets=(packet, inner),
        )
        _step(
            ledger_path,
            ledger,
            f"car-{c['pr']}-close",
            "gh",
            "pr",
            "close",
            str(c["pr"]),
            "-R",
            core.EPC,
            packets=(packet, inner),
        )
    return result


# --------------------------------------------------------------------------- reviewers
def reviewer_isolation() -> tuple[bool, list[str]]:
    """Report whether this host can enforce reviewer isolation. It cannot (D-06).

    A prompt, ``--mode plan`` or ``--sandbox`` flag is an application control the
    controller cannot verify. Enforcement would need an OS boundary that denies the
    reviewer process every write outside its own output and every GitHub credential,
    while still permitting its model-provider traffic. That is not available here, so
    reviewer launch fails closed rather than pretending to be sandboxed.
    """
    return False, [
        "the agy reviewer would run as the controller's own uid; the controller applies no "
        "OS-enforced filesystem write denial it can verify",
        "agy needs outbound HTTPS to its model provider; macOS sandbox-exec cannot separate "
        "api.github.com from the provider by hostname, so GitHub writes cannot be denied",
        "GitHub credentials (gh keychain/hosts.yml, SSH agent) are readable by any same-uid "
        "process, so a scrubbed environment is not credential isolation",
        "agy --mode plan / --sandbox enforcement is internal to the host application and "
        "cannot be verified by the controller",
    ]


def _reviewer_env(home: Path) -> dict[str, str]:
    keep = {"HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "SHELL"}
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(
        PATH="/usr/bin:/bin", TMPDIR=str(home / "tmp"), PYTHONDONTWRITEBYTECODE="1"
    )
    return env


def _review_id(run_id: Any) -> str:
    core.require(
        isinstance(run_id, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id) is not None,
        "Invalid reviewer ID",
    )
    assert isinstance(run_id, str)
    return run_id


def _review_directory(run_id: str, *, existing: bool = True) -> Path:
    """Reject path traversal, symlinked roots/lanes and foreign ownership."""
    run_id = _review_id(run_id)
    root = STATE / "reviews"
    for path in (STATE, root):
        if path == root and not existing and not os.path.lexists(path):
            path.mkdir(mode=0o700)
        info = path.lstat()
        core.require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not (info.st_mode & 0o022),
            "Review directory custody invalid",
        )
    out = root / run_id
    if existing:
        info = out.lstat()
        core.require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not (info.st_mode & 0o022),
            "Review lane custody invalid",
        )
        receipt = out / "receipt.json"
        info = receipt.lstat()
        core.require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and not (info.st_mode & 0o022),
            "Review receipt custody invalid",
        )
    return out


def recruit(packet: dict[str, Any]) -> dict[str, Any]:
    """Reserve a review lane; launch only with enforceable isolation (D-01, D-06, N-10)."""
    core.require_mutation_qualification()
    core.require(isinstance(packet, dict), "Recruitment must be an object")
    core.require(
        packet.get("schema") == RECRUIT_SCHEMA and packet.get("approved") is True,
        "Recruitment not authorized",
    )
    core.bounded_window(packet)
    core.authenticate_authority(packet.get("owner_authority"))
    role, scope = packet.get("role"), packet.get("scope")
    run_id = core.text(packet.get("id"), "Invalid reviewer ID")
    core.require(role in {"domain", "assurance"}, "Invalid review lane")
    core.require(scope in {"controller", "pr"}, "Unsupported reviewer scope")
    core.require(
        re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id) is not None,
        "Invalid reviewer ID",
    )
    out = _review_directory(run_id, existing=False)
    core.require(not os.path.lexists(out), "Reviewer ID already used")
    out.mkdir(mode=0o700)
    subject: dict[str, Any]
    if scope == "controller":
        manifest = core.release_manifest()
        subject = {
            "manifest": manifest,
            "subject_manifest_sha256": core.manifest_digest(manifest),
        }
    else:
        subject = {
            "pr": core.exact_int(packet.get("pr"), "pr"),
            "head": packet.get("head"),
            "base": packet.get("base"),
        }
    receipt: dict[str, Any] = {
        "role": role,
        "scope": scope,
        "subject": subject,
        "lifecycle": "PLANNED",
        "planned": core.now(),
    }
    write_json(out / "receipt.json", receipt)
    ok, reasons = reviewer_isolation()
    if not ok:
        receipt.update(
            lifecycle="FAILED",
            failure="REVIEWER_ISOLATION_UNENFORCEABLE",
            reasons=reasons,
            launched=False,
            finished=core.now(),
        )
        write_json(out / "receipt.json", receipt)
        core.log(STATE, "REVIEW_BLOCKED", id=run_id, **receipt)
        raise core.Blocked("REVIEWER_ISOLATION_UNENFORCEABLE: " + "; ".join(reasons))
    sandbox = REVIEW_ROOT / run_id
    core.require(not sandbox.exists(), "Reviewer sandbox already exists")
    (sandbox / "tmp").mkdir(mode=0o700, parents=True)
    target = sandbox / "subject"
    if scope == "controller":
        target.mkdir(mode=0o700)
        for name in core.MANIFEST_FILES:
            shutil.copy2(LOCAL / name, target / name)
            (target / name).chmod(0o400)
        target.chmod(0o500)
    else:
        snap = core.snapshot(subject["pr"])
        core.require(
            snap["head"] == subject["head"] and snap["base"] == subject["base"],
            "PR moved",
        )
        git("fetch", "origin", f"refs/pull/{snap['pr']}/head")
        core.require(
            git("rev-parse", "FETCH_HEAD").strip() == snap["head"], "PR fetch moved"
        )
        core.mutate(
            STATE,
            "review-worktree-add",
            "git",
            "worktree",
            "add",
            "--detach",
            str(target),
            snap["head"],
            packets=(packet,),
        )
    receipt.update(sandbox=str(sandbox), cwd=str(target))
    write_json(out / "receipt.json", receipt)
    with (out / "supervisor.log").open("ab") as logf:
        proc = subprocess.Popen(
            [
                str(PYTHON),
                "-B",
                str(LOCAL / "camp_mqm_ops.py"),
                "review-supervise",
                "--id",
                run_id,
            ],
            cwd=str(LOCAL),
            stdout=logf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    receipt.update(supervisor_pid=proc.pid)
    write_json(out / "receipt.json", receipt)
    core.log(
        STATE,
        "REVIEW_SUPERVISOR_STARTED",
        id=run_id,
        role=role,
        supervisor_pid=proc.pid,
    )
    return {
        "id": run_id,
        "role": role,
        "lifecycle": "PLANNED",
        "supervisor_pid": proc.pid,
    }


def review_command(role: str, brief: str) -> list[str]:
    model = "claude-opus-5-5-high" if role == "domain" else "gemini-4-neon-xhigh"
    effort = "high" if role == "domain" else "xhigh"
    # RECRUIT-01 module 4 §4.1: no CLI print deadline; supervision bounds the run instead.
    return [
        str(AGY),
        "--model",
        model,
        "--effort",
        effort,
        "--mode",
        "plan",
        "--sandbox",
        "--print-timeout",
        "0",
        "--output-format",
        "stream-json",
        "-p",
        brief,
    ]


def review_supervise(
    run_id: str, *, max_seconds: int | None = None, poll: float = 5.0
) -> dict[str, Any]:
    """Supervise one reviewer outside the controller lock, recording module 3 §9 lifecycle."""
    _review_id(run_id)
    core.require_mutation_qualification()
    out = _review_directory(run_id)
    receipt = read_json(out / "receipt.json")
    core.require(receipt.get("lifecycle") == "PLANNED", "Review is not awaiting launch")
    ok, reasons = reviewer_isolation()
    if not ok:
        receipt.update(
            lifecycle="FAILED",
            failure="REVIEWER_ISOLATION_UNENFORCEABLE",
            reasons=reasons,
        )
        write_json(out / "receipt.json", receipt)
        core.log(STATE, "REVIEW_TERMINAL", id=run_id, **receipt)
        raise core.Blocked("REVIEWER_ISOLATION_UNENFORCEABLE")
    brief = (
        f"Independent {receipt['role']} review, RECRUIT-01. Frozen subject: "
        f"{json.dumps(receipt['subject'], sort_keys=True)}. Read-only. Return an ACCEPT or "
        "CHANGES REQUESTED disposition with exact subject identities and executed checks. "
        "No release or merge authorization."
    )
    (out / "brief.txt").write_text(brief)
    cmd = review_command(receipt["role"], brief)
    sandbox = Path(receipt["sandbox"])
    with (
        (out / "stream.jsonl").open("wb") as stdout,
        (out / "stderr.log").open("wb") as stderr,
    ):
        proc = subprocess.Popen(
            cmd,
            cwd=receipt["cwd"],
            stdout=stdout,
            stderr=stderr,
            env=_reviewer_env(sandbox),
            start_new_session=True,
        )
        receipt.update(
            lifecycle="RUNNING", pid=proc.pid, command=cmd, started=core.now()
        )
        write_json(out / "receipt.json", receipt)
        core.log(STATE, "REVIEW_RUNNING", id=run_id, pid=proc.pid)
        deadline = None if max_seconds is None else time.monotonic() + max_seconds
        rc = proc.poll()
        while rc is None and (deadline is None or time.monotonic() < deadline):
            time.sleep(poll)
            rc = proc.poll()
        interrupted = rc is None
        if interrupted:
            proc.terminate()
            try:
                rc = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
    lifecycle = "INTERRUPTED" if interrupted else ("COMPLETED" if rc == 0 else "FAILED")
    receipt.update(
        lifecycle=lifecycle,
        exit=rc,
        stream_sha256=hashlib.sha256((out / "stream.jsonl").read_bytes()).hexdigest(),
        adjudication="OUTPUT_REQUIRES_COORDINATOR_ADJUDICATION",
        finished=core.now(),
    )
    if interrupted:
        receipt["failure"] = "SUPERVISION_DEADLINE"
    write_json(out / "receipt.json", receipt)
    core.log(STATE, "REVIEW_TERMINAL", id=run_id, **receipt)
    return receipt


def _alive(pid: Any) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reconcile_reviews() -> list[str]:
    """Mark reviews whose supervisor died mid-flight INTERRUPTED (N-10). Never kills."""
    changed: list[str] = []
    # Advisory-only monitoring does not rewrite reviewer lifecycle records.
    try:
        core.require_mutation_qualification()
    except core.Blocked:
        return changed
    reviews = STATE / "reviews"
    if not reviews.is_dir() or reviews.is_symlink():
        return changed
    for path in sorted(reviews.glob("*/receipt.json")):
        try:
            lane = _review_directory(path.parent.name)
            core.require(lane / "receipt.json" == path, "Review path mismatch")
            receipt = read_json(path)
        except core.FAIL_CLOSED:
            continue
        lifecycle = receipt.get("lifecycle", receipt.get("state"))
        if lifecycle not in {"PLANNED", "RUNNING", "STARTING"}:
            continue
        owner = receipt.get("supervisor_pid", receipt.get("pid"))
        if owner is None and lifecycle == "PLANNED":
            try:
                planned = core.timestamp(receipt.get("planned"), "planned")
            except core.Blocked:
                continue
            age = dt.datetime.now(dt.timezone.utc) - planned
            if age < dt.timedelta(minutes=10):
                continue  # a recruit under the controller lock may still be preparing
        if _alive(owner) or (lifecycle == "RUNNING" and _alive(receipt.get("pid"))):
            continue
        receipt.update(
            lifecycle="INTERRUPTED", reconciled=core.now(), failure="SUPERVISOR_ABSENT"
        )
        _review_directory(path.parent.name)
        write_json(path, receipt)
        core.log(STATE, "REVIEW_INTERRUPTED", id=path.parent.name, previous=lifecycle)
        changed.append(path.parent.name)
    return changed


# --------------------------------------------------------------------------- cleanup
def cleanup(packet: dict[str, Any]) -> dict[str, Any]:
    authorize(packet, "cleanup")
    core.controller_preflight()
    core.require(
        git("remote", "get-url", "--push", "--all", "origin").splitlines()
        in [[url] for url in core.ORIGINS],
        "Unexpected cleanup push destination",
    )
    number = core.exact_int(packet.get("pr"), "pr")
    pr = core.api(core.EPC, f"pulls/{number}")
    core.require(
        pr.get("merged") is True and bool(pr.get("merged_at")), "PR not merged"
    )
    head, branch, landed = pr["head"]["sha"], pr["head"]["ref"], pr["merge_commit_sha"]
    core.require(
        head == packet.get("head") and landed == packet.get("landed"),
        "Cleanup object mismatch",
    )
    core.require(pr["head"]["repo"]["full_name"] == core.EPC, "Foreign head repository")
    core.require(
        isinstance(branch, str)
        and branch != "main"
        and pr.get("base", {}).get("ref") == "main",
        "Protected or unrelated branch cannot be retired",
    )
    core.require(
        git("check-ref-format", "--branch", branch).strip() == branch,
        "Invalid branch name",
    )
    ledger_dir = STATE / "cleanup"
    ledger_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    ledger_path = ledger_dir / f"{number}-{landed}.json"
    if ledger_path.exists():
        previous = _ledger(ledger_path)
        if previous.get("result") is not None:
            core.log(STATE, "CLEANUP_ALREADY_COMPLETE", pr=number, landed=landed)
            return dict(previous["result"])
    git("fetch", "origin", "refs/heads/main:refs/remotes/origin/main")
    git("merge-base", "--is-ancestor", landed, "origin/main")
    core.require(
        packet.get("landing_verified") is True
        and packet.get("archive_verified") is True,
        "Landing and preservation evidence required",
    )
    open_on_base = core.api(
        core.EPC, f"pulls?state=open&base={quote(branch, safe='')}", paged=True
    )
    open_on_head = core.api(
        core.EPC,
        f"pulls?state=open&head={quote(core.EPC.split('/')[0] + ':' + branch, safe='')}",
        paged=True,
    )
    core.require(not open_on_base and not open_on_head, "Open PR depends on branch")
    local_refs = git(
        "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}"
    ).split()
    core.require(
        not local_refs or local_refs == [head],
        "Local branch diverged; preserve all refs",
    )
    ledger = _ledger(ledger_path)
    retired = ledger["steps"].get("worktree-remove") == "done"
    owned_path = None if retired else _owned_worktree(packet, head, branch)
    refs = git("ls-remote", "origin", f"refs/heads/{branch}").split()
    if refs:
        core.require(refs == [head, f"refs/heads/{branch}"], "Remote head changed")
        _step(
            ledger_path,
            ledger,
            "remote-branch-delete",
            "git",
            "push",
            "origin",
            "--delete",
            f"--force-with-lease=refs/heads/{branch}:{head}",
            branch,
            packets=(packet,),
        )
    if owned_path is not None:
        _step(
            ledger_path,
            ledger,
            "worktree-remove",
            "git",
            "worktree",
            "remove",
            str(owned_path),
            packets=(packet,),
        )
        core.require(not owned_path.exists(), "Worktree retirement not verified")
        retired = True
    if retired and local_refs:
        checked_out = git_bytes("worktree", "list", "--porcelain", "-z").split(b"\0")
        core.require(
            f"branch refs/heads/{branch}".encode() not in checked_out,
            "Branch remains checked out; preserve local ref",
        )
        _step(
            ledger_path,
            ledger,
            "local-branch-delete",
            "git",
            "update-ref",
            "-d",
            f"refs/heads/{branch}",
            head,
            packets=(packet,),
        )
    _step(
        ledger_path,
        ledger,
        "worktree-prune",
        "git",
        "worktree",
        "prune",
        packets=(packet,),
    )
    _step(
        ledger_path,
        ledger,
        "fetch-prune",
        "git",
        "fetch",
        "--prune",
        "origin",
        packets=(packet,),
    )
    issue = packet.get("focused_issue")
    if issue is not None:
        core.require(
            type(issue) is int
            and issue != 1353
            and re.search(rf"(?m)^Work item: #{issue}\b", pr.get("body") or "")
            is not None
            and packet.get("focused_issue_complete") is True,
            "Focused issue closure not qualified",
        )
        _step(
            ledger_path,
            ledger,
            "focused-issue-close",
            "gh",
            "issue",
            "close",
            str(issue),
            "-R",
            core.EPC,
            "--comment",
            f"Delivered via PR #{number} at {landed}.",
            packets=(packet,),
        )
    _step(
        ledger_path,
        ledger,
        "tracker-receipt",
        "gh",
        "issue",
        "comment",
        "1353",
        "-R",
        core.EPC,
        "--body",
        f"CAMP-MQM CLEANUP-01: PR #{number} landed {landed}; remote ref retired or absent; "
        "local custody verified where applicable.",
        packets=(packet,),
    )
    result = {
        "pr": number,
        "head": head,
        "landed": landed,
        "remote_branch": (
            "retired"
            if ledger["steps"].get("remote-branch-delete") == "done"
            else "absent"
        ),
        "local_retirement": "retired" if retired else "preserved_for_custody_check",
    }
    ledger["result"] = result
    write_json(ledger_path, ledger)
    core.log(STATE, "CLEANUP_VERIFIED", **result)
    return result


def _owned_worktree(packet: dict[str, Any], head: str, branch: str) -> Path | None:
    retire = packet.get("worktree")
    if retire is None:
        return None
    core.require(isinstance(retire, str), "Worktree must be a path")
    owned = Path(retire).resolve()
    core.require(
        owned.is_relative_to((STATE / "trains").resolve())
        or owned.is_relative_to((STATE / "worktrees").resolve()),
        "Worktree outside controller custody",
    )
    core.require(
        owned != ROOT and not core.PROTECTED_VENV.resolve().is_relative_to(owned),
        "Protected checkout or runtime",
    )
    core.require(
        packet.get("exclusive_custody_verified") is True,
        "Exclusive custody not verified",
    )
    core.require(
        git("-C", str(owned), "rev-parse", "HEAD").strip() == head
        and git("-C", str(owned), "branch", "--show-current").strip() == branch,
        "Retirement object mismatch",
    )
    core.require(
        not git(
            "-C",
            str(owned),
            "status",
            "--porcelain",
            "--ignored",
            "--untracked-files=all",
        ),
        "Ignored, untracked or modified files; preserve worktree",
    )
    archive = Path(str(packet.get("archive_receipt", "")))
    core.require(
        archive.is_absolute()
        and archive.is_file()
        and hashlib.sha256(archive.read_bytes()).hexdigest()
        == packet.get("archive_sha256"),
        "Preservation receipt missing or changed",
    )
    usage = subprocess.run(
        ["/usr/sbin/lsof", "+D", str(owned)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    core.require(
        usage.returncode == 1 and not usage.stdout and not usage.stderr,
        "Worktree use not proven absent",
    )
    return owned


# --------------------------------------------------------------------------- inbox
MAX_PACKET_BYTES = 1_000_000
OUTCOMES = ("processed", "blocked")


def parse_packet(raw: bytes) -> tuple[dict[str, Any] | None, str]:
    """Parse once from captured bytes; never re-read the packet in a handler (D-07)."""
    if len(raw) > MAX_PACKET_BYTES:
        return None, "Packet oversized"
    try:
        value = core.strict_json(raw)
    except ValueError as exc:
        return None, f"Packet is not valid JSON: {exc}"
    if not isinstance(value, dict):
        return None, "Packet must be a JSON object"
    return value, ""


def dispatch(packet: dict[str, Any]) -> dict[str, Any]:
    action = packet.get("action")
    if action == "merge":
        approval(packet, "merge")
        return {"landed": core.execute(STATE, packet.get("approval"))}
    handlers = {
        "train-build": train_build,
        "train-publish": train_publish,
        "train-land": train_land,
        "promote": promote,
        "cleanup": cleanup,
    }
    if action in handlers:
        return handlers[action](packet)
    if action == "recruit":
        return recruit(core.mapping(packet.get("recruitment"), "Recruitment missing"))
    raise core.Blocked("Unknown action")


def _capture_packet(path: Path) -> tuple[bytes, tuple[int, int, int, int, int]]:
    core.local_name(path.name)
    with core.owned_directory(path.parent) as directory:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        try:
            core.regular_at(directory, path.name, fd)
            before = os.fstat(fd)
            core.require(before.st_size <= MAX_PACKET_BYTES, "Packet oversized")
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(MAX_PACKET_BYTES + 1)
            core.regular_at(directory, path.name, fd)
            after = os.fstat(fd)
            current = os.stat(path.name, dir_fd=directory, follow_symlinks=False)

            def identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
                return (
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )

            identity_before = identity(before)
            core.require(
                len(raw) == before.st_size
                and len(raw) <= MAX_PACKET_BYTES
                and identity_before == identity(after) == identity(current),
                "Packet capture identity or bytes changed; explicit reconciliation required",
            )
            return raw, identity_before
        finally:
            os.close(fd)


def _captured_matches(
    path: Path, raw: bytes, identity: tuple[int, int, int, int, int]
) -> bool:
    try:
        actual, observed = _capture_packet(path)
    except core.FAIL_CLOSED:
        return False
    return actual == raw and observed == identity


def _write_captured(path: Path, raw: bytes) -> None:
    core.local_name(path.name)
    with core.owned_directory(path.parent) as directory:
        fd = os.open(
            path.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        try:
            core.regular_at(directory, path.name, fd)
            core.journal_bytes(fd, raw)
            os.fsync(fd)
            core.regular_at(directory, path.name, fd)
            os.fsync(directory)
        finally:
            os.close(fd)


def _terminal_outcome(directory: Path, stored: str, record: dict[str, Any]) -> None:
    """Publish a digest-bound terminal custody marker, never an effect attestation."""
    core.local_name(stored)
    expected = record.get("raw_sha256")
    if expected is None:
        return  # oversize/nonregular quarantine explicitly unverified
    data, _ = _capture_packet(directory / stored)
    record_bytes, _ = _capture_packet(directory / f"{stored}.record.json")
    core.require(
        hashlib.sha256(data).hexdigest() == expected
        and core.strict_json(record_bytes) == record,
        "Terminal outcome custody mismatch",
    )
    marker = directory / f"{stored}.verified.json"
    value = {
        "schema": "camp-mqm.outcome-custody.v1",
        "cid": record["cid"],
        "stored": stored,
        "outcome": record["outcome"],
        "artifact_sha256": expected,
        "record_sha256": hashlib.sha256(record_bytes).hexdigest(),
        "status": "VERIFIED_BYTES_NOT_EXTERNAL_EFFECT",
    }
    if os.path.lexists(marker):
        actual, _ = _capture_packet(marker)
        core.require(
            core.strict_json(actual) == value, "Terminal custody receipt differs"
        )
    else:
        _write_captured(marker, core.canonical(value) + b"\n")
    # Readers must recheck digests; the marker is not immutable under same UID.


def verify_stored_outcome(directory: Path, stored: str) -> dict[str, Any]:
    core.local_name(stored)
    raw, _ = _capture_packet(directory / stored)
    receipt, _ = _capture_packet(directory / f"{stored}.record.json")
    marker, _ = _capture_packet(directory / f"{stored}.verified.json")
    record = core.mapping(core.strict_json(receipt), "Invalid outcome record")
    verified = core.mapping(core.strict_json(marker), "Invalid terminal receipt")
    core.require(
        verified
        == {
            "schema": "camp-mqm.outcome-custody.v1",
            "cid": record["cid"],
            "stored": stored,
            "outcome": record["outcome"],
            "artifact_sha256": hashlib.sha256(raw).hexdigest(),
            "record_sha256": hashlib.sha256(receipt).hexdigest(),
            "status": "VERIFIED_BYTES_NOT_EXTERNAL_EFFECT",
        }
        and record["raw_sha256"] == verified["artifact_sha256"]
        and record["stored"] == stored,
        "Stored outcome custody mismatch",
    )
    return record


def execute_action(path: Path) -> dict[str, Any]:
    core.require_mutation_qualification()
    raw, _ = _capture_packet(path)
    packet, error = parse_packet(raw)
    core.require(packet is not None, error)
    assert packet is not None
    return dispatch(packet)


def _store(
    outcome: str,
    cid: str,
    name: str,
    source: Path,
    record: dict[str, Any],
    *,
    preserve_source: bool = False,
) -> Path:
    """Store bytes without overwrite; retain dispatched evidence when requested."""
    core.require(outcome in OUTCOMES, "Unknown outcome directory")
    core.local_name(name)
    directory = STATE / outcome
    stored = name
    if os.path.lexists(directory / stored) or os.path.lexists(
        directory / f"{stored}.record.json"
    ):
        stem, dot, ext = name.rpartition(".")
        stored = f"{stem}.{cid}.{ext}" if dot else f"{name}.{cid}"
    expected = record.get("raw_sha256")
    captured_bytes = b""
    source_identity = (0, 0, 0, 0, 0)
    if expected is not None:
        captured_bytes, source_identity = _capture_packet(source)
        core.require(
            hashlib.sha256(captured_bytes).hexdigest() == expected,
            "Outcome source bytes changed; explicit reconciliation required",
        )
    record.update(stored=stored, outcome=outcome)
    core.write_exclusive(directory / f"{stored}.record.json", record)
    target = directory / stored
    if expected is not None:
        # Write the captured immutable bytes, not a later path-based rename.
        _write_captured(target, captured_bytes)
        stored_bytes, _ = _capture_packet(target)
        core.require(
            stored_bytes == captured_bytes,
            "Outcome bytes changed; explicit reconciliation required",
        )
        core.require(
            _captured_matches(source, captured_bytes, source_identity),
            "Outcome source changed; explicit reconciliation required",
        )
        _terminal_outcome(directory, stored, record)
        core.require(
            _captured_matches(source, captured_bytes, source_identity),
            "Outcome source changed after marker; explicit reconciliation required",
        )
    else:
        # Unverified quarantine (oversize/nonregular): no overwrite, no verified marker.
        core.require(not preserve_source, "Cannot verify retained unbounded outcome")
        os.link(source, target, follow_symlinks=False)
    if not preserve_source:
        source.unlink()
    core.sync_dir(directory)
    core.sync_dir(source.parent)
    return target


def _matching_records(cid: str) -> list[tuple[str, dict[str, Any]]]:
    matching = []
    for outcome in OUTCOMES:
        directory = STATE / outcome
        with core.owned_directory(directory):
            for path in sorted(directory.glob("*.record.json")):
                record = read_json(path)
                if record.get("cid") != cid:
                    continue
                stored = record.get("stored")
                core.require(
                    isinstance(stored, str)
                    and path.name == stored + ".record.json"
                    and record.get("outcome") == outcome,
                    "Outcome record identity mismatch; explicit reconciliation required",
                )
                assert isinstance(stored, str)
                core.local_name(stored)
                matching.append((outcome, record))
    core.require(
        len(matching) <= 1,
        "Duplicate outcome records; explicit reconciliation required",
    )
    return matching


def _pending_dispatch(marker: Path) -> None:
    """Inspect pending evidence without making any recovery write or deletion.

    A returned result or verified bytes cannot independently prove effects.
    Even consistent dispatched evidence requires an independent adjudication;
    this advisory candidate has no automatic reconciliation authority.
    """
    cid = marker.name.removesuffix(".dispatched")
    core.local_name(cid)
    core.require(
        re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cid) is not None,
        "Invalid dispatch identity; explicit reconciliation required",
    )
    receipt = read_json(marker)
    digest = receipt.get("raw_sha256")
    core.require(
        receipt.get("cid") == cid
        and isinstance(digest, str)
        and core.SHA64.fullmatch(digest) is not None,
        "Missing outcome custody or malformed dispatch; explicit reconciliation required",
    )
    matches = _matching_records(cid)
    raw_paths = sorted(marker.parent.glob(f"{cid}--*.raw"))
    core.require(
        len(raw_paths) <= 1,
        "Duplicate claimed packets; explicit reconciliation required",
    )
    for path in raw_paths:
        raw, _ = _capture_packet(path)
        core.require(
            hashlib.sha256(raw).hexdigest() == digest,
            "Dispatch/claim digest differs; explicit reconciliation required",
        )
        core.require(
            path.name == f"{cid}--{receipt.get('name')}.raw",
            "Dispatch/claim name differs; explicit reconciliation required",
        )
    captured = marker.parent / f"{cid}.captured"
    if os.path.lexists(captured):
        raw, _ = _capture_packet(captured)
        core.require(
            hashlib.sha256(raw).hexdigest() == digest,
            "Dispatch/capture digest differs; explicit reconciliation required",
        )
        core.require(
            receipt.get("capture") == captured.name,
            "Dispatch/capture identity differs; explicit reconciliation required",
        )
    ambiguous = marker.parent / f"{cid}.ambiguous.json"
    if os.path.lexists(ambiguous):
        uncertain = read_json(ambiguous)
        core.require(
            uncertain.get("cid") == cid
            and uncertain.get("raw_sha256") == digest
            and uncertain.get("name") == receipt.get("name")
            and uncertain.get("effect_disposition") == "UNCERTAIN_EXTERNAL_EFFECT",
            "Ambiguity receipt differs; explicit reconciliation required",
        )
    if matches:
        outcome, record = matches[0]
        core.require(
            record.get("raw_sha256") == digest
            and record.get("name") == receipt.get("name"),
            "Dispatch/outcome identity or digest differs; explicit reconciliation required",
        )
        stored = record["stored"]
        target = STATE / outcome / stored
        if os.path.lexists(target):
            data, _ = _capture_packet(target)
            core.require(
                hashlib.sha256(data).hexdigest() == digest,
                "Stored packet digest differs; explicit reconciliation required",
            )
        if os.path.lexists(target.with_name(target.name + ".verified.json")):
            verify_stored_outcome(target.parent, target.name)
    raise core.Blocked(f"Pending dispatch requires explicit reconciliation: {cid}")


def _predispatch_refusal(packet: dict[str, Any]) -> str | None:
    action = packet.get("action")
    if not isinstance(action, str) or action not in {
        "merge",
        "train-build",
        "train-publish",
        "train-land",
        "promote",
        "cleanup",
        "recruit",
    }:
        return "Unknown action"
    if action == "recruit":
        recruit_packet = packet.get("recruitment")
        if (
            not isinstance(recruit_packet, dict)
            or recruit_packet.get("schema") != RECRUIT_SCHEMA
            or recruit_packet.get("approved") is not True
        ):
            return "Recruitment not authorized"
    elif packet.get("schema") != ACTION_SCHEMA or packet.get("approved") is not True:
        return "Action packet not authorized"
    return None


def consume_one() -> str | None:
    """Claim, parse and execute at most one inbox packet (called under the controller lock)."""
    core.require_mutation_qualification()
    inbox, claimed = STATE / "inbox", STATE / "claimed"
    for directory in (inbox, claimed, *(STATE / d for d in OUTCOMES)):
        with core.owned_directory(directory, create=True):
            pass
    if (STATE / "PAUSE").exists() or (STATE / "pending.json").exists():
        return None
    core.require(
        not any(inbox.glob("*.processing")),
        "Interrupted action requires explicit reconciliation",
    )
    for marker in sorted(claimed.glob("*.dispatched")):
        _pending_dispatch(marker)
    core.require(
        not any(claimed.glob("*.ambiguous.json")),
        "Uncertain effect requires explicit reconciliation",
    )
    claims = STATE / "action-claims"
    if os.path.lexists(claims):
        with core.owned_directory(claims) as claim_fd:
            core.require(
                not os.listdir(claim_fd),
                "Action claims require independent reconciliation before continuation",
            )
    # A missing or renamed marker is not proof of no effect. Even a locally
    # prepared NOT_DISPATCHED record cannot authenticate historical chronology.
    # All residual entries, regardless of name/type, require independent custody
    # reconciliation. No automatic clearing of pre-existing claimed artifacts.
    with core.owned_directory(claimed) as claimed_fd:
        core.require(
            not os.listdir(claimed_fd),
            "Residual claimed artifacts require explicit reconciliation",
        )
    entries = sorted(p for p in inbox.iterdir() if p.name.endswith(".json"))
    if not entries:
        return None
    path = entries[0]
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    cid = f"{stamp}-{secrets.token_hex(4)}"
    raw_path = claimed / f"{cid}--{path.name}.raw"
    info = os.lstat(path)
    os.rename(path, raw_path)
    core.sync_dir(inbox)
    core.sync_dir(claimed)
    if os.path.islink(raw_path) or not os.path.isfile(raw_path):
        kind = "symlink" if os.path.islink(raw_path) else "non-regular file"
        target = os.readlink(raw_path) if os.path.islink(raw_path) else None
        _quarantine(
            cid, path.name, raw_path, f"Rejected {kind}", extra={"link_target": target}
        )
        return cid
    raw = None
    captured_identity = None
    if info.st_size <= MAX_PACKET_BYTES:
        raw, captured_identity = _capture_packet(raw_path)
        core.require(
            captured_identity[:2] == (info.st_dev, info.st_ino),
            "Claimed packet identity changed; explicit reconciliation required",
        )
    packet, error = parse_packet(raw) if raw is not None else (None, "Packet oversized")
    if packet is None or raw is None:
        _quarantine(cid, path.name, raw_path, error, raw=raw)
        return cid
    assert captured_identity is not None
    refusal = _predispatch_refusal(packet)
    if refusal is not None:
        record = {
            "cid": cid,
            "name": path.name,
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "raw_size": len(raw),
            "packet": packet,
            "error": refusal,
            "effect_disposition": "NOT_DISPATCHED",
            "at": core.now(),
        }
        _store("blocked", cid, path.name, raw_path, record)
        core.log(STATE, "ACTION_BLOCKED", cid=cid, action=path.name, reason=refusal)
        return cid
    captured = claimed / f"{cid}.captured"
    _write_captured(captured, raw)
    marker = claimed / f"{cid}.dispatched"
    core.write_exclusive(
        marker,
        {
            "cid": cid,
            "name": path.name,
            "stored_hint": path.name,
            "action": packet.get("action"),
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "capture": captured.name,
            "at": core.now(),
        },
    )
    core.log(
        STATE,
        "ACTION_DISPATCHED",
        cid=cid,
        name=path.name,
        action=packet.get("action"),
        raw_sha256=hashlib.sha256(raw).hexdigest(),
    )
    base = {
        "cid": cid,
        "name": path.name,
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "raw_size": len(raw),
        "packet": core.strict_json(raw),
        "at": core.now(),
    }
    outcome = "processed"
    core.require(
        _captured_matches(raw_path, raw, captured_identity),
        "Claimed packet changed before dispatch; explicit reconciliation required",
    )
    try:
        result = dispatch(packet)
    except BaseException as exc:
        # Once dispatch begins, even Blocked or a timeout may follow an effect.
        # Retain marker, raw and captured bytes. No automatic retry/continuation.
        core.write_exclusive(
            claimed / f"{cid}.ambiguous.json",
            {
                "schema": "camp-mqm.uncertain-effect.v1",
                "cid": cid,
                "name": path.name,
                "raw_sha256": base["raw_sha256"],
                "effect_disposition": "UNCERTAIN_EXTERNAL_EFFECT",
                "error_type": type(exc).__name__,
                "at": core.now(),
            },
        )
        core.log(
            STATE,
            "ACTION_EFFECT_UNCERTAIN",
            cid=cid,
            name=path.name,
            error_type=type(exc).__name__,
        )
        if not isinstance(exc, Exception):
            raise
        raise core.Blocked(
            f"Uncertain external effect; explicit reconciliation required: {cid}"
        ) from exc
    else:
        base.update(
            result=result,
            effect_disposition="RETURNED_NORMALLY_NOT_INDEPENDENTLY_VERIFIED",
        )
    # Preserve both artifacts and the dispatch marker on any custody discrepancy.
    # Never publish a successful outcome against different bytes.
    captured_bytes, _ = _capture_packet(captured)
    if not _captured_matches(raw_path, raw, captured_identity) or captured_bytes != raw:
        core.log(
            STATE,
            "ACTION_CUSTODY_AMBIGUOUS",
            cid=cid,
            name=path.name,
            raw_sha256=hashlib.sha256(raw).hexdigest(),
        )
        raise core.Blocked(
            f"Packet custody changed; explicit reconciliation required: {cid}"
        )
    # Persist the captured-byte artifact, not the caller-controlled claimed inode.
    stored = _store(outcome, cid, path.name, captured, base, preserve_source=True)
    verify_stored_outcome(stored.parent, stored.name)
    core.require(
        _captured_matches(raw_path, raw, captured_identity),
        "Claimed source changed after captured outcome; explicit reconciliation required",
    )
    core.log(
        STATE,
        "ACTION_RETURNED_PENDING_EFFECT_RECONCILIATION",
        cid=cid,
        action=path.name,
    )
    # A normal return is not an independently verified external effect.
    # Retain raw, capture and dispatch marker until independent reconciliation.
    raise core.Blocked(
        f"Dispatch returned; independent effect reconciliation required: {cid}"
    )


def _quarantine(
    cid: str,
    name: str,
    source: Path,
    error: str,
    *,
    raw: bytes | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    digest_value = None
    if raw is not None:
        digest_value = hashlib.sha256(raw).hexdigest()
    elif (
        source.is_file()
        and not source.is_symlink()
        and source.lstat().st_size <= MAX_PACKET_BYTES
    ):
        captured_bytes, _ = _capture_packet(source)
        digest_value = hashlib.sha256(captured_bytes).hexdigest()
    record = {
        "cid": cid,
        "name": name,
        "error": error,
        "raw_sha256": digest_value,
        "raw_size": os.lstat(source).st_size,
        "effect_disposition": "NOT_DISPATCHED",
        "raw_capture": (
            "verified-bounded" if digest_value is not None else "unverified-quarantine"
        ),
        "at": core.now(),
        **(extra or {}),
    }
    stored = _store("blocked", cid, name, source, record)
    core.log(
        STATE,
        "ACTION_QUARANTINED",
        cid=cid,
        name=name,
        stored=stored.name,
        reason=error,
    )


# A version binds both the captured bytes and the observed filesystem identity.
# It is not an externally anchored generation number or an anti-rollback proof.
QueueVersion = tuple[bytes, tuple[int, int, int, int, int]] | None


def _queue_version(path: Path) -> QueueVersion:
    try:
        return _capture_packet(path)
    except FileNotFoundError:
        return None


def observe_queues(state: Path) -> tuple[list[dict[str, Any]], bool]:
    """Collect and publish one cooperative observation under its own lock.

    Do not hold the action/controller lock while querying GitHub. Competing
    cooperating polls fail before collection, rather than allowing an older
    observation to overwrite a newer one. Check the captured prior version
    again before publication, including when no queue content has changed.
    Noncooperating same-UID namespace changes after the last check remain
    outside this guarantee; the two repository reads are not a remote atomic
    snapshot, and neither publication nor its journal entry authorizes a merge.
    """
    path = state / "queue.json"
    with core.lock(state, "queue-observation.lock"):
        expected = _queue_version(path)
        previous = None
        if expected is not None:
            previous = core.mapping(
                core.strict_json(expected[0]), "Invalid queue snapshot"
            )
            core.require(
                set(previous) == {"at", "queues"}
                and isinstance(previous["at"], str)
                and isinstance(previous["queues"], list),
                "Invalid queue snapshot; explicit reconciliation required",
            )
        queues = [core.inventory(repo) for repo in (core.EPC, core.RAG)]

        def check_version() -> None:
            core.require(
                _queue_version(path) == expected,
                "Queue version changed during observation; discard stale snapshot",
            )

        check_version()
        if previous is not None and core.digest(previous["queues"]) == core.digest(
            queues
        ):
            return queues, False
        snapshot = {"at": core.now(), "queues": queues}
        core.require(
            len(core.canonical(snapshot)) + 1 <= MAX_PACKET_BYTES,
            "Queue snapshot exceeds verified capture limit",
        )
        _write_json_atomic(path, snapshot, before_replace=check_version)
        core.log(state, "QUEUE_OBSERVED", queues=queues)
        return queues, True


def daemon(interval: int, execute: bool) -> None:
    core.require(interval >= 15, "Polling interval must be >=15 seconds")
    if execute:
        core.require_mutation_qualification()
        core.local_activation(STATE)
        for directory in (
            STATE / "inbox",
            STATE / "claimed",
            *(STATE / d for d in OUTCOMES),
        ):
            with core.owned_directory(directory, create=True):
                pass
    with core.owned_directory(STATE, create=True):
        pass
    while True:
        # Monitoring and reviewer reconciliation never hold the controller lock (D-06, N-08).
        try:
            queues, changed = observe_queues(STATE)
            if changed:
                print(
                    f"{core.now()} EPC={queues[0]['open']} RAG={queues[1]['open']}",
                    flush=True,
                )
        except core.FAIL_CLOSED as exc:
            core.log(STATE, "MONITOR_BLOCKED", reason=str(exc))
            print(f"MONITOR_BLOCKED: {exc}", file=sys.stderr, flush=True)
        try:
            reconcile_reviews()
        except core.FAIL_CLOSED as exc:
            core.log(STATE, "REVIEW_RECONCILE_BLOCKED", reason=str(exc))
        if execute:
            try:
                with core.lock(STATE):
                    consume_one()
            except core.FAIL_CLOSED as exc:
                core.log(STATE, "DAEMON_BLOCKED", reason=str(exc))
                print(f"BLOCKED: {exc}", file=sys.stderr, flush=True)
        time.sleep(interval)


def launchd_install(execute: bool) -> Path:
    core.require(sys.platform == "darwin", "macOS only")
    core.require_mutation_qualification()
    if execute:
        core.local_activation(STATE)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    agents = Path.home() / "Library/LaunchAgents"
    agents.mkdir(exist_ok=True)
    path = agents / f"{LABEL}.plist"
    core.require(not path.exists(), "Existing LaunchAgent must be reconciled first")
    args = [
        str(PYTHON),
        "-B",
        str(LOCAL / "camp_mqm_ops.py"),
        "daemon",
        "--interval",
        "30",
    ]
    if execute:
        args.append("--execute")
    plist = {
        "Label": LABEL,
        "ProgramArguments": args,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "WorkingDirectory": str(LOCAL),
        "StandardOutPath": str(STATE / "service.log"),
        "StandardErrorPath": str(STATE / "service.err"),
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPYCACHEPREFIX": str(STATE / "no-pycache"),
        },
    }
    with path.open("xb") as f:
        plistlib.dump(plist, f)
    core.command("launchctl", "bootstrap", f"gui/{os.getuid()}", str(path))
    return path


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("train-plan")
    sub.add_parser("hashes")
    sub.add_parser("custody-report")
    a = sub.add_parser("broker-preflight")
    a.add_argument("--packet", type=Path, required=True)
    a.add_argument("--pin", required=True)
    a.add_argument("--role", required=True)
    a.add_argument("--subject", required=True)
    a = sub.add_parser("landing-preflight")
    a.add_argument("--snapshot", type=Path, required=True)
    a.add_argument("--current", type=Path, required=True)
    a = sub.add_parser("remote-gate-report")
    a.add_argument("--repo", required=True)
    a = sub.add_parser("verify-checkpoints")
    a.add_argument("--packet", type=Path, required=True)
    a.add_argument("--tip", required=True)
    a.add_argument("--challenge", required=True)
    a.add_argument("--subject", required=True)
    a = sub.add_parser("tracker-census")
    a.add_argument("--repo", required=True)
    a.add_argument("--issue", type=int, required=True)
    a = sub.add_parser("subject-census")
    a.add_argument("--repo", required=True)
    a.add_argument("--pr", type=int, required=True)
    a.add_argument("--related", type=int, nargs="*", default=[])
    for name in ("resolve-holds", "verify-chronology", "reconcile-effect"):
        a = sub.add_parser(name)
        a.add_argument("--packet", type=Path, required=True)
    for name in (
        "train-build",
        "train-publish",
        "train-land",
        "promote",
        "cleanup",
        "recruit",
    ):
        a = sub.add_parser(name)
        a.add_argument("--packet", type=Path, required=True)
    a = sub.add_parser("review-supervise")
    a.add_argument("--id", required=True)
    a = sub.add_parser("daemon")
    a.add_argument("--interval", type=int, default=30)
    a.add_argument("--execute", action="store_true")
    a = sub.add_parser("install-service")
    a.add_argument("--execute", action="store_true")
    args = p.parse_args()
    try:
        if args.action == "daemon":
            daemon(args.interval, args.execute)
        elif args.action == "train-plan":
            print(json.dumps(train_plan(), indent=2))
        elif args.action == "hashes":
            manifest = core.release_manifest()
            print(
                json.dumps(
                    {
                        "manifest": manifest,
                        "subject_manifest_sha256": core.manifest_digest(manifest),
                        "loaded": core.loaded_integrity(),
                    },
                    indent=2,
                )
            )
        elif args.action == "broker-preflight":
            print(
                json.dumps(
                    broker.prepare_request(
                        evidence.read_evidence(args.packet),
                        args.pin,
                        args.role,
                        args.subject,
                    ),
                    indent=2,
                )
            )
        elif args.action == "landing-preflight":
            print(
                json.dumps(
                    broker.landing_contract(
                        evidence.read_evidence(args.snapshot),
                        evidence.read_evidence(args.current),
                    ),
                    indent=2,
                )
            )
        elif args.action == "custody-report":
            print(json.dumps(boundary.custody_report(), indent=2))
        elif args.action == "remote-gate-report":
            print(json.dumps(boundary.remote_gate_report(args.repo), indent=2))
        elif args.action == "verify-checkpoints":
            print(
                json.dumps(
                    boundary.verify_checkpoint_chain(
                        evidence.read_evidence(args.packet),
                        args.tip,
                        args.challenge,
                        args.subject,
                    ),
                    indent=2,
                )
            )
        elif args.action == "tracker-census":
            census = evidence.capture_tracker(args.repo, args.issue)
            print(
                json.dumps(
                    {
                        "repo": args.repo,
                        "issue": args.issue,
                        "records": len(census["records"]),
                        "census_sha256": core.digest(census),
                    },
                    indent=2,
                )
            )
        elif args.action == "subject-census":
            census = evidence.capture_subject(args.repo, args.pr, args.related)
            receipt = evidence.persist_private("hold-census", args.repo, census)
            print(
                json.dumps(
                    {
                        "receipt": str(receipt),
                        "records": len(census["records"]),
                        "census_sha256": core.digest(census),
                        "authority_granted": False,
                    },
                    indent=2,
                )
            )
        elif args.action == "resolve-holds":
            packet = evidence.closed(
                evidence.read_evidence(args.packet),
                {
                    "repo",
                    "pr",
                    "related",
                    "history",
                    "history_pin",
                    "assessment",
                    "assessment_pin",
                    "prior_holds",
                    "prior_pin",
                },
                "Invalid HOLD packet",
            )
            census = evidence.capture_subject(
                packet["repo"], packet["pr"], packet["related"]
            )
            result = evidence.resolve_holds(
                census,
                packet["history"],
                packet["history_pin"],
                packet["assessment"],
                packet["assessment_pin"],
                packet["prior_holds"],
                packet["prior_pin"],
            )
            receipt = evidence.persist_private("hold-result", packet["repo"], result)
            print(
                json.dumps(
                    {
                        "receipt": str(receipt),
                        "unknown_count": len(result["unknown_sources"]),
                        "restriction_count": len(result["restrictions"]),
                        "advisory_merge_blocked": result["advisory_merge_blocked"],
                        "action_permitted": False,
                    },
                    indent=2,
                )
            )
        elif args.action == "verify-chronology":
            result = evidence.verify_chronology(evidence.read_evidence(args.packet))
            receipt = evidence.persist_private(
                "chronology", result["subject"]["repo"], result
            )
            print(
                json.dumps(
                    {
                        "receipt": str(receipt),
                        "status": result["status"],
                        "authority_granted": False,
                        "first_local_edit_proven": False,
                    },
                    indent=2,
                )
            )
        elif args.action == "reconcile-effect":
            result = evidence.reconcile_effect(evidence.read_evidence(args.packet))
            receipt = evidence.persist_observation(
                LOCAL.parent / "evidence" / "effect-evidence", result
            )
            print(
                json.dumps(
                    {
                        "receipt": str(receipt),
                        "status": result["status"],
                        "action_permitted": False,
                    },
                    indent=2,
                )
            )
        elif args.action == "install-service":
            print(launchd_install(args.execute))
        elif args.action == "review-supervise":
            print(json.dumps(review_supervise(args.id), indent=2))
        else:
            core.require_mutation_qualification()
            with core.lock(STATE):
                fn = {
                    "train-build": train_build,
                    "train-publish": train_publish,
                    "train-land": train_land,
                    "promote": promote,
                    "cleanup": cleanup,
                    "recruit": recruit,
                }[args.action]
                try:
                    print(json.dumps(fn(read_json(args.packet)), indent=2))
                except Exception as exc:
                    core.log(
                        STATE,
                        "ACTION_BLOCKED",
                        action=args.action,
                        error=type(exc).__name__,
                        reason=str(exc),
                    )
                    raise
        return 0
    except core.FAIL_CLOSED as exc:
        print(f"BLOCKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main())
