"""Contract tests for the debt period taxonomy published by ``plan_debt``.

Dolphin F-6. ``plan_debt``'s public result used to omit the period taxonomy the
engine resolves internally: ``_resolve_construction_periods(cfg)`` returned 2 for
the lender case while ``debt_result.get("construction_periods")`` returned ``None``
(the key was absent — the value reached callers only under the different name
``construction_years``), and the bridge index was reachable only as
``cfads_bridge_debt_period``. Nothing was UNDERIVABLE — ``annual_row_debt_period_map``
was already public, so ``min(entry["debt_period"] for entry in map)`` returns 3 on
the base engine. The defect is that the operating boundary was **unnamed**: reading
it required knowing the engine's internal synthetic-bridge convention and
open-coding it at every call site, with no published name to agree on and nothing
holding the derivations in step.

Four tests carry the weight here:

1. :func:`test_scenario_sweep_is_additive_and_taxonomy_is_consistent` — the
   byte-identity sweep, run over every evaluable committed scenario. It pins the
   exact set of pre-existing published keys, so a rename or removal fails, and
   asserts the three additive keys agree with the pre-existing surface they
   restate. Because each new key is *derived from* an existing published key, that
   agreement is what makes the change provably additive rather than merely
   green: nothing else can have moved.
2. The hostile cases the committed scenarios cannot reach — every committed
   scenario has ``construction_periods == 2`` and a bridge, so
   ``construction_periods == 0``, a bridge-less timeline and a first mapped period
   of 0 are only reachable synthetically.
3. :func:`test_no_bridge_is_published_as_explicit_none_with_keys_still_emitted` —
   both charter CASPER clauses at the PUBLISHED surface on the no-bridge path, the
   one path where either can still fail. Added after an assurance review found that
   the helper-level test named below did not constrain ``plan_debt`` at all, leaving
   two mutations — emitting the taxonomy only when a bridge exists, and publishing a
   plausible ``0`` instead of ``None`` — alive against the whole suite.
4. :func:`test_dscr_index_space_collision_is_resolved` — formerly
   ``test_dscr_index_space_collision_is_still_present``, an executable pin on the
   hazard the ``plan_debt`` docstring used to warn about. Dolphin F-2 unified the
   two series, so the pin is INVERTED rather than deleted: it now asserts the
   collision is gone and stays gone. The original test instructed exactly this —
   "The dolphin that unifies the two series MUST update or delete it."
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, cast

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_modes import POLICIES, resolve_run_mode
from analytics.scenario_loader import load_scenario_config
from finance.capex_price_basis import apply_capex_price_basis
from finance.cashflow_v14 import build_annual_rows
from finance.debt_v14 import (
    _build_cfads_timeline,
    _resolve_construction_periods,
    _resolve_first_operating_period,
    plan_debt,
)
from tests._lender_inputs import lender_expected_kpis

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_DIR = REPO_ROOT / "scenarios"
SCENARIOS = sorted(SCENARIO_DIR.glob("*.yaml"))
LENDER_CONFIG = str(SCENARIO_DIR / "dutchbay_lendercase_2025Q4.yaml")

# The three keys this dolphin adds.
TAXONOMY_KEYS = frozenset(
    {"construction_periods", "bridge_debt_period", "first_operating_period"}
)

# The key Dolphin F-2/F-3 adds on top, tracked SEPARATELY from ``TAXONOMY_KEYS`` so this
# module keeps saying which dolphin published what. ``dscr_periods`` is the unified
# positional DSCR series with each entry labelled by its operating year; its own contract
# is guarded in ``tests/finance/test_debt_dscr_series_unification.py``. It appears here
# only so the additive-only sweep below stays exact rather than being loosened.
UNIFICATION_KEYS = frozenset({"dscr_periods"})

# The key #1396 appends after the unified series: the refinanced-tranche disclosure,
# None unless the balloon is refinanced. Tracked separately for the same reason.
REFINANCE_KEYS = frozenset({"refinance"})

# The key #1503 appends after that: interest accrued on the balloon after maturity,
# period-indexed, under every treatment that carries the balloon past maturity.
# #1505 appends the part of it settled in cash, which the levered tax pass deducts on
# the default `paid` basis.
BALLOON_INTEREST_KEYS = frozenset({"balloon_interest", "balloon_interest_paid"})

# #1539 appends the senior fee a cash sweep could not pay, carried forward, and any of
# it still unpaid at the horizon.
SENIOR_FEE_DEFERRAL_KEYS = frozenset(
    {"senior_fee_deferred_usd", "senior_fee_deferred_residual"}
)

# Every key ``plan_debt`` published BEFORE the taxonomy was added, captured from
# the pre-change engine across all evaluable scenarios (the set is identical for
# each). This is the additive-only guard: the sweep asserts that the published
# surface is exactly this set plus TAXONOMY_KEYS, so a removal, a rename or an
# unreviewed extra key fails here rather than downstream in a consumer.
PRE_EXISTING_KEYS = frozenset(
    {
        "annual_row_debt_period_map",
        "audit_status",
        "avg_debt_rate",
        "balloon_covenant_breach",
        "balloon_pct",
        "balloon_remaining",
        "balloon_residual",
        "balloon_resolution",
        "balloon_treatment",
        "cfads_bridge_debt_period",
        "construction_years",
        "debt_outstanding",
        "debt_schedules",
        "debt_service_total",
        "debt_total",
        "dfi",
        "dscr_by_year",
        "dscr_series",
        "dual_dscr",
        "funding",
        "fx_avg",
        "fx_max",
        "fx_min",
        "idc_by_tranche",
        "interest_total",
        "lkr",
        "llcr",
        "max_balloon_pct",
        "min_dscr",
        "plcr",
        "principal_by_tranche",
        "raw_dscr_series",
        "senior_fee_rate",
        "senior_fee_usd",
        "tenor_years",
        "timeline_periods",
        "total_idc",
        "total_idc_m",
        "total_service",
        "usd",
    }
)

# Files under scenarios/ that are NOT evaluable whole-scenario configs, with the
# reason each is excluded. Listed EXPLICITLY rather than caught with a blanket
# ``except``: a bare try/skip would silently absorb a genuine regression that made
# a working scenario stop evaluating. A new file must either evaluate or be added
# here deliberately.
NON_EVALUABLE: dict[str, str] = {
    "bad_missing_tax.yaml": "deliberately invalid fixture (missing corporate_tax_rate)",
    "contracts_edgecase_base_v14.yaml": "contract edge-case fragment, not a full scenario",
    "dscr_sensitivity_example.yaml": "sensitivity parameter file, not a full scenario",
    "dutchbay_mc_enhanced_2025Q4.yaml": "Monte-Carlo parameter file, not a full scenario",
    "dutchbay_sprint17_enhanced.yaml": "partial enhancement overlay, not a full scenario",
    "example_fx_structured_blocks.yaml": "multi-document YAML example, not a single config",
    "kolonnawa_epc_100mw.yaml": "construction-only scenario (scenario_kind: epc_only)",
    "sensitivity_parameters_examples.yaml": "sensitivity parameter file, not a full scenario",
}

EVALUABLE = [p for p in SCENARIOS if p.name not in NON_EVALUABLE]


def _plan_for(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the engine exactly as ``run_v14_pipeline`` does, returning (cfg, result)."""
    # #1899: the pipeline applies a declared capex price date before the engine runs.
    cfg = apply_capex_price_basis(load_scenario_config(str(path)))
    annual_rows = build_annual_rows(cfg)
    mode = resolve_run_mode(cfg)
    forbid = mode is not None and not POLICIES[mode].allow_toy_capex
    return cfg, plan_debt(
        annual_rows=annual_rows, config=cfg, forbid_toy_fallback=forbid
    )


