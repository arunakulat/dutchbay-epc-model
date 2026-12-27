"""Feasibility annexures run on the real modules and a real evaluation (#2541)."""

from __future__ import annotations

import copy
import html
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf
from pydantic import ValidationError

import app.reports.feasibility_annexures_emit as fae
import run_full_pipeline_v14 as rfp
from analytics.emit_selection import STATUS_NOT_RUN, STATUS_RUN, plan_emitters
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.scenario_loader import load_scenario_config
from app.reports.feasibility_annexure_inputs import (
    NO_INPUT_LABEL,
    PLACEHOLDER_QUOTE_LABEL,
    SCENARIO_INPUTS_KEY,
)
from app.reports.feasibility_annexures_emit import (
    ANNEXURE_REGISTRY,
    AnnexureResultRecord,
    FeasibilityAnnexuresError,
    annexure_files_dir,
    emit_feasibility_annexures_from_pipeline,
    list_registered_annexures,
    verify_feasibility_annexures_bundle,
    verify_feasibility_annexures_on_disk,
)

REPO = Path(__file__).resolve().parents[2]
SCENARIO = REPO / "scenarios/dutchbay_lendercase_2025Q4.yaml"
FIXTURES = REPO / "tests/fixtures/feasibility_annexures"
PDF_ANNEXURES = ("trade_finance_annexure", "trade_finance_extended_emit")
FAST = "trade_finance_core"

Run = tuple[dict[str, Any], dict[str, Any]]


def _evaluate(config: dict[str, Any]) -> Run:
    return evaluate_with_overrides(raw_config=config, return_full_result=True), config


@pytest.fixture(scope="module")
def synthetic_inputs() -> dict[str, Any]:
    loaded = yaml.safe_load((FIXTURES / "scenario_inputs.yaml").read_text("utf-8"))
    return dict(loaded[SCENARIO_INPUTS_KEY])


@pytest.fixture(scope="module")
def lender_run(synthetic_inputs: dict[str, Any]) -> Run:
    config = load_scenario_config(SCENARIO)
    config[SCENARIO_INPUTS_KEY] = synthetic_inputs
    return _evaluate(config)


def _emit(run: Run, out: Path, *selected: str, **kwargs: Any) -> Any:
    result, config = run
    copied = Path(kwargs.get("input_root", REPO)) / "scenario.yaml"
    kwargs.setdefault("scenario_file", copied if copied.is_file() else SCENARIO)
    return emit_feasibility_annexures_from_pipeline(
        result, config, out, selected_annexures=selected, **kwargs
    )[1]


def _with_inputs(run: Run, annexure_id: str, **changes: Any) -> Run:
    """Return the run with one annexure's inputs changed and its digest re-bound."""
    from analytics.run_manifest import config_sha256

    result, config = dict(run[0]), copy.deepcopy(run[1])
    config[SCENARIO_INPUTS_KEY][annexure_id]["inputs"].update(changes)
    result["run_manifest"] = {"config_sha256": config_sha256(config)}
    return result, config


def _payload(bundle_path: Path, annexure_id: str) -> dict[str, Any]:
    path = annexure_files_dir(bundle_path) / annexure_id / "annexure.json"
    return dict(json.loads(path.read_text("utf-8")))


def test_registry_and_default_off() -> None:
    entries = list_registered_annexures()
    assert len(entries) == len(ANNEXURE_REGISTRY) == 15
    assert set(fae._HANDLERS) == set(ANNEXURE_REGISTRY)
    off = plan_emitters({"emit_all": True}, {})["emit_feasibility_annexures"]
    assert (off.status, off.run) == (STATUS_NOT_RUN, False)
    on = plan_emitters(
        {"emit_all": True, "feasibility_annexures": {"enabled": True}}, {}
    )
    assert on["emit_feasibility_annexures"].status == STATUS_RUN


def test_annexure_inputs_do_not_move_any_kpi(lender_run: Run) -> None:
    plain, _config = _evaluate(load_scenario_config(SCENARIO))
    assert plain["kpis"] == lender_run[0]["kpis"]


def test_results_are_written_in_full_and_match_independent_figures(
    lender_run: Run, tmp_path: Path
) -> None:
    before = copy.deepcopy(lender_run[0])
    out = tmp_path / "bundle.json"
    selected = [
        aid
        for aid in lender_run[1][SCENARIO_INPUTS_KEY]
        if aid not in PDF_ANNEXURES and aid != "held_equity_returns"
    ] + ["trade_finance_extended", "trade_finance_evidence_guard"]
    bundle = _emit(lender_run, out, *selected)
    assert lender_run[0] == before
    assert verify_feasibility_annexures_on_disk(out) == bundle
    assert {r.status for r in bundle.results} == {"executed"}
    assert str(tmp_path) not in out.read_text("utf-8")
    results = {aid: _payload(out, aid)["result"] for aid in selected}

    # Quotation fees by hand: 20m x (0.5% + 2% x 365/365 + 0.25%) + 10,000 fixed.
    screen = results["trade_finance_core"]["screen"]
    assert screen["fees_usd"] == pytest.approx(20e6 * 0.0275 + 10_000)
    assert screen["peak_restricted_cash_usd"] == pytest.approx(20e6 * 0.20)

    # Cash conservation: a refundable margin returns, so the buyer pays principal and fees.
    lc = results["trade_finance_structures"]["structures"][0]
    net = sum(
        t["usd"] * ((t["payer"] == "buyer") - (t["payee"] == "buyer"))
        for t in lc["transfers"]
    )
    assert net == pytest.approx(20e6 + 560_000)

    assessed = results["trade_finance_assessment"]
    assert assessed["baseline"]["project_npv_usd"] == before["kpis"]["project_npv"]
    assert [c["name"] for c in assessed["cases"]] == [
        "confirmed_lc",
        "back_to_back_lc",
        "funded_credit",
    ]

    # Under #2960's statutory 10% CIF uplift, the lender case's refinanced balloon ($11.06M)
    # calls equity in year 17 (-$601.9k), so the equity cashflows change sign more than once
    # and report null equity_irr with undefined_irr_reason across all three structures.
    headline = bundle.results[selected.index("trade_finance_assessment")].key_figures
    for structure_name in ("confirmed_lc", "back_to_back_lc", "funded_credit"):
        assert headline[structure_name]["equity_irr"] is None
        assert "no single IRR" in headline[structure_name]["undefined_irr_reason"]

    # Simple interest on a 10m draw at 8% from day 180 to day 910, all paid after COD.
    payments = results["trade_finance_postcod"]["replay"]["payments"]
    by_kind = {p["kind"]: p["usd"] for p in payments}
    assert by_kind["credit_principal"] == pytest.approx(10e6)
    assert by_kind["credit_interest"] == pytest.approx(10e6 * 0.08 * 730 / 365)

    # The series falls by exactly 2 kWh/m2 each year.
    trend = results["solar_long_term_trend"]["trend"]
    assert trend["sen_slope_per_decade"] == pytest.approx(-20.0)
    assert trend["n_years"] == 20

    assert results["trade_finance_extended"]["execution_eligible"] is False
    guard = results["trade_finance_evidence_guard"]["receipt"]
    assert guard["bankable"] is False and len(guard["owner_questions"]) == 3


