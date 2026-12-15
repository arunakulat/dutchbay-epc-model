"""Generate native debt results and check strict historical/wire identity."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from analytics.run_manifest import config_sha256
from scripts.ann_c_debt_serialization import canonical_debt_bytes, verify_debt_json
from tests.analytics.test_ann_c_multi_pipeline_2249 import evaluate, request


@pytest.mark.parametrize("with_bess", [False, True])
def test_native_debt_roundtrip(with_bess):
    cfg = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )
    result = evaluate(cfg, request(cfg, with_bess=with_bess))
    debt = result["debt_result"]
    pin = result["ann_c_synthetic_receipt"]["debt_result_sha256"]
    raw = json.dumps(debt, sort_keys=True, default=str).encode()
    loaded = json.loads(raw)
    assert config_sha256({"debt_result": loaded}) != pin
    receipt = verify_debt_json(raw, trusted_legacy_sha256=pin)
    assert receipt["legacy_sha256"] == pin
    assert receipt["wire_sha256"] == sha256(canonical_debt_bytes(debt)).hexdigest()
    assert canonical_debt_bytes(debt) == canonical_debt_bytes(loaded)
    assert (
        verify_debt_json(
            json.dumps(loaded, sort_keys=True, indent=2).encode(),
            trusted_legacy_sha256=pin,
        )
        == receipt
    )
    joint = verify_debt_json(
        raw, trusted_legacy_sha256=config_sha256({"debt": debt}), legacy_field="debt"
    )
    assert joint["wire_sha256"] == receipt["wire_sha256"]
    loaded["debt_total"] += 1
    with pytest.raises(ValueError, match="legacy receipt digest mismatch"):
        verify_debt_json(json.dumps(loaded).encode(), trusted_legacy_sha256=pin)


def _small():
    return {
        "annual_row_debt_period_map": [
            {"year": 1, "annual_row_index": 0},
            {"year": 10.0, "annual_row_index": 1},
        ],
        "dscr_by_year": {1: None, 10.0: 1.5},
        "debt_total": 50.0,
    }


@pytest.mark.parametrize(
    "kind",
    [
        "alias",
        "missing",
        "extra",
        "duplicate_year",
        "bool",
        "string_value",
        "other_key",
        "wrong_wrapper",
        "duplicate_json",
        "nan",
        "infinite",
    ],
)
def test_refuses_invalid_or_changed_payload(kind):
    native = _small()
    pin = config_sha256({"debt_result": native})
    raw = json.dumps(native).encode()
    wire = json.loads(raw)
    kwargs = {"trusted_legacy_sha256": pin}
    if kind == "alias":
        wire["dscr_by_year"]["1.0"] = wire["dscr_by_year"].pop("1")
    elif kind == "missing":
        del wire["dscr_by_year"]["1"]
    elif kind == "extra":
        wire["dscr_by_year"]["2"] = 1
    elif kind == "duplicate_year":
        wire["annual_row_debt_period_map"][1]["year"] = 1.0
    elif kind == "bool":
        wire["dscr_by_year"]["10.0"] = True
    elif kind == "string_value":
        wire["dscr_by_year"]["10.0"] = "1.5"
    elif kind == "other_key":
        wire["unexpected"] = {"1": 3}
    elif kind == "wrong_wrapper":
        kwargs["legacy_field"] = "debt"
    elif kind == "nan":
        wire["debt_total"] = float("nan")
    elif kind == "infinite":
        wire["debt_total"] = float("inf")
    raw = json.dumps(wire).encode()
    if kind == "duplicate_json":
        raw = raw.replace(
            b'"debt_total": 50.0', b'"debt_total": 50.0, "debt_total": 50.0'
        )
    with pytest.raises(ValueError, match="debt serialization consumer"):
        verify_debt_json(raw, **kwargs)


def test_wire_rejects_unsupported_native_mapping():
    native = _small()
    native["unexpected"] = {1: "other"}
    with pytest.raises(ValueError, match="non-string key"):
        canonical_debt_bytes(native)
