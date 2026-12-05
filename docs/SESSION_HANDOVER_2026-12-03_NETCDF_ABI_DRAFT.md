# Session handover — 3 December 2026: netCDF4 compatibility draft

**Historical pre-merge snapshot.** The statements below describe the original
draft qualification, before #2090 landed and the owner separately authorized
shared-runtime adoption. They are not the current runtime or remaining-gate
disposition. The successor is
[`SESSION_HANDOVER_2026-12-03_RUNTIME_ADOPTED_AND_CAMP_QUEUE.md`](SESSION_HANDOVER_2026-12-03_RUNTIME_ADOPTED_AND_CAMP_QUEUE.md).
Read that record first for current state; retain this draft as test provenance.

This draft successor's predecessor is
`docs/SESSION_HANDOVER_2026-11-26_VENV_RESYNC_AND_QUEUE.md`. It carries forward
that record's declared v15.6.1 startup record, work-list pointers, source,
review, owner-approval and HOLD boundaries in full. It supersedes no release
or shared-runtime state: the protected persistent runtime remains on netCDF4
1.7.4 and must not be modified under this draft's authority.

Work item #2086, parent WHALE #2074, tracker #1353. The writer is Codex session
`01a23a23-4d22-7da1-a523-0fefcb7e3365`, owner-directed fresh-worktree draft route,
branch `codex/2086-netcdf-abi`, base
`a3352af1f41edcb29204b4c170da1de42c9c286e`. Full findings, test selections,
limits and structural-load clarification are stated once in
[`dependencies/netcdf_abi_2086.md`](dependencies/netcdf_abi_2086.md).
The PR's evidence pack supplies the final head/tree/manifest and hosted CI
observations; this file does not attest to its own enclosing commit.

The supported local candidate requires netCDF4 1.7.5.1.post1 without changing
NumPy or PyWake. It was tested in an owner-authorized disposable Python 3.12
environment reconstructed from the lock. The shared environment, original
combined verification worktree and seven WHALE draft heads remain unchanged.
No private study evidence is included. Independent R3 domain/assurance review,
owner exact-head approval, full required CI and any separately authorized runtime
adoption remain outstanding. No Ready transition, merge, actual project run,
design acceptance, source admission, release or HOLD withdrawal occurred.

Resume by resolving the live handover chain, checking #2086 and its draft PR,
refreshing main and the complete open-PR sweep, and reconciling actual task
ownership and environment state. Never infer writer continuity, runtime-update
permission or independent acceptance from this handover. Inspect the bounded
Ubuntu/macOS native workflow results on the exact draft head; preserve any
failure as a blocker. Full-suite/coverage/Grid Study remain scheduled only under
REVIEW-01 and the owner's no-Ready/no-merge instruction.
