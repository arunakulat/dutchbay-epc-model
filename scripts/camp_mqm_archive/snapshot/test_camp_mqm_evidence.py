"""Adversarial synthetic oracles; no real GitHub mutations or credentials."""

from __future__ import annotations

import copy
import hashlib
from typing import Any

import camp_mqm as core
import camp_mqm_evidence as ev
import pytest

BASE, HEAD, TREE, LANDED, MAIN, BLOB = (
    "a" * 40,
    "b" * 40,
    "c" * 40,
    "d" * 40,
    "e" * 40,
    "f" * 40,
)
PR = 90
REPO = core.EPC
TIMES = ["2026-12-01T00:00:01Z", "2026-12-01T00:00:02Z", "2026-12-01T00:00:03Z"]


def fake_comment(
    issue: int, ident: int, body: str = "source", time: str = TIMES[0], repo: str = REPO
) -> dict[str, Any]:
    return {
        "id": ident,
        "issue_url": f"https://api.github.com/repos/{repo}/issues/{issue}",
        "html_url": f"https://github.com/{repo}/issues/{issue}#issuecomment-{ident}",
        "created_at": time,
        "updated_at": time,
        "body": body,
        "user": {"login": core.AUTH_LOGIN, "id": core.AUTH_USER_ID, "type": "User"},
        "author_association": core.AUTH_ASSOCIATION,
        "performed_via_github_app": None,
    }


def fake_issue(issue: int, count: int = 1, repo: str = REPO) -> dict[str, Any]:
    return {
        "number": issue,
        "url": f"https://api.github.com/repos/{repo}/issues/{issue}",
        "title": "tracker",
        "body": "",
        "state": "open",
        "labels": [],
        "comments": count,
        "updated_at": TIMES[0],
    }


def fake_pr(merged: bool = False, repo: str = REPO) -> dict[str, Any]:
    return {
        "number": PR,
        "url": f"https://api.github.com/repos/{repo}/pulls/{PR}",
        "head": {"sha": HEAD, "repo": {"full_name": repo}},
        "base": {"sha": BASE, "repo": {"full_name": repo}, "ref": "main"},
        "state": "closed" if merged else "open",
        "merged": merged,
        "merged_at": TIMES[2] if merged else None,
        "merge_commit_sha": LANDED if merged else None,
        "draft": not merged,
        "title": "candidate",
        "body": "",
        "labels": [],
        "comments": 1,
        "commits": 1,
        "review_comments": 0,
        "changed_files": 1,
    }


def fake_commit(sha: str) -> dict[str, Any]:
    return {
        "sha": sha,
        "tree": {"sha": TREE},
        "parents": [{"sha": BASE}],
        "message": "fix(scope): test\n",
        "author": {"name": "Author", "email": "a@example.test", "date": TIMES[0]},
    }


def fake_ref(sha: str) -> dict[str, Any]:
    return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": sha}}


@pytest.fixture
def api(monkeypatch):
    replies = {}
    calls = []

    def get(repo, suffix, paged=False):
        calls.append((repo, suffix, paged))
        value = replies[(repo, suffix)]
        return copy.deepcopy(value() if callable(value) else value)

    monkeypatch.setattr(core, "api", get)
    return replies, calls


def install_tracker(replies, issue, repo=REPO):
    replies[repo, f"issues/{issue}"] = fake_issue(issue, repo=repo)
    replies[repo, f"issues/{issue}/comments?per_page=100"] = [
        fake_comment(issue, issue + 10000, repo=repo)
    ]


def install_pr(replies, merged=False, repo=REPO):
    replies[repo, f"pulls/{PR}"] = fake_pr(merged, repo)
    replies[repo, f"pulls/{PR}/commits?per_page=100"] = [fake_commit(HEAD)]
    replies[repo, f"pulls/{PR}/reviews?per_page=100"] = []
    replies[repo, f"pulls/{PR}/comments?per_page=100"] = []
    replies[repo, f"pulls/{PR}/files?per_page=100"] = [
        {"filename": "a.py", "status": "modified", "sha": BLOB}
    ]
    replies[repo, f"git/trees/{TREE}?recursive=1"] = {
        "sha": TREE,
        "truncated": False,
        "tree": [{"path": "a.py", "type": "blob", "mode": "100644", "sha": BLOB}],
    }
    replies[repo, f"git/commits/{HEAD}"] = fake_commit(HEAD)
    replies[repo, f"git/commits/{LANDED}"] = fake_commit(LANDED)
    replies[repo, "git/ref/heads/main"] = fake_ref(BASE if not merged else LANDED)