def _mapped_periods(debt_result: dict[str, Any]) -> list[int]:
    return [
        int(entry["debt_period"])
        for entry in (debt_result.get("annual_row_debt_period_map") or [])
    ]


def test_non_evaluable_list_matches_the_committed_scenarios() -> None:
    """The exclusion list may not drift away from what is actually committed."""
    committed = {p.name for p in SCENARIOS}
    unknown = set(NON_EVALUABLE) - committed
    assert not unknown, f"NON_EVALUABLE names files that no longer exist: {unknown}"
    assert EVALUABLE, "no evaluable scenarios found — the sweep would be vacuous"


@pytest.mark.parametrize("scenario", EVALUABLE, ids=lambda p: p.name)
def test_scenario_sweep_is_additive_and_taxonomy_is_consistent(scenario: Path) -> None:
    """Additive-only sweep + taxonomy consistency, over every evaluable scenario.

    Every assertion below ties a new key to a value the engine already published,
    which is what makes the change provably additive: the taxonomy restates the
    existing surface under the engine's own names and introduces no new number.
    """
    cfg, debt_result = _plan_for(scenario)
    published = set(debt_result)

    # 1. Nothing removed or renamed; exactly the three taxonomy keys added.
    missing = PRE_EXISTING_KEYS - published
    assert not missing, f"plan_debt dropped pre-existing keys: {sorted(missing)}"
    additive = (
        TAXONOMY_KEYS
        | UNIFICATION_KEYS
        | REFINANCE_KEYS
        | BALLOON_INTEREST_KEYS
        | SENIOR_FEE_DEFERRAL_KEYS
    )
    assert published - PRE_EXISTING_KEYS == set(additive), (
        "plan_debt published unexpected keys: "
        f"{sorted(published - PRE_EXISTING_KEYS - additive)}"
    )

    # 2. Present UNCONDITIONALLY with the declared types (CASPER).
    construction_periods = debt_result["construction_periods"]
    bridge_debt_period = debt_result["bridge_debt_period"]
    first_operating_period = debt_result["first_operating_period"]
    assert isinstance(construction_periods, int)
    assert bridge_debt_period is None or isinstance(bridge_debt_period, int)
    assert isinstance(first_operating_period, int)
    assert construction_periods >= 0
    assert first_operating_period >= 0

    # 3. CESSPIT: one resolver, one answer. The published count must equal both the
    #    shared resolver's answer and the legacy `construction_years` key.
    assert construction_periods == _resolve_construction_periods(cfg)
    assert construction_periods == debt_result["construction_years"]

    # 4. The bridge index restates the legacy key exactly.
    assert bridge_debt_period == debt_result["cfads_bridge_debt_period"]

    # 5. first_operating_period is the earliest period carrying an operating row,
    #    and equals the timeline layout: construction + (bridge, if any).
    mapped = _mapped_periods(debt_result)
    assert mapped, "an evaluable scenario must map at least one operating row"
    assert first_operating_period == min(mapped)
    assert first_operating_period == construction_periods + (
        0 if bridge_debt_period is None else 1
    )

    # 6. The taxonomy actually partitions the timeline: no operating row may land
    #    on a construction or bridge period.
    assert min(mapped) >= first_operating_period
    if bridge_debt_period is not None:
        assert bridge_debt_period < first_operating_period
        assert bridge_debt_period not in set(mapped)
    assert construction_periods <= first_operating_period


