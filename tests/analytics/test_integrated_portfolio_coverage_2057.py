"""Fail-closed admission of shared operating receipts (#2057 coverage)."""

import copy
from datetime import datetime, timedelta
from typing import Any

import pytest

from analytics.mc.integrated_portfolio import _sha, admit_shared_operating
from analytics.scenario_loader import load_scenario_config
from analytics.storage_dispatch_contracts import ENERGY_TOLERANCE_MWH
from tests.analytics.test_integrated_portfolio_r10 import actual_receipt

CFG = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
RECEIPT = actual_receipt()


def sealed(mutator):
    r = copy.deepcopy(RECEIPT)
    mutator(r)
    r.pop("receipt_sha256", None)
    r["receipt_sha256"] = _sha(r)
    return r


def admit(receipt, cfg_a=None, cfg_b=None, years=(2027,), fx=()):
    return admit_shared_operating(
        [receipt],
        cfg_a or CFG,
        cfg_b or CFG,
        calendar_years=list(years),
        declared_nonoverlap=True,
        settlement_fx=list(fx),
    )


def test_unmutated_receipt_is_admitted_with_exact_lkr_amounts():
    out = admit(copy.deepcopy(RECEIPT))
    assert sum(v[0].revenue_lkr for v in out.values()) == 394200000
    assert sum(v[0].cost_lkr for v in out.values()) == 219000000
    assert [v[0].operating_year for v in out.values()] == [1, 1]


@pytest.mark.parametrize(
    "mutator,message",
    [
        (lambda r: r.update(feasible=False), "invalid or infeasible"),
        (lambda r: r.update(schema="other"), "invalid or infeasible"),
        (lambda r: r.update(authority="authenticated"), "invalid or infeasible"),
        (
            lambda r: r.update(start="2027-01-01T01:00:00+00:00"),
            "overlapping or incomplete annual dispatch receipt",
        ),
        (
            lambda r: r.update(end="2027-12-31T00:00:00+00:00"),
            "overlapping or incomplete annual dispatch receipt",
        ),
        (
            lambda r: r.update(hours=8759),
            "overlapping or incomplete annual dispatch receipt",
        ),
        (
            lambda r: r.update(revenue_basis="merchant"),
            "only external grid-charged energy tariff basis admitted",
        ),
        (
            lambda r: r["energy"].update(renewable_charge_mwh="1"),
            "only external grid-charged energy tariff basis admitted",
        ),
        (
            lambda r: r["energy"].update(charge_ac_mwh="1"),
            "shared receipt energy identity mismatch",
        ),
        (
            lambda r: r["rows"].pop(),
            "incomplete hourly dispatch identity",
        ),
        (
            lambda r: r["rows"][5].update(timestamp_utc="2027-01-01T00:00:00+00:00"),
            "incomplete hourly dispatch identity",
        ),
        (
            lambda r: r["settlement_terms"].update(model="merchant"),
            "invalid external operating terms",
        ),
        (
            lambda r: r["settlement_terms"].update(currency="EUR"),
            "invalid external operating terms",
        ),
        (
            lambda r: r["settlements"][0].update(kind="capex"),
            "CAPEX requires separate admitted financing basis",
        ),
        (
            lambda r: r["settlements"][0].update(currency="EUR"),
            "CAPEX requires separate admitted financing basis",
        ),
        (
            lambda r: r["settlements"][1].update(
                settlement_identity=r["settlements"][0]["settlement_identity"]
            ),
            "duplicate or out-of-calendar settlement",
        ),
        (
            lambda r: r["settlements"][0].update(settlement_date="2028-01-01"),
            "duplicate or out-of-calendar settlement",
        ),
        (
            lambda r: r.update(settlements=r["settlements"][:1]),
            "one revenue and charging invoice required",
        ),
        (
            lambda r: r["settlements"][0].update(minor_units=1),
            "derived invoice amount mismatch",
        ),
        (
            lambda r: r["settlements"][0].update(a_settled_minor=1),
            "settlement allocation mismatch",
        ),
        (
            lambda r: r["settlement_terms"].update(source="elsewhere"),
            "derived settlement terms identity mismatch",
        ),
        (
            lambda r: r["currency_totals"]["LKR"].update(a_net_minor=0),
            "settlement totals mismatch",
        ),
    ],
)
def test_receipt_refusals(mutator, message):
    with pytest.raises(ValueError, match=message):
        admit(sealed(mutator))


