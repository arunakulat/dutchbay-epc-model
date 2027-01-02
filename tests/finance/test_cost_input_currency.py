"""Negative controls for misleading LKR project-cost inputs (#1627)."""

from __future__ import annotations

import random
import re
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from finance.capex_price_basis import apply_capex_price_basis
from finance.cashflow_v14 import build_annual_rows
from finance.cashflow_v14_params import _build_cashflow_params
from finance.cost_input_currency import _words, validate_cost_input_currencies
from finance.debt.capex import _extract_capex_base_usd

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(params=["wind", "solar_bess"])
def scenario(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Load each committed Blue Whale scenario without editing its input data."""
    path = ROOT / "scenarios" / f"blue_whale_{request.param}_lot5b_2026.yaml"
    # #1899: as the pipeline evaluates it, with the declared capex price date applied.
    return apply_capex_price_basis(dict(yaml.safe_load(path.read_text())))


@pytest.mark.parametrize("amount", [0.0, 1.0, None, float("nan")])
def test_native_lkr_opex_is_refused_even_beside_usd(
    scenario: dict[str, Any], amount: object
) -> None:
    """A supplied LKR amount must never vanish behind the supported USD value."""
    scenario["opex"]["lkr_per_year"] = amount
    with pytest.raises(ConfigValidationError, match=r"opex\.lkr_per_year"):
        validate_config_for_v14(
            scenario, config_path="currency-input-test", modules=["cashflow", "debt"]
        )
    with pytest.raises(ValueError, match=r"opex\.lkr_per_year.*opex\.usd_per_year"):
        _build_cashflow_params(scenario)
    with pytest.raises(ValueError, match=r"opex\.lkr_per_year"):
        build_annual_rows(scenario)


@pytest.mark.parametrize(
    "key", ["lkr_annual", "annual_opex_lkr", "LKR_per_year", "lkr_per_yaer"]
)
def test_alternate_native_lkr_keys_cannot_bypass_guard(key: str) -> None:
    """Unknown amount aliases and typos fail rather than select USD silently."""
    with pytest.raises(ValueError, match="native-LKR opex"):
        validate_cost_input_currencies({"opex": {"usd_per_year": 10.0, key: 1000.0}})


@pytest.mark.parametrize("amount", [0.0, 1.0, None, float("nan")])
def test_mixed_capex_currencies_are_refused(
    scenario: dict[str, Any], amount: object
) -> None:
    """Debt and tax cannot select different project-cost currencies."""
    scenario["capex"]["lkr_total"] = amount
    with pytest.raises(ConfigValidationError, match=r"capex\.lkr_total"):
        validate_config_for_v14(
            scenario, config_path="currency-input-test", modules=["cashflow", "debt"]
        )
    with pytest.raises(
        ValueError, match=r"capex\.lkr_total.*tax\.depreciable_capex_lkr"
    ):
        _extract_capex_base_usd(scenario)
    with pytest.raises(ValueError, match=r"capex\.lkr_total"):
        build_annual_rows(scenario)


@pytest.mark.parametrize(
    "usd_config",
    [
        {"finance": {"capex_usd": 10.0}},
        {"costs": {"total_capex": 10.0}},
        {"capex_total_usd": 10.0},
        {"CAPEX": {"USD_TOTAL": 10.0}},
        {"capex": {"derive_from_breakdown": True, "breakdown": {"plant_usd": 10.0}}},
    ],
)
def test_legacy_usd_paths_do_not_hide_capex_conflict(
    usd_config: dict[str, Any],
) -> None:
    """The guard covers aliases and a bottom-up USD breakdown, too."""
    cfg = deepcopy(usd_config)
    section = "CAPEX" if "CAPEX" in cfg else "capex"
    cfg.setdefault(section, {})["lkr_total"] = 200.0
    with pytest.raises(ValueError, match=rf"{section}\.lkr_total"):
        _extract_capex_base_usd(cfg)


def test_committed_usd_inputs_remain_supported(scenario: dict[str, Any]) -> None:
    """The refusal guard leaves the original configured USD amounts untouched."""
    validate_config_for_v14(
        scenario, config_path="currency-input-test", modules=["cashflow", "debt"]
    )
    assert (
        _build_cashflow_params(scenario).opex_usd_per_year
        == scenario["opex"]["usd_per_year"]
    )
    assert _extract_capex_base_usd(scenario) == scenario["capex"]["usd_total"]


@pytest.mark.parametrize("tax_key", ["depreciable_capex_lkr", "dep_base_lkr"])
def test_explicit_tax_only_basis_does_not_change_debt_cost(
    scenario: dict[str, Any], tax_key: str
) -> None:
    """An intentional tax-only basis remains distinct from financed project cost."""
    scenario["tax"][tax_key] = 123456789.0
    validate_config_for_v14(
        scenario, config_path="currency-input-test", modules=["cashflow", "debt"]
    )
    validate_cost_input_currencies(scenario)
    assert _extract_capex_base_usd(scenario) == scenario["capex"]["usd_total"]


def test_lkr_only_capex_is_not_promoted_to_supported_financing(
    scenario: dict[str, Any],
) -> None:
    """Legacy direct tax fallback is not a native-LKR financing contract."""
    scenario["capex"] = {"lkr_total": 123456789.0}
    validate_cost_input_currencies(scenario)
    with pytest.raises(ConfigValidationError, match="epc_usd_total"):
        validate_config_for_v14(
            scenario, config_path="currency-input-test", modules=["cashflow", "debt"]
        )
    with pytest.raises(ValueError, match="CAPEX extractor"):
        _extract_capex_base_usd(scenario)


@pytest.mark.parametrize(
    "section,key", [("capex", "lkr_total"), ("opex", "lkr_per_year")]
)
@pytest.mark.parametrize("variant_first", [False, True])
def test_case_colliding_sections_cannot_mask_consumed_costs(
    scenario: dict[str, Any], section: str, key: str, variant_first: bool
) -> None:
    """Refuse the consumed canonical block regardless of alias insertion order."""
    scenario[section][key] = 123456789.0
    variant = {section.upper(): {}}
    cfg = {**variant, **scenario} if variant_first else {**scenario, **variant}
    # The section is named by whichever check meets it first: the cost check, or since
    # #3061 the lookup that refuses one setting in two spellings.
    message = rf"{section}\.{key}|one setting written twice"
    with pytest.raises(ValueError, match=message):
        _build_cashflow_params(cfg)
    with pytest.raises(ValueError, match=message):
        _extract_capex_base_usd(cfg)
    with pytest.raises(ValueError, match=message):
        build_annual_rows(cfg)
    with pytest.raises(ConfigValidationError, match=message):
        validate_config_for_v14(
            cfg, config_path="case-collision", modules=["cashflow", "debt"]
        )


@pytest.mark.parametrize("variant_first", [False, True])
def test_null_colliding_alias_cannot_erase_financed_usd(
    scenario: dict[str, Any], variant_first: bool
) -> None:
    """A null case alias must not grant the LKR-only tax-fallback exception."""
    capex = scenario["capex"]
    variant = {"USD_TOTAL": None}
    scenario["capex"] = {**variant, **capex} if variant_first else {**capex, **variant}
    scenario["capex"]["lkr_total"] = 123456789.0
    with pytest.raises(ValueError, match=r"capex\.lkr_total"):
        _extract_capex_base_usd(scenario)
    with pytest.raises(ValueError, match=r"capex\.lkr_total"):
        build_annual_rows(scenario)


@pytest.mark.parametrize(
    "section,key", [("capex", "lkr_total"), ("opex", "lkr_per_year")]
)
@pytest.mark.parametrize("spelling", ["upper", "mixed"])
@pytest.mark.parametrize("variant_first", [False, True])
def test_native_cost_in_case_variant_cannot_disappear(
    scenario: dict[str, Any],
    section: str,
    key: str,
    spelling: str,
    variant_first: bool,
) -> None:
    """Unused case variants must not silently discard a monetary input (#1643)."""
    name = section.upper() if spelling == "upper" else section.title()
    variant = {name: {key: 123456789.0}}
    cfg = {**variant, **scenario} if variant_first else {**scenario, **variant}
    message = rf"{name}\.{key}|one setting written twice"
    with pytest.raises(ConfigValidationError, match=message):
        validate_config_for_v14(
            cfg, config_path="inverse-collision", modules=["cashflow", "debt"]
        )
    for resolver in (
        _build_cashflow_params,
        _extract_capex_base_usd,
        build_annual_rows,
    ):
        with pytest.raises(ValueError, match=message):
            resolver(cfg)


def test_noncanonical_lkr_tax_fallback_is_refused(scenario: dict[str, Any]) -> None:
    """The legacy tax fallback has an exact spelling; an unused alias is unsafe."""
    scenario["capex"] = {}
    scenario["CAPEX"] = {"lkr_total": 123456789.0}
    with pytest.raises(ValueError, match=r"CAPEX\.lkr_total"):
        _build_cashflow_params(scenario)


def test_a_long_cost_name_is_read() -> None:
    started = time.perf_counter()
    assert len(_words("A" * 60_000)) == 1
    validate_cost_input_currencies({"capex": {"A" * 60_000: 1.0}})
    assert time.perf_counter() - started < 5.0


def test_names_are_split_into_the_same_words_as_before() -> None:
    """The present pattern gives the words that the earlier pattern gave."""

    def earlier(key: str) -> tuple[str, ...]:
        split = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
        split = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", split)
        return tuple(word for word in re.split(r"[^a-z0-9]+", split.lower()) if word)

    draw = random.Random(1)
    names = ["LKRPerYear", "usdLKRTotal", "EPCCostLKR", "lkr-per year", "ABCDe"]
    names += [
        "".join(draw.choices("ABab1_- ", k=draw.randrange(12))) for _ in range(5000)
    ]
    assert [_words(name) for name in names] == [earlier(name) for name in names]
