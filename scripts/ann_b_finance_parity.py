"""Opt-in native finance output reconciliation for a pinned closed bundle.

Only internal disclosed output identities are checked, not model correctness,
funding availability, covenant compliance, or lender reliance.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )
else:
    from verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )

SCHEMA: Literal["dutchbay.ann-b.finance-parity.v1"] = "dutchbay.ann-b.finance-parity.v1"
_FILES = {
    "kpis": "kpis.json",
    "debt_result": "debt_result.json",
    "equity_distribution": "equity_distribution.json",
}
_LIMIT = 64 * 1024 * 1024
_MAX_ROWS = 10000


@dataclass(frozen=True)
class FinanceParityResult:
    """Internal output consistency; no new execution credit."""

    schema: Literal["dutchbay.ann-b.finance-parity.v1"]
    receipt_sha256: str
    receipt_origin: Literal["retained", "retrospective"]
    config_sha256: str
    invocation_config_sha256: str
    checks: tuple[str, ...]
    annual_rows: int
    equity_rows: int
    funding_sources_minus_uses_usd: str
    finance_eligible: Literal[False] = False

    def to_json(self) -> str:
        from dataclasses import asdict

        return json.dumps(asdict(self), sort_keys=True, allow_nan=False)


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ArtifactReceiptError(f"missing or invalid object: {label}")
    return value


def _rows(value: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not 0 < len(value) <= _MAX_ROWS:
        raise ArtifactReceiptError(f"missing or invalid row population: {label}")
    return [_object(row, label) for row in value]


def _number(value: Any, label: str) -> float:
    if type(value) not in (float, int):
        raise ArtifactReceiptError(f"invalid numeric value: {label}")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ArtifactReceiptError(f"invalid numeric value: {label}") from exc
    if not math.isfinite(result):
        raise ArtifactReceiptError(f"nonfinite numeric value: {label}")
    return result


def _money(value: Any, label: str) -> Decimal:
    _number(value, label)
    result = Decimal(str(value))
    if (
        result < 0
        or result > Decimal("1e15")
        or result != result.quantize(Decimal(".01"))
    ):
        raise ArtifactReceiptError(f"invalid disclosed USD cents: {label}")
    return result


def _sum(values: list[float], label: str) -> float:
    try:
        return math.fsum(values)
    except (OverflowError, ValueError) as exc:
        raise ArtifactReceiptError(f"invalid aggregate: {label}") from exc


def _check(
    label: str, left: float, right: float, checks: list[str], *, atol: float = 0.01
) -> None:
    if not math.isclose(left, right, rel_tol=1e-12, abs_tol=atol):
        raise ArtifactReceiptError(f"native finance mismatch: {label}")
    checks.append(label)


def _funding(debt: dict[str, Any], checks: list[str]) -> str:
    # Match finance.debt.funding._build_funding: import_levies_usd is
    # an of-which disclosure already included in CAPEX, not another use.
    balance = _object(
        _object(debt.get("funding"), "funding").get("sources_and_uses"),
        "sources_and_uses",
    )
    sources = _object(balance.get("sources"), "sources")
    uses = _object(balance.get("uses"), "uses")
    if set(sources) != {"senior_debt_usd", "equity_usd"} or set(uses) != {
        "capex_usd",
        "import_levies_usd",
        "idc_usd",
        "initial_dsra_usd",
    }:
        raise ArtifactReceiptError("unsupported native funding line inventory")
    src = sum((_money(v, k) for k, v in sources.items()), Decimal(0))
    capex = _money(uses["capex_usd"], "capex_usd")
    levies = _money(uses["import_levies_usd"], "import_levies_usd")
    if levies > capex:
        raise ArtifactReceiptError("import levies exceed disclosed CAPEX")
    use = (
        capex
        + _money(uses["idc_usd"], "idc_usd")
        + _money(uses["initial_dsra_usd"], "initial_dsra_usd")
    )
    src_total = _money(balance.get("sources_total_usd"), "sources_total_usd")
    use_total = _money(balance.get("uses_total_usd"), "uses_total_usd")
    # Independently rounded components and total can differ by a cent
    # (two or three component amounts); use the conservative rounding bound.
    if abs(src - src_total) > Decimal(".01") or abs(use - use_total) > Decimal(".02"):
        raise ArtifactReceiptError("native finance mismatch: funding component totals")
    checks.extend(
        (
            "funding_sources_components",
            "funding_uses_components_excluding_of_which_levies",
        )
    )
    _check(
        "funding_idc_to_debt",
        float(_money(uses["idc_usd"], "idc_usd")),
        _number(debt.get("total_idc"), "total_idc"),
        checks,
    )
    # Report the disclosed difference, not a new balanced/covenant verdict.
    return format(src_total - use_total, ".2f")


def _coverage_ratios(
    debt: dict[str, Any], kpi: dict[str, Any], checks: list[str]
) -> None:
    # analytics.core.metrics copies a defined engine LLCR/PLCR and folds the
    # engine min_dscr into a headline that can never exceed it (#2403 residual).
    for key in ("llcr", "plcr"):
        engine = debt.get(key)
        if engine is None or (type(engine) is float and not math.isfinite(engine)):
            checks.append(f"{key}_engine_undefined")
            continue
        if key not in kpi:
            raise ArtifactReceiptError(f"missing native coverage KPI: {key}")
        _check(
            f"{key}_debt_to_kpi",
            _number(engine, key),
            _number(kpi[key], key),
            checks,
            atol=1e-9,
        )
    engine_min = debt.get("min_dscr")
    if engine_min is None or (
        type(engine_min) is float and not math.isfinite(engine_min)
    ):
        checks.append("min_dscr_engine_undefined")
        return
    if "min_dscr" not in kpi:
        raise ArtifactReceiptError("missing native coverage KPI: min_dscr")
    if _number(kpi["min_dscr"], "min_dscr") > _number(engine_min, "min_dscr") + 1e-9:
        raise ArtifactReceiptError("native finance mismatch: headline_min_dscr")
    checks.append("headline_min_dscr_not_above_engine")


def _equity_irr_root(equity: dict[str, Any], checks: list[str]) -> None:
    # Independent root test: the disclosed equity IRR must zero the NPV of the
    # disclosed equity cashflows (t = 0, 1, ...), relative to their discounted
    # magnitude. No IRR is solved here and an undefined IRR stays undefined.
    rate = _object(equity.get("equity_summary"), "equity_summary").get("equity_irr")
    if rate is None:
        checks.append("equity_irr_root_undefined")
        return
    rate_value = _number(rate, "equity_irr")
    flows = equity.get("equity_cashflows_usd")
    if not isinstance(flows, list) or not 1 < len(flows) <= _MAX_ROWS:
        raise ArtifactReceiptError(
            "missing or invalid row population: equity cashflows"
        )
    base = 1.0 + rate_value
    if base <= 0.0:
        raise ArtifactReceiptError("native finance mismatch: equity_irr_root")
    try:
        discounted = [
            _number(cf, "equity_cashflows_usd") / base**t for t, cf in enumerate(flows)
        ]
        value = math.fsum(discounted)
        scale = math.fsum(abs(x) for x in discounted)
    except (OverflowError, ZeroDivisionError) as exc:
        raise ArtifactReceiptError("native finance mismatch: equity_irr_root") from exc
    if not (math.isfinite(value) and math.isfinite(scale) and scale > 0.0):
        raise ArtifactReceiptError("native finance mismatch: equity_irr_root")
    if abs(value) > 1e-6 * scale:
        raise ArtifactReceiptError("native finance mismatch: equity_irr_root")
    checks.append("equity_irr_zeroes_equity_cashflow_npv")


def verify_finance_parity(
    root: Path,
    raw_receipt: bytes,
    *,
    trusted_sha256: str,
    expected: ArtifactExpectation,
    receipt_origin: Literal["retained", "retrospective"],
) -> FinanceParityResult:
    """Reconcile one caller-pinned bundle; never infer cross-run equivalence."""
    if receipt_origin not in ("retained", "retrospective"):
        raise ArtifactReceiptError("invalid receipt origin")
    receipt = verify_closed_native(
        root, raw_receipt, trusted_sha256=trusted_sha256, expected=expected
    )
    inventory = {a.path: a for a in receipt.native.artifacts}
    names = ("summary.json", *_FILES.values())
    if not set(names) <= set(inventory):
        raise ArtifactReceiptError("required native finance artifacts absent")
    payload: dict[str, Any] = {}
    fd = _root_fd(root)
    try:
        for name in names:
            observed, raw, _ = _read_artifact(fd, name, retain_limit=_LIMIT)
            if raw is None or observed != inventory[name]:
                raise ArtifactReceiptError("finance artifact bytes changed")
            payload[name] = _object(_json(raw), name)
    finally:
        os.close(fd)
    summary = payload["summary.json"]
    checks: list[str] = []
    for key, name in _FILES.items():
        # Type-sensitive structural equality (bool is not int; null is not zero).
        if json.dumps(summary.get(key), sort_keys=True) != json.dumps(
            payload[name], sort_keys=True
        ):
            raise ArtifactReceiptError(f"native finance JSON mismatch: {key}")
        checks.append(f"{key}_json_parity")
    kpi = payload["kpis.json"]
    debt = payload["debt_result.json"]
    equity = payload["equity_distribution.json"]
    annual = _rows(summary.get("annual_rows"), "annual_rows")
    distributions = _rows(equity.get("annual_distributions"), "annual_distributions")
    equity_summary = _object(equity.get("equity_summary"), "equity_summary")
    cfads = [_number(row.get("cfads_usd"), "cfads_usd") for row in annual]
    _check(
        "annual_cfads_to_kpi",
        _sum(cfads, "CFADS"),
        _number(kpi.get("total_cfads_usd"), "total_cfads_usd"),
        checks,
    )
    idc = _object(debt.get("idc_by_tranche"), "idc_by_tranche")
    total_idc = _number(debt.get("total_idc"), "total_idc")
    _check(
        "tranche_idc_to_total",
        _sum([_number(v, k) for k, v in idc.items()], "IDC"),
        total_idc,
        checks,
    )
    _check(
        "idc_to_kpi",
        total_idc,
        _number(kpi.get("total_idc_usd"), "total_idc_usd"),
        checks,
    )
    _check(
        "equity_distributions_to_summary",
        _sum(
            [
                _number(row.get("equity_distribution_usd"), "equity_distribution_usd")
                for row in distributions
            ],
            "equity distributions",
        ),
        _number(
            equity_summary.get("total_equity_distributed_usd"),
            "total_equity_distributed_usd",
        ),
        checks,
    )
    for key in ("total_equity_distributed_usd", "equity_npv", "equity_irr"):
        if key not in kpi or key not in equity_summary:
            raise ArtifactReceiptError(f"missing native equity KPI: {key}")
        if (
            kpi[key] is None
            and equity_summary[key] is None
            and key != "total_equity_distributed_usd"
        ):
            checks.append(f"{key}_both_undefined")
        else:
            _check(
                f"{key}_to_kpi",
                _number(equity_summary[key], key),
                _number(kpi[key], key),
                checks,
                atol=1e-9 if key == "equity_irr" else 0.01,
            )
    _coverage_ratios(debt, kpi, checks)
    _equity_irr_root(equity, checks)
    difference = _funding(debt, checks)
    return FinanceParityResult(
        SCHEMA,
        trusted_sha256,
        receipt_origin,
        expected.run_identity.config_sha256,
        expected.invocation_config_sha256,
        tuple(checks),
        len(annual),
        len(distributions),
        difference,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--expectation", type=Path, required=True)
    parser.add_argument("--trusted-sha256", required=True)
    parser.add_argument(
        "--receipt-origin", choices=("retained", "retrospective"), required=True
    )
    args = parser.parse_args()
    result = verify_finance_parity(
        args.root,
        args.receipt.read_bytes(),
        trusted_sha256=args.trusted_sha256,
        expected=ArtifactExpectation.model_validate_json(args.expectation.read_bytes()),
        receipt_origin=args.receipt_origin,
    )
    print(result.to_json())


if __name__ == "__main__":
    main()
