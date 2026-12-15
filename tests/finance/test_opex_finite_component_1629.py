"""Refuse derived OPEX overflows before a nonfinite share reaches cashflow."""

from typing import Any

import pytest

from finance.cashflow_v14_params import (
    _resolve_opex_currency_split,
    opex_component_amounts_usd,
)


def _config(components: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "opex": {
            "currency_split": {
                "usd_escalation_pct": 2.5,
                "lkr_escalation_pct": 5.0,
                "components": components,
            }
        }
    }


@pytest.mark.parametrize(
    ("components", "match"),
    [
        (
            [
                {
                    "name": "overflow",
                    "usd_per_unit_year": 1e308,
                    "units": 1e308,
                    "usd_share": 1.0,
                }
            ],
            "derived amount must be finite",
        ),
        (
            [
                {"name": "a", "usd_per_year": 1e308, "usd_share": 1.0},
                {"name": "b", "usd_per_year": 1e308, "usd_share": 1.0},
            ],
            "rollup must be finite",
        ),
        (
            [
                {"name": "a", "usd_per_year": 1e308, "usd_share": 0.0},
                {"name": "b", "usd_per_year": 1e308, "usd_share": 0.0},
            ],
            "rollup must be finite",
        ),
    ],
)
def test_overflow_rejected_in_finance_and_reporting(
    components: list[dict[str, Any]], match: str
) -> None:
    cfg = _config(components)
    with pytest.raises(ValueError, match=match):
        _resolve_opex_currency_split(cfg)
    with pytest.raises(ValueError, match=match):
        opex_component_amounts_usd(cfg)


@pytest.mark.parametrize("scale", [1.0, 1e300])
def test_finite_rollup_preserves_amount_and_share(scale: float) -> None:
    cfg = _config(
        [
            {"name": "local", "usd_per_year": 6.0 * scale, "usd_share": 0.0},
            {
                "name": "foreign",
                "usd_per_unit_year": 2.0 * scale,
                "units": 2.0,
                "usd_share": 1.0,
            },
        ]
    )
    split = _resolve_opex_currency_split(cfg)
    assert split is not None
    assert split.usd_share == pytest.approx(0.4, rel=1e-15)
    assert opex_component_amounts_usd(cfg) == {
        "local": 6.0 * scale,
        "foreign": 4.0 * scale,
    }
