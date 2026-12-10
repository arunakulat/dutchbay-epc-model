"""Synthetic routing, never live GitHub or restricted data."""

import hashlib

import pytest

from scripts import steward_delivery as d

BASE = "a" * 40
BODY = hashlib.sha256(b"issue").hexdigest()


def entry(key="ANN-C-11", programme="ANN", wave=None, restricted=False):
    return {
        "id": key,
        "programme": programme,
        "wave": wave,
        "restricted": restricted,
        "status": "OPEN_OR_UNVERIFIED",
        "parent": {"repo": d.REPO, "number": 2226},
        "observations": {"parent_sha": BODY},
        "linked_prs": [],
        "candidate_prs": [],
        "candidate_criteria": [
            {"id": "x", "text": "verify gap", "disposition": "UNVERIFIED_SOURCE_CLAUSE"}
        ],
    }


def live():
    return {
        "stable_open_census": True,
        "base": BASE,
        "open_prs": [],
        "parents": {"2226": {"state": "OPEN", "body_sha256": BODY}},
        "prs": {},
    }


def test_route_confirmed_parent_not_certified_gap():
    e = entry()
    x = d.route({e["id"]: e}, live(), {})[0]
    assert x["owner"] == "Role A" and x["action"] == d.CLAIM
    assert x["candidate_criteria"][0]["status"] == "SOURCE_CLAUSE_NOT_VERIFIED_GAP"
    assert x == d.route({e["id"]: e}, live(), {})[0]


def test_prior_parent_hash_mismatch_never_drafts():
    e = entry()
    v = live()
    v["parents"]["2226"]["body_sha256"] = "b" * 64
    assert d.route({e["id"]: e}, v, {})[0]["action"] == "RECONCILE_PARENT_SOURCE"


def test_existing_link_and_candidate_do_not_duplicate():
    e = entry()
    v = live()
    v["open_prs"] = [5]
    v["prs"]["5"] = {"state": "OPEN", "headRefOid": BASE}
    e["candidate_prs"] = [{"number": 5}]
    assert d.route({e["id"]: e}, v, {})[0]["action"] == "RECONCILE_POSSIBLE_EXISTING_PR"
    e["linked_prs"] = [{"repo": d.REPO, "number": 5}]
    assert (
        d.route({e["id"]: e}, v, {})[0]["action"] == "ADVANCE_EXISTING_PR_WITHIN_SCOPE"
    )


def test_landed_is_reconcile_and_missing_is_explicit():
    e = entry()
    e["linked_prs"] = [{"repo": d.REPO, "number": 5}]
    v = live()
    assert d.route({e["id"]: e}, v, {})[0]["action"] == "RECONCILE_MISSING_PR_SUBJECT"
    v["prs"]["5"] = {"state": "MERGED", "headRefOid": BASE}
    assert (
        d.route({e["id"]: e}, v, {})[0]["action"]
        == "RECONCILE_LANDED_COMPONENT_AND_RESIDUAL"
    )


def test_later_whale_no_new_activation():
    e = entry("W2", "WHALE", 2)
    x = d.route({"W2": e}, live(), {})[0]
    assert x["owner"] == "Role B" and x["action"] == d.FIRST_WAVE
    e["linked_prs"] = [{"repo": d.REPO, "number": 5}]
    v = live()
    v["open_prs"] = [5]
    v["prs"]["5"] = {"state": "OPEN", "headRefOid": BASE}
    assert d.route({"W2": e}, v, {})[0]["action"] == "ADVANCE_EXISTING_PR_WITHIN_SCOPE"


def test_boundary_and_geo_routing():
    public = entry()
    geo = entry("GEO-001", "GEO", None, True)
    geo["secret"] = "restricted sentinel"
    r = {"schema": 1, "entries": {public["id"]: public, geo["id"]: geo}}
    assert set(d.scope(r, "general")) == {public["id"]}
    x = d.restricted_routes(d.scope(r, "restricted"))[0]
    assert x["owner"] == "Geo Workspace Verification -03" and "secret" not in x
    with pytest.raises(ValueError):
        d.route({"GEO-001": geo}, live(), {})
    geo["restricted"] = False
    with pytest.raises(ValueError):
        d.scope(r, "general")


