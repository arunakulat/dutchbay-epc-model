"""Supplied cost registers for any scenario (#2226, #2698 item 13). Invented prices only."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

import analytics.cost_package_registers as cpr
from analytics.run_intake import (
    build_intake_record,
    load_intake_catalog,
    render_intake_html,
    synthetic_submission,
)

ROOT = Path(__file__).resolve().parents[2]
TODAY = date(2026, 12, 24)
LENDER = "dutchbay_lendercase_2025Q4.yaml"
MULLIKULAM = "mullikulam_2x50mw_mannar.yaml"
BLUE_WHALE = "blue_whale_wind_lot5b_2026.yaml"
HYBRID = "dutchbay_hybrid_bess_2025Q4.yaml"


def scenario(name: str) -> dict[str, Any]:
    return dict(yaml.safe_load((ROOT / "scenarios" / name).read_text("utf-8")))


def line(package: int, **changes: Any) -> dict[str, Any]:
    row = {
        "line_id": f"line_{package}",
        "package": package,
        "status": "admitted_register",
        "ledger": "physical_capex",
        "physical_asset_id": f"asset_{package}",
        "asset_scope": "shared_infrastructure",
        "component_id": "component",
        "event_id": "delivery",
        "event_year": 2027,
        "event_date": "2027-03-01",
        "coverage_ids": [f"cover_{package}"],
        "quantity": "4",
        "quantity_unit": "lot",
        "native_rate": "1000000",
        "rate_unit": "lot",
        "currency": "USD",
        "amount_native": "4000000",
        "price_vintage_date": "2026-06-01",
        "price_basis_id": "fixed",
        "evidence_locator": "invented, page 1",
        "evidence_source_date": "2026-06-01",
        "incoterm": "not_applicable",
        "incoterm_named_place": None,
        "incoterm_edition": None,
        "exclusions": [],
        "adjustment_basis_id": "none",
        "uncertainty_basis_id": "none",
        "owner_allocations": [{"owner": "spv", "share": "1"}],
    }
    return row | changes


def register(
    package: int, name: str, replaces: list[tuple[str, float]], *lines: dict[str, Any]
) -> dict[str, Any]:
    rows = list(lines) or [line(package)]
    return {
        "schema": cpr.REGISTER_SCHEMA,
        "package": package,
        "scenario": name,
        "owner": "spv",
        "valid_until": "2027-06-30",
        "replaces": [{"line": x, "amount_usd": y} for x, y in replaces],
        "expected_coverage": [
            {
                "physical_asset_id": r["physical_asset_id"],
                "event_year": r["event_year"],
                "coverage_id": c,
            }
            for r in rows
            for c in r["coverage_ids"]
        ],
        "lines": rows,
    }


def make_record(
    folder: Path, name: str, registers: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    catalog = load_intake_catalog()
    submission = synthetic_submission(catalog, name)
    for field, content in registers.items():
        path = folder / f"{field}.yaml"
        path.write_text(yaml.safe_dump(content), encoding="utf-8")
        submission["answers"][field] = {
            "status": "provided",
            "value": {
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            },
        }
    return build_intake_record(submission, catalog=catalog)


def load(
    folder: Path, name: str, registers: dict[str, dict[str, Any]]
) -> tuple[cpr.SuppliedRegister, ...]:
    return cpr.load_supplied_registers(
        make_record(folder, name, registers), name, checked_on=TODAY
    )


FOUNDATION = "capex.breakdown.foundation_usd"
CIVIL = "cost_packages.civil"


@pytest.mark.parametrize("name", [LENDER, MULLIKULAM])
def test_a_register_replaces_its_line_and_reports_before_and_after(
    tmp_path: Path, name: str
) -> None:
    config = scenario(name)
    before = deepcopy(config)
    old = config["capex"]["breakdown"]["foundation_usd"]
    regs = load(tmp_path, name, {CIVIL: register(3, name, [(FOUNDATION, old)])})
    repriced, rows = cpr.reprice_config(config, regs)
    assert repriced["capex"]["breakdown"]["foundation_usd"] == 4_000_000
    assert repriced["capex"]["usd_total"] == pytest.approx(
        config["capex"]["usd_total"] - old + 4_000_000
    )
    assert rows[0]["replaced_usd"] == old and rows[0]["supplied_usd"] == 4_000_000

    result = cpr.cost_package_result(config, regs, scenario_file=name)
    assert config == before
    status = {r["package"]: r["status"] for r in result["packages"]}
    assert status == {n: cpr.PLACEHOLDER for n in range(1, 16)} | {3: cpr.SUPPLIED}
    assert result["finance_eligible"] is False
    assert result["owner_approval"] == "not given"
    irr = result["results"]["project_irr"]
    # The replaced foundation cost is above 4 million in one project and below in the other.
    assert (irr["change"] > 0) == (old > 4_000_000)
    assert irr["change"] == pytest.approx(irr["repriced"] - irr["scenario"])


def test_the_repriced_results_equal_the_same_change_made_by_hand(
    tmp_path: Path,
) -> None:
    from analytics.evaluation_v14 import evaluate_with_overrides

    regs = load(
        tmp_path,
        MULLIKULAM,
        {CIVIL: register(3, MULLIKULAM, [(FOUNDATION, 1_028_800)])},
    )
    config = scenario(MULLIKULAM)
    result = cpr.cost_package_result(config, regs, scenario_file=MULLIKULAM)
    config["capex"]["breakdown"]["foundation_usd"] = 6_000_000
    config["capex"]["usd_total"] = 63_100_000 - 1_028_800 + 4_000_000
    kpis = evaluate_with_overrides(raw_config=config)
    for metric in ("project_irr", "equity_irr", "min_dscr", "project_npv"):
        assert result["results"][metric]["repriced"] == pytest.approx(kpis[metric])


def test_a_split_plant_reprices_only_the_named_technology(tmp_path: Path) -> None:
    config = scenario(HYBRID)
    name = "generation.technologies.bess_1.capex_usd"
    old = config["generation"]["technologies"]["bess_1"]["capex_usd"]
    field = "cost_packages.bess_equipment"
    regs = load(tmp_path, HYBRID, {field: register(6, HYBRID, [(name, old)])})
    repriced, _ = cpr.reprice_config(config, regs)
    techs = repriced["generation"]["technologies"]
    assert techs["bess_1"]["capex_usd"] == 4_000_000
    assert sum(t["capex_usd"] for t in techs.values()) == pytest.approx(
        repriced["capex"]["usd_total"]
    )


def test_running_costs_keep_their_currency_split(tmp_path: Path) -> None:
    config = scenario(BLUE_WHALE)
    fx = config["fx"]["start_lkr_per_usd"]
    fee = line(
        8,
        ledger="physical_opex",
        quantity="1",
        native_rate=str(int(100_000 * fx)),
        amount_native=str(int(100_000 * fx)),
        currency="LKR",
    )
    target = "opex.currency_split.components.wind_om"
    regs = load(
        tmp_path,
        BLUE_WHALE,
        {
            "cost_packages.wind_service": register(
                8, BLUE_WHALE, [(target, 150_000)], fee
            )
        },
    )
    opex = cpr.reprice_config(config, regs)[0]["opex"]
    part = opex["currency_split"]["components"][0]
    assert opex["usd_per_year"] == pytest.approx(450_000, abs=0.01)
    assert part["usd_per_year"] == pytest.approx(300_000, abs=0.01)
    # 200,000 dollars stay at 70% US dollars; the 100,000 dollars supplied are in rupees.
    assert part["usd_share"] == pytest.approx(140_000 / 300_000)


def test_only_the_owners_share_counts(tmp_path: Path) -> None:
    shared = line(
        3,
        owner_allocations=[
            {"owner": "spv", "share": "0.25"},
            {"owner": "x", "share": "0.75"},
        ],
    )
    regs = load(
        tmp_path,
        MULLIKULAM,
        {CIVIL: register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)], shared)},
    )
    repriced, rows = cpr.reprice_config(scenario(MULLIKULAM), regs)
    assert rows[0]["supplied_usd"] == 1_000_000
    assert repriced["capex"]["usd_total"] == 63_100_000


def test_a_register_with_an_unpriced_line_is_held_and_changes_nothing(
    tmp_path: Path,
) -> None:
    held = line(
        3,
        line_id="waiting",
        event_id="later",
        coverage_ids=["cover_later"],
        status="held",
        amount_native=None,
        native_rate=None,
        owner_allocations=[],
    )
    regs = load(
        tmp_path,
        MULLIKULAM,
        {CIVIL: register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)], line(3), held)},
    )
    result = cpr.cost_package_result(
        scenario(MULLIKULAM), regs, scenario_file=MULLIKULAM
    )
    row = result["packages"][2]
    assert row["status"] == cpr.HELD and "waiting" in row["reason"]
    assert result["replaced_lines"] == []
    assert result["scenario_config_sha256"] == result["repriced_config_sha256"]


def _edit(**changes: Any) -> Callable[[dict[str, Any]], None]:
    return lambda reg: reg.update(changes)


def _edit_line(**changes: Any) -> Callable[[dict[str, Any]], None]:
    return lambda reg: reg["lines"][0].update(changes)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_edit(valid_until="2026-12-23"), "expired on 2026-12-23"),
        (_edit(valid_until=None), "valid_until"),
        (_edit(scenario=LENDER), "is for scenario"),
        (_edit(package=4), "is for package 4"),
        (_edit(replaces=[]), "must name the scenario cost it replaces"),
        (_edit(owner="someone"), "gives no share to owner"),
        (_edit(expected_coverage=[]), "expected_coverage"),
        (_edit_line(package=4), "belongs to package 4"),
        (_edit_line(ledger="physical_opex"), "allows physical_capex"),
        (_edit_line(amount_native="4000001"), "differs from exact quantity"),
        (_edit_line(price_vintage_date="2027-01-01"), "in the future"),
        (_edit_line(quantity=None), "line_3|missing"),
        (_edit_line(status="synthetic"), "synthetic relabeling refused"),
    ],
)
def test_an_unusable_register_is_refused_by_name(
    tmp_path: Path, change: Callable[[dict[str, Any]], None], message: str
) -> None:
    content = register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)])
    change(content)
    with pytest.raises(cpr.CostPackageError, match=message) as caught:
        load(tmp_path, MULLIKULAM, {CIVIL: content})
    assert "cost package 3 (Foundations, civil works and access)" in str(caught.value)


def test_a_file_changed_after_the_answer_is_refused(tmp_path: Path) -> None:
    content = register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)])
    record = make_record(tmp_path, MULLIKULAM, {CIVIL: content})
    (tmp_path / f"{CIVIL}.yaml").write_text("changed: true", encoding="utf-8")
    with pytest.raises(cpr.CostPackageError, match="cost package 3 .*sha256 mismatch"):
        cpr.load_supplied_registers(record, MULLIKULAM, checked_on=TODAY)


def test_a_cost_in_two_registers_is_refused(tmp_path: Path) -> None:
    twin = line(
        4, coverage_ids=["cover_3"], physical_asset_id="asset_3", event_id="other"
    )
    with pytest.raises(
        cpr.CostPackageError, match="package 4 .*package 3 .*both count"
    ):
        load(
            tmp_path,
            MULLIKULAM,
            {
                CIVIL: register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)]),
                "cost_packages.erection": register(
                    4, MULLIKULAM, [("capex.breakdown.erection_usd", 1_000_000)], twin
                ),
            },
        )


DELIVERED = ["CPT", "CIP", "CFR", "CIF", "DAP", "DPU", "DDP"]
TOWER = "cost_packages.tower"
SEPARATE = {
    2: ("cost_packages.logistics", "physical_capex", DELIVERED),
    11: ("cost_packages.import_cost", "statutory", ["DDP"]),
}


def _delivered_pair(
    name: str, package: int, term: str, **price: Any
) -> dict[str, dict[str, Any]]:
    """A supply price on ``term``, beside a separate transport or charge register."""
    field, ledger, _ = SEPARATE[package]
    supply = line(
        1,
        incoterm=term,
        incoterm_named_place="Site",
        incoterm_edition="2020",
        **price,
    )
    return {
        TOWER: register(1, name, [(FOUNDATION, 1_000_000)], supply),
        field: register(
            package, name, [(FOUNDATION, 1_000_000)], line(package, ledger=ledger)
        ),
    }


@pytest.mark.parametrize("package", [2, 11])
@pytest.mark.parametrize("name", [MULLIKULAM, "blue_whale_wind_lot5b_2026.yaml"])
def test_a_delivered_price_and_a_register_for_the_same_charge_are_refused(
    tmp_path: Path, name: str, package: int
) -> None:
    included = SEPARATE[package][2]
    for term in ["EXW", "FCA", "FAS", "FOB", *DELIVERED]:
        folder = tmp_path / term
        folder.mkdir()
        pair = _delivered_pair(name, package, term)
        if term not in included:
            assert len(load(folder, name, pair)) == 2
            continue
        with pytest.raises(
            cpr.CostPackageError,
            match=f"line_1 is quoted {term}, which already includes .*line_{package}",
        ):
            load(folder, name, pair)


@pytest.mark.parametrize("package", [2, 11])
def test_a_delivered_price_that_leaves_the_charge_out_is_accepted(
    tmp_path: Path, package: int
) -> None:
    said = _delivered_pair(MULLIKULAM, package, "DDP", exclusions=[f"line_{package}"])
    assert len(load(tmp_path, MULLIKULAM, said)) == 2
    other = _delivered_pair(MULLIKULAM, package, "DDP", exclusions=["VAT"])
    with pytest.raises(cpr.CostPackageError, match="leaves it out, add line_"):
        load(tmp_path, MULLIKULAM, other)


def test_two_registers_cannot_replace_more_than_the_line_holds(tmp_path: Path) -> None:
    regs = load(
        tmp_path,
        MULLIKULAM,
        {
            CIVIL: register(3, MULLIKULAM, [(FOUNDATION, 2_000_000)]),
            "cost_packages.erection": register(
                4, MULLIKULAM, [(FOUNDATION, 1_500_000)]
            ),
        },
    )
    with pytest.raises(
        cpr.CostPackageError, match="package 4 .*1,028,800.00 US dollars left"
    ):
        cpr.reprice_config(scenario(MULLIKULAM), regs)


@pytest.mark.parametrize(
    ("name", "changes", "message"),
    [
        (BLUE_WHALE, {"price_vintage_date": "2025-06-01"}, "are in 2026 prices"),
        (MULLIKULAM, {"currency": "EUR"}, "is in EUR"),
        (
            LENDER,
            {
                "incoterm": "DDP",
                "incoterm_named_place": "Site",
                "incoterm_edition": "2020",
            },
            "includes import charges",
        ),
    ],
)
def test_a_price_on_another_basis_is_refused(
    tmp_path: Path, name: str, changes: dict[str, Any], message: str
) -> None:
    target = next(iter(scenario(name)["capex"]["breakdown"]))
    content = register(
        3, name, [(f"capex.breakdown.{target}", 1_000)], line(3, **changes)
    )
    regs = load(tmp_path, name, {CIVIL: content})
    with pytest.raises(cpr.CostPackageError, match=message):
        cpr.reprice_config(scenario(name), regs)


def test_an_unknown_line_is_refused_with_the_lines_the_scenario_has(
    tmp_path: Path,
) -> None:
    content = register(3, "example_a.yaml", [(FOUNDATION, 1_000)])
    regs = load(tmp_path, "example_a.yaml", {CIVIL: content})
    with pytest.raises(cpr.CostPackageError, match="it has capex.usd_total"):
        cpr.reprice_config(scenario("example_a.yaml"), regs)


def _costed() -> list[str]:
    names = []
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        docs = list(yaml.safe_load_all(path.read_text("utf-8")))
        capex = docs[0].get("capex") if len(docs) == 1 and docs[0] else None
        if isinstance(capex, dict) and capex.get("usd_total"):
            names.append(path.name)
    return names


@pytest.mark.parametrize("name", _costed())
def test_every_committed_scenario_can_be_repriced(tmp_path: Path, name: str) -> None:
    config = scenario(name)
    lines = cpr._CostLines(deepcopy(config)).amounts
    target = max(
        (x for x in lines if not x.startswith("opex.")), key=lambda x: lines[x]
    )
    content = register(
        3,
        name,
        [(target, lines[target])],
        line(3, price_vintage_date=f"{_price_year(config)}-06-01"),
    )
    repriced, _ = cpr.reprice_config(config, load(tmp_path, name, {CIVIL: content}))
    assert repriced["capex"]["usd_total"] == pytest.approx(
        config["capex"]["usd_total"] - lines[target] + 4_000_000
    )


def _price_year(config: dict[str, Any]) -> int:
    capex = config["capex"]
    basis = capex.get("price_basis") or {}
    return int(basis.get("price_year") or capex.get("cost_basis_year") or 2026)


def test_every_question_has_one_package_and_one_blank_register() -> None:
    asked = {f.id for f in load_intake_catalog().fields if f.section == "cost_packages"}
    packages = cpr.load_cost_packages()
    assert len(packages) == 15 and len(asked) == 14
    assert {p.field for p in packages if p.field} == asked
    page = render_intake_html(load_intake_catalog())
    for package in packages:
        path = cpr.template_path(package)
        if path is None:
            assert package.number == 14
            continue
        blank = yaml.safe_load(path.read_text("utf-8"))
        assert set(blank) == cpr._REGISTER_KEYS
        assert blank["package"] == package.number
        assert set(blank["lines"][0]) == set(line(1))
        assert blank["lines"][0]["ledger"] in {x.value for x in package.ledgers}
        assert f'"file": "{path.name}"' in page


def test_a_run_that_did_not_opt_in_opens_no_register(tmp_path: Path) -> None:
    record = make_record(
        tmp_path,
        MULLIKULAM,
        {CIVIL: register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)])},
    )
    (tmp_path / f"{CIVIL}.yaml").unlink()
    result = cpr.unused_register_result(record, scenario_file=MULLIKULAM)
    row = result["packages"][2]
    assert (row["status"], row["reason"]) == (cpr.HELD, cpr.NOT_OPENED)
    assert result["used"] is False and "results" not in result


def test_a_blank_register_is_refused(tmp_path: Path) -> None:
    blank = yaml.safe_load(
        (ROOT / "config/run_intake/cost_package_templates/03_civil.yaml").read_text()
    )
    with pytest.raises(cpr.CostPackageError, match="cost package 3"):
        load(tmp_path, MULLIKULAM, {CIVIL: blank})


def test_the_result_does_not_give_the_file_folder_or_source(tmp_path: Path) -> None:
    regs = load(
        tmp_path,
        MULLIKULAM,
        {CIVIL: register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)])},
    )
    text = json.dumps(
        cpr.cost_package_result(scenario(MULLIKULAM), regs, scenario_file=MULLIKULAM)
    )
    assert str(tmp_path) not in text and "invented, page 1" not in text


def test_a_package_that_changes_no_cost_yet_is_held_with_its_reason(
    tmp_path: Path,
) -> None:
    later = line(7, ledger="lifecycle_capex")
    regs = load(
        tmp_path,
        BLUE_WHALE,
        {"cost_packages.bess_lifecycle": register(7, BLUE_WHALE, [], later)},
    )
    config = scenario(BLUE_WHALE)
    assert cpr.reprice_config(config, regs) == (config, [])
    row = cpr.package_table(regs)[6]
    assert row["status"] == cpr.HELD and "augmentation schedule" in row["reason"]


def test_the_run_setting_is_off_by_default_and_needs_a_record(tmp_path: Path) -> None:
    from omegaconf import OmegaConf

    from run_full_pipeline_v14 import _run_cost_registers

    committed = OmegaConf.load(ROOT / "conf/run_full_pipeline_v14.yaml")
    assert committed.cost_packages.use_registers is False
    assert _run_cost_registers(committed, {"status": "not_submitted"}, "x.yaml") is None
    committed.cost_packages.use_registers = True
    with pytest.raises(ValueError, match="no run_intake.record was given"):
        _run_cost_registers(committed, {"status": "not_submitted"}, "x.yaml")


def test_settings_without_the_block_are_off_and_a_malformed_block_is_refused() -> None:
    from omegaconf import OmegaConf

    from run_full_pipeline_v14 import _run_cost_registers

    status = {"status": "not_submitted"}
    assert _run_cost_registers(OmegaConf.create({}), status, "x.yaml") is None
    for block in (None, {}, [], True, {"use_register": True}):
        cfg = OmegaConf.create({"cost_packages": block})
        with pytest.raises(ValueError, match="only 'use_registers'"):
            _run_cost_registers(cfg, status, "x.yaml")
    cfg = OmegaConf.create({"cost_packages": {"use_registers": "yes"}})
    with pytest.raises(ValueError, match="must be true or false"):
        _run_cost_registers(cfg, status, "x.yaml")


def test_a_run_reports_the_register_and_refuses_a_changed_record(
    tmp_path: Path,
) -> None:
    from omegaconf import OmegaConf

    from run_full_pipeline_v14 import _run_cost_registers

    content = register(3, MULLIKULAM, [(FOUNDATION, 1_000_000)])
    record = make_record(tmp_path, MULLIKULAM, {CIVIL: content})
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    status = {
        "status": "submitted",
        "path": str(path),
        "record_sha256": record["record_sha256"],
    }
    config = str(ROOT / "scenarios" / MULLIKULAM)
    for use in (False, True):
        cfg = OmegaConf.create({"cost_packages": {"use_registers": use}})
        result = _run_cost_registers(cfg, status, config)(config)
        assert result["used"] is use
        assert result["packages"][2]["status"] == (cpr.SUPPLIED if use else cpr.HELD)
    with pytest.raises(ValueError, match="changed during the run"):
        _run_cost_registers(cfg, status | {"record_sha256": "0" * 64}, config)
