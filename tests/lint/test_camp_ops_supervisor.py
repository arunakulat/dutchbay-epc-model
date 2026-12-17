"""Independent state/receipt oracles for the supervisor's bounded slice."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import camp_ops_supervisor as sup

CYCLE = "2026-12-11T22Z"


class FakeController:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.state: sup.Json = {"cycle": CYCLE, "reviews": [], "stages": {}}
        self.old: list[sup.Json] = []
        self.ids: list[int] = []
        self.scan = True
        self.fresh = True
        self.pending = 0
        self.offered = False
        self.final: sup.Json = {"status": "PARTIAL"}
        self.error: Exception | None = None

    def __call__(self, cycle: str, args: tuple[str, ...]) -> sup.Json:
        assert cycle == CYCLE
        self.calls.append(args)
        if self.error:
            raise self.error
        name = args[0]
        if name == "status":
            return dict(self.state)
        if name == "resume":
            return {"current_cycle": CYCLE, "incomplete_cycles": self.old}
        if name == "prepare":
            return {
                "cycle": CYCLE,
                "scan_complete": self.scan,
                "public_trackers": [
                    {
                        "tracker": k,
                        "coverage": "BOUNDED_COMPLETE",
                        "count": 10,
                        "pending_count": 2,
                        "private_unexpected": "NEVER EXPORT",
                    }
                    for k in ("1353", "1713", "1714")
                ],
            }
        if name == "dedup":
            return {
                "cycle": CYCLE,
                "heartbeat_ids": self.ids,
                "publish_permitted": not self.ids,
                "marker": "CAMP WHALE | UTC cycle " + CYCLE,
            }
        if name == "receipt":
            self.state["heartbeat_publisher"] = {"id": int(args[1])}
            return {"cycle": CYCLE, "receipt": int(args[1])}
        if name == "advance":
            return {
                "cycle": CYCLE,
                "steward": {
                    "caught_up": True,
                    "collector_fresh": self.fresh,
                    "version_discrepancies": 0,
                },
            }
        if name.startswith("ingest-"):
            return {"remaining_observed": self.pending}
        if name == "batch":
            if self.offered and "--scope" in args and "WB-01" in args:
                self.state["active_batch"] = {"file": "offer.json", "sha256": "a" * 64}
                return {"rows": [{"body": "PRIVATE MUST NOT LEAK"}]}
            return {"rows": []}
        if name == "finalize":
            return self.final
        raise AssertionError(args)


@pytest.fixture
def setup(tmp_path: Path) -> tuple[FakeController, sup.Supervisor, sup.Journal]:
    fake = FakeController()
    journal = sup.Journal(tmp_path / "supervisor")
    return (
        fake,
        sup.Supervisor(
            fake, journal, tmp_path, now=lambda: CYCLE, freshness=lambda *_: True
        ),
        journal,
    )


def test_missing_publication_is_a_durable_wait(setup: Any) -> None:
    fake, supervisor, journal = setup
    result = supervisor.tick()
    assert result["status"] == "WAIT_PUBLICATION"
    assert [x[0] for x in fake.calls] == ["status", "prepare", "dedup"]
    assert json.loads((journal.directory / "latest.json").read_text()) == result
    assert result["programme_certified"] is False
    assert result["publication_body"].startswith(result["marker"] + "\n")
    assert "NEVER EXPORT" not in result["publication_body"]


def test_resume_after_external_publication_without_post_or_replay(setup: Any) -> None:
    fake, supervisor, journal = setup
    assert supervisor.tick()["status"] == "WAIT_PUBLICATION"
    fake.ids = [123]
    fake.offered = True
    fake.calls.clear()
    assert supervisor.tick()["status"] == "WAIT_SEMANTIC"
    assert fake.calls[:9] == [
        ("status",),
        ("prepare",),
        ("dedup",),
        ("receipt", "123"),
        ("advance",),
        ("ingest-public", "--limit", "20"),
        ("ingest-restricted", "--limit", "20"),
        ("resume",),
        ("status",),
    ]
    assert ("batch", "--operational", "--limit", "10") in fake.calls
    assert (
        "PRIVATE MUST NOT LEAK" not in (journal.directory / "latest.json").read_text()
    )
    fake.calls.clear()
    assert supervisor.tick()["status"] == "WAIT_SEMANTIC"
    assert all(
        c[0] not in {"receipt", "batch", "submit", "resolve"} for c in fake.calls
    )


@pytest.mark.parametrize("ids", [[1, 2], [0], [True], ["1"]])
def test_duplicate_or_invalid_heartbeat_fails_closed(setup: Any, ids: Any) -> None:
    fake, supervisor, _ = setup
    fake.ids = ids
    assert supervisor.tick()["status"] == "PARTIAL"
    assert ("advance",) not in fake.calls


def test_prior_active_offer_blocks_new_offer(setup: Any) -> None:
    fake, supervisor, _ = setup
    fake.old = [{"cycle": "2026-12-11T03Z", "active_batch": True}]
    assert supervisor.tick()["status"] == "WAIT_PUBLICATION"
    fake.ids = [123]
    fake.calls.clear()
    assert supervisor.tick()["status"] == "WAIT_PRIOR_OFFER_RECONCILIATION"
    assert ("receipt", "123") in fake.calls
    assert fake.calls[-1] == ("resume",)
    assert not any(c[0] == "batch" for c in fake.calls)


def test_hour_rollover_cannot_publish_old_cycle(tmp_path: Path) -> None:
    fake = FakeController()
    journal = sup.Journal(tmp_path / "supervisor")
    count = 0

    def now() -> str:
        nonlocal count
        count += 1
        return CYCLE if count <= 4 else "2026-12-11T23Z"

    supervisor = sup.Supervisor(
        fake, journal, tmp_path, now=now, freshness=lambda *_: True
    )
    assert supervisor.tick()["status"] == "PARTIAL"
    assert all(c[0] not in {"receipt", "advance"} for c in fake.calls)


@pytest.mark.parametrize("attribute", ["scan", "fresh"])
def test_incomplete_collection_refuses_semantic_work(
    setup: Any, attribute: str
) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    setattr(fake, attribute, False)
    assert supervisor.tick()["status"] == "PARTIAL"
    assert not any(c[0] == "batch" for c in fake.calls)


def test_bounded_ingestion_and_no_cross_lane_fallback(setup: Any) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    fake.pending = 1
    assert supervisor.tick()["status"] == "PARTIAL_INGESTION"
    assert fake.calls.count(("ingest-public", "--limit", "20")) == 3
    assert not any(c[0] in {"batch", "ingest-restricted"} for c in fake.calls)


def test_empty_scopes_are_not_closure(setup: Any) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    assert supervisor.tick()["status"] == "WAIT_SCOPE_RECONCILIATION"
    scopes = [c[2] for c in fake.calls if c[:2] == ("batch", "--scope")]
    assert scopes == list(sup.ORIGINAL)
    assert ("batch", "--scope", "V7-INT", "--limit", "10", "--restricted") in fake.calls


def make_final(root: Path, count: int = 40) -> sup.Json:
    path = root / "camp-ops" / CYCLE
    path.mkdir(parents=True)
    stages = {}
    for name in sup.REQUIRED:
        file = path / (name + ".json")
        file.write_text("{}")
        stages[name] = {
            "status": "COMPLETE",
            "output": file.name,
            "sha256": sup.digest(file.read_bytes()),
        }
    groups = {"WHALE": 25, "ANN": 21, "GEO": 12}
    controls = (
        "acceptance",
        "assurance",
        "authority",
        "ci",
        "closure",
        "custody",
        "domain",
        "engineering",
        "landing",
        "runtime",
        "scope",
        "tests",
    )
    columns = [
        {
            "id": f"{group}-{i}",
            "programme": group,
            "cells": {
                k: {"state": "U", "receipts": [], "note": "", "exact_subject": None}
                for k in controls
            },
        }
        for group, size in groups.items()
        for i in range(size)
    ]
    matrix = {
        "generated": "time",
        "counts": groups,
        "columns": columns,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
    }
    matrix["signatures"] = sup.matrix_signatures(matrix)
    expected = {
        group: {
            "columns": size,
            "mapped_landing_verified": 0,
            "columns_with_observed_merged_prs": 0,
            "recorded_closure": 0,
            "certified_by_matrix": 0,
            "cell_states": {"U": size * 12},
        }
        for group, size in groups.items()
    }
    summary = {
        "counts": expected,
        "generated": "time",
        "matrix_cells": 696,
        "original_ten_certified": False,
        "programme_release_authority": "NONE_MATRIX_ONLY",
    }
    (path / "matrix.json").write_text(json.dumps(summary))
    stages["matrix"]["sha256"] = sup.digest((path / "matrix.json").read_bytes())
    (root / "matrix.json").write_text(json.dumps(matrix))
    state = {
        "cycle": CYCLE,
        "status": "CYCLE_REVIEW_MINIMUM_MET",
        "heartbeat_publisher": {"id": 123},
        "reviews": list(range(count)),
        "stages": stages,
        "final": {
            "reviewed": count,
            "programme_certified": False,
            "missing_observed_pending_bodies": 0,
            "matrix_generated": "time",
            "matrix_counts": expected,
        },
    }
    (path / "state.json").write_text(json.dumps(state))
    return state


def test_exact_terminal_receipt_requalifies_after_restart(
    setup: Any, tmp_path: Path
) -> None:
    fake, supervisor, _ = setup
    fake.state = make_final(tmp_path)
    fake.final = fake.state["final"] | {"status": "CYCLE_REVIEW_MINIMUM_MET"}
    result = supervisor.tick()
    assert result["status"] == "TARGET_MET"
    assert ("finalize",) in fake.calls
    assert result["controller_state_sha256"] == sup.digest(
        (tmp_path / "camp-ops" / CYCLE / "state.json").read_bytes()
    )
    assert result["programme_certified"] is False


@pytest.mark.parametrize("target_file", ["history.json", "state.json", "matrix"])
def test_tampered_terminal_evidence_cannot_be_success(
    setup: Any, tmp_path: Path, target_file: str
) -> None:
    fake, supervisor, _ = setup
    fake.state = make_final(tmp_path)
    fake.final = fake.state["final"] | {"status": "CYCLE_REVIEW_MINIMUM_MET"}
    path = (
        tmp_path / "matrix.json"
        if target_file == "matrix"
        else tmp_path / "camp-ops" / CYCLE / target_file
    )
    path.write_text('{"tampered":true}')
    assert supervisor.tick()["status"] == "PARTIAL"


def test_minimum_is_not_accelerated_target(setup: Any, tmp_path: Path) -> None:
    fake, supervisor, _ = setup
    fake.state = make_final(tmp_path, 14)
    fake.offered = True
    assert supervisor.tick()["status"] == "WAIT_SEMANTIC"


def test_failed_finalization_is_not_target_met(setup: Any) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    fake.state["reviews"] = list(range(40))
    assert supervisor.tick()["status"] == "WAIT_FINAL_RECONCILIATION"


def test_not_adopted_stops_without_work(setup: Any) -> None:
    fake, supervisor, _ = setup
    fake.error = sup.NotAdopted("not adopted")
    assert supervisor.tick()["status"] == "NOT_ADOPTED"
    assert fake.calls == [("status",)]


def test_attempt_receipt_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "receipt.json"
    sup.atomic_record(path, {"first": True})
    with pytest.raises(FileExistsError):
        sup.atomic_record(path, {"first": False})
    assert json.loads(path.read_text()) == {"first": True}


def test_cutover_requires_matching_subject_and_distinct_review_refs(
    tmp_path: Path,
) -> None:
    path = tmp_path / "supervisor-cutover.json"
    record = {
        "schema": "camp.supervisor.cutover.v1",
        "status": "ADOPTED",
        "supervisor_sha256": "b" * 64,
        "entrypoint_sha256": sup.ENTRY_SHA,
        "exclusive_writer_verified": True,
        "owner_receipt": "owner",
        "review_receipts": ["domain", "assurance"],
    }
    path.write_text(json.dumps(record))
    sup.verify_cutover(tmp_path, sup.digest(path.read_bytes()), "b" * 64)
    with pytest.raises(sup.NotAdopted):
        sup.verify_cutover(tmp_path, "0" * 64, "b" * 64)
    record["review_receipts"] = ["same", "same"]
    path.write_text(json.dumps(record))
    with pytest.raises(sup.NotAdopted):
        sup.verify_cutover(tmp_path, sup.digest(path.read_bytes()), "b" * 64)


def test_entrypoint_pin_and_exit78(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = tmp_path / "camp_ops_entry.py"
    entry.write_text("fixture")
    journal = sup.Journal(tmp_path / "supervisor")
    ctl = sup.AdoptedController(tmp_path, journal)
    with pytest.raises(sup.NotAdopted):
        ctl(CYCLE, ("status",))
    monkeypatch.setattr(sup, "ENTRY_SHA", sup.digest(entry.read_bytes()))
    monkeypatch.setattr(sup, "run_process", lambda *args: (78, b"{}"))
    with pytest.raises(sup.NotAdopted):
        ctl(CYCLE, ("status",))
    assert len(list(journal.directory.glob("*-intent.json"))) == 1
    assert len(list(journal.directory.glob("*-terminal.json"))) == 1


def test_adapter_busy_returns_to_supervisor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = tmp_path / "camp_ops_entry.py"
    entry.write_text("fixture")
    monkeypatch.setattr(sup, "ENTRY_SHA", sup.digest(entry.read_bytes()))
    monkeypatch.setattr(sup, "run_process", lambda *args: (75, b"{}"))
    monkeypatch.setattr(sup.time, "sleep", lambda _: None)
    journal = sup.Journal(tmp_path / "supervisor")
    with pytest.raises(sup.Busy):
        sup.AdoptedController(tmp_path, journal)(CYCLE, ("status",))
    assert len(list(journal.directory.glob("*-terminal.json"))) == 1


def test_queue_observation_requires_stable_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = iter(
        [
            (0, json.dumps({"object": {"sha": "a" * 40}}).encode()),
            (0, b"[]"),
            (0, json.dumps({"object": {"sha": "b" * 40}}).encode()),
        ]
    )
    monkeypatch.setattr(sup, "run_process", lambda *args: next(responses))
    with pytest.raises(sup.Blocked, match="base changed"):
        sup.queue_snapshot()


def test_supervisor_adapter_refuses_mutation_commands(tmp_path: Path) -> None:
    ctl = sup.AdoptedController(tmp_path, sup.Journal(tmp_path / "supervisor"))
    for args in (("submit",), ("resolve",), ("merge",), ("batch", "--limit", "100")):
        with pytest.raises(sup.Blocked, match="allowlist"):
            ctl(CYCLE, args)


def test_health_reports_stale_or_incomplete_not_false_success(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    instant = datetime(2026, 12, 11, 22, 5, tzinfo=UTC)
    assert sup.health(tmp_path, instant)["status"] == "STALE_OR_UNVERIFIED"
    journal = sup.Journal(tmp_path / "supervisor")
    journal.latest(
        {"cycle": CYCLE, "status": "WAIT_SEMANTIC", "at": instant.isoformat()}
    )
    assert sup.health(tmp_path, instant)["status"] == "INCOMPLETE"
    later = datetime(2026, 12, 11, 22, 11, tzinfo=UTC)
    assert sup.health(tmp_path, later)["status"] == "STALE_OR_UNVERIFIED"


def test_health_target_is_only_exact_observation(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    instant = datetime(2026, 12, 11, 22, 5, tzinfo=UTC)
    state = make_final(tmp_path)
    journal = sup.Journal(tmp_path / "supervisor")
    journal.latest(
        {
            "cycle": CYCLE,
            "status": "TARGET_MET",
            "target": 40,
            "at": instant.isoformat(),
            **sup.verify_final(tmp_path, state, CYCLE, 40),
        }
    )
    assert sup.health(tmp_path, instant)["status"] == "TARGET_MET_OBSERVED"
    (tmp_path / "matrix.json").write_text("{}")
    assert sup.health(tmp_path, instant)["status"] == "STALE_OR_UNVERIFIED"


def test_real_subprocess_terminal_and_timeout() -> None:
    import sys

    code, output = sup.run_process([sys.executable, "-c", "print('fixture')"], 5)
    assert code == 0 and output == b"fixture\n"
    with pytest.raises(sup.Blocked, match="timeout"):
        sup.run_process([sys.executable, "-c", "import time; time.sleep(10)"], 1)


def test_publication_request_rejects_malformed_summary() -> None:
    with pytest.raises(sup.Blocked):
        sup.publication_request({"public_trackers": [{"tracker": "84"}]}, CYCLE)


def _tracker_rows(*trackers: str) -> list[dict[str, object]]:
    return [
        {"tracker": t, "coverage": "BOUNDED_COMPLETE", "count": 1, "pending_count": 0}
        for t in trackers
    ]


def test_publication_request_reports_successor_tracker_when_present() -> None:
    legacy = sup.publication_request(
        {"public_trackers": _tracker_rows("1353", "1713", "1714")}, CYCLE
    )
    assert "#2541" not in legacy
    both = sup.publication_request(
        {"public_trackers": _tracker_rows("1353", "1713", "1714", "2541")}, CYCLE
    )
    assert "#1714 1 observed / 0 pending, #2541 1 observed / 0 pending" in both


@pytest.mark.parametrize(
    "rows",
    [
        ("1353", "1713", "2541"),
        ("1353", "1713", "1714", "1714"),
        ("1353", "1713", "1714", "84"),
    ],
)
def test_publication_request_requires_original_trackers(rows: tuple[str, ...]) -> None:
    with pytest.raises(sup.Blocked, match="invalid"):
        sup.publication_request({"public_trackers": _tracker_rows(*rows)}, CYCLE)


def test_cached_steward_recovery_reaches_semantic_offer(setup: Any) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    fake.fresh = False
    fake.offered = True

    def command(cycle: str, args: tuple[str, ...]) -> sup.Json:
        response: sup.Json = fake(cycle, args)
        if args == ("finalize",):
            fake.fresh = True
        return response

    supervisor.command = command
    assert supervisor.tick()["status"] == "WAIT_SEMANTIC"
    assert fake.calls.count(("advance",)) == 2
    assert fake.calls.count(("finalize",)) == 1


def test_prior_minimum_met_active_offer_not_hidden(setup: Any, tmp_path: Path) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    old = tmp_path / "camp-ops" / "2026-12-11T21Z"
    old.mkdir(parents=True)
    (old / "state.json").write_text(
        json.dumps(
            {
                "cycle": old.name,
                "status": "CYCLE_REVIEW_MINIMUM_MET",
                "active_batch": {"file": "offer.json"},
            }
        )
    )
    assert supervisor.tick()["status"] == "WAIT_PRIOR_OFFER_RECONCILIATION"
    assert not any(c[0] == "batch" for c in fake.calls)


def test_matrix_cell_change_without_shape_change_is_rejected(tmp_path: Path) -> None:
    state = make_final(tmp_path)
    path = tmp_path / "matrix.json"
    matrix = json.loads(path.read_text())
    matrix["columns"][0]["cells"]["landing"]["state"] = "V"
    path.write_text(json.dumps(matrix))
    with pytest.raises(sup.Blocked, match="matrix readback mismatch"):
        sup.verify_final(tmp_path, state, CYCLE, 40)


def test_stop_collects_own_child_and_writes_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import sys
    from threading import Timer

    marker = tmp_path / "child.pid"
    script = f"import os,time,pathlib; pathlib.Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(30)"
    original = sup.run_process
    monkeypatch.setattr(
        sup, "run_process", lambda *_: original([sys.executable, "-c", script], 5)
    )
    entry = tmp_path / "camp_ops_entry.py"
    entry.write_text("fixture")
    monkeypatch.setattr(sup, "ENTRY_SHA", sup.digest(entry.read_bytes()))
    journal = sup.Journal(tmp_path / "supervisor")
    sup.STOP.clear()
    timer = Timer(1, sup.STOP.set)
    timer.start()
    try:
        with pytest.raises(sup.StopRequested):
            sup.AdoptedController(tmp_path, journal)(CYCLE, ("status",))
        pid = int(marker.read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        terminal = list(journal.directory.glob("*-terminal.json"))
        assert len(terminal) == 1
        assert json.loads(terminal[0].read_text())["status"] == "INTERRUPTED"
    finally:
        timer.cancel()
        sup.STOP.clear()


def test_same_count_swap_invalidates_terminal_receipt(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    instant = datetime(2026, 12, 11, 22, 5, tzinfo=UTC)
    state = make_final(tmp_path)
    path = tmp_path / "matrix.json"
    matrix = json.loads(path.read_text())
    matrix["columns"][0]["cells"]["landing"]["state"] = "V"
    matrix["signatures"] = sup.matrix_signatures(matrix)
    path.write_text(json.dumps(matrix))
    expected = sup.matrix_summary_counts(matrix)
    state["final"]["matrix_counts"] = expected
    d = tmp_path / "camp-ops" / CYCLE
    stage = d / state["stages"]["matrix"]["output"]
    summary = json.loads(stage.read_text())
    summary["counts"] = expected
    stage.write_text(json.dumps(summary))
    state["stages"]["matrix"]["sha256"] = sup.digest(stage.read_bytes())
    (d / "state.json").write_text(json.dumps(state))
    journal = sup.Journal(tmp_path / "supervisor")
    journal.latest(
        {
            "cycle": CYCLE,
            "status": "TARGET_MET",
            "target": 40,
            "at": instant.isoformat(),
            **sup.verify_final(tmp_path, state, CYCLE, 40),
        }
    )
    assert sup.health(tmp_path, instant)["status"] == "TARGET_MET_OBSERVED"
    a, b = matrix["columns"][:2]
    a["cells"]["landing"], b["cells"]["landing"] = (
        b["cells"]["landing"],
        a["cells"]["landing"],
    )
    assert sup.matrix_summary_counts(matrix) == expected
    path.write_text(json.dumps(matrix))
    with pytest.raises(sup.Blocked, match="matrix readback mismatch"):
        sup.verify_final(tmp_path, state, CYCLE, 40)
    matrix["signatures"] = sup.matrix_signatures(matrix)
    path.write_text(json.dumps(matrix))
    assert sup.health(tmp_path, instant)["status"] == "STALE_OR_UNVERIFIED"


def test_positive_checkpoint_expires_without_negative_cached_flag(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime, timedelta

    d = tmp_path / "camp-ops" / CYCLE
    d.mkdir(parents=True)
    at = datetime(2026, 12, 11, 22, 5, tzinfo=UTC)
    p = d / "steward.json"
    p.write_text(
        json.dumps(
            {
                "caught_up": True,
                "collector_fresh": True,
                "anchor_count_match": True,
                "version_discrepancies": 0,
                "collector_age_seconds": 80.0,
                "generated": at.isoformat(),
            }
        )
    )
    (d / "state.json").write_text(
        json.dumps(
            {
                "cycle": CYCLE,
                "stages": {
                    "steward": {
                        "status": "COMPLETE",
                        "output": p.name,
                        "started": at.isoformat(),
                        "finished": at.isoformat(),
                        "sha256": sup.digest(p.read_bytes()),
                    }
                },
            }
        )
    )
    assert sup.steward_checkpoint_fresh(tmp_path, CYCLE, at)
    assert not sup.steward_checkpoint_fresh(tmp_path, CYCLE, at + timedelta(seconds=10))


def test_expiry_between_advance_and_offer_blocks_batch(setup: Any) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    observations = iter([True, False])
    supervisor.freshness = lambda *_: next(observations)
    assert supervisor.tick()["status"] == "PARTIAL"
    assert not any(c[0] == "batch" for c in fake.calls)


def test_signal_during_wait_is_not_locking(tmp_path: Path) -> None:
    import subprocess
    import sys

    code = """import signal,os
