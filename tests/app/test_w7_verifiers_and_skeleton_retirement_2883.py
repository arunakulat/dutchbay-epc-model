"""Focused verification suite for W7 (#2883): verifier hooks, guard audit & skeleton retirement."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics import bess_contract_terms as bct
from analytics import bess_synthetic_assessment as bsa
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from analytics.storage_dispatch_qualification import DispatchTimestampQualificationError
from app.reports.ann_c_shared_run import (
    SharedReconciliationRequest,
    WbsLifecycleVerificationRequest,
    execute_shared_reconciliations,
)
from app.reports.shared_bess_emit import run_internal_shared_bess
from finance.bess_contract_profile_verify import BessContractProfileVerificationError
from finance.bess_synthetic_settlement_verify import BessSettlementVerificationError
from finance.covenant_replay_verify import CovenantReplayError
from finance.wbs_lifecycle_cost_verify import WbsLifecycleCostError
from scripts.ann_c_run_identity_consumer import (
    _KNOWN_RECONCILIATIONS,
    _verify_reconciliations,
)
from tests.app.test_internal_risk_joint_bess_emitters import _write_shared_bess_request
from tests.finance.test_covenant_replay_verify_2049 import (
    _valid_ledger as _valid_covenant_ledger,
)
from tests.finance.test_wbs_lifecycle_cost_verify_2226 import _valid_wbs_ledger

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_PATH = "scenarios/dutchbay_lendercase_2025Q4.yaml"
BESS_SCENARIO = "scenarios/ceb_bess_10mw_capacity_charge.yaml"


def _manifest_sha() -> str:
    return config_sha256(evaluated_scenario_config(load_scenario_config(SCENARIO_PATH)))


def test_bess_synthetic_settlement_verify_hook_happy_and_tamper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from finance.bess_synthetic_settlement import synthetic_policy_ids

    cfg = load_scenario_config(BESS_SCENARIO)
    spec = bsa.AssessmentSpec(
        evidence_kind="SYNTHETIC_NOT_CONTRACTUAL",
        base_scenario=BESS_SCENARIO,
        policy_id=sorted(synthetic_policy_ids())[0],
        start_year=2027,
        seed=0,
        trials=1,
        charge_efficiency_fraction=0.95,
        output_efficiency_fraction=0.88,
        charge_hours=4,
        discharge_hours=4,
        downside_export_loss_max_fraction=0.0,
        peak_tariff_lkr_per_kwh=45.0,
        discharge_cycles_per_year=0.0,
        issue_date="",
    )
    settled = bsa.settle_case(copy.deepcopy(cfg), spec)
    assert settled.evidence_kind == "SYNTHETIC_NOT_CONTRACTUAL"

    import finance.bess_synthetic_settlement as bss_mod

    orig_settle = bss_mod.settle_synthetic_bess

    def _tampered_settle(*args: Any, **kwargs: Any) -> Any:
        from dataclasses import replace

        real = orig_settle(*args, **kwargs)
        return replace(real, computation_sha256="0" * 64)

    monkeypatch.setattr(bss_mod, "settle_synthetic_bess", _tampered_settle)
    with pytest.raises(BessSettlementVerificationError, match="computation_sha256"):
        bsa.settle_case(copy.deepcopy(cfg), spec)


def test_bess_contract_profile_verify_hook_happy_and_tamper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_scenario_config(BESS_SCENARIO)
    res = bct.contract_terms_result(cfg, scenario=BESS_SCENARIO)
    assert res is not None
    assert res["finance_eligible"] is False

    import finance.bess_contract_profiles as bcp_mod

    orig_load = bcp_mod.load_bess_contract_profile

    def _tampered_load(profile_id: str) -> Any:
        real = orig_load(profile_id)
        return real.model_copy(update={"tender_number": "   "})

    monkeypatch.setattr(bcp_mod, "load_bess_contract_profile", _tampered_load)
    with pytest.raises(BessContractProfileVerificationError, match="tender_number"):
        bct.contract_terms_result(cfg, scenario=BESS_SCENARIO)


def test_shared_bess_dispatch_qualification_and_covenant_replay_hooks(
    tmp_path: Path,
) -> None:
    req_path = tmp_path / "bess_req.json"
    _write_shared_bess_request(req_path, hours=24)

    # Default-off covenant_replay_path leaves output free of covenant_replay key.
    out_default = tmp_path / "bess_default"
    res_default = run_internal_shared_bess(
        SCENARIO_PATH,
        str(req_path),
        out_default,
        expected_manifest_config_sha256=_manifest_sha(),
    )
    assert "covenant_replay" not in res_default

    # Opt-in valid covenant replay ledger verifies and stamps non-waiver receipt.
    cov_path = tmp_path / "covenant_replay.json"
    cov_path.write_text(json.dumps(_valid_covenant_ledger()), encoding="utf-8")
    out_cov = tmp_path / "bess_cov"
    res_cov = run_internal_shared_bess(
        SCENARIO_PATH,
        str(req_path),
        out_cov,
        expected_manifest_config_sha256=_manifest_sha(),
        covenant_replay_path=cov_path,
    )
    cr = res_cov["covenant_replay"]
    assert cr["period_count"] == 4
    assert cr["lender_covenant_waiver_granted"] is False
    assert cr["independent_r3_approved"] is False
    assert len(cr["ledger_sha256"]) == 64

    # Tampered covenant replay ledger fails closed before writing annexures.
    bad_cov = _valid_covenant_ledger()
    bad_cov["periods"][1]["covenant_locked"] = False  # type: ignore[index]
    bad_cov_path = tmp_path / "bad_covenant.json"
    bad_cov_path.write_text(json.dumps(bad_cov), encoding="utf-8")
    out_bad_cov = tmp_path / "bess_bad_cov"
    with pytest.raises(CovenantReplayError, match="covenant_locked"):
        run_internal_shared_bess(
            SCENARIO_PATH,
            str(req_path),
            out_bad_cov,
            expected_manifest_config_sha256=_manifest_sha(),
            covenant_replay_path=bad_cov_path,
        )
    assert not out_bad_cov.exists()

    # Sub-microsecond timestamps (incl. trailing-zero .1234560Z) fail qualification directly.
    for bad_ts in ("2027-01-01T00:00:00.1234567Z", "2027-01-01T00:00:00.1234560Z"):
        bad_req = json.loads(req_path.read_text(encoding="utf-8"))
        bad_req["dispatch"]["timestamps_utc"][0] = bad_ts
        bad_req_path = tmp_path / f"bad_ts_{len(bad_ts)}.json"
        bad_req_path.write_text(json.dumps(bad_req), encoding="utf-8")
        with pytest.raises(DispatchTimestampQualificationError):
            run_internal_shared_bess(
                SCENARIO_PATH,
                str(bad_req_path),
                tmp_path / f"bess_bad_ts_{len(bad_ts)}",
                expected_manifest_config_sha256=_manifest_sha(),
            )


def test_ann_c_wbs_lifecycle_verification_hook_happy_and_tamper(
    tmp_path: Path,
) -> None:
    assert "wbs_lifecycle_verification" in _KNOWN_RECONCILIATIONS
    ledger_path = tmp_path / "wbs_ledger.json"
    ledger_path.write_text(json.dumps(_valid_wbs_ledger()), encoding="utf-8")

    rec = execute_shared_reconciliations(
        SharedReconciliationRequest(
            wbs_lifecycle_verification=WbsLifecycleVerificationRequest(
                ledger_path=ledger_path
            )
        )
    )
    assert rec["executed"] == ["wbs_lifecycle_verification"]
    assert rec["finance_eligible"] is False
    wv = rec["results"]["wbs_lifecycle_verification"]
    assert wv["bankable_cost_certified"] is False
    assert wv["independent_r3_approved"] is False
    assert wv["finance_eligible"] is False
    assert wv["over_attribution_tolerance_pct"] == pytest.approx(1.0)
    assert len(wv["ledger_sha256"]) == 64

    # A2883-01: _verify_reconciliations rejects tampered wbs_lifecycle_verification
    # invariants even when digest parity matches.
    import hashlib

    from analytics.run_identity import HOLD_UNION

    def _canon(obj: Any) -> bytes:
        return (
            json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + "\n"
        ).encode()

    base_doc = {k: v for k, v in rec.items() if k != "reconciliations_sha256"}
    for field, bad_val in (
        ("bankable_cost_certified", True),
        ("independent_r3_approved", True),
        ("schema_version", "wrong-schema-v99"),
        ("ledger_sha256", "ABCD" * 16),
        ("ledger_sha256", "short"),
    ):
        tampered_doc = copy.deepcopy(base_doc)
        tampered_doc["results"]["wbs_lifecycle_verification"][field] = bad_val
        item_sha = hashlib.sha256(
            _canon(tampered_doc["results"]["wbs_lifecycle_verification"])
        ).hexdigest()
        tampered_doc["digests"]["wbs_lifecycle_verification"] = item_sha
        raw = _canon(tampered_doc)
        bundle = tmp_path / f"rec_{field}_{str(bad_val)[:4]}"
        bundle.mkdir(exist_ok=True)
        (bundle / "reconciliations.receipt.json").write_bytes(raw)
        rec_stub = {
            "file": "reconciliations.receipt.json",
            "schema": tampered_doc["schema"],
            "finance_eligible": False,
            "hold_union": list(HOLD_UNION),
            "executed": tampered_doc["executed"],
            "digests": tampered_doc["digests"],
            "reconciliations_sha256": hashlib.sha256(raw).hexdigest(),
        }
        with pytest.raises(ValueError, match="wbs_lifecycle_verification invariants"):
            _verify_reconciliations(bundle, rec_stub)

    bad_wbs = copy.deepcopy(_valid_wbs_ledger())
    bad_wbs["summary"]["capex_usd"] = 1.0  # type: ignore[index]
    bad_wbs_path = tmp_path / "bad_wbs.json"
    bad_wbs_path.write_text(json.dumps(bad_wbs), encoding="utf-8")
    with pytest.raises(WbsLifecycleCostError, match="capex_usd"):
        execute_shared_reconciliations(
            SharedReconciliationRequest(
                wbs_lifecycle_verification=WbsLifecycleVerificationRequest(
                    ledger_path=bad_wbs_path
                )
            )
        )


def test_skeletons_retired_and_coverage_map_verifiers_reached() -> None:
    for rel in (
        "finance/timeline_v14.py",
        "finance/errors.py",
        "tests/finance/test_timeline_and_errors.py",
    ):
        assert not (REPO_ROOT / rel).exists(), f"expected {rel} to be retired"
    # finance/irr_config.py retirement is deferred to its own separate PR per Owner directive.
    assert (REPO_ROOT / "finance/irr_config.py").exists()
    assert (REPO_ROOT / "tests/finance/test_irr_config.py").exists()

    roles = yaml.safe_load(
        (REPO_ROOT / "config" / "module_roles.yaml").read_text(encoding="utf-8")
    )
    entries = (
        roles["modules"] if isinstance(roles, dict) and "modules" in roles else roles
    )
    role_paths = {e["module_path"] for e in entries}
    for retired_mod in ("finance.timeline_v14", "finance.errors"):
        assert retired_mod not in role_paths
    assert "finance.irr_config" in role_paths

    cov_text = (REPO_ROOT / "docs" / "MODULE_COVERAGE_MAP.md").read_text(
        encoding="utf-8"
    )
    for mod in (
        "finance.bess_synthetic_settlement_verify",
        "finance.bess_contract_profile_verify",
        "analytics.storage_dispatch_qualification",
        "finance.covenant_replay_verify",
        "finance.wbs_lifecycle_cost_verify",
    ):
        match = re.search(rf"^\| `{re.escape(mod)}` \| ([^|]+) \|", cov_text, re.M)
        assert match is not None, f"missing {mod} in MODULE_COVERAGE_MAP.md"
        status = match.group(1).strip()
        assert status in {"pipeline", "emitter"}, f"{mod} has status={status!r}"

    audit_doc = (
        REPO_ROOT / "docs" / "governance" / "w7_readiness_guard_audit_2883.md"
    ).read_text(encoding="utf-8")
    for hold in ("#1110", "v15.6.1", "HOLD-79-80", "TEST-02", "#924", "617725"):
        assert hold in audit_doc
