"""Bank quotations in the questionnaire and the trade-finance assessment (#2060)."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evidence_document import (
    NOT_AVAILABLE,
    PLACEHOLDER_NOT_AVAILABLE,
    PLACEHOLDER_OPEN,
    SUPPLIED,
    EvidenceDocumentError,
)
from analytics.run_intake import (
    RunIntakeError,
    apply_intake_to_plan,
    build_intake_record,
    load_intake_catalog,
    render_intake_html,
    synthetic_submission,
)
from finance.trade_finance import Terms, load_synthetic_quote
from finance.trade_finance_evidence_guard import REQUIRED_QUOTE_CATEGORIES
from finance.trade_finance_quotations import (
    ASSUMED_TERMS,
    answers_from_record,
    quotation_terms,
    resolve_quotations,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case

ROOT = Path(__file__).resolve().parents[2]
LENDER_CASE = "scenarios/dutchbay_lendercase_2025Q4.yaml"
CONFIG = ROOT / "conf" / "trade_finance_assessment_2060.yaml"
LENDER = "dutchbay_lendercase_2025Q4.yaml"
AS_OF = date(2026, 12, 2)
TODAY = date(2027, 3, 1)
#: Invented figures. No bank quoted these.
TERMS: dict[str, dict[str, float]] = {
    "confirming_bank": {"confirmation_fee_annual_pct": 1.5, "intermediary_fee_pct": 0},
    "lc_terms": {
        "principal_usd": 30_000_000,
        "issuance_fee_pct": 0.4,
        "fixed_fee_usd": 25_000,
        "shipment_day": 200,
        "expiry_day": 300,
    },
    "procurement_security": {
        "security_pct": 100,
        "margin_pct": 10,
        "release_days_after_expiry": 20,
    },
}


@pytest.fixture(scope="module")
def placeholder() -> Any:
    return load_synthetic_quote(ROOT / "conf" / "trade_finance_synthetic_2060.json")


def _document(folder: Path, category: str, **changes: Any) -> dict[str, Any]:
    path = folder / f"{category}.pdf"
    path.write_bytes(b"test quotation " + category.encode())
    return {
        "issuer": "Test Bank",
        "issue_date": "2027-02-01",
        "valid_until": "2027-04-01",
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "terms": dict(TERMS[category]),
        **changes,
    }


def _resolve(answers: dict[str, Any], quote: Any, on: date = TODAY) -> Any:
    return resolve_quotations(
        answers, quote, as_of=AS_OF, checked_on=on, repo_root=ROOT
    )


def _record(answers: dict[str, Any]) -> dict[str, Any]:
    sub = synthetic_submission(scenario_file="dutchbay_lendercase_2025Q4.yaml")
    for category, value in answers.items():
        status = "not_available" if value == NOT_AVAILABLE else "provided"
        sub["answers"][f"trade_finance.{category}"] = {"status": status, "value": value}
    return build_intake_record(sub)


def test_questionnaire_asks_for_every_quotation_and_all_its_terms() -> None:
    """Quoted, assumed and derived terms together cover the engine's terms exactly."""
    specs = quotation_terms()
    assert tuple(specs) == REQUIRED_QUOTE_CATEGORIES
    asked = [spec.name for terms in specs.values() for spec in terms]
    assert {c: {s.name for s in t} for c, t in specs.items()} == {
        c: set(t) for c, t in TERMS.items()
    }
    provenance = {
        "evidence_ref",
        "evidence_kind",
        "eligibility_verified",
        "verification_receipt",
    }
    derived = {"settlement_day", "release_day"}
    assert (
        set(asked) - {"release_days_after_expiry"}
        | set(ASSUMED_TERMS)
        | derived
        | provenance
    ) == set(Terms.__dataclass_fields__)


def test_no_quotation_keeps_the_synthetic_terms_and_labels_each(
    placeholder: Any,
) -> None:
    got = _resolve({"lc_terms": NOT_AVAILABLE}, placeholder)
    assert got.terms == placeholder.terms
    assert not got.any_supplied
    assert [row["source"] for row in got.categories] == [
        PLACEHOLDER_OPEN,
        PLACEHOLDER_NOT_AVAILABLE,
        PLACEHOLDER_OPEN,
    ]
    assert all("PLACEHOLDER" in row["label"] for row in got.categories)


