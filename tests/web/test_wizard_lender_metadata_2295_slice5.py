"""Tests for #2295 slice 5 / #788 web wizard help text and evidence-tier selectors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from app.web.wizard_lender_metadata import (
    DEFAULT_CATALOG_PATH,
    DEFAULT_TAXONOMY_PATH,
    SOURCE_FIELD_PREFIX,
    TIER_FIELD_PREFIX,
    WizardEvidenceTierSelection,
    WizardLenderFieldMeta,
    WizardLenderMetadataCatalog,
    load_evidence_register_tiers,
    load_wizard_lender_metadata,
    parse_wizard_evidence_tiers,
    split_wizard_evidence_form,
)

# #2041: deferred web-publication qualification; no default suite deselection.
pytestmark = pytest.mark.web_publication

_SECRET = "wizard-evidence-test-signing-secret-0123456789"
_USERNAME = "analyst"
_PASSWORD = "pw-evidence-test"


def _valid_field(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "field_id": "dsra_funding_form",
        "term_ref": "T1/T2",
        "label": "DSRA funding form",
        "help_text": "Plain-language reserve funding description.",
        "synthetic_example": "Synthetic / illustrative (non-bankable): cash_funded.",
        "default_evidence_tier": "assumption",
        "allowed_evidence_tiers": ["contracted", "assumption", "placeholder"],
    }
    data.update(overrides)
    return data


def _base_form(**overrides: Any) -> dict[str, str]:
    form: dict[str, str] = {
        "scenario_variant": "lendercase",
        "site_name": "Example Site",
        "capacity_mw": "100.0",
        "capacity_factor": "0.35",
        "project_life_years": "25",
        "ppa_price_lkr_per_kwh": "22",
        "ppa_term_years": "20",
        "capex_total_usd": "100000000",
        "opex_annual_usd": "3000000",
        "fx_start_lkr_per_usd": "320.0",
    }
    form.update(overrides)
    return form


def test_catalog_loads_and_aligns_with_evidence_register() -> None:
    taxonomy_tiers = load_evidence_register_tiers(DEFAULT_TAXONOMY_PATH)
    catalog = load_wizard_lender_metadata(
        DEFAULT_CATALOG_PATH, taxonomy_path=DEFAULT_TAXONOMY_PATH
    )
    assert catalog.schema_id == "dutchbay.wizard_lender_metadata.v1"
    assert catalog.authenticated_lender_commitment is False
    assert catalog.auto_promoted_to_transaction is False
    assert catalog.taxonomy_tiers == taxonomy_tiers

    field_ids = set(catalog.field_map())
    assert {
        "dsra_funding_form",
        "dsra_target_months",
        "dsra_lc_fee_rate",
        "mmra_events",
        "lockup_tests",
        "lockup_cure_periods",
        "tranche_currency",
        "dated_schedule",
    } == field_ids
    for meta in catalog.fields:
        assert meta.default_evidence_tier == "assumption"
        assert set(meta.allowed_evidence_tiers).issubset(set(taxonomy_tiers))
        assert "synthetic" in meta.synthetic_example.lower()
        assert "non-bankable" in meta.synthetic_example.lower()


def test_yaml_loader_refuses_symlink_oversize_duplicate_and_bad_shapes(
    tmp_path: Path,
) -> None:
    real_yaml = tmp_path / "real.yaml"
    real_yaml.write_text(
        DEFAULT_CATALOG_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    link_yaml = tmp_path / "link.yaml"
    link_yaml.symlink_to(real_yaml)
    with pytest.raises(ValueError, match="symlink"):
        load_wizard_lender_metadata(link_yaml)

    with pytest.raises(ValueError, match="regular file"):
        load_wizard_lender_metadata(tmp_path / "missing.yaml")

    huge_yaml = tmp_path / "huge.yaml"
    huge_yaml.write_text("a: " + ("x" * 131_200), encoding="utf-8")
    with pytest.raises(ValueError, match="byte limit"):
        load_wizard_lender_metadata(huge_yaml)

    bad_utf8 = tmp_path / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="valid UTF-8"):
        load_wizard_lender_metadata(bad_utf8)

    bad_yaml = tmp_path / "bad_yaml.yaml"
    bad_yaml.write_text("fields: [unclosed", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid YAML"):
        load_wizard_lender_metadata(bad_yaml)

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        "schema_id: dutchbay.wizard_lender_metadata.v1\n"
        "schema_id: dutchbay.wizard_lender_metadata.v1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate key"):
        load_wizard_lender_metadata(dup_yaml)

    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML mapping"):
        load_wizard_lender_metadata(list_yaml)

    bad_tax = tmp_path / "bad_tax.yaml"
    bad_tax.write_text("evidence_tiers: []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty evidence_tiers"):
        load_evidence_register_tiers(bad_tax)

    dup_tax = tmp_path / "dup_tax.yaml"
    dup_tax.write_text("evidence_tiers:\n  - assumption\n  - assumption\n")
    with pytest.raises(ValueError, match="duplicate evidence_tiers"):
        load_evidence_register_tiers(dup_tax)

    # Tier outside config/evidence_register.yaml rejected.
    bad_cat = tmp_path / "bad_cat.yaml"
    payload = yaml.safe_load(DEFAULT_CATALOG_PATH.read_text(encoding="utf-8"))
    payload["fields"][0]["allowed_evidence_tiers"].append("rumor")
    bad_cat.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="absent from config/evidence_register.yaml"):
        load_wizard_lender_metadata(bad_cat)


def test_models_enforce_immutability_and_strict_invariants() -> None:
    meta = WizardLenderFieldMeta.model_validate(_valid_field())
    with pytest.raises(ValidationError):
        meta.label = "changed"  # type: ignore[misc]

    with pytest.raises(ValidationError, match="field_id"):
        WizardLenderFieldMeta.model_validate(_valid_field(field_id="Bad-ID"))
    with pytest.raises(ValidationError, match="non-empty"):
        WizardLenderFieldMeta.model_validate(_valid_field(help_text="   "))
    with pytest.raises(ValidationError, match="string"):
        WizardLenderFieldMeta.model_validate(_valid_field(label=42))
    with pytest.raises(ValidationError, match="characters"):
        WizardLenderFieldMeta.model_validate(_valid_field(label="x" * 2001))
    with pytest.raises(ValidationError, match="list or tuple"):
        WizardLenderFieldMeta.model_validate(
            _valid_field(allowed_evidence_tiers="assumption")
        )
    with pytest.raises(ValidationError, match="non-empty"):
        WizardLenderFieldMeta.model_validate(_valid_field(allowed_evidence_tiers=[]))
    with pytest.raises(ValidationError, match="duplicates"):
        WizardLenderFieldMeta.model_validate(
            _valid_field(allowed_evidence_tiers=["assumption", "assumption"])
        )
    with pytest.raises(ValidationError, match="must be 'assumption'"):
        WizardLenderFieldMeta.model_validate(
            _valid_field(default_evidence_tier="contracted")
        )
    with pytest.raises(ValidationError, match="must be in allowed_evidence_tiers"):
        WizardLenderFieldMeta.model_validate(
            _valid_field(allowed_evidence_tiers=["contracted"])
        )
    with pytest.raises(ValidationError, match="non-bankable"):
        WizardLenderFieldMeta.model_validate(
            _valid_field(synthetic_example="Example only")
        )

    sel = WizardEvidenceTierSelection(
        field_id="dsra_funding_form",
        evidence_tier="contracted",
        source_citation="Signed Facility Agreement §4.2",
    )
    assert sel.authenticated_lender_commitment is False
    assert sel.auto_promoted_to_transaction is False
    with pytest.raises(ValidationError):
        sel.authenticated_lender_commitment = True  # type: ignore[misc]
    with pytest.raises(ValidationError, match="strictly False"):
        WizardEvidenceTierSelection.model_validate(
            {
                "field_id": "dsra_funding_form",
                "evidence_tier": "assumption",
                "authenticated_lender_commitment": True,
            }
        )
    with pytest.raises(ValidationError, match="strictly False"):
        WizardEvidenceTierSelection.model_validate(
            {
                "field_id": "dsra_funding_form",
                "evidence_tier": "assumption",
                "auto_promoted_to_transaction": True,
            }
        )
    with pytest.raises(ValidationError, match="invalid field_id"):
        WizardEvidenceTierSelection.model_validate(
            {"field_id": "BAD", "evidence_tier": "assumption"}
        )
    with pytest.raises(ValidationError, match="requires a non-empty"):
        WizardEvidenceTierSelection.model_validate(
            {"field_id": "dsra_funding_form", "evidence_tier": "contracted"}
        )

    with pytest.raises(ValidationError, match="must define fields"):
        WizardLenderMetadataCatalog(
            non_reliance_notice="notice", fields=(), taxonomy_tiers=("assumption",)
        )
    with pytest.raises(ValidationError, match="taxonomy_tiers must be non-empty"):
        WizardLenderMetadataCatalog(
            non_reliance_notice="notice", fields=(meta,), taxonomy_tiers=()
        )
    with pytest.raises(ValidationError, match="duplicate wizard field_id"):
        WizardLenderMetadataCatalog(
            non_reliance_notice="notice",
            fields=(meta, meta),
            taxonomy_tiers=("contracted", "assumption", "placeholder"),
        )


def test_split_and_parse_evidence_tier_form_inputs() -> None:
    catalog = load_wizard_lender_metadata()
    raw = {
        "site_name": "Example Site",
        f"{TIER_FIELD_PREFIX}dsra_funding_form": "contracted",
        f"{SOURCE_FIELD_PREFIX}dsra_funding_form": "Term sheet ref TS-01",
    }
    model_fields, evidence_fields = split_wizard_evidence_form(raw)
    assert model_fields == {"site_name": "Example Site"}
    parsed = parse_wizard_evidence_tiers(evidence_fields, catalog)
    assert parsed["dsra_funding_form"].evidence_tier == "contracted"
    assert parsed["dsra_funding_form"].source_citation == "Term sheet ref TS-01"
    assert parsed["dsra_funding_form"].authenticated_lender_commitment is False
    assert parsed["dsra_funding_form"].auto_promoted_to_transaction is False
    assert parsed["dated_schedule"].evidence_tier == "assumption"
    assert parsed["dated_schedule"].source_citation is None

    # Omitted fields default to assumption.
    defaulted = parse_wizard_evidence_tiers({}, catalog)
    assert all(sel.evidence_tier == "assumption" for sel in defaulted.values())

    with pytest.raises(ValueError, match="mapping"):
        parse_wizard_evidence_tiers("bad", catalog)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="WizardLenderMetadataCatalog"):
        parse_wizard_evidence_tiers({}, {})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unknown evidence tier field"):
        parse_wizard_evidence_tiers(
            {f"{TIER_FIELD_PREFIX}no_such": "assumption"}, catalog
        )
    with pytest.raises(ValueError, match="Unknown evidence source field"):
        parse_wizard_evidence_tiers({f"{SOURCE_FIELD_PREFIX}no_such": "ref"}, catalog)
    with pytest.raises(ValueError, match="invalid evidence tier"):
        parse_wizard_evidence_tiers(
            {f"{TIER_FIELD_PREFIX}dsra_funding_form": "rumor"}, catalog
        )
    with pytest.raises(ValueError, match="requires a non-empty"):
        parse_wizard_evidence_tiers(
            {f"{TIER_FIELD_PREFIX}dsra_funding_form": "vendor_quote"}, catalog
        )


def test_http_wizard_get_and_post_evidence_tiers_and_xss_escaping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    import app.api.main as api_main
    from app.api.auth import hash_password
    from app.api.surface import CaseSurface, KpiCard

    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv("DUTCHBAY_API_USERS", f"{_USERNAME}:{hash_password(_PASSWORD)}")

    def _stub_surface(inputs: Any) -> CaseSurface:
        return CaseSurface(
            status="success",
            scenario_variant=inputs.scenario_variant,
            site_name=inputs.site_name,
            report_grade="B",
            generated_at="2026-12-22T00:00:00+00:00",
            kpi_cards=[
                KpiCard(key="min_dscr", label="Min DSCR", value=1.30, display="1.30x")
            ],
        )

    monkeypatch.setattr(api_main, "build_case_surface", _stub_surface)
    client = TestClient(api_main.app)
    login = client.post(
        "/login",
        data={"username": _USERNAME, "password": _PASSWORD},
        follow_redirects=False,
    )
    assert login.status_code == 303

    # GET /wizard renders collapsible help panel, synthetic examples, assumption default.
    page = client.get("/wizard", params={"scenario_variant": "lendercase"})
    assert page.status_code == 200
    assert "Lender Term Evidence &amp; Help (#2295)" in page.text
    assert page.text.count('class="lender-evidence-panel"') == 1
    assert "Synthetic / illustrative (non-bankable)" in page.text
    assert 'name="evidence_tier__dsra_funding_form"' in page.text
    assert 'name="evidence_source__dsra_funding_form"' in page.text
    assert '<option value="assumption" selected>assumption</option>' in page.text

    # Backward-compatible POST /wizard/run omitting all evidence_tier__* fields.
    ok_default = client.post("/wizard/run", data=_base_form())
    assert ok_default.status_code == 200
    assert "Declared lender-term evidence tiers (#2295)" in ok_default.text
    assert "authenticated_lender_commitment=False" in ok_default.text
    assert "assumption" in ok_default.text

    # Valid non-assumption tier + XSS citation payload is HTML-escaped.
    xss_citation = '<script>alert("xss")</script> Ref-TS-1'
    ok_cited = client.post(
        "/wizard/run",
        data=_base_form(
            **{
                f"{TIER_FIELD_PREFIX}dsra_funding_form": "contracted",
                f"{SOURCE_FIELD_PREFIX}dsra_funding_form": xss_citation,
            }
        ),
    )
    assert ok_cited.status_code == 200
    assert "<script>" not in ok_cited.text
    assert "&lt;script&gt;alert(&#34;xss&#34;)&lt;/script&gt;" in ok_cited.text
    assert "contracted" in ok_cited.text

    # Invalid tier -> HTTP 422 error fragment (never 500).
    bad_tier = client.post(
        "/wizard/run",
        data=_base_form(**{f"{TIER_FIELD_PREFIX}dsra_funding_form": "bogus"}),
    )
    assert bad_tier.status_code == 422
    assert "invalid evidence tier" in bad_tier.text

    # Non-assumption tier missing citation -> HTTP 422 error fragment (never 500).
    missing_cite = client.post(
        "/wizard/run",
        data=_base_form(**{f"{TIER_FIELD_PREFIX}dsra_funding_form": "contracted"}),
    )
    assert missing_cite.status_code == 422
    assert "requires a non-empty" in missing_cite.text