def test_hourly_energy_aggregate_and_soc_custody_refusals():
    def drift_aggregate(r):
        r["rows"][1]["grid_to_bess_mwh"] = float(r["rows"][1]["grid_to_bess_mwh"]) + 1

    with pytest.raises(ValueError, match="hourly energy aggregate mismatch"):
        admit(sealed(drift_aggregate))

    def break_soc(r):
        r["rows"][0]["soc_start_mwh"] = float(r["rows"][0]["soc_start_mwh"]) + 5

    with pytest.raises(ValueError, match="hourly SOC custody mismatch"):
        admit(sealed(break_soc))

    def negative_energy(r):
        # Keep the identity balanced so only the sign guard can refuse it.
        from fractions import Fraction

        opening = Fraction(r["energy"]["opening_dc_mwh"])
        closing = Fraction(r["energy"]["closing_dc_mwh"])
        shift = opening + 1
        r["energy"]["opening_dc_mwh"] = str(opening - shift)
        r["energy"]["closing_dc_mwh"] = str(closing - shift)
        assert opening - shift < 0

    with pytest.raises(ValueError, match="invalid physical energy balance"):
        admit(sealed(negative_energy))


@pytest.mark.parametrize("key", ["unmet_charge_mwh", "unmet_discharge_mwh"])
def test_rehashed_feasible_receipt_cannot_hide_unmet_instruction(key):
    receipt = sealed(lambda r: r["rows"][0].update({key: 1.0}))
    assert receipt["feasible"] is True
    with pytest.raises(ValueError, match="unmet hourly dispatch instruction"):
        admit(receipt)


@pytest.mark.parametrize(
    "value, message",
    [(-1.0, "invalid hourly physical row"), (1.0, "hourly local energy conservation")],
)
def test_rehashed_receipt_requires_local_soc_conservation(value, message):
    def mutate(r):
        # Preserve chronological continuity and annual opening/closing balances.
        next_soc = -1.0 if value < 0 else r["rows"][0]["soc_end_mwh"] + value
        r["rows"][0]["soc_end_mwh"] = next_soc
        r["rows"][1]["soc_start_mwh"] = next_soc

    with pytest.raises(ValueError, match=message):
        admit(sealed(mutate))


def test_receipt_sha_binding_detects_unsealed_tampering():
    tampered = copy.deepcopy(RECEIPT)
    tampered["hours"] = tampered["hours"] + 1
    with pytest.raises(ValueError, match="invalid or infeasible"):
        admit(tampered)


def test_calendar_and_asset_refusals():
    with pytest.raises(ValueError, match="receipt outside declared operating calendar"):
        admit(copy.deepcopy(RECEIPT), years=(2026,))
    with pytest.raises(ValueError, match="receipt outside declared operating calendar"):
        admit(copy.deepcopy(RECEIPT), years=(CFG["project"]["cod_year"] - 1,))
    with pytest.raises(ValueError, match="explicit unique receipt calendar years"):
        admit(copy.deepcopy(RECEIPT), years=(2027.0,))
    with pytest.raises(ValueError, match="explicit unique receipt calendar years"):
        admit(copy.deepcopy(RECEIPT), years=())
    with pytest.raises(ValueError, match="explicit unique receipt calendar years"):
        admit(copy.deepcopy(RECEIPT), years=(1800,))


@pytest.mark.parametrize(
    "mutator,message",
    [
        (lambda c: c.pop("project"), "explicit calendar-aligned COD year required"),
        (
            lambda c: c["project"].update(cod_year="2027"),
            "explicit calendar-aligned COD year required",
        ),
        (
            lambda c: c["project"].update(cod_month=2),
            "unsupported partial operating calendar",
        ),
        (
            lambda c: c["project"].update(cod_day=2),
            "unsupported partial operating calendar",
        ),
        (
            lambda c: c["project"].update(first_year_grid_unavailable_months=3),
            "unsupported partial operating calendar",
        ),
    ],
)
def test_config_calendar_refusals(mutator, message):
    bad = copy.deepcopy(CFG)
    mutator(bad)
    with pytest.raises(ValueError, match=message):
        admit(copy.deepcopy(RECEIPT), cfg_a=bad)
    with pytest.raises(ValueError, match=message):
        admit(copy.deepcopy(RECEIPT), cfg_b=bad)


