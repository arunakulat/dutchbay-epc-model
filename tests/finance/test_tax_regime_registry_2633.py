"""Comprehensive tests for pluggable TaxRegime protocol, registry and LK adapter (#2633)."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from datetime import date
from fractions import Fraction as F
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

import analytics.sensitivity.tax as tax_sens
from analytics.contracts_v14 import ParameterRangeConfig
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.lk_statutory_ledger import (
    TERMS_PATH,
    EnhancedClaim,
    FinancialCostYear,
    ImportInvoice,
    ProjectTaxScope,
    TaxAsset,
    TaxYear,
    assess,
    default_terms,
    import_ledger,
)
from finance.tax_regime_registry import (
    DEFAULT_REGIMES_DIR,
    TAX_REGIME_PACK_SCHEMA_ID,
    AnnualBookAndTaxPeriodInput,
    AnnualTaxLedgerRow,
    PrimarySourceRef,
    SriLankaStatutoryTaxRegime,
    TaxRegime,
    TaxRegimeError,
    TaxRegimeInput,
    TaxRegimeMetadata,
    TaxScheduleResult,
    WhtRates,
    _compute_schedule_sha256,
    _schedule_unsigned_dict,
    format_exact_rational,
    get_tax_regime,
    list_available_tax_regime_ids,
    load_tax_regime_metadata,
    parse_exact_rational,
    parse_strict_json_object,
    read_regular_file_bytes,
    tax_regime_input_from_dict,
    verify_tax_schedule_result,
    write_regular_file_bytes,
)
from scripts.run_tax_regime_hydra import main as hydra_main
from scripts.run_tax_regime_hydra import run_tax_regime_cli

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_MANIFEST = (
    REPO_ROOT / "docs" / "research" / "lk_statutory_2026_12_02" / "source_manifest.json"
)
LK_PACK_PATH = DEFAULT_REGIMES_DIR / "lk_ird_2026.yaml"


def _resign(payload: dict[str, Any]) -> dict[str, Any]:
    copy_payload = dict(payload)
    copy_payload.pop("schedule_sha256", None)
    canonical = json.dumps(
        copy_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    copy_payload["schedule_sha256"] = hashlib.sha256(canonical).hexdigest()
    return copy_payload


def _write_custom_pack(
    tmp_path: Path,
    *,
    regime_id: str = "custom_lk",
    mutate: Any = None,
) -> Path:
    doc = yaml.safe_load(LK_PACK_PATH.read_text(encoding="utf-8"))
    doc["regime_id"] = regime_id
    if mutate is not None:
        mutate(doc)
    out = tmp_path / f"{regime_id}.yaml"
    out.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return out


def _sample_scope(
    project_id: str = "proj-2633", taxpayer: str = "SPV-1"
) -> ProjectTaxScope:
    return ProjectTaxScope(
        project_id=project_id,
        taxpayer_id=taxpayer,
        jurisdiction="LK",
        source_pack="lk_ird_2026",
        applicability_reference="synthetic applicability",
        complete_population_reference="complete synthetic population",
        ordinary_single_business_no_relief=True,
    )


def _sample_asset(
    asset_id: str = "plant",
    cls: int = 3,
    cost: F = F(900_000_000),
    year: int = 2026,
) -> TaxAsset:
    return TaxAsset(
        asset_id=asset_id,
        statutory_class=cls,  # type: ignore[arg-type]
        cost_lkr=cost,
        first_owned_used_year=year,
        classification_evidence="synthetic statutory class",
        ownership_use_evidence="owned and used throughout",
    )


def _sample_invoice(
    event_id: str = "inv-1",
    project_id: str = "proj-2633",
    day: date = date(2027, 2, 15),
) -> ImportInvoice:
    return ImportInvoice(
        event_id=event_id,
        project_id=project_id,
        day=day,
        hs_code="85023100",
        origin="declared origin",
        cif_lkr=F(1_000_000),
        duty_lkr=F(100_000),
        cess_lkr=F(40_000),
        pal_lkr=F(50_000),
        excise_lkr=F(0),
        surcharge_lkr=F(0),
        vat_rate=F(18, 100),
        sscl_rate=F(25, 1000),
        recoverable_vat_fraction=F(1, 2),
        customs_evidence="synthetic tariff line",
        vat_evidence="synthetic partial recovery",
        ordinary_valuation_no_suspension=True,
    )


def _sample_period(
    year: int,
    ebitda: F,
    *,
    book_dep: F = F(0),
    interest: F = F(0),
    instrument: F = F(0),
    capital: F = F(0),
    xborder_int: F = F(0),
    dividends: F = F(0),
    services: F = F(0),
) -> AnnualBookAndTaxPeriodInput:
    return AnnualBookAndTaxPeriodInput(
        year=year,
        ebitda=ebitda,
        book_depreciation=book_dep,
        interest_expense=interest,
        debt_instrument_value=instrument,
        issued_capital_and_reserves=capital,
        cross_border_interest_paid=xborder_int,
        dividends_declared=dividends,
        cross_border_service_fees=services,
        evidence_ref=f"synthetic-ev-{year}",
    )


def test_lk_pack_metadata_and_source_manifest_integrity() -> None:
    assert "lk_ird_2026" in list_available_tax_regime_ids()
    regime = get_tax_regime("lk_ird_2026")
    assert isinstance(regime, TaxRegime)
    assert isinstance(regime, SriLankaStatutoryTaxRegime)

    meta = regime.metadata
    assert meta.schema_id == TAX_REGIME_PACK_SCHEMA_ID
    assert meta.regime_id == "lk_ird_2026"
    assert meta.jurisdiction_code == "LK"
    assert meta.functional_currency == "LKR"
    assert meta.assurance_status == "as_recorded_reference"
    assert meta.bankable is False
    assert meta.assessment_year_start_month == 4
    assert (
        meta.statutory_terms_sha256
        == hashlib.sha256(TERMS_PATH.read_bytes()).hexdigest()
    )
    assert meta.pack_sha256 == hashlib.sha256(LK_PACK_PATH.read_bytes()).hexdigest()
    assert regime.statutory_cit_rate == default_terms().cit_standard_rate

    manifest = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    manifest_shas = {entry["sha256"] for entry in manifest.values()}
    ref_shas = {ref.document_sha256 for ref in meta.primary_source_refs}
    for ref in meta.primary_source_refs:
        assert ref.document_sha256 in manifest_shas
    assert manifest["vat2025"]["sha256"] in ref_shas
    assert manifest["sscl2026"]["sha256"] in ref_shas
    assert "LKAS 12" in meta.limitations
    assert "ordinary-depreciation" in meta.limitations

    reloaded = TaxRegimeMetadata.from_canonical_dict(meta.to_canonical_dict())
    assert reloaded == meta


def test_exact_rational_parity_oracle_vs_lk_statutory_ledger() -> None:
    """TEST-01 oracle: exact Fraction equality across allowances, s18 thin-cap, ECA & imports."""
    terms = default_terms()
    scope = _sample_scope()
    plant = _sample_asset("plant", 3, F(900_000_000), 2026)
    civil = _sample_asset("civil", 4, F(1_000_000_001, 3), 2027)
    claim = EnhancedClaim(
        year=2026,
        eligible_asset_ids=("plant",),
        investment_usd=F(3_000_000),
        eligible_expenditure_lkr=F(900_000_000),
        northern=True,
        eligibility_reference="synthetic northern eligibility",
        investment_completion_reference="same-year completion",
        investment_lkr_per_usd=F(300),
        investment_conversion_reference="synthetic fx",
        loss_attribution_reference="synthetic attribution",
    )
    # Dated 2027-02-15 -> LK assessment year 2026 (starts 1 April).
    inv = _sample_invoice(
        "inv-feb-2027", project_id=scope.project_id, day=date(2027, 2, 15)
    )

    periods = (
        _sample_period(
            2026,
            F(90_000_000),
            book_dep=F(45_000_000),
            interest=F(100),
            instrument=F(800),
            capital=F(100),
        ),
        *(
            _sample_period(
                y,
                F(0),
                interest=F(1),
                instrument=F(100),
                capital=F(0),
            )
            for y in range(2027, 2033)
        ),
        _sample_period(
            2033,
            F(50_000_000),
            interest=F(10),
            instrument=F(100),
            capital=F(100),
        ),
        *(_sample_period(y, F(200_000_000)) for y in range(2034, 2037)),
        _sample_period(2037, F(1_800_000_000)),
        *(_sample_period(y, F(500_000_000)) for y in range(2038, 2047)),
    )

    tax_input = TaxRegimeInput(
        project_id=scope.project_id,
        taxpayer_entity=scope.taxpayer_id,
        currency="LKR",
        periods=periods,
        lk_assets=(plant, civil),
        lk_enhanced_claims=(claim,),
        lk_import_invoices=(inv,),
        lk_scope=scope,
    )
    regime = get_tax_regime("lk_ird_2026")
    result = regime.assess_tax_schedule(tax_input)

    direct_years = tuple(
        TaxYear(
            financial_cost=FinancialCostYear(
                p.year,
                p.interest_expense,
                p.debt_instrument_value,
                p.issued_capital_and_reserves,
                p.evidence_ref,
            ),
            taxable_operating_income_before_allowances_and_finance=p.ebitda,
            income_evidence=p.evidence_ref,
        )
        for p in periods
    )
    expected_native = assess(scope, direct_years, (plant, civil), (claim,), terms)
    expected_imports = import_ledger(scope, (inv,), terms)

    assert result.lk_native_assessment_rows == expected_native
    assert result.lk_native_import_rows == expected_imports
    assert result.hold_union == HOLD_UNION
    assert result.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert result.bankable is False
    assert result.release_authorized is False

    expected_indirect_2026 = expected_imports[0].net_acquisition_cost_lkr - inv.cif_lkr
    assert result.annual_rows[0].indirect_tax_non_recoverable == expected_indirect_2026
    assert result.total_indirect_tax_non_recoverable == expected_indirect_2026
    assert result.annual_rows[0].loss_expired == F(0)
    # 2033: 2026 denied interest (50) expired after 6 succeeding years; 2026 ordinary loss (90,000,050) expired.
    row_2033 = next(r for r in result.annual_rows if r.year == 2033)
    assert row_2033.loss_expired == F(90_000_050)
    native_2033 = next(r for r in result.lk_native_assessment_rows if r.year == 2033)
    assert native_2033.financial_cost.expired == F(50)

    for p, nat, row in zip(periods, expected_native, result.annual_rows, strict=True):
        assert row.year == nat.year
        assert row.ebitda == p.ebitda
        assert row.tax_depreciation == nat.ordinary_allowance
        assert row.enhanced_allowance == nat.enhanced_allowance
        assert row.deductible_interest == nat.financial_cost.total_deduction
        assert row.disallowed_interest == nat.financial_cost.current_denial
        assert row.loss_carryforward_used == nat.loss_offset
        assert row.loss_expired == nat.loss_expired
        assert row.closing_loss_pool == sum((v for _, _, v in nat.closing_losses), F(0))
        assert row.taxable_income == nat.taxable_income
        assert row.gross_cit == nat.current_tax
        assert row.cash_tax_payable == nat.current_tax

    # Lossless JSON round-trip including non-dyadic Fractions (1/3 from civil asset cost)
    encoded = json.dumps(result.to_canonical_dict(), sort_keys=True).encode("utf-8")
    decoded = parse_strict_json_object(encoded)
    verified = verify_tax_schedule_result(decoded)
    assert verified == result


def test_deferred_tax_temporary_difference_conservation_oracle() -> None:
    """TEST-01 conservation: over 20 yrs with equal total book & tax cost, sum(DTL) == 0."""
    cost_lkr = F(1_000_000_001, 7)
    book_annual = cost_lkr / 20
    asset = _sample_asset("turbine", 3, cost_lkr, 2026)  # 5-yr tax life
    periods = tuple(
        _sample_period(y, F(100_000_000), book_dep=book_annual)
        for y in range(2026, 2046)
    )
    tax_input = TaxRegimeInput(
        project_id="dtl-check",
        taxpayer_entity="SPV-DTL",
        currency="LKR",
        periods=periods,
        lk_assets=(asset,),
    )
    result = get_tax_regime("lk_ird_2026").assess_tax_schedule(tax_input)
    cit = default_terms().cit_standard_rate
    # Years 1..5: tax_dep (cost/5) > book_dep (cost/20) -> positive DTL creation
    assert result.annual_rows[0].deferred_tax_movement == cit * (
        cost_lkr / 5 - book_annual
    )
    assert result.annual_rows[0].deferred_tax_movement > 0
    # Years 6..20: tax_dep (0) < book_dep (cost/20) -> negative DTL reversal
    assert result.annual_rows[5].deferred_tax_movement == cit * (-book_annual)
    assert result.annual_rows[5].deferred_tax_movement < 0
    # Exact zero conservation over full 20-year asset life
    assert sum((r.deferred_tax_movement for r in result.annual_rows), F(0)) == F(0)
    assert sum((r.book_depreciation for r in result.annual_rows), F(0)) == cost_lkr
    assert sum((r.tax_depreciation for r in result.annual_rows), F(0)) == cost_lkr


def test_wht_rates_exact_rational_oracle(tmp_path: Path) -> None:
    def _set_wht(doc: dict[str, Any]) -> None:
        doc["wht_rates"] = {
            "interest_wht_rate": "1/10",
            "dividend_wht_rate": "1/7",
            "service_wht_rate": "3/20",
        }

    pack_path = _write_custom_pack(tmp_path, regime_id="lk_wht_test", mutate=_set_wht)
    regime = get_tax_regime(pack_path)
    with pytest.raises(TaxRegimeError, match="wht_services ledger line"):
        regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="wht-proj",
                taxpayer_entity="SPV-WHT",
                currency="LKR",
                periods=(
                    _sample_period(
                        2026,
                        F(1000),
                        xborder_int=F(200),
                        dividends=F(140),
                        services=F(100),
                    ),
                ),
                lk_assets=(_sample_asset("eq", 3, F(500), 2026),),
            )
        )
    tax_input = TaxRegimeInput(
        project_id="wht-proj",
        taxpayer_entity="SPV-WHT",
        currency="LKR",
        periods=(
            _sample_period(
                2026,
                F(1000),
                xborder_int=F(200),
                dividends=F(140),
                services=F(0),
            ),
        ),
        lk_assets=(_sample_asset("eq", 3, F(500), 2026),),
    )
    result = regime.assess_tax_schedule(tax_input)
    row = result.annual_rows[0]
    assert row.tax_depreciation == F(100)
    assert row.taxable_income == F(900)
    assert row.gross_cit == F(270)
    assert row.wht_interest == F(20)
    assert row.wht_dividends == F(20)
    assert row.total_tax_and_levy_cash_outflow == F(310)
    assert verify_tax_schedule_result(result.to_canonical_dict()) == result


@pytest.mark.parametrize(
    ("mutator", "match"),
    [
        (lambda d: d.update(currency="USD"), "currency"),
        (lambda d: d.update(hold_union=["F-5"]), "hold_union"),
        (lambda d: d.update(non_reliance_notice="tampered"), "non_reliance_notice"),
        (lambda d: d.update(bankable=True), "bankable"),
        (lambda d: d.update(release_authorized=True), "release_authorized"),
        (lambda d: d.update(total_cash_tax_payable="999"), "total_cash_tax_payable"),
        (
            lambda d: d["annual_rows"][0].update(cash_tax_payable="999"),
            "cash_tax_payable",
        ),
        (lambda d: d["annual_rows"][0].update(taxable_income="999"), "taxable_income"),
        (lambda d: d["annual_rows"][0].update(gross_cit="999"), "gross_cit"),
        (
            lambda d: d["annual_rows"][0].update(deferred_tax_movement="999"),
            "deferred_tax_movement",
        ),
        (
            lambda d: d["annual_rows"][0].update(total_tax_and_levy_cash_outflow="999"),
            "total_tax_and_levy_cash_outflow",
        ),
        (
            lambda d: d["annual_rows"].append(dict(d["annual_rows"][0], year=2029)),
            "consecutive",
        ),
        (
            lambda d: d["lk_native_assessment_rows"].append(
                {
                    **d["lk_native_assessment_rows"][0],
                    "year": 2028,
                    "financial_cost": {
                        **d["lk_native_assessment_rows"][0]["financial_cost"],
                        "year": 2028,
                    },
                }
            ),
            "length disagrees",
        ),
        (
            lambda d: d["lk_native_assessment_rows"][0].update(current_tax="1"),
            "lk_native_assessment_rows disagrees",
        ),
        (
            lambda d: d["lk_native_import_rows"][0].update(
                net_acquisition_cost_lkr="1"
            ),
            "net acquisition identity",
        ),
    ],
)
def test_verifier_refuses_resigned_tampered_payloads(mutator: Any, match: str) -> None:
    tax_input = TaxRegimeInput(
        project_id="tamper",
        taxpayer_entity="SPV-T",
        currency="LKR",
        periods=(_sample_period(2026, F(1000)),),
        lk_assets=(_sample_asset("eq", 3, F(500), 2026),),
        lk_import_invoices=(
            _sample_invoice("inv-t", project_id="tamper", day=date(2026, 6, 1)),
        ),
    )
    base = (
        get_tax_regime("lk_ird_2026").assess_tax_schedule(tax_input).to_canonical_dict()
    )
    mutator(base)
    resigned = _resign(base)
    with pytest.raises(TaxRegimeError, match=match):
        verify_tax_schedule_result(resigned)


def test_verifier_refuses_bad_digest_and_wrong_type() -> None:
    tax_input = TaxRegimeInput(
        project_id="sha",
        taxpayer_entity="SPV-S",
        currency="LKR",
        periods=(_sample_period(2026, F(1000)),),
        lk_assets=(_sample_asset("eq", 3, F(500), 2026),),
    )
    res = get_tax_regime("lk_ird_2026").assess_tax_schedule(tax_input)
    bad = replace(res, schedule_sha256="a" * 64)
    with pytest.raises(TaxRegimeError, match="schedule_sha256 mismatch"):
        verify_tax_schedule_result(bad)
    with pytest.raises(TaxRegimeError, match="expected TaxScheduleResult"):
        verify_tax_schedule_result(123)  # type: ignore[arg-type]


def test_hostile_inputs_path_confinement_and_yaml_guards(tmp_path: Path) -> None:
    # Invalid regime_id slug / traversal
    for bad_id in ("../lk_ird_2026", "sub/lk_ird_2026", "LK", "", "a" * 65):
        with pytest.raises(TaxRegimeError, match="invalid regime_id"):
            get_tax_regime(bad_id)

    # Symlink pack rejected
    sym_pack = tmp_path / "sym_pack.yaml"
    sym_pack.symlink_to(LK_PACK_PATH)
    with pytest.raises(TaxRegimeError, match="symlink"):
        load_tax_regime_metadata(sym_pack)

    sym_dir = tmp_path / "sym_regimes"
    sym_dir.mkdir()
    (sym_dir / "lk_ird_2026.yaml").symlink_to(LK_PACK_PATH)
    with pytest.raises(TaxRegimeError, match="symlink"):
        load_tax_regime_metadata("lk_ird_2026", regimes_dir=sym_dir)
    assert list_available_tax_regime_ids(sym_dir) == ()

    # Symlink regimes_dir rejected
    sym_root = tmp_path / "sym_root"
    sym_root.symlink_to(sym_dir)
    with pytest.raises(TaxRegimeError, match="real directory"):
        list_available_tax_regime_ids(sym_root)

    # Slug mismatch with doc['regime_id']
    mismatch_dir = tmp_path / "mismatch"
    mismatch_dir.mkdir()
    (mismatch_dir / "other_slug.yaml").write_text(
        LK_PACK_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(TaxRegimeError, match="disagrees with requested slug"):
        load_tax_regime_metadata("other_slug", regimes_dir=mismatch_dir)

    # FIFO and oversized file rejected
    fifo_path = tmp_path / "pipe.yaml"
    os.mkfifo(fifo_path)
    with pytest.raises(TaxRegimeError, match="regular file"):
        read_regular_file_bytes(fifo_path, label="fifo")
    big_path = tmp_path / "big.yaml"
    big_path.write_bytes(b"x" * 20)
    with pytest.raises(TaxRegimeError, match="exceeds size limit"):
        read_regular_file_bytes(big_path, max_bytes=10, label="big")

    # Symlink write refused
    sym_out = tmp_path / "out_sym.json"
    sym_out.symlink_to(big_path)
    with pytest.raises(TaxRegimeError, match="symlink output path"):
        write_regular_file_bytes(sym_out, b"{}")

    # Duplicate / unhashable / malformed YAML / non-UTF-8 / non-mapping
    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(TaxRegimeError, match="duplicate YAML key"):
        load_tax_regime_metadata(dup_yaml)
    unhash_yaml = tmp_path / "unhash.yaml"
    unhash_yaml.write_text("{[1, 2]: 3}\n", encoding="utf-8")
    with pytest.raises(TaxRegimeError, match="unhashable YAML key"):
        load_tax_regime_metadata(unhash_yaml)
    bad_utf8 = tmp_path / "utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(TaxRegimeError, match="UTF-8"):
        load_tax_regime_metadata(bad_utf8)
    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(TaxRegimeError, match="YAML mapping"):
        load_tax_regime_metadata(list_yaml)
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text(": [unclosed\n", encoding="utf-8")
    with pytest.raises(TaxRegimeError, match="malformed YAML"):
        load_tax_regime_metadata(bad_yaml)

    # Strict JSON parser refusals
    for raw, match in [
        (b"\xff", "UTF-8"),
        (b"{bad", "malformed"),
        (b"[1, 2]", "JSON object"),
        (b'{"a": 1, "a": 2}', "duplicate JSON key"),
        (b'{"a": NaN}', "non-finite"),
    ]:
        with pytest.raises(TaxRegimeError, match=match):
            parse_strict_json_object(raw)

    # Rational parser refusals
    assert parse_exact_rational(F(1, 3)) == F(1, 3)
    assert parse_exact_rational(5) == F(5)
    assert parse_exact_rational("1.25") == F(5, 4)
    assert format_exact_rational(F(3, 7)) == "3/7"
    for bad_rat in (True, False, 0.3, "1e-3", "1/0", " 1 ", None, "1" * 257):
        with pytest.raises(TaxRegimeError):
            parse_exact_rational(bad_rat)
    with pytest.raises(TaxRegimeError):
        format_exact_rational(0.3)  # type: ignore[arg-type]

    # counsel_verified gating & bankable=True refusal
    sha_a = "a" * 64
    sha_b = "b" * 64
    cv_pack = _write_custom_pack(
        tmp_path,
        regime_id="cv_lk",
        mutate=lambda d: d.update(
            assurance_status="counsel_verified", counsel_opinion_sha256=sha_a
        ),
    )
    with pytest.raises(TaxRegimeError, match="allow_counsel_verified"):
        load_tax_regime_metadata(cv_pack)
    with pytest.raises(TaxRegimeError, match="64-character"):
        load_tax_regime_metadata(cv_pack, allow_counsel_verified=True)
    with pytest.raises(TaxRegimeError, match="disagrees with supplied"):
        load_tax_regime_metadata(
            cv_pack, allow_counsel_verified=True, counsel_opinion_sha256=sha_b
        )
    cv_meta = load_tax_regime_metadata(
        cv_pack, allow_counsel_verified=True, counsel_opinion_sha256=sha_a
    )
    assert cv_meta.assurance_status == "counsel_verified"
    assert cv_meta.bankable is False
    # allow_counsel_verified must be strict bool
    with pytest.raises(TaxRegimeError, match="strict bool"):
        load_tax_regime_metadata(LK_PACK_PATH, allow_counsel_verified=1)  # type: ignore[arg-type]

    # bankable=True refused
    bank_pack = _write_custom_pack(
        tmp_path, regime_id="bank_lk", mutate=lambda d: d.update(bankable=True)
    )
    with pytest.raises(TaxRegimeError, match="bankable must remain False"):
        load_tax_regime_metadata(bank_pack)

    # Unsupported engine_kind, non-LKR currency, missing/tampered/escaping terms
    eng_pack = _write_custom_pack(
        tmp_path,
        regime_id="other_eng",
        mutate=lambda d: d.update(engine_kind="unknown"),
    )
    with pytest.raises(TaxRegimeError, match="unsupported tax-regime engine_kind"):
        get_tax_regime(eng_pack)
    usd_pack = _write_custom_pack(
        tmp_path,
        regime_id="usd_lk",
        mutate=lambda d: d.update(functional_currency="USD"),
    )
    with pytest.raises(TaxRegimeError, match="functional_currency='LKR'"):
        get_tax_regime(usd_pack)
    no_terms_pack = _write_custom_pack(
        tmp_path,
        regime_id="noterms_lk",
        mutate=lambda d: (
            d.pop("statutory_terms_path"),
            d.pop("statutory_terms_sha256"),
        ),
    )
    with pytest.raises(TaxRegimeError, match="requires statutory_terms_path"):
        get_tax_regime(no_terms_pack)
    bad_sha_pack = _write_custom_pack(
        tmp_path,
        regime_id="badsha_lk",
        mutate=lambda d: d.update(statutory_terms_sha256=sha_a),
    )
    with pytest.raises(TaxRegimeError, match="statutory_terms_sha256 mismatch"):
        get_tax_regime(bad_sha_pack)
    esc_pack = _write_custom_pack(
        tmp_path,
        regime_id="esc_lk",
        mutate=lambda d: d.update(statutory_terms_path="../outside.yaml"),
    )
    with pytest.raises(TaxRegimeError, match="repo-relative"):
        get_tax_regime(esc_pack)

    # Out-of-range WHT, bad date, bad scope, missing assets, out-of-window invoice
    with pytest.raises(TaxRegimeError):
        WhtRates(interest_wht_rate=F(3, 2))
    with pytest.raises(TaxRegimeError):
        PrimarySourceRef(
            instrument="x", clause="y", repository_record="z", document_sha256="bad"
        )
    regime = get_tax_regime("lk_ird_2026")
    with pytest.raises(TaxRegimeError, match="input currency"):
        regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="USD",
                periods=(_sample_period(2026, F(100)),),
                lk_assets=(_sample_asset("eq", 3, F(50), 2026),),
            )
        )
    with pytest.raises(TaxRegimeError, match="lk_scope.project_id"):
        regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="LKR",
                periods=(_sample_period(2026, F(100)),),
                lk_assets=(_sample_asset("eq", 3, F(50), 2026),),
                lk_scope=_sample_scope(project_id="other", taxpayer="e"),
            )
        )
    with pytest.raises(TaxRegimeError, match="lk_scope.taxpayer_id"):
        regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="LKR",
                periods=(_sample_period(2026, F(100)),),
                lk_assets=(_sample_asset("eq", 3, F(50), 2026),),
                lk_scope=_sample_scope(project_id="p", taxpayer="other"),
            )
        )
    with pytest.raises(TaxRegimeError, match="LK statutory assessment failed"):
        regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="LKR",
                periods=(_sample_period(2026, F(100)),),
            )
        )
    with pytest.raises(TaxRegimeError, match="falls outside input periods"):
        regime.assess_tax_schedule(
            TaxRegimeInput(
                project_id="p",
                taxpayer_entity="e",
                currency="LKR",
                periods=(_sample_period(2026, F(100)),),
                lk_assets=(_sample_asset("eq", 3, F(50), 2026),),
                lk_import_invoices=(
                    _sample_invoice("inv-early", project_id="p", day=date(2026, 3, 31)),
                ),
            )
        )


def test_hydra_cli_list_run_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, listing = run_tax_regime_cli(OmegaConf.create({"list_only": True}))
    assert code == 0
    assert listing["schema_id"] == "dutchbay.tax_regime_list.v1"
    assert any(item["regime_id"] == "lk_ird_2026" for item in listing["regimes"])

    req = {
        "project_id": "cli-proj",
        "taxpayer_entity": "SPV-CLI",
        "currency": "LKR",
        "periods": [
            {
                "year": 2026,
                "ebitda": "1000",
                "book_depreciation": "100",
                "interest_expense": "0",
                "debt_instrument_value": "0",
                "issued_capital_and_reserves": "0",
                "evidence_ref": "cli-ev",
            }
        ],
        "lk_assets": [
            {
                "asset_id": "a1",
                "statutory_class": 3,
                "cost_lkr": "500",
                "first_owned_used_year": 2026,
                "classification_evidence": "cls",
                "ownership_use_evidence": "own",
            }
        ],
        "lk_enhanced_claims": [
            {
                "year": 2026,
                "eligible_asset_ids": ["a1"],
                "investment_usd": "3000000",
                "eligible_expenditure_lkr": "500",
                "northern": True,
                "eligibility_reference": "el",
                "investment_completion_reference": "comp",
                "investment_lkr_per_usd": "500/3000000",
                "investment_conversion_reference": "fx",
                "loss_attribution_reference": "la",
            }
        ],
        "lk_import_invoices": [
            {
                "event_id": "imp-1",
                "project_id": "cli-proj",
                "day": "2026-06-15",
                "hs_code": "85023100",
                "origin": "DE",
                "cif_lkr": "1000",
                "duty_lkr": "0",
                "cess_lkr": "0",
                "pal_lkr": "0",
                "excise_lkr": "0",
                "surcharge_lkr": "0",
                "vat_rate": "18/100",
                "sscl_rate": "25/1000",
                "recoverable_vat_fraction": "1",
                "customs_evidence": "cust",
                "vat_evidence": "vat",
                "ordinary_valuation_no_suspension": True,
            }
        ],
        "lk_scope": {
            "project_id": "cli-proj",
            "taxpayer_id": "SPV-CLI",
            "jurisdiction": "LK",
            "source_pack": "lk_ird_2026",
            "applicability_reference": "app",
            "complete_population_reference": "pop",
            "ordinary_single_business_no_relief": True,
        },
    }
    req_path = tmp_path / "req.json"
    out_path = tmp_path / "out.json"
    req_path.write_text(json.dumps(req), encoding="utf-8")

    code, payload = run_tax_regime_cli(
        OmegaConf.create(
            {
                "regime_id": "lk_ird_2026",
                "regimes_dir": None,
                "request_json": str(req_path),
                "output_json": str(out_path),
                "list_only": False,
            }
        )
    )
    assert code == 0
    written = parse_strict_json_object(out_path.read_bytes())
    assert written == payload
    verified = verify_tax_schedule_result(written)
    # investment_usd == 3M hits the Act 11/2026 new-undertaking band (multiple = 1)
    assert verified.annual_rows[0].enhanced_allowance == F(500)

    # Direct call to wrapped Hydra function (success + error JSON exit 1)
    hydra_main.__wrapped__(
        OmegaConf.create(
            {
                "regime_id": "lk_ird_2026",
                "regimes_dir": None,
                "request_json": None,
                "output_json": None,
                "list_only": True,
            }
        )
    )
    stdout_ok = json.loads(capsys.readouterr().out)
    assert stdout_ok["schema_id"] == "dutchbay.tax_regime_list.v1"

    with pytest.raises(SystemExit) as exc_info:
        hydra_main.__wrapped__(
            OmegaConf.create(
                {
                    "regime_id": "lk_ird_2026",
                    "regimes_dir": None,
                    "request_json": None,
                    "output_json": None,
                    "list_only": False,
                }
            )
        )
    assert exc_info.value.code == 1
    stdout_err = json.loads(capsys.readouterr().out)
    assert stdout_err["status"] == "ERROR"

    with pytest.raises(TaxRegimeError, match="strict bool"):
        run_tax_regime_cli(OmegaConf.create({"list_only": "yes"}))
    with pytest.raises(TaxRegimeError, match="regime_id"):
        run_tax_regime_cli(OmegaConf.create({"list_only": False, "regime_id": " "}))
    with pytest.raises(TaxRegimeError, match="non-empty string"):
        run_tax_regime_cli(OmegaConf.create({"list_only": True, "regimes_dir": ""}))


def test_tax_sensitivity_regime_id_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []

    def _fake_suite(
        *,
        base_config: Any,
        parameter: ParameterRangeConfig,
        metric_key: str,
        run_cfg: Any,
    ) -> Any:
        captured.append(dict(base_config))
        return {"metric_key": metric_key, "tax": base_config.get("tax")}

    monkeypatch.setattr(tax_sens, "build_one_way_sensitivity_suite", _fake_suite)
    param = ParameterRangeConfig(
        variable_name="tax.corporate_tax_rate",
        base_value=0.30,
        low_pct=-10.0,
        high_pct=10.0,
        points=3,
        label="cit",
    )
    caller_cfg: dict[str, Any] = {"tax": {"corporate_tax_rate": 0.15}}
    tax_sens.run_tax_one_way(
        base_config=caller_cfg,
        parameter=param,
        cfg=tax_sens.TaxSensitivityConfig(tax_regime_id="lk_ird_2026"),
    )
    assert caller_cfg["tax"]["corporate_tax_rate"] == 0.15  # caller not mutated
    assert captured[-1]["tax"]["corporate_tax_rate"] == pytest.approx(0.30)

    tax_sens.run_tax_one_way(
        base_config={"tax": None},
        parameter=param,
        cfg=tax_sens.TaxSensitivityConfig(tax_regime_id="lk_ird_2026"),
    )
    assert captured[-1]["tax"]["corporate_tax_rate"] == pytest.approx(0.30)

    with pytest.raises(ValueError, match="mapping"):
        tax_sens.run_tax_one_way(
            base_config={"tax": "bad"},
            parameter=param,
            cfg=tax_sens.TaxSensitivityConfig(tax_regime_id="lk_ird_2026"),
        )


def test_request_parser_and_dataclass_edge_guards() -> None:
    with pytest.raises(TaxRegimeError, match="strictly consecutive"):
        TaxRegimeInput(
            project_id="p",
            taxpayer_entity="e",
            currency="LKR",
            periods=(_sample_period(2026, F(1)), _sample_period(2028, F(1))),
        )
    with pytest.raises(TaxRegimeError, match="keys mismatch"):
        tax_regime_input_from_dict({"project_id": "p"})
    with pytest.raises(TaxRegimeError, match="periods must be a list"):
        tax_regime_input_from_dict(
            {
                "project_id": "p",
                "taxpayer_entity": "e",
                "currency": "LKR",
                "periods": {},
            }
        )
    with pytest.raises(TaxRegimeError, match="lk_scope must be a mapping"):
        tax_regime_input_from_dict(
            {
                "project_id": "p",
                "taxpayer_entity": "e",
                "currency": "LKR",
                "periods": [],
                "lk_scope": "bad",
            }
        )
    with pytest.raises(TaxRegimeError, match="invalid lk_asset"):
        tax_regime_input_from_dict(
            {
                "project_id": "p",
                "taxpayer_entity": "e",
                "currency": "LKR",
                "periods": [],
                "lk_assets": [
                    {
                        "asset_id": "a",
                        "statutory_class": 9,
                        "cost_lkr": "10",
                        "first_owned_used_year": 2026,
                        "classification_evidence": "c",
                        "ownership_use_evidence": "o",
                    }
                ],
            }
        )
    with pytest.raises(TaxRegimeError, match="strict int"):
        AnnualTaxLedgerRow(
            year=True,
            ebitda=F(0),
            book_depreciation=F(0),
            tax_depreciation=F(0),
            enhanced_allowance=F(0),
            interest_expense=F(0),
            deductible_interest=F(0),
            disallowed_interest=F(0),
            loss_carryforward_used=F(0),
            loss_expired=F(0),
            closing_loss_pool=F(0),
            taxable_income=F(0),
            gross_cit=F(0),
            tax_credits_applied=F(0),
            cash_tax_payable=F(0),
            deferred_tax_movement=F(0),
            wht_interest=F(0),
            wht_dividends=F(0),
            indirect_tax_non_recoverable=F(0),
            total_tax_and_levy_cash_outflow=F(0),
        )
    with pytest.raises(TaxRegimeError, match="non-negative"):
        TaxScheduleResult.from_canonical_dict(
            _resign(
                dict(
                    _schedule_unsigned_dict(
                        get_tax_regime("lk_ird_2026").assess_tax_schedule(
                            TaxRegimeInput(
                                project_id="p",
                                taxpayer_entity="e",
                                currency="LKR",
                                periods=(_sample_period(2026, F(100)),),
                                lk_assets=(_sample_asset("a", 3, F(50), 2026),),
                            )
                        )
                    ),
                    total_gross_cit="-1",
                )
            )
        )
    # Smoke-check helper round-trip
    assert _compute_schedule_sha256({"a": 1}) == hashlib.sha256(b'{"a":1}').hexdigest()


def test_branch_coverage_validation_and_io_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import finance.tax_regime_registry as reg

    # read_regular_file_bytes missing file & write_regular_file_bytes cleanup on error
    with pytest.raises(TaxRegimeError, match="cannot open"):
        read_regular_file_bytes(tmp_path / "does_not_exist.yaml", label="missing")

    def _boom_replace(src: Path, dst: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(reg.os, "replace", _boom_replace)
    out_fail = tmp_path / "fail_write.json"
    with pytest.raises(OSError, match="replace failed"):
        write_regular_file_bytes(out_fail, b"{}")
    assert not list(tmp_path.glob(".tax_regime_tmp_*"))
    monkeypatch.undo()

    # Scalar & date/canonical-fraction helper refusals
    with pytest.raises(TaxRegimeError, match="non-empty string"):
        reg._require_non_blank("  ", "x")
    with pytest.raises(TaxRegimeError, match="strict bool"):
        reg._require_strict_bool("true", "x")
    with pytest.raises(TaxRegimeError, match="ISO-4217"):
        reg._validate_iso4217("lk", "ccy")
    for bad_date in (20260401, "not-a-date", "2026-4-1"):
        with pytest.raises(TaxRegimeError):
            reg._validate_iso_date(bad_date, "effective_date")
    with pytest.raises(TaxRegimeError, match="exact Fraction"):
        reg._require_fraction(1.5, "amt")
    with pytest.raises(TaxRegimeError, match="canonical fraction"):
        reg._require_canonical_fraction_str("1.5", "amt")

    # TaxRegimeMetadata & from_canonical_dict edge refusals
    base_meta = load_tax_regime_metadata("lk_ird_2026")
    for kw, match in [
        ({"schema_id": "bad"}, "schema_id"),
        ({"jurisdiction_code": "bad!"}, "jurisdiction_code"),
        ({"primary_source_refs": ()}, "non-empty tuple"),
        ({"primary_source_refs": ("bad",)}, "PrimarySourceRef"),
        ({"assurance_status": "draft"}, "assurance_status"),
        (
            {"assurance_status": "counsel_verified", "counsel_opinion_sha256": None},
            "64-character",
        ),
        ({"assessment_year_start_month": 13}, "assessment_year_start_month"),
        ({"wht_rates": "bad"}, "WhtRates"),
        (
            {"statutory_terms_path": "a.yaml", "statutory_terms_sha256": None},
            "supplied together",
        ),
        ({"limitations": 123}, "string"),
    ]:
        with pytest.raises(TaxRegimeError, match=match):
            replace(base_meta, **kw)  # type: ignore[arg-type]

    meta_dict = base_meta.to_canonical_dict()
    with pytest.raises(TaxRegimeError, match="list"):
        TaxRegimeMetadata.from_canonical_dict(dict(meta_dict, primary_source_refs={}))
    with pytest.raises(TaxRegimeError, match="mapping"):
        TaxRegimeMetadata.from_canonical_dict(
            dict(meta_dict, primary_source_refs=["bad"])
        )
    with pytest.raises(TaxRegimeError, match="mapping"):
        TaxRegimeMetadata.from_canonical_dict(dict(meta_dict, wht_rates="bad"))

    # TaxRegimeInput container refusals
    p0 = _sample_period(2026, F(10))
    with pytest.raises(TaxRegimeError, match="non-empty tuple"):
        TaxRegimeInput(project_id="p", taxpayer_entity="e", currency="LKR", periods=())
    with pytest.raises(TaxRegimeError, match="AnnualBookAndTaxPeriodInput"):
        TaxRegimeInput(
            project_id="p",
            taxpayer_entity="e",
            currency="LKR",
            periods=("bad",),  # type: ignore[arg-type]
        )
    with pytest.raises(TaxRegimeError, match="TaxAsset"):
        TaxRegimeInput(
            project_id="p",
            taxpayer_entity="e",
            currency="LKR",
            periods=(p0,),
            lk_assets=("bad",),  # type: ignore[arg-type]
        )
    with pytest.raises(TaxRegimeError, match="EnhancedClaim"):
        TaxRegimeInput(
            project_id="p",
            taxpayer_entity="e",
            currency="LKR",
            periods=(p0,),
            lk_enhanced_claims=("bad",),  # type: ignore[arg-type]
        )
    with pytest.raises(TaxRegimeError, match="ImportInvoice"):
        TaxRegimeInput(
            project_id="p",
            taxpayer_entity="e",
            currency="LKR",
            periods=(p0,),
            lk_import_invoices=("bad",),  # type: ignore[arg-type]
        )
    with pytest.raises(TaxRegimeError, match="ProjectTaxScope"):
        TaxRegimeInput(
            project_id="p",
            taxpayer_entity="e",
            currency="LKR",
            periods=(p0,),
            lk_scope="bad",  # type: ignore[arg-type]
        )

    # TaxScheduleResult & AssessmentResult deserialization edge refusals
    res = get_tax_regime("lk_ird_2026").assess_tax_schedule(
        TaxRegimeInput(
            project_id="edge",
            taxpayer_entity="e",
            currency="LKR",
            periods=(_sample_period(2026, F(100)),),
            lk_assets=(_sample_asset("a", 3, F(50), 2026),),
        )
    )
    for kw, match in [
        ({"schema_id": "bad"}, "schema_id"),
        ({"metadata": "bad"}, "TaxRegimeMetadata"),
        ({"statutory_cit_rate": F(1)}, "statutory_cit_rate"),
        ({"annual_rows": ()}, "non-empty tuple"),
        ({"annual_rows": ("bad",)}, "AnnualTaxLedgerRow"),
        ({"hold_union": ["F-5"]}, "tuple of strings"),
        ({"non_reliance_notice": 123}, "string"),
    ]:
        with pytest.raises(TaxRegimeError, match=match):
            replace(res, **kw)  # type: ignore[arg-type]

    res_dict = res.to_canonical_dict()
    for field_name, bad_val, match in [
        ("metadata", "bad", "mapping"),
        ("annual_rows", "bad", "list of mappings"),
        ("lk_native_assessment_rows", "bad", "list of mappings"),
        ("lk_native_import_rows", "bad", "list of mappings"),
        ("hold_union", "bad", "list of strings"),
    ]:
        with pytest.raises(TaxRegimeError, match=match):
            TaxScheduleResult.from_canonical_dict(
                dict(res_dict, **{field_name: bad_val})
            )

    nat_bad = dict(res_dict["lk_native_assessment_rows"][0])
    with pytest.raises(TaxRegimeError, match="financial_cost"):
        reg._assessment_result_from_dict(dict(nat_bad, financial_cost="bad"))
    fc_base = dict(nat_bad["financial_cost"])
    with pytest.raises(TaxRegimeError, match="closing_vintages must be a list"):
        reg._assessment_result_from_dict(
            dict(nat_bad, financial_cost=dict(fc_base, closing_vintages="bad"))
        )
    with pytest.raises(TaxRegimeError, match=r"\[year, amount\]"):
        reg._assessment_result_from_dict(
            dict(nat_bad, financial_cost=dict(fc_base, closing_vintages=[[2026]]))
        )
    with pytest.raises(TaxRegimeError, match="closing_losses must be a list"):
        reg._assessment_result_from_dict(dict(nat_bad, closing_losses="bad"))
    with pytest.raises(TaxRegimeError, match=r"\[origin, expiry, amount\]"):
        reg._assessment_result_from_dict(dict(nat_bad, closing_losses=[[2026, 2032]]))

    # _resolve_repo_terms_path symlink + SriLankaStatutoryTaxRegime wrong engine & load errors
    sym_terms = tmp_path / "sym_terms.yaml"
    sym_terms.symlink_to(TERMS_PATH)
    monkeypatch.setattr(reg, "_REPO_ROOT", tmp_path)
    with pytest.raises(TaxRegimeError, match="symlink"):
        reg._resolve_repo_terms_path("sym_terms.yaml")
    monkeypatch.undo()

    with pytest.raises(TaxRegimeError, match="engine_kind='lk_statutory_adapter'"):
        SriLankaStatutoryTaxRegime(replace(base_meta, engine_kind="other"))
    monkeypatch.setattr(
        reg,
        "load_statutory_terms",
        lambda _p: (_ for _ in ()).throw(ValueError("bad terms")),
    )
    with pytest.raises(TaxRegimeError, match="invalid statutory terms"):
        SriLankaStatutoryTaxRegime(base_meta)
    monkeypatch.setattr(
        reg,
        "load_statutory_terms",
        lambda _p: replace(default_terms(), source_sha256="f" * 64),
    )
    with pytest.raises(TaxRegimeError, match="changed while loading"):
        SriLankaStatutoryTaxRegime(base_meta)
    monkeypatch.undo()

    # list_available_tax_regime_ids skips non-yaml & load_tax_regime_metadata pack-level errors
    (tmp_path / "ignore.txt").write_text("x", encoding="utf-8")
    assert "ignore" not in list_available_tax_regime_ids(tmp_path)
    ref_with_cv_sha = load_tax_regime_metadata(
        LK_PACK_PATH, counsel_opinion_sha256="c" * 64
    )
    assert ref_with_cv_sha.counsel_opinion_sha256 == "c" * 64
    bad_wht_pack = _write_custom_pack(
        tmp_path, regime_id="bad_wht", mutate=lambda d: d.update(wht_rates="bad")
    )
    with pytest.raises(TaxRegimeError, match="wht_rates must be a mapping"):
        load_tax_regime_metadata(bad_wht_pack)
    bad_refs_pack = _write_custom_pack(
        tmp_path,
        regime_id="bad_refs",
        mutate=lambda d: d.update(primary_source_refs="bad"),
    )
    with pytest.raises(TaxRegimeError, match="primary_source_refs must be a list"):
        load_tax_regime_metadata(bad_refs_pack)
    bad_ref_item_pack = _write_custom_pack(
        tmp_path,
        regime_id="bad_ref_item",
        mutate=lambda d: d.update(primary_source_refs=["bad"]),
    )
    with pytest.raises(TaxRegimeError, match="primary_source_ref entry"):
        load_tax_regime_metadata(bad_ref_item_pack)

    # tax_regime_input_from_dict negative branches
    base_req: dict[str, Any] = {
        "project_id": "p",
        "taxpayer_entity": "e",
        "currency": "LKR",
        "periods": [],
    }
    extra_cases: list[tuple[dict[str, Any], str]] = [
        ({"periods": ["bad"]}, "period entry must be a mapping"),
        ({"lk_assets": "bad"}, "lk_assets must be a list"),
        ({"lk_assets": ["bad"]}, "lk_assets entry must be a mapping"),
        ({"lk_enhanced_claims": "bad"}, "lk_enhanced_claims must be a list"),
        ({"lk_enhanced_claims": ["bad"]}, "lk_enhanced_claims entry must be a mapping"),
        (
            {
                "lk_enhanced_claims": [
                    {
                        "year": 2026,
                        "eligible_asset_ids": "bad",
                        "investment_usd": "3000001",
                        "eligible_expenditure_lkr": "3000001",
                        "northern": True,
                        "eligibility_reference": "a",
                        "investment_completion_reference": "b",
                        "investment_lkr_per_usd": "1",
                        "investment_conversion_reference": "c",
                        "loss_attribution_reference": "d",
                    }
                ]
            },
            "eligible_asset_ids",
        ),
        (
            {
                "lk_enhanced_claims": [
                    {
                        "year": 2026,
                        "eligible_asset_ids": ["a"],
                        "investment_usd": "3000001",
                        "eligible_expenditure_lkr": "999",
                        "northern": True,
                        "eligibility_reference": "a",
                        "investment_completion_reference": "b",
                        "investment_lkr_per_usd": "1",
                        "investment_conversion_reference": "c",
                        "loss_attribution_reference": "d",
                    }
                ]
            },
            "invalid lk_enhanced_claim",
        ),
        ({"lk_import_invoices": "bad"}, "lk_import_invoices must be a list"),
        ({"lk_import_invoices": ["bad"]}, "lk_import_invoices entry must be a mapping"),
        (
            {
                "lk_import_invoices": [
                    {
                        "event_id": "i1",
                        "project_id": "p",
                        "day": "2026-06-01",
                        "hs_code": "BAD",
                        "origin": "DE",
                        "cif_lkr": "10",
                        "duty_lkr": "0",
                        "cess_lkr": "0",
                        "pal_lkr": "0",
                        "excise_lkr": "0",
                        "surcharge_lkr": "0",
                        "vat_rate": "0",
                        "sscl_rate": "0",
                        "recoverable_vat_fraction": "0",
                        "customs_evidence": "c",
                        "vat_evidence": "v",
                        "ordinary_valuation_no_suspension": True,
                    }
                ]
            },
            "invalid lk_import_invoice",
        ),
        (
            {
                "lk_scope": {
                    "project_id": "p",
                    "taxpayer_id": "e",
                    "jurisdiction": "XX",
                    "source_pack": "s",
                    "applicability_reference": "a",
                    "complete_population_reference": "c",
                    "ordinary_single_business_no_relief": True,
                }
            },
            "invalid lk_scope",
        ),
    ]
    for extra, match in extra_cases:
        with pytest.raises(TaxRegimeError, match=match):
            tax_regime_input_from_dict({**base_req, **extra})


def test_cycle2_native_verifier_symlink_and_boundary_hardening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import finance.tax_regime_registry as reg

    regime = get_tax_regime("lk_ird_2026")
    # N4: 2-year boundary test (2027-03-31 -> AY 2026; 2027-04-01 -> AY 2027)
    inv_mar = _sample_invoice("inv-mar", project_id="ay-bnd", day=date(2027, 3, 31))
    inv_apr = _sample_invoice("inv-apr", project_id="ay-bnd", day=date(2027, 4, 1))
    bnd_input = TaxRegimeInput(
        project_id="ay-bnd",
        taxpayer_entity="SPV-BND",
        currency="LKR",
        periods=(_sample_period(2026, F(1000)), _sample_period(2027, F(1000))),
        lk_assets=(_sample_asset("eq", 3, F(500), 2026),),
        lk_import_invoices=(inv_mar, inv_apr),
    )
    bnd_res = regime.assess_tax_schedule(bnd_input)
    direct_imp = import_ledger(
        _sample_scope("ay-bnd", "SPV-BND"), (inv_mar, inv_apr), default_terms()
    )
    assert (
        bnd_res.annual_rows[0].indirect_tax_non_recoverable
        == direct_imp[0].net_acquisition_cost_lkr - inv_mar.cif_lkr
    )
    assert (
        bnd_res.annual_rows[1].indirect_tax_non_recoverable
        == direct_imp[1].net_acquisition_cost_lkr - inv_apr.cif_lkr
    )

    # C1-D-01 & A2640-01: TaxScheduleResult tuple/type checks
    bad_nat_list: Any = list(bnd_res.lk_native_assessment_rows)
    bad_imp_list: Any = list(bnd_res.lk_native_import_rows)
    with pytest.raises(TaxRegimeError, match="lk_native_assessment_rows"):
        replace(bnd_res, lk_native_assessment_rows=bad_nat_list)
    with pytest.raises(TaxRegimeError, match="lk_native_import_rows"):
        replace(bnd_res, lk_native_import_rows=bad_imp_list)

    base = bnd_res.to_canonical_dict()
    tamper_cases: list[tuple[Any, str]] = [
        (lambda d: d.update(lk_native_assessment_rows=[]), "length disagrees"),
        (
            lambda d: d.update(lk_native_import_rows=[]),
            "requires lk_native_import_rows",
        ),
        (
            lambda d: d["lk_native_import_rows"].append(
                dict(d["lk_native_import_rows"][0])
            ),
            "duplicate import event_id",
        ),
        (
            lambda d: d["lk_native_import_rows"][0].update(
                recoverable_vat_lkr=str(F(d["lk_native_import_rows"][0]["vat_lkr"]) + 1)
            ),
            "exceeds vat_lkr",
        ),
        (
            lambda d: d["lk_native_import_rows"][0].update(gross_cash_lkr="0"),
            "below vat_lkr",
        ),
        (
            lambda d: d["lk_native_import_rows"][0].update(tax_value_lkr="-1"),
            "non-negative",
        ),
        (
            lambda d: d["lk_native_import_rows"][0].update(
                sscl_lkr="100000000",
                gross_cash_lkr=str(
                    F(d["lk_native_import_rows"][0]["gross_cash_lkr"]) + 100000000
                ),
                net_acquisition_cost_lkr=str(
                    F(d["lk_native_import_rows"][0]["net_acquisition_cost_lkr"])
                    + 100000000
                ),
            ),
            "below unrecoverable VAT",
        ),
        (
            lambda d: d["lk_native_assessment_rows"][0]["financial_cost"].update(
                year=2029
            ),
            "financial_cost.year",
        ),
        (
            lambda d: d["lk_native_assessment_rows"][0]["financial_cost"].update(
                current_limit="-1"
            ),
            "non-negative",
        ),
        (
            lambda d: d["lk_native_assessment_rows"][0].update(
                ordinary_tax_basis_remaining="-1"
            ),
            "non-negative",
        ),
        (
            lambda d: d["annual_rows"][0].update(interest_expense="999"),
            "lk_native_assessment_rows disagrees",
        ),
        (
            lambda d: d["annual_rows"][0].update(
                tax_credits_applied="1",
                cash_tax_payable=str(F(d["annual_rows"][0]["gross_cit"]) - 1),
                total_tax_and_levy_cash_outflow=str(
                    F(d["annual_rows"][0]["total_tax_and_levy_cash_outflow"]) - 1
                ),
            )
            or d.update(
                total_tax_credits_applied="1",
                total_cash_tax_payable=str(F(d["total_cash_tax_payable"]) - 1),
                total_tax_and_levy_cash_outflow=str(
                    F(d["total_tax_and_levy_cash_outflow"]) - 1
                ),
            ),
            "lk_native_assessment_rows disagrees",
        ),
        (
            lambda d: d["metadata"].update(engine_kind="other_engine"),
            "non-LK engine_kind",
        ),
    ]
    for mutator, match in tamper_cases:
        copy_d = json.loads(json.dumps(base))
        mutator(copy_d)
        with pytest.raises(TaxRegimeError, match=match):
            verify_tax_schedule_result(_resign(copy_d))

    # Direct AssessmentResult / ImportResult helper checks
    with pytest.raises(TaxRegimeError, match="invalid AssessmentResult"):
        reg._validate_assessment_result("bad")  # type: ignore[arg-type]
    with pytest.raises(TaxRegimeError, match="invalid ImportResult"):
        reg._validate_import_result("bad")  # type: ignore[arg-type]
    bad_nat = bnd_res.lk_native_assessment_rows[0]
    bad_list: Any = []
    bad_short_vintage: Any = ((2026,),)
    bad_short_loss: Any = ((2026, 2032),)
    with pytest.raises(TaxRegimeError, match="closing_vintages must be a tuple"):
        reg._validate_assessment_result(
            replace(
                bad_nat,
                financial_cost=replace(
                    bad_nat.financial_cost, closing_vintages=bad_list
                ),
            )
        )
    with pytest.raises(TaxRegimeError, match=r"\(year, amount\)"):
        reg._validate_assessment_result(
            replace(
                bad_nat,
                financial_cost=replace(
                    bad_nat.financial_cost, closing_vintages=bad_short_vintage
                ),
            )
        )
    with pytest.raises(TaxRegimeError, match="closing_losses must be a tuple"):
        reg._validate_assessment_result(replace(bad_nat, closing_losses=bad_list))
    with pytest.raises(TaxRegimeError, match=r"\(origin, expiry, amount\)"):
        reg._validate_assessment_result(replace(bad_nat, closing_losses=bad_short_loss))

    # A2640-02: symlinked regimes_dir, symlink parent, relative symlink, repo terms symlink chain
    real_dir = tmp_path / "real_regimes"
    real_dir.mkdir()
    pack_in_real = _write_custom_pack(real_dir, regime_id="sym_test_pack")
    sym_regimes = tmp_path / "sym_regimes_link"
    sym_regimes.symlink_to(real_dir)
    with pytest.raises(TaxRegimeError, match="regimes_dir must not be a symlink"):
        load_tax_regime_metadata("sym_test_pack", regimes_dir=sym_regimes)
    with pytest.raises(TaxRegimeError, match="parent must not be a symlink"):
        load_tax_regime_metadata(sym_regimes / "sym_test_pack.yaml")
    real_sub = real_dir / "sub"
    real_sub.mkdir()
    _write_custom_pack(real_sub, regime_id="sub_pack")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(TaxRegimeError, match="must not traverse a symlink"):
        load_tax_regime_metadata(Path("sym_regimes_link/sub/sub_pack.yaml"))
    monkeypatch.undo()
    # Intermediate symlink inside repo root for _resolve_repo_terms_path
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "config").mkdir(parents=True)
    (fake_repo / "config" / "lk_sym").symlink_to(TERMS_PATH.parent)
    monkeypatch.setattr(reg, "_REPO_ROOT", fake_repo)
    with pytest.raises(TaxRegimeError, match="must not traverse a symlink"):
        reg._resolve_repo_terms_path("config/lk_sym/terms.yaml")
    monkeypatch.undo()
    # Mismatched pack.counsel_opinion_sha256 on as_recorded_reference pack
    cv_ref_pack = _write_custom_pack(
        tmp_path,
        regime_id="ref_cv_sha",
        mutate=lambda d: d.update(counsel_opinion_sha256="a" * 64),
    )
    with pytest.raises(TaxRegimeError, match="disagrees with supplied"):
        load_tax_regime_metadata(cv_ref_pack, counsel_opinion_sha256="b" * 64)
    assert pack_in_real.is_file()

    # C1-D-02 & A2640-03(ii): tax_sensitivity base_value & tax_regime_id guards
    monkeypatch.setattr(tax_sens, "build_one_way_sensitivity_suite", lambda **kw: kw)
    with pytest.raises(ValueError, match="non-empty lowercase regime slug"):
        tax_sens.run_tax_one_way(
            base_config={},
            parameter=ParameterRangeConfig(
                variable_name="tax.corporate_tax_rate",
                base_value=0.30,
                low_pct=-10.0,
                high_pct=10.0,
                points=3,
                label="cit",
            ),
            cfg=tax_sens.TaxSensitivityConfig(tax_regime_id=Path("lk_ird_2026")),  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="disagrees with tax_regime_id"):
        tax_sens.run_tax_one_way(
            base_config={},
            parameter=ParameterRangeConfig(
                variable_name="tax.corporate_tax_rate",
                base_value=0.15,
                low_pct=-10.0,
                high_pct=10.0,
                points=3,
                label="cit",
            ),
            cfg=tax_sens.TaxSensitivityConfig(tax_regime_id="lk_ird_2026"),
        )
    from types import SimpleNamespace

    bool_param: Any = SimpleNamespace(
        variable_name="tax.corporate_tax_rate",
        base_value=True,
    )
    with pytest.raises(ValueError, match="finite non-boolean"):
        tax_sens.run_tax_one_way(
            base_config={},
            parameter=bool_param,
            cfg=tax_sens.TaxSensitivityConfig(tax_regime_id="lk_ird_2026"),
        )

    # A2640-03(i): unknown CLI config key rejected
    with pytest.raises(TaxRegimeError, match="unknown CLI config keys"):
        run_tax_regime_cli(OmegaConf.create({"list_only": True, "rogue": 1}))
