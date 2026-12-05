"""Synthetic controls for actual PyWake mixed-height screening."""

from dataclasses import replace
from math import fsum

import pytest
from resource_method import Resource, Turbine, screen

from wind_resource.bankable_aep import model_wake_loss

CURVE = (0.0, 3.0, 5.0, 8.0, 11.0, 15.0, 25.0, 30.0)
POWER = (0.0, 0.0, 100.0, 500.0, 1500.0, 2000.0, 2000.0, 0.0)
CT = (0.0, 0.8, 0.8, 0.8, 0.7, 0.3, 0.1, 0.0)
RESOURCE = Resource("synthetic", 100.0, (0.25,) * 4, (8.0,) * 4, (2.0,) * 4, 0.0, 0.1)
A = Turbine("a", "owner-a", 0.0, 0.0, 100.0, 80.0, CURVE, POWER, CT, "fixture")
B = replace(A, turbine_id="b", owner_id="owner-b", x_m=500.0)


def test_homogeneous_parity_with_existing_wake_engine() -> None:
    result = screen((A, B), RESOURCE)
    reference = model_wake_loss(
        wind_speed_ms=CURVE,
        power_kw=POWER,
        thrust_coefficient=CT,
        rotor_diameter_m=80.0,
        hub_height_m=100.0,
        layout_x_m=(0.0, 500.0),
        layout_y_m=(0.0, 0.0),
        weibull_a=8.0,
        weibull_k=2.0,
        wind_rose_freq=(0.25,) * 4,
        turbulence_intensity=0.1,
    )
    assert result.total.gross_gwh == pytest.approx(reference.aep_gross_gwh, rel=1e-10)
    assert result.total.waked_gwh == pytest.approx(reference.aep_wake_gwh, rel=1e-10)


def test_mixed_height_shear_and_single_turbine_no_wake() -> None:
    resource = replace(RESOURCE, shear_alpha=0.2)
    low = screen((A,), resource)
    high = screen((replace(A, hub_height_m=150.0),), resource)
    assert low.total.waked_gwh == pytest.approx(low.total.gross_gwh)
    assert high.total.waked_gwh == pytest.approx(high.total.gross_gwh)
    assert high.total.gross_gwh > low.total.gross_gwh
    # At the reference height, changing shear alone cannot change gross AEP.
    assert low.total.gross_gwh == pytest.approx(screen((A,), RESOURCE).total.gross_gwh)


def test_reciprocal_owner_ledger_and_order_invariance() -> None:
    high = replace(B, hub_height_m=120.0)
    r = screen((A, high), replace(RESOURCE, shear_alpha=0.15))
    reverse = screen((high, A), replace(RESOURCE, shear_alpha=0.15))
    assert r.total.waked_gwh == pytest.approx(reverse.total.waked_gwh)
    assert r.total.gross_gwh == pytest.approx(fsum(e.gross_gwh for _, e in r.owners))
    assert r.total.waked_gwh == pytest.approx(fsum(e.waked_gwh for _, e in r.owners))
    assert all(e.waked_gwh < e.gross_gwh for _, e in r.owners)


def test_duplicate_physical_turbine_and_coordinate_refused() -> None:
    with pytest.raises(ValueError, match="population"):
        screen((A, A), RESOURCE)
    with pytest.raises(ValueError, match="coordinates"):
        screen((A, replace(B, x_m=0.0)), RESOURCE)


@pytest.mark.parametrize(
    "resource",
    [
        replace(RESOURCE, reference_height_m=0.0),
        replace(RESOURCE, sector_frequency=(0.1,) * 4),
        replace(RESOURCE, shear_alpha=float("nan")),
        replace(RESOURCE, turbulence_intensity=0.0),
    ],
)
def test_invalid_resource_refused(resource: Resource) -> None:
    with pytest.raises(ValueError):
        screen((A,), resource)


def test_invalid_geometry_and_curve_refused() -> None:
    with pytest.raises(ValueError, match="geometry"):
        screen((replace(A, hub_height_m=30.0),), RESOURCE)
    with pytest.raises(ValueError, match="curve"):
        screen((replace(A, power_kw=(1.0,)),), RESOURCE)
