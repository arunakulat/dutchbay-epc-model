# API Contract: `casper_result_v1`

**Status**: Frozen (additive keys permitted, see versioning rules below)
**Contract version string**: `casper_result_v1`
**Producer**: `analytics/casper/casper_payload.py` (`build_casper_payload()` -> `_casper_to_dict()`)
**Freeze pins**: `tests/api/test_casper_contract_freeze.py`, `tests/analytics/test_casper_payload_coverage.py`

This document is the compliance record for the CASPER JSON payload contract
(CCCDIR: contracts centralized, compliance documented). It is the doc referenced
by the comment above `CASPER_CONTRACT_VERSION` in
`analytics/casper/casper_payload.py` and by
`docs/analytics_restructure_migration_plan.md`.

---

## Versioning rules

- The constant `CASPER_CONTRACT_VERSION = "casper_result_v1"` is defined in
  `analytics/casper/casper_payload.py` and mirrored in `analytics/contracts_v14`
  (as `CasperResult.contract_version`). The two constants MUST remain equal;
  `tests/api/test_casper_contract_freeze.py` pins this.
- **Additive posture**: adding a new top-level key is a non-breaking change and
  does NOT bump the version, provided the key degrades to `None` when its
  upstream input is absent. A new key nested inside an existing block follows the
  same posture. Precedents: `generation`, `technology_breakdown`,
  `multi_tech_wbs` (#475), `mc_risk` (#637); nested:
  `scenario.equity_performance.equity_irr_caveat` (#1688).
- **Breaking changes** — removing, renaming, or re-typing an existing key, or
  changing the meaning of its values — REQUIRE a version bump to
  `casper_result_v2` plus updated freeze tests and a successor to this document.

## Top-level payload shape

`_casper_to_dict()` is the single place that defines what CASPER returns to the
outside world. It emits exactly these top-level keys:

| Key | Type | `None` when |
| --- | --- | --- |
| `contract_version` | `str` | never (always `"casper_result_v1"`) |
| `scenario` | `dict` | scenario input absent |
| `baseline_kpis` | `dict[str, float]` | never (may be empty; numeric scalars only) |
| `sensitivity` | `dict` | no `SensitivitySuite` supplied |
| `monte_carlo` | `dict` | no `MonteCarloResult` supplied |
| `mc_risk` | `dict` | see degradation semantics below |
| `generation` | `dict` | no `MultiTechGenerationResult` supplied |
| `technology_breakdown` | `list[dict]` | no per-technology breakdown supplied |
| `multi_tech_wbs` | `dict` | no `MultiTechWBS` supplied |
| `tail_risk` | `dict` | `metadata["tail_risk_summary"]` absent or empty |
| `metadata` | `dict` | never (may be empty) |

Key-by-key notes:

- **`scenario`** — slender JSON-safe descriptor (`scenario_name`, `config_path`,
  `validation_mode`, `discount_rate_used`, WACC label/flags, `min_dscr`,
  `max_debt_usd`), plus optional `wacc`, `debt_profile`, `debt_covenants`, and
  `equity_performance` blocks when attached to the `ScenarioResult`. Full
  `config` / `annual_rows` are deliberately NOT shipped. When the producer only
  has a scenario name string, the descriptor is `{"scenario_name": <str>}`.
  `equity_performance` carries `equity_irr_caveat` (#1688, additive): the
  #1456 ranking caveat as one sentence when the equity metadata's
  `equity_irr_ranks_reliably` is `False`, and `None` otherwise, including when
  the flag is absent. `equity_npv` sits beside it in the same block.
- **`baseline_kpis`** — numeric scalars only, filtered from
  `ScenarioResult.kpis` (non-numeric entries such as `scenario_name`,
  `wacc_label`, `dscr_series` are skipped; `bool` is excluded).
- **`sensitivity`** — `{"metric", "base_metric", "base_config_path", "tornado"}`
  where `tornado` is a flat list of per-variable shock rows
  (`variable`, `base_irr`, `low_irr`, `high_irr`, `impact_abs`, `impact_pct`).
- **`monte_carlo`** — lean summary: `scenario_name`, `iterations`,
  `failed_iterations`, `success_rate_pct`, `metric_coverage`,
  `partial_trial_count`, additive `population_disclosure(mc.metadata)` keys
  (#2008: `trial_population`, `statistic_population_schema`,
  `statistic_population`, `var_confidence`, `var_cvar`, `var_cvar_coverage`,
  `cvar_confidence`, `cvar_at_cvar_confidence`,
  `cvar_at_cvar_confidence_coverage`, `fixed_debt_stress` with stale numeric
  fields suppressed to `null` when `status == "unavailable"`), and `irr` /
  `npv` / `dscr_min` percentile blocks. Raw per-draw arrays are NOT emitted
  here.
- **`mc_risk`** — lender-grade MC risk block, detailed below.
- **`tail_risk`** — snapshot mapping surfaced from
  `metadata["tail_risk_summary"]` (metric name -> VaR/CVaR/percentile snapshot).
- **`metadata`** — free-form small JSON-safe fields; must not carry large blobs
  or raw engine tables.

## The `mc_risk` block (#637)

Auto-wired into the payload since #637 — callers do NOT insert the lender risk
table by hand (the manual `payload["tables"]["lender_risk_table"]` pattern in
older examples is legacy; see `docs/CASPER_MC_INTEGRATION.md`). The producer
calls `analytics.mc.exports.build_casper_risk_blocks()` on the raw MC trial
arrays and emits:

```json
{
  "mc_risk": {
    "lender_risk_table": [
      {"metric": "DSCR (min)", "P50": 1.45, "P90": 1.32, "P95": 1.28,
       "mean": 1.42, "std": 0.08, "defined_trials": 1000, "total_trials": 1000,
       "unavailable_trials": 0, "coverage_note": null,
       "mean_basis": "defined_trials", "mean_count": 1000,
       "percentile_basis": "defined_trials", "percentile_population_count": 1000,
       "percentile_direction": "exceedance", "defined_toy_count": 0},
      {"metric": "Prob(DSCR < 1.30)", "P50": null, "P90": null, "P95": null,
       "mean": 0.12, "std": null, "defined_trials": 1000, "total_trials": 1000,
       "unavailable_trials": 0, "coverage_note": null,
       "mean_basis": "breach_probability_defined_trials", "mean_count": 1000,
       "percentile_basis": null, "percentile_population_count": null,
       "percentile_direction": null, "defined_toy_count": 0}
    ],
    "covenant": {
      "dscr_floor": 1.30,
      "prob_breach": 0.12,
      "worst_year_dscr_p95_downside": 1.22,
      "n_trials": 1000
    },
    "population_disclosure": {
      "trial_population": {"requested_count": 1000, "effective_count": 1000, "toy_count": 0}
    }
  }
}
```

Semantics:

- **Downside (exceedance) convention**: for higher-is-better metrics (DSCR,
  IRR, NPV, LLCR, PLCR) the `P90`/`P95` columns report the value exceeded
  90%/95% of the time — i.e. the 10th/5th percentile — consistent with the
  AEP P90 convention. They are NOT the favourable 90th/95th percentiles.
  Each metric row explicitly marks `percentile_direction: "exceedance"`,
  `mean_basis` (`"defined_trials"`, `"breach_probability_defined_trials"`,
  `"p95_exceedance_defined_trials"`, or `"unavailable"`), `mean_count`,
  `percentile_basis` (`"excluded_trials_ranked_worst"`, `"defined_trials"`, or
  `"unavailable"` — `null` on covenant rows that report no percentiles),
  `percentile_population_count`, and `defined_toy_count` (#2008).
- **Population disclosure (`mc_risk.population_disclosure`, #2008)**: carries
  the sanitized engine population contract from `population_disclosure(mc.metadata)`
  without inferring missing counts. When `fixed_debt_stress.status == "unavailable"`,
  stale numeric fields (`breach_probability`, `min_dscr_p10`, `min_dscr_p50`,
  `min_dscr_p90`, `min_dscr_min`, `min_dscr_max`, `breach_denominator_count`)
  are suppressed to `null`. The companion wizard/API surface (`API_CONTRACT_VERSION = "2.8"`,
  `app/api/surface.py`) mirrors this via `CapitalRiskSurface.engine_population_disclosure`
  and per-metric `var_population_count`, `cvar_tail_count`, and `cvar_tail_rule`.
- **Covenant floor is config-first (CESSPIT)**: resolved with the MC engine's
  own resolver (`analytics.mc.covenant.resolve_min_dscr_covenant`, shared since
  #639) over the raw config on `ScenarioResult.config` — precedence
  `constraints.min_dscr_covenant` → `Financing_Terms.target_dscr` →
  `Financing_Terms.min_dscr` → `monte_carlo.min_dscr_covenant`, default 1.30 —
  so the `mc_risk` table and the engine's fixed-debt breach test use one floor.
  Falls back to the scenario's `debt_covenants.dscr_threshold` snapshot, then
  the `CovenantSpec` default (1.30), only when no raw config is attached. The
  floor actually used is always surfaced in `covenant.dscr_floor`.
- **JSON safety & strict integer counts**: non-finite floats (the `NaN`
  placeholders in covenant rows) are mapped to `null`; the payload is valid
  under a strict encoder (`allow_nan=False`). Integer count columns
  (`n_trials`, `n_total_trials`, `mean_count`, `percentile_population_count`,
  `defined_toy_count`, `defined_trials`, `total_trials`, `unavailable_trials`)
  stay JSON integers and fail loudly on `bool`, negative, or fractional values.

### Degradation semantics (CASPER: graceful call-time failure)

`mc_risk` is `None` — the payload never crashes — when any of these hold:

1. Monte Carlo was not run (`monte_carlo=None`).
2. The `MonteCarloResult` is summary-only, i.e. carries no raw `dscr_min`
   trial array (`KeyError` path).
3. The optional `pandas` export dependency is absent (`RuntimeError` path) or
   the export module is unavailable (`ImportError` path).

Any other exception is a genuine bug and propagates (fail-loud); the sanctioned
degradation paths above are the ONLY swallowed ones.

---

## Related documents

- `docs/CASPER_MC_INTEGRATION.md` — how to produce and consume the MC risk
  analytics, including the legacy manual-insertion pattern.
- `docs/analytics_restructure_migration_plan.md` — migration history that
  references this contract.

**Last updated**: 2026-12-03 (#2008; additive `population_disclosure`, per-row
population/basis/direction columns, strict-int count guards, and API 2.8
`CapitalRiskSurface` alignment)
