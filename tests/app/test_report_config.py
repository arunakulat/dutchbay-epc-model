"""Tests for the report presentation config loader (CCCDIR surface)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.reports.report_config import (
    DEFAULT_CONFIG_PATH,
    Covenants,
    ReportConfig,
    load_report_config,
)


def test_default_config_loads_and_validates() -> None:
    cfg = load_report_config()
    assert isinstance(cfg, ReportConfig)
    assert cfg.report.title
    assert cfg.report.organization
    # Covenant thresholds are the documented lender defaults.
    assert cfg.covenants.min_dscr_floor == pytest.approx(1.20)
    assert cfg.covenants.min_dscr_target == pytest.approx(1.30)
    assert cfg.covenants.max_balloon_pct == pytest.approx(0.40)


def test_default_path_points_at_committed_yaml() -> None:
    assert DEFAULT_CONFIG_PATH.name == "report_defaults.yaml"
    assert DEFAULT_CONFIG_PATH.exists()


def test_kpi_table_has_core_indicators() -> None:
    cfg = load_report_config()
    keys = {row.key for row in cfg.kpi_table}
    assert {"project_irr", "equity_irr", "min_dscr", "discount_rate_used"} <= keys
    # Every spec carries a renderable kind.
    assert all(row.kind in {"pct", "multiple", "usd"} for row in cfg.kpi_table)


def test_risk_register_loads_with_valid_severities() -> None:
    cfg = load_report_config()
    assert cfg.risk_register, "the committed default seeds a risk register"
    for item in cfg.risk_register:
        assert item.category and item.risk and item.mitigation
        assert item.severity in {"low", "medium", "high"}
    # The flat-LKR/FX erosion risk is the project's headline (high) risk.
    fx = next(r for r in cfg.risk_register if "FX" in r.category)
    assert fx.severity == "high"
    assert fx.methodology_key == "fx_path"
    assert "IMF projections" not in fx.mitigation


def test_risk_register_climate_category_optional_and_validated(tmp_path: Path) -> None:
    """A valid TCFD climate_risk_category loads; an absent one stays None (extra=forbid ok)."""
    good = tmp_path / "good.yaml"
    good.write_text(
        textwrap.dedent("""
            report:
              title: t
              subtitle: s
              organization: o
              version: "1.0"
              confidentiality: c
              disclaimer: d
            covenants:
              min_dscr_floor: 1.2
              min_dscr_target: 1.3
              max_balloon_pct: 0.4
            kpi_table: []
            risk_register:
              - {category: c1, risk: r, mitigation: m, severity: high,
                 climate_risk_category: physical}
              - {category: c2, risk: r, mitigation: m, severity: medium,
                 climate_risk_category: transition}
              - {category: c3, risk: r, mitigation: m, severity: low}
            """),
        encoding="utf-8",
    )
    cfg = load_report_config(good)
    assert cfg.risk_register[0].climate_risk_category == "physical"
    assert cfg.risk_register[1].climate_risk_category == "transition"
    # Absent tag -> None (untagged), and the field is not required.
    assert cfg.risk_register[2].climate_risk_category is None


def test_risk_register_rejects_unknown_climate_category(tmp_path: Path) -> None:
    bad = tmp_path / "bad_climate.yaml"
    bad.write_text(
        textwrap.dedent("""
            report:
              title: t
              subtitle: s
              organization: o
              version: "1.0"
              confidentiality: c
              disclaimer: d
            covenants:
              min_dscr_floor: 1.2
              min_dscr_target: 1.3
              max_balloon_pct: 0.4
            kpi_table: []
            risk_register:
              - {category: c, risk: r, mitigation: m, severity: high,
                 climate_risk_category: cyber}
            """),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):  # not in the ClimateRiskCategory Literal
        load_report_config(bad)


def test_default_risk_register_carries_tcfd_tags() -> None:
    """The committed default seeds both a physical and a transition TCFD tag (EP4/CCRA)."""
    cfg = load_report_config()
    tags = {r.climate_risk_category for r in cfg.risk_register}
    assert "physical" in tags and "transition" in tags
    # Untagged rows are allowed (None) and coexist with tagged ones.
    assert None in tags


def test_risk_register_rejects_bad_severity(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        textwrap.dedent("""
            report:
              title: t
              subtitle: s
              organization: o
              version: "1.0"
              confidentiality: c
              disclaimer: d
            covenants:
              min_dscr_floor: 1.2
              min_dscr_target: 1.3
              max_balloon_pct: 0.4
            kpi_table: []
            risk_register:
              - {category: c, risk: r, mitigation: m, severity: catastrophic}
            """),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):  # severity not in the RiskSeverity Literal
        load_report_config(bad)


def test_risk_register_is_optional(tmp_path: Path) -> None:
    minimal = tmp_path / "minimal.yaml"
    minimal.write_text(
        textwrap.dedent("""
            report:
              title: t
              subtitle: s
              organization: o
              version: "1.0"
              confidentiality: c
              disclaimer: d
            covenants:
              min_dscr_floor: 1.2
              min_dscr_target: 1.3
              max_balloon_pct: 0.4
            kpi_table: []
            """),
        encoding="utf-8",
    )
    cfg = load_report_config(minimal)  # no risk_register key -> defaults to empty
    assert cfg.risk_register == []


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        textwrap.dedent("""
            report:
              title: t
              subtitle: s
              organization: o
              version: "1.0"
              confidentiality: c
              disclaimer: d
            covenants:
              min_dscr_floor: 1.2
              min_dscr_target: 1.3
              max_balloon_pct: 0.4
            kpi_table: []
            surprise: 1
            """),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):  # pydantic ValidationError (extra=forbid)
        load_report_config(bad)


@pytest.mark.parametrize(
    "field", ["min_dscr_floor", "min_dscr_target", "max_balloon_pct"]
)
@pytest.mark.parametrize(
    "bad", [False, True, float("nan"), float("inf"), -float("inf"), "1.2"]
)
def test_covenant_threshold_rejects_nonfinite_or_coerced_input(
    field: str, bad: object, tmp_path: Path
) -> None:
    """Both public model and YAML ingress must reject invalid threshold values."""
    payload = load_report_config().model_dump(mode="python")
    payload["covenants"][field] = bad
    with pytest.raises(ValidationError) as model_error:
        Covenants.model_validate(payload["covenants"])
    assert any(error["loc"] == (field,) for error in model_error.value.errors())

    path = tmp_path / "invalid-covenant.yaml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ValidationError) as yaml_error:
        load_report_config(path)
    assert any(
        error["loc"] == ("covenants", field) for error in yaml_error.value.errors()
    )


@pytest.mark.parametrize(
    "field", ["min_dscr_floor", "min_dscr_target", "max_balloon_pct"]
)
@pytest.mark.parametrize("value", [1, 0.4])
def test_covenant_threshold_preserves_finite_numeric_input(
    field: str, value: float, tmp_path: Path
) -> None:
    """No new range policy; preserve explicit valid integer and float inputs."""
    payload = load_report_config().model_dump(mode="python")
    payload["covenants"][field] = value
    path = tmp_path / "valid-covenant.yaml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    assert getattr(load_report_config(path).covenants, field) == value
    assert getattr(Covenants.model_validate(payload["covenants"]), field) == value
