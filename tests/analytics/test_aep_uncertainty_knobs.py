"""Tests for the AEP uncertainty knobs: P50 bankability haircut + correlation-aware sigma.

Two config-driven options on the IEC 61400-15-2 exceedance build-up:
- ``resource.uncertainty.p50_haircut_pct`` — a haircut on the modelled P50 (empirical
  pre-construction over-prediction), applied before the P-value build-up. At the CONFIG layer
  (aep_summary_builder) a scenario that is SILENT on it now defaults to the recommended
  ``RECOMMENDED_P50_HAIRCUT_PCT`` (5%, WES 2026; #587), not 0 — a no-EYA scenario is corrected
  for the documented P50 optimism. The ``exceedance_levels`` KERNEL keeps a 0.0 identity default.
- ``resource.uncertainty.correlation`` — uniform inter-category correlation rho in [0,1]
  for combining the systematic sigmas (rho=0 = the IEC root-sum-of-squares baseline;
  rho=1 = fully correlated / linear sum). RSS empirically understates total uncertainty. Defaults
  to 0.

Every COMMITTED scenario now sets p50_haircut_pct explicitly (has-EYA DutchBay scenarios — lender,
5usc, hybrid, both capex variants — at 2.0%; the two no-EYA fixtures kalpitiya_160m/mullikulam at 0.0%),
so the recommended default governs only future NEW no-EYA scenarios — all committed KPIs are unchanged.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from analytics.scenario_loader import load_scenario_config
from wind_resource.aep_summary import build_aep_summary_from_config
from wind_resource.bankable_aep import (
    RECOMMENDED_P50_HAIRCUT_PCT,
    UncertaintyBudget,
    exceedance_levels,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")


def _load_public_lender_cfg() -> dict:
    """Return a copy of LENDER using the public IEA 10 MW curve for CI uncertainty-knob tests."""
    cfg = copy.deepcopy(dict(load_scenario_config(LENDER)))
    pc = cfg["resource"]["power_curve"]
    pc["curve_key"] = "iea_reference_10mw"
    pc["source_id"] = "IEA_REFERENCE_10MW_198_PC"
    pc["source_type"] = "REFERENCE"
    pc["air_density_ref_kgm3"] = 1.225
    pc.pop("external_only", None)
    return cfg


# --- engine: UncertaintyBudget correlation -------------------------------------
def test_systematic_sigma_rss_at_zero_correlation() -> None:
    b = UncertaintyBudget.shared_defaults()
    rss = (4.5**2 + 4.0**2 + 3.0**2 + 2.5**2 + 5.0**2 + 3.0**2) ** 0.5
    assert b.systematic_sigma_pct(0.0) == pytest.approx(rss, abs=1e-9)  # ~9.25


def test_systematic_sigma_linear_at_full_correlation() -> None:
    b = UncertaintyBudget.shared_defaults()
    linear = 4.5 + 4.0 + 3.0 + 2.5 + 5.0 + 3.0  # 22.0
    assert b.systematic_sigma_pct(1.0) == pytest.approx(linear, abs=1e-9)


def test_systematic_sigma_monotonic_in_correlation() -> None:
    b = UncertaintyBudget.shared_defaults()
    s0, s5, s1 = (
        b.systematic_sigma_pct(0.0),
        b.systematic_sigma_pct(0.5),
        b.systematic_sigma_pct(1.0),
    )
    assert s0 < s5 < s1  # correlation widens uncertainty


def test_combined_sigma_reproduces_canonical_10pct() -> None:
    """The default budget's 1-yr sigma is ~10.07% (matches the canonical mock)."""
    assert UncertaintyBudget.shared_defaults().combined_sigma_pct(
        1.0, 0.0
    ) == pytest.approx(10.07, abs=0.02)


# --- engine: exceedance haircut + correlation ----------------------------------
def test_exceedance_haircut_scales_p50() -> None:
    b = UncertaintyBudget.shared_defaults()
    base = exceedance_levels(100.0, b, life_years=20)
    cut = exceedance_levels(100.0, b, life_years=20, p50_haircut_pct=10.0)
    assert cut.p50_gwh == pytest.approx(90.0, abs=1e-9)  # 100 x (1 - 0.10)
    # all P-values shift down proportionally with the haircut P50
    assert cut.p90_1yr_gwh == pytest.approx(base.p90_1yr_gwh * 0.90, rel=1e-9)