def test_supplied_terms_drive_the_result_by_hand_calculation(
    tmp_path: Path, placeholder: Any
) -> None:
    got = _resolve({c: _document(tmp_path, c) for c in TERMS}, placeholder)
    # 0.4% of 30m = 120,000; 1.5% a year of 30m for 300 days = 369,863.01; fixed 25,000.
    assert got.screen.fees_usd == pytest.approx(120_000 + 369_863.0137 + 25_000)
    assert got.screen.peak_restricted_cash_usd == 3_000_000
    assert {e.kind: e.day for e in got.screen.events}["margin_release"] == 320
    assert got.terms.settlement_day == 200
    assert {row["source"] for row in got.categories} == {SUPPLIED}
    assert got.guard.bankable is False and len(got.guard.owner_questions) == 3
    assert got.screen.eligibility_verified is False


def test_each_quotation_changes_only_its_own_terms(
    tmp_path: Path, placeholder: Any
) -> None:
    for category, terms in TERMS.items():
        got = _resolve({category: _document(tmp_path, category)}, placeholder)
        changed = {
            name
            for name in Terms.__dataclass_fields__
            if getattr(got.terms, name) != getattr(placeholder.terms, name)
        }
        allowed = set(terms) | {"evidence_kind", "evidence_ref"}
        if category != "confirming_bank":
            allowed |= {"release_day"}
        if category == "lc_terms":
            allowed |= {"settlement_day"}
        assert changed <= allowed
        for name, value in terms.items():
            if name != "release_days_after_expiry":
                assert getattr(got.terms, name) == value
        sources = {row["category"]: row["source"] for row in got.categories}
        assert sources.pop(category) == SUPPLIED
        assert set(sources.values()) == {PLACEHOLDER_OPEN}


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"valid_until": "2027-02-28"}, "expired on 2027-02-28"),
        ({"issue_date": "2027-03-02"}, "dated after"),
        ({"sha256": "0" * 64}, "does not match its SHA-256"),
        ({"path": "/nonexistent/quote.pdf"}, "cannot read"),
        ({"path": str(ROOT / "README.md")}, "outside the repository"),
        ({"path": "quote.pdf"}, "absolute"),
        ({"issuer": " "}, "issuer"),
        ({"valid_until": "2027-01-01"}, "before issue_date"),
        ({"issue_date": "20270201"}, "YYYY-MM-DD"),
        ({"issue_date": "2027-02-30"}, "YYYY-MM-DD"),
        ({"terms": {"confirmation_fee_annual_pct": 1.5}}, "terms must be exactly"),
        (
            {
                "terms": {
                    "confirmation_fee_annual_pct": None,
                    "intermediary_fee_pct": 0,
                }
            },
            "needs a number",
        ),
        (
            {"terms": {"confirmation_fee_annual_pct": -1, "intermediary_fee_pct": 0}},
            "not negative",
        ),
        (
            {"terms": {"confirmation_fee_annual_pct": 101, "intermediary_fee_pct": 0}},
            "above its maximum",
        ),
        ({"authenticated": True}, "unknown="),
    ],
)
def test_a_faulty_quotation_is_refused_and_never_replaced(
    tmp_path: Path, placeholder: Any, changes: dict[str, Any], match: str
) -> None:
    answer = _document(tmp_path, "confirming_bank", **changes)
    with pytest.raises(EvidenceDocumentError, match=match):
        _resolve({"confirming_bank": answer}, placeholder)


def test_symlinked_and_empty_files_are_refused(
    tmp_path: Path, placeholder: Any
) -> None:
    answer = _document(tmp_path, "lc_terms")
    link = tmp_path / "link.pdf"
    link.symlink_to(answer["path"])
    with pytest.raises(EvidenceDocumentError, match="cannot read"):
        _resolve({"lc_terms": {**answer, "path": str(link)}}, placeholder)
    Path(answer["path"]).write_bytes(b"")
    with pytest.raises(EvidenceDocumentError, match="empty"):
        _resolve({"lc_terms": answer}, placeholder)


