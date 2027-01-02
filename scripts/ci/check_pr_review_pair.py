"""Check that an R2 or R3 pull request carries its independent review pair (#1486).

Owner decision on #1486 (2026-11-21): a mandatory review belongs in the required-check set
(``MERGE-01``), so an ``R2_LOAD_BEARING`` or ``R3_CONSEQUENTIAL`` pull request is not green
until a **domain** record and an **assurance** record are on it, each bound to its exact current
head and neither from the writer of that head (``RECRUIT-01``: no implementation
self-approval), and no counted reviewer's latest record at that head withholds acceptance
(``RECRUIT-01`` module 3 section 1: one veto blocks acceptance).

What counts as a record. A comment on the pull request, by the owner or a collaborator, that
states a SHA-256 (64 hex digits) and holds exactly one block between two lines that start with
``8<``. The digest must equal the SHA-256 of the block's bytes (LF line endings, one trailing
LF). Inside the block these header lines are read, each at the start of a line:

    Review-Record: 1
    Role: domain | assurance
    PR: #<number>
    Commit: <40-hex head the lane reviewed>
    Reviewer-Session: <the lane's session id or other reviewer identity>
    Disposition: ACCEPT | APPROVE | PASS     (the whole value; anything else withholds)
    Car: #<number>                           (train pull requests only)

Veto. For each reviewer and role, only the reviewer's latest record at the current head counts,
so a lane can correct its own record. If any such latest record does not accept, the check
fails, whatever other accepting records exist. A record bound to an older head is ignored.

Independence, and its limits. Every author of a Claude commit carries a ``Claude-Session:``
trailer naming its session. A record whose ``Reviewer-Session`` names any session that wrote a
commit on the pull request does not count, and the domain and assurance records must name two
different reviewers. All agents post as the owner's account, so the check cannot authenticate
the identity a record declares: an invented session name passes, and a commit without a
``Claude-Session:`` trailer (Codex, manual or train commits) names no writer to compare against.
The check stops an honest mistake, not a determined forger; the coordinator still verifies
independence under module 3 section 1 before merging.

Risk class. The body declares ``Risk class: R0`` to ``R3`` on one line, optionally as a list
item or in bold; a line naming several classes takes the highest. A body that declares none
fails, so a class cannot be skipped by omission, except a Dependabot pull request, which is
read as ``R2`` because ``REVIEW-01`` classes dependency bumps as ``R2``. ``R0`` and ``R1`` need
no pair here (``R1`` takes one lane under ``REVIEW-01``, which this check does not enforce).

Audit evidence (#2688). The register ``config/qualification/audit_evidence_admissions.yaml``
decides which records count as audit evidence. A pull request that changes it, or a file that it
names, is read as ``R3`` whatever class the body declares. The register is read from this
checkout, which is ``main``. A path counts as named when it stands anywhere in the register's
text as a whole path, comments included. A renamed file counts under both names. A pull
request with more files than GitHub lists is read as ``R3`` as well.

Trains (``TRAIN-01``). On a ``train/`` branch, each commit subject ends with its car's
pull-request number (the last number when the subject ends with a list, such as
``(#1578, #1800)``); a commit with no number fails the check. Each car needs its own pair: its lanes post their module 3 section 8
carry-forward records on the train pull request, bound to the train head, with ``Car: #<car>``.

Where it runs. The workflow triggers on ``pull_request_target``, so GitHub runs the workflow
file from ``main``, and it checks out ``main``'s tip (with no explicit ``ref``, avoiding
``base.sha`` lag), so the script is ``main``'s too: a pull request cannot edit the check that
judges it. No pull-request code is executed. GitHub blocks
``pull_request_target`` in public repositories from 2 December 2026 unless an Actions event
policy allows it, so the owner must allow it for this workflow before (or with) making the
check required. Under
``REVIEW-01`` the lanes bind to the draft head before the pull request is marked ready, so the
job is deferred on a draft and runs on ``ready_for_review``. A record posted after the run is
read by re-running the job.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.request import Request, urlopen

REVIEWED_CLASSES = frozenset({"R2", "R3"})
#: Bot authors whose pull requests are read as R2 when the body declares no class (REVIEW-01
#: classes dependency bumps as R2; a bot cannot be relied on to keep a body line).
BOT_R2_AUTHORS = frozenset({"dependabot[bot]"})
TRAIN_BRANCH_PREFIX = "train/"
ROLES = ("domain", "assurance")
ACCEPTING = frozenset({"ACCEPT", "APPROVE", "PASS"})
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_PAGE_SIZE = 100  # arch01: GitHub REST API maximum items per page
#: The register of admitted audit evidence, relative to the repository root (#2688).
EVIDENCE_REGISTER = "config/qualification/audit_evidence_admissions.yaml"
_REPO_ROOT = Path(__file__).resolve().parents[2]
#: GitHub lists at most this many files of one pull request.
_MAX_LISTED_FILES = 3000  # arch01: GitHub REST API pull-request file listing limit

_RISK_LINE = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?(?:\*\*|__)?Risk class:(?:\*\*|__)?([^\r\n]*)$",
    re.MULTILINE | re.IGNORECASE,
)
_RISK_TOKEN = re.compile(r"\bR([0-3])(?:_[A-Z_]+)?\b")
_MARKER = re.compile(r"^[ \t]*8<[^\n]*$", re.MULTILINE)
_DIGEST = re.compile(r"(?<![0-9a-fA-F])([0-9a-f]{64})(?![0-9a-fA-F])")
_SESSION_TRAILER = re.compile(r"^Claude-Session:[ \t]*(\S+)[ \t]*$", re.MULTILINE)
_SESSION_ID = re.compile(r"session_([A-Za-z0-9]+)", re.IGNORECASE)
_CAR_SUBJECT = re.compile(r"#(\d+)\)?[ \t]*$")
_CAR_FIELD = re.compile(r"#?(\d+)")


def _field(block: str, name: str) -> str | None:
    """Return one header field's value from a record block, or ``None``."""
    match = re.search(
        rf"^{re.escape(name)}:[ \t]*([^\r\n]*?)[ \t]*$", block, re.MULTILINE
    )
    return match.group(1) if match else None