def test_taxonomy_survives_the_amortize_balloon_resize() -> None:
    """The ``amortize`` treatment REBINDS ``core`` — the taxonomy must follow it.

    ``plan_debt`` re-solves the whole core through ``_resize_for_amortization``
    when ``balloon_treatment`` is ``amortize``. Reading the taxonomy from a
    pre-resize core would publish a stale answer on exactly this path, so it is
    pinned separately from the sweep (which exercises the default treatment).
    """
    result = evaluate_with_overrides(
        LENDER_CONFIG,
        overrides={"Financing_Terms.balloon_treatment": "amortize"},
        return_full_result=True,
    )
    debt_result: dict[str, Any] = cast(Dict[str, Any], result["debt_result"])
    assert debt_result["construction_periods"] == debt_result["construction_years"]
    assert debt_result["bridge_debt_period"] == debt_result["cfads_bridge_debt_period"]
    assert debt_result["first_operating_period"] == min(_mapped_periods(debt_result))


def test_lender_case_taxonomy_values_are_pinned() -> None:
    """Stable pins for the canonical lender case (TEST-01).

    Two construction periods, the synthetic bridge at period 2, and operating year
    1 at period 3 — the layout the F-6 defect made unreadable from the result.
    """
    _cfg, debt_result = _plan_for(Path(LENDER_CONFIG))
    assert debt_result["construction_periods"] == 2
    assert debt_result["bridge_debt_period"] == 2
    assert debt_result["first_operating_period"] == 3
    assert debt_result["annual_row_debt_period_map"][0]["debt_period"] == 3


# ---------------------------------------------------------------------------
# Hostile cases — unreachable from any committed scenario, which all carry
# construction_periods == 2 and a bridge period.
# ---------------------------------------------------------------------------


