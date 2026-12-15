"""Read-only joint ANN-C funding, VAT and management cash consumer parity."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
from dataclasses import asdict, dataclass
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from analytics.contracts.ann_c_financing_preview import _cents
from app.reports.ann_c_joint_emit import FILES, RECEIPT, verify_joint_ann_report

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
    )
else:
    from verify_native_artifact_receipt import (
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
    )

SCHEMA: Literal["dutchbay.ann-b.joint-cash-parity.v1"] = (
    "dutchbay.ann-b.joint-cash-parity.v1"
)
_LIMIT = 64 * 1024 * 1024
_CENT_KEYS = {"capex", "fee", "idc", "senior", "equity", "uses", "sources"}


@dataclass(frozen=True)
class JointCashParity:
    schema: Literal["dutchbay.ann-b.joint-cash-parity.v1"]
    receipt_sha256: str
    binding_sha256: str
    cohort_content_id: str
    trials: int
    funding_receipts: int
    idc_periods: int
    vat_events: int
    broad_risk_rows: int
    baseline_group_periods: int
    finance_eligible: Literal[False] = False

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, allow_nan=False)


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ArtifactReceiptError(label)


def _object(v: Any, label: str) -> dict[str, Any]:
    _require(isinstance(v, dict), f"invalid object: {label}")
    return dict(v)


def _list(v: Any, label: str) -> list[Any]:
    _require(
        isinstance(v, list) and 0 < len(v) <= 10000, f"invalid population: {label}"
    )
    return list(v)


def _int(v: Any, label: str) -> int:
    _require(type(v) is int, f"invalid integer: {label}")
    return int(v)


def _number(v: Any, label: str) -> float:
    _require(type(v) in (int, float), f"invalid numeric: {label}")
    try:
        n = float(v)
    except OverflowError as exc:
        raise ArtifactReceiptError(f"invalid numeric: {label}") from exc
    _require(math.isfinite(n), f"nonfinite numeric: {label}")
    return n


def _rational(v: Any, label: str) -> Fraction:
    _require(
        type(v) is str
        and 0 < len(v) <= 128
        and bool(re.fullmatch(r"-?[0-9]+(?:[./][0-9]+)?", v)),
        f"invalid rational: {label}",
    )
    try:
        f = Fraction(v)
    except (ValueError, ZeroDivisionError) as exc:
        raise ArtifactReceiptError(f"invalid rational: {label}") from exc
    return f


def _close(a: Any, b: Any, label: str) -> None:
    _require(
        math.isclose(_number(a, label), _number(b, label), rel_tol=1e-12, abs_tol=1e-7),
        f"joint cash mismatch: {label}",
    )


def _held(x: dict[str, Any], label: str) -> None:
    _require(
        x.get("finance_eligible") is False and x.get("synthetic_only") is True,
        f"not held synthetic: {label}",
    )


def _funding(t: dict[str, Any]) -> int:
    f = _object(t.get("funding"), "funding")
    z = _object(t.get("funding_rounding_receipt"), "rounding")
    _require(
        f.get("finance_eligible") is False
        and z.get("policy") == "cumulative_idc_rounding_then_balanced_funding_v1",
        "funding scope/policy",
    )
    c, original, residual = (
        _object(z.get(k), k)
        for k in (
            "balanced_cents",
            "original_published_cents",
            "presentation_residuals_cents",
        )
    )
    for x in (c, original, residual):
        _require(
            set(x) == _CENT_KEYS and all(type(v) is int for v in x.values()),
            "funding cent inventory",
        )
    raw = [
        _number(v, "raw IDC") for v in _list(z.get("raw_idc_periods_usd"), "raw IDC")
    ]
    debt = _number(z.get("raw_debt_usd"), "raw debt")
    _require(debt >= 0 and all(v >= 0 for v in raw), "negative raw funding")
    idc = math.fsum(raw)
    _close(z.get("raw_idc_usd"), idc, "raw IDC total")

    # Reuse canonical cent boundary, independently derive cumulative differences.
    def cent(v: float) -> int:
        return _cents(v, "consumer raw USD", engine_raw=True)

    cumulative = [cent(math.fsum(raw[:i])) for i in range(len(raw) + 1)]
    periods = [b - a for a, b in zip(cumulative[:-1], cumulative[1:], strict=True)]
    published = {
        "capex": c["capex"],
        "fee": c["fee"],
        "idc": cent(idc),
        "senior": cent(debt + idc),
        "equity": cent(c["capex"] / 100 - debt),
        "uses": cent(c["capex"] / 100 + idc),
        "sources": cent((debt + idc) + (c["capex"] / 100 - debt)),
    }
    expected = {
        "capex": c["capex"],
        "fee": c["fee"],
        "idc": cumulative[-1],
        "senior": cent(debt) + cumulative[-1],
        "equity": c["capex"] - cent(debt),
        "uses": c["capex"] + cumulative[-1],
        "sources": c["capex"] + cumulative[-1],
    }
    _require(
        c == expected and original == published and all(v >= 0 for v in c.values()),
        "funding cents projection",
    )
    _require(
        residual == {k: c[k] - original[k] for k in c}
        and all(abs(v) <= 1 for v in residual.values()),
        "funding presentation residual",
    )
    alloc = [
        _int(v, "IDC allocation")
        for v in _list(z.get("period_allocation_cents"), "IDC allocation")
    ]
    per_res = [
        _int(v, "IDC residual")
        for v in _list(z.get("period_residuals_cents"), "IDC residual")
    ]
    _require(
        alloc == periods
        and per_res == [v - cent(x) for v, x in zip(periods, raw, strict=True)]
        and all(abs(v) <= 1 for v in per_res),
        "IDC period residual",
    )
    years = _list(f.get("idc_by_year_cents"), "IDC years")
    _require(
        len(years) == len(periods)
        and all(
            isinstance(y, list) and len(y) == 2 and all(type(v) is int for v in y)
            for y in years
        ),
        "IDC year shape",
    )
    _require(
        [y[0] for y in years] == list(range(years[0][0], years[0][0] + len(years)))
        and [y[1] for y in years] == periods,
        "IDC year allocation",
    )
    mapping = {
        "gross_capex_cents": "capex",
        "fee_in_capex_cents": "fee",
        "idc_cents": "idc",
        "senior_debt_cents": "senior",
        "equity_cents": "equity",
        "uses_cents": "uses",
    }
    _require(
        all(_int(f.get(k), k) == c[v] for k, v in mapping.items())
        and _int(f.get("funded_dsra_cents"), "DSRA") == 0
        and _int(f.get("debt_before_idc_cents"), "debt") == cent(debt)
        and _int(f.get("nonfee_capex_cents"), "nonfee") + c["fee"] == c["capex"]
        and c["senior"] + c["equity"] == c["uses"],
        "funding register parity",
    )
    _close(t.get("plant_capex_usd"), c["capex"] / 100, "CAPEX cents")
    return len(periods)


def _vat(t: dict[str, Any]) -> int:
    binding = _object(t.get("input_binding"), "binding")
    v = _object(t.get("vat_bridge"), "VAT bridge")
    _held(v, "VAT")
    _require(
        v.get("schema") == "dutchbay.ann_c.vat_bridge.v1"
        and v.get("currency") == "LKR"
        and v == binding.get("vat_bridge"),
        "VAT binding/currency",
    )
    events = _list(v.get("events"), "VAT events")
    ids: set[str] = set()
    principal_total = interest_total = Fraction()
    for raw in events:
        event = _object(raw, "VAT event")
        terms = _object(event.get("terms"), "VAT terms")
        key = terms.get("invoice_event_id")
        _require(
            type(key) is str
            and bool(key)
            and key not in ids
            and type(terms.get("source")) is str
            and bool(terms["source"].strip()),
            "VAT event identity",
        )
        assert isinstance(key, str)
        ids.add(key)
        draw, recovery = (
            date.fromisoformat(terms[k]) for k in ("draw_date", "recovery_date")
        )
        _require(
            recovery.year == draw.year + 1
            and (draw.month, draw.day) == (recovery.month, recovery.day),
            "VAT one-year term",
        )
        principal = _rational(event.get("principal_lkr"), "principal")
        interest = _rational(event.get("interest_lkr"), "interest")
        rate = _rational(terms.get("annual_rate"), "VAT rate")
        _require(
            principal > 0 and 0 <= rate < 1 and interest == principal * rate,
            "VAT interest identity",
        )
        rows = _list(event.get("cash_events"), "VAT cash")
        fields = (
            "vat_payment_lkr",
            "bridge_draw_lkr",
            "vat_recovery_lkr",
            "bridge_principal_lkr",
            "bridge_interest_lkr",
            "net_incremental_equity_cash_lkr",
            "closing_receivable_lkr",
            "closing_bridge_lkr",
        )
        want = (
            (-principal, principal, 0, 0, 0, 0, principal, principal),
            (0, 0, principal, -principal, -interest, -interest, 0, 0),
        )
        _require(len(rows) == 2, "VAT cash event count")
        for row, day, values in zip(rows, (draw, recovery), want, strict=True):
            _require(
                row.get("day") == day.isoformat()
                and set(row) == {"day", *fields}
                and all(
                    _rational(row[k], k) == n
                    for k, n in zip(fields, values, strict=True)
                ),
                "VAT cash conservation",
            )
        liability = _list(event.get("liability"), "VAT liability")
        _require(
            len(liability) == 1
            and _int(liability[0].get("year"), "VAT liability year") == recovery.year
            and all(
                _rational(liability[0].get(k), k) == n
                for k, n in {
                    "opening": principal,
                    "effective_interest": interest,
                    "cash_payment": principal + interest,
                    "closing": 0,
                }.items()
            ),
            "VAT liability closure",
        )
        principal_total += principal
        interest_total += interest
    _require(
        _rational(v.get("total_draw_lkr"), "VAT draw total") == principal_total
        and _rational(v.get("total_interest_lkr"), "VAT interest total")
        == interest_total,
        "VAT aggregate totals",
    )
    return len(events)


def _risk(t: dict[str, Any]) -> int:
    risk = _object(
        _object(t.get("input_binding"), "binding").get("broad_risk"), "broad risk"
    )
    _held(risk, "broad risk")
    rows = _list(risk.get("rows"), "risk rows")
    ids = [r.get("line_id") for r in rows]
    _require(
        all(type(k) is str and bool(k) for k in ids) and len(set(ids)) == len(rows),
        "risk line census",
    )
    for key in ("escalation_usd", "qra_usd"):
        _require(
            sum((_rational(r.get(key), key) for r in rows), Fraction())
            == _rational(risk.get(key), key),
            "risk additive total",
        )
    return len(rows)


def _group(t: dict[str, Any]) -> int:
    g = _object(t.get("group_cash_projection"), "group")
    _held(g, "group")
    scope = _object(g.get("scope"), "group scope")
    _require(scope == t["input_binding"]["group_cash_scope"], "group scope binding")
    origin = _int(scope.get("valuation_year"), "valuation origin")
    starts = [
        _int(scope.get(k), k) for k in ("plant_start_year", "transmission_start_year")
    ]
    _require(
        origin == min(starts) and 2023 <= origin <= max(starts) <= 9900,
        "group valuation origin",
    )
    offsets = [y - origin for y in starts]
    construction = _int(
        t["plant_debt_result"].get("construction_periods"), "construction periods"
    )
    _require(0 <= construction <= 10000, "construction bound")
    plant = (
        [-_number(t.get("plant_capex_usd"), "plant CAPEX")]
        + [0.0] * construction
        + [
            _number(r["cfads_usd"], "plant CFADS")
            for r in _list(t.get("plant_annual_rows"), "annual rows")
        ]
    )
    eq = [
        _number(v, "plant equity")
        for v in _list(
            t["plant_equity_distribution"].get("equity_cashflows_usd"), "plant equity"
        )
    ]
    tx = t["transmission_finance"]
    tp = [
        _number(v, "TX project")
        for v in _list(tx.get("project_cashflows_usd"), "TX project")
    ]
    te = [
        _number(v, "TX equity")
        for v in _list(tx.get("equity_cashflows_usd"), "TX equity")
    ]
    _require(len(plant) == len(eq) and len(tp) == len(te), "group source vector shape")
    n = max(offsets[0] + len(plant), offsets[1] + len(tp))
    rows = _list(g.get("rows"), "group periods")
    _require(len(rows) == n, "group period census")
    fx_rows = _list(scope.get("vat_recovery_fx"), "VAT FX")
    fx = {k: _rational(v, "VAT FX") for k, v in fx_rows}
    events = t["vat_bridge"]["events"]
    _require(
        len(fx) == len(fx_rows)
        and set(fx) == {r["terms"]["invoice_event_id"] for r in events}
        and all(v > 0 for v in fx.values()),
        "VAT FX census",
    )
    vat: dict[int, Fraction] = {}
    for ev in events:
        day = date.fromisoformat(ev["terms"]["recovery_date"])
        i = day.year - origin
        _require(
            (day.month, day.day) == (1, 1) and 0 <= i < n, "VAT valuation boundary"
        )
        vat[i] = (
            vat.get(i, Fraction())
            - _rational(ev["interest_lkr"], "VAT interest")
            / fx[ev["terms"]["invoice_event_id"]]
        )

    def at(vec: list[float], i: int, offset: int) -> float:
        return vec[i - offset] if offset <= i < offset + len(vec) else 0.0

    for i, row in enumerate(rows):
        _require(
            _int(row.get("valuation_period"), "period") == i, "group period identity"
        )
        pp, pe = at(plant, i, offsets[0]), at(eq, i, offsets[0])
        xp, xe = at(tp, i, offsets[1]), at(te, i, offsets[1])
        v = float(vat.get(i, Fraction()))
        for key, value in {
            "plant_project_cash_usd": pp,
            "transmission_project_cash_usd": xp,
            "group_project_cash_usd": pp + xp,
            "plant_equity_cash_usd": pe,
            "transmission_equity_cash_usd": xe,
            "vat_bridge_interest_cash_usd": v,
            "group_equity_cash_usd": pe + xe + v,
        }.items():
            _close(row.get(key), value, key)
    for kind in ("project", "equity"):
        rate = _number(scope.get(f"common_{kind}_rate"), "group rate")
        _require(0 <= rate < 1, "group rate domain")
        _close(
            g.get(f"common_rate_{kind}_npv_usd"),
            math.fsum(
                _number(r[f"group_{kind}_cash_usd"], kind) / (1 + rate) ** i
                for i, r in enumerate(rows)
            ),
            f"group {kind} NPV",
        )
    return n


def verify_joint_cash_parity(
    root: Path,
    *,
    trusted_receipt_sha256: str,
    expected_binding_sha256: str,
    expected_cohort: str,
) -> JointCashParity:
    """Reconcile a caller-pinned quiescent held joint report, not economic reliance."""
    fd = _root_fd(root)
    try:
        _require(
            set(os.listdir(fd)) == set((*FILES, RECEIPT)), "joint inventory mismatch"
        )
        pin, raw, _ = _read_artifact(fd, RECEIPT, retain_limit=_LIMIT)
        _require(
            raw is not None and pin.sha256 == trusted_receipt_sha256,
            "joint receipt digest mismatch",
        )
        assert raw is not None
        declared = _object(_json(raw), "receipt")
        hashes = _object(declared.get("files"), "hashes")
        _require(set(hashes) == set(FILES), "joint hash inventory")
        payload: bytes | None = None
        for name in FILES:
            observed, blob, _ = _read_artifact(fd, name, retain_limit=_LIMIT)
            _require(
                blob is not None and observed.sha256 == hashes[name],
                "joint artifact digest mismatch",
            )
            if name == FILES[0]:
                payload = blob
    finally:
        os.close(fd)
    receipt = verify_joint_ann_report(
        root,
        trusted_receipt_sha256=trusted_receipt_sha256,
        expected_binding_sha256=expected_binding_sha256,
        expected_cohort=expected_cohort,
    )
    _require(receipt == declared and payload is not None, "joint receipt changed")
    assert payload is not None
    data = _object(_json(payload), "joint data")
    _held(data, "joint report")
    _require(data.get("schema") == "dutchbay.ann_c.joint_report.v1", "joint schema")
    b = _object(data.get("baseline"), "baseline")
    mc = _object(data.get("mc"), "mc")
    trials = _list(mc.get("trial_receipts"), "trial receipts")
    count = _int(receipt.get("n_trials"), "trial count")
    _require(
        2 <= count <= 200
        and len(trials) == count
        and _int(mc.get("iterations"), "iterations") == count,
        "trial census",
    )
    idc = vat = risk = 0
    for i, t in enumerate([b, *trials]):
        _held(t, "cash subject")
        if i:
            _require(
                _int(t.get("trial_index"), "trial index") == i - 1, "trial identity"
            )
        idc += _funding(t)
        vat += _vat(t)
        risk += _risk(t)
    group = _group(b)
    return JointCashParity(
        SCHEMA,
        trusted_receipt_sha256,
        expected_binding_sha256,
        expected_cohort,
        count,
        count + 1,
        idc,
        vat,
        risk,
        group,
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--trusted-receipt-sha256", required=True)
    p.add_argument("--expected-binding-sha256", required=True)
    p.add_argument("--expected-cohort", required=True)
    a = p.parse_args()
    print(
        verify_joint_cash_parity(
            a.root,
            trusted_receipt_sha256=a.trusted_receipt_sha256,
            expected_binding_sha256=a.expected_binding_sha256,
            expected_cohort=a.expected_cohort,
        ).to_json()
    )


if __name__ == "__main__":
    main()
