"""Pin the independent-review-pair check (#1486) and its negative controls.

Owner decision on #1486, 2026-11-21: an R2 or R3 pull request is not green until a domain
record and an assurance record, each bound to its exact head, are on it, and neither comes from
the head's writer. These tests exercise ``scripts/ci/check_pr_review_pair.py`` on crafted
objects, including the three controls the decision names (a stale-head record, a
writer-authored record and a missing pair), and pin the workflow that runs it.
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/check_pr_review_pair.py"
WORKFLOW = ROOT / ".github/workflows/pr-review-pair.yml"
TEMPLATE = ROOT / ".github/pull_request_template.md"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("check_pr_review_pair", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load()
PR = 1900
HEAD = "c" * 40
OLD_HEAD = "b" * 40
WRITER = "session_WRITER0000000000000000"
DOMAIN = "session_DOMAIN0000000000000000"
ASSURANCE = "session_ASSURE0000000000000000"
BODY = "## Summary\nA change.\n\nRisk class: **R2**. Lanes bind to the draft head.\n"
COMMITS = [
    {
        "commit": {
            "message": "feat: a change (#1900)\n\nCo-Authored-By: Claude\n"
            f"Claude-Session: https://claude.ai/code/{WRITER}\n"
        }
    },
    {"commit": {"message": "Merge branch 'main' into feature"}},
]


def _record(
    role: str,
    reviewer: str,
    *,
    commit: str = HEAD,
    pr: int = PR,
    disposition: str = "ACCEPT",
    association: str = "OWNER",
    digest: str | None = None,
    comment_id: int = 1,
    car: str | None = None,
    version: str = "1",
) -> dict[str, Any]:
    block = (
        f"PR #{pr} {role.upper()} review record\n"
        f"Review-Record: {version}\n"
        f"Role: {role}\n"
        f"PR: #{pr}\n"
        f"Commit: {commit}\n"
        f"Reviewer-Session: {reviewer}\n"
        f"Disposition: {disposition}\n"
        + (f"Car: #{car}\n" if car is not None else "")
        + "\nFindings: none blocking.\n"
    )
    stated = digest or hashlib.sha256(block.encode()).hexdigest()
    return {
        "id": comment_id,
        "author_association": association,
        "body": f"**{role} lane record**, sha256 `{stated}`.\n\n8<\n{block}8<\n\n---\n_footer_",
    }


def _pair(**overrides: Any) -> list[dict[str, Any]]:
    return [
        _record("domain", DOMAIN, comment_id=1, **overrides),
        _record("assurance", ASSURANCE, comment_id=2, **overrides),
    ]


def _verdict(
    comments: list[dict[str, Any]],
    body: str = BODY,
    commits: Any = None,
    **kwargs: str,
) -> tuple[int, str]:
    result: tuple[int, str] = check.evaluate(
        body, PR, HEAD, COMMITS if commits is None else commits, comments, **kwargs
    )
    return result


def test_an_accepting_pair_on_the_head_passes() -> None:
    """The positive case: both roles, bound to the head, from two non-writers."""
    code, message = _verdict(_pair())
    assert code == 0, message
    assert DOMAIN.lower() in message and ASSURANCE.lower() in message


@pytest.mark.parametrize(
    ("comments", "expected"),
    [
        pytest.param([], "no review record found", id="missing pair"),
        pytest.param(_pair()[:1], "assurance", id="assurance missing"),
        pytest.param(_pair()[1:], "domain", id="domain missing"),
        pytest.param(_pair(commit=OLD_HEAD), "not head", id="stale head"),
        pytest.param(
            [_record("domain", DOMAIN), _record("assurance", WRITER, comment_id=2)],
            "wrote a commit here",
            id="writer-authored assurance record",
        ),
        pytest.param(
            [_record("domain", f"https://claude.ai/code/{WRITER}"), _pair()[1]],
            "wrote a commit here",
            id="writer named by session URL",
        ),
        pytest.param(
            [_record("domain", DOMAIN), _record("assurance", DOMAIN, comment_id=2)],
            "two distinct reviewers",
            id="one reviewer fills both roles",
        ),
        pytest.param(
            _pair(disposition="REJECT"), "one veto blocks", id="rejecting pair"
        ),
        pytest.param(_pair(pr=PR + 1), "not #1900", id="record for another PR"),
        pytest.param(
            _pair(association="NONE"), "not the owner or a collaborator", id="outsider"
        ),
        pytest.param(_pair(digest="0" * 64), "SHA-256 does not match", id="bad digest"),
    ],
)
def test_the_check_refuses(comments: list[dict[str, Any]], expected: str) -> None:
    """VERIFY-01(5): each refusal is observed firing, not assumed."""
    code, message = _verdict(comments)
    assert code == 1
    assert expected in message, message


def test_an_edited_record_breaks_its_digest() -> None:
    """A record changed after its digest was stated no longer counts."""
    comments = _pair()
    comments[1]["body"] = comments[1]["body"].replace("none blocking", "one blocking")
    code, message = _verdict(comments)
    assert code == 1 and "SHA-256 does not match" in message


def test_crlf_bodies_are_read_as_lf() -> None:
    """GitHub may return CRLF line endings; the digest is over LF bytes."""
    comments = [{**c, "body": c["body"].replace("\n", "\r\n")} for c in _pair()]
    assert _verdict(comments)[0] == 0


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Risk class: **R2**.", "R2"),
        ("Risk class: R3_CONSEQUENTIAL", "R3"),
        (
            "Risk class: **R1 (doc), reviewed as R2 because it scopes finance work**",
            "R2",
        ),
        ("risk class: R1", "R1"),
        ("Risk class: R0_READ_ONLY", "R0"),
    ],
)
def test_risk_class_takes_the_highest_declared(line: str, expected: str) -> None:
    """A mixed declaration takes its highest class (REVIEW-01)."""
    assert check.risk_class(f"## Summary\n{line}\n") == expected


def test_an_undeclared_class_fails_closed() -> None:
    """Omitting the class cannot skip the review pair."""
    code, message = _verdict(_pair(), body="## Summary\nNo class here; R3 elsewhere.\n")
    assert code == 1 and "declare the risk class" in message


@pytest.mark.parametrize("level", ["R0", "R1"])
def test_r0_and_r1_need_no_pair(level: str) -> None:
    """Below R2 the check passes without reading any record."""
    assert _verdict([], body=f"Risk class: {level}\n")[0] == 0


def test_r3_needs_the_same_pair() -> None:
    """R3 needs at least the R2 pair."""
    assert _verdict([], body="Risk class: R3\n")[0] == 1
    assert _verdict(_pair(), body="Risk class: R3\n")[0] == 0


def test_writer_sessions_read_every_trailer() -> None:
    """Every Claude-Session trailer on the pull request's commits is a writer."""
    assert check.writer_sessions(COMMITS) == {WRITER.lower()}


