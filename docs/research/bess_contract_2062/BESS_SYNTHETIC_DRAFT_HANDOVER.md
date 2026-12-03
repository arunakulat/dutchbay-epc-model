# Draft research handover — 3 December 2026: BESS synthetic draft

(Scoped draft continuity note under `docs/research/bess_contract_2062/`; not a live
`PERSIST-01` `docs/SESSION_HANDOVER_*.md` record on `main`.)

This note supplements `docs/SESSION_HANDOVER_2026-11-26_VENV_RESYNC_AND_QUEUE.md`.
Its startup record remains `docs/SESSION_HANDOVER_2026-10-05_RELEASE_15_6_1.md`;
all predecessor startup actions, standing work-list pointers, runtime protections,
F-5/#1110, release, lender and Board HOLDs carry forward. This record grants no
new authority and reports no release or merge.

Issues #2062/#2064 and draft PR #2063 contain the BESS source/profile and synthetic
settlement work. The controlling task register is
`docs/research/bess_contract_2062/SYNTHETIC_RESOLUTIONS.md`; the adjacent verification
record retains all 19 historical defect dispositions. Synthetic choices do not
resolve issuer questions or admit operational data. Both official source profiles
still refuse settlement qualification. Existing default scenarios remain unchanged.

Current refreshed protected base is `25ebee1c9958a63b732a6c2d897b1fbba1d8037d` (historical prior bases: `32c160a4f6a4b808b44108a47583782af0b6de7d` and `4cbad2842a58771cbdff525697cb0961d314dead`). VERSION 15.38.0 is
this draft's proposed code version, not a release. The sole writer is Codex session
`01a2372f-24e6-7463-bce2-63024312a3b9`, in the dedicated BESS-2062 worktree named by
issue #2064. No shared environment or foreign worktree was changed. Use the protected
persistent Python 3.12 environment and active checkout first on PYTHONPATH.

The draft Evidence pack is the current source for exact head/tree/base, subject
manifest, tests, independent review dispositions and checks. Earlier source-only
reviews do not transfer to changed bytes. A missing or rejecting final review is
not acceptance. Full suite, coverage and Grid Study qualification remain deferred
while draft; targeted tests and green draft checks do not replace them.

Private source originals, historical artifacts, renders, output files, concise
check receipts and successor HANDOVER are retained under
`/Volumes/Data backup/DutchBay_Verification/BESS-2062-20261202/evidence/` and the
owned worktree outputs. Do not overwrite historical artifacts, infer issuer
approval from synthetic results or merge without the owner's explicit authorization.
Before any further write, reconcile current ownership, issue/PR state and hashes;
new subject bytes require fresh independent review. The protected main and runtime
remain untouched by this draft workflow.