def test_an_old_assessment_date_cannot_revive_an_expired_quotation(
    tmp_path: Path, placeholder: Any
) -> None:
    answer = _document(
        tmp_path, "lc_terms", issue_date="2026-12-01", valid_until="2026-12-31"
    )
    _resolve({"lc_terms": answer}, placeholder, on=date(2026, 12, 31))
    with pytest.raises(EvidenceDocumentError, match="expired"):
        _resolve({"lc_terms": answer}, placeholder)


def test_record_keeps_the_answer_and_never_touches_the_joint_plan(
    tmp_path: Path,
) -> None:
    record = _record(
        {
            "confirming_bank": NOT_AVAILABLE,
            "lc_terms": _document(tmp_path, "lc_terms"),
        }
    )
    documents = record["summary"]["document_answers"]
    assert {k: v for k, v in documents.items() if k.startswith("trade_finance.")} == {
        "trade_finance.confirming_bank": PLACEHOLDER_NOT_AVAILABLE,
        "trade_finance.lc_terms": SUPPLIED,
        "trade_finance.procurement_security": PLACEHOLDER_OPEN,
    }
    assert record["summary"]["deferred_answers"] == []
    assert record["finance_eligible"] is False
    plan = case()[1]
    assert apply_intake_to_plan(plan, record) == plan


@pytest.mark.parametrize(
    "fid,status,value",
    [
        ("trade_finance.lc_terms", "not_available", "unanswered"),
        ("trade_finance.lc_terms", "provided", NOT_AVAILABLE),
        ("trade_finance.lc_terms", "provided", "unanswered"),
        ("trade_finance.lc_terms", "provided", {"issuer": "Test Bank"}),
        ("trade_finance.lc_terms", "from_scenario", "unanswered"),
        ("cost_packages.tower", "not_available", "synthetic"),
    ],
)
def test_record_refuses_a_status_that_does_not_fit_the_answer(
    fid: str, status: str, value: Any
) -> None:
    sub = synthetic_submission()
    sub["answers"][fid] = {"status": status, "value": value}
    with pytest.raises(RunIntakeError):
        build_intake_record(sub)


def test_catalog_refuses_a_malformed_document_question(tmp_path: Path) -> None:
    raw = yaml.safe_load(
        (ROOT / "config" / "run_intake" / "catalog.yaml").read_text("utf-8")
    )
    changes: list[tuple[str, Any]] = [
        ("terms", []),
        ("terms", [{"name": "a", "label": "A", "kind": "text"}]),
        ("terms", [{"name": "a", "label": "A", "kind": "number"}] * 2),
        ("terms", [{"name": "a", "label": "A", "kind": "number", "unit": "x"}]),
        ("applies", "emitter_gate"),
        ("scenario_source", "project.name"),
        ("synthetic", "not_available"),
    ]
    ids = [entry["id"] for entry in raw["fields"]]
    for key, value in changes:
        bad = copy.deepcopy(raw)
        bad["fields"][ids.index("trade_finance.lc_terms")][key] = value
        path = tmp_path / "catalog.yaml"
        path.write_text(yaml.safe_dump(bad), "utf-8")
        with pytest.raises(RunIntakeError):
            load_intake_catalog(path)


def _config(tmp_path: Path, **extra: Any) -> Path:
    cfg = yaml.safe_load(CONFIG.read_text())
    cfg["monte_carlo"]["trials"] = 3
    path = tmp_path / "case.yaml"
    path.write_text(yaml.safe_dump({"scenario": LENDER_CASE, **cfg, **extra}))
    return path