def test_tracker_count_and_version_stable(api):
    replies, calls = api
    install_tracker(replies, 1353)
    result = ev.capture_tracker(REPO, 1353)
    assert len(result["records"]) == 2
    assert len(calls) == 5
    assert all(x["sha256"] == core.digest(x["payload"]) for x in result["records"])


@pytest.mark.parametrize(
    "defect", ["missing", "duplicate", "wrong_issue", "edit_same_count"]
)
def test_tracker_refuses_incomplete_or_changed_census(api, defect):
    replies, _ = api
    install_tracker(replies, 1353)
    key = (REPO, "issues/1353/comments?per_page=100")
    c = replies[key][0]
    if defect == "missing":
        replies[key] = []
    elif defect == "duplicate":
        replies[REPO, "issues/1353"]["comments"] = 2
        replies[key] = [c, c]
    elif defect == "wrong_issue":
        replies[key] = [fake_comment(1713, c["id"])]
    else:
        versions = iter([[c], [{**c, "body": "changed", "updated_at": TIMES[1]}]])
        replies[key] = lambda: next(versions)
    with pytest.raises(core.Blocked):
        ev.capture_tracker(REPO, 1353)


def hold_fixture(api, repo=REPO):
    replies, _ = api
    install_pr(replies, repo=repo)
    scope = (
        {(core.EPC, n) for n in ev.TRACKERS[core.EPC]}
        | {(repo, n) for n in ev.TRACKERS[repo]}
        | {(repo, PR)}
    )
    for r, n in scope:
        install_tracker(replies, n, r)
    census = ev.capture_subject(repo, PR, [])
    hist = []
    for row in census["records"]:
        if row["kind"] != "comment":
            continue
        p = row["payload"]
        if p["issue"] not in ev.TRACKERS[p["repository"]]:
            continue
        hist.append(
            {
                "repository": p["repository"],
                "tracker": str(p["issue"]),
                "comment_id": str(p["id"]),
                "body": p["body"],
                "sha256": p["body_sha256"],
                "created": p["created_at"],
                "updated": p["updated_at"],
                "current_version": 1,
            }
        )
    # Retain a previous version, not just the current registry projection.
    older = {
        **hist[0],
        "body": "previous restriction",
        "sha256": hashlib.sha256(b"previous restriction").hexdigest(),
        "current_version": 0,
    }
    hist.append(older)
    old = ev.steward_versions(census, hist, core.digest(hist))
    assessments = [
        {
            "key": r["key"],
            "sha256": r["sha256"],
            "disposition": "NO_HOLD",
            "reason": "synthetic independent classification",
            "restrictions": [],
        }
        for r in [*census["records"], *old]
    ]
    a = {
        "subject": census["subject"],
        "census_sha256": core.digest(census),
        "history_sha256": core.digest(hist),
        "classifications": assessments,
    }
    return census, hist, a


def resolve(c, h, a, prior=None):
    prior = [] if prior is None else prior
    return ev.resolve_holds(
        c, h, core.digest(h), a, core.digest(a), prior, core.digest(prior)
    )


def test_hold_union_preserves_history_and_nonmerge_restrictions(api):
    c, h, a = hold_fixture(api)
    a["classifications"][-1].update(
        disposition="HOLD",
        restrictions=[
            {"id": "old", "scope": "RELIANCE", "reason": "old version retained"}
        ],
    )
    prior = [
        {"id": "TEST-02", "scope": "PROJECT_EXECUTION", "reason": "not ready"},
        {"id": "merge-veto", "scope": "MERGE", "reason": "unreleased"},
    ]
    result = resolve(c, h, a, prior)
    assert result["advisory_merge_blocked"]
    assert {x["id"] for x in result["restrictions"]} == {"old", "TEST-02", "merge-veto"}
    assert result["unknown_sources"] == []
    assert result["action_permitted"] is False and result["authority_granted"] is False


def test_nonmerge_only_not_promoted_to_merge_veto_or_authority(api):
    c, h, a = hold_fixture(api)
    r = resolve(
        c, h, a, [{"id": "lender", "scope": "RELIANCE", "reason": "no reliance"}]
    )
    assert not r["advisory_merge_blocked"]
    assert r["restrictions"][0]["scope"] == "RELIANCE"
    assert not r["semantic_completeness_qualified"] and not r["authority_granted"]


def test_missing_classification_is_unknown(api):
    c, h, a = hold_fixture(api)
    deleted = a["classifications"].pop()
    r = resolve(c, h, a)
    assert r["advisory_merge_blocked"] and r["unknown_sources"] == [deleted["key"]]