def _synthetic_config(construction_periods: int) -> dict[str, Any]:
    """Minimal engine config with an explicit construction-period count."""
    return {
        "Financing_Terms": {
            "construction_periods": construction_periods,
            "construction_schedule": [100.0] * max(1, construction_periods),
            "debt_drawdown_pct": [1.0 / max(1, construction_periods)]
            * max(1, construction_periods),
            "debt_ratio": 0.70,
            "tenor_years": 5,
            "interest_only_years": 0,
            "amortization_style": "sculpted",
            "target_dscr": 1.30,
            "mix": {"usd_commercial_min": 1.0},
            "rates": {"usd_nominal": 0.08},
            "dsra_months": 6,  # no code default since #1429; the engine used to fill in 6
        },
        "capex": {"usd_total": 100_000_000.0},
        "constraints": {"max_balloon_pct": 0.10},  # no code default since #1429
    }


def _synthetic_rows(count: int = 5) -> list[dict[str, Any]]:
    return [
        {"year": i + 1, "cfads_usd": 12_000_000.0, "fx_rate": 300.0}
        for i in range(count)
    ]


def test_zero_construction_periods_puts_the_bridge_at_period_zero() -> None:
    """HOSTILE: ``construction_periods == 0``.

    With no construction window the synthetic bridge occupies period 0 and
    operating year 1 lands at period 1 — so ``first_operating_period`` must be 1,
    not 0. Nothing may fall back to a "plausible" 2-period default here.
    """
    debt_result = plan_debt(annual_rows=_synthetic_rows(), config=_synthetic_config(0))
    assert debt_result["construction_periods"] == 0
    assert debt_result["bridge_debt_period"] == 0
    assert debt_result["first_operating_period"] == 1
    assert min(_mapped_periods(debt_result)) == 1


def test_taxonomy_is_published_for_a_config_that_omits_the_field() -> None:
    """CASPER: the keys are emitted unconditionally, including on the fallback path.

    With no ``Financing_Terms.construction_periods`` the count comes from
    ``timeline.construction_years`` (there is no code default since #1429); the taxonomy
    must report that resolved count rather than omitting the keys.
    """
    config = _synthetic_config(2)
    del config["Financing_Terms"]["construction_periods"]
    config["timeline"] = {"construction_years": 2}
    config["Financing_Terms"]["construction_schedule"] = [50.0, 50.0]
    config["Financing_Terms"]["debt_drawdown_pct"] = [0.5, 0.5]
    debt_result = plan_debt(annual_rows=_synthetic_rows(), config=config)
    assert TAXONOMY_KEYS <= set(debt_result)
    assert debt_result["construction_periods"] == 2
    assert debt_result["construction_periods"] == _resolve_construction_periods(config)
    assert debt_result["first_operating_period"] == 3


def test_no_bridge_timeline_builder_returns_none() -> None:
    """HOSTILE, HELPER LEVEL: the timeline builder emits no bridge.

    ``_build_cfads_timeline`` creates the bridge only when CFADS is non-empty, and
    the operating window must then open at the first post-construction period.

    This constrains the BUILDER only. It says nothing about what ``plan_debt``
    publishes, and an earlier revision of this module wrongly claimed it covered
    the no-bridge case at the contract boundary. The published surface is pinned by
    :func:`test_no_bridge_is_published_as_explicit_none_with_keys_still_emitted`;
    the two are complementary, not substitutes.
    """
    _cfads_ext, row_map, _periods, bridge = _build_cfads_timeline(
        annual_rows=[], cfads=[], construction_periods=3, tenor=5
    )
    assert bridge is None
    assert row_map == []
    assert _resolve_first_operating_period(row_map, 3, bridge) == 3


def test_no_bridge_is_published_as_explicit_none_with_keys_still_emitted() -> None:
    """HOSTILE, CONTRACT BOUNDARY: the no-bridge path through ``plan_debt``.

    Both charter CASPER clauses can still fail here and nowhere else, so both are
    asserted against the PUBLISHED result rather than against a helper:

    1. *"present unconditionally — never emitted only on some config paths"*. A
       build that emitted the taxonomy only when a bridge exists would satisfy
       every other test in this module, because every evaluable committed scenario
       has a bridge.
    2. *"Absent/undefined must be an explicit ``None``, never a plausible
       substitute value"*. ``0`` is the plausible substitute, and it is a REAL
       period index elsewhere (it is the bridge index when
       ``construction_periods == 0``), so conflating the two would be silent.

    Absence is asserted three ways, because each catches a different substitute:
    `is None` (identity, so a value that merely compares equal to `None` fails),
    `not isinstance(..., int)` (any integer substitute, `0` included), and
    `!= 0` (naming the falsy one explicitly). A truthiness check would pass on a
    substituted `0` and is therefore never used.
    """
    debt_result = plan_debt(annual_rows=[], config=_synthetic_config(3))

    # (1) unconditional emission.
    assert TAXONOMY_KEYS <= set(debt_result)

    # (2) explicit None, not a plausible substitute.
    bridge = debt_result["bridge_debt_period"]
    assert bridge is None
    # `0` is a REAL period index elsewhere — it is the bridge index whenever
    # `construction_periods == 0` — so an absent bridge reported as `0` would be
    # silently indistinguishable from a present one. Both forms are asserted: the
    # type check rejects any int substitute, the inequality names the falsy one.
    # (`is not 0` would say this most directly but raises a SyntaxWarning, which
    # becomes an error under `-W error`.)
    assert not isinstance(bridge, int)
    assert bridge != 0

    # The rest of the taxonomy stays correct on this path.
    assert debt_result["construction_periods"] == 3
    assert debt_result["first_operating_period"] == 3
    assert debt_result["bridge_debt_period"] == debt_result["cfads_bridge_debt_period"]
    assert debt_result["construction_periods"] == debt_result["construction_years"]
    assert debt_result["annual_row_debt_period_map"] == []


