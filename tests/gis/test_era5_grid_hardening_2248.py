"""Hardening tests for ERA5 grid WGS84 bounds, finiteness, and array validation (#2248)."""

from __future__ import annotations

import numpy as np
import pytest

from wind_resource.era5_grid import (
    CellResult,
    GridSpec,
    assemble_grids,
    downscale_bilinear,
    order_cell_results,
    spatial_representativeness,
    validate_downscale_footprint,
    validate_wgs84_bounds,
)


def _sample_cells(spec: GridSpec) -> list[CellResult]:
    return [
        CellResult(
            lat=lat,
            lon=lon,
            ws150_mean=8.0 + 0.1 * idx,
            capacity_factor=0.42,
            aep_per_turbine_gwh=18.5,
        )
        for idx, (lat, lon) in enumerate(spec.cell_centers())
    ]


def test_grid_spec_rejects_blank_name_bool_n_and_nonfinite_cell_deg() -> None:
    with pytest.raises(ValueError, match="non-empty string"):
        GridSpec("   ", 8.0, 79.8)
    with pytest.raises(ValueError, match="int >= 2"):
        GridSpec("coarse", 8.0, 79.8, n=True)
    with pytest.raises(ValueError, match="finite number > 0"):
        GridSpec("coarse", 8.0, 79.8, cell_deg=float("nan"))
    with pytest.raises(ValueError, match="finite number > 0"):
        GridSpec("coarse", 8.0, 79.8, cell_deg=float("inf"))
    with pytest.raises(ValueError, match="finite number > 0"):
        GridSpec("coarse", 8.0, 79.8, cell_deg=True)


def test_validate_wgs84_bounds_accepts_valid_and_rejects_out_of_range() -> None:
    valid = GridSpec("coarse", 8.0, 79.8, n=3, cell_deg=0.25, mode="native")
    validate_wgs84_bounds(valid)

    over_pole = GridSpec("north_pole", 89.9, 0.0, n=3, cell_deg=0.25, mode="native")
    with pytest.raises(ValueError, match="WGS84"):
        validate_wgs84_bounds(over_pole)

    over_dateline = GridSpec(
        "antimeridian", 0.0, 179.9, n=3, cell_deg=0.25, mode="native"
    )
    with pytest.raises(ValueError, match="WGS84"):
        validate_wgs84_bounds(over_dateline)

    nan_center = GridSpec("nan_center", float("nan"), 79.8, n=2, cell_deg=0.25)
    with pytest.raises(ValueError, match="footprint"):
        validate_wgs84_bounds(nan_center)


def test_order_cell_results_and_downscale_reject_out_of_wgs84_bounds() -> None:
    over_pole = GridSpec("north_pole", 89.9, 0.0, n=2, cell_deg=0.5, mode="native")
    with pytest.raises(ValueError, match="WGS84"):
        order_cell_results(_sample_cells(over_pole), over_pole)

    fine_pole = GridSpec("fine_pole", 89.9, 0.0, n=2, cell_deg=0.1, mode="interpolated")
    with pytest.raises(ValueError, match="WGS84"):
        validate_downscale_footprint(over_pole, fine_pole)


def test_assemble_grids_rejects_nonfinite_and_bool_cell_fields() -> None:
    spec = GridSpec("coarse", 8.0, 79.8, n=2, cell_deg=0.25, mode="native")
    cells = _sample_cells(spec)

    bad_nan = [
        CellResult(
            lat=cells[0].lat,
            lon=cells[0].lon,
            ws150_mean=float("nan"),
            capacity_factor=0.4,
            aep_per_turbine_gwh=18.0,
        ),
        *cells[1:],
    ]
    with pytest.raises(ValueError, match="non-finite"):
        assemble_grids(bad_nan, 2)

    bad_bool = [
        CellResult(
            lat=cells[0].lat,
            lon=cells[0].lon,
            ws150_mean=8.0,
            capacity_factor=True,
            aep_per_turbine_gwh=18.0,
        ),
        *cells[1:],
    ]
    with pytest.raises(ValueError, match="non-numeric"):
        assemble_grids(bad_bool, 2)