@pytest.mark.parametrize(
    "defect",
    [
        "stale",
        "duplicate",
        "release",
        "unknown_scope",
        "history_missing",
        "history_altered",
        "prior_pin",
        "assessment_pin",
        "scope_missing",
        "source_mutated",
    ],
)
def test_hold_union_refuses_invalid_evidence(api, defect):
    c, h, a = hold_fixture(api)
    prior = []
    hp, ap, pp = core.digest(h), core.digest(a), core.digest(prior)
    x = a["classifications"][0]
    if defect == "stale":
        x["sha256"] = "0" * 64
    elif defect == "duplicate":
        a["classifications"].append(x.copy())
    elif defect == "release":
        x["disposition"] = "RELEASE"
    elif defect == "unknown_scope":
        x.update(
            disposition="HOLD",
            restrictions=[{"id": "bad", "scope": "other", "reason": "bad"}],
        )
    elif defect == "history_missing":
        h.pop(0)
        hp = core.digest(h)
        a["history_sha256"] = hp
    elif defect == "history_altered":
        h[0]["body"] = "altered"
        hp = core.digest(h)
        a["history_sha256"] = hp
    elif defect == "prior_pin":
        pp = "0" * 64
    elif defect == "scope_missing":
        c["scopes"].pop()
        a["census_sha256"] = core.digest(c)
    elif defect == "source_mutated":
        c["records"][0]["payload"]["body"] = "tampered"
        a["census_sha256"] = core.digest(c)
    if defect != "assessment_pin":
        ap = core.digest(a)
    else:
        ap = "0" * 64
    with pytest.raises(core.Blocked):
        ev.resolve_holds(c, h, hp, a, ap, prior, pp)


def test_native_veto_cannot_be_classified_away(api):
    c, h, a = hold_fixture(api)
    pr = next(x for x in c["records"] if x["kind"] == "pr")
    pr["payload"]["labels"] = ["DO NOT MERGE"]
    pr["sha256"] = core.digest(pr["payload"])
    a["census_sha256"] = core.digest(c)
    next(x for x in a["classifications"] if x["key"] == pr["key"])["sha256"] = pr[
        "sha256"
    ]
    assert resolve(c, h, a)["advisory_merge_blocked"]


def test_rag_census_includes_epc_authority_and_restricted_trackers(api):
    c, h, a = hold_fixture(api, core.RAG)
    assert {(core.RAG, 32), (core.RAG, 84), (core.EPC, 1713)} <= {
        tuple(x) for x in c["scopes"]
    }
    assert not resolve(c, h, a)["authority_granted"]
    h[0]["repository"] = "unapproved/repository"
    with pytest.raises(core.Blocked):
        resolve(c, h, a)


def make_receipt(replies, issue, ident, purpose, payload, time):
    body = f"CAMP-MQM-{purpose}-V1: {core.digest(payload)}"
    c = fake_comment(issue, ident, body, time)
    replies[REPO, f"issues/comments/{ident}"] = c
    full = ev._checked_comment(REPO, issue, c)
    expected = {k: v for k, v in full.items() if k not in ("body", "updated_at")}
    redacted = {k: v for k, v in full.items() if k != "body"}
    return expected, redacted


def chronology_fixture(api, times=TIMES):
    replies, _ = api
    install_pr(replies)
    scope = {"repo": REPO, "pr": PR, "work_item": 2340, "base": BASE, "paths": ["a.py"]}
    subject = {
        "repo": REPO,
        "pr": PR,
        "head": HEAD,
        "base": BASE,
        "tree": TREE,
        "manifest_sha256": hashlib.sha256(f"a.py\t{BLOB}\n".encode()).hexdigest(),
    }
    i, iv = make_receipt(replies, 1353, 1, "INTAKE", scope, times[0])
    p, pv = make_receipt(
        replies,
        PR,
        2,
        "PUBLICATION",
        {"scope_sha256": core.digest(scope), "intake": iv, "subject": subject},
        times[1],
    )
    a, _ = make_receipt(
        replies,
        1713,
        3,
        "AUTHORIZATION",
        {
            "action_id": "1" * 32,
            "action": "merge",
            "publication": pv,
            "subject": subject,
        },
        times[2],
    )
    return {
        "scope": scope,
        "subject": subject,
        "action_id": "1" * 32,
        "intake": i,
        "publication": p,
        "authorization": a,
    }