def test_spvs_must_share_the_declared_cod_year():
    other = copy.deepcopy(CFG)
    other["project"]["cod_year"] = CFG["project"]["cod_year"] + 1
    with pytest.raises(ValueError, match="common declared calendar COD"):
        admit(copy.deepcopy(RECEIPT), cfg_b=other)


def test_invoice_timestamps_are_the_last_hour_of_the_year():
    # The derived settlement date is the day before the exclusive end of year.
    end = RECEIPT["end"]
    assert (
        RECEIPT["settlements"][0]["settlement_date"]
        == (datetime.fromisoformat(end).date() - timedelta(days=1)).isoformat()
    )


def _find_row_index(rows: list[dict[str, Any]], predicate) -> int:
    for idx, row in enumerate(rows):
        if predicate(row):
            return idx
    raise AssertionError("matching row not found in fixture")


def _rebalance_soc_between(
    rows: list[dict[str, Any]], i: int, j: int, delta_soc: float
) -> None:
    """Propagate a local SOC shift across [i, j) so continuity & endpoints hold."""
    lo, hi = (i, j) if i < j else (j, i)
    sign = 1.0 if i < j else -1.0
    for k in range(lo, hi):
        rows[k]["soc_end_mwh"] += sign * delta_soc
        rows[k + 1]["soc_start_mwh"] += sign * delta_soc


def test_receipt_rejects_simultaneous_charge_and_discharge_with_balanced_soc() -> None:
    def mutate(r: dict[str, Any]) -> None:
        rows = r["rows"]
        c_idx = _find_row_index(rows, lambda row: row["grid_to_bess_mwh"] > 0.5)
        d_idx = _find_row_index(rows, lambda row: row["bess_to_poc_mwh"] > 0.5)
        shift = 0.5
        rows[c_idx]["grid_to_bess_mwh"] -= shift
        rows[d_idx]["grid_to_bess_mwh"] += shift
        _rebalance_soc_between(rows, c_idx, d_idx, -shift)

    with pytest.raises(ValueError, match="hourly local energy conservation mismatch"):
        admit(sealed(mutate))


def test_receipt_rejects_excess_charge_loss_with_balanced_soc() -> None:
    def mutate(r: dict[str, Any]) -> None:
        rows = r["rows"]
        c_idx = _find_row_index(
            rows,
            lambda row: row["grid_to_bess_mwh"] > 1.0 and row["charge_loss_mwh"] > 0.5,
        )
        sink_idx = (
            _find_row_index(
                rows[c_idx + 1 :],
                lambda row: row["grid_to_bess_mwh"] > 1.0,
            )
            + c_idx
            + 1
        )
        # Shift grid_to_bess_mwh off c_idx so c_idx's untouched charge_loss_mwh exceeds its charge.
        shift = float(rows[c_idx]["grid_to_bess_mwh"]) - 0.5
        rows[c_idx]["grid_to_bess_mwh"] -= shift
        rows[sink_idx]["grid_to_bess_mwh"] += shift
        _rebalance_soc_between(rows, c_idx, sink_idx, -shift)

    with pytest.raises(ValueError, match="hourly local energy conservation mismatch"):
        admit(sealed(mutate))