def _identity(value: str) -> str:
    """Reduce a session URL or label to a comparable identity."""
    found = _SESSION_ID.search(value)
    return f"session_{found.group(1).lower()}" if found else value.strip().lower()


def risk_class(body: str) -> str | None:
    """Return the highest risk class the body declares, or ``None`` if it declares none."""
    levels = [
        int(token)
        for value in _RISK_LINE.findall(body)
        for token in _RISK_TOKEN.findall(value)
    ]
    return f"R{max(levels)}" if levels else None


def declared_class(body: str, author: str = "") -> str | None:
    """Return the class to judge: the body's, else R2 for a Dependabot pull request."""
    level = risk_class(body)
    if level is None and author in BOT_R2_AUTHORS:
        return "R2"
    return level


def evidence_paths_changed(files: list[dict[str, Any]], register: str) -> list[str]:
    """Return what in ``files`` can change the admitted audit evidence (#2688).

    Args:
        files: The changed files of the pull request, as GitHub lists them.
        register: The text of the register on ``main``.
    """
    changed = {
        str(entry[key])
        for entry in files
        for key in ("filename", "previous_filename")
        if entry.get(key)
    }
    found = sorted(
        path
        for path in changed
        if path == EVIDENCE_REGISTER
        or re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w/-]|\.\w)", register)
    )
    if len(files) >= _MAX_LISTED_FILES:
        found.append(f"more than {_MAX_LISTED_FILES - 1} files, not all listed")
    return found


