# Releasing the DutchBay Model

This guide locks dependencies, runs full QA, and produces a GitHub Release with an artifact
zip. The release number is **read from the `VERSION` file** — bump that first and every step
derives the version from it, so this guide does not go stale per release.

All release prep happens on a **`release/*` branch → PR → merge** (GWTF GOV-02: never commit
to `main` directly — the `main` ruleset and the `no-commit-to-branch` pre-commit hook both
block it). Only the signed **tag** is pushed to `main` afterward.

## 0) Cut a release branch and set the version

```bash
git fetch origin
git switch -c release/v15.0.0 origin/main   # example; choose the real number
git branch --show-current                   # GOV-02: confirm you are NOT on main
echo "15.0.0" > VERSION                      # match the branch name
# edit pyproject.toml [project].version to match VERSION
VERSION=$(cat VERSION); echo "Releasing v${VERSION}"
```

## 1) Full QA

```bash
make setup
make lint type security test cov
```

## 2) Refresh the dependency lock (deterministic deployments)

`pyproject.toml` is the single ABSTRACT source of truth (core deps + extras);
`requirements.txt` is the ONE pinned lock CI installs. `constraints.txt` holds the
freeze-policy version caps (the versions the mandatory gates were cleared against) and
is applied via `PIP_CONSTRAINT` when regenerating the lock, so the lock respects the
caps (see the `constraints.txt` header).

**Before regenerating, re-check every suppressed advisory (GWTF `SECDEP-01`).** For each
`--ignore-vuln` entry in the `Makefile`'s `PIP_AUDIT_IGNORES`, read its declaration in
the comment block directly above the assignment and check the cap against the index. A
cap that has lifted means the suppression comes OUT and the dependency or constraint
input is updated to admit the fixed release before `make lock`; never regenerate first
and carry the stale cap forward. The entry names the release that would lift it.
`tests/lint/test_pip_audit_allowlist.py` fails the build on a non-canonical assignment,
an invalid declaration or one left behind after its suppression, but it reads the
declaration's shape, not the index. An advisory count from an earlier record is not
evidence.

After that review, regenerate from a CLEAN venv so the lock cannot drift or re-accrete
non-dependencies, then run a fresh audit and quote its result:

```bash
make lock     # PIP_CONSTRAINT=constraints.txt pip install -e ".[...]" + freeze -> requirements.txt
make audit    # re-check the regenerated lock for new CVEs (pip-audit + allowlist)
```

Review the `requirements.txt` diff before committing.

## 3) Verify the wheel builds and imports

```bash
python -m pip wheel . --no-deps -w dist/
python -c "import importlib.metadata as m; print('built', m.version('dutchbay-epc-model'))"
```

## 4) Update the changelog

First fold any pending per-PR fragments into `[Unreleased]` (routine entries live in
`changelog.d/`, not in `CHANGELOG.md` — see `changelog.d/README.md`):

```bash
python scripts/compile_changelog.py --check   # confirm what's pending
python scripts/compile_changelog.py           # fold changelog.d/*.md into [Unreleased], delete them
```

Then move the `## [Unreleased]` items in `CHANGELOG.md` under a new dated heading:
`## v<version> - YYYY-MM-DD`.

## 5) Commit on the branch, open the PR, merge

```bash
VERSION=$(cat VERSION)
git add VERSION pyproject.toml CHANGELOG.md requirements.txt
git commit -m "chore(release): v${VERSION}"
git push -u origin "release/v${VERSION}"
gh pr create --title "chore(release): v${VERSION}" --fill
# wait for required CI to go green, then:
gh pr merge --squash --delete-branch
```

## 6) Tag the merged commit (tag only — never push main)

```bash
VERSION=$(cat VERSION)
git switch main && git pull --ff-only origin main   # the squashed release commit
git tag -s "v${VERSION}" -m "DutchBay ${VERSION}"
git push origin "v${VERSION}"                        # push the TAG, not main
```

## 7) GitHub Actions

- The `release-run.yml` workflow runs on the pushed `v*` tag: it installs the pinned
  lock, runs the full test suite + the lender-pipeline smoke, builds the results of
  every scenario under `release_outputs` in `config/scenario_runs.yaml` (one folder each), and then (#457) **publishes a GitHub Release** for the tag with
  `DutchBay_Model_V<version>.zip` attached (version read from the `VERSION` file). The same
  artifacts are also kept as a workflow-run artifact (`dutchbay-v14-release-artifacts`) for
  debugging. The release step is idempotent — re-tagging re-uploads the asset rather than
  failing — and marks hyphenated tags (e.g. `v15.1.0-rc1`) as pre-releases.
- If CI fails, fix on a new branch → PR → merge, then bump the patch (e.g. `15.0.1`) and
  retag.

## Notes

- `VERSION` is the single source of truth for the release number; keep
  `pyproject.toml [project].version` in sync with it.
- Between releases, `VERSION` already moves: under `DOC-02`, a change that can affect IRR,
  DSCR, NPV or covenant logic bumps `VERSION` in the same PR, because pinned summaries record
  `model_version`. It never edits `CHANGELOG.md`: release cuts compile the fragments into it
  (step 0 sets the release number, which may equal the `VERSION` already on `main`).
- Runtime/CI installs use the pinned `requirements.txt` lock (the single lock file).
- Dev installs use `-e ".[dev]"` (the toolchain extra) so local and CI behave the same.
- A `VERSION` bump does not require regenerating the solar + BESS sizing summary
  (`docs/blue_whale/solar_bess_project_sizing_summary.json`, a run of about 70 minutes).
  The summary names what it was computed from by content (`spec.code_sha256`,
  `spec.inputs_sha256` and, from the next regeneration, `spec.inputs_digest`), not by
  release number. `tests/solar/test_pv_bess_sizing.py` fails when a unit, pricing,
  scenario or regulatory file it recorded by bytes changes, or when the sizing config's
  composed values change (a trial count, say; a comment-only edit does not). It does not
  compare the code digests. Regenerate the summary when that check fails, or when a code
  change moves its figures; its `model_version`, where present, records the release it
  ran at and is not compared with `VERSION`.