def test_spatial_representativeness_rejects_bad_tolerances_and_nonfinite_ws() -> None:
    spec = GridSpec("coarse", 8.0, 79.8, n=3, cell_deg=0.25, mode="native")
    cells = _sample_cells(spec)

    with pytest.raises(ValueError, match="spread_tol_pct"):
        spatial_representativeness(cells, 3, spread_tol_pct=-1.0)
    with pytest.raises(ValueError, match="deviation_tol_pct"):
        spatial_representativeness(cells, 3, deviation_tol_pct=float("nan"))

    bad_cells = [
        CellResult(
            lat=cells[0].lat,
            lon=cells[0].lon,
            ws150_mean=float("inf"),
            capacity_factor=0.4,
            aep_per_turbine_gwh=18.0,
        ),
        *cells[1:],
    ]
    with pytest.raises(ValueError, match="finite"):
        spatial_representativeness(bad_cells, 3)


def test_downscale_bilinear_rejects_empty_wrong_shape_and_nonfinite_coarse() -> None:
    coarse_spec = GridSpec("coarse", 8.0, 79.8, n=3, cell_deg=0.25, mode="native")
    fine_spec = GridSpec("fine", 8.0, 79.8, n=3, cell_deg=0.05, mode="interpolated")

    with pytest.raises(ValueError, match="empty"):
        downscale_bilinear({}, coarse_spec, fine_spec)

    with pytest.raises(ValueError, match="shape"):
        downscale_bilinear(
            {"ws150_mean": np.ones((2, 2), dtype=np.float32)},
            coarse_spec,
            fine_spec,
        )

    bad_arr = np.ones((3, 3), dtype=np.float32)
    bad_arr[1, 1] = np.nan
    with pytest.raises(ValueError, match="non-finite"):
        downscale_bilinear({"ws150_mean": bad_arr}, coarse_spec, fine_spec)


def test_downscale_bilinear_rejects_masked_bool_complex_and_object_arrays() -> None:
    coarse_spec = GridSpec("coarse", 8.0, 79.8, n=3, cell_deg=0.25, mode="native")
    fine_spec = GridSpec("fine", 8.0, 79.8, n=3, cell_deg=0.05, mode="interpolated")

    masked = np.ma.masked_array(
        np.full((3, 3), -9999.0, dtype=np.float32),
        mask=[[True, False, False], [False, False, False], [False, False, False]],
    )
    with pytest.raises(ValueError, match="MaskedArray"):
        downscale_bilinear({"ws150_mean": masked}, coarse_spec, fine_spec)

    for bad_dtype_arr in (
        np.ones((3, 3), dtype=bool),
        np.ones((3, 3), dtype=np.complex128),
        np.full((3, 3), "8.0", dtype=object),
        np.full((3, 3), "8.0"),
    ):
        with pytest.raises(ValueError, match="real numeric dtype"):
            downscale_bilinear(
                {"ws150_mean": bad_dtype_arr},  # type: ignore[dict-item]
                coarse_spec,
                fine_spec,
            )

    overflow_arr = np.full((3, 3), 1e39, dtype=np.float64)
    with pytest.raises(ValueError, match="non-finite"):
        downscale_bilinear(
            {"ws150_mean": overflow_arr},  # type: ignore[dict-item]
            coarse_spec,
            fine_spec,
        )