def train_cars(head_ref: str, commits: list[dict[str, Any]]) -> list[str] | None:
    """Return the car numbers of a ``TRAIN-01`` train, ``[]`` off a train branch.

    A car commit's subject ends with its car's pull-request number (``TRAIN-01``), as
    ``(#N)`` or as the last number of a list such as ``(#1578, #1800)``. Returns ``None``
    when any commit on a train branch names no car or repeats an earlier car number, so
    an unnumbered or duplicate car cannot slip through unreviewed.
    """
    if not head_ref.startswith(TRAIN_BRANCH_PREFIX):
        return []
    seen: set[str] = set()
    cars: list[str] = []
    for commit in commits:
        message = ((commit.get("commit") or {}).get("message")) or ""
        found = _CAR_SUBJECT.search(message.split("\n", 1)[0].rstrip())
        if not found:
            return None
        car = found.group(1)
        if car in seen:
            return None
        seen.add(car)
        cars.append(car)
    return cars or None


def writer_sessions(commits: list[dict[str, Any]]) -> set[str]:
    """Return the session identities that wrote any commit on the pull request."""
    sessions: set[str] = set()
    for commit in commits:
        message = ((commit.get("commit") or {}).get("message")) or ""
        sessions.update(_identity(v) for v in _SESSION_TRAILER.findall(message))
    return sessions


def _blocks(text: str) -> list[str]:
    """Return the text between consecutive pairs of ``8<`` marker lines."""
    text = text.replace("\r\n", "\n")
    marks = list(_MARKER.finditer(text))
    return [
        text[marks[i].end() : marks[i + 1].start()].strip("\n") + "\n"
        for i in range(0, len(marks) - 1, 2)
    ]


def parse_record(comment: dict[str, Any]) -> tuple[dict[str, str] | None, str]:
    """Parse one comment into a record, or say why it is not one.

    Returns:
        ``(record, "")`` for a well-formed record, else ``(None, reason)``.
    """
    body = comment.get("body") or ""
    if "Review-Record:" not in body:
        return None, "not a review record"
    if comment.get("author_association") not in TRUSTED_ASSOCIATIONS:
        return None, "posted by an account that is not the owner or a collaborator"
    blocks = [b for b in _blocks(body) if "Review-Record:" in b]
    if len(blocks) != 1:
        return None, "needs exactly one record block between 8< marker lines"
    block = blocks[0]
    # The digest is stated outside the block (a block cannot state its own hash).
    outside = body.replace("\r\n", "\n").replace(block.rstrip("\n"), "")
    stated = set(_DIGEST.findall(outside))
    if hashlib.sha256(block.encode("utf-8")).hexdigest() not in stated:
        return None, "the stated SHA-256 does not match the record block's bytes"
    record: dict[str, str] = {}
    for name in (
        "Review-Record",
        "Role",
        "PR",
        "Commit",
        "Reviewer-Session",
        "Disposition",
    ):
        value = _field(block, name)
        if not value:
            return None, f"record has no `{name}:` line"
        record[name] = value
    if record["Review-Record"] != "1":
        return None, "unknown `Review-Record:` version"
    record["Role"] = record["Role"].lower()
    if record["Role"] not in ROLES:
        return None, "`Role:` must be domain or assurance"
    if not re.fullmatch(r"[0-9a-f]{40}", record["Commit"]):
        return None, "`Commit:` must be a full 40-character SHA"
    record["Disposition"] = record["Disposition"].strip().upper()
    record["Reviewer-Session"] = _identity(record["Reviewer-Session"])
    car = _field(block, "Car")
    if car is None:
        record["Car"] = ""
    else:
        found = _CAR_FIELD.fullmatch(car.strip())
        if not found:
            return None, "`Car:` must be a pull-request number"
        record["Car"] = found.group(1)
    return record, ""


