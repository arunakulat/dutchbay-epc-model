"""Strict opt-in native-currency flat CAPEX conversion and provenance."""

from __future__ import annotations

import copy
import math
from datetime import date
from decimal import Decimal
from typing import Any, Mapping


def _number(value: Any, path: str) -> float:
    """Read a strictly positive finite monetary amount or FX rate."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path} must be a finite positive number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{path} must be a finite positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{path} must be a finite positive number")
    return number


def _date(value: Any, path: str) -> str:
    """Require an explicitly supplied canonical ISO calendar date."""
    if not isinstance(value, str):
        raise ValueError(f"{path} must be an ISO date YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{path} must be an ISO date YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{path} must be an ISO date YYYY-MM-DD")
    return value


def _unique(mapping: Mapping[str, Any], path: str) -> None:
    """Refuse case-colliding names before choosing any monetary input."""
    keys = [k.lower() for k in mapping if isinstance(k, str)]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{path} contains duplicate case variants")


def normalize_native_capex(config: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve native CAPEX to USD once, preserving its declared provenance.

    Conversion FX is declared as the financial-close rate, dated at that close, and on
    authored configurations is derived from ``fx.start_lkr_per_usd`` (DOM-1645-03). On
    already-resolved configurations, ``native_input_applied`` must still match
    ``fx.start_lkr_per_usd``. No source is authenticated.

    Args:
        config: Authored or already resolved scenario. ``capex.input`` contains
            currency, amount, price_date, financial_close_date and conversion;
            conversion contains rate_lkr_per_usd, date, source and basis.

    Returns:
        A copied configuration with one USD amount and original-input provenance.

    Raises:
        ValueError: An amount, date, FX basis, alias or saved provenance conflicts.
    """
    cap_names = [k for k in config if isinstance(k, str) and k.lower() == "capex"]
    if not cap_names:
        return dict(config)
    candidates = [config[k] for k in cap_names if isinstance(config[k], Mapping)]
    if not any(
        any(
            isinstance(k, str) and k.lower() in {"input", "native_input_applied"}
            for k in c
        )
        for c in candidates
    ):
        return dict(config)
    _unique(config, "config")
    cap = config[cap_names[0]]
    _unique(cap, "capex")
    names = {k.lower(): k for k in cap if isinstance(k, str)}
    for key in ("price_basis", "price_basis_applied", "cost_basis_year"):
        if key in names and names[key] != key:
            raise ValueError(
                f"native CAPEX requires canonical capex.{key}; got {names[key]}"
            )
    if cap_names[0] != "capex" or any(
        names.get(k, k) != k for k in ("input", "native_input_applied")
    ):
        raise ValueError("native CAPEX requires canonical lowercase capex.input keys")
    if "input" in cap and "native_input_applied" in cap:
        raise ValueError(
            "capex.input conflicts with already resolved native input; start from the authored config"
        )
    applied = cap.get("native_input_applied")
    if applied is not None:
        if not isinstance(applied, Mapping) or set(applied) != {
            "input",
            "usd_at_price_date",
        }:
            raise ValueError("invalid capex.native_input_applied provenance")
        block = applied["input"]
    else:
        block = cap.get("input")
    if not isinstance(block, Mapping):
        raise ValueError("capex.input must be a mapping")
    _unique(block, "capex.input")
    if set(block) != {
        "currency",
        "amount",
        "price_date",
        "conversion",
        "financial_close_date",
    }:
        raise ValueError(
            "capex.input requires exactly currency, amount, price_date, conversion and financial_close_date"
        )
    currency = block["currency"]
    if currency not in ("LKR", "USD"):
        raise ValueError("capex.input.currency must be LKR or USD")
    amount = _number(block["amount"], "capex.input.amount")
    price_date = _date(block["price_date"], "capex.input.price_date")
    close_date = _date(
        block["financial_close_date"], "capex.input.financial_close_date"
    )
    project = config.get("project")
    if isinstance(project, Mapping) and project.get("cod_year") is not None:
        from finance.debt_v14 import _resolve_construction_periods

        cod_year = _number(project["cod_year"], "project.cod_year")
        if cod_year != int(cod_year):
            raise ValueError("project.cod_year must be a whole calendar year")
        if int(close_date[:4]) != cod_year - _resolve_construction_periods(
            dict(config)
        ):
            raise ValueError(
                "capex.input.financial_close_date must match the model financial-close year"
            )
    if price_date > close_date:
        raise ValueError("capex.input.price_date cannot be after financial close")
    if applied is None and "price_basis_applied" in cap:
        raise ValueError(
            "capex.input cannot coexist with an applied price basis; use the authored config"
        )
    if "price_basis" in cap and "price_basis_applied" in cap:
        raise ValueError("capex.price_basis cannot coexist with price_basis_applied")
    if "cost_basis_year" in cap and cap["cost_basis_year"] != int(price_date[:4]):
        raise ValueError("capex.cost_basis_year must match capex.input.price_date")
    conversion = block["conversion"]
    if not isinstance(conversion, Mapping):
        raise ValueError("capex.input.conversion must be a mapping")
    _unique(conversion, "capex.input.conversion")
    if set(conversion) != {"rate_lkr_per_usd", "date", "source", "basis"}:
        raise ValueError(
            "capex.input.conversion requires rate_lkr_per_usd, date, source and basis"
        )
    rate = _number(
        conversion["rate_lkr_per_usd"], "capex.input.conversion.rate_lkr_per_usd"
    )
    if (
        conversion["basis"] != "financial_close"
        or _date(conversion["date"], "capex.input.conversion.date") != close_date
    ):
        raise ValueError(
            "capex.input.conversion must be the dated financial_close rate, not a quote-date rate"
        )
    if not isinstance(conversion["source"], str) or not conversion["source"].strip():
        raise ValueError(
            "capex.input.conversion.source must be a non-empty provenance string"
        )
    fx = config.get("fx")
    if not isinstance(fx, Mapping):
        raise ValueError(
            "capex.input requires fx.start_lkr_per_usd as the financial-close spot"
        )
    _unique(fx, "fx")
    spot = _number(fx.get("start_lkr_per_usd"), "fx.start_lkr_per_usd")
    if spot != rate:
        if applied is not None:
            raise ValueError(
                "native CAPEX provenance is stale; start from the authored config"
            )
        raise ValueError(
            f"capex.input.conversion.rate_lkr_per_usd ({rate}) disagrees with "
            f"fx.start_lkr_per_usd ({spot}); financial-close conversion rate must match"
        )
    aliases = {
        "usd_total",
        "epc_usd",
        "capex_total_usd",
        "total_capex_usd",
        "total_capex",
        "lkr_total",
    }
    forbidden = aliases | {
        "derive_from_breakdown",
        "breakdown",
        "contingency",
        "contingency_pct",
        "freight_pct",
    }
    for key in names:
        if key in forbidden and not (applied is not None and key == "usd_total"):
            raise ValueError(f"capex.{names[key]} conflicts with capex.input")
        if ("capex" in key or key.endswith(("_usd", "_lkr"))) and key not in {
            "native_input_applied",
            "cost_basis_year",
            "usd_total",
        }:
            raise ValueError(
                f"unsupported monetary key capex.{names[key]} with capex.input"
            )
    for section, keys in (
        ("finance", {"capex_total_usd", "capex_usd"}),
        ("costs", {"capex_total_usd", "capex_usd", "total_capex_usd", "total_capex"}),
        ("project", {"capex_usd", "capex_total_usd", "total_capex_usd"}),
    ):
        for name, value in config.items():
            if (
                isinstance(name, str)
                and name.lower() == section
                and isinstance(value, Mapping)
            ):
                _unique(value, name)
                if any(
                    isinstance(k, str)
                    and (
                        k.lower() in keys
                        or (
                            "capex" in k.lower()
                            and ("lkr" in k.lower() or "usd" in k.lower())
                        )
                    )
                    for k in value
                ):
                    raise ValueError(f"{name} CAPEX alias conflicts with capex.input")
    if any(
        isinstance(k, str)
        and "capex" in k.lower()
        and ("lkr" in k.lower() or "usd" in k.lower())
        for k in config
    ):
        raise ValueError("top-level CAPEX alias conflicts with capex.input")
    basis = cap.get("price_basis", cap.get("price_basis_applied"))
    if basis is not None or "price_basis_applied" in cap:
        if not isinstance(basis, Mapping) or basis.get("price_year") != int(
            price_date[:4]
        ):
            raise ValueError(
                "capex.input.price_date must match capex.price_basis.price_year"
            )
    if "price_basis" in cap:
        from finance.capex_price_basis import capex_escalation_factor

        try:
            capex_escalation_factor(config)
        except (TypeError, OverflowError) as exc:
            raise ValueError(
                "capex.price_basis contains an invalid numeric input"
            ) from exc
    usd = amount / spot if currency == "LKR" else amount
    if not math.isfinite(usd) or usd <= 0:
        raise ValueError("capex.input resolves to a nonfinite or zero USD amount")
    # Cross-check the canonical unrounded amount through the shared cost contract.
    # Decimal.from_float preserves the *engine's* already-normalized numeric inputs,
    # so its exact rational oracle must round to the identical binary64 result.
    # Never use the verifier's cent-rounded reporting total as financed CAPEX.
    from finance.currency_cost_contract_verify import verify_currency_cost_contract

    line: dict[str, object] = {
        "item_id": "native_flat_capex",
        "bucket": "capex",
        "original_currency": currency,
        "original_amount": Decimal.from_float(amount),
    }
    if currency == "LKR":
        line.update(
            fx_rate_lkr_per_usd=Decimal.from_float(spot),
            fx_date=close_date,
            fx_source=conversion["source"],
        )
    verification = verify_currency_cost_contract([line])
    if float(verification.total_usd_exact) != usd:
        raise ValueError(
            "native CAPEX disagrees with the shared currency-cost contract"
        )
    if applied is not None:
        if applied["usd_at_price_date"] != usd:
            raise ValueError(
                "native CAPEX provenance is stale; start from the authored config"
            )
        factor = 1.0
        if "price_basis_applied" in cap:
            saved_basis = cap["price_basis_applied"]
            from finance.capex_price_basis import capex_escalation_factor

            # Rebuild only the pricing declaration to validate the cached amount
            # against today's draw schedule, COD and construction periods.
            pricing_config = dict(config)
            pricing_capex = dict(cap)
            pricing_capex.pop("price_basis_applied")
            pricing_capex["price_basis"] = {
                key: saved_basis[key]
                for key in ("price_year", "escalation_pct", "source")
                if key in saved_basis
            }
            pricing_config["capex"] = pricing_capex
            try:
                expected = capex_escalation_factor(pricing_config)
            except (TypeError, OverflowError) as exc:
                raise ValueError(
                    "capex.price_basis_applied contains an invalid numeric input"
                ) from exc
            if (
                expected is None
                or any(
                    saved_basis.get(key) != expected[key]
                    for key in (
                        "factor",
                        "close_year",
                        "cod_year",
                        "construction_periods",
                        "price_year",
                        "escalation_pct",
                    )
                )
                or saved_basis.get("usd_total_at_price_year") != usd
            ):
                raise ValueError(
                    "native CAPEX price basis is stale; start from the authored config"
                )
            factor = saved_basis.get("factor")
            factor = _number(factor, "capex.price_basis_applied.factor")
        if cap.get("usd_total") != usd * factor:
            raise ValueError(
                "native CAPEX resolved USD is stale; override capex.input.amount before normalization"
            )
        return dict(config)
    out = copy.deepcopy(dict(config))
    out_cap = out["capex"]
    out_cap.pop("input")
    out_cap["usd_total"] = usd
    saved_block = copy.deepcopy(dict(block))
    out_cap["native_input_applied"] = {
        "input": saved_block,
        "usd_at_price_date": usd,
    }
    return out


