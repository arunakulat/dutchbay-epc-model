# Runtime P01 Portable-Manifest & Evidence-Integrity Attestation Guard

`app.ops.portable_manifest_attestation_guard` implements the default-off, fail-closed
runtime ANN Q&A and P01 portable-manifest attestation gate for `#1159`.

## Behavior

- **Default-off (`DEFAULT_ENABLED = False`):** Returns `status="disabled_default_off"`,
  `bankable=False`, `canonical_finance_eligible=False`, and emits structured
  `IntendedDecision` owner questions (`P01-01`..`P01-03`).
- **Independence & integrity:** Rejects self-attestation (`attester_id == producer_id`),
  enforces 64-hex SHA-256 digests, enforces same-run binding (`ref.run_id == submission.run_id`),
  and rejects hold-withdrawal wording via `check_no_hold_withdrawal`.
- **Bound evidence only (`#2679`):** A declared attestation is accepted only when
  `analytics.audit_evidence_admission` finds the record in this repository, its bytes match the
  declared SHA-256, the committed register `config/qualification/audit_evidence_admissions.yaml`
  lists it, and the record itself states the same run, manifest, artifact count, producer,
  attester and locator, with `outcome: ACCEPTED`, `release_status: HOLD` and its limitations.
  A record with any other field is refused. Otherwise the status stays `held_pending_independent_attestation`, and
  `missing_requirements` names the reason. The register is empty today, so no submission can set
  `canonical_finance_eligible=True`. To admit evidence, add the record and its register entry in
  one reviewed pull request.
- **Reliance:** A result (schema `v2`) carries its evidence, the facts it was admitted for and
  the digest of the register that was read. `require_independent_manifest_attestation_for_reliance`
  trusts nothing in the result: it repeats the full check for the same run, builds the result that
  this evidence supports with the canonical HOLD list, notice and owner question, and refuses any
  other. The attester stated in the evidence must differ from the producer. So it refuses a relabelled, hand-built or `bankable` result, one whose record has since
  gone, and one made before the register last changed. Evaluate the submission again after a
  register change.
- **Limit:** The guard reads the working copy, not reviewed history. Anyone who can edit the
  checkout can edit the register. Compare the result's `register_sha256` with the register on
  `main` before relying on it.
- **Preserves `HOLD_UNION`:** Even when `status="qualified_runtime_attestation"`,
  `bankable` remains `False` and `HOLD_UNION` (`#1110`, `v15.6.1`) +
  `F5_NON_RELIANCE_NOTICE` are preserved alongside `P01-04`.
