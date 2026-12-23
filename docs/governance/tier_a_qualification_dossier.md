# Tier-A platform qualification reconciliation dossier

Generated from the repository root by
`python -m scripts.tier_a_qualification_pack mode=render`. Do not edit; change the
manifest and render again.

**This is a reconciliation record, not a qualification, attestation or release.**
Every authority flag below is false, and every external and deal gate is open.

| Field | Value |
|---|---|
| Work item | #2663 |
| Owner directive | #1110 comment 7938372305 (2026-12-22) |
| Compiled | 2026-12-23 by a delegated AI agent writer; not an independent reviewer |
| Subject commit | `fdcc7c6fc0bfae792914d794fb974cd4657dfb58` |
| Subject tree | `a5a9f5d58dfcb79a9671216bfaf63c55fc6d6657` |
| Product version at subject | 15.39.0 |
| Manifest SHA-256 | `5c304a8971abf968081c9534e66849e9c04c6ddbb2678565626d613631b51fdb` |
| Holds retained | #1110, v15.6.1, HOLD-79-80, TEST-02 |

## Authority

| Flag | Value |
|---|---|
| report_go | false |
| board_release_ready | false |
| release_authorized | false |
| external_certification_granted | false |
| bankable | false |
| platform_release_cut | false |
| issue_closure_authorized | false |
| hold_lift_authorized | false |

## Limitations

- The local receipts were run by the same AI agent that wrote this pack. Pull-request reviews in this repository by other AI agents are engineering review. Neither is external attestation.
- Issue titles, states and comments were read on 2026-12-23 and can change afterwards. The verifier does not query GitHub.
- The verifier checks files, commits, gate wording and the dossier. Free text, receipt outcomes and issue states are declared by the writer of this pack and depend on review; a false sentence in this file would still verify.
- A commit's quoted line shows where a control entered that file. It does not show that later commits left the control unchanged or that the control is sufficient. The verifier checks that the line is new in the commit; that it is the right line depends on review.
- The hosted full suite ran on the head of pull request 2665, whose tree is identical to the subject commit's. The suite did not run again on the subject commit itself.
- The private audit corpus, the 74 retained source objects and the owner's workstation evidence were not available, so nothing here speaks to their contents.
- A digest shows that a file is unchanged. It does not show that the file is correct.

## A. Engine-level controls

`verified_on_main` means every receipt listed for the control passed. It says the
software passed its own checks, not that the gate it serves is satisfied.

| ID | Control | Issues | Status | Receipts |
|---|---|---|---|---|
| EC-01 | P01 portable checkpoint-recovery tool | #1158, #1159 | `verified_on_main` | R-01 |
| EC-02 | Controlled August 2026 successor pack and its validator | #1158, #1159, #1160, #1161, #1162 | `verified_on_main` | R-02, R-03 |
| EC-03 | P01 clean-room recovery evidence guard | #1158 | `verified_on_main` | R-04 |
| EC-04 | P01 portable-manifest attestation guard | #1159 | `verified_on_main` | R-05 |
| EC-05 | P01 additive completion-decision guard | #1160 | `verified_on_main` | R-06 |
| EC-06 | P02 findings overlay covering all 111 rows | #1161 | `verified_on_main` | R-07 |
| EC-07 | P02 adjudication guard | #1161 | `verified_on_main` | R-08 |
| EC-08 | P03 primary-source review plan and byte verifier | #1162 | `verified_on_main` | R-09 |
| EC-09 | P03 claim and retained-object guard | #1162 | `verified_on_main` | R-10 |
| EC-10 | Cloud review sandbox lifecycle | #1158, #1159, #1161, #1162 | `landed_not_verified` | R-17, R-20, R-25 |
| EC-11 | Clean-room reproducibility guard | #1158, #2402 | `verified_on_main` | R-11 |
| EC-12 | Manifest-driven clean-room replay driver | #2541 | `verified_on_main` | R-12 |
| EC-13 | PMA override register with SR 26-2 and SS1/23 tier mapping | #2654 | `verified_on_main` | R-13 |
| EC-14 | Benchmark qualification receipt and challenger gate | #2635, #2654 | `verified_on_main` | R-13, R-14 |
| EC-15 | Fail-closed readiness summary and gate inventory | #2635, #2662 | `verified_on_main` | R-14, R-15, R-19 |
| EC-16 | Two-tier scenario governance profiles | #2662 | `verified_on_main` | R-15 |
| EC-17 | Lender-term scenario inputs, default-off | #2295, #1399, #1400 | `verified_on_main` | R-16 |
| EC-18 | Repository type, test and coverage gates | #2041 | `verified_on_main` | R-18, R-20, R-21, R-22 |

### EC-01: P01 portable checkpoint-recovery tool

- Establishes: The recovery tool refuses incomplete, altered or path-unsafe synthetic inputs.
- Does not establish: Recovery of the retained private corpus (R-23, not run) or independent execution. The published self-check records independence_satisfied false.

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `63b67eb62789da9ad712e9d0569737ec79988c65` | `def validate_and_materialize_recovery(` | `analysis_tools/audit_recovery.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analysis_tools/audit_recovery.py` | `5648dfcdd586946bb66b5fb64e4cbfa6e0335fc4f3a8051397e40e924c452d6b` |
| `scripts/validate_audit_recovery.py` | `fd5ebfb150c473d694d76243952f7a562108d08b714c5600d63289b49707bbdf` |
| `conf/audit_recovery.yaml` | `611c723a0a7af4549b246793bd1e42436c27367d284a151b4a08dbc1206b1aee` |
| `docs/audit/2026-08-controlled-successor/recovery/P01_RECOVERY_DESCRIPTOR.v1.json` | `018b7df4fa0409fa7d78964b3134cb2be89ae4b3ab0f59a0c3575141e319c60f` |
| `docs/audit/2026-08-controlled-successor/qa/P01_RECOVERY_IMPLEMENTER_SELF_CHECK_2026-08-24.json` | `6d0a6125d2b6bb86824247be02f70ff88bd377744810e1b3115a01de4b6b5686` |

### EC-02: Controlled August 2026 successor pack and its validator