def test_exceedance_correlation_widens_lowers_p90_only() -> None:
    b = UncertaintyBudget.shared_defaults()
    base = exceedance_levels(100.0, b, life_years=20, correlation=0.0)
    corr = exceedance_levels(100.0, b, life_years=20, correlation=0.7)
    assert corr.p50_gwh == pytest.approx(base.p50_gwh)  # P50 unaffected by uncertainty
    assert corr.sigma_1yr_pct > base.sigma_1yr_pct
    assert corr.p90_1yr_gwh < base.p90_1yr_gwh  # wider band -> lower P90


# --- builder: config-driven (haircut defaults to recommended; correlation default-off) --------
def test_builder_default_reproduces_canonical_exceedance() -> None:
    """LENDER YAML carries the 2% pre-construction P50 haircut -> canonical post-haircut exceedance."""
    summary = build_aep_summary_from_config(_load_public_lender_cfg())
    assert summary["net_site_aep_gwh"] == pytest.approx(
        433.2, abs=0.5
    )  # 433.22 post 2% haircut (14 turbines, #1577; was 464.36 for 15)
    exc = summary["exceedance"]
    assert exc["sigma_1yr_pct"] == pytest.approx(10.07, abs=0.05)
    assert exc["net_aep_p90_1yr_gwh"] == pytest.approx(
        377.3, abs=1.0
    )  # 385.0 -> 377.3 post 2% haircut (#1577; was 412.7 -> 404.4)
    assert (
        summary["uncertainty"]["p50_haircut_pct"] == 2.0
    )  # 2% pre-construction P50 haircut now in LENDER YAML
    assert summary["uncertainty"]["correlation"] == 0.0


def test_builder_haircut_reduces_bankable_p50() -> None:
    cfg = _load_public_lender_cfg()
    cfg["resource"]["uncertainty"] = {"p50_haircut_pct": 5.0}
    summary = build_aep_summary_from_config(cfg)
    assert summary["net_site_aep_gwh"] == pytest.approx(
        442.06 * 0.95, abs=0.5
    )  # 419.96 (#1577; 450.1 for 15)
    # the modelled (pre-haircut) P50 is preserved for provenance
    assert summary["uncertainty"]["modelled_p50_gwh"] == pytest.approx(442.06, abs=0.5)
    assert summary["exceedance"]["net_aep_p50_gwh"] == pytest.approx(420.0, abs=0.5)


def test_builder_defaults_to_recommended_haircut_when_silent() -> None:
    """A scenario SILENT on p50_haircut_pct now picks up the recommended WES-2026 default (#587):
    a no-EYA scenario is corrected for pre-construction P50 optimism rather than assuming 0%. The
    committed DutchBay scenarios all set it explicitly, so this governs only no-EYA regenerations.
    """
    cfg = _load_public_lender_cfg()
    cfg["resource"]["uncertainty"] = {}  # silent -> recommended default applies
    summary = build_aep_summary_from_config(cfg)
    assert summary["uncertainty"]["p50_haircut_pct"] == RECOMMENDED_P50_HAIRCUT_PCT
    assert summary["net_site_aep_gwh"] == pytest.approx(
        442.06 * (1.0 - RECOMMENDED_P50_HAIRCUT_PCT / 100.0), abs=0.5
    )
    # provenance: the modelled (pre-haircut) P50 is still preserved
    assert summary["uncertainty"]["modelled_p50_gwh"] == pytest.approx(442.06, abs=0.5)


def test_builder_correlation_widens_uncertainty() -> None:
    cfg = _load_public_lender_cfg()
    # Pin the haircut to 0.0 so this isolates the correlation knob: post-#587 an uncertainty
    # block that omits p50_haircut_pct picks up the recommended 5% default, which would confound
    # the "P50 unchanged by correlation" assertion.
    cfg["resource"]["uncertainty"] = {"correlation": 0.5, "p50_haircut_pct": 0.0}
    summary = build_aep_summary_from_config(cfg)
    assert summary["net_site_aep_gwh"] == pytest.approx(
        442.06, abs=0.5
    )  # P50 unchanged
    assert summary["exceedance"]["sigma_1yr_pct"] > 10.07  # wider than RSS baseline
    assert (
        summary["exceedance"]["net_aep_p90_1yr_gwh"] < 385.0
    )  # the 0-haircut RSS P90 (412.7 before #1577)


# --- #1275: the policy knobs are range-validated at the config layer -----------------
#
# Before this guard each knob was read with a bare ``float()``/``int()`` and applied:
#   - p50_haircut_pct = -10.0 inflated the bankable P50 464.4 -> 521.2 GWh (+12.2%);
#   - correlation = 5.0 was silently clamped to rho=1.0 inside systematic_sigma_pct,
#     dropping P90-life 409.1 -> 333.3 GWh, while the summary echoed the RAW 5.0 into
#     provenance — recording an input the maths never used;
#   - life_years = 0 silently became 1.0 inside combined_sigma_pct.
# The sibling knob resource.wake.turbulence_intensity has failed loud on exactly this
# class of input since #832; these three had no check at all.