def test_published_key_order_places_the_taxonomy_last() -> None:
    """The additive keys are APPENDED, so the pre-existing order survives as a prefix.

    The implementation record and the changelog both claim this; without a standing
    guard the claim is prose. Reordering the mapping would leave every other test in
    this module passing.

    F-2/F-3 appended ``dscr_periods`` AFTER the F-6 taxonomy, #1396 appended
    ``refinance`` after that, #1503 appended ``balloon_interest`` and #1505
    ``balloon_interest_paid``, and #1539 the two deferred-fee keys last, so the tail is
    nine keys in dolphin order. The pin is extended rather than relaxed: the exact
    list is still asserted, in order, and everything before it is still exactly the
    pre-existing surface.
    """
    _cfg, debt_result = _plan_for(Path(LENDER_CONFIG))
    published = list(debt_result)
    assert published[-9:] == [
        "construction_periods",
        "bridge_debt_period",
        "first_operating_period",
        "dscr_periods",
        "refinance",
        "balloon_interest",
        "balloon_interest_paid",
        "senior_fee_deferred_usd",
        "senior_fee_deferred_residual",
    ]
    # Everything before the additive tail is exactly the pre-existing surface, in order.
    assert set(published[:-9]) == PRE_EXISTING_KEYS


def test_first_mapped_period_zero_is_reported_as_zero() -> None:
    """HOSTILE: the first mapped period is 0.

    Unreachable through ``apply_debt_layer`` today — any timeline with operating
    rows also has a bridge, so the earliest mapped period is at least 1. The
    resolver must still report 0 honestly rather than clamping to the layout
    formula, because the row->period map is the definitional source.

    The second assertion is the discriminating one: it hands the resolver a
    taxonomy whose layout formula would answer 3 and a map that says 0. A resolver
    that quietly preferred the formula would pass the first assertion by
    coincidence and fail this one.
    """
    row_map = [
        {"annual_row_index": 0, "year": 1, "debt_period": 0},
        {"annual_row_index": 1, "year": 2, "debt_period": 1},
    ]
    assert _resolve_first_operating_period(row_map, 0, None) == 0
    assert _resolve_first_operating_period(row_map, 2, 2) == 0


def test_resolver_takes_the_earliest_mapped_period_not_the_first_listed() -> None:
    """Order of the map must not decide the answer; the earliest period does.

    Construction and bridge are chosen so the layout fallback would answer 0 —
    a resolver ignoring the map cannot pass this by coincidence.
    """
    row_map = [
        {"annual_row_index": 2, "year": 3, "debt_period": 7},
        {"annual_row_index": 0, "year": 1, "debt_period": 5},
    ]
    assert _resolve_first_operating_period(row_map, 0, None) == 5


@pytest.mark.parametrize(
    "row_map",
    [
        [{"annual_row_index": 0}],
        [{"annual_row_index": 0, "debt_period": None}],
        [{"annual_row_index": 0, "debt_period": "not-a-period"}],
    ],
)
def test_unusable_map_entries_fall_back_to_the_timeline_layout(
    row_map: list[dict[str, Any]],
) -> None:
    """A malformed map must not raise, and must not invent an operating period."""
    assert _resolve_first_operating_period(row_map, 2, 2) == 3