- Establishes: The published pack of the August 2026 audit, which examined commit 7e99f34d75b9c3d44a5c5b260cedbe403d2f79e8, matches its manifest and says HOLD.
- Does not establish: Any of the 23 programme gates; all 23 are pending in the ledger.

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `0744775c80443d2a9f88a805859eaddad73e9ec9` | `def _validate_manifest() -> int:` | `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` |
| `5cbda3e595a1d73046a50f8cf2ab925d686bed05` | `def _validate_ruleset_count_erratum() -> None:` | `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` |
| `e788fe3b40bf0ffd3bcc3d40043bb94cfa6de5f4` | `def _validate_architecture_examination_ledger()` | `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` |
| `613abec9f89cef5589f411da3cee62273bdee364` | `def _validate_programme_gate_ledger()` | `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` |
| `63b67eb62789da9ad712e9d0569737ec79988c65` | `def _validate_p01_recovery_descriptor()` | `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` |
| `961461a32d35f9a3c1e730688e13bd737e8c60de` | `def _validate_findings_current_state_overlay()` | `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` |
| `6d09486cb1d22ffb4fffb39601a3c00a55a7502c` | `def _validate_p03_primary_source_control()` | `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `docs/audit/2026-08-controlled-successor/PUBLICATION_MANIFEST.sha256` | `01153e76b7410fc9a4ac0c28f817e012bcd05d0a72515fbf2323b6a052e90fd3` |
| `docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` | `8ba9c6e8141c262106b13437e10989b6b4f7453ea35f83c1fd5d2ffa91c24439` |
| `docs/audit/2026-08-controlled-successor/registers/programme_gate_ledger.v1.json` | `8ecc509fe4b63b13e41a2c27ee9c4bcfacd404a1d967c349c4138d27e573a1df` |

### EC-03: P01 clean-room recovery evidence guard

- Establishes: Missing or unauthenticated submissions stay open with questions, and HOLD is kept.
- Does not establish: That a clean-room recovery happened. The guard trusts flags its caller sets (D-15).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `fd2afb1b327cd54c6773a47c370fdf46eafff817` | `def evaluate_p01_recovery_evidence(` | `app/ops/p01_recovery_evidence_guard.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `app/ops/p01_recovery_evidence_guard.py` | `772810ae35f1ec56f1be7e3f8bc02d1e9f5914fe15ea5b5c5f28eb37e6c4b89d` |

### EC-04: P01 portable-manifest attestation guard

- Establishes: The guard is default-off. It withholds reliance until the caller supplies a record labelled as an authenticated independent attestation.
- Does not establish: That any independent attester has checked the manifests. One record typed by the caller, with an all-zero digest, is enough to pass the guard's reliance check (D-15).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `20a9b48ffc7421f921e3ef1ab69dfd12c24d9479` | `def evaluate_portable_manifest_attestation_guard(` | `app/ops/portable_manifest_attestation_guard.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `app/ops/portable_manifest_attestation_guard.py` | `05ba33a9b618cca4ab8a34ce8a7556640257d9850c3247f769d49314a67bcc64` |

### EC-05: P01 additive completion-decision guard

- Establishes: A completion candidate with missing fields or evidence keys is refused.
- Does not establish: A completion decision; none is recorded. See D-15 on self-declared evidence.

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `b1fe78596fbf73d96ef079d853656c58e72ff3e0` | `def evaluate_p01_completion_guard(` | `analytics/p01_completion_guard.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/p01_completion_guard.py` | `abe33a8e34a9c6cea487d05d10dd2395090133f82ebd968f4fba5adc7b538b90` |
| `docs/governance/p01_completion_guard.md` | `4c18ec0611dd1c00f6a3acaf8db9624bddfdabce1e2375bb7fc4a5dad0a19ea4` |

### EC-06: P02 findings overlay covering all 111 rows

- Establishes: The overlay accounts for every finding once and rebuilds deterministically.
- Does not establish: Adjudication. It records 5 rows delivered and awaiting review, 1 externally blocked and 105 not reassessed, as at 2026-08-24 (D-18).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `961461a32d35f9a3c1e730688e13bd737e8c60de` | `def build_controlled_overlay(` | `docs/audit/2026-08-controlled-successor/scripts/build_findings_current_state_overlay.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `docs/audit/2026-08-controlled-successor/registers/findings_current_state_plan.v1.json` | `b90597560e9cc7985ab9a29b91ccf79efe8312e57de641a0e3616bf8e2156dd8` |
| `docs/audit/2026-08-controlled-successor/registers/findings_current_state_overlay.v1.json` | `5de2351ddd90dcf778400321def207822a4ce37006c40ebca03fdafd32666808` |
| `docs/audit/2026-08-controlled-successor/scripts/build_findings_current_state_overlay.py` | `f14de92c20018b5e38ecc46b0fc813368f568cc9aefd312b982a475a1414b891` |
| `docs/audit/2026-08-controlled-successor/qa/P02_REPOSITORY_HISTORY_IMPLEMENTER_SELF_CHECK_2026-08-24.json` | `8a8c481a3beb60ed54ef0f865f134bb9c82766e66e5e820db398fd19b684dc0a` |

### EC-07: P02 adjudication guard

- Establishes: When enabled, the guard needs 111 distinct non-empty ID strings that include P2-F5-02, and a reviewer name that differs from the implementer name.
- Does not establish: That the IDs are the register's 111 findings; invented IDs are accepted (D-20). Nor that a reviewer is independent, because the guard only compares the names it is given.

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `8df7adcebfc7a2b24f54ee2e6417360c89993f02` | `def evaluate_p02_adjudication_guard(` | `analytics/p02_adjudication_guard.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/p02_adjudication_guard.py` | `42aecbe15a8bd0402ddde81447dbf8187b0cda1524215924300302fa1692ce50` |

### EC-08: P03 primary-source review plan and byte verifier

- Establishes: The plan covers 42 claims and 74 retained objects and rebuilds deterministically.
- Does not establish: Semantic support or publication rights for any claim. Zero semantic and zero rights reviews are recorded, and the retained objects were not read here.

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `6d09486cb1d22ffb4fffb39601a3c00a55a7502c` | `def verify_retained_source_root(` | `docs/audit/2026-08-controlled-successor/scripts/build_primary_source_review_plan.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `docs/audit/2026-08-controlled-successor/registers/primary_source_review_plan.v1.json` | `01d324d31918100e0db4a05671b84f9f7792ed165f97258a985eee5566d6c661` |
| `docs/audit/2026-08-controlled-successor/scripts/build_primary_source_review_plan.py` | `d086c355e50311af6c117150cad4acae6a3e10d5fcce8fff9afbe475a254b1bc` |
| `docs/audit/2026-08-controlled-successor/qa/P03_PRIMARY_SOURCE_IMPLEMENTER_SELF_CHECK_2026-08-24.json` | `63abf3fceba3cfc56c5c2c3369dad3ad2d828d0ce2618796736ee957d5421082` |
| `scripts/verify_p03_primary_sources.py` | `0c0cb840bfeb2d5e0f0752d181ca4f5ac5b0ac661c2e77c6e50e2cf656772000` |
| `conf/p03_primary_sources.yaml` | `858c6f92daaa2322110446a125c374ba009022ab2ec2bf85bc4a16b21c7ddc70` |

### EC-09: P03 claim and retained-object guard

- Establishes: Hash-only checks and evidence-status escalation do not satisfy the guard.
- Does not establish: That any claim has been reviewed. The guard trusts caller-set flags (D-15) and does not check claim IDs against the plan (D-20).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `b5f4f925dac9db27aca890608c45aa136f5f0cef` | `def evaluate_p03_claim_object_gate(` | `analytics/p03_claim_object_guard.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/p03_claim_object_guard.py` | `a6289810a8b88f4e4a8e6b3a20e3247225c5d56b5f66aef4d088fecf6a50b9dc` |

### EC-10: Cloud review sandbox lifecycle

- Establishes: The sandbox code is on main and its tests pass in the hosted suite, but not here.
- Does not establish: That the image builds or boots at the subject commit, or that a review has run in it.

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `91fe6e6cefe8b8b01e8483f072e1c06825805355` | `readonly SOURCE_ROOT="/workspaces/.dutchbay-private/p03/sources"` | `scripts/verify_1110_cloud_review_sandbox.sh` |
| `1e0d1dcf8140702764956aa1dcaf16e4d321710f` | `readonly SSHD_MARKER=` | `scripts/verify_1110_cloud_review_sandbox.sh` |
| `14e7091fa3a3a5a028b1f8968ca619380c32f2fc` | `bounded_command() {` | `scripts/run_1110_cloud_review_verification.sh` |

| Source at the subject commit | SHA-256 |
|---|---|
| `.devcontainer/devcontainer.json` | `7ee850857535a27ca5bfd627884f491468e8548e73dcaf197fdbfce18f7d2fce` |
| `scripts/verify_1110_cloud_review_sandbox.sh` | `6cd0faea6c745a6d772d41d840f5371a5d5dce16ba168c4cbeda69c685ff798a` |
| `scripts/run_1110_cloud_review_verification.sh` | `245e7132bc673dba31f6ec14b7e9e601dab06c0b3181fcb537d2d188259d5ac9` |

### EC-11: Clean-room reproducibility guard

- Establishes: Private artefacts are refused and adoption stays off without four evidence items.
- Does not establish: Adoption, or anything about the P01 corpus; its lots are the #2402 ones. The guard trusts the four items its caller declares (D-15).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `e798a8394561c3130f961b83cee5dcc3e4e21411` | `def evaluate_camp_clean_room_guard(` | `analytics/camp_clean_room_guard.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/camp_clean_room_guard.py` | `c0cfba8ecc19c8347fab24c9ff26bd946e77f776b42210bb993dcb5a9ad92a39` |
| `docs/governance/camp_clean_room_guard.md` | `4e9199064c4172fc665ffd651cf2c62bc662bdbbd48e41b1b0a1de91309f1194` |

### EC-12: Manifest-driven clean-room replay driver

- Establishes: The driver replays a fixed test list on a fresh worktree and detects drift.
- Does not establish: A replay of the controls listed here (R-26, not run).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `da5900892563b340a8055eeb2ab128b9c0073c5b` | `def replay(` | `scripts/qualification_replay.py` |
| `d191274148f6ee8d086dc5cbbb96cb88d55e597c` | `- id: report-writer-held` | `config/qualification/replay_manifest.yaml` |

| Source at the subject commit | SHA-256 |
|---|---|
| `scripts/qualification_replay.py` | `1a8bba6f855ceb856df89285ee42cc98ba62bd03b9821b198814ae26243fa73a` |
| `config/qualification/replay_manifest.yaml` | `5c888ecdc84cffd17e6a3010a65a6a875621131f8b96a77a5bd580e1063fb85a` |
| `docs/governance/qualification_replay.md` | `911caefba51c59f1c7833c9e0ba16ccef2fc12e2da22f417689a785de454c83c` |

### EC-13: PMA override register with SR 26-2 and SS1/23 tier mapping

- Establishes: Expired or unchallenged overrides block, and a tampered register is refused.
- Does not establish: Regulatory compliance, or that no overrides exist. The PmaOverrideRegister type is on main, but no populated register is (D-17).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `d588469db3f0def295766672483e39b54a198049` | `class PmaOverrideRegister(BaseModel):` | `analytics/mrm_pma_register.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/mrm_pma_register.py` | `8fe22c21ec729bcab1ccedc9d41cb0257ca2d0818376ba9ecd87217d2028da96` |
| `config/qualification/mrm_pma_defaults.yaml` | `df57c0e15a329bc4f23c6f357ffdd18df5eab2ab99c104d3b3936b3c6853c545` |

### EC-14: Benchmark qualification receipt and challenger gate

- Establishes: The harness compares supplied KPIs with a closed-form annuity and refuses tampering.
- Does not establish: That the model reproduces a benchmark. The BenchmarkQualificationReceipt and ChallengerGateReceipt types are on main, but no receipt from a model run is (D-17).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `1fef9012d8473b010f846f93c65a6673ad35fb3a` | `class BenchmarkQualificationReceipt(BaseModel):` | `analytics/benchmark_qualification.py` |
| `d588469db3f0def295766672483e39b54a198049` | `class ChallengerGateReceipt(BaseModel):` | `analytics/benchmark_qualification.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/benchmark_qualification.py` | `ee601ddaea4a8a604110b2c7caa39314c63368070adee32c4fe3d2a9f211824f` |
| `conf/benchmarks/public_reference_benchmarks.yaml` | `0b09468c88977d46b4d3880ac577394e014d397b7fa9b82eb5812c9cc52f286a` |

### EC-15: Fail-closed readiness summary and gate inventory

- Establishes: Every configured gate counts as open and blocking, and all release flags are false.
- Does not establish: That the gate descriptions match their issues; several do not (D-01 to D-09). The P01 and clean-room gates that it counts besides are closed by self-declared receipts (D-15).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `1fef9012d8473b010f846f93c65a6673ad35fb3a` | `def build_bankability_readiness_summary(` | `analytics/bankability_readiness.py` |
| `fdcc7c6fc0bfae792914d794fb974cd4657dfb58` | `external gate must remain open and blocking` | `analytics/bankability_readiness.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/bankability_readiness.py` | `4234f2f432397a416e71bcdeab2bec9ece2966dbac58dbdab06d33b8b7dbd340` |
| `config/qualification/external_bankability_gates.yaml` | `e932c1f70b2df8bbd20c1efefd9d5e9e43fc8e33c3c935d3e4a5d7eacfcac75a` |

### EC-16: Two-tier scenario governance profiles

- Establishes: A scenario that names no profile gets the project profile with its holds.
- Does not establish: That any project or platform gate is satisfied.

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `fdcc7c6fc0bfae792914d794fb974cd4657dfb58` | `def resolve_scenario_governance_profile(` | `analytics/governance_profile.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `analytics/governance_profile.py` | `1130e9ed172846dc5bf3805e8c9c6c2ff0600d7e98f08230b8020bd1b34b5b62` |
| `config/qualification/governance_default.yaml` | `ecfbd5f49a95206855e13afd90535e7840c225084e2535dcc8ac68b3e765ca55` |
| `config/qualification/project_gates/dutchbay_kalpitiya.yaml` | `da5c5a8c5e9f671a1ea73b76c6108f29ad371e1334889e82f447308e704d0f4b` |
| `config/qualification/project_gates/global_scenario_default.yaml` | `1cc59d30b8efeae528f82f50662b375a8c117ad10cdd45e8b09ce64741896f9f` |
| `config/qualification/project_gates/global_tier_b_gates.yaml` | `2a4046198f59d2e886735c0586ce82d897f17f9160856470501b4d6b165102d7` |

### EC-17: Lender-term scenario inputs, default-off

- Establishes: Lender terms can be entered as inputs, tagged as assumptions, without moving the default case.
- Does not establish: Any lender's terms, or model-risk validation. #2295 closes when these slices land, and that closure would not be evidence of either (D-01).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `e5bb4d67f76730c41b4e206d60f2766e83e0c278` | `def resolve_dsra_funding_form(` | `finance/debt/dsra_terms.py` |
| `85bd116bc101414b0fd53eadb8a1830c2c99b0df` | `def native_lkr_schedule(` | `finance/debt/tranche_currency.py` |
| `72f727108ea4de0ef5bdfaad8c1f36e0f03c21aa` | `"lockup_cure_periods"` | `finance/equity_distribution_v14_hydra.py` |
| `e15f6979b2aced20134a502dc175dd0eb0a50df6` | `def resolve_dsra_lc_fee_rate(` | `finance/debt/dsra_terms.py` |
| `aa419e5e52b8833110969246f4f9a776d04badd9` | `class FormCatalog:` | `analytics/scenario_form.py` |
| `a37949e0fae1a916350c71095f98dc2b2ece6e60` | `_CANONICAL_DSRA_KEYS = frozenset(` | `finance/debt/dsra_terms.py` |
| `d909f8ad8fbb7f3228764492d7a77e26bc1b139d` | `DEFAULT_STATUSES = ("assumption", "unknown")` | `analytics/scenario_form.py` |
| `716b2b7cfb6b67f80dbf7a313a5e0889177e90b6` | `class CandidateMmraLockupSubmission:` | `finance/mmra_lockup_evidence_guard.py` |
| `e1cec6746d5bdd29ad23ed48b35dcc0f63b28d3d` | `def resolve_mmra_terms(` | `finance/equity_distribution_v14_hydra.py` |
| `36a27aa52d8811c4fd9559c9749b85c602fe3fd2` | `class FacilityInputSpec(BaseModel):` | `finance/debt/facility_inputs.py` |
| `a294fd0a30bb73a1ef200e0fbc260dff770a4d30` | `class WizardLenderFieldMeta(BaseModel):` | `app/web/wizard_lender_metadata.py` |

| Source at the subject commit | SHA-256 |
|---|---|
| `finance/debt/dsra_terms.py` | `987f0b838d9e70709205aac64aa683f2e612abb611eb518787710f7ab12dc990` |
| `finance/debt/facility_inputs.py` | `25eaf0d74db223e39b02bfcc6c0fa3feb48933597f2db5f681c74b1bea7fcc8d` |
| `finance/debt/tranche_currency.py` | `5292e226da95f0d9efefc45744f98ab80d478118f8147240e8c91c3ac6d4b96c` |
| `finance/equity_distribution_v14_hydra.py` | `8ed0e3bdf08ff37c9fc882f807c9c40074d88f51e57e46b812c010f65cab83d2` |
| `finance/mmra_lockup_evidence_guard.py` | `799955a36c669a7e28508e26837973798ca8ddf0716f34edd3c964a1f211343a` |
| `analytics/scenario_form.py` | `4ff3082d01e8ed6c7a27b8c152b42e50f40424c09f40f2d54789fdb7b1167e2a` |
| `app/web/wizard_lender_metadata.py` | `119cbad474bad0e6bcae3defd48cb4b2a161e206913cc82665adc80205aab7b1` |
| `config/serving/wizard_lender_fields.yaml` | `eee259e98800c9deedf6a63369b9fdb313163a8ea749ea5c6e611ef74b3ec5b8` |

### EC-18: Repository type, test and coverage gates

- Establishes: The subject tree passes the repository's own type, test and 95% coverage gates. Commit cd12e477 first enforced the floor in CI and e2fdf1eb moved it to the combined shards, where it still is.
- Does not establish: Convergence, tail adequacy, or grid and report qualification (R-24, not run).

| Commit on `main` | Text it introduced | File |
|---|---|---|
| `a620afc73a12f40f42912da574c57d0dd9e59337` | `needs.test.result` | `.github/workflows/test-suite.yml` |
| `6d9f01c19520a6f35b5ca58940b1b7c0c73a2917` | `mypy scripts/ --ignore-missing-imports` | `.github/workflows/test-suite.yml` |
| `3dd34fcedf7566b52c7ae25ece983641b71ad39f` | `mypy finance/ analytics/ wind_resource/ solar_resource/ api/ app/ analysis_tools/` | `.github/workflows/test-suite.yml` |
| `cd12e477fe2ad518e4769afab7bcdae53d32a3b6` | `The --cov-fail-under=95 gate lives where the FULL` | `pyproject.toml` |
| `e2fdf1eb15e4bdb429785da49fa75dada2c6ebef` | `coverage report --fail-under=95` | `.github/workflows/test-suite.yml` |

| Source at the subject commit | SHA-256 |
|---|---|
| `.github/workflows/test-suite.yml` | `f44159bcbd0070f93c5d0642f1f031c23f3521762174620d44dc9c4069c49696` |
| `mypy.ini` | `1aee566f9184efcbfc91fd69e4b4caec896192af1b065d3383ef8bd410b15be4` |
| `pyproject.toml` | `bb3f771899e80fefdf80402db7c18c778bc6d85e3f789a8a1db3614f143d7d15` |

## B. External gates

No outside attestation is recorded on `main` for any of these.

### #1158: `open_external_gate`

- Issue and state: #1158 audit(P01): independently execute clean-room checkpoint recovery (open)
- Description in the gate configuration: Authenticated external evidence admission gate (#1158).
- On `main` now: The recovery tool, an implementer self-check and a guard. A comment of 2026-12-03 says an independent execution succeeded, but no result artefact is on main (D-12).
- Evidence required: A reviewer-authored result naming the reviewer and any conflicts, with pinned commit, input hashes, output root hash, missing-input negative control and HOLD wording.
- Related engine controls: EC-01, EC-02, EC-03, EC-10, EC-11
- Findings: D-02, D-12, D-15

### #1159: `open_external_gate`

- Issue and state: #1159 audit(P01): independently attest portable manifests and evidence integrity (open)
- Description in the gate configuration: Portable manifest attestation and integrity verification (#1159).
- On `main` now: A manifest validator run by implementers, and a guard that a self-declared record passes (D-15); no independent attestation.
- Evidence required: Independent recomputation of every manifest edge with the negative controls the issue lists, after the #1158 result exists.
- Related engine controls: EC-01, EC-02, EC-04, EC-10
- Findings: D-15

### #1160: `open_external_gate`

- Issue and state: #1160 audit(P01): record additive hash-bound completion decision (open)
- Description in the gate configuration: P01 clean-room recovery and independent attestation gate (#1160).
- On `main` now: A guard that can hold a decision; no decision.
- Evidence required: An independent decision that binds the #1158 and #1159 result hashes.
- Related engine controls: EC-02, EC-05
- Findings: D-04, D-15

### #1161: `open_external_gate`

- Issue and state: #1161 audit(P02): independently adjudicate all 111 findings in cloud sandbox (open)
- Description in the gate configuration: P02 111-finding independent adjudication gate (#1161).
- On `main` now: An implementer overlay with 105 rows not reassessed, and a guard. A comment of 2026-12-03 calls its own check preparatory, not case-level dispositions.
- Evidence required: Independent dispositions for all 111 findings with a bound result digest.
- Related engine controls: EC-02, EC-06, EC-07, EC-10
- Findings: D-18, D-20

### #1162: `open_external_gate`

- Issue and state: #1162 audit(P03): independently review 42 claims and 74 retained objects in reused cloud sandbox (open)
- Description in the gate configuration: Programme release disposition and owner sign-off gate (#1162).
- On `main` now: A review plan, an implementer byte check and a guard; no semantic or rights review.
- Evidence required: Independent semantic and publication-rights decisions for 42 claims and 74 objects, after #1161 is complete.
- Related engine controls: EC-02, EC-08, EC-09, EC-10
- Findings: D-03, D-15, D-20

### #2295: `open_external_gate`

- Issue and state: #2295 inputs(lender): held lender terms as default-off scenario YAML inputs (index of slices for #1399-B, #1400, T7/T8) (open)
- Description in the gate configuration: Independent model-risk-management validation and sign-off (#2295).
- On `main` now: Input slices for lender terms. The gate that the profile labels #2295 is external model-risk validation, which the issue does not cover and nobody has performed (D-01).
- Evidence required: The evidence listed under PLAT-MRM-EXTERNAL. The issue itself closes when its input slices land, which supplies none of that evidence.
- Related engine controls: EC-13, EC-14, EC-17
- Findings: D-01

### PLAT-MRM-EXTERNAL: `open_external_gate`

- Issue and state: none (no_issue)
- Description in the gate configuration: Independent platform model-risk-management validation and sign-off.
- On `main` now: Internal tier mapping, override register and challenger harness only.
- Evidence required: A signed validation report from a named validator independent of the developers, stating scope, model version, tests performed, limitations and conclusion.
- Related engine controls: EC-13, EC-14, EC-15, EC-16
- Findings: D-01, D-17

## C. Deal-level items

| Issue | Title | Status | Profile gate | Configured description | Evidence required | Findings |
|---|---|---|---|---|---|---|
| #1075 | #1075-B: ingest authenticated real DutchBay POC feeder evidence package | `open_deal_gate` | #1075 | Authenticated utility feeder and grid-study evidence (#1075). | Authenticated feeder package from the utility or a qualified engineer, with authority to use it. | D-05 |
| #1076 | #1076-B: run authenticated real-feeder AEP/QSTS and issue engineering validation | `open_deal_gate` | #1076 | Utility interconnection capacity and curtailment terms (#1076). | Site-representative QSTS on the #1075 package, with an engineering validation record. | D-06 |
| #1077 | #1075-A: generate and ingress governed synthetic AEP/QSTS input records | `closed_issue_gate_still_open` | #1077 | Protection, fault-level, and ride-through study sign-off (#1077). | A signed protection, fault-level and ride-through study. Closing the synthetic-data issue supplied none of it. | D-07 |
| #1078 | #923-B: real authenticated AEP/QSTS financial outcome and finance-wiring decision | `open_deal_gate` | #1078 | Executed transmission-access and grid-connection agreement (#1078). | Closed #1075 and #1076, then a before/after financial oracle and an owner decision. | D-08 |
| #2052 | ACC-01–ACC-12: project-specific accounting and shared infrastructure, jurisdiction-bound compliance | `open_deal_gate` | #2052 | Audited project-accounting schedules and tax treatment confirmation (#2052). | Authenticated statutory and accounting determinations for the project entities. | D-10 |
| #2060 | Whale: Trade finance alternatives and procurement payment security | `open_deal_gate` | #2060 | Executed trade-finance facility terms and provider evidence (#2060). | Verified provider eligibility, quotations and terms; no fee is inferred. | D-10 |
| #2062 | bess: recovered CEB Appendix A transcription, independent R3 and separate 2025/2026 profiles | `open_deal_gate` | #2062 | Authenticated commercial/contractual evidence pack (#2062). | Issuer clarifications on the storage contract profiles, and commissioning and meter records. | D-09 |
| #2226 | ANN-C.COST.01–15: evidence-linked bottom-up WBS and lifecycle costing integration | `open_deal_gate` | #2226 | Authenticated Annex C cost-register and source admission (#2226). | Admitted source evidence for the cost register; coverage on main is synthetic. | none |
| #1399 | finance(audit P3-COV-05): DSRA and payment-support semantics — fix the dead fields now; funding terms await the term sheet | `open_deal_gate` | not in the profile | none | Lender terms for the DSRA and payment support (#2295 T1 to T4). | D-11 |
| #1400 | finance(audit P3-COV-08): major-maintenance reserve and multi-tier lock-up — transaction-gated | `open_deal_gate` | not in the profile | none | Lender terms for the reserve and lock-up tests (#2295 T5, T6 and T10). | D-11 |
| #1991 | #924 CFADS completeness and feasibility qualification remediation | `open_deal_gate` | not in the profile | none | Owner-accepted inputs and external qualification evidence for the feasibility case. | D-11 |
| #1629 | tracking: Blue Whale native-currency and financing gaps from 13 November analysis | `open_deal_gate` | not in the profile | none | Power-purchase and lender terms for the project. | D-11 |

## Findings

Reported for a separate change. Nothing named here was edited.

### D-01: #2295 is not a model-risk validation issue

external_bankability_gates.yaml and the acceptance text of #2663 call #2295 external MRM sign-off. The issue is an index of default-off lender-term inputs. Its body asks for every field T1 to T10 to be answered or recorded as not required, but the owner re-scoped it on 2026-12-10 (comment 7586693359) and it now closes when the slices land. Commits for those slices are already listed under EC-17, so it could close at any time and look like model-risk sign-off.

Proposed correction: Open a separate issue for external model-risk validation, point the external_mrm gate at it, and give #2295 its own lender-evidence gate if one is wanted.

### D-02: #1158 description

The gate says authenticated external evidence admission. The issue is independent execution of the P01 clean-room checkpoint recovery.

Proposed correction: Describe the gate as independent P01 clean-room recovery execution.

### D-03: #1162 description

The gate says programme release disposition and owner sign-off. The issue is the P03 review of 42 claims and 74 objects. The release disposition belongs to #1110.

Proposed correction: Describe the gate as independent P03 source and rights review.

### D-04: #1160 description

The gate says clean-room recovery and independent attestation. Those are #1158 and #1159; #1160 is the completion decision that follows them.

Proposed correction: Describe the gate as the P01 additive completion decision.

### D-05: #1075 description

The gate covers feeder and grid-study evidence. The issue covers the feeder evidence package only; the study is #1076.

Proposed correction: Limit the description to the authenticated feeder package.

### D-06: #1076 description

The gate says interconnection capacity and curtailment terms. The issue is the real-feeder QSTS run and its engineering validation.

Proposed correction: Describe the study here and give the commercial terms their own gate.

### D-07: #1077 is a closed synthetic-data issue

The gate says protection, fault-level and ride-through study sign-off. The issue generated synthetic input records and closed on 2026-08-20. No open issue among those reviewed here tracks the study, and a reader could take the closed issue as a satisfied gate.

Proposed correction: Open an issue for the study and point the gate at it.

### D-08: #1078 description

The gate says executed transmission-access and grid-connection agreement. The issue is the real-data financial outcome and the finance-wiring decision.

Proposed correction: Describe the decision here and give the agreements their own gate.

### D-09: #2062 description

The gate says commercial and contractual evidence pack. The issue is a storage contract transcription, its independent verification and separate 2025 and 2026 profiles.

Proposed correction: Narrow the description to the storage contract, or track the wider pack elsewhere.

### D-10: #2052 and #2060 descriptions are wider than the issues

The gates ask for audited schedules and executed facility terms. The issues deliver accounting and trade-finance software with evidence refusals, so finishing the software would not satisfy the gates.

Proposed correction: Add the external evidence to each issue's done-when, or gate it separately.

### D-11: Four deal items are missing from the project profile

#1399, #1400, #1991 and #1629 are in neither gate list of dutchbay_kalpitiya.yaml, although #2663 says they are mapped there. The readiness summary therefore does not count them. Owner directive 7938372305 names only the eight deal gates that are mapped; the other four come from #2663 alone.

Proposed correction: Decide for each whether it becomes a site-specific gate. Adding one also means editing the gate inventory, which the summary requires to match the profile exactly.

### D-12: The 2026-12-03 clean-room execution left nothing on main

#1158 comment 7394944004 reports an independently executed recovery at da3b05940f2e and announces a draft. On 2026-12-23 the file it named was in no commit of the fetched history, its branch was absent from the remote, and no pull request had that head. Its author was a Codex session, and later comments say no reviewer had been assigned. Its intake (#1353 comment 7394941467) says the author did not contribute to the P01 implementation, which is unverified but bears on whether the result is worth recovering. The run may have happened; this pack can neither confirm nor use it.

Proposed correction: Recover the private result and publish the hash-only record for review, or record that it is withdrawn and repeat the execution with a named reviewer.

### D-13: #2663 describes the engine items as closed

The acceptance text speaks of controls verified and closed on main. All of #1158 to #1162 and #2295 are open. Guards for them landed, but the owner ruled on 2026-12-16, when reopening #1075 and #1991, that a landed guard does not meet an issue's done-when.

Proposed correction: Read verified as describing the software control only, as this pack does.

### D-14: v15.6.1 is both a release and an active hold

#2663 expects v16.0.0 to supersede v15.6.1 for general engine use. v15.6.1 is the last release tag and also a token in HOLD_UNION. A release cannot retire the token. VERSION is 15.39.0, which has not been released.

Proposed correction: Have the owner state in the release-cut request that the token stays.

### D-15: The P01, P03 and clean-room guards accept self-declared evidence

Run on 2026-12-23 with invented records, all-zero digests and caller-set approval flags. The most serious case is #1159: one typed reference to a file that does not exist returned qualified_runtime_attestation with canonical_finance_eligible true, and the guard's own reliance check let it through. The #1158 guard returned recovery verified. The #1160 guard returned complete and the #2402 clean-room guard returned adoption_authorized true; each of those two receipts removed one gate from the readiness summary, 17 open to 15 together. The #1162 guard returned EVIDENCE_ADMITTED_HOLD_ACTIVE. Bankable and release flags stayed false and no hold was lifted, and only tests call the #1158, #1159 and #1162 guards today. None of the five can tell real evidence from asserted evidence.

Proposed correction: Treat guard output as a form check. Bind each approval to a retrievable record whose bytes are hashed, and until then keep canonical_finance_eligible and adoption_authorized false.

### D-16: Guard text still lists F-5 as an active hold

HOLD_UNION has held only #1110 and v15.6.1 since the owner lifted F-5 on 2026-12-21. In the #1158, #1161 and #1162 guards F-5 is stale wording in docstrings and default notices. In p01_completion_guard.py and camp_clean_room_guard.py it is a value in MANDATORY_HOLD_GATES, which feeds each receipt's digest.

Proposed correction: Correct the wording, and treat the two MANDATORY_HOLD_GATES values as a code change with its own tests because it changes receipt digests. Do not alter the remaining holds.

### D-17: No benchmark or override evidence from a model run

#2663 asks for a BenchmarkQualificationReceipt and a PmaOverrideRegister or ChallengerGateReceipt. main defines all three types, with the harness, catalogue and tests, but holds no instance: no benchmark receipt from a model run, no challenger-gate receipt and no populated override register. The tests feed the closed-form answer back to the harness. The catalogue calls its NREL entry an illustrative wide band.

Proposed correction: Before a release decision, produce a benchmark receipt from a named model run, a register that lists current overrides or states that there are none, and a challenger-gate receipt built from both.

### D-18: The controlled registers stop in August 2026

The findings overlay and programme ledger were fixed on 2026-08-24, and the #1110 status comment of 2026-11-15 names later fixes they do not record. The architecture plan, described as immutable, had one code reference re-pointed on 2026-12-07 by owner decision (commit 567cac15), so the digest published on #1110 no longer matches the file.

Proposed correction: Issue an additive register version and correct the word immutable.

### D-19: A green audit-image check is not a build

On pull request 2665 the job named build and boot audit review image succeeded after its path classifier skipped the build, boot and restart steps.

Proposed correction: Run the job without the path skip on the release-cut head and read its steps.

### D-20: The P02 and P03 guards do not check the controlled population

#1161 turns on accounting for every finding. On 2026-12-23 the #1161 guard accepted 110 invented IDs plus P2-F5-02 and reported 111 findings with 110 closed and verified, although only P2-F5-02 is in findings_register.v2.json. Its receipt digest covers the counts and not the IDs, so a different invented set gave the same digest. P2-F5-02 must stay blocked, so adjudication_complete stayed false. The #1162 guard likewise accepted 42 invented claim IDs with an object count of 74 typed by the caller, and lets the caller lower both totals.

Proposed correction: Compare the IDs with the committed register and review plan, put them in the receipt digest, and fix the expected totals.

## Receipts

| ID | Kind | Command or source | Outcome | Result |
|---|---|---|---|---|
| R-01 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/lint/test_audit_recovery_portability.py` | passed | 20 passed in 3.14s |
| R-02 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/lint/test_audit_evidence_pack.py` | passed | 39 passed in 2.32s |
| R-03 | local_command | `python docs/audit/2026-08-controlled-successor/scripts/validate_published_pack.py` | passed | exit 0; status PASS, release_status HOLD; 23 programme gates pending, 0 closure authorized; reproductions 18 completed, 11 required_not_run, 5 unavailable |
| R-04 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/ops/test_p01_recovery_evidence_guard_1158.py` | passed | 5 passed in 1.82s |
| R-05 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/ops/test_portable_manifest_attestation_guard_1159.py` | passed | 4 passed in 1.81s |
| R-06 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/analytics/test_p01_completion_guard_1160.py` | passed | 28 passed in 1.84s |
| R-07 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/lint/test_audit_findings_current_state_overlay.py` | passed | 18 passed in 3.50s |
| R-08 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/analytics/test_p02_adjudication_guard_1161.py` | passed | 4 passed in 1.84s |
| R-09 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/lint/test_audit_primary_source_control.py` | passed | 14 passed in 2.50s |
| R-10 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/analytics/test_p03_claim_object_guard_1162.py` | passed | 24 passed in 1.84s |
| R-11 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/analytics/test_camp_clean_room_guard_2402.py` | passed | 28 passed in 1.92s |
| R-12 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/lint/test_qualification_replay.py` | passed | 22 passed in 16.45s |
| R-13 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/analytics/test_mrm_pma_register_2654.py` | passed | 8 passed in 1.94s |
| R-14 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/analytics/test_benchmark_qualification.py` | passed | 6 passed in 2.01s |
| R-15 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/analytics/test_governance_profile_2662.py` | passed | 18 passed in 2.13s |
| R-16 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/finance/test_lender_facilities_2295_slice3.py tests/finance/test_tranche_currency_t7.py tests/finance/test_dsra_funding_form_1399.py tests/finance/test_dsra_terms_hardening_1399.py tests/finance/test_lender_terms_intake_guard_1399.py tests/finance/test_mmra_1400.py tests/finance/test_lockup_tests_1400.py tests/finance/test_mmra_lockup_evidence_guard_1400.py tests/analytics/test_scenario_form_2295.py tests/web/test_wizard_lender_metadata_2295_slice5.py` | passed | 304 passed, 1 warning in 12.36s |
| R-17 | local_command | `python -m pytest -p no:cacheprovider -q --no-cov tests/lint/test_cloud_audit_review_sandbox.py` | failed | 5 failed, 29 passed in 41.83s; the watchdog and process-reaping failures that CLAUDE.md records as cloud-container only. The hosted suite in R-20 had no failures |
| R-18 | local_command | `python -m mypy finance/ analytics/ wind_resource/ solar_resource/ api/ app/ analysis_tools/ run_full_pipeline_v14.py run_scenario_analytics_v14.py dutchbay_bootstrap.py dutchbay_bootstrap_rules.py dutchbay_environment.py constants.py` | passed | mypy 1.19.0: Success, no issues found in 529 source files |
| R-19 | local_command | `verify_bankability_readiness_summary(build_bankability_readiness_summary())` | passed | profile dutchbay_kalpitiya; 17 open blocking gates; P01 pending and clean-room pending; the global_scenario_default profile reports 8 open blocking gates |
| R-20 | hosted_ci | `https://github.com/arunakulat/dutchbay-epc-model/actions/runs/51092210476` | passed | Test Suite on head 6d758386a4e8ba6cad578641e1f10ab71b6a82e8 (same tree as the subject): 21,867 passed, 45 skipped, 0 failed across 8 shards |
| R-21 | hosted_ci | `https://github.com/arunakulat/dutchbay-epc-model/actions/runs/51092210476/job/157789906461` | passed | Coverage Gate: 95.44% of 93,770 statements, 4,275 missed; floor 95% |
| R-22 | hosted_ci | `https://github.com/arunakulat/dutchbay-epc-model/actions/runs/51092210476/job/157765276479` | passed | Code Quality Checks: mypy clean on 529 library files and 182 scripts; black clean |
| R-23 | not_run | `scripts/validate_audit_recovery.py against the retained private corpus` | not_run | not run - the owner-held private corpus is not available to this session |
| R-24 | not_run | `Grid Study, Report Qualification and Stochastic Qualification jobs` | not_run | not run - run 51092210476 skipped all three by its own scope rules |
| R-25 | not_run | `https://github.com/arunakulat/dutchbay-epc-model/actions/runs/51091921963/job/157763912516` | not_run | not run - the job is green, but its path classifier skipped every step that builds or boots the audit review image |
| R-26 | not_run | `scripts/qualification_replay.py` | not_run | not run - its three manifest suites cover ANN-B parity, steward recovery and the held report writer, not the controls listed here |

## Sign-off checklist for a separate v16.0.0 release-cut pull request

Every line is unticked. This pack cannot carry a ticked line; signatures belong
in the release-cut pull request.

### Owner

- [ ] **O-01** Confirm the scope as a general-purpose engine release that gives no reliance to any project case.
- [ ] **O-02** State that #1110, v15.6.1, HOLD-79-80 and TEST-02 stay in force after the release (D-14).
- [ ] **O-03** Decide whether the release waits for the external gates in section B or ships with each one disclosed as open.
- [ ] **O-04** Name an external model-risk validator, and open a tracking issue separate from #2295 (D-01).
- [ ] **O-05** Name the independent reviewers for #1158 to #1162 and record their independence.
- [ ] **O-06** Accept, amend or reject each proposed correction D-01 to D-20; accepted ones land before the cut.
- [ ] **O-07** Approve 16.0.0 as the version number and the reason for a major version.

### Board

- [ ] **B-01** Acknowledge that no external attestation existed when this pack was compiled.
- [ ] **B-02** Acknowledge that the release gives no lender, investment-committee or Board reliance and lifts no hold.
- [ ] **B-03** Record the Board decision with its date and minute reference.

### External reviewer

- [ ] **X-01** Supply a signed validation report that names the validator, scope, exact release commit, limitations and conclusion.
- [ ] **X-02** Supply the P01, P02 and P03 results required by #1158 to #1162, or confirm in writing that they are outstanding.

### Release writer

- [ ] **W-01** Re-read every issue state and recompile this pack against the release-cut base commit.
- [ ] **W-02** Run mode=verify in a full clone, attach its receipt with complete true, and attach the mode=freshness report.
- [ ] **W-03** Attach a benchmark receipt from a named model run, a current override register and a challenger-gate receipt (D-17).
- [ ] **W-04** Follow RELEASING.md for full QA, the dependency lock and advisory audit, the wheel build and the changelog.
- [ ] **W-05** Set VERSION and pyproject.toml to 16.0.0 in the release-cut pull request only.
- [ ] **W-06** Get the full hosted suite, Grid Study, Report, Stochastic and audit-image jobs to run, not skip, on the exact release head.
- [ ] **W-07** Classify the release-cut pull request R3 and obtain separate Domain and Assurance acceptance of its exact head.
- [ ] **W-08** Confirm that the default project profile still loads with every release flag false on the release head.
- [ ] **W-09** Create the signed tag only after the merge, after every owner and Board line above is signed and W-01 to W-08 are done. If O-03 decides that the release waits for the external gates, X-01 and X-02 must be signed too, with the results supplied and not merely confirmed as outstanding.

### Signatures

| Party | Name | Decision | Date | Reference |
|---|---|---|---|---|
| Owner |  |  |  |  |
| Board |  |  |  |  |
| External reviewer |  |  |  |  |
| Release writer |  |  |  |  |