def evaluate(
    body: str,
    pr_number: int,
    head_sha: str,
    commits: list[dict[str, Any]],
    comments: list[dict[str, Any]],
    *,
    author: str = "",
    head_ref: str = "",
    evidence_paths: list[str] | None = None,
) -> tuple[int, str]:
    """Return a fail-closed verdict for already-fetched pull request objects.

    ``evidence_paths`` names the changed files that can change the admitted audit evidence.
    When there are any, the pull request is judged as ``R3`` (#2688).
    """
    level = declared_class(body, author)
    if level is None:
        return 1, (
            "RECRUIT-01 (#1486): declare the risk class on a 'Risk class:' line "
            "(R0, R1, R2 or R3) in the pull request body."
        )
    raised = ""
    if evidence_paths:
        level = "R3"
        raised = (
            " Read as R3 because it changes registered audit evidence (#2688): "
            f"{', '.join(evidence_paths)}."
        )
    if level not in REVIEWED_CLASSES:
        return (
            0,
            f"RECRUIT-01 (#1486): {level} declared; no review pair is required here.",
        )
    writers = writer_sessions(commits)
    found_cars = train_cars(head_ref, commits)
    if found_cars is None:
        return 1, (
            "RECRUIT-01 (#1486): every commit on a train branch must end its subject "
            "with a distinct car pull-request number, '(#<number>)'; one is "
            "unnumbered or repeats an earlier car, so the train cannot be judged per "
            "car."
        )
    cars = found_cars
    # (car, role, reviewer) -> (position, record, where); the latest record wins.
    latest: dict[tuple[str, str, str], tuple[int, dict[str, str], str]] = {}
    notes: list[str] = []
    malformed_head: list[str] = []
    head_lower = head_sha.lower()
    for position, comment in enumerate(comments):
        record, reason = parse_record(comment)
        where = f"comment {comment.get('id')}"
        if record is None:
            if reason != "not a review record":
                note = f"{where}: {reason}"
                notes.append(note)
                body_text = comment.get("body") or ""
                if (
                    comment.get("author_association") in TRUSTED_ASSOCIATIONS
                    and head_lower
                    and head_lower in body_text.lower()
                ):
                    malformed_head.append(note)
            continue
        if record["PR"].lstrip("#") != str(pr_number):
            notes.append(f"{where}: bound to {record['PR']}, not #{pr_number}")
        elif record["Commit"] != head_sha:
            notes.append(
                f"{where}: bound to {record['Commit'][:12]}, not head {head_sha[:12]}"
            )
        elif record["Reviewer-Session"] in writers:
            notes.append(
                f"{where}: reviewer {record['Reviewer-Session']} wrote a commit here"
            )
        elif cars and record["Car"] not in cars:
            note = f"{where}: a train record must name one of the cars {cars}"
            notes.append(note)
            malformed_head.append(note)
        elif not cars and record["Car"]:
            note = f"{where}: `Car:` is only for train pull requests"
            notes.append(note)
            malformed_head.append(note)
        else:
            key = (record["Car"], record["Role"], record["Reviewer-Session"])
            latest[key] = (position, record, where)
    vetoes = [
        f"{where} ({record['Role']} {record['Reviewer-Session']}: "
        f"{record['Disposition']})"
        for _, record, where in sorted(latest.values(), key=lambda item: item[0])
        if record["Disposition"] not in ACCEPTING
    ]
    if vetoes:
        return 1, (
            f"RECRUIT-01 (#1486): {level} head {head_sha[:12]} carries a withheld "
            f"acceptance, and one veto blocks acceptance (module 3 section 1): "
            f"{'; '.join(vetoes)}."
        )
    if malformed_head:
        return 1, (
            f"RECRUIT-01 (#1486): {level} head {head_sha[:12]} carries a malformed "
            f"review record, which fails closed: {'; '.join(malformed_head)}."
        )
    passed: list[str] = []
    missing: list[str] = []
    for car in cars or [""]:
        accepted = {
            role: {
                reviewer
                for (unit, kind, reviewer) in latest
                if unit == car and kind == role
            }
            for role in ROLES
        }
        pair = [
            (domain, assurance)
            for domain in sorted(accepted["domain"])
            for assurance in sorted(accepted["assurance"])
            if domain != assurance
        ]
        label = f"car #{car} " if car else ""
        if pair:
            passed.append(f"{label}domain {pair[0][0]}, assurance {pair[0][1]}")
        else:
            lacking = [role for role in ROLES if not accepted[role]] or [
                "two distinct reviewers"
            ]
            missing.append(f"{label}{', '.join(lacking)}")
    if not missing:
        note_suffix = f" Notes: {'; '.join(notes)}." if notes else ""
        return 0, (
            f"RECRUIT-01 (#1486): {level} pair on head {head_sha[:12]}: "
            f"{'; '.join(passed)}.{note_suffix}{raised}"
        )
    detail = "; ".join(notes) if notes else "no review record found"
    return 1, (
        f"RECRUIT-01 (#1486): {level} needs an accepting domain and assurance record "
        f"bound to head {head_sha} by reviewers who did not write it. Missing: "
        f"{'; '.join(missing)}. {detail}.{raised}"
    )


