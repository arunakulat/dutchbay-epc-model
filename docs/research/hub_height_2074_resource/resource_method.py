"""HH02 research-only distribution-level mixed-height resource screening.

Use PyWake's heterogeneous turbine geometry and explicit power-law shear.
The supplied sector distributions refer to one reference height and density
basis. This is not a chronological dispatch record, source admission, or a
certified yield. Never feed this result into canonical finance.
"""

from dataclasses import dataclass
from math import fsum, isclose, isfinite
from typing import Any

import numpy as np

from wind_resource.bankable_aep import gaussian_k_star


@dataclass(frozen=True)
class Turbine:
    """One physical turbine with a unique identity and explicit geometry."""

    turbine_id: str
    owner_id: str
    x_m: float
    y_m: float
    hub_height_m: float
    rotor_diameter_m: float
    wind_speed_ms: tuple[float, ...]
    power_kw: tuple[float, ...]
    thrust_coefficient: tuple[float, ...]
    curve_id: str


@dataclass(frozen=True)
class Resource:
    """Explicit sector-wise Weibull basis at a common reference height."""

    basis_id: str
    reference_height_m: float
    sector_frequency: tuple[float, ...]
    weibull_a_ms: tuple[float, ...]
    weibull_k: tuple[float, ...]
    shear_alpha: float
    turbulence_intensity: float


@dataclass(frozen=True)
class Energy:
    """Annual gross and post-wake energy on the same distribution basis."""

    gross_gwh: float
    waked_gwh: float


@dataclass(frozen=True)
class TurbineEnergy:
    """Physical turbine attribution; every turbine is counted once."""

    turbine_id: str
    owner_id: str
    energy: Energy


@dataclass(frozen=True)
class Screen:
    """Noncanonical screen; no permission to use in finance or certification."""

    basis_id: str
    turbines: tuple[TurbineEnergy, ...]
    owners: tuple[tuple[str, Energy], ...]
    total: Energy


def _finite(value: float) -> bool:
    return not isinstance(value, bool) and isfinite(value)


def _positive(value: float) -> bool:
    return _finite(value) and value > 0


