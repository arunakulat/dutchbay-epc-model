"""Tests for extended synthetic trade-finance risk, post-COD replay, and emitter (#2060).

Covers TEST-01 independent zero-shock / manual-replay oracles, driver responsiveness,
end-to-end JSON/XLSX/DBPL emission, HOLD_UNION non-reliance, and hostile input guards.
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_identity import HOLD_UNION
from analytics.trade_finance_postcod import replay
from app.reports.trade_finance_extended_emit import (
    NOTICE,
    _read_regular_bytes,
    compute_extension,
    emit_extension,
)
from finance.trade_finance import (
    EvidenceKind,
    Instrument,
    evaluate,
    evaluate_synthetic_quote,
    load_synthetic_quote,
)
from finance.trade_finance_extended import (
    RiskSpec,
    commercial_evidence_status,
    instrument_cases,
    joint_population,
    joint_structure_population,
    summarize,
)
from finance.trade_finance_procurement import funded_credit_amounts
from finance.trade_finance_structures import from_security, funded_credit

REPO_ROOT = Path(__file__).resolve().parents[2]
QUOTE_PATH = REPO_ROOT / "conf" / "trade_finance_synthetic_2060.json"
EXT_CONF = REPO_ROOT / "conf" / "trade_finance_extended_2060.yaml"
SCENARIO_PATH = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _zero_spec() -> RiskSpec:
    return RiskSpec(0.0, 0.0, 0.0, 0.0, 0, 0.5)


def _nonzero_spec() -> RiskSpec:
    return RiskSpec(0.2, 0.2, 0.15, 0.2, 10, 0.5)


def test_instrument_cases_joint_populations_and_zero_shock_oracles() -> None:
    quote = load_synthetic_quote(QUOTE_PATH)
    cases = instrument_cases(quote.terms, vendor_rate_pct=8.0, vendor_days=730)
    names = [t.instrument for t in cases]
    assert Instrument.BACK_TO_BACK_LC not in names
    assert Instrument.SUPPLIER_CREDIT in names
    supplier = next(t for t in cases if t.instrument is Instrument.SUPPLIER_CREDIT)
    assert supplier.security_pct == 0.0
    assert supplier.margin_pct == 0.0
    assert supplier.issuance_fee_pct == 0.0
    assert supplier.intermediary_fee_pct == 0.0
    assert supplier.fixed_fee_usd == 0.0
    assert supplier.confirmation_fee_annual_pct == 0.0
    assert supplier.settlement_day == quote.terms.shipment_day + 730

    # Independent hand-derived zero-shock oracles (C1-D-03, C1-D-02).
    base_screen = evaluate(quote.terms)
    pop_zero = joint_population(quote.terms, _zero_spec(), trials=4, seed=2060)
    assert len(pop_zero) == 4
    for t in pop_zero:
        assert t.fees_usd == pytest.approx(base_screen.fees_usd)
        assert t.cost_usd == pytest.approx(base_screen.incremental_cost_usd)
        assert t.peak_margin_usd == pytest.approx(base_screen.peak_restricted_cash_usd)
        assert t.total_lkr == pytest.approx(6_448_000_000.0)
        assert t.incremental_lkr_vs_shipment == pytest.approx(48_000_000.0)
        assert t.peak_cash_lkr == pytest.approx(7_768_000_000.0)
        assert t.funded_principal_usd == 0.0

    sup_zero = joint_population(supplier, _zero_spec(), trials=1, seed=2060)[0]
    assert sup_zero.fees_usd == 0.0
    assert sup_zero.interest_usd == pytest.approx(3_200_000.0)
    assert sup_zero.cost_usd == pytest.approx(3_200_000.0)

    b2b_params = {
        "upstream_fee_usd": 200_000.0,
        "downstream_fee_usd": 300_000.0,
        "intermediary_margin_usd": 2_000_000.0,
        "release_day": 380,
    }
    b2b_zero = joint_structure_population(
        quote.terms,
        _zero_spec(),
        trials=1,
        seed=2060,
        structure_name="back_to_back_lc",
        params=b2b_params,
    )[0]
    assert b2b_zero.fees_usd == pytest.approx(500_000.0)
    assert b2b_zero.cost_usd == pytest.approx(500_000.0)
    assert b2b_zero.peak_margin_usd == pytest.approx(6_000_000.0)
    assert b2b_zero.gross_contingent_faces_usd == pytest.approx(40_000_000.0)

    fc_params = {
        "draw_usd": 10_000_000.0,
        "annual_interest_pct": 8.0,
        "maturity_day": 910,
        "funding_fee_usd": 50_000.0,
    }
    fc_zero = joint_structure_population(
        quote.terms,
        _zero_spec(),
        trials=1,
        seed=2060,
        structure_name="funded_credit",
        params=fc_params,
    )[0]
    assert fc_zero.cost_usd == pytest.approx(2_210_000.0)
    assert fc_zero.total_lkr == pytest.approx(6_976_000_000.0)
    assert fc_zero.incremental_lkr_vs_shipment == pytest.approx(576_000_000.0)

    # Deterministic replay and non-zero shock spread across supplier credit.
    pop_a = joint_population(supplier, _nonzero_spec(), trials=12, seed=2060)
    pop_b = joint_population(supplier, _nonzero_spec(), trials=12, seed=2060)
    assert pop_a == pop_b
    sum_sup = summarize(pop_a)
    assert sum_sup["requested"] == sum_sup["effective"] == 12
    assert sum_sup["undefined"] == 0
    assert sum_sup["cost_usd_p10"] < sum_sup["cost_usd_p90"]
    assert all(t.funded_principal_usd == supplier.principal_usd for t in pop_a)

    # Multi-leg structures: back_to_back_lc and funded_credit.
    b2b_pop = joint_structure_population(
        quote.terms,
        _nonzero_spec(),
        trials=10,
        seed=2060,
        structure_name="back_to_back_lc",
        params=b2b_params,
    )
    assert len(b2b_pop) == 10
    assert all(
        t.gross_contingent_faces_usd == 2 * quote.terms.principal_usd for t in b2b_pop
    )

    fc_pop = joint_structure_population(
        quote.terms,
        _nonzero_spec(),
        trials=10,
        seed=2060,
        structure_name="funded_credit",
        params=fc_params,
    )
    assert len(fc_pop) == 10
    assert all(t.funded_principal_usd == 10_000_000.0 for t in fc_pop)
    assert summarize(fc_pop)["cost_usd_p90"] > summarize(fc_pop)["cost_usd_p10"]

    status = commercial_evidence_status()
    assert status["authenticated_bank_evidence"] is False
    assert status["execution_eligible"] is False
    assert tuple(status["hold_union"]) == HOLD_UNION


def test_extended_hostile_input_guards() -> None:
    quote = load_synthetic_quote(QUOTE_PATH)
    base = quote.terms

    for bad in (-0.1, 1.0, float("nan"), True):
        with pytest.raises(ValueError, match="halfwidth"):
            RiskSpec(bad, 0.0, 0.0, 0.0, 0, 0.5)
    for bad_tenor in (-1, True, 1.5):
        with pytest.raises(ValueError, match="tenor"):
            RiskSpec(0.0, 0.0, 0.0, 0.0, bad_tenor, 0.5)  # type: ignore[arg-type]
    for bad_load in (-0.1, 1.1, float("inf"), True):
        with pytest.raises(ValueError, match="common factor"):
            RiskSpec(0.0, 0.0, 0.0, 0.0, 0, bad_load)

    with pytest.raises(ValueError, match="synthetic confirmed LC"):
        instrument_cases(
            replace(base, instrument=Instrument.SBLC),
            vendor_rate_pct=8.0,
            vendor_days=30,
        )
    with pytest.raises(ValueError, match="vendor rate"):
        instrument_cases(base, vendor_rate_pct=True, vendor_days=30)
    with pytest.raises(ValueError, match="vendor rate"):
        instrument_cases(base, vendor_rate_pct=-1.0, vendor_days=30)
    with pytest.raises(ValueError, match="vendor credit tenor"):
        instrument_cases(base, vendor_rate_pct=8.0, vendor_days=0)

    with pytest.raises(ValueError, match="positive count"):
        joint_population(base, _zero_spec(), trials=0, seed=1)
    with pytest.raises(ValueError, match="synthetic terms only"):
        joint_population(
            replace(base, evidence_kind=EvidenceKind.EXTERNAL_BANK_AUTHENTICATED),
            _zero_spec(),
            trials=1,
            seed=1,
        )
    with pytest.raises(ValueError, match="two-leg"):
        joint_population(
            replace(base, instrument=Instrument.BACK_TO_BACK_LC),
            _zero_spec(),
            trials=1,
            seed=1,
        )
    with pytest.raises(ValueError, match="margin support"):
        joint_population(
            replace(base, margin_pct=90.0),
            RiskSpec(0.0, 0.0, 0.0, 0.2, 0, 0.5),
            trials=1,
            seed=1,
        )
    sup = instrument_cases(base, vendor_rate_pct=8.0, vendor_days=20)[-1]
    with pytest.raises(ValueError, match="supplier tenor support"):
        joint_population(sup, RiskSpec(0.0, 0.0, 0.0, 0.0, 20, 0.5), trials=1, seed=1)
    with pytest.raises(ValueError, match="expiry support"):
        joint_population(base, RiskSpec(0.0, 0.0, 0.0, 0.0, 999, 0.5), trials=1, seed=1)

    with pytest.raises(ValueError, match="synthetic confirmed LC"):
        joint_structure_population(
            replace(base, instrument=Instrument.SBLC),
            _zero_spec(),
            trials=1,
            seed=1,
            structure_name="funded_credit",
            params={},
        )
    with pytest.raises(ValueError, match="reference contract"):
        joint_structure_population(
            replace(base, margin_pct=95.0),
            RiskSpec(0.0, 0.0, 0.0, 0.2, 0, 0.5),
            trials=1,
            seed=1,
            structure_name="funded_credit",
            params={},
        )
    with pytest.raises(ValueError, match="unknown multi-leg"):
        joint_structure_population(
            base,
            _zero_spec(),
            trials=1,
            seed=1,
            structure_name="bogus",
            params={},
        )
    with pytest.raises(ValueError, match="funding tenor support"):
        joint_structure_population(
            base,
            RiskSpec(0.0, 0.0, 0.0, 0.0, 90, 0.5),
            trials=1,
            seed=1,
            structure_name="funded_credit",
            params={"maturity_day": base.shipment_day + 90},
        )
    with pytest.raises(ValueError, match="intermediary margin support"):
        joint_structure_population(
            base,
            RiskSpec(0.0, 0.0, 0.0, 0.5, 0, 0.5),
            trials=1,
            seed=1,
            structure_name="back_to_back_lc",
            params={"intermediary_margin_usd": base.principal_usd},
        )

    with pytest.raises(ValueError, match="incomplete population"):
        summarize(())
    pop = joint_population(base, _zero_spec(), trials=2, seed=1)
    with pytest.raises(ValueError, match="non-finite"):
        summarize((replace(pop[0], cost_usd=float("nan")), pop[1]))


def test_postcod_replay_and_responsiveness_and_emit_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_cfg = yaml.safe_load(EXT_CONF.read_text(encoding="utf-8"))
    ext_cfg["trials"] = 6
    ext_cfg["scenario"] = "scenarios/dutchbay_lendercase_2025Q4.yaml"
    tmp_conf = tmp_path / "ext.yaml"
    tmp_conf.write_text(yaml.safe_dump(ext_cfg, sort_keys=False), encoding="utf-8")

    # End-to-end compute + emit JSON, XLSX, DBPL PDF.
    data = compute_extension(tmp_conf, repo_root=REPO_ROOT)
    assert data["notice"] == NOTICE
    assert data["commercial_evidence"]["execution_eligible"] is False
    assert tuple(data["postcod"]["hold_union"]) == HOLD_UNION
    assert data["risk"]["effective_total"] == 6 * len(data["risk"]["summary"])

    out_dir = tmp_path / "out_ext"
    receipts = emit_extension(data, out_dir)
    assert set(receipts) == {"json_sha256", "xlsx_sha256", "pdf_sha256"}
    for fname in (
        "trade_finance_extension.json",
        "trade_finance_extension.xlsx",
        "trade_finance_extension_dbpl.pdf",
    ):
        assert (out_dir / fname).is_file()
        assert (out_dir / fname).stat().st_size > 0
    assert (out_dir / "trade_finance_extension_dbpl.pdf").read_bytes()[:4] == b"%PDF"

    # Responsiveness oracle on capitalization toggle.
    quote = load_synthetic_quote(QUOTE_PATH)
    screen = evaluate_synthetic_quote(quote, as_of=date.fromisoformat(ext_cfg["as_of"]))
    funded = funded_credit(
        from_security(screen),
        **funded_credit_amounts(ext_cfg["funded_credit"], quote.terms.principal_usd),
    )
    full = cast(
        dict[str, Any], evaluate_with_overrides(SCENARIO_PATH, return_full_result=True)
    )
    assert isinstance(full, dict)
    cap_on = replay(
        full,
        funded,
        wbs_key=ext_cfg["wbs_key"],
        capitalize_security_fees=True,
        capitalize_funding_fee=True,
    )
    cap_off = replay(
        full,
        funded,
        wbs_key=ext_cfg["wbs_key"],
        capitalize_security_fees=False,
        capitalize_funding_fee=False,
    )
    assert cap_on["capitalized_project_fee_usd"] > 0.0
    assert cap_on["capitalized_equity_fee_usd"] > cap_on["capitalized_project_fee_usd"]
    assert cap_off["capitalized_project_fee_usd"] == 0.0
    assert cap_off["capitalized_equity_fee_usd"] == 0.0
    assert cap_on["minimum_annual_combined_coverage"] > 0.0

    # C1-D-01: modeled Year 1 DSRA target jump (+5.8M USD on 11.6M bullet at 6 months)
    # and senior lock-up / Year 1 & Year 2 equity distribution impact, plus disclosure.
    base_eq = full["equity_distribution"]["annual_distributions"]
    post_eq = cap_on["equity_distributions"]
    assert post_eq[0]["reserve_required_usd"] - base_eq[0][
        "reserve_required_usd"
    ] == pytest.approx(5_800_000.0, abs=1e-4)
    assert base_eq[0]["covenant_locked"] is False
    assert post_eq[0]["covenant_locked"] is True
    assert post_eq[0]["equity_distribution_usd"] < 0.0
    assert base_eq[1]["equity_distribution_usd"] > 0.0
    assert post_eq[1]["equity_distribution_usd"] == 0.0
    assert any(
        "reserve_required_usd" in item and "covenant_locked" in item
        for item in cap_on["limitations"]
    )

    # A2628-03: verify DBPL HTML carries "Draft for R2" and DSRA/lock-up disclosure.
    import app.reports.trade_finance_extended_emit as emit_mod

    captured_html: list[str] = []
    real_render = emit_mod.render_dbpl_pdf

    def _capture_pdf(html: str, **kw: Any) -> Any:
        captured_html.append(html)
        return real_render(html, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(emit_mod, "render_dbpl_pdf", _capture_pdf)
        emit_extension(data, tmp_path / "out_ext_html_check")
    assert captured_html
    assert "Draft for R2" in captured_html[0]
    assert "Draft for R3" not in captured_html[0]
    assert "reserve_required_usd" in captured_html[0]
    assert "covenant_locked" in captured_html[0]

    # Hostile controls on replay and emitter.
    with pytest.raises(ValueError, match="successful result"):
        replay(
            {"status": "failed"},
            funded,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    with pytest.raises(ValueError, match="capitalization policies"):
        replay(
            full,
            funded,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees="yes",  # type: ignore[arg-type]
            capitalize_funding_fee=False,
        )
    sweep_res = copy.deepcopy(full)
    sweep_res["debt_result"]["balloon_treatment"] = "cash_sweep"
    with pytest.raises(ValueError, match="cash_sweep|cash-dependent"):
        replay(
            sweep_res,
            funded,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    bridge_res = copy.deepcopy(full)
    bridge_res["annual_rows"][0]["bridge_period_treatment"] = "other"
    with pytest.raises(ValueError, match="unsupported bridge"):
        replay(
            bridge_res,
            funded,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    with pytest.raises(ValueError, match="loan's own fees"):
        replay(
            full,
            funded,
            wbs_key="financing_fees_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    long_credit = funded_credit(
        from_security(screen),
        draw_usd=1_000_000.0,
        annual_interest_pct=8.0,
        maturity_day=40_000,
        funding_fee_usd=1_000.0,
    )
    with pytest.raises(ValueError, match="operating horizon"):
        replay(
            full,
            long_credit,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    pre_cod_credit = funded_credit(
        from_security(screen),
        draw_usd=1_000_000.0,
        annual_interest_pct=8.0,
        maturity_day=200,
        funding_fee_usd=1_000.0,
    )
    with pytest.raises(ValueError, match="post-COD credit maturity"):
        replay(
            full,
            pre_cod_credit,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    bad_basis = copy.deepcopy(full)
    bad_basis["scenario_result"]["config"]["tax"]["balloon_interest_tax_basis"] = "bad"
    with pytest.raises(ValueError, match="balloon interest basis"):
        replay(
            bad_basis,
            funded,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    gross_up = copy.deepcopy(full)
    gross_up["scenario_result"]["config"]["tax"]["wht_gross_up"] = True
    with pytest.raises(ValueError, match="gross-up"):
        replay(
            gross_up,
            funded,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )

    # A2628-02: strict WBS numeric/finite check and strict bool tax flags.
    for bad_wbs in (float("nan"), float("inf"), True, "1000000"):
        bad_wbs_res = copy.deepcopy(full)
        bad_wbs_res["scenario_result"]["config"]["capex"]["breakdown"][
            "wtg_supply_usd"
        ] = bad_wbs
        with pytest.raises(ValueError, match="must be a cost above zero"):
            replay(
                bad_wbs_res,
                funded,
                wbs_key="wtg_supply_usd",
                capitalize_security_fees=False,
                capitalize_funding_fee=False,
            )
    for flag_key, bad_val in (
        ("wht_gross_up", 1),
        ("interest_deductibility", "true"),
        ("capitalize_idc_in_depreciable_base", 0),
    ):
        bad_flag_res = copy.deepcopy(full)
        bad_flag_res["scenario_result"]["config"]["tax"][flag_key] = bad_val
        with pytest.raises(ValueError, match=f"{flag_key} must be a strict bool"):
            replay(
                bad_flag_res,
                funded,
                wbs_key="wtg_supply_usd",
                capitalize_security_fees=False,
                capitalize_funding_fee=False,
            )

    # Post-COD non-scheduled event, senior schedule mismatch, and cashflow replay mismatch.
    from finance.trade_finance_structures import Structure, Transfer

    bad_postcod_evt = Structure(
        "funded_credit",
        funded.principal_usd,
        tuple(
            (
                Transfer(2000, t.payer, t.payee, t.kind, t.usd)
                if t.kind == "funding_fee"
                else t
            )
            for t in funded.transfers
        ),
        funded.contingent_faces_usd,
        funded.quote_id,
    )
    with pytest.raises(ValueError, match="scheduled post-COD"):
        replay(
            full,
            bad_postcod_evt,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    bad_cf = copy.deepcopy(full)
    bad_cf["equity_distribution"]["annual_distributions"][0]["cf_pre_debt_usd"] = (
        float(full["equity_distribution"]["annual_distributions"][0]["cf_pre_debt_usd"])
        + 100.0
    )
    with pytest.raises(ValueError, match="replay mismatch"):
        replay(
            bad_cf,
            funded,
            wbs_key="wtg_supply_usd",
            capitalize_security_fees=False,
            capitalize_funding_fee=False,
        )
    # Check symlink/missing path guards in compute_extension for 100% emitter coverage too.
    bad_abs_ext = {**ext_cfg, "quote": "conf/does_not_exist.json"}
    missing_path = tmp_path / "missing.yaml"
    missing_path.write_text(yaml.safe_dump(bad_abs_ext), encoding="utf-8")
    with pytest.raises(ValueError, match="not found"):
        compute_extension(missing_path, repo_root=REPO_ROOT)
    sym_dir = tmp_path / "sym_repo"
    (sym_dir / "conf").mkdir(parents=True)
    (sym_dir / "conf" / "link.json").symlink_to(QUOTE_PATH)
    sym_q_cfg = {**ext_cfg, "quote": "conf/link.json"}
    sym_q_path = tmp_path / "sym_q.yaml"
    sym_q_path.write_text(yaml.safe_dump(sym_q_cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="symlink"):
        compute_extension(sym_q_path, repo_root=sym_dir)
    import analytics.trade_finance_postcod as postcod_mod
    from finance.debt.committed_schedule import freeze_model_schedule as real_freeze

    with monkeypatch.context() as mp:
        mp.setattr(
            postcod_mod,
            "freeze_model_schedule",
            lambda *a, **kw: replace(real_freeze(*a, **kw), operating_rows=()),
        )
        with pytest.raises(ValueError, match="fingerprint mismatch"):
            replay(
                full,
                funded,
                wbs_key="wtg_supply_usd",
                capitalize_security_fees=False,
                capitalize_funding_fee=False,
            )

    # Emitter hostile controls.
    bad_cfg_path = tmp_path / "bad_ext.yaml"
    bad_cfg_path.write_text("scenario: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected extension config"):
        compute_extension(bad_cfg_path, repo_root=REPO_ROOT)

    bad_asof = {**ext_cfg, "as_of": 20261202}
    bad_asof_path = tmp_path / "bad_asof.yaml"
    bad_asof_path.write_text(yaml.safe_dump(bad_asof), encoding="utf-8")
    with pytest.raises(ValueError, match="strict YYYY-MM-DD"):
        compute_extension(bad_asof_path, repo_root=REPO_ROOT)

    abs_quote = {**ext_cfg, "quote": str(QUOTE_PATH)}
    abs_path = tmp_path / "abs.yaml"
    abs_path.write_text(yaml.safe_dump(abs_quote), encoding="utf-8")
    with pytest.raises(ValueError, match="relative to repo_root"):
        compute_extension(abs_path, repo_root=REPO_ROOT)

    esc_quote = {**ext_cfg, "quote": "../escape.json"}
    esc_path = tmp_path / "esc.yaml"
    esc_path.write_text(yaml.safe_dump(esc_quote), encoding="utf-8")
    with pytest.raises(ValueError, match="escapes repo_root"):
        compute_extension(esc_path, repo_root=REPO_ROOT)

    sym_conf = tmp_path / "sym_ext.yaml"
    sym_conf.symlink_to(tmp_conf)
    with pytest.raises(ValueError, match="symlink"):
        compute_extension(sym_conf, repo_root=REPO_ROOT)

    bad_emit = copy.deepcopy(data)
    bad_emit["commercial_evidence"]["execution_eligible"] = True
    with pytest.raises(ValueError, match="cannot emit commercial admission"):
        emit_extension(bad_emit, tmp_path / "refused_emit")

    empty_tbl = copy.deepcopy(data)
    empty_tbl["postcod"]["payments"] = []
    with pytest.raises(ValueError, match="empty table records"):
        emit_extension(empty_tbl, tmp_path / "empty_tbl_emit")

    # Tampered provider registry rejected in both compute_extension and emit_extension.
    fake_root = tmp_path / "fake_repo"
    (fake_root / "conf").mkdir(parents=True)
    (fake_root / "scenarios").mkdir(parents=True)
    (fake_root / "conf" / "trade_finance_synthetic_2060.json").write_bytes(
        QUOTE_PATH.read_bytes()
    )
    (fake_root / "scenarios" / "dutchbay_lendercase_2025Q4.yaml").write_bytes(
        SCENARIO_PATH.read_bytes()
    )
    base_reg = json.loads(
        (REPO_ROOT / "conf" / "trade_finance_provider_evidence_2060.json").read_text(
            encoding="utf-8"
        )
    )
    reg_bad = {**base_reg, "authenticated_quotation": True}
    (fake_root / "conf" / "trade_finance_provider_evidence_2060.json").write_text(
        json.dumps(reg_bad), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="public capabilities only"):
        compute_extension(tmp_conf, repo_root=fake_root)

    reg_bad_status = {**base_reg, "status": "COMMERCIAL_READY"}
    (fake_root / "conf" / "trade_finance_provider_evidence_2060.json").write_text(
        json.dumps(reg_bad_status), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="public capabilities only"):
        compute_extension(tmp_conf, repo_root=fake_root)

    reg_extra = {**base_reg, "unexpected_key": True}
    (fake_root / "conf" / "trade_finance_provider_evidence_2060.json").write_text(
        json.dumps(reg_extra), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unexpected provider registry"):
        compute_extension(tmp_conf, repo_root=fake_root)

    bad_auth_emit = copy.deepcopy(data)
    bad_auth_emit["commercial_evidence"]["authenticated_bank_evidence"] = True
    with pytest.raises(ValueError, match="cannot emit commercial admission"):
        emit_extension(bad_auth_emit, tmp_path / "refused_auth_emit")

    bad_reg_emit = copy.deepcopy(data)
    bad_reg_emit["provider_registry"]["status"] = "COMMERCIAL_READY"
    with pytest.raises(ValueError, match="public capabilities only"):
        emit_extension(bad_reg_emit, tmp_path / "refused_reg_emit")

    # A2628-01: FIFO, directory, oversized file, intermediate symlink ancestor,
    # duplicate/unhashable YAML keys, and non-string quote/scenario/wbs_key.
    fifo_path = tmp_path / "bad.fifo"
    os.mkfifo(fifo_path)
    with pytest.raises(ValueError, match="regular file"):
        _read_regular_bytes(fifo_path, label="fifo")
    with pytest.raises(ValueError, match="regular file"):
        _read_regular_bytes(tmp_path, label="dir")
    big_file = tmp_path / "big.txt"
    big_file.write_bytes(b"x" * 32)
    with pytest.raises(ValueError, match="byte limit"):
        _read_regular_bytes(big_file, max_bytes=16, label="big")
    with pytest.raises(ValueError, match="path must be a Path"):
        _read_regular_bytes("not-a-path", label="bad")  # type: ignore[arg-type]

    anc_root = tmp_path / "anc_repo"
    real_conf = tmp_path / "real_conf"
    real_conf.mkdir()
    (real_conf / "q.json").write_bytes(QUOTE_PATH.read_bytes())
    anc_root.mkdir()
    (anc_root / "conf").symlink_to(real_conf)
    anc_cfg = {**ext_cfg, "quote": "conf/q.json"}
    anc_path = tmp_path / "anc.yaml"
    anc_path.write_text(yaml.safe_dump(anc_cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="traverse a symlink"):
        compute_extension(anc_path, repo_root=anc_root)

    dup_top = tmp_path / "dup_top.yaml"
    dup_top.write_text(
        tmp_conf.read_text(encoding="utf-8") + "seed: 999\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="duplicate YAML key"):
        compute_extension(dup_top, repo_root=REPO_ROOT)

    dup_nested = tmp_path / "dup_nested.yaml"
    dup_nested.write_text(
        tmp_conf.read_text(encoding="utf-8").replace(
            "  capitalize_funding_fee: true\n",
            "  capitalize_funding_fee: true\n  capitalize_funding_fee: false\n",
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate YAML key"):
        compute_extension(dup_nested, repo_root=REPO_ROOT)

    unhash_yaml = tmp_path / "unhash.yaml"
    unhash_yaml.write_text("[1, 2]: bad\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unhashable YAML key"):
        compute_extension(unhash_yaml, repo_root=REPO_ROOT)

    for str_key in ("quote", "wbs_key"):
        non_str_cfg = {**ext_cfg, str_key: 123}
        non_str_path = tmp_path / f"nonstr_{str_key}.yaml"
        non_str_path.write_text(yaml.safe_dump(non_str_cfg), encoding="utf-8")
        with pytest.raises(ValueError, match=f"{str_key} must be a string"):
            compute_extension(non_str_path, repo_root=REPO_ROOT)

    bad_scenario = tmp_path / "bad_scenario.yaml"
    bad_scenario.write_text(yaml.safe_dump({**ext_cfg, "scenario": 123}), "utf-8")
    with pytest.raises(ValueError, match="path of a scenario file"):
        compute_extension(bad_scenario, repo_root=REPO_ROOT)

    blank_quote_cfg = {**ext_cfg, "quote": "   "}
    blank_quote_path = tmp_path / "blank_q.yaml"
    blank_quote_path.write_text(yaml.safe_dump(blank_quote_cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty string"):
        compute_extension(blank_quote_path, repo_root=REPO_ROOT)