@pytest.mark.parametrize("discharge_mwh", [0.0, 1e-15])
def test_receipt_rejects_phantom_discharge_loss_at_zero_and_sub_tolerance_discharge(
    discharge_mwh: float,
) -> None:
    def mutate(r: dict[str, Any]) -> None:
        rows = r["rows"]
        target_idx = _find_row_index(
            rows,
            lambda row: row["bess_to_poc_mwh"] > 0.5
            and row["discharge_loss_mwh"] > 0.1,
        )
        sink_idx = (
            _find_row_index(
                rows[target_idx + 1 :],
                lambda row: row["bess_to_poc_mwh"] > 0.5
                and row["discharge_loss_mwh"] > 0.1,
            )
            + target_idx
            + 1
        )
        # Move nearly all (or all) discharge off target_idx while leaving discharge_loss_mwh intact.
        shift_d = float(rows[target_idx]["bess_to_poc_mwh"]) - discharge_mwh
        rows[target_idx]["bess_to_poc_mwh"] = discharge_mwh
        rows[sink_idx]["bess_to_poc_mwh"] += shift_d
        _rebalance_soc_between(rows, target_idx, sink_idx, shift_d)

    with pytest.raises(ValueError, match="hourly local energy conservation mismatch"):
        admit(sealed(mutate))


@pytest.mark.parametrize(
    "bad_timestamp",
    ["not-an-iso-timestamp", "2027-01-01T00:00:00", 1735689600],
)
def test_receipt_rejects_malformed_or_naive_timestamp_utc(bad_timestamp: Any) -> None:
    def mutate(r: dict[str, Any]) -> None:
        r["rows"][0]["timestamp_utc"] = bad_timestamp

    with pytest.raises((TypeError, ValueError)):
        admit(sealed(mutate))


def test_receipt_rejects_missing_required_row_key() -> None:
    def mutate(r: dict[str, Any]) -> None:
        del r["rows"][0]["unmet_charge_mwh"]

    with pytest.raises(ValueError, match="invalid hourly physical row"):
        admit(sealed(mutate))


def test_receipt_rejects_unexpected_extra_row_key() -> None:
    def mutate(r: dict[str, Any]) -> None:
        r["rows"][0]["unexpected_extra_field"] = 0.0

    with pytest.raises(ValueError, match="invalid hourly physical row"):
        admit(sealed(mutate))


def test_receipt_enforces_unmet_and_soc_tolerance_boundaries() -> None:
    tol = ENERGY_TOLERANCE_MWH

    # Exact unmet_charge_mwh == tol is admitted; > tol is refused.
    admit(sealed(lambda r: r["rows"][0].update({"unmet_charge_mwh": tol})))
    with pytest.raises(ValueError, match="unmet hourly dispatch instruction"):
        admit(sealed(lambda r: r["rows"][0].update({"unmet_charge_mwh": tol * 2.0})))

    # Local SOC drift <= tol is admitted; > tol is refused.
    def mutate_soc(delta: float):
        def _m(r: dict[str, Any]) -> None:
            next_soc = r["rows"][0]["soc_end_mwh"] + delta
            r["rows"][0]["soc_end_mwh"] = next_soc
            r["rows"][1]["soc_start_mwh"] = next_soc

        return _m

    admit(sealed(mutate_soc(tol * 0.5)))
    with pytest.raises(ValueError, match="hourly local energy conservation mismatch"):
        admit(sealed(mutate_soc(tol * 2.0)))


@pytest.mark.parametrize(
    ("field_name", "bad_bool"),
    [
        ("unmet_charge_mwh", True),
        ("unmet_charge_mwh", False),
        ("unmet_discharge_mwh", True),
        ("wind_curtailed_mwh", False),
    ],
)
def test_receipt_rejects_bool_in_numeric_row_fields(
    field_name: str, bad_bool: bool
) -> None:
    def mutate(r: dict[str, Any]) -> None:
        r["rows"][0][field_name] = bad_bool

    with pytest.raises(ValueError, match="invalid hourly physical row"):
        admit(sealed(mutate))


@pytest.mark.parametrize(
    ("field_name", "bad_float"),
    [
        ("bess_to_poc_mwh", float("nan")),
        ("soc_end_mwh", float("nan")),
        ("soc_end_mwh", float("inf")),
        ("unmet_charge_mwh", float("inf")),
    ],
)
def test_receipt_rejects_nan_and_inf_in_numeric_row_fields(
    field_name: str, bad_float: float
) -> None:
    receipt = copy.deepcopy(RECEIPT)
    receipt["rows"][0][field_name] = bad_float
    with pytest.raises(
        ValueError, match="Out of range float|invalid hourly physical row"
    ):
        admit(receipt)