def _require_id(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing source or physical identity")


def _validate(turbines: tuple[Turbine, ...], resource: Resource) -> None:
    _require_id(resource.basis_id)
    if not _positive(resource.reference_height_m):
        raise ValueError("invalid reference height")
    n = len(resource.sector_frequency)
    if (
        n == 0
        or len(resource.weibull_a_ms) != n
        or len(resource.weibull_k) != n
        or not all(_finite(p) and p >= 0 for p in resource.sector_frequency)
        or not isclose(fsum(resource.sector_frequency), 1.0, abs_tol=1e-10)
        or not all(_positive(a) for a in resource.weibull_a_ms)
        or not all(_positive(k) for k in resource.weibull_k)
        or not _finite(resource.shear_alpha)
        or not _positive(resource.turbulence_intensity)
        or resource.turbulence_intensity > 1
    ):
        raise ValueError("invalid resource distribution or shear/TI")
    if not turbines or len({t.turbine_id for t in turbines}) != len(turbines):
        raise ValueError("duplicate or empty physical turbine population")
    if len({(t.x_m, t.y_m) for t in turbines}) != len(turbines):
        raise ValueError("duplicate turbine coordinates")
    for t in turbines:
        for value in (t.turbine_id, t.owner_id, t.curve_id):
            _require_id(value)
        if not (
            _finite(t.x_m)
            and _finite(t.y_m)
            and _positive(t.hub_height_m)
            and _positive(t.rotor_diameter_m)
            and t.hub_height_m > t.rotor_diameter_m / 2
        ):
            raise ValueError("invalid turbine geometry")
        if (
            len(t.wind_speed_ms) < 2
            or len(t.wind_speed_ms) != len(t.power_kw)
            or len(t.wind_speed_ms) != len(t.thrust_coefficient)
            or not all(_finite(w) and w >= 0 for w in t.wind_speed_ms)
            or any(
                a >= b
                for a, b in zip(t.wind_speed_ms, t.wind_speed_ms[1:], strict=False)
            )
            or not all(_finite(p) and p >= 0 for p in t.power_kw)
            or not all(_finite(c) and 0 <= c <= 1 for c in t.thrust_coefficient)
        ):
            raise ValueError("invalid aligned turbine power/Ct curve")


def _combine(items: tuple[Energy, ...]) -> Energy:
    return Energy(
        fsum(item.gross_gwh for item in items),
        fsum(item.waked_gwh for item in items),
    )


def screen(turbines: tuple[Turbine, ...], resource: Resource) -> Screen:
    """Evaluate all turbines in one reciprocal PyWake flow and attribute energy.

    Power curves must already share the specified wind-speed/density basis.
    Shear is applied exactly once by PyWake from the supplied reference height.
    The result is a stationary annual distribution screen, not chronological
    AEP, a P-level, or admitted finance input.
    """
    _validate(turbines, resource)
    try:
        from py_wake.literature.gaussian_models import Bastankhah_PorteAgel_2014
        from py_wake.site import UniformWeibullSite
        from py_wake.site.shear import PowerShear
        from py_wake.wind_turbines import WindTurbine, WindTurbines
        from py_wake.wind_turbines.power_ct_functions import PowerCtTabular
    except ImportError as exc:
        raise RuntimeError("mixed-height screening requires the wind extra") from exc

    # PyWake turbine types bind each physical unit's height, diameter and curve.
    types: list[Any] = [
        WindTurbine(
            name=t.turbine_id,
            diameter=t.rotor_diameter_m,
            hub_height=t.hub_height_m,
            powerCtFunction=PowerCtTabular(
                np.asarray(t.wind_speed_ms),
                np.asarray(t.power_kw) * 1000.0,
                "w",
                np.asarray(t.thrust_coefficient),
            ),
        )
        for t in turbines
    ]
    site = UniformWeibullSite(
        p_wd=np.asarray(resource.sector_frequency),
        a=np.asarray(resource.weibull_a_ms),
        k=np.asarray(resource.weibull_k),
        ti=resource.turbulence_intensity,
        shear=PowerShear(h_ref=resource.reference_height_m, alpha=resource.shear_alpha),
    )
    wfm = Bastankhah_PorteAgel_2014(
        site,
        WindTurbines.from_WindTurbine_lst(types),
        k=gaussian_k_star(resource.turbulence_intensity),
    )
    sim = wfm(
        np.asarray([t.x_m for t in turbines]),
        np.asarray([t.y_m for t in turbines]),
        type=np.arange(len(turbines)),
    )
    gross = np.asarray(
        sim.aep(with_wake_loss=False).sum(["wd", "ws"]).values, dtype=float
    )
    waked = np.asarray(sim.aep().sum(["wd", "ws"]).values, dtype=float)
    if gross.shape != (len(turbines),) or waked.shape != gross.shape:
        raise ValueError("unexpected per-turbine energy shape")
    if not (
        np.all(np.isfinite(gross))
        and np.all(np.isfinite(waked))
        and np.all(gross >= 0)
        and np.all(waked >= 0)
        and np.all(waked <= gross + 1e-9)
    ):
        raise ValueError("invalid per-turbine gross/waked energy")
    rows = tuple(
        TurbineEnergy(t.turbine_id, t.owner_id, Energy(float(g), float(w)))
        for t, g, w in zip(turbines, gross, waked, strict=True)
    )
    owners = tuple(
        (owner, _combine(tuple(r.energy for r in rows if r.owner_id == owner)))
        for owner in sorted({r.owner_id for r in rows})
    )
    return Screen(
        resource.basis_id, rows, owners, _combine(tuple(r.energy for r in rows))
    )
