"""GWTF ARCH-01: the MC toy-metric fallback reads governed synthetic coefficients."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

from analytics.mc import engine
from analytics.mc.engine import (
    TOY_FALLBACK_PATH,
    MonteCarloConfigError,
    load_toy_fallback_terms,
    toy_fallback_terms,
)
from scripts.ci import check_magic_constants as arch01


def _raw() -> dict:
    return yaml.safe_load(TOY_FALLBACK_PATH.read_text(encoding="utf-8"))


def _write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "toy_fallback.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_committed_file_is_synthetic_and_loads() -> None:
    raw = _raw()
    assert raw["synthetic_only"] is True
    terms = load_toy_fallback_terms()
    assert terms == toy_fallback_terms()
    assert set(terms) == {"reference", "kpis_at_reference", "levered_factors", "floors"}


def test_reference_overrides_return_reference_kpis() -> None:
    terms = toy_fallback_terms()
    ref, kpi = terms["reference"], terms["kpis_at_reference"]
    out = engine._toy_metric_fallback(
        {
            "capex": ref["capex_usd"],
            "tariff": ref["tariff_lkr_per_kwh"],
            "capacity_factor": ref["capacity_factor"],
            "opex_annual": ref["opex_usd_per_year"],
        }
    )
    assert out["project_irr"] == pytest.approx(kpi["project_irr"])
    assert out["dscr_min"] == pytest.approx(kpi["dscr_min"])
    assert out["_toy_fallback"] is True
    lev = terms["levered_factors"]
    assert out["equity_irr"] == pytest.approx(kpi["project_irr"] * lev["equity_irr"])
    assert out["llcr"] == pytest.approx(kpi["dscr_min"] * lev["llcr"])


def test_defaults_come_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    terms = {k: dict(v) for k, v in toy_fallback_terms().items()}
    terms["kpis_at_reference"]["project_irr"] = 0.2
    monkeypatch.setattr(engine, "toy_fallback_terms", lambda: terms)
    assert engine._toy_metric_fallback({})["project_irr"] == pytest.approx(0.2)


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d.update(schema="other"), "schema"),
        (lambda d: d.update(synthetic_only=False), "synthetic_only"),
        (lambda d: d["reference"].pop("capacity_factor"), "reference"),
        (lambda d: d["floors"].update(extra=1.0), "floors"),
        (lambda d: d["kpis_at_reference"].update(project_irr=0), "positive"),
        (lambda d: d["levered_factors"].update(llcr=True), "positive"),
        (lambda d: d["levered_factors"].update(plcr="1.05"), "positive"),
        (lambda d: d["reference"].update(capex_usd=float("inf")), "positive"),
    ],
)
def test_loader_fails_closed(tmp_path: Path, mutate, message: str) -> None:
    data = _raw()
    mutate(data)
    with pytest.raises(MonteCarloConfigError, match=message):
        load_toy_fallback_terms(_write(tmp_path, data))


@pytest.mark.parametrize(
    "function",
    [load_toy_fallback_terms, toy_fallback_terms, engine._toy_metric_fallback],
)
def test_engine_toy_path_has_no_hardcoded_values(function: Callable[..., Any]) -> None:
    """Checked on the toy path's own lines: other parts of the engine have their own entries."""
    source, start = inspect.getsourcelines(inspect.unwrap(function))
    lines = range(start, start + len(source))
    path = Path(engine.__file__)
    hits = arch01.scan_file(path, path.parents[2])
    assert [hit for hit in hits if hit.line in lines] == []
