"""Negative and restart oracles for exact CAMP gateway transaction boundaries."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_ops_gateway as g
from scripts import camp_ops_supervisor as sup

CYCLE = "2026-12-12T01Z"
NOW = datetime(2026, 12, 12, 1, 10, tzinfo=UTC)
ISSUES = f"https://api.github.com/repos/{g.REPO}/issues"
AUTH = g.FallbackAuthority("fixture-only", True, g.PUBLISHER_ID)


class Fixture:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.published: g.Json | None = None
        self.state: g.Json = {"cycle": CYCLE}
        self.identity_id = g.PUBLISHER_ID
        self.mode = "normal"
        self.now = NOW
        self.custody = True

    def check_custody(self) -> None:
        if not self.custody:
            raise sup.Blocked("fixture custody lost")

    def control(self, cycle: str, args: tuple[str, ...], payload: Any) -> g.Json:
        assert cycle == CYCLE
        self.calls.append(args[0])
        if args == ("prepare",):
            return {
                "cycle": cycle,
                "scan_complete": True,
                "public_trackers": [
                    {
                        "tracker": k,
                        "coverage": "BOUNDED_COMPLETE",
                        "count": 10,
                        "pending_count": 1,
                    }
                    for k in sorted(g.PUBLIC)
                ],
            }
        if args == ("dedup",):
            ids = [42] if self.published else []
            if self.mode == "duplicate":
                ids = [42, 43]
            return {
                "cycle": cycle,
                "marker": "CAMP WHALE | UTC cycle " + cycle,
                "heartbeat_ids": ids,
                "publish_permitted": not ids,
            }
        if args == ("receipt", "42"):
            assert self.published
            self.state["heartbeat_publisher"] = {
                "id": 42,
                "publisher_id": g.PUBLISHER_ID,
                "sha256": g.sha(self.published["body"].encode()),
                "cycle": CYCLE,
            }
            return {"cycle": cycle, "receipt": 42}
        if args == ("status",):
            return self.state
        raise AssertionError(args)

    def identity(self) -> g.Json:
        self.calls.append("identity")
        return {"id": self.identity_id}

    def comment(self, ident: int) -> g.Json:
        assert ident == 42 and self.published
        return self.published

    def publish(self, body: str) -> g.Json:
        self.calls.append("POST")
        if self.mode != "timeout-before":
            self.published = {
                "id": 42,
                "user": {"id": g.PUBLISHER_ID},
                "author_association": "OWNER",
                "issue_url": f"{ISSUES}/{g.MESSAGES_TRACKER}",
                "body": body,
                "created_at": "2026-12-12T01:10:02Z",
            }
        if self.mode in ("timeout-before", "timeout-after"):
            raise subprocess.TimeoutExpired("fixture", 1)
        assert self.published
        return self.published


@pytest.fixture
def pub(tmp_path: Path) -> tuple[Fixture, g.PublicationGateway]:
    f = Fixture()
    gateway = g.PublicationGateway(
        tmp_path / "publication",
        f.control,
        f,
        f.check_custody,
        clock=lambda: f.now,
    )
    return f, gateway


def test_publication_once_and_readback(pub: Any) -> None:
    f, gateway = pub
    first = gateway.execute(CYCLE, AUTH)
    assert first["verified"] is True
    assert first == gateway.execute(CYCLE, AUTH)
    assert f.calls.count("POST") == 1
    assert f.calls[f.calls.index("POST") - 1] == "dedup"


def test_timeout_after_remote_write_recovers(pub: Any) -> None:
    f, gateway = pub
    f.mode = "timeout-after"
    assert gateway.execute(CYCLE, AUTH)["verified"]
    assert gateway.execute(CYCLE, AUTH)["verified"]
    assert f.calls.count("POST") == 1


def test_ambiguous_timeout_without_write_never_blind_retries(pub: Any) -> None:
    f, gateway = pub
    f.mode = "timeout-before"
    with pytest.raises(sup.Blocked, match="outcome unresolved"):
        gateway.execute(CYCLE, AUTH)
    with pytest.raises(sup.Blocked, match="no blind retry"):
        gateway.execute(CYCLE, AUTH)
    assert f.calls.count("POST") == 1


@pytest.mark.parametrize(
    "mode", ["duplicate", "wrong_identity", "not_authorized", "rollover", "no_custody"]
)
def test_publication_refuses_invalid_preconditions(pub: Any, mode: str) -> None:
    f, gateway = pub
    authority = AUTH
    if mode == "duplicate":
        f.mode = mode
    elif mode == "wrong_identity":
        f.identity_id = 123
    elif mode == "not_authorized":
        authority = g.FallbackAuthority("", False, g.PUBLISHER_ID)
    elif mode == "rollover":
        f.now = NOW.replace(minute=59)
    elif mode == "no_custody":
        f.custody = False
    with pytest.raises(sup.Blocked):
        gateway.execute(CYCLE, authority)
    assert "POST" not in f.calls


def test_existing_exact_marker_does_not_require_fallback(pub: Any) -> None:
    f, gateway = pub
    f.publish("CAMP WHALE | UTC cycle " + CYCLE + "\nPrior connector publication.")
    f.calls.clear()
    assert gateway.execute(CYCLE, g.FallbackAuthority("", False, 0))["verified"]
    assert "POST" not in f.calls


def test_wrong_issue_or_publisher_refused_on_readback(pub: Any) -> None:
    f, gateway = pub
    f.publish("CAMP WHALE | UTC cycle " + CYCLE)
    f.published["issue_url"] = f"{ISSUES}/1353"
    with pytest.raises(sup.Blocked, match="exact authorized"):
        gateway.execute(CYCLE, AUTH)
    assert f.calls.count("POST") == 1


def source(ident: str, tracker: str = "1714") -> g.Json:
    body = "Exact synthetic evidence for source " + ident
    return {
        "tracker": tracker,
        "id": ident,
        "sha": g.sha(body.encode()),
        "body": body,
        "current_version": 1,
    }


def decision(row: g.Json, scope: str = "WB-01") -> g.Json:
    k = {x: row[x] for x in ("tracker", "id", "sha")}
    return {
        **k,
        "state": "REVIEWED_HISTORICAL",
        "scopes": [scope],
        "reason": "This precise synthetic source records prior bounded test evidence.",
        "next_action": "Retain the separate parent qualification requirement.",
        "evidence": [k],
    }


def records(
    lane: g.Lane,
    packet: g.Json,
    proposals: list[g.Json],
    deferred: list[g.Json] | None = None,
) -> tuple[g.Lane, bytes, bytes, bytes, bytes]:
    p = g.encode(packet)
    r = g.encode(
        {"packet_sha256": g.sha(p), "proposals": proposals, "deferred": deferred or []}
    )
    e = b"".join(
        g.encode(x)
        for x in [
            {"type": "thread.started", "thread_id": lane.session},
            {"type": "turn.started"},
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": r.decode().strip()},
            },
            {"type": "turn.completed"},
        ]
    )
    t = g.encode(
        {
            "exit": 0,
            "turn_completed": True,
            "session": lane.session,
            "role": lane.role,
            "packet_sha256": g.sha(p),
            "response_sha256": g.sha(r),
            "events_sha256": g.sha(e),
        }
    )
    return lane, p, r, t, e


@pytest.fixture
def semantic(tmp_path: Path) -> Any:
    root = tmp_path / "state"
    root.mkdir()
    db = sqlite3.connect(root / "historical-work.sqlite3")
    db.executescript("""
        create table sources(tracker text,id text,sha text,body text,current_version int);
        create table obligations(id text,restricted int);
        create table dispositions(tracker text,id text,sha text,state text,scopes text,reason text,evidence text,next_action text,at text default '2026-12-12T01:10:02Z');
        insert into obligations values('WB-01',0),('GEO-002',1);
    """)
    rows = [source("101"), source("102")]
    db.executemany(
        "insert into sources values(?,?,?,?,?)",
        [
            tuple(x[k] for k in ("tracker", "id", "sha", "body", "current_version"))
            for x in rows
        ],
    )
    db.commit()
    raw = g.encode(
        {"restricted": False, "rows": rows, "offered_at": "2026-12-12T01:10:00+00:00"}
    )
    offerdir = root / "camp-ops" / CYCLE
    offerdir.mkdir(parents=True)
    (offerdir / "offer.json").write_bytes(raw)
    state = {
        "cycle": CYCLE,
        "active_batch": {"file": "offer.json", "sha256": g.sha(raw)},
        "reviews": [],
    }
    lanes = [
        records(
            g.Lane(role, role + "-session", False),
            {
                "role": role,
                "restricted": False,
                "offer_sha256": g.sha(raw),
                "rows": [row],
            },
            [decision(row)],
        )
        for role, row in zip(("domain", "assurance"), rows, strict=True)
    ]
    coordinator_packet = {
        "role": "coordinator",
        "restricted": False,
        "offer_sha256": g.sha(raw),
        "rows": rows,
        "lane_decisions": [
            {"key": list(g.key(x)), "kind": "proposals", "decision": decision(x)}
            for x in rows
        ],
    }
    coordinator = records(
        g.Lane("coordinator", "coordinator-session", False),
        coordinator_packet,
        [decision(x) for x in rows],
    )
    try:
        yield root, db, rows, raw, state, lanes, coordinator
    finally:
        db.close()


def test_separate_exact_coordinator_acceptance(semantic: Any) -> None:
    _, db, rows, raw, _, lanes, coordinator = semantic
    assert g.coordinator_decisions(raw, lanes, coordinator, db) == [
        decision(x) for x in rows
    ]


def test_scope_boundary_and_exact_evidence(semantic: Any) -> None:
    _, db, rows, *_ = semantic
    with pytest.raises(sup.Blocked, match="scope or source boundary"):
        g.validate_disposition(decision(rows[0], "GEO-002"), False, db)
    bad = decision(rows[0])
    bad["evidence"].append(
        {k: source("103", "84")[k] for k in ("tracker", "id", "sha")}
    )
    with pytest.raises(sup.Blocked, match="cross-boundary"):
        g.validate_disposition(bad, False, db)
    bad = decision(rows[0])
    bad["state"] = "REVIEWED_SUPERSEDED"
    with pytest.raises(sup.Blocked, match="superseding"):
        g.validate_disposition(bad, False, db)


@pytest.mark.parametrize(
    "kind",
    [
        "overlap",
        "missing",
        "wrong_session",
        "altered_response",
        "event_output",
        "wrong_offer",
        "coordinator_reuse",
        "restricted",
    ],
)
def test_invalid_agent_or_coordinator_receipts_refused(
    semantic: Any, kind: str
) -> None:
    _, db, rows, raw, _, lanes, coordinator = semantic
    lane, p, r, t, e = lanes[0]
    if kind == "overlap":
        lanes = [lanes[0], lanes[0]]
    elif kind == "missing":
        lanes = lanes[:1]
    elif kind == "wrong_session":
        lanes[0] = (g.Lane(lane.role, "other", False), p, r, t, e)
    elif kind == "altered_response":
        lanes[0] = (lane, p, r + b" ", t, e)
    elif kind == "event_output":
        events = e.replace(b"bounded test evidence", b"altered test evidence")
        terminal = json.loads(t)
        terminal["events_sha256"] = g.sha(events)
        lanes[0] = (lane, p, r, g.encode(terminal), events)
    elif kind == "wrong_offer":
        lanes[0] = records(
            lane, {**json.loads(p), "offer_sha256": "0" * 64}, [decision(rows[0])]
        )
    elif kind == "coordinator_reuse":
        coordinator = records(
            g.Lane("coordinator", lane.session, False),
            json.loads(coordinator[1]),
            [decision(x) for x in rows],
        )
    else:
        lanes[0] = (g.Lane(lane.role, lane.session, True), p, r, t, e)
    with pytest.raises(sup.Blocked):
        g.coordinator_decisions(raw, lanes, coordinator, db)


def test_coordinator_can_defer_or_amend(semantic: Any) -> None:
    _, db, rows, raw, _, lanes, coordinator = semantic
    amended = decision(rows[0], "GOVERNANCE")
    defer = {k: rows[1][k] for k in ("tracker", "id", "sha")}
    defer["reason"] = (
        "Authoritative current evidence is missing; do not infer acceptance."
    )
    rec = records(coordinator[0], json.loads(coordinator[1]), [amended], [defer])
    assert g.coordinator_decisions(raw, lanes, rec, db) == [amended]


def test_submit_recovery_never_recredits(semantic: Any, tmp_path: Path) -> None:
    root, db, _, raw, state, lanes, coordinator = semantic
    calls = []

    def ctl(cycle: str, args: tuple[str, ...], payload: Any) -> g.Json:
        assert cycle == CYCLE
        if args == ("status",):
            result: g.Json = state
            return result
        assert args == ("submit",)
        calls.append(args)
        for x in payload:
            db.execute(
                "insert into dispositions(tracker,id,sha,state,scopes,reason,evidence,next_action) values(?,?,?,?,?,?,?,?)",
                (
                    *g.key(x),
                    x["state"],
                    json.dumps(x["scopes"]),
                    x["reason"],
                    json.dumps(x["evidence"]),
                    x["next_action"],
                ),
            )
        db.commit()
        state["reviews"] = [list(g.key(x)) for x in payload]
        state.pop("active_batch")
        raise sup.Blocked("fixture: response lost after actual commit")

    gw = g.SemanticGateway(root, tmp_path / "semantic-gateway", ctl, lambda: None)
    with pytest.raises(sup.Blocked, match="response lost"):
        gw.execute(CYCLE, raw, lanes, coordinator, qualified(lanes, coordinator))
    assert gw.execute(
        CYCLE, raw, lanes, coordinator, qualified(lanes, coordinator)
    ) == {
        "status": "ALREADY_PERSISTED",
        "persisted": 0,
        "programme_certified": False,
    }
    assert len(calls) == 1
    assert (
        len(list((tmp_path / "semantic-gateway").glob("*-semantic-receipt.json"))) == 1
    )


def test_changed_active_offer_refused(semantic: Any, tmp_path: Path) -> None:
    root, _, _, raw, state, lanes, coordinator = semantic

    def ctl(cycle: str, args: tuple[str, ...], payload: Any) -> g.Json:
        assert args == ("status",)
        result: g.Json = state
        return result

    state["active_batch"]["sha256"] = "0" * 64
    gw = g.SemanticGateway(root, tmp_path / "semantic-gateway", ctl, lambda: None)
    with pytest.raises(sup.Blocked, match="offer digest"):
        gw.execute(CYCLE, raw, lanes, coordinator, qualified(lanes, coordinator))


def qualified(lanes: Any, coordinator: Any) -> g.SemanticAuthority:
    return g.SemanticAuthority(
        "fixture", True, False, {x[0].role: x[0].session for x in [*lanes, coordinator]}
    )


def test_qualification_only_coordinator_cannot_submit(
    semantic: Any, tmp_path: Path
) -> None:
    root, _, _, raw, _, lanes, coordinator = semantic

    def refused(*args: Any) -> g.Json:
        raise AssertionError("no controller call allowed")

    gw = g.SemanticGateway(root, tmp_path / "semantic-gateway", refused, lambda: None)
    auth = qualified(lanes, coordinator)
    with pytest.raises(sup.Blocked, match="qualified semantic authority"):
        gw.execute(
            CYCLE,
            raw,
            lanes,
            coordinator,
            g.SemanticAuthority(auth.receipt, False, False, auth.sessions),
        )


def test_tool_event_rejected_even_when_digests_match(semantic: Any) -> None:
    _, _, _, _, _, lanes, _ = semantic
    lane, p, r, t, e = lanes[0]
    events = e.splitlines()
    events.insert(
        -1,
        g.encode(
            {"type": "item.completed", "item": {"type": "command_execution"}}
        ).strip(),
    )
    new_e = b"\n".join(events) + b"\n"
    terminal = json.loads(t)
    terminal["events_sha256"] = g.sha(new_e)
    with pytest.raises(sup.Blocked, match="unexpected agent tool"):
        g.verified_terminal(p, r, g.encode(terminal), new_e, lane)


def test_restricted_tool_free_transport_refuses_before_process(tmp_path: Path) -> None:
    with pytest.raises(sup.Blocked, match="restricted inference"):
        g.run_tool_free_agent(
            tmp_path / "attempt",
            tmp_path / "lock",
            g.Lane("domain", "", True),
            {"role": "domain", "restricted": True, "rows": []},
            allow_new_qualification_session=True,
        )
    assert not (tmp_path / "attempt").exists()


def test_controller_process_stop_and_real_input() -> None:
    import sys
    from threading import Timer

    sup.STOP.clear()
    try:
        code, raw = g.controller_process(
            [sys.executable, "-c", "import sys; print(sys.stdin.read())"],
            b"hello",
            timeout=5,
        )
        assert code == 0 and raw == b"hello\n"
        timer = Timer(0.2, sup.STOP.set)
        timer.start()
        try:
            with pytest.raises(sup.StopRequested):
                g.controller_process(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    b"",
                    timeout=5,
                )
        finally:
            timer.cancel()
    finally:
        sup.STOP.clear()


def test_gh_host_pinned_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def capture(args: list[str], **kwargs: Any) -> Any:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, g.encode({"id": g.PUBLISHER_ID}))

    monkeypatch.setenv("GH_HOST", "wrong.example")
    monkeypatch.setattr(g.subprocess, "run", capture)
    gh = g.GhFallback()
    gh.identity()
    gh.comment(42)
    gh.publish("fixture only")
    assert len(calls) == 3
    assert all(x[1:4] == ["api", "--hostname", "github.com"] for x in calls)


@pytest.mark.parametrize("field", ["context", "source", "deferred"])
def test_nested_boundary_rejected_before_inference(tmp_path: Path, field: str) -> None:
    row = source("101")
    packet = {
        "role": "domain",
        "restricted": False,
        "offer_sha256": "a" * 64,
        "rows": [row],
    }
    private = source("103", "84")
    if field == "context":
        packet["context"] = {"evidence": [private]}
    elif field == "source":
        row["extra"] = private
    else:
        packet["role"] = "coordinator"
        defer = {k: row[k] for k in ("tracker", "id", "sha")}
        defer.update(
            reason="Synthetic deferred evidence requires a later review.", extra=private
        )
        packet["lane_decisions"] = [
            {"key": list(g.key(row)), "kind": "deferred", "decision": defer}
        ]
    with pytest.raises(sup.Blocked):
        g.run_tool_free_agent(
            tmp_path / "attempt",
            tmp_path / "lock",
            g.Lane(packet["role"], "", False),
            packet,
            allow_new_qualification_session=True,
        )
    assert not (tmp_path / "attempt").exists()


def test_unseen_evidence_refused_and_deferred_schema(semantic: Any) -> None:
    _, db, rows, raw, _, lanes, coordinator = semantic
    bad = decision(rows[0])
    bad["evidence"].append({k: rows[1][k] for k in ("tracker", "id", "sha")})
    lanes[0] = records(lanes[0][0], json.loads(lanes[0][1]), [bad])
    with pytest.raises(sup.Blocked, match="not supplied"):
        g.coordinator_decisions(raw, lanes, coordinator, db)
    defer = {k: rows[0][k] for k in ("tracker", "id", "sha")}
    defer.update(
        reason="Synthetic deferred evidence requires a later review.",
        extra=source("103", "84"),
    )
    lanes[0] = records(lanes[0][0], json.loads(lanes[0][1]), [], [defer])
    with pytest.raises(sup.Blocked, match="unexpected deferred fields"):
        g.coordinator_decisions(raw, lanes, coordinator, db)


@pytest.mark.parametrize(
    "mode",
    [
        "credited",
        "precredit",
        "missing-proof",
        "wrong-request",
        "cancelled",
        "mixed",
        "empty-proof",
        "malformed-proof",
        "unrelated-proof",
        "missing-support",
        "duplicate-proof",
        "wrong-live-sha",
        "retired-support-proof",
        "wrong-primary-current",
        "before-offer",
        "after-commit",
        "duplicate-member",
        "duplicate-request-member",
        "future-commit",
    ],
)
def test_recover_credited_supersession_after_source_retirement(
    semantic: Any, tmp_path: Path, mode: str
) -> None:
    root, db, rows, raw, state, lanes, coordinator = semantic
    supporting = source("103")
    db.execute(
        "insert into sources values(?,?,?,?,?)",
        tuple(
            supporting[k] for k in ("tracker", "id", "sha", "body", "current_version")
        ),
    )
    db.commit()
    prior = decision(rows[0])
    prior["state"] = "REVIEWED_SUPERSEDED"
    prior["evidence"].append({k: supporting[k] for k in ("tracker", "id", "sha")})
    decisions = [prior, decision(rows[1])]
    context = {"evidence": [supporting]}
    lanes = [
        records(r[0], {**json.loads(r[1]), "context": context}, [item])
        for r, item in zip(lanes, decisions, strict=True)
    ]
    cp = {
        **json.loads(coordinator[1]),
        "context": context,
        "lane_decisions": [
            {"key": list(g.key(x)), "kind": "proposals", "decision": x}
            for x in decisions
        ],
    }
    coordinator = records(coordinator[0], cp, decisions)
    calls = []

    def ctl(cycle: str, args: tuple[str, ...], payload: Any) -> g.Json:
        if args == ("status",):
            out: g.Json = state
            return out
        assert args == ("submit",)
        calls.append(args)
        tag = (
            "reviews-"
            + g.sha(g.encode({"offer": g.sha(raw), "items": payload}).rstrip(b"\n"))[
                :20
            ]
        )
        cycle_dir = root / "camp-ops" / CYCLE
        request = cycle_dir / (tag + "-request.json")
        proof = cycle_dir / (tag + "-source-readback.json")
        if len(calls) == 2:
            assert mode == "precredit"
            assert all(g.persisted_exact(db, x) for x in payload)
            assert json.loads(request.read_bytes()) == payload and proof.is_file()
            state["reviews"] = [list(g.key(x)) for x in payload]
            state.pop("active_batch")
            return {"persisted_this_batch": len(payload), "programme_certified": False}
        request.write_bytes(
            g.encode(payload if mode != "wrong-request" else payload[:1]).rstrip(b"\n")
        )
        if mode == "duplicate-request-member":
            request.write_bytes(
                request.read_bytes().replace(
                    b'"tracker":', b'"tracker":"84","tracker":', 1
                )
            )
        if mode != "missing-proof":

            def observation(x: g.Json, is_support: bool) -> g.Json:
                row = {k: x[k] for k in ("tracker", "id", "sha")}
                row.update(
                    observed_live_sha=x["sha"],
                    current_version=True,
                    observed="2026-12-12T01:10:01+00:00",
                )
                if is_support:
                    row["supporting"] = True
                return row

            primary = [observation(x, False) for x in payload]
            refs = {g.key(e): e for x in payload for e in x["evidence"]}
            support = [observation(e, True) for e in refs.values()]
            actual = primary + support
            if mode == "empty-proof":
                actual = []
            elif mode == "unrelated-proof":
                actual = [observation(source("104"), False)]
            elif mode == "missing-support":
                actual = primary
            elif mode == "duplicate-proof":
                actual.append(actual[0])
            elif mode == "wrong-live-sha":
                actual[0]["observed_live_sha"] = "f" * 64
            elif mode == "retired-support-proof":
                next(x for x in support if x["id"] == "103")["current_version"] = False
            elif mode == "wrong-primary-current":
                actual[0]["current_version"] = False
            if mode == "before-offer":
                actual[0]["observed"] = "2026-12-12T01:09:59+00:00"
            elif mode == "after-commit":
                actual[-1]["observed"] = "2026-12-12T01:10:03+00:00"
            proof_raw = b"not JSON" if mode == "malformed-proof" else g.encode(actual)
            if mode == "duplicate-member":
                proof_raw = proof_raw.replace(
                    b'"current_version":true',
                    b'"current_version":false,"current_version":true',
                    1,
                )
            proof.write_bytes(proof_raw)
        if mode == "cancelled":
            state["cancelled_review_intents"] = {
                tag: {"request_sha256": g.sha(request.read_bytes())}
            }
        for x in (payload[1:] if mode == "mixed" else payload):
            db.execute(
                "insert into dispositions(tracker,id,sha,state,scopes,reason,evidence,next_action) values(?,?,?,?,?,?,?,?)",
                (
                    *g.key(x),
                    x["state"],
                    json.dumps(x["scopes"]),
                    x["reason"],
                    json.dumps(x["evidence"]),
                    x["next_action"],
                ),
            )
        if mode == "future-commit":
            db.execute("update dispositions set at='9999-01-01T00:00:00Z'")
        db.commit()
        if mode == "credited":
            state["reviews"] = [list(g.key(x)) for x in payload]
            state.pop("active_batch")
        raise sup.Blocked("lost response")

    gw = g.SemanticGateway(root, tmp_path / "gateway", ctl, lambda: None)
    auth = qualified(lanes, coordinator)
    with pytest.raises(sup.Blocked, match="lost response"):
        gw.execute(CYCLE, raw, lanes, coordinator, auth)
    db.execute("update sources set current_version=0 where id='103'")
    db.commit()
    with pytest.raises(sup.Blocked, match="superseding"):
        g.coordinator_decisions(raw, lanes, coordinator, db)
    if mode not in {"credited", "precredit"}:
        with pytest.raises(
            sup.Blocked,
            match="superseding" if mode == "mixed" else "pre-write",
        ):
            gw.execute(CYCLE, raw, lanes, coordinator, auth)
        assert len(calls) == 1
        return
    assert gw.execute(CYCLE, raw, lanes, coordinator, auth)["status"] == (
        "PERSISTED" if mode == "precredit" else "ALREADY_PERSISTED"
    )
    assert len(calls) == (2 if mode == "precredit" else 1)
    assert (
        gw.execute(CYCLE, raw, lanes, coordinator, auth)["status"]
        == "ALREADY_PERSISTED"
    )
    assert len(calls) == (2 if mode == "precredit" else 1)
    # Changed terminal input cannot borrow the prior credit.
    changed = records(coordinator[0], cp, [decision(rows[0]), decisions[1]])
    with pytest.raises(sup.Blocked, match="intent identity"):
        gw.execute(CYCLE, raw, lanes, changed, auth)


@pytest.mark.parametrize("pre_stopped", [True, False])
def test_agent_cooperative_stop_reaps_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pre_stopped: bool
) -> None:
    import os
    import sys
    import time
    from threading import Thread

    marker = tmp_path / "child.pid"
    exe = tmp_path / "fake-agent"
    import shlex

    code = f"import os,time,pathlib; pathlib.Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(30)"
    exe.write_text(
        "#!/bin/sh\nexec "
        + shlex.quote(sys.executable)
        + " -c "
        + shlex.quote(code)
        + "\n"
    )
    exe.chmod(0o700)
    monkeypatch.setattr(g, "AGENT_CLI", exe)
    packet = {
        "role": "domain",
        "restricted": False,
        "offer_sha256": "a" * 64,
        "rows": [source("101")],
    }
    sup.STOP.clear()

    def stop_after_start() -> None:
        deadline = time.monotonic() + 6
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.025)
        sup.STOP.set()

    timer = Thread(target=stop_after_start, daemon=True)
    try:
        if pre_stopped:
            sup.STOP.set()
        else:
            timer.start()
        with pytest.raises(sup.StopRequested):
            g.run_tool_free_agent(
                tmp_path / "attempt",
                tmp_path / "lock",
                g.Lane("domain", "", False),
                packet,
                allow_new_qualification_session=True,
                timeout=10,
            )
        if pre_stopped:
            assert not marker.exists()
        else:
            pid = int(marker.read_text())
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
            terminal = json.loads((tmp_path / "attempt" / "terminal.json").read_bytes())
            assert terminal["exit"] is None and not terminal["turn_completed"]
    finally:
        if timer.is_alive():
            timer.join(timeout=7)
        sup.STOP.clear()


@pytest.mark.parametrize("component", ["packet", "response", "terminal", "event"])
def test_strict_terminal_evidence_rejects_ambiguous_members(component: str) -> None:
    lane = g.Lane("domain", "synthetic-session", False)
    packet = g.encode({"role": "domain", "restricted": False})
    if component == "packet":
        packet = b'{"role":"other","role":"domain","restricted":false}'
    response = g.encode({"packet_sha256": g.sha(packet), "disposition": "WITHHOLD"})
    if component == "response":
        response = (
            "{"
            + '"packet_sha256":"'
            + g.sha(packet)
            + '","disposition":"ACCEPT","disposition":"WITHHOLD"}'
        ).encode()
    event = g.encode(
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": response.decode()},
        }
    ).strip()
    if component == "event":
        event = event.replace(
            b'"type":"agent_message"',
            b'"type":"command_execution","type":"agent_message"',
        )
    events = b"\n".join(
        [
            g.encode({"type": "thread.started", "thread_id": lane.session}).strip(),
            event,
            b'{"type":"turn.completed"}',
        ]
    )
    terminal = g.encode(
        {
            "exit": 0,
            "turn_completed": True,
            "session": lane.session,
            "role": lane.role,
            "packet_sha256": g.sha(packet),
            "response_sha256": g.sha(response),
            "events_sha256": g.sha(events),
        }
    )
    if component == "terminal":
        terminal = terminal.replace(b'"exit":0', b'"exit":1,"exit":0')
    with pytest.raises(sup.Blocked):
        g.verified_terminal(packet, response, terminal, events, lane)


@pytest.mark.parametrize("order", ["missing", "multiple", "before-thread"])
def test_semantic_terminal_requires_exact_turn_lifecycle(order: str) -> None:
    lane = g.Lane("domain", "fixture", False)
    lane, packet, response, terminal, events = records(
        lane, {"role": "domain", "restricted": False}, []
    )
    es = [sup.checked_json(x) for x in events.splitlines()]
    if order == "missing":
        es.pop(1)
    elif order == "multiple":
        es.insert(2, {"type": "turn.started"})
    else:
        es[0], es[2] = es[2], es[0]
    raw = b"".join(g.encode(x) for x in es)
    t = sup.checked_json(terminal)
    t["events_sha256"] = g.sha(raw)
    with pytest.raises(sup.Blocked, match="terminal"):
        g.verified_terminal(packet, response, g.encode(t), raw, lane)


def test_agent_evidence_read_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(g, "MAX_AGENT_EVIDENCE", 32)
    p = tmp_path / "events.jsonl"
    p.write_bytes(b"x" * 32)
    assert g.bounded_agent_file(p) == b"x" * 32
    p.write_bytes(b"x" * 33)
    with pytest.raises(sup.Blocked, match="read bound"):
        g.bounded_agent_file(p)


def test_stop_during_fallback_payload_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    original = g.encode

    def encode_and_stop(value: Any) -> bytes:
        raw = original(value)
        sup.STOP.set()
        return raw

    def no_spawn(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("mutating transport started after STOP during payload encoding")

    sup.STOP.clear()
    try:
        monkeypatch.setattr(g, "encode", encode_and_stop)
        monkeypatch.setattr(g.subprocess, "run", no_spawn)
        with pytest.raises(sup.StopRequested):
            g.GhFallback().publish("fixture only")
    finally:
        sup.STOP.clear()


def test_batch100_five_gateway_transactions_and_lost_response(
    semantic: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise real gateway validation, intents, exact readback and replay.

    The controller and provider receipts are synthetic; no external authority
    or production throughput is inferred.
    """
    root, db, _, _, state, _, _ = semantic
    binding = sup.RuntimeBinding(
        "a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64, "f" * 64
    )
    # Exact binding byte validation has its own independent fixture tests.
    monkeypatch.setattr(sup.RuntimeBinding, "verify", lambda self, root: None)
    calls: list[int] = []

    def ctl(cycle: str, args: tuple[str, ...], payload: Any) -> g.Json:
        assert cycle == CYCLE
        if args == ("status",):
            return state
        assert args == ("submit",) and len(payload) == 100
        calls.append(len(payload))
        for x in payload:
            db.execute(
                "insert into dispositions(tracker,id,sha,state,scopes,reason,evidence,next_action) values(?,?,?,?,?,?,?,?)",
                (
                    *g.key(x),
                    x["state"],
                    json.dumps(x["scopes"]),
                    x["reason"],
                    json.dumps(x["evidence"]),
                    x["next_action"],
                ),
            )
        db.commit()
        state["reviews"].extend([list(g.key(x)) for x in payload])
        state.pop("active_batch")
        if len(calls) == 1:
            raise sup.Blocked("fixture: lost response after commit")
        return {"persisted_this_batch": len(payload), "programme_certified": False}

    directory = tmp_path / "batch100-gateway"
    gw = g.SemanticGateway(root, directory, ctl, lambda: None, binding)
    for packet in range(5):
        rows = [source(str(1000 + packet * 100 + i)) for i in range(100)]
        db.executemany(
            "insert into sources values(?,?,?,?,?)",
            [
                tuple(x[k] for k in ("tracker", "id", "sha", "body", "current_version"))
                for x in rows
            ],
        )
        db.commit()
        raw = g.encode(
            {
                "restricted": False,
                "rows": rows,
                "offered_at": "2026-12-12T01:10:00+00:00",
            }
        )
        name = f"offer-{packet}.json"
        (root / "camp-ops" / CYCLE / name).write_bytes(raw)
        state["active_batch"] = {"file": name, "sha256": g.sha(raw)}
        lanes = []
        for role, part in (("domain", rows[:50]), ("assurance", rows[50:])):
            lanes.append(
                records(
                    g.Lane(role, role + "-session", False),
                    {
                        "role": role,
                        "restricted": False,
                        "offer_sha256": g.sha(raw),
                        "rows": part,
                    },
                    [decision(x) for x in part],
                )
            )
        coordinator = records(
            g.Lane("coordinator", "coordinator-session", False),
            {
                "role": "coordinator",
                "restricted": False,
                "offer_sha256": g.sha(raw),
                "rows": rows,
                "lane_decisions": [
                    {
                        "key": list(g.key(x)),
                        "kind": "proposals",
                        "decision": decision(x),
                    }
                    for x in sorted(rows, key=g.key)
                ],
            },
            [decision(x) for x in rows],
        )
        auth = qualified(lanes, coordinator)
        if packet == 0:
            with pytest.raises(sup.Blocked, match="lost response"):
                gw.execute(CYCLE, raw, lanes, coordinator, auth)
            gw = g.SemanticGateway(root, directory, ctl, lambda: None, binding)
            assert gw.execute(CYCLE, raw, lanes, coordinator, auth)["persisted"] == 0
        else:
            assert gw.execute(CYCLE, raw, lanes, coordinator, auth)["persisted"] == 100
        assert gw.execute(CYCLE, raw, lanes, coordinator, auth)["persisted"] == 0
    assert calls == [100] * 5
    assert db.execute("select count(*) from dispositions").fetchone()[0] == 500
    assert len({tuple(x) for x in state["reviews"]}) == 500
    assert len(list(directory.glob("*-semantic-receipt.json"))) == 5
