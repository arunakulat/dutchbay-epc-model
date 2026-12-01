from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction as F

import pytest

from analytics.grid.capabilities.shared_bess_ledger import (
    Asset,
    ExternalEvent,
    Interval,
    allocate,
    conserve,
)

T = datetime(2026, 1, 1, tzinfo=timezone.utc)
H = timedelta(hours=1)
A = Asset("asset", F(100), F(4, 5), F(1, 10), F(9, 10), F(20), F(20), F(9, 10), F(4, 5))
S = Interval("asset", T, T + H, F(40), F(10), F(0), F(1), F(3), F(2), F(4))
N = Interval("asset", T + H, T + 2 * H, F(48), F(0), F(8), F(2), F(3), F(2), F(4))


def test_independent_exact_energy_oracle():
    a, b = conserve(A, [S, N])
    assert (a.closing_dc_mwh, a.loss_mwh, b.closing_dc_mwh, b.loss_mwh) == (
        48,
        2,
        36,
        4,
    )
    assert (
        S.opening_dc_mwh + S.charge_ac_mwh + N.charge_ac_mwh
        == b.closing_dc_mwh
        + S.discharge_ac_mwh
        + N.discharge_ac_mwh
        + a.loss_mwh
        + b.loss_mwh
    )


@pytest.mark.parametrize(
    "step",
    [
        replace(S, firming_dc_mwh=F(34)),
        replace(S, charge_ac_mwh=F(20), absorption_dc_mwh=F(10)),
        replace(S, discharge_ac_mwh=F(1)),
        replace(S, auxiliary_dc_mwh=F(100)),
        replace(S, end=T),
        replace(S, asset_identity="other"),
        replace(S, start=T.replace(tzinfo=None)),
        replace(S, charge_ac_mwh=F(-1)),
        replace(S, opening_dc_mwh=float("nan")),
    ],
)
def test_fail_closed(step):
    with pytest.raises(ValueError):
        conserve(A, [step])


def test_discontinuity_and_duplicate():
    for steps in (
        [S, S],
        [S, replace(N, opening_dc_mwh=F(47))],
        [S, replace(N, start=T + 2 * H, end=T + 3 * H)],
    ):
        with pytest.raises(ValueError):
            conserve(A, steps)


def event():
    return ExternalEvent(
        "asset",
        "meter",
        "invoice-1",
        date(2026, 1, 1),
        "LKR",
        "revenue",
        101,
        3000,
        7000,
    )


def test_exact_event_specific_shares_and_currency_separation():
    e = event()
    other = replace(
        e,
        settlement_identity="invoice-2",
        currency="USD",
        kind="capex",
        minor_units=31,
        a_bps=8000,
        b_bps=2000,
    )
    first, second = allocate("asset", [e, other])
    assert (first.a_minor_units, first.b_minor_units) == (F(303, 10), F(707, 10))
    assert (second.a_minor_units, second.b_minor_units) == (F(124, 5), F(31, 5))
    assert first.event.currency != second.event.currency
    assert all(
        x.a_minor_units + x.b_minor_units == x.event.minor_units
        for x in (first, second)
    )


def test_invalid_and_duplicate_events():
    e = event()
    for events in (
        [e, e],
        [e, replace(e, currency="USD")],
        [replace(e, a_bps=3001)],
        [replace(e, minor_units=True)],
        [replace(e, settlement_date=T)],
        [replace(e, asset_identity="other")],
    ):
        with pytest.raises(ValueError):
            allocate("asset", events)


def test_duplicate_settlement_under_source_alias():
    e = event()
    with pytest.raises(ValueError, match="duplicate"):
        allocate("asset", [e, replace(e, source="alternate-meter")])
