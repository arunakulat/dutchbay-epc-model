"""Synthetic batch100 qualification; no live source, adoption or agent calls."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_ops_gateway as gateway
from scripts import camp_ops_observability as obs
from scripts import camp_ops_supervisor as sup


def fixture_binding(root: Path, target: int = 500) -> sup.RuntimeBinding:
    files = {}
    for name in (
        "camp_ops_entry.py",
        "camp_cycle.py",
        "camp_scan.py",
        "camp_acceptance.py",
        "camp_matrix.py",
        "camp_history_work.py",
        "steward_delta.py",
    ):
        data = ("synthetic:" + name).encode()
        (root / name).write_bytes(data)
        files[name] = sup.digest(data)
    manifest = gateway.encode({"files": files})
    (root / "manifest.json").write_bytes(manifest)
    pointer = gateway.encode(
        {
            "schema": "camp.ops.adoption.v1",
            "status": "ADOPTED",
            "manifest_path": "manifest.json",
            "manifest_sha256": sup.digest(manifest),
            "controller_path": "camp_cycle.py",
            "controller_sha256": files["camp_cycle.py"],
        }
    )
    (root / "camp-ops-active-release.json").write_bytes(pointer)
    subject = sup.digest(Path(sup.__file__).read_bytes())
    record = gateway.encode(
        {
            "schema": "camp.supervisor.cutover.v2",
            "status": "ADOPTED",
            "profile": "batch100",
            "supervisor_sha256": subject,
            "entrypoint_sha256": files["camp_ops_entry.py"],
            "adoption_pointer_sha256": sup.digest(pointer),
            "manifest_sha256": sup.digest(manifest),
            "controller_sha256": files["camp_cycle.py"],
            "transaction_limit": 100,
            "logical_target": target,
            "exclusive_writer_verified": True,
            "owner_receipt": "fixture only",
            "review_receipts": ["fixture-domain", "fixture-assurance"],
        }
    )
    (root / "supervisor-cutover.json").write_bytes(record)
    return sup.binding_from_cutover(root, sup.digest(record), subject, target)


@pytest.mark.parametrize(
    "name",
    [
        "camp_ops_entry.py",
        "camp_cycle.py",
        "camp_scan.py",
        "manifest.json",
        "camp-ops-active-release.json",
        "supervisor-cutover.json",
    ],
)
def test_runtime_binding_drift(tmp_path: Path, name: str) -> None:
    binding = fixture_binding(tmp_path)
    (tmp_path / name).write_bytes(b"changed")
    with pytest.raises((sup.Blocked, OSError)):
        binding.verify(tmp_path)


def test_adapter_requires_exact_cutover_and_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = fixture_binding(tmp_path)
    journal = sup.Journal(tmp_path / "supervisor")
    calls = []

    def run(command: list[str], timeout: int) -> tuple[int, bytes]:
        calls.append(command)
        return 0, b"{}"

    monkeypatch.setattr(sup, "run_process", run)
    ctl = sup.AdoptedController(tmp_path, journal, binding)
    assert ctl("2026-12-14T05Z", ("batch", "--operational", "--limit", "100")) == {}
    assert len(calls) == 1
    for args in (
        ("batch", "--operational", "--limit", "101"),
        ("submit",),
        ("resolve",),
        ("batch", "--limit", "500"),
    ):
        with pytest.raises(sup.Blocked):
            ctl("2026-12-14T05Z", args)
    with pytest.raises(sup.NotAdopted):
        sup.binding_from_cutover(
            tmp_path, binding.cutover_sha256, binding.supervisor_sha256, 600
        )
    with pytest.raises(sup.NotAdopted):
        sup.verify_cutover(tmp_path, binding.cutover_sha256, binding.supervisor_sha256)
    assert len(calls) == 1


def row(i: int, tracker: str = "1714") -> dict[str, Any]:
    body = f"synthetic source {i}"
    return {
        "tracker": tracker,
        "id": str(i),
        "body": body,
        "sha": sup.digest(body.encode()),
        "current_version": 1,
    }


def test_gateway_packet_limits_and_source_boundary() -> None:
    offer = {"restricted": False, "rows": [row(i) for i in range(1, 101)]}
    assert len(gateway.offered_keys(offer, 100)) == 100
    with pytest.raises(sup.Blocked):
        gateway.offered_keys(offer)
    with pytest.raises(sup.Blocked):
        gateway.offered_keys(offer | {"rows": [*offer["rows"], row(101)]}, 100)
    with pytest.raises(sup.Blocked):
        gateway.offered_keys(
            offer | {"rows": [*offer["rows"][:99], row(100, "84")]}, 100
        )
    with pytest.raises(sup.Blocked):
        gateway.offered_keys(
            offer | {"rows": [*offer["rows"][:99], offer["rows"][0]]}, 100
        )


def test_five_serial_packets_with_restart_and_sqlite_credit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cycle = "2026-12-14T05Z"
    root = tmp_path
    state: dict[str, Any] = {
        "cycle": cycle,
        "reviews": [],
        "heartbeat_publisher": {"id": 1},
        "stages": {},
    }
    with closing(sqlite3.connect(root / "historical-work.sqlite3")) as db:
        db.execute(
            "create table dispositions(tracker,id,sha,state,primary key(tracker,id,sha))"
        )
        db.commit()
        offered = []

        def control(c: str, args: tuple[str, ...]) -> dict[str, Any]:
            assert c == cycle
            if args == ("status",):
                return dict(state)
            if args == ("advance",):
                return {
                    "cycle": cycle,
                    "steward": {
                        "caught_up": True,
                        "collector_fresh": True,
                        "version_discrepancies": 0,
                    },
                }
            if args[0].startswith("ingest-"):
                return {"remaining_observed": 0}
            if args == ("resume",):
                return {"current_cycle": cycle, "incomplete_cycles": []}
            if args[0] == "batch":
                assert not state.get("active_batch")
                assert args == (
                    "batch",
                    "--scope",
                    "WB-01",
                    "--limit",
                    "100",
                    "--operational",
                )
                start = len(state["reviews"]) + 1
                rows = [row(i) for i in range(start, start + 100)]
                offered.append(rows)
                state["active_batch"] = {"file": "fixture", "sha256": "a" * 64}
                return {"rows": rows}
            if args == ("finalize",):
                state["status"] = "CYCLE_REVIEW_MINIMUM_MET"
                state["final"] = {"reviewed": len(state["reviews"])}
                return state["final"] | {"status": state["status"]}
            raise AssertionError(args)

        # The original exact stage/matrix verifier has its own regression suite.
        # This isolates the five-packet target and exact disposition-count boundary.
        def terminal(*args: Any) -> dict[str, str]:
            assert sup.verified_reviewed_count(root, state) == 500
            return {"controller_state_sha256": "a" * 64, "matrix_sha256": "b" * 64}

        monkeypatch.setattr(sup, "verify_final", terminal)
        journal = sup.Journal(root / "supervisor")

        def restart() -> sup.Supervisor:
            return sup.Supervisor(
                control,
                journal,
                root,
                target=500,
                batch100=True,
                now=lambda: cycle,
                freshness=lambda *_: True,
            )

        for i in range(5):
            s = restart()
            result = s.tick()
            assert (
                result["status"] == "WAIT_SEMANTIC"
                and result["reviewed"] == 100 * i
                and result["offered"] == 100
            )
            assert restart().tick()["status"] == "WAIT_SEMANTIC"
            assert len(offered) == i + 1
            keys = [list(gateway.key(r)) for r in offered[-1]]
            db.executemany(
                "insert into dispositions values(?,?,?,?)",
                [(*k, "REVIEWED_HISTORICAL") for k in keys],
            )
            db.commit()
            state["reviews"].extend(keys)
            state.pop("active_batch")
        assert restart().tick()["status"] == "TARGET_MET"
        assert db.execute("select count(*) from dispositions").fetchone()[0] == 500
        state["reviews"].append(state["reviews"][0])
        assert restart().tick()["status"] == "PARTIAL"
        state["reviews"].pop()
        db.execute("delete from dispositions where id='500'")
        db.commit()
        assert restart().tick()["status"] == "PARTIAL"


def test_profile_rate_floor_and_readonly() -> None:
    metrics = {
        "schema": "camp.ops.phase-metrics.v1",
        "total_attempts": 5,
        "orphan_intents": 0,
        "busy_rate": 0.3,
        "interruption_rate": 0.0,
        "failure_rate": 0.0,
        "max_stage_seconds": 1.0,
        "steward_headroom_seconds": 70.0,
    }
    rec = obs.select_adaptive_rate(
        metrics, current_target=500, current_poll_seconds=60, batch100=True
    )
    assert rec["recommended_target"] == 500 and rec["read_only_recommendation"]
    with pytest.raises(ValueError):
        obs.select_adaptive_rate(
            metrics, current_target=400, current_poll_seconds=60, batch100=True
        )


def test_original_scopes_and_lanes_precede_fallback() -> None:
    choices = sup.batch100_selections()
    assert len(choices) == 24 and len(set(choices)) == 24
    assert all(x[x.index("--limit") + 1] == "100" for x in choices)
    assert all("--operational" in x for x in choices[:12])
    assert all("--operational" not in x for x in choices[12:])
    for i, scope in enumerate(sup.ORIGINAL):
        for offset in (0, 12):
            x = choices[offset + i]
            assert x[x.index("--scope") + 1] == scope
            assert ("--restricted" in x) == (scope == "V7-INT")
