"""Tests for benchmark qualification harness and BankabilityReadinessSummary (#2635)."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from analytics.bankability_readiness import (
    BankabilityReadinessError,
    build_bankability_readiness_summary,
    load_external_gates_config,
    verify_bankability_readiness_summary,
)
from analytics.benchmark_qualification import (
    BenchmarkKpiInputs,
    BenchmarkQualificationError,
    evaluate_benchmark_qualification,
    load_benchmark_catalog,
    summarize_eya_bridge_receipt,
    verify_benchmark_qualification_receipt,
)
from analytics.camp_clean_room_guard import (
    CleanRoomReproCandidate,
    evaluate_camp_clean_room_guard,
)
from analytics.p01_completion_guard import (
    P01CompletionCandidate,
    evaluate_p01_completion_guard,
)
from analytics.p02_adjudication_guard import (
    BLOCKED_FINDING_ID,
    P02AdjudicationRequest,
    P02FindingAdjudication,
    evaluate_p02_adjudication_guard,
    load_finding_population,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

_CFG_DIGEST = "b" * 64


def _closed_form_annuity_oracle() -> dict[str, float]:
    """Independent closed-form 10-year constant-CFADS project-finance oracle (TEST-01)."""
    capex = 100_000_000.0
    debt = 70_000_000.0
    equity = capex - debt
    rate = 0.07
    tenor = 10
    discount = 0.08
    cfads = 18_000_000.0
    pmt = debt * rate / (1.0 - (1.0 + rate) ** (-tenor))
    npv = -capex + sum(cfads / ((1.0 + discount) ** t) for t in range(1, tenor + 1))

    def _bisect_irr(cfs: list[float]) -> float:
        lo, hi = -0.5, 2.0
        for _ in range(200):
            mid = 0.5 * (lo + hi)
            if sum(c / ((1.0 + mid) ** t) for t, c in enumerate(cfs)) > 0:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi) * 100.0

    return {
        "project_irr_pct": _bisect_irr([-capex] + [cfads] * tenor),
        "equity_irr_pct": _bisect_irr([-equity] + [cfads - pmt] * tenor),
        "project_npv_usd": npv,
        "min_dscr": cfads / pmt,
        "net_aep_gwh": 150.0,
    }


def test_benchmark_closed_form_oracle_and_responsiveness() -> None:
    oracle = _closed_form_annuity_oracle()
    receipt = evaluate_benchmark_qualification(
        oracle,
        benchmark_id="closed_form_annuity_project_10y",
        config_sha256=_CFG_DIGEST,
        engine_version="15.39.0",
    )
    verified = verify_benchmark_qualification_receipt(receipt)
    assert verified.all_within_tolerance is True
    assert verified.external_certification_granted is False
    assert verified.release_authorized is False
    assert verified.hold_union == HOLD_UNION
    assert verified.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert len(verified.deltas) == 5
    for delta in verified.deltas:
        assert delta.passed is True
        assert abs(delta.abs_delta) < 1e-4

    # Public utility-wind screening band accepts a representative wind screening case.
    wind_screening_case = {
        "project_irr_pct": 9.2,
        "equity_irr_pct": 14.1,
        "project_npv_usd": 8_000_000.0,
        "min_dscr": 1.35,
        "net_aep_gwh": 145.0,
    }
    screening = evaluate_benchmark_qualification(
        wind_screening_case,
        benchmark_id="nrel_atb_utility_wind_screening_band",
        config_sha256=_CFG_DIGEST,
        engine_version="15.39.0",
    )
    assert (
        verify_benchmark_qualification_receipt(screening).all_within_tolerance is True
    )

    # Responsiveness guard: perturbed KPI outside tolerance fails closed.
    perturbed = dict(oracle)
    perturbed["min_dscr"] = oracle["min_dscr"] - 0.50
    failed = evaluate_benchmark_qualification(
        perturbed,
        benchmark_id="closed_form_annuity_project_10y",
        config_sha256=_CFG_DIGEST,
        engine_version="15.39.0",
    )
    assert failed.all_within_tolerance is False
    by_metric = {d.metric: d for d in failed.deltas}
    assert by_metric["min_dscr"].passed is False


def test_eya_backtest_hook_and_negative_guards() -> None:
    eya_obj = SimpleNamespace(
        bridge_id="bridge-001",
        issue_1110_state="OPEN_HOLD",
        full_reconciliation_residual_kwh=0.0,
        bankable=False,
        release_eligible=False,
    )
    summary = summarize_eya_bridge_receipt(
        eya_obj, predicted_energy_gwh=100.0, actual_energy_gwh=97.0
    )
    assert summary.within_tolerance is True
    assert summary.abs_delta_gwh == pytest.approx(-3.0)
    assert summary.rel_delta_pct == pytest.approx(3.0)
    assert summary.issue_1110_state == "OPEN_HOLD"

    oracle = _closed_form_annuity_oracle()
    rec_with_eya = evaluate_benchmark_qualification(
        oracle,
        config_sha256=_CFG_DIGEST,
        engine_version="15.39.0",
        eya_backtest=summary,
    )
    assert (
        verify_benchmark_qualification_receipt(rec_with_eya).all_within_tolerance
        is True
    )

    # Out-of-tolerance EYA using canonical serialized OperationalEnergyQuantity fails roll-up.
    eya_miss = summarize_eya_bridge_receipt(
        {
            "bridge_id": "bridge-002",
            "issue_1110_state": "OPEN_HOLD",
            "full_reconciliation_residual_kwh": {
                "numerator": 0,
                "denominator": 1,
                "unit": "kWh",
            },
            "bankable": False,
            "release_eligible": False,
            "canonical_mutation_performed": False,
            "canonical_finance_eligible": False,
            "lender_eligible": False,
            "board_eligible": False,
        },
        predicted_energy_gwh=100.0,
        actual_energy_gwh=80.0,
    )
    assert eya_miss.within_tolerance is False
    rec_miss = evaluate_benchmark_qualification(
        oracle,
        config_sha256=_CFG_DIGEST,
        engine_version="15.39.0",
        eya_backtest=eya_miss,
    )
    assert rec_miss.all_within_tolerance is False

    # Zero-prediction edge case.
    eya_zero = summarize_eya_bridge_receipt(
        eya_obj, predicted_energy_gwh=0.0, actual_energy_gwh=0.0
    )
    assert eya_zero.rel_delta_pct is None
    assert eya_zero.within_tolerance is True

    # Refusals on bad EYA receipts.
    with pytest.raises(BenchmarkQualificationError, match="OPEN_HOLD"):
        summarize_eya_bridge_receipt(
            {
                "bridge_id": "b",
                "issue_1110_state": "CLOSED",
                "full_reconciliation_residual_kwh": 0.0,
                "bankable": False,
                "release_eligible": False,
            },
            predicted_energy_gwh=10.0,
            actual_energy_gwh=10.0,
        )
    with pytest.raises(BenchmarkQualificationError, match="bankable=False"):
        summarize_eya_bridge_receipt(
            {
                "bridge_id": "b",
                "issue_1110_state": "OPEN_HOLD",
                "full_reconciliation_residual_kwh": 0.0,
                "bankable": True,
                "release_eligible": False,
            },
            predicted_energy_gwh=10.0,
            actual_energy_gwh=10.0,
        )
    with pytest.raises(BenchmarkQualificationError, match="zero"):
        summarize_eya_bridge_receipt(
            {
                "bridge_id": "b",
                "issue_1110_state": "OPEN_HOLD",
                "full_reconciliation_residual_kwh": 1.5,
                "bankable": False,
                "release_eligible": False,
            },
            predicted_energy_gwh=10.0,
            actual_energy_gwh=10.0,
        )
    with pytest.raises(BenchmarkQualificationError, match="non-negative"):
        summarize_eya_bridge_receipt(
            eya_obj, predicted_energy_gwh=-1.0, actual_energy_gwh=10.0
        )


def test_benchmark_tamper_and_input_rejections(tmp_path: Path) -> None:
    oracle = _closed_form_annuity_oracle()
    receipt = evaluate_benchmark_qualification(
        oracle, config_sha256=_CFG_DIGEST, engine_version="15.39.0"
    )
    raw = receipt.model_dump(mode="json")

    for field, val in (
        ("receipt_sha256", "0" * 64),
        ("all_within_tolerance", False),
        ("hold_union", ["#1110"]),
        ("non_reliance_notice", "tampered"),
    ):
        bad = copy.deepcopy(raw)
        bad[field] = val
        with pytest.raises(BenchmarkQualificationError):
            verify_benchmark_qualification_receipt(bad)

    for flag in ("release_authorized", "external_certification_granted"):
        bad_flag = copy.deepcopy(raw)
        bad_flag[flag] = True
        with pytest.raises(ValidationError):
            verify_benchmark_qualification_receipt(bad_flag)

    bad_delta = copy.deepcopy(raw)
    bad_delta["deltas"][0]["abs_delta"] = 999.0
    with pytest.raises(BenchmarkQualificationError, match="abs_delta"):
        verify_benchmark_qualification_receipt(bad_delta)

    with pytest.raises(ValidationError):
        BenchmarkKpiInputs(
            project_irr_pct=True,  # type: ignore[arg-type]
            equity_irr_pct=1.0,
            project_npv_usd=1.0,
            min_dscr=1.0,
            net_aep_gwh=1.0,
        )
    with pytest.raises(ValidationError):
        BenchmarkKpiInputs(
            project_irr_pct=float("nan"),
            equity_irr_pct=1.0,
            project_npv_usd=1.0,
            min_dscr=1.0,
            net_aep_gwh=1.0,
        )
    with pytest.raises(BenchmarkQualificationError, match="config_sha256"):
        evaluate_benchmark_qualification(
            oracle, config_sha256=_CFG_DIGEST + "\n", engine_version="15.39.0"
        )
    with pytest.raises(BenchmarkQualificationError, match="unknown benchmark_id"):
        evaluate_benchmark_qualification(
            oracle,
            benchmark_id="nonexistent",
            config_sha256=_CFG_DIGEST,
            engine_version="15.39.0",
        )

    real_yaml = tmp_path / "cat.yaml"
    real_yaml.write_text("schema_id: bad\n", encoding="utf-8")
    link = tmp_path / "cat_link.yaml"
    link.symlink_to(real_yaml)
    with pytest.raises(BenchmarkQualificationError, match="regular non-symlink"):
        load_benchmark_catalog(link)
    with pytest.raises(BenchmarkQualificationError, match="schema_id"):
        load_benchmark_catalog(real_yaml)


def test_bankability_readiness_summary_fail_closed(tmp_path: Path) -> None:
    summary = build_bankability_readiness_summary()
    verified = verify_bankability_readiness_summary(summary)
    assert verified.schema_id == "dutchbay.bankability_readiness_summary.v1"
    assert verified.report_go is False
    assert verified.board_release_ready is False
    assert verified.release_authorized is False
    assert verified.external_certification_granted is False
    assert verified.hold_union == HOLD_UNION
    assert "HOLD-1110" in verified.mandatory_hold_gates
    assert "v15.6.1" in verified.mandatory_hold_gates
    assert "report_go=False" in verified.mandatory_hold_gates
    assert verified.p01_state.status == "pending"
    assert verified.p02_state is None
    assert verified.camp_clean_room_state.status == "pending"

    ext_ids = {g.gate_id for g in verified.external_gates}
    expected_ext = {
        "#1110",
        "#1158",
        "#1159",
        "#1160",
        "#1161",
        "#1162",
        "#2295",
        "#1075",
        "#1076",
        "#1077",
        "#1078",
        "#2052",
        "#2060",
        "#2062",
        "#2226",
    }
    assert expected_ext <= ext_ids
    assert verified.open_blocking_gate_count == 2 + len(verified.external_gates)

    # Wire live P02 adjudication receipt (every registered finding, P2-F5-02 blocked_external).
    findings = [
        P02FindingAdjudication(
            finding_id=finding_id,
            evidence_period="current_main",
            status=(
                "blocked_external"
                if finding_id == BLOCKED_FINDING_ID
                else "review_pending"
            ),
        )
        for finding_id in sorted(load_finding_population()[0])
    ]
    p02_rec = evaluate_p02_adjudication_guard(
        P02AdjudicationRequest(
            implementer_id="writer-1",
            reviewer_id="reviewer-2",
            sandbox_commit_sha="c" * 40,
            independence_attested=True,
            enabled=True,
        ),
        findings,
    )
    with_p02 = build_bankability_readiness_summary(p02_receipt=p02_rec)
    assert with_p02.p02_state is not None
    assert with_p02.p02_state.status == "pending"
    assert with_p02.open_blocking_gate_count == 3 + len(verified.external_gates)
    assert verify_bankability_readiness_summary(with_p02).board_release_ready is False

    # Tamper checks.
    raw = with_p02.model_dump(mode="json")
    for field, val in (
        ("summary_sha256", "0" * 64),
        ("open_blocking_gate_count", 0),
        ("hold_union", ["#1110"]),
        ("non_reliance_notice", "tampered"),
    ):
        bad: dict[str, Any] = copy.deepcopy(raw)
        bad[field] = val
        with pytest.raises(BankabilityReadinessError):
            verify_bankability_readiness_summary(bad)

    for flag in (
        "report_go",
        "board_release_ready",
        "release_authorized",
        "external_certification_granted",
    ):
        bad_flag = copy.deepcopy(raw)
        bad_flag[flag] = True
        with pytest.raises(ValidationError):
            verify_bankability_readiness_summary(bad_flag)

    # Guard receipt claiming bankable=True is rejected.
    p01_ok = evaluate_p01_completion_guard(P01CompletionCandidate())
    bad_p01 = copy.copy(p01_ok)
    object.__setattr__(bad_p01, "bankable", True)
    with pytest.raises(BankabilityReadinessError, match="bankable=False"):
        build_bankability_readiness_summary(p01_receipt=bad_p01)

    camp_ok = evaluate_camp_clean_room_guard(CleanRoomReproCandidate())
    bad_camp = copy.copy(camp_ok)
    object.__setattr__(bad_camp, "preserved_hold_union", ("#1110",))
    with pytest.raises(BankabilityReadinessError, match="HOLD_UNION"):
        build_bankability_readiness_summary(camp_receipt=bad_camp)

    gates_file = tmp_path / "gates.yaml"
    gates_file.write_text("schema_id: bad\n", encoding="utf-8")
    link = tmp_path / "gates_link.yaml"
    link.symlink_to(gates_file)
    with pytest.raises(BankabilityReadinessError, match="regular non-symlink"):
        load_external_gates_config(link)
    with pytest.raises(BankabilityReadinessError, match="schema_id"):
        load_external_gates_config(gates_file)

    dup_gates = tmp_path / "dup_gates.yaml"
    dup_gates.write_text(
        "schema_id: dutchbay.external_bankability_gates.v1\n"
        "schema_id: dutchbay.external_bankability_gates.v1\n",
        encoding="utf-8",
    )
    with pytest.raises(BankabilityReadinessError, match="Duplicate YAML key"):
        load_external_gates_config(dup_gates)
    empty_gates = tmp_path / "empty_gates.yaml"
    empty_gates.write_text(
        "schema_id: dutchbay.external_bankability_gates.v1\n"
        "mandatory_hold_gates: [HOLD-1110, v15.6.1, 'report_go=False']\n"
        "gates: []\n",
        encoding="utf-8",
    )
    with pytest.raises(BankabilityReadinessError, match="non-empty list"):
        load_external_gates_config(empty_gates)
    dup_id_gates = tmp_path / "dup_id_gates.yaml"
    dup_id_gates.write_text(
        "schema_id: dutchbay.external_bankability_gates.v1\n"
        "mandatory_hold_gates: [HOLD-1110, v15.6.1, 'report_go=False']\n"
        "gates:\n"
        "  - gate_id: '#1110'\n    blocking_release: true\n"
        "  - gate_id: '#1110'\n    blocking_release: true\n",
        encoding="utf-8",
    )
    with pytest.raises(BankabilityReadinessError, match="duplicate gate_id"):
        build_bankability_readiness_summary(gates_path=dup_id_gates)

    # A2648-02: mandatory_hold_gates missing, string, or incomplete; invalid gate_id types.
    for bad_name, bad_holds_yaml in (
        ("missing", ""),
        ("str", "mandatory_hold_gates: 'HOLD-1110'\n"),
        ("incomplete", "mandatory_hold_gates: [HOLD-1110]\n"),
        ("non_str_item", "mandatory_hold_gates: [HOLD-1110, v15.6.1, 123]\n"),
    ):
        f_bad = tmp_path / f"holds_{bad_name}.yaml"
        f_bad.write_text(
            "schema_id: dutchbay.external_bankability_gates.v1\n"
            f"{bad_holds_yaml}"
            "gates:\n  - gate_id: '#1110'\n    blocking_release: true\n",
            encoding="utf-8",
        )
        with pytest.raises(BankabilityReadinessError, match="mandatory_hold_gates"):
            load_external_gates_config(f_bad)

    for bad_name, gid_yaml in (
        ("null", "null"),
        ("int", "123"),
        ("bool", "true"),
        ("blank", "'   '"),
    ):
        f_gid = tmp_path / f"gid_{bad_name}.yaml"
        f_gid.write_text(
            "schema_id: dutchbay.external_bankability_gates.v1\n"
            "mandatory_hold_gates: [HOLD-1110, v15.6.1, 'report_go=False']\n"
            f"gates:\n  - gate_id: {gid_yaml}\n    blocking_release: true\n",
            encoding="utf-8",
        )
        with pytest.raises(BankabilityReadinessError, match="strict string"):
            build_bankability_readiness_summary(gates_path=f_gid)

    bad_summary_holds = copy.deepcopy(raw)
    bad_summary_holds["mandatory_hold_gates"] = ["HOLD-1110"]
    with pytest.raises(BankabilityReadinessError, match="mandatory_hold_gates"):
        verify_bankability_readiness_summary(bad_summary_holds)

    # A2648-02: GuardGateState rejects bool, negative, and string counts.
    from analytics.bankability_readiness import GuardGateState

    for count_field in (
        "evidence_satisfied",
        "evidence_required",
        "open_question_count",
    ):
        for bad_val in (True, -1, "1"):
            kwargs: dict[str, Any] = {
                "gate_id": "G1",
                "guard_module": "m",
                "status": "pending",
                "evidence_satisfied": 0,
                "evidence_required": 1,
                "open_question_count": 1,
                "blocking_release": True,
            }
            kwargs[count_field] = bad_val
            with pytest.raises(ValidationError):
                GuardGateState(**kwargs)

    # A2648-02: p01.hold_retained=False must be rejected.
    bad_p01_hold = copy.copy(p01_ok)
    object.__setattr__(bad_p01_hold, "hold_retained", False)
    with pytest.raises(BankabilityReadinessError, match="hold_retained=True"):
        build_bankability_readiness_summary(p01_receipt=bad_p01_hold)
    with pytest.raises(BankabilityReadinessError, match="Path"):
        load_external_gates_config("not-a-path")  # type: ignore[arg-type]
    with pytest.raises(BankabilityReadinessError, match="P01CompletionReceipt"):
        build_bankability_readiness_summary(p01_receipt="bad")  # type: ignore[arg-type]
    with pytest.raises(BankabilityReadinessError, match="CampCleanRoomReceipt"):
        build_bankability_readiness_summary(camp_receipt="bad")  # type: ignore[arg-type]
    with pytest.raises(BankabilityReadinessError, match="P02AdjudicationReceipt"):
        build_bankability_readiness_summary(p02_receipt="bad")  # type: ignore[arg-type]
    with pytest.raises(BankabilityReadinessError, match="or mapping"):
        verify_bankability_readiness_summary("bad")  # type: ignore[arg-type]
    bad_p02 = copy.copy(p02_rec)
    object.__setattr__(bad_p02, "bankable", True)
    with pytest.raises(BankabilityReadinessError, match="bankable=False"):
        build_bankability_readiness_summary(p02_receipt=bad_p02)


def test_benchmark_extra_edge_and_negative_paths(tmp_path: Path) -> None:
    """Cover duplicate YAML, malformed deltas, non-mapping inputs, and negative tolerance."""
    oracle = _closed_form_annuity_oracle()
    receipt = evaluate_benchmark_qualification(
        oracle, config_sha256=_CFG_DIGEST, engine_version="15.39.0"
    )
    raw = receipt.model_dump(mode="json")

    bad_rel = copy.deepcopy(raw)
    bad_rel["deltas"][0]["rel_delta_pct"] = 42.0
    with pytest.raises(BenchmarkQualificationError, match="rel_delta_pct"):
        verify_benchmark_qualification_receipt(bad_rel)

    bad_pass = copy.deepcopy(raw)
    bad_pass["deltas"][0]["passed"] = False
    with pytest.raises(BenchmarkQualificationError, match="passed mismatch"):
        verify_benchmark_qualification_receipt(bad_pass)

    missing_metric = copy.deepcopy(raw)
    missing_metric["deltas"] = missing_metric["deltas"][:-1]
    with pytest.raises(BenchmarkQualificationError, match="all 5 canonical KPI"):
        verify_benchmark_qualification_receipt(missing_metric)

    with pytest.raises(BenchmarkQualificationError, match="or mapping"):
        verify_benchmark_qualification_receipt("bad")  # type: ignore[arg-type]
    with pytest.raises(BenchmarkQualificationError, match="EYAActualBridgeReceipt"):
        summarize_eya_bridge_receipt(
            "bad", predicted_energy_gwh=10.0, actual_energy_gwh=10.0
        )
    with pytest.raises(BenchmarkQualificationError, match="non-negative"):
        summarize_eya_bridge_receipt(
            {
                "bridge_id": "b",
                "issue_1110_state": "OPEN_HOLD",
                "full_reconciliation_residual_kwh": 0.0,
                "bankable": False,
                "release_eligible": False,
            },
            predicted_energy_gwh=10.0,
            actual_energy_gwh=10.0,
            tolerance_pct=-1.0,
        )
    with pytest.raises(BenchmarkQualificationError, match="Path"):
        load_benchmark_catalog("not-a-path")  # type: ignore[arg-type]

    dup_cat = tmp_path / "dup_cat.yaml"
    dup_cat.write_text(
        "schema_id: dutchbay.public_benchmark_catalog.v1\n"
        "schema_id: dutchbay.public_benchmark_catalog.v1\n",
        encoding="utf-8",
    )
    with pytest.raises(BenchmarkQualificationError, match="Duplicate YAML key"):
        load_benchmark_catalog(dup_cat)

    no_bench = tmp_path / "no_bench.yaml"
    no_bench.write_text(
        "schema_id: dutchbay.public_benchmark_catalog.v1\nbenchmarks: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(BenchmarkQualificationError, match="define benchmarks"):
        load_benchmark_catalog(no_bench)

    prop_cat = tmp_path / "prop_cat.yaml"
    prop_cat.write_text(
        "schema_id: dutchbay.public_benchmark_catalog.v1\n"
        "benchmarks:\n"
        "  prop:\n"
        "    proprietary_data_included: true\n"
        "    source_basis: x\n"
        "    reference_kpis: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(
        BenchmarkQualificationError, match="proprietary_data_included=false"
    ):
        evaluate_benchmark_qualification(
            oracle,
            benchmark_id="prop",
            config_sha256=_CFG_DIGEST,
            engine_version="15.39.0",
            catalog_path=prop_cat,
        )


def test_eya_canonical_operational_energy_quantity_and_replay_guards(
    tmp_path: Path,
) -> None:
    """C1-D-01 / A2648-01: canonical OperationalEnergyQuantity, missing/bad maps, and replay."""
    from analytics.operational.aep import OperationalEnergyQuantity

    zero_qty = OperationalEnergyQuantity(numerator=0, denominator=1, unit="kWh")
    eya_real = SimpleNamespace(
        bridge_id="bridge-canon",
        issue_1110_state="OPEN_HOLD",
        full_reconciliation_residual_kwh=zero_qty,
        bankable=False,
        release_eligible=False,
        canonical_mutation_performed=False,
        canonical_finance_eligible=False,
        lender_eligible=False,
        board_eligible=False,
    )
    summary = summarize_eya_bridge_receipt(
        eya_real, predicted_energy_gwh=100.0, actual_energy_gwh=98.0
    )
    assert summary.residual_kwh == 0.0
    assert summary.within_tolerance is True

    # Dict form matching OperationalEnergyQuantity serialized payload.
    base_dict: dict[str, Any] = {
        "bridge_id": "bridge-dict",
        "issue_1110_state": "OPEN_HOLD",
        "full_reconciliation_residual_kwh": {
            "numerator": 0,
            "denominator": 1,
            "unit": "kWh",
        },
        "bankable": False,
        "release_eligible": False,
    }
    assert (
        summarize_eya_bridge_receipt(
            base_dict, predicted_energy_gwh=100.0, actual_energy_gwh=98.0
        ).residual_kwh
        == 0.0
    )

    # Missing residual key must fail loudly (never default to 0.0).
    missing_res = dict(base_dict)
    del missing_res["full_reconciliation_residual_kwh"]
    with pytest.raises(BenchmarkQualificationError, match="missing required"):
        summarize_eya_bridge_receipt(
            missing_res, predicted_energy_gwh=100.0, actual_energy_gwh=98.0
        )

    # Hostile residual shapes.
    for hostile_res in (
        {},
        {"wrong_key": 123},
        {"numerator": 5, "denominator": 1, "unit": "kWh"},
        {"numerator": 0, "denominator": 1, "unit": "MWh"},
        {"numerator": True, "denominator": 1, "unit": "kWh"},
        {"numerator": 0, "denominator": True, "unit": "kWh"},
        {"numerator": 0, "denominator": 0, "unit": "kWh"},
        {"numerator": 0, "denominator": -1, "unit": "kWh"},
        False,
        float("nan"),
    ):
        bad = dict(base_dict)
        bad["full_reconciliation_residual_kwh"] = hostile_res
        with pytest.raises(BenchmarkQualificationError):
            summarize_eya_bridge_receipt(
                bad, predicted_energy_gwh=100.0, actual_energy_gwh=98.0
            )

    # Extra False authority flags enforced when present.
    for flag in (
        "canonical_mutation_performed",
        "canonical_finance_eligible",
        "lender_eligible",
        "board_eligible",
    ):
        bad_flag = dict(base_dict)
        bad_flag[flag] = True
        with pytest.raises(BenchmarkQualificationError, match=flag):
            summarize_eya_bridge_receipt(
                bad_flag, predicted_energy_gwh=100.0, actual_energy_gwh=98.0
            )

    # verify_benchmark_qualification_receipt replays EYA residual & delta arithmetic.
    oracle = _closed_form_annuity_oracle()
    receipt = evaluate_benchmark_qualification(
        oracle,
        config_sha256=_CFG_DIGEST,
        engine_version="15.39.0",
        eya_backtest=summary,
    )
    assert verify_benchmark_qualification_receipt(receipt).eya_backtest is not None
    raw = receipt.model_dump(mode="json")
    for key, bad_val, match in (
        ("residual_kwh", 1.0, "residual_kwh"),
        ("abs_delta_gwh", 99.0, "abs_delta_gwh"),
        ("rel_delta_pct", 99.0, "rel_delta_pct"),
        ("within_tolerance", False, "within_tolerance"),
    ):
        tampered = copy.deepcopy(raw)
        tampered["eya_backtest"][key] = bad_val
        with pytest.raises(BenchmarkQualificationError, match=match):
            verify_benchmark_qualification_receipt(tampered)

    # A2648-03: missing reference_kpis metric, tolerance key, and negative tolerance.
    missing_ref_cat = tmp_path / "missing_ref.yaml"
    missing_ref_cat.write_text(
        "schema_id: dutchbay.public_benchmark_catalog.v1\n"
        "benchmarks:\n"
        "  b:\n"
        "    proprietary_data_included: false\n"
        "    source_basis: test\n"
        "    reference_kpis: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(BenchmarkQualificationError, match="missing metric"):
        evaluate_benchmark_qualification(
            oracle,
            benchmark_id="b",
            config_sha256=_CFG_DIGEST,
            engine_version="15.39.0",
            catalog_path=missing_ref_cat,
        )

    bad_tol_cat = tmp_path / "bad_tol.yaml"
    bad_tol_cat.write_text(
        "schema_id: dutchbay.public_benchmark_catalog.v1\n"
        "benchmarks:\n"
        "  b:\n"
        "    proprietary_data_included: false\n"
        "    source_basis: test\n"
        "    reference_kpis:\n"
        "      project_irr_pct: 10.0\n"
        "      equity_irr_pct: 12.0\n"
        "      project_npv_usd: 1.0\n"
        "      min_dscr: 1.2\n"
        "      net_aep_gwh: 100.0\n"
        "    tolerances:\n"
        "      project_irr_pct:\n"
        "        abs_tolerance: -0.1\n"
        "        rel_tolerance_pct: 1.0\n",
        encoding="utf-8",
    )
    with pytest.raises(BenchmarkQualificationError, match="non-negative"):
        evaluate_benchmark_qualification(
            oracle,
            benchmark_id="b",
            config_sha256=_CFG_DIGEST,
            engine_version="15.39.0",
            catalog_path=bad_tol_cat,
        )

    missing_tol_cat = tmp_path / "missing_tol.yaml"
    missing_tol_cat.write_text(
        "schema_id: dutchbay.public_benchmark_catalog.v1\n"
        "benchmarks:\n"
        "  b:\n"
        "    proprietary_data_included: false\n"
        "    source_basis: test\n"
        "    reference_kpis:\n"
        "      project_irr_pct: 10.0\n"
        "      equity_irr_pct: 12.0\n"
        "      project_npv_usd: 1.0\n"
        "      min_dscr: 1.2\n"
        "      net_aep_gwh: 100.0\n"
        "    tolerances:\n"
        "      project_irr_pct:\n"
        "        abs_tolerance: 0.1\n",
        encoding="utf-8",
    )
    with pytest.raises(
        BenchmarkQualificationError, match="abs_tolerance and rel_tolerance_pct"
    ):
        evaluate_benchmark_qualification(
            oracle,
            benchmark_id="b",
            config_sha256=_CFG_DIGEST,
            engine_version="15.39.0",
            catalog_path=missing_tol_cat,
        )
