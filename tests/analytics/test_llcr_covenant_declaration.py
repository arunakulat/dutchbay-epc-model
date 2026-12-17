"""Owner ruling 18 Dec 2026: the LLCR covenant is read where scenarios declare it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from analytics.mc.covenant import (
    CovenantDeclarationError,
    declared_min_llcr_covenant,
    require_min_llcr_covenant,
)


def test_monte_carlo_declaration_is_read() -> None:
    assert (
        declared_min_llcr_covenant({"monte_carlo": {"min_llcr_covenant": 1.25}}) == 1.25
    )
    assert (
        declared_min_llcr_covenant({"MONTE_CARLO": {"min_llcr_covenant": 1.3}}) == 1.3
    )


def test_constraints_declaration_is_still_accepted() -> None:
    assert (
        declared_min_llcr_covenant({"constraints": {"min_llcr_covenant": 1.4}}) == 1.4
    )


def test_equal_declarations_agree_and_different_ones_conflict() -> None:
    both = {
        "monte_carlo": {"min_llcr_covenant": 1.25},
        "constraints": {"min_llcr_covenant": 1.25},
    }
    assert declared_min_llcr_covenant(both) == 1.25
    both["constraints"]["min_llcr_covenant"] = 1.2
    with pytest.raises(CovenantDeclarationError, match="conflicting"):
        declared_min_llcr_covenant(both)


@pytest.mark.parametrize("bad", [0, -1.0, "x", True, float("nan")])
def test_malformed_declaration_is_refused(bad: object) -> None:
    with pytest.raises(CovenantDeclarationError, match="positive number"):
        declared_min_llcr_covenant({"monte_carlo": {"min_llcr_covenant": bad}})


def test_no_declaration_has_no_default() -> None:
    assert declared_min_llcr_covenant({}) is None
    assert declared_min_llcr_covenant({"monte_carlo": None}) is None
    with pytest.raises(CovenantDeclarationError, match="declares no LLCR covenant"):
        require_min_llcr_covenant({"constraints": {"min_dscr_covenant": 1.3}})


def test_committed_lender_scenarios_declare_it_in_monte_carlo() -> None:
    """Every committed scenario that declares an LLCR covenant does so in monte_carlo."""
    seen = 0
    for path in sorted(Path("scenarios").glob("*.yaml")):
        # example_fx_structured_blocks.yaml is a multi-document example file.
        for cfg in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(cfg, dict):
                seen += _check(cfg, path)
    assert seen >= 20


def _check(cfg: dict, path: Path) -> int:
    value = declared_min_llcr_covenant(cfg)
    if value is None:
        return 0
    assert cfg["monte_carlo"]["min_llcr_covenant"] == value, path
    return 1


# Tail-risk confidence level and DSCR covenant: declared values only (GWTF ARCH-01).
from analytics.mc.covenant import (  # noqa: E402
    declared_confidence_level,
    require_confidence_level,
    require_declared_min_dscr_covenant,
)


def test_confidence_level_is_read_from_either_location() -> None:
    assert declared_confidence_level({"monte_carlo": {"var_confidence": 0.95}}) == 0.95
    assert declared_confidence_level({"risk": {"confidence_level": 0.9}}) == 0.9
    assert declared_confidence_level({}) is None
    with pytest.raises(CovenantDeclarationError, match="no tail-risk confidence"):
        require_confidence_level({})


@pytest.mark.parametrize("bad", [0, 1, 1.5, -0.1, True, "x"])
def test_confidence_level_outside_unit_interval_is_refused(bad: object) -> None:
    with pytest.raises(CovenantDeclarationError, match=r"\(0, 1\)"):
        declared_confidence_level({"monte_carlo": {"var_confidence": bad}})


def test_conflicting_confidence_levels_are_refused() -> None:
    cfg = {"monte_carlo": {"var_confidence": 0.95}, "risk": {"confidence_level": 0.9}}
    with pytest.raises(CovenantDeclarationError, match="conflicting confidence"):
        declared_confidence_level(cfg)


def test_declared_dscr_covenant_has_no_default() -> None:
    assert require_declared_min_dscr_covenant(
        {"constraints": {"min_dscr_covenant": 1.3}}
    ) == pytest.approx(1.3)
    for cfg in ({}, {"constraints": {}}, {"constraints": None}):
        with pytest.raises(CovenantDeclarationError, match="declares no"):
            require_declared_min_dscr_covenant(cfg)
    for bad in (0, -1, True, "x"):
        with pytest.raises(CovenantDeclarationError, match="positive"):
            require_declared_min_dscr_covenant(
                {"constraints": {"min_dscr_covenant": bad}}
            )
