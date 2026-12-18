"""Real register lane reservation (#2614, RW2-10 P0 dolphin 1)."""

from pathlib import Path

import pytest
import yaml

from analytics.contracts.ann_c_real_register_lane import (
    LANE_CONFIG_PATH,
    SCHEMA,
    RealRegisterLaneError,
    assert_real_register_admission_permitted,
    committed_real_register_lane,
    intake_register_lane_status,
    load_real_register_lane,
)

ROOT = Path(__file__).resolve().parents[2]


def test_committed_lane_config_is_fail_closed():
    lane = committed_real_register_lane()
    assert lane.schema_version == SCHEMA
    assert lane.admission_enabled is False
    assert lane.bytes_admission_enabled is False
    assert lane.stages[0] == "lane_reservation"
    assert len(lane.config_sha256) == 64


def test_loader_rejects_admission_enabled_without_override(tmp_path: Path):
    path = tmp_path / "lane.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema": SCHEMA,
                "admission_enabled": True,
                "bytes_admission_enabled": False,
                "stages": ["lane_reservation"],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RealRegisterLaneError, match="repository policy"):
        load_real_register_lane(path)
    lane = load_real_register_lane(path, allow_admission_enabled=True)
    assert lane.admission_enabled is True


def test_assert_admission_blocks_while_disabled():
    with pytest.raises(RealRegisterLaneError, match="not enabled"):
        assert_real_register_admission_permitted(context="test")


def test_intake_status_matches_committed_file():
    status = intake_register_lane_status()
    lane = committed_real_register_lane()
    assert status["producer_admission_permitted"] is False
    assert status["register_bytes_admission_permitted"] is False
    assert status["real_register_lane"]["config_sha256"] == lane.config_sha256
    assert LANE_CONFIG_PATH.is_file()