@pytest.mark.parametrize("bad", [-10.0, -0.1, 100.0, 150.0, "2.0", True, None])
def test_builder_rejects_out_of_band_haircut(bad: object) -> None:
    cfg = _load_public_lender_cfg()
    cfg["resource"]["uncertainty"] = {"p50_haircut_pct": bad}
    with pytest.raises(ValueError, match="p50_haircut_pct"):
        build_aep_summary_from_config(cfg)


@pytest.mark.parametrize("bad", [-3.0, -0.001, 1.0001, 5.0, "0.5", True, None])
def test_builder_rejects_out_of_band_correlation(bad: object) -> None:
    cfg = _load_public_lender_cfg()
    cfg["resource"]["uncertainty"] = {"correlation": bad, "p50_haircut_pct": 0.0}
    with pytest.raises(ValueError, match="correlation"):
        build_aep_summary_from_config(cfg)


@pytest.mark.parametrize("bad", [0, -1, 20.5, "20", True, None])
def test_builder_rejects_non_positive_life_years(bad: object) -> None:
    cfg = _load_public_lender_cfg()
    cfg["resource"]["uncertainty"] = {"life_years": bad, "p50_haircut_pct": 0.0}
    with pytest.raises(ValueError, match="life_years"):
        build_aep_summary_from_config(cfg)


@pytest.mark.parametrize("good", [0.0, 0.5, 1.0])
def test_builder_accepts_the_full_correlation_band(good: float) -> None:
    """The band ENDS are valid: rho=0 is the IEC RSS baseline, rho=1 the linear sum."""
    cfg = _load_public_lender_cfg()
    cfg["resource"]["uncertainty"] = {"correlation": good, "p50_haircut_pct": 0.0}
    summary = build_aep_summary_from_config(cfg)
    assert summary["uncertainty"]["correlation"] == good


def test_reported_correlation_is_the_one_applied() -> None:
    """Provenance integrity: the summary's correlation is what sigma was computed at.

    rho=1.0 is the boundary the old silent clamp mapped every over-range value onto, so a
    summary reporting 1.0 must carry the linear-sum sigma, not the RSS baseline.
    """
    cfg = _load_public_lender_cfg()
    cfg["resource"]["uncertainty"] = {"correlation": 1.0, "p50_haircut_pct": 0.0}
    summary = build_aep_summary_from_config(cfg)
    budget = UncertaintyBudget.shared_defaults()
    applied = summary["uncertainty"]["correlation"]
    assert summary["exceedance"]["sigma_1yr_pct"] == pytest.approx(
        budget.combined_sigma_pct(1.0, applied), abs=0.01
    )


def test_every_committed_scenario_still_passes_the_new_guards() -> None:
    """Independent oracle (TEST-01): the guards must reject nothing already committed.

    The scenarios and their frozen AEP summaries predate this change; if a new range check
    were wrong, a committed scenario would stop building. Sweeping them is what establishes
    that #1275 adds refusals only outside the space the project actually uses.
    """
    # `example_fx_structured_blocks.yaml` is a multi-document YAML illustration, not a
    # scenario, and does not load as one. Named explicitly so a scenario that BECOMES
    # unloadable fails here instead of being skipped in silence.
    not_a_scenario = {"example_fx_structured_blocks.yaml"}
    scenarios = sorted((REPO_ROOT / "scenarios").glob("*.yaml"))
    assert scenarios, "no committed scenarios found"
    built = 0
    for path in scenarios:
        if path.name in not_a_scenario:
            continue
        cfg = dict(load_scenario_config(str(path)))
        resource = cfg.get("resource") or {}
        pc = resource.get("power_curve") or {}
        if not pc.get("curve_key"):
            continue  # not an AEP-regenerating scenario
        if pc.get("curve_key") == "envision_en206_10p5_rho1148" and not os.environ.get(
            "DUTCHBAY_EN206_CURVE_CSV"
        ):
            continue  # private external-only curve not present in CI
        summary = build_aep_summary_from_config(cfg)
        unc = summary["uncertainty"]
        assert 0.0 <= unc["p50_haircut_pct"] < 100.0
        assert 0.0 <= unc["correlation"] <= 1.0
        assert unc["life_years"] >= 1
        built += 1
    assert (
        built >= 4
    ), f"expected the committed bankable scenarios to regenerate, got {built}"