def test_assemble_grids_and_spatial_representativeness_reject_overflow_and_accept_numpy_cell_deg() -> (
    None
):
    np_spec = GridSpec(
        "coarse",
        8.0,
        79.8,
        n=3,
        cell_deg=float(np.float32(0.25)),
        mode="native",
    )
    raw_np_spec = GridSpec(
        "coarse_np",
        8.0,
        79.8,
        n=3,
        cell_deg=np.float32(0.25),  # type: ignore[arg-type]
        mode="native",
    )
    assert raw_np_spec.bbox() == np_spec.bbox()

    cells_f32_overflow = [
        CellResult(
            lat=lat,
            lon=lon,
            ws150_mean=1e39 if idx == 0 else 8.0,
            capacity_factor=0.42,
            aep_per_turbine_gwh=18.5,
        )
        for idx, (lat, lon) in enumerate(np_spec.cell_centers())
    ]
    with pytest.raises(ValueError, match="overflowed float32"):
        assemble_grids(cells_f32_overflow, 3)

    cells_f64_mean_overflow = [
        CellResult(
            lat=lat,
            lon=lon,
            ws150_mean=1e308,
            capacity_factor=0.42,
            aep_per_turbine_gwh=18.5,
        )
        for lat, lon in np_spec.cell_centers()
    ]
    with pytest.raises(ValueError, match="overflowed to non-finite"):
        spatial_representativeness(cells_f64_mean_overflow, 3)

    cells_f64_spread_overflow = [
        CellResult(
            lat=lat,
            lon=lon,
            ws150_mean=(-5e306 if idx == 0 else 1e307),
            capacity_factor=0.42,
            aep_per_turbine_gwh=18.5,
        )
        for idx, (lat, lon) in enumerate(np_spec.cell_centers())
    ]
    with pytest.raises(ValueError, match="overflowed to non-finite"):
        spatial_representativeness(cells_f64_spread_overflow, 3)


def test_downscale_clamps_hull_preventing_cf_overshoot_and_refuses_unphysical_inputs() -> (
    None
):
    """#2911: steep coarse CF=0.90 gradient never overshoots 1.0, and negative ws / CF>1 fail loud."""
    coarse = GridSpec("coarse", 8.0, 79.8, n=2, cell_deg=0.25, mode="native")
    # Same-footprint fine grid has outer cell centres in the half-cell rim outside coarse centres:
    # linear extrapolation previously yielded CF = 1.075 > 1.0 on a 0.20 -> 0.90 gradient.
    fine = GridSpec("fine", 8.0, 79.8, n=4, cell_deg=0.125, mode="interpolated")
    steep_cf = np.array([[0.20, 0.90], [0.20, 0.90]], dtype=np.float32)
    steep_ws = np.array([[0.5, 14.0], [0.5, 14.0]], dtype=np.float32)

    out = downscale_bilinear(
        {"capacity_factor": steep_cf, "ws150_mean": steep_ws},
        coarse,
        fine,
    )
    assert float(out["capacity_factor"].max()) <= 1.0
    assert float(out["capacity_factor"].max()) <= 0.90 + 1e-6
    assert float(out["capacity_factor"].min()) >= 0.20 - 1e-6
    assert float(out["ws150_mean"].min()) >= 0.5 - 1e-6

    # Negative wind speeds and out-of-[0, 1] capacity factors are refused loudly.
    neg_ws = np.array([[-0.1, 8.0], [7.0, 8.0]], dtype=np.float32)
    with pytest.raises(ValueError, match="negative wind speeds"):
        downscale_bilinear({"ws150_mean": neg_ws}, coarse, fine)

    bad_cf = np.array([[0.3, 1.05], [0.3, 0.4]], dtype=np.float32)
    with pytest.raises(ValueError, match="capacity_factor"):
        downscale_bilinear({"capacity_factor": bad_cf}, coarse, fine)

    cells = _sample_cells(coarse)
    neg_cell = [
        CellResult(cells[0].lat, cells[0].lon, -1.0, 0.4, 15.0),
        *cells[1:],
    ]
    with pytest.raises(ValueError, match="ws150_mean"):
        assemble_grids(neg_cell, 2)
    with pytest.raises(ValueError, match="ws150_mean"):
        order_cell_results(neg_cell, coarse)