def with_native_capex_fx_override_provenance(
    base: Mapping[str, Any],
    merged: dict[str, Any],
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Propagate an explicit ``fx.start_lkr_per_usd`` evaluation override to a coherent authored ``capex.input``.

    Direct authored scenarios must declare ``capex.input.conversion.rate_lkr_per_usd == fx.start_lkr_per_usd``
    (FIND-B02C-04). When an evaluation or Monte Carlo override gateway perturbs ``fx.start_lkr_per_usd`` on a
    coherent authored native-CAPEX scenario (DOM-1645-03), this updates the trial copy's conversion rate and
    appends explicit override provenance to ``conversion.source`` without silently falsifying the original
    quote's source label.
    """
    if not overrides or not isinstance(overrides, Mapping):
        return merged
    fx_ov = overrides.get("fx")
    if not isinstance(fx_ov, Mapping) or "start_lkr_per_usd" not in fx_ov:
        return merged
    cap_ov = overrides.get("capex")
    if isinstance(cap_ov, Mapping):
        inp_ov = cap_ov.get("input")
        if isinstance(inp_ov, Mapping):
            conv_ov = inp_ov.get("conversion")
            if isinstance(conv_ov, Mapping) and "rate_lkr_per_usd" in conv_ov:
                return merged

    base_cap = base.get("capex")
    if (
        not isinstance(base_cap, Mapping)
        or "input" not in base_cap
        or "native_input_applied" in base_cap
    ):
        return merged
    base_inp = base_cap.get("input")
    if not isinstance(base_inp, Mapping):
        return merged
    base_conv = base_inp.get("conversion")
    base_fx = base.get("fx")
    if not isinstance(base_conv, Mapping) or not isinstance(base_fx, Mapping):
        return merged
    try:
        base_rate = _number(
            base_conv.get("rate_lkr_per_usd"),
            "capex.input.conversion.rate_lkr_per_usd",
        )
        base_spot = _number(base_fx.get("start_lkr_per_usd"), "fx.start_lkr_per_usd")
    except ValueError:
        return merged
    if base_spot != base_rate:
        return merged

    merged_fx = merged.get("fx")
    merged_cap = merged.get("capex")
    if not isinstance(merged_fx, Mapping) or not isinstance(merged_cap, Mapping):
        return merged
    merged_inp = merged_cap.get("input")
    if not isinstance(merged_inp, Mapping):
        return merged
    merged_conv = merged_inp.get("conversion")
    if not isinstance(merged_conv, Mapping):
        return merged
    try:
        new_spot = _number(merged_fx.get("start_lkr_per_usd"), "fx.start_lkr_per_usd")
    except ValueError:
        return merged
    if new_spot == base_rate:
        return merged

    orig_source = merged_conv.get("source")
    if not isinstance(orig_source, str) or not orig_source.strip():
        return merged

    out = dict(merged)
    out_cap = dict(merged_cap)
    out_inp = dict(merged_inp)
    out_conv = dict(merged_conv)
    out_conv["rate_lkr_per_usd"] = new_spot
    out_conv["source"] = (
        f"{orig_source.strip()} [fx.start_lkr_per_usd override={new_spot}]"
    )
    out_inp["conversion"] = out_conv
    out_cap["input"] = out_inp
    out["capex"] = out_cap
    return out