def test_every_output_carries_its_input_label_and_holds(
    lender_run: Run, tmp_path: Path
) -> None:
    out = tmp_path / "bundle.json"
    selected = (
        FAST,
        "climate_risk_disclosure",
        "tender_gap_dossier",
        "solar_long_term_trend",
        "trade_finance_evidence_guard",
    )
    bundle = _emit(lender_run, out, *selected)
    labels = {r.annexure_id: r.input_label for r in bundle.results}
    assert labels[FAST].startswith(PLACEHOLDER_QUOTE_LABEL)
    assert labels["climate_risk_disclosure"].startswith("ASSUMED OR SYNTHETIC INPUT")
    assert labels["trade_finance_evidence_guard"].startswith(NO_INPUT_LABEL)
    pages = set()
    for record in bundle.results:
        payload = _payload(out, record.annexure_id)
        assert payload["input_label"] == record.input_label
        assert payload["hold_union"] == list(HOLD_UNION)
        assert payload["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
        assert payload["release_authorized"] is False
        for name in record.artifact_sha256:
            if name.endswith((".html", ".md")):
                text = (annexure_files_dir(out) / name).read_text("utf-8")
                text = html.unescape(text)
                assert record.input_label in text
                assert F5_NON_RELIANCE_NOTICE in text
                assert "release_authorized=False" in text
                pages.add(name.rsplit("/", 1)[1])
    assert pages == {
        "climate_risk_disclosure.html",
        "tender_gap_dossier.html",
        "tender_gap_dossier.md",
        "solar_long_term_trend.md",
    }
    page = (
        annexure_files_dir(out) / "climate_risk_disclosure/climate_risk_disclosure.html"
    ).read_text("utf-8")
    assert page.index("ASSUMED OR SYNTHETIC") > page.index("<body>")


def test_sourced_tier_is_labelled_declared_and_barred_from_quotations(
    lender_run: Run, tmp_path: Path
) -> None:
    def tiered(annexure_id: str) -> Run:
        run = _with_inputs(lender_run, annexure_id)
        run[1][SCENARIO_INPUTS_KEY][annexure_id]["evidence_tier"] = "vendor_quote"
        return _with_inputs(run, annexure_id)

    bundle = _emit(
        tiered("solar_long_term_trend"), tmp_path / "a.json", "solar_long_term_trend"
    )
    assert "not independently authenticated" in bundle.results[0].input_label
    with pytest.raises(FeasibilityAnnexuresError, match="synthetic quotations only"):
        _emit(tiered(FAST), tmp_path / "b.json", FAST)


def test_held_equity_trials_move_from_the_run_they_are_based_on(
    lender_run: Run, tmp_path: Path
) -> None:
    result, config = lender_run
    opex = config["opex"]["usd_per_year"]
    run = _with_inputs(
        lender_run,
        "held_equity_returns",
        trials=[
            {"trial_identity": "up", "overrides": {"opex.usd_per_year": opex * 1.5}},
            {
                "trial_identity": "down",
                "overrides": {"opex": {"usd_per_year": opex * 0.5}},
            },
        ],
    )
    out = tmp_path / "bundle.json"
    bundle = _emit(run, out, "held_equity_returns")
    assert bundle.results[0].key_figures["trials"]["up"]["held_irr_ranks_reliably"]
    cohort = _payload(out, "held_equity_returns")["result"]["cohort"]
    up, down = (trial["held_equity_npv_usd"] for trial in cohort["trials"])
    base = cohort["base_financing"]["base_equity_npv_usd"]
    summary = result["equity_distribution"]["equity_summary"]
    assert base == pytest.approx(summary["equity_npv"], abs=1e-4)
    assert up < base < down


@pytest.mark.parametrize(
    ("overrides", "culprit"),
    [
        ({"opex.usd_per_yaer": 9_000_000}, "opex.usd_per_yaer"),
        ({"Financing_Terms.debt_ratio": 0.5}, "Financing_Terms.debt_ratio"),
        ({"opex.usd_per_year": 4_000_000, "opex.typo": 1}, "opex.typo"),
        ({"opex": {"usd_per_year": 4_000_000, "typo": 1}}, "opex.typo"),
    ],
)
def test_held_equity_override_without_effect_is_an_error(
    lender_run: Run, tmp_path: Path, overrides: dict[str, Any], culprit: str
) -> None:
    run = _with_inputs(
        lender_run,
        "held_equity_returns",
        trials=[{"trial_identity": "downside", "overrides": overrides}],
    )
    with pytest.raises(
        FeasibilityAnnexuresError,
        match=f"'{culprit}'.*misspelt|{culprit}' is not in the scenario",
    ):
        _emit(run, tmp_path / "bundle.json", "held_equity_returns")
    assert list(tmp_path.iterdir()) == []


def _coupled_trial(run: Run, tmp_path: Path, overrides: dict[str, Any]) -> Any:
    _with = copy.deepcopy(run[1])
    _with[SCENARIO_INPUTS_KEY] = {
        "held_equity_returns": {
            "evidence_tier": "assumption",
            "source_reference": "Illustrative downside",
            "inputs": {
                "trials": [{"trial_identity": "downside", "overrides": overrides}]
            },
        }
    }
    bound = _with_inputs((run[0], _with), "held_equity_returns")
    record = _emit(bound, tmp_path / "bundle.json", "held_equity_returns").results[0]
    assert record.status == "executed"
    cohort = _payload(tmp_path / "bundle.json", "held_equity_returns")["result"]
    figures = record.key_figures["trials"]["downside"]
    base = cohort["cohort"]["base_financing"]["base_equity_npv_usd"]
    assert figures["held_equity_npv_usd"] < base
    return figures["overrides_without_effect_of_their_own"]


@pytest.mark.parametrize(
    "name",
    ["blue_whale_hybrid_lot5b_2026.yaml", "dutchbay_hybrid_windsolar_2025Q4.yaml"],
)
def test_energy_trial_moves_every_technology_together(
    name: str, tmp_path: Path
) -> None:
    """The model refuses either capacity factor alone, so both must be allowed."""
    from analytics.sensitivity.engine import coherent_overrides

    run = _evaluate(load_scenario_config(REPO / "scenarios" / name))
    factor = run[1]["project"]["capacity_factor"]
    overrides = coherent_overrides(run[1], {"project.capacity_factor": factor * 0.9})
    assert len(overrides) > 1
    assert _coupled_trial(run, tmp_path, dict(overrides)) == []
    with pytest.raises(FeasibilityAnnexuresError, match="held_equity_returns"):
        _coupled_trial(run, tmp_path, {"project.capacity_factor": factor * 0.9})


@pytest.mark.parametrize(
    "name", ["dutchbay_lendercase_2025Q4", "dutchbay_equitycase_2025Q4"]
)
def test_capex_trial_may_scale_its_breakdown(name: str, tmp_path: Path) -> None:
    from analytics.sensitivity.engine import pro_rata_breakdown

    run = _evaluate(load_scenario_config(REPO / f"scenarios/{name}.yaml"))
    total = run[1]["capex"]["usd_total"] * 1.1
    lines = pro_rata_breakdown(run[1], total)
    overrides: dict[str, Any] = {"capex.usd_total": total}
    overrides.update({f"capex.breakdown.{k}": v for k, v in lines.items()})
    inert = _coupled_trial(run, tmp_path, overrides)
    assert "capex.usd_total" not in inert
    assert all(path.startswith("capex.breakdown.") for path in inert)


def test_held_term_beside_a_live_override_is_named(
    lender_run: Run, tmp_path: Path
) -> None:
    overrides = {"opex.usd_per_year": 9_000_000, "Financing_Terms.debt_ratio": 0.5}
    assert _coupled_trial(lender_run, tmp_path, overrides) == [
        "Financing_Terms.debt_ratio"
    ]


@pytest.mark.parametrize(
    ("annexure_id", "changes", "message"),
    [
        (
            "trade_finance_assessment",
            {"existing_fee_overlap_usd": -1},
            "existing_fee_overlap_usd",
        ),
        (
            "trade_finance_assessment",
            {"existing_fee_overlap_usd": 1e9},
            "financing_fees_usd",
        ),
        ("trade_finance_assessment", {"wbs_key": "typo"}, "choose from"),
        ("trade_finance_postcod", {"wbs_key": "typo"}, "choose from"),
        (
            "held_equity_returns",
            {
                "trials": [
                    {"trial_identity": "a", "overrides": {"opex.usd_per_year": value}}
                    for value in (4_000_000, 5_000_000)
                ]
            },
            "same trial_identity",
        ),
    ],
)
def test_faulty_inputs_are_errors_not_refusals(
    lender_run: Run,
    tmp_path: Path,
    annexure_id: str,
    changes: dict[str, Any],
    message: str,
) -> None:
    with pytest.raises(FeasibilityAnnexuresError, match=message):
        _emit(
            _with_inputs(lender_run, annexure_id, **changes),
            tmp_path / "bundle.json",
            annexure_id,
        )


def _hub_run(*, enabled: bool) -> Run:
    config = yaml.safe_load((REPO / "scenarios/example_a.yaml").read_text("utf-8"))
    config["wacc"] = {
        "mode": "fixed",
        "discount_rate": 0.10,
        "drives_discount_rate": True,
        "prudential_spread_bps": 100.0,
    }
    config["hub_height_finance"] = {"enabled": enabled}

    def candidate(cid: str, capex: float, cf: float, gate: str) -> dict[str, Any]:
        return {
            "candidate_id": cid,
            "capex_usd": capex,
            "capacity_factor_pct": cf,
            "engineering_disposition": gate,
            "engineering_evidence_id": f"SYN-{cid}",
        }

    config[SCENARIO_INPUTS_KEY] = {
        "hub_height_finance": {
            "evidence_tier": "placeholder",
            "source_reference": "Synthetic candidates; no owner review",
            "inputs": {
                "valuation_basis": {
                    "basis_id": "SYN-10PCT",
                    "owner_review_ref": "SYNTHETIC, NOT OWNER REVIEWED",
                    "discount_rate": 0.10,
                    "prudential_spread_bps": 100.0,
                    "valuation_currency": "USD",
                    "valuation_date": "2026-12-03",
                    "economic_horizon_years": 20,
                },
                "baseline_candidate_id": "H115",
                "candidates": [
                    candidate("H115", 120e6, 45.0, "pass"),
                    candidate("H150", 121e6, 48.0, "pass"),
                    candidate("H170", 122e6, 49.0, "fail"),
                ],
            },
        }
    }
    return _evaluate(config)


def test_hub_height_ranks_candidates_on_gateway_npv(tmp_path: Path) -> None:
    run = _hub_run(enabled=True)
    out = tmp_path / "bundle.json"
    headline = _emit(run, out, "hub_height_finance").results[0].key_figures
    assert headline["evidence_grade"] == "SCREENING_ONLY"
    assert headline["finance_eligible"] is False
    report = _payload(out, "hub_height_finance")["result"]
    assert [c["candidate_id"] for c in report["ranked"]] == ["H150", "H115"]
    assert [c["candidate_id"] for c in report["excluded"]] == ["H170"]
    direct = evaluate_with_overrides(
        raw_config=run[1],
        overrides={"capex.usd_total": 120e6, "project.capacity_factor_pct": 45.0},
        return_full_result=True,
    )
    assert report["ranked"][1]["project_npv_usd"] == direct["kpis"]["project_npv"]

    refused = _emit(
        _hub_run(enabled=False), tmp_path / "off.json", "hub_height_finance"
    )
    assert refused.results[0].status == "refused"
    assert "enabled is not true" in str(refused.results[0].detail)


def test_execution_refusal_is_not_recorded_as_executed(
    lender_run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production registers no scenario authority, so the held boundary refuses."""
    from tests.contracts.test_d3b_execution_contract import _AUTHORITY_ID, _bundle

    case = _bundle(tmp_path, monkeypatch)
    (tmp_path / "case.json").write_text(case.project_case.model_dump_json(), "utf-8")
    (tmp_path / "request.json").write_text(case.request.model_dump_json(), "utf-8")
    block = {
        "evidence_tier": "placeholder",
        "source_reference": "Synthetic project case",
        "inputs": {
            "project_case": "case.json",
            "request": "request.json",
            "scenario_authority_id": "not-registered",
        },
    }
    config = load_scenario_config(case.source_path)
    config[SCENARIO_INPUTS_KEY] = {"feasibility_execution": block}
    run = _with_inputs(({}, config), "feasibility_execution")
    out = tmp_path / "bundle.json"
    record = _emit(run, out, "feasibility_execution", input_root=tmp_path).results[0]
    assert record.status == "refused"
    assert "scenario_authority_not_found" in str(record.detail).lower()

    # With an authority, a request for another scenario is not filed under this run.
    registered = _with_inputs(
        run, "feasibility_execution", scenario_authority_id=_AUTHORITY_ID
    )
    with pytest.raises(FeasibilityAnnexuresError, match="other than the one this run"):
        _emit(registered, out, "feasibility_execution", input_root=tmp_path)

    # Filed under the configuration it did evaluate, it executes and records the KPIs.
    import analytics.feasibility_execution as execution

    outcome = execution.execute_evaluation_request(
        project_case=case.project_case,
        request=case.request,
        scenario_authority_id=_AUTHORITY_ID,
    )
    monkeypatch.setattr(
        fae, "config_sha256", lambda _config: outcome.evaluated_config_sha256
    )
    result = {"run_manifest": {"config_sha256": outcome.evaluated_config_sha256}}
    _emit((result, registered[1]), out, "feasibility_execution", input_root=tmp_path)
    payload = _payload(out, "feasibility_execution")
    assert payload["status"] == "executed"
    assert payload["result"]["kpis"]["project_npv"] == (
        outcome.full_result["kpis"]["project_npv"]
    )


def test_short_solar_record_is_refused(lender_run: Run, tmp_path: Path) -> None:
    (tmp_path / "ghi.csv").write_text("year,ghi_kwh_m2\n2020,1900\n2021,1910\n")
    run = _with_inputs(lender_run, "solar_long_term_trend", series_csv="ghi.csv")
    bundle = _emit(
        run, tmp_path / "b.json", "solar_long_term_trend", input_root=tmp_path
    )
    assert bundle.results[0].status == "refused"
    assert "spans 2 year(s)" in str(bundle.results[0].detail)
    assert list(bundle.results[0].artifact_sha256) == [
        "solar_long_term_trend/annexure.json"
    ]


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ("year,ghi_kwh_m2\n2020,1900\n2022,1910\n", "consecutive"),
        ("year,ghi_kwh_m2\n2020,1900\n2020,1910\n", "consecutive"),
        ("year,ghi_kwh_m2\n2020,nan\n", "finite and positive"),
        ("year,other\n2020,1900\n", "every row needs"),
        ("year,ghi_kwh_m2\n", "consecutive"),
    ],
)
def test_bad_solar_tables_are_errors(
    lender_run: Run, tmp_path: Path, table: str, message: str
) -> None:
    (tmp_path / "ghi.csv").write_text(table)
    run = _with_inputs(lender_run, "solar_long_term_trend", series_csv="ghi.csv")
    with pytest.raises(FeasibilityAnnexuresError, match=message):
        _emit(run, tmp_path / "b.json", "solar_long_term_trend", input_root=tmp_path)


def test_quotation_file_must_match_its_declared_digest(
    lender_run: Run, tmp_path: Path
) -> None:
    (tmp_path / "offer.txt").write_text("synthetic", "utf-8")
    config = copy.deepcopy(lender_run[1])
    config[SCENARIO_INPUTS_KEY]["trade_finance_evidence_guard"] = {
        "evidence_tier": "placeholder",
        "source_reference": "Synthetic quotation file",
        "inputs": {
            "candidate": {"lc_tenor_days": 365},
            "quotations": [
                {
                    "category": "lc_terms",
                    "institution_name": "Synthetic bank",
                    "path": "offer.txt",
                    "locator": "whole file",
                    "sha256": "0" * 64,
                    "authenticated": True,
                    "owner_approved": True,
                }
            ],
        },
    }
    guard = "trade_finance_evidence_guard"
    run = _with_inputs((lender_run[0], config), guard)
    with pytest.raises(FeasibilityAnnexuresError, match="does not match the file"):
        _emit(run, tmp_path / "b.json", guard, input_root=tmp_path)

    import hashlib

    quotation = dict(run[1][SCENARIO_INPUTS_KEY][guard]["inputs"]["quotations"][0])
    quotation["sha256"] = hashlib.sha256(b"synthetic").hexdigest()
    run = _with_inputs(run, guard, quotations=[quotation])
    bundle = _emit(run, tmp_path / "b.json", guard, input_root=tmp_path)
    # Whether self-declared flags satisfy a category is the guard's decision, not tested here.
    assert bundle.results[0].input_files == {"offer.txt": quotation["sha256"]}
    written = _payload(tmp_path / "b.json", guard)["result"]
    assert written["receipt"]["bankable"] is False
    assert "declared in the scenario YAML" in written["authentication_basis"]


def test_requests_that_cannot_be_met_fail_before_writing(
    lender_run: Run, tmp_path: Path
) -> None:
    result, config = lender_run
    out = tmp_path / "bundle.json"
    with pytest.raises(FeasibilityAnnexuresError, match="selects nothing"):
        _emit(lender_run, out)
    with pytest.raises(FeasibilityAnnexuresError, match="hub_height_finance"):
        _emit(lender_run, out, FAST, "hub_height_finance")
    with pytest.raises(FeasibilityAnnexuresError, match="unknown annexure_id"):
        _emit(lender_run, out, "not_real")
    with pytest.raises(FeasibilityAnnexuresError, match="duplicate"):
        _emit(lender_run, out, FAST, FAST)
    with pytest.raises(FeasibilityAnnexuresError, match="config_sha256"):
        _emit(({}, config), out, FAST)
    with pytest.raises(FeasibilityAnnexuresError, match="not the configuration"):
        _emit(({"run_manifest": {"config_sha256": "0" * 64}}, config), out, FAST)
    for bad in ({"typo": {}}, "text", {FAST: {"inputs": {}}}):
        broken = {**config, SCENARIO_INPUTS_KEY: bad}
        with pytest.raises(FeasibilityAnnexuresError, match=SCENARIO_INPUTS_KEY):
            _emit((result, broken), out, FAST)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"surprise": 1}, "surprise"),
        ({"as_of": 20261202}, "as_of"),
        ({"as_of": "2027-06-01"}, "validity window"),
        ({"quote": "../outside.json"}, "inside the repository"),
        ({"quote": "/etc/hostname"}, "inside the repository"),
        ({"quote": "conf/absent.json"}, "not a regular file"),
        ({"quote": float("nan")}, "finite"),
    ],
)
def test_malformed_inputs_name_the_problem(
    lender_run: Run, tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    result, config = lender_run
    config = copy.deepcopy(config)
    config[SCENARIO_INPUTS_KEY][FAST]["inputs"].update(changes)
    spec = fae.AnnexureDispatchSpec.model_validate(
        {
            "selected_annexures": (FAST,),
            "config_sha256": result["run_manifest"]["config_sha256"],
            "inputs": config[SCENARIO_INPUTS_KEY],
        }
    )
    with pytest.raises(FeasibilityAnnexuresError, match=message):
        fae.emit_feasibility_annexures(
            spec, tmp_path / "b.json", result=result, effective_config=lender_run[1]
        )
    assert list(tmp_path.iterdir()) == []


def test_nested_unknown_fields_and_symlinked_files_are_refused(
    lender_run: Run, tmp_path: Path
) -> None:
    drivers = copy.deepcopy(
        lender_run[1][SCENARIO_INPUTS_KEY]["climate_risk_disclosure"]["inputs"][
            "drivers"
        ]
    )
    drivers[0]["severity_note"] = "dropped before this check"
    run = _with_inputs(lender_run, "climate_risk_disclosure", drivers=drivers)
    with pytest.raises(FeasibilityAnnexuresError, match="severity_note"):
        _emit(run, tmp_path / "b.json", "climate_risk_disclosure")

    (tmp_path / "real.json").write_text("{}")
    (tmp_path / "link.json").symlink_to(tmp_path / "real.json")
    run = _with_inputs(lender_run, FAST, quote="link.json")
    with pytest.raises(FeasibilityAnnexuresError, match="symlink"):
        _emit(run, tmp_path / "b.json", FAST, input_root=tmp_path)


def test_hold_withdrawal_wording_and_unknown_tier_are_refused(
    lender_run: Run, tmp_path: Path
) -> None:
    for field, value in (
        ("source_reference", "#1110 HOLD lifted"),
        ("evidence_tier", "certified"),
    ):
        result, config = lender_run[0], copy.deepcopy(lender_run[1])
        config[SCENARIO_INPUTS_KEY][FAST][field] = value
        with pytest.raises(FeasibilityAnnexuresError, match=FAST):
            _emit((result, config), tmp_path / "b.json", FAST)


def test_failure_keeps_the_earlier_bundle_and_rerun_replaces_it(
    lender_run: Run, tmp_path: Path
) -> None:
    out = tmp_path / "bundle.json"
    _emit(lender_run, out, FAST, "solar_long_term_trend")
    first = out.read_bytes()
    bad = _with_inputs(lender_run, FAST, as_of="2030-01-01")
    with pytest.raises(FeasibilityAnnexuresError, match="validity window"):
        _emit(bad, out, "solar_long_term_trend", FAST)
    assert out.read_bytes() == first
    verify_feasibility_annexures_on_disk(out)

    _emit(lender_run, out, FAST)
    assert {p.name for p in annexure_files_dir(out).iterdir()} == {FAST}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bundle.json", "bundle_files"]
    _emit(lender_run, out, FAST, "solar_long_term_trend")
    assert out.read_bytes() == first

    foreign = annexure_files_dir(out) / "notes.txt"
    foreign.write_text("someone else's file")
    with pytest.raises(FeasibilityAnnexuresError, match="unexpected entry notes.txt"):
        _emit(lender_run, out, FAST)
    assert foreign.exists()


@pytest.mark.parametrize("failing_move", [1, 2, 3, 4])
def test_failed_move_puts_the_earlier_bundle_back(
    lender_run: Run,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_move: int,
) -> None:
    out = tmp_path / "bundle.json"
    _emit(lender_run, out, FAST, "solar_long_term_trend")
    first = out.read_bytes()
    real, moves = os.replace, []

    def replace(source: Any, destination: Any) -> None:
        # Count only the publishing moves, not the atomic writes of single files.
        if not str(source).endswith(".tmp"):
            moves.append(source)
            if len(moves) == failing_move:
                raise OSError("synthetic move failure")
        real(source, destination)

    monkeypatch.setattr(fae.os, "replace", replace)
    with pytest.raises(OSError, match="synthetic move failure"):
        _emit(lender_run, out, FAST)
    monkeypatch.undo()
    assert out.read_bytes() == first
    verify_feasibility_annexures_on_disk(out)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bundle.json", "bundle_files"]


def test_failed_bundle_write_or_check_keeps_the_earlier_bundle(
    lender_run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "bundle.json"
    _emit(lender_run, out, FAST, "solar_long_term_trend")
    first = out.read_bytes()
    real = fae.write_regular_file_bytes

    def full_disk(path: Path, payload: bytes, *, label: str) -> Path:
        if label == "annexures bundle":
            raise OSError("synthetic full disk")
        return real(path, payload, label=label)

    def refuse(_path: Path) -> None:
        raise FeasibilityAnnexuresError("synthetic check failure")

    for name, fault in (
        ("write_regular_file_bytes", full_disk),
        ("verify_feasibility_annexures_on_disk", refuse),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(fae, name, fault)
            with pytest.raises((OSError, FeasibilityAnnexuresError), match="synthetic"):
                _emit(lender_run, out, FAST)
        assert out.read_bytes() == first
        verify_feasibility_annexures_on_disk(out)
        assert len(list(tmp_path.iterdir())) == 2


def test_earlier_bundle_survives_in_the_work_directory_if_it_cannot_be_put_back(
    lender_run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "bundle.json"
    _emit(lender_run, out, FAST)
    first = out.read_bytes()
    real, moves = os.replace, []

    def replace(source: Any, destination: Any) -> None:
        if not str(source).endswith(".tmp"):
            moves.append(source)
            if len(moves) >= 3:
                raise OSError("synthetic move failure")
        real(source, destination)

    monkeypatch.setattr(fae.os, "replace", replace)
    with pytest.raises(FeasibilityAnnexuresError, match="its files are in") as error:
        _emit(lender_run, out, FAST)
    monkeypatch.undo()
    (work,) = tmp_path.iterdir()
    assert str(work) in str(error.value)
    assert (work / "old/bundle.json").read_bytes() == first
    verify_feasibility_annexures_on_disk(work / "old/bundle.json")


def test_files_added_while_computing_are_not_deleted(
    lender_run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "bundle.json"
    _emit(lender_run, out, FAST)
    first = out.read_bytes()
    foreign = annexure_files_dir(out) / "notes.txt"
    handler = fae._HANDLERS[FAST]

    def meanwhile(ctx: Any) -> Any:
        foreign.write_text("someone else's file")
        return handler(ctx)

    monkeypatch.setitem(fae._HANDLERS, FAST, meanwhile)
    with pytest.raises(FeasibilityAnnexuresError, match="unexpected entry notes.txt"):
        _emit(lender_run, out, FAST)
    assert foreign.read_text() == "someone else's file"
    assert out.read_bytes() == first

    # The same for a first run, where the target itself appears meanwhile.
    fresh = tmp_path / "fresh.json"

    def appears(ctx: Any) -> Any:
        fresh.write_text('{"someone": "else"}')
        return handler(ctx)

    monkeypatch.setitem(fae._HANDLERS, FAST, appears)
    with pytest.raises(FeasibilityAnnexuresError, match="not an annexures bundle"):
        _emit(lender_run, fresh, FAST)
    assert fresh.read_text() == '{"someone": "else"}'
    assert not annexure_files_dir(fresh).exists()


@pytest.mark.parametrize(
    "content", ['{"schema_id": "dutchbay.other.v1"}', "{}", "[1]", "not json"]
)
def test_other_json_files_are_never_replaced(
    lender_run: Run, tmp_path: Path, content: str
) -> None:
    other = tmp_path / "other.json"
    other.write_text(content)
    with pytest.raises(FeasibilityAnnexuresError, match="not an annexures bundle"):
        _emit(lender_run, other, FAST)
    assert other.read_text() == content
    assert list(tmp_path.iterdir()) == [other]


def test_settings_may_not_name_a_second_questionnaire_record(
    lender_run: Run, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    settings = yaml.safe_load(
        (REPO / "conf/trade_finance_assessment_2060.yaml").read_text("utf-8")
    )
    for name in ("scenarios/dutchbay_lendercase_2025Q4.yaml", settings["quote"]):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / name, root / name)
    settings["intake_record"] = "/outside/record.json"
    (root / "settings.yaml").write_text(yaml.safe_dump(settings), "utf-8")
    for annexure_id in PDF_ANNEXURES:
        run = _with_inputs(lender_run, annexure_id, config="settings.yaml")
        with pytest.raises(FeasibilityAnnexuresError, match="run's own"):
            _emit(run, tmp_path / "b.json", annexure_id, input_root=root)

    # Should the module report supplied terms by another route, the label still holds.
    import app.reports.trade_finance_annexure as module

    monkeypatch.setattr(
        module, "compute", lambda *_a, **_k: {"evidence_kind": "SUPPLIED_AND_SYNTHETIC"}
    )

    def emit(_data: Any, out_dir: Path) -> dict[str, str]:
        out_dir.mkdir()
        return {}

    monkeypatch.setattr(module, "emit", emit)
    with pytest.raises(FeasibilityAnnexuresError, match="SUPPLIED_AND_SYNTHETIC"):
        _emit(lender_run, tmp_path / "b.json", PDF_ANNEXURES[0])
    assert not (tmp_path / "b.json").exists()


@pytest.mark.parametrize("given", [None, "outside"])
def test_the_run_must_say_which_scenario_file_it_evaluated(
    lender_run: Run, tmp_path: Path, given: str | None
) -> None:
    outside = None if given is None else shutil.copy(SCENARIO, tmp_path)
    (record,) = _emit(
        lender_run, tmp_path / "b.json", PDF_ANNEXURES[0], scenario_file=outside
    ).results
    assert record.status == "refused"
    assert "not loaded from a scenario file under the input root" in str(record.detail)


def test_unsafe_targets_are_refused(lender_run: Run, tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text("{}")
    (tmp_path / "link.json").symlink_to(real)
    with pytest.raises(FeasibilityAnnexuresError, match="symlinked"):
        _emit(lender_run, tmp_path / "link.json", FAST)
    (tmp_path / "dir.json").mkdir()
    with pytest.raises(FeasibilityAnnexuresError, match="regular file"):
        _emit(lender_run, tmp_path / "dir.json", FAST)
    with pytest.raises(FeasibilityAnnexuresError, match="end in .json"):
        _emit(lender_run, tmp_path / "bundle.txt", FAST)
    (tmp_path / "taken_files").write_text("a file, not a directory")
    with pytest.raises(FeasibilityAnnexuresError, match="refusing to replace"):
        _emit(lender_run, tmp_path / "taken.json", FAST)


def test_moved_bundle_verifies_and_every_kind_of_change_is_caught(
    lender_run: Run, tmp_path: Path
) -> None:
    source = tmp_path / "a"
    _emit(lender_run, source / "bundle.json", FAST, "climate_risk_disclosure")

    def moved(name: str) -> Path:
        shutil.copytree(source, tmp_path / name)
        return tmp_path / name / "bundle.json"

    verify_feasibility_annexures_on_disk(moved("intact"))

    altered = moved("altered")
    page = annexure_files_dir(altered) / (
        "climate_risk_disclosure/climate_risk_disclosure.html"
    )
    page.write_text(page.read_text("utf-8") + " ", "utf-8")
    with pytest.raises(FeasibilityAnnexuresError, match="was altered"):
        verify_feasibility_annexures_on_disk(altered)

    missing = moved("missing")
    (annexure_files_dir(missing) / FAST / "annexure.json").unlink()
    with pytest.raises(FeasibilityAnnexuresError, match="missing"):
        verify_feasibility_annexures_on_disk(missing)

    extra = moved("extra")
    (annexure_files_dir(extra) / "extra.txt").write_text("x")
    with pytest.raises(FeasibilityAnnexuresError, match="unexpected"):
        verify_feasibility_annexures_on_disk(extra)

    empty = moved("empty")
    (annexure_files_dir(empty) / "empty").mkdir()
    with pytest.raises(FeasibilityAnnexuresError, match="unexpected"):
        verify_feasibility_annexures_on_disk(empty)

    # Re-sealing the bundle alone is not enough: annexure.json still says otherwise.
    resealed = moved("resealed")
    raw = json.loads(resealed.read_text("utf-8"))
    raw["results"][0]["input_label"] = "BANK OFFER"
    raw["results"][0]["key_figures"]["fees_usd"] = 1.0
    raw["bundle_sha256"] = fae._bundle_digest(raw)
    resealed.write_text(json.dumps(raw), "utf-8")
    verify_feasibility_annexures_bundle(raw)
    with pytest.raises(FeasibilityAnnexuresError, match="input_label.*key_figures"):
        verify_feasibility_annexures_on_disk(resealed)

    gone = moved("gone")
    shutil.rmtree(annexure_files_dir(gone))
    with pytest.raises(FeasibilityAnnexuresError, match="are missing"):
        verify_feasibility_annexures_on_disk(gone)


def test_the_evidence_list_is_printed_or_refused(
    lender_run: Run, tmp_path: Path
) -> None:
    """The page shows what the run listed. Without a list the annexure is refused."""
    from analytics.feasibility_inputs import feasibility_inputs_result

    result, config = lender_run
    listed = feasibility_inputs_result(
        config,
        scenario_sha256="a" * 64,
        answers={},
        supplied={},
        debt_result=result["debt_result"],
        feeder_data=None,
    )
    run = (result | {"feasibility_inputs": listed}, config)
    (record,) = _emit(run, tmp_path / "a.json", "feasibility_inputs").results
    assert (record.status, record.key_figures["reviews_done"]) == ("executed", 0)
    verify_feasibility_annexures_on_disk(tmp_path / "a.json")
    folder = annexure_files_dir(tmp_path / "a.json") / "feasibility_inputs"
    page = (folder / "feasibility_inputs.html").read_text(encoding="utf-8")
    assert "not qualified and not bankable" in page
    assert page.count("Not done: no signed record") == 3
    assert page.count("PLACEHOLDER: question still open") == 2
    assert "complete. Covers the base run." in page
    (record,) = _emit(lender_run, tmp_path / "b.json", "feasibility_inputs").results
    assert record.status == "refused"
    assert "feasibility_inputs.enabled" in str(record.detail)


def test_bundle_tampering_is_caught(lender_run: Run, tmp_path: Path) -> None:
    bundle = _emit(lender_run, tmp_path / "b.json", FAST, "trade_finance_extended")
    raw = bundle.model_dump(mode="json")

    def reject(edit: Any, message: str) -> None:
        changed = copy.deepcopy(raw)
        edit(changed)
        with pytest.raises((FeasibilityAnnexuresError, ValidationError), match=message):
            verify_feasibility_annexures_bundle(changed)

    reject(lambda b: b.update(bundle_sha256="0" * 64), "bundle_sha256 mismatch")
    reject(lambda b: b.update(hold_union=["#1110"]), "HOLD_UNION")
    reject(lambda b: b.update(non_reliance_notice="none"), "notice")
    reject(lambda b: b.update(release_authorized=True), "release_authorized")
    reject(lambda b: b["selected_annexures"].reverse(), "in order")
    reject(lambda b: b["results"][0].update(module_path="x.y"), "metadata mismatch")
    reject(lambda b: b["results"][0].update(annexure_id="x"), "in order")
    reject(lambda b: b["results"][0].update(input_label="AUDITED"), "sha256 mismatch")
    reject(
        lambda b: b["results"][0]["artifact_sha256"].update({"x/y.json": "0" * 64}),
        "file list mismatch",
    )
    with pytest.raises(FeasibilityAnnexuresError, match="or mapping"):
        verify_feasibility_annexures_bundle("bad")  # type: ignore[arg-type]


def test_record_refuses_absolute_paths_and_unexplained_refusals() -> None:
    base: dict[str, Any] = {
        "annexure_id": FAST,
        "module_path": "finance.trade_finance",
        "entrypoint": "evaluate_synthetic_quote",
        "status": "executed",
        "input_label": "x",
        "artifact_sha256": {"a/b.json": "0" * 64},
    }
    AnnexureResultRecord(**base)
    for changes in (
        {"artifact_sha256": {"/a": "0" * 64}},
        {"artifact_sha256": {"a/../b": "0" * 64}},
        {"artifact_sha256": {"a": "Z" * 64}},
        {"artifact_sha256": {}},
        {"status": "refused"},
    ):
        with pytest.raises(ValidationError):
            AnnexureResultRecord(**{**base, **changes})


def test_unrepresentable_results_are_refused() -> None:
    for value in (float("nan"), float("inf"), object()):
        with pytest.raises(FeasibilityAnnexuresError):
            fae._plain({"value": value})


def test_pdf_annexures_bind_their_files_and_their_scenario(
    lender_run: Run, tmp_path: Path
) -> None:
    pytest.importorskip("weasyprint")
    out = tmp_path / "bundle.json"
    bundle = _emit(lender_run, out, *PDF_ANNEXURES)
    for record in bundle.results:
        names = [Path(name).suffix for name in record.artifact_sha256]
        assert sorted(names) == [".json", ".json", ".pdf", ".xlsx"]
        assert "scenarios/dutchbay_lendercase_2025Q4.yaml" in record.input_files
        assert record.input_label.startswith(PLACEHOLDER_QUOTE_LABEL)
    data = json.loads(
        (
            annexure_files_dir(out) / "trade_finance_annexure/trade_finance.json"
        ).read_text("utf-8")
    )
    npv = lender_run[0]["kpis"]["project_npv"]
    assert data["baseline"]["project_npv_usd"] == pytest.approx(npv)

    result, config = lender_run[0], copy.deepcopy(lender_run[1])
    config["capex"]["usd_total"] += 1
    other = _with_inputs((result, config), PDF_ANNEXURES[0])
    with pytest.raises(FeasibilityAnnexuresError, match="not the configuration"):
        _emit(other, tmp_path / "other.json", PDF_ANNEXURES[0])


def _other_project(name: str, root: Path) -> Run:
    """Evaluate another project's scenario with a quotation sized to its own capex."""
    shutil.copy(REPO / "scenarios" / name, root / "scenario.yaml")
    config = load_scenario_config(root / "scenario.yaml")
    shutil.copy(REPO / "conf/trade_finance_synthetic_2060.json", root / "quote.json")
    settings = yaml.safe_load(
        (REPO / "conf/trade_finance_assessment_2060.yaml").read_text("utf-8")
    )
    settings.update(quote="quote.json")
    settings["monte_carlo"]["trials"] = 20
    (root / "settings.yaml").write_text(yaml.safe_dump(settings), "utf-8")
    line = config["capex"]["breakdown"]["wtg_supply_usd"]
    common = {
        "quote": "quote.json",
        "as_of": settings["as_of"],
        "sized_to": {"wbs_key": "wtg_supply_usd", "shipment_pct_of_line": 20},
    }
    credit = {
        "draw_usd": line / 10,
        "annual_interest_pct": 8,
        "maturity_day": 545,
        "funding_fee_usd": line / 2000,
    }
    inputs = {
        "trade_finance_core": common,
        "trade_finance_assessment": {
            **common,
            "funded_credit": credit,
            "wbs_key": "wtg_supply_usd",
            "existing_fee_overlap_usd": 0,
        },
        "trade_finance_postcod": {
            **common,
            "funded_credit": {**credit, "maturity_day": 910},
            "wbs_key": "wtg_supply_usd",
            "capitalize_security_fees": True,
            "capitalize_funding_fee": True,
        },
        "trade_finance_annexure": {"config": "settings.yaml"},
    }
    config[SCENARIO_INPUTS_KEY] = {
        aid: {
            "evidence_tier": "placeholder",
            "source_reference": "Synthetic quotation sized to this scenario",
            "inputs": block,
        }
        for aid, block in inputs.items()
    }
    result, _config = _evaluate(config)
    return result, result["scenario_result"]["config"]


@pytest.mark.parametrize(
    "name",
    [
        "blue_whale_wind_lot5b_2026.yaml",
        "kalpitiya_lendercase_160m_fitted.yaml",
        "mullikulam_2x50mw_mannar.yaml",
    ],
)
def test_annexures_serve_any_projects_scenario(name: str, tmp_path: Path) -> None:
    """Blue Whale also states a price basis, so the engine prices a changed config.

    The other two files still hold the ``meta.source_path`` of the scenario they were
    copied from, so the annexure must take its file from the run.
    """
    run = _other_project(name, tmp_path)
    out = tmp_path / "bundle.json"
    selected = (FAST, "trade_finance_assessment", "trade_finance_postcod")
    pytest.importorskip("weasyprint")
    selected += ("trade_finance_annexure",)
    if name.startswith("blue_whale"):
        assert "price_basis_applied" in run[1]["capex"]
    bundle = _emit(run, out, *selected, input_root=tmp_path)
    records = {r.annexure_id: r for r in bundle.results}
    declined = records.pop("trade_finance_postcod")
    assert {r.status for r in records.values()} == {"executed"}
    npv = run[0]["kpis"]["project_npv"]
    assessed = _payload(out, "trade_finance_assessment")["result"]
    assert assessed["baseline"]["project_npv_usd"] == npv
    # The scenario sweeps cash to its balloon, which the post-COD replay cannot hold fixed.
    assert declined.status == "refused"
    assert "senior sweep" in str(declined.detail)
    assert "DutchBay" not in out.read_text("utf-8")


def test_scenario_without_a_capex_breakdown_is_refused_not_failed(
    lender_run: Run, tmp_path: Path
) -> None:
    config = yaml.safe_load((REPO / "scenarios/example_a.yaml").read_text("utf-8"))
    config[SCENARIO_INPUTS_KEY] = lender_run[1][SCENARIO_INPUTS_KEY]
    bundle = _emit(
        _evaluate(config),
        tmp_path / "bundle.json",
        FAST,
        "trade_finance_assessment",
        "trade_finance_postcod",
    )
    assert [r.status for r in bundle.results] == ["executed", "refused", "refused"]
    assert "no capex.breakdown.wtg_supply_usd" in str(bundle.results[1].detail)


def _run_cli(tmp_path: Path, scenario: dict[str, Any], **overrides: Any) -> None:
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(scenario), encoding="utf-8")
    rfp.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(path),
                "validation_mode": "strict",
                "validation_modules": None,
                "export_dir": str(tmp_path / "run"),
                "write_artifacts": True,
                "wind_assessment_json": None,
                "wind_auto_orchestrate": False,
                "solar_assessment_json": None,
                "emit_all": False,
                "emit_feasibility_annexures": True,
                **overrides,
            }
        )
    )


