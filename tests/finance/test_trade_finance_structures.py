"""Independent arithmetic and negative controls for trade structures."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from finance.trade_finance import evaluate_synthetic_quote, load_synthetic_quote
from finance.trade_finance_structures import (
    Structure,
    Transfer,
    back_to_back,
    from_security,
    funded_credit,
)


def base_structure() -> Structure:
    q = load_synthetic_quote(Path("conf/trade_finance_synthetic_2060.json"))
    return from_security(evaluate_synthetic_quote(q, as_of=date(2026, 12, 2)))


def test_multileg_conservation() -> None:
    base = base_structure()
    x = back_to_back(
        base,
        upstream_fee_usd=200000,
        downstream_fee_usd=300000,
        intermediary_margin_usd=2000000,
        release_day=380,
    )
    assert x.buyer_net() == -20500000
    assert x.contingent_faces_usd == (20000000, 20000000)
    assert sum(t.usd for t in x.transfers if t.payee == "supplier") == 20000000
    assert sum(t.usd for t in x.transfers if t.payee == "intermediary") == sum(
        t.usd for t in x.transfers if t.payer == "intermediary"
    )
    with pytest.raises(ValueError, match="single confirmed"):
        back_to_back(
            x,
            upstream_fee_usd=0,
            downstream_fee_usd=0,
            intermediary_margin_usd=0,
            release_day=400,
        )
    with pytest.raises(ValueError, match="unsettled balance"):
        replace(
            x,
            transfers=tuple(
                t for t in x.transfers if t.kind != "additional_margin_release"
            ),
        )


def test_funded_conservation() -> None:
    base = base_structure()
    x = funded_credit(
        base,
        draw_usd=10000000,
        annual_interest_pct=8,
        maturity_day=545,
        funding_fee_usd=50000,
    )
    assert x.buyer_net() == -21410000
    assert sum(t.usd for t in x.transfers if t.kind == "credit_interest") == 800000
    assert sum(t.usd for t in x.transfers if t.kind == "credit_draw") == sum(
        t.usd for t in x.transfers if t.kind == "credit_principal"
    )
    with pytest.raises(ValueError, match="single confirmed"):
        funded_credit(
            x, draw_usd=1, annual_interest_pct=0, maturity_day=550, funding_fee_usd=0
        )
    with pytest.raises(ValueError, match="funded principal"):
        replace(
            x, transfers=tuple(t for t in x.transfers if t.kind != "credit_principal")
        )


def test_split_supplier_payment_refused() -> None:
    base = base_structure()
    others = tuple(t for t in base.transfers if t.payee != "supplier")
    with pytest.raises(ValueError, match="exactly one"):
        replace(
            base,
            transfers=others
            + (
                Transfer(180, "buyer", "supplier", "supplier_principal", 10000000),
                Transfer(180, "buyer", "supplier", "supplier_principal", 10000000),
            ),
        )