from scripts.camp_ops_supervisor import STOP
signal.signal(signal.SIGTERM, lambda *_: STOP.set())
signal.setitimer(signal.ITIMER_REAL, 0.05)
signal.signal(signal.SIGALRM, lambda *_: os.kill(os.getpid(), signal.SIGTERM))
STOP.wait(30)
assert STOP.is_set()
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", code], capture_output=True, timeout=3
    )
    assert run.returncode == 0, run.stderr


def test_hydra_health_cli_has_no_run_artifacts(tmp_path: Path) -> None:
    import subprocess
    import sys

    script = Path(sup.__file__).resolve()
    run = subprocess.run(
        [sys.executable, "-B", str(script), "health_only=true"],
        cwd=tmp_path,
        env={**__import__("os").environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert run.returncode in (0, 1)
    assert json.loads(run.stdout)["programme_certified"] is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("invalid_order", [False, True])
def test_steward_age_sample_before_generation_uses_stage_start(
    tmp_path: Path, invalid_order: bool
) -> None:
    from datetime import UTC, datetime, timedelta

    d = tmp_path / "camp-ops" / CYCLE
    d.mkdir(parents=True)
    started = datetime(2026, 12, 11, 22, 5, tzinfo=UTC)
    generated = started + timedelta(seconds=8)
    instant = generated + timedelta(seconds=1)
    p = d / "steward.json"
    p.write_text(
        json.dumps(
            {
                "caught_up": True,
                "collector_fresh": True,
                "anchor_count_match": True,
                "version_discrepancies": 0,
                "collector_age_seconds": 86.0,
                "generated": generated.isoformat(),
            }
        )
    )
    (d / "state.json").write_text(
        json.dumps(
            {
                "cycle": CYCLE,
                "stages": {
                    "steward": {
                        "status": "COMPLETE",
                        "output": p.name,
                        "sha256": sup.digest(p.read_bytes()),
                        "started": (instant if invalid_order else started).isoformat(),
                        "finished": generated.isoformat(),
                    }
                },
            }
        )
    )
    # Generated-based age would be 87, despite at least 95 seconds since
    # the sample in this exact synthetic timeline. The earlier bound refuses.
    assert not sup.steward_checkpoint_fresh(tmp_path, CYCLE, instant)


@pytest.mark.parametrize("mode", ["fresh", "expired", "rollover", "still_busy"])
def test_busy_retry_rechecks_every_batch_attempt(
    setup: Any, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    fake, supervisor, _ = setup
    fake.ids = [123]
    fake.offered = True
    current = CYCLE
    fresh = True
    attempts = 0

    def wait(_: float) -> None:
        nonlocal current, fresh
        if mode == "expired":
            fresh = False
        if mode == "rollover":
            current = "2026-12-11T23Z"

    def command(cycle: str, args: tuple[str, ...]) -> sup.Json:
        nonlocal attempts
        if args[0] == "batch":
            attempts += 1
            if attempts == 1 or mode == "still_busy":
                raise sup.Busy("fixture contention")
        result: sup.Json = fake(cycle, args)
        return result

    monkeypatch.setattr(sup.STOP, "wait", wait)
    supervisor.now = lambda: current
    supervisor.freshness = lambda *_: fresh
    supervisor.command = command
    result = supervisor.tick()
    assert result["status"] == ("WAIT_SEMANTIC" if mode == "fresh" else "PARTIAL")
    if mode in ("expired", "rollover"):
        assert attempts == 1
    elif mode == "still_busy":
        assert attempts == 2
    else:
        assert attempts >= 2


@pytest.mark.parametrize(
    "raw",
    [
        b'{"state":1,"state":2}',
        b'{"x":{"a":1,"a":2}}',
        b'{"value":NaN}',
        b'{"value":1e999}',
    ],
)
def test_ambiguous_and_nonfinite_json_refused(raw: bytes) -> None:
    with pytest.raises(sup.Blocked):
        sup.checked_json(raw)


def test_batch100_target_requires_exact_final_and_persisted_keys(
    tmp_path: Path,
) -> None:
    import sqlite3
    from contextlib import closing

    state = make_final(tmp_path, 500)
    state["reviews"] = [
        ["1714", str(i + 1), sup.digest(str(i).encode())] for i in range(500)
    ]
    path = tmp_path / "camp-ops" / CYCLE / "state.json"
    path.write_text(json.dumps(state))
    with closing(sqlite3.connect(tmp_path / "historical-work.sqlite3")) as db:
        db.execute(
            "create table dispositions(tracker,id,sha,state,primary key(tracker,id,sha))"
        )
        db.executemany(
            "insert into dispositions values(?,?,?,?)",
            [(*x, "REVIEWED_HISTORICAL") for x in state["reviews"]],
        )
        db.commit()
        fake = FakeController()
        fake.state = state
        fake.final = state["final"] | {"status": "CYCLE_REVIEW_MINIMUM_MET"}
        supervisor = sup.Supervisor(
            fake,
            sup.Journal(tmp_path / "supervisor"),
            tmp_path,
            target=500,
            batch100=True,
            now=lambda: CYCLE,
            freshness=lambda *_: True,
        )
        assert supervisor.tick()["status"] == "TARGET_MET"
        db.execute(
            "update dispositions set state='IMPORTED_LEDGER_DISPOSITION' where id='500'"
        )
        db.commit()
        assert supervisor.tick()["status"] == "PARTIAL"
