"""Execute the two landed transmission producers on one synthetic register."""

import hashlib
import json
from dataclasses import replace
from datetime import date

import pytest

from analytics.contracts.ann_c_cost import (
    EvidenceRef,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan
from finance import transmission_register_preview as module
from finance.transmission_finance_preview import TransmissionTerms, TransmissionYear
from finance.transmission_register_preview import (
    TRANSMISSION_CONSUMER,
    TransmissionRegisterScope,
    bind_transmission_finance,
)
from tests.contracts.test_ann_c_cost_2226 import line as other_line
from tests.contracts.test_ann_c_transmission_preview_2234 import (
    DECL,
    PARTITION,
    RECEIPT_RAW,
    TX,
    inputs,
    investment,
    receipt,
)


@pytest.fixture
def case():
    original = receipt()
    # Independently update the declared source envelope for the earlier receipt.
    envelope = json.loads(RECEIPT_RAW)
    envelope.update(
        line_id="receipt-1",
        event_id="payment-1",
        event_date="2031-01-01",
        payment_trigger_date="2031-01-01",
    )
    raw = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    earlier = replace(
        original,
        line_id="receipt-1",
        event_id="payment-1",
        event_year=2031,
        event_date=date(2031, 1, 1),
        coverage_ids=("receipt-1",),
        evidence=EvidenceRef(
            original.evidence.kind, digest, original.evidence.source_date, "receipt-1"
        ),
    )
    decl = replace(DECL, line_id="receipt-1", payment_trigger_date=date(2031, 1, 1))
    kw = inputs((investment(), earlier, original, other_line()))
    kw["source_bytes"][digest] = raw
    admitted = validate_ann_c_register(
        kw["register"], source_bytes=kw["source_bytes"], approvals=kw["approvals"]
    )
    scope = TransmissionRegisterScope(
        admitted.manifest_sha256,
        "sending",
        "receiving",
        PARTITION,
        ("investment",),
        ("receipt-1", "receipt"),
        (decl, DECL),
    )
    terms = TransmissionTerms(TX, 2030, 96000, 5000, 1000, 3, 13000, 800, 1200, 300)
    years = tuple(TransmissionYear(y, 60000, 5000, 2000, 1000) for y in (2031, 2032))
    return dict(
        register=kw["register"],
        source_bytes=kw["source_bytes"],
        approvals=kw["approvals"],
        scope=scope,
        terms=terms,
        years=years,
        mode="synthetic_only",
    )


def test_actual_landed_producers_and_independent_oracle(case):
    out = bind_transmission_finance(**case)
    assert out.admission.register_manifest_sha256 == case["scope"].register_sha256
    assert out.admission.excluded_line_ids == ("fixture-line",)
    assert tuple(
        (y, tuple(x[0] for x in ids)) for y, ids in out.receipt_lines_by_year
    ) == ((2031, ("receipt-1",)), (2032, ("receipt",)))
    assert out.investment_line_hashes == (("investment", line_sha256(investment())),)
    service = 528 * 0.1 / (1 - 1.1**-3)
    assert out.finance.debt_draw_usd == 480
    assert out.finance.capitalized_idc_usd == 48
    assert out.finance.project_cashflows_usd == (-960, 0, 530, 530)
    assert out.finance.equity_cashflows_usd == pytest.approx(
        (-480, 0, 540 - 2 * service, 540 - service)
    )
    assert not out.finance_eligible


@pytest.mark.parametrize(
    "kind",
    [
        "manifest",
        "investment",
        "build_year",
        "amount",
        "missing_year",
        "zero",
        "extra_receipt",
        "missing_id",
        "source",
        "actual",
        "wrong_project",
    ],
)
def test_refuse_invalid_binding_before_finance(case, monkeypatch, kind):
    def never(*args, **kwargs):
        pytest.fail("invalid binding reached finance")

    monkeypatch.setattr(module, "preview_transmission_finance", never)
    terms, years, scope = case["terms"], case["years"], case["scope"]
    changes = {
        "manifest": dict(scope=replace(scope, register_sha256="0" * 64)),
        "investment": dict(terms=replace(terms, investment_cents=96001)),
        "build_year": dict(
            terms=replace(terms, build_year=2029),
            years=tuple(replace(y, year=y.year - 1) for y in years),
        ),
        "amount": dict(years=(replace(years[0], receipt_cents=60001), years[1])),
        "missing_year": dict(years=(years[0],)),
        "zero": dict(years=(replace(years[0], receipt_cents=0), years[1])),
        "extra_receipt": dict(years=(*years, replace(years[1], year=2033))),
        "missing_id": dict(
            scope=replace(scope, receipt_ids=("receipt",), declarations=(DECL,))
        ),
        "source": dict(source_bytes={}),
        "actual": dict(mode="actual"),
        "wrong_project": dict(terms=replace(terms, project_id="wrong")),
    }[kind]
    with pytest.raises(ValueError):
        bind_transmission_finance(**(case | changes))


def test_wrong_native_currency_refused_before_finance(case, monkeypatch):
    def never(*args, **kwargs):
        pytest.fail("foreign currency reached finance")

    monkeypatch.setattr(module, "preview_transmission_finance", never)
    reg = case["register"]
    old = reg.lines[0]
    new = replace(old, currency="LKR")
    reg = replace(reg, lines=(new, *reg.lines[1:]))
    approvals = case["approvals"] | {
        new.line_id: SyntheticApproval(
            "fixture", line_sha256(new), new.evidence.source_sha256
        )
    }
    admitted = validate_ann_c_register(
        reg, source_bytes=case["source_bytes"], approvals=approvals
    )
    with pytest.raises(ValueError, match="currency"):
        bind_transmission_finance(
            **(
                case
                | dict(
                    register=reg,
                    approvals=approvals,
                    scope=replace(
                        case["scope"], register_sha256=admitted.manifest_sha256
                    ),
                )
            )
        )


def closed_case(case):
    reg = case["register"]
    lines = tuple(x for x in reg.lines if x.line_id != "fixture-line")
    reg = replace(
        reg,
        lines=lines,
        expected_coverage=tuple(
            x for x in reg.expected_coverage if x.physical_asset_id != "fixture-asset"
        ),
    )
    approved = {k: v for k, v in case["approvals"].items() if k != "fixture-line"}
    sources = {
        k: v
        for k, v in case["source_bytes"].items()
        if k in {x.evidence.source_sha256 for x in lines}
    }
    admitted = validate_ann_c_register(reg, source_bytes=sources, approvals=approved)
    plan = CoveragePlan(
        admitted.manifest_sha256,
        tuple(
            CoverageAssignment(x.line_id, line_sha256(x), TRANSMISSION_CONSUMER)
            for x in lines
        ),
    )
    return case | dict(
        register=reg,
        approvals=approved,
        source_bytes=sources,
        scope=replace(
            case["scope"],
            register_sha256=admitted.manifest_sha256,
            asset_partition=(PARTITION[0],),
        ),
        coverage=plan,
    )


def test_opt_in_closed_transmission_a06(case):
    assert bind_transmission_finance(**case).coverage is None
    result = bind_transmission_finance(**closed_case(case))
    assert result.coverage is not None
    assert not result.coverage.finance_eligible and not result.finance_eligible
    assert len(result.coverage.claims) == 3
    assert {x.line_id: str(x.amount_native) for x in result.coverage.claims} == {
        "investment": "960",
        "receipt-1": "600",
        "receipt": "600",
    }
    assert result.finance.project_cashflows_usd == (-960, 0, 530, 530)


@pytest.mark.parametrize(
    "kind", ["missing", "duplicate", "destination", "hash", "manifest", "other"]
)
def test_a06_rejects_wrong_scope_before_finance(case, monkeypatch, kind):
    def never(*args, **kwargs):
        pytest.fail("invalid A06 reached finance")

    monkeypatch.setattr(module, "preview_transmission_finance", never)
    kw = closed_case(case)
    plan = kw["coverage"]
    a = plan.assignments
    if kind == "other":
        kw = case | dict(
            coverage=CoveragePlan(
                case["scope"].register_sha256,
                tuple(
                    CoverageAssignment(x.line_id, line_sha256(x), TRANSMISSION_CONSUMER)
                    for x in case["register"].lines
                ),
            )
        )
    elif kind == "manifest":
        kw["coverage"] = replace(plan, register_sha256="0" * 64)
    else:
        changed = {
            "missing": a[:-1],
            "duplicate": a + (a[0],),
            "destination": (replace(a[0], consumer_id="plant-capex"), *a[1:]),
            "hash": (replace(a[0], line_sha256="0" * 64), *a[1:]),
        }[kind]
        kw["coverage"] = replace(plan, assignments=changed)
    with pytest.raises(ValueError):
        bind_transmission_finance(**kw)