def test_external_chronology_binds_exact_subject(api):
    p = chronology_fixture(api)
    r = ev.verify_chronology(p)
    assert r["status"] == "EXTERNAL_RECEIPT_ORDER_VERIFIED"
    assert (
        not r["first_local_edit_proven"]
        and not r["authority_granted"]
        and not r["human_identity_proven"]
    )


@pytest.mark.parametrize(
    "defect",
    [
        "edited",
        "body_changed",
        "wrong_author",
        "wrong_tree",
        "base_moved",
        "changed_path",
        "wrong_blob",
        "truncated_tree",
        "wrong_action",
        "duplicate_marker",
        "boolean_id",
    ],
)
def test_chronology_refuses_changed_receipts_and_subject(api, defect):
    replies, _ = api
    p = chronology_fixture(api)
    a = replies[REPO, "issues/comments/3"]
    if defect == "edited":
        a["updated_at"] = "2026-12-01T00:01:00Z"
    elif defect == "body_changed":
        a["body"] += " changed"
    elif defect == "wrong_author":
        a["user"]["login"] = "other"
    elif defect == "wrong_tree":
        replies[REPO, f"git/commits/{HEAD}"]["tree"]["sha"] = MAIN
    elif defect == "base_moved":
        replies[REPO, "git/ref/heads/main"] = fake_ref(MAIN)
    elif defect == "changed_path":
        replies[REPO, f"pulls/{PR}/files?per_page=100"][0]["filename"] = "b.py"
    elif defect == "wrong_blob":
        replies[REPO, f"git/trees/{TREE}?recursive=1"]["tree"][0]["sha"] = MAIN
    elif defect == "truncated_tree":
        replies[REPO, f"git/trees/{TREE}?recursive=1"]["truncated"] = True
    elif defect == "wrong_action":
        p["action_id"] = "2" * 32
    elif defect == "duplicate_marker":
        a["body"] += "\n" + a["body"]
        p["authorization"]["body_sha256"] = ev.body_sha(a["body"])
    else:
        p["intake"]["author_id"] = True
    with pytest.raises(core.Blocked):
        ev.verify_chronology(p)


@pytest.mark.parametrize(
    "times", [[TIMES[0], TIMES[0], TIMES[2]], [TIMES[1], TIMES[0], TIMES[2]]]
)
def test_chronology_refuses_equal_or_reversed_external_time(api, times):
    p = chronology_fixture(api, times)
    with pytest.raises(core.Blocked, match="strictly proved"):
        ev.verify_chronology(p)


def intent():
    return {
        "repo": REPO,
        "pr": PR,
        "base": BASE,
        "head": HEAD,
        "tree": TREE,
        "message_blob": core.git_blob(fake_commit(HEAD)["message"].encode()),
        "author": "Author <a@example.test>",
        "approval_sha256": "1" * 64,
        "activation_sha256": "2" * 64,
        "authority_body_sha256": "3" * 64,
        "at": TIMES[1],
    }


def test_merge_effect_observation_does_not_permit_action(api):
    replies, _ = api
    install_pr(replies, merged=True)
    r = ev.reconcile_effect(intent())
    assert r["status"] == "MATCHING_LANDING_OBSERVED"
    assert r == ev.reconcile_effect(intent())
    assert (
        not r["action_permitted"]
        and not r["retry_permitted"]
        and not r["pending_may_be_deleted"]
        and not r["causal_request_proven"]
    )


def test_open_pr_does_not_prove_no_effect(api):
    replies, _ = api
    install_pr(replies)
    r = ev.reconcile_effect(intent())
    assert r["status"] == "UNCERTAIN_EXTERNAL_EFFECT" and not r["retry_permitted"]


@pytest.mark.parametrize(
    "defect",
    ["tree", "parent", "message", "author", "head", "chronology", "not_ancestor"],
)
def test_conflicting_landing_preserves_barrier(api, defect):
    replies, _ = api
    install_pr(replies, merged=True)
    p = intent()
    actual = replies[REPO, f"git/commits/{LANDED}"]
    if defect == "tree":
        actual["tree"]["sha"] = MAIN
    elif defect == "parent":
        actual["parents"] = [{"sha": MAIN}]
    elif defect == "message":
        actual["message"] += "different"
    elif defect == "author":
        actual["author"]["date"] = TIMES[1]
    elif defect == "head":
        replies[REPO, f"pulls/{PR}"]["head"]["sha"] = MAIN
    elif defect == "chronology":
        replies[REPO, f"pulls/{PR}"]["merged_at"] = TIMES[0]
    else:
        replies[REPO, "git/ref/heads/main"] = fake_ref(MAIN)
        replies[REPO, f"compare/{LANDED}...{MAIN}?per_page=1"] = {
            "status": "diverged",
            "base_commit": {"sha": LANDED},
            "merge_base_commit": {"sha": BASE},
            "ahead_by": 1,
            "behind_by": 1,
        }
    r = ev.reconcile_effect(p)
    assert (
        r["status"] == "CONFLICTING_OR_UNPROVEN_LANDING"
        and not r["pending_may_be_deleted"]
    )


