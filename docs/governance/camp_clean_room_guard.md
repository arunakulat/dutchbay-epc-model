# Clean-room reproducibility and private-artifact exclusion guard (#2402)

The opt-in, default-off guard (`analytics/camp_clean_room_guard.py`) reconciles
the five landed `#2402` CAMP-STEWARD lots (`#2405`, `#2409`, `#2413`, `#2418`,
`#2423`) and enforces clean-room reproducibility controls:

1. **Private-artifact exclusion:** rejects live DB/WAL/SHM files, `.env`/`.pem`/`.key`,
   workstation UUIDs, provider transcripts, raw operational journals, absolute
   paths, or `..` traversals in `candidate_paths`.
2. **Landed lot verification:** when `repo_root` is supplied, verifies all five
   landed `#2402` entrypoints exist on disk.
3. **Fail-closed adoption gate:** unless all four adoption evidence items
   (`clean_room_manifest_pin`, `recovery_drill_receipt`, `owner_go_adoption`,
   `independent_assurance_attestation`) are evidenced and owner-approved,
   `enabled=True` or `supervisor_enabled=True` raises
   `CampCleanRoomGuardError`, and open `CleanRoomOwnerQuestion`s (`Q-CAMP-REPRO-01`..`04`)
   are emitted. `claim_bankable=True` is always refused while `HOLD_UNION`
   (`F-5`, `#1110`, `v15.6.1`) is active.
4. **Bound evidence only (`#2679`):** a declared item counts only when
   `analytics.audit_evidence_admission` finds its record in this repository, matches the bytes
   to the declared SHA-256, and finds it in the committed register
   `config/qualification/audit_evidence_admissions.yaml`. Each record must also state the
   candidate's `source_commit_sha`. The register is empty today, so
   `adoption_authorized` stays `False`. A receipt built by hand that claims evidence is refused.

This module is strictly default-off and preserves `HOLD-79-80`, `HOLD-1110`,
`F-5`, and `TEST-02`. It does not modify `analytics/pipeline_v14_enhanced.py`.
