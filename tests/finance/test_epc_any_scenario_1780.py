"""Any scenario can run the EPC construction margin from its ``epc`` block (#1780).

The owner ruled on 2026-11-16 that all code must be available to any scenario. The margin
model used to be reachable only from a standalone script that read one site's scenario.
These tests pin the scenario contract: pre-flight, the pipeline's ``epc_margin`` entry
beside the scenario's own figures, and an EPC-only scenario through the main CLI.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from finance.epc_margin import (
    STATUS_FAILED,
    STATUS_RUN,
    compute_epc_margin,
    epc_margin_result,
    epc_only_result,
    is_epc_only_scenario,
    validate_epc_block,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EPC_ONLY_SCENARIO = REPO_ROOT / "scenarios" / "kolonnawa_epc_100mw.yaml"
OPERATING_SCENARIO = REPO_ROOT / "scenarios" / "ceb_bess_10mw_capacity_charge.yaml"
MODULE = REPO_ROOT / "finance" / "epc_margin.py"


def _block(**overrides: Any) -> Dict[str, Any]:
    block: Dict[str, Any] = {
        "description": "generic EPC supply contract",
        "contract_value_usd": 1_000_000,
        "cost": {"equipment_usd": 700_000, "install_usd": 150_000},
        "construction_months": 12,
        "payment_schedule": [{"month": 0, "pct": 0.2}, {"month": 12, "pct": 0.8}],
    }
    block.update(overrides)
    return block


def _errors(config: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    validate_epc_block(config, errors)
    return errors


# ── the module names no site or utility ────────────────────────────────────────


def test_module_names_no_site_or_utility() -> None:
    text = MODULE.read_text(encoding="utf-8")
    for pattern in (r"kolonnawa", r"\bCEB\b", r"sri lanka", r"tender"):
        assert not re.search(pattern, text, flags=re.IGNORECASE), pattern


def test_the_standalone_script_is_retired() -> None:
    assert not (REPO_ROOT / "scripts" / "run_epc_margin.py").exists()


# ── pre-flight contract ────────────────────────────────────────────────────────


def test_preflight_is_present_only() -> None:
    assert _errors({"project": {}}) == []


def test_preflight_accepts_a_good_block() -> None:
    assert _errors({"epc": _block()}) == []


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("not a mapping", "epc must be a mapping"),
        (_block(margin_pct=0.1), "unknown key"),
        (_block(contract_value_usd=0), "contract_value_usd"),
        (_block(cost={}), "epc.cost"),
        (_block(construction_months=0), "construction_months"),
        (_block(payment_schedule=[{"month": 0, "pct": 0.5}]), "sum to"),
    ],
)
def test_preflight_refuses_a_bad_block(block: Any, message: str) -> None:
    errors = _errors({"epc": block})
    assert errors and message in errors[0]


def test_schema_guard_runs_the_epc_check() -> None:
    from analytics import schema_guard

    errors: List[str] = []
    schema_guard._validate_epc_block({"epc": _block(margin_pct=0.1)}, errors)
    assert errors and "unknown key" in errors[0]
    errors = []
    schema_guard._validate_epc_block({"project": {}}, errors)
    assert errors == []


# ── EPC-only detection and result entries ──────────────────────────────────────


def test_epc_only_detection() -> None:
    assert is_epc_only_scenario({"epc": _block()})
    assert is_epc_only_scenario({"epc": _block(), "metadata": {"version": "1"}})
    assert not is_epc_only_scenario({"epc": _block(), "project": {}})
    assert not is_epc_only_scenario({"project": {}})
    assert not is_epc_only_scenario(None)
    raw = yaml.safe_load(EPC_ONLY_SCENARIO.read_text(encoding="utf-8"))
    assert is_epc_only_scenario(raw)
    operating = yaml.safe_load(OPERATING_SCENARIO.read_text(encoding="utf-8"))
    assert not is_epc_only_scenario(operating)


def test_result_entry_carries_every_margin_figure() -> None:
    config = {"epc": _block()}
    entry = epc_margin_result(config)
    assert entry is not None and entry["status"] == STATUS_RUN
    direct = compute_epc_margin(config)
    assert entry["gross_margin"] == pytest.approx(direct.gross_margin)
    assert entry["total_cost"] == pytest.approx(850_000)
    assert entry["gross_margin"] == pytest.approx(150_000)
    assert entry["peak_working_capital"] == pytest.approx(direct.peak_working_capital)
    assert entry["monthly_net_cashflow"] == direct.monthly_net_cashflow
    assert epc_margin_result({"project": {}}) is None


def test_epc_only_result_success_and_failure() -> None:
    ok = epc_only_result({"epc": _block()}, "x.yaml")
    assert ok["status"] == "success"
    assert ok["scenario_kind"] == "epc_only"
    assert ok["config_path"] == "x.yaml"
    assert ok["epc_margin"]["status"] == STATUS_RUN
    bad = epc_only_result({"epc": _block(construction_months=0)}, "x.yaml")
    assert bad["status"] == "error"
    assert "construction_months" in bad["error"]
    assert bad["epc_margin"]["status"] == STATUS_FAILED


# ── the pipeline, for an operating scenario that declares the block ────────────


def _operating_with_block(tmp_path: Path, block: Any) -> Path:
    raw = copy.deepcopy(yaml.safe_load(OPERATING_SCENARIO.read_text(encoding="utf-8")))
    if block is not None:
        raw["epc"] = block
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_pipeline_adds_nothing_without_the_block(tmp_path: Path) -> None:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced

    result = run_v14_pipeline_enhanced(str(_operating_with_block(tmp_path, None)))
    assert result["status"] == "success"
    assert "epc_margin" not in result


def test_pipeline_reports_the_margin_beside_unchanged_figures(tmp_path: Path) -> None:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced

    base = run_v14_pipeline_enhanced(str(_operating_with_block(tmp_path, None)))
    result = run_v14_pipeline_enhanced(str(_operating_with_block(tmp_path, _block())))
    assert result["status"] == "success"
    entry = result["epc_margin"]
    assert entry["status"] == STATUS_RUN
    assert entry["gross_margin"] == pytest.approx(150_000)
    for key in ("kpis", "annual_rows", "debt_result", "equity_distribution"):
        assert result[key] == base[key], key


def test_pipeline_preflight_refuses_a_bad_block(tmp_path: Path) -> None:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced

    path = _operating_with_block(tmp_path, _block(margin_pct=0.1))
    with pytest.raises(Exception, match="epc has unknown key"):
        run_v14_pipeline_enhanced(str(path))


def test_pipeline_with_validation_off_lists_a_bad_block_and_keeps_the_figures(
    tmp_path: Path,
) -> None:
    """Write the figures, list the failure (owner ruling 2026-11-16)."""
    from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced

    base = run_v14_pipeline_enhanced(
        str(_operating_with_block(tmp_path, None)), validation_mode="off"
    )
    result = run_v14_pipeline_enhanced(
        str(_operating_with_block(tmp_path, _block(construction_months=0))),
        validation_mode="off",
    )
    assert result["status"] == "success"
    assert result["epc_margin"]["status"] == STATUS_FAILED
    assert "construction_months" in result["epc_margin"]["reason"]
    assert result["kpis"] == base["kpis"]


# ── an EPC-only scenario through the main CLI ──────────────────────────────────


def _run_cli(config: Path, tmp_path: Path, write_artifacts: bool = False) -> None:
    rfp.cli.__wrapped__(
        OmegaConf.create(
            {
                "config": str(config),
                "validation_mode": "strict",
                "validation_modules": None,
                "export_dir": str(tmp_path / "out"),
                "write_artifacts": write_artifacts,
            }
        )
    )


def test_main_cli_runs_the_committed_epc_only_scenario(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_cli(EPC_ONLY_SCENARIO, tmp_path, write_artifacts=True)
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "success"
    assert out["scenario_kind"] == "epc_only"
    raw = yaml.safe_load(EPC_ONLY_SCENARIO.read_text(encoding="utf-8"))
    direct = compute_epc_margin(raw)
    assert out["epc_margin"]["gross_margin"] == pytest.approx(direct.gross_margin)
    assert out["epc_margin"]["peak_working_capital"] == pytest.approx(
        direct.peak_working_capital
    )
    written = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert written == out


def test_main_cli_exits_1_on_a_bad_epc_only_scenario(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "epc_only.yaml"
    path.write_text(yaml.safe_dump({"epc": _block(construction_months=0)}))
    with pytest.raises(SystemExit) as info:
        _run_cli(path, tmp_path)
    assert info.value.code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "error"
    assert "construction_months" in out["error"]


# ── #1782 review follow-ups: the EPC-only route keeps #1760's run rules ─────────


def _run_cli_with(config: Path, tmp_path: Path, **extra: Any) -> None:
    cfg = {
        "config": str(config),
        "validation_mode": "strict",
        "validation_modules": None,
        "export_dir": str(tmp_path / "out"),
        "write_artifacts": True,
    }
    cfg.update(extra)
    rfp.cli.__wrapped__(OmegaConf.create(cfg))


def test_epc_only_run_lists_every_emitter_as_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from analytics.emit_selection import EMIT_FLAGS

    _run_cli_with(EPC_ONLY_SCENARIO, tmp_path)
    out = json.loads(capsys.readouterr().out)
    assert set(out["emitters"]) == set(EMIT_FLAGS)
    for entry in out["emitters"].values():
        assert entry["status"] == "not_run"
        assert entry["reason"] == rfp.EPC_ONLY_EMITTER_REASON


def test_epc_only_run_keeps_a_switch_turned_off_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_cli_with(EPC_ONLY_SCENARIO, tmp_path, emit_grid_screen=False)
    out = json.loads(capsys.readouterr().out)
    assert out["emitters"]["emit_grid_screen"]["status"] == "off"


def test_epc_only_run_with_emit_all_off_lists_no_emitters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_cli_with(EPC_ONLY_SCENARIO, tmp_path, emit_all=False)
    out = json.loads(capsys.readouterr().out)
    assert "emitters" not in out


def test_epc_only_run_refuses_a_bad_switch(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="emit_all must be true, false or null"):
        _run_cli_with(EPC_ONLY_SCENARIO, tmp_path, emit_all="banana")
    assert not (tmp_path / "out" / "summary.json").exists()


def test_epc_only_summary_carries_a_run_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_cli_with(EPC_ONLY_SCENARIO, tmp_path)
    out = json.loads(capsys.readouterr().out)
    assert out["run_manifest"]["config_sha256"]
    assert json.loads((tmp_path / "out" / "summary.json").read_text()) == out


def test_epc_only_summary_follows_run_scoping(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_cli_with(EPC_ONLY_SCENARIO, tmp_path, run_scoped=True, run_id="probe")
    capsys.readouterr()
    assert not (tmp_path / "out" / "summary.json").exists()
    assert list((tmp_path / "out").rglob("summary.json"))


def test_a_failed_epc_only_run_leaves_no_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "summary.json").write_text('{"from": "an earlier run"}')
    path = tmp_path / "epc_only.yaml"
    path.write_text(yaml.safe_dump({"epc": _block(construction_months=0)}))
    with pytest.raises(SystemExit):
        _run_cli_with(path, tmp_path)
    capsys.readouterr()
    assert not (out_dir / "summary.json").exists()


def test_an_unreadable_file_falls_through_to_the_pipeline(tmp_path: Path) -> None:
    from omegaconf import OmegaConf as OC

    missing = tmp_path / "missing.yaml"
    assert rfp._run_epc_only_scenario(OC.create({}), str(missing)) is False
    bad = tmp_path / "bad.yaml"
    bad.write_text("epc: [unclosed\n")
    assert rfp._run_epc_only_scenario(OC.create({}), str(bad)) is False


def test_a_cost_total_that_is_not_finite_is_refused() -> None:
    block = _block(cost={"a_usd": 1.7e308, "b_usd": 1.7e308})
    with pytest.raises(ValueError, match="not finite"):
        compute_epc_margin({"epc": block})


def test_a_null_irr_carries_its_reason() -> None:
    from finance.epc_margin import IRR_NOTE

    raw = yaml.safe_load(EPC_ONLY_SCENARIO.read_text(encoding="utf-8"))
    entry = epc_margin_result(raw)
    assert entry is not None and entry["annualized_irr"] is None
    assert entry["irr_note"] == IRR_NOTE
    assert "irr_note" not in (epc_margin_result({"epc": _block()}) or {})


# ── #2698 K1: a stated kind decides the route, whatever registers sit beside it ─────


REGISTERS: dict[str, Any] = {
    "governance_profile": "global_scenario_default",
    "evidence_register": {"entries": {}},
    "development_readiness": {"items": []},
    "trade_finance": {"enabled": False},
}


def _epc_only_scenarios() -> dict[str, dict[str, Any]]:
    """The committed EPC-only scenario, and a second contract with other terms."""
    return {
        "committed": yaml.safe_load(EPC_ONLY_SCENARIO.read_text(encoding="utf-8")),
        "second": {
            "scenario_kind": "epc_only",
            "epc": _block(contract_value_usd=2_000_000, construction_months=15),
        },
    }


@pytest.mark.parametrize("name", ["committed", "second"])
@pytest.mark.parametrize("register", sorted(REGISTERS))
def test_a_register_does_not_change_the_route_or_the_figures(
    name: str, register: str
) -> None:
    config = _epc_only_scenarios()[name]
    with_register = {**config, register: REGISTERS[register]}
    assert is_epc_only_scenario(with_register)
    before = epc_only_result(config, "x.yaml")
    after = epc_only_result(with_register, "x.yaml")
    assert before["status"] == after["status"] == "success"
    assert after["epc_margin"] == before["epc_margin"]
    assert after["blocks_not_evaluated"] == [register]
    assert "blocks_not_evaluated" not in before


@pytest.mark.parametrize("name", ["committed", "second"])
def test_main_cli_runs_an_epc_only_scenario_that_carries_registers(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "with_registers.yaml"
    path.write_text(yaml.safe_dump({**_epc_only_scenarios()[name], **REGISTERS}))
    _run_cli_with(path, tmp_path)
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "success"
    assert out["blocks_not_evaluated"] == sorted(REGISTERS)


@pytest.mark.parametrize("block", ["project", "tariff", "Financing_Terms", "resource"])
def test_a_stated_kind_that_the_scenario_contradicts_is_refused(
    block: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "contradiction.yaml"
    path.write_text(
        yaml.safe_dump({"scenario_kind": "epc_only", "epc": _block(), block: {}})
    )
    with pytest.raises(SystemExit) as info:
        _run_cli_with(path, tmp_path)
    assert info.value.code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "error"
    assert block in out["error"] and "operating block" in out["error"]


def test_a_stated_kind_without_an_epc_block_is_refused() -> None:
    out = epc_only_result({"scenario_kind": "epc_only"}, "x.yaml")
    assert out["status"] == "error"
    assert "no epc block" in out["error"]


def test_an_unknown_kind_is_named_by_pre_flight() -> None:
    from analytics import schema_guard

    config = {"scenario_kind": "epc-only", "epc": _block()}
    assert not is_epc_only_scenario(config)
    errors: list[str] = []
    schema_guard._validate_epc_block(config, errors)
    assert errors == ["scenario_kind must be 'epc_only' or left out; got 'epc-only'."]


def test_every_operating_scenario_still_takes_the_operating_route() -> None:
    epc_only = set()
    for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml")):
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if is_epc_only_scenario(document):
                epc_only.add(path.name)
    assert epc_only == {EPC_ONLY_SCENARIO.name}


# ── #2698 K2: every shared tool knows the kind ──────────────────────────────────────


@pytest.mark.parametrize("name", ["committed", "second"])
@pytest.mark.parametrize("mode", ["strict", "off"])
def test_the_shared_pipeline_says_the_operating_model_does_not_apply(
    name: str, mode: str
) -> None:
    from analytics.pipeline_v14_enhanced import (
        ScenarioNotApplicableError,
        run_v14_pipeline,
    )

    with pytest.raises(ScenarioNotApplicableError, match="construction-only scenario"):
        run_v14_pipeline(_epc_only_scenarios()[name], validation_mode=mode)


def test_the_shared_pipeline_refuses_the_committed_file_by_kind() -> None:
    from analytics.pipeline_v14_enhanced import (
        ScenarioNotApplicableError,
        run_v14_pipeline,
    )

    with pytest.raises(ScenarioNotApplicableError):
        run_v14_pipeline(str(EPC_ONLY_SCENARIO))


def test_a_contradictory_kind_is_an_error_and_not_a_kind_of_its_own() -> None:
    from analytics.pipeline_v14_enhanced import (
        PipelineValidationError,
        ScenarioNotApplicableError,
        run_v14_pipeline,
    )

    config = {"scenario_kind": "epc_only", "epc": _block(), "project": {}}
    with pytest.raises(PipelineValidationError, match="operating block") as info:
        run_v14_pipeline(config)
    assert not isinstance(info.value, ScenarioNotApplicableError)


def _write_batch(folder: Path, names: List[str]) -> None:
    folder.mkdir()
    for name in names:
        (folder / f"{name}.yaml").write_text(
            yaml.safe_dump(_epc_only_scenarios()[name]), encoding="utf-8"
        )


@pytest.mark.parametrize("parallel", [False, True])
def test_the_batch_comparison_lists_the_kind_apart_from_failures(
    tmp_path: Path, parallel: bool
) -> None:
    from analytics.scenario_analytics import ScenarioAnalytics
    from finance.epc_margin import NOT_APPLICABLE_REASON

    folder = tmp_path / "batch"
    _write_batch(folder, ["committed", "second"])
    text = OPERATING_SCENARIO.read_text(encoding="utf-8")
    for index in range(3):
        (folder / f"operating_{index}.yaml").write_text(text, encoding="utf-8")
    summary, _, meta = ScenarioAnalytics(scenarios_dir=folder, parallel=parallel).run()
    assert sorted(meta.successful) == ["operating_0", "operating_1", "operating_2"]
    assert meta.failed == []
    assert sorted(meta.not_applicable) == ["committed", "second"]
    listed = meta.batch_summary["not_applicable_scenarios"]
    assert {item["reason"] for item in listed} == {NOT_APPLICABLE_REASON}
    assert not {"committed", "second"} & set(summary.index)


def test_a_batch_of_only_this_kind_says_so(tmp_path: Path) -> None:
    from analytics.scenario_analytics import ScenarioAnalytics

    folder = tmp_path / "batch"
    _write_batch(folder, ["committed", "second"])
    with pytest.raises(RuntimeError, match="No scenario to compare"):
        ScenarioAnalytics(scenarios_dir=folder).run()


# ── #2698 K3 and K4: labels travel, payment terms are never assumed ─────────────────


def test_the_scenario_status_travels_with_the_margin() -> None:
    raw = _epc_only_scenarios()["committed"]
    entry = epc_only_result(raw, "x.yaml")["epc_margin"]
    assert entry["scenario_review_status"] == raw["metadata"]["review_status"]
    assert entry["scenario_review_status"].startswith("Illustrative")
    second = _epc_only_scenarios()["second"]
    assert "scenario_review_status" not in epc_only_result(second, "x")["epc_margin"]
    second["metadata"] = {"review_status": "Contract signed"}
    entry = epc_only_result(second, "x.yaml")["epc_margin"]
    assert entry["scenario_review_status"] == "Contract signed"


@pytest.mark.parametrize("name", ["committed", "second"])
def test_missing_payment_terms_are_refused(name: str) -> None:
    config = _epc_only_scenarios()[name]
    del config["epc"]["payment_schedule"]
    assert "epc.payment_schedule is required" in _errors(config)[0]
    out = epc_only_result(config, "x.yaml")
    assert out["status"] == "error"
    assert "epc.payment_schedule is required" in out["error"]


@pytest.mark.parametrize("name", ["committed", "second"])
def test_an_assumed_cost_spread_is_labelled(name: str) -> None:
    config = _epc_only_scenarios()[name]
    entry = epc_only_result(config, "x.yaml")["epc_margin"]
    assert entry["cost_timing"] == "even_spread_assumed"
    assert "spread evenly" in entry["cost_timing_note"]
    config["epc"]["cost_schedule"] = [
        {"month": 1, "pct": 0.7},
        {"month": 9, "pct": 0.3},
    ]
    declared = epc_only_result(config, "x.yaml")["epc_margin"]
    assert declared["cost_timing"] == "declared"
    assert "cost_timing_note" not in declared
    assert declared["peak_working_capital"] > entry["peak_working_capital"]


# ── #2698 K5: the cost-overrun table and the short report ───────────────────────────


def test_the_overrun_table_uses_only_the_cases_the_scenario_lists() -> None:
    second = _epc_only_scenarios()["second"]
    table = epc_only_result(second, "x.yaml")["epc_margin"]["cost_overrun"]
    # price 2.0M, cost 0.85M
    assert table["break_even_overrun_pct"] == pytest.approx(1_150_000 / 850_000)
    assert table["cases"] == []
    second["epc"]["cost_overrun_cases"] = [0.5, 0.1]
    cases = epc_only_result(second, "x.yaml")["epc_margin"]["cost_overrun"]["cases"]
    assert [case["overrun_pct"] for case in cases] == [0.1, 0.5]
    assert cases[0]["total_cost"] == pytest.approx(935_000)
    assert cases[0]["gross_margin"] == pytest.approx(1_065_000)
    assert cases[1]["gross_margin_pct"] == pytest.approx(725_000 / 2_000_000)


def test_the_committed_scenario_loses_its_margin_at_the_break_even_overrun() -> None:
    raw = _epc_only_scenarios()["committed"]
    base = compute_epc_margin(raw)
    table = epc_only_result(raw, "x.yaml")["epc_margin"]["cost_overrun"]
    assert table["break_even_overrun_pct"] == pytest.approx(0.125)
    raw["epc"]["cost_overrun_cases"] = [table["break_even_overrun_pct"]]
    case = epc_only_result(raw, "x.yaml")["epc_margin"]["cost_overrun"]["cases"][0]
    assert case["gross_margin"] == pytest.approx(0.0, abs=1e-6)
    assert case["peak_working_capital"] > base.peak_working_capital


@pytest.mark.parametrize(
    "cases", [[], "10%", 0.1, [0.1, 0.1], [-0.1], [0], [True], [float("nan")]]
)
def test_a_bad_overrun_list_is_refused(cases: Any) -> None:
    errors = _errors({"epc": _block(cost_overrun_cases=cases)})
    assert errors and "cost_overrun_cases" in errors[0]


@pytest.mark.parametrize("name", ["committed", "second"])
def test_main_cli_writes_the_margin_report(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = {**_epc_only_scenarios()[name], "governance_profile": "p"}
    config["epc"]["cost_overrun_cases"] = [0.1]
    config["epc"]["description"] = "Supply <contract>"
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    _run_cli_with(path, tmp_path)
    out = json.loads(capsys.readouterr().out)
    html = (tmp_path / "out" / "epc_margin_report.html").read_text(encoding="utf-8")
    text = " ".join(re.sub(r"<[^>]+>", " ", html).split())
    margin = out["epc_margin"]
    assert "Supply &lt;contract&gt;" in html
    assert f"${margin['gross_margin']:,.0f}" in text
    assert f"${margin['cost_overrun']['cases'][0]['gross_margin']:,.0f}" in text
    assert "costs are spread evenly" in text
    assert "carries governance_profile" in text
    assert out["run_manifest"]["config_sha256"] in text
    assert ("Illustrative" in text) == (name == "committed")


def test_a_contract_priced_at_a_loss_says_so() -> None:
    from app.reports.epc_margin_report import render_epc_margin_report

    result = epc_only_result({"epc": _block(contract_value_usd=800_000)}, "x.yaml")
    html = render_epc_margin_report(result, "loss")
    assert "does not cover the stated cost" in html
    failed = epc_only_result({"epc": _block(construction_months=0)}, "x.yaml")
    with pytest.raises(ValueError, match="no construction margin to report"):
        render_epc_margin_report(failed, "failed")


def test_a_failed_run_leaves_no_earlier_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "epc_margin_report.html").write_text("an earlier run")
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({"epc": _block(construction_months=0)}))
    with pytest.raises(SystemExit):
        _run_cli_with(path, tmp_path)
    capsys.readouterr()
    assert not (out_dir / "epc_margin_report.html").exists()


def test_an_unknown_kind_is_refused_without_an_epc_block(tmp_path: Path) -> None:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline

    raw = yaml.safe_load(OPERATING_SCENARIO.read_text(encoding="utf-8"))
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump({**raw, "scenario_kind": "operating"}))
    with pytest.raises(Exception, match="scenario_kind must be 'epc_only'"):
        run_v14_pipeline(str(path))


@pytest.mark.parametrize("name", ["committed", "second"])
def test_an_override_is_never_blamed_on_the_scenario(name: str, tmp_path: Path) -> None:
    """The override gateways ask about the scenario as written, before they change it."""
    from analytics.evaluate_scenario import evaluate_with_overrides as by_path
    from analytics.evaluation_v14 import evaluate_scenario_from_dict
    from analytics.evaluation_v14 import evaluate_with_overrides as by_config
    from analytics.pipeline_v14_enhanced import ScenarioNotApplicableError

    config = _epc_only_scenarios()[name]
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    overrides = {"fx": {"start_lkr_per_usd": 350.0}}
    with pytest.raises(ScenarioNotApplicableError):
        by_config(raw_config=config, overrides=overrides)
    with pytest.raises(ScenarioNotApplicableError):
        by_config(path, overrides)
    with pytest.raises(ScenarioNotApplicableError):
        evaluate_scenario_from_dict(config, overrides)
    with pytest.raises(ScenarioNotApplicableError):
        by_path(str(path), overrides)
