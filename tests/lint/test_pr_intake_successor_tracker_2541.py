"""INTAKE-01 accepts work items recorded on #1353 or its roadmap successors (#2541, #3061).

#1353 reached GitHub's 2,500-comment limit on 16 Dec 2026, and successors roll at the
500-comment limit (config/trackers.json). Items recorded on the newest roadmap tracker
or any predecessor must pass.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "check_pr_intake_2541", ROOT / "scripts/ci/check_pr_intake.py"
)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

REPO = "arunakulat/dutchbay-epc-model"
ITEM = 2600
PR = 2601
OPENED = "2026-12-17T03:00:00Z"
HUMAN = {"login": "arunakulat", "type": "User"}
CURRENT = int(check.TRACKER_NUMBERS[0])


def _record(
    n: int, tracker: int, created: str = "2026-12-17T02:00:00Z"
) -> dict[str, Any]:
    return {
        "id": 9_000_000_000 + n,
        "body": f"Work item: #{ITEM}\nDone when: the successor tracker intake passes.",
        "created_at": created,
        "user": HUMAN,
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/{tracker}",
    }


def _body(work: str | None = None, recorded: str | None = None) -> str:
    return (
        f"Work item: {work or f'#{ITEM}'}\n"
        f"Base SHA: {'b' * 40}\n"
        "Open PR sweep: none other open\n"
        f"Recorded before edits: {recorded or f'#{ITEM}'}\n"
    )


class Fake:
    def __init__(
        self,
        on_1353: list[dict[str, Any]],
        on_2541: list[dict[str, Any]],
        extra: dict[int, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.comments: dict[int, list[dict[str, Any]]] = {
            n: [] for n in check.TRACKER_NUMBERS
        }
        self.comments[1353] = on_1353
        self.comments[2541] = on_2541
        if extra:
            self.comments.update(extra)
        self.direct: dict[str, Any] | None = None
        self.paths: list[str] = []

    def __call__(self, repository: str, path: str, token: str) -> Any:
        assert repository == REPO and token == "t"
        self.paths.append(path)
        for n, comments in self.comments.items():
            if path == f"issues/{n}":
                return {"number": n, "body": "index", "comments": len(comments)}
            if path.startswith(f"issues/{n}/comments?"):
                page = int(path.rsplit("page=", 1)[1])
                return comments[(page - 1) * 100 : page * 100]
        if path == f"issues/{ITEM}":
            return {"number": ITEM, "created_at": "2026-12-17T01:00:00Z"}
        if path.startswith("issues/comments/"):
            return self.direct
        if path.startswith("pulls?state=open"):
            return [{"number": PR, "created_at": OPENED}]
        if path.startswith(f"issues/{PR}/events?"):
            return []
        raise AssertionError(path)


def _run(monkeypatch: pytest.MonkeyPatch, fake: Fake, body: str) -> int:
    monkeypatch.setattr(check, "_get_json", fake)
    for key, value in {
        "PR_BODY": body,
        "PR_AUTHOR": "claude",
        "PR_AUTHOR_TYPE": "User",
        "PR_CREATED_AT": OPENED,
        "PR_NUMBER": str(PR),
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_TOKEN": "t",
    }.items():
        monkeypatch.setenv(key, value)
    return int(check.main())


def test_record_on_current_successor_passes_without_reading_predecessors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = Fake([], [], extra={CURRENT: [_record(1, CURRENT)]})
    assert _run(monkeypatch, fake, _body()) == 0
    for pred in check.TRACKER_NUMBERS[1:]:
        assert not any(p.startswith(f"issues/{pred}") for p in fake.paths)


def test_record_on_successor_passes_without_reading_1353(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = Fake([], [_record(1, 2541)])
    assert _run(monkeypatch, fake, _body()) == 0
    assert not any(p.startswith("issues/1353") for p in fake.paths)


def test_record_only_on_1353_still_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake([_record(1, 1353)], [])
    assert _run(monkeypatch, fake, _body()) == 0


def test_record_on_neither_tracker_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    other = {**_record(1, 1353), "body": "Work item: #2599\nDone when: unrelated."}
    fake = Fake(
        [other],
        [other],
        extra={
            n: [
                {
                    **other,
                    "issue_url": f"https://api.github.com/repos/{REPO}/issues/{n}",
                }
            ]
            for n in check.TRACKER_NUMBERS
            if n not in (1353, 2541)
        },
    )
    assert _run(monkeypatch, fake, _body()) == 1


def test_late_record_on_successor_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    late = _record(1, CURRENT, created="2026-12-17T04:00:00Z")
    assert _run(monkeypatch, Fake([], [], extra={CURRENT: [late]}), _body()) == 1


@pytest.mark.parametrize("tracker", list(check.TRACKER_NUMBERS))
def test_tracker_alone_is_not_a_work_item(
    monkeypatch: pytest.MonkeyPatch, tracker: int
) -> None:
    body = _body(work=f"#{tracker}", recorded=f"#{tracker}")
    assert _run(monkeypatch, Fake([], []), body) == 1


@pytest.mark.parametrize("tracker", list(check.TRACKER_NUMBERS))
def test_direct_comment_url_on_either_tracker_passes(
    monkeypatch: pytest.MonkeyPatch, tracker: int
) -> None:
    record = {
        **_record(7, tracker),
        "body": "Work item: accept intake on the successor tracker\n"
        "Done when: the successor tracker intake passes.",
    }
    url = f"https://github.com/{REPO}/issues/{tracker}#issuecomment-{record['id']}"
    fake = Fake([], [])
    fake.direct = record
    body = _body(work=url, recorded=f"{url}")
    assert _run(monkeypatch, fake, body) == 0


def test_direct_comment_on_another_issue_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    record = {
        **_record(7, CURRENT),
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/1714",
    }
    url = f"https://github.com/{REPO}/issues/{CURRENT}#issuecomment-{record['id']}"
    fake = Fake([], [])
    fake.direct = record
    assert _run(monkeypatch, fake, _body(work=url, recorded=url)) == 1


def test_comment_url_on_a_non_tracker_issue_is_not_a_work_item() -> None:
    url = f"https://github.com/{REPO}/issues/1714#issuecomment-123"
    assert check._TRACKER_COMMENT.search(_body(work=url)) is None
