"""Tests for 2026 MRM SR 26-2 / SS1/23 tiering, PMA register, and challenger gate (#2654).

``TEST-01`` independent oracles:
- Supervisory tier mapping (R1/R2/R3 -> SR 26-2 / SS1/23 + max validity days).
- Clean challenged R3/R2 + waived R1 PMAs vs. expired, pending, and rejected PMAs.
- Readiness summary backward compatibility and PMA blocking integration.
- Automated challenger-model gate consuming public closed-form textbook benchmark.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from analytics.bankability_readiness import (
    BankabilityReadinessError,
    build_bankability_readiness_summary,
    verify_bankability_readiness_summary,
)
from analytics.benchmark_qualification import (
    BenchmarkQualificationError,
    evaluate_challenger_gate,
    verify_challenger_gate_receipt,
)
from analytics.mrm_pma_register import (
    DEFAULT_CONFIG_PATH,
    MrmPmaDefaults,
    MrmPmaError,
    PmaOverrideEntry,
    build_pma_override_register,
    load_mrm_pma_defaults,
    resolve_mrm_tier,
    summarize_pma_register_for_readiness,
    verify_pma_override_register,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

_CFG_SHA = "a" * 64
_ANNUITY_KPIS: dict[str, float] = {
    "project_irr_pct": 12.41482928,
    "equity_irr_pct": 23.54649338,
    "project_npv_usd": 20781465.1809,
    "min_dscr": 1.80606382,
    "net_aep_gwh": 150.0,
}


def _entry(**overrides: Any) -> PmaOverrideEntry:
    data: dict[str, Any] = {
        "pma_id": "PMA-001",
        "model_component": "debt.sizing",
        "risk_class": "R3",
        "sr_26_2_tier": "tier_1_high",
        "ss1_23_tier": "tier_1_material",
        "rationale": "Temporary sculpting override",
        "owner": "model_owner_a",
        "effective_date": date(2026, 12, 1),
        "expiry_date": date(2027, 2, 15),
        "challenge_status": "independently_challenged",
        "challenger_id": "challenger_b",
        "quantitative_impact_note": "DSCR delta <= 0.02x",
    }
    data.update(overrides)
    return PmaOverrideEntry.model_validate(data)


def test_tier_mapping_defaults_and_clean_register() -> None:
    cfg = load_mrm_pma_defaults(DEFAULT_CONFIG_PATH)
    assert isinstance(cfg, MrmPmaDefaults)
    assert resolve_mrm_tier("R3").sr_26_2_tier == "tier_1_high"
    assert resolve_mrm_tier("R3").max_pma_validity_days == 90
    assert resolve_mrm_tier("R2").ss1_23_tier == "tier_2_moderate"
    assert resolve_mrm_tier("R2").independent_challenge_required is True
    assert resolve_mrm_tier("R1").independent_challenge_required is False
    assert resolve_mrm_tier("R1").max_pma_validity_days == 365

    e_r3 = _entry(pma_id="PMA-R3")
    e_r2 = _entry(
        pma_id="PMA-R2",
        risk_class="R2",
        sr_26_2_tier="tier_2_moderate",
        ss1_23_tier="tier_2_moderate",
        expiry_date=date(2027, 5, 1),
    )
    e_r1 = _entry(
        pma_id="PMA-R1",
        risk_class="R1",
        sr_26_2_tier="tier_3_low",
        ss1_23_tier="tier_3_low",
        expiry_date=date(2027, 11, 1),
        challenge_status="waived_r1_only",
        challenger_id=None,
    )
    reg = build_pma_override_register([e_r3, e_r2, e_r1], as_of_date=date(2026, 12, 22))
    verified = verify_pma_override_register(reg)
    assert verified.schema_id == "dutchbay.mrm.pma_register.v1"
    assert verified.active_count == 3
    assert verified.expired_count == 0
    assert verified.unchallenged_blocking_count == 0
    assert verified.rejected_count == 0
    assert verified.blocking_pma_ids == ()
    assert verified.has_blocking_pma is False
    assert verified.hold_union == HOLD_UNION
    assert verified.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert verified.board_release_ready is False
    assert verified.release_authorized is False
    assert verified.external_certification_granted is False

    summary = summarize_pma_register_for_readiness(verified)
    assert summary["total_entries"] == 3
    assert summary["has_blocking_pma"] is False
    assert summary["register_sha256"] == verified.register_sha256


def test_expired_pending_and_rejected_pmas_block_register() -> None:
    expired = _entry(
        pma_id="PMA-EXP",
        effective_date=date(2026, 9, 1),
        expiry_date=date(2026, 11, 1),
    )
    pending = _entry(
        pma_id="PMA-PEND",
        risk_class="R2",
        sr_26_2_tier="tier_2_moderate",
        ss1_23_tier="tier_2_moderate",
        challenge_status="pending_challenge",
        challenger_id=None,
    )
    rejected = _entry(
        pma_id="PMA-REJ",
        challenge_status="rejected",
        challenger_id="challenger_c",
    )
    reg = build_pma_override_register(
        [expired, pending, rejected], as_of_date=date(2026, 12, 22)
    )
    assert reg.active_count == 2
    assert reg.expired_count == 1
    assert reg.unchallenged_blocking_count == 1
    assert reg.rejected_count == 1
    assert reg.blocking_pma_ids == ("PMA-EXP", "PMA-PEND", "PMA-REJ")
    assert reg.has_blocking_pma is True


def test_entry_and_register_validation_and_tamper_refusals() -> None:
    with pytest.raises(ValidationError, match="waived_r1_only"):
        _entry(challenge_status="waived_r1_only")
    with pytest.raises(ValidationError, match="challenger_id is required"):
        _entry(challenge_status="independently_challenged", challenger_id=None)
    with pytest.raises(ValidationError, match="not datetime"):
        _entry(effective_date=datetime(2026, 12, 1, 9, 0))
    with pytest.raises(ValidationError, match="exceeds max_pma_validity_days"):
        _entry(effective_date=date(2026, 12, 1), expiry_date=date(2027, 4, 1))
    with pytest.raises(ValidationError, match="expiry_date"):
        _entry(effective_date=date(2026, 12, 10), expiry_date=date(2026, 12, 1))
    with pytest.raises(ValidationError, match="sr_26_2_tier"):
        _entry(sr_26_2_tier="tier_3_low")
    with pytest.raises(ValidationError, match="ss1_23_tier"):
        _entry(ss1_23_tier="tier_3_low")
    with pytest.raises(ValidationError, match="pma_id"):
        _entry(pma_id="bad id!")

    e1 = _entry(pma_id="DUP")
    with pytest.raises(MrmPmaError, match="duplicate pma_id"):
        build_pma_override_register([e1, e1], as_of_date=date(2026, 12, 22))
    with pytest.raises(MrmPmaError, match="sequence"):
        build_pma_override_register("bad", as_of_date=date(2026, 12, 22))  # type: ignore[arg-type]
    with pytest.raises(MrmPmaError, match="PmaOverrideEntry"):
        build_pma_override_register([{}], as_of_date=date(2026, 12, 22))  # type: ignore[list-item]
    with pytest.raises(MrmPmaError, match="not datetime"):
        build_pma_override_register([e1], as_of_date=datetime(2026, 12, 22, 1, 0))
    with pytest.raises(MrmPmaError, match="unknown risk_class"):
        resolve_mrm_tier("R9")  # type: ignore[arg-type]

    reg = build_pma_override_register([e1], as_of_date=date(2026, 12, 22))
    with pytest.raises(MrmPmaError, match="register_sha256 mismatch"):
        verify_pma_override_register(
            reg.model_copy(update={"register_sha256": "0" * 64})
        )
    with pytest.raises(MrmPmaError, match="hold_union"):
        verify_pma_override_register(reg.model_copy(update={"hold_union": ()}))
    with pytest.raises(MrmPmaError, match="release/authority flags"):
        verify_pma_override_register(
            reg.model_copy(update={"release_authorized": True})
        )
    with pytest.raises(MrmPmaError, match="counts or blocking_pma_ids mismatch"):
        verify_pma_override_register(reg.model_copy(update={"active_count": 99}))
    with pytest.raises(MrmPmaError, match="PmaOverrideRegister"):
        verify_pma_override_register({})  # type: ignore[arg-type]


def test_readiness_summary_pma_integration() -> None:
    base = build_bankability_readiness_summary()
    assert base.pma_state is None
    assert verify_bankability_readiness_summary(base).pma_state is None

    clean_reg = build_pma_override_register([_entry()], as_of_date=date(2026, 12, 22))
    with_clean = build_bankability_readiness_summary(pma_register=clean_reg)
    verified_clean = verify_bankability_readiness_summary(with_clean)
    assert verified_clean.pma_state is not None
    assert verified_clean.pma_state.gate_id == "MRM-PMA"
    assert verified_clean.pma_state.status == "complete"
    assert verified_clean.pma_state.blocking_release is False
    assert verified_clean.open_blocking_gate_count == base.open_blocking_gate_count
    assert verified_clean.board_release_ready is False
    assert verified_clean.release_authorized is False

    expired_reg = build_pma_override_register(
        [_entry(effective_date=date(2026, 9, 1), expiry_date=date(2026, 11, 1))],
        as_of_date=date(2026, 12, 22),
    )
    with_expired = build_bankability_readiness_summary(pma_register=expired_reg)
    verified_exp = verify_bankability_readiness_summary(with_expired)
    assert verified_exp.pma_state is not None
    assert verified_exp.pma_state.status == "pending"
    assert verified_exp.pma_state.blocking_release is True
    assert verified_exp.open_blocking_gate_count == base.open_blocking_gate_count + 1

    tampered_reg = clean_reg.model_copy(update={"register_sha256": "f" * 64})
    with pytest.raises(BankabilityReadinessError, match="pma_register failed"):
        build_bankability_readiness_summary(pma_register=tampered_reg)


def test_challenger_gate_pass_fail_and_tamper_refusals() -> None:
    clean_reg = build_pma_override_register([_entry()], as_of_date=date(2026, 12, 22))
    gate_ok = evaluate_challenger_gate(
        _ANNUITY_KPIS,
        config_sha256=_CFG_SHA,
        engine_version="15.39.0",
        pma_register=clean_reg,
    )
    verified_ok = verify_challenger_gate_receipt(gate_ok)
    assert verified_ok.schema_id == "dutchbay.mrm.challenger_gate.v1"
    assert verified_ok.all_benchmarks_within_tolerance is True
    assert verified_ok.pma_blocking_count == 0
    assert verified_ok.passed is True
    assert verified_ok.release_authorized is False
    assert verified_ok.external_certification_granted is False

    # Out-of-tolerance benchmark fails gate.
    bad_kpis = dict(_ANNUITY_KPIS, project_irr_pct=25.0)
    gate_bad_bm = evaluate_challenger_gate(
        bad_kpis, config_sha256=_CFG_SHA, engine_version="15.39.0"
    )
    assert gate_bad_bm.all_benchmarks_within_tolerance is False
    assert gate_bad_bm.passed is False
    assert verify_challenger_gate_receipt(gate_bad_bm).passed is False

    # Expired PMA fails gate even when benchmark passes.
    expired_reg = build_pma_override_register(
        [_entry(effective_date=date(2026, 9, 1), expiry_date=date(2026, 11, 1))],
        as_of_date=date(2026, 12, 22),
    )
    gate_bad_pma = evaluate_challenger_gate(
        _ANNUITY_KPIS,
        config_sha256=_CFG_SHA,
        engine_version="15.39.0",
        pma_register=expired_reg,
    )
    assert gate_bad_pma.all_benchmarks_within_tolerance is True
    assert gate_bad_pma.pma_blocking_count == 1
    assert gate_bad_pma.passed is False

    # Hostile inputs & tampered receipts rejected.
    with pytest.raises(BenchmarkQualificationError, match="non-empty"):
        evaluate_challenger_gate(
            _ANNUITY_KPIS,
            benchmark_ids=(),
            config_sha256=_CFG_SHA,
            engine_version="15.39.0",
        )
    with pytest.raises(BenchmarkQualificationError, match="duplicate benchmark_id"):
        evaluate_challenger_gate(
            _ANNUITY_KPIS,
            benchmark_ids=(
                "closed_form_annuity_project_10y",
                "closed_form_annuity_project_10y",
            ),
            config_sha256=_CFG_SHA,
            engine_version="15.39.0",
        )
    with pytest.raises(BenchmarkQualificationError, match="pma_register failed"):
        evaluate_challenger_gate(
            _ANNUITY_KPIS,
            config_sha256=_CFG_SHA,
            engine_version="15.39.0",
            pma_register=clean_reg.model_copy(update={"register_sha256": "0" * 64}),
        )
    with pytest.raises(BenchmarkQualificationError, match="receipt_sha256 mismatch"):
        verify_challenger_gate_receipt(
            gate_ok.model_copy(update={"receipt_sha256": "0" * 64})
        )
    with pytest.raises(BenchmarkQualificationError, match="hold_union"):
        verify_challenger_gate_receipt(gate_ok.model_copy(update={"hold_union": ()}))
    with pytest.raises(BenchmarkQualificationError, match="authority flags"):
        verify_challenger_gate_receipt(
            gate_ok.model_copy(update={"release_authorized": True})
        )
    with pytest.raises(BenchmarkQualificationError, match="passed roll-up mismatch"):
        verify_challenger_gate_receipt(gate_bad_pma.model_copy(update={"passed": True}))


def test_hostile_yaml_loader_guards(tmp_path: Path) -> None:
    real = tmp_path / "defaults.yaml"
    real.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    with pytest.raises(MrmPmaError, match="regular non-symlink"):
        load_mrm_pma_defaults(link)
    with pytest.raises(MrmPmaError, match="cannot read"):
        load_mrm_pma_defaults(tmp_path / "missing.yaml")

    huge = tmp_path / "huge.yaml"
    huge.write_text("a: " + ("x" * 66_000), encoding="utf-8")
    with pytest.raises(MrmPmaError, match="byte limit"):
        load_mrm_pma_defaults(huge)

    bad_utf8 = tmp_path / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(MrmPmaError, match="valid UTF-8"):
        load_mrm_pma_defaults(bad_utf8)

    bad_yaml = tmp_path / "bad_yaml.yaml"
    bad_yaml.write_text("tier_mapping: [unclosed", encoding="utf-8")
    with pytest.raises(MrmPmaError, match="invalid YAML"):
        load_mrm_pma_defaults(bad_yaml)

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text("max_entries: 10\nmax_entries: 10\n", encoding="utf-8")
    with pytest.raises(MrmPmaError, match="duplicate key"):
        load_mrm_pma_defaults(dup_yaml)

    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(MrmPmaError, match="YAML root must be a mapping"):
        load_mrm_pma_defaults(list_yaml)

    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["max_entries"] = 0
    bad_cfg = tmp_path / "bad_cfg.yaml"
    bad_cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(MrmPmaError, match="max_entries"):
        load_mrm_pma_defaults(bad_cfg)


def test_defensive_validators_and_custom_defaults_guards(tmp_path: Path) -> None:
    # ISO date string accepted; bad calendar date / non-date rejected.
    iso_entry = _entry(
        pma_id="PMA-ISO",
        effective_date="2026-12-01",
        expiry_date="2027-01-15",
    )
    assert iso_entry.effective_date == date(2026, 12, 1)
    with pytest.raises(ValidationError, match="valid calendar date"):
        _entry(effective_date="2026-02-30")
    with pytest.raises(ValidationError, match="ISO YYYY-MM-DD"):
        _entry(effective_date=20261201)

    with pytest.raises(ValidationError, match="must be a string"):
        _entry(owner=123)
    with pytest.raises(ValidationError, match="non-empty"):
        _entry(owner="   ")
    with pytest.raises(ValidationError, match="exceeds"):
        _entry(rationale="x" * 1001)

    with pytest.raises(MrmPmaError, match="must be a Path"):
        load_mrm_pma_defaults("not-a-path")  # type: ignore[arg-type]
    with pytest.raises(MrmPmaError, match="MrmPmaDefaults"):
        resolve_mrm_tier("R3", defaults={})  # type: ignore[arg-type]

    # Defaults YAML structural guards.
    for key, val, match in (
        ("tier_mapping", {}, "R1, R2, and R3"),
        ("allowed_challenge_statuses", ["rejected"], "allowed_challenge_statuses"),
        ("max_yaml_bytes", 0, "max_yaml_bytes"),
    ):
        raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
        raw[key] = val
        bad = tmp_path / f"bad_{key}.yaml"
        bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
        with pytest.raises(MrmPmaError, match=match):
            load_mrm_pma_defaults(bad)

    raw_days = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw_days["tier_mapping"]["R3"]["max_pma_validity_days"] = 0
    bad_days = tmp_path / "bad_days.yaml"
    bad_days.write_text(yaml.safe_dump(raw_days), encoding="utf-8")
    with pytest.raises(MrmPmaError, match="max_pma_validity_days"):
        load_mrm_pma_defaults(bad_days)

    raw_bool = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw_bool["tier_mapping"]["R3"]["independent_challenge_required"] = "yes"
    bad_bool = tmp_path / "bad_bool.yaml"
    bad_bool.write_text(yaml.safe_dump(raw_bool), encoding="utf-8")
    with pytest.raises(MrmPmaError, match="strict bool"):
        load_mrm_pma_defaults(bad_bool)

    # Register max_entries, custom defaults mismatch, non_reliance_notice, hex64.
    tight_raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    tight_raw["max_entries"] = 1
    tight_raw["tier_mapping"]["R3"]["max_pma_validity_days"] = 30
    tight_file = tmp_path / "tight.yaml"
    tight_file.write_text(yaml.safe_dump(tight_raw), encoding="utf-8")
    tight_cfg = load_mrm_pma_defaults(tight_file)

    with pytest.raises(MrmPmaError, match="max_entries"):
        build_pma_override_register(
            [_entry(pma_id="A"), _entry(pma_id="B")],
            as_of_date=date(2026, 12, 22),
            defaults=tight_cfg,
        )
    with pytest.raises(MrmPmaError, match="validity window exceeds"):
        build_pma_override_register(
            [_entry(pma_id="A")],
            as_of_date=date(2026, 12, 22),
            defaults=tight_cfg,
        )
    with pytest.raises(MrmPmaError, match="MrmPmaDefaults"):
        build_pma_override_register([], as_of_date=date(2026, 12, 22), defaults={})  # type: ignore[arg-type]

    reg = build_pma_override_register([_entry()], as_of_date=date(2026, 12, 22))
    with pytest.raises(MrmPmaError, match="MrmPmaDefaults"):
        verify_pma_override_register(reg, defaults={})  # type: ignore[arg-type]
    with pytest.raises(MrmPmaError, match="max_entries"):
        verify_pma_override_register(
            build_pma_override_register(
                [_entry(pma_id="A"), _entry(pma_id="B")],
                as_of_date=date(2026, 12, 22),
            ),
            defaults=tight_cfg,
        )
    with pytest.raises(MrmPmaError, match="non_reliance_notice"):
        verify_pma_override_register(
            reg.model_copy(update={"non_reliance_notice": "tampered"})
        )
    with pytest.raises(ValidationError, match="strict bool"):
        reg.__class__.model_validate(
            {**reg.model_dump(mode="python"), "release_authorized": 1}
        )
    with pytest.raises(ValidationError, match="64-char lowercase hex"):
        reg.__class__.model_validate(
            {**reg.model_dump(mode="python"), "register_sha256": "BAD"}
        )


def test_self_challenge_and_model_copy_bypasses_and_duplicate_benchmark_rejected() -> (
    None
):
    """A2661-01 / C1-D-01 / A2661-R1(g): independence and verifier defense-in-depth."""
    with pytest.raises(ValidationError, match="independent of owner"):
        _entry(owner="model_owner_a", challenger_id="model_owner_a")
    with pytest.raises(ValidationError, match="independent of owner"):
        _entry(owner="model_owner_a", challenger_id="MODEL_OWNER_A")

    clean_entry = _entry(pma_id="PMA-IND")
    clean_reg = build_pma_override_register(
        [clean_entry], as_of_date=date(2026, 12, 22)
    )

    # Mutated model_copy entries bypassing Pydantic validators caught in _compute_register_counts.
    self_copy = clean_entry.model_copy(update={"challenger_id": "MODEL_OWNER_A"})
    with pytest.raises(MrmPmaError, match="independent of owner"):
        verify_pma_override_register(
            clean_reg.model_copy(update={"entries": (self_copy,)})
        )

    missing_challenger = clean_entry.model_copy(update={"challenger_id": None})
    with pytest.raises(MrmPmaError, match="challenger_id is required"):
        verify_pma_override_register(
            clean_reg.model_copy(update={"entries": (missing_challenger,)})
        )

    inverted_dates = clean_entry.model_copy(update={"expiry_date": date(2026, 11, 1)})
    with pytest.raises(MrmPmaError, match="expiry_date"):
        verify_pma_override_register(
            clean_reg.model_copy(update={"entries": (inverted_dates,)})
        )

    bad_waiver = clean_entry.model_copy(update={"challenge_status": "waived_r1_only"})
    with pytest.raises(MrmPmaError, match="waived_r1_only"):
        verify_pma_override_register(
            clean_reg.model_copy(update={"entries": (bad_waiver,)})
        )

    with pytest.raises(MrmPmaError, match="strict int"):
        verify_pma_override_register(
            clean_reg.model_copy(update={"active_count": True})
        )

    with pytest.raises(MrmPmaError, match="must be a tuple"):
        verify_pma_override_register(
            clean_reg.model_copy(update={"entries": [clean_entry]})  # type: ignore[arg-type]
        )

    # Duplicate benchmark_id inside verify_challenger_gate_receipt rejected.
    gate = evaluate_challenger_gate(
        _ANNUITY_KPIS,
        config_sha256=_CFG_SHA,
        engine_version="15.39.0",
        pma_register=clean_reg,
    )
    dup_gate = gate.model_copy(
        update={
            "benchmark_receipts": (
                gate.benchmark_receipts[0],
                gate.benchmark_receipts[0],
            )
        }
    )
    with pytest.raises(BenchmarkQualificationError, match="duplicate benchmark_id"):
        verify_challenger_gate_receipt(dup_gate)