def test_assessment_without_a_record_shows_three_open_questions(
    tmp_path: Path,
) -> None:
    from app.reports.trade_finance_annexure import NOTICE, compute

    got = compute(_config(tmp_path), repo_root=ROOT)
    assert [row["source"] for row in got["bank_quotations"]] == [PLACEHOLDER_OPEN] * 3
    assert got["notice"] == NOTICE
    assert got["evidence_kind"] == "OWNER_AUTHORIZED_SYNTHETIC"
    assert got["quote_id"] == "TF-SYN-2060-001"
    assert got["alternatives_not_run"] == {}
    # 20% of the scenario's turbine line, then the synthetic percentages worked by hand.
    shipment = 0.20 * 102_782_400
    confirmed = shipment * (0.005 + 0.02 * 365 / 365 + 0.0025) + 10_000
    funded = confirmed + shipment / 2 * (0.08 * 365 / 365 + 0.005)
    assert [c["incremental_buyer_cost_usd"] for c in got["cases"]] == pytest.approx(
        [confirmed, shipment * (0.01 + 0.015), funded]
    )


def test_assessment_uses_the_quotation_and_labels_every_output(tmp_path: Path) -> None:
    import pdfplumber
    from openpyxl import load_workbook

    from app.reports.trade_finance_annexure import compute, emit

    record = _record(
        {
            "lc_terms": _document(tmp_path, "lc_terms"),
            "procurement_security": NOT_AVAILABLE,
        }
    )
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record))
    plain = compute(_config(tmp_path), repo_root=ROOT)
    got = compute(
        _config(tmp_path, intake_record=str(path)), repo_root=ROOT, checked_on=TODAY
    )
    # Quoted 0.4% and 25,000; placeholder 2% a year for 300 days and 0.25%.
    fees = 30e6 * (0.004 + 0.0025 + 0.02 * 300 / 365) + 25_000
    assert got["cases"][0]["economic_fees_usd"] == pytest.approx(fees)
    assert got["baseline"] == plain["baseline"]
    assert got["cases"][0]["min_dscr"] == plain["cases"][0]["min_dscr"]
    assert got["evidence_kind"] == "SUPPLIED_AND_SYNTHETIC"
    assert got["bankable"] is False and got["eligibility_verified"] is False
    assert got["intake_record_sha256"] == record["record_sha256"]
    assert got["quotations_checked_on"] == "2027-03-01"
    labels = [
        "PLACEHOLDER: question still open",
        "Supplied document, not authenticated",
        "PLACEHOLDER: document not available",
    ]
    assert [row["label"] for row in got["bank_quotations"]] == labels

    out = tmp_path / "output"
    emit(got, out)
    book = load_workbook(out / "trade_finance.xlsx", data_only=True)
    sheets = {
        name: " ".join(str(v) for row in book[name].values for v in row)
        for name in ("Control", "Comparison", "Bank quotations", "MC summary")
    }
    with pdfplumber.open(out / "trade_finance_dbpl.pdf") as pdf:
        sheets["pdf"] = " ".join(
            " ".join((page.extract_text() or "").split()) for page in pdf.pages
        )
    for name, text in sheets.items():
        for label in labels:
            assert label in text, (name, label)
    assert "Test Bank" in sheets["pdf"]
    # The day of the check is printed: the assessment's own date is earlier.
    assert "2027-03-01" in sheets["pdf"] and "2027-03-01" in sheets["Control"]
    assert str(tmp_path) not in (out / "trade_finance.json").read_text()


@pytest.mark.parametrize("category", sorted(TERMS))
def test_no_unquoted_option_stands_beside_a_quoted_one(
    tmp_path: Path, category: str
) -> None:
    from app.reports.trade_finance_annexure import compute

    record = _record({category: _document(tmp_path, category)})
    got = compute(
        _config(tmp_path), repo_root=ROOT, intake_record=record, checked_on=TODAY
    )
    assert [c["name"] for c in got["cases"]] == ["confirmed_lc", "funded_credit"]
    assert set(got["monte_carlo"]["summary"]) == {"confirmed_lc", "funded_credit"}
    assert "no quotation covers" in got["alternatives_not_run"]["back_to_back_lc"]


