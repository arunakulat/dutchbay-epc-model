# Software & Mathematical Sub-Gate Retirement Overlay (`2027-01-02`, `#3061`)

- **Canonical Machine-Readable Overlay:** [`docs/governance/software_math_subgate_retirement_2027_01_02.yaml`](software_math_subgate_retirement_2027_01_02.yaml) (`dutchbay_software_math_subgate_retirement_v1`)
- **Base Commit & Product Version:** `11e2e85b98af12b52fb29d1438b5dbb7d59727d5` (`VERSION 16.3.0`)
- **Intake & Authority:** [`#3061#issuecomment-8312485203`](https://github.com/arunakulat/dutchbay-epc-model/issues/3061#issuecomment-8312485203) — Project Owner explicit authorization (2027-01-02) supported by independent 3rd-party verification (`Grok Build / grok-4.7-medium`) and live governed Python 3.12 `pytest` execution (`1,106` passed across `32` test modules, `0` failed).
- **Confidentiality & Data Hygiene (`DATA-01`):** Public governance record containing **zero** confidential `#84` data, **zero** OEM restricted rows, and **zero** host-local filesystem paths.

## 1. Reliance Posture & Zero Programme HOLD Changes

This additive overlay retires **only** the verified in-repository software, schema, and mathematical verifier sub-gates enumerated below. **Zero programme, commercial, audit, or field-evidence holds are altered:**

- `holds_lifted: []`
- `HOLD_UNION`: `("#1110", "v15.6.1")` remains active across every output surface.
- Surviving active holds remain in full force: **`#1110`**, **`v15.6.1`**, **`HOLD-79-80`**, **`TEST-02 NOT_READY`**, **`#924`**, and **`Met Mast 617725`**.
- `report_go = False`, `bankable = False`, `board_release_ready = False`, `release_authorized = False`.
- Immutable control registers remain untouched: `config/qualification/audit_evidence_admissions.yaml` retains `admissions: []`, `config/qualification/external_bankability_gates.yaml` retains all blocking external gates, `scripts/camp_ops_observability.py` retains `test_02_status: "NOT_READY"`, and `docs/audit/2026-08-controlled-successor/registers/programme_gate_ledger.v1.json` retains `pending_count == 23` and `release_status == "HOLD"`.
- Non-reliance notice: `HOLD (#1110, v15.6.1): Non-reliance notice — these are model outputs for internal engineering and screening review only; #1110 and v15.6.1 remain in force with no lender reliance and no covenant, IC, or Board release authority, and no quarterly CFADS or intra-year DSCR figure may be used for covenant purposes.`

---

## 2. Retired Software & Mathematical Sub-Gate Families (`1,106` Live Tests Passed)

| # | Family ID | Scope Retired (Software & Math Sub-Gates Only) | Live Pytest (`11e2e85b98af`) | Remaining Software Boundaries | Programme / External Gates Remaining **HELD OPEN** |
|---|---|---|---|---|---|
| 1 | `TEST-02-CAMP-SOFTWARE-LOTS` | `scripts/camp_runtime/`, `scripts/camp_launch_parity.py`, `scripts/camp_ops_supervisor.py`, `scripts/camp_ops_observability.py`, `scripts/camp_ops_gateway.py`, `scripts/camp_reconstruction/`, `scripts/camp_provenance/`, `scripts/camp_git_lineage.py`, `scripts/camp_action_queue.py`, `analytics/camp_clean_room_guard.py` | **`310 passed`** (`11` test files) | None within CAMP software lots | Programme `TEST-02 NOT_READY`, live unattended multi-cycle CAMP operational soak, `original_ten_certified = False`, `programme_release_authority = "NONE_MATRIX_ONLY"`, and production cutover |
| 2 | `ISSUE-1110-ENGINE-CONTROL-GUARD-SUBGATES` | `analytics/p01_completion_guard.py`, `analytics/p02_adjudication_guard.py`, `analytics/p03_claim_object_guard.py`, `analytics/camp_clean_room_guard.py`, `analytics/audit_evidence_admission.py`, `analytics/bankability_readiness.py`, `analytics/run_identity.py`, `scripts/run_1110_cloud_review_verification.sh` | **`193 passed`** (`7` test files) | None within P01–P03 / admission / readiness engine guards | All `23` `#1110` programme gates `pending` (`release_status == "HOLD"`), empty `audit_evidence_admissions.yaml`, independent P01–P03 clean-room & 111-finding adjudication execution, F5-02 transaction evidence (`P06`/`L03`), external MRM (`#2295`), and `HOLD_UNION = ("#1110", "v15.6.1")` |
| 3 | `ISSUE-924-1991-CFADS-COMPLETENESS-MATH-SUBGATES` | `analytics/mc/fixed_debt_coverage.py`, `analytics/cfads_qualification_verify.py`, `analytics/mc/engine.py`, `analytics/finance/p90_recomputed_downside.py`, `analytics/cfads_evidence_submission_guard.py`, `analytics/run_intake.py` | **`186 passed`** (`4` test files) | None within CFADS completeness & P90 recomputed-downside verifiers | `#924` (`#1991`) and all 4 external CFADS evidence categories: `covenant_row_completeness`, `effective_resource_source` (including Met Mast `617725`), `grid_feeder_evidence` (`#1075`–`#1078`), and `financial_reliance_clearance` |
| 4 | `ISSUE-1629-NATIVE-CAPEX-FX-FEE-SOFTWARE-SUBGATES` | `finance/native_cost_inputs.py`, `analytics/mc/engine.py`, `analytics/core/sensitivity_runner.py`, `api/pipeline_api.py`, `app/api/responses.py`, `finance/currency_cost_contract_verify.py`, `finance/native_currency_fx_guard.py`, `finance/lender_terms_intake_guard.py`, `analytics/lender_terms.py`, `finance/debt/upfront_fee.py`, `finance/cashflow_v14_params.py`, `finance/cost_input_currency.py` | **`417 passed`** (`10` test files) | (1) Native local-currency OPEX/equipment/fee/reserve ingestion; (2) manifest schema `1.1` Dolphin 3B/3C projection; (3) Enhanced returns block, headline battery metrics, and ANN-C cost-package registers (`finance_eligible: False`); (4) batch analytics refuses native CAPEX with `capex.price_basis`, and batch manifest stays schema `1.0` with no `native_capex` block (`test_batch_analytics_native_matches_usd`, `test_declared_boundaries_fail_closed`); (5) `solve_for_min_capex_given_irr_floor` refuses native scenarios (`conflicts with capex.input`); (6) `optimize_capex_contingency` refuses native scenarios; (7) `run_multi_tech_tornado` refuses native scenarios (`capex.usd_total is required to couple`); (8) `CHANGELOG.md` records analysing FX risk on native LKR CAPEX as an open `#1629` design question | `HOLD-79-80`, executed PPA tariff schedule, executed lender term sheet, and authenticated bank/CBSL FX quotations |

---

## 3. Continuous Enforcement

[`tests/lint/test_software_math_subgate_retirement_3061.py`](../../tests/lint/test_software_math_subgate_retirement_3061.py) validates this overlay on every CI run:

1. Rejects duplicate YAML keys (`load_unique_yaml`) and enforces schema/field completeness across all 4 families;
2. Verifies every cited `module_path`, AST `verified_symbols` entry, and `test_path` exists in the repository;
3. Enforces `holds_lifted == []`, `report_go is False`, `bankable=false`, `board_release_ready is False`, `release_authorized is False`, and `HOLD_UNION == ("#1110", "v15.6.1")`;
4. Runs `analytics.run_identity.check_no_hold_withdrawal(...)` across both this Markdown summary and the YAML overlay; and
5. Confirms live repository hold invariants (`camp_ops_observability.py` `NOT_READY`, `audit_evidence_admissions.yaml` `admissions: []`, and `programme_gate_ledger.v1.json` `pending_count == 23` / `release_status == "HOLD"`) remain intact.