@pytest.mark.parametrize(
    ("construction_periods", "bridge", "expected"),
    [
        (0, None, 0),
        (0, 0, 1),
        (2, 2, 3),
        (5, 5, 6),
        (5, None, 5),
        (-3, None, 0),
    ],
)
def test_layout_fallback_matches_the_timeline_construction(
    construction_periods: int, bridge: Optional[int], expected: int
) -> None:
    """The empty-map fallback is the documented layout, clamped at zero."""
    assert _resolve_first_operating_period([], construction_periods, bridge) == expected


# ---------------------------------------------------------------------------
# The former hazard (F-2) — now FIXED, and pinned as fixed.
# ---------------------------------------------------------------------------


def test_dscr_index_space_collision_is_resolved() -> None:
    """Executable pin that the F-2 index-space collision is GONE, and stays gone.

    F-6 shipped this test asserting the DEFECT, with an explicit instruction to its
    successor:

        "The dolphin that unifies the two series MUST update or delete it — a failure
        here means the hazard changed, which is exactly when the docstring needs
        rewriting."

    The hazard has changed: it is fixed. ``dscr_series`` used to be compacted by
    ``_clean_public_dscr_series`` (15 entries against a 23-period timeline on the lender
    case) while ``raw_dscr_series`` was positional, and
    ``annual_row_debt_period_map[*]["debt_period"]`` indexes the positional space — so
    ``debt_result["dscr_series"][debt_period]`` read a different period than a caller
    would expect: at ``first_operating_period`` 3 the compacted series held ``1.3`` where
    the period's real DSCR is ``2.604704706563112``.

    The pin is INVERTED rather than deleted, so a regression that reintroduced the
    compaction would fail here as loudly as the original defect failed elsewhere. The
    assertions are the exact negation of the ones they replace.
    """
    _cfg, debt_result = _plan_for(Path(LENDER_CONFIG))
    public = debt_result["dscr_series"]
    raw = debt_result["raw_dscr_series"]
    period = debt_result["first_operating_period"]
    timeline = int(debt_result["timeline_periods"])

    # Was: len(public) < len(raw). There is one series now, and it spans the timeline.
    assert len(public) == len(raw) == timeline
    assert public == raw
    assert period < len(public)

    # Was: public[period] != raw[period]. They are the same series, so they agree.
    assert public[period] == pytest.approx(raw[period])

    # And the value at a mapped period is that PERIOD's DSCR, which is the substance of
    # the fix — not merely two lists that happen to be equal.
    assert public[period] == debt_result["dscr_periods"][period]["dscr"]
    # #1845 (was 2.5922) -> 2.6121; #2541 (2026-12-20) EN-206 147 MW -> 2.6136. The first
    # operating period carries the peak per-period DSCR, read from the golden fixture's
    # ``dscr_max`` instead of a literal.
    assert public[period] == pytest.approx(float(lender_expected_kpis()["dscr_max"]))


def test_cfads_timeline_pads_zero_when_tenor_outruns_operating_life() -> None:
    """#1509: _build_cfads_timeline must pad post-operating timeline with 0.0, not repeat CFADS.

    Previously, _build_cfads_timeline repeated float(cfads[-1]) to pad the timeline to
    construction_periods + tenor, allowing debt sizing and cash sweep to invent cash
    flows beyond asset life. Post-tenor padding must pad strictly with 0.0, eliminating
    phantom cash, and plan_debt marks tenor_outruns_operating_life in the result.
    """
    # 1. Reproduction from #1509: tenor 6 with 2 operating rows pads with 0.0, not 8.0
    cfads_ext, row_map, timeline, bridge = _build_cfads_timeline(
        [{"year": 1}, {"year": 2}], [10.0, 8.0], 1, 6
    )
    assert bridge == 1
    assert len(row_map) == 2
    assert cfads_ext == [0.0, 5.0, 10.0, 8.0, 0.0, 0.0, 0.0]
    assert timeline == 7

    # 2. Tenor within operating rows succeeds without padded periods
    cfads_ext2, row_map2, timeline2, bridge2 = _build_cfads_timeline(
        [{"year": 1}, {"year": 2}], [10.0, 8.0], 1, 2
    )
    assert bridge2 == 1
    assert len(row_map2) == 2
    assert cfads_ext2 == [0.0, 5.0, 10.0, 8.0]
    assert timeline2 == 4

    # 3. Post-tenor padding pads with 0.0 when operating rows is empty
    ext_empty, _row_map, timeline_empty, _bridge = _build_cfads_timeline(
        annual_rows=[], cfads=[], construction_periods=3, tenor=5
    )
    assert ext_empty == [0.0] * 8
    assert timeline_empty == 8