def test_later_main_ancestry_proved(api):
    replies, _ = api
    install_pr(replies, merged=True)
    replies[REPO, "git/ref/heads/main"] = fake_ref(MAIN)
    replies[REPO, f"compare/{LANDED}...{MAIN}?per_page=1"] = {
        "status": "ahead",
        "base_commit": {"sha": LANDED},
        "merge_base_commit": {"sha": LANDED},
        "ahead_by": 2,
        "behind_by": 0,
    }
    assert ev.reconcile_effect(intent())["status"] == "MATCHING_LANDING_OBSERVED"


def test_effect_drift_and_unsupported_intent_refused(api):
    replies, _ = api
    install_pr(replies, merged=True)
    seq = iter([fake_ref(LANDED), fake_ref(MAIN)])
    replies[REPO, "git/ref/heads/main"] = lambda: next(seq)
    with pytest.raises(core.Blocked, match="observation changed"):
        ev.reconcile_effect(intent())
    with pytest.raises(core.Blocked, match="Unsupported"):
        ev.reconcile_effect({"action": "cleanup"})


def test_receipt_idempotent_and_tampered_bytes_refused(tmp_path, monkeypatch, api):
    replies, _ = api
    install_pr(replies, merged=True)
    monkeypatch.setattr(core, "LOCAL", tmp_path / "subject")
    (tmp_path / "evidence").mkdir()
    d = tmp_path / "evidence" / "effect-evidence"
    r = ev.reconcile_effect(intent())
    p = ev.persist_observation(d, r)
    ino = p.stat().st_ino
    assert ev.persist_observation(d, r) == p and p.stat().st_ino == ino
    p.write_text("{}")
    with pytest.raises(core.Blocked, match="Existing observation"):
        ev.persist_observation(d, r)
    assert p.read_text() == "{}"
    with pytest.raises(core.Blocked):
        ev.persist_observation(tmp_path / "effect-evidence", r)


def test_pending_intent_is_never_deleted(tmp_path, api, monkeypatch):
    replies, _ = api
    install_pr(replies, merged=True)
    p = tmp_path / "pending.json"
    core.write_exclusive(p, intent())
    raw = p.read_bytes()
    assert (
        ev.reconcile_effect(ev.read_evidence(p))["status"]
        == "MATCHING_LANDING_OBSERVED"
    )
    assert p.read_bytes() == raw
    with pytest.raises(core.Blocked):
        core.require_mutation_qualification()
    with pytest.raises(core.Blocked):
        core.require_automatic_landing()


def test_private_census_lane_separation_and_idempotency(tmp_path, monkeypatch, api):
    c, _, _ = hold_fixture(api, core.RAG)
    monkeypatch.setattr(core, "LOCAL", tmp_path / "subject")
    (tmp_path / "evidence").mkdir(mode=0o700)
    p = ev.persist_private("hold-census", core.RAG, c)
    assert p.parent.name == "restricted-hold-census"
    assert p.stat().st_mode & 0o077 == 0
    assert p.parent.stat().st_mode & 0o077 == 0
    assert ev.persist_private("hold-census", core.RAG, c) == p
    assert ev.read_evidence(p) == c
    with pytest.raises(core.Blocked, match="lane mismatch"):
        ev.persist_private("hold-census", core.EPC, c)
    p.chmod(0o644)
    with pytest.raises(core.Blocked, match="not private"):
        ev.persist_private("hold-census", core.RAG, c)


def test_private_census_refuses_insecure_existing_directory(tmp_path, monkeypatch, api):
    c, _, _ = hold_fixture(api)
    monkeypatch.setattr(core, "LOCAL", tmp_path / "subject")
    (tmp_path / "evidence").mkdir(mode=0o700)
    d = tmp_path / "evidence" / "general-hold-census"
    d.mkdir(mode=0o755)
    d.chmod(0o755)
    with pytest.raises(core.Blocked, match="directory is not private"):
        ev.persist_private("hold-census", core.EPC, c)
    assert not list(d.iterdir())
