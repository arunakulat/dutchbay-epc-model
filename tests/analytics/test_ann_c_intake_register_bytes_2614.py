"""Intake register byte admission (#2614 dolphin 2)."""

import hashlib
from pathlib import Path

import pytest
import yaml

from analytics.contracts import ann_c_real_register_lane as lane_mod
from analytics.contracts.ann_c_intake_register_bytes import (
    IntakeRegisterByteError,
    verify_register_bytes_for_record,
)
from analytics.contracts.ann_c_real_register_lane import SCHEMA, RealRegisterLaneError
from analytics.run_intake import (
    build_intake_record,
    load_intake_catalog,
    synthetic_submission,
)
from tests.analytics.test_run_intake_2541 import _answer


@pytest.fixture
def cat():
    return load_intake_catalog()


def _tower_record(cat, path: str, digest: str):
    sub = synthetic_submission(cat)
    _answer(
        sub,
        "cost_packages.tower",
        "provided",
        {"path": path, "sha256": digest},
    )
    return build_intake_record(sub, catalog=cat)


def test_bytes_admission_blocked_on_committed_config(cat, tmp_path: Path):
    register = tmp_path / "tower.yaml"
    register.write_bytes(b"x")
    digest = hashlib.sha256(b"x").hexdigest()
    record = _tower_record(cat, str(register), digest)
    with pytest.raises(RealRegisterLaneError, match="not enabled"):
        verify_register_bytes_for_record(record, cat)


def test_bytes_admission_verifies_named_file(cat, tmp_path: Path, monkeypatch):
    lane_yaml = tmp_path / "lane.yaml"
    lane_yaml.write_text(
        yaml.safe_dump(
            {
                "schema": SCHEMA,
                "admission_enabled": False,
                "bytes_admission_enabled": True,
                "stages": ["intake_bytes_admission"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(lane_mod, "LANE_CONFIG_PATH", lane_yaml)
    lane_mod.committed_real_register_lane.cache_clear()

    register = tmp_path / "tower.yaml"
    payload = b"ann-c-register-fixture"
    register.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    record = _tower_record(cat, str(register), digest)
    admitted = verify_register_bytes_for_record(
        record, cat, allow_bytes_admission_enabled=True
    )
    assert len(admitted) == 1
    assert admitted[0].field_id == "cost_packages.tower"
    assert admitted[0].verified_sha256 == digest

    bad = _tower_record(cat, str(register), "b" * 64)
    with pytest.raises(IntakeRegisterByteError, match="mismatch"):
        verify_register_bytes_for_record(bad, cat, allow_bytes_admission_enabled=True)

    lane_mod.committed_real_register_lane.cache_clear()