def test_a_changed_quoted_fee_moves_every_option_that_is_compared(
    tmp_path: Path,
) -> None:
    import pdfplumber
    from openpyxl import load_workbook

    from app.reports.trade_finance_annexure import compute, emit

    runs = []
    for fee in (2.0, 6.0):
        answer = _document(tmp_path, "confirming_bank")
        answer["terms"]["confirmation_fee_annual_pct"] = fee
        runs.append(
            compute(
                _config(tmp_path),
                repo_root=ROOT,
                intake_record=_record({"confirming_bank": answer}),
                checked_on=TODAY,
            )
        )
    low, high = (
        {c["name"]: c["incremental_buyer_cost_usd"] for c in run["cases"]}
        for run in runs
    )
    moved = {name: high[name] - low[name] for name in low}
    assert moved["confirmed_lc"] > 0
    assert moved["funded_credit"] == pytest.approx(moved["confirmed_lc"])

    out = tmp_path / "output"
    emit(runs[1], out)
    with pdfplumber.open(out / "trade_finance_dbpl.pdf") as pdf:
        text = " ".join(
            " ".join((page.extract_text() or "").split()) for page in pdf.pages
        )
    assert "Back-to-back not run" in text
    # Each results section says that the funded credit's loan is not quoted.
    assert text.count("SYNTHETIC, not quoted") >= 3
    book = load_workbook(out / "trade_finance.xlsx", data_only=True)
    for name in ("Comparison", "MC summary"):
        last = [cell.value for cell in book[name][book[name].max_row]]
        assert "SYNTHETIC, not quoted" in str(last[1]), name


def test_assessment_refuses_a_record_for_another_scenario_or_edited(
    tmp_path: Path,
) -> None:
    from app.reports.trade_finance_annexure import compute

    other = build_intake_record(synthetic_submission(scenario_file="example_a.yaml"))
    with pytest.raises(ValueError, match="made for scenario"):
        compute(_config(tmp_path), repo_root=ROOT, intake_record=other)
    new = synthetic_submission()
    new["scenario"] = {"mode": "new"}
    with pytest.raises(ValueError, match="made for a new scenario"):
        answers_from_record(build_intake_record(new), "example.yaml")
    edited = _record({"lc_terms": _document(tmp_path, "lc_terms")})
    edited["answers"]["trade_finance.lc_terms"]["value"]["terms"]["principal_usd"] = 1
    with pytest.raises(RunIntakeError, match="not intact"):
        compute(_config(tmp_path), repo_root=ROOT, intake_record=edited)
    with pytest.raises(ValueError, match="once"):
        compute(
            _config(tmp_path, intake_record="x.json"),
            repo_root=ROOT,
            intake_record=other,
        )


def test_page_offers_the_three_answers_and_every_input() -> None:
    page = render_intake_html(scenarios=[])
    payload = json.loads(
        page.split('<script type="application/json" id="intake">')[1]
        .split("</script>")[0]
        .replace("<\\/", "</")
    )
    assert set(payload["document_choices"]) == {
        "synthetic",
        "not_available",
        "provided",
    }
    fields = {
        f["id"]: f
        for f in payload["fields"]
        if f["kind"] == "document" and f["section"] == "trade_finance"
    }
    assert list(fields) == [f"trade_finance.{c}" for c in REQUIRED_QUOTE_CATEGORIES]
    for category, terms in TERMS.items():
        parts = [part for part, _ in fields[f"trade_finance.{category}"]["inputs"]]
        assert parts[:5] == ["issuer", "issue_date", "valid_until", "path", "sha256"]
        assert set(parts[5:]) == {f"terms.{name}" for name in terms}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_page_script_builds_the_answer_the_record_accepts(tmp_path: Path) -> None:
    """Run the page's own function and pass its output to the record builder."""
    from analytics.run_intake_wizard_script import RUN_INTAKE_WIZARD_SCRIPT

    start = RUN_INTAKE_WIZARD_SCRIPT.index("function documentAnswer")
    end = RUN_INTAKE_WIZARD_SCRIPT.index("function flushAllCatalogFields")
    answer = _document(tmp_path, "lc_terms")
    parts = {k: v for k, v in answer.items() if k != "terms"} | {
        f"terms.{k}": f" {v} " for k, v in answer["terms"].items()
    }
    script = (
        RUN_INTAKE_WIZARD_SCRIPT[start:end]
        + f"console.log(JSON.stringify(documentAnswer({json.dumps(parts)})))"
    )
    done = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, check=True
    )
    assert json.loads(done.stdout) == answer
    _record({"lc_terms": json.loads(done.stdout)})