def _get_json(repository: str, path: str, token: str) -> Any:
    """Read GitHub REST JSON with a bounded request; errors fail the check."""
    request = Request(
        f"https://api.github.com/repos/{repository}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "dutchbay-pr-review-pair-check",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urlopen(request, timeout=15) as response:  # nosec B310 - fixed https host
        return json.load(response)


def _all_pages(fetch: Callable[[int], Any]) -> list[dict[str, Any]]:
    """Read every page of a list endpoint until a short page."""
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        batch = fetch(page)
        if not isinstance(batch, list):
            raise ValueError(f"page {page} is not a list")
        items.extend(batch)
        if len(batch) < _PAGE_SIZE:
            return items
        page += 1


def main() -> int:
    """Read the pull request from the Actions environment and print the verdict."""
    body = os.environ.get("PR_BODY", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    head_sha = os.environ.get("PR_HEAD_SHA", "")
    author = os.environ.get("PR_AUTHOR", "")
    head_ref = os.environ.get("PR_HEAD_REF", "")
    try:
        pr_number = int(os.environ.get("PR_NUMBER", ""))
    except ValueError:
        print("RECRUIT-01 (#1486): PR_NUMBER is missing.", file=sys.stderr)
        return 1
    if not (repository and token and re.fullmatch(r"[0-9a-f]{40}", head_sha)):
        print(
            "RECRUIT-01 (#1486): repository, token or head SHA missing.",
            file=sys.stderr,
        )
        return 1
    level = declared_class(body, author)
    try:
        register = (_REPO_ROOT / EVIDENCE_REGISTER).read_text(encoding="utf-8")
        files = _all_pages(
            lambda p: _get_json(
                repository,
                f"pulls/{pr_number}/files?per_page={_PAGE_SIZE}&page={p}",
                token,
            )
        )
        evidence_paths = evidence_paths_changed(files, register)
        if level is not None and level not in REVIEWED_CLASSES and not evidence_paths:
            code, message = evaluate(body, pr_number, head_sha, [], [], author=author)
            print(message)
            return code
        commits = _all_pages(
            lambda p: _get_json(
                repository,
                f"pulls/{pr_number}/commits?per_page={_PAGE_SIZE}&page={p}",
                token,
            )
        )
        comments = _all_pages(
            lambda p: _get_json(
                repository,
                f"issues/{pr_number}/comments?per_page={_PAGE_SIZE}&page={p}",
                token,
            )
        )
    except Exception as exc:  # noqa: BLE001 - any read failure blocks the merge
        print(
            f"RECRUIT-01 (#1486): could not read the pull request: {exc}",
            file=sys.stderr,
        )
        return 1
    code, message = evaluate(
        body,
        pr_number,
        head_sha,
        commits,
        comments,
        author=author,
        head_ref=head_ref,
        evidence_paths=evidence_paths,
    )
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
