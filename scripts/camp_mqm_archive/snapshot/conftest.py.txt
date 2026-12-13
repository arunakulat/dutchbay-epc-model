"""Test harness for the frozen CAMP-MQM candidate.

Pins every import to this directory (D-08: the old tests imported ROOT's deployed copy) and
supplies a fake GitHub/Git world that replaces the subprocess seams
(``command_bytes``/``command_status``). The advisory-only release gates are simulated for predecessor oracles. The other real gates (authority, activation, snapshot,
review records, message binding) therefore run in tests. No network and no real GitHub
or protected-checkout mutation happens: unknown commands fail the test.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
_ROOT = Path(__file__).resolve().parents[3]
sys.dont_write_bytecode = True
sys.path[:] = [str(HERE)] + [
    p for p in sys.path if p and Path(p).resolve() not in {HERE, _ROOT}
]
for _name in ("camp_mqm", "camp_mqm_ops", "camp_mqm_review_pair"):
    _mod = sys.modules.get(_name)
    if (
        _mod is not None
        and Path(getattr(_mod, "__file__", "") or "/").resolve().parent != HERE
    ):
        raise RuntimeError(f"{_name} was imported from outside the frozen candidate")

import camp_mqm as core  # noqa: E402
import camp_mqm_ops as ops  # noqa: E402

assert Path(core.__file__).resolve().parent == HERE
assert Path(ops.__file__).resolve().parent == HERE
assert Path(sys.modules["camp_mqm_review_pair"].__file__ or "").resolve().parent == HERE


def pytest_report_header(config: Any) -> list[str]:
    return [
        f"camp-mqm frozen candidate: {HERE}",
        f"camp_mqm: {core.__file__}",
        f"camp_mqm_ops: {ops.__file__}",
        f"subject_manifest_sha256: {core.manifest_digest(core.release_manifest())}",
    ]


AUTHORITY_BODY = (
    "Owner successor appointment \u2014 native ChatGPT, 4 Dec 2026: explicit current "
    "coordinator/merge authorization for EPC and RAG; owner states all previous MERGE holds "
    "are lifted. Rebase merge only; no waiver of CI, independent review, evidence or cleanup "
    "gates; no separate release, lender/Board reliance, project execution or protected "
    "runtime authority inferred. Prior Gemini handover #1353 comment 7402987831 reconciled; "
    "current EPC base 14b6862f3cd2d002f51b76b8e9347f96be978896. Red Train 9 #2165 must split "
    "per TRAIN-01 step 5. No foreign worktree or writer lease takeover inferred."
)
OWNER = {"login": core.AUTH_LOGIN, "id": core.AUTH_USER_ID, "type": "User"}
BASE, HEAD, TREE, LANDED = "a" * 40, "b" * 40, "c" * 40, "d" * 40
WRITER_SESSION = "8855f9cc-6d47-4689-b543-b90410ad15bc"
MESSAGE = "fix(pkg): tighten guard\n\nHOLD: lender reliance remains withheld.\n"
AUTHOR = "Writer Name <writer@example.com>"
AUTHOR_DATE = "1764800000 +0530"
FILES = {"pkg/mod.py": "1" * 40, "tests/test_mod.py": "2" * 40}


def authority_comment(**over: Any) -> dict[str, Any]:
    value = {
        "id": core.AUTH_COMMENT_ID,
        "html_url": core.AUTH,
        "issue_url": core.AUTH_ISSUE_URL,
        "user": dict(OWNER),
        "author_association": "OWNER",
        "created_at": core.AUTH_CREATED_AT,
        "updated_at": core.AUTH_CREATED_AT,
        "body": AUTHORITY_BODY,
    }
    value.update(over)
    return value


def iso(delta_minutes: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=delta_minutes)).isoformat()


def commit_raw(
    tree: str,
    parents: list[str],
    message: str,
    author: str = AUTHOR,
    committer: str = "GitHub <noreply@github.com>",
) -> bytes:
    lines = [f"tree {tree}"] + [f"parent {p}" for p in parents]
    lines += [
        f"author {author} {AUTHOR_DATE}",
        f"committer {committer} 1764900000 +0000",
    ]
    return ("\n".join(lines) + "\n\n" + message).encode()


def manifest_of(files: dict[str, str]) -> str:
    lines = b"".join(f"{p}\t{b}\n".encode() for p, b in sorted(files.items()))
    return hashlib.sha256(lines).hexdigest()


def record_comment(
    directory: Path,
    role: str,
    session: str,
    *,
    pr: int = 10,
    head: str = HEAD,
    base: str = BASE,
    tree: str = TREE,
    manifest: str,
    cid: int,
    car: str | None = None,
    disposition: str = "ACCEPT",
    extra: str = "",
) -> dict[str, Any]:
    lines = [
        "Review-Record: 1",
        f"Role: {role}",
        f"PR: #{pr}",
        f"Commit: {head}",
        f"Reviewer-Session: {session}",
        f"Disposition: {disposition}",
    ]
    if car is not None:
        lines.append(f"Car: #{car}")
    lines += [
        f"candidate_tree: {tree}",
        f"base_sha: {base}",
        f"subject_manifest_sha256: {manifest}",
    ]
    block = "\n".join(lines) + "\n" + extra
    durable = directory / f"record-{role}-{cid}.txt"
    durable.write_bytes(block.encode())
    sha = hashlib.sha256(block.encode()).hexdigest()
    body = f"{role} review SHA-256: {sha}\nDurable record: `{durable}`\n8<-----\n{block}8<-----\n"
    return {
        "id": cid,
        "body": body,
        "author_association": "OWNER",
        "user": dict(OWNER),
        "created_at": "2026-12-04T07:00:00Z",
        "updated_at": "2026-12-04T07:00:00Z",
    }


class World:
    """Fake GitHub plus scripted Git for one exact-object solo PR."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.state = tmp / "state"
        self.state.mkdir(parents=True)
        self.calls: list[tuple[str, ...]] = []
        self.objects: dict[str, Any] = {}
        self.git: dict[tuple[str, ...], bytes | Callable[[], bytes]] = {}
        self.merged = False
        self.main_after_merge = LANDED
        self.manifest = manifest_of(FILES)
        records = tmp / "records"
        records.mkdir()
        self.comments = [
            record_comment(
                records, "domain", "session_dom", manifest=self.manifest, cid=1
            ),
            record_comment(
                records, "assurance", "session_asr", manifest=self.manifest, cid=2
            ),
        ]
        self.pr = {
            "number": 10,
            "head": {"sha": HEAD, "ref": "fix/guard", "repo": {"full_name": core.EPC}},
            "base": {"sha": BASE, "ref": "main"},
            "state": "open",
            "draft": False,
            "body": "Risk class: R3\n",
            "user": {"login": "dev"},
            "title": "fix(pkg): tighten guard",
            "labels": [],
            "comments": 2,
            "commits": 1,
            "review_comments": 0,
            "changed_files": len(FILES),
            "merged": False,
            "merge_commit_sha": None,
        }
        self.objects.update(
            {
                f"repos/{core.EPC}/issues/comments/{core.AUTH_COMMENT_ID}": authority_comment(),
                f"repos/{core.EPC}/pulls/10": self.pr,
                f"repos/{core.EPC}/issues/10/comments": self.comments,
                f"repos/{core.EPC}/pulls/10/commits": [
                    {
                        "sha": HEAD,
                        "parents": [{"sha": BASE}],
                        "commit": {"message": MESSAGE.rstrip("\n")},
                    }
                ],
                f"repos/{core.EPC}/pulls/10/reviews": [],
                f"repos/{core.EPC}/pulls/10/comments": [],
                f"repos/{core.EPC}/pulls/10/files": [{"filename": p} for p in FILES],
            }
        )
        tree_listing = b"".join(
            f"100644 blob {b}\t{p}\0".encode()
            for p, b in {**FILES, "other.py": "9" * 40}.items()
        )
        root = str(core.ROOT)
        self.git.update(
            {
                ("git", "config", "--get", "core.commitGraph"): b"false\n",
                ("git", "config", "--get", "core.hooksPath"): b"/dev/null\n",
                ("git", "rev-parse", "--show-toplevel"): f"{root}\n".encode(),
                (
                    "git",
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-dir",
                ): f"{root}/.git\n".encode(),
                (
                    "git",
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-common-dir",
                ): f"{root}/.git\n".encode(),
                (
                    "git",
                    "remote",
                    "get-url",
                    "origin",
                ): f"git@github.com:{core.EPC}.git\n".encode(),
                ("git", "branch", "--show-current"): b"main\n",
                ("git", "status", "--porcelain"): b"",
                ("git", "rev-parse", "HEAD"): f"{BASE}\n".encode(),
                (
                    "git",
                    "ls-remote",
                    "--exit-code",
                    "origin",
                    "refs/heads/main",
                ): self._main,
                ("git", "fetch", "origin", "refs/pull/10/head"): b"",
                ("git", "rev-parse", "FETCH_HEAD"): f"{HEAD}\n".encode(),
                ("git", "rev-parse", f"{HEAD}^{{tree}}"): f"{TREE}\n".encode(),
                ("git", "ls-tree", "-r", "-z", "--full-tree", HEAD): tree_listing,
                ("git", "cat-file", "-t", HEAD): b"commit\n",
                ("git", "cat-file", "-t", LANDED): b"commit\n",
                ("git", "cat-file", "commit", HEAD): commit_raw(
                    TREE, [BASE], MESSAGE, committer=AUTHOR
                ),
                ("git", "cat-file", "commit", LANDED): commit_raw(
                    TREE, [BASE], MESSAGE
                ),
                (
                    "git",
                    "fetch",
                    "origin",
                    "refs/heads/main:refs/remotes/origin/main",
                ): b"",
                (
                    "git",
                    "rev-parse",
                    "origin/main",
                ): lambda: f"{self.main_after_merge}\n".encode(),
            }
        )
        self.checks = [
            {"name": "Independent review (RECRUIT-01)", "bucket": "pass"},
            {"name": "Test Summary", "bucket": "pass"},
        ]
        self.view = {
            "headRefOid": HEAD,
            "baseRefOid": BASE,
            "mergeStateStatus": "CLEAN",
            "isDraft": False,
        }
        self.on_merge: Callable[[], None] | None = None

    def _main(self) -> bytes:
        tip = self.main_after_merge if self.merged else BASE
        return f"{tip}\trefs/heads/main\n".encode()

    # -- seams ---------------------------------------------------------------------
    def command_bytes(
        self, *args: str, timeout: int = 120, stdin: bytes | None = None
    ) -> bytes:
        self.calls.append(args)
        if args[:2] == ("gh", "api"):
            target = (
                args[4]
                if args[2:4] == ("-X", "GET")
                else pytest.fail(f"gh api write {args}")
            )
            if target not in self.objects:
                pytest.fail(f"Unexpected API read {target}")
            value = self.objects[target]
            value = value() if callable(value) else value
            if "--paginate" in args:
                return json.dumps([value]).encode()
            return json.dumps(value).encode()
        if args[:3] == ("gh", "pr", "checks"):
            return json.dumps(self.checks).encode()
        if args[:3] == ("gh", "pr", "view"):
            return json.dumps(self.view).encode()
        if args[:3] == ("gh", "pr", "merge"):
            assert "--squash" not in args and "--rebase" in args
            if self.on_merge is not None:
                self.on_merge()
            self.merged = True
            self.pr.update(merged=True, merge_commit_sha=LANDED)
            return b""
        if args[0] == "gh":
            return b"https://github.com/example/mutation\n"
        if args in self.git:
            value = self.git[args]
            return value() if callable(value) else value
        pytest.fail(f"Unexpected command {args}")

    def command_status(
        self, *args: str, timeout: int = 120, stdin: bytes | None = None
    ) -> tuple[int, bytes]:
        self.calls.append(args)
        if args == ("git", "config", "--local", "--get-all", "core.hooksPath"):
            return 1, b""
        pytest.fail(f"Unexpected status command {args}")

    def install_owner_test_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        key = self.tmp / "synthetic-test-owner-key"
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            capture_output=True,
            check=True,
            timeout=15,
        )
        anchor = self.tmp / "synthetic-test-allowed-signers"
        anchor.write_text(
            f"{core.OWNER_PRINCIPAL} {key.with_suffix('.pub').read_text()}"
        )
        # Override only trust-anchor location/ownership in the fake world.
        # Actual ssh-keygen signature verification is not mocked.
        monkeypatch.setattr(core, "owner_trust_anchor", lambda: anchor)

    def install_simulated_execution(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Only in fake Git/GitHub worlds, preserve lower-level predecessor oracles.
        # Production advisory-only gates are exercised separately, without this seam.
        monkeypatch.setattr(core, "require_mutation_qualification", lambda: None)
        monkeypatch.setattr(core, "require_automatic_landing", lambda: None)
        # Historical oracles predate signed action receipts. Dedicated tests
        # restore the actual verifier and use synthetic keys to test exact bytes.
        monkeypatch.setattr(core, "verify_action_signature", lambda a, p: {})
        monkeypatch.setattr(core, "reserve_signed_action", lambda s, a, p: {})

    def install(self, monkeypatch: pytest.MonkeyPatch) -> World:
        self.install_owner_test_key(monkeypatch)
        self.install_simulated_execution(monkeypatch)
        monkeypatch.setattr(core, "command_bytes", self.command_bytes)
        monkeypatch.setattr(core, "command_status", self.command_status)
        monkeypatch.setattr(ops, "STATE", self.state)
        return self

    # -- helpers -------------------------------------------------------------------
    def mutations(self) -> list[tuple[str, ...]]:
        verbs = {
            ("pr", "merge"),
            ("pr", "create"),
            ("pr", "ready"),
            ("pr", "comment"),
            ("pr", "close"),
            ("issue", "comment"),
            ("issue", "close"),
        }
        return [c for c in self.calls if c[0] == "gh" and tuple(c[1:3]) in verbs]

    def snapshot(self) -> dict[str, Any]:
        return core.snapshot(10)

    def approval(self, **over: Any) -> dict[str, Any]:
        packet = {
            "schema": core.APPROVAL_SCHEMA,
            "approved": True,
            "snapshot_sha256": core.digest(self.snapshot()),
            "repo": core.EPC,
            "pr": 10,
            "head": HEAD,
            "base": BASE,
            "coordinator": "coord-session",
            "authority_receipt": core.AUTH,
            "issued_at": iso(-1),
            "expires_at": iso(20),
            "semantic_gates_verified": True,
            "custody_verified": True,
            "merge_method": "rebase",
            "merge_message_verified": True,
            "merge_message": {
                "head_message_blob": core.git_blob(MESSAGE.encode()),
                "head_author": AUTHOR,
                "required_texts": ["HOLD: lender reliance remains withheld."],
            },
            "subject_manifest_sha256": self.manifest,
        }
        packet.update(over)
        return packet

    def activate(self, **over: Any) -> dict[str, Any]:
        """Write a v3 activation signed with a synthetic test-only key."""
        manifest = core.release_manifest()
        subject = core.manifest_digest(manifest)
        evidence = self.tmp / "evidence"
        evidence.mkdir(exist_ok=True)
        reviews = []
        for role, session in (
            ("domain", "session_revdom"),
            ("assurance", "session_revasr"),
        ):
            if "reviews" in over:
                break  # caller supplies (possibly tampered) evidence; never regenerate it
            text = (
                f"# {role} review\n8<-----\nReview-Record: 1\nRole: {role}\n"
                f"Reviewer-Session: {session}\nDisposition: ACCEPT\n"
                f"Subject: camp-mqm-local-release\nsubject_manifest_sha256: {subject}\n8<-----\n"
            )
            path = evidence / f"{role}.md"
            path.write_text(text)
            reviews.append(
                {
                    "role": role,
                    "session": session,
                    "path": str(path),
                    "sha256": hashlib.sha256(text.encode()).hexdigest(),
                }
            )
        value: dict[str, Any] = {
            "schema": core.ACTIVATION_SCHEMA,
            "issued_at": iso(-1),
            "expires_at": iso(10),
            "manifest": manifest,
            "subject_manifest_sha256": subject,
            "toolchain": core.toolchain(),
            "kpi_block_sha256": core.KPI_BLOCK_SHA256,
            "review_pair_upstream_blob": core.REVIEW_PAIR_UPSTREAM_BLOB,
            "writer_sessions": [WRITER_SESSION],
            "coordinator": "coord-session",
            "reviews": reviews,
            "owner_activation_receipt": {},
        }
        value.update(over)
        self.sign_activation(value)
        (self.state / "activation.json").write_text(json.dumps(value))
        return value

    def sign_activation(
        self, value: dict[str, Any], *, digest: str | None = None
    ) -> None:
        key = self.tmp / "synthetic-test-owner-key"
        message = core.activation_message(
            digest or core.digest(core.activation_core(value))
        )
        result = subprocess.run(
            [
                "/usr/bin/ssh-keygen",
                "-Y",
                "sign",
                "-f",
                str(key),
                "-n",
                core.OWNER_NAMESPACE,
            ],
            input=message,
            capture_output=True,
            check=True,
            timeout=15,
        )
        value["owner_activation_receipt"] = {
            "principal": core.OWNER_PRINCIPAL,
            "signature": result.stdout.decode("ascii"),
        }


@pytest.fixture(autouse=True)
def _no_real_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse any real ``gh`` invocation: tests must never reach GitHub."""
    real = core._argv

    def guarded(args: tuple[str, ...]) -> list[str]:
        if args and args[0] == "gh":
            raise AssertionError(f"real gh invocation attempted in tests: {args[:3]}")
        return real(args)

    monkeypatch.setattr(core, "_argv", guarded)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path).install(monkeypatch)