def _workflow() -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return loaded


def _triggers() -> dict[Any, Any]:
    workflow = _workflow()
    # PyYAML reads the bare key `on` as the boolean True.
    triggers: dict[Any, Any] = workflow[True] if True in workflow else workflow["on"]
    return triggers


def test_workflow_comes_from_main_not_the_pull_request() -> None:
    """On `pull_request` GitHub runs the PR's own workflow file; `pull_request_target` runs main's."""
    triggers = _triggers()
    assert set(triggers) == {"pull_request_target"}
    assert triggers["pull_request_target"]["branches"] == ["main"]


def test_workflow_runs_the_check_from_the_base_commit() -> None:
    """The judged pull request cannot supply the script that judges it, nor run code."""
    job = _workflow()["jobs"]["review-pair"]
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert "ref" not in checkout["with"]
    assert checkout["with"]["persist-credentials"] is False
    text = WORKFLOW.read_text(encoding="utf-8")
    step_with = "".join(str(s.get("with", {})) for s in job["steps"])
    assert "pull_request.head.sha }}" not in step_with
    assert "pull_request.base.sha }}" not in step_with
    assert "run: python scripts/ci/check_pr_review_pair.py" in text
    assert set(_workflow()["permissions"].values()) == {"read"}
    run = [s for s in job["steps"] if "run" in s]
    assert [s["run"] for s in run] == ["python scripts/ci/check_pr_review_pair.py"]
    assert run[0]["env"]["PR_HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert "continue-on-error" not in job and "continue-on-error" not in run[0]


def test_workflow_reports_the_required_name_only_when_ready() -> None:
    """A draft reports under another name; ready_for_review re-runs the check."""
    workflow = _workflow()
    assert "ready_for_review" in _triggers()["pull_request_target"]["types"]
    assert "edited" in _triggers()["pull_request_target"]["types"]
    name = workflow["jobs"]["review-pair"]["name"]
    assert "'Independent review (RECRUIT-01)'" in name
    assert "github.event.pull_request.draft" in name


def test_template_asks_for_the_risk_class() -> None:
    """The pull request template carries the line the check reads."""
    assert "Risk class:" in TEMPLATE.read_text(encoding="utf-8")


# --- One veto blocks acceptance (RECRUIT-01 module 3 section 1) -------------------------------

THIRD = "session_THIRD00000000000000000"


@pytest.mark.parametrize(
    "comments",
    [
        pytest.param(
            [*_pair(), _record("domain", THIRD, disposition="REJECT", comment_id=3)],
            id="third reviewer rejects beside an accepting pair",
        ),
        pytest.param(
            [*_pair(), _record("assurance", THIRD, disposition="REJECT", comment_id=3)],
            id="second assurance reviewer rejects",
        ),
        pytest.param(
            [*_pair(), _record("domain", DOMAIN, disposition="REJECT", comment_id=3)],
            id="a reviewer accepts then rejects at the same head",
        ),
        pytest.param(
            _pair(disposition="ACCEPT with conditions"),
            id="conditional acceptance is not acceptance",
        ),
    ],
)
def test_a_veto_at_the_head_blocks(comments: list[dict[str, Any]]) -> None:
    """VERIFY-01(5): a withheld acceptance at the head fails even beside a pair."""
    code, message = _verdict(comments)
    assert code == 1
    assert "one veto blocks acceptance" in message, message


def test_a_reviewer_may_correct_its_own_record() -> None:
    """The latest record per reviewer counts: REJECT then ACCEPT by the same lane passes."""
    comments = [
        _record("domain", DOMAIN, disposition="CHANGES-REQUESTED", comment_id=1),
        _record("domain", DOMAIN, comment_id=2),
        _record("assurance", ASSURANCE, comment_id=3),
    ]
    assert _verdict(comments)[0] == 0


def test_a_veto_on_an_older_head_does_not_block() -> None:
    """A rejection bound to a superseded head is history, not a veto at this head."""
    comments = [
        _record("domain", THIRD, disposition="REJECT", commit=OLD_HEAD, comment_id=1),
        *_pair(),
    ]
    code, message = _verdict(comments)
    assert code == 0
    assert "Notes:" in message and OLD_HEAD[:12] in message


def test_a_malformed_trusted_record_on_the_head_blocks_even_beside_a_pair() -> None:
    """N2 (#1857): a malformed trusted record naming the head fails closed."""
    missing_session = {
        "id": 9,
        "author_association": "OWNER",
        "body": (
            f"Review-Record: 1\nRole: domain\nPR: #{PR}\n"
            f"Commit: {HEAD}\nDisposition: REJECT\n"
        ),
    }
    cases = [
        (
            _record(
                "domain", THIRD, disposition="REJECT", digest="0" * 64, comment_id=9
            ),
            "SHA-256 does not match",
        ),
        (
            _record("domain", THIRD, disposition="REJECT", car="10", comment_id=9),
            "`Car:` is only for train pull requests",
        ),
        (missing_session, "8<"),
    ]
    for bad, expected in cases:
        code, message = _verdict([*_pair(), bad])
        assert code == 1, message
        assert "malformed review record" in message and expected in message, message


def test_untrusted_or_older_malformed_records_do_not_block_and_notes_print(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Untrusted or older-head malformed records warn in pass Notes without blocking."""
    untrusted = _record(
        "domain", THIRD, disposition="REJECT", association="NONE", comment_id=8
    )
    older_bad = _record(
        "domain",
        THIRD,
        disposition="REJECT",
        commit=OLD_HEAD,
        digest="0" * 64,
        comment_id=9,
    )
    _env(monkeypatch)
    _stub(
        monkeypatch,
        {"commits": [COMMITS], "comments": [[untrusted, older_bad, *_pair()]]},
    )
    assert check.main() == 0
    out = capsys.readouterr().out
    assert "Notes:" in out
    assert "not the owner or a collaborator" in out
    assert "SHA-256 does not match" in out


# --- Record shape (mutation survivors on the first head) --------------------------------------


@pytest.mark.parametrize(
    ("comment", "expected"),
    [
        pytest.param(
            _record("reviewer", DOMAIN), "must be domain or assurance", id="role"
        ),
        pytest.param(_record("domain", DOMAIN, version="2"), "unknown", id="version"),
        pytest.param(_record("domain", DOMAIN, car="x"), "`Car:` must be", id="car"),
    ],
)
def test_malformed_records_are_refused(comment: dict[str, Any], expected: str) -> None:
    """Each header field is validated, not just present."""
    record, reason = check.parse_record(comment)
    assert record is None and expected in reason


def test_two_record_blocks_in_one_comment_are_refused() -> None:
    """One comment carries exactly one record, so it cannot hold both roles."""
    one, two = _pair()
    merged = {**one, "body": one["body"] + "\n" + two["body"]}
    record, reason = check.parse_record(merged)
    assert record is None and "exactly one record block" in reason


def test_a_lower_case_disposition_still_accepts() -> None:
    """Dispositions are compared upper-cased."""
    assert _verdict(_pair(disposition="accept"))[0] == 0


def test_a_capitalised_session_prefix_still_matches_the_writer() -> None:
    """`Session_X` and `session_X` name the same session."""
    capitalised = "Session_" + WRITER.split("_", 1)[1]
    code, message = _verdict([_record("domain", capitalised), _pair()[1]])
    assert code == 1 and "wrote a commit here" in message


def test_mixed_case_session_id_blocks_self_approval_and_dual_lane_bypass() -> None:
    """W1-H5-B01: `session_ABC123456` and `session_abc123456` normalize to one identity."""
    mixed_commits = [
        {
            "commit": {
                "message": "feat: change (#1900)\n\nClaude-Session: session_ABC123456\n"
            }
        }
    ]
    # 1. Self-approval bypass attempt via lowercase reviewer vs uppercase commit trailer
    code_self, msg_self = _verdict(
        [
            _record("domain", "session_abc123456", comment_id=1),
            _record("assurance", "session_DEF789012", comment_id=2),
        ],
        commits=mixed_commits,
    )
    assert code_self == 1
    assert "wrote a commit here" in msg_self

    # 2. Single-reviewer dual-lane bypass attempt via mixed-case session_<id>
    code_dual, msg_dual = _verdict(
        [
            _record("domain", "session_def789012", comment_id=1),
            _record("assurance", "session_DEF789012", comment_id=2),
        ],
        commits=mixed_commits,
    )
    assert code_dual == 1
    assert "two distinct reviewers" in msg_dual

    # 3. Positive control: two distinct non-writer sessions pass regardless of casing
    code_ok, msg_ok = _verdict(
        [
            _record("domain", "session_DEF789012", comment_id=1),
            _record("assurance", "session_GHI345678", comment_id=2),
        ],
        commits=mixed_commits,
    )
    assert code_ok == 0, msg_ok


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("**Risk class:** R2", "R2"),
        ("- Risk class: R3", "R3"),
        ("* **Risk class:** R1", "R1"),
        ("Risk class: r2", None),
        ("Risk class:", None),
        ("The Risk class: R3 line is elsewhere", None),
    ],
)
def test_risk_class_line_forms(line: str, expected: str | None) -> None:
    """A bullet or bold label is read; a lower-case or empty class is not a declaration."""
    assert check.risk_class(f"## Summary\n{line}\n") == expected


def test_the_unedited_template_declares_nothing() -> None:
    """The template's guidance sits above the line, so an unedited body fails closed."""
    assert check.risk_class(TEMPLATE.read_text(encoding="utf-8")) is None


# --- Dependabot ------------------------------------------------------------------------------


def test_a_dependabot_pull_request_is_read_as_r2() -> None:
    """REVIEW-01 classes dependency bumps as R2: no class line still needs the pair."""
    body = "Bumps foo from 1.0 to 1.1."
    code, message = _verdict([], body=body, author="dependabot[bot]")
    assert code == 1 and "R2 needs" in message
    assert _verdict(_pair(), body=body, author="dependabot[bot]")[0] == 0
    assert "declare the risk class" in _verdict(_pair(), body=body, author="someone")[1]


# --- Trains: one pair per car (TRAIN-01, module 3 section 8) ---------------------------------

TRAIN_REF = "train/2026-11-21-1"
TRAIN_COMMITS = [
    {"commit": {"message": "docs: car a (#10)\n\nbody"}},
    {"commit": {"message": "fix: car b (#11)"}},
]


def _car_pair(car: str, base_id: int) -> list[dict[str, Any]]:
    return [
        _record("domain", f"session_D{car}", car=car, comment_id=base_id),
        _record("assurance", f"session_A{car}", car=car, comment_id=base_id + 1),
    ]


def _train(comments: list[dict[str, Any]]) -> tuple[int, str]:
    return _verdict(comments, commits=TRAIN_COMMITS, head_ref=TRAIN_REF)


def test_a_train_needs_a_pair_for_every_car() -> None:
    """One pair is not enough on a train: each car carries its own forward."""
    code, message = _train(_car_pair("10", 1))
    assert code == 1 and "car #11" in message
    assert _train(_car_pair("10", 1) + _car_pair("11", 3))[0] == 0


def test_a_train_record_without_a_car_does_not_count() -> None:
    """Records on a train must say which car they carry forward."""
    code, message = _train(_pair())
    assert code == 1 and "must name one of the cars" in message


def test_a_veto_on_any_car_blocks_the_train() -> None:
    """A withheld acceptance for one car blocks the whole train."""
    comments = _car_pair("10", 1) + _car_pair("11", 3)
    comments.append(
        _record("domain", "session_D11", car="11", disposition="REJECT", comment_id=9)
    )
    code, message = _train(comments)
    assert code == 1 and "one veto blocks acceptance" in message


def test_a_train_with_no_car_subjects_fails_closed() -> None:
    """A train branch whose commits name no car cannot be judged per car."""
    unnumbered = [{"commit": {"message": "docs: a car with no number"}}]
    code, message = _verdict(_pair(), commits=unnumbered, head_ref=TRAIN_REF)
    assert code == 1 and "cannot be judged per car" in message


def test_one_unnumbered_car_fails_the_whole_train() -> None:
    """A car without a number cannot ride on the other cars' pairs."""
    commits = [*TRAIN_COMMITS, {"commit": {"message": "fix: car c, no number"}}]
    comments = _car_pair("10", 1) + _car_pair("11", 3)
    code, message = _verdict(comments, commits=commits, head_ref=TRAIN_REF)
    assert code == 1 and "cannot be judged per car" in message


def test_a_car_subject_ending_in_a_number_list_names_its_last_number() -> None:
    """`(#1578, #1800)` is car #1800, so car #1800 needs its own pair."""
    commits = [
        *TRAIN_COMMITS,
        {"commit": {"message": "feat: x (15.28.0) (#1578, #1800)"}},
    ]
    assert check.train_cars(TRAIN_REF, commits) == ["10", "11", "1800"]
    comments = _car_pair("10", 1) + _car_pair("11", 3)
    code, message = _verdict(comments, commits=commits, head_ref=TRAIN_REF)
    assert code == 1 and "car #1800" in message
    comments += _car_pair("1800", 5)
    assert _verdict(comments, commits=commits, head_ref=TRAIN_REF)[0] == 0


def test_a_car_field_off_a_train_does_not_count() -> None:
    """`Car:` belongs to train records only."""
    code, message = _verdict(_car_pair("10", 1))
    assert code == 1 and "only for train pull requests" in message


def test_a_train_with_repeated_car_numbers_fails_closed() -> None:
    """N3 (#1857): two train commits ending with the same car number cannot collapse."""
    commits = [*TRAIN_COMMITS, {"commit": {"message": "fix: duplicate car (#10)"}}]
    assert check.train_cars(TRAIN_REF, commits) is None
    comments = _car_pair("10", 1) + _car_pair("11", 3)
    code, message = _verdict(comments, commits=commits, head_ref=TRAIN_REF)
    assert code == 1 and "cannot be judged per car" in message


def test_a_train_malformed_car_record_on_head_blocks_beside_valid_pairs() -> None:
    """N2 (#1857): a train record naming the head with a missing/unknown Car fails closed."""
    comments = [
        *_car_pair("10", 1),
        *_car_pair("11", 3),
        _record("domain", THIRD, disposition="REJECT", car="99", comment_id=9),
    ]
    code, message = _train(comments)
    assert code == 1
    assert (
        "malformed review record" in message and "must name one of the cars" in message
    )


# --- main(): environment, paging and fail-closed reads ----------------------------------------


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    base = {
        "PR_BODY": BODY,
        "PR_NUMBER": str(PR),
        "PR_HEAD_SHA": HEAD,
        "PR_HEAD_REF": "feature",
        "PR_AUTHOR": "arunakulat",
        "GITHUB_TOKEN": "token",
        "GITHUB_REPOSITORY": "owner/repo",
    }
    base.update(values)
    for key, value in base.items():
        monkeypatch.setenv(key, value)


def _stub(
    monkeypatch: pytest.MonkeyPatch, pages: dict[str, list[list[dict[str, Any]]]]
) -> list[str]:
    seen: list[str] = []

    def fake(repository: str, path: str, token: str) -> Any:
        seen.append(path)
        kind = path.split("?", 1)[0].rsplit("/", 1)[1]
        page = int(path.rsplit("page=", 1)[1])
        batches = pages.get(kind, []) if kind == "files" else pages[kind]
        return batches[page - 1] if page <= len(batches) else []

    monkeypatch.setattr(check, "_get_json", fake)
    return seen


def test_main_reads_every_page_and_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A record on the second page of comments is read."""
    _env(monkeypatch)
    filler = [{"id": 1000 + i, "body": "chatter"} for i in range(check._PAGE_SIZE)]
    seen = _stub(monkeypatch, {"commits": [COMMITS], "comments": [filler, _pair()]})
    assert check.main() == 0
    assert any("comments?" in p and "page=2" in p for p in seen)


def test_main_fails_closed_on_a_read_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """An API failure blocks the merge; it never passes."""
    _env(monkeypatch)

    def broken(repository: str, path: str, token: str) -> Any:
        raise OSError("connection reset")

    monkeypatch.setattr(check, "_get_json", broken)
    assert check.main() == 1


def test_main_fails_closed_on_a_non_list_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """An error object in place of a list blocks the merge."""
    _env(monkeypatch)
    monkeypatch.setattr(check, "_get_json", lambda *a: {"message": "Not Found"})
    assert check.main() == 1


@pytest.mark.parametrize(
    "values",
    [
        {"PR_HEAD_SHA": "c" * 12},
        {"PR_HEAD_SHA": ""},
        {"GITHUB_TOKEN": ""},
        {"GITHUB_REPOSITORY": ""},
        {"PR_NUMBER": "not-a-number"},
    ],
)
def test_main_fails_closed_on_missing_inputs(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str]
) -> None:
    """A short head SHA, missing token, repository or number cannot pass."""
    _env(monkeypatch, **values)
    _stub(monkeypatch, {"commits": [COMMITS], "comments": [_pair()]})
    assert check.main() == 1


def test_main_passes_r1_after_reading_only_the_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Below R2 only the changed files are read; without a token they cannot be."""
    _env(monkeypatch, PR_BODY="Risk class: R1\n")
    seen = _stub(monkeypatch, {"files": [[{"filename": "README.md"}]]})
    assert check.main() == 0
    assert seen and all("/files?" in path for path in seen)
    monkeypatch.setenv("GITHUB_TOKEN", "")
    assert check.main() == 1


def test_main_reads_dependabot_as_r2(monkeypatch: pytest.MonkeyPatch) -> None:
    """The author reaches the class decision through the environment."""
    _env(monkeypatch, PR_BODY="Bumps foo.", PR_AUTHOR="dependabot[bot]")
    _stub(monkeypatch, {"commits": [COMMITS], "comments": [[]]})
    assert check.main() == 1
    _stub(monkeypatch, {"commits": [COMMITS], "comments": [_pair()]})
    assert check.main() == 0


def test_main_reads_a_train_from_the_head_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The head branch reaches the train decision through the environment."""
    _env(monkeypatch, PR_HEAD_REF=TRAIN_REF)
    _stub(monkeypatch, {"commits": [TRAIN_COMMITS], "comments": [_car_pair("10", 1)]})
    assert check.main() == 1
    pairs = _car_pair("10", 1) + _car_pair("11", 3)
    _stub(monkeypatch, {"commits": [TRAIN_COMMITS], "comments": [pairs]})
    assert check.main() == 0


# --- Registered audit evidence is always R3 (#2688) -------------------------------------------

RECORD_PATH = "docs/evidence/audit/p01.json"
REGISTER_TEXT = f"""# Register, with docs/evidence/audit/README.md for the format.
schema_id: dutchbay.audit_evidence_admissions.v1
admissions:
  - gate: "#1159"
    evidence_key: hazard
    path: {RECORD_PATH}
"""
EVIDENCE_CHANGES = [
    pytest.param({"filename": check.EVIDENCE_REGISTER}, id="register"),
    pytest.param({"filename": RECORD_PATH}, id="listed-record"),
    pytest.param(
        {"filename": "docs/moved.json", "previous_filename": RECORD_PATH},
        id="listed-record-renamed",
    ),
    pytest.param(
        {"filename": "old.yaml", "previous_filename": check.EVIDENCE_REGISTER},
        id="register-renamed",
    ),
]


@pytest.fixture
def register(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the check at a register that lists one record."""
    path = tmp_path / check.EVIDENCE_REGISTER
    path.parent.mkdir(parents=True)
    path.write_text(REGISTER_TEXT, encoding="utf-8")
    monkeypatch.setattr(check, "_REPO_ROOT", tmp_path)
    return path


@pytest.mark.parametrize("level", ["R0", "R1", "R2", "R3"])
@pytest.mark.parametrize("change", EVIDENCE_CHANGES)
def test_a_registered_evidence_change_needs_the_pair_at_every_class(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    register: Path,
    change: dict[str, str],
    level: str,
) -> None:
    """The body's class cannot lower a change to the register or a record it lists."""
    _env(monkeypatch, PR_BODY=f"Risk class: {level}\n")
    filler = [{"filename": f"f{i}.py"} for i in range(check._PAGE_SIZE)]
    pages = {"files": [filler, [change]], "commits": [COMMITS], "comments": [[]]}
    _stub(monkeypatch, pages)
    assert check.main() == 1
    err = capsys.readouterr().err
    assert "R3 needs an accepting" in err and "#2688" in err
    _stub(monkeypatch, {**pages, "comments": [_pair()[:1]]})
    assert check.main() == 1
    _stub(monkeypatch, {**pages, "comments": [_pair()]})
    assert check.main() == 0


def test_an_undeclared_class_still_fails_with_registered_evidence() -> None:
    """The stricter reading does not replace the declaration."""
    code, message = check.evaluate(
        "", PR, HEAD, COMMITS, _pair(), evidence_paths=[check.EVIDENCE_REGISTER]
    )
    assert code == 1 and "declare the risk class" in message


@pytest.mark.parametrize(
    "name", ["README.md", "p01.json", "docs/evidence/audit/p01.js", "audit"]
)
def test_a_part_of_a_listed_path_is_not_the_listed_file(name: str) -> None:
    """Only the whole path counts, so an unrelated README keeps its class."""
    assert check.evidence_paths_changed([{"filename": name}], REGISTER_TEXT) == []


def test_a_pull_request_too_large_to_list_is_read_as_r3() -> None:
    """GitHub stops listing files at its limit, so a register change could be hidden."""
    files = [{"filename": f"f{i}.py"} for i in range(check._MAX_LISTED_FILES)]
    assert check.evidence_paths_changed(files[:-1], REGISTER_TEXT) == []
    assert check.evidence_paths_changed(files, REGISTER_TEXT)


def test_an_unreadable_register_blocks(
    monkeypatch: pytest.MonkeyPatch, register: Path
) -> None:
    """Without the register the check cannot tell what is evidence, so it fails."""
    register.unlink()
    _env(monkeypatch, PR_BODY="Risk class: R0\n")
    _stub(monkeypatch, {"files": [[]]})
    assert check.main() == 1


def test_the_register_in_this_repository_is_where_the_guards_read_it() -> None:
    """The gate and the evidence guards name the same file."""
    from analytics import audit_evidence_admission as admission

    assert check.EVIDENCE_REGISTER == admission._REGISTER_RELATIVE_PATH
    assert (check._REPO_ROOT / check.EVIDENCE_REGISTER).is_file()