def test_refuse_unstable_census():
    v = live()
    v["stable_open_census"] = False
    with pytest.raises(ValueError):
        d.route({}, v, {})


def test_role_c_queue_exact_subject_no_merge_eligibility():
    e = entry()
    e["linked_prs"] = [{"repo": d.REPO, "number": 5}]
    v = live()
    v["open_prs"] = [5]
    v["prs"]["5"] = {
        "state": "OPEN",
        "headRefOid": BASE,
        "baseRefOid": BASE,
        "isDraft": True,
    }
    q = d.integration_queue(d.route({e["id"]: e}, v, {}), v)
    assert q[0]["owner"] == "Role C" and q[0]["head"] == BASE
    assert q[0]["registered_obligations"] == [e["id"]]
    assert q[0]["eligibility"] == "NOT_ESTABLISHED_BY_ROUTER"
    v["prs"].clear()
    with pytest.raises(ValueError):
        d.integration_queue([], v)


def test_observe_count_first_and_complete_open_subjects(monkeypatch):
    calls = []

    def mock(query):
        calls.append(query)
        if "pullRequests(first:100" in query:
            assert 'ref(qualifiedName:"refs/heads/main")' in query
            return {
                "ref": {"target": {"oid": BASE}},
                "pullRequests": {
                    "totalCount": 1,
                    "pageInfo": {"hasNextPage": False},
                    "nodes": [{"number": 5, "headRefOid": BASE}],
                },
            }
        return {
            "i2226": {
                "__typename": "Issue",
                "number": 2226,
                "state": "OPEN",
                "body": "issue",
                "updatedAt": "t",
            },
            "p5": {
                "number": 5,
                "headRefOid": BASE,
                "baseRefOid": BASE,
                "state": "OPEN",
                "isDraft": True,
            },
        }

    monkeypatch.setattr(d, "graphql", mock)
    v = d.observe({"ANN-C-11": entry()})
    assert len(calls) == 3 and v["open_prs"] == [5]
    assert v["parents"]["2226"]["body_sha256"] == BODY
    assert v["prs"]["5"]["headRefOid"] == BASE


def test_observe_rejects_truncated_census(monkeypatch):
    monkeypatch.setattr(
        d,
        "graphql",
        lambda _: {
            "ref": {"target": {"oid": BASE}},
            "pullRequests": {
                "totalCount": 101,
                "pageInfo": {"hasNextPage": True},
                "nodes": [],
            },
        },
    )
    with pytest.raises(ValueError, match="incomplete"):
        d.observe({})


def test_consistent_repo_default_and_malformed_link():
    e = entry()
    e["linked_prs"] = [{"number": 5}]
    v = live()
    v["prs"]["5"] = {"state": "MERGED"}
    assert d.refs({e["id"]: e})[1] == {5}
    assert (
        d.route({e["id"]: e}, v, {})[0]["action"]
        == "RECONCILE_LANDED_COMPONENT_AND_RESIDUAL"
    )
    e["linked_prs"].append({"repo": "other", "number": 6})
    assert d.route({e["id"]: e}, v, {})[0]["action"] == "RECONCILE_MALFORMED_PR_LINK"


def test_changed_parent_hash_changes_identity_even_when_both_mismatch():
    e = entry()
    v = live()
    v["parents"]["2226"]["body_sha256"] = "b" * 64
    a = d.route({e["id"]: e}, v, {})[0]
    v["parents"]["2226"]["body_sha256"] = "c" * 64
    b = d.route({e["id"]: e}, v, {})[0]
    assert a["action"] == b["action"] == "RECONCILE_PARENT_SOURCE"
    assert a["work_package_id"] != b["work_package_id"]


def test_restricted_whale_wave_preserved():
    e = entry("W", "WHALE", 2, True)
    assert d.restricted_routes({"W": e})[0]["action"] == d.FIRST_WAVE


def test_candidate_missing_or_landed_never_gap_claim():
    e = entry()
    e["candidate_prs"] = [{"number": 5}]
    v = live()
    assert d.route({e["id"]: e}, v, {})[0]["action"] == "RECONCILE_MISSING_PR_SUBJECT"
    v["prs"]["5"] = {"state": "MERGED"}
    assert d.route({e["id"]: e}, v, {})[0]["action"] == "RECONCILE_POSSIBLE_EXISTING_PR"
