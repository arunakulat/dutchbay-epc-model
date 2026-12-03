"""Internal, explicitly opted-in project accounting request and receipt."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from finance.lk_statutory_ledger import (
    EnhancedClaim,
    FinancialCostYear,
    ImportInvoice,
    ProjectTaxScope,
    TaxAsset,
    import_ledger,
)
from finance.lk_statutory_ledger import json_default as _default
from finance.lk_statutory_ledger import json_pairs as _pairs
from finance.lk_statutory_ledger import parse_rational as _rational
from finance.lk_statutory_ledger import parse_record as _record
from finance.lk_statutory_ledger import require_list as _list
from finance.project_accounting_bridge import (
    AssessmentCalendar,
    BridgeScope,
    FinancingAlternative,
    LeaseTerms,
    YearControl,
    evaluate_held_accounting,
    select_declared_financing,
)
from finance.project_accounting_schedules import AssetComponent, FixedPayment
from finance.project_shared_accounting import (
    Allocation,
    InvoiceLine,
    ProjectPolicy,
    TransactionFX,
    allocate_register,
    country_baskets,
)


def _exact(value: Any, keys: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("exact accounting request fields required")


def _date(value: Any) -> date:
    if not isinstance(value, str):
        raise ValueError("explicit ISO date required")
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("canonical ISO date required")
    return result


def _dated(
    cls: Any, value: Any, dates: tuple[str, ...], amounts: tuple[str, ...] = ()
) -> Any:
    if not isinstance(value, dict) or any(k not in value for k in dates):
        raise ValueError("explicit dated record required")
    return _record(
        cls,
        {k: v for k, v in value.items() if k not in dates},
        amounts,
        **{k: _date(value[k]) for k in dates},
    )


def run_request(
    raw: bytes, config: dict[str, Any], *, expected_config_sha256: str | None = None
) -> dict[str, Any]:
    request = json.loads(raw, object_pairs_hook=_pairs)
    _exact(
        (
            {
                k: v
                for k, v in request.items()
                if k not in {"financing_search", "assessment_calendar"}
            }
            if isinstance(request, dict)
            else request
        ),
        {
            "scenario_sha256",
            "scope",
            "tax_scope",
            "controls",
            "components",
            "tax_assets",
            "claims",
            "loan",
            "lease",
            "shared_policies",
            "shared_invoices",
            "import_invoices",
            "import_component_bindings",
        },
    )
    config = evaluated_scenario_config(config)
    identity = config_sha256(config)
    if request["scenario_sha256"] != identity or (
        expected_config_sha256 is not None and expected_config_sha256 != identity
    ):
        raise ValueError("accounting request and canonical scenario identity differ")
    scope = _record(BridgeScope, request["scope"])
    tax_scope = _record(ProjectTaxScope, request["tax_scope"])
    calendar = (
        _record(AssessmentCalendar, request["assessment_calendar"])
        if "assessment_calendar" in request
        else None
    )
    policies = [_record(ProjectPolicy, x) for x in _list(request["shared_policies"])]
    target = [p for p in policies if p.project == scope.project_id]
    if len(target) != 1 or (
        target[0].reporting_entity,
        target[0].jurisdiction,
        target[0].functional_currency,
        target[0].tax_pack_reference,
        target[0].edition_reference,
    ) != (
        scope.reporting_entity,
        "LK",
        scope.functional_currency,
        tax_scope.source_pack,
        scope.framework_reference,
    ):
        raise ValueError(
            "shared project, country, reporting entity and accounting/tax policy must agree"
        )
    entries = []
    for x in _list(request["shared_invoices"]):
        _exact(x, {"line", "allocations", "fx"})
        line = _dated(InvoiceLine, x["line"], ("day",))
        shares = [
            _record(
                Allocation,
                a,
                (
                    "beneficiary_weight",
                    "funding_weight",
                    "accounting_weight",
                    "rights_weight",
                    "vat_recovery_fraction",
                ),
            )
            for a in _list(x["allocations"])
        ]
        fx = [
            _dated(TransactionFX, q, ("day",), ("functional_per_invoice",))
            for q in _list(x["fx"])
        ]
        entries.append((line, shares, fx))
    allocated = allocate_register(policies, entries)
    baskets = country_baskets(policies, allocated)
    components = [
        _dated(
            AssetComponent,
            x,
            ("recognized_on", "available_on", "useful_end"),
            ("cost", "residual"),
        )
        for x in _list(request["components"])
    ]
    # The selected entity's acquisition costs enter the book register exactly
    # once, with no inferred tax basis or shared operating-cost deduction.
    target_rows = [x for x in allocated if x.project == scope.project_id]
    if any(x.unresolved_cost or x.accounting_expense for x in target_rows):
        raise ValueError(
            "unresolved or operating shared costs require a separate admitted operating bridge"
        )
    for aid in {r.asset_id for r in target_rows}:
        if sum(c.cost for c in components if c.asset_id == aid) != sum(
            r.accounting_ppe for r in target_rows if r.asset_id == aid
        ):
            raise ValueError(
                "shared acquisition cost does not reconcile to selected book components"
            )
    invoices = [
        _dated(
            ImportInvoice,
            x,
            ("day",),
            (
                "cif_lkr",
                "duty_lkr",
                "cess_lkr",
                "pal_lkr",
                "excise_lkr",
                "surcharge_lkr",
                "vat_rate",
                "sscl_rate",
                "recoverable_vat_fraction",
            ),
        )
        for x in _list(request["import_invoices"])
    ]
    imports = import_ledger(tax_scope, invoices)
    if {i.event_id for i in invoices} & {r.event_id for r in allocated}:
        raise ValueError("duplicate event across shared and private import registers")

    bindings = request["import_component_bindings"]
    if (
        not isinstance(bindings, dict)
        or set(bindings) != {i.event_id for i in imports}
        or len(set(bindings.values())) != len(bindings)
    ):
        raise ValueError(
            "one exact book component binding per private import invoice required"
        )
    by_component = {c.component_id: c for c in components}
    import_dates = {i.event_id: i.day for i in invoices}
    for i in imports:
        cid = bindings[i.event_id]
        component = by_component.get(cid)
        if (
            component is None
            or component.asset_id in {r.asset_id for r in target_rows}
            or component.cost != i.net_acquisition_cost_lkr
            or component.recognized_on != import_dates[i.event_id]
        ):
            raise ValueError(
                "private import cost not reconciled or overlaps shared acquisition"
            )

    def parse_controls(value: Any) -> list[YearControl]:
        controls = []
        for x in _list(value):
            _exact(
                x,
                {
                    "cost",
                    "taxable_income_adjustment",
                    "lease_cash_in_opex",
                    "income_source",
                },
            )
            cost = _record(
                FinancialCostYear,
                x["cost"],
                ("cost", "instrument_value", "issued_capital_and_eligible_reserves"),
            )
            controls.append(
                _record(
                    YearControl,
                    {k: v for k, v in x.items() if k != "cost"},
                    ("taxable_income_adjustment", "lease_cash_in_opex"),
                    cost=cost,
                )
            )
        return controls

    controls = parse_controls(request["controls"])
    tax_assets = [
        _record(TaxAsset, x, ("cost_lkr",)) for x in _list(request["tax_assets"])
    ]
    claims = []
    for x in _list(request["claims"]):
        if not isinstance(x, dict) or not all(
            isinstance(k, str) for k in _list(x.get("eligible_asset_ids"))
        ):
            raise ValueError("explicit ECA asset list required")
        claims.append(
            _record(
                EnhancedClaim,
                {k: v for k, v in x.items() if k != "eligible_asset_ids"},
                (
                    "investment_usd",
                    "eligible_expenditure_lkr",
                    "investment_lkr_per_usd",
                ),
                eligible_asset_ids=tuple(x["eligible_asset_ids"]),
            )
        )
    loan = request["loan"]
    _exact(loan, {"payments", "rate", "initial_carrying", "source"})
    lease = request["lease"]
    _exact(lease, {"payments", "terms"})
    lp = [_record(FixedPayment, x, ("cash",)) for x in _list(loan["payments"])]
    rp = [_record(FixedPayment, x, ("cash",)) for x in _list(lease["payments"])]
    terms = _record(
        LeaseTerms,
        lease["terms"],
        ("rate", "prepaid", "incentives", "initial_direct_cost", "restoration"),
    )
    result = evaluate_held_accounting(
        config,
        scope,
        tax_scope,
        controls,
        components,
        tax_assets,
        claims,
        lp,
        _rational(loan["rate"]),
        _rational(loan["initial_carrying"]),
        loan["source"],
        rp,
        terms,
        calendar=calendar,
    )
    receipt = {
        "schema": "internal-project-accounting-v1",
        "scenario_sha256": identity,
        "request_sha256": hashlib.sha256(raw).hexdigest(),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "accounting": result,
        "shared_rows": [asdict(x) for x in allocated],
        "country_baskets": [
            {
                "jurisdiction": k[0],
                "reporting_entity": k[1],
                "currency": k[2],
                "projects": v,
            }
            for k, v in sorted(baskets.items())
        ],
        "private_imports": [asdict(x) for x in imports],
        "private_import_component_bindings": bindings,
    }
    if "financing_search" in request:
        search = request["financing_search"]
        _exact(search, {"floor", "alternatives"})
        alternatives = []
        for a in _list(search["alternatives"]):
            _exact(
                a,
                {
                    "key",
                    "gross_principal",
                    "eligible_transaction_cost",
                    "rate",
                    "payments",
                    "controls",
                    "source",
                },
            )
            payments = tuple(
                _record(FixedPayment, x, ("cash",)) for x in _list(a["payments"])
            )
            alternatives.append(
                FinancingAlternative(
                    a["key"],
                    _rational(a["gross_principal"]),
                    _rational(a["eligible_transaction_cost"]),
                    _rational(a["rate"]),
                    payments,
                    tuple(parse_controls(a["controls"])),
                    a["source"],
                )
            )
        receipt["financing_search"] = select_declared_financing(
            config,
            scope,
            tax_scope,
            components,
            tax_assets,
            claims,
            rp,
            terms,
            alternatives,
            _rational(search["floor"]),
            calendar=calendar,
        )
    text = json.dumps(
        receipt,
        sort_keys=True,
        separators=(",", ":"),
        default=_default,
        allow_nan=False,
    )
    decoded: dict[str, Any] = json.loads(text)
    return decoded | {"receipt_sha256": hashlib.sha256(text.encode()).hexdigest()}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scenario", type=Path)
    p.add_argument("request", type=Path)
    p.add_argument("receipt", type=Path)
    args = p.parse_args()
    result = run_request(args.request.read_bytes(), load_scenario_config(args.scenario))
    with args.receipt.open("x", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