def test_pipeline_run_emits_scenario_inputs_and_fails_loudly_without_them(
    lender_run: Run,
    synthetic_inputs: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scenario = yaml.safe_load(SCENARIO.read_text("utf-8"))
    scenario[SCENARIO_INPUTS_KEY] = synthetic_inputs
    selected = [FAST, "trade_finance_assessment"]
    for _attempt in range(2):  # a second run into the same directory must also work
        _run_cli(tmp_path, scenario, feasibility_annexures={"annexures": selected})
    out = capsys.readouterr().out
    assert '"trade_finance_assessment": "executed"' in out
    (path,) = tmp_path.rglob(fae.DEFAULT_FEASIBILITY_ANNEXURES_NAME)
    bundle = verify_feasibility_annexures_on_disk(path)
    assert bundle.selected_annexures == tuple(selected)
    baseline = _payload(path, "trade_finance_assessment")["result"]["baseline"]
    assert baseline["project_npv_usd"] == lender_run[0]["kpis"]["project_npv"]

    other = yaml.safe_load(
        (REPO / "scenarios/blue_whale_wind_lot5b_2026.yaml").read_text("utf-8")
    )
    other[SCENARIO_INPUTS_KEY] = synthetic_inputs
    (tmp_path / "other").mkdir()
    _run_cli(tmp_path / "other", other, feasibility_annexures={"annexures": [FAST]})
    (path,) = (tmp_path / "other").rglob(fae.DEFAULT_FEASIBILITY_ANNEXURES_NAME)
    verify_feasibility_annexures_on_disk(path)
    capsys.readouterr()

    for annexures, message in (
        (["hub_height_finance"], "no inputs supplied"),
        ([], "selects nothing"),
        ("trade_finance_core", "sequence of non-empty strings"),
        ([123], "non-empty strings"),
    ):
        with pytest.raises(SystemExit) as stop:
            _run_cli(tmp_path, scenario, feasibility_annexures={"annexures": annexures})
        assert stop.value.code == 1
        assert message in capsys.readouterr().out
