"""Supplied bank quotations reach the annexures, labelled and with their files named (#2060).

Every quotation here is a test file written by the test. No bank's text is in this file.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

import app.reports.feasibility_annexures_emit as fae
import run_full_pipeline_v14 as rfp
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.evidence_document import NOT_AVAILABLE
from analytics.run_intake import build_intake_record, synthetic_submission
from analytics.scenario_loader import load_scenario_config
from app.reports.annexure_quotations import (
    NOT_USED_HERE,
    SUPPLIED_QUOTE_LABEL,
    BankQuotationSource,
    RunQuotations,
)
from app.reports.feasibility_annexures_emit import (
    FeasibilityAnnexuresError,
    annexure_files_dir,
    emit_feasibility_annexures_from_pipeline,
    verify_feasibility_annexures_on_disk,
)

REPO = Path(__file__).resolve().parents[2]
TODAY = date(2027, 3, 1)
SECRET = b"SECRET WORDING OF THE TEST QUOTATION"
SCENARIOS = ("dutchbay_lendercase_2025Q4.yaml", "mullikulam_2x50mw_mannar.yaml")
SUPPLIED = "Supplied document, not authenticated"
MISSING = "PLACEHOLDER: document not available"
OPEN = "PLACEHOLDER: question still open"
SCREENED = (
    "trade_finance_core",
    "trade_finance_structures",
    "trade_finance_assessment",
    "trade_finance_postcod",
)


def _document(folder: Path, name: str, terms: dict[str, Any]) -> dict[str, Any]:
    path = folder / "private folder" / f"{name}.pdf"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(SECRET + name.encode())
    return {
        "issuer": "Test Bank",
        "issue_date": "2026-02-01",
        "valid_until": "2099-04-01",
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "terms": terms,
    }


def _confirming_bank(folder: Path) -> dict[str, Any]:
    terms = {"confirmation_fee_annual_pct": 1.5, "intermediary_fee_pct": 0}
    return _document(folder, "bank_offer", terms)


def _record(scenario: str | None, answers: dict[str, Any]) -> dict[str, Any]:
    submission = synthetic_submission(scenario_file=scenario)
    for category, value in answers.items():
        submission["answers"][f"trade_finance.{category}"] = {
            "status": "not_available" if value == NOT_AVAILABLE else "provided",
            "value": value,
        }
    return build_intake_record(submission)


def _inputs(line: float) -> dict[str, Any]:
    common = {
        "quote": "conf/trade_finance_synthetic_2060.json",
        "as_of": "2026-12-02",
        "sized_to": {"wbs_key": "wtg_supply_usd", "shipment_pct_of_line": 20},
    }
    credit = {
        "draw_usd": line / 10,
        "annual_interest_pct": 8,
        "maturity_day": 545,
        "funding_fee_usd": 1_000,
    }
    both = {
        "back_to_back": {
            "upstream_fee_usd": 1_000,
            "downstream_fee_usd": 1_000,
            "intermediary_margin_usd": 1_000,
            "release_day": 545,
        },
        "funded_credit": credit,
    }
    blocks: dict[str, Any] = {
        "trade_finance_core": common,
        "trade_finance_structures": {**common, **both},
        "trade_finance_assessment": {
            **common,
            **both,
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
        "trade_finance_annexure": {"config": "conf/trade_finance_assessment_2060.yaml"},
        "trade_finance_extended_emit": {
            "config": "conf/trade_finance_extended_2060.yaml"
        },
    }
    return {
        name: {
            "evidence_tier": "placeholder",
            "source_reference": "Test placeholder",
            "inputs": inputs,
        }
        for name, inputs in blocks.items()
    }


@pytest.fixture(scope="module", params=SCENARIOS)
def run(request: pytest.FixtureRequest) -> tuple[str, Any, dict[str, Any]]:
    name = request.param
    config = load_scenario_config(REPO / "scenarios" / name)
    config[fae.SCENARIO_INPUTS_KEY] = _inputs(
        config["capex"]["breakdown"]["wtg_supply_usd"]
    )
    return (
        name,
        evaluate_with_overrides(raw_config=config, return_full_result=True),
        config,
    )


def _emit(run: Any, out: Path, *selected: str, answers: dict[str, Any] | None) -> Any:
    name, result, config = run
    quotations = (
        None
        if answers is None
        else RunQuotations.from_record(_record(name, answers), name, checked_on=TODAY)
    )
    return emit_feasibility_annexures_from_pipeline(
        result,
        config,
        out,
        selected_annexures=selected,
        scenario_file=REPO / "scenarios" / name,
        quotations=quotations,
    )[1]


def _result(out: Path, annexure_id: str) -> Any:
    path = annexure_files_dir(out) / annexure_id / "annexure.json"
    return json.loads(path.read_text("utf-8"))


def test_a_supplied_quotation_sets_the_fee_the_label_and_the_file_record(
    run: Any, tmp_path: Path
) -> None:
    answer = _confirming_bank(tmp_path)
    out = tmp_path / "out" / "bundle.json"
    selected = (*SCREENED, "trade_finance_evidence_guard")
    bundle = _emit(
        run,
        out,
        *selected,
        answers={"confirming_bank": answer, "lc_terms": NOT_AVAILABLE},
    )
    assert verify_feasibility_annexures_on_disk(out) == bundle
    refused = {r.annexure_id: r.detail for r in bundle.results if r.detail}
    assert set(refused) <= {"trade_finance_postcod"}, refused
    for record in bundle.results:
        rows = {row.category: row for row in record.bank_quotations}
        assert rows["confirming_bank"].file_name == "bank_offer.pdf"
        assert rows["confirming_bank"].sha256 == answer["sha256"]
        assert [row.label for row in record.bank_quotations] == [
            SUPPLIED,
            MISSING,
            OPEN,
        ]
        assert record.input_label.startswith(SUPPLIED_QUOTE_LABEL)
        for label in (SUPPLIED, MISSING, OPEN):
            assert label in record.input_label
        assert _result(out, record.annexure_id)["input_label"] == record.input_label

    # The fee by hand. Quoted: 1.5% a year for 365 days and no intermediary fee. Still the
    # placeholder's: 0.5% to issue and the bank's flat 10,000.
    shipment = 0.20 * run[2]["capex"]["breakdown"]["wtg_supply_usd"]
    screen = _result(out, "trade_finance_core")["result"]["screen"]
    assert screen["fees_usd"] == pytest.approx(
        shipment * (0.005 + 0.015) + 10_000, abs=0.01
    )

    # The back-to-back credit has prices no quotation covers, so it is left out by name.
    built = _result(out, "trade_finance_structures")["result"]
    assert "back_to_back_lc" not in [item["name"] for item in built["structures"]]
    assert "no quotation covers" in built["alternatives_not_run"]["back_to_back_lc"]
    guard = _result(out, "trade_finance_evidence_guard")
    assert guard["key_figures"]["quotations_supplied"] == 1
    assert guard["key_figures"]["satisfied_categories"] == 0
    assert guard["result"]["receipt"]["bankable"] is False

    # No output names the private folder or holds any of the document's text.
    for path in out.parent.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert b"private folder" not in content, path
            assert SECRET not in content, path


def test_a_changed_quoted_fee_moves_every_annexure_that_uses_it(
    run: Any, tmp_path: Path
) -> None:
    fees: list[list[float]] = []
    for number, annual in enumerate((2.0, 6.0)):
        answer = _confirming_bank(tmp_path)
        answer["terms"]["confirmation_fee_annual_pct"] = annual
        out = tmp_path / str(number) / "bundle.json"
        bundle = _emit(
            run,
            out,
            "trade_finance_core",
            "trade_finance_assessment",
            answers={"confirming_bank": answer},
        )
        assert [r.detail for r in bundle.results] == [None, None]
        case = _result(out, "trade_finance_assessment")["result"]["cases"][0]
        fees.append(
            [
                _result(out, "trade_finance_core")["result"]["screen"]["fees_usd"],
                case["incremental_buyer_cost_usd"],
            ]
        )
    # 4 points a year on the shipment, for the placeholder's 365 days of cover.
    shipment = 0.20 * run[2]["capex"]["breakdown"]["wtg_supply_usd"]
    for low, high in zip(*fees, strict=True):
        assert high - low == pytest.approx(shipment * 0.04, abs=0.05)


def test_the_report_annexure_shows_each_source_on_its_pages(
    run: Any, tmp_path: Path
) -> None:
    import pdfplumber
    from openpyxl import load_workbook

    out = tmp_path / "bundle.json"
    selected = ("trade_finance_annexure", "trade_finance_extended_emit")
    bundle = _emit(
        run,
        out,
        *selected,
        answers={
            "confirming_bank": _confirming_bank(tmp_path),
            "lc_terms": NOT_AVAILABLE,
        },
    )
    main, extended = bundle.results
    assert main.status == "executed", main.detail
    folder = annexure_files_dir(out) / "trade_finance_annexure"
    with pdfplumber.open(folder / "trade_finance_dbpl.pdf") as pdf:
        page = " ".join(" ".join((p.extract_text() or "").split()) for p in pdf.pages)
    book = load_workbook(folder / "trade_finance.xlsx", data_only=True)
    sheets = " ".join(str(v) for s in book for row in s.values for v in row)
    for text in (page, sheets, (folder / "trade_finance.json").read_text("utf-8")):
        for label in (SUPPLIED, MISSING, OPEN):
            assert label in text
        assert "private folder" not in text

    # The extension has only synthetic terms, and its label says so.
    assert extended.input_label.endswith(NOT_USED_HERE)
    assert extended.bank_quotations == ()


@pytest.mark.parametrize("answers", [None, {"lc_terms": NOT_AVAILABLE}])
def test_without_a_quotation_the_placeholder_is_labelled_and_unchanged(
    run: Any, tmp_path: Path, answers: dict[str, Any] | None
) -> None:
    out = tmp_path / "bundle.json"
    (record,) = _emit(run, out, "trade_finance_core", answers=answers).results
    assert record.input_label.startswith("PLACEHOLDER QUOTATION, NOT A BANK OFFER")
    assert SUPPLIED not in record.input_label
    middle = OPEN if answers is None else MISSING
    assert [r.label for r in record.bank_quotations] == [OPEN, middle, OPEN]
    assert all(r.sha256 is None for r in record.bank_quotations)
    shipment = 0.20 * run[2]["capex"]["breakdown"]["wtg_supply_usd"]
    assert record.key_figures["fees_usd"] == pytest.approx(
        shipment * 0.0275 + 10_000, abs=0.01
    )


def test_a_changed_or_expired_file_is_refused(run: Any, tmp_path: Path) -> None:
    answer = _confirming_bank(tmp_path)
    selected = ("trade_finance_core", "trade_finance_evidence_guard")
    Path(answer["path"]).write_bytes(b"changed")
    for annexure_id in selected:
        with pytest.raises(
            FeasibilityAnnexuresError, match="does not match its SHA-256"
        ):
            _emit(
                run,
                tmp_path / "b.json",
                annexure_id,
                answers={"confirming_bank": answer},
            )
    late = {**_confirming_bank(tmp_path), "valid_until": "2027-02-28"}
    with pytest.raises(FeasibilityAnnexuresError, match="expired"):
        _emit(
            run,
            tmp_path / "b.json",
            "trade_finance_core",
            answers={"confirming_bank": late},
        )
    assert not (tmp_path / "b.json").exists()


def test_a_record_for_another_scenario_is_refused() -> None:
    with pytest.raises(ValueError, match="made for scenario"):
        RunQuotations.from_record(
            _record(SCENARIOS[0], {}), SCENARIOS[1], checked_on=TODAY
        )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"label": "Checked by a bank"}, "unknown quotation label"),
        ({"category": "other"}, "unknown quotation category"),
        ({"file_name": "folder/offer.pdf"}, "must not hold a folder"),
        ({"sha256": None}, "supplied quotation only"),
        ({"label": OPEN}, "supplied quotation only"),
    ],
)
def test_the_file_record_is_checked(changes: dict[str, Any], reason: str) -> None:
    good = {
        "category": "lc_terms",
        "label": SUPPLIED,
        "file_name": "offer.pdf",
        "sha256": "a" * 64,
    }
    BankQuotationSource(**good)
    with pytest.raises(ValueError, match=reason):
        BankQuotationSource(**{**good, **changes})


def _pipeline(folder: Path, name: str, record: Path, *annexures: str) -> Any:
    """Write a scenario with its annexure inputs, and return a run of it."""
    scenario = yaml.safe_load((REPO / "scenarios" / name).read_text("utf-8"))
    scenario[fae.SCENARIO_INPUTS_KEY] = _inputs(
        scenario["capex"]["breakdown"]["wtg_supply_usd"]
    )
    (folder / name).write_text(yaml.safe_dump(scenario), "utf-8")

    def cli() -> None:
        rfp.cli.__wrapped__(
            OmegaConf.create(
                {
                    "config": str(folder / name),
                    "validation_mode": "strict",
                    "validation_modules": None,
                    "export_dir": str(folder / "run"),
                    "write_artifacts": True,
                    "wind_assessment_json": None,
                    "wind_auto_orchestrate": False,
                    "solar_assessment_json": None,
                    "emit_all": False,
                    "emit_feasibility_annexures": True,
                    "feasibility_annexures": {"annexures": list(annexures)},
                    "run_intake": {"record": str(record), "required": True},
                }
            )
        )

    return cli


@pytest.mark.parametrize("name", SCENARIOS)
@pytest.mark.parametrize("supplied", [True, False])
def test_a_record_for_a_new_scenario_serves_the_run_it_is_given_to(
    name: str, supplied: bool, tmp_path: Path
) -> None:
    answers = {"confirming_bank": _confirming_bank(tmp_path)} if supplied else {}
    record = tmp_path / "record.json"
    record.write_text(json.dumps(_record(None, answers)), "utf-8")
    annexures = ("trade_finance_core", "trade_finance_structures")
    _pipeline(tmp_path, name, record, *annexures)()
    (path,) = tmp_path.rglob(fae.DEFAULT_FEASIBILITY_ANNEXURES_NAME)
    results = verify_feasibility_annexures_on_disk(path).results
    assert [(r.annexure_id, r.status) for r in results] == [
        (annexure, "executed") for annexure in annexures
    ]
    for got in results:
        assert got.input_label.startswith(SUPPLIED_QUOTE_LABEL) is supplied


def test_a_pipeline_run_uses_its_own_questionnaire_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    name = SCENARIOS[0]
    answer = _confirming_bank(tmp_path)
    record = tmp_path / "record.json"
    record.write_text(json.dumps(_record(name, {"confirming_bank": answer})), "utf-8")
    cli = _pipeline(tmp_path, name, record, "trade_finance_core")

    cli()
    printed = capsys.readouterr().out
    assert '"file_name": "bank_offer.pdf"' in printed
    assert answer["sha256"] in printed
    (path,) = tmp_path.rglob(fae.DEFAULT_FEASIBILITY_ANNEXURES_NAME)
    (got,) = verify_feasibility_annexures_on_disk(path).results
    assert got.input_label.startswith(SUPPLIED_QUOTE_LABEL)

    real = rfp._run_intake_status

    def edited_later(*args: Any) -> dict[str, Any]:
        return {**real(*args), "record_sha256": "0" * 64}

    monkeypatch.setattr(rfp, "_run_intake_status", edited_later)
    with pytest.raises(SystemExit):
        cli()
    assert "changed during the run" in capsys.readouterr().out
