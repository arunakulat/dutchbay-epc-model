# Clean-room qualification replay (P0-04)

`scripts/qualification_replay.py` replays named test suites on a fresh detached
worktree of one commit and writes a JSON receipt. It codifies the manual
clean-room replays behind the #2403 receipts.

```sh
python scripts/qualification_replay.py --commit origin/main --out /private/path/receipt.json
python scripts/qualification_replay.py --commit <sha> --suite ann-2403
```

How it works:

1. The manifest `config/qualification/replay_manifest.yaml` is read **from the replayed
   commit**, so a receipt always matches the expectations committed with the code.
2. Each suite lists its test files explicitly. Its `discover` globs must find exactly
   that list among the commit's tracked files. A listed file that is missing, or a
   matching file that is not listed, refuses the replay before anything runs.
3. A temporary detached worktree is created. The SHA-256 of `git ls-files -s` is
   recorded before and after the suites run. Bytecode and coverage data go to a scratch
   directory, so any change the receipt reports was made by the code under test.
4. Each suite runs under pytest with coverage over its `cov_modules`. A suite passes
   only with a zero exit code, at least one test, no failures or errors, and total
   coverage at or above `min_coverage`.
5. The worktree is always removed. The overall verdict is `PASS` only if every suite
   passes and the worktree bytes are unchanged.

Exit codes: 0 `PASS`, 1 `FAIL`, 2 refused (bad manifest, unknown commit or suite, test-set
drift, or a receipt path inside the repository). Receipts are never committed.

A receipt is replay evidence only. It is not independent review, acceptance, release or
reliance, and it changes no HOLD or TEST-02 state.
