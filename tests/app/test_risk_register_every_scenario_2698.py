"""The report's risk register follows the scenario, for every scenario (#2698 item 3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.report_config import RiskRegisterWording, load_report_config
from app.reports.risk_register import resolve_risk_register, risk_facts

ROOT = Path(__file__).resolve().parents[2]
FIXED = "fixed in nominal LKR with no escalation or FX indexation"
INDEXED = {
    "blue_whale_hybrid_lot5b_2026",
    "blue_whale_solar_bess_lot5b_2026",
    "blue_whale_wind_10mw_2032",
    "blue_whale_wind_lot5b_2026",
    "dutchbay_consolidated_130mw_2032",
    "dutchbay_spv_blue_whale_basis_2026",
    "dutchbay_spv_t15_10mw_2032",
}


def _scenarios() -> list[tuple[str, dict[str, Any]]]:
    """Every committed scenario file that holds one mapping with a tariff."""
    found = []
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        documents = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
        if (
            len(documents) == 1
            and isinstance(documents[0], dict)
            and isinstance(documents[0].get("tariff"), dict)
        ):
            found.append((path.stem, documents[0]))
    return found


def _resolve(config: Any, debt: Any = None, **kwargs: Any) -> Any:
    cfg = load_report_config()
    return resolve_risk_register(
        cfg.risk_register, cfg.risk_register_wording, config, debt, **kwargs
    )


def _row(register: Any, category: str) -> Any:
    return next(item for item in register.items if item.category == category)


def _debt(balloon: float = 0.1, **principal: float) -> dict[str, Any]:
    return {"principal_by_tranche": principal, "balloon_pct": balloon}


def test_the_scan_reads_the_committed_scenarios() -> None:
    names = {name for name, _ in _scenarios()}
    assert INDEXED < names
    assert len(names) > 30


@pytest.mark.parametrize(
    "name, config", _scenarios(), ids=[name for name, _ in _scenarios()]
)
def test_the_tariff_statement_matches_every_scenario(
    name: str, config: dict[str, Any]
) -> None:
    register = _resolve(config, _debt(usd=1.0))
    text = _row(register, "Revenue / FX").risk
    assert "{" not in text
    fixed = FIXED.replace("LKR", (config.get("fx") or {}).get("quote_currency", "LKR"))
    if name in INDEXED:
        share = (
            100
            * config["tariff"]["om_indexation"]["escalable_om_lkr_per_kwh"]
            / config["tariff"]["lkr_per_kwh"]
        )
        assert f"({share:.1f}% of the base tariff) is indexed" in text
        assert fixed not in text
    elif risk_facts(config).payment == "fixed":
        assert fixed in text
    else:
        assert fixed not in text


def test_a_battery_paid_for_capacity_has_no_resource_risk() -> None:
    config = dict(_scenarios())["ceb_bess_10mw_capacity_charge"]
    register = _resolve(config, _debt(balloon=0.0, usd=1.0))
    assert "storage plant is paid at rates" in _row(register, "Revenue / FX").risk
    assert "Resource" not in {item.category for item in register.items}
    reasons = {row.category: row.reason for row in register.not_applicable}
    assert set(reasons) == {"Resource", "Refinancing"}
    assert "paid for its available capacity" in reasons["Resource"]


def test_a_battery_that_sells_energy_keeps_the_resource_risk() -> None:
    """This one is charged from solar panels that its scenario does not model."""
    config = dict(_scenarios())["ceb_solar_bess_nightpeak_10mw"]
    assert risk_facts(config).plant == "energy_storage"
    register = _resolve(config, _debt(usd=1.0))
    assert _row(register, "Resource") and not register.not_applicable
    assert "storage plant is paid at rates" in _row(register, "Revenue / FX").risk


@pytest.mark.parametrize(
    "principal, phrase",
    [
        (
            {"usd": 5.0, "lkr": 5.0},
            "while debt and sponsor returns are measured in USD",
        ),
        (
            {"dfi": 5.0, "usd": 0.0},
            "while debt and sponsor returns are measured in USD",
        ),
        ({"lkr": 5.0, "usd": 0.0, "dfi": 0.0}, "(the debt is in LKR)"),
        ({"lkr": 0.0, "usd": 0.0}, "(the run carries no debt)"),
        ({}, "while sponsor returns are measured in USD —"),
        ({"usd": float("nan")}, "while sponsor returns are measured in USD —"),
    ],
)
def test_the_debt_statement_follows_the_run(
    principal: dict[str, float], phrase: str
) -> None:
    config = dict(_scenarios())["dutchbay_lendercase_2025Q4"]
    risk = _row(_resolve(config, _debt(**principal)), "Revenue / FX").risk
    assert phrase in risk


@pytest.mark.parametrize(
    "remaining, balloon", [(1e-9, "no"), (0.9, "no"), (2.0, "yes")]
)
def test_a_rounding_remainder_is_not_a_balloon(remaining: float, balloon: str) -> None:
    config = dict(_scenarios())["dutchbay_lendercase_2025Q4"]
    debt = {**_debt(balloon=1e-15, usd=1.0), "balloon_remaining": remaining}
    assert risk_facts(config, debt).balloon == balloon


def test_a_run_without_debt_or_balloon_has_no_refinancing_row() -> None:
    config = dict(_scenarios())["dutchbay_lendercase_2025Q4"]
    kept = _resolve(config, _debt(balloon=0.17, usd=1.0))
    assert _row(kept, "Refinancing") and not kept.not_applicable
    for debt in (_debt(balloon=0.0, lkr=1.0), _debt(balloon=0.1, lkr=0.0)):
        register = _resolve(config, debt)
        assert [r.category for r in register.not_applicable] == ["Refinancing"]


@pytest.mark.parametrize("config", [None, {"tariff": {"lkr_per_kwh": 20.3}}])
def test_an_unconfirmed_run_states_no_project_fact(config: Any) -> None:
    register = _resolve(config, _debt(balloon=0.0, usd=1.0), confirmed=False)
    text = _row(register, "Revenue / FX").risk
    assert "does not confirm how the tariff is indexed" in text
    assert FIXED not in text and "debt" not in text
    assert register.not_applicable == ()
    assert "not confirmed" in str(register.note)


OWN = {
    "category": "Site access",
    "risk": "The only road floods in the monsoon.",
    "mitigation": "Deliveries are planned for the dry season.",
    "severity": "medium",
}


def test_a_scenario_can_declare_its_own_register() -> None:
    for name in ("blue_whale_wind_lot5b_2026", "dutchbay_lendercase_2025Q4"):
        config = {**dict(_scenarios())[name], "risk_register": [OWN]}
        register = _resolve(config, _debt(usd=1.0))
        assert [item.category for item in register.items] == ["Site access"]
        assert register.note == "Register declared by this scenario."


@pytest.mark.parametrize("own", [[], "none", {"risk": "x"}, [{**OWN, "severity": "?"}]])
def test_a_malformed_own_register_is_refused(own: Any) -> None:
    config = {**dict(_scenarios())["dutchbay_lendercase_2025Q4"], "risk_register": own}
    with pytest.raises(ValueError):
        _resolve(config)


def test_every_answer_needs_its_own_wording() -> None:
    wording = load_report_config().risk_register_wording
    assert wording is not None
    raw = wording.model_dump()
    del raw["phrases"]["payment"]["om_indexed"]
    with pytest.raises(ValidationError, match="payment needs exactly"):
        RiskRegisterWording.model_validate(raw)


@pytest.mark.parametrize(
    "name, expected, not_applicable",
    [
        (
            "dutchbay_lendercase_2025Q4",
            "The PPA tariff is fixed in nominal LKR with no escalation or FX indexation, "
            "while debt and sponsor returns are measured in USD — LKR depreciation erodes "
            "the hard- currency value of every future unit of revenue.",
            [],
        ),
        (
            "blue_whale_wind_lot5b_2026",
            "The PPA tariff is paid in LKR and only its O&M component (19.2% of the base "
            "tariff) is indexed, to local inflation and the LKR/USD exchange rate; the "
            "rest is fixed for the term, while sponsor returns are measured in USD (the "
            "debt is in LKR) — the base scenario holds the exchange rate flat, though "
            "unhedged USD obligations or sponsor returns remain exposed to FX-depreciation "
            "sensitivity if the LKR weakens.",
            ["Refinancing"],
        ),
    ],
)
def test_the_printed_report_carries_it(
    name: str, expected: str, not_applicable: list[str]
) -> None:
    from app.reports.renderer import render_report_html
    from app.reports.report_model import build_report_context
    from tests.app.test_report_model import GENERATED_AT, _case

    config = evaluated_scenario_config(
        load_scenario_config(str(ROOT / "scenarios" / f"{name}.yaml"))
    )
    run = run_v14_pipeline(config=config)
    kpis = {
        key: value
        for key, value in run["kpis"].items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }
    context = build_report_context(
        _case(kpis, run_manifest={"config_sha256": config_sha256(config)}),
        generated_at=GENERATED_AT,
        scenario_config=config,
        debt_result=run["debt_result"],
    )
    risk = next(r.risk for r in context.risk_register if r.category == "Revenue / FX")
    assert " ".join(risk.split()) == expected
    listed = [row.topic for row in context.risk_register_not_applicable]
    assert listed == not_applicable
    html = render_report_html(context)
    assert "This scenario declares no project-specific risk register" in html
    assert ("Risks that do not apply to this scenario" in html) is bool(not_applicable)
